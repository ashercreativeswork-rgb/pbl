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
from datetime import datetime
from functools import wraps

from flask import Blueprint, Response, jsonify, render_template, request

from app import get_db
from app.core.dsa import (WAITING_STATUSES, get_delivery_log,
                          get_history_bst, get_request_store, log_event,
                          refresh_priorities, sync_request)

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
     "en_route", "fulfilled", "partial")
)
VALID_DELIVERY_STATUSES = frozenset(
    ("prioritized", "dispatched", "en_route", "fulfilled")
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
    }


def _tanker_dict(row):
    """sqlite3.Row -> API.md fleet object."""
    return {
        "id": row["id"],
        "reg_no": row["reg_no"],
        "capacity_l": row["capacity_l"],
        "status": row["status"],
        "driver_name": row["driver_name"],
    }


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
        sql += " WHERE r.status IN (%s)" % ",".join("?" * len(statuses))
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
    sql = ("SELECT d.*, t.reg_no AS tanker_reg, t.capacity_l "
           "FROM deliveries d JOIN tankers t ON t.id = d.tanker_id")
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
    log = get_delivery_log()
    events = log.to_list()[-limit:][::-1]
    return jsonify({"events": events, "total": log.size()})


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
        "SELECT * FROM tankers ORDER BY capacity_l DESC").fetchall()
    return jsonify({"tankers": [_tanker_dict(r) for r in rows]})


@admin_bp.route("/api/admin/fleet/<int:tanker_id>", methods=["PATCH"])
@login_required
@role_required("admin")
def api_fleet_update(tanker_id):
    """Set tanker status: available | assigned | maintenance."""
    data = request.get_json(silent=True) or {}
    status = data.get("status")
    if status not in ("available", "assigned", "maintenance"):
        return _err("status must be available, assigned or maintenance",
                    "status")
    db = get_db()
    row = db.execute("SELECT id FROM tankers WHERE id = ?",
                     (tanker_id,)).fetchone()
    if row is None:
        return _err("tanker not found", code=404)
    db.execute("UPDATE tankers SET status = ? WHERE id = ?",
               (status, tanker_id))
    db.commit()
    tanker = db.execute("SELECT * FROM tankers WHERE id = ?",
                        (tanker_id,)).fetchone()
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

    if not reg_no:
        return _err("reg_no is required", "reg_no")
    if not isinstance(capacity_l, int) or capacity_l <= 0:
        return _err("capacity_l must be a positive integer", "capacity_l")

    db = get_db()
    if db.execute("SELECT 1 FROM tankers WHERE reg_no = ?", (reg_no,)).fetchone():
        return _err("tanker with this reg_no already exists", "reg_no", 409)

    cur = db.execute(
        "INSERT INTO tankers (reg_no, capacity_l, driver_name, base_node) VALUES (?, ?, ?, ?)",
        (reg_no, capacity_l, driver_name, base_node)
    )
    db.commit()
    tanker = db.execute("SELECT * FROM tankers WHERE id = ?", (cur.lastrowid,)).fetchone()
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
        "WHERE request_id = ?", (request_id,)).fetchone()[0]
    return max(required_l - used, 0)


def _greedy_match(reqs, tankers):
    """Run W2's allocate() per SIGNATURES §4 (TEMPORARY fallback below)."""
    try:
        from algorithms.allocation import allocate
        return allocate(reqs, tankers)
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


def _road_graph():
    """Seeded 25-node / 40-edge graph (SIGNATURES §5).

    The provider is confirmed via HANDOFF.md (W4 -> W1/W2); this probes
    the two plausible homes of a builder. Returns None until one exists
    so pre-integration runs store NULL routes instead of crashing.
    """
    import importlib

    for module_name, attr in (("app.core.seed", "build_road_graph"),
                              ("app.core.seed", "road_graph"),
                              ("algorithms.road_graph", "seeded_graph")):
        try:
            builder = getattr(importlib.import_module(module_name), attr)
            return builder()
        except (ImportError, AttributeError):
            continue
    return None


def _route_for(tanker_row, locality_name):
    """Dijkstra route depot -> locality (SIGNATURES §5), simulated data.

    Returns (route_path, route_km) or (None, None) when W2's Dijkstra or
    the seeded graph is not available yet, or the node is unreachable.
    Never presented as live GPS.
    """
    try:
        from algorithms.road_graph import shortest_path

        graph = _road_graph()
        if graph is None:
            return None, None
        src = tanker_row["base_node"] or "depot"
        dst = locality_name.strip().lower()
        path, dist = shortest_path(graph, src, dst)
        if not path or dist == float("inf"):
            return None, None
        return ",".join(str(n) for n in path), round(float(dist), 2)
    except (ImportError, NotImplementedError):
        return None, None


def _persist_allocations(matches):
    """Write allocations to the DB — API.md §Admin auto-allocate step 3.

    Per match: insert a `deliveries` row (status `prioritized`), set the
    tanker `assigned`, set the request `allocated` (or `partial` when
    pending_l > 0) and append audit event `allocated`.
    Returns (allocations, partial) exactly as API.md documents.
    """
    db = get_db()
    results, partials = [], []
    for match in matches:
        request_id = match["request_id"]
        tanker_id = match["tanker_id"]
        planned = int(match["planned_l"])
        allocated = int(match["allocated_l"])
        pending = int(match.get("pending_l", planned - allocated))
        fulfilled = bool(match.get("fulfilled", allocated == planned))

        req = db.execute(
            "SELECT r.*, l.name AS locality FROM requests r "
            "JOIN localities l ON l.id = r.locality_id WHERE r.id = ?",
            (request_id,)).fetchone()
        tanker = db.execute("SELECT * FROM tankers WHERE id = ?",
                            (tanker_id,)).fetchone()
        if req is None or tanker is None or allocated <= 0:
            continue                        # nothing to record

        route_path, route_km = _route_for(tanker, req["locality"])
        cur = db.execute(
            "INSERT INTO deliveries (request_id, tanker_id, "
            "planned_volume_l, allocated_volume_l, status, route_path, "
            "route_distance_km) VALUES (?, ?, ?, ?, 'prioritized', ?, ?)",
            (request_id, tanker_id, planned, allocated,
             route_path, route_km))
        delivery_id = cur.lastrowid

        db.execute("UPDATE tankers SET status = 'assigned' WHERE id = ?",
                   (tanker_id,))
        db.execute(
            "UPDATE requests SET status = ?, updated_at = datetime('now') "
            "WHERE id = ?",
            ("partial" if pending > 0 else "allocated", request_id))

        detail = f"tanker {tanker['reg_no']}: {allocated}/{planned} L"
        if pending > 0:
            detail += f", {pending} L pending"
        if route_path:
            detail += f", route {route_path} ({route_km} km)"
        cur = db.execute(
            "INSERT INTO audit_log (request_id, delivery_id, event, detail)"
            " VALUES (?, ?, 'allocated', ?)",
            (request_id, delivery_id, detail))
        log_event(dict(db.execute("SELECT * FROM audit_log WHERE id = ?",
                                  (cur.lastrowid,)).fetchone()))

        results.append({
            "delivery_id": delivery_id,
            "request_id": request_id,
            "tanker_id": tanker_id,
            "tanker_reg": tanker["reg_no"],
            "planned_l": planned,
            "allocated_l": allocated,
            "fulfilled": fulfilled,
            "pending_l": pending,
            "route_path": route_path,
            "route_distance_km": route_km,
        })
        if pending > 0:
            partials.append({"request_id": request_id, "pending_l": pending})
    db.commit()
    for res in results:
        sync_request(db, res["request_id"])
    return results, partials


def _auto_allocate():
    """Greedy match over the ranked board (API.md §Admin steps 1-5)."""
    db = get_db()
    ranked = _ranked_requests(ALLOCATABLE_STATUSES)
    reqs = []
    for req in ranked:
        remaining = _remaining_demand(
            db, req["id"], req["required_volume_l"], req["status"])
        if remaining <= 0:      # already fully covered elsewhere
            continue
        reqs.append({**req, "required_volume_l": remaining})

    tankers = [_tanker_dict(r) for r in db.execute(
        "SELECT * FROM tankers WHERE status = 'available' "
        "ORDER BY capacity_l DESC").fetchall()]

    matches = _greedy_match(reqs, tankers) if reqs and tankers else []
    allocations, partials = _persist_allocations(matches)
    return jsonify({"allocations": allocations, "partial": partials})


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
    allocations, partials = _persist_allocations(matches)
    return jsonify({"allocations": allocations, "partial": partials})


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
    "request_id", "locality", "priority_score", "status", "tanker",
    "planned_l", "allocated_l", "actual_l", "route_km", "assigned_at",
    "delivered_at",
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
           "r.priority_score, r.status AS request_status, "
           "t.reg_no AS tanker, d.planned_volume_l, d.allocated_volume_l, "
           "d.actual_volume_l, d.route_distance_km, d.assigned_at, "
           "d.delivered_at "
           "FROM requests r "
           "JOIN localities l ON l.id = r.locality_id "
           "LEFT JOIN deliveries d ON d.request_id = r.id "
           "LEFT JOIN tankers t ON t.id = d.tanker_id")
    where, params = [], []
    if from_date:
        where.append("date(r.created_at) >= date(?)")
        params.append(from_date)
    if to_date:
        where.append("date(r.created_at) <= date(?)")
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
            "" if row["priority_score"] is None else row["priority_score"],
            row["request_status"],
            row["tanker"] or "",
            row["planned_volume_l"] or "",
            row["allocated_volume_l"] or "",
            row["actual_volume_l"] or "",
            row["route_distance_km"] or "",
            row["assigned_at"] or "",
            row["delivered_at"] or "",
        ])
    return Response(
        buf.getvalue(),
        mimetype="text/csv",
        headers={"Content-Disposition":
                 'attachment; filename="aquapriority-report.csv"'})
