from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
import hashlib
import re
from typing import Any, Dict, List, Optional, Tuple

from api_client import ApiResult, post_fetch, iso_minute_z
from storage import (
    begin_poll,
    finalize_poll,
    insert_poll_claim,
    state_get,
    state_set,
    upsert_claim,
)


STATE_WM_KEY = "wm_max_seen_create_time_utc"


def _utc_now_seconds() -> datetime:
    # Seconds precision (no microseconds) for executed_at_utc
    return datetime.now(timezone.utc).replace(microsecond=0)


def _to_iso_z(dt: Optional[datetime]) -> Optional[str]:
    if dt is None:
        return None
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _parse_create_time(s: Optional[str]) -> Optional[datetime]:
    if not s:
        return None
    # Normalize timestamps like 2025-09-10T08:29:13.8120898+00:00 or ...Z
    # Python's fromisoformat supports up to microseconds (6 digits). Truncate/pad fractional seconds.
    try:
        m = re.match(r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.(\d+))?([+-]\d{2}:\d{2}|Z)$", s)
        if not m:
            # Fallback: try direct parse after replacing trailing Z
            s2 = s[:-1] + "+00:00" if s.endswith("Z") else s
            return datetime.fromisoformat(s2).astimezone(timezone.utc)
        base, frac, tz = m.group(1), m.group(2), m.group(3)
        if frac is None:
            frac = "000000"
        else:
            # Truncate/pad to 6 digits (microseconds)
            if len(frac) > 6:
                frac = frac[:6]
            else:
                frac = (frac + "000000")[:6]
        tz_norm = "+00:00" if tz == "Z" else tz
        norm = f"{base}.{frac}{tz_norm}"
        return datetime.fromisoformat(norm).astimezone(timezone.utc)
    except Exception:
        return None


def _max_dt(a: Optional[datetime], b: Optional[datetime]) -> Optional[datetime]:
    if a is None:
        return b
    if b is None:
        return a
    return a if a >= b else b


def _min_dt(a: Optional[datetime], b: Optional[datetime]) -> Optional[datetime]:
    if a is None:
        return b
    if b is None:
        return a
    return a if a <= b else b


def _to_float(v: Any) -> Optional[float]:
    try:
        if v is None:
            return None
        return float(v)
    except Exception:
        return None


def _to_int(v: Any) -> Optional[int]:
    try:
        if v is None:
            return None
        return int(v)
    except Exception:
        return None


def run_seed_once(conn, url: str, auth: str, dist: str, timeout: int, retries: int, lookback_minutes: int) -> None:
    """Seed-only: request last N minutes (default 1440), compute WM, don't persist claims/history."""
    now = _utc_now_seconds()
    if lookback_minutes <= 0:
        lookback_minutes = 1440
    start_dt = now - timedelta(minutes=lookback_minutes)
    end_dt = now

    # Build request info to persist (hash the auth token)
    def _hash_token(token: str) -> str:
        try:
            return "sha256:" + hashlib.sha256(token.encode("utf-8")).hexdigest()
        except Exception:
            return "sha256:"

    req_body = {
        "DistCode": dist,
        "StartDate": iso_minute_z(start_dt),
        "EndDate": iso_minute_z(end_dt),
    }
    req_headers = {
        "Content-Type": "application/json",
        # Store a hashed token instead of the raw secret
        "X-DMS-Auth": _hash_token(auth),
    }

    wm_before = state_get(conn, STATE_WM_KEY)
    poll_id = begin_poll(
        conn,
        executed_at_utc=_to_iso_z(now),
        window_start_utc=iso_minute_z(start_dt),
        window_end_utc=iso_minute_z(end_dt),
        wm_before_utc=wm_before,
        request_headers_json=json.dumps(req_headers, ensure_ascii=False),
        request_body_json=json.dumps(req_body, ensure_ascii=False),
    )

    api = post_fetch(url, auth, dist, start_dt, end_dt, timeout, retries)

    if not api.ok or not api.body:
        finalize_poll(
            conn,
            poll_id,
            http_status=api.http_status,
            duration_ms=api.duration_ms,
            error_text=api.error or "request failed",
            response_headers_json=json.dumps(api.resp_headers, ensure_ascii=False) if getattr(api, "resp_headers", None) else None,
            response_body_text=getattr(api, "raw_text", None),
        )
        return

    body = api.body
    data = body.get("data") or []

    resp_min: Optional[datetime] = None
    resp_max: Optional[datetime] = None
    for item in data:
        ct = _parse_create_time(item.get("createTime"))
        resp_min = _min_dt(resp_min, ct)
        resp_max = _max_dt(resp_max, ct)

    wm_after_iso = None
    if resp_max is not None:
        state_set(conn, STATE_WM_KEY, _to_iso_z(resp_max))
        wm_after_iso = _to_iso_z(resp_max)

    finalize_poll(
        conn,
        poll_id,
        wm_after_utc=wm_after_iso,
        resp_min_create_time_utc=_to_iso_z(resp_min),
        resp_max_create_time_utc=_to_iso_z(resp_max),
        http_status=api.http_status,
        api_status_code=_to_int(body.get("statusCode")),
        duration_ms=api.duration_ms,
        record_count=len(data),
        new_count=0,
        backfill_new_count=0,
        backfill_present=False,
        error_text=None,
        response_headers_json=json.dumps(api.resp_headers, ensure_ascii=False) if getattr(api, "resp_headers", None) else None,
        response_body_text=getattr(api, "raw_text", None),
    )


def run_poll_once(conn, url: str, auth: str, dist: str, timeout: int, retries: int, lookback_minutes: int) -> None:
    """Regular poll: request last N minutes (default 1440), store claims and history, update WM, compute backfill stats."""
    now = _utc_now_seconds()
    if lookback_minutes <= 0:
        lookback_minutes = 1440
    start_dt = now - timedelta(minutes=lookback_minutes)
    end_dt = now

    # Build request info to persist (hash the auth token)
    def _hash_token(token: str) -> str:
        try:
            return "sha256:" + hashlib.sha256(token.encode("utf-8")).hexdigest()
        except Exception:
            return "sha256:"

    req_body = {
        "DistCode": dist,
        "StartDate": iso_minute_z(start_dt),
        "EndDate": iso_minute_z(end_dt),
    }
    req_headers = {
        "Content-Type": "application/json",
        # Store a hashed token instead of the raw secret
        "X-DMS-Auth": _hash_token(auth),
    }

    wm_before_iso = state_get(conn, STATE_WM_KEY)
    poll_id = begin_poll(
        conn,
        executed_at_utc=_to_iso_z(now),
        window_start_utc=iso_minute_z(start_dt),
        window_end_utc=iso_minute_z(end_dt),
        wm_before_utc=wm_before_iso,
        request_headers_json=json.dumps(req_headers, ensure_ascii=False),
        request_body_json=json.dumps(req_body, ensure_ascii=False),
    )

    api = post_fetch(url, auth, dist, start_dt, end_dt, timeout, retries)

    if not api.ok or not api.body:
        finalize_poll(
            conn,
            poll_id,
            http_status=api.http_status,
            duration_ms=api.duration_ms,
            error_text=api.error or "request failed",
            response_headers_json=json.dumps(api.resp_headers, ensure_ascii=False) if getattr(api, "resp_headers", None) else None,
            response_body_text=getattr(api, "raw_text", None),
        )
        return

    body = api.body
    data = body.get("data") or []

    resp_min: Optional[datetime] = None
    resp_max: Optional[datetime] = None
    new_count = 0
    backfill_new_count = 0

    # Convert wm_before_iso to datetime for comparison
    wm_before_dt: Optional[datetime] = None
    if wm_before_iso:
        wm_before_dt = _parse_create_time(wm_before_iso)

    now_iso = _to_iso_z(now)

    for item in data:
        # Capture raw payload snapshot for history
        payload_json = json.dumps(item, ensure_ascii=False)

        unique_id = item.get("uniqueIdentification")
        code = item.get("code")
        dist_code = item.get("distCode")
        status = _to_int(item.get("status"))
        review_comments = item.get("reviewComments")
        material_fee = _to_float(item.get("materialFee"))
        labor_fee = _to_float(item.get("laborFee"))
        assistant_fee = _to_float(item.get("assistantFee"))
        mgmt_fee = _to_float(item.get("mgmtFee"))
        currency = _to_int(item.get("currency"))
        message = item.get("message")
        part_outputs_json = None
        if "partOutputs" in item:
            try:
                part_outputs_json = json.dumps(item.get("partOutputs"), ensure_ascii=False)
            except Exception:
                part_outputs_json = None

        ct_dt = _parse_create_time(item.get("createTime"))
        resp_min = _min_dt(resp_min, ct_dt)
        resp_max = _max_dt(resp_max, ct_dt)
        ct_iso = _to_iso_z(ct_dt) if ct_dt else None

        # Upsert claim (by unique_id + create_time)
        claim_id, was_new = upsert_claim(
            conn,
            unique_id=unique_id,
            code=code,
            dist_code=dist_code,
            status=status,
            review_comments=review_comments,
            material_fee=material_fee,
            labor_fee=labor_fee,
            assistant_fee=assistant_fee,
            mgmt_fee=mgmt_fee,
            currency=currency,
            message=message,
            part_outputs_json=part_outputs_json,
            create_time_utc=ct_iso,
            now_utc_iso=now_iso,
            poll_id=poll_id,
            payload_json=payload_json,
        )

        if was_new:
            new_count += 1
            if wm_before_dt is not None and ct_dt is not None and ct_dt < wm_before_dt:
                backfill_new_count += 1

        # History record per poll
        insert_poll_claim(conn, poll_id, claim_id, ct_iso, payload_json)

    # Update WM
    wm_after_iso = None
    if resp_max is not None:
        wm_after_iso = _to_iso_z(resp_max)
        state_set(conn, STATE_WM_KEY, wm_after_iso)

    finalize_poll(
        conn,
        poll_id,
        wm_after_utc=wm_after_iso,
        resp_min_create_time_utc=_to_iso_z(resp_min),
        resp_max_create_time_utc=_to_iso_z(resp_max),
        http_status=api.http_status,
        api_status_code=int(body.get("statusCode")) if isinstance(body.get("statusCode"), int) else None,
        duration_ms=api.duration_ms,
        record_count=len(data),
        new_count=new_count,
        backfill_new_count=backfill_new_count,
        backfill_present=backfill_new_count > 0,
        error_text=None,
        response_headers_json=json.dumps(api.resp_headers, ensure_ascii=False) if getattr(api, "resp_headers", None) else None,
        response_body_text=getattr(api, "raw_text", None),
    )


def run_range_once(
    conn,
    url: str,
    auth: str,
    dist: str,
    timeout: int,
    retries: int,
    start_dt,
    end_dt,
) -> None:
    """Poll an explicit UTC window and persist results/history.
    The request window is rounded to minutes (via iso_minute_z).
    Watermark only advances (no regression): wm_after = max(wm_before, resp_max) if resp_max exists.
    """
    now = _utc_now_seconds()

    # Build request info to persist (hash the auth token)
    def _hash_token(token: str) -> str:
        try:
            return "sha256:" + hashlib.sha256(token.encode("utf-8")).hexdigest()
        except Exception:
            return "sha256:"

    req_body = {
        "DistCode": dist,
        "StartDate": iso_minute_z(start_dt),
        "EndDate": iso_minute_z(end_dt),
    }
    req_headers = {
        "Content-Type": "application/json",
        # Store a hashed token instead of the raw secret
        "X-DMS-Auth": _hash_token(auth),
    }

    wm_before_iso = state_get(conn, STATE_WM_KEY)
    poll_id = begin_poll(
        conn,
        executed_at_utc=_to_iso_z(now),
        window_start_utc=iso_minute_z(start_dt),
        window_end_utc=iso_minute_z(end_dt),
        wm_before_utc=wm_before_iso,
        request_headers_json=json.dumps(req_headers, ensure_ascii=False),
        request_body_json=json.dumps(req_body, ensure_ascii=False),
    )

    api = post_fetch(url, auth, dist, start_dt, end_dt, timeout, retries)

    if not api.ok or not api.body:
        finalize_poll(
            conn,
            poll_id,
            http_status=api.http_status,
            duration_ms=api.duration_ms,
            error_text=api.error or "request failed",
            response_headers_json=json.dumps(api.resp_headers, ensure_ascii=False) if getattr(api, "resp_headers", None) else None,
            response_body_text=getattr(api, "raw_text", None),
        )
        return

    body = api.body
    data = body.get("data") or []

    resp_min: Optional[datetime] = None
    resp_max: Optional[datetime] = None
    new_count = 0
    backfill_new_count = 0

    wm_before_dt: Optional[datetime] = None
    if wm_before_iso:
        wm_before_dt = _parse_create_time(wm_before_iso)

    now_iso = _to_iso_z(now)

    for item in data:
        payload_json = json.dumps(item, ensure_ascii=False)

        unique_id = item.get("uniqueIdentification")
        code = item.get("code")
        dist_code = item.get("distCode")
        status = _to_int(item.get("status"))
        review_comments = item.get("reviewComments")
        material_fee = _to_float(item.get("materialFee"))
        labor_fee = _to_float(item.get("laborFee"))
        assistant_fee = _to_float(item.get("assistantFee"))
        mgmt_fee = _to_float(item.get("mgmtFee"))
        currency = _to_int(item.get("currency"))
        message = item.get("message")
        part_outputs_json = None
        if "partOutputs" in item:
            try:
                part_outputs_json = json.dumps(item.get("partOutputs"), ensure_ascii=False)
            except Exception:
                part_outputs_json = None

        ct_dt = _parse_create_time(item.get("createTime"))
        resp_min = _min_dt(resp_min, ct_dt)
        resp_max = _max_dt(resp_max, ct_dt)
        ct_iso = _to_iso_z(ct_dt) if ct_dt else None

        claim_id, was_new = upsert_claim(
            conn,
            unique_id=unique_id,
            code=code,
            dist_code=dist_code,
            status=status,
            review_comments=review_comments,
            material_fee=material_fee,
            labor_fee=labor_fee,
            assistant_fee=assistant_fee,
            mgmt_fee=mgmt_fee,
            currency=currency,
            message=message,
            part_outputs_json=part_outputs_json,
            create_time_utc=ct_iso,
            now_utc_iso=now_iso,
            poll_id=poll_id,
            payload_json=payload_json,
        )

        if was_new:
            new_count += 1
            if wm_before_dt is not None and ct_dt is not None and ct_dt < wm_before_dt:
                backfill_new_count += 1

        insert_poll_claim(conn, poll_id, claim_id, ct_iso, payload_json)

    # Watermark: only advance (no regression)
    wm_after_iso = None
    if resp_max is not None:
        if wm_before_dt is not None:
            wm_after_dt = resp_max if resp_max > wm_before_dt else wm_before_dt
        else:
            wm_after_dt = resp_max
        wm_after_iso = _to_iso_z(wm_after_dt)
        state_set(conn, STATE_WM_KEY, wm_after_iso)

    finalize_poll(
        conn,
        poll_id,
        wm_after_utc=wm_after_iso,
        resp_min_create_time_utc=_to_iso_z(resp_min),
        resp_max_create_time_utc=_to_iso_z(resp_max),
        http_status=api.http_status,
        api_status_code=_to_int(body.get("statusCode")),
        duration_ms=api.duration_ms,
        record_count=len(data),
        new_count=new_count,
        backfill_new_count=backfill_new_count,
        backfill_present=backfill_new_count > 0,
        error_text=None,
        response_headers_json=json.dumps(api.resp_headers, ensure_ascii=False) if getattr(api, "resp_headers", None) else None,
        response_body_text=getattr(api, "raw_text", None),
    )
