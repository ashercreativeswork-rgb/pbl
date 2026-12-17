"""Test setup.

- Puts the repo root on sys.path so ``pytest tests/ -v`` works directly.
- Points the app at a throwaway SQLite file, so running the tests never
  writes test users/requests into your real ``aqua.db``.
"""
import os
import sys
import tempfile
from pathlib import Path

ROOT = str(Path(__file__).resolve().parent.parent)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

_TMP_DIR = tempfile.mkdtemp(prefix="aquapriority-test-")
os.environ["DATABASE_PATH"] = os.path.join(_TMP_DIR, "test_aqua.db")
# Tests never call external services: no ORS key, no public OSRM, no SMS.
os.environ["USE_PUBLIC_OSRM"] = "false"
os.environ.pop("ORS_API_KEY", None)
os.environ.pop("DATABASE_URL", None)
os.environ.pop("TWILIO_ACCOUNT_SID", None)
os.environ["APP_ENV"] = "development"


import pytest  # noqa: E402


# Set TEST_DATABASE_URL=postgresql://... to run the whole suite on Postgres
# (CI does this with a Postgres service container).
_PG_URL = os.environ.get("TEST_DATABASE_URL", "")


@pytest.fixture(autouse=True)
def _fresh_database(tmp_path, monkeypatch):
    """Every test gets its own freshly seeded database (no cross-test state)."""
    monkeypatch.setenv("DATABASE_PATH", str(tmp_path / "aqua.db"))
    # Most tests file several requests from the demo resident; the one-open-
    # request limit has its own tests in test_trust.py.
    monkeypatch.setenv("MAX_OPEN_REQUESTS", "0")
    if _PG_URL:
        import psycopg

        import app as app_pkg

        with psycopg.connect(_PG_URL, autocommit=True) as conn:
            conn.execute("DROP SCHEMA public CASCADE")
            conn.execute("CREATE SCHEMA public")
        app_pkg._initialised.clear()
        monkeypatch.setenv("DATABASE_URL", _PG_URL)
    yield
