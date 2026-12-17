"""Tanker operator portal routes (owned by Mayur / W3).

Implements API.md §Operator portal:
  - GET  /operator                        HTML operator dashboard
  - GET  /api/deliveries/assigned         Assigned deliveries + simulated route
  - POST /api/deliveries/<id>/status      Advance status (prioritized->dispatched->en_route->fulfilled)
  - POST /api/deliveries/<id>/confirm     Record actual volume + recipient confirmation
"""
import json
from functools import wraps
from flask import Blueprint, g, jsonify, redirect, render_template, request, session, url_for

from app import get_db
from app.core.dsa import sync_request
from app.services import notify

try:
    from app.auth import login_required, role_required
except ImportError:
    # Phase 0 fallback until W1 (feat/w1-core) merges app.auth decorators.
    def _wants_json() -> bool:
        return request.path.startswith("/api/") or request.is_json

    def login_required(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            user_id = _current_user_id()
            if not user_id:
                if _wants_json():
                    return jsonify({"error": "Authentication required."}), 401
                return redirect(url_for("auth.login"))
            return fn(*args, **kwargs)

        return wrapper

    def role_required(*roles):
        def decorator(fn):
            @wraps(fn)
            def wrapper(*args, **kwargs):
                user_id = _current_user_id()
                if not user_id:
                    if _wants_json():
                        return jsonify({"error": "Authentication required."}), 401
                    return redirect(url_for("auth.login"))
                if _current_role() not in roles:
                    return jsonify({"error": "Forbidden for your role."}), 403
                return fn(*args, **kwargs)

            return wrapper

        return decorator


operator_bp = Blueprint("operator", __name__)

ALLOWED_TRANSITIONS = {
    "prioritized": "dispatched",
    "dispatched": "en_route",
    "en_route": "fulfilled",
}

VALID_TARGET_STATUSES = ("dispatched", "en_route", "fulfilled")


def _current_user_id():
    user = getattr(g, "user", None)
    if user is not None:
        return user["id"] if isinstance(user, dict) or hasattr(user, "__getitem__") else user.id
    return session.get("user_id")


def _current_role():
    user = getattr(g, "user", None)
    if user is not None:
        return user["role"] if isinstance(user, dict) or hasattr(user, "__getitem__") else user.role
    return session.get("role")


def _current_user_context(db):
    user_id = _current_user_id()
    if not user_id:
        return None
    row = db.execute(
        "SELECT id, username, role, full_name FROM users WHERE id = ?",
        (user_id,),
    ).fetchone()
    return dict(row) if row else None


def _serialize_delivery(row) -> dict:
    planned = int(row["planned_volume_l"])
    allocated = int(row["allocated_volume_l"])
    route_path = row["route_path"] or ""
    route_steps = [node.strip() for node in route_path.split(",") if node.strip()]
    return {
        "id": row["id"],
        "request_id": row["request_id"],
        "tanker_id": row["tanker_id"],
        "tanker_reg": row["tanker_reg"],
        "capacity_l": int(row["capacity_l"]),
        "planned_volume_l": planned,
        "allocated_volume_l": allocated,
        "partial": allocated < planned,
        "status": row["status"],
        "route_path": route_path,
        "route_steps": route_steps,
        "route_distance_km": float(row["route_distance_km"]) if row["route_distance_km"] is not None else None,
        "actual_volume_l": int(row["actual_volume_l"]) if row["actual_volume_l"] is not None else None,
        "confirmed_by": row["confirmed_by"],
        "assigned_at": row["assigned_at"],
        "dispatched_at": row["dispatched_at"],
        "en_route_at": row["en_route_at"],
        "delivered_at": row["delivered_at"],
        "driver_name": row["driver_name"],
        "locality": row["locality"],
        "ward": row["ward"],
        "household_size": int(row["household_size"]),
        "vulnerability": row["vulnerability"],
        "priority_score": float(row["priority_score"]) if row["priority_score"] is not None else None,
        "recipient_name": row["recipient_name"],
        "recipient_phone": row["recipient_phone"],
        "address": row["address"],
        "dest_lat": row["dest_lat"],
        "dest_lng": row["dest_lng"],
        "route_duration_min": float(row["route_duration_min"]) if row["route_duration_min"] is not None else None,
        "route_provider": row["route_provider"],
        "route_geometry": json.loads(row["route_geometry"]) if row["route_geometry"] else None,
        "tanker_lat": row["tanker_lat"],
        "tanker_lng": row["tanker_lng"],
        "tanker_location_at": row["tanker_location_at"],
        "trip_id": row["trip_id"],
        "stop_seq": row["stop_seq"],
    }


def _fetch_delivery(db, delivery_id: int):
    return db.execute(
        """
        SELECT d.*,
               t.reg_no AS tanker_reg, t.capacity_l, t.driver_name,
               t.operator_id AS tanker_operator_id,
               t.current_lat AS tanker_lat, t.current_lng AS tanker_lng,
               t.location_updated_at AS tanker_location_at,
               r.household_size, r.vulnerability, r.priority_score,
               r.required_volume_l, r.status AS request_status, r.address,
               COALESCE(r.lat, l.lat) AS dest_lat, COALESCE(r.lng, l.lng) AS dest_lng,
               l.name AS locality, l.ward,
               u.full_name AS recipient_name, u.phone AS recipient_phone
        FROM deliveries d
        JOIN tankers t ON t.id = d.tanker_id
        JOIN requests r ON r.id = d.request_id
        JOIN localities l ON l.id = r.locality_id
        JOIN users u ON u.id = r.user_id
        WHERE d.id = ?
        """,
        (delivery_id,),
    ).fetchone()


def _record_audit(db, request_id: int, delivery_id: int, event: str, detail: str) -> None:
    db.execute(
        """
        INSERT INTO audit_log (request_id, delivery_id, event, detail)
        VALUES (?, ?, ?, ?)
        """,
        (request_id, delivery_id, event, detail),
    )


def release_tanker_if_idle(db, tanker_id: int) -> None:
    """Free a tanker once no delivery on it is still open (multi-stop trips
    keep the tanker busy until the last stop is done or cancelled)."""
    db.execute(
        "UPDATE tankers SET status = 'available' WHERE id = ? AND NOT EXISTS ("
        "SELECT 1 FROM deliveries WHERE tanker_id = ? "
        "AND status IN ('prioritized', 'dispatched', 'en_route'))",
        (tanker_id, tanker_id),
    )


def _finalize_delivery_side_effects(db, delivery_row) -> None:
    """Release the tanker and set the parent request's status after a delivery
    is fulfilled: fulfilled only when every live delivery is done and the
    demand is covered; still moving if another tanker is on the way."""
    release_tanker_if_idle(db, delivery_row["tanker_id"])
    rows = db.execute(
        "SELECT status, allocated_volume_l FROM deliveries "
        "WHERE request_id = ? AND status != 'cancelled'",
        (delivery_row["request_id"],),
    ).fetchall()
    total_allocated = sum(int(r["allocated_volume_l"]) for r in rows)
    open_statuses = {r["status"] for r in rows} - {"fulfilled"}
    required = int(delivery_row["required_volume_l"])
    if open_statuses:
        for candidate in ("en_route", "dispatched", "prioritized"):
            if candidate in open_statuses:
                next_req_status = "allocated" if candidate == "prioritized" else candidate
                break
    else:
        next_req_status = "fulfilled" if total_allocated >= required else "partial"
    db.execute(
        "UPDATE requests SET status = ?, updated_at = datetime('now') WHERE id = ?",
        (next_req_status, delivery_row["request_id"]),
    )


@operator_bp.route("/operator")
@login_required
@role_required("operator")
def dashboard():
    """Render the Tanker Operator Deliveries & Routes Dashboard."""
    db = get_db()
    return render_template(
        "operator/dashboard.html",
        user=_current_user_context(db),
    )


@operator_bp.route("/api/deliveries/assigned", methods=["GET"])
@login_required
@role_required("operator")
def assigned_deliveries():
    """Return deliveries assigned to the current operator (or awaiting operator claim)."""
    db = get_db()
    user_id = _current_user_id()
    rows = db.execute(
        """
        SELECT d.*,
               t.reg_no AS tanker_reg, t.capacity_l, t.driver_name,
               t.operator_id AS tanker_operator_id,
               t.current_lat AS tanker_lat, t.current_lng AS tanker_lng,
               t.location_updated_at AS tanker_location_at,
               r.household_size, r.vulnerability, r.priority_score,
               r.required_volume_l, r.status AS request_status, r.address,
               COALESCE(r.lat, l.lat) AS dest_lat, COALESCE(r.lng, l.lng) AS dest_lng,
               l.name AS locality, l.ward,
               u.full_name AS recipient_name, u.phone AS recipient_phone
        FROM deliveries d
        JOIN tankers t ON t.id = d.tanker_id
        JOIN requests r ON r.id = d.request_id
        JOIN localities l ON l.id = r.locality_id
        JOIN users u ON u.id = r.user_id
        WHERE d.status != 'cancelled' AND (d.operator_id = ?
           OR (d.operator_id IS NULL AND (t.operator_id = ? OR t.operator_id IS NULL)))
        ORDER BY
            CASE d.status
                WHEN 'en_route' THEN 1
                WHEN 'dispatched' THEN 2
                WHEN 'prioritized' THEN 3
                ELSE 4
            END,
            COALESCE(r.priority_score, 0) DESC,
            d.assigned_at DESC,
            d.id DESC
        """,
        (user_id, user_id),
    ).fetchall()
    return jsonify({"deliveries": [_serialize_delivery(r) for r in rows]}), 200


@operator_bp.route("/api/deliveries/<int:delivery_id>/status", methods=["POST"])
@login_required
@role_required("operator")
def update_status(delivery_id: int):
    """Advance delivery status along prioritized -> dispatched -> en_route -> fulfilled."""
    db = get_db()
    row = _fetch_delivery(db, delivery_id)
    if row is None:
        return jsonify({"error": "Delivery not found."}), 404

    user_id = _current_user_id()
    owner = row["operator_id"] or row["tanker_operator_id"]
    if owner is not None and owner != user_id:
        return jsonify({"error": "Delivery is assigned to another operator."}), 403

    payload = request.get_json(silent=True)
    if payload is None:
        payload = request.form.to_dict() if request.form else {}
    if not isinstance(payload, dict):
        return jsonify({"error": "Invalid JSON request body."}), 400

    target = str(payload.get("status") or "").strip().lower()
    if target not in VALID_TARGET_STATUSES:
        return (
            jsonify(
                {
                    "error": "Status must be one of: dispatched, en_route, fulfilled.",
                    "field": "status",
                }
            ),
            400,
        )

    if target == "fulfilled":
        return jsonify({"error": "Confirm deliveries with the litres handed over "
                                 "(POST /api/deliveries/<id>/confirm).",
                        "field": "status"}), 400

    current = row["status"]
    expected_next = ALLOWED_TRANSITIONS.get(current)
    if target != expected_next:
        hint = (
            f"Delivery is already {current}."
            if expected_next is None
            else f"Invalid transition from '{current}' to '{target}'. Next allowed status is '{expected_next}'."
        )
        return jsonify({"error": hint, "field": "status"}), 400

    timestamp_col = {
        "dispatched": "dispatched_at",
        "en_route": "en_route_at",
        "fulfilled": "delivered_at",
    }[target]

    db.execute(
        f"""
        UPDATE deliveries
        SET status = ?,
            {timestamp_col} = COALESCE({timestamp_col}, datetime('now')),
            operator_id = COALESCE(operator_id, ?)
        WHERE id = ?
        """,
        (target, user_id, delivery_id),
    )

    trip_mates = []
    if target == "dispatched" and row["trip_id"] is not None:
        # Leaving the depot dispatches every stop of the trip at once.
        trip_mates = db.execute(
            "SELECT id, request_id FROM deliveries WHERE trip_id = ? AND id != ? "
            "AND status = 'prioritized'", (row["trip_id"], delivery_id)).fetchall()
        for mate in trip_mates:
            db.execute(
                "UPDATE deliveries SET status = 'dispatched', "
                "dispatched_at = COALESCE(dispatched_at, datetime('now')), "
                "operator_id = COALESCE(operator_id, ?) WHERE id = ?",
                (user_id, mate["id"]))
            db.execute(
                "UPDATE requests SET status = 'dispatched', updated_at = datetime('now') "
                "WHERE id = ?", (mate["request_id"],))
            _record_audit(db, mate["request_id"], mate["id"], "dispatched",
                          f"Delivery #{mate['id']} ({row['tanker_reg']}) left with trip "
                          f"#{row['trip_id']}.")
    if target in ("dispatched", "en_route"):
        db.execute(
            "UPDATE requests SET status = ?, updated_at = datetime('now') WHERE id = ?",
            (target, row["request_id"]),
        )
    elif target == "fulfilled":
        _finalize_delivery_side_effects(db, row)

    _record_audit(
        db,
        row["request_id"],
        delivery_id,
        target,
        f"Delivery #{delivery_id} ({row['tanker_reg']}) marked {target} for {row['locality']}.",
    )
    db.commit()
    sync_request(db, row["request_id"])
    for mate in trip_mates:
        sync_request(db, mate["request_id"])
        notify.notify_request_owner(
            db, mate["request_id"],
            f"tanker {row['tanker_reg']} has left with your water. It has a few stops "
            "on the way; follow it on the map.")
    if target == "dispatched":
        eta = row["route_duration_min"]
        notify.notify_request_owner(
            db, row["request_id"],
            f"tanker {row['tanker_reg']} has left with your water"
            + (f", about {eta:.0f} min away." if eta else "."))
    elif target == "fulfilled":
        notify.notify_request_owner(
            db, row["request_id"], f"delivery #{delivery_id} marked delivered. Thank you.")

    updated = _fetch_delivery(db, delivery_id)
    return jsonify({"delivery": _serialize_delivery(updated)}), 200


@operator_bp.route("/api/deliveries/<int:delivery_id>/confirm", methods=["POST"])
@login_required
@role_required("operator")
def confirm_delivery(delivery_id: int):
    """Record actual delivered volume and recipient confirmation, completing the delivery."""
    db = get_db()
    row = _fetch_delivery(db, delivery_id)
    if row is None:
        return jsonify({"error": "Delivery not found."}), 404

    user_id = _current_user_id()
    owner = row["operator_id"] or row["tanker_operator_id"]
    if owner is not None and owner != user_id:
        return jsonify({"error": "Delivery is assigned to another operator."}), 403

    if row["status"] not in ("en_route", "fulfilled"):
        return (
            jsonify(
                {
                    "error": f"Delivery must be 'en_route' before confirming (currently '{row['status']}').",
                    "field": "status",
                }
            ),
            400,
        )
    if row["status"] == "fulfilled" and row["confirmed_by"]:
        return jsonify({"error": "Delivery has already been confirmed.", "field": "status"}), 409

    payload = request.get_json(silent=True)
    if payload is None:
        payload = request.form.to_dict() if request.form else {}
    if not isinstance(payload, dict):
        return jsonify({"error": "Invalid JSON request body."}), 400

    allocated = int(row["allocated_volume_l"])
    raw_vol = payload.get("actual_volume_l")
    if raw_vol is None or raw_vol == "" or isinstance(raw_vol, bool):
        return jsonify({"error": "Actual delivered volume (L) is required.", "field": "actual_volume_l"}), 400
    try:
        if isinstance(raw_vol, float) and not raw_vol.is_integer():
            raise ValueError("not an integer")
        actual_volume_l = int(raw_vol if not isinstance(raw_vol, str) else raw_vol.strip())
    except ValueError:
        return jsonify({"error": "Actual delivered volume must be a whole number.", "field": "actual_volume_l"}), 400

    if actual_volume_l <= 0:
        return jsonify({"error": "Actual delivered volume must be greater than 0 L.", "field": "actual_volume_l"}), 400
    if actual_volume_l > allocated:
        return (
            jsonify(
                {
                    "error": f"Actual volume ({actual_volume_l:,} L) cannot exceed allocated volume ({allocated:,} L).",
                    "field": "actual_volume_l",
                }
            ),
            400,
        )

    confirmed_by = str(payload.get("confirmed_by") or "").strip()
    if len(confirmed_by) < 2:
        return (
            jsonify(
                {
                    "error": "Recipient confirmation name must be at least 2 characters.",
                    "field": "confirmed_by",
                }
            ),
            400,
        )
    if len(confirmed_by) > 120:
        return (
            jsonify(
                {
                    "error": "Recipient confirmation name must be 120 characters or fewer.",
                    "field": "confirmed_by",
                }
            ),
            400,
        )

    from app.routes_proof import ProofError, build_proof, save_proof
    try:
        proof = build_proof(payload, row["dest_lat"], row["dest_lng"])
    except ProofError as exc:
        return jsonify({"error": str(exc), "field": exc.field}), 400

    db.execute(
        """
        UPDATE deliveries
        SET status = 'fulfilled',
            actual_volume_l = ?,
            confirmed_by = ?,
            delivered_at = COALESCE(delivered_at, datetime('now')),
            operator_id = COALESCE(operator_id, ?)
        WHERE id = ?
        """,
        (actual_volume_l, confirmed_by, user_id, delivery_id),
    )

    save_proof(db, delivery_id, proof)
    _finalize_delivery_side_effects(db, row)
    where = (f"on site ({proof['distance_m']:,.0f} m from the pin)" if proof["within_geofence"]
             else f"OFF SITE: {proof['override_reason']}"
             + (f" ({proof['distance_m']:,.0f} m away)" if proof["distance_m"] is not None else ""))
    _record_audit(
        db,
        row["request_id"],
        delivery_id,
        "fulfilled",
        f"Delivery #{delivery_id} fulfilled: {actual_volume_l:,} L confirmed by {confirmed_by}, "
        f"{where}{', photo taken' if proof['photo'] else ''}.",
    )
    db.commit()
    sync_request(db, row["request_id"])
    if not proof["within_geofence"]:
        notify.notify_admins(
            db, f"Delivery #{delivery_id} was confirmed away from the drop point: "
                f"{proof['override_reason']}")
    notify.notify_request_owner(
        db, row["request_id"],
        f"{actual_volume_l:,} L delivered and confirmed by {confirmed_by}. "
        "Open AquaPriority to confirm you received it.")

    updated = _fetch_delivery(db, delivery_id)
    return jsonify({"delivery": _serialize_delivery(updated)}), 200
