# SIGNATURES.md — Algorithm Interfaces (CONTRACT)

> **This file is a contract.** Suhan (W2) implements these exactly;
> Mayank (W3) and Deon (W4) call them exactly as written.
> Nobody edits this file without a `HANDOFF.md` note + the owner's OK.
> All modules are **pure Python — no Flask, no SQLite imports.**
> Every function must include a comment explaining *why* this data
> structure fits this operation (graded requirement).

---

## §1. `algorithms/hash_store.py` — Hash map (O(1) average)

```python
class RequestStore:
    def __init__(self) -> None
    def put(self, request: dict) -> None
        # request must contain "id"; replaces if id exists
    def get(self, request_id: int) -> dict | None
    def by_locality(self, locality: str) -> list[dict]
        # returns [] when nothing matches
    def remove(self, request_id: int) -> None
    def __len__(self) -> int
```

**Why:** fast lookup of any request by ID and by locality without
scanning the whole collection.

---

## §2. `algorithms/intake_queue.py` — FIFO queue (O(1) enqueue/dequeue)

```python
class IntakeQueue:
    def __init__(self) -> None
    def enqueue(self, request: dict) -> None       # append at tail
    def dequeue(self) -> dict | None               # None when empty
    def peek(self) -> dict | None                  # no removal
    def is_empty(self) -> bool
    def size(self) -> int
    def to_list(self) -> list[dict]                # head → tail
```

**Why:** fairness — newly submitted requests enter at the tail and
leave in arrival order, so nobody's request is skipped.

---

## §3. `algorithms/priority_heap.py` — Max heap (O(log N) extract)

```python
def priority_score(severity: float, wait_hours: float, population: int) -> float:
    """
    Composite emergency score (higher = more urgent):
        0.5 * severity
      + 0.3 * wait_hours
      + 0.2 * population / 1000
    Rounded to 2 decimals.
    """

class PriorityHeap:
    def __init__(self) -> None
    def insert(self, request: dict) -> None
        # computes/stores "priority_score" via priority_score()
    def extract_max(self) -> dict | None           # most urgent first
    def peek(self) -> dict | None
    def update(self, request: dict) -> None        # re-heapify after change
    def to_sorted_list(self) -> list[dict]         # descending priority
    def __len__(self) -> int
```

**Tie-break (must implement):** equal `priority_score` → the request
with the **longer wait** wins.

**Worked example (from the presentation — must pass tests):**

| Req | severity | wait | population | score |
|-----|----------|------|------------|-------|
| B   | 7        | 50 h | 800        | **18.7** |
| A   | 9        | 30 h | 1,200      | **13.7** |
| C   | 8        | 20 h | 2,000      | **10.4** |

Extract order: B → A → C.

---

## §4. `algorithms/allocation.py` — Greedy tanker allocation

```python
def allocate(requests: list[dict], tankers: list[dict]) -> list[dict]:
    """
    Greedy decreasing best-fit:
      1. Sort tankers by capacity DESC (10,000 → 6,000 → 3,000 L)
      2. requests arrive ALREADY RANKED (highest priority first)
      3. Assign the smallest remaining tanker that covers the request's
         whole demand; if none can, assign the largest remaining tanker
      4. Record partial fulfilment explicitly

    Each request dict needs:  id, required_volume_l
    Each tanker dict needs:  id, capacity_l, status == 'available'

    Returns list of allocations (request order preserved):
      {
        "request_id": int,
        "tanker_id":  int,
        "planned_l":  int,     # request.required_volume_l
        "allocated_l": int,    # min(remaining demand, tanker capacity)
        "fulfilled":  bool,    # True iff allocated_l == planned_l
        "pending_l":  int,     # planned_l - allocated_l (0 if fulfilled)
      }
    Also returns a second dict of leftovers when a request cannot be
    fully covered: the request stays "partial" and pending_l > 0 so the
    admin can re-allocate later. A tanker already used in this call is
    not reusable within the same call.
    """
```

**Worked example (must pass tests):** requests B(9,000 L), A(5,000 L),
C(3,000 L); tankers 10,000 / 6,000 / 3,000 →
10k→B(9,000), 6k→A(5,000), 3k→C(3,000); **unused capacity = 2,000 L**.

---

## §5. `algorithms/road_graph.py` — Graph + Dijkstra

```python
class RoadGraph:
    def __init__(self) -> None
    def add_edge(self, u: str, v: str, km: float) -> None
        # undirected; km must be > 0
    def add_node(self, node: str) -> None
    def neighbors(self, u: str) -> list[tuple[str, float]]   # [(node, km)]
    @property
    def nodes(self) -> list[str]

def shortest_path(graph: RoadGraph, src: str, dst: str) -> tuple[list[str], float]:
    """
    Dijkstra. Returns (path, distance_km); path = [src, ..., dst].
    Unreachable → ([], float('inf')).
    Equal-distance tie-break → lexicographically smallest path.
    """
```

**Why:** edge weights are road distances; Dijkstra finds the cheapest
route from the depot to a locality. Simulated data — **never presented
as live GPS.** Seeded network: 25 nodes, 40 edges.

---

## §6. `algorithms/audit_list.py` — Linked list (O(1) append)

```python
class DeliveryLog:
    def __init__(self) -> None
    def append(self, record: dict) -> None   # O(1) at tail
    def latest(self) -> dict | None
    def to_list(self) -> list[dict]          # chronological (oldest → newest)
    def size(self) -> int
```

**Why:** append-only audit trail — records are added, never modified or
deleted, preserving chronological order.

---

## §7. `algorithms/history_bst.py` — BST search by timestamp

```python
class HistoryBST:
    def __init__(self) -> None
    def insert(self, timestamp: str, record: dict) -> None
        # timestamp = ISO-8601 string, e.g. "2026-12-04 09:30:00"
    def search(self, timestamp: str) -> dict | None
    def search_range(self, start: str, end: str) -> list[dict]
        # inclusive bounds, results sorted ascending by timestamp
    def __len__(self) -> int
```

**Why:** historical delivery records keyed by time; BST gives
O(log K) average lookup and ordered range queries. (Note in docstring:
implemented as an AVL tree so chronological inserts keep O(log K) height.)

---

## Testing requirement (Suhan)

- File per module under `tests/`, e.g. `tests/test_priority_heap.py`
- Run: `pytest tests/ -v` — all green before reporting PR ready
- Must include the two worked examples (§3 scores, §4 allocation)
