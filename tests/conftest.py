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


import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def _fresh_database(tmp_path, monkeypatch):
    """Every test gets its own freshly seeded database (no cross-test state)."""
    monkeypatch.setenv("DATABASE_PATH", str(tmp_path / "aqua.db"))
    yield
