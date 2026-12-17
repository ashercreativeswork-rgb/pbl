"""Regression tests: the algorithms are actually used by the running app."""

from algorithms.allocation import allocate
from algorithms.history_bst import HistoryBST
from algorithms.road_graph import shortest_path
from app import create_app
from app.core.seed import build_road_graph


def _client():
    app = create_app()
    app.config["TESTING"] = True
    return app, app.test_client()


def _submit(c, vol, vuln="none", locality="Boloor"):
    r = c.post("/api/requests", json={
        "locality": locality, "household_size": 4, "required_volume_l": vol,
        "days_without_supply": 3, "storage_remaining_l": 100,
        "vulnerability": vuln})
    assert r.status_code == 201, r.get_json()
    return r.get_json()["request"]["id"]


def test_best_fit_does_not_waste_big_tanker():
    tankers = [{"id": 1, "capacity_l": 3000, "status": "available"},
               {"id": 2, "capacity_l": 6000, "status": "available"},
               {"id": 3, "capacity_l": 10000, "status": "available"}]
    # Top-priority request is small; the next one needs the big tanker.
    reqs = [{"id": 10, "required_volume_l": 2000},
            {"id": 11, "required_volume_l": 9000}]
    out = {a["request_id"]: a for a in allocate(reqs, tankers)}
    assert out[10]["tanker_id"] == 1 and out[10]["fulfilled"]
    assert out[11]["tanker_id"] == 3 and out[11]["fulfilled"]


def test_seeded_graph_dijkstra():
    g = build_road_graph()
    assert len(g.nodes) == 25
    path, km = shortest_path(g, "depot", "boloor")
    assert path == ["depot", "j1", "j14", "boloor"] and km == 7.5


def test_bst_stays_balanced_on_sorted_inserts():
    t = HistoryBST()
    for i in range(1024):
        t.insert(f"2026-12-01 {i:06d}", {"i": i})
    assert len(t) == 1024
    assert t.height() <= 15          # plain BST would be 1024 deep
    got = t.search_range("2026-12-01 000100", "2026-12-01 000199")
    assert [r["i"] for r in got] == list(range(100, 200))


def test_allocation_stores_dijkstra_route():
    _, c = _client()
    c.post("/login", data={"username": "resident-demo", "password": "demo1234"})
    rid = _submit(c, 4000)
    c.post("/login", data={"username": "admin-demo", "password": "demo1234"})
    allocs = c.post("/api/admin/allocate", json={"mode": "auto"}).get_json()["allocations"]
    ours = next(a for a in allocs if a["request_id"] == rid)
    # No routing service in tests -> labelled estimate from real coordinates.
    assert ours["route_provider"].startswith("estimate")
    assert 0.5 < ours["route_distance_km"] < 5        # depot -> Boloor, Mangaluru
    assert ours["route_duration_min"] > 0
    assert ours["delivery_id"]
    d = next(x for x in c.get("/api/admin/deliveries").get_json()["deliveries"]
             if x["id"] == ours["delivery_id"])
    assert len(d["route_geometry"]) >= 2 and d["dest_lat"] is not None


def test_wait_time_ages_priority():
    app, c = _client()
    c.post("/login", data={"username": "resident-demo", "password": "demo1234"})
    first = _submit(c, 2000, vuln="medical")
    old = _submit(c, 2000, vuln="none")
    from app.db import Database
    db = Database(app.config.get("DATABASE_URL") or "", sqlite_path=app.config["DATABASE"])
    from datetime import datetime, timedelta, timezone
    past = (datetime.now(timezone.utc) - timedelta(hours=30)).strftime("%Y-%m-%d %H:%M:%S")
    db.execute("UPDATE requests SET created_at = ? WHERE id = ?", (past, old))
    db.commit(); db.close()
    c.post("/login", data={"username": "admin-demo", "password": "demo1234"})
    board = c.get("/api/admin/requests").get_json()["requests"]
    assert board[0]["id"] == old and board[0]["wait_hours"] >= 29.9
    assert board[1]["id"] == first


def test_audit_trail_linked_list_and_queue():
    _, c = _client()
    c.post("/login", data={"username": "resident-demo", "password": "demo1234"})
    rid = _submit(c, 3000)
    c.post("/login", data={"username": "admin-demo", "password": "demo1234"})
    assert [q["id"] for q in c.get("/api/admin/queue").get_json()["queue"]] == [rid]
    c.post("/api/admin/allocate", json={"mode": "auto"})
    assert c.get("/api/admin/queue").get_json()["queue"] == []   # left the queue
    events = c.get("/api/admin/audit").get_json()["events"]
    assert [e["event"] for e in events[:2]] == ["allocated", "submitted"]
    by_loc = c.get("/api/admin/requests?locality=Boloor").get_json()["requests"]
    assert [r["id"] for r in by_loc] == [rid]


def test_wrong_password_html_form_renders_page():
    _, c = _client()
    r = c.post("/login", data={"username": "admin-demo", "password": "nope"})
    assert r.status_code == 401 and b"<html" in r.data.lower()
