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


def _default_state() -> dict:
    return {
        "version": 2,
        "liked": {},
        "disliked": {},
        "liked_tracks": {},
        "disliked_tracks": {},
        "shown_at": {},
        "history": [],
        "updated_at": {},
        "removed": {},
    }


def _load() -> dict:
    with _lock:
        if config.FEEDBACK_FILE.exists():
            data = json.loads(config.FEEDBACK_FILE.read_text(encoding="utf-8"))
            data.setdefault("version", 2)
            data.setdefault("liked", {})
            data.setdefault("disliked", {})
            data.setdefault("liked_tracks", {})
            data.setdefault("disliked_tracks", {})
            data.setdefault("shown_at", {})
            data.setdefault("history", [])
            data.setdefault("updated_at", {})
            data.setdefault("removed", {})
            return data
        return _default_state()


def _save(state: dict) -> None:
    with _lock:
        config.FEEDBACK_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = config.FEEDBACK_FILE.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(config.FEEDBACK_FILE)


def record_verdict(artist_id: str, artist_name: str, liked: bool) -> None:
    """👍 : l'artiste devient une graine du crawler. 👎 : il est banni des résultats."""
    with _lock:
        state = _load()
        now = int(time.time() * 1000)
        state["liked" if liked else "disliked"][artist_id] = artist_name
        state["disliked" if liked else "liked"].pop(artist_id, None)
        state.setdefault("updated_at", {})[artist_id] = now
        state.setdefault("removed", {}).pop(artist_id, None)
        _save(state)


def remove_verdict(artist_id: str) -> None:
    """Annule l'évaluation (👍 ou 👎) d'un artiste pour le remettre dans les recommandations."""
    with _lock:
        state = _load()
        now = int(time.time() * 1000)
        state["liked"].pop(artist_id, None)
        state["disliked"].pop(artist_id, None)
        state.setdefault("removed", {})[artist_id] = now
        state.setdefault("updated_at", {})[artist_id] = now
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
        now = int(time.time() * 1000)
        entry = {
            "artist_ids": artist_ids or [],
            "sources": sources or [],
            "tags": tags or [],
            "ts": now,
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
        shown = state.setdefault("shown_at", {})
        for tid in track_ids:
            if tid:
                shown[tid] = now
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
        return [config.norm_name(s) for s in raw_src.split(";") if s.strip()]
    return []


def apply_feedback(df: pd.DataFrame, edges_df: pd.DataFrame | None = None) -> pd.DataFrame:
    """Retire les artistes bannis/évalués au niveau artiste, les titres 👎 et exportés,
    puis calcule l'affinité apprise lissée de Laplace `(likes+1)/(likes+dislikes+2)` et ajuste le score."""
    if df.empty:
        return df
    state = _load()
    evaluated_ids = set(state.get("disliked", {})) | set(state.get("liked", {}))
    disliked_track_ids = set((state.get("disliked_tracks") or {}).keys())
    seen_tracks = {
        t
        for h in state.get("history", [])
        if isinstance(h, dict)
        for t in h.get("track_ids", [])
    } | disliked_track_ids
    has_eval_artist = df["artist_ids"].fillna("").astype(str).apply(
        lambda s: any(a.strip() in evaluated_ids for a in s.split(";") if a.strip())
    )
    mask = ~df["track_id"].isin(seen_tracks) & ~has_eval_artist
    out = df[mask].reset_index(drop=True)

    if out.empty or "collab_score" not in out.columns:
        return out

    liked_names = {config.norm_name(n) for n in state["liked"].values() if n and str(n).strip()}
    disliked_names = {config.norm_name(n) for n in state["disliked"].values() if n and str(n).strip()}
    liked_tracks = state.get("liked_tracks") or {}
    disliked_tracks = state.get("disliked_tracks") or {}
    shown_at = state.get("shown_at") or {}

    # Compteurs Laplace par source (artistes + titres)
    src_likes: dict[str, int] = {}
    src_dislikes: dict[str, int] = {}

    for _, entry in liked_tracks.items():
        for s in entry.get("sources", []) if isinstance(entry, dict) else []:
            sn = config.norm_name(s)
            if sn:
                src_likes[sn] = src_likes.get(sn, 0) + 1
    for _, entry in disliked_tracks.items():
        for s in entry.get("sources", []) if isinstance(entry, dict) else []:
            sn = config.norm_name(s)
            if sn:
                src_dislikes[sn] = src_dislikes.get(sn, 0) + 1

    # Chargement des arêtes du graphe (prioritaire sur la regex `why`)
    edges_map: dict[str, set[str]] = {}
    if edges_df is None and config.EDGES_CSV.exists():
        try:
            edges_df = pd.read_csv(config.EDGES_CSV)
        except Exception:
            edges_df = None

    boosted_sources = set(liked_names)
    if edges_df is not None and not edges_df.empty and {"source", "artist"}.issubset(edges_df.columns):
        for s_raw, a_raw in zip(edges_df["source"], edges_df["artist"]):
            sn = config.norm_name(s_raw)
            an = config.norm_name(a_raw)
            if sn and an:
                edges_map.setdefault(an, set()).add(sn)
                if an in liked_names:
                    boosted_sources.add(sn)
                if an in disliked_names:
                    src_dislikes[sn] = src_dislikes.get(sn, 0) + 1
    boosted_sources -= disliked_names

    now_ms = time.time() * 1000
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

        # Contexte texte uniquement en repli si la colonne `sources` est absente (compatibilité anciens CSV)
        context_text = (
            config.norm_name(f"{row.get('why', '')} {row.get('track_genre', '')}")
            if not track_sources
            else ""
        )

        # Calcul affinité de Laplace (0..1, neutre = 0.5)
        if track_sources:
            aff_vals = [
                (src_likes.get(s, 0) + 1) / (src_likes.get(s, 0) + src_dislikes.get(s, 0) + 2)
                for s in set(track_sources)
            ]
            aff = sum(aff_vals) / len(aff_vals)
        else:
            aff = 0.5
        affinities.append(round(aff, 4))

        # Multiplicateur temps réel (compatibilité branches 👍/👎)
        mult = 1.0
        src_set = set(track_sources)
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
    out["collab_score"] = (out["collab_score"].astype(float) * pd.Series(multipliers, index=out.index)).clip(lower=0.0).round(4)
    if "content_score" in out.columns:
        out["content_score"] = out["collab_score"]
    return out


def merge_feedback(incoming: dict) -> dict:
    """Fusionne un état de feedback distant (Gist / PWA) avec l'état local par horodatage."""
    with _lock:
        state = _load()
        loc_liked = state.get("liked", {}) or {}
        loc_disliked = state.get("disliked", {}) or {}
        loc_removed = state.get("removed", {}) or {}
        loc_updated = state.get("updated_at", {}) or {}

        rem_liked = incoming.get("liked", {}) or {}
        rem_disliked = incoming.get("disliked", {}) or {}
        rem_removed = incoming.get("removed", {}) or {}
        rem_updated = incoming.get("updated_at", {}) or {}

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
        for h in (incoming.get("history", []) + state.get("history", [])):
            if isinstance(h, dict):
                key = json.dumps(h, sort_keys=True)
                if key not in seen:
                    seen.add(key)
                    history.append(h)
            else:
                history.append(h)

        def _merge_track_map(loc_map: dict, rem_map: dict) -> dict:
            out_map: dict = {}
            for tid in set(loc_map) | set(rem_map):
                lv = loc_map.get(tid)
                rv = rem_map.get(tid)
                if lv and not rv:
                    out_map[tid] = lv
                elif rv and not lv:
                    out_map[tid] = rv
                elif isinstance(lv, dict) and isinstance(rv, dict):
                    out_map[tid] = lv if float(lv.get("ts", 0)) >= float(rv.get("ts", 0)) else rv
                else:
                    out_map[tid] = lv or rv
            return out_map

        liked_tracks = _merge_track_map(state.get("liked_tracks") or {}, incoming.get("liked_tracks") or {})
        disliked_tracks = _merge_track_map(state.get("disliked_tracks") or {}, incoming.get("disliked_tracks") or {})
        # Si un même track_id est dans les deux, le plus récent gagne
        for tid in set(liked_tracks) & set(disliked_tracks):
            if float(liked_tracks[tid].get("ts", 0)) >= float(disliked_tracks[tid].get("ts", 0)):
                disliked_tracks.pop(tid, None)
            else:
                liked_tracks.pop(tid, None)

        shown_at: dict[str, int] = {}
        loc_shown = state.get("shown_at") or {}
        rem_shown = incoming.get("shown_at") or {}
        for tid in set(loc_shown) | set(rem_shown):
            shown_at[tid] = int(max(float(loc_shown.get(tid, 0)), float(rem_shown.get(tid, 0))))

        merged = {
            "version": 2,
            "liked": liked,
            "disliked": disliked,
            "liked_tracks": liked_tracks,
            "disliked_tracks": disliked_tracks,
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
            if (
                not content
                or merged.get("liked") != (remote_state.get("liked") or {})
                or merged.get("disliked") != (remote_state.get("disliked") or {})
                or merged.get("removed") != (remote_state.get("removed") or {})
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
    except Exception as e:
        print(f"[SpotMatt] Erreur synchro Gist Python: {e}")
    return _load()

