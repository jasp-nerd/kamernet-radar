-- Kamernet Radar — database schema
-- Run against any Postgres 13+ instance to create tables.
-- From the CLI: `python -m radar init-db`

-- ── Core listings ────────────────────────────────────────────────────

CREATE TABLE IF NOT EXISTS listings (
    listing_id               INTEGER PRIMARY KEY,
    street                   TEXT,
    city                     TEXT,
    city_slug                TEXT,
    street_slug              TEXT,
    postal_code              TEXT,
    house_number             TEXT,
    house_number_addition    TEXT,
    listing_type             SMALLINT,
    furnishing_id            SMALLINT,
    total_rental_price       INTEGER,
    surface_area             INTEGER,
    deposit                  INTEGER,
    utilities_included       BOOLEAN,
    num_bedrooms             SMALLINT,
    num_rooms                SMALLINT,
    energy_label_id          SMALLINT,
    pets_allowed             BOOLEAN,
    smoking_allowed          BOOLEAN,
    registration_allowed     BOOLEAN,
    min_age                  SMALLINT,
    max_age                  SMALLINT,
    suitable_for_persons     SMALLINT,
    availability_start       DATE,
    availability_end         DATE,
    detailed_title           TEXT,
    detailed_description     TEXT,
    thumbnail_url            TEXT,
    full_preview_image_url   TEXT,
    additional_images        JSONB,
    landlord_name            TEXT,
    landlord_verified        BOOLEAN DEFAULT FALSE,
    landlord_response_rate   SMALLINT,
    landlord_response_time   TEXT,
    landlord_member_since    TIMESTAMPTZ,
    landlord_last_seen       TIMESTAMPTZ,
    landlord_active_listings SMALLINT,
    create_date              TIMESTAMPTZ,
    publish_date             TIMESTAMPTZ,
    first_seen_at            TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    last_seen_at             TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    disappeared_at           TIMESTAMPTZ,
    is_new_advert            BOOLEAN DEFAULT FALSE,
    is_top_advert            BOOLEAN DEFAULT FALSE,
    ai_score                 INTEGER,
    ai_score_reasoning       TEXT,
    updated_at               TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- Idempotent upgrades for DBs created from an earlier schema revision.
ALTER TABLE listings
    ADD COLUMN IF NOT EXISTS ai_score           INTEGER,
    ADD COLUMN IF NOT EXISTS ai_score_reasoning TEXT,
    -- v2: everything else the detail page tells us
    ADD COLUMN IF NOT EXISTS details_at         TIMESTAMPTZ,  -- last time the detail page was read
    ADD COLUMN IF NOT EXISTS latitude           REAL,         -- of the postal code, not the door
    ADD COLUMN IF NOT EXISTS longitude          REAL,
    ADD COLUMN IF NOT EXISTS tenant_gender      SMALLINT,     -- 1 male, 2 female, 8 no preference
    ADD COLUMN IF NOT EXISTS tenant_status      SMALLINT,     -- bits: 1 student, 2 working student, 4 working, 8 job seeker
    ADD COLUMN IF NOT EXISTS tenant_languages   BIGINT,       -- bits: 1 Dutch, 2 English, higher bits other languages
    ADD COLUMN IF NOT EXISTS housemates         SMALLINT,
    ADD COLUMN IF NOT EXISTS housemates_gender  SMALLINT,
    ADD COLUMN IF NOT EXISTS ideal_period       SMALLINT,     -- 1 = 3 months, 2 = 6 months, 3 = 1 year, 4 = 2+ years
    ADD COLUMN IF NOT EXISTS extra_costs        INTEGER,      -- euros per month on top of the rent
    ADD COLUMN IF NOT EXISTS registration_cost  INTEGER,
    ADD COLUMN IF NOT EXISTS wws_points         SMALLINT,     -- legal rent points, if the landlord fills them in
    ADD COLUMN IF NOT EXISTS shared_bathroom    BOOLEAN,
    ADD COLUMN IF NOT EXISTS shared_kitchen     BOOLEAN,
    ADD COLUMN IF NOT EXISTS living_room        SMALLINT,     -- 1 shared, 2 private, 3 none
    ADD COLUMN IF NOT EXISTS internet           SMALLINT,     -- 1 yes, 2 no, 3 at extra cost
    ADD COLUMN IF NOT EXISTS viewing_date       DATE,
    ADD COLUMN IF NOT EXISTS photo_count        SMALLINT,
    ADD COLUMN IF NOT EXISTS has_video          BOOLEAN,
    ADD COLUMN IF NOT EXISTS landlord_id        INTEGER,
    ADD COLUMN IF NOT EXISTS landlord_type      SMALLINT,
    ADD COLUMN IF NOT EXISTS tags               JSONB;        -- facts read from the text, see radar/tags.py

-- One index is enough: the whole table fits in a few MB, and every extra index has to be
-- rewritten each time a listing changes.
CREATE INDEX IF NOT EXISTS idx_listings_first_seen ON listings (first_seen_at);

-- ── Price/surface history (the old values, one row per change) ──────────────────────────────────────────

CREATE TABLE IF NOT EXISTS listing_snapshots (
    id                 SERIAL PRIMARY KEY,
    listing_id         INTEGER NOT NULL REFERENCES listings(listing_id),
    total_rental_price INTEGER,
    surface_area       INTEGER,
    captured_at        TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_snapshots_listing ON listing_snapshots (listing_id);

-- ── Telegram subscribers ─────────────────────────────────────────────

CREATE TABLE IF NOT EXISTS telegram_subscribers (
    chat_id       BIGINT PRIMARY KEY,
    username      TEXT,
    first_name    TEXT,
    subscribed_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- ── Scraper run log (one row per hour) ───────────────────────────────

CREATE TABLE IF NOT EXISTS scrape_runs (
    id          SERIAL PRIMARY KEY,
    started_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    finished_at TIMESTAMPTZ,
    total_found INTEGER DEFAULT 0,
    new_found   INTEGER DEFAULT 0,
    errors      TEXT
);
ALTER TABLE scrape_runs
    ADD COLUMN IF NOT EXISTS checks INTEGER NOT NULL DEFAULT 1,
    ADD COLUMN IF NOT EXISTS failed INTEGER NOT NULL DEFAULT 0;

-- ── Daily market totals (whole country, from the sitemap) ────────────

CREATE TABLE IF NOT EXISTS market_snapshots (
    day          DATE PRIMARY KEY,
    live_total   INTEGER,
    live_by_city JSONB,    -- {"amsterdam": [rooms, apartments, studios, other], ...}
    search_total INTEGER,  -- results for the active profile's search
    seekers      INTEGER,  -- "N others are looking for a place in <city>"
    avg_rent     JSONB     -- Kamernet's own city averages per listing type
);

CREATE TABLE IF NOT EXISTS radar_meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
