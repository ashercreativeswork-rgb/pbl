"""Trust checks: one open request per account, duplicate pins, phone
uniqueness, admin verify / reject, and verification-gated auto-allocate."""
from app import create_app


def _client(**cfg):
    app = create_app({"USE_PUBLIC_OSRM": False, "MAX_OPEN_REQUESTS": 1, **cfg})
    app.config["TESTING"] = True
    return app, app.test_client()


def _login(c, user, pw="demo1234"):
    c.post("/logout")
    assert c.post("/login", data={"username": user, "password": pw}).status_code == 302


def _register(c, username, phone=None):
    c.post("/logout")
    body = {"username": username, "password": "longpass123", "full_name": "Test Person",
            "locality": "Kadri"}
    if phone:
        body["phone"] = phone
    return c.post("/register", json=body)


def _submit(c, lat=12.8800, lng=74.8560, litres=2000):
    return c.post("/api/requests", json={
        "household_size": 4, "required_volume_l": litres, "days_without_supply": 3,
        "storage_remaining_l": 0, "vulnerability": "elderly", "lat": lat, "lng": lng})


# ---------------------------------------------------------------- open-request limit
def test_one_open_request_per_account():
    _, c = _client()
    _login(c, "resident-demo")
    first = _submit(c)
    assert first.status_code == 201
    second = _submit(c, lat=12.89)
    assert second.status_code == 409
    body = second.get_json()
    assert body["field"] == "limit" and body["open_requests"] == [first.get_json()["request"]["id"]]
    assert "Withdraw it" in body["error"]
    # Withdrawing frees the slot.
    assert c.post(f"/api/requests/{first.get_json()['request']['id']}/cancel").status_code == 200
    assert _submit(c, lat=12.89).status_code == 201


def test_limit_is_configurable():
    _, c = _client(MAX_OPEN_REQUESTS=2)
    _login(c, "resident-demo")
    assert _submit(c).status_code == 201
    assert _submit(c, lat=12.89).status_code == 201
    assert _submit(c, lat=12.90).status_code == 409
    _, c0 = _client(MAX_OPEN_REQUESTS=0)
    _login(c0, "resident-demo")
    for i in range(4):
        assert _submit(c0, lat=12.87 + i * 0.01).status_code == 201


def test_delivered_request_frees_the_slot():
    _, c = _client()
    _login(c, "resident-demo")
    rid = _submit(c, litres=2000).get_json()["request"]["id"]
    _login(c, "admin-demo")
    did = c.post("/api/admin/allocate", json={"mode": "auto"}).get_json()["allocations"][0]["delivery_id"]
    _login(c, "operator-demo")
    for s in ("dispatched", "en_route"):
        c.post(f"/api/deliveries/{did}/status", json={"status": s})
    assert c.post(f"/api/deliveries/{did}/confirm", json={
        "actual_volume_l": 2000, "confirmed_by": "Resident", "lat": 12.88, "lng": 74.856}).status_code == 200
    _login(c, "resident-demo")
    assert _submit(c, lat=12.89).status_code == 201, rid


# ---------------------------------------------------------------- duplicates
def test_same_spot_from_another_account_is_flagged_not_blocked():
    _, c = _client()
    _login(c, "resident-demo")
    a = _submit(c).get_json()["request"]["id"]
    assert _register(c, "neighbour1").status_code == 201
    r = _submit(c, lat=12.88015, lng=74.85605)          # ~20 m away
    assert r.status_code == 201
    b = r.get_json()["request"]["id"]
    assert _register(c, "farther1").status_code == 201
    far = _submit(c, lat=12.8810, lng=74.8560).get_json()["request"]["id"]  # ~110 m
    _login(c, "admin-demo")
    board = {x["id"]: x for x in c.get("/api/admin/requests").get_json()["requests"]}
    assert board[b]["duplicate_of"] == a
    assert board[a]["duplicate_of"] is None and board[far]["duplicate_of"] is None
    audit = c.get("/api/admin/audit").get_json()
    events = audit.get("events", audit.get("log", []))
    assert any("possible duplicate of #%d" % a in (e.get("detail") or "") for e in events)


# ---------------------------------------------------------------- phone numbers
def test_one_account_per_mobile_number():
    _, c = _client()
    assert _register(c, "first1", phone="98450 12345").status_code == 201
    r = _register(c, "second2", phone="+91 9845012345")   # same number, other format
    assert r.status_code == 409 and r.get_json()["field"] == "phone"
    assert _register(c, "third3", phone="9845099999").status_code == 201


# ---------------------------------------------------------------- verify / reject
def test_admin_verifies_and_rejects():
    _, c = _client()
    _login(c, "resident-demo")
    rid = _submit(c).get_json()["request"]["id"]
    _login(c, "admin-demo")
    assert c.post(f"/api/admin/requests/{rid}/verify").get_json() == {"ok": True, "verified": True}
    board = {x["id"]: x for x in c.get("/api/admin/requests").get_json()["requests"]}
    assert board[rid]["verified"] is True
    assert c.post(f"/api/admin/requests/{rid}/verify", json={"verified": False}).get_json()["verified"] is False
    assert c.post(f"/api/admin/requests/{rid}/reject", json={"reason": "x"}).status_code == 400
    assert c.post(f"/api/admin/requests/{rid}/reject",
                  json={"reason": "Nobody at this address"}).status_code == 200
    _login(c, "resident-demo")
    mine = c.get("/api/requests/mine").get_json()["requests"]
    rejected = [m for m in mine if m["id"] == rid][0]
    assert rejected["status"] == "cancelled" and rejected["reject_reason"] == "Nobody at this address"
    assert _submit(c, lat=12.89).status_code == 201   # slot is free again


def test_cannot_reject_once_a_tanker_is_assigned():
    _, c = _client()
    _login(c, "resident-demo")
    rid = _submit(c).get_json()["request"]["id"]
    _login(c, "admin-demo")
    c.post("/api/admin/allocate", json={"mode": "auto"})
    r = c.post(f"/api/admin/requests/{rid}/reject", json={"reason": "duplicate"})
    assert r.status_code == 409


def test_only_admins_verify_or_reject():
    _, c = _client()
    _login(c, "resident-demo")
    rid = _submit(c).get_json()["request"]["id"]
    for user in ("resident-demo", "operator-demo"):
        _login(c, user)
        assert c.post(f"/api/admin/requests/{rid}/verify").status_code in (302, 401, 403)
        assert c.post(f"/api/admin/requests/{rid}/reject",
                      json={"reason": "nope"}).status_code in (302, 401, 403)


def test_require_verification_gates_auto_allocate():
    _, c = _client(REQUIRE_VERIFICATION=True)
    _login(c, "resident-demo")
    rid = _submit(c).get_json()["request"]["id"]
    _login(c, "admin-demo")
    assert c.post("/api/admin/allocate", json={"mode": "auto"}).get_json()["allocations"] == []
    c.post(f"/api/admin/requests/{rid}/verify")
    allocs = c.post("/api/admin/allocate", json={"mode": "auto"}).get_json()["allocations"]
    assert [a["request_id"] for a in allocs] == [rid]
