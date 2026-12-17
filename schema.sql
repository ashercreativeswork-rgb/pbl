-- =============================================================
-- AquaPriority : database schema
-- Written in SQLite syntax; app/db.py translates it for Postgres.
-- Only CREATE ... IF NOT EXISTS, so running it again never wipes data.
-- Timestamps are UTC text 'YYYY-MM-DD HH:MM:SS' on both engines.
-- =============================================================

PRAGMA foreign_keys = ON;

-- Users: residents, tanker operators, municipal admins
CREATE TABLE IF NOT EXISTS localities (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT    NOT NULL UNIQUE,
    ward        TEXT    NOT NULL,
    population  INTEGER NOT NULL,
    severity    REAL    NOT NULL DEFAULT 5.0,
    lat         REAL,
    lng         REAL
);

CREATE TABLE IF NOT EXISTS users (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    username      TEXT    NOT NULL UNIQUE,
    password_hash TEXT    NOT NULL,
    role          TEXT    NOT NULL CHECK (role IN ('resident', 'operator', 'admin')),
    full_name     TEXT    NOT NULL,
    locality_id   INTEGER REFERENCES localities(id),
    phone         TEXT,
    active        INTEGER NOT NULL DEFAULT 1,
    created_at    TEXT    NOT NULL DEFAULT (datetime('now'))
);

-- Fleet registry. base_* = where the tanker starts (depot);
-- current_* = last GPS fix shared by the operator's phone.
CREATE TABLE IF NOT EXISTS tankers (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    reg_no              TEXT    NOT NULL UNIQUE,
    capacity_l          INTEGER NOT NULL CHECK (capacity_l > 0),
    status              TEXT    NOT NULL DEFAULT 'available'
                          CHECK (status IN ('available', 'assigned', 'maintenance')),
    driver_name         TEXT,
    base_node           TEXT    NOT NULL DEFAULT 'depot',
    operator_id         INTEGER REFERENCES users(id),
    base_lat            REAL,
    base_lng            REAL,
    current_lat         REAL,
    current_lng         REAL,
    location_updated_at TEXT
);

-- Shortage requests. lat/lng = exact delivery point chosen on the map.
CREATE TABLE IF NOT EXISTS requests (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id             INTEGER NOT NULL REFERENCES users(id),
    locality_id         INTEGER NOT NULL REFERENCES localities(id),
    household_size      INTEGER NOT NULL CHECK (household_size >= 1),
    required_volume_l   INTEGER NOT NULL CHECK (required_volume_l > 0),
    days_without_supply INTEGER NOT NULL DEFAULT 0 CHECK (days_without_supply >= 0),
    storage_remaining_l INTEGER NOT NULL DEFAULT 0 CHECK (storage_remaining_l >= 0),
    vulnerability       TEXT    NOT NULL DEFAULT 'none'
                          CHECK (vulnerability IN
                                 ('none', 'elderly', 'children', 'medical', 'institution')),
    severity            REAL    NOT NULL DEFAULT 5.0,
    wait_hours          REAL    NOT NULL DEFAULT 0.0,
    population_served   INTEGER NOT NULL DEFAULT 1,
    priority_score      REAL,
    status              TEXT    NOT NULL DEFAULT 'requested'
                          CHECK (status IN
                                 ('requested', 'prioritized', 'allocated',
                                  'dispatched', 'en_route', 'fulfilled', 'partial',
                                  'cancelled')),
    lat                 REAL,
    lng                 REAL,
    address             TEXT,
    verified            INTEGER NOT NULL DEFAULT 0,
    verified_at         TEXT,
    duplicate_of        INTEGER,
    reject_reason       TEXT,
    created_at          TEXT    NOT NULL DEFAULT (datetime('now')),
    updated_at          TEXT    NOT NULL DEFAULT (datetime('now'))
);

-- Deliveries. route_geometry = JSON [[lat, lng], ...] from the router.
CREATE TABLE IF NOT EXISTS deliveries (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    request_id         INTEGER NOT NULL REFERENCES requests(id),
    tanker_id          INTEGER NOT NULL REFERENCES tankers(id),
    operator_id        INTEGER REFERENCES users(id),
    planned_volume_l   INTEGER NOT NULL,
    allocated_volume_l INTEGER NOT NULL,
    status             TEXT    NOT NULL DEFAULT 'prioritized'
                         CHECK (status IN
                                ('prioritized', 'dispatched', 'en_route', 'fulfilled',
                                 'cancelled')),
    route_path         TEXT,
    cancel_reason      TEXT,
    route_distance_km  REAL,
    route_duration_min REAL,
    route_geometry     TEXT,
    route_provider     TEXT,
    trip_id            INTEGER,
    stop_seq           INTEGER,
    actual_volume_l    INTEGER,
    confirmed_by       TEXT,
    assigned_at        TEXT    NOT NULL DEFAULT (datetime('now')),
    dispatched_at      TEXT,
    en_route_at        TEXT,
    delivered_at       TEXT
);

-- Proof of delivery: where the driver stood, a photo, and the resident's answer
CREATE TABLE IF NOT EXISTS delivery_proofs (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    delivery_id       INTEGER NOT NULL UNIQUE REFERENCES deliveries(id),
    lat               REAL,
    lng               REAL,
    accuracy_m        REAL,
    distance_m        REAL,
    within_geofence   INTEGER NOT NULL DEFAULT 0,
    override_reason   TEXT,
    photo             TEXT,
    resident_response TEXT CHECK (resident_response IN ('confirmed', 'disputed')),
    resident_note     TEXT,
    responded_at      TEXT,
    created_at        TEXT    NOT NULL DEFAULT (datetime('now'))
);

-- Browser push subscriptions (Web Push, RFC 8030 / 8291 / 8292)
CREATE TABLE IF NOT EXISTS push_subscriptions (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id    INTEGER NOT NULL REFERENCES users(id),
    endpoint   TEXT    NOT NULL UNIQUE,
    p256dh     TEXT    NOT NULL,
    auth       TEXT    NOT NULL,
    created_at TEXT    NOT NULL DEFAULT (datetime('now'))
);

-- Append-only audit log (never UPDATE, never DELETE)
CREATE TABLE IF NOT EXISTS audit_log (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    request_id  INTEGER REFERENCES requests(id),
    delivery_id INTEGER REFERENCES deliveries(id),
    event       TEXT    NOT NULL,
    detail      TEXT,
    created_at  TEXT    NOT NULL DEFAULT (datetime('now'))
);

-- Shared rate-limit counters (serverless instances share nothing in memory)
CREATE TABLE IF NOT EXISTS rate_limit_hits (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    bucket     TEXT    NOT NULL,
    hit_at     REAL    NOT NULL
);

-- Revoked JWT ids (logout of API tokens), shared across instances
CREATE TABLE IF NOT EXISTS revoked_tokens (
    jti        TEXT    PRIMARY KEY,
    revoked_at TEXT    NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_requests_status   ON requests(status);
CREATE INDEX IF NOT EXISTS idx_requests_created  ON requests(created_at);
CREATE INDEX IF NOT EXISTS idx_requests_user     ON requests(user_id);
CREATE INDEX IF NOT EXISTS idx_deliveries_status ON deliveries(status);
CREATE INDEX IF NOT EXISTS idx_deliveries_req    ON deliveries(request_id);
CREATE INDEX IF NOT EXISTS idx_audit_request     ON audit_log(request_id);
CREATE INDEX IF NOT EXISTS idx_audit_time        ON audit_log(created_at);
CREATE INDEX IF NOT EXISTS idx_ratelimit_bucket  ON rate_limit_hits(bucket, hit_at);
CREATE INDEX IF NOT EXISTS idx_push_user        ON push_subscriptions(user_id);
