"""Free browser push notifications (Web Push), no third-party service.

Browsers (Chrome, Edge, Firefox, Safari 16.4+ including iPhone home-screen
apps) give each subscribed device an endpoint URL on their own push
service. We POST an encrypted message to it:

  * payload encryption: RFC 8291 (ECDH P-256 + HKDF-SHA256 + AES-128-GCM,
    "aes128gcm" content coding from RFC 8188);
  * sender identity: VAPID, RFC 8292 (an ES256-signed JWT).

Needs VAPID_PUBLIC_KEY, VAPID_PRIVATE_KEY and VAPID_SUBJECT (e.g.
mailto:you@example.com); generate the key pair once with
``python scripts/generate_vapid_keys.py``. Without them push is simply
off. Delivery failures are logged and never break the calling request;
subscriptions the push service reports gone (404/410) are deleted.
"""
from __future__ import annotations

import base64
import json
import logging
import os
import struct
import time
from urllib.parse import urlsplit

import requests
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from flask import current_app

log = logging.getLogger(__name__)

RECORD_SIZE = 4096


def b64u_decode(data: str) -> bytes:
    data = data.strip()
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))


def b64u_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _hkdf(salt: bytes, ikm: bytes, info: bytes, length: int) -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=length, salt=salt, info=info).derive(ikm)


def _public_bytes(key) -> bytes:
    return key.public_key().public_bytes(serialization.Encoding.X962,
                                         serialization.PublicFormat.UncompressedPoint)


def encrypt(payload: bytes, ua_public_b64: str, auth_secret_b64: str, *,
            as_private=None, salt: bytes | None = None) -> bytes:
    """RFC 8291 message encryption -> the HTTP body to POST (aes128gcm).

    ``as_private`` and ``salt`` are only passed by tests (RFC 8291
    Appendix A); normally both are fresh and random for every message.
    """
    ua_public = b64u_decode(ua_public_b64)
    auth_secret = b64u_decode(auth_secret_b64)
    if len(ua_public) != 65 or len(auth_secret) != 16:
        raise ValueError("invalid subscription keys")
    ua_key = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), ua_public)
    as_private = as_private or ec.generate_private_key(ec.SECP256R1())
    as_public = _public_bytes(as_private)
    salt = salt or os.urandom(16)

    ecdh_secret = as_private.exchange(ec.ECDH(), ua_key)
    ikm = _hkdf(auth_secret, ecdh_secret, b"WebPush: info\x00" + ua_public + as_public, 32)
    cek = _hkdf(salt, ikm, b"Content-Encoding: aes128gcm\x00", 16)
    nonce = _hkdf(salt, ikm, b"Content-Encoding: nonce\x00", 12)
    if len(payload) + 1 + 16 > RECORD_SIZE:
        raise ValueError("payload too large for one record")
    ciphertext = AESGCM(cek).encrypt(nonce, payload + b"\x02", None)  # 0x02: last record
    header = salt + struct.pack("!IB", RECORD_SIZE, len(as_public)) + as_public
    return header + ciphertext


def decrypt(body: bytes, ua_private, auth_secret_b64: str) -> bytes:
    """Inverse of encrypt() (what the browser does); used by the tests."""
    salt, rs, idlen = body[:16], *struct.unpack("!IB", body[16:21])
    as_public = body[21:21 + idlen]
    ciphertext = body[21 + idlen:]
    as_key = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), as_public)
    ua_public = _public_bytes(ua_private)
    ecdh_secret = ua_private.exchange(ec.ECDH(), as_key)
    ikm = _hkdf(b64u_decode(auth_secret_b64), ecdh_secret,
                b"WebPush: info\x00" + ua_public + as_public, 32)
    cek = _hkdf(salt, ikm, b"Content-Encoding: aes128gcm\x00", 16)
    nonce = _hkdf(salt, ikm, b"Content-Encoding: nonce\x00", 12)
    plain = AESGCM(cek).decrypt(nonce, ciphertext, None)
    return plain.rstrip(b"\x00")[:-1]  # drop padding and the 0x02 delimiter


# ---------------------------------------------------------------- VAPID
def private_key_from_b64(raw_b64: str):
    """VAPID private key: base64url of the raw 32-byte P-256 scalar."""
    value = int.from_bytes(b64u_decode(raw_b64), "big")
    return ec.derive_private_key(value, ec.SECP256R1())


def generate_vapid_keys() -> tuple[str, str]:
    """(public_b64url, private_b64url) in the format browsers and tools use."""
    key = ec.generate_private_key(ec.SECP256R1())
    private = key.private_numbers().private_value.to_bytes(32, "big")
    return b64u_encode(_public_bytes(key)), b64u_encode(private)


def vapid_authorization(endpoint: str, private_b64: str, public_b64: str, subject: str,
                        now: float | None = None) -> str:
    parts = urlsplit(endpoint)
    claims = {"aud": f"{parts.scheme}://{parts.netloc}",
              "exp": int((now or time.time()) + 12 * 3600), "sub": subject}
    signing_input = (b64u_encode(json.dumps({"typ": "JWT", "alg": "ES256"},
                                            separators=(",", ":")).encode())
                     + "." + b64u_encode(json.dumps(claims, separators=(",", ":")).encode()))
    der = private_key_from_b64(private_b64).sign(signing_input.encode("ascii"),
                                                 ec.ECDSA(hashes.SHA256()))
    r, s = decode_dss_signature(der)
    sig = r.to_bytes(32, "big") + s.to_bytes(32, "big")
    return f"vapid t={signing_input}.{b64u_encode(sig)}, k={public_b64}"


# ---------------------------------------------------------------- sending
def configured(app=None) -> bool:
    cfg = (app or current_app).config
    return bool(cfg.get("VAPID_PUBLIC_KEY") and cfg.get("VAPID_PRIVATE_KEY")
                and cfg.get("VAPID_SUBJECT"))


def send(subscription: dict, message: dict) -> int:
    """POST one encrypted message; returns the push service's HTTP status."""
    cfg = current_app.config
    body = encrypt(json.dumps(message, separators=(",", ":")).encode("utf-8"),
                   subscription["p256dh"], subscription["auth"])
    resp = requests.post(subscription["endpoint"], data=body, headers={
        "Content-Encoding": "aes128gcm",
        "Content-Type": "application/octet-stream",
        "TTL": "86400",
        "Urgency": "high",
        "Authorization": vapid_authorization(
            subscription["endpoint"], cfg["VAPID_PRIVATE_KEY"], cfg["VAPID_PUBLIC_KEY"],
            cfg["VAPID_SUBJECT"]),
    }, timeout=cfg.get("HTTP_TIMEOUT", 6.0))
    return resp.status_code


def send_to_users(db, user_ids, message: dict) -> int:
    """Push ``message`` ({title, body, url, tag}) to every device of these
    users. Returns how many deliveries the push services accepted."""
    if not configured() or not user_ids:
        return 0
    ids = [int(u) for u in user_ids if u]
    if not ids:
        return 0
    marks = ",".join("?" for _ in ids)
    subs = db.execute(f"SELECT id, endpoint, p256dh, auth FROM push_subscriptions "
                      f"WHERE user_id IN ({marks})", ids).fetchall()
    sent, gone = 0, []
    for sub in subs:
        try:
            status = send(dict(sub), message)
        except (requests.RequestException, ValueError) as exc:
            log.warning("web push failed: %s", exc)
            continue
        if status in (404, 410):
            gone.append(sub["id"])
        elif status < 300:
            sent += 1
        else:
            log.warning("web push rejected: HTTP %s", status)
    if gone:
        db.execute(f"DELETE FROM push_subscriptions WHERE id IN "
                   f"({','.join('?' for _ in gone)})", gone)
        db.commit()
    return sent
