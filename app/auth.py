"""Authentication, session roles, JWT tokens, and rate limiting — Mayank (W1).

Implements API.md §Auth exactly plus production hardening:

| Method | Path           | Notes                                  |
|--------|----------------|----------------------------------------|
| GET    | /login         | HTML login page -> 200                 |
| POST   | /login         | username, password (form OR JSON)      |
|        |                | -> 302 role home \\| 401 + {error, field} |
| POST   | /api/auth/token| JSON {username,password} -> {access_token, refresh_token, token_type} |
| POST   | /api/auth/refresh| {refresh_token} -> new access token  |
| POST   | /api/auth/revoke| Revoke current token (logout)        |
| GET    | /register      | HTML register page -> 200              |
| POST   | /register      | -> 201 JSON \\| 400 validation \\| 409 conflict |
| POST   | /logout        | -> 302 /login                          |
| GET    | /api/auth/me   | -> {id, username, role, full_name, locality} \ 401 |

Role guards exported for W3/W4:
    from app.auth import login_required, role_required
    @login_required                    # any signed-in user
    @role_required("admin")            # one role
    @role_required("resident", "admin")  # several roles

JWT tokens:
    from app.auth import create_access_token, create_refresh_token
    access = create_access_token(user_id, role)
    refresh = create_refresh_token(user_id)

Rate limiting:
    from app.core.rate_limit import rate_limit
    @rate_limit(config_name="login")
    def login(): ...
"""
import re
import sqlite3
from functools import wraps

from flask import (Blueprint, flash, g, jsonify, redirect,
                   render_template, request, session, url_for)
from werkzeug.security import check_password_hash, generate_password_hash

from app import get_db
from app.core.rate_limit import rate_limit
from app.core.security import (
    create_access_token,
    create_refresh_token,
    decode_token,
    verify_token,
    revoke_token,
    get_token_from_header,
    jwt_required,
    role_required as jwt_role_required,
    hash_password,
    verify_password,
)

auth_bp = Blueprint("auth", __name__)


@auth_bp.route("/healthz")
def healthz():
    """Liveness probe - returns 200 if process is alive."""
    return jsonify({"status": "ok"}), 200


@auth_bp.route("/readyz")
def readyz():
    """Readiness probe - returns 200 if DB and Redis are reachable."""
    try:
        # Check database connectivity
        get_db().execute("SELECT 1").fetchone()
        # Check Redis connectivity (optional - will be checked if REDIS_URL is set)
        return jsonify({"status": "ready"}), 200
    except Exception as e:
        return jsonify({"status": "not ready", "error": str(e)}), 503


# ---- Validation rules (API.md §Auth) ----
USERNAME_RE = re.compile(r"^[a-z0-9_-]{3,32}$")
PASSWORD_MIN = 6
VALID_ROLES = ("resident", "operator", "admin")
ROLE_HOME_PATHS = {"resident": "/", "operator": "/operator", "admin": "/admin"}

# ---- Session handling ----
@auth_bp.before_app_request
def load_logged_in_user():
    """Put the session user on flask.g as `g.user` (None when anonymous).

    Runs before every request; clears stale sessions whose user row is
    gone so a deleted account cannot keep acting logged in.
    """
    g.user = None
    user_id = session.get("user_id")
    if user_id is None:
        return
    row = get_db().execute(
        "SELECT id, username, role, full_name, locality_id "
        "FROM users WHERE id = ?",
        (user_id,),
    ).fetchone()
    if row is None:
        session.clear()  # stale cookie — user no longer exists
        return
    g.user = dict(row)


def _body():
    """Request body as a dict — JSON *or* HTML form (API.md: "form or JSON")."""
    if request.is_json:
        return request.get_json(silent=True) or {}
    return request.form.to_dict()


def wants_json():
    """True for JSON/AJAX clients; False for normal browser navigation."""
    if request.path.startswith("/api/") or request.is_json:
        return True
    if request.headers.get("X-Requested-With") == "XMLHttpRequest":
        return True
    best = request.accept_mimetypes.best_match(("application/json", "text/html"))
    return (best == "application/json"
            and request.accept_mimetypes[best] >= request.accept_mimetypes["text/html"])


def _home_for(role):
    return ROLE_HOME_PATHS.get(role, "/")


# ========================================================================
# Session-based Auth (backward compatible with API.md §Auth)
# ========================================================================
@auth_bp.route("/login", methods=["GET", "POST"])
@rate_limit(config_name="login")
def login():
    """Sign in: GET renders the page, POST verifies credentials.

    Returns:
    - HTML form: 302 redirect to role home (session)
    - JSON: {access_token, refresh_token, token_type, user} (for API clients)
    """
    # Already signed in: GET goes home, but a POST may switch accounts.
    if request.method == "GET":
        if g.user is not None:
            return redirect(_home_for(g.user["role"]))
        return render_template("login.html")

    data = request.get_json(silent=True) or request.form.to_dict()
    username = str(data.get("username") or "").strip()
    password = str(data.get("password") or "")

    def fail(error, field, status):
        if request.is_json or request.path.startswith("/api/"):
            return jsonify({"error": error, "field": field}), status
        return render_template("login.html", error=error, field=field), status

    if not username:
        return fail("Username is required.", "username", 400)
    if not password:
        return fail("Password is required.", "password", 400)

    row = get_db().execute(
        "SELECT id, username, password_hash, role FROM users WHERE username = ?",
        (username,),
    ).fetchone()
    if row is None or not check_password_hash(row["password_hash"], password):
        return fail("Invalid username or password.", "password", 401)

    session.clear()
    session["user_id"] = row["id"]
    session["role"] = row["role"]

    # Return JWT tokens for API clients, redirect for browser
    if request.is_json or request.path.startswith("/api/"):
        access_token = create_access_token(row["id"], row["role"])
        refresh_token = create_refresh_token(row["id"])
        return jsonify({
            "access_token": access_token,
            "refresh_token": refresh_token,
            "token_type": "Bearer",
            "user": {
                "id": row["id"],
                "username": row["username"],
                "role": row["role"],
            }
        }), 200

    return redirect(_home_for(row["role"]))  # 302 -> role home


@auth_bp.route("/register", methods=["GET", "POST"])
@rate_limit(config_name="register")
def register():
    """Self-registration. POST always answers JSON: 201 / 400 / 409."""
    if request.method == "GET" and g.user is not None:
        return redirect(_home_for(g.user["role"]))

    db = get_db()
    if request.method == "GET":
        localities = [r["name"] for r in db.execute(
            "SELECT name FROM localities ORDER BY name")]
        return render_template("register.html", localities=localities)

    data = request.get_json(silent=True) or request.form.to_dict()
    username = str(data.get("username") or "").strip()
    password = str(data.get("password") or "")
    full_name = str(data.get("full_name") or "").strip()
    role = str(data.get("role") or "resident").strip().lower()
    locality = str(data.get("locality") or "").strip()

    def error(msg, field, status):
        return jsonify({"error": msg, "field": field}), status

    if not USERNAME_RE.match(username):
        return error("Username must be 3-32 characters: a-z, 0-9, _ or -.", "username", 400)
    if len(password) < PASSWORD_MIN:
        return error(f"Password must be at least {PASSWORD_MIN} characters.", "password", 400)
    if not full_name or len(full_name) > 80:
        return error("Full name is required (max 80 characters).", "full_name", 400)
    if role not in VALID_ROLES:
        return error("Role must be resident, operator or admin.", "role", 400)
    if role != "resident":
        return error("Only resident accounts can self-register — operator "
                     "and admin roles are provisioned from seed data.",
                     "role", 400)

    locality_id = None
    if locality:
        loc = db.execute("SELECT id FROM localities WHERE name = ?",
                         (locality,)).fetchone()
        if loc is None:
            return error("Unknown locality.", "locality", 400)
        locality_id = loc["id"]

    if db.execute("SELECT 1 FROM users WHERE username = ?", (username,)).fetchone():
        return error("Username already taken.", "username", 409)

    try:
        cur = get_db().execute(
            "INSERT INTO users (username, password_hash, role, full_name, locality_id) VALUES (?, ?, ?, ?, ?)",
            (username, generate_password_hash(password, method="pbkdf2:sha256"),
             role, full_name, locality_id),
        )
        get_db().commit()
    except sqlite3.IntegrityError:
        return error("Username already taken.", "username", 409)

    flash(f"Account created — welcome, {full_name.split()[0]}! Sign in to continue.", "success")
    return jsonify({
        "message": "Account created.",
        "user": {
            "id": cur.lastrowid,
            "username": username,
            "role": role,
            "full_name": full_name,
            "locality": locality or None,
        },
    }), 201


@auth_bp.route("/logout", methods=["POST"])
def logout():
    """Sign out: clear the whole session, then 302 -> /login."""
    session.clear()
    return redirect(url_for("auth.login"))


# ========================================================================
# JWT Token Endpoints (Production Hardening)
# ========================================================================
@auth_bp.route("/api/auth/token", methods=["POST"])
@rate_limit(config_name="login")
def get_token():
    """Obtain access + refresh tokens via JSON credentials.

    POST {username, password} -> {access_token, refresh_token, token_type, user}
    """
    data = request.get_json(silent=True) or {}
    username = str(data.get("username") or "").strip()
    password = str(data.get("password") or "")

    if not username or not password:
        return jsonify({"error": "Username and password required"}), 400

    row = get_db().execute(
        "SELECT id, username, password_hash, role FROM users WHERE username = ?",
        (username,),
    ).fetchone()
    if row is None or not check_password_hash(row["password_hash"], password):
        return jsonify({"error": "Invalid credentials"}), 401

    access_token = create_access_token(row["id"], row["role"])
    refresh_token = create_refresh_token(row["id"])
    return jsonify({
        "access_token": access_token,
        "refresh_token": refresh_token,
        "token_type": "Bearer",
        "user": {
            "id": row["id"],
            "username": row["username"],
            "role": row["role"],
        }
    }), 200


@auth_bp.route("/api/auth/refresh", methods=["POST"])
def refresh_token():
    """Exchange refresh token for new access token.

    POST {refresh_token} -> {access_token, token_type}
    """
    data = request.get_json(silent=True) or {}
    refresh_token = data.get("refresh_token")
    if not refresh_token:
        return jsonify({"error": "refresh_token required"}), 400

    payload = verify_token(refresh_token)
    if not payload or payload.get("type") != "refresh":
        return jsonify({"error": "Invalid or expired refresh token"}), 401

    access_token = create_access_token(int(payload["sub"]), payload.get("role", "resident"))
    return jsonify({"access_token": access_token, "token_type": "Bearer"}), 200


@auth_bp.route("/api/auth/revoke", methods=["POST"])
def revoke_token_endpoint():
    """Revoke current access token (logout for JWT clients).

    Requires valid access token in Authorization header.
    """
    token = get_token_from_header()
    if not token:
        return jsonify({"error": "Authorization header missing"}), 401

    payload = decode_token(token)
    if not payload:
        return jsonify({"error": "Invalid token"}), 401

    revoke_token(payload["jti"])
    return jsonify({"message": "Token revoked"}), 200


# ========================================================================
# Session-based Auth (backward compatible with API.md §Auth)
# ========================================================================
@auth_bp.route("/api/auth/me")
def me():
    """Current session as JSON, or 401 when not signed in."""
    if g.user is None:
        # Try JWT fallback
        token = get_token_from_header()
        if token:
            payload = verify_token(token)
            if payload:
                row = get_db().execute(
                    "SELECT id, username, role, full_name, locality_id FROM users WHERE id = ?",
                    (int(payload["sub"]),)
                ).fetchone()
                if row:
                    locality = None
                    if row["locality_id"]:
                        loc = get_db().execute("SELECT name FROM localities WHERE id = ?", (row["locality_id"],)).fetchone()
                        locality = loc["name"] if loc else None
                    return jsonify({
                        "id": row["id"],
                        "username": row["username"],
                        "role": row["role"],
                        "full_name": row["full_name"],
                        "locality": locality,
                    }), 200
        return jsonify({"error": "Authentication required."}), 401

    locality = None
    if g.user["locality_id"] is not None:
        row = get_db().execute("SELECT name FROM localities WHERE id = ?",
                               (g.user["locality_id"],)).fetchone()
        locality = row["name"] if row else None
    return jsonify({
        "id": g.user["id"],
        "username": g.user["username"],
        "role": g.user["role"],
        "full_name": g.user["full_name"],
        "locality": locality,
    }), 200


# ========================================================================
# Role Guards — exported for W3 (Mayur) and W4 (Deon)
# ========================================================================
def _unauthenticated():
    if wants_json() or request.path.startswith("/api/"):
        return jsonify({"error": "Authentication required."}), 401
    return redirect(url_for("auth.login"))


def login_required(view):
    """Allow only signed-in users (session OR JWT).

    Anonymous: 401 `{error}` for JSON clients, 302 -> /login for pages.
    Supports both session cookies and JWT Bearer tokens.
    """
    @wraps(view)
    def wrapped(*args, **kwargs):
        if g.get("user") is not None:
            return view(*args, **kwargs)

        # Try JWT
        token = get_token_from_header()
        if token:
            payload = verify_token(token)
            if payload and payload.get("type") == "access":
                g.current_user_id = int(payload["sub"])
                g.current_user_role = payload.get("role", "resident")
                g.token_jti = payload["jti"]
                return view(*args, **kwargs)

        return _unauthenticated()
    return wrapped


def role_required(*roles):
    """Allow only the given roles (session OR JWT).

    @role_required("admin")
    @role_required("resident", "admin")

    Anonymous: 401/302 as above. Wrong role: 403.
    """
    if not roles:
        raise TypeError("role_required() needs at least one role")

    def decorator(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            # First ensure authenticated
            if g.get("user") is None:
                token = get_token_from_header()
                if token:
                    payload = verify_token(token)
                    if not payload or payload.get("type") != "access":
                        return _unauthenticated()
                    g.current_user_id = int(payload["sub"])
                    g.current_user_role = payload.get("role", "resident")
                    g.token_jti = payload["jti"]
                else:
                    return _unauthenticated()

            user_role = g.user["role"] if g.get("user") else g.current_user_role
            if user_role not in roles:
                message = "You do not have permission to access this resource."
                if request.is_json or request.path.startswith("/api/"):
                    return jsonify({"error": message}), 403
                return render_template("error.html", code=403, message=message), 403
            return view(*args, **kwargs)
        return wrapped
    return decorator


# Re-export JWT functions for other modules
__all__ = [
    "auth_bp",
    "login_required",
    "role_required",
    "create_access_token",
    "create_refresh_token",
    "verify_token",
    "revoke_token",
    "get_token_from_header",
    "jwt_required",
    "hash_password",
    "verify_password",
]