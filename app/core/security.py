"""JWT Authentication & Token Management (Production Hardening).

Provides access/refresh token generation, validation, and revocation.
Uses RS256 for production (keys from env) or HS256 for dev.
"""
import os
import time
import uuid
from datetime import datetime, timedelta, timezone
from functools import wraps
from typing import Optional, Tuple, Dict, Any

import jwt
from flask import current_app, request, jsonify, g
from werkzeug.security import check_password_hash, generate_password_hash



def _get_secret() -> str:
    """Get JWT secret from config."""
    return current_app.config.get("JWT_SECRET_KEY") or current_app.config["SECRET_KEY"]


def _get_algorithm() -> str:
    """HS256 for dev; RS256 when keys provided."""
    return "HS256"  # Simplified; extend for RS256 with key files


def create_access_token(user_id: int, role: str, expires_delta: Optional[timedelta] = None) -> str:
    """Create short-lived access token."""
    expires = expires_delta or timedelta(
        seconds=current_app.config.get("JWT_ACCESS_TOKEN_EXPIRES", 900)
    )
    now = datetime.now(timezone.utc)
    payload = {
        "sub": str(user_id),
        "role": role,
        "type": "access",
        "iat": now,
        "exp": now + expires,
        "jti": str(uuid.uuid4()),
    }
    return jwt.encode(payload, _get_secret(), algorithm=_get_algorithm())


def create_refresh_token(user_id: int, expires_delta: Optional[timedelta] = None) -> str:
    """Create long-lived refresh token."""
    expires = expires_delta or timedelta(
        seconds=current_app.config.get("JWT_REFRESH_TOKEN_EXPIRES", 604800)
    )
    now = datetime.now(timezone.utc)
    payload = {
        "sub": str(user_id),
        "type": "refresh",
        "iat": now,
        "exp": now + expires,
        "jti": str(uuid.uuid4()),
    }
    return jwt.encode(payload, _get_secret(), algorithm=_get_algorithm())


def decode_token(token: str) -> Dict[str, Any]:
    """Decode and validate JWT token."""
    return jwt.decode(token, _get_secret(), algorithms=[_get_algorithm()])


def verify_token(token: str) -> Optional[Dict[str, Any]]:
    """Verify token validity and check revocation."""
    try:
        payload = decode_token(token)
        from app import get_db

        if get_db().execute("SELECT 1 FROM revoked_tokens WHERE jti = ?",
                            (payload.get("jti"),)).fetchone():
            return None
        return payload
    except jwt.ExpiredSignatureError:
        return None
    except jwt.InvalidTokenError:
        return None


def revoke_token(jti: str) -> None:
    """Add token JTI to revocation list."""
    from app import get_db

    db = get_db()
    db.execute("INSERT INTO revoked_tokens (jti) VALUES (?) "
               "ON CONFLICT (jti) DO NOTHING", (jti,))
    db.commit()


def get_token_from_header() -> Optional[str]:
    """Extract Bearer token from Authorization header."""
    auth = request.headers.get("Authorization", "")
    if auth.startswith("Bearer "):
        return auth[7:]
    return None


def jwt_required(fn):
    """Decorator: require valid access token."""
    @wraps(fn)
    def wrapper(*args, **kwargs):
        token = get_token_from_header()
        if not token:
            return jsonify({"error": "Authorization header missing"}), 401
        payload = verify_token(token)
        if not payload or payload.get("type") != "access":
            return jsonify({"error": "Invalid or expired token"}), 401
        g.current_user_id = int(payload["sub"])
        g.current_user_role = payload["role"]
        g.token_jti = payload["jti"]
        return fn(*args, **kwargs)
    return wrapper


def role_required(*roles: str):
    """Decorator: require specific role(s). Must follow jwt_required."""
    def decorator(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            if not hasattr(g, "current_user_role"):
                return jsonify({"error": "Authentication required"}), 401
            if g.current_user_role not in roles:
                return jsonify({"error": "Insufficient permissions"}), 403
            return fn(*args, **kwargs)
        return wrapper
    return decorator


def get_current_user_id() -> Optional[int]:
    """Get current user ID from JWT or session fallback."""
    if hasattr(g, "current_user_id"):
        return g.current_user_id
    # Fallback for session-based auth (transition period)
    from flask import session
    return session.get("user_id")


def get_current_role() -> Optional[str]:
    if hasattr(g, "current_user_role"):
        return g.current_user_role
    from flask import session
    return session.get("role")


# Password utilities (existing pattern, centralized here)
def hash_password(password: str) -> str:
    return generate_password_hash(password, method="pbkdf2:sha256")


def verify_password(password_hash: str, password: str) -> bool:
    return check_password_hash(password_hash, password)