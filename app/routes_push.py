"""Browser push subscriptions and the service worker.

  GET  /sw.js                  service worker (shows notifications, opens the app)
  GET  /api/push/key           {enabled, public_key}
  POST /api/push/subscribe     body: PushSubscription.toJSON()
  POST /api/push/unsubscribe   {endpoint}
  POST /api/push/test          sends a test notification to your own devices
"""
from __future__ import annotations

from urllib.parse import urlsplit

from flask import Blueprint, current_app, g, jsonify, request, send_from_directory

from app import get_db
from app.auth import login_required
from app.services import webpush

push_bp = Blueprint("push", __name__)


@push_bp.route("/sw.js")
def service_worker():
    resp = send_from_directory(current_app.static_folder, "sw.js",
                               mimetype="application/javascript", max_age=0)
    resp.headers["Service-Worker-Allowed"] = "/"
    resp.headers["Cache-Control"] = "no-cache"
    return resp


@push_bp.route("/api/push/key")
def push_key():
    on = webpush.configured()
    return jsonify({"enabled": on,
                    "public_key": current_app.config["VAPID_PUBLIC_KEY"] if on else None})


def _valid_endpoint(url: str) -> bool:
    parts = urlsplit(url)
    return parts.scheme == "https" and bool(parts.netloc) and len(url) <= 1000


@push_bp.route("/api/push/subscribe", methods=["POST"])
@login_required
def subscribe():
    if not webpush.configured():
        return jsonify({"error": "Notifications aren't set up on this server yet."}), 503
    data = request.get_json(silent=True) or {}
    endpoint = str(data.get("endpoint") or "")
    keys = data.get("keys") or {}
    p256dh, auth = str(keys.get("p256dh") or ""), str(keys.get("auth") or "")
    try:
        ok = (_valid_endpoint(endpoint) and len(webpush.b64u_decode(p256dh)) == 65
              and len(webpush.b64u_decode(auth)) == 16)
    except ValueError:
        ok = False
    if not ok:
        return jsonify({"error": "That subscription isn't valid.", "field": "endpoint"}), 400
    db = get_db()
    # One row per device endpoint; a device that changes account moves with it.
    db.execute("DELETE FROM push_subscriptions WHERE endpoint = ?", (endpoint,))
    db.execute("INSERT INTO push_subscriptions (user_id, endpoint, p256dh, auth) "
               "VALUES (?, ?, ?, ?)", (g.user["id"], endpoint, p256dh, auth))
    db.commit()
    return jsonify({"ok": True}), 201


@push_bp.route("/api/push/unsubscribe", methods=["POST"])
@login_required
def unsubscribe():
    endpoint = str((request.get_json(silent=True) or {}).get("endpoint") or "")
    db = get_db()
    db.execute("DELETE FROM push_subscriptions WHERE endpoint = ? AND user_id = ?",
               (endpoint, g.user["id"]))
    db.commit()
    return jsonify({"ok": True})


@push_bp.route("/api/push/test", methods=["POST"])
@login_required
def test_push():
    sent = webpush.send_to_users(get_db(), [g.user["id"]], {
        "title": "AquaPriority", "body": "Notifications are on for this device.",
        "url": "/", "tag": "test"})
    return jsonify({"sent": sent})
