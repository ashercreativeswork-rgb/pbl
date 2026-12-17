"""Rate limiting backed by the database.

Serverless instances share no memory, so counters live in the
`rate_limit_hits` table: a sliding window of hit timestamps per bucket
(endpoint + client IP). Expired hits are pruned as we go.

    @rate_limit(config_name="login")
    def login(): ...
"""
from __future__ import annotations

import random
import time
from dataclasses import dataclass
from functools import wraps

from flask import current_app, jsonify, request


@dataclass(frozen=True)
class RateLimitConfig:
    limit: int
    window_seconds: int


DEFAULT_LIMITS = {
    "login": RateLimitConfig(limit=10, window_seconds=60),
    "register": RateLimitConfig(limit=5, window_seconds=600),
    "geocode": RateLimitConfig(limit=30, window_seconds=60),
    "submit": RateLimitConfig(limit=10, window_seconds=600),
    "location": RateLimitConfig(limit=120, window_seconds=60),
    "api_default": RateLimitConfig(limit=100, window_seconds=60),
}


def client_ip() -> str:
    """Real client IP behind Vercel's proxy (x-real-ip / x-forwarded-for)."""
    ip = request.headers.get("X-Real-IP") or ""
    if not ip:
        fwd = request.headers.get("X-Forwarded-For", "")
        ip = fwd.split(",")[0].strip()
    return ip or request.remote_addr or "unknown"


def _check(bucket: str, cfg: RateLimitConfig) -> tuple[bool, int]:
    from app import get_db

    db = get_db()
    now = time.time()
    cutoff = now - cfg.window_seconds
    db.execute("DELETE FROM rate_limit_hits WHERE bucket = ? AND hit_at < ?",
               (bucket, cutoff))
    if random.random() < 0.02:  # occasionally purge all stale buckets
        db.execute("DELETE FROM rate_limit_hits WHERE hit_at < ?", (now - 86400,))
    used = db.execute("SELECT COUNT(*), MIN(hit_at) FROM rate_limit_hits "
                      "WHERE bucket = ?", (bucket,)).fetchone()
    count, oldest = int(used[0]), used[1]
    if count >= cfg.limit:
        db.commit()
        retry = int((oldest or now) + cfg.window_seconds - now) + 1
        return False, max(retry, 1)
    db.execute("INSERT INTO rate_limit_hits (bucket, hit_at) VALUES (?, ?)",
               (bucket, now))
    db.commit()
    return True, 0


def rate_limit(config_name: str = "api_default", methods=("POST",)):
    """Decorator. Limits only the given HTTP methods (default: POST)."""
    def decorator(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            if (current_app.config.get("TESTING")
                    or not current_app.config.get("RATELIMIT_ENABLED", True)
                    or request.method not in methods):
                return fn(*args, **kwargs)
            cfg = DEFAULT_LIMITS.get(config_name, DEFAULT_LIMITS["api_default"])
            bucket = f"{config_name}:{client_ip()}"
            allowed, retry = _check(bucket, cfg)
            if not allowed:
                resp = jsonify({"error": "Too many attempts. Please wait and try again.",
                                "retry_after": retry})
                resp.status_code = 429
                resp.headers["Retry-After"] = str(retry)
                return resp
            return fn(*args, **kwargs)
        return wrapper
    return decorator
