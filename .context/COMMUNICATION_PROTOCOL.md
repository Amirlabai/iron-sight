# IRON SIGHT: STRATEGIC COMMUNICATION PROTOCOL (SCP)

This document defines the mandatory communication standards between the tactical components of the Iron Sight system. Any deviation from these "words" will result in intelligence failure.

---

## 1. TACTICAL UPLINK (Backend <-> Relay Bridge)
Connecting the Render Backend to the Israel-based Relay Bridge.

*   **Endpoint**: `GET /alerts`
*   **Mandatory Header**: `x-relay-auth` (Handshake Key)
*   **Payload Format (JSON)**:
    *   `id`: String (Unique Alert Identifier)
    *   `data`: Array (List of hit cities/areas)
    *   `cat`: String/Int (Category: 1=Rockets, 10=Event Ended)
    *   `title`: String (Descriptive tactical title)

> [!IMPORTANT]
> The Backend is **Dual-Compatible**, supporting both raw fields (`data`) and wrapper fields (`cities`) if the relay library version changes.

---

## 2. REAL-TIME DOWNLINK (Frontend <-> Backend)
Distributing strategic intelligence to the dashboard via WebSockets.

*   **Endpoint**: `WS /ws`
*   **Message Types**:
    *   `health_status`: Connection health and relay availability. Sent after each poll of the alert source. `status` is `OPERATIONAL` or `DEGRADED`; also `upstream_source`, `timestamp`, `version`. It is the heartbeat: the dashboard shows "NO LIVE DATA" when the socket is closed, when the status is not `OPERATIONAL`, or when no `health_status` arrives for 15 s (measured with the device clock at arrival, not with `timestamp`).
    *   `multi_alert`: `{ "events": [...] }`, the full list of active alerts. The dashboard replaces its list with it; an empty list means no active alerts.
    *   `alert`: Unified strategic threat analysis.
*   **On connect** the server sends `multi_alert` first, also with an empty list, then `history_sync`. An alert that ended while a client was away is thus removed.
    *   Exception: a server that restarted has an empty list because it has not read its alert source yet. Until its first `OPERATIONAL` `health_status` it sends no empty list, so a restart does not clear real alerts on any dashboard, old or new.
    *   With that first `OPERATIONAL` message, if there are no active alerts, it first sends an empty `multi_alert` to all clients.
*   **Silent connection**: if no message of any kind arrives for 45 to 60 s (45 s plus a random part), the dashboard closes the socket and reconnects. The reconnect delay (3 s, then up to 60 s, plus a random 0 to 50%) starts again from 3 s only after a `health_status`, not after each open.
*   **Alert Object**:
    *   `id`: Current active ID.
    *   `all_cities`: Array of mapping objects (Name + Lat/Lon).
    *   `trajectories`: Array of calculated flight paths.
    *   `is_drill`: Boolean (Safety check).

---

## 3. CALIBRATION API (Human-in-the-Loop)
Allowing manual override of theater attribution.

*   **Endpoint**: `POST /api/calibrate`
*   **Mandatory Header**: `X-Mission-Key` (Authorization)
*   **Payload**: `{ "id": "alert_id", "origin": "Correct_Theater" }`

---

## 4. VERSIONING & METADATA
Ensuring all components are on the same sprint.

*   **Endpoint**: `GET /status` (on Backend)
*   **Structure**: `{ "version": "X.Y.Z", "status": "Alpha" }`
