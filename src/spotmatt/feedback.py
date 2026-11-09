"""Boucle de feedback (👍/👎) et historique des playlists générées, stockés en local."""
import json
import os
import urllib.error
import urllib.request
from datetime import datetime

import pandas as pd

from spotmatt import config


def _load() -> dict:
    if config.FEEDBACK_FILE.exists():
        return json.loads(config.FEEDBACK_FILE.read_text(encoding="utf-8"))
    return {"liked": {}, "disliked": {}, "history": []}


def _save(state: dict) -> None:
    config.FEEDBACK_FILE.parent.mkdir(parents=True, exist_ok=True)
    config.FEEDBACK_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")


def record_verdict(artist_id: str, artist_name: str, liked: bool) -> None:
    """👍 : l'artiste devient une graine du crawler. 👎 : il est banni des résultats."""
    state = _load()
    state["liked" if liked else "disliked"][artist_id] = artist_name
    state["disliked" if liked else "liked"].pop(artist_id, None)
    _save(state)


def remove_verdict(artist_id: str) -> None:
    """Annule l'évaluation (👍 ou 👎) d'un artiste pour le remettre dans les recommandations."""
    state = _load()
    state["liked"].pop(artist_id, None)
    state["disliked"].pop(artist_id, None)
    _save(state)


def record_playlist(track_ids: list[str]) -> None:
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

    liked_names = {n.strip().lower() for n in state["liked"].values() if n}
    disliked_names = {n.strip().lower() for n in state["disliked"].values() if n}
    if not liked_names and not disliked_names:
        return out

    boosted_sources = set(liked_names)
    if liked_names and config.EDGES_CSV.exists():
        try:
            edges = pd.read_csv(config.EDGES_CSV)
            liked_rows = edges[edges["artist"].astype(str).str.strip().str.lower().isin(liked_names)]
            boosted_sources |= {s.strip().lower() for s in liked_rows["source"].dropna().astype(str)}
        except Exception:
            pass

    context_col = (
        out.get("why", pd.Series("", index=out.index)).fillna("").astype(str)
        + " "
        + out.get("track_genre", pd.Series("", index=out.index)).fillna("").astype(str)
    ).str.lower()

    multipliers = pd.Series(1.0, index=out.index)
    for d_name in disliked_names:
        multipliers = multipliers.where(~context_col.str.contains(d_name, regex=False), multipliers * 0.70)
    for b_src in boosted_sources:
        multipliers = multipliers.where(~context_col.str.contains(b_src, regex=False), multipliers * 1.12)

    out["collab_score"] = (out["collab_score"] * multipliers).clip(0.0, 1.0).round(4)
    if "content_score" in out.columns:
        out["content_score"] = out["collab_score"]
    return out


def merge_feedback(incoming: dict) -> dict:
    """Fusionne un état de feedback distant (Gist / PWA) avec l'état local."""
    state = _load()
    inc_liked = incoming.get("liked", {}) or {}
    inc_disliked = incoming.get("disliked", {}) or {}

    liked = {**state.get("liked", {}), **inc_liked}
    disliked = {**state.get("disliked", {}), **inc_disliked}

    for aid in list(inc_liked.keys()):
        disliked.pop(aid, None)
    for aid in list(inc_disliked.keys()):
        liked.pop(aid, None)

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

    merged = {"liked": liked, "disliked": disliked, "history": history}
    _save(merged)
    return merged


def sync_gist(token: str | None = None, gist_id: str | None = None) -> dict:
    """Synchronise l'état de feedback local avec un Gist GitHub secret."""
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
            file_info = data.get("files", {}).get("spotmatt_feedback.json", {})
            content = file_info.get("content")
            if content:
                remote_state = json.loads(content)
                merged = merge_feedback(remote_state)
                if (
                    merged.get("liked") != remote_state.get("liked")
                    or merged.get("disliked") != remote_state.get("disliked")
                ):
                    patch_payload = json.dumps({
                        "description": "SpotMatt — Synchronisation Feedback (Secret)",
                        "files": {
                            "spotmatt_feedback.json": {
                                "content": json.dumps(merged, ensure_ascii=False, indent=2)
                            }
                        },
                    }).encode("utf-8")
                    patch_req = urllib.request.Request(
                        url,
                        data=patch_payload,
                        headers={**headers, "Content-Type": "application/json"},
                        method="PATCH",
                    )
                    with urllib.request.urlopen(patch_req, timeout=10):
                        pass
                return merged
    except Exception as e:
        print(f"[SpotMatt] Erreur synchro Gist Python: {e}")
    return _load()

