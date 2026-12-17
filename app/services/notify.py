"""SMS notifications to residents via Twilio (optional).

Enabled when TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN and TWILIO_FROM_NUMBER
are set; otherwise every call is a quiet no-op. Failures are logged and
never break the request that triggered them.

Phone numbers are normalised to E.164; 10-digit Indian mobile numbers
get +91 prefixed.
"""
from __future__ import annotations

import logging
import re

import requests
from flask import current_app

log = logging.getLogger(__name__)


def normalise_phone(raw: str | None) -> str | None:
    if not raw:
        return None
    digits = re.sub(r"[^\d+]", "", str(raw))
    if digits.startswith("+") and 8 <= len(digits) <= 16:
        return digits
    digits = digits.lstrip("+")
    if len(digits) == 10 and digits[0] in "6789":
        return "+91" + digits
    if len(digits) == 12 and digits.startswith("91"):
        return "+" + digits
    return None


def enabled() -> bool:
    cfg = current_app.config
    return bool(cfg.get("TWILIO_ACCOUNT_SID") and cfg.get("TWILIO_AUTH_TOKEN")
                and cfg.get("TWILIO_FROM_NUMBER"))


def send_sms(to: str | None, body: str) -> bool:
    phone = normalise_phone(to)
    if not phone or not enabled():
        return False
    cfg = current_app.config
    sid = cfg["TWILIO_ACCOUNT_SID"]
    try:
        resp = requests.post(
            f"https://api.twilio.com/2010-04-01/Accounts/{sid}/Messages.json",
            data={"To": phone, "From": cfg["TWILIO_FROM_NUMBER"], "Body": body[:600]},
            auth=(sid, cfg["TWILIO_AUTH_TOKEN"]),
            timeout=cfg.get("HTTP_TIMEOUT", 6.0))
        if resp.status_code >= 300:
            log.warning("Twilio SMS failed: %s %s", resp.status_code, resp.text[:200])
            return False
        return True
    except requests.RequestException as exc:
        log.warning("Twilio SMS error: %s", exc)
        return False


def notify_request_owner(db, request_id: int, message: str) -> bool:
    """Text the resident who filed `request_id`, if they gave a phone number."""
    if not enabled():
        return False
    row = db.execute(
        "SELECT u.phone FROM requests r JOIN users u ON u.id = r.user_id "
        "WHERE r.id = ?", (request_id,)).fetchone()
    return send_sms(row["phone"] if row else None, f"AquaPriority: {message}")
