# Changelog

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [2.0.0] — Small and better informed

### Upgrading
The database upgrades itself on the first start. **Make a backup first** (`pg_dump`): the per-minute `scrape_runs` log is folded into one row per hour, and stored timestamps are corrected from "Amsterdam time saved as UTC" to real UTC.

### Added
- **Sitemap sweep.** One request every six hours tells which ads are really still online, which were edited, and which never reached page 1. `disappeared_at` can now be trusted for ads first seen from this version on.
- **Tenant filter** in profiles. Skips ads that explicitly exclude you by gender, status, age, registration or language.
- **Tags** read from the description by a decision model (`DECISION_MODEL`).
- **Warnings** in notifications: illegal deposits, no registration, extra costs, implausible room sizes.
- **About 20 more fields per listing**, including shared or private bathroom, housemates, wanted tenants, extra monthly costs, legal rent points and postcode coordinates.
- **`market_snapshots`**: daily live ads per city for the whole country, plus Kamernet's own averages.
- **`radar sweep`, `radar tag` and `radar export`** commands.

### Changed
- **Split into a watcher and a short-lived worker.** Resident memory drops from about 55 MB to 14 MB.
- **Less traffic.** Uses the JSON behind the page (a third smaller) and checks every ten minutes at night.
- **Far fewer disk writes.** Nothing is written while nothing is new, and seven unused indexes are gone.
- **Docker image** is Alpine-based: 148 MB, was 442 MB. The health check no longer starts Python.
- A failed batch is retried on the next check instead of being lost.
- Default scoring model is `openai/gpt-oss-120b`; OpenRouter retired its free variant.
- An empty `OPENROUTER_MODEL` turns off scoring and keeps the tags.

### Fixed
- Price history was never recorded. Now every price or size change is.
- Energy labels were off by one or more; "unknown" was read as A++.
- "Landlord member since" and "last seen" were always empty.
- Publish times were one or two hours off.

## [1.0.0] — Open-source relaunch

First public release under the **Kamernet Radar** name.

### Added
- **`radar/` Python package** replacing the single monolithic `kamernet_scraper.py`. Modules: `config`, `profile`, `fetch`, `db`, `ai`, `scheduler`, `cli`, `notify/{discord,telegram,apprise}`.
- **Apprise notifier** (`APPRISE_URLS`). One env var for Slack, ntfy, email, Pushover, Matrix, WhatsApp via Twilio, and 100+ other channels.
- **Profile system.** Search criteria and scoring rubric live in `profiles/*.yaml`. Four shipped: `generic`, `student-amsterdam`, `young-professional-randstad`, `family-utrecht`.
- **CLI.** `python -m radar run`, `init-db`, `list-profiles`, plus `--once`, `--dry-run`, `--profile` flags.
- **docker-compose.yml.** db + scraper + optional dashboard profile.
- **Dashboard Dockerfile** with Next.js standalone output.
- **Optional dashboard password gate** via `DASHBOARD_PASSWORD` env var (Next.js 16 proxy).
- **`.env.example`** documenting each env var.
- **LICENSE** (MIT), **CONTRIBUTING.md**, **CODE_OF_CONDUCT.md**, **SECURITY.md**, **docs/PROFILES.md**, **docs/NOTIFICATIONS.md**, **docs/DEPLOYMENT.md**.
- **Pydantic-settings** for env validation. Loud errors on misconfiguration.
- **psycopg3** replaces `psycopg2-binary`.
- **GitHub issue / PR templates**, **CI** via GitHub Actions (ruff + pytest).

### Changed
- Schema: `ai_score` and `ai_score_reasoning` columns inlined (were commented-out migrations).
- Dockerfile: non-root user, health check, no Heroku or Coolify assumptions.
- README: full rewrite. Quick-start in three flavors, legal disclaimer, contributing call-to-action.
- Repo name: `kamernet_scraper` → `kamernet-radar`.

### Removed
- **Heroku artifacts** (`Procfile`, `HEROKU_DEPLOYMENT.md`).
- **Legacy helper scripts** (`get_telegram_chat_id.py`, superseded by the subscriber flow).
- **Personal data leakage**: Telegram password default, Amsterdam-specific hardcoded search URL, VU-specific scoring rubric embedded in Python.
- **`seen_listings.json`** file fallback. The database is now the single source of truth.

### Security
- The Telegram notifier refuses to start without `TELEGRAM_PASSWORD` set. No more open public subscription bots.
- The dashboard supports `DASHBOARD_PASSWORD` for a password gate.
