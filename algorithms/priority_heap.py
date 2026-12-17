"""Max heap for dynamic emergency priority ranking — O(log N) extract.

Priority formula:
    priority_score = 0.5 * severity + 0.3 * wait_hours + 0.2 * population / 1000
Tie-break:
    Equal priority_score -> longer wait_hours wins (then FIFO insertion order).

Why this structure fits this operation:
    Emergency dispatch repeatedly needs the single most urgent request and
    occasionally updates a waiting request's wait time or severity. A binary
    max-heap gives O(1) peek at the highest-priority request, O(log N) insert,
    O(log N) extract_max, and O(log N) in-place re-heapification on update—far
    cheaper than re-sorting an array (O(N log N)) on every new arrival or score
    change.

Owned by: Suhan (W2). Implements SIGNATURES.md §3.
Pure Python — no Flask, no SQLite imports.
"""

from __future__ import annotations

from dataclasses import dataclass


def priority_score(severity: float, wait_hours: float, population: int) -> float:
    """Composite emergency score (higher = more urgent), rounded to 2 decimals.

    Formula:
        0.5 * severity + 0.3 * wait_hours + 0.2 * population / 1000
    """
    score = 0.5 * float(severity) + 0.3 * float(wait_hours) + 0.2 * float(population) / 1000.0
    return round(score, 2)


@dataclass
class _HeapItem:
    """Internal heap slot storing comparison key alongside the request dict."""

    score: float
    wait_hours: float
    seq: int
    request: dict

    @property
    def key(self) -> tuple[float, float, int]:
        # Higher score wins; ties break on longer wait_hours, then earlier insertion (-seq).
        return (self.score, self.wait_hours, -self.seq)


class PriorityHeap:
    """Binary max heap over priority scores with insert / extract_max / update."""

    def __init__(self) -> None:
        """Initialize an empty binary max-heap and an ID->index map for O(log N) updates."""
        self._heap: list[_HeapItem] = []
        self._id_to_index: dict[int, int] = {}
        self._seq: int = 0

    def _compute_item(self, request: dict, seq: int) -> _HeapItem:
        """Compute priority_score on ``request`` and build a comparable heap item."""
        wait_hours = float(request.get("wait_hours", 0.0))
        if "severity" in request:
            population = int(
                request.get("population_served", request.get("population", 0))
            )
            score = priority_score(float(request["severity"]), wait_hours, population)
            request["priority_score"] = score
        elif request.get("priority_score") is not None:
            score = round(float(request["priority_score"]), 2)
            request["priority_score"] = score
        else:
            population = int(
                request.get("population_served", request.get("population", 0))
            )
            score = priority_score(0.0, wait_hours, population)
            request["priority_score"] = score

        return _HeapItem(score=score, wait_hours=wait_hours, seq=seq, request=request)

    def _swap(self, i: int, j: int) -> None:
        """Swap two heap slots and keep the request-ID index synchronized."""
        self._heap[i], self._heap[j] = self._heap[j], self._heap[i]
        req_i = self._heap[i].request
        req_j = self._heap[j].request
        if "id" in req_i and req_i["id"] is not None:
            self._id_to_index[req_i["id"]] = i
        if "id" in req_j and req_j["id"] is not None:
            self._id_to_index[req_j["id"]] = j

    def _sift_up(self, idx: int) -> None:
        """Restore max-heap invariant upward from ``idx`` in O(log N)."""
        while idx > 0:
            parent = (idx - 1) // 2
            if self._heap[idx].key > self._heap[parent].key:
                self._swap(idx, parent)
                idx = parent
            else:
                break

    def _sift_down(self, idx: int) -> None:
        """Restore max-heap invariant downward from ``idx`` in O(log N)."""
        n = len(self._heap)
        while True:
            largest = idx
            left = 2 * idx + 1
            right = 2 * idx + 2

            if left < n and self._heap[left].key > self._heap[largest].key:
                largest = left
            if right < n and self._heap[right].key > self._heap[largest].key:
                largest = right

            if largest == idx:
                break
            self._swap(idx, largest)
            idx = largest

    def insert(self, request: dict) -> None:
        """Compute ``priority_score`` and push ``request`` onto the max-heap in O(log N).

        Why max-heap: keeps the most urgent request at index 0 in O(log N)
        without sorting the whole queue on every submission.
        """
        req_id = request.get("id")
        if req_id is not None and req_id in self._id_to_index:
            self.update(request)
            return

        item = self._compute_item(request, self._seq)
        self._seq += 1

        idx = len(self._heap)
        self._heap.append(item)
        if req_id is not None:
            self._id_to_index[req_id] = idx
        self._sift_up(idx)

    def extract_max(self) -> dict | None:
        """Remove and return the highest-priority request, or None if empty (O(log N)).

        Tie-break: equal ``priority_score`` selects the request with larger
        ``wait_hours`` (and earlier insertion if both match).
        """
        if not self._heap:
            return None

        top = self._heap[0]
        top_id = top.request.get("id")
        if top_id is not None:
            self._id_to_index.pop(top_id, None)

        last = self._heap.pop()
        if self._heap:
            self._heap[0] = last
            last_id = last.request.get("id")
            if last_id is not None:
                self._id_to_index[last_id] = 0
            self._sift_down(0)

        return top.request

    def peek(self) -> dict | None:
        """Return the highest-priority request without removing it, or None (O(1))."""
        if not self._heap:
            return None
        return self._heap[0].request

    def update(self, request: dict) -> None:
        """Recompute priority and re-heapify after ``request`` changes (O(log N)).

        If ``request`` is not currently in the heap, inserts it.
        Why indexed heap: looking up the slot by ID and sifting up/down takes
        O(log N) instead of rebuilding the entire heap.
        """
        req_id = request.get("id")
        idx: int | None = None

        if req_id is not None and req_id in self._id_to_index:
            idx = self._id_to_index[req_id]
        else:
            # Fallback if requests in tests omit an "id" key.
            for i, slot in enumerate(self._heap):
                if slot.request is request:
                    idx = i
                    break

        if idx is None:
            self.insert(request)
            return

        old_seq = self._heap[idx].seq
        self._heap[idx] = self._compute_item(request, old_seq)
        self._sift_up(idx)
        self._sift_down(idx)

    def to_sorted_list(self) -> list[dict]:
        """Return all requests in descending priority order without mutating the heap.

        Why heap extraction: repeatedly calling extract_max on a COPY of the
        heap is heapsort, O(N log N) — it shows the exact order dispatch would
        pop requests in, using the same tie-break, while the live heap stays
        intact.
        """
        clone = PriorityHeap()
        clone._heap = list(self._heap)
        clone._id_to_index = dict(self._id_to_index)
        clone._seq = self._seq
        ordered: list[dict] = []
        while clone._heap:
            ordered.append(clone.extract_max())
        return ordered

    def __len__(self) -> int:
        """Return the number of requests currently in the heap (O(1))."""
        return len(self._heap)
