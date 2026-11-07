"""Boucle de feedback (👍/👎) et historique des playlists générées, stockés en local."""
import json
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
    evaluated_ids = set(state["disliked"]) | set(state["liked"])
    seen_tracks = {t for h in state["history"] for t in h["track_ids"]}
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
