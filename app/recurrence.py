
"""Recurring task occurrence generation for Tempo."""

import sqlite3
from datetime import date, datetime, timedelta

from app.database import get_connection
from app.models import Task, task_from_row


def occurs_on_date(task: Task, target_date: date) -> bool:
    """Return True if a recurring task occurs on target_date."""

    if not task.is_active or task.task_type != "recurring":
        return False

    if task.start_date is not None:
        start_d = date.fromisoformat(task.start_date)
        if target_date < start_d:
            return False

    if task.end_date is not None:
        end_d = date.fromisoformat(task.end_date)
        if target_date > end_d:
            return False

    if task.recurrence_rule == "daily":
        return True

    if task.recurrence_rule == "weekdays":
        return target_date.weekday() < 5

    if task.recurrence_rule == "weekly":
        return target_date.weekday() == task.recurrence_weekday

    return False


def reconcile_task_occurrences(task: Task, db_path=None) -> int:
    """Safely reconcile occurrences after a task's schedule or properties are updated.

    - Removes pending occurrences that no longer match the updated recurrence rule,
      weekday, date range, or active state.
    - Updates planned start_time and end_time for remaining pending occurrences if
      preferred_time or estimated duration changed.
    - Generates new matching occurrences within the previously scheduled window.
    - Preserves all completed and skipped occurrences and their history.

    Returns:
        Number of removed pending occurrences.
    """
    conn = get_connection(db_path)
    try:
        deleted_count = 0
        with conn:
            rows = conn.execute(
                """
                SELECT id, scheduled_date, status
                FROM task_occurrences
                WHERE task_id = ?
                ORDER BY scheduled_date
                """,
                (task.id,),
            ).fetchall()

            if not rows:
                return 0

            pending_dates = []
            max_date = None

            for row in rows:
                d = date.fromisoformat(row["scheduled_date"])
                if max_date is None or d > max_date:
                    max_date = d

                if row["status"] == "pending":
                    pending_dates.append(d)
                    if not occurs_on_date(task, d):
                        conn.execute(
                            "DELETE FROM task_occurrences WHERE id = ?",
                            (row["id"],),
                        )
                        deleted_count += 1
                    else:
                        end_time = calculate_end_time(
                            task.preferred_time,
                            task.estimated_minutes,
                        )
                        conn.execute(
                            """
                            UPDATE task_occurrences
                            SET start_time = ?, end_time = ?
                            WHERE id = ?
                            """,
                            (task.preferred_time, end_time, row["id"]),
                        )

            if task.is_active and task.task_type == "recurring" and pending_dates and max_date:
                min_pending_date = min(pending_dates)
                current_date = min_pending_date
                while current_date <= max_date:
                    if occurs_on_date(task, current_date):
                        end_time = calculate_end_time(
                            task.preferred_time,
                            task.estimated_minutes,
                        )
                        conn.execute(
                            """
                            INSERT INTO task_occurrences (
                                task_id,
                                scheduled_date,
                                start_time,
                                end_time
                            )
                            VALUES (?, ?, ?, ?)
                            ON CONFLICT(task_id, scheduled_date)
                            DO NOTHING
                            """,
                            (
                                task.id,
                                current_date.isoformat(),
                                task.preferred_time,
                                end_time,
                            ),
                        )
                    current_date += timedelta(days=1)

        return deleted_count
    finally:
        conn.close()


def calculate_end_time(
    start_time: str | None,
    estimated_minutes: int | None,
) -> str | None:
    """Calculate the planned end time in HH:MM format."""

    if start_time is None or estimated_minutes is None:
        return None

    start = datetime.strptime(start_time, "%H:%M")

    end = start + timedelta(minutes=estimated_minutes)

    return end.strftime("%H:%M")


def generate_occurrences(
    start_date: date,
    end_date: date,
    db_path=None,
) -> int:
    """Generate recurring task occurrences for an inclusive date range.

    Existing occurrences are preserved, including their completion status.

    Returns:
        Number of newly inserted occurrences.
    """

    if start_date > end_date:
        raise ValueError("Start date cannot be after end date.")

    conn = get_connection(db_path)

    try:
        rows = conn.execute(
            """
            SELECT *
            FROM tasks
            WHERE is_active = 1
              AND task_type = 'recurring'
            ORDER BY id
            """
        ).fetchall()

        tasks = [task_from_row(row) for row in rows]

        inserted_count = 0

        with conn:
            for task in tasks:
                current_date = start_date

                while current_date <= end_date:
                    if occurs_on_date(task, current_date):
                        end_time = calculate_end_time(
                            task.preferred_time,
                            task.estimated_minutes,
                        )

                        cursor = conn.execute(
                            """
                            INSERT INTO task_occurrences (
                                task_id,
                                scheduled_date,
                                start_time,
                                end_time
                            )
                            VALUES (?, ?, ?, ?)
                            ON CONFLICT(task_id, scheduled_date)
                            DO NOTHING
                            """,
                            (
                                task.id,
                                current_date.isoformat(),
                                task.preferred_time,
                                end_time,
                            ),
                        )

                        inserted_count += cursor.rowcount

                    current_date += timedelta(days=1)

        return inserted_count

    finally:
        conn.close()


def get_occurrences(
    target_date: date,
    db_path=None,
) -> list[sqlite3.Row]:
    """Retrieve scheduled occurrences for a given date."""

    conn = get_connection(db_path)

    try:
        rows = conn.execute(
            """
            SELECT
                o.id,
                o.task_id,
                t.title,
                t.category,
                t.priority,
                t.estimated_minutes,
                o.scheduled_date,
                o.start_time,
                o.end_time,
                o.status,
                o.completed_at
            FROM task_occurrences AS o
            JOIN tasks AS t
                ON o.task_id = t.id
            WHERE o.scheduled_date = ? 
              AND t.is_active = 1
            ORDER BY
                o.start_time IS NULL,
                o.start_time,
                o.id
            """,
            (target_date.isoformat(),),
        ).fetchall()

        return rows

    finally:
        conn.close()
