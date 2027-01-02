import asyncio
from datetime import datetime, timedelta, timezone

from src.services.telegram_source import (
    TelegramAlertSource,
    extract_posts,
    parse_post,
    split_cities,
)

NOW = datetime.now(timezone.utc)

MISSILES = (
    "🚨 ירי רקטות וטילים (11/11/2026) 16:00\n\n"
    "אזור עוטף עזה\nניר עוז (15 שניות)\nשדרות, איבים, ניר עם (15 שניות)\n\n"
    "אזור גליל עליון\nאזור תעשייה כרמיאל, כחל (דקה וחצי)\n\n"
    "היכנסו למרחב המוגן"
)
UAV = "✈️ חדירת כלי טיס עוין (11/11/2026) 16:01\n\nאזור קו העימות\nזרעית, שומרה\n\nהיכנסו מייד למרחב המוגן"
CLEAR_GAZA = (
    "✅ עדכון (11/11/2026) 16:05\n\nהאירוע הסתיים\nהשוהים במרחב המוגן יכולים לצאת.\n\n"
    "אזור עוטף עזה\nניר עוז, שדרות, איבים, ניר עם\n\nאזור גליל עליון\nאזור תעשייה כרמיאל, כחל"
)
CLEAR_PARTIAL = "✅ עדכון (11/11/2026) 16:06\n\nהאירוע הסתיים\nטקסט\n\nאזור קו העימות\nזרעית"
EARTHQUAKE_GUIDANCE = "✅ עדכון (11/11/2026) 16:07\n\nרעידת אדמה - הנחיות חזרה למבנים\nטקסט\n\nאזור אילת\nאילת"
EARLY_WARNING = (
    "⚠️ מבזק (11/11/2026) 15:58\n\nהתקרבו למרחב מוגן\nבדקות הקרובות צפויות להתקבל התרעות.\n\n"
    "אזור הכרמל\nדור, נחשולים, עתלית"
)


def test_split_cities_rejoins_comma_names_and_aliases():
    assert split_cities("דור, נחשולים, עתלית") == ["דור, נחשולים", "עתלית"]
    assert split_cities("שדרות, איבים, ניר עם") == ["שדרות, איבים, ניר עם"]
    assert split_cities('מצפה זי"ו') == ["מצפה זיו"]


def test_parse_missiles_multi_line_area_and_countdowns():
    a = parse_post(1, MISSILES, NOW)
    assert a["type"] == "missiles" and a["id"] == "tg-1"
    assert a["cities"] == ["ניר עוז", "שדרות, איבים, ניר עם", "אזור תעשייה כרמיאל", "כחל"]
    assert a["instructions"] == "היכנסו למרחב המוגן"


def test_parse_types():
    assert parse_post(2, UAV, NOW)["type"] == "hostileAircraftIntrusion"
    warn = parse_post(3, EARLY_WARNING, NOW)
    assert warn["type"] == "newsFlash" and warn["cities"] == ["דור, נחשולים", "עתלית"]


def test_parse_clearance_lists_areas_and_standardized_cities():
    c = parse_post(4, CLEAR_GAZA, NOW)
    assert c["kind"] == "clearance" and c["cities"] == []
    assert "האירוע הסתיים" in c["instructions"]
    assert "עוטף עזה" in c["instructions"] and "נירעוז" in c["instructions"]


def test_unrecognised_update_is_dropped():
    assert parse_post(5, EARTHQUAKE_GUIDANCE, NOW) is None


def test_extract_posts_from_preview_html():
    page = (
        '<div data-post="PikudHaOref_all/7"><div class="tgme_widget_message_text js-message_text">'
        "🚨 ירי רקטות וטילים (1/1/2026) 1:00<br/><br/>אזור דן<br/>תל אביב - יפו</div>"
        '<time datetime="2026-01-01T00:00:00+00:00"></time></div>'
    )
    [(pid, text, ts)] = extract_posts(page)
    assert pid == 7 and "אזור דן" in text and ts.year == 2026


def _run(src, feed):
    async def fake_fetch(session, after=None):
        return feed
    src._fetch = fake_fetch
    src.last_fetch = 0
    return asyncio.run(src.poll(None))


def test_source_ignores_history_and_clears_once():
    src = TelegramAlertSource("x", poll_seconds=0)
    old = (100, MISSILES, NOW - timedelta(hours=2))
    assert _run(src, [old]) == []  # baseline: history ignored

    batch = _run(src, [old, (101, MISSILES, NOW), (102, UAV, NOW)])
    assert [a["id"] for a in batch] == ["tg-101", "tg-102"]

    batch = _run(src, [(102, UAV, NOW), (103, CLEAR_GAZA, NOW)])
    assert [a["id"] for a in batch] == ["tg-102", "tg-103"]  # missiles fully cleared

    batch = _run(src, [(103, CLEAR_GAZA, NOW), (104, CLEAR_PARTIAL, NOW)])
    assert [(a["id"], a["cities"]) for a in batch] == [("tg-102", ["שומרה"]), ("tg-104", [])]

    batch = _run(src, [(104, CLEAR_PARTIAL, NOW)])
    assert [a["id"] for a in batch] == ["tg-102"]  # clearance served exactly once


def test_source_skips_stale_posts_and_reports_failure():
    src = TelegramAlertSource("x", poll_seconds=0)
    _run(src, [(1, UAV, NOW)])
    assert _run(src, [(2, UAV, NOW - timedelta(hours=1))]) == []

    async def boom(session, after=None):
        raise TimeoutError("throttled")
    src._fetch = boom
    src.last_ok = None
    src.last_fetch = 0
    assert asyncio.run(src.poll(None)) == []
    assert not src.healthy and "throttled" in src.last_error


def test_slow_first_poll_is_healthy_when_it_returns_the_restored_alerts(monkeypatch):
    """Unhealthy here would make main.py skip the batch and lose the restored alerts."""
    clock = {"now": NOW.timestamp()}
    monkeypatch.setattr("src.services.telegram_source.time.time", lambda: clock["now"])
    src = TelegramAlertSource("x", restore_window=1200)

    async def fetch(_session, after=None, before=None):
        clock["now"] += 16  # two fetches: longer than stale_after (30 s)
        if before:
            return [(1, "x", NOW - timedelta(hours=1))]
        return [(10, MISSILES, NOW - timedelta(minutes=10))]

    src._fetch = fetch
    first = asyncio.run(src.poll(None))
    assert [a["id"] for a in first] == ["tg-10"]
    assert src.healthy

    clock["now"] += 3
    assert asyncio.run(src.poll(None)) == []
    assert src.healthy
