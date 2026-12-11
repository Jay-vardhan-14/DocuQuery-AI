"""Vercel ASGI entrypoint exposing the FastAPI application."""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from app.main import app as _app  # noqa: E402

app = _app

__all__ = ["app"]
