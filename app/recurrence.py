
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
    - For one-time tasks, reschedules the single pending occurrence to the
      task's current start_date.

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
                # No existing occurrences — for one-time tasks, create one
                # if the task is active and has a scheduled date.
                if (
                    task.is_active
                    and task.task_type == "one_time"
                    and task.start_date is not None
                ):
                    end_time = calculate_end_time(
                        task.preferred_time,
                        task.estimated_minutes,
                    )
                    conn.execute(
                        """
                        INSERT INTO task_occurrences (
                            task_id, scheduled_date, start_time, end_time
                        )
                        VALUES (?, ?, ?, ?)
                        ON CONFLICT(task_id, scheduled_date) DO NOTHING
                        """,
                        (
                            task.id,
                            task.start_date,
                            task.preferred_time,
                            end_time,
                        ),
                    )
                return 0

            # --- One-time task reconciliation ---
            if task.task_type == "one_time":
                end_time = calculate_end_time(
                    task.preferred_time,
                    task.estimated_minutes,
                )
                for row in rows:
                    if row["status"] == "pending":
                        if not task.is_active:
                            # Archived — remove pending occurrence
                            conn.execute(
                                "DELETE FROM task_occurrences WHERE id = ?",
                                (row["id"],),
                            )
                            deleted_count += 1
                        elif task.start_date is not None:
                            # Reschedule to the new date and update times
                            conn.execute(
                                """
                                UPDATE task_occurrences
                                SET scheduled_date = ?,
                                    start_time = ?,
                                    end_time = ?
                                WHERE id = ?
                                """,
                                (
                                    task.start_date,
                                    task.preferred_time,
                                    end_time,
                                    row["id"],
                                ),
                            )
                return deleted_count

            # --- Recurring task reconciliation ---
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


def create_one_time_occurrence(
    task_id: int,
    scheduled_date: date | str,
    db_path=None,
) -> int:
    """Create exactly one occurrence for a one-time task.

    Args:
        task_id: ID of an existing one-time task.
        scheduled_date: Date object or ISO string (YYYY-MM-DD).
        db_path: Optional SQLite database path.

    Returns:
        The integer ID of the created occurrence.

    Raises:
        ValueError: If task does not exist, is not a one_time task,
                    scheduled_date is invalid, or an occurrence already exists.
    """
    if isinstance(scheduled_date, str):
        try:
            d = datetime.strptime(scheduled_date, "%Y-%m-%d").date()
            if d.isoformat() != scheduled_date:
                raise ValueError
            iso_date = scheduled_date
        except (ValueError, TypeError):
            raise ValueError("Scheduled date must use YYYY-MM-DD format.")
    elif isinstance(scheduled_date, date):
        iso_date = scheduled_date.isoformat()
    else:
        raise ValueError("Scheduled date must use YYYY-MM-DD format.")

    conn = get_connection(db_path)
    try:
        with conn:
            row = conn.execute(
                "SELECT * FROM tasks WHERE id = ?",
                (task_id,),
            ).fetchone()

            if row is None:
                raise ValueError(f"Task {task_id} does not exist.")

            task = task_from_row(row)

            if task.task_type != "one_time":
                raise ValueError(
                    f"Task {task_id} is of type '{task.task_type}', not 'one_time'."
                )

            # Prevent duplicate occurrences
            existing = conn.execute(
                "SELECT id, scheduled_date FROM task_occurrences WHERE task_id = ?",
                (task_id,),
            ).fetchone()

            if existing is not None:
                raise ValueError(
                    f"An occurrence already exists for task {task_id}."
                )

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
                    end_time,
                    status
                )
                VALUES (?, ?, ?, ?, 'pending')
                """,
                (
                    task_id,
                    iso_date,
                    task.preferred_time,
                    end_time,
                ),
            )

            occ_id = cursor.lastrowid

            if task.start_date != iso_date:
                conn.execute(
                    "UPDATE tasks SET start_date = ? WHERE id = ?",
                    (iso_date, task_id),
                )

            return occ_id
    finally:
        conn.close()


def reschedule_one_time_occurrence(
    occurrence_id: int,
    new_date: date | str,
    db_path=None,
) -> None:
    """Reschedule an existing pending one-time task occurrence to a new date.

    Args:
        occurrence_id: ID of the occurrence to reschedule.
        new_date: New date as date object or ISO string (YYYY-MM-DD).
        db_path: Optional SQLite database path.

    Raises:
        ValueError: If occurrence does not exist, is not pending, or is not a
                    one-time task occurrence, or date format is invalid.
    """
    if isinstance(new_date, str):
        try:
            d = datetime.strptime(new_date, "%Y-%m-%d").date()
            if d.isoformat() != new_date:
                raise ValueError
            iso_date = new_date
        except (ValueError, TypeError):
            raise ValueError("New date must use YYYY-MM-DD format.")
    elif isinstance(new_date, date):
        iso_date = new_date.isoformat()
    else:
        raise ValueError("New date must use YYYY-MM-DD format.")

    conn = get_connection(db_path)
    try:
        with conn:
            row = conn.execute(
                """
                SELECT o.id, o.task_id, o.scheduled_date, o.status, t.task_type
                FROM task_occurrences o
                JOIN tasks t ON o.task_id = t.id
                WHERE o.id = ?
                """,
                (occurrence_id,),
            ).fetchone()

            if row is None:
                raise ValueError(f"Occurrence {occurrence_id} does not exist.")

            if row["task_type"] != "one_time":
                raise ValueError(
                    f"Occurrence {occurrence_id} does not belong to a one-time task."
                )

            if row["status"] != "pending":
                raise ValueError(
                    f"Cannot reschedule a {row['status']} occurrence."
                )

            # Prevent duplicate occurrences for this task on the target date
            dup = conn.execute(
                """
                SELECT id FROM task_occurrences
                WHERE task_id = ? AND scheduled_date = ? AND id != ?
                """,
                (row["task_id"], iso_date, occurrence_id),
            ).fetchone()
            if dup is not None:
                raise ValueError(
                    f"An occurrence already exists on {iso_date} for task {row['task_id']}."
                )

            conn.execute(
                """
                UPDATE task_occurrences
                SET scheduled_date = ?
                WHERE id = ?
                """,
                (iso_date, occurrence_id),
            )

            conn.execute(
                """
                UPDATE tasks
                SET start_date = ?
                WHERE id = ?
                """,
                (iso_date, row["task_id"]),
            )
    finally:
        conn.close()


def reschedule_one_time_task(
    task_id: int,
    new_date: date | str,
    db_path=None,
) -> None:
    """Reschedule a one-time task to a new date.

    Args:
        task_id: ID of the one-time task.
        new_date: New date as date object or ISO string (YYYY-MM-DD).
        db_path: Optional SQLite database path.

    Raises:
        ValueError: If task not found, not one-time, or occurrence is not pending.
    """
    conn = get_connection(db_path)
    try:
        task_row = conn.execute(
            "SELECT id, task_type FROM tasks WHERE id = ?",
            (task_id,),
        ).fetchone()

        if task_row is None:
            raise ValueError(f"Task {task_id} does not exist.")

        if task_row["task_type"] != "one_time":
            raise ValueError(f"Task {task_id} is not a one-time task.")

        occ = conn.execute(
            "SELECT id FROM task_occurrences WHERE task_id = ?",
            (task_id,),
        ).fetchone()
    finally:
        conn.close()

    if occ is None:
        create_one_time_occurrence(task_id, new_date, db_path=db_path)
    else:
        reschedule_one_time_occurrence(occ["id"], new_date, db_path=db_path)


def generate_occurrences(
    start_date: date,
    end_date: date,
    db_path=None,
) -> int:
    """Generate task occurrences for an inclusive date range.

    For recurring tasks, an occurrence is created on each day the task's
    recurrence rule matches.  For one-time tasks whose ``start_date``
    (i.e. scheduled date) falls inside the range, a single occurrence is
    created on that date.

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
            ORDER BY id
            """
        ).fetchall()

        tasks = [task_from_row(row) for row in rows]

        inserted_count = 0

        with conn:
            for task in tasks:
                if task.task_type == "one_time":
                    # One-time tasks store their scheduled date in
                    # start_date.  Create a single occurrence if that
                    # date falls inside the requested window.
                    if task.start_date is None:
                        continue
                    scheduled = date.fromisoformat(task.start_date)
                    if scheduled < start_date or scheduled > end_date:
                        continue

                    existing = conn.execute(
                        "SELECT id FROM task_occurrences WHERE task_id = ?",
                        (task.id,),
                    ).fetchone()
                    if existing is not None:
                        continue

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
                            scheduled.isoformat(),
                            task.preferred_time,
                            end_time,
                        ),
                    )

                    inserted_count += cursor.rowcount

                elif task.task_type == "recurring":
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
                t.task_type,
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
