"""Crawler du graphe collaboratif Spotify -> data/custom_api_dataset.csv.

Idée : un artiste est proche de toi s'il apparaît avec TES artistes (featuring > même sortie > compilation),
et d'autant plus s'il est relié à PLUSIEURS d'entre eux. Aucune donnée audio ni popularité n'est inventée :
ce que l'API ne fournit pas reste vide (NaN).

Pour ne jamais tourner en rond, chaque crawl change une partie des graines, descend plus loin dans leur
discographie, et conserve les artistes trouvés précédemment tant qu'ils ne sont pas évalués.
"""
import json
import math
import re
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import pandas as pd
import spotipy

from spotmatt import config, feedback
from spotmatt.api_cache import ApiCache, RateLimited, log
from spotmatt.data_loader import _detect_language
from spotmatt.deezer import Deezer
from spotmatt.lastfm import LastFm, popularity_from_listeners

_RE_VERSION = re.compile(config.EXCLUDED_VERSION_PATTERN, re.IGNORECASE)
_RE_FRENCH_TITLE = re.compile(
    r"\b(le|la|les|un|une|des|du|de|dans|sur|sous|avec|sans|pour|par|chez|vers|entre|mais|ou|et|donc|"
    r"je|tu|il|elle|on|nous|vous|ils|elles|mon|ton|son|ma|ta|sa|mes|tes|ses|nos|vos|leurs|ce|cet|cette|ces|"
    r"qui|que|quoi|dont|ne|pas|plus|jamais|rien|tout|tous|toute|toutes|comme|quand|si|oui|non|moi|toi|lui|eux|"
    r"c'est|j'ai|n'est|qu'on|d'un|d'une|coeur|nuit|vie|mort|temps|monde|jour|soir|matin|soleil|lune|ciel|"
    r"terre|mer|feu|eau|vent|pluie|ombre|peur|mal|bien|beau|belle|grand|petit|seul|seule|noir|blanc|rouge)\b",
    re.IGNORECASE,
)
_RE_FRENCH_ACCENTS = re.compile(r"[éèêëàâùûîïôœæçÉÈÊËÀÂÙÛÎÏÔŒÆÇ]")
_RE_ENGLISH_TITLE = re.compile(
    r"\b(the|and|you|your|with|from|for|that|this|what|when|where|who|why|don't|can't|won't|i'm|it's|"
    r"my|we|they|our|love|night|life|heart|time|world|down|out|away|back|never|always|stay|alive|"
    r"club|burn|mind|soul|eyes|dream|dreams|feel|nothing|voices|phone|sky|garden|body|shake|super|bee|"
    r"doomed|boy|girl|baby|bad|good|dark|light|lost|home|ghost|blood|fire|water|rain|sun|moon|star|stars|"
    r"city|street|alone|broken|fall|falling|high|low|new|old|true|false|real|fake|dead|kill|pain|heaven|"
    r"hell|god|devil|black|white|red|blue|gold|money|cash|king|queen|walk|run|fly|cry|smile|kiss|touch|"
    r"hold|let|go|come|take|make|give|keep|play|game|over|under|into|without|about|after|before|again|"
    r"only|just|now|here|there|up|off|cold|hot|sweet|fast|slow|deep|free|wild|crazy|mad|sad|happy)\b",
    re.IGNORECASE,
)

_FR = "Français 🇫🇷"
_EN = "Anglais / International 🇬🇧"
_NON_LATIN = {"Japonais 🇯🇵", "Coréen 🇰🇷", "Chinois 🇨🇳", "Russe / Slave 🇷🇺", "Arabe / Persan 🌍", "Indien 🇮🇳"}
_FRENCH_TAGS = ("french", "francais", "français", "france", "chanson")
_FOREIGN_TAGS = (
    ("Japonais 🇯🇵", ("japanese", "j-pop", "j-rock")),
    ("Coréen 🇰🇷", ("korean", "k-pop")),
    ("Russe / Slave 🇷🇺", ("russian",)),
    ("Arabe / Persan 🌍", ("arabic", "persian")),
    ("Indien 🇮🇳", ("indian", "bollywood", "hindi")),
    ("Chinois 🇨🇳", ("chinese", "mandopop", "cantopop", "c-pop")),
)
_INTERNATIONAL_TAGS = ("english", "uk", "usa", "american", "british", "spanish", "latin", "italian", "german")
_EDGE_COLUMNS = ["source", "artist", "weight"]


def _norm_name(name: str) -> str:
    return config.norm_name(name) or name.strip().lower()


def _pick_image_url(images: list[dict] | None, target_width: int = 300) -> str:
    """Choisit la pochette la plus proche de ~300px pour limiter le poids réseau sur mobile."""
    valid = [im for im in (images or []) if isinstance(im, dict) and im.get("url")]
    if not valid:
        return ""
    with_size = [im for im in valid if im.get("width")]
    if with_size:
        best = min(with_size, key=lambda im: abs(int(im["width"]) - target_width))
        return str(best["url"])
    return str(valid[min(1, len(valid) - 1)]["url"])


def _compute_tag_similarity(
    seed_tag_vecs: list[dict[str, float]],
    candidate_tags: dict[str, float],
    idf: dict[str, float],
) -> float | None:
    """Similarité cosinus pondérée IDF entre un candidat et le profil de tags.
    Retourne None si le candidat n'a pas de tags (évite de pénaliser les pépites rares)."""
    if not candidate_tags or not seed_tag_vecs:
        return None
    profile: dict[str, float] = defaultdict(float)
    for vec in seed_tag_vecs:
        for t, w in vec.items():
            profile[t] += w * idf.get(t, 1.0)
    cand = {t: w * idf.get(t, 1.0) for t, w in candidate_tags.items()}
    dot = sum(cand[t] * profile.get(t, 0.0) for t in cand)
    if dot <= 0:
        return 0.0
    n_c = math.sqrt(sum(v * v for v in cand.values()))
    n_p = math.sqrt(sum(v * v for v in profile.values()))
    return round(dot / (n_c * n_p), 4) if n_c > 0 and n_p > 0 else None


def _infer_scene_language(track_name: str, album_name: str, tags: list[str] | None = None) -> str:
    """Détecte la langue par alphabets non-latins, tags Last.fm puis indices lexicaux.
    Retourne « Indéterminée » si aucun indice fiable n'est présent.

    Les tags étrangers ne l'emportent jamais sur un titre français : Last.fm confond souvent les homonymes
    (BabyBoo, artiste français, y porte les tags d'un groupe de K-pop)."""
    combined = f"{track_name} {album_name}"
    joined_tags = " ".join(tags or []).lower()
    if any(k in joined_tags for k in _FRENCH_TAGS):
        return _FR
    detected = _detect_language(combined, genre="", lang_genre_override=None, instrumentalness=0.0)
    if detected in _NON_LATIN:
        return detected
    looks_french = bool(_RE_FRENCH_ACCENTS.search(combined) or _RE_FRENCH_TITLE.search(combined))
    if not looks_french:
        for language, keys in _FOREIGN_TAGS:
            if any(k in joined_tags for k in keys):
                return language
    if any(k in joined_tags for k in _INTERNATIONAL_TAGS):
        return _EN
    if looks_french:
        return _FR
    return _EN if _RE_ENGLISH_TITLE.search(combined) else "Indéterminée"


def _seed_artists(user_tracks: list[dict], limit: int, rotation: int = 0) -> list[tuple[str, str, float]]:
    """Tes artistes classés par importance : (id, nom, poids normalisé 0..1).

    Avec `rotation` > 0, la moitié des places va à tes favoris et l'autre moitié tourne parmi tes artistes
    suivants : c'est ce qui permet à chaque crawl d'explorer un nouveau voisinage."""
    weights: dict[str, float] = defaultdict(float)
    names: dict[str, str] = {}
    for t in user_tracks:
        ranges = t.get("time_ranges", [])
        w = 1.0 + 2.5 * ("short_term" in ranges) + 1.5 * ("medium_term" in ranges) + 1.0 * ("long_term" in ranges)
        for a_id, a_name in zip(t.get("artist_ids", []), t.get("artist_list", [])):
            if a_id:
                weights[a_id] += w
                names[a_id] = a_name
    ranked = sorted(weights.items(), key=lambda x: x[1], reverse=True)
    top = ranked[0][1] if ranked else 1.0
    if rotation <= 0 or len(ranked) <= limit:
        return [(a_id, names[a_id], w / top) for a_id, w in ranked[:limit]]

    n_core = limit // 2
    n_rot = limit - n_core
    pool = ranked[n_core:max(config.SEED_POOL_SIZE, limit)]
    start = rotation * n_rot
    rotating = [pool[(start + i) % len(pool)] for i in range(n_rot)]
    floor = config.ROTATING_SEED_MIN_WEIGHT
    seeds = [(a_id, names[a_id], w / top) for a_id, w in ranked[:n_core]]
    return seeds + [(a_id, names[a_id], max(floor, w / top)) for a_id, w in rotating]


class _Graph:
    """Liens source -> artiste découvert, avec un poids par source (plafonné) pour éviter qu'une seule
    collaboration très prolifique ne domine."""

    CAP = 2 * config.LINK_WEIGHT_SAME_TRACK

    def __init__(self, rated_ids: set[str] | None = None):
        self.name: dict[str, str] = {}
        self.edges: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
        self.kinds: dict[str, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
        self.by_lower: dict[str, str] = {}
        # Artistes déjà notés : hors du graphe, mais on retient d'où ils venaient pour apprendre des anciens votes
        self.rated_ids = rated_ids or set()
        self.rated_sources: dict[str, set[str]] = defaultdict(set)

    def note_rated(self, artist_id: str, source: str) -> None:
        if artist_id in self.rated_ids:
            self.rated_sources[artist_id].add(source)

    def _merge_into(self, src_id: str, dst_id: str) -> None:
        if src_id == dst_id or src_id not in self.edges:
            return
        for source, weight in self.edges.pop(src_id).items():
            self.edges[dst_id][source] = min(self.CAP, self.edges[dst_id][source] + weight)
        for source, kset in self.kinds.pop(src_id, {}).items():
            self.kinds[dst_id][source].update(kset)
        self.name.pop(src_id, None)

    def add(self, artist_id: str, artist_name: str, source: str, weight: float, kind: str) -> None:
        lower = _norm_name(artist_name)
        existing_id = self.by_lower.get(lower)
        if artist_id.startswith("lfm:") and existing_id:
            artist_id = existing_id
        elif not artist_id.startswith("lfm:") and existing_id and existing_id.startswith("lfm:"):
            self._merge_into(existing_id, artist_id)
        if not artist_id.startswith("lfm:") or lower not in self.by_lower:
            self.by_lower[lower] = artist_id
        self.name[artist_id] = artist_name
        cur = self.edges[artist_id][source]
        self.edges[artist_id][source] = min(self.CAP, cur + weight)
        self.kinds[artist_id][source].add(kind)

    def score(self, artist_id: str) -> float:
        return sum(self.edges[artist_id].values())

    def connections(self, artist_id: str) -> int:
        return len(self.edges[artist_id])

    def rank_score(self, artist_id: str) -> float:
        """Score continu combinant force des liens et diversité des sources."""
        return self.score(artist_id) * self.connections(artist_id)

    def ranked(self) -> list[str]:
        # Score combiné (force * nb de sources) pour éviter que 2 liens faibles de 2e degré n'écrasent un fort 1er degré.
        return sorted(self.edges, key=lambda a: (self.rank_score(a), self.connections(a), self.score(a)), reverse=True)

    def resolve_top(self, limit: int, sp, cache, excluded_ids: set[str], cache_only: bool = False) -> list[str]:
        """Résout paresseusement les clés provisoires `lfm:...` en vrais IDs Spotify uniquement pour le top `limit`."""
        resolved: list[str] = []
        seen: set[str] = set()
        for cand_id in list(self.ranked()):
            if len(resolved) >= limit:
                break
            if cand_id not in self.edges:
                continue
            if cand_id.startswith("lfm:"):
                cand_name = self.name[cand_id]
                if cache_only and f"artist_search:{cand_name.lower()}" not in cache.data:
                    continue
                real_id = _spotify_id_for_name(sp, cache, cand_name)
                if not real_id or real_id in excluded_ids:
                    self.edges.pop(cand_id, None)
                    self.kinds.pop(cand_id, None)
                    self.name.pop(cand_id, None)
                    continue
                self._merge_into(cand_id, real_id)
                self.name[real_id] = cand_name
                self.by_lower[_norm_name(cand_name)] = real_id
                cand_id = real_id
            if cand_id not in excluded_ids and cand_id not in seen:
                seen.add(cand_id)
                resolved.append(cand_id)
        return resolved


def _list_albums(sp, cache, artist_id: str, page: int, cache_only: bool) -> list[dict]:
    """Première page de la discographie, plus la page `page` pour découvrir des sorties plus anciennes."""
    key = f"albums:{artist_id}"
    if cache_only:
        albums = list(cache.data.get(key) or cache.data.get(f"own_albums:{artist_id}") or [])
        for p in range(1, config.ALBUM_PAGES):
            albums += cache.data.get(f"{key}:p{p}") or []
        return albums
    groups = "single,album,appears_on"
    # Spotify Dev Mode impose limit <= 10 sur artist_albums (limit=20 renvoie HTTP 400 Invalid limit)
    albums = list(cache.call(key, lambda: sp.artist_albums(artist_id, include_groups=groups, limit=10)["items"]) or [])
    if page > 0 and len(albums) >= 10:
        albums += cache.call(
            f"{key}:p{page}",
            lambda: sp.artist_albums(artist_id, include_groups=groups, limit=10, offset=10 * page)["items"],
        ) or []
    return albums


def _crawl_artist(
    sp,
    cache,
    graph,
    excluded_ids,
    excluded_names,
    artist_id,
    source,
    factor,
    max_album_inspections: int = 2,
    cache_only: bool = False,
    page: int = 0,
):
    """Ajoute au graphe les co-crédités de `artist_id` avec un budget d'appels strict (`max_album_inspections` albums non cachés max)."""

    def _link(a: dict, weight: float, kind: str) -> None:
        a_id, a_name = a.get("id"), a.get("name", "")
        if not a_id or a_id == artist_id or a_name == "Various Artists":
            return
        # Comparaison sur le nom normalisé : « Zélie » doit être reconnu dans une liste contenant « zelie »
        if a_id in excluded_ids or _norm_name(a_name) in excluded_names or a_name.lower() in excluded_names:
            graph.note_rated(a_id, source)
            return
        graph.add(a_id, a_name, source, weight * factor, kind)

    uncached_inspected = 0
    for alb in _list_albums(sp, cache, artist_id, page, cache_only):
        credits = alb.get("artists", [])
        own_release = any(a.get("id") == artist_id for a in credits)
        for a in credits:
            if own_release:
                _link(a, config.LINK_WEIGHT_SAME_RELEASE, "release")
            else:
                _link(a, config.LINK_WEIGHT_APPEARS_ON, "compilation")
        # Les singles 1 titre ont déjà leurs artistes dans `alb["artists"]` : on n'inspecte que les sorties > 1 piste,
        # en plafonnant les appels réseau non cachés à `max_album_inspections` par artiste (économie ~80 % d'appels).
        alb_id = alb.get("id")
        if not alb_id:
            continue
        tr_key = f"album_tracks:{alb_id}"
        is_cached = tr_key in cache.data
        inspectable = own_release or len(credits) > 1 or alb.get("album_type") in ("album", "single")
        wants_inspect = inspectable and alb.get("total_tracks", 2) > 1
        if not is_cached and (cache_only or not wants_inspect or uncached_inspected >= max_album_inspections):
            continue
        if not is_cached:
            uncached_inspected += 1
        tracks = cache.call(tr_key, lambda aid=alb_id: sp.album_tracks(aid, limit=20)["items"]) or []
        for tr in tracks:
            tr_artists = tr.get("artists", [])
            if any(a.get("id") == artist_id for a in tr_artists):
                for a in tr_artists:
                    _link(a, config.LINK_WEIGHT_SAME_TRACK, "featuring")


def _add_similars(
    graph: _Graph,
    pairs: list[tuple[str, float]],
    source: str,
    factor: float,
    excluded_names: set[str],
    rated_by_name: dict[str, str],
    kind: str,
    self_name: str,
) -> None:
    """Ajoute des artistes similaires (Last.fm, Deezer) sous une clé provisoire, résolue seulement s'ils arrivent en tête."""
    for sim_name, match in pairs:
        key = _norm_name(sim_name)
        if not key or key == _norm_name(self_name):
            continue
        if key in rated_by_name:
            graph.note_rated(rated_by_name[key], source)
        elif key not in excluded_names:
            graph.add(f"lfm:{key}", sim_name, source, config.LINK_WEIGHT_SAME_RELEASE * match * factor, kind)


def _fetch_artist_tracks(sp, cache, d_id: str, d_name: str, cache_only: bool = False) -> list[dict]:
    """Récupère les titres d'un artiste, solos d'abord, dans l'ordre de popularité Spotify (`sp.search`)."""
    limit = config.TRACKS_PER_ARTIST
    solo: list[dict] = []
    feats: list[dict] = []
    seen_ids: set[str] = set()

    def _add_track(tr: dict, fallback_alb: dict | None = None) -> None:
        tid = (tr or {}).get("id")
        if not tid or tid in seen_ids:
            return
        artists = tr.get("artists", [])
        if not any(a.get("id") == d_id for a in artists):
            return
        seen_ids.add(tid)
        tr_copy = dict(tr)
        if fallback_alb is not None:
            tr_copy.setdefault("album", {
                "name": fallback_alb.get("name", ""),
                "release_date": fallback_alb.get("release_date", ""),
                "images": fallback_alb.get("images", []),
            })
        (solo if len(artists) == 1 else feats).append(tr_copy)

    def _add_albums(albums: list[dict]) -> None:
        for alb in albums:
            for tr in cache.data.get(f"album_tracks:{(alb or {}).get('id')}") or []:
                _add_track(tr, alb)

    # 1. Zéro appel réseau : `tracks:{d_id}` (ordre de pertinence/popularité Spotify) d'abord, puis cache d'albums
    for tr in cache.data.get(f"tracks:{d_id}") or []:
        _add_track(tr)
    for alb_list_key in (f"own_albums:{d_id}", f"albums:{d_id}"):
        _add_albums(cache.data.get(alb_list_key) or [])
    if cache_only or len(solo) >= limit:
        return (solo + feats)[:limit]

    # 2. Un seul appel API (`sp.search`) suffit à récupérer jusqu'à 10 titres populaires (avec pochette et date)
    search_items = cache.call(
        f"tracks:{d_id}",
        lambda: sp.search(q=f'artist:"{d_name}"', type="track", limit=min(10, limit), market="FR")["tracks"]["items"],
    ) or []
    for tr in search_items:
        _add_track(tr)

    # 3. Toujours aucun solo : on va le chercher dans ses propres sorties (3 appels au maximum)
    if not solo:
        own = cache.call(
            f"own_albums:{d_id}",
            lambda: sp.artist_albums(d_id, include_groups="single,album", limit=10)["items"],
        ) or []
        own_solo = [alb for alb in own if len(alb.get("artists", [])) == 1][:2]
        for alb in own_solo:
            cache.call(f"album_tracks:{alb['id']}", lambda aid=alb["id"]: sp.album_tracks(aid, limit=20)["items"])
        _add_albums(own_solo)

    return (solo + feats)[:limit]


def _spotify_id_for_name(sp, cache, name: str) -> str | None:
    """Retrouve l'id Spotify d'un artiste Last.fm ou Deezer ; nom normalisé exigé pour éviter les homonymes."""
    res = cache.call(
        f"artist_search:{name.lower()}",
        lambda: sp.search(q=f'artist:"{name}"', type="artist", limit=3, market="FR")["artists"]["items"],
    ) or []
    target = _norm_name(name)
    for a in res:
        if _norm_name(a.get("name", "")) == target:
            return a["id"]
    return None


def load_crawl_state() -> dict:
    """État du dernier crawl : numéro (pour la rotation) et santé de Last.fm (pour l'interface)."""
    try:
        return json.loads(config.CRAWL_STATE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save_crawl_state(run: int, lastfm: LastFm) -> None:
    state = {"run": run, "lastfm_error": lastfm.failure}
    config.CRAWL_STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    config.CRAWL_STATE_FILE.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")


def _score_catalog(catalog: dict[str, dict]) -> pd.DataFrame:
    """Score collaboratif 0..1 : force du graphe * (1 + bonus fraîcheur), normalisé sur le maximum."""
    df = pd.DataFrame(catalog.values())
    raw_collab = np.log1p(df["link_score"] * df["connections"])
    years = pd.to_numeric(df["release_year"], errors="coerce").fillna(0)
    recency_boost = (
        np.where(years >= 2023, config.RECENCY_BOOST_RECENT, np.where(years >= 2020, config.RECENCY_BOOST_MID, 0.0))
        + np.clip((years - 2020) * 0.005, 0.0, 0.03)
    )
    total_raw = raw_collab * (1.0 + recency_boost)
    df["collab_score"] = (total_raw / total_raw.max()).round(4) if total_raw.max() > 0 else total_raw
    df["content_score"] = df["collab_score"]
    df["track_name_clean"] = df["track_name"].str.strip().str.lower()
    df["artists_clean"] = df["artists"].str.strip().str.lower()
    df["artist_max_popularity"] = df["popularity"]
    return df


def _carry_over(
    df: pd.DataFrame,
    previous_csv: str | Path,
    excluded_ids: set[str],
    excluded_names: set[str],
    user_track_ids: set[str],
    min_year: int,
) -> pd.DataFrame:
    """Ajoute au nouveau catalogue les titres du précédent dont l'artiste n'est ni connu ni évalué.
    Leur score baisse à chaque crawl : un nouvel artiste passe devant, un ancien finit par disparaître."""
    try:
        old = pd.read_csv(previous_csv)
    except (OSError, ValueError):
        return df
    if old.empty or not {"track_id", "track_name", "artists", "artist_ids", "collab_score"}.issubset(old.columns):
        return df
    seen = set(user_track_ids) | (set(df["track_id"]) if not df.empty else set())

    def _keep(row: pd.Series) -> bool:
        ids = {a.strip() for a in str(row["artist_ids"]).split(";")}
        names = {_norm_name(a) for a in str(row["artists"]).split(";")}
        year = pd.to_numeric(row.get("release_year"), errors="coerce")
        too_old = bool(pd.notna(year) and year < min_year)
        return not (row["track_id"] in seen or ids & excluded_ids or names & excluded_names or too_old)

    old = old[[_keep(row) for _, row in old.iterrows()]].copy()
    old["collab_score"] = (old["collab_score"].astype(float) * config.CARRY_OVER_DECAY).round(4)
    old = old[old["collab_score"] >= config.CARRY_OVER_MIN_SCORE].copy()
    if old.empty:
        return df
    old["content_score"] = old["collab_score"]
    old["track_name_clean"] = old["track_name"].astype(str).str.strip().str.lower()
    old["artists_clean"] = old["artists"].astype(str).str.strip().str.lower()
    # Langue recalculée : corrige les erreurs d'homonymes des anciens catalogues
    old["language"] = [
        _infer_scene_language(
            str(row["track_name"]),
            str(row["album_name"]) if isinstance(row.get("album_name"), str) else "",
            tags=row["tags"].split(";") if isinstance(row.get("tags"), str) else None,
        )
        for _, row in old.iterrows()
    ]
    return old.reset_index(drop=True) if df.empty else pd.concat([df, old], ignore_index=True)


def _previous_edges() -> pd.DataFrame:
    try:
        edges = pd.read_csv(config.EDGES_CSV)
    except (OSError, ValueError):
        return pd.DataFrame(columns=_EDGE_COLUMNS)
    return edges[_EDGE_COLUMNS] if set(_EDGE_COLUMNS).issubset(edges.columns) else pd.DataFrame(columns=_EDGE_COLUMNS)


def _write_edges(graph: _Graph, top: list[str], df: pd.DataFrame) -> None:
    """Arêtes des artistes présents dans le dataset final, y compris ceux conservés du crawl précédent."""
    kept_ids = {a for ids in df["artist_ids"].astype(str) for a in ids.split(";")}
    kept_names = {_norm_name(a) for names in df["artists"].astype(str) for a in names.split(";")}
    rows = [(src, graph.name[a], w) for a in top if a in kept_ids for src, w in graph.edges[a].items()]
    new_names = {_norm_name(artist) for _, artist, _ in rows}
    for src, artist, w in _previous_edges().itertuples(index=False):
        name = _norm_name(str(artist))
        if name in kept_names and name not in new_names:
            rows.append((src, artist, w))
    pd.DataFrame(rows, columns=_EDGE_COLUMNS).to_csv(config.EDGES_CSV, index=False, encoding="utf-8")


def build_custom_api_dataset(
    sp: spotipy.Spotify,
    user_tracks: list[dict],
    known_artists: set[str],
    max_seed_artists: int = config.MAX_SEED_ARTISTS,
    max_discovered_artists: int = config.MAX_DISCOVERED_ARTISTS,
    degree2: bool = True,
    min_year: int = config.DEFAULT_MIN_YEAR,
    extra_seeds: list[tuple[str, str]] | None = None,
    output_csv: str | Path = config.CUSTOM_CSV,
    progress_callback=None,
) -> pd.DataFrame:
    progress = progress_callback or (lambda p, msg: None)
    cache = ApiCache()
    lastfm = LastFm(cache)
    deezer = Deezer(cache)
    run = int(load_crawl_state().get("run", 0)) + 1
    page = run % config.ALBUM_PAGES

    disliked = feedback.disliked_artists()
    disliked_ids = {a_id for a_id, _ in disliked}
    rated_names = dict(feedback.liked_seeds() + disliked)
    rated_by_name = {_norm_name(a_name): a_id for a_id, a_name in rated_names.items()}
    known_lower = {_norm_name(a) for a in known_artists} | {_norm_name(a_name) for _, a_name in disliked}
    user_track_ids = {t["track_id"] for t in user_tracks if t.get("track_id")}

    seeds = [s for s in _seed_artists(user_tracks, max_seed_artists, rotation=run) if s[0] not in disliked_ids]
    # Artistes 👍 : graines supplémentaires de poids maximal
    base_ids = {s[0] for s in seeds}
    seeds += [(a_id, a_name, 1.0) for a_id, a_name in (extra_seeds or []) if a_id not in base_ids]
    # Une source dont tu rejettes tout pèse moins, une source qui te plaît pèse plus (0.5 = neutre)
    affinity = feedback.learned_source_affinity()
    seeds = [(a_id, a_name, w * (0.5 + affinity.get(config.norm_source(a_name), 0.5))) for a_id, a_name, w in seeds]
    seed_ids = {a_id for a_id, _, _ in seeds} | set(rated_names)
    graph = _Graph(rated_ids=set(rated_names))
    log.info("Crawl n°%d : %d graines, page %d, Last.fm=%s, degré2=%s", run, len(seeds), page, lastfm.enabled, degree2)
    rate_limited_exc: RateLimited | None = None

    # --- Degré 1 : co-crédités de tes artistes + artistes similaires (Last.fm et Deezer) ---
    for i, (a_id, a_name, w) in enumerate(seeds, 1):
        if rate_limited_exc is None:
            progress(0.35 * i / max(1, len(seeds)), f"Autour de {a_name} ({i}/{len(seeds)})")
        try:
            _crawl_artist(
                sp, cache, graph, seed_ids, known_lower, a_id, a_name, w,
                max_album_inspections=2, cache_only=rate_limited_exc is not None, page=page,
            )
        except RateLimited as exc:
            rate_limited_exc = exc
            log.warning("RateLimit atteint au Degré 1 (%s) : poursuite sur le cache.", a_name)
            _crawl_artist(sp, cache, graph, seed_ids, known_lower, a_id, a_name, w, cache_only=True)
        for kind, pairs in (("lastfm", lastfm.similar_artists(a_name)), ("deezer", deezer.similar_artists(a_name))):
            _add_similars(graph, pairs, a_name, w, known_lower, rated_by_name, kind, a_name)
        cache.save()

    # --- Degré 2 : collaborateurs et similaires des artistes de 1er degré les mieux classés ---
    if degree2:
        try:
            firsts = graph.resolve_top(config.MAX_DEGREE2_SOURCES, sp, cache, seed_ids, cache_only=rate_limited_exc is not None)
        except RateLimited as exc:
            rate_limited_exc = exc
            firsts = graph.resolve_top(config.MAX_DEGREE2_SOURCES, sp, cache, seed_ids, cache_only=True)
        for i, d_id in enumerate(firsts, 1):
            d_name = graph.name[d_id]
            if rate_limited_exc is None:
                progress(0.35 + 0.15 * i / max(1, len(firsts)), f"Plus loin, via {d_name} ({i}/{len(firsts)})")
            factor = config.DEGREE2_ATTENUATION * min(1.0, graph.score(d_id) / (2 * config.LINK_WEIGHT_SAME_TRACK))
            src_label = f"{d_name} (2e degré)"
            # N'exclut pas `firsts` pour permettre aux artistes découverts de se renforcer mutuellement
            try:
                _crawl_artist(
                    sp, cache, graph, seed_ids | {d_id}, known_lower, d_id, src_label, factor,
                    max_album_inspections=1, cache_only=rate_limited_exc is not None,
                )
            except RateLimited as exc:
                rate_limited_exc = exc
                log.warning("RateLimit atteint au Degré 2 (%s) : poursuite sur le cache.", d_name)
                _crawl_artist(sp, cache, graph, seed_ids | {d_id}, known_lower, d_id, src_label, factor, cache_only=True)
            for kind, api in (("lastfm", lastfm), ("deezer", deezer)):
                pairs = api.similar_artists(d_name, limit=10)
                _add_similars(graph, pairs, src_label, factor, known_lower, rated_by_name, kind, d_name)
            cache.save()

    # Les anciens votes n'avaient pas de contexte : on le reconstitue à partir du graphe et du cache
    contexts = {
        a_id: {"sources": sorted(graph.rated_sources.get(a_id, ())), "tags": lastfm.cached_tags(a_name)}
        for a_id, a_name in rated_names.items()
    }
    recovered = feedback.backfill_artist_votes(contexts)
    if recovered:
        log.info("Contexte reconstitué pour %d anciens votes.", recovered)

    # Collecte pondérée des tags des graines, Last.fm sinon Deezer (pour similarité cosinus IDF)
    seed_tag_vecs: list[dict[str, float]] = []
    for _, s_name, _ in seeds[:15]:
        tv = lastfm.weighted_top_tags(s_name, limit=10) or deezer.weighted_tags(s_name)
        if tv:
            seed_tag_vecs.append(tv)

    # --- Extraction des titres des artistes les mieux connectés (bascule en cache_only si 429 survient) ---
    try:
        top = graph.resolve_top(max_discovered_artists, sp, cache, seed_ids, cache_only=rate_limited_exc is not None)
    except RateLimited as exc:
        rate_limited_exc = exc
        top = graph.resolve_top(max_discovered_artists, sp, cache, seed_ids, cache_only=True)

    # Pré-chargement parallèle (3 threads) de la popularité et des styles : Last.fm, sinon Deezer
    lfm_meta: dict[str, tuple[int | None, list[str], dict[str, float]]] = {}
    if top:
        def _fetch_lfm(aid: str) -> tuple[str, int | None, list[str], dict[str, float]]:
            dn = graph.name[aid]
            pop = popularity_from_listeners(lastfm.artist_listeners(dn) or deezer.fans(dn))
            tags_info = lastfm.artist_tags_from_info(dn)
            return aid, pop, tags_info, lastfm.weighted_top_tags(dn, limit=10) or deezer.weighted_tags(dn)

        with ThreadPoolExecutor(max_workers=3) as pool:
            for aid, pop, t_info, t_top in pool.map(_fetch_lfm, top):
                lfm_meta[aid] = (pop, t_info, t_top)

    # Calcul IDF sur l'ensemble des tags observés
    all_vecs = seed_tag_vecs + [m[2] for m in lfm_meta.values() if m[2]]
    tag_df: dict[str, int] = defaultdict(int)
    for vec in all_vecs:
        for t in vec:
            tag_df[t] += 1
    n_docs = max(1, len(all_vecs))
    idf = {t: math.log((n_docs + 1) / (df_t + 1)) + 1.0 for t, df_t in tag_df.items()}

    catalog: dict[str, dict] = {}
    usable = 0  # artistes ayant au moins un titre solo, donc réellement évaluables
    for i, d_id in enumerate(top, 1):
        if usable >= config.TARGET_USABLE_ARTISTS:
            break
        d_name = graph.name[d_id]
        if rate_limited_exc is None:
            done = max(i / max(1, len(top)), usable / config.TARGET_USABLE_ARTISTS)
            progress(0.5 + 0.5 * done, f"Titres de {d_name} ({usable} artistes prêts)")
        try:
            items = _fetch_artist_tracks(sp, cache, d_id, d_name, cache_only=rate_limited_exc is not None)
        except RateLimited as exc:
            rate_limited_exc = exc
            log.warning("RateLimit atteint à l'extraction (%d/%d) : fin d'assemblage sur le cache.", i, len(top))
            items = _fetch_artist_tracks(sp, cache, d_id, d_name, cache_only=True)
        popularity, tags, w_tags = lfm_meta.get(d_id, (None, [], {}))
        tag_sim = _compute_tag_similarity(seed_tag_vecs, w_tags, idf)
        sources = sorted(graph.edges[d_id], key=graph.edges[d_id].get, reverse=True)
        tag_names = list(w_tags.keys())[:4] if w_tags else tags
        tag_prefix = f"[{' / '.join(tag_names[:2])}] " if tag_names else ""
        why = ", ".join(f"{s} ({'/'.join(sorted(graph.kinds[d_id][s]))})" for s in sources[:4])
        has_solo = False
        for tr in items:
            if not tr or not tr.get("id") or tr["id"] in user_track_ids or tr["id"] in catalog:
                continue
            artists = tr.get("artists", [])
            if not any(a.get("id") == d_id for a in artists):
                continue
            if any(a.get("id") in disliked_ids or _norm_name(a.get("name", "")) in known_lower for a in artists):
                continue
            if _RE_VERSION.search(tr.get("name", "")):
                continue
            album = tr.get("album", {}) or {}
            date = album.get("release_date", "") or ""
            year = int(date[:4]) if date[:4].isdigit() else None
            if year is not None and year < min_year:
                continue
            has_solo = has_solo or len(artists) == 1
            catalog[tr["id"]] = {
                "track_id": tr["id"],
                "track_name": tr["name"],
                "artists": ";".join(a["name"] for a in artists if a.get("name")),
                "artist_ids": ";".join(a["id"] for a in artists if a.get("id")),
                "target_artist_id": d_id,
                "target_artist": d_name,
                "album_name": album.get("name", ""),
                "image": _pick_image_url(album.get("images")),
                "release_year": year,
                "explicit": bool(tr.get("explicit", False)),
                "language": _infer_scene_language(tr["name"], album.get("name", ""), tags=tag_names),
                "popularity": popularity if popularity is not None else np.nan,
                "connections": graph.connections(d_id),
                "link_score": graph.score(d_id),
                "sources": ";".join(sources),
                "tags": ";".join(tag_names),
                "tag_similarity": tag_sim if tag_sim is not None else np.nan,
                "track_genre": f"{tag_prefix}Via: " + ", ".join(sources[:3]),
                "why": f"{graph.connections(d_id)} connexion(s) : {why}",
            }
        usable += has_solo

    fresh = _score_catalog(catalog) if catalog else pd.DataFrame()
    df = _carry_over(fresh, output_csv, set(rated_names), known_lower, user_track_ids, min_year)
    _save_crawl_state(run, lastfm)
    cache.save()
    if df.empty:
        if rate_limited_exc is not None:
            raise rate_limited_exc
        return pd.DataFrame()

    df = df.sort_values("collab_score", ascending=False, kind="mergesort")
    df = df.drop_duplicates(["track_name_clean", "artists_clean"]).reset_index(drop=True)
    Path(output_csv).parent.mkdir(parents=True, exist_ok=True)
    df.to_csv(output_csv, index=False, encoding="utf-8")
    _write_edges(graph, top, df)
    log.info(
        "Dataset écrit : %d titres (%d nouveaux, %d artistes avec solo), %d échecs API",
        len(df), len(fresh), usable, cache.failures,
    )
    if rate_limited_exc is not None:
        raise rate_limited_exc
    return df


if __name__ == "__main__":
    import sys

    from spotmatt.spotify_client import (
        get_known_artists,
        get_spotify_client,
        get_user_top_tracks,
    )

    sys.stdout.reconfigure(encoding="utf-8")
    sp = get_spotify_client()
    tracks = get_user_top_tracks(sp, limit_per_range=50, include_medium_term=True, saved_tracks_limit=100)
    known = get_known_artists(sp, top_tracks=tracks)
    out = build_custom_api_dataset(sp, tracks, known, progress_callback=lambda p, m: print(f"[{int(p * 100):3d}%] {m}"))
    print(f"\n{len(out)} titres | artistes: {out['artists'].nunique()}")
    print(out[["track_name", "artists", "release_year", "connections", "collab_score", "why"]].head(25).to_string())
