"""AquaPriority Flask application factory.

- Config comes from environment variables (app/config.py, `.env.example`).
- Database: Postgres when DATABASE_URL is set (production / Vercel),
  otherwise a local SQLite file (development). See app/db.py.
- On the first request of each server instance the schema is applied,
  missing columns are added, and seed data is ensured (idempotent).
- Security headers (CSP allowing the map library + tile server), secure
  session cookies in production, JSON/HTML error handlers.
"""
from __future__ import annotations

import logging
import os
import threading
from pathlib import Path
from urllib.parse import urlparse

from flask import Flask, g

from app import config as app_config
from app.db import Database

BASE_DIR = Path(__file__).resolve().parent.parent
SCHEMA_PATH = BASE_DIR / "schema.sql"
DB_PATH = BASE_DIR / "aqua.db"

# Columns added after the first release: (table, column, SQL type).
# Existing databases get them via ALTER TABLE on startup.
_ADDED_COLUMNS = [
    ("localities", "lat", "REAL"), ("localities", "lng", "REAL"),
    ("users", "active", "INTEGER NOT NULL DEFAULT 1"),
    ("tankers", "operator_id", "INTEGER"),
    ("tankers", "base_lat", "REAL"), ("tankers", "base_lng", "REAL"),
    ("tankers", "current_lat", "REAL"), ("tankers", "current_lng", "REAL"),
    ("tankers", "location_updated_at", "TEXT"),
    ("requests", "lat", "REAL"), ("requests", "lng", "REAL"),
    ("requests", "address", "TEXT"),
    ("deliveries", "route_duration_min", "REAL"),
    ("deliveries", "route_geometry", "TEXT"),
    ("deliveries", "route_provider", "TEXT"),
    ("deliveries", "cancel_reason", "TEXT"),
    ("deliveries", "trip_id", "INTEGER"),
    ("deliveries", "stop_seq", "INTEGER"),
    ("requests", "verified", "INTEGER NOT NULL DEFAULT 0"),
    ("requests", "verified_at", "TEXT"),
    ("requests", "duplicate_of", "INTEGER"),
    ("requests", "reject_reason", "TEXT"),
]

# Status CHECK constraints widened since the first release (Postgres can
# replace them in place; SQLite cannot, so old local files keep the old
# rule and cancelling there reports how to recreate the file).
_STATUS_CHECKS = {
    "requests": ("requested", "prioritized", "allocated", "dispatched",
                 "en_route", "fulfilled", "partial", "cancelled"),
    "deliveries": ("prioritized", "dispatched", "en_route", "fulfilled", "cancelled"),
}

_init_lock = threading.Lock()
_initialised: set[str] = set()


def _open_db(app) -> Database:
    return Database(app.config.get("DATABASE_URL") or "",
                    sqlite_path=app.config["DATABASE"])


def get_db() -> Database:
    """Per-request database connection (stored on flask.g)."""
    if "db" not in g:
        from flask import current_app

        g.db = _open_db(current_app)
    return g.db


def close_db(e=None):
    db = g.pop("db", None)
    if db is not None:
        try:
            if e is not None:
                db.rollback()
        finally:
            db.close()


_PG_INIT_LOCK = 727274  # arbitrary app-wide advisory-lock id


def init_db(db: Database) -> None:
    """Apply schema.sql and add any columns introduced since (idempotent)."""
    db.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
    columns: dict[str, set[str]] = {}
    for table, column, sql_type in _ADDED_COLUMNS:
        if table not in columns:
            columns[table] = db.columns(table)          # one query per table
        if column not in columns[table]:
            if db.is_postgres:
                sql_type = sql_type.replace("REAL", "DOUBLE PRECISION")
            db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {sql_type}")
            columns[table].add(column)
    # Indexes on migrated columns can only be created after the columns exist.
    db.execute("CREATE INDEX IF NOT EXISTS idx_deliveries_trip ON deliveries(trip_id)")
    if db.is_postgres:
        for table, values in _STATUS_CHECKS.items():
            row = db.execute(
                "SELECT pg_get_constraintdef(oid) FROM pg_constraint "
                "WHERE conname = ? AND conrelid = to_regclass(?)",
                (f"{table}_status_check", table)).fetchone()
            if row is not None and all(f"'{v}'" in row[0] for v in values):
                continue                                  # already up to date
            allowed = ", ".join(f"'{v}'" for v in values)
            db.execute(f"ALTER TABLE {table} DROP CONSTRAINT IF EXISTS {table}_status_check")
            db.execute(f"ALTER TABLE {table} ADD CONSTRAINT {table}_status_check "
                       f"CHECK (status IN ({allowed}))")
    db.commit()


def ensure_initialised(app) -> None:
    """Schema + seed once per process per database (cheap on warm starts).

    On Postgres a session advisory lock serialises this across server
    instances, so simultaneous cold starts on Vercel can't race each other
    creating tables or the first admin account.
    """
    key = app.config.get("DATABASE_URL") or app.config["DATABASE"]
    if key in _initialised:
        return
    with _init_lock:
        if key in _initialised:
            return
        db = _open_db(app)
        try:
            if db.is_postgres:
                db.execute("SELECT pg_advisory_lock(?)", (_PG_INIT_LOCK,))
            try:
                init_db(db)
                from app.core.seed import seed_db

                seed_db(db, app.config)
            finally:
                if db.is_postgres:
                    db.rollback()  # leave no open transaction before unlocking
                    db.execute("SELECT pg_advisory_unlock(?)", (_PG_INIT_LOCK,))
                    db.commit()
        finally:
            db.close()
        _initialised.add(key)


def _security_headers(app):
    tile_host = urlparse(app.config["MAP_TILE_URL"].replace("{s}", "a")).netloc
    tile_src = f"https://{tile_host}" if tile_host else ""
    # {s} subdomain tiles (a/b/c.tile...) -> allow the wildcard too
    if "{s}" in app.config["MAP_TILE_URL"] and tile_host.count(".") >= 2:
        tile_src += " https://*." + tile_host.split(".", 1)[1]
    csp = "; ".join([
        "default-src 'self'",
        "script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net",
        "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net",
        f"img-src 'self' data: blob: https://cdn.jsdelivr.net {tile_src}".strip(),
        "font-src 'self'",
        "connect-src 'self'",
        "frame-ancestors 'none'",
        "base-uri 'self'",
        "form-action 'self'",
    ])

    @app.after_request
    def add_headers(resp):
        resp.headers.setdefault("Content-Security-Policy", csp)
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("X-Frame-Options", "DENY")
        resp.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        resp.headers.setdefault("Permissions-Policy",
                                "geolocation=(self), camera=(), microphone=()")
        if app.config["SESSION_COOKIE_SECURE"]:
            resp.headers.setdefault(
                "Strict-Transport-Security",
                "max-age=31536000; includeSubDomains")
        return resp


def create_app(test_config: dict | None = None) -> Flask:
    app = Flask(
        __name__,
        template_folder=str(BASE_DIR / "templates"),
        static_folder=str(BASE_DIR / "static"),
    )
    app_config.load(app)
    # SQLite file location (ignored when DATABASE_URL points at Postgres).
    # On Vercel without DATABASE_URL the only writable place is /tmp,
    # but that is wiped constantly -> production refuses to start that way.
    app.config["DATABASE"] = os.environ.get("DATABASE_PATH") or str(DB_PATH)
    if test_config:
        app.config.update(test_config)
    if app_config.is_production() and not app.config["DATABASE_URL"] \
            and not app.config.get("TESTING"):
        raise RuntimeError(
            "DATABASE_URL is required in production (e.g. a Neon Postgres "
            "connection string). SQLite files do not persist on Vercel.")

    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"))
    app.teardown_appcontext(close_db)
    _security_headers(app)

    @app.before_request
    def _init_once():
        # Static files and health probes never touch the database.
        from flask import request
        if request.endpoint in ("static", "auth.healthz", "push.service_worker"):
            return
        ensure_initialised(app)

    @app.context_processor
    def _inject_map_config():
        return {"map_config": {
            "tileUrl": app.config["MAP_TILE_URL"],
            "attribution": app.config["MAP_TILE_ATTRIBUTION"],
            "center": [app.config["MAP_CENTER_LAT"], app.config["MAP_CENTER_LNG"]],
            "depot": {"name": app.config["DEPOT_NAME"],
                      "lat": app.config["DEPOT_LAT"],
                      "lng": app.config["DEPOT_LNG"]},
        }}

    from app.auth import auth_bp
    from app.main import main_bp, register_error_handlers
    from app.routes_admin import admin_bp
    from app.routes_maps import maps_bp
    from app.routes_operator import operator_bp
    from app.routes_proof import proof_bp
    from app.routes_push import push_bp
    from app.routes_resident import resident_bp

    app.register_blueprint(auth_bp)
    app.register_blueprint(resident_bp)
    app.register_blueprint(operator_bp)
    app.register_blueprint(admin_bp)
    app.register_blueprint(maps_bp)
    app.register_blueprint(proof_bp)
    app.register_blueprint(push_bp)
    if not any(rule.rule == "/" for rule in app.url_map.iter_rules()):
        app.register_blueprint(main_bp)
    register_error_handlers(app)

    @app.cli.command("init-db")
    def init_db_command():
        """Create tables and seed data now: `flask --app wsgi init-db`."""
        ensure_initialised(app)
        print("Database ready.")

    # Initialise eagerly for local dev/tests so the first page is fast.
    if not app_config.is_production():
        ensure_initialised(app)
    return app
