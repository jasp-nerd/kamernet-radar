"""Postgres persistence layer (psycopg3)."""

from __future__ import annotations

import json
import logging
from datetime import date, datetime
from typing import Any
from zoneinfo import ZoneInfo

try:
    import psycopg
    from psycopg import Connection

    HAS_PSYCOPG = True
except ImportError:
    HAS_PSYCOPG = False
    Connection = Any  # type: ignore[assignment,misc]

log = logging.getLogger(__name__)


SCHEMA_VERSION = 2
AMSTERDAM = ZoneInfo("Europe/Amsterdam")


def _parse_dt(value: str | None) -> datetime | None:
    """Parse a Kamernet timestamp.

    Two quirks: times carry no timezone but are Amsterdam local time, and landlord dates
    come as DD/MM/YYYY while everything else is ISO 8601.
    """
    if not value:
        return None
    try:
        if value[2:3] == "/":
            parsed = datetime.strptime(value[:10], "%d/%m/%Y")
        else:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=AMSTERDAM)


def _parse_date(value: str | None) -> date | None:
    parsed = _parse_dt(value)
    return parsed.date() if parsed else None


_PLAIN_COLUMNS = (
    "latitude", "longitude", "tenant_gender", "tenant_status", "tenant_languages", "housemates",
    "housemates_gender", "ideal_period", "extra_costs", "registration_cost", "wws_points",
    "shared_bathroom", "shared_kitchen", "living_room", "internet", "photo_count", "has_video",
    "landlord_id", "landlord_type",
)  # fmt: skip


def _listing_to_params(listing: dict) -> dict:
    return {
        "listing_id": listing.get("listingId"),
        "street": listing.get("street"),
        "city": listing.get("city"),
        "city_slug": listing.get("citySlug"),
        "street_slug": listing.get("streetSlug"),
        "postal_code": listing.get("postal_code"),
        "house_number": listing.get("house_number"),
        "house_number_addition": listing.get("house_number_addition"),
        "listing_type": listing.get("listingType"),
        "furnishing_id": listing.get("furnishingId"),
        "total_rental_price": listing.get("totalRentalPrice"),
        "surface_area": listing.get("surfaceArea"),
        "deposit": listing.get("deposit"),
        "utilities_included": listing.get("utilitiesIncluded"),
        "num_bedrooms": listing.get("num_bedrooms"),
        "num_rooms": listing.get("num_rooms"),
        "energy_label_id": listing.get("energy_label_id"),
        "pets_allowed": listing.get("pets_allowed"),
        "smoking_allowed": listing.get("smoking_allowed"),
        "registration_allowed": listing.get("registration_allowed"),
        "min_age": listing.get("min_age"),
        "max_age": listing.get("max_age"),
        "suitable_for_persons": listing.get("suitable_for_persons"),
        "availability_start": _parse_date(listing.get("availabilityStartDate")),
        "availability_end": _parse_date(listing.get("availabilityEndDate")),
        "detailed_title": listing.get("detailed_title"),
        "detailed_description": listing.get("detailed_description"),
        "thumbnail_url": listing.get("thumbnailUrl"),
        "full_preview_image_url": listing.get("resizedFullPreviewImageUrl")
        or listing.get("fullPreviewImageUrl"),
        "additional_images": json.dumps(listing["additional_images"])
        if listing.get("additional_images")
        else None,
        "landlord_name": listing.get("landlord_name"),
        "landlord_verified": listing.get("landlord_verified"),
        "landlord_response_rate": listing.get("landlord_response_rate"),
        "landlord_response_time": listing.get("landlord_response_time"),
        "landlord_member_since": _parse_dt(listing.get("landlord_member_since")),
        "landlord_last_seen": _parse_dt(listing.get("landlord_last_seen")),
        "landlord_active_listings": listing.get("landlord_active_listings"),
        "create_date": _parse_dt(listing.get("create_date") or listing.get("createDate")),
        "publish_date": _parse_dt(listing.get("publish_date") or listing.get("publishDate")),
        "is_new_advert": listing.get("isNewAdvert"),
        "is_top_advert": listing.get("isTopAdvert"),
        "viewing_date": _parse_date(listing.get("viewing_date")),
        "details_at": datetime.now(AMSTERDAM) if listing.get("has_details") else None,
        "tags": json.dumps(listing["tags"]) if listing.get("tags") is not None else None,
        **{column: listing.get(column) for column in _PLAIN_COLUMNS},
    }


_COLUMNS = tuple(_listing_to_params({}))
# A later, less complete sighting (say a detail page that failed to load) never wipes a value.
UPSERT_SQL = f"""
INSERT INTO listings ({", ".join(_COLUMNS)})
VALUES ({", ".join(f"%({c})s" for c in _COLUMNS)})
ON CONFLICT (listing_id) DO UPDATE SET
    {", ".join(f"{c} = COALESCE(EXCLUDED.{c}, listings.{c})" for c in _COLUMNS if c != "listing_id")},
    last_seen_at = NOW(), updated_at = NOW(), disappeared_at = NULL
"""


# v1 stored Amsterdam local times as if they were UTC, rewrote eight indexes on every
# sighting, and logged one row per minute. This fixes the times and folds the log into hours.
_MIGRATE_V2 = """
UPDATE listings SET
    create_date  = (create_date  AT TIME ZONE 'UTC') AT TIME ZONE 'Europe/Amsterdam',
    publish_date = (publish_date AT TIME ZONE 'UTC') AT TIME ZONE 'Europe/Amsterdam';
DROP INDEX IF EXISTS idx_listings_price, idx_listings_type, idx_listings_city, idx_listings_last_seen,
    idx_listings_active, idx_listings_surface_area, idx_listings_ai_score, idx_snapshots_captured;
CREATE TEMP TABLE hourly ON COMMIT DROP AS
    SELECT min(started_at) AS started_at, max(finished_at) AS finished_at,
           sum(total_found)::int AS total_found, sum(new_found)::int AS new_found,
           count(*)::int AS checks, (count(*) FILTER (WHERE errors <> ''))::int AS failed,
           max(errors) AS errors
    FROM scrape_runs GROUP BY date_trunc('hour', started_at);
TRUNCATE scrape_runs RESTART IDENTITY;
INSERT INTO scrape_runs (started_at, finished_at, total_found, new_found, checks, failed, errors)
    SELECT * FROM hourly ORDER BY started_at;
"""


class Database:
    """Thin wrapper around a psycopg3 connection with the queries we use."""

    def __init__(self, url: str | None) -> None:
        if not HAS_PSYCOPG:
            raise RuntimeError("psycopg (v3) is not installed. Run `pip install 'psycopg[binary]'`.")
        if not url:
            raise ValueError("DATABASE_URL is required to use Database.")
        self.url = url
        self._conn: Connection | None = None
        self._connect()

    def _connect(self) -> None:
        try:
            self._conn = psycopg.connect(self.url, autocommit=True, connect_timeout=10)
            log.info("connected to postgres")
        except Exception as exc:
            log.error("db connect failed: %s", exc)
            self._conn = None

    def _cursor(self):
        if self._conn is None or self._conn.closed:
            self._connect()
        if self._conn is None:
            raise RuntimeError("no database connection available")
        return self._conn.cursor()

    # ── Listings ──

    def known_prices(self) -> dict[int, int]:
        """Every listing id we have ever stored, with its last known rent."""
        with self._cursor() as cur:
            cur.execute("SELECT listing_id, COALESCE(total_rental_price, 0) FROM listings")
            return dict(cur.fetchall())

    def upsert_listing(self, listing: dict) -> None:
        """Store a listing, plus a history row if its price or size is new or changed."""
        params = _listing_to_params(listing)
        with self._cursor() as cur, self._conn.transaction():
            cur.execute(
                "SELECT total_rental_price, surface_area FROM listings WHERE listing_id = %(listing_id)s",
                params,
            )
            before = cur.fetchone()
            cur.execute(UPSERT_SQL, params)
            now = (params["total_rental_price"], params["surface_area"])
            if before and now[0] and before != now:
                cur.execute(
                    "INSERT INTO listing_snapshots (listing_id, total_rental_price, surface_area) "
                    "VALUES (%s, %s, %s)",
                    (params["listing_id"], *before),
                )

    def update_ai_score(self, listing_id: int, score: int, reasoning: str) -> None:
        with self._cursor() as cur:
            cur.execute(
                "UPDATE listings SET ai_score = %s, ai_score_reasoning = %s WHERE listing_id = %s",
                (score, reasoning, listing_id),
            )

    def untagged(self, limit: int) -> list[dict]:
        with self._cursor() as cur:
            cur.execute(
                "SELECT listing_id, detailed_title, detailed_description, total_rental_price "
                "FROM listings WHERE tags IS NULL ORDER BY listing_id DESC LIMIT %s",
                (limit,),
            )
            keys = ("listingId", "detailed_title", "detailed_description", "totalRentalPrice")
            return [dict(zip(keys, row, strict=True)) for row in cur.fetchall()]

    def save_tags(self, tags: dict[int, dict | None]) -> int:
        rows = [(json.dumps(value), key) for key, value in tags.items() if value is not None]
        with self._cursor() as cur, self._conn.transaction():
            cur.executemany("UPDATE listings SET tags = %s WHERE listing_id = %s", rows)
        return len(rows)

    # ── Sitemap sweep ──

    def listing_states(self) -> dict[int, dict]:
        with self._cursor() as cur:
            cur.execute("SELECT listing_id, first_seen_at, disappeared_at, details_at FROM listings")
            return {
                row[0]: {"first_seen": row[1], "gone": row[2] is not None, "details_at": row[3]}
                for row in cur.fetchall()
            }

    def set_online_status(self, online: list[int], gone: list[int], back: list[int]) -> None:
        """Rows are only rewritten when something changed, plus one last_seen_at bump a day."""
        with self._cursor() as cur, self._conn.transaction():
            cur.execute(
                "UPDATE listings SET disappeared_at = NOW(), updated_at = NOW() WHERE listing_id = ANY(%s)",
                (gone,),
            )
            cur.execute(
                "UPDATE listings SET disappeared_at = NULL, last_seen_at = NOW(), updated_at = NOW() "
                "WHERE listing_id = ANY(%s)",
                (back,),
            )
            cur.execute(
                "UPDATE listings SET last_seen_at = NOW() "
                "WHERE listing_id = ANY(%s) AND last_seen_at < NOW() - INTERVAL '20 hours'",
                (online,),
            )

    def save_market_snapshot(self, live_total: int, live_by_city: dict, market: dict) -> None:
        with self._cursor() as cur:
            cur.execute(
                "INSERT INTO market_snapshots (day, live_total, live_by_city, search_total, seekers, avg_rent) "
                "VALUES ((NOW() AT TIME ZONE 'Europe/Amsterdam')::date, %s, %s, %s, %s, %s) "
                "ON CONFLICT (day) DO UPDATE SET live_total = EXCLUDED.live_total, "
                "live_by_city = EXCLUDED.live_by_city, "
                "search_total = COALESCE(EXCLUDED.search_total, market_snapshots.search_total), "
                "seekers = COALESCE(EXCLUDED.seekers, market_snapshots.seekers), "
                "avg_rent = COALESCE(EXCLUDED.avg_rent, market_snapshots.avg_rent)",
                (
                    live_total,
                    json.dumps(live_by_city),
                    market.get("search_total"),
                    market.get("seekers"),
                    json.dumps(market["avg_rent"]) if market.get("avg_rent") else None,
                ),
            )

    def last_live_total(self) -> int | None:
        with self._cursor() as cur:
            cur.execute("SELECT live_total FROM market_snapshots ORDER BY day DESC LIMIT 1")
            row = cur.fetchone()
            return row[0] if row else None

    # ── Scrape runs ──

    def log_hours(self, hours: list[dict]) -> None:
        with self._cursor() as cur, self._conn.transaction():
            cur.executemany(
                "INSERT INTO scrape_runs (started_at, finished_at, total_found, new_found, checks, failed, errors) "
                "VALUES (to_timestamp(%(start)s), to_timestamp(%(end)s), %(found)s, %(new)s, %(checks)s, "
                "%(failed)s, %(error)s)",
                hours,
            )

    # ── Telegram subscribers ──

    def get_telegram_subscribers(self) -> list[int]:
        try:
            with self._cursor() as cur:
                cur.execute("SELECT chat_id FROM telegram_subscribers")
                return [row[0] for row in cur.fetchall()]
        except Exception as exc:
            log.warning("load subscribers failed: %s", exc)
            return []

    def add_telegram_subscriber(self, chat_id: int, username: str, first_name: str) -> bool:
        try:
            with self._cursor() as cur:
                cur.execute(
                    "INSERT INTO telegram_subscribers (chat_id, username, first_name) "
                    "VALUES (%s, %s, %s) ON CONFLICT (chat_id) DO NOTHING",
                    (chat_id, username, first_name),
                )
                return (cur.rowcount or 0) > 0
        except Exception as exc:
            log.warning("add subscriber failed: %s", exc)
            return False

    def remove_telegram_subscriber(self, chat_id: int) -> bool:
        try:
            with self._cursor() as cur:
                cur.execute(
                    "DELETE FROM telegram_subscribers WHERE chat_id = %s",
                    (chat_id,),
                )
                return (cur.rowcount or 0) > 0
        except Exception as exc:
            log.warning("remove subscriber failed: %s", exc)
            return False

    # ── Schema ──

    def migrate(self, schema_sql: str) -> None:
        """Create or upgrade the schema. Safe to run on every start."""
        with self._cursor() as cur:
            cur.execute("SELECT to_regclass('listings') IS NOT NULL, to_regclass('radar_meta') IS NOT NULL")
            existing, has_meta = cur.fetchone()
            version = 0
            if has_meta:
                cur.execute("SELECT value FROM radar_meta WHERE key = 'schema_version'")
                row = cur.fetchone()
                version = int(row[0]) if row else 0
            if version >= SCHEMA_VERSION:
                return
            with self._conn.transaction():
                cur.execute(schema_sql)
                if existing:
                    log.info("upgrading database to schema version %d", SCHEMA_VERSION)
                    cur.execute(_MIGRATE_V2)
                cur.execute(
                    "INSERT INTO radar_meta VALUES ('schema_version', %s) "
                    "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value",
                    (str(SCHEMA_VERSION),),
                )
            if existing:  # hand the freed space back to the disk; cannot run in a transaction
                cur.execute("VACUUM (FULL, ANALYZE) listings")

    def close(self) -> None:
        if self._conn and not self._conn.closed:
            self._conn.close()
