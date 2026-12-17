"""Production features: routing providers, tracking, accounts, config, DB layer."""
import json

import pytest

from app import create_app
from app.db import _schema_for_pg, _translate_pg


class FakeResp:
    def __init__(self, status, payload):
        self.status_code = status
        self._payload = payload
        self.text = json.dumps(payload)

    def json(self):
        return self._payload


def _client(**cfg):
    app = create_app(cfg or None)
    app.config["TESTING"] = True
    return app, app.test_client()


def _login(c, user, pw="demo1234"):
    r = c.post("/login", data={"username": user, "password": pw})
    assert r.status_code in (302, 200), r.data


def _submit(c, **extra):
    body = {"household_size": 4, "required_volume_l": 3000, "days_without_supply": 2,
            "storage_remaining_l": 100, "vulnerability": "elderly"}
    body.update(extra)
    r = c.post("/api/requests", json=body)
    assert r.status_code == 201, r.get_json()
    return r.get_json()["request"]


# ---------------------------------------------------------------- routing
def test_ors_route_used_when_key_set(monkeypatch):
    app, c = _client(ORS_API_KEY="test-key")
    calls = {}

    def fake_post(url, json=None, headers=None, timeout=None):
        calls["url"], calls["body"], calls["auth"] = url, json, headers["Authorization"]
        return FakeResp(200, {"features": [{
            "geometry": {"coordinates": [[74.8418, 12.8869], [74.835, 12.885], [74.83, 12.883]]},
            "properties": {"summary": {"distance": 2.9, "duration": 540}}}]})

    monkeypatch.setattr("app.services.routing.requests.post", fake_post)
    _login(c, "resident-demo")
    req = _submit(c, lat=12.883, lng=74.830)
    _login(c, "admin-demo")
    alloc = c.post("/api/admin/allocate", json={"mode": "auto"}).get_json()["allocations"]
    ours = next(a for a in alloc if a["request_id"] == req["id"])
    assert calls["url"] == "https://api.heigit.org/openrouteservice/v2/directions/driving-hgv/geojson"
    assert calls["auth"] == "test-key"
    # ORS expects [lng, lat]; we convert back to [lat, lng] for Leaflet
    assert calls["body"]["coordinates"][1] == [74.830, 12.883]
    assert ours["route_distance_km"] == 2.9 and ours["route_duration_min"] == 9.0
    d = c.get("/api/admin/deliveries").get_json()["deliveries"][0]
    assert d["route_geometry"][0] == [12.8869, 74.8418]


def test_osrm_fallback_when_no_key(monkeypatch):
    app, c = _client(USE_PUBLIC_OSRM=True)

    def fake_get(url, timeout=None, headers=None):
        assert "/route/v1/driving/" in url and "geometries=geojson" in url
        return FakeResp(200, {"code": "Ok", "routes": [{
            "geometry": {"coordinates": [[74.84, 12.88], [74.83, 12.88]]},
            "distance": 4100.0, "duration": 600.0}]})

    monkeypatch.setattr("app.services.routing.requests.get", fake_get)
    _login(c, "resident-demo")
    _submit(c, locality="Urwa")
    _login(c, "admin-demo")
    a = c.post("/api/admin/allocate", json={"mode": "auto"}).get_json()["allocations"][0]
    assert a["route_provider"].startswith("osrm") and a["route_distance_km"] == 4.1


def test_routing_service_down_falls_back_to_estimate(monkeypatch):
    import requests as rq
    app, c = _client(ORS_API_KEY="k", USE_PUBLIC_OSRM=True)

    def boom(*a, **k):
        raise rq.ConnectionError("down")

    monkeypatch.setattr("app.services.routing.requests.post", boom)
    monkeypatch.setattr("app.services.routing.requests.get", boom)
    _login(c, "resident-demo")
    _submit(c, locality="Kadri")
    _login(c, "admin-demo")
    a = c.post("/api/admin/allocate", json={"mode": "auto"}).get_json()["allocations"][0]
    assert a["route_provider"].startswith("estimate")


# ---------------------------------------------------------------- requests on the map
def test_pin_picks_nearest_locality_and_rejects_far_away():
    _, c = _client()
    _login(c, "resident-demo")
    req = _submit(c, lat=12.8925, lng=74.8316, address="Near Urwa market")
    assert req["locality"] == "Urwa" and req["address"] == "Near Urwa market"
    r = c.post("/api/requests", json={"household_size": 2, "required_volume_l": 500,
                                      "days_without_supply": 1, "storage_remaining_l": 0,
                                      "vulnerability": "none", "lat": 19.07, "lng": 72.87})
    assert r.status_code == 400 and r.get_json()["field"] == "lat"


def test_geocode_proxy_uses_nominatim_without_key(monkeypatch):
    _, c = _client()
    seen = {}

    def fake_get(url, params=None, headers=None, timeout=None):
        seen["url"], seen["ua"] = url, headers["User-Agent"]
        return FakeResp(200, [{"display_name": "Kadri, Mangaluru", "lat": "12.88", "lon": "74.85"}])

    monkeypatch.setattr("app.services.geocoding.requests.get", fake_get)
    _login(c, "resident-demo")
    res = c.get("/api/geo/search?q=Kadri temple").get_json()["results"]
    assert res == [{"label": "Kadri, Mangaluru", "lat": 12.88, "lng": 74.85}]
    assert seen["url"].endswith("/search") and "AquaPriority" in seen["ua"]
    assert c.get("/api/geo/search?q=ab").status_code == 400


# ---------------------------------------------------------------- live tracking
def test_live_tracking_flow():
    _, c = _client()
    _login(c, "resident-demo")
    req = _submit(c, lat=12.8830, lng=74.8300)
    _login(c, "admin-demo")
    a = c.post("/api/admin/allocate", json={"mode": "auto"}).get_json()["allocations"][0]
    did = a["delivery_id"]

    _login(c, "operator-demo")
    mine = c.get("/api/deliveries/assigned").get_json()["deliveries"]
    assert [d["id"] for d in mine] == [did] and mine[0]["dest_lat"] == 12.8830
    assert c.post(f"/api/deliveries/{did}/status", json={"status": "dispatched"}).status_code == 200
    r = c.post(f"/api/deliveries/{did}/location", json={"lat": 12.8850, "lng": 74.8350})
    assert r.status_code == 200 and r.get_json()["remaining_km"] < 1
    assert c.post(f"/api/deliveries/{did}/location", json={"lat": "x"}).status_code == 400
    rr = c.post(f"/api/deliveries/{did}/reroute").get_json()["route"]
    assert rr["coords"][0] == [12.8850, 74.8350]

    _login(c, "resident-demo")
    t = c.get(f"/api/requests/{req['id']}/tracking").get_json()
    d = t["deliveries"][0]
    assert d["tanker_position"]["lat"] == 12.8850 and d["eta_min"] is not None
    assert t["destination"]["lat"] == 12.8830


def test_operator_cannot_touch_other_operators_tanker():
    _, c = _client()
    _login(c, "admin-demo")
    r = c.post("/api/admin/operators", json={"username": "driver2", "password": "longpass1",
                                              "full_name": "Driver Two", "phone": "9845012345"})
    assert r.status_code == 201 and r.get_json()["operator"]["phone"] == "+919845012345"
    _login(c, "resident-demo")
    _submit(c, locality="Kadri")
    _login(c, "admin-demo")
    did = c.post("/api/admin/allocate", json={"mode": "auto"}).get_json()["allocations"][0]["delivery_id"]
    _login(c, "driver2", "longpass1")
    assert c.get("/api/deliveries/assigned").get_json()["deliveries"] == []
    assert c.post(f"/api/deliveries/{did}/status", json={"status": "dispatched"}).status_code == 403
    assert c.post(f"/api/deliveries/{did}/location", json={"lat": 12.88, "lng": 74.84}).status_code == 403


def test_deactivated_operator_is_logged_out():
    _, c = _client()
    _login(c, "admin-demo")
    op = c.post("/api/admin/operators", json={"username": "temp-op", "password": "longpass1",
                                               "full_name": "Temp"}).get_json()["operator"]
    c.patch(f"/api/admin/operators/{op['id']}", json={"active": False})
    r = c.post("/login", json={"username": "temp-op", "password": "longpass1"})
    assert r.status_code == 401


def test_admin_locality_and_tanker_location_edit():
    _, c = _client()
    _login(c, "admin-demo")
    loc = c.post("/api/admin/localities", json={"name": "Surathkal", "ward": "Ward 11",
                                                 "population": 15000, "lat": 13.0108, "lng": 74.7943})
    assert loc.status_code == 201
    t = c.get("/api/admin/fleet").get_json()["tankers"][0]
    r = c.patch(f"/api/admin/fleet/{t['id']}", json={"base_lat": 12.90, "base_lng": 74.85})
    assert r.get_json()["tanker"]["base_lat"] == 12.90
    m = c.get("/api/admin/map").get_json()
    assert m["depot"]["lat"] and any(l["name"] == "Surathkal" for l in m["localities"])


def test_history_bst_endpoint():
    _, c = _client()
    _login(c, "resident-demo")
    _submit(c, locality="Kadri")
    _login(c, "admin-demo")
    did = c.post("/api/admin/allocate", json={"mode": "auto"}).get_json()["allocations"][0]["delivery_id"]
    _login(c, "operator-demo")
    for s in ("dispatched", "en_route"):
        c.post(f"/api/deliveries/{did}/status", json={"status": s})
    assert c.post(f"/api/deliveries/{did}/confirm", json={
        "actual_volume_l": 3000, "confirmed_by": "Resident",
        "override_reason": "GPS off in test"}).status_code == 200
    _login(c, "admin-demo")
    h = c.get("/api/admin/history?from=2000-01-01&to=2999-12-31").get_json()
    assert h["count"] == 1 and h["deliveries"][0]["id"] == did


# ---------------------------------------------------------------- auth / config
def test_jwt_bearer_user_can_use_resident_api():
    _, c = _client()
    tok = c.post("/api/auth/token", json={"username": "resident-demo",
                                          "password": "demo1234"}).get_json()["access_token"]
    c2 = c.application.test_client()
    r = c2.get("/api/requests/mine", headers={"Authorization": f"Bearer {tok}"})
    assert r.status_code == 200


def test_rate_limit_shared_in_db():
    app, c = _client()
    app.config["TESTING"] = False
    for _ in range(10):
        c.post("/login", data={"username": "x", "password": "y"})
    r = c.post("/login", data={"username": "x", "password": "y"})
    assert r.status_code == 429 and r.headers["Retry-After"]


def test_production_requires_secrets(monkeypatch):
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.delenv("SECRET_KEY", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    with pytest.raises(RuntimeError, match="SECRET_KEY"):
        create_app()
    monkeypatch.setenv("SECRET_KEY", "x" * 40)
    with pytest.raises(RuntimeError, match="DATABASE_URL"):
        create_app()


def test_production_seed_has_no_demo_accounts(monkeypatch, tmp_path):
    from app.core.seed import seed_db
    from app.db import Database
    from app import init_db

    db = Database("", sqlite_path=str(tmp_path / "p.db"))
    init_db(db)
    seed_db(db, {"SEED_DEMO_DATA": False, "ADMIN_USERNAME": "boss",
                 "ADMIN_PASSWORD": "a-strong-password"})
    users = [r["username"] for r in db.execute("SELECT username FROM users").fetchall()]
    assert users == ["boss"]
    assert db.execute("SELECT COUNT(*) FROM tankers").fetchone()[0] == 0
    assert db.execute("SELECT COUNT(*) FROM localities WHERE lat IS NOT NULL").fetchone()[0] == 10


def test_security_headers_allow_map_assets():
    _, c = _client()
    csp = c.get("/login").headers["Content-Security-Policy"]
    assert "https://cdn.jsdelivr.net" in csp and "tile.openstreetmap.org" in csp


# ---------------------------------------------------------------- Postgres translation
def test_postgres_translation():
    sql = _translate_pg("UPDATE t SET a = ?, b = datetime('now') WHERE c LIKE 'x?' AND d = ?")
    assert sql.count("%s") == 2 and "'x?'" in sql and "to_char(" in sql
    assert _translate_pg("SELECT 1 WHERE a LIKE 'K%' AND b = ?") == \
        "SELECT 1 WHERE a LIKE 'K%%' AND b = %s"
    schema = _schema_for_pg("PRAGMA foreign_keys = ON;\nCREATE TABLE x (id INTEGER PRIMARY KEY "
                            "AUTOINCREMENT, v REAL, t TEXT DEFAULT (datetime('now')));")
    assert "SERIAL PRIMARY KEY" in schema and "DOUBLE PRECISION" in schema
    assert "PRAGMA" not in schema and "datetime(" not in schema


# ---------------------------------------------------------------- cancellations & races
def test_admin_cancel_delivery_requeues_request():
    _, c = _client()
    _login(c, "resident-demo")
    req = _submit(c, locality="Kadri")
    _login(c, "admin-demo")
    a = c.post("/api/admin/allocate", json={"mode": "auto"}).get_json()["allocations"][0]
    assert c.post(f"/api/admin/deliveries/{a['delivery_id']}/cancel", json={"reason": "x"}).status_code == 400
    r = c.post(f"/api/admin/deliveries/{a['delivery_id']}/cancel", json={"reason": "Tanker breakdown"})
    assert r.status_code == 200
    board = {x["id"]: x for x in c.get("/api/admin/requests").get_json()["requests"]}
    assert board[req["id"]]["status"] == "prioritized"
    fleet = {t["id"]: t for t in c.get("/api/admin/fleet").get_json()["tankers"]}
    assert fleet[a["tanker_id"]]["status"] == "available"
    # can be allocated again, and the cancelled litres don't count as covered
    again = c.post("/api/admin/allocate", json={"mode": "auto"}).get_json()["allocations"]
    assert again and again[0]["request_id"] == req["id"] and again[0]["allocated_l"] == 3000


def test_resident_can_withdraw_waiting_request_only():
    _, c = _client()
    _login(c, "resident-demo")
    r1 = _submit(c, locality="Kadri")
    r2 = _submit(c, locality="Urwa")
    assert c.post(f"/api/requests/{r1['id']}/cancel").status_code == 200
    _login(c, "admin-demo")
    c.post("/api/admin/allocate", json={"mode": "auto"})
    _login(c, "resident-demo")
    assert c.post(f"/api/requests/{r2['id']}/cancel").status_code == 409
    mine = {x["id"]: x for x in c.get("/api/requests/mine").get_json()["requests"]}
    assert mine[r1["id"]]["status"] == "cancelled"


def test_tanker_claimed_twice_is_skipped():
    from app.routes_admin import _matches_to_trips, _persist_trips
    app, c = _client()
    _login(c, "resident-demo")
    a, b = _submit(c, locality="Kadri"), _submit(c, locality="Urwa")
    with app.test_request_context():
        from app import get_db
        t = get_db().execute("SELECT id FROM tankers ORDER BY id LIMIT 1").fetchone()["id"]
        res, _, _ = _persist_trips(_matches_to_trips([
            {"request_id": a["id"], "tanker_id": t, "planned_l": 3000, "allocated_l": 3000, "pending_l": 0},
            {"request_id": b["id"], "tanker_id": t, "planned_l": 3000, "allocated_l": 3000, "pending_l": 0}]))
    assert [r["request_id"] for r in res] == [a["id"]]
