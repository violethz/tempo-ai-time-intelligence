"""Task management operations for Tempo."""

from dataclasses import asdict
from datetime import date, datetime, time

from app.database import get_connection
from app.models import Task, TaskCreate, task_from_row
from app.recurrence import (
    calculate_end_time,
    create_one_time_occurrence,
    reconcile_task_occurrences,
    reschedule_one_time_occurrence,
    reschedule_one_time_task,
)

PRIORITIES = {"low", "medium", "high"}
TASK_TYPES = {"one_time", "recurring"}
RECURRENCE_RULES = {"none", "daily", "weekdays", "weekly"}

EDITABLE_FIELDS = {
    "title",
    "description",
    "category",
    "priority",
    "estimated_minutes",
    "task_type",
    "recurrence_rule",
    "recurrence_weekday",
    "preferred_time",
    "deadline",
    "start_date",
    "end_date",
    "is_fixed",
    "earliest_start_time",
    "latest_end_time",
    "goal_id",
    "is_productive",
}


def sync_end_time(start_t: time, duration_minutes: int) -> time:
    """Calculate end time from start time and duration in minutes, handling midnight crossing."""
    sm = start_t.hour * 60 + start_t.minute
    dur = max(1, min(1440, int(duration_minutes)))
    em = (sm + dur) % 1440
    return time(em // 60, em % 60)


def sync_duration(start_t: time, end_t: time) -> int:
    """Calculate duration in minutes from start time and end time, handling midnight crossing."""
    sm = start_t.hour * 60 + start_t.minute
    em = end_t.hour * 60 + end_t.minute
    diff = (em - sm) % 1440
    return 1440 if diff == 0 else diff


def _validate_iso_date(value: str, field_name: str) -> date:
    """Validate that value is a string with exact YYYY-MM-DD format."""
    if not isinstance(value, str):
        raise ValueError(f"{field_name} must use YYYY-MM-DD format.")
    try:
        parsed = datetime.strptime(value, "%Y-%m-%d").date()
        if parsed.isoformat() != value:
            raise ValueError
        return parsed
    except (ValueError, TypeError):
        raise ValueError(f"{field_name} must use YYYY-MM-DD format.") from None


def validate_task(data: TaskCreate) -> None:
    """Validate task fields and recurrence consistency."""

    if not isinstance(data.title, str) or not data.title.strip():
        raise ValueError("Task title cannot be empty.")

    if data.priority not in PRIORITIES:
        raise ValueError(
            f"Invalid priority: {data.priority}"
        )

    if (
        data.estimated_minutes is not None
        and (
            type(data.estimated_minutes) is not int
            or data.estimated_minutes <= 0
        )
    ):
        raise ValueError(
            "Estimated duration must be a positive integer."
        )

    if data.task_type not in TASK_TYPES:
        raise ValueError(
            f"Invalid task type: {data.task_type}"
        )

    if data.recurrence_rule not in RECURRENCE_RULES:
        raise ValueError(
            f"Invalid recurrence rule: {data.recurrence_rule}"
        )

    if data.task_type == "one_time":
        if data.recurrence_rule != "none":
            raise ValueError(
                "One-time tasks cannot have recurrence rules."
            )

    if data.task_type == "recurring":
        if data.recurrence_rule == "none":
            raise ValueError(
                "Recurring tasks require a recurrence rule."
            )

    if data.recurrence_rule == "weekly":
        if (
            type(data.recurrence_weekday) is not int
            or not 0 <= data.recurrence_weekday <= 6
        ):
            raise ValueError(
                "Weekly tasks require a weekday from 0 to 6."
            )
    elif data.recurrence_weekday is not None:
        raise ValueError(
            "Only weekly tasks can specify a recurrence weekday."
        )

    if data.preferred_time is not None:
        try:
            parsed = datetime.strptime(
                data.preferred_time, "%H:%M"
            )
            if parsed.strftime("%H:%M") != data.preferred_time:
                raise ValueError
        except (ValueError, TypeError):
            raise ValueError(
                "Preferred time must use HH:MM format."
            ) from None

    if data.earliest_start_time is not None:
        try:
            parsed = datetime.strptime(data.earliest_start_time, "%H:%M")
            if parsed.strftime("%H:%M") != data.earliest_start_time:
                raise ValueError
        except (ValueError, TypeError):
            raise ValueError("Earliest start time must use HH:MM format.") from None

    if data.latest_end_time is not None:
        try:
            parsed = datetime.strptime(data.latest_end_time, "%H:%M")
            if parsed.strftime("%H:%M") != data.latest_end_time:
                raise ValueError
        except (ValueError, TypeError):
            raise ValueError("Latest end time must use HH:MM format.") from None

    if data.earliest_start_time and data.latest_end_time:
        if data.earliest_start_time > data.latest_end_time:
            raise ValueError("Earliest start time cannot be later than latest end time.")

    if data.is_fixed:
        if not data.preferred_time:
            raise ValueError("Fixed activities require a valid scheduled time (preferred_time).")

    if data.deadline is not None:
        try:
            if "T" in data.deadline:
                datetime.fromisoformat(data.deadline)
            else:
                date.fromisoformat(data.deadline)
        except (ValueError, TypeError, AttributeError):
            raise ValueError(
                "Deadline must be a valid ISO date or datetime."
            ) from None

    start_d = None
    end_d = None

    if data.start_date is not None:
        start_d = _validate_iso_date(data.start_date, "Start date")

    if data.end_date is not None:
        end_d = _validate_iso_date(data.end_date, "End date")

    if start_d is not None and end_d is not None and end_d < start_d:
        raise ValueError("End date cannot be earlier than start date.")


def get_task(
    task_id: int,
    db_path=None,
) -> Task | None:
    """Retrieve a task by its ID."""

    conn = get_connection(db_path)

    try:
        row = conn.execute(
            "SELECT * FROM tasks WHERE id = ?",
            (task_id,),
        ).fetchone()

        if row is None:
            return None

        return task_from_row(row)

    finally:
        conn.close()


def insert_task(conn, data: TaskCreate) -> int:
    """Validate and insert a task using an open connection (no commit).

    Lets callers create several tasks inside one transaction. A one-time task
    with a start_date also gets its single occurrence. Returns the new task id.
    """

    validate_task(data)

    cursor = conn.execute(
        """
        INSERT INTO tasks (
            title,
            description,
            category,
            priority,
            estimated_minutes,
            task_type,
            recurrence_rule,
            recurrence_weekday,
            preferred_time,
            deadline,
            start_date,
            end_date,
            is_fixed,
            earliest_start_time,
            latest_end_time,
            goal_id,
            is_unplanned,
            is_productive
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            data.title.strip(),
            data.description,
            data.category,
            data.priority,
            data.estimated_minutes,
            data.task_type,
            data.recurrence_rule,
            data.recurrence_weekday,
            data.preferred_time,
            data.deadline,
            data.start_date,
            data.end_date,
            1 if data.is_fixed else 0,
            data.earliest_start_time,
            data.latest_end_time,
            data.goal_id,
            1 if getattr(data, "is_unplanned", False) else 0,
            (1 if data.is_productive else 0) if getattr(data, "is_productive", None) is not None else None,
        ),
    )

    task_id = cursor.lastrowid

    if data.task_type == "one_time" and data.start_date is not None:
        end_time = calculate_end_time(
            data.preferred_time,
            data.estimated_minutes,
        )
        conn.execute(
            """
            INSERT INTO task_occurrences (
                task_id,
                scheduled_date,
                start_time,
                end_time,
                status,
                original_date,
                is_fixed,
                earliest_start_time,
                latest_end_time
            )
            VALUES (?, ?, ?, ?, 'pending', ?, ?, ?, ?)
            ON CONFLICT(task_id, scheduled_date) DO NOTHING
            """,
            (
                task_id,
                data.start_date,
                data.preferred_time,
                end_time,
                data.start_date,
                1 if data.is_fixed else 0,
                data.earliest_start_time,
                data.latest_end_time,
            ),
        )

    return task_id


def create_task(
    data: TaskCreate,
    db_path=None,
) -> Task:
    """Validate, insert, and return a new task."""

    validate_task(data)

    conn = get_connection(db_path)

    try:
        with conn:
            task_id = insert_task(conn, data)

        return get_task(task_id, db_path)

    finally:
        conn.close()


def list_tasks(
    db_path=None,
    active_only: bool = True,
    priority: str | None = None,
    category: str | None = None,
    goal_id: int | None = None,
    is_fixed: bool | None = None,
) -> list[Task]:
    """List tasks with optional filters."""

    if priority is not None and priority not in PRIORITIES:
        raise ValueError("Invalid priority filter.")

    conn = get_connection(db_path)

    try:
        query = "SELECT * FROM tasks WHERE 1 = 1"
        parameters = []

        if active_only:
            query += " AND is_active = ?"
            parameters.append(1)

        if priority is not None:
            query += " AND priority = ?"
            parameters.append(priority)

        if category is not None:
            query += " AND category = ?"
            parameters.append(category)

        if goal_id is not None:
            query += " AND goal_id = ?"
            parameters.append(goal_id)

        if is_fixed is not None:
            query += " AND is_fixed = ?"
            parameters.append(1 if is_fixed else 0)

        query += " ORDER BY id"

        rows = conn.execute(
            query, parameters
        ).fetchall()

        return [task_from_row(row) for row in rows]

    finally:
        conn.close()


def update_task(
    task_id: int,
    changes: dict,
    db_path=None,
) -> Task:
    """Update selected fields of an existing task."""

    if not changes:
        raise ValueError("No changes provided.")

    unknown = set(changes) - EDITABLE_FIELDS

    if unknown:
        raise ValueError(
            f"Unknown or non-editable fields: {sorted(unknown)}"
        )

    existing = get_task(task_id, db_path)

    if existing is None:
        raise ValueError(f"Task {task_id} does not exist.")

    # Build the complete proposed task state.
    current_data = {
        field: getattr(existing, field)
        for field in EDITABLE_FIELDS
    }

    current_data.update(changes)

    proposed = TaskCreate(**current_data)
    validate_task(proposed)

    if "start_date" in changes and existing.task_type == "one_time":
        conn_check = get_connection(db_path)
        try:
            non_pending = conn_check.execute(
                """
                SELECT status FROM task_occurrences
                WHERE task_id = ? AND status IN ('completed', 'skipped')
                """,
                (task_id,),
            ).fetchone()
            if non_pending is not None:
                raise ValueError(
                    f"Cannot reschedule a {non_pending['status']} one-time task."
                )
        finally:
            conn_check.close()

    # Store normalized title, just as create_task does.
    db_changes = dict(changes)
    if "title" in db_changes:
        db_changes["title"] = proposed.title.strip()
    if "is_fixed" in db_changes:
        db_changes["is_fixed"] = 1 if db_changes["is_fixed"] else 0
    if "is_productive" in db_changes:
        db_changes["is_productive"] = (1 if db_changes["is_productive"] else 0) if db_changes["is_productive"] is not None else None

    columns = ", ".join(
        f"{field} = ?" for field in db_changes
    )

    values = list(db_changes.values())
    values.append(task_id)

    conn = get_connection(db_path)

    try:
        with conn:
            conn.execute(
                f"UPDATE tasks SET {columns} WHERE id = ?",
                values,
            )

        updated_task = get_task(task_id, db_path)
        if updated_task:
            reconcile_task_occurrences(updated_task, db_path)

        return updated_task

    finally:
        conn.close()


def archive_task(
    task_id: int,
    db_path=None,
) -> None:
    """Archive a task without deleting its history."""

    conn = get_connection(db_path)

    try:
        with conn:
            cursor = conn.execute(
                """
                UPDATE tasks
                SET is_active = 0
                WHERE id = ?
                """,
                (task_id,),
            )

            if cursor.rowcount == 0:
                raise ValueError(
                    f"Task {task_id} does not exist."
                )

        task = get_task(task_id, db_path)
        if task:
            reconcile_task_occurrences(task, db_path)

    finally:
        conn.close()


def delete_occurrence(
    occurrence_id: int,
    db_path=None,
) -> None:
    """Permanently delete a single occurrence and its history without deleting the parent task."""
    conn = get_connection(db_path)
    try:
        with conn:
            cursor = conn.execute(
                """
                DELETE FROM task_occurrences
                WHERE id = ?
                """,
                (occurrence_id,),
            )
            if cursor.rowcount == 0:
                raise ValueError(
                    f"Occurrence {occurrence_id} does not exist."
                )
    finally:
        conn.close()


def delete_task(
    task_id: int,
    db_path=None,
) -> None:
    """Permanently delete a task, its occurrences, and history."""

    conn = get_connection(db_path)

    try:
        with conn:
            cursor = conn.execute(
                """
                DELETE FROM tasks
                WHERE id = ?
                """,
                (task_id,),
            )

            if cursor.rowcount == 0:
                raise ValueError(
                    f"Task {task_id} does not exist."
                )

    finally:
        conn.close()
