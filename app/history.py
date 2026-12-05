
"""Task occurrence completion and history management for Tempo."""

import sqlite3
from datetime import datetime

from app.database import get_connection
from app.models import default_is_productive


def _validate_time_format(time_str: str | None) -> None:
    """Validate that a string is in HH:MM format."""
    if time_str is None:
        return
    try:
        parts = time_str.split(":")
        if len(parts) != 2:
            raise ValueError
        h, m = int(parts[0]), int(parts[1])
        if not (0 <= h < 24 and 0 <= m < 60):
            raise ValueError
    except (ValueError, TypeError):
        raise ValueError(f"Time '{time_str}' must be in HH:MM format.")


def complete_occurrence(
    occurrence_id: int,
    actual_minutes: int | None = None,
    notes: str | None = None,
    actual_start: str | None = None,
    actual_end: str | None = None,
    duration_source: str | None = None,
    accept_planned_as_estimated: bool = False,
    db_path=None,
) -> None:
    """Mark an occurrence as completed and record its history.
    
    Accepts optional actual_minutes, notes, actual_start (HH:MM), actual_end (HH:MM),
    duration_source ('recorded' | 'estimated' | 'unknown'), and accept_planned_as_estimated flag.
    """

    if actual_start is not None:
        _validate_time_format(actual_start)
    if actual_end is not None:
        _validate_time_format(actual_end)

    if actual_minutes is None and actual_start is not None and actual_end is not None:
        sm = int(actual_start[:2]) * 60 + int(actual_start[3:5])
        em = int(actual_end[:2]) * 60 + int(actual_end[3:5])
        actual_minutes = (em - sm) if em >= sm else (1440 - sm + em)

    if actual_minutes is not None:
        if type(actual_minutes) is not int or actual_minutes < 0:
            raise ValueError(
                "Actual minutes must be a non-negative integer."
            )

    conn = get_connection(db_path)

    try:
        with conn:
            occurrence = conn.execute(
                """
                SELECT o.id, o.status, o.start_time, o.end_time, t.estimated_minutes
                FROM task_occurrences o
                JOIN tasks t ON o.task_id = t.id
                WHERE o.id = ?
                """,
                (occurrence_id,),
            ).fetchone()

            if occurrence is None:
                raise ValueError(
                    f"Occurrence {occurrence_id} does not exist."
                )

            if occurrence["status"] != "pending":
                raise ValueError(
                    "Only pending occurrences can be completed."
                )

            # Support accepting planned duration as estimated actual duration
            if accept_planned_as_estimated and actual_minutes is None:
                if occurrence["start_time"] and occurrence["end_time"]:
                    sm = int(occurrence["start_time"][:2]) * 60 + int(occurrence["start_time"][3:5])
                    em = int(occurrence["end_time"][:2]) * 60 + int(occurrence["end_time"][3:5])
                    actual_minutes = (em - sm) if em >= sm else (1440 - sm + em)
                elif occurrence["estimated_minutes"]:
                    actual_minutes = occurrence["estimated_minutes"]
                else:
                    actual_minutes = 30
                if duration_source is None:
                    duration_source = "estimated"

            if duration_source is None:
                duration_source = "recorded" if actual_minutes is not None else "unknown"

            completed_at = datetime.now().isoformat(
                timespec="seconds"
            )

            conn.execute(
                """
                UPDATE task_occurrences
                SET status = 'completed',
                    completed_at = ?
                WHERE id = ?
                """,
                (completed_at, occurrence_id),
            )

            conn.execute(
                """
                INSERT INTO task_history (
                    occurrence_id,
                    actual_start,
                    actual_end,
                    actual_minutes,
                    duration_source,
                    notes
                )
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (occurrence_id, actual_start, actual_end, actual_minutes, duration_source, notes),
            )

    finally:
        conn.close()


def update_occurrence_history(
    occurrence_id: int,
    actual_minutes: int | None = None,
    notes: str | None = None,
    actual_start: str | None = None,
    actual_end: str | None = None,
    duration_source: str | None = None,
    db_path=None,
) -> None:
    """Update or insert actual completion history for an occurrence."""
    if actual_start is not None:
        _validate_time_format(actual_start)
    if actual_end is not None:
        _validate_time_format(actual_end)

    if actual_minutes is None and actual_start is not None and actual_end is not None:
        sm = int(actual_start[:2]) * 60 + int(actual_start[3:5])
        em = int(actual_end[:2]) * 60 + int(actual_end[3:5])
        actual_minutes = (em - sm) if em >= sm else (1440 - sm + em)

    if actual_minutes is not None:
        if type(actual_minutes) is not int or actual_minutes < 0:
            raise ValueError("Actual minutes must be a non-negative integer.")

    if duration_source is None:
        duration_source = "recorded" if actual_minutes is not None else "unknown"

    conn = get_connection(db_path)
    try:
        with conn:
            occ = conn.execute(
                "SELECT id, status FROM task_occurrences WHERE id = ?",
                (occurrence_id,),
            ).fetchone()
            if occ is None:
                raise ValueError(f"Occurrence {occurrence_id} does not exist.")

            conn.execute(
                """
                INSERT INTO task_history (
                    occurrence_id, actual_start, actual_end, actual_minutes, duration_source, notes
                ) VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(occurrence_id) DO UPDATE SET
                    actual_start = excluded.actual_start,
                    actual_end = excluded.actual_end,
                    actual_minutes = excluded.actual_minutes,
                    duration_source = excluded.duration_source,
                    notes = excluded.notes
                """,
                (occurrence_id, actual_start, actual_end, actual_minutes, duration_source, notes),
            )
    finally:
        conn.close()


def record_unplanned_activity(
    title: str,
    target_date: str,
    duration_minutes: int,
    category: str = "general",
    priority: str = "medium",
    start_time: str | None = None,
    end_time: str | None = None,
    notes: str | None = None,
    goal_id: int | None = None,
    is_productive: bool | None = None,
    db_path=None,
) -> int:
    """Retrospectively log an unplanned activity as a completed task with actual history.
    
    Returns the ID of the created task_occurrence.
    """
    if not title or not title.strip():
        raise ValueError("Title cannot be empty.")
    if duration_minutes < 0:
        raise ValueError("Duration must be non-negative.")

    if start_time is not None:
        _validate_time_format(start_time)
    if end_time is not None:
        _validate_time_format(end_time)

    if start_time is not None and end_time is None and duration_minutes > 0:
        sm = int(start_time[:2]) * 60 + int(start_time[3:5])
        em = (sm + duration_minutes) % 1440
        end_time = f"{em // 60:02d}:{em % 60:02d}"

    conn = get_connection(db_path)
    try:
        with conn:
            now_iso = datetime.now().isoformat(timespec="seconds")
            prod_val = 1 if (is_productive if is_productive is not None else default_is_productive(category)) else 0
            # 1. Create task marked as unplanned
            cur = conn.execute(
                """
                INSERT INTO tasks (
                    title, description, category, priority, estimated_minutes,
                    task_type, recurrence_rule, created_at, is_active,
                    start_date, end_date, is_fixed, goal_id, is_unplanned, is_productive
                ) VALUES (?, ?, ?, ?, ?, 'one_time', 'none', ?, 1, ?, ?, 0, ?, 1, ?)
                """,
                (
                    title.strip(),
                    notes,
                    category,
                    priority,
                    duration_minutes,
                    now_iso,
                    target_date,
                    target_date,
                    goal_id,
                    prod_val,
                ),
            )
            task_id = cur.lastrowid

            # 2. Create completed occurrence
            occ_cur = conn.execute(
                """
                INSERT INTO task_occurrences (
                    task_id, scheduled_date, start_time, end_time, status,
                    completed_at, original_date, is_fixed
                ) VALUES (?, ?, ?, ?, 'completed', ?, ?, 0)
                """,
                (
                    task_id,
                    target_date,
                    start_time,
                    end_time,
                    now_iso,
                    target_date,
                ),
            )
            occ_id = occ_cur.lastrowid

            # 3. Create task_history
            conn.execute(
                """
                INSERT INTO task_history (
                    occurrence_id, actual_start, actual_end, actual_minutes, duration_source, notes
                ) VALUES (?, ?, ?, ?, 'recorded', ?)
                """,
                (occ_id, start_time, end_time, duration_minutes, notes),
            )

            return occ_id
    finally:
        conn.close()


def skip_occurrence(
    occurrence_id: int,
    reason: str | None = None,
    db_path=None,
) -> None:
    """Mark a pending occurrence as skipped with an optional reason."""

    conn = get_connection(db_path)

    try:
        with conn:
            occurrence = conn.execute(
                """
                SELECT id, status
                FROM task_occurrences
                WHERE id = ?
                """,
                (occurrence_id,),
            ).fetchone()

            if occurrence is None:
                raise ValueError(
                    f"Occurrence {occurrence_id} does not exist."
                )

            if occurrence["status"] != "pending":   # status=completed can be 'skipped'
                raise ValueError(
                    "Only pending occurrences can be skipped."
                )

            conn.execute(
                """
                UPDATE task_occurrences
                SET status = 'skipped',
                    skip_reason = ?
                WHERE id = ?
                """,
                (reason, occurrence_id),
            )

    finally:
        conn.close()


def get_task_history(
    task_id: int,
    db_path=None,
) -> list[sqlite3.Row]:
    """Retrieve completion history for a task."""

    conn = get_connection(db_path)

    try:
        rows = conn.execute(
            """
            SELECT
                h.id,
                h.occurrence_id,
                o.task_id,
                o.scheduled_date,
                o.status,
                o.completed_at,
                h.actual_start,
                h.actual_end,
                h.actual_minutes,
                h.duration_source,
                h.notes
            FROM task_history AS h
            JOIN task_occurrences AS o
                ON h.occurrence_id = o.id
            WHERE o.task_id = ?
            ORDER BY o.scheduled_date DESC, h.id DESC
            """,
            (task_id,),
        ).fetchall()

        return rows

    finally:
        conn.close()


def reopen_occurrence(occurrence_id: int, db_path=None) -> None:
    """Revert a completed or skipped occurrence to pending."""

    conn = get_connection(db_path)

    try:
        with conn:
            cursor = conn.execute(
                """
                UPDATE task_occurrences
                SET status = 'pending',
                    completed_at = NULL
                WHERE id = ?
                  AND status IN ('completed', 'skipped')
                """,
                (occurrence_id,),
            )

            if cursor.rowcount == 0:
                raise ValueError(
                    "Occurrence not found or already pending."
                )

            conn.execute(
                """
                DELETE FROM task_history
                WHERE occurrence_id = ?
                """,
                (occurrence_id,),
            )

    finally:
        conn.close()


def detect_overlapping_activities(
    target_date: str,
    db_path=None,
) -> list[dict]:
    """Identify overlapping activity intervals on a given date.
    
    Checks both explicitly recorded actual time (actual_start to actual_end)
    and scheduled time for activities on target_date. Returns list of overlap details.
    """
    conn = get_connection(db_path)
    try:
        rows = conn.execute(
            """
            SELECT
                o.id AS occurrence_id,
                t.title,
                t.category,
                o.status,
                o.start_time,
                o.end_time,
                h.actual_start,
                h.actual_end,
                h.actual_minutes,
                h.duration_source
            FROM task_occurrences o
            JOIN tasks t ON o.task_id = t.id
            LEFT JOIN task_history h ON o.id = h.occurrence_id
            WHERE o.scheduled_date = ?
            ORDER BY COALESCE(h.actual_start, o.start_time), o.id
            """,
            (target_date,),
        ).fetchall()

        intervals = []
        for r in rows:
            # Use actual time interval if recorded, else scheduled interval if present
            s = r["actual_start"] or r["start_time"]
            e = r["actual_end"] or r["end_time"]
            if s and e:
                sm = int(s[:2]) * 60 + int(s[3:5])
                em = int(e[:2]) * 60 + int(e[3:5])
                if em < sm:
                    em += 1440  # cross-midnight
                intervals.append({
                    "occurrence_id": r["occurrence_id"],
                    "title": r["title"],
                    "category": r["category"],
                    "start": s,
                    "end": e,
                    "start_min": sm,
                    "end_min": em,
                    "is_actual": bool(r["actual_start"] and r["actual_end"]),
                })

        overlaps = []
        for i in range(len(intervals)):
            for j in range(i + 1, len(intervals)):
                a, b = intervals[i], intervals[j]
                # Check for overlap: max(start) < min(end)
                overlap_start = max(a["start_min"], b["start_min"])
                overlap_end = min(a["end_min"], b["end_min"])
                if overlap_start < overlap_end:
                    overlaps.append({
                        "activity_a": a["title"],
                        "occurrence_a_id": a["occurrence_id"],
                        "activity_b": b["title"],
                        "occurrence_b_id": b["occurrence_id"],
                        "overlap_minutes": overlap_end - overlap_start,
                        "overlap_start_min": overlap_start,
                        "overlap_end_min": overlap_end,
                    })

        return overlaps
    finally:
        conn.close()
