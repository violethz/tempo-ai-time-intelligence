"""Scheduling logic and AI-ready proposal model for Tempo.

This module is intentionally independent of Streamlit so that an AI scheduling
engine can propose, validate, and persist schedules without touching the UI.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Optional

from app.database import get_connection


# ---------------------------------------------------------------------------
# Data models
# ---------------------------------------------------------------------------


@dataclass
class ScheduleProposal:
    """A proposed schedule slot for one task or occurrence.

    The AI planner can produce a list of these without immediately writing to
    the database. After the user reviews and approves, call apply_proposals().
    """

    task_id: int
    occurrence_id: Optional[int] = None       # None when proposing a brand-new slot
    proposed_date: str = ""                   # YYYY-MM-DD
    proposed_start_time: Optional[str] = None # HH:MM (None = unscheduled)
    proposed_end_time: Optional[str] = None   # HH:MM (None = unscheduled)
    duration_minutes: Optional[int] = None    # planned duration
    priority: str = "medium"                  # low / medium / high
    reason: str = ""                          # human-readable explanation
    is_fixed: bool = False                    # True = anchor that cannot be moved
    earliest_start_time: Optional[str] = None
    latest_end_time: Optional[str] = None


# ---------------------------------------------------------------------------
# Conflict detection (Ex04)
# ---------------------------------------------------------------------------


def _time_to_minutes(hhmm: str) -> int:
    """Convert HH:MM string to minutes since midnight."""
    h, m = hhmm.split(":")
    return int(h) * 60 + int(m)


def _interval_parts(start: int, end: int) -> list[tuple[int, int]]:
    """Return one or two [s, e) intervals within [0, 1440) for a time range."""
    if end <= start:
        parts = []
        if start < 24 * 60:
            parts.append((start, 24 * 60))
        if end > 0:
            parts.append((0, end))
        return parts
    return [(start, end)]


def _intervals_overlap(
    start_a: int,
    end_a: int,
    start_b: int,
    end_b: int,
) -> bool:
    """Return True when two [start, end) intervals overlap.

    Consecutive intervals (end_a == start_b) do NOT overlap.
    Handles cross-midnight by splitting wrapping intervals at midnight.
    """
    parts_a = _interval_parts(start_a, end_a)
    parts_b = _interval_parts(start_b, end_b)
    for s_a, e_a in parts_a:
        for s_b, e_b in parts_b:
            if max(s_a, s_b) < min(e_a, e_b):
                return True
    return False


def detect_conflicts(
    target_date: date,
    db_path=None,
) -> list[tuple[sqlite3.Row, sqlite3.Row]]:
    """Return pairs of overlapping scheduled occurrences on target_date.

    Accounts for tasks scheduled on target_date as well as tasks scheduled on
    target_date - 1 that cross midnight into target_date.

    Skipped and unscheduled occurrences are excluded.

    Returns:
        List of (occurrence_a, occurrence_b) tuples that overlap on target_date.
    """
    conn = get_connection(db_path)
    try:
        yesterday = target_date - timedelta(days=1)

        # 1. Tasks scheduled on target_date
        today_rows = conn.execute(
            """
            SELECT
                o.id,
                o.task_id,
                t.title,
                t.priority,
                o.start_time,
                o.end_time,
                o.status,
                o.scheduled_date
            FROM task_occurrences AS o
            JOIN tasks AS t ON o.task_id = t.id
            WHERE o.scheduled_date = ?
              AND t.is_active = 1
              AND o.status != 'skipped'
              AND o.start_time IS NOT NULL
              AND o.end_time IS NOT NULL
            ORDER BY o.start_time, o.id
            """,
            (target_date.isoformat(),),
        ).fetchall()

        # 2. Tasks scheduled yesterday that cross midnight into target_date
        yesterday_rows = conn.execute(
            """
            SELECT
                o.id,
                o.task_id,
                t.title,
                t.priority,
                o.start_time,
                o.end_time,
                o.status,
                o.scheduled_date
            FROM task_occurrences AS o
            JOIN tasks AS t ON o.task_id = t.id
            WHERE o.scheduled_date = ?
              AND t.is_active = 1
              AND o.status != 'skipped'
              AND o.start_time IS NOT NULL
              AND o.end_time IS NOT NULL
            ORDER BY o.start_time, o.id
            """,
            (yesterday.isoformat(),),
        ).fetchall()
        yesterday_cross = [
            r for r in yesterday_rows
            if _time_to_minutes(r["start_time"]) >= _time_to_minutes(r["end_time"])
            and _time_to_minutes(r["end_time"]) > 0
        ]
    finally:
        conn.close()

    # Map each occurrence to its active intervals [s, e) ON target_date:
    # For yesterday's cross-midnight tasks: [0, end_time) on target_date
    # For today's tasks:
    #   if start < end: [start, end) on target_date
    #   if start >= end: [start, 1440) on target_date (its tail is on tomorrow)
    active_items: list[tuple[sqlite3.Row, tuple[int, int]]] = []

    for r in yesterday_cross:
        end_m = _time_to_minutes(r["end_time"])
        if end_m > 0:
            active_items.append((r, (0, end_m)))

    for r in today_rows:
        s_m = _time_to_minutes(r["start_time"])
        e_m = _time_to_minutes(r["end_time"])
        if s_m < e_m:
            active_items.append((r, (s_m, e_m)))
        else:
            active_items.append((r, (s_m, 1440)))

    conflicts: list[tuple[sqlite3.Row, sqlite3.Row]] = []
    seen_pairs: set[tuple[int, int]] = set()

    for i in range(len(active_items)):
        for j in range(i + 1, len(active_items)):
            row_a, (sa, ea) = active_items[i]
            row_b, (sb, eb) = active_items[j]

            if row_a["id"] == row_b["id"]:
                continue

            pair_key = (min(row_a["id"], row_b["id"]), max(row_a["id"], row_b["id"]))
            if pair_key in seen_pairs:
                continue

            if max(sa, sb) < min(ea, eb):
                seen_pairs.add(pair_key)
                conflicts.append((row_a, row_b))

    return conflicts


# ---------------------------------------------------------------------------
# Daily planning metrics (Ex05)
# ---------------------------------------------------------------------------


@dataclass
class DailyMetrics:
    """Aggregated metrics for a single day's schedule."""

    total_tasks: int = 0
    completed_tasks: int = 0
    skipped_tasks: int = 0
    pending_tasks: int = 0
    completion_pct: float = 0.0
    total_planned_minutes: int = 0
    remaining_planned_minutes: int = 0
    conflict_count: int = 0
    unscheduled_count: int = 0


def _merge_intervals(intervals: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """Merge overlapping [start, end) intervals (all in minutes-since-midnight)."""
    normalised = []
    for s, e in intervals:
        if e <= s:
            e += 24 * 60
        normalised.append((s, e))

    if not normalised:
        return []

    normalised.sort()
    merged = [normalised[0]]
    for s, e in normalised[1:]:
        if s < merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], e))
        else:
            merged.append((s, e))
    return merged


def compute_daily_metrics(
    target_date: date,
    db_path=None,
) -> DailyMetrics:
    """Compute planning metrics for target_date.

    Overlapping intervals are merged before summing occupied time so that
    double-counting does not inflate the total.
    """
    conn = get_connection(db_path)
    try:
        rows = conn.execute(
            """
            SELECT
                o.id,
                o.task_id,
                o.start_time,
                o.end_time,
                o.status,
                t.estimated_minutes
            FROM task_occurrences AS o
            JOIN tasks AS t ON o.task_id = t.id
            WHERE o.scheduled_date = ?
              AND t.is_active = 1
            """,
            (target_date.isoformat(),),
        ).fetchall()
    finally:
        conn.close()

    metrics = DailyMetrics()
    metrics.total_tasks = len(rows)

    scheduled_intervals: list[tuple[int, int]] = []

    for row in rows:
        status = row["status"]
        if status == "completed":
            metrics.completed_tasks += 1
        elif status == "skipped":
            metrics.skipped_tasks += 1
        else:
            metrics.pending_tasks += 1

        if status != "skipped" and row["start_time"] and row["end_time"]:
            s = _time_to_minutes(row["start_time"])
            e = _time_to_minutes(row["end_time"])
            scheduled_intervals.append((s, e))
        elif not row["start_time"]:
            metrics.unscheduled_count += 1

    if metrics.total_tasks > 0:
        metrics.completion_pct = (
            metrics.completed_tasks / metrics.total_tasks * 100
        )

    merged = _merge_intervals(scheduled_intervals)
    metrics.total_planned_minutes = sum(e - s for s, e in merged)

    pending_intervals: list[tuple[int, int]] = []
    for row in rows:
        if row["status"] == "pending" and row["start_time"] and row["end_time"]:
            s = _time_to_minutes(row["start_time"])
            e = _time_to_minutes(row["end_time"])
            pending_intervals.append((s, e))

    merged_pending = _merge_intervals(pending_intervals)
    metrics.remaining_planned_minutes = sum(e - s for s, e in merged_pending)

    metrics.conflict_count = len(detect_conflicts(target_date, db_path))

    return metrics


# ---------------------------------------------------------------------------
# Occurrence-level rescheduling (Ex03 backend)
# ---------------------------------------------------------------------------


def reschedule_occurrence(
    occurrence_id: int,
    new_date: Optional[str] = None,
    new_start_time: Optional[str] = None,
    new_duration_minutes: Optional[int] = None,
    is_fixed: Optional[bool] = None,
    earliest_start_time: Optional[str] = None,
    latest_end_time: Optional[str] = None,
    db_path=None,
) -> None:
    """Reschedule a single occurrence without touching the parent task series.

    Supported changes:
        - new_date: move to a different day
        - new_start_time: change start time (HH:MM)
        - new_duration_minutes: change duration and recalculate end time
        - is_fixed: occurrence-level fixed/flexible override
        - earliest_start_time, latest_end_time: occurrence-level window overrides

    Constraints:
        - Only pending occurrences can be rescheduled.
        - Completed and skipped occurrences are never modified.
        - For recurring tasks, only the selected occurrence is changed.
        - Preserves original_date so recurrence generation will not duplicate it.

    Raises:
        ValueError: for validation failures or constraint violations.
    """
    conn = get_connection(db_path)
    try:
        row = conn.execute(
            """
            SELECT o.id, o.task_id, o.scheduled_date, o.start_time,
                   o.end_time, o.status, o.original_date,
                   o.original_start_time, o.original_end_time,
                   t.task_type, t.estimated_minutes
            FROM task_occurrences o
            JOIN tasks t ON o.task_id = t.id
            WHERE o.id = ?
            """,
            (occurrence_id,),
        ).fetchone()

        if row is None:
            raise ValueError(f"Occurrence {occurrence_id} does not exist.")

        if row["status"] != "pending":
            raise ValueError(
                f"Cannot reschedule a {row['status']} occurrence."
            )

        # Validate new_date
        target_date = row["scheduled_date"]
        if new_date is not None:
            try:
                d = datetime.strptime(new_date, "%Y-%m-%d").date()
                if d.isoformat() != new_date:
                    raise ValueError
                target_date = new_date
            except (ValueError, TypeError):
                raise ValueError("New date must use YYYY-MM-DD format.")

        # Check unique constraint on target_date for this task
        if target_date != row["scheduled_date"]:
            dup = conn.execute(
                """
                SELECT id FROM task_occurrences
                WHERE task_id = ? AND scheduled_date = ? AND id != ?
                """,
                (row["task_id"], target_date, occurrence_id),
            ).fetchone()
            if dup is not None:
                raise ValueError(
                    f"An occurrence already exists on {target_date} for task {row['task_id']}."
                )

        # Validate new_start_time
        start_time = row["start_time"]
        if new_start_time is not None:
            try:
                parsed = datetime.strptime(new_start_time, "%H:%M")
                if parsed.strftime("%H:%M") != new_start_time:
                    raise ValueError
                start_time = new_start_time
            except (ValueError, TypeError):
                raise ValueError("Start time must use HH:MM format.")

        # Recalculate end time
        duration = new_duration_minutes if new_duration_minutes is not None else row["estimated_minutes"]
        end_time: Optional[str] = None
        if start_time is not None and duration is not None:
            start_dt = datetime.strptime(start_time, "%H:%M")
            end_dt = start_dt + timedelta(minutes=duration)
            end_time = end_dt.strftime("%H:%M")

        # Keep original anchors if they exist, otherwise anchor to current planned values
        row_keys = row.keys() if hasattr(row, "keys") else ()
        original_date = row["original_date"] or row["scheduled_date"]
        orig_s = row["original_start_time"] if "original_start_time" in row_keys and row["original_start_time"] else row["start_time"]
        orig_e = row["original_end_time"] if "original_end_time" in row_keys and row["original_end_time"] else row["end_time"]

        target_is_fixed = is_fixed if is_fixed is not None else bool(row["is_fixed"] if "is_fixed" in row_keys else False)
        if target_is_fixed and start_time is None:
            raise ValueError("Fixed activities require a valid scheduled time.")

        fixed_val = None
        if is_fixed is not None:
            fixed_val = 1 if is_fixed else 0

        with conn:
            conn.execute(
                """
                UPDATE task_occurrences
                SET scheduled_date = ?,
                    start_time = ?,
                    end_time = ?,
                    original_date = ?,
                    original_start_time = COALESCE(original_start_time, ?),
                    original_end_time = COALESCE(original_end_time, ?),
                    is_fixed = COALESCE(?, is_fixed),
                    earliest_start_time = COALESCE(?, earliest_start_time),
                    latest_end_time = COALESCE(?, latest_end_time)
                WHERE id = ?
                """,
                (
                    target_date,
                    start_time,
                    end_time,
                    original_date,
                    orig_s,
                    orig_e,
                    fixed_val,
                    earliest_start_time,
                    latest_end_time,
                    occurrence_id,
                ),
            )
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# AI proposal workflow helpers (Ex06, Ex00 atomicity)
# ---------------------------------------------------------------------------


def validate_proposals(
    proposals: list[ScheduleProposal],
) -> list[tuple[ScheduleProposal, ScheduleProposal]]:
    """Check a list of proposals for time conflicts before persisting.

    Returns pairs of conflicting proposals so the caller / AI can resolve them.
    Does NOT modify the database.
    """
    conflicts: list[tuple[ScheduleProposal, ScheduleProposal]] = []

    scheduled = [
        p for p in proposals
        if p.proposed_start_time and p.proposed_end_time
    ]

    by_date: dict[str, list[ScheduleProposal]] = {}
    for p in scheduled:
        by_date.setdefault(p.proposed_date, []).append(p)

    for day_proposals in by_date.values():
        for i in range(len(day_proposals)):
            for j in range(i + 1, len(day_proposals)):
                a = day_proposals[i]
                b = day_proposals[j]
                sa = _time_to_minutes(a.proposed_start_time)
                ea = _time_to_minutes(a.proposed_end_time)
                sb = _time_to_minutes(b.proposed_start_time)
                eb = _time_to_minutes(b.proposed_end_time)
                if _intervals_overlap(sa, ea, sb, eb):
                    conflicts.append((a, b))

    return conflicts


def apply_proposals(
    proposals: list[ScheduleProposal],
    db_path=None,
) -> int:
    """Persist approved schedule proposals to the database.

    Strictly atomic: if any proposal fails (e.g. non-existent task, non-pending
    or missing occurrence, invalid constraints), the entire transaction rolls
    back and raises an exception.

    Returns:
        Number of occurrences written.
    """
    if not proposals:
        return 0

    conn = get_connection(db_path)
    written = 0
    try:
        with conn:
            for p in proposals:
                # Validate date
                try:
                    d = datetime.strptime(p.proposed_date, "%Y-%m-%d").date()
                    if d.isoformat() != p.proposed_date:
                        raise ValueError
                except (ValueError, TypeError):
                    raise ValueError(f"Invalid proposal date: {p.proposed_date}")

                if p.proposed_start_time:
                    try:
                        pt = datetime.strptime(p.proposed_start_time, "%H:%M")
                        if pt.strftime("%H:%M") != p.proposed_start_time:
                            raise ValueError
                    except (ValueError, TypeError):
                        raise ValueError(f"Invalid proposal start time: {p.proposed_start_time}")

                if p.proposed_end_time:
                    try:
                        et = datetime.strptime(p.proposed_end_time, "%H:%M")
                        if et.strftime("%H:%M") != p.proposed_end_time:
                            raise ValueError
                    except (ValueError, TypeError):
                        raise ValueError(f"Invalid proposal end time: {p.proposed_end_time}")

                if p.is_fixed and not p.proposed_start_time:
                    raise ValueError("Fixed activities require a valid scheduled time.")

                if p.occurrence_id is not None:
                    # Verify occurrence exists and is pending
                    row = conn.execute(
                        "SELECT id, status, is_fixed, scheduled_date, start_time, end_time FROM task_occurrences WHERE id = ?",
                        (p.occurrence_id,),
                    ).fetchone()
                    if row is None:
                        raise ValueError(f"Occurrence {p.occurrence_id} does not exist.")
                    if row["status"] in ("completed", "skipped"):
                        raise ValueError(
                            f"Cannot reschedule {row['status']} occurrence {p.occurrence_id}."
                        )
                    if row["is_fixed"]:
                        date_changed = (p.proposed_date != row["scheduled_date"])
                        time_changed = bool(p.proposed_start_time and p.proposed_start_time != row["start_time"])
                        end_changed = bool(p.proposed_end_time and p.proposed_end_time != row["end_time"])
                        if date_changed or time_changed or end_changed:
                            raise ValueError(f"Fixed activity cannot be moved by schedule proposals (occurrence {p.occurrence_id}).")

                    final_fixed = p.is_fixed if p.is_fixed is not None else bool(row["is_fixed"])
                    final_start = p.proposed_start_time or row["start_time"]
                    if final_fixed and not final_start:
                        raise ValueError("Fixed activities require a valid scheduled time.")

                    cursor = conn.execute(
                        """
                        UPDATE task_occurrences
                        SET scheduled_date = ?,
                            start_time = ?,
                            end_time = ?,
                            is_fixed = COALESCE(?, is_fixed),
                            earliest_start_time = COALESCE(?, earliest_start_time),
                            latest_end_time = COALESCE(?, latest_end_time)
                        WHERE id = ? AND status = 'pending'
                        """,
                        (
                            p.proposed_date,
                            p.proposed_start_time,
                            p.proposed_end_time,
                            1 if p.is_fixed else 0,
                            p.earliest_start_time,
                            p.latest_end_time,
                            p.occurrence_id,
                        ),
                    )
                    if cursor.rowcount == 0:
                        raise ValueError(f"Failed to update occurrence {p.occurrence_id}.")
                    written += 1
                else:
                    # Verify task exists and is active
                    task_row = conn.execute(
                        "SELECT id, is_active, is_fixed, preferred_time FROM tasks WHERE id = ?",
                        (p.task_id,),
                    ).fetchone()
                    if task_row is None:
                        raise ValueError(f"Task {p.task_id} does not exist.")
                    if not task_row["is_active"]:
                        raise ValueError(f"Cannot schedule inactive task {p.task_id}.")

                    existing = conn.execute(
                        "SELECT id, status, is_fixed, scheduled_date, start_time, end_time FROM task_occurrences WHERE task_id = ? AND scheduled_date = ?",
                        (p.task_id, p.proposed_date),
                    ).fetchone()
                    if existing is not None:
                        if existing["status"] in ("completed", "skipped"):
                            raise ValueError(
                                f"Cannot reschedule {existing['status']} occurrence for task {p.task_id} on {p.proposed_date}."
                            )
                        if existing["is_fixed"]:
                            time_changed = bool(p.proposed_start_time and p.proposed_start_time != existing["start_time"])
                            end_changed = bool(p.proposed_end_time and p.proposed_end_time != existing["end_time"])
                            if time_changed or end_changed:
                                raise ValueError(f"Fixed activity cannot be moved by schedule proposals (task {p.task_id} on {p.proposed_date}).")

                    final_fixed = p.is_fixed or bool(task_row["is_fixed"])
                    if final_fixed and not p.proposed_start_time:
                        raise ValueError("Fixed activities require a valid scheduled time.")

                    cursor = conn.execute(
                        """
                        INSERT INTO task_occurrences (
                            task_id, scheduled_date, start_time, end_time, status,
                            original_date, is_fixed, earliest_start_time, latest_end_time
                        )
                        VALUES (?, ?, ?, ?, 'pending', ?, ?, ?, ?)
                        ON CONFLICT(task_id, scheduled_date) DO UPDATE SET
                            start_time = excluded.start_time,
                            end_time = excluded.end_time,
                            is_fixed = excluded.is_fixed,
                            earliest_start_time = excluded.earliest_start_time,
                            latest_end_time = excluded.latest_end_time
                        WHERE status = 'pending'
                        """,
                        (
                            p.task_id,
                            p.proposed_date,
                            p.proposed_start_time,
                            p.proposed_end_time,
                            p.proposed_date,
                            1 if p.is_fixed else 0,
                            p.earliest_start_time,
                            p.latest_end_time,
                        ),
                    )
                    written += 1
    finally:
        conn.close()
    return written
