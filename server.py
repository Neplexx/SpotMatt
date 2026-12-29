"""SpotMatt API Backend (FastAPI).

API légère exposant le moteur du package `src/spotmatt/` pour la PWA SvelteKit.
Supporte le fonctionnement Hybride :
- Mode connecté PC : crawl, recommandations, feedback, création de playlists Spotify.
- Mode export bundle : génère `spotmatt_bundle.json` pour la PWA iOS autonome.
"""
from __future__ import annotations

import json
import logging
import os
import sys
import threading
import time
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Annotated, Any

import pandas as pd
import requests
import spotipy
import uvicorn
from fastapi import BackgroundTasks, FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

# Injection du chemin `src/` pour les modules internes
ROOT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT_DIR / "src"))

from spotmatt import config, feedback
from spotmatt.api_cache import RateLimited
from spotmatt.data_loader import AVAILABLE_LANGUAGES, load_custom_api_dataset
from spotmatt.dataset_builder import build_custom_api_dataset, load_crawl_state
from spotmatt.hybrid_mixer import fuse_and_filter_recommendations
from spotmatt.spotify_client import (
    create_recommendation_playlist,
    get_known_artists,
    get_spotify_client,
    get_user_top_tracks,
)

log = logging.getLogger("spotmatt.server")

@asynccontextmanager
async def _lifespan(_app: FastAPI):
    """Si SPOTMATT_IDLE_EXIT=<secondes> : arrête le serveur quand plus aucune page ne le sollicite."""
    idle = int(os.getenv("SPOTMATT_IDLE_EXIT", "0") or 0)
    if idle > 0:
        def watch() -> None:
            while True:
                time.sleep(10)
                if not STATE["is_crawling"] and time.time() - LAST_SEEN["t"] > idle:
                    os._exit(0)

        threading.Thread(target=watch, daemon=True).start()
    yield


app = FastAPI(title="SpotMatt Studio API", version="1.0.0", lifespan=_lifespan)

ALLOWED_ORIGINS = [
    "https://neplexx.github.io",
    "http://127.0.0.1:8000",
    "http://localhost:8000",
    "http://localhost:5173",
]

app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

@app.middleware("http")
async def allow_private_network(request, call_next):
    """Autorise une page HTTPS publique (GitHub Pages) à appeler ce serveur local (Private Network Access)."""
    LAST_SEEN["t"] = time.time()
    response = await call_next(request)
    response.headers["Access-Control-Allow-Private-Network"] = "true"
    return response


LAST_SEEN = {"t": time.time()}


# ---------------------------------------------------------------------------
# État Global en Mémoire
# ---------------------------------------------------------------------------
STATE: dict[str, Any] = {
    "df_custom": pd.DataFrame(),
    "me": {},
    "user_tracks": [],
    "known_artists": set(),
    "loaded": False,
    "is_crawling": False,
    "crawl_progress": 0.0,
    "crawl_status": "Prêt",
}

crawl_lock = threading.Lock()


def fetch_spotify_profile(saved_tracks_limit: int = config.DEFAULT_PROFILE_SAVED_TRACKS_LIMIT) -> tuple[dict, list[dict], set[str]]:
    """Charge le profil Spotify ou le cache local `data/profile_cache.json`."""
    try:
        sp = get_spotify_client()
        me = sp.current_user()
        user_tracks = get_user_top_tracks(
            sp,
            limit_per_range=50,
            include_medium_term=True,
            saved_tracks_limit=saved_tracks_limit,
        )
        known_artists = get_known_artists(sp, top_tracks=user_tracks)
        config.PROFILE_CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
        config.PROFILE_CACHE_FILE.write_text(
            json.dumps(
                {"me": me, "user_tracks": user_tracks, "known_artists": sorted(known_artists)},
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        return me, user_tracks, known_artists
    except (OSError, ValueError, RuntimeError, spotipy.SpotifyException, requests.RequestException) as exc:
        log.warning("Profil Spotify indisponible, repli sur le cache local : %s", exc)
        if config.PROFILE_CACHE_FILE.exists():
            saved = json.loads(config.PROFILE_CACHE_FILE.read_text(encoding="utf-8"))
            return saved.get("me", {}), saved.get("user_tracks", []), set(saved.get("known_artists", []))
        return {"display_name": "Mode Hors-Ligne"}, [], set()


def _refresh_live_profile_and_gist() -> None:
    try:
        me, user_tracks, known_artists = fetch_spotify_profile(saved_tracks_limit=config.DEFAULT_PROFILE_SAVED_TRACKS_LIMIT)
        STATE["me"] = me
        STATE["user_tracks"] = user_tracks
        STATE["known_artists"] = known_artists
    except (OSError, ValueError, RuntimeError, spotipy.SpotifyException, requests.RequestException) as exc:
        log.debug("Actualisation profil en arrière-plan ignorée : %s", exc)
    try:
        feedback.sync_gist(bundle=get_bundle())
    except (OSError, ValueError, RuntimeError) as exc:
        log.debug("Synchro Gist en arrière-plan ignorée : %s", exc)


def ensure_initial_data() -> None:
    if STATE["loaded"]:
        return
    STATE["df_custom"] = load_custom_api_dataset()
    if config.PROFILE_CACHE_FILE.exists():
        try:
            saved = json.loads(config.PROFILE_CACHE_FILE.read_text(encoding="utf-8"))
            STATE["me"] = saved.get("me", {})
            STATE["user_tracks"] = saved.get("user_tracks", [])
            STATE["known_artists"] = set(saved.get("known_artists", []))
            STATE["loaded"] = True
            threading.Thread(target=_refresh_live_profile_and_gist, daemon=True).start()
            return
        except (OSError, ValueError, TypeError) as exc:
            log.warning("Cache profil illisible, rechargement depuis Spotify : %s", exc)
    me, user_tracks, known_artists = fetch_spotify_profile(saved_tracks_limit=config.DEFAULT_PROFILE_SAVED_TRACKS_LIMIT)
    STATE["me"] = me
    STATE["user_tracks"] = user_tracks
    STATE["known_artists"] = known_artists
    STATE["loaded"] = True
    try:
        feedback.sync_gist(bundle=get_bundle())
    except (OSError, ValueError, RuntimeError) as exc:
        log.debug("Synchro Gist initiale ignorée : %s", exc)


# ---------------------------------------------------------------------------
# Modèles Pydantic pour requêtes API
# ---------------------------------------------------------------------------
class VerdictRequest(BaseModel):
    artist_id: str
    artist_name: str
    liked: bool
    sources: list[str] = []
    tags: list[str] = []


class DeleteVerdictRequest(BaseModel):
    artist_id: str


class TrackVerdictRequest(BaseModel):
    track_id: str
    liked: bool
    artist_ids: list[str] = []
    sources: list[str] = []
    tags: list[str] = []


class MergeFeedbackRequest(BaseModel):
    version: int = 2
    liked: dict[str, str] = {}
    disliked: dict[str, str] = {}
    liked_tracks: dict[str, Any] = {}
    disliked_tracks: dict[str, Any] = {}
    artist_votes: dict[str, Any] = {}
    snoozed: dict[str, Any] = {}
    shown_at: dict[str, int | float] = {}
    history: list[dict[str, Any]] = []
    updated_at: dict[str, int | float] = {}
    removed: dict[str, int | float] = {}


class GistSyncRequest(BaseModel):
    token: str | None = None
    gist_id: str | None = None


class PlaylistRequest(BaseModel):
    name: str = "SpotMatt — Pépites Graphe Collaboratif"
    public: bool = False
    track_ids: list[str] = []


class CrawlRequest(BaseModel):
    degree2: bool = True
    min_year: int = config.DEFAULT_MIN_YEAR


# ---------------------------------------------------------------------------
# Endpoints de Diagnostic et d'État
# ---------------------------------------------------------------------------
@app.get("/api/status")
@app.get("/api/state")
def get_status() -> dict[str, Any]:
    ensure_initial_data()
    df = STATE["df_custom"]
    liked = feedback.liked_seeds()
    disliked = feedback.disliked_artists()
    has_lastfm = bool(os.getenv(config.LASTFM_ENV_KEY))

    return {
        "loaded": STATE["loaded"],
        "profile": STATE["me"],
        "user_tracks_count": len(STATE["user_tracks"]),
        "known_artists_count": len(STATE["known_artists"]),
        "dataset_tracks_count": len(df),
        "dataset_artists_count": int(df["artists"].nunique() if not df.empty and "artists" in df.columns else 0),
        "liked_count": len(liked),
        "disliked_count": len(disliked),
        "has_lastfm": has_lastfm,
        "lastfm_error": load_crawl_state().get("lastfm_error"),
        "is_crawling": STATE["is_crawling"],
        "crawl_progress": STATE["crawl_progress"],
        "crawl_status": STATE["crawl_status"],
        "available_languages": AVAILABLE_LANGUAGES,
    }


def _clean_record(rec: dict[str, Any]) -> dict[str, Any]:
    cleaned = {}
    for k, v in rec.items():
        if v is None:
            cleaned[k] = None
        elif isinstance(v, (list, tuple, dict)):
            cleaned[k] = v
        else:
            try:
                cleaned[k] = None if pd.isna(v) else v
            except (TypeError, ValueError):
                cleaned[k] = v
    return cleaned


@app.get("/api/bundle")
def get_bundle() -> dict[str, Any]:
    """Exporte l'état complet sous format `spotmatt_bundle.json` pour la PWA iOS autonome."""
    ensure_initial_data()
    df = STATE["df_custom"]
    dataset_records = [_clean_record(r) for r in df.to_dict(orient="records")] if not df.empty else []
    fb_state = feedback._load()
    edges_records: list[dict[str, Any]] = []
    if config.EDGES_CSV.exists():
        try:
            edges_df = pd.read_csv(config.EDGES_CSV)
            cols = [c for c in ("source", "artist", "weight") if c in edges_df.columns]
            if cols:
                edges_records = [_clean_record(r) for r in edges_df[cols].to_dict(orient="records")]
        except (OSError, ValueError, pd.errors.ParserError, pd.errors.EmptyDataError):
            edges_records = []

    bundle: dict[str, Any] = {
        "version": 1,
        "exported_at": datetime.now().isoformat(),
        "dataset": dataset_records,
        "edges": edges_records,
        "feedback": fb_state,
        "profile": STATE["me"],
        "user_tracks": STATE["user_tracks"],
        "known_artists": sorted(STATE["known_artists"]),
    }
    return bundle


# ---------------------------------------------------------------------------
# Recommandations
# ---------------------------------------------------------------------------
_EDGES_CACHE: dict[str, Any] = {"mtime": -1.0, "df": pd.DataFrame()}


def _load_edges_cached() -> pd.DataFrame:
    if not config.EDGES_CSV.exists():
        return pd.DataFrame()
    mtime = config.EDGES_CSV.stat().st_mtime
    if _EDGES_CACHE["mtime"] != mtime:
        try:
            _EDGES_CACHE["df"] = pd.read_csv(config.EDGES_CSV)
            _EDGES_CACHE["mtime"] = mtime
        except (OSError, ValueError, pd.errors.ParserError, pd.errors.EmptyDataError):
            return pd.DataFrame()
    return _EDGES_CACHE["df"]


@app.get("/api/recommendations")
def get_recommendations(
    min_pop: int = 0,
    max_pop: int = config.DEFAULT_MAX_POPULARITY,
    max_per_artist: int = 1,
    final_top_n: int = 30,
    mode: str = "balanced",
    diversify: bool = False,
    solo_only: bool = True,
    languages: Annotated[list[str] | None, Query()] = None,
) -> dict[str, Any]:
    ensure_initial_data()
    df = STATE["df_custom"]
    if df.empty:
        return {"tracks": [], "count": 0}

    valid_langs: list[str] | None = None
    if languages is not None and isinstance(languages, (list, set, tuple)):
        valid_langs = list(languages)

    custom_clean = feedback.apply_feedback(df, edges_df=_load_edges_cached())
    final_recs = fuse_and_filter_recommendations(
        df_all=custom_clean,
        known_artists=STATE["known_artists"],
        user_tracks=STATE["user_tracks"],
        min_popularity=min_pop,
        max_popularity=max_pop,
        allowed_languages=valid_langs,
        max_per_artist=max_per_artist,
        final_top_n=final_top_n,
        mode=mode,
        diversify=diversify,
        solo_only=solo_only,
    )

    records = [_clean_record(r) for r in final_recs.to_dict(orient="records")] if not final_recs.empty else []
    return {"tracks": records, "count": len(records)}


@app.post("/api/feedback/track")
def post_track_verdict(req: TrackVerdictRequest) -> dict[str, Any]:
    feedback.record_track_verdict(
        track_id=req.track_id,
        liked=req.liked,
        artist_ids=req.artist_ids,
        sources=req.sources,
        tags=req.tags,
    )
    return {"status": "ok", "state": feedback._load()}


# ---------------------------------------------------------------------------
# Feedback (👍/👎)
# ---------------------------------------------------------------------------
@app.get("/api/feedback")
def get_feedback() -> dict[str, Any]:
    return {
        "liked": feedback.liked_seeds(),
        "disliked": feedback.disliked_artists(),
        "state": feedback._load(),
    }


@app.post("/api/feedback")
def post_verdict(req: VerdictRequest) -> dict[str, Any]:
    feedback.record_verdict(req.artist_id, req.artist_name, liked=req.liked, sources=req.sources, tags=req.tags)
    return {
        "status": "ok",
        "liked": feedback.liked_seeds(),
        "disliked": feedback.disliked_artists(),
    }


@app.delete("/api/feedback")
def delete_verdict(req: DeleteVerdictRequest) -> dict[str, Any]:
    feedback.remove_verdict(req.artist_id)
    return {
        "status": "ok",
        "liked": feedback.liked_seeds(),
        "disliked": feedback.disliked_artists(),
    }


@app.post("/api/feedback/merge")
def post_merge_feedback(req: MergeFeedbackRequest) -> dict[str, Any]:
    merged = feedback.merge_feedback(req.model_dump())
    return {
        "status": "ok",
        "liked": feedback.liked_seeds(),
        "disliked": feedback.disliked_artists(),
        "state": merged,
    }


@app.post("/api/feedback/sync_gist")
def post_sync_gist(req: GistSyncRequest) -> dict[str, Any]:
    merged = feedback.sync_gist(token=req.token, gist_id=req.gist_id)
    return {
        "status": "ok",
        "liked": feedback.liked_seeds(),
        "disliked": feedback.disliked_artists(),
        "state": merged,
    }


# ---------------------------------------------------------------------------
# Export de Playlist Spotify
# ---------------------------------------------------------------------------
@app.post("/api/playlist")
def export_playlist(req: PlaylistRequest) -> dict[str, Any]:
    if not req.track_ids:
        raise HTTPException(status_code=400, detail="Aucun titre fourni pour l'export.")

    try:
        sp = get_spotify_client()
        desc = "Générée par SpotMatt | 100% nouveaux artistes connectés à mon écosystème (1er & 2e degré)."
        url = create_recommendation_playlist(
            sp=sp,
            track_ids=req.track_ids,
            name=req.name,
            description=desc,
            public=req.public,
        )
        feedback.record_playlist(req.track_ids)
        return {"status": "ok", "url": url}
    except (OSError, ValueError, RuntimeError, KeyError, spotipy.SpotifyException, requests.RequestException) as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


# ---------------------------------------------------------------------------
# Crawler Asynchrone
# ---------------------------------------------------------------------------
def _crawler_worker(degree2: bool, min_year: int) -> None:
    def progress_cb(p: float, msg: str) -> None:
        STATE["crawl_progress"] = min(1.0, float(p))
        STATE["crawl_status"] = str(msg)

    try:
        sp_live = get_spotify_client()
        build_custom_api_dataset(
            sp=sp_live,
            user_tracks=STATE["user_tracks"],
            known_artists=STATE["known_artists"],
            degree2=degree2,
            min_year=min_year,
            extra_seeds=feedback.liked_seeds(),
            progress_callback=progress_cb,
        )
        STATE["df_custom"] = load_custom_api_dataset()
        STATE["crawl_status"] = f"✨ Dataset mis à jour ({len(STATE['df_custom'])} titres) !"
        STATE["crawl_progress"] = 1.0
    except RateLimited as exc:
        STATE["df_custom"] = load_custom_api_dataset()
        STATE["crawl_status"] = f"⏳ {exc} Tes {len(STATE['df_custom'])} titres restent disponibles."
    except (OSError, ValueError, RuntimeError, KeyError, spotipy.SpotifyException, requests.RequestException) as exc:
        STATE["crawl_status"] = f"❌ Erreur crawl : {exc}"
    finally:
        with crawl_lock:
            STATE["is_crawling"] = False


@app.post("/api/crawl")
def trigger_crawl(req: CrawlRequest, bg_tasks: BackgroundTasks) -> dict[str, Any]:
    ensure_initial_data()
    with crawl_lock:
        if STATE["is_crawling"]:
            return {"status": "already_running", "message": "Crawl déjà en cours d'exécution."}
        STATE["is_crawling"] = True
        STATE["crawl_progress"] = 0.0
        STATE["crawl_status"] = "Initialisation du crawler Spotify API..."

    bg_tasks.add_task(_crawler_worker, degree2=req.degree2, min_year=req.min_year)
    return {"status": "started", "message": "Exploration démarrée en tâche de fond."}


@app.get("/api/crawl/status")
def crawl_status_endpoint() -> dict[str, Any]:
    return {
        "is_crawling": STATE["is_crawling"],
        "crawl_progress": STATE["crawl_progress"],
        "crawl_status": STATE["crawl_status"],
        "dataset_count": len(STATE["df_custom"]),
    }


# ---------------------------------------------------------------------------
# Distribution Statique du Frontend SvelteKit (web/build/)
# ---------------------------------------------------------------------------
WEB_BUILD_DIR = ROOT_DIR / "web" / "build"
if WEB_BUILD_DIR.exists() and (WEB_BUILD_DIR / "index.html").exists():
    app.mount("/_app", StaticFiles(directory=WEB_BUILD_DIR / "_app"), name="_app")
    app.mount("/SpotMatt/_app", StaticFiles(directory=WEB_BUILD_DIR / "_app"), name="spotmatt_app")

    @app.get("/{full_path:path}")
    def serve_spa(full_path: str):
        clean_path = full_path
        if clean_path == "SpotMatt":
            clean_path = ""
        elif clean_path.startswith("SpotMatt/"):
            clean_path = clean_path.removeprefix("SpotMatt/")
        clean_path = clean_path.lstrip("/")

        base = WEB_BUILD_DIR.resolve()
        requested_file = (base / clean_path).resolve()
        if not requested_file.is_relative_to(base):
            raise HTTPException(status_code=404, detail="Not found")
        if clean_path and requested_file.is_file():
            return FileResponse(requested_file)
        if clean_path.endswith((".js", ".css", ".png", ".webmanifest", ".enc")):
            raise HTTPException(status_code=404, detail="Asset not found")
        return FileResponse(base / "index.html")


def main() -> None:
    port = int(os.getenv("PORT", "8000"))
    uvicorn.run("server:app", host="127.0.0.1", port=port, reload=False)


if __name__ == "__main__":
    main()
