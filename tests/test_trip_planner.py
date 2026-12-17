"""Multi-stop trips: the pure planner and its wiring into allocation."""
import itertools

from algorithms.trip_planner import haversine_km, order_stops, path_length, plan_trips
from app import create_app

DEPOT = (12.8700, 74.8430)


def _req(i, litres, point):
    return {"id": i, "required_volume_l": litres, "point": point}


def _tanker(i, cap, origin=DEPOT):
    return {"id": i, "capacity_l": cap, "origin": origin, "status": "available"}


# ---------------------------------------------------------------- ordering
def test_order_stops_matches_brute_force():
    start = (0.0, 0.0)
    pts = [(0.0, 0.05), (0.03, 0.01), (0.01, 0.04), (0.04, 0.03), (0.02, 0.0), (0.05, 0.05)]
    order = order_stops(start, pts)
    assert sorted(order) == list(range(len(pts)))
    best = min(path_length(start, [pts[i] for i in p])
               for p in itertools.permutations(range(len(pts))))
    got = path_length(start, [pts[i] for i in order])
    assert got <= best * 1.05  # 2-opt is within 5% of optimal on small sets


def test_two_opt_untangles_a_crossing():
    start = (0.0, 0.0)
    pts = [(0.0, 0.01), (0.0, 0.03), (0.0, 0.02), (0.0, 0.04)]  # along a line
    order = order_stops(start, pts)
    assert order == [0, 2, 1, 3]


def test_trivial_orders():
    assert order_stops(DEPOT, []) == []
    assert order_stops(DEPOT, [(1, 1)]) == [0]


# ---------------------------------------------------------------- batching
def test_nearby_small_requests_share_one_tanker():
    near = [(12.880, 74.840), (12.882, 74.842), (12.881, 74.838)]
    reqs = [_req(1, 4000, near[0]), _req(2, 3000, near[1]), _req(3, 2500, near[2])]
    trips = plan_trips(reqs, [_tanker(10, 10000), _tanker(11, 6000), _tanker(12, 3000)])
    assert len(trips) == 1
    trip = trips[0]
    assert trip["tanker_id"] == 10
    assert trip["load_l"] == 9500
    assert sorted(s["request_id"] for s in trip["stops"]) == [1, 2, 3]
    assert all(s["fulfilled"] for s in trip["stops"])
    assert trip["km"] <= trip["km_unordered"] + 1e-9


def test_far_requests_get_their_own_tankers():
    reqs = [_req(1, 2000, (12.88, 74.84)), _req(2, 2000, (12.95, 74.84))]  # ~8 km apart
    trips = plan_trips(reqs, [_tanker(10, 10000), _tanker(12, 3000), _tanker(13, 3000)])
    assert len(trips) == 2
    assert all(len(t["stops"]) == 1 for t in trips)
    assert {t["tanker_id"] for t in trips} == {12, 13}  # best fit, big one kept free


def test_anchor_is_most_urgent_and_never_displaced():
    # The urgent request needs the only tanker; a nearby small one rides along only if it fits.
    reqs = [_req(1, 5500, (12.88, 74.84)), _req(2, 1000, (12.881, 74.84))]
    trips = plan_trips(reqs, [_tanker(11, 6000)])
    assert len(trips) == 1
    ids = [s["request_id"] for s in trips[0]["stops"]]
    assert ids.count(1) == 1 and 2 not in ids  # 5,500 + 1,000 > 6,000


def test_oversized_anchor_is_partial_and_alone():
    reqs = [_req(1, 15000, (12.88, 74.84)), _req(2, 500, (12.881, 74.84))]
    trips = plan_trips(reqs, [_tanker(10, 10000), _tanker(12, 3000)])
    first = trips[0]
    assert first["tanker_id"] == 10
    assert first["stops"] == [{"request_id": 1, "planned_l": 15000, "allocated_l": 10000,
                               "pending_l": 5000, "fulfilled": False}]
    assert trips[1]["stops"][0]["request_id"] == 2


def test_max_stops_respected():
    reqs = [_req(i, 100, (12.88 + i * 1e-4, 74.84)) for i in range(1, 9)]
    trips = plan_trips(reqs, [_tanker(10, 10000), _tanker(11, 6000)], max_stops=3)
    assert [len(t["stops"]) for t in trips] == [3, 3]


def test_each_tanker_used_once_and_each_request_once():
    reqs = [_req(i, 1500 + 100 * i, (12.87 + 0.004 * i, 74.84)) for i in range(1, 12)]
    tankers = [_tanker(10, 10000), _tanker(11, 6000), _tanker(12, 3000)]
    trips = plan_trips(reqs, tankers)
    assert len({t["tanker_id"] for t in trips}) == len(trips)
    served = [s["request_id"] for t in trips for s in t["stops"]]
    assert len(served) == len(set(served))
    cap = {t["id"]: t["capacity_l"] for t in tankers}
    for t in trips:
        assert sum(s["allocated_l"] for s in t["stops"]) <= cap[t["tanker_id"]]


def test_haversine_sanity():
    assert abs(haversine_km((0, 0), (0, 1)) - 111.19) < 0.1


# ---------------------------------------------------------------- wiring
def _client():
    app = create_app({"USE_PUBLIC_OSRM": False})
    app.config["TESTING"] = True
    return app, app.test_client()


def _login(c, user):
    assert c.post("/login", data={"username": user, "password": "demo1234"}).status_code == 302


def _submit(c, litres, lat, lng, days):
    r = c.post("/api/requests", json={
        "household_size": 4, "required_volume_l": litres, "days_without_supply": days,
        "storage_remaining_l": 0, "vulnerability": "elderly", "lat": lat, "lng": lng})
    assert r.status_code == 201, r.get_json()
    return r.get_json()["request"]["id"]


def test_auto_allocate_builds_a_trip_end_to_end():
    app, c = _client()
    _login(c, "resident-demo")
    a = _submit(c, 7000, 12.8800, 74.8420, 5)
    b = _submit(c, 2000, 12.8812, 74.8433, 2)
    d = _submit(c, 500, 12.8795, 74.8410, 1)
    _login(c, "admin-demo")
    res = c.post("/api/admin/allocate", json={"mode": "auto"}).get_json()
    allocs = {x["request_id"]: x for x in res["allocations"]}
    assert set(allocs) == {a, b, d}
    trip_ids = {x["trip_id"] for x in allocs.values()}
    assert len(trip_ids) == 1
    assert sorted(x["stop_seq"] for x in allocs.values()) == [1, 2, 3]
    assert res["trips"][0]["stops"] == 3 and res["trips"][0]["load_l"] == 9500

    fleet = {t["capacity_l"]: t["status"] for t in c.get("/api/admin/fleet").get_json()["tankers"]}
    assert fleet == {10000: "assigned", 6000: "available", 3000: "available"}
    dels = {x["request_id"]: x for x in c.get("/api/admin/deliveries").get_json()["deliveries"]}
    assert dels[a]["trip_size"] == 3

    # The operator leaves the depot once: every stop is dispatched.
    _login(c, "operator-demo")
    first = min(allocs.values(), key=lambda x: x["stop_seq"])["delivery_id"]
    assert c.post(f"/api/deliveries/{first}/status", json={"status": "dispatched"}).status_code == 200
    mine = {x["id"]: x for x in c.get("/api/deliveries/assigned").get_json()["deliveries"]}
    assert {mine[x["delivery_id"]]["status"] for x in allocs.values()} == {"dispatched"}

    # The tanker stays busy until the last stop is confirmed.
    order = sorted(allocs.values(), key=lambda x: x["stop_seq"])
    for i, stop in enumerate(order):
        did = stop["delivery_id"]
        assert c.post(f"/api/deliveries/{did}/status", json={"status": "en_route"}).status_code == 200
        r = c.post(f"/api/deliveries/{did}/confirm",
                   json={"actual_volume_l": stop["allocated_l"], "confirmed_by": "Resident",
                         "lat": mine[did]["dest_lat"], "lng": mine[did]["dest_lng"]})
        assert r.status_code == 200, r.get_json()
        with app.app_context():
            from app import get_db
            status = get_db().execute(
                "SELECT status FROM tankers WHERE capacity_l = 10000").fetchone()["status"]
        assert status == ("available" if i == len(order) - 1 else "assigned")


def test_tracking_reports_stops_before():
    app, c = _client()
    _login(c, "resident-demo")
    a = _submit(c, 7000, 12.8800, 74.8420, 5)
    b = _submit(c, 2000, 12.8812, 74.8433, 2)
    _login(c, "admin-demo")
    res = c.post("/api/admin/allocate", json={"mode": "auto"}).get_json()
    seq = {x["request_id"]: x["stop_seq"] for x in res["allocations"]}
    later = a if seq[a] == 2 else b
    _login(c, "resident-demo")
    t = c.get(f"/api/requests/{later}/tracking").get_json()
    assert t["deliveries"][0]["stops_before"] == 1


def test_cancelling_one_stop_keeps_tanker_busy():
    app, c = _client()
    _login(c, "resident-demo")
    _submit(c, 7000, 12.8800, 74.8420, 5)
    _submit(c, 2000, 12.8812, 74.8433, 2)
    _login(c, "admin-demo")
    allocs = c.post("/api/admin/allocate", json={"mode": "auto"}).get_json()["allocations"]
    assert c.post(f"/api/admin/deliveries/{allocs[0]['delivery_id']}/cancel",
                  json={"reason": "road closed"}).status_code == 200
    fleet = {t["capacity_l"]: t["status"] for t in c.get("/api/admin/fleet").get_json()["tankers"]}
    assert fleet[10000] == "assigned"
    assert c.post(f"/api/admin/deliveries/{allocs[1]['delivery_id']}/cancel",
                  json={"reason": "road closed"}).status_code == 200
    fleet = {t["capacity_l"]: t["status"] for t in c.get("/api/admin/fleet").get_json()["tankers"]}
    assert fleet[10000] == "available"
