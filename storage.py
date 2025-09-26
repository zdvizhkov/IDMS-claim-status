from __future__ import annotations

import json
import os
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Dict, Optional


@contextmanager
def get_connection(path: str):
    conn = sqlite3.connect(path)
    try:
        conn.row_factory = sqlite3.Row
        yield conn
    finally:
        conn.commit()
        conn.close()


def ensure_schema(conn: sqlite3.Connection) -> None:
    cur = conn.cursor()
    # Enable foreign keys
    cur.execute("PRAGMA foreign_keys = ON;")

    cur.executescript(
        """
        CREATE TABLE IF NOT EXISTS state (
            key TEXT PRIMARY KEY,
            value TEXT
        );

        CREATE TABLE IF NOT EXISTS polls (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            executed_at_utc TEXT NOT NULL,
            window_start_utc TEXT NOT NULL,
            window_end_utc TEXT NOT NULL,
            wm_before_utc TEXT,
            wm_after_utc TEXT,
            resp_min_create_time_utc TEXT,
            resp_max_create_time_utc TEXT,
            http_status INTEGER,
            api_status_code INTEGER,
            duration_ms INTEGER,
            record_count INTEGER,
            new_count INTEGER,
            backfill_new_count INTEGER,
            backfill_present INTEGER,
            error_text TEXT,
            request_headers_json TEXT,
            request_body_json TEXT,
            response_headers_json TEXT,
            response_body_text TEXT
        );

        CREATE TABLE IF NOT EXISTS claims (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            unique_id TEXT NOT NULL,
            code TEXT,
            dist_code TEXT,
            status INTEGER,
            review_comments TEXT,
            material_fee REAL,
            labor_fee REAL,
            assistant_fee REAL,
            mgmt_fee REAL,
            currency INTEGER,
            message TEXT,
            part_outputs_json TEXT,
            create_time_utc TEXT,
            first_seen_at_utc TEXT,
            last_seen_at_utc TEXT,
            first_poll_id INTEGER,
            last_poll_id INTEGER,
            last_payload_json TEXT,
            UNIQUE(unique_id, create_time_utc)
        );

        CREATE TABLE IF NOT EXISTS poll_claims (
            poll_id INTEGER NOT NULL,
            claim_id INTEGER NOT NULL,
            create_time_utc TEXT,
            payload_json TEXT,
            PRIMARY KEY (poll_id, claim_id),
            FOREIGN KEY (claim_id) REFERENCES claims(id)
        );

        CREATE INDEX IF NOT EXISTS idx_claims_create_time ON claims(create_time_utc);
        CREATE INDEX IF NOT EXISTS idx_claims_unique_id ON claims(unique_id);
        CREATE INDEX IF NOT EXISTS idx_poll_claims_claim_id ON poll_claims(claim_id);
        CREATE INDEX IF NOT EXISTS idx_polls_executed_at ON polls(executed_at_utc);
        """
    )
    conn.commit()

    # Lightweight migrations: add columns to existing DBs if missing
    def _ensure_column(table: str, column: str, ddl: str) -> None:
        cur2 = conn.cursor()
        cur2.execute(f"PRAGMA table_info({table})")
        cols = {row[1] for row in cur2.fetchall()}
        if column not in cols:
            cur2.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")
            conn.commit()

    _ensure_column("polls", "request_headers_json", "TEXT")
    _ensure_column("polls", "request_body_json", "TEXT")
    _ensure_column("polls", "response_headers_json", "TEXT")
    _ensure_column("polls", "response_body_text", "TEXT")


def state_get(conn: sqlite3.Connection, key: str) -> Optional[str]:
    cur = conn.cursor()
    cur.execute("SELECT value FROM state WHERE key=?", (key,))
    row = cur.fetchone()
    return row[0] if row else None


def state_set(conn: sqlite3.Connection, key: str, value: str) -> None:
    cur = conn.cursor()
    cur.execute(
        "INSERT INTO state(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, value),
    )
    conn.commit()


def begin_poll(
    conn: sqlite3.Connection,
    executed_at_utc: str,
    window_start_utc: str,
    window_end_utc: str,
    wm_before_utc: Optional[str],
    *,
    request_headers_json: Optional[str] = None,
    request_body_json: Optional[str] = None,
) -> int:
    cur = conn.cursor()
    cur.execute(
        """
        INSERT INTO polls(
            executed_at_utc, window_start_utc, window_end_utc, wm_before_utc,
            request_headers_json, request_body_json
        ) VALUES (?, ?, ?, ?, ?, ?)
        """,
        (
            executed_at_utc,
            window_start_utc,
            window_end_utc,
            wm_before_utc,
            request_headers_json,
            request_body_json,
        ),
    )
    conn.commit()
    return int(cur.lastrowid)


def finalize_poll(
    conn: sqlite3.Connection,
    poll_id: int,
    *,
    wm_after_utc: Optional[str] = None,
    resp_min_create_time_utc: Optional[str] = None,
    resp_max_create_time_utc: Optional[str] = None,
    http_status: Optional[int] = None,
    api_status_code: Optional[int] = None,
    duration_ms: Optional[int] = None,
    record_count: Optional[int] = None,
    new_count: Optional[int] = None,
    backfill_new_count: Optional[int] = None,
    backfill_present: Optional[bool] = None,
    error_text: Optional[str] = None,
    response_headers_json: Optional[str] = None,
    response_body_text: Optional[str] = None,
) -> None:
    cur = conn.cursor()
    cur.execute(
        """
        UPDATE polls SET
            wm_after_utc = COALESCE(?, wm_after_utc),
            resp_min_create_time_utc = COALESCE(?, resp_min_create_time_utc),
            resp_max_create_time_utc = COALESCE(?, resp_max_create_time_utc),
            http_status = COALESCE(?, http_status),
            api_status_code = COALESCE(?, api_status_code),
            duration_ms = COALESCE(?, duration_ms),
            record_count = COALESCE(?, record_count),
            new_count = COALESCE(?, new_count),
            backfill_new_count = COALESCE(?, backfill_new_count),
            backfill_present = COALESCE(?, backfill_present),
            error_text = COALESCE(?, error_text),
            response_headers_json = COALESCE(?, response_headers_json),
            response_body_text = COALESCE(?, response_body_text)
        WHERE id = ?
        """,
        (
            wm_after_utc,
            resp_min_create_time_utc,
            resp_max_create_time_utc,
            http_status,
            api_status_code,
            duration_ms,
            record_count,
            new_count,
            backfill_new_count,
            int(backfill_present) if backfill_present is not None else None,
            error_text,
            response_headers_json,
            response_body_text,
            poll_id,
        ),
    )
    conn.commit()


def upsert_claim(
    conn: sqlite3.Connection,
    *,
    unique_id: str,
    code: Optional[str],
    dist_code: Optional[str],
    status: Optional[int],
    review_comments: Optional[str],
    material_fee: Optional[float],
    labor_fee: Optional[float],
    assistant_fee: Optional[float],
    mgmt_fee: Optional[float],
    currency: Optional[int],
    message: Optional[str],
    part_outputs_json: Optional[str],
    create_time_utc: Optional[str],
    now_utc_iso: str,
    poll_id: int,
    payload_json: str,
) -> tuple[int, bool]:
    """Upsert a claim by (unique_id, create_time_utc).
    Returns (claim_id, was_new)."""
    cur = conn.cursor()

    # Does the row already exist?
    cur.execute(
        "SELECT id FROM claims WHERE unique_id = ? AND create_time_utc IS ?",
        (unique_id, create_time_utc),
    )
    row = cur.fetchone()
    if row:
        claim_id = int(row[0])
        cur.execute(
            """
            UPDATE claims SET
                code = ?,
                dist_code = ?,
                status = ?,
                review_comments = ?,
                material_fee = ?,
                labor_fee = ?,
                assistant_fee = ?,
                mgmt_fee = ?,
                currency = ?,
                message = ?,
                part_outputs_json = ?,
                last_seen_at_utc = ?,
                last_poll_id = ?,
                last_payload_json = ?
            WHERE id = ?
            """,
            (
                code,
                dist_code,
                status,
                review_comments,
                material_fee,
                labor_fee,
                assistant_fee,
                mgmt_fee,
                currency,
                message,
                part_outputs_json,
                now_utc_iso,
                poll_id,
                payload_json,
                claim_id,
            ),
        )
        conn.commit()
        return claim_id, False

    # Insert new row
    cur.execute(
        """
        INSERT INTO claims(
            unique_id, code, dist_code, status, review_comments, material_fee,
            labor_fee, assistant_fee, mgmt_fee, currency, message, part_outputs_json,
            create_time_utc, first_seen_at_utc, last_seen_at_utc, first_poll_id, last_poll_id, last_payload_json
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            unique_id, code, dist_code, status, review_comments, material_fee,
            labor_fee, assistant_fee, mgmt_fee, currency, message, part_outputs_json,
            create_time_utc, now_utc_iso, now_utc_iso, poll_id, poll_id, payload_json,
        ),
    )
    conn.commit()
    return int(cur.lastrowid), True


def insert_poll_claim(conn: sqlite3.Connection, poll_id: int, claim_id: int, create_time_utc: Optional[str], payload_json: str) -> None:
    cur = conn.cursor()
    cur.execute(
        """
        INSERT OR IGNORE INTO poll_claims(poll_id, claim_id, create_time_utc, payload_json)
        VALUES (?, ?, ?, ?)
        """,
        (poll_id, claim_id, create_time_utc, payload_json),
    )
    conn.commit()
