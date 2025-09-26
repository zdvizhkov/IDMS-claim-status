from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional, Tuple
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


@dataclass
class ApiResult:
    http_status: int
    ok: bool
    body: Optional[Dict[str, Any]]
    error: Optional[str]
    duration_ms: int
    resp_headers: Optional[Dict[str, str]] = None
    raw_text: Optional[str] = None


def iso_minute_z(dt: datetime) -> str:
    dt_utc = dt.astimezone(timezone.utc).replace(second=0, microsecond=0)
    # Always include milliseconds .000Z per requirement
    return dt_utc.strftime('%Y-%m-%dT%H:%M:00.000Z')


def post_fetch(url: str, auth: str, dist: str, start: datetime, end: datetime, timeout: int, retries: int) -> ApiResult:
    payload = {
        "DistCode": dist,
        "StartDate": iso_minute_z(start),
        "EndDate": iso_minute_z(end),
    }

    data = json.dumps(payload).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "X-DMS-Auth": auth,
    }

    last_err: Optional[str] = None
    attempt = 0
    from time import perf_counter

    while attempt <= max(0, retries):
        attempt += 1
        req = Request(url=url, data=data, headers=headers, method="POST")
        t0 = perf_counter()
        try:
            with urlopen(req, timeout=timeout) as resp:
                http_status = getattr(resp, "status", 0) or 0
                raw = resp.read()
                duration_ms = int((perf_counter() - t0) * 1000)
                # Capture response headers as a dict
                try:
                    hdr_pairs = resp.info().items()
                    resp_headers = {k: v for k, v in hdr_pairs}
                except Exception:
                    resp_headers = None
                # Decode raw to text (best-effort)
                try:
                    raw_text = raw.decode("utf-8") if raw else None
                except Exception:
                    raw_text = None
                try:
                    body = json.loads(raw.decode("utf-8")) if raw else None
                except Exception as je:
                    return ApiResult(http_status=http_status, ok=False, body=None, error=f"JSON parse error: {je}", duration_ms=duration_ms, resp_headers=resp_headers, raw_text=raw_text)

                ok = 200 <= http_status < 300
                return ApiResult(http_status=http_status, ok=ok, body=body, error=None, duration_ms=duration_ms, resp_headers=resp_headers, raw_text=raw_text)
        except HTTPError as he:
            duration_ms = int((perf_counter() - t0) * 1000)
            last_err = f"HTTPError {he.code}: {he.reason}"
            http_status = getattr(he, "code", 0) or 0
            # On HTTP error, return immediately (server responded)
            # Capture headers and body from the error response if present
            try:
                err_headers = dict(getattr(he, "headers", {}) or {})
            except Exception:
                err_headers = None
            try:
                raw = he.read()  # type: ignore[attr-defined]
                raw_text = raw.decode("utf-8") if raw else None
            except Exception:
                raw_text = None
            return ApiResult(http_status=http_status, ok=False, body=None, error=last_err, duration_ms=duration_ms, resp_headers=err_headers, raw_text=raw_text)
        except URLError as ue:
            duration_ms = int((perf_counter() - t0) * 1000)
            last_err = f"URLError: {ue.reason}"
        except Exception as e:
            duration_ms = int((perf_counter() - t0) * 1000)
            last_err = f"Error: {e}"

        # retry loop will continue on URLError/Exception
        if attempt <= retries:
            continue
        else:
            break

    # If we got here, we failed after retries
    return ApiResult(http_status=0, ok=False, body=None, error=last_err or "request failed", duration_ms=duration_ms)
