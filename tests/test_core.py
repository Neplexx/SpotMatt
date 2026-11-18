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
    ("DIE HARD", "Français 🇫🇷"),        # « die » n'est pas de l'allemand ici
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
        content_weight=0.0, collab_weight=1.0, max_popularity=25, max_per_artist=1, final_top_n=10,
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
