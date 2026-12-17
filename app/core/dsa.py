"""Shared in-memory DSA instances (owned by Deon / W4).

Initialised once on app startup from the seeded DB, then kept in sync
by the route handlers so the algorithms work on live app state:

  request_store  — Hash map (RequestStore): O(1) lookup by id / locality
  history_bst    — AVL BST (HistoryBST): fulfilled deliveries by timestamp
  delivery_log   — Linked list (DeliveryLog): append-only audit trail

The database stays the source of truth; these structures are rebuilt
from it on startup and updated whenever a route changes a record.
"""
from algorithms.audit_list import DeliveryLog
from algorithms.hash_store import RequestStore
from algorithms.history_bst import HistoryBST
from algorithms.priority_heap import priority_score
from app import get_db

# Singleton instances (populated by init_dsa())
request_store: RequestStore | None = None
history_bst: HistoryBST | None = None
delivery_log: DeliveryLog | None = None

# Requests still waiting for water — their wait time keeps growing.
WAITING_STATUSES = ("requested", "prioritized", "partial")


def init_dsa() -> None:
    """Load requests, fulfilled deliveries and the audit trail into memory.

    Called once from create_app() after seed_db(). Safe to call multiple
    times (rebuilds from current DB state).
    """
    global request_store, history_bst, delivery_log
    db = get_db()

    request_store = RequestStore()
    rows = db.execute(
        "SELECT r.*, l.name AS locality FROM requests r "
        "JOIN localities l ON l.id = r.locality_id ORDER BY r.id"
    ).fetchall()
    for row in rows:
        request_store.put(dict(row))

    history_bst = HistoryBST()
    del_rows = db.execute(
        "SELECT d.*, t.reg_no AS tanker_reg, t.capacity_l "
        "FROM deliveries d JOIN tankers t ON t.id = d.tanker_id "
        "WHERE d.status = 'fulfilled' AND d.delivered_at IS NOT NULL "
        "ORDER BY d.delivered_at"
    ).fetchall()
    for row in del_rows:
        record = dict(row)
        history_bst.insert(record["delivered_at"], record)

    delivery_log = DeliveryLog()
    for row in db.execute("SELECT * FROM audit_log ORDER BY id").fetchall():
        delivery_log.append(dict(row))


def refresh_priorities(db) -> None:
    """Age every waiting request: wait_hours = hours since submission.

    The priority formula is 0.5*severity + 0.3*wait_hours + 0.2*pop/1000,
    so without this the wait term would stay 0 forever and old requests
    would never climb the board. Called before any ranking is shown.
    """
    placeholders = ",".join("?" * len(WAITING_STATUSES))
    db.execute(
        "UPDATE requests SET wait_hours = ROUND(MAX(0, "
        "(julianday('now') - julianday(created_at)) * 24.0), 2) "
        f"WHERE status IN ({placeholders})",
        WAITING_STATUSES,
    )
    rows = db.execute(
        "SELECT id, severity, wait_hours, population_served FROM requests "
        f"WHERE status IN ({placeholders})",
        WAITING_STATUSES,
    ).fetchall()
    for row in rows:
        db.execute(
            "UPDATE requests SET priority_score = ? WHERE id = ?",
            (priority_score(row["severity"], row["wait_hours"],
                            row["population_served"]), row["id"]),
        )
    db.commit()


def sync_request(db, request_id: int) -> None:
    """Re-read one request from the DB into the hash map (O(1) put)."""
    if request_store is None:
        return
    row = db.execute(
        "SELECT r.*, l.name AS locality FROM requests r "
        "JOIN localities l ON l.id = r.locality_id WHERE r.id = ?",
        (request_id,),
    ).fetchone()
    if row is not None:
        request_store.put(dict(row))


def log_event(record: dict) -> None:
    """Append an audit record to the in-memory linked list (O(1))."""
    if delivery_log is not None:
        delivery_log.append(record)


def get_request_store() -> RequestStore:
    if request_store is None:
        raise RuntimeError("DSA not initialised -- call init_dsa() first")
    return request_store


def get_history_bst() -> HistoryBST:
    if history_bst is None:
        raise RuntimeError("DSA not initialised -- call init_dsa() first")
    return history_bst


def get_delivery_log() -> DeliveryLog:
    if delivery_log is None:
        raise RuntimeError("DSA not initialised -- call init_dsa() first")
    return delivery_log
