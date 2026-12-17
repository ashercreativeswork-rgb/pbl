"""Proof of delivery (geofence, photo, resident answer) and push subscriptions."""
import base64
import io

from app import create_app
from app.services import webpush
from tests.test_api_operator import _en_route, _login

JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 200 + b"\xff\xd9"
PHOTO = "data:image/jpeg;base64," + base64.b64encode(JPEG).decode()


def _client(**cfg):
    app = create_app({"USE_PUBLIC_OSRM": False, **cfg})
    app.config["TESTING"] = True
    return app, app.test_client()


def _confirm(c, did, **extra):
    return c.post(f"/api/deliveries/{did}/confirm",
                  json={"actual_volume_l": 2000, "confirmed_by": "Asha", **extra})


# ---------------------------------------------------------------- geofence
def test_on_site_confirmation_is_verified():
    _, c = _client()
    did, dest = _en_route(c)
    r = _confirm(c, did, lat=dest[0] + 0.0005, lng=dest[1], accuracy_m=20)  # ~55 m away
    assert r.status_code == 200, r.get_json()
    _login(c, "admin-demo")
    d = {x["id"]: x for x in c.get("/api/admin/deliveries").get_json()["deliveries"]}[did]
    assert d["proof"]["on_site"] is True and d["proof"]["override_reason"] is None
    assert 40 < d["proof"]["distance_m"] < 70


def test_far_away_needs_a_reason_and_is_flagged():
    _, c = _client()
    did, dest = _en_route(c)
    r = _confirm(c, did, lat=dest[0] + 0.01, lng=dest[1], accuracy_m=10)  # ~1.1 km
    assert r.status_code == 400 and r.get_json()["field"] == "location"
    assert "m from the drop point" in r.get_json()["error"]
    assert _confirm(c, did, lat=dest[0] + 0.01, lng=dest[1],
                    override_reason="Lane blocked, handed over at main road").status_code == 200
    _login(c, "admin-demo")
    d = {x["id"]: x for x in c.get("/api/admin/deliveries").get_json()["deliveries"]}[did]
    assert d["proof"]["on_site"] is False
    assert d["proof"]["override_reason"].startswith("Lane blocked")
    audit = c.get("/api/admin/audit").get_json()
    assert any("OFF SITE" in (e.get("detail") or "") for e in audit.get("events", audit.get("log", [])))


def test_poor_gps_accuracy_widens_the_fence_up_to_a_limit():
    _, c = _client()
    did, dest = _en_route(c)
    # ~220 m away: outside 150 m, inside 150 + 80 m accuracy
    assert _confirm(c, did, lat=dest[0] + 0.002, lng=dest[1], accuracy_m=80).status_code == 200
    _, c2 = _client()
    did2, dest2 = _en_route(c2)
    # ~330 m away with "5 km accuracy": the bonus is capped at 100 m
    assert _confirm(c2, did2, lat=dest2[0] + 0.003, lng=dest2[1], accuracy_m=5000).status_code == 400


def test_no_location_needs_a_reason():
    _, c = _client()
    did, _ = _en_route(c)
    r = _confirm(c, did)
    assert r.status_code == 400 and "location isn't available" in r.get_json()["error"]


def test_geofence_is_configurable():
    _, c = _client(POD_GEOFENCE_M=2000)
    did, dest = _en_route(c)
    assert _confirm(c, did, lat=dest[0] + 0.01, lng=dest[1]).status_code == 200


# ---------------------------------------------------------------- photo
def test_photo_is_stored_and_served_to_the_right_people():
    _, c = _client()
    did, dest = _en_route(c)
    assert _confirm(c, did, lat=dest[0], lng=dest[1], photo=PHOTO).status_code == 200
    r = c.get(f"/api/deliveries/{did}/proof/photo")
    assert r.status_code == 200 and r.mimetype == "image/jpeg" and r.data == JPEG
    _login(c, "resident-demo")
    assert c.get(f"/api/deliveries/{did}/proof/photo").status_code == 200
    c.post("/register", json={"username": "stranger", "password": "longpass123",
                              "full_name": "Someone Else", "locality": "Urwa"})
    _login(c, "admin-demo")
    assert c.get(f"/api/deliveries/{did}/proof/photo").status_code == 200
    c.post("/logout")
    c.post("/login", data={"username": "stranger", "password": "longpass123"})
    assert c.get(f"/api/deliveries/{did}/proof/photo").status_code == 403


def test_bad_photos_are_rejected():
    _, c = _client()
    did, dest = _en_route(c)
    for bad in ("data:image/png;base64,iVBORw0KGgo=", "data:image/jpeg;base64,@@@",
                "data:image/jpeg;base64," + base64.b64encode(b"GIF89a").decode(),
                "data:image/jpeg;base64," + base64.b64encode(b"\xff\xd8" + b"0" * 500_000).decode()):
        r = _confirm(c, did, lat=dest[0], lng=dest[1], photo=bad)
        assert r.status_code == 400 and r.get_json()["field"] == "photo"


# ---------------------------------------------------------------- resident answer
def test_resident_confirms_receipt_once():
    _, c = _client()
    did, dest = _en_route(c)
    _confirm(c, did, lat=dest[0], lng=dest[1])
    _login(c, "resident-demo")
    req_id = c.get("/api/requests/mine").get_json()["requests"][0]["id"]
    t = c.get(f"/api/requests/{req_id}/tracking").get_json()["deliveries"][0]
    assert t["proof"]["on_site"] is True and t["proof"]["resident_response"] is None
    assert t["actual_volume_l"] == 2000 and t["confirmed_by"] == "Asha"
    r = c.post(f"/api/deliveries/{did}/receipt", json={"response": "confirmed"})
    assert r.status_code == 200 and r.get_json()["proof"]["resident_response"] == "confirmed"
    assert c.post(f"/api/deliveries/{did}/receipt",
                  json={"response": "disputed", "note": "nothing came"}).status_code == 409


def test_dispute_needs_a_note_and_reaches_the_admin():
    _, c = _client()
    did, dest = _en_route(c)
    _confirm(c, did, lat=dest[0], lng=dest[1])
    _login(c, "resident-demo")
    assert c.post(f"/api/deliveries/{did}/receipt", json={"response": "disputed"}).status_code == 400
    assert c.post(f"/api/deliveries/{did}/receipt",
                  json={"response": "disputed", "note": "Only got half"}).status_code == 200
    _login(c, "admin-demo")
    d = {x["id"]: x for x in c.get("/api/admin/deliveries").get_json()["deliveries"]}[did]
    assert d["proof"]["resident_response"] == "disputed"
    assert d["proof"]["resident_note"] == "Only got half"


def test_only_the_owner_can_answer_and_only_after_delivery():
    _, c = _client()
    did, _ = _en_route(c)
    _login(c, "resident-demo")
    assert c.post(f"/api/deliveries/{did}/receipt",
                  json={"response": "confirmed"}).status_code == 409
    _login(c, "operator-demo")
    assert c.post(f"/api/deliveries/{did}/receipt",
                  json={"response": "confirmed"}).status_code == 403


# ---------------------------------------------------------------- push
PUB, PRIV = webpush.generate_vapid_keys()
VAPID = {"VAPID_PUBLIC_KEY": PUB, "VAPID_PRIVATE_KEY": PRIV, "VAPID_SUBJECT": "mailto:t@example.com"}
UA_PUB, UA_PRIV = webpush.generate_vapid_keys()  # a stand-in browser key pair
SUB = {"endpoint": "https://push.example.net/send/abc123",
       "keys": {"p256dh": UA_PUB, "auth": webpush.b64u_encode(b"0123456789abcdef")}}


def test_push_is_off_without_keys():
    _, c = _client()
    assert c.get("/api/push/key").get_json() == {"enabled": False, "public_key": None}
    _login(c, "resident-demo")
    assert c.post("/api/push/subscribe", json=SUB).status_code == 503


def test_service_worker_is_served_at_root_scope():
    _, c = _client()
    r = c.get("/sw.js")
    assert r.status_code == 200 and r.headers["Service-Worker-Allowed"] == "/"
    assert b"push" in r.data


def test_subscribe_validates_and_dedupes():
    _, c = _client(**VAPID)
    assert c.get("/api/push/key").get_json()["public_key"] == PUB
    assert c.post("/api/push/subscribe", json=SUB).status_code in (302, 401)  # signed out
    _login(c, "resident-demo")
    assert c.post("/api/push/subscribe", json={**SUB, "endpoint": "http://x"}).status_code == 400
    assert c.post("/api/push/subscribe", json={**SUB, "keys": {"p256dh": "AAAA", "auth": "x"}}).status_code == 400
    assert c.post("/api/push/subscribe", json=SUB).status_code == 201
    assert c.post("/api/push/subscribe", json=SUB).status_code == 201
    from app import get_db
    with c.application.app_context():
        assert get_db().execute("SELECT COUNT(*) FROM push_subscriptions").fetchone()[0] == 1


def test_status_changes_push_an_encrypted_message(monkeypatch):
    app, c = _client(**VAPID)
    sent = []

    class Resp:
        status_code = 201

    def fake_post(url, data=None, headers=None, timeout=None):
        sent.append((url, data, headers))
        return Resp()

    monkeypatch.setattr(webpush.requests, "post", fake_post)
    _login(c, "resident-demo")
    assert c.post("/api/push/subscribe", json=SUB).status_code == 201
    did, _ = _en_route(c)   # allocation + dispatch notify the resident
    assert sent, "expected at least one push"
    url, body, headers = sent[-1]
    assert url == SUB["endpoint"]
    assert headers["Content-Encoding"] == "aes128gcm"
    assert headers["Authorization"].startswith("vapid t=") and PUB in headers["Authorization"]
    plain = webpush.decrypt(body, webpush.private_key_from_b64(UA_PRIV), SUB["keys"]["auth"])
    import json as _json
    msg = _json.loads(plain)
    assert msg["title"] == "AquaPriority" and "tanker" in msg["body"].lower()


def test_gone_subscriptions_are_removed(monkeypatch):
    app, c = _client(**VAPID)

    class Gone:
        status_code = 410

    monkeypatch.setattr(webpush.requests, "post", lambda *a, **k: Gone())
    _login(c, "resident-demo")
    c.post("/api/push/subscribe", json=SUB)
    assert c.post("/api/push/test").get_json() == {"sent": 0}
    from app import get_db
    with app.app_context():
        assert get_db().execute("SELECT COUNT(*) FROM push_subscriptions").fetchone()[0] == 0


# ---------------------------------------------------------------- heatmap
def test_heatmap_points_and_hotspots():
    _, c = _client()
    _login(c, "resident-demo")
    for litres, lat in ((4000, 12.880), (2000, 12.881), (8000, 12.900)):
        assert c.post("/api/requests", json={
            "household_size": 4, "required_volume_l": litres, "days_without_supply": 2,
            "storage_remaining_l": 0, "vulnerability": "none", "lat": lat, "lng": 74.84,
            "locality": "Urwa"}).status_code == 201
    mine = c.get("/api/requests/mine").get_json()["requests"]
    c.post(f"/api/requests/{mine[0]['id']}/cancel")      # withdrawn ones are left out
    assert c.get("/api/admin/heatmap").status_code in (302, 401, 403)
    _login(c, "admin-demo")
    h = c.get("/api/admin/heatmap?days=30").get_json()
    assert h["count"] == 2 and len(h["points"]) == 2
    assert all(0 < w <= 1 for _, _, w in h["points"])
    assert h["localities"][0]["requests"] == 2
    assert c.get("/api/admin/heatmap?days=12").status_code == 400
    assert c.get("/api/admin/heatmap?days=abc").status_code == 400
