"""Proof of delivery: GPS geofence, photo, and the resident's answer.

When a driver confirms a delivery, the phone sends where it is (and,
optionally, a photo). The server measures the distance to the drop point:
inside the geofence (POD_GEOFENCE_M, default 150 m, plus the phone's own
reported accuracy up to 100 m) the delivery is "verified on site". Outside
it, or with no location at all, the driver must give a reason, which is
flagged to the admin. Afterwards the resident can answer "I received it"
or "Something's wrong"; a dispute is flagged to the admin too.

  GET  /api/deliveries/<id>/proof/photo   the photo (admin, driver, owner)
  POST /api/deliveries/<id>/receipt       resident: {response, note}
"""
from __future__ import annotations

import base64
import binascii

from flask import Blueprint, Response, current_app, g, jsonify, request

from app import get_db
from app.auth import login_required
from app.services import notify
from app.services.routing import haversine_km

proof_bp = Blueprint("proof", __name__)

PHOTO_PREFIX = "data:image/jpeg;base64,"
MAX_PHOTO_BYTES = 450 * 1024     # the phone shrinks photos to ~100-250 KB
MAX_ACCURACY_BONUS_M = 100.0


class ProofError(ValueError):
    def __init__(self, message, field):
        super().__init__(message)
        self.field = field


def _num(value):
    if value is None or value == "" or isinstance(value, bool):
        return None
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if out == out else None  # NaN -> None


def build_proof(payload: dict, dest_lat, dest_lng) -> dict:
    """Validate the proof fields of a confirm request.

    Returns the row to store in delivery_proofs (without delivery_id).
    Raises ProofError(message, field) when the driver must fix something.
    """
    lat, lng = _num(payload.get("lat")), _num(payload.get("lng"))
    accuracy = _num(payload.get("accuracy_m"))
    reason = str(payload.get("override_reason") or "").strip()[:200]
    geofence = float(current_app.config.get("POD_GEOFENCE_M", 150))

    if lat is None or lng is None or not (-90 <= lat <= 90 and -180 <= lng <= 180):
        lat = lng = None
    distance_m = None
    within = False
    if lat is not None and lng is not None and dest_lat is not None and dest_lng is not None:
        distance_m = round(haversine_km((lat, lng), (dest_lat, dest_lng)) * 1000.0, 1)
        allowance = geofence + min(max(accuracy or 0.0, 0.0), MAX_ACCURACY_BONUS_M)
        within = distance_m <= allowance

    if not within and len(reason) < 5:
        if distance_m is None:
            raise ProofError(
                "Your phone's location isn't available. Turn on location and try "
                "again, or say why you're confirming without it.", "location")
        raise ProofError(
            f"You're {distance_m:,.0f} m from the drop point (limit {geofence:,.0f} m). "
            "Move closer, or say why you're confirming from here.", "location")

    photo = payload.get("photo")
    if photo in (None, ""):
        photo = None
    else:
        if not isinstance(photo, str) or not photo.startswith(PHOTO_PREFIX):
            raise ProofError("The photo must be a JPEG image.", "photo")
        try:
            raw = base64.b64decode(photo[len(PHOTO_PREFIX):], validate=True)
        except (binascii.Error, ValueError):
            raise ProofError("The photo couldn't be read. Take it again.", "photo")
        if len(raw) > MAX_PHOTO_BYTES:
            raise ProofError("The photo is too large. Take it again.", "photo")
        if not raw.startswith(b"\xff\xd8"):
            raise ProofError("The photo must be a JPEG image.", "photo")

    return {"lat": lat, "lng": lng, "accuracy_m": accuracy, "distance_m": distance_m,
            "within_geofence": 1 if within else 0,
            "override_reason": None if within else reason, "photo": photo}


def save_proof(db, delivery_id: int, proof: dict) -> None:
    db.execute("DELETE FROM delivery_proofs WHERE delivery_id = ?", (delivery_id,))
    db.execute(
        "INSERT INTO delivery_proofs (delivery_id, lat, lng, accuracy_m, distance_m, "
        "within_geofence, override_reason, photo) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (delivery_id, proof["lat"], proof["lng"], proof["accuracy_m"], proof["distance_m"],
         proof["within_geofence"], proof["override_reason"], proof["photo"]))


def proof_summary(db, delivery_id: int) -> dict | None:
    """Public view of a delivery's proof (never the photo bytes)."""
    row = db.execute(
        "SELECT delivery_id, distance_m, within_geofence, override_reason, "
        "photo IS NOT NULL AS has_photo, resident_response, resident_note, "
        "responded_at, created_at FROM delivery_proofs WHERE delivery_id = ?",
        (delivery_id,)).fetchone()
    if row is None:
        return None
    return {"distance_m": row["distance_m"], "on_site": bool(row["within_geofence"]),
            "override_reason": row["override_reason"], "has_photo": bool(row["has_photo"]),
            "resident_response": row["resident_response"],
            "resident_note": row["resident_note"], "responded_at": row["responded_at"],
            "recorded_at": row["created_at"]}


def _delivery_with_owner(db, delivery_id):
    return db.execute(
        "SELECT d.id, d.request_id, d.status, d.operator_id, t.operator_id AS tanker_operator_id, "
        "r.user_id AS owner_id FROM deliveries d JOIN tankers t ON t.id = d.tanker_id "
        "JOIN requests r ON r.id = d.request_id WHERE d.id = ?", (delivery_id,)).fetchone()


@proof_bp.route("/api/deliveries/<int:delivery_id>/proof/photo")
@login_required
def proof_photo(delivery_id):
    db = get_db()
    row = _delivery_with_owner(db, delivery_id)
    if row is None:
        return jsonify({"error": "Delivery not found."}), 404
    user = g.user
    allowed = (user["role"] == "admin" or row["owner_id"] == user["id"]
               or (user["role"] == "operator"
                   and user["id"] in (row["operator_id"], row["tanker_operator_id"])))
    if not allowed:
        return jsonify({"error": "You do not have permission to view this photo."}), 403
    proof = db.execute("SELECT photo FROM delivery_proofs WHERE delivery_id = ?",
                       (delivery_id,)).fetchone()
    if proof is None or not proof["photo"]:
        return jsonify({"error": "No photo for this delivery."}), 404
    raw = base64.b64decode(proof["photo"][len(PHOTO_PREFIX):])
    return Response(raw, mimetype="image/jpeg",
                    headers={"Cache-Control": "private, max-age=86400"})


@proof_bp.route("/api/deliveries/<int:delivery_id>/receipt", methods=["POST"])
@login_required
def receipt(delivery_id):
    """The resident confirms or disputes a completed delivery (once)."""
    db = get_db()
    row = _delivery_with_owner(db, delivery_id)
    if row is None:
        return jsonify({"error": "Delivery not found."}), 404
    if row["owner_id"] != g.user["id"]:
        return jsonify({"error": "Only the person who made the request can answer."}), 403
    if row["status"] != "fulfilled":
        return jsonify({"error": "You can answer once the driver marks it delivered.",
                        "field": "status"}), 409
    data = request.get_json(silent=True) or {}
    response = str(data.get("response") or "").strip().lower()
    if response not in ("confirmed", "disputed"):
        return jsonify({"error": "response must be 'confirmed' or 'disputed'.",
                        "field": "response"}), 400
    note = str(data.get("note") or "").strip()[:300]
    if response == "disputed" and len(note) < 3:
        return jsonify({"error": "Tell us briefly what went wrong.", "field": "note"}), 400
    proof = db.execute("SELECT id, resident_response FROM delivery_proofs WHERE delivery_id = ?",
                       (delivery_id,)).fetchone()
    if proof is not None and proof["resident_response"]:
        return jsonify({"error": "You've already answered for this delivery.",
                        "field": "response"}), 409
    if proof is None:   # delivered before proofs existed
        db.execute("INSERT INTO delivery_proofs (delivery_id, within_geofence) VALUES (?, 0)",
                   (delivery_id,))
    db.execute(
        "UPDATE delivery_proofs SET resident_response = ?, resident_note = ?, "
        "responded_at = datetime('now') WHERE delivery_id = ?",
        (response, note or None, delivery_id))
    db.execute(
        "INSERT INTO audit_log (request_id, delivery_id, event, detail) VALUES (?, ?, ?, ?)",
        (row["request_id"], delivery_id,
         "receipt_confirmed" if response == "confirmed" else "disputed",
         "Resident confirmed receipt" if response == "confirmed"
         else f"Resident disputed the delivery: {note}"))
    db.commit()
    if response == "disputed":
        notify.notify_admins(db, f"Request #{row['request_id']}: the resident disputed "
                                 f"delivery #{delivery_id}: {note}")
    return jsonify({"ok": True, "proof": proof_summary(db, delivery_id)})
