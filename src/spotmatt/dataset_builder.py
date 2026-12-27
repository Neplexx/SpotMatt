"""Crawler du graphe collaboratif Spotify -> data/custom_api_dataset.csv.

Idée : un artiste est proche de toi s'il apparaît avec TES artistes (featuring > même sortie > compilation),
et d'autant plus s'il est relié à PLUSIEURS d'entre eux. Aucune donnée audio ni popularité n'est inventée :
ce que l'API ne fournit pas reste vide (NaN).
"""
import math
import re
from collections import defaultdict
from pathlib import Path

import numpy as np
import pandas as pd
import spotipy

from spotmatt import config, feedback
from spotmatt.api_cache import ApiCache, RateLimited, log
from spotmatt.data_loader import _detect_language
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


_NON_LATIN = {"Japonais 🇯🇵", "Coréen 🇰🇷", "Chinois 🇨🇳", "Russe / Slave 🇷🇺", "Arabe / Persan 🌍", "Indien 🇮🇳"}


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
    Retourne « Indéterminée » si aucun indice fiable n'est présent."""
    combined = f"{track_name} {album_name}"
    detected = _detect_language(combined, genre="", lang_genre_override=None, instrumentalness=0.0)
    if detected in _NON_LATIN:
        return detected
    if tags:
        joined_tags = " ".join(tags).lower()
        if any(k in joined_tags for k in ("french", "francais", "français", "france", "rap francais", "chanson")):
            return "Français 🇫🇷"
        if any(k in joined_tags for k in ("japanese", "j-pop", "j-rock")):
            return "Japonais 🇯🇵"
        if any(k in joined_tags for k in ("korean", "k-pop")):
            return "Coréen 🇰🇷"
        if "russian" in joined_tags:
            return "Russe / Slave 🇷🇺"
        if any(k in joined_tags for k in ("arabic", "persian")):
            return "Arabe / Persan 🌍"
        if any(k in joined_tags for k in ("indian", "bollywood", "hindi")):
            return "Indien 🇮🇳"
        if any(k in joined_tags for k in ("chinese", "mandopop", "cantopop", "c-pop")):
            return "Chinois 🇨🇳"
        if any(
            k in joined_tags
            for k in ("english", "uk", "usa", "american", "british", "spanish", "latin", "italian", "german")
        ):
            return "Anglais / International 🇬🇧"
    if re.search(r"[éèêëàâùûîïôœæçÉÈÊËÀÂÙÛÎÏÔŒÆÇ]", combined) or _RE_FRENCH_TITLE.search(combined):
        return "Français 🇫🇷"
    return "Anglais / International 🇬🇧" if _RE_ENGLISH_TITLE.search(combined) else "Indéterminée"


def _seed_artists(user_tracks: list[dict], limit: int) -> list[tuple[str, str, float]]:
    """Tes artistes classés par importance : (id, nom, poids normalisé 0..1)."""
    weights: dict[str, float] = defaultdict(float)
    names: dict[str, str] = {}
    for t in user_tracks:
        ranges = t.get("time_ranges", [])
        w = 1.0 + 2.5 * ("short_term" in ranges) + 1.5 * ("medium_term" in ranges) + 1.0 * ("long_term" in ranges)
        for a_id, a_name in zip(t.get("artist_ids", []), t.get("artist_list", [])):
            if a_id:
                weights[a_id] += w
                names[a_id] = a_name
    ranked = sorted(weights.items(), key=lambda x: x[1], reverse=True)[:limit]
    top = ranked[0][1] if ranked else 1.0
    return [(a_id, names[a_id], w / top) for a_id, w in ranked]


class _Graph:
    """Liens source -> artiste découvert, avec un poids par source (plafonné) pour éviter qu'une seule
    collaboration très prolifique ne domine."""

    CAP = 2 * config.LINK_WEIGHT_SAME_TRACK

    def __init__(self):
        self.name: dict[str, str] = {}
        self.edges: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
        self.kinds: dict[str, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
        self.by_lower: dict[str, str] = {}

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
                self.name[real_id] = cand_name
                self.by_lower[cand_name.strip().lower()] = real_id
                self._merge_into(cand_id, real_id)
                cand_id = real_id
            if cand_id not in excluded_ids and cand_id not in seen:
                seen.add(cand_id)
                resolved.append(cand_id)
        return resolved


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
):
    """Ajoute au graphe les co-crédités de `artist_id` avec un budget d'appels strict (`max_album_inspections` albums non cachés max)."""
    alb_key = f"albums:{artist_id}"
    if cache_only:
        albums = cache.data.get(alb_key) or cache.data.get(f"own_albums:{artist_id}") or []
    else:
        # Spotify Dev Mode impose limit <= 10 sur artist_albums (limit=20 renvoie HTTP 400 Invalid limit)
        albums = cache.call(
            alb_key,
            lambda: sp.artist_albums(artist_id, include_groups="single,album,appears_on", limit=10)["items"],
        ) or []
    uncached_inspected = 0
    for alb in albums:
        credits = alb.get("artists", [])
        own_release = any(a.get("id") == artist_id for a in credits)
        for a in credits:
            a_id, a_name = a.get("id"), a.get("name", "")
            if not a_id or a_id in excluded_ids or a_name.lower() in excluded_names or a_name == "Various Artists":
                continue
            w = config.LINK_WEIGHT_SAME_RELEASE if own_release else config.LINK_WEIGHT_APPEARS_ON
            graph.add(a_id, a_name, source, w * factor, "release" if own_release else "compilation")
        # Les singles 1 titre ont déjà leurs artistes dans `alb["artists"]` : on n'inspecte que les sorties > 1 piste,
        # en plafonnant les appels réseau non cachés à `max_album_inspections` par artiste (économie ~80 % d'appels).
        alb_id = alb.get("id")
        if not alb_id:
            continue
        tr_key = f"album_tracks:{alb_id}"
        is_cached = tr_key in cache.data
        wants_inspect = (own_release or len(credits) > 1 or alb.get("album_type") in ("album", "single")) and alb.get("total_tracks", 2) > 1
        if not is_cached and (cache_only or not wants_inspect or uncached_inspected >= max_album_inspections):
            continue
        if not is_cached:
            uncached_inspected += 1
        tracks = cache.call(
            tr_key,
            lambda aid=alb_id: sp.album_tracks(aid, limit=20)["items"],
        ) or []
        for tr in tracks:
            tr_artists = tr.get("artists", [])
            if not any(a.get("id") == artist_id for a in tr_artists):
                continue
            for a in tr_artists:
                a_id, a_name = a.get("id"), a.get("name", "")
                if a_id and a_id not in excluded_ids and a_name.lower() not in excluded_names:
                    graph.add(a_id, a_name, source, config.LINK_WEIGHT_SAME_TRACK * factor, "featuring")


def _fetch_artist_tracks(sp, cache, d_id: str, d_name: str, cache_only: bool = False) -> list[dict]:
    """Récupère les titres d'un artiste en privilégiant ses titres solo et l'ordre de popularité Spotify (`sp.search`)."""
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
        if len(artists) == 1:
            solo.append(tr_copy)
        else:
            feats.append(tr_copy)

    # 1. Zéro appel réseau : `tracks:{d_id}` (ordre de pertinence/popularité Spotify) d'abord, puis cache d'albums
    if f"tracks:{d_id}" in cache.data:
        for tr in cache.data.get(f"tracks:{d_id}") or []:
            _add_track(tr)
            if len(solo) >= config.TRACKS_PER_ARTIST:
                return solo[:config.TRACKS_PER_ARTIST]

    for alb_list_key in (f"own_albums:{d_id}", f"albums:{d_id}"):
        for alb in cache.data.get(alb_list_key) or []:
            alb_id = (alb or {}).get("id")
            if not alb_id:
                continue
            for tr in cache.data.get(f"album_tracks:{alb_id}") or []:
                _add_track(tr, alb)
                if len(solo) >= config.TRACKS_PER_ARTIST:
                    return solo[:config.TRACKS_PER_ARTIST]

    combined = solo + feats
    if cache_only or f"tracks:{d_id}" in cache.data or len(solo) >= config.TRACKS_PER_ARTIST:
        return combined[:config.TRACKS_PER_ARTIST]

    # 2. Un seul appel API (`sp.search`) suffit à récupérer jusqu'à 10 titres populaires (avec pochette et date)
    search_items = cache.call(
        f"tracks:{d_id}",
        lambda: sp.search(q=f'artist:"{d_name}"', type="track", limit=min(10, config.TRACKS_PER_ARTIST), market="FR")["tracks"]["items"],
    ) or []
    for tr in search_items:
        _add_track(tr)

    return (solo + feats)[:config.TRACKS_PER_ARTIST]


def _spotify_id_for_name(sp, cache, name: str) -> str | None:
    """Retrouve l'id Spotify d'un artiste Last.fm ; nom normalisé exigé pour éviter les homonymes."""
    res = cache.call(
        f"artist_search:{name.lower()}",
        lambda: sp.search(q=f'artist:"{name}"', type="artist", limit=3, market="FR")["artists"]["items"],
    ) or []
    target = _norm_name(name)
    for a in res:
        if _norm_name(a.get("name", "")) == target:
            return a["id"]
    return None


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
    disliked = feedback.disliked_artists()
    disliked_ids = {a_id for a_id, _ in disliked}
    known_lower = {_norm_name(a) for a in known_artists} | {_norm_name(a_name) for _, a_name in disliked}
    user_track_ids = {t["track_id"] for t in user_tracks if t.get("track_id")}
    seeds = _seed_artists(user_tracks, max_seed_artists)
    # Artistes 👍 : graines supplémentaires de poids maximal
    seeds += [(a_id, a_name, 1.0) for a_id, a_name in (extra_seeds or []) if a_id not in {s[0] for s in seeds}]
    seed_ids = {a_id for a_id, _, _ in seeds} | disliked_ids
    graph = _Graph()
    log.info("Crawl : %d graines, Last.fm=%s, degré2=%s", len(seeds), lastfm.enabled, degree2)
    rate_limited_exc: RateLimited | None = None

    # --- Degré 1 : co-crédités de tes artistes (+ similaires Last.fm si clé) ---
    for i, (a_id, a_name, w) in enumerate(seeds, 1):
        if rate_limited_exc is None:
            progress(0.35 * i / max(1, len(seeds)), f"Degré 1 ({i}/{len(seeds)}) : {a_name}")
        try:
            _crawl_artist(
                sp, cache, graph, seed_ids, known_lower, a_id, a_name, w,
                max_album_inspections=2, cache_only=rate_limited_exc is not None,
            )
        except RateLimited as exc:
            rate_limited_exc = exc
            log.warning("RateLimit atteint au Degré 1 (%s) : poursuite sur le cache.", a_name)
            _crawl_artist(sp, cache, graph, seed_ids, known_lower, a_id, a_name, w, cache_only=True)
        for sim_name, match in lastfm.similar_artists(a_name):
            sim_lower = sim_name.strip().lower()
            if sim_lower and sim_lower not in known_lower:
                # Clé provisoire `lfm:...` résolue uniquement si l'artiste atteint le top (économise ~90 % d'appels search)
                graph.add(f"lfm:{sim_lower}", sim_name, a_name, config.LINK_WEIGHT_SAME_RELEASE * match * w, "lastfm")
        cache.save()

    # --- Degré 2 : collaborateurs (et similaires Last.fm) des artistes de 1er degré les mieux classés ---
    if degree2:
        try:
            firsts = graph.resolve_top(config.MAX_DEGREE2_SOURCES, sp, cache, seed_ids, cache_only=rate_limited_exc is not None)
        except RateLimited as exc:
            rate_limited_exc = exc
            firsts = graph.resolve_top(config.MAX_DEGREE2_SOURCES, sp, cache, seed_ids, cache_only=True)
        for i, d_id in enumerate(firsts, 1):
            d_name = graph.name[d_id]
            if rate_limited_exc is None:
                progress(0.35 + 0.15 * i / max(1, len(firsts)), f"Degré 2 ({i}/{len(firsts)}) : {d_name}")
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
            for sim_name, match in lastfm.similar_artists(d_name, limit=10):
                sim_lower = sim_name.strip().lower()
                if sim_lower and sim_lower not in known_lower and sim_lower != d_name.strip().lower():
                    graph.add(f"lfm:{sim_lower}", sim_name, src_label, config.LINK_WEIGHT_SAME_RELEASE * match * factor, "lastfm")
            cache.save()

    # Collecte pondérée des tags Last.fm des graines (pour similarité cosinus IDF)
    seed_tag_vecs: list[dict[str, float]] = []
    if lastfm.enabled:
        for _, s_name, _ in seeds[:15]:
            tv = lastfm.weighted_top_tags(s_name, limit=10)
            if tv:
                seed_tag_vecs.append(tv)

    # --- Extraction des titres des artistes les mieux connectés (bascule en cache_only si 429 survient) ---
    try:
        top = graph.resolve_top(max_discovered_artists, sp, cache, seed_ids, cache_only=rate_limited_exc is not None)
    except RateLimited as exc:
        rate_limited_exc = exc
        top = graph.resolve_top(max_discovered_artists, sp, cache, seed_ids, cache_only=True)

    # Pré-chargement parallèle (3 threads) des métadonnées Last.fm pour accélérer le crawl
    lfm_meta: dict[str, tuple[int | None, list[str], dict[str, float]]] = {}
    if lastfm.enabled and top:
        from concurrent.futures import ThreadPoolExecutor

        def _fetch_lfm(aid: str) -> tuple[str, int | None, list[str], dict[str, float]]:
            dn = graph.name[aid]
            pop = popularity_from_listeners(lastfm.artist_listeners(dn))
            t_info = lastfm.artist_tags_from_info(dn)
            t_top = lastfm.weighted_top_tags(dn, limit=10)
            return aid, pop, t_info, t_top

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
    for i, d_id in enumerate(top, 1):
        d_name = graph.name[d_id]
        if rate_limited_exc is None:
            progress(0.5 + 0.5 * i / max(1, len(top)), f"Titres de {d_name} ({graph.connections(d_id)} connexions)")
        try:
            items = _fetch_artist_tracks(sp, cache, d_id, d_name, cache_only=rate_limited_exc is not None)
        except RateLimited as exc:
            rate_limited_exc = exc
            log.warning("RateLimit atteint à l'extraction (%d/%d) : fin d'assemblage sur le cache.", i, len(top))
            items = _fetch_artist_tracks(sp, cache, d_id, d_name, cache_only=True)
        popularity, tags, w_tags = lfm_meta.get(d_id, (None, [], {}))
        if not tags and not w_tags and lastfm.enabled:
            popularity = popularity_from_listeners(lastfm.artist_listeners(d_name))
            tags = lastfm.artist_tags_from_info(d_name)
        tag_sim = _compute_tag_similarity(seed_tag_vecs, w_tags, idf)
        sources = sorted(graph.edges[d_id], key=graph.edges[d_id].get, reverse=True)
        tag_names = list(w_tags.keys())[:4] if w_tags else tags
        tag_prefix = f"[{' / '.join(tag_names[:2])}] " if tag_names else ""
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
            catalog[tr["id"]] = {
                "track_id": tr["id"],
                "track_name": tr["name"],
                "artists": ";".join(a["name"] for a in artists if a.get("name")),
                "artist_ids": ";".join(a["id"] for a in artists if a.get("id")),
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
                "why": f"{graph.connections(d_id)} connexion(s) : " + ", ".join(
                    f"{s} ({'/'.join(sorted(graph.kinds[d_id][s]))})" for s in sources[:4]),
            }

    if not catalog:
        if rate_limited_exc is not None:
            raise rate_limited_exc
        return pd.DataFrame()

    df = pd.DataFrame(catalog.values())
    # Score collaboratif 0..1 sans saturation au plafond :
    # combine force du graphe * (1 + bonus fraîcheur progressif) puis normalise sur le max.
    # Aucun bonus feat afin de ne pas écarter les titres solo lors de l'évaluation d'un artiste.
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
    df = (df.sort_values("collab_score", ascending=False, kind="mergesort")
            .drop_duplicates(["track_name_clean", "artists_clean"]).reset_index(drop=True))
    Path(output_csv).parent.mkdir(parents=True, exist_ok=True)
    df.to_csv(output_csv, index=False, encoding="utf-8")
    # Arêtes du graphe (pour la visualisation) : uniquement les artistes présents dans le dataset final
    kept = {a for ids in df["artist_ids"] for a in ids.split(";")}
    pd.DataFrame(
        [(src, graph.name[a], w) for a in top if a in kept for src, w in graph.edges[a].items()],
        columns=["source", "artist", "weight"],
    ).to_csv(config.EDGES_CSV, index=False, encoding="utf-8")
    cache.save()
    log.info("Dataset écrit : %d titres, %d échecs API", len(df), cache.failures)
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
    out = build_custom_api_dataset(sp, tracks, known,
                                   progress_callback=lambda p, m: print(f"[{int(p * 100):3d}%] {m}"))
    print(f"\n{len(out)} titres | artistes: {out['artists'].nunique()}")
    print(out[["track_name", "artists", "release_year", "connections", "collab_score", "why"]].head(25).to_string())
