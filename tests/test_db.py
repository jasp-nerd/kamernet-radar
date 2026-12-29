"""Pure parsing tests, plus integration tests that run when TEST_DATABASE_URL is set."""

import io
import os
from pathlib import Path

import pytest

from radar.db import Database, _parse_date, _parse_dt

SCHEMA = (Path(__file__).parent.parent / "schema.sql").read_text()
V1_LISTING = "INSERT INTO listings (listing_id, publish_date) VALUES (1, '2026-07-01 10:00+00')"


def test_times_are_amsterdam_local():
    assert _parse_dt("2026-07-01T12:00:00").utcoffset().total_seconds() == 7200
    assert _parse_dt("2026-12-01T12:00:00.123").utcoffset().total_seconds() == 3600
    assert _parse_dt("2026-12-01T12:00:00Z").utcoffset().total_seconds() == 0


def test_landlord_dates_are_day_first():
    assert _parse_date("30/07/2016").isoformat() == "2016-07-30"
    assert _parse_dt("") is None
    assert _parse_dt("nonsense") is None


@pytest.fixture
def db():
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip("TEST_DATABASE_URL not set")
    database = Database(url)
    with database._cursor() as cur:
        cur.execute("SELECT current_database()")
        assert "test" in cur.fetchone()[0], "refusing to wipe a database without 'test' in its name"
        cur.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public")
    yield database
    database.close()


def _one(db, query):
    with db._cursor() as cur:
        cur.execute(query)
        return cur.fetchone()


def test_upgrade_from_v1_runs_once(db):
    with db._cursor() as cur:
        cur.execute(SCHEMA)
        cur.execute("DROP TABLE radar_meta")
        cur.execute(V1_LISTING)
        cur.execute(
            "INSERT INTO scrape_runs (started_at, total_found, new_found, errors) VALUES "
            "('2026-07-01 10:01+00', 24, 1, NULL), ('2026-07-01 10:02+00', 0, 0, 'x'), "
            "('2026-07-01 11:02+00', 24, 0, NULL)"
        )
    db.migrate(SCHEMA)
    db.migrate(SCHEMA)  # second start must not shift the times again
    # Stored as 10:00 UTC, but Kamernet meant 10:00 in Amsterdam, which is 08:00 UTC in July.
    assert _one(db, "SELECT to_char(publish_date AT TIME ZONE 'UTC', 'HH24:MI') FROM listings") == ("08:00",)
    assert _one(db, "SELECT count(*), sum(checks), sum(total_found), sum(failed) FROM scrape_runs") == (
        2,
        3,
        48,
        1,
    )


def test_history_and_partial_updates(db):
    db.migrate(SCHEMA)
    full = {
        "listingId": 5,
        "totalRentalPrice": 900,
        "surfaceArea": 12,
        "deposit": 500,
        "landlord_verified": True,
    }
    db.upsert_listing(full)
    db.upsert_listing({"listingId": 5, "totalRentalPrice": 900, "surfaceArea": 12})
    db.upsert_listing({"listingId": 5, "totalRentalPrice": 850, "surfaceArea": 12})
    row = _one(db, "SELECT total_rental_price, deposit, landlord_verified FROM listings")
    assert row == (850, 500, True)
    assert _one(db, "SELECT count(*), max(total_rental_price) FROM listing_snapshots") == (1, 900)


def test_export_hides_personal_data_by_default(db):
    from radar.export import export

    db.migrate(SCHEMA)
    db.upsert_listing({"listingId": 5, "landlord_name": "Jan", "house_number": "12", "street": "Damrak"})
    out = io.StringIO()
    assert export(db, "csv", out) == 1
    assert "Damrak" in out.getvalue() and "Jan" not in out.getvalue()
