"""Address search and reverse geocoding, proxied through our server.

The browser never talks to geocoders directly, so API keys stay secret
and we can rate-limit per user.

  1. OpenRouteService geocoding (Pelias) when ORS_API_KEY is set.
  2. Nominatim (OpenStreetMap) otherwise. Its usage policy requires a
     real User-Agent with contact details (CONTACT_EMAIL) and at most
     ~1 request/second; we only call it on explicit search, never on
     each keystroke.

Results: [{"label": str, "lat": float, "lng": float}]
"""
from __future__ import annotations

import logging

import requests
from flask import current_app

log = logging.getLogger(__name__)


def _ua() -> str:
    contact = current_app.config.get("CONTACT_EMAIL") or "admin@example.com"
    return f"AquaPriority/1.0 (water tanker dispatch; {contact})"


def search(query: str, near: tuple[float, float] | None = None, limit: int = 5) -> list[dict]:
    query = (query or "").strip()
    if len(query) < 3:
        return []
    cfg = current_app.config
    timeout = cfg.get("HTTP_TIMEOUT", 6.0)
    near = near or (cfg["MAP_CENTER_LAT"], cfg["MAP_CENTER_LNG"])

    if cfg.get("TOMTOM_API_KEY"):
        try:
            resp = requests.get(
                f"https://api.tomtom.com/search/2/geocode/{requests.utils.quote(query)}.json",
                params={"key": cfg["TOMTOM_API_KEY"], "countrySet": "IN", "limit": limit,
                        "lat": near[0], "lon": near[1]}, timeout=timeout)
            if resp.status_code == 200:
                return [{"label": r["address"].get("freeformAddress", query),
                         "lat": r["position"]["lat"], "lng": r["position"]["lon"]}
                        for r in resp.json().get("results", [])]
            log.warning("TomTom geocode %s: %s", resp.status_code, resp.text[:200])
        except (requests.RequestException, KeyError, ValueError) as exc:
            log.warning("TomTom geocode failed: %s", exc)

    if cfg.get("ORS_API_KEY"):
        try:
            resp = requests.get(
                f"{cfg.get('ORS_BASE_URL', 'https://api.heigit.org').rstrip('/')}/pelias/v1/search",
                params={"api_key": cfg["ORS_API_KEY"], "text": query,
                        "size": limit, "boundary.country": "IN",
                        "focus.point.lat": near[0], "focus.point.lon": near[1]},
                timeout=timeout)
            if resp.status_code == 200:
                return [{"label": f["properties"].get("label", query),
                         "lat": f["geometry"]["coordinates"][1],
                         "lng": f["geometry"]["coordinates"][0]}
                        for f in resp.json().get("features", [])]
            log.warning("ORS geocode %s: %s", resp.status_code, resp.text[:200])
        except (requests.RequestException, KeyError, ValueError) as exc:
            log.warning("ORS geocode failed: %s", exc)

    try:
        d = 0.5  # ~50 km box around the city to prefer local matches
        resp = requests.get(
            f"{cfg['NOMINATIM_URL'].rstrip('/')}/search",
            params={"q": query, "format": "jsonv2", "limit": limit,
                    "countrycodes": "in",
                    "viewbox": f"{near[1]-d},{near[0]+d},{near[1]+d},{near[0]-d}"},
            headers={"User-Agent": _ua()}, timeout=timeout)
        if resp.status_code == 200:
            return [{"label": r.get("display_name", query),
                     "lat": float(r["lat"]), "lng": float(r["lon"])}
                    for r in resp.json()]
        log.warning("Nominatim search %s", resp.status_code)
    except (requests.RequestException, KeyError, ValueError) as exc:
        log.warning("Nominatim search failed: %s", exc)
    return []


def reverse(lat: float, lng: float) -> str | None:
    """Best-effort human-readable address for a point."""
    cfg = current_app.config
    timeout = cfg.get("HTTP_TIMEOUT", 6.0)
    if cfg.get("TOMTOM_API_KEY"):
        try:
            resp = requests.get(
                f"https://api.tomtom.com/search/2/reverseGeocode/{lat},{lng}.json",
                params={"key": cfg["TOMTOM_API_KEY"]}, timeout=timeout)
            if resp.status_code == 200:
                found = resp.json().get("addresses", [])
                if found:
                    return found[0]["address"].get("freeformAddress")
        except (requests.RequestException, KeyError, ValueError) as exc:
            log.warning("TomTom reverse failed: %s", exc)
    if cfg.get("ORS_API_KEY"):
        try:
            resp = requests.get(
                f"{cfg.get('ORS_BASE_URL', 'https://api.heigit.org').rstrip('/')}/pelias/v1/reverse",
                params={"api_key": cfg["ORS_API_KEY"], "point.lat": lat,
                        "point.lon": lng, "size": 1}, timeout=timeout)
            if resp.status_code == 200:
                feats = resp.json().get("features", [])
                if feats:
                    return feats[0]["properties"].get("label")
        except (requests.RequestException, KeyError, ValueError) as exc:
            log.warning("ORS reverse failed: %s", exc)
    try:
        resp = requests.get(
            f"{cfg['NOMINATIM_URL'].rstrip('/')}/reverse",
            params={"lat": lat, "lon": lng, "format": "jsonv2", "zoom": 18},
            headers={"User-Agent": _ua()}, timeout=timeout)
        if resp.status_code == 200:
            return resp.json().get("display_name")
    except (requests.RequestException, KeyError, ValueError) as exc:
        log.warning("Nominatim reverse failed: %s", exc)
    return None
