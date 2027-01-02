# Iron Sight — Status

**Updated:** 2027-01-02

## Current state

Production live: Render backend + Vercel dashboard (`iron-sight-drab.vercel.app`). Relay ingest operational. Alpha development.

## Recently completed

### Operator access check (2027-01-02)

- `mission_auth.py`: one check for all 8 protected routes. Requests are refused if `MISSION_KEY` is not set.
- History Fixer, Origin Replay and `alert_relay.js` have no default keys. The tools are read-only without a key; the relay does not start without one.
- Tests: `test_mission_auth.py`, `test_no_leaked_secrets.py` (fails if a local `.env` secret is in a tracked file).

### Second wave keeps the origin of the early warning, and posts are saved (2027-01-02)

- Cause: the first wave ended the early warning, so a second wave more than 5 minutes later could not be Iran or Yemen. At 15:43, 276 towns showed as a Gaza salvo.
- `event_store.py`, `relay_ingest.py`: a warning counts for its towns for 20 minutes (`WARNING_MEMORY_S`), also after a restart. An all-clear removes the towns. In 1,973 channel posts, 96% of the missile posts on warned towns came within 20 minutes.
- `telegram_source.py`, `post_archive.py`, `mongo_manager.py`: original posts are saved in `telegram_posts` in the background and deleted after 1 year.
- `scripts/replay_posts.py`: replays a time range from MongoDB, the public channel or a file.
- Tests: `test_warning_memory.py`, `test_post_archive.py`.
- [ ] After the deploy: confirm `POST_ARCHIVE: N posts saved` in the Render log and run the replay script with MongoDB as the source.
- [ ] A lone alert with few towns near a large barrage can still get a wrong Gaza origin.

### Alert settings that tell the truth, and no blank app on Android (2027-01-02)

- Cause: with location refused, the setup wizard still said "Location: On" and offered "Near me", which then never alerted. The settings panel sent the old scope and radius to the push server and put them back on screen. On iPhone the notification button did nothing.
- `useAlertPreferences.js`, `AlertPreferencesWizard.jsx`, `AlertPreferencesPanel.jsx`: the real reason is shown, and the scope goes back to All alerts without location permission. The newest choice is the last one the server receives, and a failed update is shown with "Try again". iPhone shows the "Add to Home Screen" steps.
- `alertMatching.js`: "Near me" and "Exact location" also alert in the app while the position is not known.
- Cause of the blank app: Chrome on Android throws an error on `new Notification()`, and nothing caught errors, so one alert in the background removed the whole app.
- `alertNotification.js`: the notification goes through the service worker, with the same tag and the same words as the push, so the same alert shows one notification. A failure is only logged. The sound, the map and the list do not wait for it.
- `ErrorBoundary.jsx`, `ErrorNotices.jsx`, `App.jsx`, `main.jsx`: if one part breaks, the others stay and a strip under the header names it, with a RELOAD button. If everything breaks, the screen says that alerts are not being shown.
- A stopped alert list or map is tried again with every new list of alerts, so one odd event does not hide the next alerts. While the list is stopped, its place (on a phone, the open sheet) says "ALERT LIST STOPPED".
- `TacticalProvider.jsx`, `formatters.js`: an event with unreadable parts no longer stops the whole app, and an empty event is left out. History that cannot be merged is shown unmerged; if it cannot be drawn at all, the map shows the live events.
- `mapGeometry.js`, `mapZoomPresets.js`: a coordinate that is not a number is skipped and no longer stops the app. If the distance to an alert cannot be judged, the person is alerted.
- Tests: `alertSettings.test.jsx`, `pushSync.test.jsx`, `alertNotification.test.js`, `TacticalProvider.notification.test.jsx`, `ErrorBoundary.test.jsx`, `App.errorBoundary.test.jsx`, `alertMatching.test.js`, `mapGeometry.test.js`.
- [ ] Check on a real Android phone: an alert while the app is in the background, and a tap on the notification.
- [ ] Check on a real iPhone: Add to Home Screen, then turn notifications on.
- [ ] The push server has no order number for settings, so after a reload or a gateway timeout an old request can still be written last.
- [ ] The backend scope check does not alert for an event without usable coordinates.
- [ ] One event that breaks the map stops the whole map until the next list without that event, or a reload.

### Alert in words on the phone (2027-01-02)

- Cause: on a phone the sheet is fully hidden, so a live alert was only red shapes on the map. On a first visit the setup wizard covered the map during the alert.
- `LiveAlertLine.jsx`, `liveAlertLine.js`: while there is a live alert, a line at the bottom says type, number of towns and the event time with "min ago". A tap returns to live and opens the sheet. All types are named, most dangerous first. The line does not use the simulation flag: the backend can set it on a real alert when a simulated one merges with it.
- The line stays until there are no live alerts, also in history views. Without live data it says "NOT LIVE: LAST KNOWN STATE".
- `App.jsx`: the setup wizard waits until there are no live alerts and the sheet is closed. An open wizard is hidden and comes back at the same step. On a phone the cookie notice also waits. Settings opened on purpose stay open.
- `layout.css`: the map buttons and RETURN TO LIVE do not cover the line.
- Tests: `liveAlertLine.test.js`, `App.liveAlertLine.test.jsx`.
- [ ] The backend does not update the time of an event when the same alert comes back with more towns, so the time shown can be older than the last siren.
- [ ] Check the line on a real iPhone and Android phone (home indicator, large text).

### No live data warning and ghost alerts (2027-01-02)

- Cause: the dashboard showed "MONITORING AIRSPACE" and 0 / 0 / 0 also when it had no connection or no data. On connect the server did not send an empty alert list, so an ended alert could stay on the map after a reconnect.
- `liveFeed.js`, `useLiveFeed.js`: one "no live data" state: socket closed, health not OPERATIONAL, or no `health_status` for 15 s.
- `NoLiveDataBanner.jsx`, `Sidebar.jsx`, `App.jsx`: an orange strip under the header in every view, also on phones, with the time of the last good update. A dash replaces zero; real counts and alerts on the map stay as they are.
- `ws_manager.py`: on connect the server sends the alert list, also when it is empty, before the history. After a restart it sends no empty list until the first OPERATIONAL health message (`source_read`), so a restart does not clear real alerts.
- `telegram_source.py`: a first poll longer than 30 s no longer counts as unhealthy, which lost the restored alerts.
- `TacticalProvider.jsx`: the server list replaces the old list. A socket that is silent for 45 to 60 s is closed and opened again. Reconnect delays have a random part, and the server reuses the last alert list, so that many dashboards can reconnect together.
- Tests: `tests/test_ws_connect_sync.py`, `tests/test_telegram_source.py`, `liveFeed.test.js`, `App.liveFeed.test.jsx`.
- [ ] Relay mode has no restore at start: after a restart the list is only what the relay returns.

### All-clear by region and restart recovery (2027-01-02)

- Cause: one all-clear comes in several posts, one for each region. The backend ended an alert only if one post cleared all its towns, so cleared alerts stayed until the 20-minute timeout.
- `event_store.py`, `relay_ingest.py`: each all-clear removes its towns from every active alert; the alert ends with its last town. The log has a `PARTIAL_CLEAR` status.
- `cluster_utils.py`: an event keeps its origin while its area shrinks, and an ended alert no longer leaves its area on the map. History keeps all towns.
- `telegram_notifier.py`, `lifecycle.py`: one Kfar Kama ENDED message for each event, and a new ACTIVE message for a later alert.
- `telegram_source.py`: at start, the posts of the last 20 minutes are reloaded (`restore_window`), without notifications. Alerts that are already in history are skipped.
- Regression test: `tests/test_all_clear_regression.py` replays the real posts of 2027-01-02, 01:58 to 02:47.
- [ ] Alerts posted while the backend restarts appear on the map but send no notification.
- [ ] The red outline is one convex shape around all active towns, so it can cover cleared towns between them (Jerusalem at 02:43). Draw a tighter outline.
- [ ] 11 towns in `lamas_data.json` have the same position (31.5, 35.1), probably a placeholder. They pull the outline south. Find the real positions.
- [ ] Confirm that production runs the version after commit `b777e0b`, and check the next real all-clear on the map.

### The server said healthy when its source was not (2027-01-02)

- Cause: a relay timeout or an error during ingest sent no health message, a Telegram page without posts counted as "no alerts", and `GET /` always said OPERATIONAL.
- `main.py`: one health message after each poll, whatever happened. DEGRADED when the read, the ingest or the alert broadcast failed, and when no source is configured. A failed alert broadcast is repeated at the next poll.
- `telegram_source.py`: a page without any post is a failed fetch. The last post number and the restore after a start do not change. A second page (burst gap, older posts) that fails costs one poll. If it cannot be read twice in a row, the alerts in hand are shown and the posts on that page are skipped for good: an alert that is only there is not shown or restored. The server then reports DEGRADED until 20 minutes after the last skipped page, so dashboards say "No live data" while alerts may be missing.
- `relay_ingest.py`: one bad alert no longer loses the others. If one alert that is restored after a start cannot be processed, the list sent to dashboards does not contain it: an open dashboard that showed it loses it when a list with other alerts arrives. It is not tried again, because it can have ended meanwhile. The status is DEGRADED ("No live data") until that alert is 20 minutes old, also if it ended earlier. Until then an empty list is sent only when the alerts of a list sent after the restart have ended.
- `ws_manager.py`: `GET /` gives the real status (STARTING before the first poll), the source, and the time of the last good read. Always HTTP 200.
- Test: `tests/test_source_health.py`. Its Telegram pages are built for the parser, because the repository has no saved real page: a change in the real page format is not covered. Nothing was run against the real Telegram page, a real database, a dashboard in a browser or the hosting platform's health check.
- [ ] Not new, not fixed here: posts can still be skipped while the status is OPERATIONAL in three cases: posts older than 5 minutes after an outage are skipped; a gap is filled with only one extra page, so a very long gap can keep a hole; the restore after a restart stops after 15 pages.
- [ ] A dashboard that reconnects at the wrong moment after a restart can keep an ended alert until the first OPERATIONAL, under "No live data".
- [ ] After a restart with only ended alerts, OPERATIONAL goes out one poll (about 3 s) before the empty list.
- [ ] A live alert that cannot be processed gives DEGRADED for about 90 s. After that the status is OPERATIONAL, although that alert was never shown.
- [ ] Set the uptime monitor to check the body of `GET /` for `"status": "OPERATIONAL"`, not the HTTP status.

### Push notifications were lost without a trace (2027-01-02)

- Cause: all subscribers shared one VAPID claims dict, so only the first push host got a valid token. Messages had no TTL and no timeout, were sent one at a time inside the polling loop, and one unexpected error stopped all later sends.
- `push_manager.py`: new claims for each send, TTL 120 s, `Urgency: high`, and 10 sends at once in their own threads. Each wait for the push host has a 10 s limit, and the whole send has a 12 s limit. An error stays with its subscriber: a malformed stored subscription no longer stops the others, and a push host that never finishes its reply no longer holds up other phones. Only 404/410 removes a subscription.
- `main.py`: push runs in the background, so polling and Telegram do not wait for it. On Ctrl+C it gets 12 seconds to finish. A platform stop (SIGTERM) ends the process at once and skips this, as before.
- The newest state wins: a broadcast replaces the messages to send, it does not queue a copy. Each phone has one send at a time, and its next message is chosen when a slot is free. An ended event is not sent. New events go before updates of a known event.
- One push host gets at most 8 of the 10 slots, and 2 until it answers a send or after a timeout. It gets no new sends while 2 or more given-up sends still run (`PUSH_HOST_STUCK` in the log).
- Hosts that did not answer their last send share 4 slots, so many dead hosts do not hold up the others. From 50 given-up sends on, only hosts that answered before get sends (`PUSH_STUCK_LIMIT`).
- If the database does not return the subscribers in 5 seconds, the last good list is used. The first read after a start gets 30 seconds and is repeated 3 seconds after each failure while events are active.
- Log: one `PUSH_FANOUT` line per burst of sends (sent, failed, removed, duration). With a stuck host it comes only when its sends or the events end. Endpoints are not logged.
- Test: `tests/test_push_delivery.py`.
- [ ] After deploy, confirm a real push on two phone brands (different push hosts).
- [ ] After deploy, look in the log for `PUSH_SUB_SKIPPED`: these stored subscriptions are not served, because their address is not in the plain form that browsers give (for example another port than 443).
- [ ] Several push hosts that answer slowly (about 11 s) can delay the other phones by up to 2 minutes.
- [ ] A failed send (timeout, 429, 5xx) is tried again only when the alert next changes, not by a timer.
- [ ] A deploy during an alert can cut off pushes that are being sent (no SIGTERM handler).

### Missile event clustering: one barrage is one event (2027-01-02)

- Cause: the Telegram channel splits a barrage into many posts. The merge rule used area names that are not in the city data, needed equal guessed origins, and measured center to center.
- `cluster_utils.py`: missile alerts merge when their nearest towns are within 5 km and the pause is 5 minutes or less (`MISSILE_MERGE_GAP_KM`, `MISSILE_MERGE_WINDOW_S`). Origin does not block a merge. Area ties are deterministic.
- A merged event has one origin from all its towns. `event_store.py` remembers that an early warning was active, so Iran does not change to Lebanon or Gaza when the warning ends.
- `engine.py`: if the line misses the territory, the pin goes to the fixed point of the territory.
- Push and Telegram do not repeat a notification when a merged event changes its ID or is partly cleared.
- Regression test: `tests/test_barrage_regression.py` replays the real posts of 2027-01-02.
- [ ] Alert delay: the public Telegram page refreshes about once a minute (median 37 s, maximum 61 s on 2027-01-02).
- [ ] `AREAS_ADJACENCY` still has names that are not in the city data. Drones and the other categories therefore use the 5 km limit between neighboring areas.
- [ ] A lone alert with 1 to 3 towns can still get a wrong guessed origin.

### History time filter: exact window (2027-01-02)

- Cause: event `time` is stored as Jerusalem local time, but the filter compared it as text with a UTC time. "Last 1H" returned 3 hours in winter and 4 hours in summer, and date ranges were cut at the wrong hour.
- `mongo_manager.py`: each stored shape (no offset, `+02:00`, `+03:00`, UTC, with `T` or a space) is compared with limits written in the same shape. The clock change uses `zoneinfo`. Stored data is not changed.
- A date range means whole Jerusalem days, first and last day included.
- In the repeated autumn hour a time without an offset has two readings. The event is shown if either one is inside the window.
- Regression test: `tests/test_history_time_window.py`.
- [ ] No code creates an index on `time`. Check in Atlas whether one exists.

### CARTO watermark on maps: moved to Esri tiles (2027-01-02)

- Cause: CARTO basemaps now require an API key and return an "API KEY REQUIRED" tile with HTTP 200, so the tile check did not catch it.
- Telegram alert picture (`map_screenshot.py`): Esri dark base + place names + credit line. No key or environment variable. Zoom is limited to 16, because Esri serves a placeholder tile above it.
- `telegram_notifier.py`: if the map is not complete, the ACTIVE alert is sent as text (before, it was not sent). If only the place names fail, the picture has no names.
- history-fixer, origin-replay and simulator maps use the same Esri layers.
- [ ] Deploy to Render, then confirm the picture on the first real Kfar Kama alert (Esri access from the Render IP is not tested).
- [ ] Dashboard `MapViewer.jsx` uses Esri tiles without `maxNativeZoom={16}`; manual zoom above 16 gets the Esri placeholder tile.

### Lint, dead package and tests on every change (2027-01-02)

- Cause: `dashboard/eslint.config.js` had `languageOptions` twice, so the browser globals were lost and lint gave 211 false errors. No workflow ran the tests.
- `eslint.config.js`: one `languageOptions`; `motion` and `Icon` used only as JSX tags are no longer called unused. The 11 existing React findings are warnings in their 8 files only (baseline at the end of the file).
- Removed `pikud-haoref-api` from `dashboard/package.json` (not imported in the dashboard). `scripts/alert_relay.js` on the VPS still needs its own install of it.
- New `.github/workflows/ci.yml`: backend tests, dashboard tests and lint on pull requests and on push to `main`.
- `version-sync.yml`: the commit message is read from `env`, so a crafted message cannot run commands.
- Tests: `dashboard/scripts/lintConfig.test.js`, `dashboard/scripts/workflows.test.js`.
- Removed the last unused names in `App.jsx` and `Sidebar.jsx`; lint passes with 0 errors.

### Relay outage diagnosis + Telegram relay prototype (2026-11-11)

- VPS relay (`63.250.61.251`) `/health` OK but `/alerts` 500: HFC API returns 403 to the Kamatera IP. Same `alert_relay.js` from a home Israeli connection returns 200 — block is per-IP, not code.
- `backend/src/services/telegram_source.py`: reads the verified public channel `t.me/s/PikudHaOref_all` in-process and returns the same batch shape the relay did, so `ingest_relay_batch` is unchanged. No relay, Israeli IP or Telegram account needed. Enabled with `ALERT_SOURCE=telegram` (default `relay` keeps the old path); `TELEGRAM_ALERT_CHANNEL`, `TELEGRAM_POLL_SECONDS` (default 5). `main.py` relay/Telegram paths share `handle_batch`. Tests: `tests/test_telegram_source.py`.
- Parser validated on 580 posts: 6 alert kinds mapped (missiles, hostileAircraftIntrusion, terroristInfiltration, earthQuake, newsFlash early warning, clearance); 7,223 city mentions, 0 unmatched against the backend city map (comma-containing names rejoined, 5 spelling aliases).
- Clearances served once with `clearedCities`; cleared cities are dropped from active alerts so the backend does not re-detect them.
- `relay_ingest._handle_clearance` fix (affects the relay path too): compares standardized names on both sides (multi-word cities never matched before), and uses `clearedCities` exactly when given, so a partial all-clear no longer ends events for uncleared cities in the same area. Covered by `tests/test_telegram_ingest_e2e.py`.
- t.me/s throttling: 10 of 77 fetches timed out at a 3 s interval from a home IP; 8 of 8 OK at 5 s. A failed fetch skips one poll; health goes DEGRADED only after 30 s without a successful fetch.
- [ ] Deploy: set `ALERT_SOURCE=telegram` on Render, confirm `TELEGRAM_BASELINE` in logs and one real alert end to end (watch `TELEGRAM_POST ... delay=`), then retire the Kamatera VPS.

### Logo and brand kit (2026-11-06)

- New mark "Sweep Through": sniper-scope reticle drawn as a radar screen, red gradient sweep, red contact dots, fresh contact cut out of the sweep.
- Kit in `docs/brand/`: logo masters (main / small / 16 px micro cuts; colour, flat, reversed, black, white), horizontal + stacked lockups with outlined Outfit Bold wordmark, icon set (ico, svg, apple-touch, 192/512, maskable, webmanifest, head snippet), presentation board, usage guide (`docs/brand/README.md`), regeneration script (`docs/brand/source/build_final.py`).
- Concept sheets archived in `docs/brand/exploration/`; kit regenerates via `docs/brand/source/build_final.py` + `build_icons.py`.
- Deployed: dashboard favicon (ico + svg), apple-touch, PWA icons incl. maskable, Android notification badge (`badge-96.png`), header logo (`logo-mark.svg`, micro cut at ≤1024 px), splash logo; history-fixer favicon. Removed stock Vite `favicon.svg`/`icons.svg` and old raster `favicon.png`.
- `og-image.png` is now rendered on `prebuild` from `dashboard/scripts/assets/og-image.svg` (was a cover-crop of `icon-512.png`).

### Operator console (2026-06-08)

- `backend/src/api/history_operator.py`: shared history/replay HTTP routes; `ws_manager` delegates.
- `backend/operator_main.py`: slim API on :8081 (Mongo + history fixer routes only).
- `history-fixer`: **Audit** + **Pipeline Replay** tabs; origin-replay merged in.
- `scripts/run-operator.ps1`: one command starts operator API + Vite UI.

### Backend observability (worktree `.worktrees/observability`, branch `fix/observability-logs`)

- `observability.py`: RSS memory, HTTP timing middleware, structured log helpers.
- `main.py`: `RUNTIME`, `RELAY_POLL` heartbeat (~60s), `BROADCAST` cache hit/miss + bytes, `LIFECYCLE_PURGE` summary.
- `ws_manager.py`: `HISTORY_FETCH` rows/bytes/duration, `WS_CONNECT`/`WS_DISCONNECT`, HTTP middleware for `/api/*`.
- `LOG_LEVEL` and `POLL_HEARTBEAT_EVERY` env vars.
- Slim history API: `view=list` (default) for pagination; `GET /api/history/event` for full archive on select; WS `history_sync` uses slim rows.

### History pagination fix (2026-06-08)

- `mongo_manager.py`: `get_consolidated_history_page` / `get_history_page` with limit+1 `has_more`; consolidated queries exclude `newsFlash`.
- `GET /api/history?page=1` returns `{ items, has_more, next_offset }`; legacy array response unchanged without `page=1`.
- Dashboard: consumes page envelope; WS `history_sync` sets `historyHasMore` from server `has_more`.
- Fixes sidebar SHOW MORE hidden when API had newsFlash rows or WS sync cleared pagination state.

### History memory trim (2026-06-08)

- Dashboard always uses `view=list` for sidebar/timeframe fetches (was `view=full` for time filters → 17MB responses, RSS ~380MB).
- Slim list rows keep cluster centroids + trajectory origin pins for timeframe merge; full geometry only on card select.
- `selectArchive` dedupes in-flight detail fetches and caches by id; abort stale history list requests on filter change.
- Backend: 1000-row time-window cap applies only to `view=full` (operator tools).

### Progressive archive loading (2026-06-08)

- All Time: first fetch last 24h, 10 slim rows per page; SHOW MORE pages within window then extends +24h (up to 90d).
- Empty windows auto-advance until rows found or cap; fixed filters (1H/12H/24H/range) unchanged.

### Timeframe full fetch + map render budget (2026-06-08)

- Timeframe filters (1H/12H/24H/range): fetch all slim rows in window (100/page, cap 5000); no SHOW MORE.
- `mapRenderBudget.js`: timeframe = hulls only; multi-event suppress city dots/bounds at 80+ cities or 500+ total.

### EventStore review refactor (branch `refactor/event-store-review`, worktree `.worktrees/refactor-review`)

- `missile_origins.py`: shared `build_missile_origins` — live, merge, and archive paths use one pipeline.
- `lifecycle.py` / `relay_ingest.py`: `main.py` slimmed to poll loop + `maintain_lifecycle` + `ingest_relay_batch`.
- `event_store.py`: union-city clustering view for master assignment; `_rebuild_master` returns total; timeout sync via `_cluster_stub_ids`; full invalidate on stub mutations.
- `threat_processor.py`: `_process_per_city_markers`; missiles path uses centroid only (no discarded hull).
- `cluster_utils.py`: `QhullError` instead of bare except; removed `get_cluster_groups` alias.
- `mongo_manager.py`: single `_updated_lifecycle_op` for debounced vs full UPDATED writes.
- Tests: merge-cache invalidation on real `set_field`; 220 passed.

### OOM memory refactor (2026-06-08)

- `event_store.py`: stub+master in-memory model — one canonical analysis payload per cluster, per-relay city subsets on stubs.
- `main.py`: skip no-op relay updates (+0 cities); merge broadcast cache; `CLUSTER_TIMEOUT_SYNC` only on real city deltas.
- `threat_processor.py` / `cluster_utils.py`: coord-only hulls in live RAM; polygon hulls at broadcast/persist only.
- `mongo_manager.py`: debounce `UPDATED` lifecycle writes when city count unchanged within 30s.
- Tests: `test_event_store.py`, `test_log_event_dedup.py`.

### PWA WebSocket reconnect (2026-06-08)

- `wsReconnect.js`: first 3 reconnect waits stay at 3s each, then 6s → 12s → … (cap 60s).

### Calc/display split + review fixes (2026-06-08)

- `project_calc_entry` for calc-border APIs; `get_projected_origin` is display-only alias.
- `entry_by_origin` / history-fixer suggest-origin use calc entry; live trajectories store tactical display pin.
- `recalc_regional_trajectories.py`: non-dry-run writes require `--all`; optional `--origins` filter.
- Dashboard: origin filter auto-load cap 4 pages; stay on archive tab when filter clears selection.

### Archive normalize + dashboard verified display (2026-06-08)

- `archive_normalize.py`: `normalize_missile_archive` rebuilds unverified legacy rows (collapse multi-trajectory, unified cluster hull, tactical display pins); `dedupe_verified_missile_archive` for verified/manual rows (`--dedupe-verified`).
- `recalc_regional_trajectories.py`: uses normalize helpers; skips committed rows by default.
- `ws_manager.py`: verify commit stores single trajectory only.
- Dashboard: `trajectoriesForDisplay` in archive map — verified/manual rows render `trajectories[0]` only.
- Tests: `test_archive_normalize.py`, updated `test_recalc_regional_trajectories.py`.

### Tactical display pin (2026-06-08)

- `engine.py`: calc-border detection unchanged; display pin = first tactical silhouette crossing + 0.1° inset along full ray to `tac_max` (not deepest hit, not calc entry). Fixes Iraq/Iran gap (North Iran calc quad vs tactical silhouette). On-ray `tac_max` fallback before country-centroid. `calc_entry_coords` on trajectories; origin replay shows calc vs display markers.
- Dashboard: shared `buildOriginMarkerIcon`; origin marker anchored at pin center (trajectory line meets pin, not label gap).
- Tests: `test_origin_detection.py`, `test_ray_march.py` (display pin + fallback).

### Vectorized calc-border ray march (2026-06-08)

- `engine.py`: 0.1° ray grid + numpy batch point-in-polygon; `entry_inset` applies to all origins; removed binary-search march.

### Origin Replay dev tool (2026-06-02)

- Backend: `origin_replay.py` + `POST /api/origin/replay` (mission-key gated); engine helpers extracted for vector/projection trace.
- Live trajectories: `origin_coords` / `marker_coords` = tactical display pin via `project_origin_display`; calc entry in optional `calc_entry_coords`.
- History-fixer: `entry_by_origin` / `project-entry` use `project_calc_entry` (calc-border); verify commit stores operator pin.
- API: `POST /api/history/suggest-origin` returns `entry_by_origin`; `POST /api/history/project-entry` for label-only relabel.
- Archive recalc: `backend/scripts/recalc_regional_trajectories.py` — full normalize for unverified missiles; `--dedupe-verified` for history-fixer rows. See `src/utils/archive_normalize.py`.
- Standalone app: `origin-replay/` on `:5175` — archive picker, step navigator, Leaflet overlays per pipeline stage.
- Tests: `backend/tests/test_origin_replay.py`, `test_trajectory_utils.py`.

### Simulation outbound isolation (2026-06-01)

- Push and Telegram skip `is_simulation` via `outbound_policy.skip_outbound_event`; `_broadcast_multi_alert` filters push list.
- `main.py`: no lifecycle `log_event` for sim; health `upstream_source` is `SIMULATOR` for local relay or sim batches.
- Simulator: dev guard (`IRON_SIGHT_DEV` / `ENV=development`), bind `127.0.0.1`, `x-relay-auth` on `/relay`, localhost-only dispatch/UI.
- Docs: `backend/.env.example`, `backend/simulator/README.md`.

### Map motion sprites (2026-06-01)

- Sprites: `rocket.png`, `drone.png`, `anti-missile.png` (32px); interceptors at 20px. Splash: classic CSS radar sweep. Source: `sprites/sprite files/*.newt` → `node scripts/newt-to-png.mjs`.
- Centering: Leaflet `iconAnchor` + inline negative margins (do not zero margin on div icons); `.motion-sprite-wrap` flex; JS `rotate()` only on sprites.

## Previously completed

### Origin ML + history training (2026-06-01)

- Multi-origin disambiguation (`origin_ml.py`): when ≥2 candidates, score verified archive and collapse to one salvo card.
- Live merge: missile IDs with shared cities merge despite origin mismatch; ML runs on union.
- newsFlash archive: `newsflash_history` + `lifecycle_status` on lifecycle purge.
- history-fixer: ML scores panel, training queue filters, export verified JSON, `manual_origin` on verify.
- API: `POST /api/history/suggest-origin`, `GET /api/history/training-export`.
- Ops: removed false Iran salvo `134247350860000000` (טבריה / מצפה / כפר חיטים).
- Tests: 158 passed (`backend\.venv\Scripts\python.exe -m pytest tests/`).

### Tactical motion (2026-05-30)

- Missiles: `TacticalMotionLayer` intercept loop (arc-length speed).
- Drones: `TrackingDrone.jsx` restored (city-to-city legs); removed from unified motion layer.
- Fixes: single-city drone stutter, missile burst remount on live planKey update.
- Tests: 151 passed (`backend\.venv\Scripts\python.exe -m pytest tests/`).

### Telegram Kfar Kama (2026-05-30)

- ACTIVE (map PNG) / ENDED (text) via `telegram_notifier.py`; skips simulation.
- Dedup, lock serialization, stale-id revalidation, newsFlash supersede END hook.
- Env: `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, `KFAR_KAMA_ALERT_LAT`/`LNG`.

### Dashboard (2026-05-28)

- Theme: persisted light/dark, map tile switch, legal-page tokens.
- City boundaries: backend `city_id`/`boundary` in payloads; per-city strokes on map; live label cap.
- History: `/api/history` pagination (`limit`/`offset`), archive SHOW MORE, backfill script.
- Alert prefs: partitioned storage, debounced persist, LRU dedupe caps.
- Timeframe merge: 8 km centroid proximity; merged hull from city coords only.

### Infrastructure (shipped)

- Prod WS direct to Render; Vercel `/api` rewrite for REST; `PRERENDER=0` for fast CI builds.
- Push/SW boot: immediate register, `skipWaiting`, deferred `push_sw_pending`.
- Israel boundary cutout (Gaza/WB holes); mobile shell contract; SEO/compliance v1.2.
- Signal Flare scoped push shipped; review log in [REVIEW-STATUS-SIGNAL-FLARE.md](REVIEW-STATUS-SIGNAL-FLARE.md).

## Open / manual

- [ ] Trademark search for the new logo before wider use.

- [ ] Google Search Console — see [docs/GOOGLE_SEARCH_CONSOLE_SETUP.md](docs/GOOGLE_SEARCH_CONSOLE_SETUP.md)
- [ ] Socket sync audit — [.open_work/socket_sync_review.md](.open_work/socket_sync_review.md)
- [ ] Relay auth migration to server-side secrets — [.open_work/frontend_modularization.md](.open_work/frontend_modularization.md)

## Env quick ref

**Push:** `VAPID_PUBLIC_KEY`, `VAPID_PRIVATE_KEY`, `VAPID_CLAIMS_EMAIL`, `VITE_VAPID_PUBLIC_KEY` — generate via `npx web-push generate-vapid-keys`

**Backend venv:**

```powershell
cd backend
.\.venv\Scripts\pip install -r requirements.txt
.\.venv\Scripts\python.exe -m pytest tests/
```

**Fast dashboard build:** `$env:PRERENDER='0'; npm run build` (~10s)
