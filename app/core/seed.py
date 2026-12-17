"""Idempotent seed data.

Runs once per server instance (see app.ensure_initialised). Every insert
checks for existing rows first, so it never duplicates data.

Always:
  - 10 Mangaluru localities with ward, population, baseline severity and
    map coordinates (approximate centres; admins can move them on the map)
  - the first admin account from ADMIN_USERNAME / ADMIN_PASSWORD, if set
Only when SEED_DEMO_DATA is on (default: on locally, off in production):
  - 3 tankers: 3,000 / 6,000 / 10,000 L, based at the depot
  - demo accounts, password demo1234:
      resident-demo (Kadri), operator-demo, admin-demo

ROAD_GRAPH (25 nodes / 40 edges) is the classroom Dijkstra example used
on the Algorithms page and in tests.
"""
import logging
from werkzeug.security import generate_password_hash

# (name, ward, population served, baseline severity 0-10)
LOCALITIES = [
    ("Kadri", "Ward 1", 12_400, 6.0),
    ("Pandeshwar", "Ward 2", 9_800, 5.5),
    ("Bejai", "Ward 3", 11_200, 5.0),
    ("Bendur", "Ward 4", 8_600, 5.0),
    ("Mangaladevi", "Ward 5", 7_300, 4.5),
    ("Falnir", "Ward 6", 6_900, 5.0),
    ("Hampankatta", "Ward 7", 10_500, 6.5),
    ("Kodialgud", "Ward 8", 5_700, 4.5),
    ("Urwa", "Ward 9", 9_100, 5.0),
    ("Boloor", "Ward 10", 8_400, 5.5),
]

# Approximate locality centres (lat, lng). Used to place requests that
# have no exact pin and to centre maps. Admins can correct them on the map.
LOCALITY_COORDS = {
    "Kadri": (12.8862, 74.8563),
    "Pandeshwar": (12.8590, 74.8400),
    "Bejai": (12.8876, 74.8438),
    "Bendur": (12.8713, 74.8556),
    "Mangaladevi": (12.8530, 74.8470),
    "Falnir": (12.8653, 74.8448),
    "Hampankatta": (12.8697, 74.8429),
    "Kodialgud": (12.8800, 74.8475),
    "Urwa": (12.8925, 74.8315),
    "Boloor": (12.8830, 74.8300),
}

# (reg_no, capacity_l, driver_name, base_node)
TANKERS = [
    ("KA-19-A-3001", 3_000, "Ravi Kumar", "depot"),
    ("KA-19-A-3002", 6_000, "Suresh Shetty", "depot"),
    ("KA-19-A-3003", 10_000, "Mohammed Irfan", "depot"),
]

# (username, full_name, role, locality name or None)
DEMO_USERS = [
    ("resident-demo", "Resident Demo", "resident", "Kadri"),
    ("operator-demo", "Operator Demo", "operator", None),
    ("admin-demo", "Admin Demo", "admin", None),
]
DEMO_PASSWORD = "demo1234"

# ---------------------------------------------------------------------------
# Road graph — 25 nodes, 40 undirected edges, weights = road km.
# Node ids: "depot" + junctions j1..j14 + the 10 locality centres, so
# W4 can call shortest_path(graph, "depot", "kadri") per API.md and the
# seeded route_path looks like "depot,j1,j4,kadri".
# Simulated data — never presented as live GPS/municipal records.
# ---------------------------------------------------------------------------
_EDGES = [
    # depot spokes
    ("depot", "j1", 2.5),
    ("depot", "j2", 3.1),
    ("depot", "j3", 4.0),
    # junction ring road (j1..j14 -> back to j1)
    ("j1", "j2", 1.8),
    ("j2", "j3", 2.2),
    ("j3", "j4", 1.5),
    ("j4", "j5", 2.0),
    ("j5", "j6", 1.7),
    ("j6", "j7", 2.4),
    ("j7", "j8", 1.9),
    ("j8", "j9", 2.1),
    ("j9", "j10", 1.6),
    ("j10", "j11", 2.3),
    ("j11", "j12", 1.4),
    ("j12", "j13", 2.6),
    ("j13", "j14", 1.8),
    ("j14", "j1", 2.9),
    # localities -> junctions (each locality has two links for redundancy)
    ("kadri", "j4", 1.2),
    ("kadri", "j5", 2.0),
    ("pandeshwar", "j5", 1.5),
    ("pandeshwar", "j6", 1.8),
    ("bejai", "j6", 1.4),
    ("bejai", "j7", 2.1),
    ("bendur", "j7", 1.3),
    ("bendur", "j8", 1.9),
    ("mangaladevi", "j8", 1.6),
    ("mangaladevi", "j9", 1.1),
    ("falnir", "j9", 1.7),
    ("falnir", "j10", 2.0),
    ("hampankatta", "j10", 1.2),
    ("hampankatta", "j11", 1.5),
    ("kodialgud", "j11", 2.2),
    ("kodialgud", "j12", 1.4),
    ("urwa", "j12", 1.9),
    ("urwa", "j13", 1.6),
    ("boloor", "j13", 1.3),
    ("boloor", "j14", 2.1),
    # locality-to-locality short links
    ("kadri", "pandeshwar", 2.4),
    ("hampankatta", "falnir", 1.9),
    ("boloor", "kadri", 3.2),
]

# {node: {neighbour: km}} — undirected, both directions stored so any
# consumer (W2's RoadGraph, W3/W4) can walk it either way.
ROAD_GRAPH: dict[str, dict[str, float]] = {}
for _u, _v, _km in _EDGES:
    ROAD_GRAPH.setdefault(_u, {})[_v] = float(_km)
    ROAD_GRAPH.setdefault(_v, {})[_u] = float(_km)
del _u, _v, _km

# Structural guarantees for the graded spec (cheap, fail fast).
assert len(_EDGES) == 40, f"road graph must have 40 edges, got {len(_EDGES)}"
assert len(ROAD_GRAPH) == 25, f"road graph must have 25 nodes, got {len(ROAD_GRAPH)}"


_ROAD_GRAPH_SINGLETON = None


def build_road_graph():
    """Return the seeded 25-node / 40-edge network as a W2 ``RoadGraph``.

    Built once and cached: the graph is static seed data, so every
    allocation reuses it and Dijkstra runs on a ready adjacency list.
    """
    global _ROAD_GRAPH_SINGLETON
    if _ROAD_GRAPH_SINGLETON is None:
        from algorithms.road_graph import RoadGraph

        graph = RoadGraph()
        for u, v, km in _EDGES:
            graph.add_edge(u, v, km)
        _ROAD_GRAPH_SINGLETON = graph
    return _ROAD_GRAPH_SINGLETON


log = logging.getLogger(__name__)


def seed_db(conn, config=None) -> dict:
    """Insert any missing seed rows. Idempotent — safe every boot.

    `conn` is an app.db.Database. `config` is app.config (or a dict);
    without it, demo data is seeded (tests and scripts).
    """
    config = config or {}
    demo = bool(config.get("SEED_DEMO_DATA", True))
    depot = (config.get("DEPOT_LAT", 12.8700), config.get("DEPOT_LNG", 74.8430))
    counts = {"localities": 0, "tankers": 0, "users": 0}

    for name, ward, population, severity in LOCALITIES:
        lat, lng = LOCALITY_COORDS.get(name, (None, None))
        cur = conn.execute(
            "INSERT INTO localities (name, ward, population, severity, lat, lng) "
            "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT (name) DO NOTHING",
            (name, ward, population, severity, lat, lng),
        )
        counts["localities"] += max(cur.rowcount, 0)
        # Databases created before maps existed: fill missing coordinates.
        conn.execute(
            "UPDATE localities SET lat = ?, lng = ? WHERE name = ? AND lat IS NULL",
            (lat, lng, name))

    pwd_hash = None

    def _hash(password):
        return generate_password_hash(password, method="pbkdf2:sha256")

    # First admin from environment (production bootstrap).
    admin_user = (config.get("ADMIN_USERNAME") or "").strip().lower()
    admin_pass = config.get("ADMIN_PASSWORD") or ""
    if admin_user and admin_pass:
        if not conn.execute("SELECT 1 FROM users WHERE username = ?",
                            (admin_user,)).fetchone():
            conn.execute(
                "INSERT INTO users (username, password_hash, role, full_name) "
                "VALUES (?, ?, 'admin', ?)",
                (admin_user, _hash(admin_pass), "Administrator"))
            counts["users"] += 1

    if demo:
        for reg_no, capacity_l, driver_name, base_node in TANKERS:
            cur = conn.execute(
                "INSERT INTO tankers (reg_no, capacity_l, driver_name, base_node, "
                "base_lat, base_lng) VALUES (?, ?, ?, ?, ?, ?) "
                "ON CONFLICT (reg_no) DO NOTHING",
                (reg_no, capacity_l, driver_name, base_node, depot[0], depot[1]),
            )
            counts["tankers"] += max(cur.rowcount, 0)

        for username, full_name, role, locality_name in DEMO_USERS:
            if conn.execute("SELECT 1 FROM users WHERE username = ?",
                            (username,)).fetchone():
                continue
            if pwd_hash is None:
                pwd_hash = _hash(DEMO_PASSWORD)
            locality_id = None
            if locality_name:
                row = conn.execute("SELECT id FROM localities WHERE name = ?",
                                   (locality_name,)).fetchone()
                locality_id = row["id"] if row else None
            conn.execute(
                "INSERT INTO users (username, password_hash, role, full_name, locality_id) "
                "VALUES (?, ?, ?, ?, ?)",
                (username, pwd_hash, role, full_name, locality_id),
            )
            counts["users"] += 1
        # Demo operator drives the demo tankers.
        op = conn.execute("SELECT id FROM users WHERE username = 'operator-demo'").fetchone()
        if op:
            conn.execute("UPDATE tankers SET operator_id = ? WHERE operator_id IS NULL "
                         "AND reg_no LIKE 'KA-19-A-300%'", (op["id"],))

    # Any tanker without a base location starts at the depot.
    conn.execute("UPDATE tankers SET base_lat = ?, base_lng = ? WHERE base_lat IS NULL",
                 depot)

    if not conn.execute("SELECT 1 FROM users WHERE role = 'admin'").fetchone():
        log.warning("No admin account exists. Set ADMIN_USERNAME and "
                    "ADMIN_PASSWORD environment variables and restart.")

    conn.commit()
    return counts
