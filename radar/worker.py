"""The heavy half of the scraper: database, AI and notifications.

Runs as a short-lived process that the watcher starts when there is something to do. All
the big dependencies (psycopg, pydantic, requests, apprise) are loaded only here, so their
memory goes back to the system as soon as the work is done.
"""

from __future__ import annotations

import logging
import time
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

from radar import ai, fetch, match, tags
from radar.config import Settings
from radar.db import Database
from radar.http import Client, HttpError
from radar.notify import build_notifiers
from radar.profile import Profile

log = logging.getLogger(__name__)

SCHEMA_PATH = Path(__file__).resolve().parent.parent / "schema.sql"
DETAIL_PAUSE = 1.5  # seconds between detail pages
SWEEP_DETAIL_LIMIT = 60  # detail pages per sweep
SITEMAP_GRACE = timedelta(hours=36)  # new ads take a while to show up in the sitemap


class Worker:
    def __init__(
        self, settings: Settings, profile: Profile, db: Database | None, dry_run: bool = False
    ) -> None:
        self.settings = settings
        self.profile = profile
        self.db = None if dry_run else db
        self.dry_run = dry_run
        self.client = Client(settings.user_agent)

    # ── Start-up ──

    def bootstrap(self) -> dict:
        """Everything the watcher needs, as plain JSON values."""
        prices = {}
        if self.db:
            self.db.migrate(SCHEMA_PATH.read_text(encoding="utf-8"))
            prices = self.db.known_prices()
        s = self.settings
        telegram = bool(s.telegram_bot_token and s.telegram_password and self.db)
        return {
            "profile": self.profile.name,
            "search": vars(self.profile.search),
            "prices": prices,
            "user_agent": s.user_agent,
            "interval": [s.check_interval_min, s.check_interval_max],
            "quiet_hours": s.quiet_hours,
            "quiet_interval": s.quiet_interval,
            "sweep_hours": s.sweep_hours if self.db else 0,
            "telegram_token": s.telegram_bot_token if telegram else None,
        }

    # ── New and changed listings ──

    def process(self, batch: dict) -> None:
        """Handle one batch: {"new": [...], "changed": [...], "hours": [...]}."""
        if self.db and batch.get("hours"):
            self.db.log_hours(batch["hours"])
        for listing in batch.get("changed") or []:
            log.info("price changed: %s → €%s", listing.get("listingId"), listing.get("totalRentalPrice"))
            if self.db:
                self.db.upsert_listing(listing)

        new = batch.get("new") or []
        if not new:
            return
        listings = []
        for index, item in enumerate(new):
            if index:
                time.sleep(DETAIL_PAUSE)
            listings.append(fetch.enrich(item, self.client))
        self._tag(listings)
        # Stored before scoring and sending: if either fails, the listing is not lost.
        if self.db:
            for listing in listings:
                self.db.upsert_listing(listing)

        wanted = []
        for listing in listings:
            reasons = match.conflicts(listing, self.profile.tenant)
            log.info(
                "  · %s, %s — €%s (id=%s)%s",
                listing.get("street"),
                listing.get("city"),
                listing.get("totalRentalPrice"),
                listing.get("listingId"),
                f" skipped: {', '.join(reasons)}" if reasons else "",
            )
            if not reasons:
                listing["warnings"] = match.warnings(listing)
                wanted.append(listing)
        self._score(wanted)
        if self.dry_run:
            log.info("dry-run: not sending %d listings", len(wanted))
        elif wanted:
            build_notifiers(self.settings, self.db).send_listings(wanted)

    def _tag(self, listings: list[dict]) -> None:
        s = self.settings
        if not (s.openrouter_api_key and s.decision_model):
            return
        found = tags.tag_many(listings, s.openrouter_api_key, s.decision_model)
        for listing in listings:
            listing["tags"] = found[listing["listingId"]]

    def _score(self, listings: list[dict]) -> None:
        s = self.settings
        if not (s.openrouter_api_key and s.openrouter_model):
            return
        for index, listing in enumerate(listings):
            if index:
                time.sleep(1)  # free-tier rate limit cushion
            score, reasoning = ai.score_listing(
                listing, self.profile, s.openrouter_api_key, s.openrouter_model, s.openrouter_fallback_model
            )
            if score is None:
                continue
            listing["ai_score"], listing["ai_score_reasoning"] = score, reasoning
            if self.db:
                self.db.update_ai_score(listing["listingId"], score, reasoning or "")

    def telegram(self) -> None:
        build_notifiers(self.settings, self.db).process_commands()

    # ── Sitemap sweep ──

    def sweep(self, market: dict | None = None) -> None:
        """Compare what we know with the full list of live ads.

        Marks ads that went offline or came back, re-reads ads that were edited, picks up
        ads in our city that never made it to page 1, and stores today's market totals.
        """
        if not self.db:
            return
        try:
            live = fetch.fetch_sitemap(self.client)
        except HttpError as exc:
            log.warning("sitemap fetch failed: %s", exc)
            return
        previous = self.db.last_live_total()
        if len(live) < max(200, (previous or 0) // 2):
            log.warning("sitemap has only %d listings (was %s), ignoring it", len(live), previous)
            return

        states = self.db.listing_states()
        plan = plan_sweep(live, states, self._home_city(), datetime.now(timezone.utc))
        self.db.set_online_status(plan["online"], plan["gone"], plan["back"])
        self.db.save_market_snapshot(len(live), count_by_city(live), market or {})

        todo = plan["fetch"][:SWEEP_DETAIL_LIMIT]
        log.info(
            "sweep: %d live nationwide, %d went offline, %d back, reading %d of %d pages",
            len(live), len(plan["gone"]), len(plan["back"]), len(todo), len(plan["fetch"]),
        )  # fmt: skip
        missed = []
        for index, listing_id in enumerate(todo):
            if index:
                time.sleep(DETAIL_PAUSE)
            details = fetch.fetch_details(live[listing_id]["url"], self.client)
            if not details:
                continue
            if listing_id not in states:
                missed.append(details)
            self.db.upsert_listing(details)
        if missed:
            self._tag(missed)
            self.db.save_tags({item["listingId"]: item.get("tags") for item in missed})
        self.tag_backlog(200)

    def _home_city(self) -> str:
        """'huurwoningen-amsterdam' → 'amsterdam', the form the sitemap uses."""
        return self.profile.search.city_slug.split("-", 1)[-1]

    def tag_backlog(self, limit: int) -> int:
        """Tag stored listings that have no tags yet. Returns how many were done."""
        s = self.settings
        if not (self.db and s.openrouter_api_key and s.decision_model):
            return 0
        done = 0
        while done < limit:
            batch = self.db.untagged(min(200, limit - done))
            if not batch:
                break
            saved = self.db.save_tags(tags.tag_many(batch, s.openrouter_api_key, s.decision_model, workers=8))
            done += saved
            log.info("tagged %d listings", done)
            if saved < len(batch):  # some calls failed; leave the rest for the next sweep
                break
        return done


def plan_sweep(live: dict[int, dict], states: dict[int, dict], city: str, now: datetime) -> dict:
    """Decide what a sweep should do. Pure function, so it is easy to test."""
    plan: dict[str, list[int]] = {"online": [], "gone": [], "back": [], "fetch": []}
    for listing_id, state in states.items():
        if listing_id in live:
            plan["back" if state["gone"] else "online"].append(listing_id)
        elif not state["gone"] and now - state["first_seen"] > SITEMAP_GRACE:
            plan["gone"].append(listing_id)
    for listing_id, entry in live.items():
        state = states.get(listing_id)
        if state is None:
            if entry["city_slug"] == city:
                plan["fetch"].append(listing_id)
        elif state["details_at"] is None or _parse_utc(entry["lastmod"]) > state["details_at"]:
            plan["fetch"].append(listing_id)
    plan["fetch"].sort(reverse=True)  # newest first
    return plan


def _parse_utc(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def count_by_city(live: dict[int, dict]) -> dict[str, list[int]]:
    counts: dict[str, list[int]] = defaultdict(lambda: [0, 0, 0, 0])
    for entry in live.values():
        counts[entry["city_slug"]][{1: 0, 2: 1, 4: 2}.get(entry["type"], 3)] += 1
    return dict(counts)
