"""Tests unitaires pour l'API backend FastAPI SpotMatt (server.py)."""
from pathlib import Path
import sys

import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import server


@pytest.fixture(autouse=True)
def isolated_feedback_file(monkeypatch, tmp_path):
    monkeypatch.setattr(server.config, "FEEDBACK_FILE", tmp_path / "feedback.json")
    monkeypatch.setattr(server.feedback, "sync_gist", lambda *a, **kw: server.feedback._load())


def test_server_status_endpoint():
    status = server.get_status()
    assert "loaded" in status
    assert status["loaded"] is True
    assert "user_tracks_count" in status
    assert "dataset_tracks_count" in status
    assert "liked_count" in status
    assert "disliked_count" in status
    assert isinstance(status["available_languages"], list)


def test_server_bundle_endpoint():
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
