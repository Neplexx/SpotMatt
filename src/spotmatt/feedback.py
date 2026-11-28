"""Boucle de feedback (👍/👎) et historique des playlists générées, stockés en local."""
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


def _load() -> dict:
    with _lock:
        if config.FEEDBACK_FILE.exists():
            data = json.loads(config.FEEDBACK_FILE.read_text(encoding="utf-8"))
            data.setdefault("liked", {})
            data.setdefault("disliked", {})
            data.setdefault("history", [])
            data.setdefault("updated_at", {})
            data.setdefault("removed", {})
            return data
        return {"liked": {}, "disliked": {}, "history": [], "updated_at": {}, "removed": {}}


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


def record_playlist(track_ids: list[str]) -> None:
    with _lock:
        state = _load()
        state["history"].append({"date": datetime.now().isoformat(timespec="seconds"), "track_ids": track_ids})
        _save(state)


def liked_seeds() -> list[tuple[str, str]]:
    return list(_load()["liked"].items())


def disliked_artists() -> list[tuple[str, str]]:
    return list(_load()["disliked"].items())


def apply_feedback(df: pd.DataFrame) -> pd.DataFrame:
    """Retire les artistes déjà évalués (👍 ou 👎, y compris en featuring) et les titres déjà exportés,
    et ajuste dynamiquement les scores selon les branches 👍/👎 du graphe (0 appel API)."""
    if df.empty:
        return df
    state = _load()
    evaluated_ids = set(state.get("disliked", {})) | set(state.get("liked", {}))
    seen_tracks = {
        t
        for h in state.get("history", [])
        if isinstance(h, dict)
        for t in h.get("track_ids", [])
    }
    has_eval_artist = df["artist_ids"].fillna("").astype(str).apply(
        lambda s: any(a.strip() in evaluated_ids for a in s.split(";") if a.strip())
    )
    mask = ~df["track_id"].isin(seen_tracks) & ~has_eval_artist
    out = df[mask].reset_index(drop=True)

    if out.empty or "collab_score" not in out.columns:
        return out

    liked_names = {n.strip().lower() for n in state["liked"].values() if n and n.strip()}
    disliked_names = {n.strip().lower() for n in state["disliked"].values() if n and n.strip()}
    if not liked_names and not disliked_names:
        return out

    boosted_sources = set(liked_names)
    if liked_names and config.EDGES_CSV.exists():
        try:
            edges = pd.read_csv(config.EDGES_CSV)
            liked_rows = edges[edges["artist"].astype(str).str.strip().str.lower().isin(liked_names)]
            boosted_sources |= {
                s.strip().lower() for s in liked_rows["source"].dropna().astype(str) if s.strip()
            }
        except Exception:
            pass
    boosted_sources -= disliked_names

    context_col = (
        out.get("why", pd.Series("", index=out.index)).fillna("").astype(str)
        + " "
        + out.get("track_genre", pd.Series("", index=out.index)).fillna("").astype(str)
    ).str.lower()

    def _artist_pattern(name: str) -> str:
        return rf"(?:^|[^\w]){re.escape(name)}(?:$|[^\w])"

    multipliers = pd.Series(1.0, index=out.index)
    for d_name in disliked_names:
        multipliers = multipliers.where(
            ~context_col.str.contains(_artist_pattern(d_name), regex=True),
            multipliers * 0.70,
        )
    for b_src in boosted_sources:
        multipliers = multipliers.where(
            ~context_col.str.contains(_artist_pattern(b_src), regex=True),
            multipliers * 1.12,
        )

    out["collab_score"] = (out["collab_score"] * multipliers).clip(0.0, 1.0).round(4)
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

        merged = {
            "liked": liked,
            "disliked": disliked,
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
                remote_bundle_info = files_map.get("spotmatt_bundle.json", {})
                remote_bundle_content = remote_bundle_info.get("content")
                should_push_bundle = not remote_bundle_content
                if remote_bundle_content and not remote_bundle_info.get("truncated"):
                    try:
                        rb = json.loads(remote_bundle_content)
                        should_push_bundle = len(rb.get("dataset") or []) != len(bundle["dataset"])
                    except Exception:
                        should_push_bundle = True
                if should_push_bundle:
                    catalog_payload = {
                        "version": bundle.get("version", 1),
                        "exported_at": bundle.get("exported_at"),
                        "dataset": bundle["dataset"],
                        "edges": bundle.get("edges", []),
                        "profile": bundle.get("profile", {}),
                        "user_tracks": bundle.get("user_tracks", []),
                        "known_artists": bundle.get("known_artists", []),
                    }
                    patch_files["spotmatt_bundle.json"] = {
                        "content": json.dumps(catalog_payload, ensure_ascii=False)
                    }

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

