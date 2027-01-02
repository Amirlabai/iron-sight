"""Operator key check for the protected history routes."""

import hmac
import logging

from src.utils.config import MISSION_KEY

logger = logging.getLogger("IronSightBackend")

if not MISSION_KEY:
    logger.warning("MISSION_KEY is not set: all protected history routes are refused.")


def is_authorized(request):
    """True only if MISSION_KEY is set and X-Mission-Key matches it."""
    given = request.headers.get("X-Mission-Key") or ""
    return bool(MISSION_KEY) and hmac.compare_digest(given.encode(), MISSION_KEY.encode())
