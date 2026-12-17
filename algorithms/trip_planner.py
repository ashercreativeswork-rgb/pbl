"""Multi-stop tanker trips: capacity batching + stop ordering.

A 10,000 L tanker sent to a 2,500 L request drives back three-quarters
empty. This module lets one tanker serve several nearby requests in a
single trip, in two steps.

1. Batching (greedy, priority first) -- a capacitated variant of the
   vehicle routing problem (CVRP), solved greedily:
     * walk requests in priority order; the first unserved one becomes the
       trip's *anchor* (so the most urgent request always gets a tanker
       before anyone else rides along);
     * gather the next unserved requests within ``radius_km`` of the anchor
       whose whole demand still fits (riders never get partial loads);
     * send the SMALLEST available tanker that covers the whole batch (best
       fit, as in allocation.py); if none covers it, the largest tanker
       takes as much of the batch as fits.
   Riders only use capacity that would otherwise drive around empty, so
   they never take a tanker away from a more urgent request.

2. Ordering -- the travelling-salesman path from the tanker's start
   through every stop (open path: the tanker does not have to come back):
     * nearest neighbour builds a first tour, O(n^2);
     * 2-opt then reverses any segment whose reversal shortens the path,
       until no reversal helps, O(n^2) per pass.
   With at most a handful of stops per trip, this is effectively optimal.

Pure Python -- no Flask or database imports. Distances default to the
great-circle (haversine) distance; pass ``dist_fn`` to use road distance.
"""

from __future__ import annotations

import math

DEFAULT_RADIUS_KM = 2.0
DEFAULT_MAX_STOPS = 5


def haversine_km(a, b) -> float:
    lat1, lng1, lat2, lng2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    h = (math.sin((lat2 - lat1) / 2) ** 2
         + math.cos(lat1) * math.cos(lat2) * math.sin((lng2 - lng1) / 2) ** 2)
    return 6371.0088 * 2 * math.asin(math.sqrt(min(1.0, h)))


def path_length(start, points, dist_fn=haversine_km) -> float:
    """Length of the open path start -> points[0] -> points[1] -> ..."""
    total, prev = 0.0, start
    for p in points:
        total += dist_fn(prev, p)
        prev = p
    return total


def order_stops(start, points, dist_fn=haversine_km) -> list[int]:
    """Visiting order (indices into ``points``) for a short open path.

    Nearest neighbour first, then 2-opt improvement until no segment
    reversal shortens the path.
    """
    n = len(points)
    if n <= 1:
        return list(range(n))

    # Nearest neighbour.
    unvisited = set(range(n))
    order, here = [], start
    while unvisited:
        nxt = min(unvisited, key=lambda i: (dist_fn(here, points[i]), i))
        order.append(nxt)
        unvisited.remove(nxt)
        here = points[nxt]

    # 2-opt on the open path (the start is fixed, the end is free).
    def length(o):
        return path_length(start, [points[i] for i in o], dist_fn)

    best = length(order)
    improved = True
    while improved:
        improved = False
        for i in range(n - 1):
            for j in range(i + 1, n):
                cand = order[:i] + order[i:j + 1][::-1] + order[j + 1:]
                cand_len = length(cand)
                if cand_len < best - 1e-9:
                    order, best, improved = cand, cand_len, True
    return order


def plan_trips(requests: list[dict], tankers: list[dict], *,
               radius_km: float = DEFAULT_RADIUS_KM,
               max_stops: int = DEFAULT_MAX_STOPS,
               dist_fn=haversine_km) -> list[dict]:
    """Batch ranked requests into tanker trips and order each trip's stops.

    requests: ranked highest priority first; each
        {"id", "required_volume_l", "point": (lat, lng)}
    tankers:  each {"id", "capacity_l", "origin": (lat, lng),
        optional "status"} -- only ``available`` ones are used, each once.

    Returns one dict per trip:
        {"tanker_id", "stops": [{"request_id", "planned_l", "allocated_l",
          "pending_l", "fulfilled"}, ...] in visiting order,
         "km": ordered path length, "km_unordered": path length when the
         stops are visited in priority order, "load_l": litres carried}
    """
    pool = sorted(
        (t for t in tankers
         if t.get("status", "available") == "available" and int(t["capacity_l"]) > 0),
        key=lambda t: int(t["capacity_l"]), reverse=True)
    served: set = set()
    trips: list[dict] = []
    reqs = [r for r in requests if int(r["required_volume_l"]) > 0]

    for anchor in reqs:
        if not pool:
            break
        if anchor["id"] in served:
            continue
        largest = int(pool[0]["capacity_l"])
        demand = int(anchor["required_volume_l"])

        # Riders: later (lower-priority) unserved requests near the anchor
        # whose whole demand fits beside it in the largest tanker.
        batch = [anchor]
        load = min(demand, largest)
        if demand < largest:
            for r in reqs:
                if len(batch) >= max_stops:
                    break
                if r["id"] in served or r is anchor:
                    continue
                need = int(r["required_volume_l"])
                if load + need > largest:
                    continue
                if dist_fn(anchor["point"], r["point"]) > radius_km:
                    continue
                batch.append(r)
                load += need

        # Best fit: smallest tanker covering the whole batch. If the anchor
        # alone is bigger than every tanker, the largest goes (partial).
        idx = 0
        for i in range(len(pool) - 1, -1, -1):
            if int(pool[i]["capacity_l"]) >= load:
                idx = i
                break
        # Among equal capacities prefer the tanker nearest the anchor.
        cap = int(pool[idx]["capacity_l"])
        same = [i for i, t in enumerate(pool) if int(t["capacity_l"]) == cap]
        if len(same) > 1:
            idx = min(same, key=lambda i: dist_fn(pool[i]["origin"], anchor["point"]))
        tanker = pool.pop(idx)
        capacity = int(tanker["capacity_l"])

        # Fill the chosen tanker: anchor first, then riders that still fit.
        stops, left = [], capacity
        for r in batch:
            need = int(r["required_volume_l"])
            if r is anchor:
                give = min(need, left)
            elif need <= left:
                give = need
            else:
                continue
            left -= give
            served.add(r["id"])
            stops.append({"request_id": r["id"], "planned_l": need, "allocated_l": give,
                          "pending_l": need - give, "fulfilled": give == need,
                          "point": r["point"]})

        points = [s["point"] for s in stops]
        order = order_stops(tanker["origin"], points, dist_fn)
        ordered = [stops[i] for i in order]
        trips.append({
            "tanker_id": tanker["id"],
            "stops": [{k: v for k, v in s.items() if k != "point"} for s in ordered],
            "km": round(path_length(tanker["origin"], [points[i] for i in order], dist_fn), 3),
            "km_unordered": round(path_length(tanker["origin"], points, dist_fn), 3),
            "load_l": capacity - left,
        })
    return trips
