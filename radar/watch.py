"""The always-on half of the scraper.

Polls page 1 and does nothing else. It imports only the standard library, holds a set of
known ids, and writes nothing while nothing is new. Real work goes to a short-lived worker
process (see radar/worker.py).
"""

from __future__ import annotations

import json
import logging
import os
import random
import signal
import subprocess
import sys
import time
from collections.abc import Callable
from types import SimpleNamespace

from radar.fetch import SearchPoller
from radar.http import Client, HttpError

log = logging.getLogger(__name__)

HEARTBEAT = "/tmp/radar-alive"  # touched every poll, read by the Docker health check


def run_worker(task: str, payload: dict | None = None, *, wait: bool = True):
    """Run `python -m radar worker <task>` with JSON on stdin."""
    process = subprocess.Popen(
        [sys.executable, "-m", "radar", "worker", task],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE if wait else subprocess.DEVNULL,
    )
    if not wait:
        process.stdin.write(json.dumps(payload or {}).encode())
        process.stdin.close()
        return process
    output, _ = process.communicate(json.dumps(payload or {}).encode())
    if process.returncode:
        raise RuntimeError(f"worker '{task}' exited with status {process.returncode}")
    return json.loads(output) if output.strip() else None


class Watcher:
    def __init__(self, config: dict, worker: Callable = run_worker, client: Client | None = None) -> None:
        self.config = config
        self.worker = worker
        self.client = client or Client(config["user_agent"])
        self.poller = SearchPoller(self.client, SimpleNamespace(**config["search"]))
        self.prices: dict[int, int] = {int(k): v for k, v in config["prices"].items()}
        self.hours: list[dict] = []
        self.market: dict = {}
        self.next_sweep = time.monotonic() + 120 if config["sweep_hours"] else None
        self.sweeper: subprocess.Popen | None = None

    # ── One poll ──

    def tick(self) -> None:
        self._check_telegram()
        try:
            result = self.poller.poll()
        except HttpError as exc:
            log.warning("poll failed: %s", exc)
            self._count(failed=1, error=str(exc)[:200])
            return
        self.market = result["market"]
        listings = [item for item in result["listings"] if item.get("listingId")]
        new, changed = [], []
        for item in {item["listingId"]: item for item in listings}.values():
            known = self.prices.get(item["listingId"])
            if known is None:
                new.append(item)
            elif item.get("totalRentalPrice") and known != item["totalRentalPrice"]:
                changed.append(item)
        self._count(found=len(listings), new=len(new))
        if new or changed:
            log.info("%d listings on page 1, %d new, %d changed", len(listings), len(new), len(changed))
            self._hand_over(new, changed)

    def _hand_over(self, new: list[dict], changed: list[dict]) -> None:
        """Ids are remembered only after the worker succeeded, so a crash means a retry."""
        try:
            self.worker("process", {"new": new, "changed": changed, "hours": self._finished_hours()})
        except (OSError, RuntimeError) as exc:
            log.error("%s; will retry on the next check", exc)
            return
        self._drop_finished_hours()
        for item in (*new, *changed):
            self.prices[item["listingId"]] = item.get("totalRentalPrice") or 0

    # ── Hourly log, kept in memory and written along with other work ──

    def _count(self, found: int = 0, new: int = 0, failed: int = 0, error: str | None = None) -> None:
        now = int(time.time())
        if not self.hours or self.hours[-1]["start"] // 3600 != now // 3600:
            self.hours.append({"start": now, "found": 0, "new": 0, "checks": 0, "failed": 0, "error": None})
        hour = self.hours[-1]
        hour["end"] = now
        hour["checks"] += 1
        hour["found"] += found
        hour["new"] += new
        hour["failed"] += failed
        hour["error"] = error or hour["error"]

    def _finished_hours(self) -> list[dict]:
        return self.hours[:-1]

    def _drop_finished_hours(self) -> None:
        self.hours = self.hours[-1:]

    def flush(self) -> None:
        if self.hours:
            self.worker("process", {"hours": self.hours})
            self.hours = []

    # ── Side jobs ──

    def _check_telegram(self) -> None:
        token = self.config.get("telegram_token")
        if not token:
            return
        try:
            body = self.client.get(f"https://api.telegram.org/bot{token}/getUpdates?limit=1&timeout=0")
            if json.loads(body).get("result"):
                self.worker("telegram")
        except (HttpError, OSError, RuntimeError, ValueError):
            log.warning("telegram check failed")  # the exception text contains the bot token

    def _maybe_sweep(self) -> None:
        if self.sweeper and self.sweeper.poll() is not None:
            self.sweeper = None
        if self.next_sweep is None or self.sweeper or time.monotonic() < self.next_sweep:
            return
        self.next_sweep = time.monotonic() + self.config["sweep_hours"] * 3600
        # Not awaited: a sweep takes a few minutes and must not hold up new listings.
        payload = {"market": self.market, "hours": self._finished_hours()}
        self.sweeper = self.worker("sweep", payload, wait=False)
        self._drop_finished_hours()

    def pause(self, hour: int | None = None) -> float:
        hour = _amsterdam_hour() if hour is None else hour
        if is_quiet(hour, self.config["quiet_hours"]):
            return self.config["quiet_interval"] * random.uniform(0.9, 1.1)
        return random.uniform(*self.config["interval"])

    def run_forever(self) -> None:
        log.info(
            "watching %s (profile %s), %d known listings",
            self.config["search"]["city_slug"], self.config["profile"], len(self.prices),
        )  # fmt: skip
        signal.signal(signal.SIGTERM, _raise_exit)
        try:
            while True:
                try:
                    self.tick()
                    self._maybe_sweep()
                except Exception:
                    log.exception("unexpected error, carrying on")
                with open(HEARTBEAT, "w"):
                    pass
                time.sleep(self.pause())
        except (KeyboardInterrupt, SystemExit):
            log.info("stopping")
            signal.signal(signal.SIGTERM, signal.SIG_IGN)
            self.flush()


def _raise_exit(signum, frame) -> None:
    raise SystemExit(0)


def _amsterdam_hour() -> int:
    """Local hour via the C library; TZ is set in main(), so no timezone package is needed."""
    return time.localtime().tm_hour


def is_quiet(hour: int, window: str) -> bool:
    if not window:
        return False
    start, end = (int(part) for part in window.split("-"))
    return start <= hour < end if start < end else hour >= start or hour < end


def main() -> None:
    # POSIX rule instead of a zone name: works without tzdata installed.
    os.environ["TZ"] = "CET-1CEST,M3.5.0,M10.5.0/3"
    if hasattr(time, "tzset"):
        time.tzset()
    watcher = Watcher(run_worker("bootstrap"))
    watcher.run_forever()
