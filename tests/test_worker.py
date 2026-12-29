from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from radar import ai
from radar.worker import Worker, count_by_city, plan_sweep

NOW = datetime(2026, 12, 29, 12, tzinfo=timezone.utc)
OLD = NOW - timedelta(days=5)


def _live(city="amsterdam", kind=1, lastmod="2026-12-20T10:00:00Z"):
    return {"url": "u", "type": kind, "city_slug": city, "lastmod": lastmod}


def _state(gone=False, first_seen=OLD, details_at=NOW):
    return {"gone": gone, "first_seen": first_seen, "details_at": details_at}


def test_plan_sweep():
    live = {
        1: _live(),  # known, online, unchanged
        2: _live(),  # wrongly marked gone
        3: _live(lastmod="2026-12-30T10:00:00Z"),  # edited since we read it
        4: _live(),  # never read in detail
        5: _live(),  # missed on page 1
        6: _live(city="groningen"),  # not our city
    }
    states = {
        1: _state(),
        2: _state(gone=True),
        3: _state(),
        4: _state(details_at=None),
        7: _state(),  # no longer in the sitemap
        8: _state(first_seen=NOW - timedelta(hours=3)),  # too new to be in the sitemap
        9: _state(gone=True),  # already known to be gone
    }
    plan = plan_sweep(live, states, "amsterdam", NOW)
    assert plan == {"online": [1, 3, 4], "gone": [7], "back": [2], "fetch": [5, 4, 3]}


def test_count_by_city():
    live = {1: _live(), 2: _live(kind=2), 3: _live(kind=8), 4: _live(city="delft", kind=4)}
    assert count_by_city(live) == {"amsterdam": [1, 1, 0, 1], "delft": [0, 0, 1, 0]}


@pytest.mark.parametrize("model, calls", [("some/model", 1), ("", 0)])
def test_empty_model_turns_off_scoring(monkeypatch, model, calls):
    seen = []
    monkeypatch.setattr(ai, "score_listing", lambda *args: seen.append(args) or (80, "fine"))
    settings = SimpleNamespace(
        openrouter_api_key="k", openrouter_model=model, openrouter_fallback_model="other"
    )
    worker = SimpleNamespace(settings=settings, profile=None, db=None)
    listing = {"listingId": 1}
    Worker._score(worker, [listing])
    assert len(seen) == calls
    assert ("ai_score" in listing) == bool(calls)
