"""Resident portal routes (owned by Mayur / W3).

Implements API.md §Resident portal:
  - GET  /                    Resident dashboard HTML
  - GET  /api/requests/mine   Resident's requests (newest first) + priority rank
  - POST /api/requests        Submit shortage request (validated, queued, heap-ranked)
  - GET  /api/requests/<id>   Request detail + rank + deliveries (owner or admin only)
"""
import json
from functools import wraps
from flask import Blueprint, current_app, g, jsonify, redirect, render_template, request, session, url_for

from app import get_db
from algorithms.intake_queue import IntakeQueue
from algorithms.priority_heap import PriorityHeap, priority_score
from algorithms.hash_store import RequestStore
from app.core.dsa import get_request_store, refresh_priorities
from app.services.routing import haversine_km
from app.core.rate_limit import rate_limit

try:
    from app.auth import login_required, role_required
except ImportError:
    # Phase 0 fallback until W1 (feat/w1-core) merges app.auth decorators.
    def _wants_json() -> bool:
        return request.path.startswith("/api/") or request.is_json

    def login_required(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            user_id = getattr(g, "user", None) and g.user["id"] or session.get("user_id")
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
                user_id = getattr(g, "user", None) and g.user["id"] or session.get("user_id")
                if not user_id:
                    if _wants_json():
                        return jsonify({"error": "Authentication required."}), 401
                    return redirect(url_for("auth.login"))
                role = (
                    g.user["role"]
                    if getattr(g, "user", None) is not None
                    else session.get("role")
                )
                if role not in roles:
                    return jsonify({"error": "Forbidden for your role."}), 403
                return fn(*args, **kwargs)

            return wrapper

        return decorator


resident_bp = Blueprint("resident", __name__)

VALID_VULNERABILITIES = ("none", "elderly", "children", "medical", "institution")

SEED_LOCALITY_FALLBACK = [
    "Kadri",
    "Pandeshwar",
    "Bejai",
    "Bendur",
    "Mangaladevi",
    "Falnir",
    "Hampankatta",
    "Kodialgud",
    "Urwa",
    "Boloor",
]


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
        """
        SELECT u.id, u.username, u.role, u.full_name, l.name AS locality
        FROM users u
        LEFT JOIN localities l ON l.id = u.locality_id
        WHERE u.id = ?
        """,
        (user_id,),
    ).fetchone()
    return dict(row) if row else None


def _derive_severity(
    days_without_supply: int,
    storage_remaining_l: int,
    vulnerability: str,
    base_severity: float = 5.0,
) -> float:
    """Derive 0-10 request severity from outage duration, remaining storage, and vulnerability."""
    # Try W1 helper if exposed after W1 merge; otherwise compute deterministically.
    try:
        from app import core as core_mod

        for attr in ("derive_severity", "compute_severity"):
            fn = getattr(core_mod, attr, None)
            if callable(fn):
                return round(max(0.0, min(10.0, float(fn(days_without_supply, storage_remaining_l, vulnerability)))), 2)
    except Exception:
        pass

    days_component = min(5.0, days_without_supply * 1.1)
    if storage_remaining_l == 0:
        storage_component = 2.5
    elif storage_remaining_l < 500:
        storage_component = 2.0
    elif storage_remaining_l < 1500:
        storage_component = 1.2
    elif storage_remaining_l < 3000:
        storage_component = 0.5
    else:
        storage_component = 0.0

    vuln_bonus = {
        "none": 0.0,
        "elderly": 1.5,
        "children": 1.5,
        "medical": 2.5,
        "institution": 2.0,
    }.get(vulnerability, 0.0)

    raw = days_component + storage_component + vuln_bonus + (float(base_severity) * 0.1)
    return round(max(0.0, min(10.0, raw)), 2)


def _parse_int_field(payload: dict, field: str, min_val: int, max_val: int, label: str):
    """Parse and range-check an integer field, returning (value, error_response)."""
    raw = payload.get(field)
    if raw is None or raw == "" or isinstance(raw, bool):
        return None, (jsonify({"error": f"{label} is required.", "field": field}), 400)
    if isinstance(raw, float):
        if not raw.is_integer():
            return None, (jsonify({"error": f"{label} must be a whole number.", "field": field}), 400)
        val = int(raw)
    elif isinstance(raw, int):
        val = raw
    elif isinstance(raw, str):
        stripped = raw.strip()
        try:
            val = int(stripped)
        except ValueError:
            return None, (jsonify({"error": f"{label} must be a valid integer.", "field": field}), 400)
    else:
        return None, (jsonify({"error": f"{label} must be a valid integer.", "field": field}), 400)

    if val < min_val or val > max_val:
        return None, (
            jsonify(
                {
                    "error": f"{label} must be between {min_val:,} and {max_val:,}.",
                    "field": field,
                }
            ),
            400,
        )
    return val, None


def _serialize_request(row, rank=None) -> dict:
    data = {
        "id": row["id"],
        "locality": row["locality"],
        "household_size": row["household_size"],
        "required_volume_l": row["required_volume_l"],
        "days_without_supply": row["days_without_supply"],
        "storage_remaining_l": row["storage_remaining_l"],
        "vulnerability": row["vulnerability"],
        "severity": float(row["severity"]),
        "wait_hours": float(row["wait_hours"]),
        "population_served": int(row["population_served"]),
        "priority_score": float(row["priority_score"]) if row["priority_score"] is not None else None,
        "status": row["status"],
        "created_at": row["created_at"],
        "lat": row["lat"],
        "lng": row["lng"],
        "address": row["address"],
        "verified": bool(row["verified"]) if "verified" in row.keys() else False,
        "reject_reason": row["reject_reason"] if "reject_reason" in row.keys() else None,
    }
    if rank is not None or row["status"] == "fulfilled":
        data["rank"] = rank
    return data


def _serialize_delivery(row) -> dict:
    planned = int(row["planned_volume_l"])
    allocated = int(row["allocated_volume_l"])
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
        "route_path": row["route_path"],
        "route_distance_km": float(row["route_distance_km"]) if row["route_distance_km"] is not None else None,
        "actual_volume_l": int(row["actual_volume_l"]) if row["actual_volume_l"] is not None else None,
        "confirmed_by": row["confirmed_by"],
        "assigned_at": row["assigned_at"],
        "dispatched_at": row["dispatched_at"],
        "en_route_at": row["en_route_at"],
        "delivered_at": row["delivered_at"],
        "driver_name": row["driver_name"],
        "route_duration_min": row["route_duration_min"],
        "route_provider": row["route_provider"],
    }


def _compute_active_ranks(db) -> dict[int, int]:
    """Rank all non-fulfilled requests using W2's PriorityHeap (fallback if stubbed)."""
    refresh_priorities(db)  # age waiting requests so long waits climb
    rows = db.execute(
        """
        SELECT r.id, r.severity, r.wait_hours, r.population_served, r.priority_score
        FROM requests r
        WHERE r.status NOT IN ('fulfilled', 'cancelled')
        """
    ).fetchall()

    if not rows:
        return {}

    items = []
    for row in rows:
        pop = int(row["population_served"])
        items.append(
            {
                "id": row["id"],
                "severity": float(row["severity"]),
                "wait_hours": float(row["wait_hours"]),
                "population_served": pop,
                "population": pop,
                "priority_score": float(row["priority_score"]) if row["priority_score"] is not None else 0.0,
            }
        )

    try:
        heap = PriorityHeap()
        for item in items:
            heap.insert(dict(item))
        ordered = heap.to_sorted_list()
    except NotImplementedError:
        ordered = sorted(
            items,
            key=lambda r: (-r["priority_score"], -r["wait_hours"], r["id"]),
        )

    return {item["id"]: idx for idx, item in enumerate(ordered, start=1)}


@resident_bp.route("/")
def dashboard():
    """Public landing page for visitors; residents get their dashboard and
    staff are sent to their own portal."""
    user = getattr(g, "user", None)
    if user is None:
        return render_template("landing.html")
    if user["role"] == "operator":
        return redirect(url_for("operator.dashboard"))
    if user["role"] == "admin":
        return redirect(url_for("admin.dashboard"))
    db = get_db()
    locality_rows = db.execute(
        "SELECT id, name, ward, population, lat, lng FROM localities ORDER BY name ASC"
    ).fetchall()
    localities = [dict(r) for r in locality_rows]
    if not localities:
        localities = [{"id": None, "name": name, "ward": "", "population": 0} for name in SEED_LOCALITY_FALLBACK]

    return render_template(
        "resident/dashboard.html",
        user=_current_user_context(db),
        localities=localities,
        vulnerabilities=VALID_VULNERABILITIES,
    )


@resident_bp.route("/api/requests/mine", methods=["GET"])
@login_required
@role_required("resident")
def my_requests():
    """Return the authenticated resident's requests (newest first) with priority rank."""
    db = get_db()
    user_id = _current_user_id()
    rows = db.execute(
        """
        SELECT r.*, l.name AS locality
        FROM requests r
        JOIN localities l ON l.id = r.locality_id
        WHERE r.user_id = ?
        ORDER BY r.created_at DESC, r.id DESC
        """,
        (user_id,),
    ).fetchall()

    ranks = _compute_active_ranks(db)
    requests_out = [
        _serialize_request(row, rank=ranks.get(row["id"]) if row["status"] != "fulfilled" else None)
        for row in rows
    ]
    return jsonify({"requests": requests_out}), 200


@resident_bp.route("/api/requests", methods=["POST"])
@login_required
@role_required("resident")
@rate_limit(config_name="submit")
def create_request():
    """Validate and submit a new water shortage request, queue it, and rank it."""
    payload = request.get_json(silent=True)
    if payload is None:
        payload = request.form.to_dict() if request.form else {}
    if not isinstance(payload, dict):
        return jsonify({"error": "Invalid JSON request body."}), 400

    db = get_db()

    # 1. Location: exact map pin (lat/lng) and/or a locality name.
    lat = lng = None
    if payload.get("lat") not in (None, "") or payload.get("lng") not in (None, ""):
        try:
            lat, lng = float(payload.get("lat")), float(payload.get("lng"))
        except (TypeError, ValueError):
            return jsonify({"error": "Location must be valid coordinates.", "field": "lat"}), 400
        cfg = current_app.config
        center = (cfg["MAP_CENTER_LAT"], cfg["MAP_CENTER_LNG"])
        if not (-90 <= lat <= 90 and -180 <= lng <= 180) or \
                haversine_km(center, (lat, lng)) > cfg["SERVICE_RADIUS_KM"]:
            return jsonify({"error": "That location is outside our service area.",
                            "field": "lat"}), 400
    address = str(payload.get("address") or "").strip()[:300] or None

    locality_name = str(payload.get("locality") or "").strip()
    if locality_name:
        loc_row = db.execute(
            "SELECT id, name, population, severity, lat, lng FROM localities "
            "WHERE LOWER(name) = LOWER(?)", (locality_name,)).fetchone()
        if loc_row is None:
            return jsonify({"error": "Locality must be one of the listed localities.",
                            "field": "locality"}), 400
    elif lat is not None:
        # No locality picked: use the nearest locality centre to the pin.
        candidates = db.execute(
            "SELECT id, name, population, severity, lat, lng FROM localities "
            "WHERE lat IS NOT NULL").fetchall()
        if not candidates:
            return jsonify({"error": "Please select a locality.", "field": "locality"}), 400
        loc_row = min(candidates, key=lambda c: haversine_km((c["lat"], c["lng"]), (lat, lng)))
    else:
        return jsonify({"error": "Pick your location on the map or select a locality.",
                        "field": "locality"}), 400

    # 2. Numeric validations per API.md
    household_size, err = _parse_int_field(payload, "household_size", 1, 500, "Household size")
    if err:
        return err
    required_volume_l, err = _parse_int_field(payload, "required_volume_l", 100, 50000, "Required volume (L)")
    if err:
        return err
    days_without_supply, err = _parse_int_field(payload, "days_without_supply", 0, 365, "Days without supply")
    if err:
        return err
    storage_remaining_l, err = _parse_int_field(payload, "storage_remaining_l", 0, 100000, "Storage remaining (L)")
    if err:
        return err

    # 3. Vulnerability enum validation
    vulnerability = str(payload.get("vulnerability") or "").strip().lower()
    if vulnerability not in VALID_VULNERABILITIES:
        return (
            jsonify(
                {
                    "error": "Vulnerability must be one of: none, elderly, children, medical, institution.",
                    "field": "vulnerability",
                }
            ),
            400,
        )

    user_id = _current_user_id()

    # 4. Trust checks: one open request per account (configurable), and a
    #    flag when another account already asked for (almost) the same spot.
    open_statuses = ("requested", "prioritized", "allocated", "dispatched", "en_route", "partial")
    limit = int(current_app.config.get("MAX_OPEN_REQUESTS", 1) or 0)
    if limit > 0:
        mine = db.execute(
            "SELECT id FROM requests WHERE user_id = ? AND status IN (?, ?, ?, ?, ?, ?) "
            "ORDER BY id", (user_id, *open_statuses)).fetchall()
        if len(mine) >= limit:
            ids = ", ".join(f"#{r['id']}" for r in mine)
            return jsonify({
                "error": (f"You already have an open request ({ids}). Withdraw it, or wait "
                          "until its water is delivered, before asking again."),
                "field": "limit", "open_requests": [r["id"] for r in mine]}), 409
    duplicate_of = None
    if lat is not None:
        radius_km = float(current_app.config.get("DUPLICATE_RADIUS_M", 40)) / 1000.0
        from datetime import timedelta
        from app.db import parse_ts, utc_now
        since = (parse_ts(utc_now()) - timedelta(hours=24)).strftime("%Y-%m-%d %H:%M:%S")
        # Cheap bounding box first (~0.01 deg is ~1.1 km), exact distance after.
        near = db.execute(
            "SELECT id, lat, lng FROM requests WHERE user_id != ? AND lat IS NOT NULL "
            "AND lat BETWEEN ? AND ? AND lng BETWEEN ? AND ? AND created_at >= ? "
            "AND status IN (?, ?, ?, ?, ?, ?, 'fulfilled') ORDER BY id",
            (user_id, lat - 0.01, lat + 0.01, lng - 0.01, lng + 0.01, since,
             *open_statuses)).fetchall()
        for other in near:
            if haversine_km((lat, lng), (other["lat"], other["lng"])) <= radius_km:
                duplicate_of = other["id"]
                break

    severity = _derive_severity(
        days_without_supply,
        storage_remaining_l,
        vulnerability,
        base_severity=float(loc_row["severity"]),
    )
    wait_hours = 0.0
    population_served = int(loc_row["population"])

    # Insert initial 'requested' state
    req_id = db.insert(
        """
        INSERT INTO requests (
            user_id, locality_id, household_size, required_volume_l,
            days_without_supply, storage_remaining_l, vulnerability,
            severity, wait_hours, population_served, status, lat, lng, address,
            duplicate_of
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'requested', ?, ?, ?, ?)
        """,
        (
            user_id,
            loc_row["id"],
            household_size,
            required_volume_l,
            days_without_supply,
            storage_remaining_l,
            vulnerability,
            severity,
            wait_hours,
            population_served,
            lat,
            lng,
            address,
            duplicate_of,
        ),
    )

    algo_payload = {
        "id": req_id,
        "locality": loc_row["name"],
        "household_size": household_size,
        "required_volume_l": required_volume_l,
        "severity": severity,
        "wait_hours": wait_hours,
        "population_served": population_served,
        "population": population_served,
    }

    # Enqueue to FIFO intake queue (W2)
    try:
        queue = IntakeQueue()
        queue.enqueue(algo_payload)
        dequeued = queue.dequeue() or algo_payload
    except NotImplementedError:
        dequeued = algo_payload

    # Push to max heap & compute composite priority score (W2)
    try:
        heap = PriorityHeap()
        heap.insert(dequeued)
        extracted = heap.extract_max()
        score = extracted.get("priority_score") if extracted else None
        if score is None:
            score = priority_score(severity, wait_hours, population_served)
    except NotImplementedError:
        score = round(0.5 * severity + 0.3 * wait_hours + 0.2 * population_served / 1000.0, 2)

    db.execute(
        """
        UPDATE requests
        SET status = 'prioritized', priority_score = ?, updated_at = datetime('now')
        WHERE id = ?
        """,
        (score, req_id),
    )

    detail = f"Submitted for {loc_row['name']} ({required_volume_l} L, score {score})"
    if duplicate_of:
        detail += f"; possible duplicate of #{duplicate_of} (pins within " \
                  f"{current_app.config.get('DUPLICATE_RADIUS_M', 40):.0f} m, another account)"
    db.execute(
        """
        INSERT INTO audit_log (request_id, event, detail)
        VALUES (?, 'submitted', ?)
        """,
        (req_id, detail),
    )

    db.commit()

    # Update RequestStore (Hash Map) for O(1) lookups
    try:
        store = get_request_store()
        created_row = db.execute(
            """SELECT r.*, l.name AS locality FROM requests r
            JOIN localities l ON l.id = r.locality_id WHERE r.id = ?""",
            (req_id,),
        ).fetchone()
        if created_row:
            store.put(dict(created_row))
    except Exception:
        pass  # DSA sync is best-effort; DB is source of truth

    created = db.execute(
        """
        SELECT r.*, l.name AS locality
        FROM requests r
        JOIN localities l ON l.id = r.locality_id
        WHERE r.id = ?
        """,
        (req_id,),
    ).fetchone()
    ranks = _compute_active_ranks(db)

    return jsonify({"request": _serialize_request(created, rank=ranks.get(req_id))}), 201


@resident_bp.route("/api/requests/<int:req_id>", methods=["GET"])
@login_required
def request_detail(req_id: int):
    """Return single request detail, active priority rank, and linked deliveries."""
    db = get_db()
    row = db.execute(
        """
        SELECT r.*, l.name AS locality
        FROM requests r
        JOIN localities l ON l.id = r.locality_id
        WHERE r.id = ?
        """,
        (req_id,),
    ).fetchone()

    if row is None:
        return jsonify({"error": "Request not found."}), 404

    user_id = _current_user_id()
    role = _current_role()
    if row["user_id"] != user_id and role != "admin":
        return jsonify({"error": "You do not have permission to view this request."}), 403

    ranks = _compute_active_ranks(db)
    rank = ranks.get(req_id) if row["status"] != "fulfilled" else None

    delivery_rows = db.execute(
        """
        SELECT d.*, t.reg_no AS tanker_reg, t.capacity_l, t.driver_name
        FROM deliveries d
        JOIN tankers t ON t.id = d.tanker_id
        WHERE d.request_id = ?
        ORDER BY d.assigned_at ASC, d.id ASC
        """,
        (req_id,),
    ).fetchall()

    return (
        jsonify(
            {
                "request": _serialize_request(row, rank=rank),
                "rank": rank,
                "deliveries": [_serialize_delivery(d) for d in delivery_rows],
            }
        ),
        200,
    )


@resident_bp.route("/api/requests/<int:req_id>/cancel", methods=["POST"])
@login_required
@role_required("resident")
def cancel_request(req_id: int):
    """Withdraw a request that no tanker has been sent for yet."""
    db = get_db()
    row = db.execute("SELECT * FROM requests WHERE id = ?", (req_id,)).fetchone()
    if row is None or row["user_id"] != _current_user_id():
        return jsonify({"error": "Request not found."}), 404
    open_deliveries = db.execute(
        "SELECT COUNT(*) FROM deliveries WHERE request_id = ? "
        "AND status IN ('prioritized', 'dispatched', 'en_route')", (req_id,)).fetchone()[0]
    if row["status"] not in ("requested", "prioritized", "partial") or open_deliveries:
        return jsonify({"error": "A tanker is already assigned to this request, so it "
                                 "can't be withdrawn here. Contact the water office.",
                        "field": "status"}), 409
    try:
        db.execute("UPDATE requests SET status = 'cancelled', updated_at = datetime('now') "
                   "WHERE id = ?", (req_id,))
    except db.IntegrityError:
        db.rollback()
        return jsonify({"error": "This local database predates cancellations; delete "
                                 "aqua.db and restart."}), 409
    db.execute("INSERT INTO audit_log (request_id, event, detail) VALUES (?, 'cancelled', ?)",
               (req_id, "Withdrawn by resident"))
    db.commit()
    return jsonify({"ok": True})
