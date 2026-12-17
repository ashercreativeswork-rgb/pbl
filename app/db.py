"""Database adapter: one API over SQLite (local dev) and Postgres (production).

Set ``DATABASE_URL`` to a Postgres URL (e.g. Neon / Supabase / Vercel
Postgres) and the app uses Postgres; leave it unset and a local SQLite
file is used. Route code writes SQLite-style SQL with ``?`` placeholders
and ``datetime('now')``; this module translates for Postgres.

    db = get_db()
    row = db.execute("SELECT * FROM users WHERE id = ?", (uid,)).fetchone()
    row["username"], row[0], dict(row)          # all work on both engines
    new_id = db.insert("INSERT INTO tankers (reg_no) VALUES (?)", ("KA-1",))
"""
from __future__ import annotations

import os
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent

_PG_NOW = "to_char((now() at time zone 'utc'), 'YYYY-MM-DD HH24:MI:SS')"


def utc_now() -> str:
    """Current UTC time as the 'YYYY-MM-DD HH:MM:SS' text the schema stores."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def parse_ts(value: str | None) -> datetime | None:
    """Parse a stored timestamp string back into an aware UTC datetime."""
    if not value:
        return None
    try:
        return datetime.strptime(str(value)[:19], "%Y-%m-%d %H:%M:%S").replace(
            tzinfo=timezone.utc)
    except ValueError:
        return None


class Row(dict):
    """dict row that also supports positional access (row[0]) like sqlite3.Row."""

    def __init__(self, columns, values):
        super().__init__(zip(columns, values))
        self._values = tuple(values)

    def __getitem__(self, key):
        if isinstance(key, int):
            return self._values[key]
        return super().__getitem__(key)

    def keys(self):  # noqa: D401 - mirror sqlite3.Row
        return list(super().keys())


class _Cursor:
    def __init__(self, cur):
        self._cur = cur
        self.rowcount = cur.rowcount
        self.lastrowid = getattr(cur, "lastrowid", None)

    def _cols(self):
        return [d[0] for d in (self._cur.description or [])]

    def fetchone(self):
        r = self._cur.fetchone()
        return None if r is None else Row(self._cols(), r)

    def fetchall(self):
        cols = self._cols()
        return [Row(cols, r) for r in self._cur.fetchall()]

    def __iter__(self):
        return iter(self.fetchall())


def _translate_pg(sql: str) -> str:
    """SQLite-flavoured SQL -> Postgres SQL."""
    sql = sql.replace("datetime('now')", _PG_NOW)
    # '?' -> '%s' outside string literals. Every literal '%' must become
    # '%%' (psycopg parses '%' even inside quoted strings).
    out, in_str = [], False
    for ch in sql:
        if ch == "'":
            in_str = not in_str
        if ch == "%":
            out.append("%%")
        elif ch == "?" and not in_str:
            out.append("%s")
        else:
            out.append(ch)
    return "".join(out)


def _schema_for_pg(script: str) -> str:
    script = re.sub(r"(?im)^\s*PRAGMA[^;]*;", "", script)
    script = script.replace("INTEGER PRIMARY KEY AUTOINCREMENT", "SERIAL PRIMARY KEY")
    script = re.sub(r"\bREAL\b", "DOUBLE PRECISION", script)
    script = script.replace("(datetime('now'))", f"({_PG_NOW})")
    return script


class Database:
    """Thin connection wrapper with engine-specific translation."""

    def __init__(self, url: str | None = None, sqlite_path: str | None = None):
        url = url if url is not None else os.environ.get("DATABASE_URL", "")
        if url.startswith(("postgres://", "postgresql://")):
            import psycopg  # installed in production via requirements.txt

            self.engine = "postgres"
            self._conn = psycopg.connect(url, autocommit=False)
            self.IntegrityError = psycopg.IntegrityError
        else:
            self.engine = "sqlite"
            path = sqlite_path or url.replace("sqlite:///", "") or str(
                BASE_DIR / "aqua.db")
            self._conn = sqlite3.connect(path)
            self._conn.execute("PRAGMA foreign_keys = ON")
            self.IntegrityError = sqlite3.IntegrityError

    @property
    def is_postgres(self) -> bool:
        return self.engine == "postgres"

    def execute(self, sql: str, params=()) -> _Cursor:
        if self.is_postgres:
            sql = _translate_pg(sql)
        cur = self._conn.cursor()
        cur.execute(sql, tuple(params))
        return _Cursor(cur)

    def insert(self, sql: str, params=()) -> int:
        """Run an INSERT and return the new row id on either engine."""
        if self.is_postgres:
            cur = self.execute(sql.rstrip().rstrip(";") + " RETURNING id", params)
            return int(cur.fetchone()[0])
        return int(self.execute(sql, params).lastrowid)

    def executescript(self, script: str) -> None:
        if self.is_postgres:
            script = _schema_for_pg(script)
            # Drop "-- comment" lines, then run statement by statement.
            script = "\n".join(ln for ln in script.splitlines()
                               if not ln.strip().startswith("--"))
            with self._conn.cursor() as cur:
                for stmt in (s.strip() for s in script.split(";")):
                    if stmt:
                        cur.execute(stmt)
        else:
            self._conn.executescript(script)

    def refresh_wait_and_priority(self, statuses) -> None:
        """One UPDATE: wait_hours = hours since created_at, then
        priority_score = 0.5*severity + 0.3*wait_hours + 0.2*population/1000
        (same formula as algorithms.priority_heap.priority_score)."""
        ph = ",".join("?" * len(statuses))
        if self.is_postgres:
            wait = ("GREATEST(0, EXTRACT(EPOCH FROM ((now() at time zone 'utc') - "
                    "created_at::timestamp)) / 3600.0)")
            self.execute(
                f"UPDATE requests SET wait_hours = ROUND(({wait})::numeric, 2) "
                f"WHERE status IN ({ph})", statuses)
            self.execute(
                "UPDATE requests SET priority_score = ROUND((0.5 * severity + "
                "0.3 * wait_hours + 0.2 * population_served / 1000.0)::numeric, 2) "
                f"WHERE status IN ({ph})", statuses)
        else:
            self.execute(
                "UPDATE requests SET wait_hours = ROUND(MAX(0, (julianday('now') - "
                "julianday(created_at)) * 24.0), 2) "
                f"WHERE status IN ({ph})", statuses)
            self.execute(
                "UPDATE requests SET priority_score = ROUND(0.5 * severity + "
                "0.3 * wait_hours + 0.2 * population_served / 1000.0, 2) "
                f"WHERE status IN ({ph})", statuses)

    def columns(self, table: str) -> set[str]:
        if self.is_postgres:
            rows = self.execute(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_schema = current_schema() AND table_name = ?",
                (table,)).fetchall()
            return {r[0] for r in rows}
        return {r[1] for r in self.execute(f"PRAGMA table_info({table})").fetchall()}

    def commit(self):
        self._conn.commit()

    def rollback(self):
        self._conn.rollback()

    def close(self):
        self._conn.close()
