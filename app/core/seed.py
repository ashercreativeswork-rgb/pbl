"""Idempotent seed data — Mayank (W1).

Called from create_app() on every startup after init_db(); every insert
checks for existing rows first, so restarting never duplicates data:

  - 10 Mangaluru localities (ward, population, baseline severity)
  - 3 tankers: 3,000 / 6,000 / 10,000 L
  - 25-node / 40-edge road graph as ROAD_GRAPH (weights = road km)
  - demo accounts, password demo1234:
      resident-demo (Kadri), operator-demo, admin-demo
"""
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


def seed_db(conn) -> dict:
    """Insert any missing seed rows. Idempotent — safe every boot.

    `conn` is the app's sqlite3 connection (row_factory=Row). Returns
    counts of rows actually inserted: {"localities", "tankers", "users"}.
    """
    counts = {"localities": 0, "tankers": 0, "users": 0}

    for name, ward, population, severity in LOCALITIES:
        cur = conn.execute(
            "INSERT OR IGNORE INTO localities (name, ward, population, severity) "
            "VALUES (?, ?, ?, ?)",
            (name, ward, population, severity),
        )
        counts["localities"] += cur.rowcount

    for reg_no, capacity_l, driver_name, base_node in TANKERS:
        cur = conn.execute(
            "INSERT OR IGNORE INTO tankers (reg_no, capacity_l, driver_name, base_node) "
            "VALUES (?, ?, ?, ?)",
            (reg_no, capacity_l, driver_name, base_node),
        )
        counts["tankers"] += cur.rowcount

    # Demo accounts share one password — hash it once, only if needed.
    pwd_hash = None
    for username, full_name, role, locality_name in DEMO_USERS:
        if conn.execute("SELECT 1 FROM users WHERE username = ?",
                        (username,)).fetchone():
            continue
        if pwd_hash is None:
            # pbkdf2:sha256 matches the "werkzeug pbkdf2 hash" note in
            # schema.sql (Werkzeug 3 would otherwise default to scrypt).
            pwd_hash = generate_password_hash(DEMO_PASSWORD,
                                              method="pbkdf2:sha256")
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

    conn.commit()
    return counts
