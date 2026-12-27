"""Tests de parité stricte entre le moteur Python (`hybrid_mixer` / `feedback`) et TypeScript (`recommender.ts`)."""
import json
from pathlib import Path
import subprocess

import pandas as pd
import pytest

from spotmatt import config, feedback
from spotmatt.hybrid_mixer import fuse_and_filter_recommendations

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = Path(__file__).resolve().parent / "parity_fixtures.json"


def _run_python(fx: dict, mode: str) -> list[str]:
    df = pd.DataFrame(fx["tracks"])
    edges_df = pd.DataFrame(fx["edges"])
    clean = feedback.apply_feedback(df, edges_df=edges_df)
    opts = fx["options"]
    out = fuse_and_filter_recommendations(
        clean,
        known_artists=set(fx["known_artists"]),
        user_tracks=fx["user_tracks"],
        min_popularity=opts["min_popularity"],
        max_popularity=opts["max_popularity"],
        allowed_languages=opts["allowed_languages"],
        max_per_artist=opts["max_per_artist"],
        final_top_n=opts["final_top_n"],
        mode=mode,
        diversify=opts["diversify"],
    )
    return list(out["track_id"])


def _run_ts(fx: dict, mode: str) -> list[str]:
    # Exécute TypeScript directement via Node strip-types (Node >= 22.6)
    script = f"""
import fs from 'node:fs';
import {{ applyFeedback, fuseAndFilterRecommendations }} from './web/src/lib/recommender.ts';
const fx = JSON.parse(fs.readFileSync({json.dumps(str(FIXTURES))}, 'utf8'));
const clean = applyFeedback(fx.tracks, fx.feedback, fx.edges);
const out = fuseAndFilterRecommendations(clean, {{
  ...fx.options,
  mode: {json.dumps(mode)},
  known_artists: fx.known_artists,
  user_tracks: fx.user_tracks
}});
console.log(JSON.stringify(out.map(t => t.track_id)));
"""
    proc = subprocess.run(
        ["node", "--input-type=module", "-e", script],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        pytest.fail(f"Node TS parity runner failed:\n{proc.stderr}\n{proc.stdout}")
    return json.loads(proc.stdout.strip())


@pytest.mark.parametrize("mode", ["balanced", "close", "gems"])
def test_python_ts_parity(tmp_path, monkeypatch, mode):
    fx = json.loads(FIXTURES.read_text(encoding="utf-8"))
    monkeypatch.setattr(config, "FEEDBACK_FILE", tmp_path / "fb.json")
    feedback._save(fx["feedback"])

    py_ids = _run_python(fx, mode)
    ts_ids = _run_ts(fx, mode)

    assert py_ids == ts_ids, f"Mode {mode}: Python={py_ids} != TS={ts_ids}"
    # Vérifie aussi nos règles métier clés :
    assert "t_solo_a" in py_ids and "t_feat_a" not in py_ids  # priorité solo
    assert "t_feat_only_b" in py_ids  # repli feat si pas de solo
    assert "t_no_lang" in py_ids and "t_indet" in py_ids  # langue absente/indéterminée conservée
    assert "t_known_accent" not in py_ids  # normalisation NFKD accents
    assert "t_wrong_lang" not in py_ids  # langue explicitement exclue
    assert "t_seen" not in py_ids  # titre 👎 exclu
