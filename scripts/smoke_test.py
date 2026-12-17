"""Live check of every external service AquaPriority depends on.

Uses your real keys from the environment (or a .env file), makes one small
real request to each service, and prints PASS / FAIL / SKIP with the reason.

    python scripts/smoke_test.py                       # services only
    python scripts/smoke_test.py https://your-app.vercel.app   # + deployed site
    SMOKE_SMS_TO=+9198xxxxxxxx python scripts/smoke_test.py    # + send 1 real SMS

Nothing is written to your database except a throwaway table that is
created and dropped inside a rolled-back transaction.
"""
from __future__ import annotations

import os
import sys

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass

import requests

# Two real points in Mangaluru: Hampankatta -> Kadri.
A = (12.8697, 74.8429)
B = (12.8862, 74.8563)
TIMEOUT = 15
results: list[tuple[str, str, str]] = []


def report(name, status, detail=""):
    results.append((name, status, detail))
    print(f"[{status:4}] {name}: {detail}")


def check_ors():
    key = os.environ.get("ORS_API_KEY")
    if not key:
        return report("OpenRouteService routing", "SKIP", "ORS_API_KEY not set")
    profile = os.environ.get("ORS_PROFILE", "driving-hgv")
    base = os.environ.get("ORS_BASE_URL", "https://api.heigit.org").rstrip("/")
    r = requests.post(
        f"{base}/openrouteservice/v2/directions/{profile}/geojson",
        json={"coordinates": [[A[1], A[0]], [B[1], B[0]]], "units": "km"},
        headers={"Authorization": key}, timeout=TIMEOUT)
    if r.status_code != 200:
        return report("OpenRouteService routing", "FAIL", f"HTTP {r.status_code}: {r.text[:200]}")
    s = r.json()["features"][0]["properties"]["summary"]
    n = len(r.json()["features"][0]["geometry"]["coordinates"])
    report("OpenRouteService routing", "PASS",
           f"{profile}: {s['distance']:.2f} km, {s['duration']/60:.1f} min, {n} points")
    r = requests.get(f"{base}/pelias/v1/search",
                     params={"api_key": key, "text": "Kadri Park Mangaluru", "size": 1,
                             "boundary.country": "IN"}, timeout=TIMEOUT)
    if r.status_code == 200 and r.json().get("features"):
        report("OpenRouteService geocoding", "PASS", r.json()["features"][0]["properties"]["label"])
    else:
        report("OpenRouteService geocoding", "FAIL", f"HTTP {r.status_code}: {r.text[:200]}")


def check_osrm():
    if os.environ.get("USE_PUBLIC_OSRM", "true").lower() in ("0", "false", "no"):
        return report("OSRM fallback", "SKIP", "USE_PUBLIC_OSRM=false")
    base = os.environ.get("OSRM_URL", "https://router.project-osrm.org").rstrip("/")
    r = requests.get(f"{base}/route/v1/driving/{A[1]},{A[0]};{B[1]},{B[0]}"
                     "?overview=full&geometries=geojson",
                     headers={"User-Agent": "AquaPriority-smoke/1.0"}, timeout=TIMEOUT)
    if r.status_code == 200 and r.json().get("code") == "Ok":
        rt = r.json()["routes"][0]
        report("OSRM fallback", "PASS", f"{rt['distance']/1000:.2f} km, {rt['duration']/60:.1f} min")
    else:
        report("OSRM fallback", "FAIL", f"HTTP {r.status_code}: {r.text[:200]}")


def check_nominatim():
    email = os.environ.get("CONTACT_EMAIL")
    if not email:
        report("Nominatim", "WARN", "CONTACT_EMAIL not set (required by its usage policy)")
    base = os.environ.get("NOMINATIM_URL", "https://nominatim.openstreetmap.org").rstrip("/")
    r = requests.get(f"{base}/search", params={"q": "Kadri, Mangaluru", "format": "jsonv2",
                                               "limit": 1, "countrycodes": "in"},
                     headers={"User-Agent": f"AquaPriority/1.0 (smoke test; {email or 'unset'})"},
                     timeout=TIMEOUT)
    if r.status_code == 200 and r.json():
        report("Nominatim geocoding", "PASS", r.json()[0]["display_name"][:80])
    else:
        report("Nominatim geocoding", "FAIL", f"HTTP {r.status_code}: {r.text[:200]}")


def check_tiles():
    url = os.environ.get("MAP_TILE_URL", "https://tile.openstreetmap.org/{z}/{x}/{y}.png")
    url = url.replace("{s}", "a").replace("{z}", "13").replace("{x}", "5800").replace("{y}", "3786")
    r = requests.get(url, headers={"User-Agent": "AquaPriority-smoke/1.0"}, timeout=TIMEOUT)
    ok = r.status_code == 200 and r.headers.get("content-type", "").startswith("image")
    report("Map tiles", "PASS" if ok else "FAIL", f"HTTP {r.status_code} {r.headers.get('content-type')}")


def check_postgres():
    url = os.environ.get("DATABASE_URL", "")
    if not url.startswith(("postgres://", "postgresql://")):
        return report("Postgres", "SKIP", "DATABASE_URL is not a Postgres URL")
    try:
        sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
        from app.db import Database

        db = Database(url)
        version = db.execute("SELECT version()").fetchone()[0]
        db.execute("CREATE TEMP TABLE smoke (id SERIAL PRIMARY KEY, t TEXT DEFAULT "
                   "(to_char((now() at time zone 'utc'), 'YYYY-MM-DD HH24:MI:SS')))")
        new_id = db.insert("INSERT INTO smoke (t) VALUES (datetime('now'))")
        db.rollback()
        db.close()
        report("Postgres", "PASS", f"{version.split(',')[0]}; insert returned id {new_id}")
    except Exception as exc:  # noqa: BLE001 - report any failure
        report("Postgres", "FAIL", repr(exc)[:200])


def check_twilio():
    sid, token = os.environ.get("TWILIO_ACCOUNT_SID"), os.environ.get("TWILIO_AUTH_TOKEN")
    if not (sid and token):
        return report("Twilio", "SKIP", "TWILIO_ACCOUNT_SID / TWILIO_AUTH_TOKEN not set")
    r = requests.get(f"https://api.twilio.com/2010-04-01/Accounts/{sid}.json",
                     auth=(sid, token), timeout=TIMEOUT)
    if r.status_code != 200:
        return report("Twilio credentials", "FAIL", f"HTTP {r.status_code}")
    report("Twilio credentials", "PASS", f"account status: {r.json().get('status')}")
    to = os.environ.get("SMOKE_SMS_TO")
    if to:
        r = requests.post(f"https://api.twilio.com/2010-04-01/Accounts/{sid}/Messages.json",
                          data={"To": to, "From": os.environ.get("TWILIO_FROM_NUMBER", ""),
                                "Body": "AquaPriority test message: SMS alerts are working."},
                          auth=(sid, token), timeout=TIMEOUT)
        report("Twilio SMS send", "PASS" if r.status_code < 300 else "FAIL",
               f"HTTP {r.status_code}" + ("" if r.status_code < 300 else f": {r.text[:200]}"))


def check_site(base):
    base = base.rstrip("/")
    r = requests.get(f"{base}/healthz", timeout=TIMEOUT)
    report("Site /healthz", "PASS" if r.status_code == 200 else "FAIL", f"HTTP {r.status_code}")
    r = requests.get(f"{base}/readyz", timeout=TIMEOUT)
    report("Site /readyz (database)", "PASS" if r.status_code == 200 else "FAIL", r.text[:120])
    r = requests.get(f"{base}/", timeout=TIMEOUT)
    h = r.headers
    report("Site landing page", "PASS" if r.status_code == 200 else "FAIL", f"HTTP {r.status_code}")
    report("Site HTTPS headers", "PASS" if "Strict-Transport-Security" in h and
           "Content-Security-Policy" in h else "FAIL", "HSTS + CSP present" if
           "Strict-Transport-Security" in h else "missing HSTS (is APP_ENV production?)")
    r = requests.post(f"{base}/login", data={"username": "admin-demo", "password": "demo1234"},
                      allow_redirects=False, timeout=TIMEOUT)
    report("Site has no demo accounts", "PASS" if r.status_code == 401 else "FAIL",
           f"demo login answered HTTP {r.status_code}")


if __name__ == "__main__":
    for fn in (check_postgres, check_ors, check_osrm, check_nominatim, check_tiles, check_twilio):
        try:
            fn()
        except requests.RequestException as exc:
            report(fn.__name__.replace("check_", ""), "FAIL", f"network error: {exc}")
    if len(sys.argv) > 1:
        try:
            check_site(sys.argv[1])
        except requests.RequestException as exc:
            report("site", "FAIL", f"network error: {exc}")
    failed = [r for r in results if r[1] == "FAIL"]
    print(f"\n{len(results) - len(failed)} ok/skipped, {len(failed)} failed")
    sys.exit(1 if failed else 0)
