Agent Guide for IDMSClaimStatus

This repository runs a periodic poller for the IDMS API and persists results to a SQLite database. Use these rules when changing code or schema.

Non‑negotiable Invariants
- Timezone: store all timestamps in UTC ISO‑8601.
- executed_at_utc precision: include seconds, no microseconds (e.g. 2025-09-23T12:34:56Z).
- Request window timestamps (StartDate/EndDate): round to minutes and format as `YYYY-MM-DDTHH:MM:00.000Z` using `api_client.iso_minute_z`.
- Lookback is configured in minutes only via `LOOKBACK_MINUTES` or `--lookback-minutes` (default 1440). There is no HOURS compatibility.
- Persist per‑poll metadata in `polls`:
  - Request: `request_headers_json`, `request_body_json`.
  - Response: `response_headers_json`, `response_body_text`.
  - Never store raw auth tokens. Persist `X-DMS-Auth` as `sha256:<hash>`.
- Claim identity and keys:
  - Table `claims` uses a surrogate PK `id INTEGER PRIMARY KEY AUTOINCREMENT`.
  - Logical uniqueness is `(unique_id, create_time_utc)` via `UNIQUE` constraint.
  - Table `poll_claims` references claims by `claim_id` and uses `PRIMARY KEY (poll_id, claim_id)`.
- Schema evolution: `storage.ensure_schema` must create missing objects and add new columns with lightweight `ALTER TABLE` checks (`PRAGMA table_info`). Do not ship raw migrations.

Code Structure
- api_client.py: HTTP POST with retries/timeouts; returns `ApiResult` with `http_status`, `body`, `error`, `duration_ms`, `resp_headers`, `raw_text`.
- poller.py:
  - `run_poll_once` and `run_seed_once` build the request window from `lookback_minutes` and call API.
  - Uses `_utc_now_seconds()` for execution time and `_to_iso_z()` helpers.
  - Writes draft poll via `begin_poll(...)` including request metadata.
  - On response, updates watermark/state and finalizes the poll with metrics plus response metadata.
  - Upserts claims via `storage.upsert_claim(...) -> (claim_id, was_new)` and records history via `insert_poll_claim(...)`.
- storage.py:
  - `ensure_schema` sets up tables and adds columns if missing.
  - `begin_poll`, `finalize_poll`, `upsert_claim`, `insert_poll_claim` are the persistence surface.

Data Model (SQLite)
- polls:
  - Core: `executed_at_utc`, `window_start_utc`, `window_end_utc`, `wm_before_utc`, `wm_after_utc`.
  - Metrics: `resp_min_create_time_utc`, `resp_max_create_time_utc`, `http_status`, `api_status_code`, `duration_ms`, `record_count`, `new_count`, `backfill_new_count`, `backfill_present`, `error_text`.
  - Metadata: `request_headers_json`, `request_body_json`, `response_headers_json`, `response_body_text`.
- claims:
  - PK `id`; `UNIQUE(unique_id, create_time_utc)`; fields mirror API payload; `first_seen_at_utc`, `last_seen_at_utc`, `first_poll_id`, `last_poll_id`, `last_payload_json`.
- poll_claims:
  - `(poll_id, claim_id)` PK, `create_time_utc`, `payload_json`.
- state:
  - `key`, `value`; watermark key is `wm_max_seen_create_time_utc`.

Security & Privacy
- Do not log or persist raw `IDMS_AUTH`. Always hash with SHA‑256 and prefix `sha256:` when storing in DB.
- Response bodies and headers are stored verbatim; be mindful of volume and sensitive data when adding features.

CLI and Configuration
- Environment `.env` keys:
  - `IDMS_URL`, `IDMS_AUTH`, `DIST_CODE`, `DB_PATH`, `TIMEOUT` (default 15), `RETRIES` (default 2), `LOOKBACK_MINUTES` (default 1440).
- Commands:
  - Seed: `python main.py seed --env .env` (no claim/history writes; recomputes WM and logs a poll).
  - Poll: `python main.py poll --env .env`.
  - Range: `python main.py range --env .env --from-utc <ISO-Z> --to-utc <ISO-Z>` (stores claims/history; request window rounded to minutes via `api_client.iso_minute_z`; watermark only advances if response max exceeds current).
- Windows Task Scheduler:
  - To hide the console, use `pythonw.exe`. If you persist `.env`, prefer absolute `DB_PATH`.

Style & Practices
- Python 3.10+, standard library only. Keep functions typed and small.
- Use `json.dumps(..., ensure_ascii=False)` for stored JSON.
- When adding columns:
  - Update `ensure_schema` (DDL + `_ensure_column`), related inserts/updates, and README.
- When touching timestamps:
  - Keep UTC and ISO‑8601. Avoid microseconds unless essential.

Quick SQL Checks
- Latest poll with response snippet:
  - `SELECT id, executed_at_utc, http_status, substr(response_body_text,1,200) FROM polls ORDER BY id DESC LIMIT 1;`
- Uniqueness sanity:
  - `SELECT unique_id, create_time_utc, COUNT(*) c FROM claims GROUP BY 1,2 HAVING c>1;`
- Presence timeline for a claim:
  - `SELECT p.executed_at_utc, pc.create_time_utc FROM poll_claims pc JOIN polls p ON p.id=pc.poll_id JOIN claims c ON c.id=pc.claim_id WHERE c.unique_id='REPLACE-UID' ORDER BY p.executed_at_utc;`

Do Not
- Do not rename existing DB columns or tables casually; add new ones with migrations in `ensure_schema`.
- Do not persist secrets or PII beyond what is already recorded.
- Do not reintroduce lookback in hours or drop seconds from `executed_at_utc`.

If you make changes that affect these invariants, update this file, README.md, and storage migrations accordingly.
