"""Boucle de feedback (👍/👎) et historique des playlists générées, stockés en local."""
import hashlib
import json
import os
import re
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime

import pandas as pd

from spotmatt import config

_lock = threading.RLock()

LIFT_STRENGTH = 3.0  # nombre de votes « virtuels » : plus c'est haut, plus l'apprentissage est prudent


def _default_state() -> dict:
    return {
        "version": 2,
        "liked": {},
        "disliked": {},
        "liked_tracks": {},
        "disliked_tracks": {},
        "artist_votes": {},  # artist_id -> {sources, tags, ts} : contexte du vote, conservé entre les crawls
        "snoozed": {},  # artist_id -> {until, ts} : « Plus tard »
        "shown_at": {},
        "history": [],
        "updated_at": {},
        "removed": {},
    }


def _load() -> dict:
    with _lock:
        state = _default_state()
        if config.FEEDBACK_FILE.exists():
            state.update(json.loads(config.FEEDBACK_FILE.read_text(encoding="utf-8")))
        return state


def _save(state: dict) -> None:
    with _lock:
        config.FEEDBACK_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = config.FEEDBACK_FILE.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(config.FEEDBACK_FILE)


def record_verdict(
    artist_id: str,
    artist_name: str,
    liked: bool,
    sources: list[str] | None = None,
    tags: list[str] | None = None,
) -> None:
    """👍 : l'artiste devient une graine du crawler. 👎 : il est banni des résultats.
    `sources` et `tags` mémorisent POURQUOI il était proposé : c'est ce qui permet d'apprendre."""
    with _lock:
        state = _load()
        now = int(time.time() * 1000)
        state["liked" if liked else "disliked"][artist_id] = artist_name
        state["disliked" if liked else "liked"].pop(artist_id, None)
        if sources or tags:
            state["artist_votes"][artist_id] = {"sources": sources or [], "tags": tags or [], "ts": now}
        state["updated_at"][artist_id] = now
        state["removed"].pop(artist_id, None)
        _save(state)


def backfill_artist_votes(contexts: dict[str, dict]) -> int:
    """Complète les anciens votes d'artistes enregistrés sans contexte ({id: {sources, tags}})."""
    with _lock:
        state = _load()
        added = 0
        for aid, ctx in contexts.items():
            if aid not in state["liked"] and aid not in state["disliked"]:
                continue
            if aid in state["artist_votes"] or not (ctx.get("sources") or ctx.get("tags")):
                continue
            # ts=0 : un vrai vote, daté, sera toujours prioritaire à la fusion
            state["artist_votes"][aid] = {
                "sources": list(ctx.get("sources") or []),
                "tags": list(ctx.get("tags") or []),
                "ts": 0,
            }
            added += 1
        if added:
            _save(state)
        return added


def remove_verdict(artist_id: str) -> None:
    """Annule l'évaluation (👍 ou 👎) d'un artiste pour le remettre dans les recommandations."""
    with _lock:
        state = _load()
        now = int(time.time() * 1000)
        state["liked"].pop(artist_id, None)
        state["disliked"].pop(artist_id, None)
        state["artist_votes"].pop(artist_id, None)
        state["removed"][artist_id] = now
        state["updated_at"][artist_id] = now
        _save(state)


def record_track_verdict(
    track_id: str,
    liked: bool,
    artist_ids: list[str] | None = None,
    sources: list[str] | None = None,
    tags: list[str] | None = None,
) -> None:
    """Avis au niveau du titre (v2) :
    - 👍 titre : renforce ses sources & tags et garde l'artiste disponible.
    - 👎 titre : masque ce titre et pénalise légèrement ses sources (sans bannir l'artiste)."""
    with _lock:
        state = _load()
        entry = {
            "artist_ids": artist_ids or [],
            "sources": sources or [],
            "tags": tags or [],
            "ts": int(time.time() * 1000),
        }
        state["liked_tracks" if liked else "disliked_tracks"][track_id] = entry
        state["disliked_tracks" if liked else "liked_tracks"].pop(track_id, None)
        _save(state)


def mark_tracks_shown(track_ids: list[str]) -> None:
    """Enregistre la date d'exposition des titres pour la pénalité décroissante sur 14 jours."""
    if not track_ids:
        return
    with _lock:
        state = _load()
        now = int(time.time() * 1000)
        state["shown_at"].update({tid: now for tid in track_ids if tid})
        _save(state)


def record_playlist(track_ids: list[str]) -> None:
    with _lock:
        state = _load()
        state["history"].append({"date": datetime.now().isoformat(timespec="seconds"), "track_ids": track_ids})
        _save(state)


def liked_seeds() -> list[tuple[str, str]]:
    return list(_load()["liked"].items())


def disliked_artists() -> list[tuple[str, str]]:
    return list(_load()["disliked"].items())


def _extract_sources(row: pd.Series) -> list[str]:
    raw_src = row.get("sources")
    if isinstance(raw_src, str) and raw_src.strip():
        return [config.norm_source(s) for s in raw_src.split(";") if s.strip()]
    return []


def _extract_tags(row: pd.Series) -> list[str]:
    raw_tags = row.get("tags")
    if isinstance(raw_tags, str):
        return sorted({config.norm_name(t) for t in raw_tags.split(";")} - {""})
    return []


def _vote_counts(state: dict) -> tuple[dict[str, int], dict[str, int], dict[str, int], dict[str, int], float]:
    """Compte les 👍/👎 (artistes et titres) par source et par style.
    Retourne (sources 👍, sources 👎, styles 👍, styles 👎, taux global de 👍 lissé)."""
    src_l: dict[str, int] = {}
    src_d: dict[str, int] = {}
    tag_l: dict[str, int] = {}
    tag_d: dict[str, int] = {}
    liked, disliked = state["liked"], state["disliked"]
    liked_tracks, disliked_tracks = state["liked_tracks"], state["disliked_tracks"]

    entries = [(e, True) for e in liked_tracks.values()] + [(e, False) for e in disliked_tracks.values()]
    entries += [(e, aid in liked) for aid, e in state["artist_votes"].items() if aid in liked or aid in disliked]
    for entry, is_like in entries:
        if not isinstance(entry, dict):
            continue
        src_map, tag_map = (src_l, tag_l) if is_like else (src_d, tag_d)
        for s in {config.norm_source(x) for x in entry.get("sources") or []} - {""}:
            src_map[s] = src_map.get(s, 0) + 1
        for t in {config.norm_name(x) for x in entry.get("tags") or []} - {""}:
            tag_map[t] = tag_map.get(t, 0) + 1

    n_likes = len(liked) + len(liked_tracks)
    n_total = n_likes + len(disliked) + len(disliked_tracks)
    return src_l, src_d, tag_l, tag_d, (n_likes + 1) / (n_total + 2)


def _lift(likes: int, dislikes: int, prior: float) -> float:
    """Affinité 0..1 relative à ton taux moyen de 👍 : 0.5 = dans ta moyenne, ou inconnu.
    Sans cette comparaison, un style que tu notes souvent serait toujours jugé pire qu'un style inconnu."""
    rate = (likes + LIFT_STRENGTH * prior) / (likes + dislikes + LIFT_STRENGTH)
    return rate / (rate + prior)


def learned_source_affinity() -> dict[str, float]:
    """Affinité apprise de chaque source (0..1), utilisée par le crawler pour pondérer ses graines."""
    src_l, src_d, _, _, prior = _vote_counts(_load())
    return {s: _lift(src_l.get(s, 0), src_d.get(s, 0), prior) for s in set(src_l) | set(src_d)}


def apply_feedback(df: pd.DataFrame, edges_df: pd.DataFrame | None = None) -> pd.DataFrame:
    """Retire les artistes évalués ou reportés, les titres 👎 et exportés,
    puis calcule l'affinité apprise (sources et styles, voir `_lift`) et ajuste le score."""
    if df.empty:
        return df
    state = _load()
    now_ms = time.time() * 1000
    hidden_ids = set(state["disliked"]) | set(state["liked"])
    hidden_ids |= {a for a, s in state["snoozed"].items() if isinstance(s, dict) and float(s.get("until", 0)) > now_ms}
    seen_tracks = {
        t
        for h in state["history"]
        if isinstance(h, dict)
        for t in h.get("track_ids", [])
    } | set(state["disliked_tracks"])
    has_hidden_artist = df["artist_ids"].fillna("").astype(str).apply(
        lambda s: any(a.strip() in hidden_ids for a in s.split(";") if a.strip())
    )
    out = df[~df["track_id"].isin(seen_tracks) & ~has_hidden_artist].reset_index(drop=True)

    if out.empty or "collab_score" not in out.columns:
        return out

    liked_names = {config.norm_name(n) for n in state["liked"].values() if n and str(n).strip()}
    disliked_names = {config.norm_name(n) for n in state["disliked"].values() if n and str(n).strip()}
    shown_at = state["shown_at"]

    # Compteurs par source et par style (artistes + titres)
    src_likes, src_dislikes, tag_likes, tag_dislikes, prior = _vote_counts(state)
    # Artistes 👎 dont le contexte est déjà compté : ne pas les recompter via les arêtes
    with_context = {config.norm_name(state["disliked"][a]) for a in state["artist_votes"] if a in state["disliked"]}

    # Chargement des arêtes du graphe (prioritaire sur la regex `why`)
    edges_map: dict[str, set[str]] = {}
    if edges_df is None and config.EDGES_CSV.exists():
        try:
            edges_df = pd.read_csv(config.EDGES_CSV)
        except (OSError, ValueError, pd.errors.ParserError, pd.errors.EmptyDataError):
            edges_df = None

    boosted_sources = set(liked_names)
    if edges_df is not None and not edges_df.empty and {"source", "artist"}.issubset(edges_df.columns):
        for s_raw, a_raw in zip(edges_df["source"], edges_df["artist"]):
            sn = config.norm_source(s_raw)
            an = config.norm_name(a_raw)
            if sn and an:
                edges_map.setdefault(an, set()).add(sn)
                if an in liked_names:
                    boosted_sources.add(sn)
                if an in disliked_names and an not in with_context:
                    src_dislikes[sn] = src_dislikes.get(sn, 0) + 1
    boosted_sources -= disliked_names

    decay_window_ms = 14 * 86400 * 1000
    affinities: list[float] = []
    penalties: list[float] = []
    multipliers: list[float] = []

    def _word_match(name: str, text: str) -> bool:
        return bool(re.search(rf"(?:^|[^\w]){re.escape(name)}(?:$|[^\w])", text))

    for _, row in out.iterrows():
        # Sources directes (colonne `sources` ou `edges_map`)
        track_sources = _extract_sources(row)
        if not track_sources and edges_map and "artists" in row:
            for a_raw in str(row.get("artists", "")).split(";"):
                track_sources.extend(edges_map.get(config.norm_name(a_raw), ()))
        src_set = set(track_sources)

        # Contexte texte uniquement en repli si la colonne `sources` est absente (compatibilité anciens CSV)
        context_text = "" if src_set else config.norm_name(f"{row.get('why', '')} {row.get('track_genre', '')}")

        # Affinité apprise (0..1, neutre = 0.5) : sources, puis styles s'ils sont connus
        aff = 0.5
        if src_set:
            lifts = [_lift(src_likes.get(s, 0), src_dislikes.get(s, 0), prior) for s in sorted(src_set)]
            aff = sum(lifts) / len(lifts)
        track_tags = _extract_tags(row)
        if track_tags:
            lifts = [_lift(tag_likes.get(t, 0), tag_dislikes.get(t, 0), prior) for t in track_tags]
            aff = 0.6 * aff + 0.4 * sum(lifts) / len(lifts)
        affinities.append(round(aff, 4))

        # Multiplicateur temps réel (compatibilité branches 👍/👎)
        mult = 1.0
        for d_name in disliked_names:
            if d_name in src_set or (context_text and _word_match(d_name, context_text)):
                mult *= 0.70
        for b_src in boosted_sources:
            if b_src in src_set or (context_text and _word_match(b_src, context_text)):
                mult *= 1.12
        multipliers.append(mult)

        # Pénalité d'exposition décroissante sur 14 jours
        ts = shown_at.get(str(row.get("track_id", "")))
        if ts and (now_ms - float(ts)) < decay_window_ms:
            age_frac = max(0.0, float(now_ms - float(ts)) / decay_window_ms)
            penalties.append(round(0.25 * (1.0 - age_frac), 4))
        else:
            penalties.append(0.0)

    out["affinity_score"] = affinities
    out["exposure_penalty"] = penalties
    # Sans plafonnement à 1.0 avant tri final
    adjusted = out["collab_score"].astype(float) * pd.Series(multipliers, index=out.index)
    out["collab_score"] = adjusted.clip(lower=0.0).round(4)
    if "content_score" in out.columns:
        out["content_score"] = out["collab_score"]
    return out


def _merge_by_ts(loc_map: dict, rem_map: dict) -> dict:
    """Fusionne deux dictionnaires d'entrées datées : la plus récente gagne, le local en cas d'égalité."""
    out: dict = {}
    for key in set(loc_map) | set(rem_map):
        lv, rv = loc_map.get(key), rem_map.get(key)
        if isinstance(lv, dict) and isinstance(rv, dict):
            out[key] = lv if float(lv.get("ts", 0)) >= float(rv.get("ts", 0)) else rv
        else:
            out[key] = lv or rv
    return out


def merge_feedback(incoming: dict) -> dict:
    """Fusionne un état de feedback distant (Gist / PWA) avec l'état local par horodatage."""
    with _lock:
        state = _load()
        remote = {**_default_state(), **{k: v for k, v in incoming.items() if v}}
        loc_liked, loc_disliked = state["liked"], state["disliked"]
        loc_removed, loc_updated = state["removed"], state["updated_at"]
        rem_liked, rem_disliked = remote["liked"], remote["disliked"]
        rem_removed, rem_updated = remote["removed"], remote["updated_at"]

        liked: dict[str, str] = {}
        disliked: dict[str, str] = {}
        removed: dict[str, int] = {}
        updated_at: dict[str, int] = {}

        all_ids = (
            set(loc_liked)
            | set(loc_disliked)
            | set(loc_removed)
            | set(rem_liked)
            | set(rem_disliked)
            | set(rem_removed)
        )
        for aid in all_ids:
            loc_has = aid in loc_liked or aid in loc_disliked or aid in loc_removed
            rem_has = aid in rem_liked or aid in rem_disliked or aid in rem_removed
            t_loc = loc_updated.get(aid, loc_removed.get(aid, 0))
            t_rem = rem_updated.get(aid, rem_removed.get(aid, 0))

            use_local = loc_has and (not rem_has or t_loc >= t_rem)
            if use_local:
                if aid in loc_liked:
                    liked[aid] = loc_liked[aid]
                elif aid in loc_disliked:
                    disliked[aid] = loc_disliked[aid]
                else:
                    removed[aid] = loc_removed[aid]
                if aid in loc_updated or t_loc > 0:
                    updated_at[aid] = t_loc
            else:
                if aid in rem_liked:
                    liked[aid] = rem_liked[aid]
                elif aid in rem_disliked:
                    disliked[aid] = rem_disliked[aid]
                else:
                    removed[aid] = rem_removed[aid]
                if aid in rem_updated or t_rem > 0:
                    updated_at[aid] = t_rem

        seen = set()
        history = []
        for h in remote["history"] + state["history"]:
            if isinstance(h, dict):
                key = json.dumps(h, sort_keys=True)
                if key not in seen:
                    seen.add(key)
                    history.append(h)
            else:
                history.append(h)

        liked_tracks = _merge_by_ts(state["liked_tracks"], remote["liked_tracks"])
        disliked_tracks = _merge_by_ts(state["disliked_tracks"], remote["disliked_tracks"])
        # Si un même track_id est dans les deux, le plus récent gagne
        for tid in set(liked_tracks) & set(disliked_tracks):
            if float(liked_tracks[tid].get("ts", 0)) >= float(disliked_tracks[tid].get("ts", 0)):
                disliked_tracks.pop(tid, None)
            else:
                liked_tracks.pop(tid, None)

        # Le contexte d'un vote n'a de sens que si le vote existe encore
        votes = _merge_by_ts(state["artist_votes"], remote["artist_votes"])
        artist_votes = {aid: v for aid, v in votes.items() if aid in liked or aid in disliked}

        shown_at: dict[str, int] = {}
        loc_shown, rem_shown = state["shown_at"], remote["shown_at"]
        for tid in set(loc_shown) | set(rem_shown):
            shown_at[tid] = int(max(float(loc_shown.get(tid, 0)), float(rem_shown.get(tid, 0))))

        merged = {
            "version": 2,
            "liked": liked,
            "disliked": disliked,
            "liked_tracks": liked_tracks,
            "disliked_tracks": disliked_tracks,
            "artist_votes": artist_votes,
            "snoozed": _merge_by_ts(state["snoozed"], remote["snoozed"]),
            "shown_at": shown_at,
            "history": history,
            "updated_at": updated_at,
            "removed": removed,
        }
        _save(merged)
        return merged


def sync_gist(
    token: str | None = None,
    gist_id: str | None = None,
    bundle: dict | None = None,
) -> dict:
    """Synchronise l'état de feedback (et optionnellement le catalogue) avec un Gist GitHub secret."""
    tok = token or os.getenv("GITHUB_TOKEN") or os.getenv("GH_TOKEN")
    gid = gist_id or os.getenv("SPOTMATT_GIST_ID")
    if not tok or not gid:
        return _load()

    url = f"https://api.github.com/gists/{gid}"
    headers = {
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {tok}",
        "User-Agent": "SpotMatt",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    try:
        req = urllib.request.Request(url, headers=headers, method="GET")
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            files_map = data.get("files", {})
            file_info = files_map.get("spotmatt_feedback.json", {})
            content = file_info.get("content")
            remote_state = json.loads(content) if content else {}
            merged = merge_feedback(remote_state) if remote_state else _load()

            patch_files: dict[str, dict[str, str]] = {}
            compared = ("liked", "disliked", "removed", "liked_tracks", "disliked_tracks", "artist_votes", "snoozed")
            if (
                not content
                or any((merged.get(k) or {}) != (remote_state.get(k) or {}) for k in compared)
                or len(merged.get("history", [])) != len(remote_state.get("history") or [])
            ):
                patch_files["spotmatt_feedback.json"] = {
                    "content": json.dumps(merged, ensure_ascii=False, indent=2)
                }

            if bundle and isinstance(bundle.get("dataset"), list) and len(bundle["dataset"]) > 0:
                catalog_payload = {
                    "version": bundle.get("version", 1),
                    "exported_at": bundle.get("exported_at"),
                    "dataset": bundle["dataset"],
                    "edges": bundle.get("edges", []),
                    "profile": bundle.get("profile", {}),
                    "user_tracks": bundle.get("user_tracks", []),
                    "known_artists": bundle.get("known_artists", []),
                }
                catalog_json = json.dumps(catalog_payload, ensure_ascii=False, sort_keys=True)
                content_payload = {k: v for k, v in catalog_payload.items() if k != "exported_at"}
                catalog_hash = hashlib.sha256(
                    json.dumps(content_payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
                ).hexdigest()

                remote_bundle_info = files_map.get("spotmatt_bundle.json", {})
                remote_hash_info = files_map.get("spotmatt_bundle.sha256", {})
                remote_hash = (remote_hash_info.get("content") or "").strip()
                remote_missing = not remote_bundle_info.get("content") and not remote_bundle_info.get("truncated")
                should_push_bundle = remote_missing or remote_hash != catalog_hash

                if should_push_bundle:
                    patch_files["spotmatt_bundle.json"] = {"content": catalog_json}
                    patch_files["spotmatt_bundle.sha256"] = {"content": catalog_hash}

            if patch_files:
                patch_payload = json.dumps({
                    "description": "SpotMatt — Synchronisation Feedback (Secret)",
                    "files": patch_files,
                }).encode("utf-8")
                patch_req = urllib.request.Request(
                    url,
                    data=patch_payload,
                    headers={**headers, "Content-Type": "application/json"},
                    method="PATCH",
                )
                with urllib.request.urlopen(patch_req, timeout=15):
                    pass
            return merged
    except (OSError, ValueError, KeyError, TypeError) as e:
        print(f"[SpotMatt] Erreur synchro Gist Python: {e}")
    return _load()
