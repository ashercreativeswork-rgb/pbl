"""Road routing for tankers: optimal route, distance and ETA.

Provider chain (first one that answers wins):
  1. OpenRouteService, truck profile `driving-hgv` (needs ORS_API_KEY).
     Respects weight / height / large-vehicle restrictions.
  2. OSRM public server (no key; car profile; fair-use demo server —
     disable with USE_PUBLIC_OSRM=false or point OSRM_URL at your own).
  3. Offline estimate: straight line x a road-winding factor, at an
     average city tanker speed. Always works; labelled as an estimate
     so nobody mistakes it for a road route.

Both online engines compute shortest paths over the real OpenStreetMap
road graph with sped-up variants of Dijkstra's algorithm (ORS: A* /
contraction hierarchies, OSRM: contraction hierarchies / MLD) — the
classroom Dijkstra in algorithms/road_graph.py is the same idea.

Every result: {"coords": [[lat, lng], ...], "distance_km", "duration_min",
"provider"}.
"""
from __future__ import annotations

import logging
import math

import requests
from flask import current_app

log = logging.getLogger(__name__)

ROAD_FACTOR = 1.35          # straight line -> typical city road distance
FALLBACK_SPEED_KMH = 22.0   # loaded tanker in Mangaluru city traffic


def haversine_km(a: tuple[float, float], b: tuple[float, float]) -> float:
    """Great-circle distance in km between (lat, lng) points."""
    lat1, lng1, lat2, lng2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    h = (math.sin((lat2 - lat1) / 2) ** 2
         + math.cos(lat1) * math.cos(lat2) * math.sin((lng2 - lng1) / 2) ** 2)
    return 6371.0088 * 2 * math.asin(math.sqrt(min(1.0, h)))


def _cfg(key, default=None):
    try:
        return current_app.config.get(key, default)
    except RuntimeError:  # outside app context (unit tests)
        return default


def _ors(start, end) -> dict | None:
    key = _cfg("ORS_API_KEY")
    if not key:
        return None
    profile = _cfg("ORS_PROFILE", "driving-hgv")
    base = (_cfg("ORS_BASE_URL") or "https://api.heigit.org").rstrip("/")
    resp = requests.post(
        f"{base}/openrouteservice/v2/directions/{profile}/geojson",
        json={"coordinates": [[start[1], start[0]], [end[1], end[0]]],
              "units": "km"},
        headers={"Authorization": key,
                 "Accept": "application/geo+json, application/json"},
        timeout=_cfg("HTTP_TIMEOUT", 6.0),
    )
    if resp.status_code != 200:
        log.warning("ORS routing failed: %s %s", resp.status_code, resp.text[:200])
        return None
    feat = resp.json()["features"][0]
    summary = feat["properties"].get("summary", {})
    coords = [[lat, lng] for lng, lat in feat["geometry"]["coordinates"]]
    return {
        "coords": coords,
        "distance_km": round(float(summary.get("distance", 0.0)), 2),
        "duration_min": round(float(summary.get("duration", 0.0)) / 60.0, 1),
        "provider": f"openrouteservice ({profile})",
    }


def _tomtom(start, end) -> dict | None:
    key = _cfg("TOMTOM_API_KEY")
    if not key:
        return None
    url = (f"https://api.tomtom.com/routing/1/calculateRoute/"
           f"{start[0]},{start[1]}:{end[0]},{end[1]}/json")
    resp = requests.get(url, params={
        "key": key, "travelMode": "truck", "vehicleCommercial": "true",
        "vehicleWeight": int(_cfg("TOMTOM_VEHICLE_WEIGHT", 16000)),
        "routeType": "fastest", "traffic": "true",
    }, timeout=_cfg("HTTP_TIMEOUT", 6.0))
    if resp.status_code != 200:
        log.warning("TomTom routing failed: %s %s", resp.status_code, resp.text[:200])
        return None
    r = resp.json()["routes"][0]
    coords = [[p["latitude"], p["longitude"]] for leg in r["legs"] for p in leg["points"]]
    return {
        "coords": coords,
        "distance_km": round(r["summary"]["lengthInMeters"] / 1000.0, 2),
        "duration_min": round(r["summary"]["travelTimeInSeconds"] / 60.0, 1),
        "provider": "tomtom (truck)",
    }


def _osrm(start, end) -> dict | None:
    if not _cfg("USE_PUBLIC_OSRM", True):
        return None
    base = (_cfg("OSRM_URL") or "https://router.project-osrm.org").rstrip("/")
    url = (f"{base}/route/v1/driving/{start[1]},{start[0]};{end[1]},{end[0]}"
           "?overview=full&geometries=geojson")
    resp = requests.get(url, timeout=_cfg("HTTP_TIMEOUT", 6.0),
                        headers={"User-Agent": "AquaPriority/1.0"})
    if resp.status_code != 200:
        log.warning("OSRM routing failed: %s", resp.status_code)
        return None
    data = resp.json()
    if data.get("code") != "Ok" or not data.get("routes"):
        return None
    r = data["routes"][0]
    return {
        "coords": [[lat, lng] for lng, lat in r["geometry"]["coordinates"]],
        "distance_km": round(r["distance"] / 1000.0, 2),
        "duration_min": round(r["duration"] / 60.0, 1),
        "provider": "osrm (car profile)",
    }


def offline_route(start, end) -> dict:
    """Straight-line estimate used only when no routing service answers."""
    km = haversine_km(start, end) * ROAD_FACTOR
    return {
        "coords": [list(start), list(end)],
        "distance_km": round(km, 2),
        "duration_min": round(km / FALLBACK_SPEED_KMH * 60.0, 1),
        "provider": "estimate (no routing service reachable)",
    }


def route(start, end) -> dict:
    """Best available road route from start to end ((lat, lng) tuples)."""
    for provider in (_tomtom, _ors, _osrm):
        try:
            result = provider(start, end)
            if result and result["coords"]:
                return result
        except (requests.RequestException, KeyError, ValueError, IndexError) as exc:
            log.warning("%s failed: %s", provider.__name__, exc)
    return offline_route(start, end)
