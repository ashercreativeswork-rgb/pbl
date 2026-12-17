"""DSA structures built from the database, per request.

On a serverless host (Vercel) every request may run on a different
instance, so long-lived in-memory singletons would drift out of sync.
Instead each structure is built from the database the first time a
request needs it and cached on flask.g for the rest of that request:

  get_request_store() — Hash map (RequestStore): O(1) lookup by id / locality
  get_history_bst()   — AVL BST (HistoryBST): fulfilled deliveries by time
  get_delivery_log()  — Linked list (DeliveryLog): append-only audit trail

The database stays the single source of truth.
"""
from flask import g

from algorithms.audit_list import DeliveryLog
from algorithms.hash_store import RequestStore
from algorithms.history_bst import HistoryBST
from app import get_db

# Requests still waiting for water — their wait time keeps growing.
WAITING_STATUSES = ("requested", "prioritized", "partial")


def init_dsa() -> None:  # kept for backwards compatibility
    """No-op: structures are now built lazily per request."""


def get_request_store() -> RequestStore:
    if "dsa_store" not in g:
        store = RequestStore()
        for row in get_db().execute(
                "SELECT r.*, l.name AS locality FROM requests r "
                "JOIN localities l ON l.id = r.locality_id ORDER BY r.id").fetchall():
            store.put(dict(row))
        g.dsa_store = store
    return g.dsa_store


def get_history_bst() -> HistoryBST:
    if "dsa_bst" not in g:
        bst = HistoryBST()
        for row in get_db().execute(
                "SELECT d.*, t.reg_no AS tanker_reg, t.capacity_l "
                "FROM deliveries d JOIN tankers t ON t.id = d.tanker_id "
                "WHERE d.status = 'fulfilled' AND d.delivered_at IS NOT NULL "
                "ORDER BY d.delivered_at").fetchall():
            bst.insert(row["delivered_at"], dict(row))
        g.dsa_bst = bst
    return g.dsa_bst


def get_delivery_log(limit: int | None = None) -> DeliveryLog:
    """Audit trail as a linked list (optionally only the newest `limit`)."""
    log = DeliveryLog()
    db = get_db()
    if limit:
        rows = db.execute(
            "SELECT * FROM (SELECT * FROM audit_log ORDER BY id DESC LIMIT ?) t "
            "ORDER BY id", (int(limit),)).fetchall()
    else:
        rows = db.execute("SELECT * FROM audit_log ORDER BY id").fetchall()
    for row in rows:
        log.append(dict(row))
    return log


def audit_count() -> int:
    return int(get_db().execute("SELECT COUNT(*) FROM audit_log").fetchone()[0])


def refresh_priorities(db) -> None:
    """Age every waiting request: wait_hours = hours since submission.

    The priority formula is 0.5*severity + 0.3*wait_hours + 0.2*pop/1000,
    so without this the wait term would stay 0 forever and old requests
    would never climb the board. Called before any ranking is shown.
    """
    db.refresh_wait_and_priority(WAITING_STATUSES)
    db.commit()


def sync_request(db, request_id: int) -> None:
    """Keep this request's cached hash-map entry fresh within the request."""
    if "dsa_store" in g:
        row = db.execute(
            "SELECT r.*, l.name AS locality FROM requests r "
            "JOIN localities l ON l.id = r.locality_id WHERE r.id = ?",
            (request_id,)).fetchone()
        if row is not None:
            g.dsa_store.put(dict(row))


def log_event(record: dict) -> None:
    """Audit rows live in the DB; the linked list is rebuilt on read."""
    if "dsa_log" in g:
        g.dsa_log.append(record)
