IDMS Claim Status Poller

Overview
- Polls IDMS API every 10 minutes with a configurable lookback window (default 24h).
- Stores full response data, poll history, and a watermark (max seen createTime) for analysis.
- SQLite storage inside the project folder (default: `data/idms.sqlite`).

Configuration via .env
- The app reads a `.env` file by default from the working directory. You can pass a custom path with `--env`.
- Supported variables (CLI overrides .env):
  - `IDMS_URL` — API endpoint URL
  - `IDMS_AUTH` — value for `X-DMS-Auth`
  - `DIST_CODE` — distributor code
  - `DB_PATH` — SQLite path (e.g., `data/idms.sqlite`)
  - `TIMEOUT` — HTTP timeout seconds (default 15)
  - `RETRIES` — HTTP retries (default 2)
  - `LOOKBACK_MINUTES` — lookback window in minutes (default 1440 = 24h)

Example .env
```
IDMS_URL=https://idms.global-dft.com/afterSales/internal/api/v1/Anonymous/EaiGetOverseasClaimStatus
IDMS_AUTH=someToken
DIST_CODE=26014
DB_PATH=data/idms.sqlite
TIMEOUT=15
RETRIES=2
```

Key Points
- Request window: last 24 hours each run; timestamps rounded to minutes (seconds = 00, `.000Z`).
- Poll execution time `executed_at_utc` is stored with seconds precision (e.g., `2025-09-23T12:34:56Z`).
- Watermark: before each call, we persist `wm_before`; after processing, we compute `wm_after` = max(previous WM, max(createTime in response)).
- Deduplication: one row per claim (`uniqueIdentification`) in `claims`; history of presence per poll recorded in `poll_claims` (with full payload snapshot).
- Full payloads from the API are saved for both the last-seen state and per-poll history.
 - Per poll, raw response is stored: full response headers and body text.
 - Each poll stores the request metadata in `polls.request_headers_json` and `polls.request_body_json`. The `X-DMS-Auth` value is saved as a SHA-256 hash, not the raw token.

CLI
- Seed watermark only (optional): computes WM from a lookback request (default 1440 minutes), does not store claims/history.
  - using .env: `python main.py seed --env .env`
  - explicit: `python main.py seed --url <URL> --auth <TOKEN> --dist <DIST_CODE> [--db data/idms.sqlite] [--lookback-minutes 1440]`
- Regular poll (one run): fetches last N minutes (default 1440, i.e. 24h), stores claims + history, updates WM.
  - using .env: `python main.py poll --env .env`
  - explicit: `python main.py poll --url <URL> --auth <TOKEN> --dist <DIST_CODE> [--db data/idms.sqlite] [--lookback-minutes 1440]`
- Range poll (explicit window): fetches an exact UTC interval, stores claims + history. Watermark only advances (does not decrease):
  - using .env: `python main.py range --env .env --from-utc 2025-09-23T00:00:00Z --to-utc 2025-09-24T00:00:00Z`
  - explicit: `python main.py range --url <URL> --auth <TOKEN> --dist <DIST_CODE> --from-utc <ISO-Z> --to-utc <ISO-Z> [--db data/idms.sqlite]`

Examples
- Seed WM for last 24h (no writes to claims/history):
  - `python main.py seed --url https://idms.global-dft.com/afterSales/internal/api/v1/Anonymous/EaiGetOverseasClaimStatus --auth MTEyNTF8Q0xGOEFKNWw= --dist 26014`
- Poll last 24h and store:
  - `python main.py poll --url https://idms.global-dft.com/afterSales/internal/api/v1/Anonymous/EaiGetOverseasClaimStatus --auth MTEyNTF8Q0xGOEFKNWw= --dist 26014`

- Poll explicit window (yesterday UTC):
  - `python main.py range --env .env --from-utc 2025-09-25T00:00:00Z --to-utc 2025-09-26T00:00:00Z`
  - Примечание: окна запроса округляются до минут и отправляются как `YYYY-MM-DDTHH:MM:00.000Z`. Watermark не понижается — только повышается, если ответ содержит большее `createTime`.

Windows Task Scheduler (every 10 minutes)
- One-liner (schtasks) using project venv:
- `schtasks /Create /TN "IDMSClaimPoller" /SC MINUTE /MO 10 /TR "\"D:\\Projects\\Python\\Infotech\\IDMSClaimStatus\\.venv\\Scripts\\python.exe\" \"D:\\Projects\\Python\\Infotech\\IDMSClaimStatus\\main.py\" poll --env \"D:\\Projects\\Python\\Infotech\\IDMSClaimStatus\\.env\" --db \"D:\\Projects\\Python\\Infotech\\IDMSClaimStatus\\data\\idms.sqlite\"" /F`
- PowerShell script (recommended), pointing to venv Python:
- `pwsh -File D:\\Projects\\Python\\Infotech\\IDMSClaimStatus\\scripts\\register_task.ps1 -TaskName IDMSClaimPoller -PythonPath D:\\Projects\\Python\\Infotech\\IDMSClaimStatus\\.venv\\Scripts\\python.exe -ProjectDir D:\\Projects\\Python\\Infotech\\IDMSClaimStatus`
- The script sets an absolute DB path to avoid working-directory issues in Task Scheduler. If you rely on `.env`, ensure `DB_PATH` is absolute or pass `-DbPath` explicitly.

Schema (SQLite)
- polls: poll executions + metrics (window, wm_before/after, min/max createTime in response, counts); request metadata (`request_headers_json`, `request_body_json`, auth is hashed) and response metadata (`response_headers_json`, `response_body_text`).
- claims: rows keyed by surrogate `id`; logical uniqueness is `(unique_id, create_time_utc)`. Хранит последний payload и метки first/last seen для конкретной пары.
- poll_claims: history mapping polls to concrete claim rows via `claim_id` with payload snapshot.
- state: key-value store for watermark `wm_max_seen_create_time_utc`.

Notes
- All timestamps stored in UTC ISO-8601.
- Request times rounded to minutes and sent as `YYYY-MM-DDTHH:MM:00.000Z`.
- Lookback is configured in minutes via `LOOKBACK_MINUTES` or `--lookback-minutes`.
- No external dependencies; Python 3.10+ recommended.

SQL Examples (SQLite)
- Backfill records for a specific poll (new items with createTime < wm_before):
```
SELECT c.unique_id, c.code, c.create_time_utc, p.executed_at_utc
FROM claims c
JOIN polls p ON p.id = c.first_poll_id
WHERE p.id = ?
  AND c.create_time_utc < p.wm_before_utc
ORDER BY c.create_time_utc;
```

- Summary per poll (recent 50):
```
SELECT id, executed_at_utc, window_start_utc, window_end_utc,
       record_count, new_count, backfill_new_count, backfill_present,
       wm_before_utc, wm_after_utc,
       resp_min_create_time_utc, resp_max_create_time_utc,
       http_status, api_status_code, duration_ms
FROM polls
ORDER BY executed_at_utc DESC
LIMIT 50;
```

- Lag per claim (minutes):
```
SELECT unique_id, code, create_time_utc, first_seen_at_utc,
       ROUND((julianday(first_seen_at_utc) - julianday(create_time_utc)) * 24 * 60, 1) AS lag_min
FROM claims
WHERE create_time_utc IS NOT NULL AND first_seen_at_utc IS NOT NULL
ORDER BY first_seen_at_utc DESC
LIMIT 100;
```

- Approximate p50/p95 lag (minutes):
```
WITH q AS (
  SELECT (julianday(first_seen_at_utc) - julianday(create_time_utc)) * 24 * 60 AS lag_min
  FROM claims
  WHERE create_time_utc IS NOT NULL AND first_seen_at_utc IS NOT NULL
), stats AS (
  SELECT COUNT(*) AS n FROM q
)
SELECT
  (SELECT lag_min FROM q ORDER BY lag_min LIMIT 1 OFFSET CAST((n - 1) * 0.50 AS INT)) AS p50_approx,
  (SELECT lag_min FROM q ORDER BY lag_min LIMIT 1 OFFSET CAST((n - 1) * 0.95 AS INT)) AS p95_approx,
  (SELECT MIN(lag_min) FROM q) AS min_lag,
  (SELECT MAX(lag_min) FROM q) AS max_lag,
  (SELECT AVG(lag_min) FROM q) AS avg_lag
FROM stats;
```

- Histogram of lag by 10-minute bins:
```
WITH q AS (
  SELECT ROUND((julianday(first_seen_at_utc) - julianday(create_time_utc)) * 24 * 60, 1) AS lag_min
  FROM claims
  WHERE create_time_utc IS NOT NULL AND first_seen_at_utc IS NOT NULL
)
SELECT (CAST(lag_min / 10 AS INT) * 10) AS bin_min,
       (CAST(lag_min / 10 AS INT) * 10) + 9 AS bin_max,
       COUNT(*) AS cnt
FROM q
GROUP BY bin_min
ORDER BY bin_min;
```

- First appearance of claims in a time range (by poll execution time):
```
SELECT c.unique_id, c.code, c.create_time_utc, p.executed_at_utc AS first_seen_poll
FROM claims c
JOIN polls p ON p.id = c.first_poll_id
WHERE p.executed_at_utc BETWEEN '2025-09-10T00:00:00Z' AND '2025-09-11T00:00:00Z'
ORDER BY p.executed_at_utc, c.create_time_utc;
```

- Presence timeline for a specific claim (by unique_id):
```
SELECT p.executed_at_utc, pc.create_time_utc
FROM poll_claims pc
JOIN polls p ON p.id = pc.poll_id
JOIN claims c ON c.id = pc.claim_id
WHERE c.unique_id = 'REPLACE-UID'
ORDER BY p.executed_at_utc;
```
