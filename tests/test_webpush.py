"""Web Push encryption (RFC 8291 Appendix A test vector) and VAPID (RFC 8292)."""
import json

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature

from app.services import webpush
from app.services.webpush import b64u_decode, b64u_encode

# RFC 8291, Appendix A
PLAINTEXT = b64u_decode("V2hlbiBJIGdyb3cgdXAsIEkgd2FudCB0byBiZSBhIHdhdGVybWVsb24")
AS_PRIVATE = "yfWPiYE-n46HLnH0KqZOF1fJJU3MYrct3AELtAQ-oRw"
UA_PRIVATE = "q1dXpw3UpT5VOmu_cf_v6ih07Aems3njxI-JWgLcM94"
UA_PUBLIC = ("BCVxsr7N_eNgVRqvHtD0zTZsEc6-VV-JvLexhqUzORcxaOzi6-AYWXvTBHm4bjyPjs7Vd8pZGH6SRp"
             "kNtoIAiw4")
SALT = b64u_decode("DGv6ra1nlYgDCS1FRnbzlw")
AUTH = "BTBZMqHH6r4Tts7J_aSIgg"
HEADER = b64u_decode("DGv6ra1nlYgDCS1FRnbzlwAAEABBBP4z9KsN6nGRTbVYI_c7VJSPQTBtkgcy27mlmlMoZIIg"
                     "Dll6e3vCYLocInmYWAmS6TlzAC8wEqKK6PBru3jl7A8")
CIPHERTEXT = b64u_decode("8pfeW0KbunFT06SuDKoJH9Ql87S1QUrdirN6GcG7sFz1y1sqLgVi1VhjVkHsUoEsbI_"
                         "0LpXMuGvnzQ")


def test_rfc8291_appendix_a_vector():
    body = webpush.encrypt(PLAINTEXT, UA_PUBLIC, AUTH,
                           as_private=webpush.private_key_from_b64(AS_PRIVATE), salt=SALT)
    assert body == HEADER + CIPHERTEXT


def test_browser_side_decrypts_what_we_send():
    ua = webpush.private_key_from_b64(UA_PRIVATE)
    msg = json.dumps({"title": "AquaPriority", "body": "Tanker has left"}).encode()
    body = webpush.encrypt(msg, UA_PUBLIC, AUTH)
    assert webpush.decrypt(body, ua, AUTH) == msg


def test_vapid_header_is_a_valid_es256_jwt():
    pub, priv = webpush.generate_vapid_keys()
    auth = webpush.vapid_authorization("https://fcm.googleapis.com/fcm/send/abc", priv, pub,
                                       "mailto:ops@example.com", now=1_700_000_000)
    assert auth.startswith("vapid t=") and auth.endswith(f", k={pub}")
    token = auth[len("vapid t="):auth.index(",")]
    head, claims, sig = token.split(".")
    assert json.loads(b64u_decode(head)) == {"typ": "JWT", "alg": "ES256"}
    c = json.loads(b64u_decode(claims))
    assert c["aud"] == "https://fcm.googleapis.com" and c["sub"] == "mailto:ops@example.com"
    assert c["exp"] == 1_700_000_000 + 12 * 3600
    raw = b64u_decode(sig)
    assert len(raw) == 64
    key = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), b64u_decode(pub))
    key.verify(encode_dss_signature(int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big")),
               f"{head}.{claims}".encode(), ec.ECDSA(hashes.SHA256()))


def test_generated_keys_have_browser_format():
    pub, priv = webpush.generate_vapid_keys()
    assert len(b64u_decode(pub)) == 65 and b64u_decode(pub)[0] == 4
    assert len(b64u_decode(priv)) == 32
    assert b64u_encode(b64u_decode(pub)) == pub
