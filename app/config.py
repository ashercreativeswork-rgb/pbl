"""Runtime configuration, read from environment variables.

Locally, values can live in a `.env` file (loaded automatically if
python-dotenv is installed). On Vercel, set them under
Project -> Settings -> Environment Variables. See `.env.example`.
"""
from __future__ import annotations

import os

try:  # optional convenience for local development
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:  # pragma: no cover
    pass


def _bool(name: str, default: bool) -> bool:
    val = os.environ.get(name)
    if val is None or val == "":
        return default
    return val.strip().lower() in ("1", "true", "yes", "on")


def _float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except ValueError:
        return default


def env() -> str:
    """'production' on Vercel (or when APP_ENV=production), else 'development'."""
    explicit = os.environ.get("APP_ENV")
    if explicit:
        return explicit.strip().lower()
    return "production" if os.environ.get("VERCEL") else "development"


def is_production() -> bool:
    return env() == "production"


def load(app) -> None:
    """Populate app.config from the environment."""
    prod = is_production()
    secret = os.environ.get("SECRET_KEY")
    if prod and (not secret or len(secret) < 32):
        raise RuntimeError(
            "SECRET_KEY must be set to a random string of 32+ characters in "
            "production (Vercel -> Settings -> Environment Variables).")

    app.config.update(
        APP_ENV=env(),
        SECRET_KEY=secret or "dev-only-change-me-not-for-production-use",
        JWT_SECRET_KEY=os.environ.get("JWT_SECRET_KEY") or secret
        or "dev-only-jwt-secret-change-me-32chars!!",
        DATABASE_URL=os.environ.get("DATABASE_URL", ""),
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=prod,
        PERMANENT_SESSION_LIFETIME=60 * 60 * 12,
        MAX_CONTENT_LENGTH=1 * 1024 * 1024,
        RATELIMIT_ENABLED=_bool("RATELIMIT_ENABLED", True),
        # Seed demo accounts/tankers/requests only outside production by default.
        SEED_DEMO_DATA=_bool("SEED_DEMO_DATA", not prod),
        ADMIN_USERNAME=os.environ.get("ADMIN_USERNAME", ""),
        ADMIN_PASSWORD=os.environ.get("ADMIN_PASSWORD", ""),
        # ---- Maps & routing -------------------------------------------------
        ORS_API_KEY=os.environ.get("ORS_API_KEY", ""),
        ORS_PROFILE=os.environ.get("ORS_PROFILE", "driving-hgv"),
        # HeiGIT moved openrouteservice from api.openrouteservice.org (removed
        # 2026-11-24) to api.heigit.org; same key works there.
        ORS_BASE_URL=os.environ.get("ORS_BASE_URL", "https://api.heigit.org"),
        TOMTOM_API_KEY=os.environ.get("TOMTOM_API_KEY", ""),
        # Loaded tanker weight in kg, used for truck routing (10,000 L water ≈ 10 t + vehicle).
        TOMTOM_VEHICLE_WEIGHT=_float("TOMTOM_VEHICLE_WEIGHT", 16000),
        # Trust: open requests one resident account may have at once (0 = no limit),
        # how close two homes' pins must be to be flagged as a possible duplicate,
        # and whether auto-allocate waits for an admin to verify each request.
        MAX_OPEN_REQUESTS=int(_float("MAX_OPEN_REQUESTS", 1)),
        DUPLICATE_RADIUS_M=_float("DUPLICATE_RADIUS_M", 40),
        REQUIRE_VERIFICATION=_bool("REQUIRE_VERIFICATION", False),
        # Multi-stop trips: riders must be within this distance of the most urgent stop.
        TRIP_RADIUS_KM=_float("TRIP_RADIUS_KM", 2.0),
        TRIP_MAX_STOPS=int(_float("TRIP_MAX_STOPS", 5)),
        # Proof of delivery: the driver must confirm within this distance of the pin.
        POD_GEOFENCE_M=_float("POD_GEOFENCE_M", 150),
        VAPID_PUBLIC_KEY=os.environ.get("VAPID_PUBLIC_KEY", ""),
        VAPID_PRIVATE_KEY=os.environ.get("VAPID_PRIVATE_KEY", ""),
        VAPID_SUBJECT=os.environ.get("VAPID_SUBJECT", ""),
        OSRM_URL=os.environ.get("OSRM_URL", "https://router.project-osrm.org"),
        USE_PUBLIC_OSRM=_bool("USE_PUBLIC_OSRM", True),
        NOMINATIM_URL=os.environ.get("NOMINATIM_URL",
                                     "https://nominatim.openstreetmap.org"),
        CONTACT_EMAIL=os.environ.get("CONTACT_EMAIL", ""),
        MAP_TILE_URL=os.environ.get(
            "MAP_TILE_URL", "https://tile.openstreetmap.org/{z}/{x}/{y}.png"),
        MAP_TILE_ATTRIBUTION=os.environ.get(
            "MAP_TILE_ATTRIBUTION",
            '&copy; <a href="https://www.openstreetmap.org/copyright">'
            "OpenStreetMap</a> contributors"),
        DEPOT_NAME=os.environ.get("DEPOT_NAME", "Central depot"),
        DEPOT_LAT=_float("DEPOT_LAT", 12.8869),
        DEPOT_LNG=_float("DEPOT_LNG", 74.8418),
        MAP_CENTER_LAT=_float("MAP_CENTER_LAT", 12.8700),
        MAP_CENTER_LNG=_float("MAP_CENTER_LNG", 74.8430),
        SERVICE_RADIUS_KM=_float("SERVICE_RADIUS_KM", 40.0),
        # ---- SMS notifications (Twilio) -------------------------------------
        TWILIO_ACCOUNT_SID=os.environ.get("TWILIO_ACCOUNT_SID", ""),
        TWILIO_AUTH_TOKEN=os.environ.get("TWILIO_AUTH_TOKEN", ""),
        TWILIO_FROM_NUMBER=os.environ.get("TWILIO_FROM_NUMBER", ""),
        PUBLIC_BASE_URL=os.environ.get("PUBLIC_BASE_URL", ""),
        HTTP_TIMEOUT=_float("HTTP_TIMEOUT", 6.0),
    )
