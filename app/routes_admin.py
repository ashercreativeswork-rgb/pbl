"""Municipal admin dashboard routes (owned by Deon / W4).

Implements API.md §Admin:
  pages    — GET /admin, GET /algorithms
  JSON API — GET /api/admin/{requests,queue,fleet,deliveries,stats,report}
             PATCH /api/admin/fleet/<id>, POST /api/admin/allocate

Note: the blueprint has NO ``url_prefix`` — API.md requires the pages
at ``/admin`` and ``/algorithms`` AND the JSON API at ``/api/admin/*``,
so every route below declares its full path.
"""
import csv
import io
import json
from datetime import datetime
from functools import wraps

from flask import Blueprint, Response, current_app, jsonify, render_template, request
from werkzeug.security import generate_password_hash

from app import get_db
from app.core.dsa import (WAITING_STATUSES, audit_count, get_delivery_log,
                          get_request_store, refresh_priorities, sync_request)
from app.services import notify
from app.services.routing import haversine_km, route as road_route

admin_bp = Blueprint("admin", __name__)


# ---------------------------------------------------------------------------
# Role guards — API.md §Auth (implemented by Mayank / W1)
# ---------------------------------------------------------------------------
# Defensive import (WORKSTREAMS §4): the decorators are a documented
# contract but feat/w1-core may not be merged while W4 is built in
# parallel. The moment W1 lands, these names resolve to the real guards
# automatically; the fallback only exists so the app boots beforehand.
# Import path is confirmed via HANDOFF.md (W4 → W1 entry).
# ---------------------------------------------------------------------------
try:
    from app.auth import login_required, role_required  # type: ignore
except ImportError:  # pragma: no cover - pre-integration scaffold
    try:
        from app.core import login_required, role_required  # type: ignore
    except ImportError:  # pragma: no cover - pre-integration scaffold
        import warnings

        warnings.warn(
            "W4: W1 auth guards not found — using permissive fallback. "
            "Replaced automatically once feat/w1-core merges.",
            RuntimeWarning,
        )

        def login_required(f):
            """TEMPORARY pre-W1 stand-in: no session system yet."""

            @wraps(f)
            def wrapper(*args, **kwargs):
                return f(*args, **kwargs)

            return wrapper

        def role_required(role):
            """TEMPORARY pre-W1 stand-in: accept any caller."""

            def decorator(f):
                @wraps(f)
                def wrapper(*args, **kwargs):
                    return f(*args, **kwargs)

                return wrapper

            return decorator


# ---------------------------------------------------------------------------
# Pages (HTML)
# ---------------------------------------------------------------------------
@admin_bp.route("/admin")
@login_required
@role_required("admin")
def dashboard():
    """Admin dashboard shell — data is loaded by static/js/admin.js."""
    return render_template("admin/dashboard.html")


@admin_bp.route("/algorithms")
@login_required
@role_required("admin")
def algorithms():
    """Algorithms explainer: all 7 structures (simulated data)."""
    return render_template("algorithms.html")


# ---------------------------------------------------------------------------
# JSON API (API.md §Admin)
# ---------------------------------------------------------------------------
VALID_REQUEST_STATUSES = frozenset(
    ("requested", "prioritized", "allocated", "dispatched",
     "en_route", "fulfilled", "partial", "cancelled")
)
VALID_DELIVERY_STATUSES = frozenset(
    ("prioritized", "dispatched", "en_route", "fulfilled", "cancelled")
)
# Requests the allocator may pull (API.md §Admin auto-allocate step 1)
ALLOCATABLE_STATUSES = ("requested", "prioritized", "partial")


def _err(message, field=None, code=400):
    """Consistent API.md error shape: {error, field?}."""
    body = {"error": message}
    if field:
        body["field"] = field
    return jsonify(body), code


def _request_dict(row):
    """sqlite3.Row -> API.md shared Request object."""
    return {
        "id": row["id"],
        "locality": row["locality"],
        "household_size": row["household_size"],
        "required_volume_l": row["required_volume_l"],
        "days_without_supply": row["days_without_supply"],
        "storage_remaining_l": row["storage_remaining_l"],
        "vulnerability": row["vulnerability"],
        "severity": row["severity"],
        "wait_hours": row["wait_hours"],
        "population_served": row["population_served"],
        "priority_score": row["priority_score"],
        "status": row["status"],
        "created_at": row["created_at"],
        "lat": row["lat"],
        "lng": row["lng"],
        "address": row["address"],
        "verified": bool(row["verified"]) if "verified" in row.keys() else False,
        "duplicate_of": row["duplicate_of"] if "duplicate_of" in row.keys() else None,
        "reject_reason": row["reject_reason"] if "reject_reason" in row.keys() else None,
    }


def _tanker_dict(row):
    """DB row -> API.md fleet object (+ locations and operator)."""
    keys = row.keys()
    return {
        "id": row["id"],
        "reg_no": row["reg_no"],
        "capacity_l": row["capacity_l"],
        "status": row["status"],
        "driver_name": row["driver_name"],
        "operator_id": row["operator_id"],
        "operator_name": row["operator_name"] if "operator_name" in keys else None,
        "base_lat": row["base_lat"],
        "base_lng": row["base_lng"],
        "current_lat": row["current_lat"],
        "current_lng": row["current_lng"],
        "location_updated_at": row["location_updated_at"],
    }


_TANKER_SQL = ("SELECT t.*, u.full_name AS operator_name FROM tankers t "
               "LEFT JOIN users u ON u.id = t.operator_id")


def _delivery_dict(row):
    """sqlite3.Row -> API.md shared Delivery object."""
    return {
        "id": row["id"],
        "request_id": row["request_id"],
        "tanker_id": row["tanker_id"],
        "tanker_reg": row["tanker_reg"],
        "capacity_l": row["capacity_l"],
        "planned_volume_l": row["planned_volume_l"],
        "allocated_volume_l": row["allocated_volume_l"],
        "partial": row["allocated_volume_l"] < row["planned_volume_l"],
        "status": row["status"],
        "route_path": row["route_path"],
        "route_distance_km": row["route_distance_km"],
        "actual_volume_l": row["actual_volume_l"],
        "confirmed_by": row["confirmed_by"],
        "assigned_at": row["assigned_at"],
        "dispatched_at": row["dispatched_at"],
        "en_route_at": row["en_route_at"],
        "delivered_at": row["delivered_at"],
        "route_duration_min": row["route_duration_min"],
        "route_provider": row["route_provider"],
        "route_geometry": json.loads(row["route_geometry"]) if row["route_geometry"] else None,
        "locality": row["locality"],
        "dest_lat": row["dest_lat"],
        "dest_lng": row["dest_lng"],
        "trip_id": row["trip_id"],
        "stop_seq": row["stop_seq"],
        "trip_size": row["trip_size"] if "trip_size" in row.keys() else None,
        "proof": ({
            "on_site": bool(row["within_geofence"]),
            "distance_m": row["proof_distance_m"],
            "override_reason": row["override_reason"],
            "has_photo": bool(row["has_photo"]),
            "resident_response": row["resident_response"],
            "resident_note": row["resident_note"],
        } if "proof_id" in row.keys() and row["proof_id"] is not None else None),
    }


def _ranked_requests(statuses=None):
    """Requests in max-heap order — priority desc, longer wait wins ties.

    Wires W2's PriorityHeap (SIGNATURES §3) into the visible board; the
    inline sort is a TEMPORARY stand-in until feat/w2-algorithms merges
    (same ordering contract, computed from the DB columns).
    """
    db = get_db()
    refresh_priorities(db)  # age waiting requests before ranking
    sql = ("SELECT r.*, l.name AS locality FROM requests r "
           "JOIN localities l ON l.id = r.locality_id")
    params = []
    if statuses:
        sql += " WHERE r.status IN (" + ",".join("?" * len(statuses)) + ")"
        params.extend(statuses)
    sql += " ORDER BY r.id"
    reqs = [_request_dict(r) for r in db.execute(sql, params).fetchall()]
    try:
        from algorithms.priority_heap import PriorityHeap

        heap = PriorityHeap()
        for req in reqs:
            heap.insert(req)
        return heap.to_sorted_list()
    except NotImplementedError:  # pragma: no cover - pre-W2 scaffold
        def key(q):
            score = q["priority_score"]
            return (score if score is not None else float("-inf"),
                    q["wait_hours"])
        return sorted(reqs, key=key, reverse=True)


def _intake_queue():
    """FIFO intake order (arrival order) — wires W2's IntakeQueue.

    Only requests still waiting for water are in the queue; once a
    request is allocated it has left the queue.
    """
    db = get_db()
    refresh_priorities(db)
    placeholders = ",".join("?" * len(WAITING_STATUSES))
    rows = db.execute(
        "SELECT r.*, l.name AS locality FROM requests r "
        "JOIN localities l ON l.id = r.locality_id "
        f"WHERE r.status IN ({placeholders}) "
        "ORDER BY r.created_at ASC, r.id ASC",
        WAITING_STATUSES,
    ).fetchall()
    reqs = [_request_dict(r) for r in rows]
    try:
        from algorithms.intake_queue import IntakeQueue

        queue = IntakeQueue()
        for req in reqs:
            queue.enqueue(req)
        return queue.to_list()
    except NotImplementedError:  # pragma: no cover - pre-W2 scaffold
        return reqs


def _fetch_deliveries(status=None):
    """Deliveries newest-first, joined with tanker reg/capacity."""
    db = get_db()
    sql = ("SELECT d.*, t.reg_no AS tanker_reg, t.capacity_l, "
           "l.name AS locality, COALESCE(r.lat, l.lat) AS dest_lat, "
           "COALESCE(r.lng, l.lng) AS dest_lng, "
           "(SELECT COUNT(*) FROM deliveries x WHERE x.trip_id = d.trip_id "
           " AND x.status != 'cancelled') AS trip_size, "
           "p.id AS proof_id, p.within_geofence, p.distance_m AS proof_distance_m, "
           "p.override_reason, CASE WHEN p.photo IS NULL THEN 0 ELSE 1 END AS has_photo, "
           "p.resident_response, p.resident_note "
           "FROM deliveries d JOIN tankers t ON t.id = d.tanker_id "
           "JOIN requests r ON r.id = d.request_id "
           "JOIN localities l ON l.id = r.locality_id "
           "LEFT JOIN delivery_proofs p ON p.delivery_id = d.id")
    params = []
    if status:
        sql += " WHERE d.status = ?"
        params.append(status)
    sql += " ORDER BY d.assigned_at DESC, d.id DESC"
    return [_delivery_dict(r)
            for r in db.execute(sql, params).fetchall()]


@admin_bp.route("/api/admin/stats")
@login_required
@role_required("admin")
def api_stats():
    """Counters for the stats row (API.md §Admin)."""
    db = get_db()

    def count(sql, *params):
        return db.execute(sql, params).fetchone()[0]

    stats = {
        "requests_total": count("SELECT COUNT(*) FROM requests"),
        # pending = not yet covered by an allocation (partials still owe)
        "pending": count(
            "SELECT COUNT(*) FROM requests WHERE status IN "
            "('requested','prioritized','partial')"),
        "active_deliveries": count(
            "SELECT COUNT(*) FROM deliveries WHERE status IN "
            "('prioritized','dispatched','en_route')"),
        "fulfilled": count(
            "SELECT COUNT(*) FROM requests WHERE status = 'fulfilled'"),
        "fleet_available": count(
            "SELECT COUNT(*) FROM tankers WHERE status = 'available'"),
        "litres_delivered": count(
            "SELECT COALESCE(SUM(COALESCE(actual_volume_l, "
            "allocated_volume_l)), 0) FROM deliveries "
            "WHERE status = 'fulfilled'"),
    }
    return jsonify(stats)


@admin_bp.route("/api/admin/requests")
@login_required
@role_required("admin")
def api_requests():
    """Ranked request board — heap order (API.md §Admin)."""
    status = request.args.get("status")
    if status and status not in VALID_REQUEST_STATUSES:
        return _err("unknown request status", "status")
    ranked = _ranked_requests((status,) if status else None)
    locality = (request.args.get("locality") or "").strip()
    if locality:
        # Hash-map secondary index: O(1) bucket lookup instead of a scan.
        ids = {r["id"] for r in get_request_store().by_locality(locality)}
        ranked = [r for r in ranked if r["id"] in ids]
    return jsonify({"requests": ranked})


@admin_bp.route("/api/admin/audit")
@login_required
@role_required("admin")
def api_audit():
    """Audit trail from the linked list, newest first (?limit=, default 50)."""
    try:
        limit = max(1, min(int(request.args.get("limit", 50)), 500))
    except ValueError:
        return _err("limit must be an integer", "limit")
    log = get_delivery_log(limit)          # linked list, oldest -> newest
    events = log.to_list()[::-1]          # newest first for the UI
    return jsonify({"events": events, "total": audit_count()})


@admin_bp.route("/api/admin/queue")
@login_required
@role_required("admin")
def api_queue():
    """FIFO intake queue — arrival order (API.md §Admin)."""
    return jsonify({"queue": _intake_queue()})


@admin_bp.route("/api/admin/fleet")
@login_required
@role_required("admin")
def api_fleet():
    """Tanker registry (API.md §Admin)."""
    rows = get_db().execute(
        _TANKER_SQL + " ORDER BY t.capacity_l DESC, t.id").fetchall()
    return jsonify({"tankers": [_tanker_dict(r) for r in rows]})


def _coord(data, lat_key, lng_key):
    """Validate an optional (lat, lng) pair -> (lat, lng) | (None, None) | error str."""
    lat, lng = data.get(lat_key), data.get(lng_key)
    if lat in (None, "") and lng in (None, ""):
        return None, None, None
    try:
        lat, lng = float(lat), float(lng)
    except (TypeError, ValueError):
        return None, None, f"{lat_key}/{lng_key} must be numbers"
    if not (-90 <= lat <= 90 and -180 <= lng <= 180):
        return None, None, f"{lat_key}/{lng_key} out of range"
    return lat, lng, None


def _valid_operator(db, operator_id):
    if operator_id in (None, ""):
        return True
    return db.execute("SELECT 1 FROM users WHERE id = ? AND role = 'operator'",
                      (operator_id,)).fetchone() is not None


@admin_bp.route("/api/admin/fleet/<int:tanker_id>", methods=["PATCH"])
@login_required
@role_required("admin")
def api_fleet_update(tanker_id):
    """Update a tanker: status, driver_name, operator_id, base_lat/base_lng."""
    data = request.get_json(silent=True) or {}
    db = get_db()
    if db.execute("SELECT id FROM tankers WHERE id = ?", (tanker_id,)).fetchone() is None:
        return _err("tanker not found", code=404)
    sets, params = [], []
    if "status" in data:
        if data["status"] not in ("available", "assigned", "maintenance"):
            return _err("status must be available, assigned or maintenance", "status")
        sets.append("status = ?"); params.append(data["status"])
    if "driver_name" in data:
        sets.append("driver_name = ?")
        params.append((str(data["driver_name"] or "").strip() or None))
    if "operator_id" in data:
        if not _valid_operator(db, data["operator_id"]):
            return _err("operator_id must be an operator account", "operator_id")
        sets.append("operator_id = ?"); params.append(data["operator_id"] or None)
    if "base_lat" in data or "base_lng" in data:
        lat, lng, error = _coord(data, "base_lat", "base_lng")
        if error:
            return _err(error, "base_lat")
        sets += ["base_lat = ?", "base_lng = ?"]; params += [lat, lng]
    if not sets:
        return _err("nothing to update", "status")
    db.execute(f"UPDATE tankers SET {', '.join(sets)} WHERE id = ?",
               (*params, tanker_id))
    db.commit()
    tanker = db.execute(_TANKER_SQL + " WHERE t.id = ?", (tanker_id,)).fetchone()
    return jsonify({"tanker": _tanker_dict(tanker)})


@admin_bp.route("/api/admin/fleet", methods=["POST"])
@login_required
@role_required("admin")
def api_fleet_create():
    """Add a new tanker: {reg_no, capacity_l, driver_name?, base_node?}."""
    data = request.get_json(silent=True) or {}
    reg_no = (data.get("reg_no") or "").strip()
    capacity_l = data.get("capacity_l")
    driver_name = (data.get("driver_name") or "").strip() or None
    base_node = (data.get("base_node") or "depot").strip()
    operator_id = data.get("operator_id") or None

    if not reg_no:
        return _err("reg_no is required", "reg_no")
    if isinstance(capacity_l, str) and capacity_l.strip().isdigit():
        capacity_l = int(capacity_l)
    if not isinstance(capacity_l, int) or isinstance(capacity_l, bool) \
            or not 100 <= capacity_l <= 50000:
        return _err("capacity_l must be a whole number of litres (100-50,000)", "capacity_l")
    lat, lng, error = _coord(data, "base_lat", "base_lng")
    if error:
        return _err(error, "base_lat")
    cfg = current_app.config
    if lat is None:
        lat, lng = cfg["DEPOT_LAT"], cfg["DEPOT_LNG"]

    db = get_db()
    if not _valid_operator(db, operator_id):
        return _err("operator_id must be an operator account", "operator_id")
    if db.execute("SELECT 1 FROM tankers WHERE reg_no = ?", (reg_no,)).fetchone():
        return _err("tanker with this reg_no already exists", "reg_no", 409)

    new_id = db.insert(
        "INSERT INTO tankers (reg_no, capacity_l, driver_name, base_node, operator_id, "
        "base_lat, base_lng) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (reg_no, capacity_l, driver_name, base_node, operator_id, lat, lng)
    )
    db.commit()
    tanker = db.execute(_TANKER_SQL + " WHERE t.id = ?", (new_id,)).fetchone()
    return jsonify({"tanker": _tanker_dict(tanker)}), 201


@admin_bp.route("/api/admin/deliveries")
@login_required
@role_required("admin")
def api_deliveries():
    """Delivery monitor (API.md §Admin)."""
    status = request.args.get("status")
    if status and status not in VALID_DELIVERY_STATUSES:
        return _err("unknown delivery status", "status")
    return jsonify({"deliveries": _fetch_deliveries(status)})


# ---------------------------------------------------------------------------
# Allocation — auto (greedy via W2's allocate() + Dijkstra route) and
# manual (explicit pair), both with explicit partial fulfilment.
# ---------------------------------------------------------------------------
def _remaining_demand(db, request_id, required_l, status):
    """Litres still owed for a request.

    A `partial` request already has deliveries covering part of its
    demand — re-allocation must ask only for the remainder, otherwise a
    second auto-run would double-cover it.
    """
    if status != "partial":
        return required_l
    used = db.execute(
        "SELECT COALESCE(SUM(allocated_volume_l), 0) FROM deliveries "
        "WHERE request_id = ? AND status != 'cancelled'", (request_id,)).fetchone()[0]
    return max(required_l - used, 0)


def _greedy_match(reqs, tankers, distance_fn=None):
    """Run W2's allocate() per SIGNATURES §4 (TEMPORARY fallback below)."""
    try:
        from algorithms.allocation import allocate
        return allocate(reqs, tankers, distance_fn)
    except NotImplementedError:  # pragma: no cover - pre-W2 scaffold
        return _fallback_greedy(reqs, tankers)


def _fallback_greedy(reqs, tankers):
    """TEMPORARY mirror of SIGNATURES §4 until feat/w2-algorithms merges.

    Largest tanker first, one tanker per request per call, a used tanker
    is not reusable within the call, partial fulfilment is explicit.
    """
    pool = sorted(tankers, key=lambda t: t["capacity_l"], reverse=True)
    used, out = set(), []
    for req in reqs:                       # requests arrive ranked
        planned = req["required_volume_l"]
        if planned <= 0:
            continue
        tanker = next(
            (t for t in pool
             if t["id"] not in used and t["status"] == "available"), None)
        if tanker is None:                 # no capacity left at all
            break
        used.add(tanker["id"])
        allocated = min(planned, tanker["capacity_l"])
        out.append({
            "request_id": req["id"],
            "tanker_id": tanker["id"],
            "planned_l": planned,
            "allocated_l": allocated,
            "fulfilled": allocated == planned,
            "pending_l": planned - allocated,
        })
    return out


def _tanker_origin(tanker_row):
    """Where the tanker starts: fresh GPS fix (< 30 min) else its base."""
    from app.db import parse_ts, utc_now

    if tanker_row["current_lat"] is not None and tanker_row["location_updated_at"]:
        age = parse_ts(utc_now()) - parse_ts(tanker_row["location_updated_at"])
        if age.total_seconds() < 1800:
            return (tanker_row["current_lat"], tanker_row["current_lng"])
    if tanker_row["base_lat"] is not None:
        return (tanker_row["base_lat"], tanker_row["base_lng"])
    cfg = current_app.config
    return (cfg["DEPOT_LAT"], cfg["DEPOT_LNG"])


def _request_point(req_row):
    """Delivery point: the resident's pin, else the locality centre."""
    if req_row["lat"] is not None and req_row["lng"] is not None:
        return (req_row["lat"], req_row["lng"])
    if req_row["loc_lat"] is not None:
        return (req_row["loc_lat"], req_row["loc_lng"])
    cfg = current_app.config
    return (cfg["MAP_CENTER_LAT"], cfg["MAP_CENTER_LNG"])


def _route_for(tanker_row, req_row):
    """Optimal road route tanker -> delivery point (app/services/routing.py)."""
    return road_route(_tanker_origin(tanker_row), _request_point(req_row))


_REQ_SQL = ("SELECT r.*, l.name AS locality, l.lat AS loc_lat, l.lng AS loc_lng "
            "FROM requests r JOIN localities l ON l.id = r.locality_id")


def _persist_trips(trips):
    """Write planned trips to the DB (API.md §Admin auto-allocate step 3).

    Per trip: claim the tanker atomically (skip the trip if someone else
    got it first). Per stop, in visiting order: insert a `deliveries` row
    (status `prioritized`) whose route is the leg from the previous stop
    (or the tanker's start), set the request `allocated` (or `partial`)
    and append audit event `allocated`. Stops of one trip share `trip_id`
    (the id of the trip's first delivery) and carry `stop_seq` 1..n.
    Returns (allocations, partial, trip_summaries).
    """
    db = get_db()
    results, partials, summaries = [], [], []
    for trip in trips:
        tanker = db.execute("SELECT * FROM tankers WHERE id = ?",
                            (trip["tanker_id"],)).fetchone()
        stops = [s for s in trip["stops"] if int(s["allocated_l"]) > 0]
        if tanker is None or not stops:
            continue
        reqs = {}
        for stop in stops:
            row = db.execute(_REQ_SQL + " WHERE r.id = ?", (stop["request_id"],)).fetchone()
            if row is not None:
                reqs[stop["request_id"]] = row
        stops = [s for s in stops if s["request_id"] in reqs]
        if not stops:
            continue
        # Claim the tanker atomically: if another admin grabbed it a moment
        # ago, the UPDATE matches no row and we skip this trip.
        claimed = db.execute(
            "UPDATE tankers SET status = 'assigned' WHERE id = ? AND status = 'available'",
            (tanker["id"],))
        if claimed.rowcount != 1:
            continue

        multi = len(stops) > 1
        trip_id, here = None, _tanker_origin(tanker)
        trip_km = trip_min = 0.0
        for seq, stop in enumerate(stops, start=1):
            req = reqs[stop["request_id"]]
            planned, allocated = int(stop["planned_l"]), int(stop["allocated_l"])
            pending = int(stop.get("pending_l", planned - allocated))
            dest = _request_point(req)
            rt = road_route(here, dest)
            here = dest
            trip_km += rt["distance_km"] or 0
            trip_min += rt["duration_min"] or 0
            route_path = (f"{tanker['reg_no']} -> {req['locality']}" if not multi else
                          f"{tanker['reg_no']} stop {seq}/{len(stops)} -> {req['locality']}")
            delivery_id = db.insert(
                "INSERT INTO deliveries (request_id, tanker_id, operator_id, "
                "planned_volume_l, allocated_volume_l, status, route_path, "
                "route_distance_km, route_duration_min, route_geometry, route_provider, "
                "trip_id, stop_seq) "
                "VALUES (?, ?, ?, ?, ?, 'prioritized', ?, ?, ?, ?, ?, ?, ?)",
                (req["id"], tanker["id"], tanker["operator_id"], planned, allocated,
                 route_path, rt["distance_km"], rt["duration_min"],
                 json.dumps(rt["coords"]), rt["provider"], trip_id, seq))
            if trip_id is None:
                trip_id = delivery_id
                db.execute("UPDATE deliveries SET trip_id = ? WHERE id = ?",
                           (trip_id, delivery_id))
            db.execute(
                "UPDATE requests SET status = ?, updated_at = datetime('now') WHERE id = ?",
                ("partial" if pending > 0 else "allocated", req["id"]))
            detail = f"tanker {tanker['reg_no']}: {allocated}/{planned} L"
            if pending > 0:
                detail += f", {pending} L pending"
            if multi:
                detail += f", stop {seq} of {len(stops)} on trip #{trip_id}"
            detail += (f", route {rt['distance_km']} km / ~{rt['duration_min']:.0f} min "
                       f"via {rt['provider']}")
            db.execute(
                "INSERT INTO audit_log (request_id, delivery_id, event, detail)"
                " VALUES (?, ?, 'allocated', ?)", (req["id"], delivery_id, detail))
            results.append({
                "delivery_id": delivery_id, "request_id": req["id"],
                "tanker_id": tanker["id"], "tanker_reg": tanker["reg_no"],
                "planned_l": planned, "allocated_l": allocated,
                "fulfilled": pending == 0, "pending_l": pending,
                "route_path": route_path, "route_distance_km": rt["distance_km"],
                "route_duration_min": rt["duration_min"], "route_provider": rt["provider"],
                "trip_id": trip_id, "stop_seq": seq,
            })
            if pending > 0:
                partials.append({"request_id": req["id"], "pending_l": pending})
        summaries.append({
            "trip_id": trip_id, "tanker_reg": tanker["reg_no"], "stops": len(stops),
            "load_l": sum(int(s["allocated_l"]) for s in stops),
            "capacity_l": int(tanker["capacity_l"]),
            "route_km": round(trip_km, 2), "route_min": round(trip_min, 1),
            "straight_km": trip.get("km"), "straight_km_unordered": trip.get("km_unordered"),
            "operator_id": tanker["operator_id"],
        })
    db.commit()
    for res in results:
        sync_request(db, res["request_id"])
        notify.notify_request_owner(
            db, res["request_id"],
            f"tanker {res['tanker_reg']} assigned to request #{res['request_id']} "
            f"({res['allocated_l']:,} L). We'll tell you when it leaves.")
    for trip in summaries:
        n = trip["stops"]
        notify.notify_operator(
            db, trip.pop("operator_id"),
            f"New job for {trip['tanker_reg']}: {n} stop{'s' if n > 1 else ''}, "
            f"{trip['load_l']:,} L. Open AquaPriority to start.")
    return results, partials, summaries


def _matches_to_trips(matches):
    """One-stop trips from allocate() matches (manual allocation)."""
    return [{"tanker_id": m["tanker_id"], "stops": [m]} for m in matches]


def _auto_allocate():
    """Plan multi-stop trips over the ranked board (algorithms/trip_planner.py)."""
    from algorithms.trip_planner import plan_trips

    db = get_db()
    ranked = _ranked_requests(ALLOCATABLE_STATUSES)
    points = {r["id"]: _request_point(r) for r in db.execute(_REQ_SQL).fetchall()}
    reqs = []
    for req in ranked:
        remaining = _remaining_demand(
            db, req["id"], req["required_volume_l"], req["status"])
        if remaining <= 0:      # already fully covered elsewhere
            continue
        if current_app.config.get("REQUIRE_VERIFICATION") and not req.get("verified"):
            continue            # waits until an admin verifies it
        reqs.append({"id": req["id"], "required_volume_l": remaining,
                     "point": points[req["id"]]})

    tanker_rows = db.execute(
        "SELECT * FROM tankers WHERE status = 'available' "
        "ORDER BY capacity_l DESC").fetchall()
    tankers = [{"id": r["id"], "capacity_l": r["capacity_l"], "status": "available",
                "origin": _tanker_origin(r)} for r in tanker_rows]
    cfg = current_app.config
    trips = (plan_trips(reqs, tankers, radius_km=cfg.get("TRIP_RADIUS_KM", 2.0),
                        max_stops=cfg.get("TRIP_MAX_STOPS", 5))
             if reqs and tankers else [])
    allocations, partials, summaries = _persist_trips(trips)
    return jsonify({"allocations": allocations, "partial": partials, "trips": summaries})


def _manual_allocate(data):
    """Explicit request + tanker pair (API.md §Admin allocate)."""
    request_id = data.get("request_id")
    tanker_id = data.get("tanker_id")
    if not isinstance(request_id, int) or isinstance(request_id, bool):
        return _err("request_id is required and must be an integer",
                    "request_id")
    if not isinstance(tanker_id, int) or isinstance(tanker_id, bool):
        return _err("tanker_id is required and must be an integer",
                    "tanker_id")

    db = get_db()
    req_row = db.execute(
        "SELECT r.*, l.name AS locality FROM requests r "
        "JOIN localities l ON l.id = r.locality_id WHERE r.id = ?",
        (request_id,)).fetchone()
    if req_row is None:
        return _err("request not found", "request_id", 404)
    tanker_row = db.execute("SELECT * FROM tankers WHERE id = ?",
                            (tanker_id,)).fetchone()
    if tanker_row is None:
        return _err("tanker not found", "tanker_id", 404)
    if req_row["status"] not in ALLOCATABLE_STATUSES:
        return _err(f"request is not awaiting allocation "
                    f"(status: {req_row['status']})", "request_id", 409)
    if tanker_row["status"] != "available":
        return _err(f"tanker is not available "
                    f"(status: {tanker_row['status']})", "tanker_id", 409)

    remaining = _remaining_demand(
        db, request_id, req_row["required_volume_l"], req_row["status"])
    if remaining <= 0:
        return _err("request is already fully covered", "request_id", 409)

    req = _request_dict(req_row)
    req["required_volume_l"] = remaining
    matches = _greedy_match([req], [_tanker_dict(tanker_row)])
    allocations, partials, summaries = _persist_trips(_matches_to_trips(matches))
    return jsonify({"allocations": allocations, "partial": partials, "trips": summaries})


@admin_bp.route("/api/admin/allocate", methods=["POST"])
@login_required
@role_required("admin")
def api_allocate():
    """POST {mode:'auto'} or {mode:'manual', request_id, tanker_id}."""
    data = request.get_json(silent=True) or {}
    mode = data.get("mode")
    if mode == "auto":
        return _auto_allocate()
    if mode == "manual":
        return _manual_allocate(data)
    return _err("mode must be 'auto' or 'manual'", "mode")


# ---------------------------------------------------------------------------
# CSV report export (API.md §Admin columns)
# ---------------------------------------------------------------------------
REPORT_COLUMNS = [
    "request_id", "locality", "address", "lat", "lng", "priority_score",
    "status", "tanker", "delivery_status", "planned_l", "allocated_l",
    "actual_l", "route_km", "route_min", "assigned_at", "delivered_at",
]


@admin_bp.route("/api/admin/report")
@login_required
@role_required("admin")
def api_report():
    """text/csv attachment `aquapriority-report.csv`.

    One row per delivery; requests without a delivery get one row with
    empty delivery columns. `?from=&to=` (YYYY-MM-DD, inclusive) filter
    by request submission date.
    """
    from_date = request.args.get("from") or None
    to_date = request.args.get("to") or None
    for field, value in (("from", from_date), ("to", to_date)):
        if value:
            try:
                datetime.strptime(value, "%Y-%m-%d")
            except ValueError:
                return _err(f"{field} must be a date (YYYY-MM-DD)", field)
    if from_date and to_date and from_date > to_date:
        return _err("from must be on or before to", "from")

    db = get_db()
    sql = ("SELECT r.id AS request_id, l.name AS locality, "
           "r.priority_score, r.status AS request_status, r.address, "
           "COALESCE(r.lat, l.lat) AS lat, COALESCE(r.lng, l.lng) AS lng, "
           "t.reg_no AS tanker, d.status AS delivery_status, "
           "d.planned_volume_l, d.allocated_volume_l, "
           "d.actual_volume_l, d.route_distance_km, d.route_duration_min, "
           "d.assigned_at, d.delivered_at "
           "FROM requests r "
           "JOIN localities l ON l.id = r.locality_id "
           "LEFT JOIN deliveries d ON d.request_id = r.id "
           "LEFT JOIN tankers t ON t.id = d.tanker_id")
    where, params = [], []
    if from_date:
        where.append("substr(r.created_at, 1, 10) >= ?")
        params.append(from_date)
    if to_date:
        where.append("substr(r.created_at, 1, 10) <= ?")
        params.append(to_date)
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY r.id, d.id"

    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(REPORT_COLUMNS)
    for row in db.execute(sql, params).fetchall():
        writer.writerow([
            row["request_id"],
            row["locality"],
            row["address"] or "",
            "" if row["lat"] is None else row["lat"],
            "" if row["lng"] is None else row["lng"],
            "" if row["priority_score"] is None else row["priority_score"],
            row["request_status"],
            row["tanker"] or "",
            row["delivery_status"] or "",
            row["planned_volume_l"] or "",
            row["allocated_volume_l"] or "",
            row["actual_volume_l"] or "",
            row["route_distance_km"] or "",
            row["route_duration_min"] or "",
            row["assigned_at"] or "",
            row["delivered_at"] or "",
        ])
    return Response(
        buf.getvalue(),
        mimetype="text/csv",
        headers={"Content-Disposition":
                 'attachment; filename="aquapriority-report.csv"'})


# ---------------------------------------------------------------------------
# Operator accounts (admins create drivers; residents self-register)
# ---------------------------------------------------------------------------
def _operator_dict(row):
    return {"id": row["id"], "username": row["username"],
            "full_name": row["full_name"], "phone": row["phone"],
            "active": bool(row["active"]), "created_at": row["created_at"]}


@admin_bp.route("/api/admin/operators")
@login_required
@role_required("admin")
def api_operators():
    rows = get_db().execute(
        "SELECT * FROM users WHERE role = 'operator' ORDER BY full_name").fetchall()
    return jsonify({"operators": [_operator_dict(r) for r in rows]})


@admin_bp.route("/api/admin/operators", methods=["POST"])
@login_required
@role_required("admin")
def api_operator_create():
    """Create a tanker operator: {username, password, full_name, phone?}."""
    import re

    from app.services.notify import normalise_phone

    data = request.get_json(silent=True) or {}
    username = str(data.get("username") or "").strip().lower()
    password = str(data.get("password") or "")
    full_name = str(data.get("full_name") or "").strip()
    phone_raw = str(data.get("phone") or "").strip()
    if not re.match(r"^[a-z0-9_-]{3,32}$", username):
        return _err("username must be 3-32 characters: a-z, 0-9, _ or -", "username")
    if len(password) < 8:
        return _err("password must be at least 8 characters", "password")
    if not full_name or len(full_name) > 80:
        return _err("full_name is required (max 80 characters)", "full_name")
    phone = normalise_phone(phone_raw) if phone_raw else None
    if phone_raw and phone is None:
        return _err("enter a valid mobile number", "phone")
    db = get_db()
    if db.execute("SELECT 1 FROM users WHERE username = ?", (username,)).fetchone():
        return _err("username already taken", "username", 409)
    new_id = db.insert(
        "INSERT INTO users (username, password_hash, role, full_name, phone) "
        "VALUES (?, ?, 'operator', ?, ?)",
        (username, generate_password_hash(password, method="pbkdf2:sha256"),
         full_name, phone))
    db.commit()
    row = db.execute("SELECT * FROM users WHERE id = ?", (new_id,)).fetchone()
    return jsonify({"operator": _operator_dict(row)}), 201


@admin_bp.route("/api/admin/operators/<int:user_id>", methods=["PATCH"])
@login_required
@role_required("admin")
def api_operator_update(user_id):
    """{active?: bool, password?: str, phone?: str} — deactivate, reset, edit."""
    from app.services.notify import normalise_phone

    data = request.get_json(silent=True) or {}
    db = get_db()
    if not db.execute("SELECT 1 FROM users WHERE id = ? AND role = 'operator'",
                      (user_id,)).fetchone():
        return _err("operator not found", code=404)
    sets, params = [], []
    if "active" in data:
        sets.append("active = ?"); params.append(1 if data["active"] else 0)
    if data.get("password"):
        if len(str(data["password"])) < 8:
            return _err("password must be at least 8 characters", "password")
        sets.append("password_hash = ?")
        params.append(generate_password_hash(str(data["password"]), method="pbkdf2:sha256"))
    if "phone" in data:
        phone = normalise_phone(data["phone"]) if data["phone"] else None
        if data["phone"] and phone is None:
            return _err("enter a valid mobile number", "phone")
        sets.append("phone = ?"); params.append(phone)
    if not sets:
        return _err("nothing to update", "active")
    db.execute(f"UPDATE users SET {', '.join(sets)} WHERE id = ?", (*params, user_id))
    if data.get("active") is False:
        db.execute("UPDATE tankers SET operator_id = NULL WHERE operator_id = ?", (user_id,))
    db.commit()
    row = db.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
    return jsonify({"operator": _operator_dict(row)})


# ---------------------------------------------------------------------------
# Localities (service areas) — admins can correct centres on the map
# ---------------------------------------------------------------------------
def _locality_dict(row):
    return {"id": row["id"], "name": row["name"], "ward": row["ward"],
            "population": row["population"], "severity": row["severity"],
            "lat": row["lat"], "lng": row["lng"]}


@admin_bp.route("/api/admin/localities")
@login_required
@role_required("admin")
def api_localities():
    rows = get_db().execute("SELECT * FROM localities ORDER BY name").fetchall()
    return jsonify({"localities": [_locality_dict(r) for r in rows]})


@admin_bp.route("/api/admin/localities", methods=["POST"])
@login_required
@role_required("admin")
def api_locality_create():
    """Add a service area: {name, ward, population, severity?, lat, lng}."""
    data = request.get_json(silent=True) or {}
    name = str(data.get("name") or "").strip()
    ward = str(data.get("ward") or "").strip()
    if not name or len(name) > 60:
        return _err("name is required (max 60 characters)", "name")
    if not ward:
        return _err("ward is required", "ward")
    try:
        population = int(data.get("population"))
        severity = float(data.get("severity", 5.0))
    except (TypeError, ValueError):
        return _err("population must be a whole number", "population")
    if population < 1 or not 0 <= severity <= 10:
        return _err("population must be >= 1 and severity 0-10", "population")
    lat, lng, error = _coord(data, "lat", "lng")
    if error or lat is None:
        return _err(error or "pick the locality centre on the map", "lat")
    db = get_db()
    if db.execute("SELECT 1 FROM localities WHERE LOWER(name) = LOWER(?)", (name,)).fetchone():
        return _err("locality already exists", "name", 409)
    new_id = db.insert(
        "INSERT INTO localities (name, ward, population, severity, lat, lng) "
        "VALUES (?, ?, ?, ?, ?, ?)", (name, ward, population, severity, lat, lng))
    db.commit()
    row = db.execute("SELECT * FROM localities WHERE id = ?", (new_id,)).fetchone()
    return jsonify({"locality": _locality_dict(row)}), 201


@admin_bp.route("/api/admin/localities/<int:loc_id>", methods=["PATCH"])
@login_required
@role_required("admin")
def api_locality_update(loc_id):
    data = request.get_json(silent=True) or {}
    db = get_db()
    if not db.execute("SELECT 1 FROM localities WHERE id = ?", (loc_id,)).fetchone():
        return _err("locality not found", code=404)
    sets, params = [], []
    if "lat" in data or "lng" in data:
        lat, lng, error = _coord(data, "lat", "lng")
        if error or lat is None:
            return _err(error or "lat/lng required", "lat")
        sets += ["lat = ?", "lng = ?"]; params += [lat, lng]
    if "population" in data:
        try:
            pop = int(data["population"])
        except (TypeError, ValueError):
            return _err("population must be a whole number", "population")
        if pop < 1:
            return _err("population must be >= 1", "population")
        sets.append("population = ?"); params.append(pop)
    if not sets:
        return _err("nothing to update", "lat")
    db.execute(f"UPDATE localities SET {', '.join(sets)} WHERE id = ?", (*params, loc_id))
    db.commit()
    row = db.execute("SELECT * FROM localities WHERE id = ?", (loc_id,)).fetchone()
    return jsonify({"locality": _locality_dict(row)})


# ---------------------------------------------------------------------------
# Live map: everything the admin map needs in one call (polled)
# ---------------------------------------------------------------------------
@admin_bp.route("/api/admin/map")
@login_required
@role_required("admin")
def api_map():
    db = get_db()
    refresh_priorities(db)
    placeholders = ",".join("?" * len(WAITING_STATUSES))
    reqs = db.execute(
        _REQ_SQL + f" WHERE r.status IN ({placeholders}) "
        "ORDER BY r.priority_score DESC", WAITING_STATUSES).fetchall()
    requests_out = []
    for r in reqs:
        lat, lng = _request_point(r)
        requests_out.append({
            "id": r["id"], "locality": r["locality"], "lat": lat, "lng": lng,
            "exact": r["lat"] is not None, "status": r["status"],
            "priority_score": r["priority_score"],
            "required_volume_l": r["required_volume_l"],
            "vulnerability": r["vulnerability"], "address": r["address"]})
    tankers = [_tanker_dict(r) for r in db.execute(_TANKER_SQL + " ORDER BY t.id").fetchall()]
    active = _fetch_deliveries()
    active = [d for d in active if d["status"] in ("prioritized", "dispatched", "en_route")]
    cfg = current_app.config
    return jsonify({
        "depot": {"name": cfg["DEPOT_NAME"], "lat": cfg["DEPOT_LAT"], "lng": cfg["DEPOT_LNG"]},
        "requests": requests_out, "tankers": tankers, "deliveries": active,
        "localities": [_locality_dict(r) for r in db.execute(
            "SELECT * FROM localities ORDER BY name").fetchall()],
    })


# ---------------------------------------------------------------------------
# Trust: verify a genuine request, or reject a fake / duplicate one.
# ---------------------------------------------------------------------------
@admin_bp.route("/api/admin/requests/<int:req_id>/verify", methods=["POST"])
@login_required
@role_required("admin")
def api_request_verify(req_id):
    """Mark a request as checked by the water office (e.g. after a call)."""
    data = request.get_json(silent=True) or {}
    verified = data.get("verified", True) is not False
    db = get_db()
    row = db.execute("SELECT id, status FROM requests WHERE id = ?", (req_id,)).fetchone()
    if row is None:
        return _err("request not found", code=404)
    db.execute("UPDATE requests SET verified = ?, verified_at = "
               + ("datetime('now')" if verified else "NULL")
               + ", updated_at = datetime('now') WHERE id = ?", (1 if verified else 0, req_id))
    db.execute("INSERT INTO audit_log (request_id, event, detail) VALUES (?, ?, ?)",
               (req_id, "verified" if verified else "unverified",
                "Checked and verified by the water office" if verified
                else "Verification removed"))
    db.commit()
    return jsonify({"ok": True, "verified": verified})


@admin_bp.route("/api/admin/requests/<int:req_id>/reject", methods=["POST"])
@login_required
@role_required("admin")
def api_request_reject(req_id):
    """Close a fake or duplicate request before any tanker is sent. Body: {reason}."""
    data = request.get_json(silent=True) or {}
    reason = str(data.get("reason") or "").strip()[:200]
    if len(reason) < 3:
        return _err("give a short reason (3+ characters)", "reason")
    db = get_db()
    row = db.execute("SELECT id, status FROM requests WHERE id = ?", (req_id,)).fetchone()
    if row is None:
        return _err("request not found", code=404)
    open_deliveries = db.execute(
        "SELECT COUNT(*) FROM deliveries WHERE request_id = ? "
        "AND status IN ('prioritized', 'dispatched', 'en_route')", (req_id,)).fetchone()[0]
    if row["status"] not in ("requested", "prioritized", "partial") or open_deliveries:
        return _err("a tanker is already on this request: cancel its delivery first",
                    "status", 409)
    db.execute("UPDATE requests SET status = 'cancelled', reject_reason = ?, "
               "updated_at = datetime('now') WHERE id = ?", (reason, req_id))
    db.execute("INSERT INTO audit_log (request_id, event, detail) VALUES (?, 'rejected', ?)",
               (req_id, f"Rejected by the water office: {reason}"))
    db.commit()
    notify.notify_request_owner(
        db, req_id, f"request #{req_id} was closed by the water office: {reason}")
    return jsonify({"ok": True})


@admin_bp.route("/api/admin/heatmap")
@login_required
@role_required("admin")
def api_heatmap():
    """Where shortages cluster: every request filed in the last `days` days.

    Answers {points: [[lat, lng, weight], ...], localities: [{name, requests,
    litres}], days}. Weight grows with the litres asked for (1,000 L = 0.25,
    capped at 1), so one big shortage counts more than a small top-up.
    Withdrawn requests are left out.
    """
    try:
        days = int(request.args.get("days", 30))
    except ValueError:
        return _err("days must be a whole number", "days")
    if days not in (7, 30, 90, 365):
        return _err("days must be 7, 30, 90 or 365", "days")
    from datetime import timedelta
    from app.db import parse_ts, utc_now
    since = (parse_ts(utc_now()) - timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")
    db = get_db()
    rows = db.execute(
        _REQ_SQL + " WHERE r.created_at >= ? AND r.status != 'cancelled'", (since,)).fetchall()
    points, by_loc = [], {}
    for r in rows:
        lat, lng = _request_point(r)
        litres = int(r["required_volume_l"] or 0)
        points.append([round(lat, 5), round(lng, 5), round(min(1.0, litres / 4000.0), 3)])
        agg = by_loc.setdefault(r["locality"], {"name": r["locality"], "requests": 0, "litres": 0})
        agg["requests"] += 1
        agg["litres"] += litres
    top = sorted(by_loc.values(), key=lambda a: (-a["requests"], -a["litres"], a["name"]))
    return jsonify({"days": days, "points": points, "localities": top[:8], "count": len(points)})


@admin_bp.route("/api/admin/history")
@login_required
@role_required("admin")
def api_history():
    """Fulfilled deliveries between ?from=YYYY-MM-DD&to=YYYY-MM-DD (inclusive),
    answered by an in-order range scan of the AVL history BST."""
    from app.core.dsa import get_history_bst

    start = request.args.get("from") or "0000-01-01"
    end = request.args.get("to") or "9999-12-31"
    for field, value in (("from", start), ("to", end)):
        try:
            datetime.strptime(value, "%Y-%m-%d")
        except ValueError:
            return _err(f"{field} must be a date (YYYY-MM-DD)", field)
    rows = get_history_bst().search_range(start + " 00:00:00", end + " 23:59:59")
    keep = ("id", "request_id", "tanker_reg", "allocated_volume_l", "actual_volume_l",
            "route_distance_km", "assigned_at", "delivered_at", "confirmed_by")
    return jsonify({"deliveries": [{k: r.get(k) for k in keep} for r in rows],
                    "count": len(rows)})



@admin_bp.route("/api/admin/deliveries/<int:delivery_id>/cancel", methods=["POST"])
@login_required
@role_required("admin")
def api_delivery_cancel(delivery_id):
    """Cancel an unfinished delivery (breakdown, wrong tanker...).

    Frees the tanker and puts the request back on the board so it can be
    allocated again. Body: {reason}.
    """
    data = request.get_json(silent=True) or {}
    reason = str(data.get("reason") or "").strip()[:200]
    if len(reason) < 3:
        return _err("give a short reason (3+ characters)", "reason")
    db = get_db()
    row = db.execute("SELECT * FROM deliveries WHERE id = ?", (delivery_id,)).fetchone()
    if row is None:
        return _err("delivery not found", code=404)
    if row["status"] not in ("prioritized", "dispatched", "en_route"):
        return _err(f"only unfinished deliveries can be cancelled (status: {row['status']})",
                    "status", 409)
    try:
        db.execute("UPDATE deliveries SET status = 'cancelled', cancel_reason = ? WHERE id = ?",
                   (reason, delivery_id))
    except db.IntegrityError:
        db.rollback()
        return _err("this local database predates cancellations; delete aqua.db and "
                    "restart to recreate it", code=409)
    from app.routes_operator import release_tanker_if_idle
    release_tanker_if_idle(db, row["tanker_id"])
    other = db.execute(
        "SELECT COALESCE(SUM(allocated_volume_l), 0) FROM deliveries "
        "WHERE request_id = ? AND status != 'cancelled'", (row["request_id"],)).fetchone()[0]
    db.execute("UPDATE requests SET status = ?, updated_at = datetime('now') WHERE id = ?",
               ("partial" if other else "prioritized", row["request_id"]))
    db.execute("INSERT INTO audit_log (request_id, delivery_id, event, detail) "
               "VALUES (?, ?, 'cancelled', ?)",
               (row["request_id"], delivery_id, f"Delivery cancelled: {reason}"))
    db.commit()
    notify.notify_request_owner(
        db, row["request_id"],
        f"your tanker delivery was cancelled ({reason}). Your request is back in the "
        "queue and will be reassigned.")
    return jsonify({"ok": True})
