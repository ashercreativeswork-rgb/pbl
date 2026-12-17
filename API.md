# API.md — HTTP Interface (CONTRACT)

> All routes return JSON unless noted. Errors use a consistent shape:
> `{ "error": "human-readable message", "field": "optional-field-name" }`
> Status codes: 200 OK · 201 created · 400 validation · 401 unauthenticated ·
> 403 forbidden · 404 not found · 409 conflict.
> Session cookie auth (Flask session). Roles: `resident`, `operator`, `admin`.
> Nobody edits this file without a `HANDOFF.md` note + the owner's OK.

---

## Shared objects

```jsonc
// Request object (as returned by API)
{
  "id": 12,
  "locality": "Kadri",
  "household_size": 5,
  "required_volume_l": 4000,
  "days_without_supply": 3,
  "storage_remaining_l": 500,
  "vulnerability": "medical",       // none|elderly|children|medical|institution
  "severity": 8.5,                  // 0-10
  "wait_hours": 36.0,
  "population_served": 1200,
  "priority_score": 18.7,           // null until prioritized
  "status": "prioritized",
  "created_at": "2026-12-04 09:00:00"
}

// Delivery object
{
  "id": 3,
  "request_id": 12,
  "tanker_id": 1,
  "tanker_reg": "KA-19-A-3001",
  "capacity_l": 10000,
  "planned_volume_l": 4000,
  "allocated_volume_l": 4000,
  "partial": false,
  "status": "en_route",             // prioritized|dispatched|en_route|fulfilled
  "route_path": "depot,j1,j4,kadri",
  "route_distance_km": 4.2,
  "actual_volume_l": null,
  "confirmed_by": null,
  "assigned_at": "...", "dispatched_at": "...", "en_route_at": "...", "delivered_at": "..."
}
```

**Status lifecycle (single source of truth for status pills):**
`requested → prioritized → dispatched → en_route → fulfilled`
(request-level also allows `allocated` and `partial` between prioritized and dispatched)

---

## §Auth (owner: Mayank / W1) — blueprint `auth`

| Method | Path | Body / Notes | Response |
|--------|------|--------------|----------|
| GET  | `/login` | HTML login page | 200 |
| POST | `/login` | `username`, `password` (form or JSON) | 302 → role home, or 401 + error |
| GET  | `/register` | HTML register page | 200 |
| POST | `/register` | `username`, `password`, `full_name`, `role`, `locality?` | 201 JSON, or 400/409 |
| POST | `/logout` | — | 302 → `/login` |
| GET  | `/api/auth/me` | — | `{id, username, role, full_name, locality}` or 401 |

**Role guards (decorators, W1):** `@login_required`, `@role_required("resident")` etc.
Role home after login: resident → `/`, operator → `/operator`, admin → `/admin`.

**Validation rules (W1):**
- `username` 3–32 chars, unique, `[a-z0-9_-]`
- `password` min 6 chars — hashed with `werkzeug.security.generate_password_hash`
- `role` ∈ resident|operator|admin — **demo note:** new signups default to `resident`; admin/operator roles come from seed data only

---

## §Resident portal (owner: Mayur / W3) — blueprint `resident`

| Method | Path | Body | Response |
|--------|------|------|----------|
| GET  | `/` | HTML resident dashboard (needs resident session) | 200 |
| GET  | `/api/requests/mine` | — | `{requests: [Request...]}` newest first |
| POST | `/api/requests` | `locality`, `household_size`, `required_volume_l`, `days_without_supply`, `storage_remaining_l`, `vulnerability` | 201 `{request: Request}` |
| GET  | `/api/requests/<id>` | — | `{request: Request, rank: int, deliveries: [Delivery...]}` (owner or admin only, else 403/404) |

**Validation (inline field errors, shape `{error, field}`):**
- `locality` must exist in seed localities
- `household_size` int 1–500
- `required_volume_l` int 100–50,000
- `days_without_supply` int 0–365
- `storage_remaining_l` int 0–100,000
- `vulnerability` ∈ none|elderly|children|medical|institution

**Behavior:** on submit → insert with `status=requested` → enqueue to FIFO
intake queue → compute `severity` (W1 derives from days without supply,
storage, vulnerability) → push to max heap → `status=prioritized`,
`priority_score` set → append audit event `submitted`.

---

## §Operator portal (owner: Mayur / W3) — blueprint `operator`

| Method | Path | Body | Response |
|--------|------|------|----------|
| GET  | `/operator` | HTML operator dashboard | 200 |
| GET  | `/api/deliveries/assigned` | — | `{deliveries: [Delivery...]}` for current operator (incl. route) |
| POST | `/api/deliveries/<id>/status` | `status` ∈ dispatched\|en_route\|fulfilled | updated `{delivery}` (400 on invalid transition) |
| POST | `/api/deliveries/<id>/confirm` | `actual_volume_l` (int >0), `confirmed_by` (str ≥2) | `{delivery}` with `fulfilled` |

**Allowed transitions:** `prioritized→dispatched`, `dispatched→en_route`,
`en_route→fulfilled`. Each transition timestamps the delivery **and**
appends an audit event. `actual_volume_l` ≤ `allocated_volume_l` else 400.

---

## §Municipal admin (owner: Deon / W4) — blueprint `admin`

| Method | Path | Body / Notes | Response |
|--------|------|--------------|----------|
| GET  | `/admin` | HTML dashboard | 200 |
| GET  | `/algorithms` | HTML "Algorithms" explainer page | 200 |
| GET  | `/api/admin/requests` | `?status=` optional | `{requests: [Request...]}` sorted by priority desc (heap order) |
| GET  | `/api/admin/queue` | — | `{queue: [Request...]}` FIFO intake order |
| GET  | `/api/admin/fleet` | — | `{tankers: [{id, reg_no, capacity_l, status, driver_name}]}` |
| PATCH | `/api/admin/fleet/<id>` | `status` ∈ available\|assigned\|maintenance | `{tanker}` |
| POST | `/api/admin/allocate` | `{mode: "auto"}` or `{mode:"manual", request_id, tanker_id}` | `{allocations: [...], partial: [...]}` |
| GET  | `/api/admin/deliveries` | `?status=` optional | `{deliveries: [Delivery...]}` active monitor |
| GET  | `/api/admin/report` | `?from=&to=` optional | `text/csv` attachment `aquapriority-report.csv` |
| GET  | `/api/admin/stats` | — | `{requests_total, pending, active_deliveries, fulfilled, fleet_available, litres_delivered}` |

**Auto-allocate behavior (W4 calling W2's `allocate()`):**
1. Pull ranked requests (`status ∈ requested, prioritized, partial`, heap order)
2. Pull available tankers → sort 10k→6k→3k
3. Greedy match → for each allocation: create `deliveries` row (`prioritized`), set tanker `assigned`, request `allocated` (or `partial` if `pending_l > 0`), audit event `allocated`
4. Compute route via `shortest_path(graph, "depot", locality_node)` → store `route_path`, `route_distance_km`
5. Response shows partials explicitly: `{allocations:[...], partial:[{request_id, pending_l}]}`

**Report CSV columns:** `request_id, locality, priority_score, status, tanker, planned_l, allocated_l, actual_l, route_km, assigned_at, delivered_at`

---

## §Static / shared

| Method | Path | Notes |
|--------|------|-------|
| GET | `/static/css/tokens.css` | shared design tokens (do not fork) |
| GET | `/` | redirect → `/login` when no session |

---

## Page routes (HTML, rendered by each owner)

| Path | Owner | Template dir |
|------|-------|--------------|
| `/login`, `/register` | W1 | `templates/` (root) |
| `/` (resident dashboard) | W3 | `templates/resident/` |
| `/operator` | W3 | `templates/operator/` |
| `/admin`, `/algorithms` | W4 | `templates/admin/` |

All pages extend `templates/base.html` and use `static/css/tokens.css`.

---

## v2 additions — maps, tracking, accounts

All coordinates are WGS84 `lat`/`lng`. Route geometry is `[[lat, lng], ...]`.

| Method | Path | Role | Notes |
|---|---|---|---|
| POST | `/api/requests` | resident | Now also accepts `lat`, `lng`, `address`. `locality` optional when a pin is given (nearest locality is used). Pins outside `SERVICE_RADIUS_KM` → 400 `field: lat`. |
| GET | `/api/requests/<id>/tracking` | owner, admin | `{destination, deliveries:[{route_geometry, route_distance_km, route_duration_min, tanker_position, remaining_km, eta_min, …}]}` |
| GET | `/api/geo/search?q=` | any signed-in | `{results:[{label, lat, lng}]}` (ORS → Nominatim) |
| GET | `/api/geo/reverse?lat=&lng=` | any signed-in | `{address}` |
| POST | `/api/deliveries/<id>/location` | operator | `{lat, lng}` → stores tanker GPS; returns `{remaining_km, eta_min}` |
| POST | `/api/deliveries/<id>/reroute` | operator, admin | optional `{lat, lng}`; recomputes route |
| GET | `/api/admin/map` | admin | depot, waiting requests, tankers, active deliveries, localities |
| GET/POST | `/api/admin/operators` | admin | list / create `{username, password, full_name, phone?}` |
| PATCH | `/api/admin/operators/<id>` | admin | `{active?, password?, phone?}` |
| GET/POST | `/api/admin/localities` | admin | list / create `{name, ward, population, severity?, lat, lng}` |
| PATCH | `/api/admin/localities/<id>` | admin | `{lat, lng}` and/or `{population}` |
| PATCH | `/api/admin/fleet/<id>` | admin | now also `driver_name`, `operator_id`, `base_lat`, `base_lng` |
| GET | `/api/admin/history?from=&to=` | admin | fulfilled deliveries via AVL BST range scan |
| GET | `/api/admin/audit?limit=` | admin | newest audit events (linked list) |

Allocation responses now include `delivery_id`, `route_duration_min`, `route_provider`.
Deliveries include `route_geometry`, `route_duration_min`, `route_provider`, `dest_lat`, `dest_lng`.

## v3 additions — shared loads, proof of delivery, push, heatmap

| Method | Path | Who | Body / query → answer |
|---|---|---|---|
| POST | `/api/admin/allocate` `{mode:"auto"}` | admin | now plans multi-stop trips. Each allocation gains `trip_id`, `stop_seq`; the answer gains `trips: [{trip_id, tanker_reg, stops, load_l, capacity_l, route_km, route_min}]` |
| GET | `/api/admin/deliveries` | admin | each delivery gains `trip_id`, `stop_seq`, `trip_size`, `proof: {on_site, distance_m, override_reason, has_photo, resident_response, resident_note} \| null` |
| POST | `/api/deliveries/<id>/status` | operator | `dispatched` on one stop dispatches every stop of its trip. `fulfilled` is no longer accepted here: use `/confirm` |
| POST | `/api/deliveries/<id>/confirm` | operator | adds `lat`, `lng`, `accuracy_m`, optional `photo` (`data:image/jpeg;base64,…`, ≤ 450 KB) and `override_reason`. Farther than `POD_GEOFENCE_M` (+ GPS accuracy, max 100 m) or with no location → 400 `field:"location"` unless `override_reason` (5+ chars) is given |
| GET | `/api/deliveries/<id>/proof/photo` | admin, the driver, the resident | JPEG |
| POST | `/api/deliveries/<id>/receipt` | the resident who filed it | `{response:"confirmed"\|"disputed", note}` (note required for disputes), once per delivery |
| GET | `/api/requests/<id>/tracking` | owner/admin | each delivery gains `stops_before`, `actual_volume_l`, `confirmed_by`, `proof` |
| GET | `/api/admin/heatmap?days=7\|30\|90\|365` | admin | `{points:[[lat,lng,weight]], localities:[{name,requests,litres}], count, days}` |
| GET | `/api/push/key` | anyone | `{enabled, public_key}` |
| POST | `/api/push/subscribe` | signed in | `PushSubscription.toJSON()` → 201 |
| POST | `/api/push/unsubscribe` | signed in | `{endpoint}` |
| POST | `/api/push/test` | signed in | `{sent}` |
| GET | `/sw.js` | anyone | service worker (scope `/`) |

## v3.1 additions — fake and duplicate requests

| Method | Path | Who | Body / query → answer |
|---|---|---|---|
| POST | `/api/requests` | resident | 409 `field:"limit"` (+ `open_requests`) when the account already has `MAX_OPEN_REQUESTS` open requests. A pin within `DUPLICATE_RADIUS_M` of another account's request from the last 24 h is saved with `duplicate_of` |
| POST | `/register` | anyone | 409 `field:"phone"` when the mobile number already has an account |
| POST | `/api/admin/requests/<id>/verify` | admin | `{verified: true\|false}` (default true) |
| POST | `/api/admin/requests/<id>/reject` | admin | `{reason}` → request `cancelled` with `reject_reason`; the resident is told. 409 once a tanker is assigned |
| GET | `/api/admin/requests`, `/api/requests/mine` | | requests gain `verified`, `duplicate_of` (admin only), `reject_reason` |
