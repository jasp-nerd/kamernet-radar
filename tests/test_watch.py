import json

import pytest

from radar.http import HttpError
from radar.watch import Watcher, is_quiet

CONFIG = {
    "profile": "test",
    "search": {
        "city_slug": "huurwoningen-amsterdam", "radius_km": 10, "min_size": 0, "max_rent": 0,
        "sort": "newest", "listing_types": [1, 2, 4, 8, 16],
    },
    "prices": {"1": 900, "2": 1200},
    "user_agent": "test",
    "interval": [50, 70],
    "quiet_hours": "20-8",
    "quiet_interval": 600,
    "sweep_hours": 0,
    "telegram_token": None,
}  # fmt: skip


def _page(*listings, build="b1"):
    block = {"listings": [{"listingId": i, "totalRentalPrice": p, "listingType": 1} for i, p in listings]}
    return json.dumps(
        {"pageProps": {"findListingsResponse": block, "activeTenantsCount": 7}, "buildId": build},
        separators=(",", ":"),
    ).encode()


class FakeClient:
    def __init__(self, *responses):
        self.responses, self.urls = list(responses), []

    def get(self, url):
        self.urls.append(url)
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


def _watcher(client, fail=False):
    calls = []

    def worker(task, payload=None, wait=True):
        calls.append((task, json.loads(json.dumps(payload))))
        if fail:
            raise RuntimeError("boom")

    return Watcher(CONFIG, worker=worker, client=client), calls


def test_nothing_new_starts_no_worker():
    watcher, calls = _watcher(FakeClient(_page((1, 900), (2, 1200))))
    watcher.tick()
    assert calls == []
    assert watcher.market["seekers"] == 7


def test_new_and_changed_listings_go_to_the_worker_once():
    page = _page((1, 850), (3, 700))
    watcher, calls = _watcher(FakeClient(page, page))
    watcher.tick()
    watcher.tick()
    assert len(calls) == 1
    assert [x["listingId"] for x in calls[0][1]["new"]] == [3]
    assert [x["listingId"] for x in calls[0][1]["changed"]] == [1]


def test_failed_worker_means_retry():
    page = _page((3, 700))
    watcher, calls = _watcher(FakeClient(page, page), fail=True)
    watcher.tick()
    watcher.tick()
    assert len(calls) == 2


def test_uses_data_route_and_recovers_from_a_new_build():
    client = FakeClient(_page((1, 900)), _page((1, 900)), HttpError("gone", 404), _page((1, 900), build="b2"))
    watcher, _ = _watcher(client)
    for _ in range(3):
        watcher.tick()
    assert "/_next/data/b1/" in client.urls[1]
    assert "/_next/data/" not in client.urls[3]
    assert watcher.poller.build_id == "b2"


def test_network_failure_is_counted_not_raised():
    watcher, calls = _watcher(FakeClient(HttpError("timeout")))
    watcher.tick()
    watcher.flush()
    assert calls[0][1]["hours"][0]["failed"] == 1


@pytest.mark.parametrize(
    "hour,window,quiet",
    [
        (3, "20-8", True),
        (20, "20-8", True),
        (8, "20-8", False),
        (12, "20-8", False),
        (3, "1-5", True),
        (3, "", False),
    ],
)
def test_quiet_hours(hour, window, quiet):
    assert is_quiet(hour, window) is quiet


def test_watcher_stays_free_of_heavy_imports():
    import subprocess
    import sys

    code = (
        "import sys, radar.cli, radar.watch;"
        "print([m for m in ('requests', 'psycopg', 'pydantic', 'yaml', 'apprise') if m in sys.modules])"
    )
    assert subprocess.run([sys.executable, "-c", code], capture_output=True, text=True).stdout.strip() == "[]"
