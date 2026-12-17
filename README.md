# AquaPriority — Emergency Water Tanker Dispatch for Mangaluru

AquaPriority lets residents report water shortages, ranks them by urgency,
assigns municipal tankers, routes them over real roads, and lets everyone
follow the tanker live on a map.

| Resident | Operator (tanker driver, phone-friendly) | Admin (municipality) |
|---|---|---|
| Report a shortage with an exact map pin (search, GPS or tap) | See assigned deliveries on a map with the truck route | Live city map: requests coloured by priority, tankers, routes |
| See priority rank and status | One-tap turn-by-turn navigation (Google Maps) | Ranked board (max-heap) and FIFO intake queue |
| Live tanker position and ETA | Share live GPS while delivering | Auto-allocation (best-fit + nearest tanker) or manual |
| SMS updates (optional) | Recalculate route from current position | Fleet, operator accounts, locality positions |
| | Confirm delivered volume | Delivery monitor, audit trail, history search, CSV export |

---

## Deploy to Vercel (production)

1. **Push this repo to GitHub.**
2. **Create the project:** go to [vercel.com/new](https://vercel.com/new) and import the repo.
   No build settings are needed: `pyproject.toml` points Vercel at `wsgi:app`.
3. **Add a database:** in the Vercel project, open **Storage → Marketplace → Neon (Postgres)** and connect it.
   This sets `DATABASE_URL` automatically. Tables are created on first request.
4. **Set environment variables** (Project → Settings → Environment Variables):

   | Variable | Required? | Value |
   |---|---|---|
   | `SECRET_KEY` | **Yes** | 48+ random chars: `python -c "import secrets;print(secrets.token_urlsafe(48))"` |
   | `DATABASE_URL` | **Yes** | Set by the Neon integration (or paste any Postgres URL) |
   | `ADMIN_USERNAME` / `ADMIN_PASSWORD` | **Yes** (first deploy) | Your admin login, created on first start |
   | `TOMTOM_API_KEY` | Strongly recommended | Truck routing with live traffic, ETA, address search. Free: [developer.tomtom.com](https://developer.tomtom.com) |
   | `ORS_API_KEY` | Optional | Second truck-routing provider. Free: [account.heigit.org](https://account.heigit.org) |
   | `VAPID_PUBLIC_KEY` / `VAPID_PRIVATE_KEY` / `VAPID_SUBJECT` | Recommended | Free browser push notifications. Generate with `python scripts/generate_vapid_keys.py`; the subject is `mailto:` plus your email |
   | `POD_GEOFENCE_M` | Optional | How close (metres) a driver must be to confirm without giving a reason. Default 150 |
   | `MAX_OPEN_REQUESTS` | Optional | Open requests one resident account may have at once. Default 1; 0 = no limit |
   | `DUPLICATE_RADIUS_M` | Optional | Two accounts asking within this many metres in 24 h are flagged as a possible duplicate. Default 40 |
   | `REQUIRE_VERIFICATION` | Optional | `true` = auto-allocate only serves requests an admin has verified. Default `false` |
   | `TRIP_RADIUS_KM` / `TRIP_MAX_STOPS` | Optional | Shared loads: how far apart homes on one trip may be (default 2 km) and how many stops (default 5) |
   | `CONTACT_EMAIL` | Recommended | Your email, required by OpenStreetMap's Nominatim usage policy |
   | `DEPOT_LAT` / `DEPOT_LNG` / `DEPOT_NAME` | Recommended | Where your tankers are based |
   | `TWILIO_ACCOUNT_SID` / `TWILIO_AUTH_TOKEN` / `TWILIO_FROM_NUMBER` | Optional | SMS alerts to residents |
   | `MAP_TILE_URL` | Optional | Use a tile provider (e.g. MapTiler) once traffic grows |

   All variables are documented in [`.env.example`](.env.example).
5. **Deploy.** Sign in with your admin account, then:
   - add operator (driver) accounts under **Tanker operators**
   - add tankers with **+ Add tanker** and assign each one an operator
   - check the locality positions on the **Live map** (use *Correct a location* to move any)

Demo accounts and demo tankers are **never** created in production (`SEED_DEMO_DATA` is off on Vercel).

### API keys: what each one does

| Service | Key needed? | Used for | Without it |
|---|---|---|---|
| **OpenStreetMap tiles** | No | Map background | — (fine for low traffic; switch `MAP_TILE_URL` to MapTiler/Stadia for heavy use) |
| **OpenRouteService** | Free key | Truck-specific optimal route, distance, ETA, address search | Falls back to OSRM, then to a straight-line estimate |
| **OSRM public server** | No | Car route fallback | Disable with `USE_PUBLIC_OSRM=false` for strict production; it is a fair-use demo server |
| **Nominatim** | No (needs `CONTACT_EMAIL`) | Address search fallback | — |
| **TomTom** | Free key | Truck route with live traffic, ETA, address search (tried first) | Falls back to OpenRouteService, then OSRM, then an estimate |
| **Web Push (VAPID)** | Free, you generate it | Notifications on phones and computers: tanker assigned, left, delivered; new jobs for drivers; disputes for admins | No push; the "alerts" bell stays hidden |
| **Twilio** | Paid account | SMS: tanker assigned / dispatched with ETA / delivered | No SMS; everything else works |
| **Neon Postgres** | Free tier | The database | App refuses to start in production |

Keys stay on the server: the browser only talks to this app, which calls the map services.

### Check every service with your real keys

```bash
python scripts/smoke_test.py                                  # Postgres, ORS, OSRM, Nominatim, tiles, Twilio
python scripts/smoke_test.py https://your-app.vercel.app      # + the deployed site (HTTPS headers, DB, no demo logins)
SMOKE_SMS_TO=+9198xxxxxxxx python scripts/smoke_test.py       # + send one real test SMS
```
Each line prints PASS, FAIL (with the reason) or SKIP (key not set).

---

## Run locally

```bash
git clone https://github.com/ashercreativeswork-rgb/pbl.git && cd pbl
pip install -r requirements.txt
python run.py                       # http://127.0.0.1:5000
```

Locally the app uses a SQLite file (`aqua.db`) and creates demo accounts
(password `demo1234`): `resident-demo`, `operator-demo`, `admin-demo`.
Copy `.env.example` to `.env` to add your ORS key and test real routing.

Tests: `pip install -r requirements-dev.txt && pytest`. CI runs the full suite on both
SQLite and Postgres 16 on every push (`.github/workflows/ci.yml`).

---

## How it works

```
Resident submits (map pin) ─► FIFO intake queue ─► severity + wait time ─► max-heap priority
                                                                             │
Admin: Auto-allocate ◄───────────────────────────────────────────────────────┘
   trip planner: most urgent request first, nearby smaller ones share its tanker
   (best-fit tanker; stops ordered by nearest neighbour + 2-opt)
   ─► road route for each leg (TomTom truck ▸ OpenRouteService HGV ▸ OSRM ▸ estimate)
   ─► deliveries saved with route line, km, ETA ─► push / SMS to resident and driver
Operator: Leave depot (whole trip) ─► phone shares GPS every 15 s ─► On the way
   ─► Confirm litres + GPS geofence check + optional photo (proof of delivery)
Resident: "I received it" / "Something's wrong" ─► disputes flagged to admins
Resident/Admin maps poll every 20 s: tanker position, remaining km, ETA
Admin: shortage heatmap (7 / 30 / 90 / 365 days) with hotspot list
Audit trail (linked list) · history search (AVL BST) · CSV report
```

Priority score = `0.5 × severity + 0.3 × hours waiting + 0.2 × locality population / 1000`.
Severity (0–10) = days without water (45%), storage left (35%), vulnerability (20%).
Waiting time is recomputed every time the board is viewed, so older requests climb.

## DSA table (structure → purpose → complexity)

| # | Structure | Module | Purpose in AquaPriority | Key Complexity |
|---|---|---|---|---|
| 1 | **Hash Map** | `algorithms/hash_store.py` | O(1) request lookup by ID & locality | put/get/remove O(1) avg |
| 2 | **FIFO Queue** | `algorithms/intake_queue.py` | Fair arrival-order intake | enqueue/dequeue/peek O(1) |
| 3 | **Max Heap** | `algorithms/priority_heap.py` | Dynamic emergency triage ranking | insert/extract/update O(log N) |
| 4 | **Greedy Allocator** | `algorithms/allocation.py` | Best-fit decreasing tanker assignment | O(M log M + N·M) |
| 5 | **Road Graph + Dijkstra** | `algorithms/road_graph.py` | Shortest depot→locality route (25 nodes, 40 edges) | O((V+E) log V) |
| 6 | **Linked List** | `algorithms/audit_list.py` | Append-only audit trail | append O(1) |
| 7 | **AVL BST** | `algorithms/history_bst.py` | Timestamp-indexed history search | insert/search O(log K) worst, range O(log K + R) |

Priority ages automatically: `wait_hours` is recomputed from each request's
submission time whenever the board is shown, so a long-waiting request climbs.

Run `pytest tests/ -v` (tests use a throwaway database, never your `aqua.db`) to verify the two worked examples from the presentation:
- Priority scores: **B=18.7 → A=13.7 → C=10.4** (extract order B→A→C)
- Greedy allocation: **10k→B(9,000), 6k→A(5,000), 3k→C(3,000)** → **2,000 L unused**

---

## Project structure

```
wsgi.py               Vercel / gunicorn entrypoint
app/__init__.py       app factory, security headers, one-time DB init
app/config.py         all settings from environment variables
app/db.py             one DB API over SQLite (local) and Postgres (production)
app/services/         routing.py · geocoding.py · notify.py (SMS)
app/routes_*.py       resident · operator · admin · maps/tracking endpoints
algorithms/           the 7 data structures (pure Python, unit-tested)
static/js/maps.js     shared Leaflet map helpers
schema.sql            tables (SQLite syntax, auto-translated for Postgres)
```

## Notes and limits

- **Locality centres are approximate.** Requests use the resident's exact pin; the locality centre is only a fallback. Admins can move them on the map.
- **Live GPS needs the operator's browser open** (keep the operator page open during a delivery). Browsers only share location over HTTPS, which Vercel provides.
- **Greedy allocation is not globally optimal** (bin-packing is NP-hard). One tanker per request per run; run auto-allocate again to cover a partial remainder.
- **Single-trip routing:** each delivery is depot/tanker → one destination. Multi-stop trips (one tanker serving several homes) would use the ORS optimisation API with the same key.

## Team & credits

| Track | Owner | Branch |
|---|---|---|
| **W1 — Core & Auth** | **Mayank R Chavhan** | `feat/w1-core` |
| **W2 — Algorithms (DSA)** | **Suhan Roy Lewis** | `feat/w2-algorithms` |
| **W3 — Resident + Operator** | **Mayur D R** | `feat/w3-portals` |
| **W4 — Admin + Docs** | **Deon Joshua Fernandes** | `feat/w4-admin` |

**Concept & coordination:** **Asher Pinto**  
**Faculty guide:** **Dr. Anisha Prima Rodrigues**  
**Department of ICBS, St Joseph Engineering College, Mangaluru**

---

## License

Course project, no licence granted for external use.
