# IRON SIGHT | Tactical Backend Engine

The **Iron Sight Backend** is a high-availability intelligence engine responsible for alert ingestion, spatial clustering, and historical mission archiving.

## 🛰️ Core Capabilities

- **Real-Time Ingestion**: Polls upstream telemetry APIs every 3 seconds for mission-critical alerts.
- **Spatial Intelligence**:
    - **Live Clustering**: Groups alerts within a 10km radius using a point-in-polygon (PIP) engine.
    - **Origin Detection**: Automatically vectors incoming threats back to their likely launch origins (Lebanon, Iran, Yemen, etc.) using `calculation_borders.json`.
- **Mission Archiving**: Full persistence of every alert wave into **MongoDB Atlas** for long-term strategic analysis.
- **Unified API & WebSocket Gateway**:
    - `GET /api/history`: High-speed historical queries with category and time-window support.
    - `GET /`: Health of the alert source and time of the last good read. Always HTTP 200: a monitor must check the body for `"status": "OPERATIONAL"`.
    - `WS /ws`: Sub-second broadcasting of tactical updates to connected dashboards.
- **Data Utilities**:
    - `migrate_history.py`: Tool for ingesting legacy JSON datasets into the cloud database.
    - `border_utils.py`: High-fidelity synchronization between coordinate archives and tactical JSON maps.

## 🛠️ Technical Stack

- **Runtime**: Python 3.12 (Asynchronous)
- **Framework**: Aiohttp (Server & WebSockets)
- **Database**: MongoDB (Motor async driver)
- **Validation**: Strict schema enforcement for tactical payloads.

## 🚀 Getting Started

1. **Environment Setup**:
   ```bash
   cd backend
   python -m venv .venv
   source .venv/bin/activate  # On Windows: .venv\Scripts\activate
   pip install -r requirements.txt
   pip install -r requirements-dev.txt   # pytest (local/CI only)
   ```
2. **Configuration**:
   Ensure `.env` contains:
   ```env
   MONGO_URI=mongodb+srv://...
   RELAY_URL=...
   RELAY_AUTH_KEY=...
   VAPID_PUBLIC_KEY=...
   VAPID_PRIVATE_KEY=...
   VAPID_CLAIMS_EMAIL=mailto:ops@your-domain.com
   ```
   Generate VAPID keys: `npx web-push generate-vapid-keys`
   Set the same public key in dashboard `VITE_VAPID_PUBLIC_KEY` for production builds.
3. **Run Engine**:
   ```bash
   python main.py
   ```
4. **Local simulator** (optional): see [simulator/README.md](simulator/README.md). Set `IRON_SIGHT_DEV=1`, `RELAY_URL=http://127.0.0.1:8081/relay`, and use dev Mongo/VAPID only.
5. **Replay real alerts** (read-only, Israel time): prints the events, town counts and origins, and saves the posts in `replays/`.
   ```bash
   python scripts/replay_posts.py --from "2027-01-02 15:30" --to "2027-01-02 15:50"
   ```
   Posts come from MongoDB (`telegram_posts`). For a time before the backend saved posts, add `--source channel`.

---
**Mission Status**: **STABLE** | **ALPHA v0.6.0**
