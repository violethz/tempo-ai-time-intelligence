"""API usage tracking and cost estimation (Exercise 09).

Logs token consumption and request metadata to the database, computes
cost estimations, and provides usage analytics for transparency.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime
from typing import Any

from app.database import get_connection

# Anthropic Pricing per million tokens (USD)
# Claude 3.5 Sonnet: $3.00 input, $15.00 output
# Claude 3.5 Haiku: $0.80 input, $4.00 output
PRICING_PER_MILLION = {
    "claude-3-5-sonnet-20241022": {"input": 3.00, "output": 15.00},
    "claude-3-5-sonnet-20240620": {"input": 3.00, "output": 15.00},
    "claude-3-sonnet-20240229": {"input": 3.00, "output": 15.00},
    "claude-3-5-haiku-20241022": {"input": 0.80, "output": 4.00},
    "claude-3-haiku-20240307": {"input": 0.25, "output": 1.25},
    "default": {"input": 3.00, "output": 15.00},
}


def estimate_cost(input_tokens: int, output_tokens: int, model: str = "") -> float:
    """Calculate the estimated USD cost for a given token usage and model."""
    pricing = PRICING_PER_MILLION.get(model, PRICING_PER_MILLION["default"])
    input_cost = (input_tokens / 1_000_000.0) * pricing["input"]
    output_cost = (output_tokens / 1_000_000.0) * pricing["output"]
    return input_cost + output_cost


def record_api_usage(
    provider: str,
    model: str,
    input_tokens: int,
    output_tokens: int,
    duration_seconds: float,
    success: bool = True,
    purpose: str = "planning",
    db_path=None,
) -> int:
    """Record an API usage event in the SQLite database.

    Returns:
        The ID of the inserted record.
    """
    now_iso = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
    conn = get_connection(db_path)
    try:
        with conn:
            cursor = conn.execute(
                """
                INSERT INTO api_usage (
                    provider, model, request_timestamp, input_tokens, output_tokens,
                    duration_seconds, success, purpose
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    provider,
                    model,
                    now_iso,
                    input_tokens,
                    output_tokens,
                    duration_seconds,
                    1 if success else 0,
                    purpose,
                ),
            )
            return cursor.lastrowid or 0
    finally:
        conn.close()


def get_api_usage_summary(
    start_date: str | None = None,
    end_date: str | None = None,
    db_path=None,
) -> dict[str, Any]:
    """Retrieve an aggregated summary of API requests, token counts, and estimated cost."""
    conn = get_connection(db_path)
    try:
        query = """
            SELECT
                COUNT(*) as total_requests,
                SUM(CASE WHEN success = 1 THEN 1 ELSE 0 END) as successful_requests,
                SUM(CASE WHEN success = 0 THEN 1 ELSE 0 END) as failed_requests,
                COALESCE(SUM(input_tokens), 0) as total_input_tokens,
                COALESCE(SUM(output_tokens), 0) as total_output_tokens,
                COALESCE(SUM(duration_seconds), 0.0) as total_duration_seconds
            FROM api_usage
            WHERE 1=1
        """
        params: list[Any] = []
        if start_date:
            query += " AND request_timestamp >= ?"
            params.append(f"{start_date}T00:00:00")
        if end_date:
            query += " AND request_timestamp <= ?"
            params.append(f"{end_date}T23:59:59")

        row = conn.execute(query, params).fetchone()
        if not row:
            return {
                "total_requests": 0,
                "successful_requests": 0,
                "failed_requests": 0,
                "total_input_tokens": 0,
                "total_output_tokens": 0,
                "total_tokens": 0,
                "estimated_cost_usd": 0.0,
                "avg_duration_seconds": 0.0,
            }

        inp = row["total_input_tokens"]
        outp = row["total_output_tokens"]
        total_reqs = row["total_requests"]
        total_dur = row["total_duration_seconds"]

        return {
            "total_requests": total_reqs,
            "successful_requests": row["successful_requests"],
            "failed_requests": row["failed_requests"],
            "total_input_tokens": inp,
            "total_output_tokens": outp,
            "total_tokens": inp + outp,
            "estimated_cost_usd": estimate_cost(inp, outp),
            "avg_duration_seconds": round(total_dur / total_reqs, 2) if total_reqs > 0 else 0.0,
        }
    finally:
        conn.close()


def get_recent_api_calls(limit: int = 15, db_path=None) -> list[dict[str, Any]]:
    """Retrieve the most recent API usage logs."""
    conn = get_connection(db_path)
    try:
        rows = conn.execute(
            """
            SELECT id, provider, model, request_timestamp, input_tokens,
                   output_tokens, duration_seconds, success, purpose
            FROM api_usage
            ORDER BY id DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
        result = []
        for r in rows:
            d = dict(r)
            d["estimated_cost_usd"] = estimate_cost(d["input_tokens"], d["output_tokens"], d["model"])
            result.append(d)
        return result
    finally:
        conn.close()
