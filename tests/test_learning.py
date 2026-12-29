"""Tests de l'apprentissage des goûts, de la priorité aux solos et du renouvellement du catalogue."""
import time

import pandas as pd
import pytest

from spotmatt import config, feedback
from spotmatt.api_cache import ApiCache
from spotmatt.dataset_builder import (
    _carry_over,
    _crawl_artist,
    _fetch_artist_tracks,
    _Graph,
    _infer_scene_language,
    _seed_artists,
)
from spotmatt.deezer import Deezer
from spotmatt.hybrid_mixer import fuse_and_filter_recommendations
from spotmatt.lastfm import LastFm


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "FEEDBACK_FILE", tmp_path / "fb.json")
    monkeypatch.setattr(config, "EDGES_CSV", tmp_path / "edges.csv")


def _tracks():
    return pd.DataFrame([
        {"track_id": "t1", "artist_ids": "a1", "artists": "A1", "collab_score": 0.8, "sources": "Bad (2e degré)", "tags": "techno"},
        {"track_id": "t2", "artist_ids": "a2", "artists": "A2", "collab_score": 0.8, "sources": "Good", "tags": "rap"},
        {"track_id": "t3", "artist_ids": "a3", "artists": "A3", "collab_score": 0.8, "sources": "New", "tags": "folk"},
    ])


def test_artist_votes_teach_sources_and_tags_without_edges():
    for i in range(4):
        feedback.record_verdict(f"d{i}", f"D{i}", liked=False, sources=["Bad"], tags=["techno"])
    feedback.record_verdict("l1", "L1", liked=True, sources=["Good"], tags=["rap"])
    aff = feedback.apply_feedback(_tracks()).set_index("track_id")["affinity_score"]
    assert aff["t1"] < aff["t3"] < aff["t2"]
    assert aff["t3"] == pytest.approx(0.5)


def test_disliked_artist_penalizes_its_second_degree_branch():
    feedback.record_verdict("x", "Bad", liked=False)
    out = feedback.apply_feedback(_tracks()).set_index("track_id")
    assert out.loc["t1", "collab_score"] < out.loc["t3", "collab_score"]


def test_snooze_hides_then_comes_back():
    now = int(time.time() * 1000)
    feedback.merge_feedback({"snoozed": {"a1": {"until": now + 60_000, "ts": now}}})
    assert "t1" not in set(feedback.apply_feedback(_tracks())["track_id"])
    feedback.merge_feedback({"snoozed": {"a1": {"until": 0, "ts": now + 1}}})
    assert "t1" in set(feedback.apply_feedback(_tracks())["track_id"])


def test_backfill_never_overwrites_a_real_vote():
    feedback.record_verdict("a", "A", liked=True, sources=["Real"])
    feedback.record_verdict("b", "B", liked=False)
    added = feedback.backfill_artist_votes({k: {"sources": ["Guess"], "tags": []} for k in ("a", "b", "unknown")})
    votes = feedback._load()["artist_votes"]
    assert added == 1
    assert votes["a"]["sources"] == ["Real"] and votes["b"]["sources"] == ["Guess"]


def test_solo_only_removes_feats():
    df = pd.DataFrame([
        {"track_id": "feat", "artists": "A;B", "collab_score": 0.9},
        {"track_id": "solo", "artists": "C", "collab_score": 0.5},
    ])
    assert list(fuse_and_filter_recommendations(df, solo_only=True)["track_id"]) == ["solo"]
    assert set(fuse_and_filter_recommendations(df)["track_id"]) == {"feat", "solo"}


def test_seed_rotation_changes_seeds_but_keeps_favourites():
    tracks = [
        {"artist_ids": [f"a{i}"], "artist_list": [f"A{i}"], "time_ranges": ["short_term"] if i < 10 else []}
        for i in range(60)
    ]
    first = {s[0] for s in _seed_artists(tracks, 20, rotation=1)}
    second = {s[0] for s in _seed_artists(tracks, 20, rotation=2)}
    favourites = {f"a{i}" for i in range(10)}
    assert favourites <= first and favourites <= second
    assert len(first) == len(second) == 20
    assert not (first - favourites) & (second - favourites)


def test_accented_known_artist_is_excluded_and_rated_source_noted(tmp_path):
    class FakeSp:
        def artist_albums(self, artist_id, include_groups=None, limit=10):
            credits = [{"id": "seed", "name": "Seed"}, {"id": "z", "name": "Zélie"}, {"id": "n", "name": "New"}]
            return {"items": [{"id": "s1", "album_type": "single", "total_tracks": 1, "artists": credits}]}

    g = _Graph(rated_ids={"z"})
    _crawl_artist(FakeSp(), ApiCache(tmp_path / "c.sqlite"), g, {"seed"}, {"zelie"}, "seed", "Seed", 1.0)
    assert set(g.edges) == {"n"}
    assert g.rated_sources["z"] == {"Seed"}


def test_fetch_looks_for_a_solo_when_search_only_returns_feats(tmp_path):
    me, other = {"id": "d", "name": "D"}, {"id": "o", "name": "O"}

    class FakeSp:
        def search(self, **kwargs):
            return {"tracks": {"items": [{"id": "f1", "name": "Feat", "artists": [other, me]}]}}

        def artist_albums(self, artist_id, include_groups=None, limit=10):
            return {"items": [{"id": "alb", "name": "Alb", "artists": [me]}]}

        def album_tracks(self, album_id, limit=20):
            return {"items": [{"id": "s1", "name": "Solo", "artists": [me]}]}

    out = _fetch_artist_tracks(FakeSp(), ApiCache(tmp_path / "c.sqlite"), "d", "D")
    assert [t["id"] for t in out] == ["s1", "f1"]


def test_carry_over_keeps_only_unrated_artists(tmp_path):
    path = tmp_path / "old.csv"
    pd.DataFrame([
        {"track_id": "keep", "track_name": "Pas si grave", "artists": "BabyBoo", "artist_ids": "b", "collab_score": 0.5, "tags": "k-pop;korean"},
        {"track_id": "rated", "track_name": "X", "artists": "R", "artist_ids": "r", "collab_score": 0.9, "tags": ""},
        {"track_id": "known", "track_name": "Y", "artists": "Zélie", "artist_ids": "z", "collab_score": 0.9, "tags": ""},
    ]).to_csv(path, index=False)
    out = _carry_over(pd.DataFrame(), path, {"r"}, {"zelie"}, set(), 2020)
    assert list(out["track_id"]) == ["keep"]
    assert out.loc[0, "collab_score"] == pytest.approx(0.45)
    assert out.loc[0, "language"] == "Français 🇫🇷"


def test_language_ignores_homonym_tags():
    assert _infer_scene_language("Peine de Coeur", "", ["visual kei", "japanese"]) == "Français 🇫🇷"
    assert _infer_scene_language("MACHINE 机器", "", ["chinese", "french"]) == "Français 🇫🇷"
    assert _infer_scene_language("MAIDAY", "", ["japanese"]) == "Japonais 🇯🇵"


def test_deezer_gives_popularity_and_styles_without_homonyms(tmp_path, monkeypatch):
    def fake(path, params):
        if path == "search/artist":
            return [{"id": 1, "name": "Ziak", "nb_fan": 9000}, {"id": 2, "name": "Ziak Tribute", "nb_fan": 99999}]
        return [{"genre_id": 116}, {"genre_id": 116}, {"genre_id": 132}, {"genre_id": -1}]

    monkeypatch.setattr("spotmatt.deezer._request", fake)
    dz = Deezer(ApiCache(tmp_path / "c.sqlite"))
    assert dz.fans("ziak") == 9000
    assert dz.weighted_tags("Ziak") == {"rap": 1.0, "hip-hop": 1.0, "pop": 0.5}
    assert dz.fans("Inconnu") is None and dz.weighted_tags("Inconnu") == {}


def test_lastfm_stops_after_three_refusals(tmp_path, monkeypatch):
    calls = []

    class Denied:
        status_code = 403

        def json(self):
            return {"error": 10, "message": "Invalid API key"}

    monkeypatch.setattr("spotmatt.lastfm.requests.get", lambda *a, **kw: calls.append(1) or Denied())
    lf = LastFm(ApiCache(tmp_path / "c.sqlite"), api_key="secret")
    for name in "abcdef":
        assert lf.similar_artists(name) == []
    assert len(calls) == 3
    assert "Invalid API key" in lf.failure and "secret" not in lf.failure


def test_api_cache_masks_api_key_on_client_error(tmp_path, caplog):
    class Http403Error(Exception):
        http_status = 403

    cache = ApiCache(tmp_path / "c.sqlite")
    with caplog.at_level("WARNING", logger="spotmatt"):
        res = cache.call(
            "lastfm:test",
            lambda: (_ for _ in ()).throw(Http403Error("403 https://api.example/?api_key=TOP_SECRET_123&fmt=json")),
            pause_seconds=0,
        )
    assert res is None
    assert "TOP_SECRET_123" not in caplog.text
    assert "api_key=***" in caplog.text

