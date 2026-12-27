import numpy as np
import pandas as pd
import pytest

from spotmatt import config, feedback
from spotmatt.api_cache import ApiCache
from spotmatt.dataset_builder import _crawl_artist, _Graph, _infer_scene_language
from spotmatt.hybrid_mixer import fuse_and_filter_recommendations
from spotmatt.lastfm import LastFm, popularity_from_listeners


# ---------- Graphe ----------
def test_more_connections_beats_one_strong_link():
    g = _Graph()
    g.add("a", "A", "src1", 3.0, "featuring")
    g.add("b", "B", "src1", 1.0, "release")
    g.add("b", "B", "src2", 1.0, "release")
    assert g.ranked() == ["b", "a"]


def test_strong_degree1_beats_two_weak_degree2_links():
    g = _Graph()
    g.add("deg1", "Deg1", "seed1", 6.0, "featuring")
    g.add("deg2", "Deg2", "inter1 (2e degré)", 0.35, "release")
    g.add("deg2", "Deg2", "inter2 (2e degré)", 0.35, "release")
    assert g.ranked() == ["deg1", "deg2"]


def test_lazy_lfm_merges_with_spotify_id():
    g = _Graph()
    g.add("lfm:pepite", "Pepite", "SeedA", 1.6, "lastfm")
    g.add("sp_123", "Pepite", "SeedB", 3.0, "featuring")
    assert "lfm:pepite" not in g.edges
    assert g.connections("sp_123") == 2
    assert g.score("sp_123") == pytest.approx(4.6)


def test_crawl_artist_captures_solo_album_featurings(tmp_path):
    class FakeSp:
        def artist_albums(self, artist_id, include_groups=None, limit=20):
            # Album solo (1 seul crédit sur l'album, mais featuring sur une piste)
            return {"items": [{"id": "alb1", "album_type": "album", "artists": [{"id": "seed", "name": "Seed"}]}]}

        def album_tracks(self, album_id, limit=50):
            return {"items": [{"id": "tr1", "artists": [{"id": "seed", "name": "Seed"}, {"id": "guest", "name": "Guest"}]}]}

    g = _Graph()
    _crawl_artist(FakeSp(), ApiCache(tmp_path / "c.json"), g, {"seed"}, {"seed"}, "seed", "Seed", 1.0)
    assert "guest" in g.edges and g.score("guest") == config.LINK_WEIGHT_SAME_TRACK


def test_crawl_artist_skips_single_track_and_respects_budget(tmp_path):
    album_track_calls = []

    class FakeSp:
        def artist_albums(self, artist_id, include_groups=None, limit=10):
            return {
                "items": [
                    {"id": "single1", "album_type": "single", "total_tracks": 1, "artists": [{"id": "seed", "name": "Seed"}]},
                    {"id": "alb1", "album_type": "album", "total_tracks": 10, "artists": [{"id": "seed", "name": "Seed"}]},
                    {"id": "alb2", "album_type": "album", "total_tracks": 8, "artists": [{"id": "seed", "name": "Seed"}]},
                ]
            }

        def album_tracks(self, album_id, limit=20):
            album_track_calls.append(album_id)
            return {"items": [{"id": f"t_{album_id}", "artists": [{"id": "seed", "name": "Seed"}, {"id": f"g_{album_id}", "name": f"G_{album_id}"}]}]}

    g = _Graph()
    _crawl_artist(FakeSp(), ApiCache(tmp_path / "c.json"), g, {"seed"}, {"seed"}, "seed", "Seed", 1.0, max_album_inspections=1)
    assert album_track_calls == ["alb1"]
    assert "g_alb1" in g.edges and "g_alb2" not in g.edges


def test_link_weight_is_capped_per_source():
    g = _Graph()
    for _ in range(50):
        g.add("a", "A", "src1", 3.0, "featuring")
    assert g.score("a") == _Graph.CAP


# ---------- Langue ----------
@pytest.mark.parametrize("title,expected", [
    ("DIE HARD", "Indéterminée"),         # aucun marqueur fiable -> pas classé français par défaut
    ("Je vous déteste tous", "Français 🇫🇷"),
    ("Max de time", "Français 🇫🇷"),     # « de » français prioritaire sur « time »
    ("Stay Alive", "Anglais / International 🇬🇧"),
    ("Sky Garden", "Anglais / International 🇬🇧"),
    ("Body Shake", "Anglais / International 🇬🇧"),
    ("死の舞踏", "Japonais 🇯🇵"),         # le kana « の » trahit le japonais
    ("傻癡癡", "Chinois 🇨🇳"),
])
def test_scene_language(title, expected):
    assert _infer_scene_language(title, "") == expected


# ---------- Popularité Last.fm ----------
def test_popularity_from_listeners():
    assert popularity_from_listeners(None) is None
    assert popularity_from_listeners(0) is None
    assert popularity_from_listeners(10_000_000) == 100
    assert popularity_from_listeners(1_000) < popularity_from_listeners(1_000_000)


def test_lastfm_disabled_without_key(tmp_path):
    lf = LastFm(ApiCache(tmp_path / "c.json"), api_key="")
    assert not lf.enabled
    assert lf.similar_artists("x") == [] and lf.artist_listeners("x") is None


# ---------- Cache ----------
def test_cache_calls_once(tmp_path):
    calls = []
    cache = ApiCache(tmp_path / "c.json")
    fn = lambda: calls.append(1) or {"ok": True}
    assert cache.call("k", fn) == cache.call("k", fn) == {"ok": True}
    assert len(calls) == 1


def test_cache_survives_failures(tmp_path, monkeypatch):
    monkeypatch.setattr("time.sleep", lambda s: None)
    cache = ApiCache(tmp_path / "c.json")

    def boom():
        raise RuntimeError("403")
    assert cache.call("k", boom, retries=2) is None
    assert cache.failures == 1


# ---------- Mélangeur hybride ----------
def _df():
    rows = [
        ("t1", "Ok Inconnu", "aaa", np.nan, 0.9),      # popularité inconnue : doit rester
        ("t2", "Trop Pop", "bbb", 80, 0.99),          # trop populaire : doit sauter
        ("t3", "Artiste Connu", "known", 10, 0.95),    # artiste déjà connu : doit sauter
        ("t4", "Deuxième de aaa", "aaa", 10, 0.5),     # même artiste que t1 : max_per_artist=1
        ("t5", "Autre", "ccc", 10, 0.4),
    ]
    df = pd.DataFrame(rows, columns=["track_id", "track_name", "artist", "popularity", "collab_score"])
    df["artists"] = df["artist"]
    df["artist_list_clean"] = df["artist"].apply(lambda a: [a])
    df["content_score"] = df["collab_score"]
    df["track_genre"] = "x"
    df["tempo"] = np.nan
    df["language"] = "Français 🇫🇷"
    return df


def test_hybrid_filters():
    df = _df()
    out = fuse_and_filter_recommendations(
        df, df[["track_id", "content_score"]], df[["track_id", "collab_score"]], known_artists={"known"},
        max_popularity=25, max_per_artist=1, final_top_n=10,
    )
    assert list(out["track_id"]) == ["t1", "t5"]


# ---------- Feedback ----------
def test_feedback_bans_artist_and_history(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "FEEDBACK_FILE", tmp_path / "fb.json")
    df = pd.DataFrame({"track_id": ["t1", "t2", "t3", "t4"], "artist_ids": ["a1;x", "a2", "a3", "z;a2"]})
    feedback.record_verdict("a2", "Deux", liked=False)
    feedback.record_playlist(["t3"])
    # t4 est aussi filtré car a2 est en featuring (2e position dans artist_ids)
    assert list(feedback.apply_feedback(df)["track_id"]) == ["t1"]
    feedback.record_verdict("a1", "Un", liked=True)
    assert feedback.liked_seeds() == [("a1", "Un")]
    assert feedback.disliked_artists() == [("a2", "Deux")]
    assert feedback.apply_feedback(df).empty
    feedback.remove_verdict("a1")
    assert list(feedback.apply_feedback(df)["track_id"]) == ["t1"]


def test_feedback_realtime_branch_rescoring(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "FEEDBACK_FILE", tmp_path / "fb.json")
    monkeypatch.setattr(config, "EDGES_CSV", tmp_path / "edges.csv")
    pd.DataFrame([("SeedPepite", "LikedArt", 3.0)], columns=["source", "artist", "weight"]).to_csv(
        config.EDGES_CSV, index=False
    )
    feedback.record_verdict("id_liked", "LikedArt", liked=True)
    feedback.record_verdict("id_disliked", "BadInter", liked=False)
    feedback.record_verdict("id_short", "Cin", liked=False)
    df = pd.DataFrame({
        "track_id": ["t_boost", "t_penal", "t_unicode"],
        "artist_ids": ["c1", "c2", "c3"],
        "collab_score": [0.8, 0.8, 0.8],
        "why": [
            "1 connexion : SeedPepite (featuring)",
            "1 connexion : BadInter (2e degré) (release)",
            "1 connexion : Cinéma (featuring)",
        ],
        "track_genre": ["Via: SeedPepite", "Via: BadInter (2e degré)", "Via: Cinéma"],
    })
    res = feedback.apply_feedback(df).set_index("track_id")
    assert res.loc["t_boost", "collab_score"] > 0.8
    assert res.loc["t_penal", "collab_score"] < 0.8
    assert res.loc["t_unicode", "collab_score"] == pytest.approx(0.8)


def test_feedback_timestamp_merge_and_tombstone(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "FEEDBACK_FILE", tmp_path / "fb.json")
    feedback._save({
        "liked": {"a1": "Art1"},
        "disliked": {},
        "history": [],
        "updated_at": {"a1": 100},
        "removed": {},
    })
    merged = feedback.merge_feedback({
        "liked": {},
        "disliked": {"a1": "Art1"},
        "history": [],
        "updated_at": {"a1": 200},
        "removed": {},
    })
    assert "a1" not in merged["liked"]
    assert merged["disliked"] == {"a1": "Art1"}

    feedback.remove_verdict("a1")
    merged_after_rm = feedback.merge_feedback({
        "liked": {"a1": "Art1"},
        "disliked": {},
        "history": [],
        "updated_at": {"a1": 200},
        "removed": {},
    })
    assert "a1" not in merged_after_rm["liked"]
    assert "a1" not in merged_after_rm["disliked"]
    assert "a1" in merged_after_rm["removed"]


def test_hybrid_prefers_solo_over_feat_with_fallback():
    df = pd.DataFrame([
        {
            "track_id": "feat_a",
            "track_name": "Feat A",
            "artists": "ArtA;Guest",
            "popularity": 40,
            "collab_score": 0.95,
            "release_year": 2025,
            "language": "Français 🇫🇷",
        },
        {
            "track_id": "solo_a_old",
            "track_name": "Solo A Old",
            "artists": "ArtA",
            "popularity": 20,
            "collab_score": 0.90,
            "release_year": 2021,
            "language": "Français 🇫🇷",
        },
        {
            "track_id": "solo_a_pop",
            "track_name": "Solo A Pop",
            "artists": "ArtA",
            "popularity": 50,
            "collab_score": 0.90,
            "release_year": 2024,
            "language": "Français 🇫🇷",
        },
        {
            "track_id": "feat_only_b",
            "track_name": "Feat Only B",
            "artists": "ArtB;Other",
            "popularity": 35,
            "collab_score": 0.85,
            "release_year": 2024,
            "language": "Français 🇫🇷",
        },
    ])
    out = fuse_and_filter_recommendations(df, max_popularity=60, max_per_artist=1, final_top_n=10)
    assert list(out["track_id"]) == ["solo_a_pop", "feat_only_b"]


def test_sync_gist_uses_content_hash_not_length(tmp_path, monkeypatch):
    import io
    import json

    monkeypatch.setattr(config, "FEEDBACK_FILE", tmp_path / "fb.json")
    captured = []

    remote_gist = {
        "files": {
            "spotmatt_feedback.json": {"content": json.dumps({"liked": {}, "disliked": {}, "history": [], "updated_at": {}, "removed": {}})},
            "spotmatt_bundle.json": {"content": json.dumps({"dataset": [{"track_id": "old"}]}), "truncated": False},
            "spotmatt_bundle.sha256": {"content": "old_hash"},
        }
    }

    class FakeResp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

    def fake_urlopen(req, timeout=10):
        if req.get_method() == "GET":
            return FakeResp(json.dumps(remote_gist).encode("utf-8"))
        captured.append(json.loads(req.data.decode("utf-8")))
        return FakeResp(b"{}")

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    bundle = {
        "version": 1,
        "exported_at": "2026-12-27T00:00:00",
        "dataset": [{"track_id": "new_same_len"}],
        "edges": [],
        "profile": {},
        "user_tracks": [],
        "known_artists": [],
    }
    feedback.sync_gist(token="tok", gist_id="gid", bundle=bundle)
    assert len(captured) == 1
    assert "spotmatt_bundle.json" in captured[0]["files"]
    assert "spotmatt_bundle.sha256" in captured[0]["files"]

    # Second call with identical content (different exported_at) should NOT re-push
    remote_gist["files"]["spotmatt_bundle.sha256"]["content"] = captured[0]["files"]["spotmatt_bundle.sha256"]["content"]
    captured.clear()
    bundle["exported_at"] = "2026-12-28T00:00:00"
    feedback.sync_gist(token="tok", gist_id="gid", bundle=bundle)
    assert len(captured) == 0


def test_fetch_artist_tracks_prioritizes_search_and_solo(tmp_path):
    from spotmatt.dataset_builder import _fetch_artist_tracks

    cache = ApiCache(tmp_path / "c.json")
    cache.data["own_albums:d1"] = [{"id": "alb1", "name": "A", "release_date": "2024", "images": []}]
    cache.data["album_tracks:alb1"] = [
        {"id": f"f{i}", "name": f"Feat {i}", "artists": [{"id": "d1", "name": "D"}, {"id": f"g{i}", "name": "G"}]}
        for i in range(10)
    ]
    cache.data["tracks:d1"] = [
        {"id": "s1", "name": "Solo Hit", "artists": [{"id": "d1", "name": "D"}]},
        {"id": "s2", "name": "Solo 2", "artists": [{"id": "d1", "name": "D"}]},
    ]
    out = _fetch_artist_tracks(None, cache, "d1", "D", cache_only=True)
    ids = [t["id"] for t in out]
    assert ids[:2] == ["s1", "s2"]
    assert len(ids) == config.TRACKS_PER_ARTIST


def test_sqlite_cache_ttl_and_stale_fallback_on_429(tmp_path):
    import time

    cache = ApiCache(tmp_path / "cache.sqlite")
    # Entrée expirée (fetched_at très ancien)
    cache.set("albums:old_art", [{"id": "stale_alb"}], fetched_at=time.time() - 30 * 86400)

    def raise_429():
        err = RuntimeError("too many 429 error responses")
        err.http_status = 429
        raise err

    # Sur 429, doit retourner l'ancienne valeur plutôt que lever RateLimited
    assert cache.call("albums:old_art", raise_429) == [{"id": "stale_alb"}]

    # Si l'appel réussit, l'entrée est rafraîchie
    assert cache.call("albums:old_art", lambda: [{"id": "fresh_alb"}]) == [{"id": "fresh_alb"}]
    cache.close()


def test_v2_track_feedback_keeps_artist_available(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "FEEDBACK_FILE", tmp_path / "fb_v2.json")
    feedback.record_track_verdict("t_bad", liked=False, artist_ids=["a1"], sources=["SeedX"], tags=["rap"])
    feedback.record_track_verdict("t_good", liked=True, artist_ids=["a2"], sources=["SeedY"], tags=["electro"])
    df = pd.DataFrame([
        {"track_id": "t_bad", "artist_ids": "a1", "artists": "Art1", "collab_score": 0.9, "sources": "SeedX"},
        {"track_id": "t_other_a1", "artist_ids": "a1", "artists": "Art1", "collab_score": 0.8, "sources": "SeedX"},
        {"track_id": "t_other_a2", "artist_ids": "a2", "artists": "Art2", "collab_score": 0.8, "sources": "SeedY"},
    ])
    res = feedback.apply_feedback(df).set_index("track_id")
    # Le titre 👎 est masqué, mais l'autre titre du même artiste reste disponible
    assert "t_bad" not in res.index
    assert "t_other_a1" in res.index
    assert "t_other_a2" in res.index
    # Affinité Laplace : SeedY a 1 like (2/3=0.6667) > SeedX qui a 1 dislike (1/3=0.3333)
    assert res.loc["t_other_a2", "affinity_score"] > res.loc["t_other_a1", "affinity_score"]
