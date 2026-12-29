"""Tests unitaires pour l'API backend FastAPI SpotMatt (server.py)."""
import sys
from pathlib import Path

import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import server


@pytest.fixture(autouse=True)
def isolated_env(monkeypatch, tmp_path):
    """Isole les tests du vrai profil, du vrai dataset et de l'API Spotify."""
    monkeypatch.setattr(server.config, "FEEDBACK_FILE", tmp_path / "feedback.json")
    monkeypatch.setattr(server.config, "PROFILE_CACHE_FILE", tmp_path / "profile_cache.json")
    monkeypatch.setattr(server.config, "EDGES_CSV", tmp_path / "edges.csv")
    monkeypatch.setattr(server.feedback, "sync_gist", lambda *a, **kw: server.feedback._load())

    def _forbid_spotify():
        raise AssertionError("Les tests unitaires ne doivent pas appeler l'API Spotify réelle.")

    monkeypatch.setattr(server, "get_spotify_client", _forbid_spotify)

    fake_df = pd.DataFrame([
        {
            "track_id": "t1",
            "track_name": "Solo One",
            "artists": "ArtA",
            "artist_ids": "idA",
            "popularity": 30.0,
            "artist_max_popularity": 30.0,
            "collab_score": 0.9,
            "content_score": 0.9,
            "language": "Français 🇫🇷",
            "release_year": 2024,
        },
        {
            "track_id": "t2",
            "track_name": "Feat Two",
            "artists": "ArtB;ArtC",
            "artist_ids": "idB;idC",
            "popularity": 40.0,
            "artist_max_popularity": 40.0,
            "collab_score": 0.8,
            "content_score": 0.8,
            "language": "Français 🇫🇷",
            "release_year": 2023,
        },
    ])
    fake_state = {
        "df_custom": fake_df,
        "me": {"display_name": "Test User"},
        "user_tracks": [{"track_id": "u1"}],
        "known_artists": {"KnownArtist"},
        "loaded": True,
        "is_crawling": False,
        "crawl_progress": 0.0,
        "crawl_status": "Prêt",
    }
    monkeypatch.setattr(server, "STATE", fake_state)


def test_server_status_endpoint():
    status = server.get_status()
    assert "loaded" in status
    assert status["loaded"] is True
    assert "user_tracks_count" in status
    assert "dataset_tracks_count" in status
    assert "liked_count" in status
    assert "disliked_count" in status
    assert isinstance(status["available_languages"], list)


def test_server_bundle_endpoint(monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "ghp_secret_should_never_leak")
    monkeypatch.setenv("SPOTMATT_GIST_ID", "abc123gistid")
    bundle = server.get_bundle()
    assert bundle["version"] == 1
    assert "exported_at" in bundle
    assert isinstance(bundle["dataset"], list)
    assert "edges" in bundle
    assert isinstance(bundle["edges"], list)
    assert "feedback" in bundle
    assert "liked" in bundle["feedback"]
    assert "disliked" in bundle["feedback"]
    assert "history" in bundle["feedback"]
    assert "updated_at" in bundle["feedback"]
    assert "removed" in bundle["feedback"]
    assert "gist_config" not in bundle


def test_trigger_crawl_prevents_double_start():
    from fastapi import BackgroundTasks

    bg1 = BackgroundTasks()
    bg2 = BackgroundTasks()
    r1 = server.trigger_crawl(server.CrawlRequest(), bg1)
    r2 = server.trigger_crawl(server.CrawlRequest(), bg2)
    assert r1["status"] == "started"
    assert r2["status"] == "already_running"
    assert len(bg1.tasks) == 1
    assert len(bg2.tasks) == 0


def test_serve_spa_blocks_path_traversal():
    from fastapi import HTTPException

    route = next((r for r in server.app.routes if getattr(r, "name", "") == "serve_spa"), None)
    if route is None:
        pytest.skip("web/build absent")
    with pytest.raises(HTTPException) as exc:
        route.endpoint("../../.env")
    assert exc.value.status_code == 404


def test_server_recommendations_endpoint():
    recs = server.get_recommendations(min_pop=1, max_pop=70, max_per_artist=1, final_top_n=10)
    assert "tracks" in recs
    assert "count" in recs
    assert isinstance(recs["tracks"], list)
    assert recs["count"] <= 10


def test_server_feedback_cycle():
    # Enregistrement d'un like temporaire
    test_id = "test_art_9999"
    test_name = "Test Artist 9999"

    res = server.post_verdict(server.VerdictRequest(artist_id=test_id, artist_name=test_name, liked=True))
    assert res["status"] == "ok"
    liked_ids = [aid for aid, _ in res["liked"]]
    assert test_id in liked_ids

    # Suppression
    del_res = server.delete_verdict(server.DeleteVerdictRequest(artist_id=test_id))
    assert del_res["status"] == "ok"
    liked_ids_after = [aid for aid, _ in del_res["liked"]]
    assert test_id not in liked_ids_after


def test_server_feedback_merge():
    test_id = "test_art_merge_123"
    server.post_verdict(server.VerdictRequest(artist_id=test_id, artist_name="Merge Artist", liked=True))
    now_ms = server.feedback._load()["updated_at"][test_id]

    merge_req = server.MergeFeedbackRequest(
        liked={},
        disliked={test_id: "Merge Artist"},
        history=[{"action": "dislike", "artist_id": test_id, "artist_name": "Merge Artist", "timestamp": "2026-01-01"}],
        updated_at={test_id: now_ms + 1000},
        removed={},
    )
    res = server.post_merge_feedback(merge_req)
    assert res["status"] == "ok"
    assert test_id not in [aid for aid, _ in res["liked"]]
    assert test_id in [aid for aid, _ in res["disliked"]]

    remove_req = server.MergeFeedbackRequest(
        liked={},
        disliked={},
        history=[],
        updated_at={test_id: now_ms + 2000},
        removed={test_id: now_ms + 2000},
    )
    res_removed = server.post_merge_feedback(remove_req)
    assert test_id not in [aid for aid, _ in res_removed["liked"]]
    assert test_id not in [aid for aid, _ in res_removed["disliked"]]
    assert test_id in res_removed["state"]["removed"]


def test_server_recommendations_solo_only_toggle():
    solo_recs = server.get_recommendations(min_pop=0, max_pop=100, solo_only=True)
    assert [t["track_id"] for t in solo_recs["tracks"]] == ["t1"]

    all_recs = server.get_recommendations(min_pop=0, max_pop=100, solo_only=False)
    assert {t["track_id"] for t in all_recs["tracks"]} == {"t1", "t2"}


def test_server_track_verdict_and_extended_merge():
    res = server.post_track_verdict(
        server.TrackVerdictRequest(
            track_id="t1",
            liked=False,
            artist_ids=["idA"],
            sources=["Src1"],
            tags=["rap"],
        )
    )
    assert res["status"] == "ok"
    assert "t1" in res["state"]["disliked_tracks"]

    merge_req = server.MergeFeedbackRequest(
        liked={"idX": "ArtX"},
        artist_votes={"idX": {"sources": ["Src2"], "tags": ["pop"], "ts": 1000}},
        snoozed={"idS": {"until": 9999999999999, "ts": 1000}},
        updated_at={"idX": 1000},
    )
    merged = server.post_merge_feedback(merge_req)
    assert "idX" in merged["state"]["artist_votes"]
    assert "idS" in merged["state"]["snoozed"]

