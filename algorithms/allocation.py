"""Greedy tanker allocation (decreasing best-fit) — O(M log M + N*M).

Why this structure fits this operation:
    Emergency water requests arrive already ranked by priority (from the max
    heap), and municipal tankers come in discrete capacities (10,000 L,
    6,000 L, 3,000 L). Sorting available tankers descending once (O(M log M))
    and greedily pairing the largest remaining tanker to the highest-priority
    request in a single pass maximizes immediate relief to the most critical
    ward while making partial coverage explicit (``fulfilled=False``,
    ``pending_l > 0``) so remaining demand can be re-queued for the next cycle.

Owned by: Suhan (W2). Implements SIGNATURES.md §4.
Pure Python — no Flask, no SQLite imports.
"""

from __future__ import annotations


def allocate(requests: list[dict], tankers: list[dict],
             distance_fn=None) -> list[dict]:
    """Greedy-match ranked requests against available tankers.

    Steps:
        1. Filter tankers to ``status == 'available'`` and sort by
           ``capacity_l`` descending (10,000 -> 6,000 -> 3,000 L).
        2. Walk ``requests`` in their pre-ranked priority order (highest first).
        3. For each request, assign the smallest remaining tanker that covers
           its whole demand (best fit); if none is big enough, assign the
           largest remaining tanker and record the shortfall. Each tanker is
           used at most once per call.
        4. Record partial fulfilment explicitly whenever
           ``allocated_l < planned_l``.

    ``distance_fn(request, tanker) -> km`` (optional) breaks ties between
    tankers of the same capacity: the nearer one is sent.

    Returns a list of allocation dicts (request order preserved):
        {
            "request_id": int,
            "tanker_id": int,
            "planned_l": int,
            "allocated_l": int,
            "fulfilled": bool,
            "pending_l": int,
        }
    """
    # Filter to available tankers and sort descending by capacity (first-fit decreasing).
    available_tankers = sorted(
        (
            t
            for t in tankers
            if t.get("status", "available") == "available" and int(t["capacity_l"]) > 0
        ),
        key=lambda t: int(t["capacity_l"]),
        reverse=True,
    )

    allocations: list[dict] = []

    for req in requests:
        if not available_tankers:
            break

        planned_l = int(req["required_volume_l"])
        # Support re-allocation of partially covered requests that carry pending_l.
        remaining_demand = int(req.get("pending_l", planned_l))
        if remaining_demand <= 0:
            continue

        # Best fit: the SMALLEST remaining tanker that covers the whole demand
        # (so a 2,000 L request does not burn the 10,000 L tanker). If no
        # tanker is big enough, take the LARGEST one and record the shortfall.
        # The list is sorted descending, so scan from the small end.
        chosen_idx = 0  # largest, used when nothing fits
        for i in range(len(available_tankers) - 1, -1, -1):
            if int(available_tankers[i]["capacity_l"]) >= remaining_demand:
                chosen_idx = i
                break
        if distance_fn is not None:
            # Among tankers with the chosen capacity, prefer the nearest.
            cap = int(available_tankers[chosen_idx]["capacity_l"])
            same = [i for i, t in enumerate(available_tankers)
                    if int(t["capacity_l"]) == cap]
            if len(same) > 1:
                chosen_idx = min(same, key=lambda i: distance_fn(
                    req, available_tankers[i]))
        tanker = available_tankers.pop(chosen_idx)  # each tanker used once

        capacity_l = int(tanker["capacity_l"])
        allocated_l = min(remaining_demand, capacity_l)
        pending_l = remaining_demand - allocated_l
        fulfilled = pending_l == 0

        allocations.append(
            {
                "request_id": req["id"],
                "tanker_id": tanker["id"],
                "planned_l": planned_l,
                "allocated_l": allocated_l,
                "fulfilled": fulfilled,
                "pending_l": pending_l,
            }
        )

    return allocations
