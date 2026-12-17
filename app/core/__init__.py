"""Shared data-layer helpers — Mayank (W1).

Re-exports the two things other workstreams import from W1's core:

    from app.core import derive_severity, ROAD_GRAPH, seed_db

- derive_severity: 0-10 severity for a new request (formula in
  app/core/severity.py) — W3 calls it on submit.
- ROAD_GRAPH: 25-node / 40-edge simulated road network, weights = km.
- seed_db: idempotent startup seeding (create_app calls it).
"""
from app.core.severity import VULNERABILITY_WEIGHTS, derive_severity
from app.core.seed import DEMO_PASSWORD, DEMO_USERS, LOCALITIES, ROAD_GRAPH, \
    TANKERS, build_road_graph, seed_db

__all__ = [
    "DEMO_PASSWORD",
    "DEMO_USERS",
    "LOCALITIES",
    "ROAD_GRAPH",
    "TANKERS",
    "build_road_graph",
    "VULNERABILITY_WEIGHTS",
    "derive_severity",
    "seed_db",
]
