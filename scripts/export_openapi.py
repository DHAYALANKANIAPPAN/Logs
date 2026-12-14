#!/usr/bin/env python3
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "agents")]

from backend.app.main import app

(ROOT / "docs/openapi.json").write_text(json.dumps(app.openapi(), indent=2) + "\n", encoding="utf-8")
