# IRON SIGHT — Mobile Shell & Boot UX Contract

**Status:** Active (2026-05-17)  
**Authority:** Read this before changing mobile layout, bottom sheet, header, or boot/splash behavior.  
**Audit checklist:** [`REVIEW-STATUS.md`](../REVIEW-STATUS.md)

---

## Purpose

Documents **intentional** mobile/dashboard UX decisions so bug fixes do not reintroduce regressions (e.g. tabs in peek, clock inside header row, `animate={{ y }}` fighting drag, viewport-based collapse math).

---

## Breakpoints & constants

| Constant | Value | File |
|----------|-------|------|
| `MOBILE_LAYOUT_BREAKPOINT` | `1024` | `dashboard/src/utils/constants.js` |
| `MOBILE_SIDEBAR_HEIGHT_RATIO` | `0.6` | same |
| `MOBILE_SIDEBAR_PEEK_PX` | `44` (not used) | same |
| CSS `--mobile-sheet-peek` | Always `0px` | `layout.css`, `Sidebar.jsx` |
| CSS `--live-alert-line-h` | Measured height of the live alert line; `0px` without a live alert | `layout.css`, `LiveAlertLine.jsx` |

**Do not** use a separate `768px` breakpoint for shell behavior without unifying JS + CSS (see `REVIEW-STATUS.md` → `breakpoint-1024-768`).

---

## Mobile bottom sheet (≤1024px)

### Collapsed — fully hidden

- **Visible when collapsed:** nothing of the sheet. No pill, no peek (`0px`), **no** LIVE | HISTORY tabs.
- **Ways in:** the arrow button `.sidebar-expand-btn` (bottom left, `App.jsx`), and during an alert the live alert line.
- **Ways out:** drag the tab row down, or tap the map.
- **Do not** show tabs in collapsed state.

### Live alert line

- `LiveAlertLine.jsx`: while there is at least one live event, a button at the bottom edge says type, number of towns and the event time. Words: `utils/liveAlertLine.js`. Example: `GAZA SALVO`, `3 towns | 13:57 (3 min ago)`.
- It goes away **only** when the list of live events is empty. Not on a timer, not when data is stale, not in archive/timeframe, not when the sheet is open, not because one event is odd (then it says `ALERT`).
- **Several alerts:** every type is named, most dangerous first, and long text wraps; do not shorten it. Towns are counted once over all alerts. Only the newest event time is shown.
- **Time:** the event `time`, in Israel time, as on the card in the sheet. **Do not** write "started", "first" or "latest": the server sets this time to the newest alert when alerts merge, and keeps the old time when the same alert comes back with more towns.
- **Minutes:** only a helper. They are left out when the phone clock must be wrong (event more than 1 minute in the future or more than 3 hours old).
- **Simulation:** the line does not use `is_simulation`. The backend can set it on a real alert when a simulated one merges with it, and a real alert must never read like an exercise.
- **No live data:** the line stays and adds `NOT LIVE: LAST KNOWN STATE`.
- **Tap:** opens the sheet on the LIVE tab. In archive/timeframe it first returns to live, so map, counters and list show the same alert.
- **Nothing covers it:** its measured height is `--live-alert-line-h`; the arrow button, high contrast, CENTER, map controls, RETURN TO LIVE and the sheet content move up by it. New fixed items at the bottom must use it too.

### What waits during an alert

- **Cookie notice:** on a phone it is not shown while the line is shown; it comes after. Nothing is loaded before Accept. Desktop shows it at once.
- **Setup wizard:** does not open while a live event exists (also on desktop), and on a phone not while the sheet is open. If it is already open it is hidden, and comes back at the same step.
- **Settings** that the user opened stay open and end above the line. A tap on the line hides them until the sheet is closed; typed values are kept, and Escape does not close them while hidden.

### DOM order (sidebar)

1. `.sidebar-tabs` — also the drag handle  
2. `.tab-content`

### Position & collapse math

- Sheet: `position: fixed; bottom: 0; left: 0; right: 0` (viewport-bottom flush, not only `main-content`).
- **Collapsed offset:** `collapsedY` = measured sidebar height, via `ResizeObserver`.  
  **Do not** use `window.innerHeight * MOBILE_SIDEBAR_HEIGHT_RATIO - PEEK` alone (the measured height can differ).
- **Runtime CSS var:** `--mobile-sheet-peek` is set to `0px`; the return-live bar uses it.

### Drag (Framer Motion)

- `drag={isMobile ? 'y' : false}` — no drag on desktop.
- `dragListener={false}` — drag starts from `.sidebar-tabs` via `useDragControls().start(e)`.
- **Position:** `useMotionValue` + `style={{ y: sheetY }}`. Animate with `animate(sheetY, target)` on state change.
- **Do not** use `animate={{ y: … }}` on the same axis as drag — it fights the gesture and prevents pulling down.
- Snap on `onDragEnd`: offset/velocity thresholds; else snap by `sheetY.get() < collapsedY * 0.5`.
- **Tab change does not expand sheet** — `handleTabChange` only sets `activeTab` (no `setIsSidebarExpanded(true)`).

### Sheet edges

- Sidebar `padding-bottom: 0`; only `.tab-content` has bottom padding, equal to `--live-alert-line-h`.
- Sheet `border-top` separates map from panel; avoid extra bottom padding on `.sidebar`.

### Desktop sidebar

- Full height, no Y drag, `sheetY` stays `0`.

---

## Mobile header (≤1024px)

### Single-row chrome

- `.header-bar`: **45px** fixed height, `flex-wrap: nowrap`. Logo + status sizes unchanged (do not shrink/grow to “fill” extra space).
- **Do not** put clock in header flex flow (no second row, no `flex: 1 1 100%` on clock).

### Tactical clock

- `position: absolute; top: 100%; left: …; margin-top: 6px` relative to `.premium-header`.
- Sits **below** the 45px bar, overlaying the map — **not** inside the bar.
- Chip chrome matches `.archive-watermark` (dark glass, 4px radius, blur); colors stay `--text-sub`. Single line: `date | time`, 11px (`layout.css` mobile block). Desktop remains 16px (`layout.css` `@media (min-width: 1025px)`).

### No live data strip

- `.no-data-banner` is in `.premium-header`, under the 45px bar: two short lines, full width, visible with the sheet collapsed or open and in archive/timeframe.
- It pushes the clock and the map down and does not cover the map. The bottom edge stays free.

### Part of the app stopped

- `PartsStoppedBanner` (same look, with a RELOAD button) is the last child of `.premium-header`, under the no live data strip if both show. The header grows and the clock moves down with it. Nothing is added at the bottom edge, so the live alert line stays free.

### Desktop header (≥1025px)

- Clock in `.header-bar` between logo and status; `flex: 1` centered. See `layout.css` desktop block.

---

## Boot & splash

- Shell (header, map, sidebar) mounts only when `isReady` (`App.jsx`).
- WebSocket mount effect deps: **`[connect]` only** — not `isReady` (avoids reconnect flash).
- `history_sync`: `setIsReady(true)` immediately — no artificial 1500ms delay.
- Splash exit: opacity only, ~0.45s — no `scale` zoom.

---

## Map motion

- `fitBounds` duration `0.8`, `flyTo` `0.6` (`MapViewer.jsx` `MapController`).
- Skip refit when bounds key unchanged; `resize`/`orientationchange` → `invalidateSize` + refit.

---

## PWA

- Manifest `background_color` / `theme_color`: `#0a0a0c` (`vite.config.js`).
- `orientation: "any"`.
- `index.html` `theme-color` matches.

---

## Fonts

- **No** `@import` in `layout.css`.
- Preconnect + preload + stylesheet in `index.html` (Outfit + JetBrains Mono).

---

## Return to live (mobile archive/timeframe)

- Header button hidden ≤1024px; fixed `.sidebar-return-live` bar at the bottom, above the live alert line if there is one.
- `bottom: calc(var(--mobile-sheet-peek) + max(env(safe-area-inset-bottom), var(--live-alert-line-h)) + 8px)`.

---

## Files to touch together

| Concern | Primary files |
|---------|----------------|
| Sheet peek / drag | `Sidebar.jsx`, `layout.css` (mobile block), `constants.js` |
| Live alert line | `LiveAlertLine.jsx`, `LiveAlertLine.css`, `liveAlertLine.js`, `layout.css` (mobile block), `App.jsx` |
| Header / clock | `layout.css` (shell), `App.css` (clock typography), `App.jsx` |
| Boot / WS | `TacticalProvider.jsx`, `App.jsx` |
| PWA colors | `vite.config.js`, `index.html` |
| Map timing | `MapViewer.jsx` |

---

## Anti-patterns (regression list)

1. Showing tabs while collapsed  
2. Measuring peek with `window.innerHeight * 0.78`  
3. `animate={{ y }}` + drag on same element  
4. Clock as second row in mobile header  
5. `padding-bottom` on whole sidebar pushing peek off bottom  
6. Full-width “handle bar” gradient (the collapsed sheet shows no handle)  
7. Auto-expand sidebar on tab switch  
8. Re-adding `isReady` to WebSocket effect deps  
