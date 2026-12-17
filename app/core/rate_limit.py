"""Rate Limiting (Production Hardening).

In-memory sliding window rate limiter with configurable limits per endpoint.
For production, replace with Redis-backed implementation.
"""
import time
import threading
from collections import defaultdict, deque
from dataclasses import dataclass, field
from functools import wraps
from typing import Callable, Dict, Optional, Tuple

from flask import current_app, request, jsonify, g


@dataclass
class RateLimitConfig:
    """Rate limit configuration for an endpoint."""
    limit: int
    window_seconds: int
    key_func: Callable[[], str] = lambda: request.remote_addr or "unknown"
    exempt_when: Callable[[], bool] = lambda: False


# Default limits (can be overridden in config)
DEFAULT_LIMITS: Dict[str, RateLimitConfig] = {
    "login": RateLimitConfig(limit=5, window_seconds=60),
    "register": RateLimitConfig(limit=3, window_seconds=300),
    "api_default": RateLimitConfig(limit=100, window_seconds=60),
    "api_admin": RateLimitConfig(limit=200, window_seconds=60),
}


# In-memory storage: {key: [(timestamp, count), ...]}
_request_history: Dict[str, deque] = defaultdict(deque)
_history_lock = threading.Lock()


def _get_client_key(config: RateLimitConfig) -> str:
    """Generate rate limit key for current request."""
    endpoint = request.endpoint or "unknown"
    client_id = config.key_func()
    return f"{endpoint}:{client_id}"


def _clean_old_entries(key: str, window_seconds: int) -> None:
    """Remove entries older than the window."""
    now = time.time()
    cutoff = now - window_seconds
    history = _request_history[key]
    # Remove from front while oldest is expired
    while history and history[0][0] < cutoff:
        history.popleft()


def _check_rate_limit(key: str, limit: int, window_seconds: int) -> Tuple[bool, int, int]:
    """Check if request is within rate limit. Returns (allowed, remaining, reset_seconds)."""
    with _history_lock:
        _clean_old_entries(key, window_seconds)
        history = _request_history[key]
        current_count = len(history)
        remaining = max(0, limit - current_count)

        if current_count >= limit:
            # Rate limited
            oldest = history[0][0] if history else time.time()
            reset_seconds = int(oldest + window_seconds - time.time()) + 1
            return False, 0, max(reset_seconds, 1)

        # Allow request
        history.append((time.time(), 1))
        reset_seconds = int(time.time() + window_seconds)
        return True, remaining, reset_seconds


def rate_limit(
    limit: Optional[int] = None,
    window_seconds: Optional[int] = None,
    key_func: Optional[Callable[[], str]] = None,
    exempt_when: Optional[Callable[[], bool]] = None,
    config_name: Optional[str] = None,
):
    """Decorator to apply rate limiting to a route."""
    def decorator(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            # Skip rate limiting in test mode
            if current_app.config.get('TESTING', False) or \
                    not current_app.config.get('RATELIMIT_ENABLED', True):
                return fn(*args, **kwargs)

            # Resolve config
            if config_name and config_name in DEFAULT_LIMITS:
                config = DEFAULT_LIMITS[config_name]
            else:
                config = RateLimitConfig(
                    limit=limit or current_app.config.get("RATE_LIMIT_DEFAULT_LIMIT", 100),
                    window_seconds=window_seconds or current_app.config.get("RATE_LIMIT_DEFAULT_WINDOW", 60),
                    key_func=key_func or (lambda: request.remote_addr or "unknown"),
                    exempt_when=exempt_when or (lambda: False),
                )

            # Check exemption
            if config.exempt_when():
                return fn(*args, **kwargs)

            # Check rate limit
            key = _get_client_key(config)
            allowed, remaining, reset_seconds = _check_rate_limit(key, config.limit, config.window_seconds)

            # Block BEFORE running the view, otherwise a "blocked" login
            # would still sign the user in (and a blocked POST still writes).
            if not allowed:
                resp = jsonify({
                    "error": "Too many attempts. Please wait and try again.",
                    "retry_after": reset_seconds,
                })
                resp.status_code = 429
                resp.headers["Retry-After"] = str(reset_seconds)
                return resp

            from flask import make_response
            response = make_response(fn(*args, **kwargs))
            response.headers["X-RateLimit-Limit"] = str(config.limit)
            response.headers["X-RateLimit-Remaining"] = str(max(remaining - 1, 0))
            response.headers["X-RateLimit-Reset"] = str(reset_seconds)
            return response
        return wrapper
    return decorator


def get_rate_limit_status(config_name: str = "api_default") -> Dict[str, int]:
    """Get current rate limit status for a client."""
    config = DEFAULT_LIMITS.get(config_name, DEFAULT_LIMITS["api_default"])
    key = _get_client_key(config)
    _clean_old_entries(key, config.window_seconds)
    current = len(_request_history[key])
    return {
        "limit": config.limit,
        "remaining": max(0, config.limit - current),
        "used": current,
        "window_seconds": config.window_seconds,
    }


def clear_rate_limit(key: Optional[str] = None) -> None:
    """Clear rate limit data (for testing/admin)."""
    with _history_lock:
        if key:
            _request_history.pop(key, None)
        else:
            _request_history.clear()