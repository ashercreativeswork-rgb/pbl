"""Root route and application-wide error handlers — Mayank (W1).

GET "/" (API.md §Static):
  - anonymous  -> 302 /login
  - operator   -> 302 /operator   (W3 owns that page)
  - admin      -> 302 /admin      (W4 owns that page)
  - resident   -> placeholder page until W3's dashboard ships

Ownership note: API.md gives "/" to W3's resident dashboard. To avoid a
route collision at merge time, create_app() only registers this
blueprint when no other blueprint has already claimed "/" — W3's route
simply wins, this fallback stands down.

Error handlers: JSON `{error, field?}` for API/JSON clients on
400/401/403/404/409, HTML fallback page (templates/error.html) for
browser navigation.
"""
from flask import Blueprint, jsonify, render_template

from app.auth import wants_json

main_bp = Blueprint("main", __name__)

ERROR_MESSAGES = {
    400: "Bad request — the submitted data is invalid.",
    401: "Authentication required. Please sign in.",
    403: "You do not have permission to access this resource.",
    404: "The requested page was not found.",
    409: "Conflict — that resource already exists.",
}


def _custom_description(exc):
    """A description set via abort(code, description=...) differs from the
    class default — prefer it over our fixed message."""
    custom = getattr(exc, "description", None)
    class_default = getattr(type(exc), "description", None)
    if custom and custom != class_default:
        return custom
    return None


def register_error_handlers(app):
    """400/401/403/404/409 -> `{error, field?}` JSON or HTML fallback."""
    for code, default in ERROR_MESSAGES.items():

        def handler(exc, _code=code, _default=default):
            message = _custom_description(exc) or _default
            if wants_json():
                body = {"error": message}
                field = getattr(exc, "field", None)  # future: abort(..., field=)
                if field:
                    body["field"] = field
                return jsonify(body), _code
            return render_template("error.html", code=_code,
                                   message=message), _code

        app.errorhandler(code)(handler)
