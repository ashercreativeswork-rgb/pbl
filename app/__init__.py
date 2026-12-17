"""AquaPriority Flask application factory — Mayank (W1).

Responsibilities:
  - per-request SQLite connection on flask.g (get_db / close_db)
  - init_db() applies schema.sql (CREATE ... IF NOT EXISTS — idempotent,
    so aqua.db persists across restarts; the file is gitignored)
  - registers the auth blueprint plus the portal blueprints
  - registers W1's root-route fallback only when nobody else claimed "/"
  - wires JSON/HTML error handlers (400/401/403/404/409)
  - runs the idempotent seed on startup (10 localities, 3 tankers,
    25-node/40-edge graph as data, 3 demo accounts)
  - runs Alembic migrations on startup
  - configures security headers, metrics, structured logging
"""
import os
import sqlite3
from pathlib import Path

from flask import Flask, g

# Optional production extras. The app must boot with Flask alone
# (README: "pip install flask" is enough), so these are soft imports.
try:
    from flask_talisman import Talisman
except ImportError:  # pragma: no cover - optional dependency
    Talisman = None
try:
    from prometheus_client import REGISTRY
    from prometheus_flask_exporter import PrometheusMetrics
except ImportError:  # pragma: no cover - optional dependency
    REGISTRY = PrometheusMetrics = None

BASE_DIR = Path(__file__).resolve().parent.parent
DB_PATH = Path(os.environ.get("DATABASE_PATH") or BASE_DIR / "aqua.db")
SCHEMA_PATH = BASE_DIR / "schema.sql"


def get_db():
    """Return the per-request SQLite connection (stored on flask.g)."""
    if "db" not in g:
        from flask import current_app
        g.db = sqlite3.connect(current_app.config.get("DATABASE", str(DB_PATH)))
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys = ON")
    return g.db


def close_db(e=None):
    """Close the request-scoped connection (teardown_appcontext)."""
    db = g.pop("db", None)
    if db is not None:
        db.close()


def init_db(db_path=None):
    """Create tables from schema.sql if they do not exist.

    schema.sql only uses CREATE TABLE/INDEX IF NOT EXISTS, so this never
    wipes data — existing aqua.db content survives every restart.
    """
    conn = sqlite3.connect(db_path or DB_PATH)
    try:
        conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
        conn.commit()
    finally:
        conn.close()


def create_app(test_config=None):
    # Templates/static live at the REPO ROOT (shared by all portals),
    # not inside the app/ package — point Flask at them explicitly.
    app = Flask(
        __name__,
        template_folder=str(BASE_DIR / "templates"),
        static_folder=str(BASE_DIR / "static"),
    )
    app.config["SECRET_KEY"] = os.environ.get("SECRET_KEY", "dev-only-change-me")
    # Read at call time so tests (or a deployment) can point elsewhere.
    app.config["DATABASE"] = os.environ.get("DATABASE_PATH") or str(DB_PATH)
    if test_config:
        app.config.update(test_config)

    # Security headers (only when flask-talisman is installed)
    if Talisman is not None:
        Talisman(
            app,
            force_https=False,  # Set True in production with HTTPS
            strict_transport_security=True,
            session_cookie_secure=False,  # Set True in production with HTTPS
            session_cookie_http_only=True,
            session_cookie_samesite='Lax',
            content_security_policy={
                'default-src': "'self'",
                'script-src': "'self' 'unsafe-inline'",
                'style-src': "'self' 'unsafe-inline'",
                'img-src': "'self' data:",
                'font-src': "'self'",
            },
        )

    # Prometheus metrics - only register in non-test mode, use module-level singleton
    if not app.config.get('TESTING', False) and PrometheusMetrics is not None:
        global _prometheus_metrics
        if '_prometheus_metrics' not in globals():
            _prometheus_metrics = PrometheusMetrics(app, registry=REGISTRY)
            if not hasattr(_prometheus_metrics, '_app_info_registered'):
                _prometheus_metrics.info('app_info', 'AquaPriority application info', version='1.0.0')
                _prometheus_metrics._app_info_registered = True
        metrics = _prometheus_metrics
    else:
        # In test mode, don't create PrometheusMetrics at all
        metrics = None

    app.teardown_appcontext(close_db)

    # Blueprints. Portal blueprints register FIRST so W3's resident
    # dashboard can claim "/" before W1's fallback (see below).
    from app.auth import auth_bp
    from app.main import main_bp, register_error_handlers
    from app.routes_admin import admin_bp
    from app.routes_operator import operator_bp
    from app.routes_resident import resident_bp

    app.register_blueprint(auth_bp)
    app.register_blueprint(resident_bp)
    app.register_blueprint(operator_bp)
    app.register_blueprint(admin_bp)

    # API.md gives "/" to W3's resident dashboard. This fallback only
    # registers when no other blueprint has claimed the root path, so
    # W3's merge simply takes over with zero route collision.
    if not any(rule.rule == "/" for rule in app.url_map.iter_rules()):
        app.register_blueprint(main_bp)

    # JSON {error, field?} for APIs, HTML fallback page for browsers.
    register_error_handlers(app)

    # Schema + idempotent seed data on startup.
    with app.app_context():
        init_db(app.config["DATABASE"])
        from app.core.seed import seed_db
        seed_db(get_db())  # closed by close_db() teardown

        # Run Alembic migrations (optional; schema.sql already created tables)
        try:
            from alembic.config import Config
            from alembic import command
            alembic_cfg = Config(str(BASE_DIR / "alembic.ini"))
            command.upgrade(alembic_cfg, "head")
        except ImportError:
            pass  # alembic not installed - schema.sql is the source of truth
        except Exception as e:
            app.logger.warning(f"Alembic migration failed: {e}")

        # Initialise in-memory DSA structures (Hash Map + BST)
        from app.core.dsa import init_dsa
        init_dsa()

    return app
