"""Goal management operations for Tempo."""

from __future__ import annotations

import json
import sqlite3
from datetime import date, datetime
from typing import Optional

from app.database import get_connection
from app.models import Goal, GoalCreate, Task, task_from_row

PRIORITIES = {"low", "medium", "high"}
GOAL_EDITABLE_FIELDS = {
    "title",
    "description",
    "category",
    "priority",
    "target_minutes_per_week",
    "deadline",
    "preferred_days",
    "is_active",
}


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


def validate_goal(data: GoalCreate) -> None:
    """Validate goal fields and constraints."""
    if not isinstance(data.title, str) or not data.title.strip():
        raise ValueError("Goal title cannot be empty.")

    if data.priority not in PRIORITIES:
        raise ValueError(f"Invalid priority: {data.priority}. Allowed: {sorted(PRIORITIES)}")

    if type(data.target_minutes_per_week) is not int or data.target_minutes_per_week < 0:
        raise ValueError("Target minutes per week must be a non-negative integer.")

    if data.deadline is not None:
        _validate_iso_date(data.deadline, "Deadline")

    if not isinstance(data.preferred_days, list):
        raise ValueError("Preferred days must be a list of weekday integers (0-6).")

    for day in data.preferred_days:
        if type(day) is not int or not 0 <= day <= 6:
            raise ValueError(f"Preferred day must be between 0 (Monday) and 6 (Sunday), got {day}.")


def goal_from_row(row: sqlite3.Row) -> Goal:
    """Convert a SQLite database row into a Goal object."""
    preferred_days = json.loads(row["preferred_days"]) if row["preferred_days"] else []
    return Goal(
        id=row["id"],
        title=row["title"],
        description=row["description"],
        category=row["category"],
        priority=row["priority"],
        target_minutes_per_week=row["target_minutes_per_week"],
        deadline=row["deadline"],
        preferred_days=preferred_days,
        is_active=bool(row["is_active"]),
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def create_goal(data: GoalCreate, db_path=None) -> Goal:
    """Validate, insert, and return a new goal."""
    validate_goal(data)
    now = datetime.now().isoformat(timespec="seconds")
    conn = get_connection(db_path)
    try:
        with conn:
            cursor = conn.execute(
                """
                INSERT INTO goals (
                    title, description, category, priority,
                    target_minutes_per_week, deadline, preferred_days,
                    is_active, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    data.title.strip(),
                    data.description,
                    data.category,
                    data.priority,
                    data.target_minutes_per_week,
                    data.deadline,
                    json.dumps(data.preferred_days),
                    1 if data.is_active else 0,
                    now,
                    now,
                ),
            )
            goal_id = cursor.lastrowid
        return get_goal(goal_id, db_path=db_path)
    finally:
        conn.close()


def get_goal(goal_id: int, db_path=None) -> Goal | None:
    """Retrieve a goal by ID."""
    conn = get_connection(db_path)
    try:
        row = conn.execute("SELECT * FROM goals WHERE id = ?", (goal_id,)).fetchone()
        if row is None:
            return None
        return goal_from_row(row)
    finally:
        conn.close()


def list_goals(
    db_path=None,
    active_only: bool = True,
    category: str | None = None,
    priority: str | None = None,
) -> list[Goal]:
    """List goals with optional filters."""
    conn = get_connection(db_path)
    try:
        query = "SELECT * FROM goals WHERE 1 = 1"
        params = []
        if active_only:
            query += " AND is_active = 1"
        if category is not None:
            query += " AND category = ?"
            params.append(category)
        if priority is not None:
            query += " AND priority = ?"
            params.append(priority)
        query += " ORDER BY id"

        rows = conn.execute(query, params).fetchall()
        return [goal_from_row(row) for row in rows]
    finally:
        conn.close()


def update_goal(goal_id: int, changes: dict, db_path=None) -> Goal:
    """Update selected fields of an existing goal."""
    if not changes:
        raise ValueError("No changes provided.")

    unknown = set(changes) - GOAL_EDITABLE_FIELDS
    if unknown:
        raise ValueError(f"Unknown or non-editable goal fields: {sorted(unknown)}")

    existing = get_goal(goal_id, db_path=db_path)
    if existing is None:
        raise ValueError(f"Goal {goal_id} does not exist.")

    current_data = {
        "title": existing.title,
        "description": existing.description,
        "category": existing.category,
        "priority": existing.priority,
        "target_minutes_per_week": existing.target_minutes_per_week,
        "deadline": existing.deadline,
        "preferred_days": existing.preferred_days,
        "is_active": existing.is_active,
    }
    current_data.update(changes)

    proposed = GoalCreate(**current_data)
    validate_goal(proposed)

    db_changes = dict(changes)
    if "title" in db_changes:
        db_changes["title"] = proposed.title.strip()
    if "preferred_days" in db_changes:
        db_changes["preferred_days"] = json.dumps(proposed.preferred_days)
    if "is_active" in db_changes:
        db_changes["is_active"] = 1 if db_changes["is_active"] else 0

    now = datetime.now().isoformat(timespec="seconds")
    db_changes["updated_at"] = now

    columns = ", ".join(f"{field} = ?" for field in db_changes)
    values = list(db_changes.values())
    values.append(goal_id)

    conn = get_connection(db_path)
    try:
        with conn:
            conn.execute(f"UPDATE goals SET {columns} WHERE id = ?", values)
        return get_goal(goal_id, db_path=db_path)
    finally:
        conn.close()


def archive_goal(goal_id: int, db_path=None) -> None:
    """Archive a goal without deleting its record or past associations."""
    conn = get_connection(db_path)
    try:
        now = datetime.now().isoformat(timespec="seconds")
        with conn:
            cursor = conn.execute(
                "UPDATE goals SET is_active = 0, updated_at = ? WHERE id = ?",
                (now, goal_id),
            )
            if cursor.rowcount == 0:
                raise ValueError(f"Goal {goal_id} does not exist.")
    finally:
        conn.close()


def delete_goal(goal_id: int, db_path=None) -> None:
    """Permanently delete a goal.

    Associated tasks have their goal_id set to NULL automatically via SQLite CASCADE.
    """
    conn = get_connection(db_path)
    try:
        with conn:
            cursor = conn.execute("DELETE FROM goals WHERE id = ?", (goal_id,))
            if cursor.rowcount == 0:
                raise ValueError(f"Goal {goal_id} does not exist.")
    finally:
        conn.close()


def get_tasks_for_goal(goal_id: int, active_only: bool = True, db_path=None) -> list[Task]:
    """Retrieve all tasks linked to a specific goal."""
    conn = get_connection(db_path)
    try:
        query = "SELECT * FROM tasks WHERE goal_id = ?"
        params = [goal_id]
        if active_only:
            query += " AND is_active = 1"
        query += " ORDER BY id"
        rows = conn.execute(query, params).fetchall()
        return [task_from_row(row) for row in rows]
    finally:
        conn.close()


def link_task_to_goal(task_id: int, goal_id: int | None, db_path=None) -> None:
    """Associate a task with a goal, or unlink by passing goal_id=None."""
    conn = get_connection(db_path)
    try:
        with conn:
            if goal_id is not None:
                g = conn.execute("SELECT id FROM goals WHERE id = ?", (goal_id,)).fetchone()
                if g is None:
                    raise ValueError(f"Goal {goal_id} does not exist.")

            cursor = conn.execute("UPDATE tasks SET goal_id = ? WHERE id = ?", (goal_id, task_id))
            if cursor.rowcount == 0:
                raise ValueError(f"Task {task_id} does not exist.")
    finally:
        conn.close()
