"""One alert that raises must not change the warning memory for the others."""

from unittest.mock import AsyncMock

import pytest

from src.core.relay_ingest import ingest_relay_batch
from test_warning_memory import FIRST_WAVE, _alerts, _events, _world, needs_city_data

WARNINGS = {36548, 36549, 36550, 36551}
SECOND_WAVE = 36553


async def _replay(batches, bad=(), restored=False):
    """Ingest the real posts in these batches; the posts in `bad` raise in the analysis."""
    dm, engine, processor, store, db = await _world()
    alerts = dict(_alerts())
    bad_towns = [alerts[pid]["cities"] for pid in bad]
    process = processor.process

    async def fail_for_bad(a_type, cities, **kwargs):
        if cities in bad_towns:
            raise ValueError("bad alert")
        return await process(a_type, cities, **kwargs)

    processor.process = fail_for_bad
    failed = []
    for pids in batches:
        batch = [alerts[pid] for pid in pids]
        if restored and max(pids) <= FIRST_WAVE:
            batch = [dict(a, restored=True) for a in batch]
        await ingest_relay_batch(
            store, batch, dm, processor, db, None, batch[-1]["postedAt"], failed=failed
        )
    assert {a["id"] for a in failed} == {f"tg-{pid}" for pid in bad}
    return store, await _events(store, engine)


BATCHES = [[*sorted(WARNINGS), FIRST_WAVE], range(SECOND_WAVE, 36560)]


@needs_city_data
@pytest.mark.parametrize("restored", [False, True])
@pytest.mark.parametrize("bad", [WARNINGS, {36549}, {FIRST_WAVE}], ids=["warnings", "one", "wave"])
async def test_good_alerts_keep_their_origin_when_one_fails(restored, bad):
    _store, clean = await _replay(BATCHES, restored=restored)
    store, events = await _replay(BATCHES, bad, restored=restored)
    assert clean["tg-36553"] == events["tg-36553"] == (276, ["Iran"])
    assert events == {k: v for k, v in clean.items() if int(k[3:]) not in bad}
    assert not any(f"tg-{pid}" in store for pid in bad)


@needs_city_data
async def test_all_clear_that_fails_still_ends_the_warning_memory(monkeypatch):
    dm, _engine, processor, store, db = await _world()
    alerts = dict(_alerts())
    warnings = [alerts[pid] for pid in sorted(WARNINGS)]
    now = alerts[SECOND_WAVE]["postedAt"]
    await ingest_relay_batch(store, warnings, dm, processor, db, None, now)
    towns = alerts[SECOND_WAVE]["cities"]
    assert store.was_warned(towns, now)
    monkeypatch.setattr(
        "src.core.relay_ingest.end_event", AsyncMock(side_effect=RuntimeError("database"))
    )
    clear = {"id": "c", "type": "newsFlash", "cities": [], "instructions": "האירוע הסתיים"}
    failed = []
    await ingest_relay_batch(store, [clear], dm, processor, db, None, now, failed=failed)
    assert failed == [clear] and not store.was_warned(towns, now)
