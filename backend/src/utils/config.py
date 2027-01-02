import os
from zoneinfo import ZoneInfo
from dotenv import load_dotenv

_BACKEND_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
# Load only backend/.env so repo-root .env cannot override mission secrets.
load_dotenv(os.path.join(_BACKEND_DIR, ".env"))

# --- Network Configuration ---
WS_PORT = int(os.environ.get("PORT", 8080))
OPERATOR_PORT = int(os.environ.get("OPERATOR_PORT", 8081))
POLL_INTERVAL = 3
LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO").upper()
TIMEZONE = ZoneInfo("Asia/Jerusalem")

# --- Tactical Logic Constants ---
MIN_IRAN_THRESHOLD = 35
MAX_IRAN_THRESHOLD = 50

# --- Missile Event Merging ---
# One barrage arrives as many alerts. Alerts join the same event when their
# nearest towns are this close and they follow each other within the window.
MISSILE_MERGE_GAP_KM = 5.0
MISSILE_MERGE_WINDOW_S = 300

# --- Early Warning Memory ---
# The first wave ends the early warning, but later waves belong to it too. A
# missile alert can be Iran/Yemen this long after a warning named its town.
# Channel posts 2026-04 to 2027-01: 96% of the missile posts on warned towns
# came within 20 minutes, 86% within 15.
WARNING_MEMORY_S = 1200

# --- Hull Inflation Factors ---
DEFAULT_INFLATION_FACTOR = 1.0
DRONE_INFLATION_FACTOR = 1.5
MISSILE_INFLATION_FACTOR = 1.25

# --- Resource URLs ---
LAMAS_DATA_URL = "https://raw.githubusercontent.com/idodov/RedAlert/refs/heads/main/apps/red_alerts_israel/lamas_data.json"
LOCAL_DATA_FILE = os.path.join(os.path.dirname(__file__), "..", "data", "lamas_data.json")
CITIES_DATA_FILE = os.path.join(os.path.dirname(__file__), "..", "data", "cities.json")
POLYGONS_DATA_FILE = os.path.join(os.path.dirname(__file__), "..", "data", "polygons.json")
OREF_API_URL = "https://www.oref.org.il/WarningMessages/alert/alerts.json"

# --- Database Configuration ---
MONGO_URI = os.getenv("MONGO_URI")
DB_NAME = os.getenv("DB_NAME", "iron_sight_db")

# --- Collections ---
COLLECTION_SALVO = os.getenv("COLLECTION_NAME", "salvo_history")
COLLECTION_DRONE = "drone_history"
COLLECTION_INFILTRATION = "infiltration_history"
COLLECTION_SEISMIC = "seismic_history"
COLLECTION_NEWSFLASH = "newsflash_history"
COLLECTION_LOGS = "event_logs"
COLLECTION_POSTS = "telegram_posts"  # original alert posts, for exact replays
POST_RETENTION_DAYS = 365

# --- Security ---
MISSION_KEY = os.getenv("MISSION_KEY")
ALLOWED_ORIGINS = [
    origin.strip()
    for origin in os.getenv("ALLOWED_ORIGINS", "*").split(",")
    if origin.strip()
]

# --- Relay Configuration ---
RELAY_URL = os.getenv("RELAY_URL")
RELAY_AUTH_KEY = os.getenv("RELAY_AUTH_KEY")

# --- Alert source ---
# "relay": poll RELAY_URL (Israeli-IP relay). "telegram": read Pikud HaOref's
# public Telegram channel directly (no relay, no Israeli IP).
ALERT_SOURCE = os.getenv("ALERT_SOURCE", "relay").strip().lower()
TELEGRAM_ALERT_CHANNEL = os.getenv("TELEGRAM_ALERT_CHANNEL", "PikudHaOref_all")
TELEGRAM_POLL_SECONDS = float(os.getenv("TELEGRAM_POLL_SECONDS", "5"))

# --- Web Push (VAPID) ---
VAPID_PUBLIC_KEY = os.getenv("VAPID_PUBLIC_KEY")
VAPID_PRIVATE_KEY = os.getenv("VAPID_PRIVATE_KEY")
VAPID_CLAIMS_EMAIL = os.getenv("VAPID_CLAIMS_EMAIL", "mailto:ops@iron-sight.local")
COLLECTION_PUSH = "push_subscriptions"

# --- Telegram (Kfar Kama alerts) ---
TELEGRAM_BOT_TOKEN = (os.getenv("TELEGRAM_BOT_TOKEN") or "").strip() or None
TELEGRAM_CHAT_ID = (os.getenv("TELEGRAM_CHAT_ID") or "").strip() or None


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or not str(raw).strip():
        return default
    try:
        return int(raw.strip())
    except ValueError:
        return default


def _env_float(name: str, default: float) -> float:
    raw = os.getenv(name)
    if raw is None or not str(raw).strip():
        return default
    try:
        return float(raw.strip())
    except ValueError:
        return default


# Log relay heartbeat every N poll ticks (3s each). 20 ≈ 60s.
POLL_HEARTBEAT_EVERY = _env_int("POLL_HEARTBEAT_EVERY", 20)

TELEGRAM_MAP_ZOOM = _env_int("TELEGRAM_MAP_ZOOM", 12)
KFAR_KAMA_ALERT_LAT = _env_float("KFAR_KAMA_ALERT_LAT", 32.71999)
KFAR_KAMA_ALERT_LNG = _env_float("KFAR_KAMA_ALERT_LNG", 35.44193)
