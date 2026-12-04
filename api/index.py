"""Entrée FastAPI conventionnelle pour les Serverless Functions Vercel."""

import sys
from pathlib import Path

RACINE = Path(__file__).resolve().parents[1]
SOURCE = RACINE / "src"
if str(SOURCE) not in sys.path:
    sys.path.insert(0, str(SOURCE))

from reyo.api.main import app  # noqa: E402

__all__ = ["app"]
