"""Écrit le bundle (dataset + avis + profil) en JSON : `python scripts/export_bundle.py <sortie.json>`."""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import server  # noqa: E402

Path(sys.argv[1]).write_text(json.dumps(server.get_bundle(), ensure_ascii=False), encoding="utf-8")
