"""WSGI entrypoint for Vercel, gunicorn and other production servers.

Vercel:    configured in pyproject.toml ([tool.vercel] entrypoint = "wsgi:app")
gunicorn:  gunicorn wsgi:app

If required configuration is missing (for example DATABASE_URL or
SECRET_KEY in production), the site answers every request with a plain
503 page that says what to set, instead of crashing with a bare
FUNCTION_INVOCATION_FAILED error.
"""
import logging

try:
    from app import create_app

    app = create_app()
except RuntimeError as exc:  # configuration problem, not a code bug
    logging.getLogger(__name__).error("Startup failed: %s", exc)
    _message = str(exc)

    def app(environ, start_response):  # minimal WSGI app
        body = (
            "<!doctype html><meta charset=utf-8><title>Setup incomplete</title>"
            "<body style='font-family:system-ui;max-width:40rem;margin:4rem auto;"
            "padding:0 1rem;color:#0b2538'><h1>AquaPriority isn't configured yet</h1>"
            f"<p>{_message}</p><p>Add the missing setting in Vercel: Project &rarr; "
            "Settings &rarr; Environment Variables, then redeploy.</p></body>"
        ).encode()
        start_response("503 Service Unavailable", [
            ("Content-Type", "text/html; charset=utf-8"),
            ("Content-Length", str(len(body))),
            ("Retry-After", "300")])
        return [body]
