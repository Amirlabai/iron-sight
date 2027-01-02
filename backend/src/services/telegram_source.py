"""Alert source: Pikud HaOref's verified public Telegram channel.

Replaces the Israeli-IP relay (the HFC API 403s datacenter IPs). Reads the
channel's public web preview (t.me/s/<channel>) — no Telegram account and no
Israeli IP needed, so it runs inside the Render backend.

`poll()` returns a batch in the same shape the relay's GET /alerts returned
({id, type, cities, instructions, alertDate}), so `ingest_relay_batch` is
unchanged.

Semantics:
- On startup, alerts and clearances of the last `restore_window` seconds are
  served once with `restored: True`, so a restart does not lose active alerts.
  With restore_window=0, only posts published after startup are served.
- Alert posts stay in the batch for ACTIVE_WINDOW seconds; a repeated id with
  the same cities is a no-op in the backend.
- Clearance posts are served exactly once with `clearedCities`, so
  `_handle_clearance` ends exactly the events whose cities were all cleared.
  Cleared cities are removed from active alerts so they are not re-detected
  after the ended event is purged.
- Unrecognised posts are dropped.
- A page without any post (changed markup, consent or error page with HTTP 200)
  is a failed fetch, never "no alerts": the channel always shows recent posts.
- A second page (burst gap, restore) that fails costs one poll. If it fails again,
  the posts in hand are served without it. The skipped posts are never read or saved, so the
  source is not healthy for `restore_window` seconds: they can hold active alerts.
- Every post read from the channel is kept in `unsaved_posts` until
  `PostArchive` stores it, so an alert can be replayed exactly.
"""

import html
import logging
import re
import time
from datetime import datetime, timezone

import aiohttp

from src.utils.text_utils import standardize_name

logger = logging.getLogger("IronSightTerminal")

CLEARANCE_TEXT = "האירוע הסתיים"
CLEARANCE_MARKERS = ("הסתיים", "הוסר החשש")

# Header keyword -> backend alert type, checked in order.
TYPE_RULES = [
    ("ירי רקטות וטילים", "missiles"),
    ("חדירת כלי טיס עוין", "hostileAircraftIntrusion"),
    ("חדירת מחבלים", "terroristInfiltration"),
    ("רעידת אדמה", "earthQuake"),
    ("מבזק", "newsFlash"),
]

# Official place names that contain commas (backend city map). Telegram prints
# them inline in comma-separated lists, so they are rejoined.
COMMA_NAMES = [
    "אל עמארני, אל מסק", "אשדוד - א,ב,ד,ה", "אשדוד - ג,ו,ז", "אשדוד - ח,ט,י,יג,יד,טז",
    "אשדוד -יא,יב,טו,יז,מרינה,סיטי", "גבים, מכללת ספיר", "דור, נחשולים", "זמרת, שובה",
    "חוף גולן, צאלון", "חוף כורסי, לבנון, חלוקים", "חוף כינר, דוגה, דוגית",
    "חיפה - כרמל, הדר ועיר תחתית", "יעבץ, יעף", "מבטחים, עמיעוז, ישע",
    "מעגלים, גבעולים, מלילות", "מענית, גבעת חביבה", "נוף איילון, שעלבים",
    "ניר עציון, ימין אורד", "עוזייר, רומאנה", "עין חרוד, תל יוסף", "צוחר, אוהד",
    "קריית גת, כרמי גת", "רשפים, שלוחות, שלפים", "שדרות, איבים", "שדרות, איבים, ניר עם",
]

# Telegram spelling -> backend city-map spelling, where they differ.
ALIASES = {
    'בי"ס כרמים בנימינה': "בי'ס כרמים בנימינה",
    'בית חג"י': "בית חג''י",
    'חוות נוף אב"י': "חוות נוף אבי",
    'מצפה זי"ו': "מצפה זיו",
    "תקוע ד' וה'": "תקוע ד וה",
}

POST_RE = re.compile(
    r'data-post="[^"/]+/(\d+)".*?tgme_widget_message_text[^>]*>(.*?)</div>.*?<time datetime="([^"]+)"',
    re.S,
)
DATE_IN_HEADER = re.compile(r"\(\d{1,2}/\d{1,2}/\d{4}\)\s*\d{1,2}:\d{2}")
# Shelter countdown suffix: "(15 שניות)", "(דקה וחצי)", "(3 דקות)", "(מיידי)".
COUNTDOWN_SUFFIX = re.compile(r"\s*\((?:[^()]*(?:שני|דק)[^()]*|מיידי)\)\s*$")

# About 20 posts per page; a large barrage has about 60 posts in 20 minutes.
MAX_RESTORE_PAGES = 15
POSTS_PER_PAGE = 20

# Posts waiting for the database. The oldest are dropped above this.
MAX_UNSAVED_POSTS = 5000

_ws = lambda s: re.sub(r"\s+", "", s)
_COMMA_TOKENS = sorted(
    ((name, [_ws(t) for t in name.split(",")]) for name in COMMA_NAMES),
    key=lambda x: -len(x[1]),
)


def split_cities(line):
    tokens = [t.strip() for t in line.split(",") if t.strip()]
    keys = [_ws(t) for t in tokens]
    out, i = [], 0
    while i < len(tokens):
        for name, parts in _COMMA_TOKENS:
            if keys[i:i + len(parts)] == parts:
                out.append(name)
                i += len(parts)
                break
        else:
            out.append(ALIASES.get(tokens[i], tokens[i]))
            i += 1
    return out


def extract_posts(page):
    """Return [(post_id, text, posted_at_utc)] from a t.me/s HTML page, oldest first."""
    posts = []
    for pid, body, dt in POST_RE.findall(page):
        body = re.sub(r"<br\s*/?>", "\n", body)
        text = html.unescape(re.sub(r"<[^>]+>", "", body)).strip()
        posts.append((int(pid), text, datetime.fromisoformat(dt)))
    return sorted(posts)


def parse_post(pid, text, posted_at, tz=None):
    """Return an alert dict, a clearance dict (kind="clearance"), or None."""
    lines = [l.strip() for l in text.split("\n") if l.strip()]
    if not lines:
        return None
    header = DATE_IN_HEADER.sub("", lines[0]).strip()
    body = lines[1:]

    # Area blocks are paragraphs: "אזור X" then one or more city lines (one per
    # shelter countdown). A city line may start with "אזור תעשייה", so only the
    # first line of a paragraph is a region header.
    areas, cities = [], []
    for para in re.split(r"\n\s*\n", text)[1:]:
        plines = [l.strip() for l in para.split("\n") if l.strip()]
        if len(plines) < 2 or not plines[0].startswith("אזור "):
            continue
        areas.append(plines[0][len("אזור "):].strip())
        for line in plines[1:]:
            cities.extend(split_cities(COUNTDOWN_SUFFIX.sub("", line)))

    alert_date = posted_at.astimezone(tz).strftime("%Y-%m-%d %H:%M:%S")
    if "עדכון" in header or header == CLEARANCE_TEXT:
        if not any(m in text for m in CLEARANCE_MARKERS):
            return None  # e.g. earthquake "return to buildings" guidance
        std = [standardize_name(c) or "" for c in cities]
        return {
            "kind": "clearance",
            "id": f"tg-{pid}",
            "type": "newsFlash",
            "cities": [],
            "instructions": f"{CLEARANCE_TEXT} | " + " | ".join(areas + std),
            "alertDate": alert_date,
            "clearedCities": cities,
        }

    a_type = next((t for k, t in TYPE_RULES if k in header), None)
    if a_type is None and "התקרבו למרחב מוגן" in text:
        a_type = "newsFlash"
    if a_type is None or (not cities and a_type != "earthQuake"):
        return None
    instructions = next((l for l in reversed(body) if "מרחב" in l or "שטח פתוח" in l), "")
    return {
        "kind": "alert",
        "id": f"tg-{pid}",
        "type": a_type,
        "cities": cities,
        "instructions": instructions,
        "alertDate": alert_date,
    }


class EmptyPage(ValueError):
    """A page (HTTP 200) without any post, where there must be posts."""


class TelegramAlertSource:
    def __init__(self, channel, poll_seconds=5.0, active_window=90, max_post_age=300,
                 stale_after=30, tz=None, restore_window=0):
        self.channel = channel
        self.poll_seconds = poll_seconds
        self.active_window = active_window
        self.max_post_age = max_post_age
        self.stale_after = stale_after
        self.tz = tz
        self.url = f"https://t.me/s/{channel}"
        self.last_id = None
        self.alerts = {}  # id -> (alert, expires_at)
        self.pending_clearances = []
        self.restore_window = restore_window
        self.pending_restored = []
        self.unsaved_posts = {}  # post id -> (post id, text, posted_at)
        self.last_fetch = 0.0
        self.last_ok = None
        self.last_error = None
        self._extra_page_retry = False  # the last poll stopped at a failed second page
        self._extra_page_error = None  # this poll goes on without a second page
        self.incomplete_until = 0.0  # skipped posts can hold active alerts until then

    @property
    def healthy(self):
        """For reporting only: what poll() returns was read, and must always be ingested."""
        now = time.time()
        return (
            self.last_ok is not None
            and now - self.last_ok <= self.stale_after
            and now >= self.incomplete_until
        )

    async def _fetch(self, session, after=None, before=None):
        url = self.url + (f"?after={after}" if after else f"?before={before}" if before else "")
        async with session.get(url, timeout=aiohttp.ClientTimeout(total=5)) as resp:
            if resp.status != 200:
                raise aiohttp.ClientResponseError(
                    resp.request_info, resp.history, status=resp.status, message="t.me preview"
                )
            posts = extract_posts(await resp.text())
        # After last_id there are posts: the first page showed them. An older page is empty
        # only at the start of a channel, so at a low post id.
        if after or (before and before > POSTS_PER_PAGE):
            self._require_posts(posts)
        return posts

    @staticmethod
    def _require_posts(posts):
        if not posts:
            raise EmptyPage("page has no recognisable posts")
        return posts

    async def _fetch_extra(self, session, **page):
        """A second page. Raises once, to try again; then gives no posts instead."""
        try:
            return await self._fetch(session, **page)
        except Exception as e:
            if not self._extra_page_retry:
                self._extra_page_retry = True
                raise
            self._extra_page_error = f"{type(e).__name__}: {e}"
            # Here, so that no later error in this poll can lose it.
            self.incomplete_until = time.time() + self.restore_window
            logger.warning(f"TELEGRAM_EXTRA_PAGE_SKIPPED: {page} {self._extra_page_error}")
            return []

    async def poll(self, session):
        """Fetch new posts (at most every poll_seconds) and return the current batch."""
        now = time.time()
        if now - self.last_fetch >= self.poll_seconds:
            self.last_fetch = now
            self._extra_page_error = None
            try:
                await self._ingest(session, now)
                self.last_error = self._extra_page_error
                if not self._extra_page_error:
                    # Not `now`: a slow first poll would count as unhealthy and lose its batch.
                    self.last_ok = time.time()
                    self._extra_page_retry = False
            except Exception as e:  # network, throttling, markup change
                self.last_error = f"{type(e).__name__}: {e}"
                logger.warning(f"TELEGRAM_FETCH_FAILED: {self.last_error}")
        return self._batch(now)

    def _keep_for_archive(self, posts):
        for post in posts:
            self.unsaved_posts[post[0]] = post
        for pid in sorted(self.unsaved_posts)[:-MAX_UNSAVED_POSTS]:
            del self.unsaved_posts[pid]

    async def _ingest(self, session, now):
        # Raise before any state changes: last_id and the restore must survive a bad page.
        posts = self._require_posts(await self._fetch(session))
        if self.last_id is None:
            self._keep_for_archive(posts)
            restored = await self._recent_alerts(session, posts) if self.restore_window else []
            self.last_id = posts[-1][0]
            self.pending_restored = restored
            logger.info(
                f"TELEGRAM_BASELINE: channel={self.channel} last_post={self.last_id} "
                f"restored_posts={len(restored)}"
            )
            return
        if posts[0][0] > self.last_id + 1:
            posts = await self._fetch_extra(session, after=self.last_id) + posts  # burst gap
        self._keep_for_archive(p for p in posts if p[0] > self.last_id)
        for pid, text, posted_at in sorted({p[0]: p for p in posts}.values()):
            if pid <= self.last_id:
                continue
            self.last_id = pid
            age = (datetime.now(timezone.utc) - posted_at).total_seconds()
            if age > self.max_post_age:
                logger.info(f"TELEGRAM_SKIP_OLD: post {pid} age={age:.0f}s")
                continue
            parsed = parse_post(pid, text, posted_at, self.tz)
            if parsed is None:
                logger.info(f"TELEGRAM_SKIP: post {pid} unrecognised: {text[:60]!r}")
                continue
            parsed["postedAt"] = posted_at.timestamp()
            if parsed["kind"] == "clearance":
                cleared = set(parsed["clearedCities"])
                self.pending_clearances.append(parsed)
                for aid, (alert, exp) in list(self.alerts.items()):
                    rest = [c for c in alert["cities"] if c not in cleared]
                    if not cleared or not rest:
                        del self.alerts[aid]
                    elif len(rest) < len(alert["cities"]):
                        self.alerts[aid] = (dict(alert, cities=rest), exp)
            else:
                self.alerts[parsed["id"]] = (parsed, now + self.active_window)
            logger.info(
                f"TELEGRAM_POST: {pid} {parsed['kind']}/{parsed['type']} "
                f"cities={len(parsed['cities'])} delay={age:.1f}s"
            )

    async def _recent_alerts(self, session, posts):
        """Alerts and clearances inside the restore window, oldest first."""
        cutoff = datetime.now(timezone.utc).timestamp() - self.restore_window
        by_id = {p[0]: p for p in posts}
        for _ in range(MAX_RESTORE_PAGES):
            if min(p[2].timestamp() for p in by_id.values()) < cutoff:
                break
            older = [p for p in await self._fetch_extra(session, before=min(by_id)) if p[0] not in by_id]
            if not older:
                break
            by_id.update({p[0]: p for p in older})
            self._keep_for_archive(older)
        recent = []
        for pid, text, posted_at in sorted(by_id.values()):
            parsed = parse_post(pid, text, posted_at, self.tz)
            if parsed and posted_at.timestamp() >= cutoff:
                recent.append(dict(parsed, restored=True, postedAt=posted_at.timestamp()))
        return recent

    def _batch(self, now):
        self.alerts = {k: v for k, v in self.alerts.items() if v[1] > now}
        batch = [a for a, _ in self.alerts.values()] + self.pending_clearances + self.pending_restored
        self.pending_clearances, self.pending_restored = [], []
        batch.sort(key=lambda a: int(a["id"][3:]))
        return [{k: v for k, v in a.items() if k != "kind"} for a in batch]
