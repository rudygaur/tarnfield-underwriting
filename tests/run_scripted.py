"""Run the site locally with scripted agents instead of Gemini:  uv run python tests/run_scripted.py"""
import os
import sys
from pathlib import Path

sys.path[:0] = [str(Path(__file__).parent), str(Path(__file__).parent.parent)]
os.environ.setdefault("DATABASE_URL", "postgres://postgres@127.0.0.1:5544/tarnfield")
os.environ.setdefault("PORT", "8000")

import scripted  # noqa: E402
import uvicorn  # noqa: E402

from app import agents  # noqa: E402

agents.test_models = scripted.models()
uvicorn.run("app.main:app", port=int(os.environ["PORT"]), log_level="warning")
