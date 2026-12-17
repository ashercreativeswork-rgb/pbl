"""Map, geocoding and live-tracking endpoints.

  GET  /api/geo/search?q=            address search (server-side proxy)
  GET  /api/geo/reverse?lat=&lng=    point -> address
  POST /api/deliveries/<id>/location operator phone shares GPS fix
  POST /api/deliveries/<id>/reroute  recompute route from current position
  GET  /api/requests/<id>/tracking   resident/admin: tanker position + route + ETA
"""
from __future__ import annotations

import json

from flask import Blueprint, current_app, g, jsonify, request

from app import get_db
from app.auth import login_required, role_required
from app.core.rate_limit import rate_limit
from app.db import parse_ts, utc_now
from app.services import geocoding
from app.routes_proof import proof_summary
from app.services.routing import haversine_km, route as road_route

maps_bp = Blueprint("maps", __name__)

ACTIVE = ("prioritized", "dispatched", "en_route")


def _err(msg, field=None, code=400):
    body = {"error": msg}
    if field:
        body["field"] = field
    return jsonify(body), code


def _latlng(data, lat_key="lat", lng_key="lng"):
    try:
        lat, lng = float(data.get(lat_key)), float(data.get(lng_key))
    except (TypeError, ValueError):
        return None
    if not (-90 <= lat <= 90 and -180 <= lng <= 180):
        return None
    return lat, lng


@maps_bp.route("/api/geo/search")
@login_required
@rate_limit(config_name="geocode", methods=("GET",))
def geo_search():
    q = (request.args.get("q") or "").strip()
    if len(q) < 3:
        return _err("type at least 3 characters", "q")
    return jsonify({"results": geocoding.search(q[:200])})


@maps_bp.route("/api/geo/reverse")
@login_required
@rate_limit(config_name="geocode", methods=("GET",))
def geo_reverse():
    pt = _latlng(request.args)
    if pt is None:
        return _err("lat and lng are required numbers", "lat")
    return jsonify({"address": geocoding.reverse(*pt)})


def _delivery_for_operator(delivery_id):
    """(delivery row, error response) — the caller must own the delivery."""
    row = get_db().execute(
        "SELECT d.*, t.operator_id AS tanker_operator_id, t.current_lat, t.current_lng, "
        "COALESCE(r.lat, l.lat) AS dest_lat, COALESCE(r.lng, l.lng) AS dest_lng "
        "FROM deliveries d JOIN tankers t ON t.id = d.tanker_id "
        "JOIN requests r ON r.id = d.request_id "
        "JOIN localities l ON l.id = r.locality_id WHERE d.id = ?",
        (delivery_id,)).fetchone()
    if row is None:
        return None, _err("Delivery not found.", code=404)
    owner = row["operator_id"] or row["tanker_operator_id"]
    if owner is not None and owner != g.user["id"]:
        return None, _err("Delivery is assigned to another operator.", code=403)
    return row, None


@maps_bp.route("/api/deliveries/<int:delivery_id>/location", methods=["POST"])
@login_required
@role_required("operator")
@rate_limit(config_name="location")
def share_location(delivery_id):
    """Store the tanker's live GPS fix; answers remaining km and ETA."""
    row, error = _delivery_for_operator(delivery_id)
    if error:
        return error
    if row["status"] not in ACTIVE:
        return _err("Delivery is not active.", "status", 409)
    pt = _latlng(request.get_json(silent=True) or {})
    if pt is None:
        return _err("lat and lng are required numbers", "lat")
    db = get_db()
    db.execute("UPDATE tankers SET current_lat = ?, current_lng = ?, "
               "location_updated_at = ? WHERE id = ?",
               (pt[0], pt[1], utc_now(), row["tanker_id"]))
    db.commit()
    return jsonify(_progress(row, pt))


def _progress(row, pos):
    """Remaining straight-line km and ETA scaled from the planned route."""
    if row["dest_lat"] is None or pos is None:
        return {"remaining_km": None, "eta_min": None}
    remaining = haversine_km(pos, (row["dest_lat"], row["dest_lng"]))
    eta = None
    if row["route_distance_km"] and row["route_duration_min"]:
        # Planned average speed, applied to the remaining distance x winding.
        speed = row["route_distance_km"] / max(row["route_duration_min"], 1.0)
        eta = round(remaining * 1.3 / max(speed, 0.05), 1)
    return {"remaining_km": round(remaining, 2), "eta_min": eta}


@maps_bp.route("/api/deliveries/<int:delivery_id>/reroute", methods=["POST"])
@login_required
@role_required("operator", "admin")
def reroute(delivery_id):
    """Recompute the optimal route from the tanker's current position."""
    db = get_db()
    if g.user["role"] == "operator":
        row, error = _delivery_for_operator(delivery_id)
        if error:
            return error
    else:
        row = db.execute(
            "SELECT d.*, t.current_lat, t.current_lng, t.base_lat, t.base_lng, "
            "COALESCE(r.lat, l.lat) AS dest_lat, COALESCE(r.lng, l.lng) AS dest_lng "
            "FROM deliveries d JOIN tankers t ON t.id = d.tanker_id "
            "JOIN requests r ON r.id = d.request_id "
            "JOIN localities l ON l.id = r.locality_id WHERE d.id = ?",
            (delivery_id,)).fetchone()
        if row is None:
            return _err("Delivery not found.", code=404)
    if row["status"] not in ACTIVE:
        return _err("Delivery is not active.", "status", 409)
    body = request.get_json(silent=True) or {}
    start = _latlng(body) or (
        (row["current_lat"], row["current_lng"]) if row["current_lat"] is not None else None)
    if start is None:
        return _err("No current position: share location first.", "lat", 409)
    rt = road_route(start, (row["dest_lat"], row["dest_lng"]))
    db.execute("UPDATE deliveries SET route_distance_km = ?, route_duration_min = ?, "
               "route_geometry = ?, route_provider = ? WHERE id = ?",
               (rt["distance_km"], rt["duration_min"], json.dumps(rt["coords"]),
                rt["provider"], delivery_id))
    db.execute("INSERT INTO audit_log (request_id, delivery_id, event, detail) "
               "VALUES (?, ?, 'rerouted', ?)",
               (row["request_id"], delivery_id,
                f"{rt['distance_km']} km / ~{rt['duration_min']:.0f} min via {rt['provider']}"))
    db.commit()
    return jsonify({"route": {"coords": rt["coords"], "distance_km": rt["distance_km"],
                              "duration_min": rt["duration_min"], "provider": rt["provider"]}})


@maps_bp.route("/api/requests/<int:req_id>/tracking")
@login_required
def tracking(req_id):
    """Where is my water? Owner or admin only."""
    db = get_db()
    req = db.execute(
        "SELECT r.*, l.name AS locality, l.lat AS loc_lat, l.lng AS loc_lng "
        "FROM requests r JOIN localities l ON l.id = r.locality_id WHERE r.id = ?",
        (req_id,)).fetchone()
    if req is None:
        return _err("Request not found.", code=404)
    if req["user_id"] != g.user["id"] and g.user["role"] != "admin":
        return _err("You do not have permission to view this request.", code=403)
    dest = ((req["lat"], req["lng"]) if req["lat"] is not None
            else (req["loc_lat"], req["loc_lng"]))
    rows = db.execute(
        "SELECT d.*, t.reg_no AS tanker_reg, t.driver_name, t.current_lat, t.current_lng, "
        "t.location_updated_at FROM deliveries d JOIN tankers t ON t.id = d.tanker_id "
        "WHERE d.request_id = ? AND d.status != 'cancelled' ORDER BY d.id",
        (req_id,)).fetchall()
    out = []
    for d in rows:
        live = None
        fresh = False
        if d["status"] in ("dispatched", "en_route") and d["current_lat"] is not None:
            ts = parse_ts(d["location_updated_at"])
            fresh = ts is not None and (parse_ts(utc_now()) - ts).total_seconds() < 900
            if fresh:
                live = {"lat": d["current_lat"], "lng": d["current_lng"],
                        "updated_at": d["location_updated_at"]}
        progress = _progress({**dict(d), "dest_lat": dest[0], "dest_lng": dest[1]},
                             (live["lat"], live["lng"]) if live else None)
        stops_before = 0
        if d["trip_id"] is not None and d["stop_seq"]:
            stops_before = db.execute(
                "SELECT COUNT(*) FROM deliveries WHERE trip_id = ? AND stop_seq < ? "
                "AND status IN ('prioritized', 'dispatched', 'en_route')",
                (d["trip_id"], d["stop_seq"])).fetchone()[0]
        out.append({
            "id": d["id"], "status": d["status"], "tanker_reg": d["tanker_reg"],
            "stops_before": stops_before,
            "driver_name": d["driver_name"], "allocated_volume_l": d["allocated_volume_l"],
            "route_geometry": json.loads(d["route_geometry"]) if d["route_geometry"] else None,
            "route_distance_km": d["route_distance_km"],
            "route_duration_min": d["route_duration_min"],
            "route_provider": d["route_provider"],
            "tanker_position": live, **progress,
            "dispatched_at": d["dispatched_at"], "delivered_at": d["delivered_at"],
            "actual_volume_l": d["actual_volume_l"], "confirmed_by": d["confirmed_by"],
            "proof": proof_summary(db, d["id"]) if d["status"] == "fulfilled" else None})
    return jsonify({"request_id": req_id, "status": req["status"],
                    "destination": {"lat": dest[0], "lng": dest[1],
                                    "address": req["address"], "locality": req["locality"]},
                    "deliveries": out})
