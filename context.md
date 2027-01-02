#include <.context/COMMUNICATION_PROTOCOL.md>
#include <.context/UI_DESIGN_SPEC.md>
#include <.context/MOBILE_SHELL_SPEC.md>

# Iron Sight — Context

Before changing communication (headers, endpoints, payloads), read [SCP](.context/COMMUNICATION_PROTOCOL.md). Before UI/theme/component work, read [UI Design Spec](.context/UI_DESIGN_SPEC.md). Before mobile shell, boot, or PWA changes, read [Mobile Shell Spec](.context/MOBILE_SHELL_SPEC.md). Track UX audits in [REVIEW-STATUS.md](REVIEW-STATUS.md).

## Purpose

Real-time tactical intelligence for the Israeli theater. Ingests Pikud HaOref alerts, clusters and vectorizes threats, and renders them on a strategic map dashboard.

## Core logic (TACTICAL-CORE-v1.2)

- Regional adjacency merge: same-region on 1 shared city; cross-region needs 50% city intersection.
- One trajectory per origin group (Lebanon, Gaza, etc.).
- Origin = country label (`trajectory.origin`) plus display pin on the tactical country silhouette. `origin_coords` and `marker_coords` are always the same (pin, line start, stored geometry). Classification and replay calc step use **calc** borders (`calculation_borders.json`); display pin ray-marches into **tactical** polygons (`countries.geojson`) with country-centroid fallback when the ray misses the silhouette.

| API / field | Coords |
|-------------|--------|
| `entry_by_origin`, `project-entry`, `project_calc_entry` | Calc-border entry |
| Live `origin_coords` / `marker_coords` | Tactical display pin |
| `calc_entry_coords` (optional on trajectory) | Calc-border entry for replay/debug |
| History-fixer verify commit | Operator-chosen pin (typically calc entry from suggest-origin) |

- Origin projection via regression from cluster cities; depth calibration: Gaza/Lebanon 0.5, Iran 16.0, Yemen 20.0. Trajectory entry: calc-border ray-march along oriented PCA, then ~0.1° inset inside calc polygon. Display pin: first **tactical silhouette** crossing on the full ray (to `tac_max` 42° Iran / 50° Yemen) plus 0.1° inset—never calc entry coords. Fallback: on-ray point at `tac_max` if inside silhouette, else country-centroid. Optional `calc_entry_coords` on trajectory for replay/debug.
- ID-driven lifecycle: `EventStore` (stub per relay ID + one master analysis per cluster); master assignment clusters on union cities; 10s end grace; 20 min inactivity timeout (`lifecycle.maintain_lifecycle`). Relay ingest in `relay_ingest.ingest_relay_batch`; clearance without `alert_id` ends all live events when `CLEARANCE_BROADCAST_ALL_WHEN_UNKNOWN_ID`. Duplicate relay ticks (+0 cities) skip reprocess, broadcast, DB `UPDATED`, and cluster timeout extension.
- Missile origin pipeline: `missile_origins.build_missile_origins` shared by `threat_processor`, `cluster_utils` merge, and `archive_normalize`.
- Live RAM uses coord-based hulls; polygon hulls built only for WebSocket broadcast and DB persist.
- Strategic origins (Iran/Yemen) gated by warning-shaped `newsFlash` (`data` or `cities` present): an active one, or one that named a town of the alert in the last 20 minutes (`WARNING_MEMORY_S`, `EventStore.was_warned`). An all-clear removes its towns from this memory.
- Telegram mode saves each original post in `telegram_posts` (background task, deleted after 1 year). `backend/scripts/replay_posts.py` replays a time range.
- When **≥2** geometric origin candidates exist, `origin_ml.resolve_origin_ml` picks the winner from **verified** `salvo_history` / `drone_history` (labels: `verified`, `manual_origin`, `trajectories[0].origin`).
- newsFlash persisted to `newsflash_history` with `lifecycle_status` (`ended` / `superseded` / `cleared`); excluded from origin ML.
- newsFlash ghosts superseded by overlapping confirmed missile alerts.

## Operator access

- `MISSION_KEY` (backend) must be set. `src/api/mission_auth.py` refuses all protected history routes if it is missing or if `X-Mission-Key` does not match.
- No secret has a default value in the code. `tests/test_no_leaked_secrets.py` compares local `.env` secrets with the tracked files.

## Architecture

| Layer | Stack | Notes |
|-------|-------|-------|
| Backend | Python 3.12, `backend/src/` | Core engine, REST/WS API, MongoDB persistence |
| Dashboard | Vite + React, `dashboard/` | Leaflet map, glassmorphic UI, PWA |
| Operator console | `history-fixer/` + `backend/operator_main.py` | Archive audit + pipeline replay; API :8081, UI :5174; `scripts/run-operator.ps1` |
| Origin Replay | `origin-replay/` (deprecated standalone) | Merged into history-fixer **Pipeline Replay** tab |
| Database | MongoDB Atlas (M0) | Threat archives + `event_logs` lifecycle |
| Deploy | Render (API) / Vercel (UI) / Kamatera (relay) | Prod WS: `wss://iron-sight-hjwf.onrender.com/ws`; REST via Vercel `/api` rewrite |
| Relay | Node.js scout (`63.250.61.251`) | GET `/alerts` + `x-relay-auth`; sole uplink. HFC API 403s this IP since 2026-11-11. Replacement: `ALERT_SOURCE=telegram` reads `t.me/s/PikudHaOref_all` inside the backend (`services/telegram_source.py`); keep the VPS until verified on Render |

### Backend modules

- `src/core/` — `event_store.py` (stub+master), `lifecycle.py`, `relay_ingest.py`, `missile_origins.py`, clustering/PCA, multi-threat processing; `origin_replay.py` for dev step-through trace.
- `src/api/` — WebSocket sync (`source_read`: no empty alert list before the first good read after a start; `GET /` gives the real source health, always HTTP 200), REST history/cities, push routes; `history_operator.py` shared routes; `operator_main.py` slim server for archive tools.
- Source health (`main.py`): one `health_status` after each poll, after ingest and broadcast. `DEGRADED` when the read, the ingest or the alert broadcast failed, or when no source is configured. See Communication Protocol, section 5.
- `src/utils/` — trajectory helpers, `archive_normalize.py` (legacy missile archive rebuild).
- Geodata — `tactical_borders.json` (visuals), `calculation_borders.json` (logic), `cities.json` / `polygons.json` (city boundaries).
- Push delivery (`push_manager.py`): runs in the background, so polling does not wait for it. Up to 10 sends at once, TTL 120 s, `Urgency: high`, limits of 10 s for each wait and 12 s for the whole send. The newest state wins: a broadcast replaces the messages to send, and each phone has one send at a time, chosen when a slot is free (new events first, ended events never). One push host gets at most 8 of 10 slots, 2 until it answers a send or after a timeout, and no new sends while 2 or more given-up sends still run. Hosts without an answer to their last send share 4 slots, and 2 of these are kept for them. From 50 given-up sends on, only hosts that answered before get sends. If the subscriber read fails or takes over 5 s, the last good list is used; the first read after a start gets 30 s and is repeated 3 s after each failure while events are active. An endpoint must be a plain `https://` address on port 443; a malformed stored subscription is skipped. Only 404/410 removes a subscription. Pushes in progress get 12 s to finish on Ctrl+C; a platform stop (SIGTERM) skips this. One `PUSH_FANOUT` log line per burst of sends, when the sends or the events end; logs show the push host, never the endpoint.

### Dashboard highlights

- Routes: `/`, `/about`, `/accessibility`, `/privacy`, `/terms` (legal pages prerendered; `/` is client-only).
- SEO: `seoConfig.js`, `SEO.jsx`, `VITE_SITE_URL`, build-time sitemap; cookie banner on map route.
- Map: Leaflet, origin corridors, country silhouettes (`countries.json`), city boundary strokes, `TacticalMotionLayer` (missiles + interceptors), `TrackingDrone` (drones), `UserLocationMarker` (blue dot when geo granted). Motion sprites: inbound `rocket.png`, interceptors `anti-missile.png`, drones `drone.png`; PNG top = forward for rotatable units; `screenBearingBetween` + `motionSpriteTransformCss`; center via Leaflet `iconAnchor` + wrap flex; optional `SPRITE_HEADING_OFFSET_DEG` in `trajectoryPaths.js`.
- Mobile shell: fixed bottom sheet, motion-value drag, 45px header — see Mobile Shell Spec.
- Alert prefs: scoped push (all/radius/exact), partitioned localStorage/sessionStorage, optional Telegram Kfar Kama alerts.
- Alert scope without a known position: the dashboard (`matchesAlertScope`) alerts for everything and asks the push server for all alerts until a position is known. The backend (`alert_matching.py`) returns no match for radius/exact without a position.
- Coordinates that are not numbers are skipped (`readEventPoints` in `mapGeometry.js`). If the distance to an event cannot be judged (no usable coordinates, or some unreadable), a radius/exact scope alerts. The backend returns no match, or fails, in that case.
- In-page alert notification (tab hidden): `showAlertNotification` goes through the service worker, because Chrome for Android throws on `new Notification()`. It has the same tag, options and words as the push (`sw.js`, `format_push_body`), so a person with push on gets one notification per alert. It never throws and is never awaited.
- A render error is kept inside one part by `ErrorBoundary`. One is around each part in `App.jsx`, one around the dashboard (below `TacticalProvider`, so the connection and the sound go on) and the outermost in `main.jsx`. They offer a reload and never reload by themselves. The alert list, the map and the live alert line are tried again once for each new list of alerts (`resetKeys`), so one odd event does not hide the next alerts.
- Simulation (`is_simulation`): dashboard WebSocket only; no Web Push, Telegram, salvo persist, or `event_logs` lifecycle writes. Local relay: `backend/simulator/` on `127.0.0.1:8081` with `IRON_SIGHT_DEV=1` and matching `RELAY_AUTH_KEY`.

## Frontend module map

| Path | Role |
|------|------|
| `context/TacticalProvider.jsx` | Global state, WS lifecycle, audio |
| `utils/liveFeed.js`, `hooks/useLiveFeed.js` | Live / connecting / no-live-data state; time limits (15 s health, 45 to 60 s silent socket) |
| `utils/constants.js` | Env, WS URLs, colors, geodata |
| `utils/alertNotification.js` | System notification for a live alert while the tab is hidden |
| `components/ErrorBoundary/` | `ErrorBoundary` and what it shows: whole app stopped, map stopped, strip that names the stopped parts |
| `components/Map/MapViewer.jsx` | Leaflet container |
| `components/Map/ThreatOverlay.jsx` | Clusters, trajectories, boundaries |
| `components/Map/TacticalMotionLayer.jsx` | Missile intercept animation |
| `components/Map/TrackingDrone.jsx` | Drone waypoint patrol |
| `components/Sidebar/Sidebar.jsx` | Live/History/Sandbox drawer |
| `styles/layout.css` | Shell geometry (≥1025px desktop, ≤1024px mobile) |
| `App.css` | Component visuals |
| `styles/animations.css` | Keyframes |

## Key docs

- Brand / logo kit and usage rules: [docs/brand/README.md](docs/brand/README.md)

- Deploy: [.milestone/backend_render_vercel_deploy.md](.milestone/backend_render_vercel_deploy.md)
- Push/SW: [.milestone/dashboard_push_sw_deploy.md](.milestone/dashboard_push_sw_deploy.md)
- Signal Flare review: [REVIEW-STATUS-SIGNAL-FLARE.md](REVIEW-STATUS-SIGNAL-FLARE.md)
- SEO handoff: [docs/TOURNAMENT_HANDOFF_SEO_AND_UI.md](docs/TOURNAMENT_HANDOFF_SEO_AND_UI.md)
- Search Console setup: [docs/GOOGLE_SEARCH_CONSOLE_SETUP.md](docs/GOOGLE_SEARCH_CONSOLE_SETUP.md)
