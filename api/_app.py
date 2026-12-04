"""Entrée commune des fonctions FastAPI Vercel."""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from reyo.api.main import app

__all__ = ["app"]
