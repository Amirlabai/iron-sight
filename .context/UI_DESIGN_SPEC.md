# IRON SIGHT: TACTICAL UI DESIGN SPECIFICATION (TDS)

This document defines the mandatory UI design standards and color palettes for the Iron Sight tactical dashboard. Any interface modification must adhere to these aesthetics to maintain "military-grade" visual fidelity.

---

## 1. DESIGN PRINCIPLES
*   **High Contrast**: Dark backgrounds with vibrant tactical overlays.
*   **Status-Driven**: Red for Live/Threat, Blue for Sandbox/Archive.
*   **Glassmorphism**: Use of background blur and transparency for premium depth.
*   **Motion**: Disciplined 5s animations (5 cycles max) to minimize GPU overhead.

---

## 2. COLOR PALETTE (CSS TOKENS)

| Token | Hex/RGBA | Usage |
| :--- | :--- | :--- |
| **`--bg-primary`** | `#0a0a0c` | Main application background. |
| **`--tactical-red`** | `#ff4d4d` | Live threat indicators, primary accent. |
| **`--tactical-blue`** | `#4d94ff` | History & Sandbox indicators. |
| **`--highlight-red`** | `#ff0000` | Critical threat highlighting, alerts. |
| **`--highlight-blue`** | `#0066ff` | Sandbox highlight, data selection. |
| **`--success`** | `#3ef0a2` | Online status, successful intercept. |
| **`--text-main`** | `#e0e0e0` | Primary readable text. |
| **`--text-sub`** | `#888` | Metadata, labels, secondary information. |

---

## 3. UI MODULES & ARCHITECTURE

### **A. SPLASH SCREEN (Boot Sequence)**
*   **Radar Scanner**: Conic-gradient "sweep" animation (2s linear).
*   **Logo Glow**: Pulse animation on `/logo-splash.svg` (header: `/logo-mark.svg`, `/logo-mark-micro.svg` at ≤1024 px).
*   **Logo rules**: Colours, size cuts, clear space and misuse are defined in [docs/brand/README.md](../docs/brand/README.md). Regenerate assets from `docs/brand/source/`; do not hand-edit files in `public/`.
*   **Terminal Lines**: JetBrains Mono log stream (Uplink, Geodata, Trajectory Engine).

### **B. TACTICAL HEADER**
*   **Status Pill**: Dynamic status indicator (`online`, `degraded`, `offline`).
*   **Uplink Identity**: Explicitly labels the current telemetry source (e.g., `LIVE INTERCEPT: Scout-HL`).
*   **No live data strip** (`NoLiveDataBanner.jsx`): orange (`#ff944d`, light theme `#c2410c`) strip under the header row in every view mode, with the time of the last good update (Israel time). It is in the page flow, not over the map, so it never covers an alert. Alerts already on the map stay.
*   **Connecting**: grey pill between page load and the first `health_status` (maximum 15 s). It is neither a warning nor "live". A failed connection shows the strip at once.
*   **Mute Toggle**: Global audio control for tactical alerts.

### **B2. PART OF THE APP STOPPED (`ErrorNotices.jsx`)**
*   **Whole app:** full screen on `--bg-primary`, orange title `IRON SIGHT STOPPED WORKING`, the words "Alerts are not being shown. Reload the page." and a `RELOAD` button (`.return-live-btn`). Plain markup: no context, router, map or icons.
*   **One part:** same orange strip as "No live data" under the header, `PART OF THE APP STOPPED`, with the names of the stopped parts and a `RELOAD` button. It is in the page flow and never over the map. If there is no live data too, both strips show. A stopped footer, cookie notice or page information shows no strip. The name leaves the strip when the part works again.
*   **Map:** the empty map area says `MAP STOPPED`, "Alerts are not drawn here".
*   **Alert list:** the side panel, or the open sheet on a phone, says `ALERT LIST STOPPED`, "Alerts may be missing. Reload the page." and has the `RELOAD` button. Never an empty sheet.
*   **Retry:** the alert list, the map and the live alert line try again with each new list of alerts. The notices go away when that works.
*   **Never** write anything here that can be read as "no alerts". Never reload without a tap.

### **C. INTELLIGENCE MAP (Leaflet Engine)**
*   **Polygon Boundaries**: Dynamic coloring based on origin (Threat vs Base).
*   **Trajectory Vectoring**: Dashed lines connecting Origin Pins to Target Centroids.
*   **Origin Pin**: DivIcon containing the origin label and threat glow.

### **D. COMMAND SIDEBAR**
*   **Live Intercept**: Total clusters, target count, and real-time alert feed.
*   **Counters without live data**: a dimmed dash replaces zero. Real counts keep their full strength. Only a live feed may show `0` or `MONITORING AIRSPACE`.
*   **Mission Archive**: Historical rewind list with date/time metadata.
*   **Tactical Sandbox**: Multi-region city picker for hypothetical threat analysis.

### **E. MOBILE BOTTOM SHEET (≤1024px) — MANDATORY**

Full contract: [MOBILE_SHELL_SPEC.md](./MOBILE_SHELL_SPEC.md). Summary:

| State | What user sees |
|--------|----------------|
| **Collapsed** | Nothing of the sheet. The arrow button (bottom left) opens it. During an alert the live alert line is at the bottom edge and opens it too. |
| **Expanded** | Tabs (LIVE / HISTORY) + panel content. |

*   **Live alert line** (`LiveAlertLine.jsx`): solid panel background, 3px top border and shield icon in the alert colour (`CATEGORY_COLORS`) of the most dangerous type, title 16px bold and details 15px in `--text-main`. In the light theme an early warning uses `--text-sub`, because its own colour is white. The line does not use the simulation flag, because the backend can set it on a real alert when a simulated one merges with it. The cookie notice and the setup wizard wait until the alert is over. Without live data: dashed border and an orange `NOT LIVE: LAST KNOWN STATE` (same orange as the no live data strip).
*   **Collapse offset:** measured sidebar height, not viewport × ratio.
*   **Drag:** `useMotionValue(y)` — never `animate={{ y }}` on the draggable aside.
*   **Tab tap:** switches panel only; does not force-expand the sheet.
*   **Handle:** the tab row; sheet flush to viewport bottom (`position: fixed`).

### **F. MOBILE HEADER (≤1024px)**

*   **Bar:** single 45px row — logo + status (sizes unchanged from mobile tokens).
*   **Clock:** absolute below bar, over map — **not** a second row inside the bar.
*   **Desktop (≥1025px):** clock centered between logo and mute/status in one row.

---

## 4. TYPOGRAPHY
*   **Primary Font**: `Outfit` (Modern, clean, high-readability).
*   **Technical Mono**: `JetBrains Mono` (Terminal outputs, metadata, IDs).

---

## 5. UI DYNAMICS
*   **Pulse Animation**: 1s duration, 5 cycles, `forwards` fill termination.
*   **Map Fly-to**: `0.6s` `flyTo`, `0.8s` `fitBounds` (see `MapViewer.jsx`). Skip when bounds unchanged.
*   **Splash exit:** opacity fade ~0.45s only (no scale).
*   **Boot:** map/header/sidebar mount after `isReady` (see MOBILE_SHELL_SPEC).
