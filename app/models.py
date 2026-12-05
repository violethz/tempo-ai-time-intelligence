"""Data models for Tempo's task management and personal planning system."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Any, Optional


STANDARD_CATEGORIES = [
    "Work & Career",
    "Learning",
    "Household Chores",
    "Health & Wellbeing",
    "Hobbies & Leisure",
    "Social & Family",
    "Personal Care",
    "Transportation",
    "Rest",
]

DEFAULT_NON_PRODUCTIVE_CATEGORIES = {
    "Household Chores",
    "Personal Care",
    "Transportation",
    "Rest",
}


def default_is_productive(category: str | None) -> bool:
    """Return whether an activity category defaults to productive time for workload accounting."""
    if not category:
        return True
    return category not in DEFAULT_NON_PRODUCTIVE_CATEGORIES


@dataclass
class TaskCreate:
    """Input data required to create a new task."""

    title: str
    description: str | None = None
    category: str | None = None
    priority: str = "medium"
    estimated_minutes: int | None = None
    task_type: str = "one_time"
    recurrence_rule: str = "none"
    recurrence_weekday: int | None = None
    preferred_time: str | None = None
    deadline: str | None = None
    start_date: str | None = None
    end_date: str | None = None
    is_fixed: bool = False
    earliest_start_time: str | None = None
    latest_end_time: str | None = None
    goal_id: int | None = None
    is_unplanned: bool = False
    is_productive: bool | None = None


@dataclass
class Task:
    """A task already stored in the SQLite database."""

    id: int
    title: str
    description: str | None
    category: str | None
    priority: str
    estimated_minutes: int | None
    task_type: str
    recurrence_rule: str
    recurrence_weekday: int | None
    preferred_time: str | None
    deadline: str | None
    created_at: str
    is_active: bool
    start_date: str | None = None
    end_date: str | None = None
    is_fixed: bool = False
    earliest_start_time: str | None = None
    latest_end_time: str | None = None
    goal_id: int | None = None
    is_unplanned: bool = False
    is_productive: bool | None = None


def task_from_row(row: sqlite3.Row) -> Task:
    """Convert a SQLite database row into a Task object."""
    row_keys = row.keys() if hasattr(row, "keys") else ()
    return Task(
        id=row["id"],
        title=row["title"],
        description=row["description"],
        category=row["category"],
        priority=row["priority"],
        estimated_minutes=row["estimated_minutes"],
        task_type=row["task_type"],
        recurrence_rule=row["recurrence_rule"],
        recurrence_weekday=row["recurrence_weekday"],
        preferred_time=row["preferred_time"],
        deadline=row["deadline"],
        created_at=row["created_at"],
        is_active=bool(row["is_active"]),
        start_date=row["start_date"] if "start_date" in row_keys else None,
        end_date=row["end_date"] if "end_date" in row_keys else None,
        is_fixed=bool(row["is_fixed"]) if "is_fixed" in row_keys and row["is_fixed"] is not None else False,
        earliest_start_time=row["earliest_start_time"] if "earliest_start_time" in row_keys else None,
        latest_end_time=row["latest_end_time"] if "latest_end_time" in row_keys else None,
        goal_id=row["goal_id"] if "goal_id" in row_keys else None,
        is_unplanned=bool(row["is_unplanned"]) if "is_unplanned" in row_keys and row["is_unplanned"] is not None else False,
        is_productive=bool(row["is_productive"]) if "is_productive" in row_keys and row["is_productive"] is not None else None,
    )


# ---------------------------------------------------------------------------
# User Profile and Preferences Models (Ex 01, 02)
# ---------------------------------------------------------------------------

VALID_ROLES = {
    "job_seeker": "Job seeker",
    "aspiring_entrepreneur": "Aspiring entrepreneur",
    "student": "Student",
    "employed_professional": "Employed professional",
    "freelancer": "Freelancer",
    "other": "Other",
}


@dataclass
class UserProfile:
    """Persistent user profile model."""

    display_name: str | None = None
    roles: list[str] = field(default_factory=list)
    custom_role: str | None = None
    short_term_objectives: str | None = None
    long_term_objectives: str | None = None
    timezone: str = "UTC"
    created_at: str | None = None
    updated_at: str | None = None


@dataclass
class PlanningPreferences:
    """User daily routine and availability preferences."""

    wake_up_time: str = "07:00"
    bedtime: str = "23:00"
    max_productive_minutes_per_day: int = 480
    preferred_focus_periods: list[str] = field(default_factory=lambda: ["morning"])
    shower_start_time: str | None = None
    shower_duration_minutes: int | None = None
    lunch_start_time: str | None = "12:00"
    lunch_duration_minutes: int | None = 60
    dinner_start_time: str | None = "19:00"
    dinner_duration_minutes: int | None = 60
    custom_routines: list[dict] = field(default_factory=list)
    min_break_duration: int = 15
    preferred_transition_buffer: int = 10
    max_continuous_focus_duration: int = 90
    created_at: str | None = None
    updated_at: str | None = None


@dataclass
class AvailabilityWindow:
    """Configured available time window for a weekday."""

    weekday: int                       # 0 = Monday, ..., 6 = Sunday
    start_time: str                    # HH:MM
    end_time: str                      # HH:MM
    is_available: bool = True
    id: int | None = None


# ---------------------------------------------------------------------------
# Goal Model (Ex 03)
# ---------------------------------------------------------------------------

@dataclass
class Goal:
    """A user-defined goal with time allocation targets."""

    id: int
    title: str
    description: str | None
    category: str | None
    priority: str
    target_minutes_per_week: int
    deadline: str | None
    preferred_days: list[int]
    is_active: bool
    created_at: str
    updated_at: str


@dataclass
class GoalCreate:
    """Input payload to create or update a goal."""

    title: str
    description: str | None = None
    category: str | None = None
    priority: str = "medium"
    target_minutes_per_week: int = 0
    deadline: str | None = None
    preferred_days: list[int] = field(default_factory=list)
    is_active: bool = True


# ---------------------------------------------------------------------------
# Structured Planning Context (Ex 07)
# ---------------------------------------------------------------------------

@dataclass
class PlanningContext:
    """Structured planning context for optimization and future AI planner."""

    planning_date: str
    profile: dict[str, Any]
    active_goals: list[dict[str, Any]]
    daily_routine: dict[str, Any]
    weekly_availability: list[dict[str, Any]]
    productivity_preferences: dict[str, Any]
    scheduling_constraints: dict[str, Any]
    fixed_commitments: list[dict[str, Any]]
    flexible_tasks: list[dict[str, Any]]
    scheduled_occurrences: list[dict[str, Any]]
    unscheduled_tasks: list[dict[str, Any]]
    completed_and_skipped: list[dict[str, Any]]
    remaining_available_capacity: int
    existing_conflicts: list[dict[str, Any]]

    def to_dict(self) -> dict[str, Any]:
        """Convert planning context to a dictionary."""
        return asdict(self)

    def to_json(self, indent: int = 2) -> str:
        """Serialize planning context to a formatted JSON string."""
        return json.dumps(self.to_dict(), indent=indent, default=str)


# ---------------------------------------------------------------------------
# Daily Reflection & Wellbeing (Step 10F)
# ---------------------------------------------------------------------------

@dataclass
class DailyReflection:
    """One editable self-reflection per date. Only mood is required."""

    reflection_date: str               # YYYY-MM-DD
    mood: int                          # 1-10
    energy: int | None = None          # 1-10, optional
    went_well: str | None = None
    improve_tomorrow: str | None = None
    notes: str | None = None
    id: int | None = None
    created_at: str | None = None
    updated_at: str | None = None


@dataclass
class WellbeingItem:
    """A user-editable Daily Wellbeing checklist item."""

    id: int
    label: str
    sort_order: int = 0
    is_active: bool = True
