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
    *   `health_status`: Connection health and alert source availability. Sent once after each poll of the alert source, also when the poll failed (see section 5). `status` is `OPERATIONAL` or `DEGRADED`; also `upstream_source`, `timestamp`, `version`. It is the heartbeat: the dashboard shows "NO LIVE DATA" when the socket is closed, when the status is not `OPERATIONAL`, or when no `health_status` arrives for 15 s (measured with the device clock at arrival, not with `timestamp`).
    *   `multi_alert`: `{ "events": [...] }`, the full list of active alerts. The dashboard replaces its list with it; an empty list means no active alerts.
    *   `alert`: Unified strategic threat analysis.
*   **On connect** the server sends `multi_alert` first, also with an empty list, then `history_sync`. An alert that ended while a client was away is thus removed.
    *   Exception: a server that restarted has an empty list because it has not read its alert source yet. Until its first `OPERATIONAL` `health_status` it sends no empty list (except when the alerts of a list that it sent itself have ended), so a restart does not clear real alerts on any dashboard, old or new.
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

---

## 5. SOURCE HEALTH
Whether the backend can really read its alert source.

*   **Endpoint**: `GET /` (on Backend, public)
*   **Structure**: `{ "status", "version", "engine", "timestamp", "source", "last_good_fetch" }`
    *   `status`: `STARTING` until the first poll has finished, then `OPERATIONAL` or `DEGRADED`, the same as the last `health_status`. Also `DEGRADED` if the polling loop has not reported for 30 s.
    *   `source`: `telegram`, `relay` or `none` (no source configured); `null` while starting.
    *   `last_good_fetch`: time of the last successful read of the source, or `null`.
*   **The HTTP status is always 200**, also when `DEGRADED`. The host can use this path to decide on a restart, and a restart during a source outage would drop every WebSocket. An uptime monitor must check the body for `"status": "OPERATIONAL"`, not the HTTP status.
*   **`DEGRADED`** means one of:
    *   Relay: timeout, connection error, a status other than 200, a reply that is not JSON, or a reply with entries of which none is an object. At the first failure.
    *   Telegram: no successful fetch for 30 s (or none yet after a start). A page without any recognisable post (changed markup, error or consent page with HTTP 200) is a failed fetch, not "no alerts". If a second page (burst gap, or older posts after a start) cannot be read twice in a row, the alerts in hand are shown, and the posts on that page are skipped for good: an alert that is only there is not shown or restored. `DEGRADED` then stays until 20 minutes after the last skipped page, also after good reads, because alerts may be missing. New alerts still arrive.
    *   The alerts were read but could not all be processed or sent to the dashboards.
    *   No alert source is configured.
*   A failed read changes nothing in the active alerts. One alert that cannot be processed does not stop the others. If it was being restored after a start, it is not tried again, because it can have ended meanwhile: the list does not contain it, so a dashboard that showed it loses it when the next list with other alerts arrives. `DEGRADED` stays until the alert is 20 minutes old.
*   Until the first `OPERATIONAL` after a start, no `reset` is sent, and an empty list only directly after a list with alerts: the dashboards then show only that list. A dashboard that reconnects at the wrong moment after a restart can keep an ended alert until the first `OPERATIONAL`, under "No live data".
*   **Known limit**: posts can still be skipped while the status is `OPERATIONAL` in three older cases: posts older than 5 minutes after an outage are skipped; a gap is filled with only one extra page, so a very long gap can keep a hole; the restore after a restart stops after 15 pages.
