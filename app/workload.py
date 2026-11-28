"""Feasibility, workload validation, and AI planning context generation for Tempo."""

from __future__ import annotations

import json
from dataclasses import asdict
from datetime import date, datetime, timedelta
from typing import Any, Optional

from app.database import get_connection
from app.goals import list_goals
from app.models import (
    AvailabilityWindow,
    Goal,
    PlanningContext,
    PlanningPreferences,
    Task,
    UserProfile,
    task_from_row,
)
from app.profiles import (
    calculate_sleep_and_waking_minutes,
    get_availability_windows,
    get_preferences,
    get_profile,
)
from app.recurrence import get_occurrences
from app.scheduling import (
    _merge_intervals,
    _time_to_minutes,
    detect_conflicts,
)


# ---------------------------------------------------------------------------
# Exercise 06: Feasibility and Workload Validation
# ---------------------------------------------------------------------------


def get_available_planning_minutes(target_date: date, db_path=None) -> int:
    """Calculate the total configured available planning minutes for target_date.

    If availability windows are defined for target_date.weekday(), sums the
    non-overlapping duration of available windows.
    If no windows are configured for that day, falls back to gross waking minutes
    minus routine meal breaks (lunch + dinner), capped by max_productive_minutes_per_day.

    Preferred focus periods are NOT deducted from available planning time.
    """
    weekday = target_date.weekday()
    windows = get_availability_windows(weekday=weekday, db_path=db_path)
    available_windows = [w for w in windows if w.is_available]

    prefs = get_preferences(db_path=db_path)
    _, waking_minutes = calculate_sleep_and_waking_minutes(prefs.wake_up_time, prefs.bedtime)

    if available_windows:
        intervals = [
            (_time_to_minutes(w.start_time), _time_to_minutes(w.end_time))
            for w in available_windows
        ]
        merged = _merge_intervals(intervals)
        window_minutes = sum(e - s for s, e in merged)
        return min(window_minutes, prefs.max_productive_minutes_per_day, waking_minutes)

    # When no specific availability windows are defined, deduct routine breaks (meals, shower, custom routines)
    # from waking minutes before capping by max_productive_minutes_per_day.
    routine_intervals = []
    if prefs.lunch_start_time and prefs.lunch_duration_minutes:
        s = _time_to_minutes(prefs.lunch_start_time)
        routine_intervals.append((s, s + prefs.lunch_duration_minutes))
    if prefs.dinner_start_time and prefs.dinner_duration_minutes:
        s = _time_to_minutes(prefs.dinner_start_time)
        routine_intervals.append((s, s + prefs.dinner_duration_minutes))
    if prefs.shower_start_time and prefs.shower_duration_minutes:
        s = _time_to_minutes(prefs.shower_start_time)
        routine_intervals.append((s, s + prefs.shower_duration_minutes))
    for cr in (prefs.custom_routines or []):
        if cr.get("start_time") and cr.get("duration_minutes"):
            s = _time_to_minutes(cr["start_time"])
            routine_intervals.append((s, s + int(cr["duration_minutes"])))

    merged_routines = _merge_intervals(routine_intervals)
    routine_minutes = sum(e - s for s, e in merged_routines)
    net_waking_minutes = max(0, waking_minutes - routine_minutes)

    return min(net_waking_minutes, prefs.max_productive_minutes_per_day)


def get_weekly_available_planning_minutes(start_of_week: date, db_path=None) -> int:
    """Calculate available planning minutes for the 7-day period starting on start_of_week."""
    total = 0
    for day_offset in range(7):
        current_d = start_of_week + timedelta(days=day_offset)
        total += get_available_planning_minutes(current_d, db_path=db_path)
    return total


def get_fixed_commitments_minutes(target_date: date, db_path=None) -> int:
    """Calculate minutes occupied by fixed commitments on target_date.

    Overlapping intervals among non-skipped fixed occurrences are merged so
    they are not double-counted.
    """
    occs = get_occurrences(target_date, db_path=db_path)
    fixed_occs = [
        o for o in occs
        if o["status"] != "skipped"
        and bool(o["is_fixed"])
        and o["start_time"]
        and o["end_time"]
    ]

    intervals = []
    for o in fixed_occs:
        s = _time_to_minutes(o["start_time"])
        e = _time_to_minutes(o["end_time"])
        intervals.append((s, e))

    merged = _merge_intervals(intervals)
    return sum(e - s for s, e in merged)


def get_remaining_available_capacity(target_date: date, db_path=None) -> int:
    """Calculate remaining available capacity in minutes for target_date.

    Available capacity = Available planning minutes - minutes occupied by all
    scheduled non-skipped occurrences (both fixed and flexible), merged to avoid
    double-counting.
    """
    available_minutes = get_available_planning_minutes(target_date, db_path=db_path)
    occs = get_occurrences(target_date, db_path=db_path)
    scheduled_occs = [
        o for o in occs
        if o["status"] != "skipped"
        and o["start_time"]
        and o["end_time"]
    ]

    intervals = [
        (_time_to_minutes(o["start_time"]), _time_to_minutes(o["end_time"]))
        for o in scheduled_occs
    ]
    occupied_minutes = sum(e - s for s, e in _merge_intervals(intervals))

    return max(0, available_minutes - occupied_minutes)


def get_total_weekly_goal_targets(db_path=None) -> int:
    """Calculate the sum of target minutes per week for all active goals."""
    active_goals = list_goals(active_only=True, db_path=db_path)
    return sum(g.target_minutes_per_week for g in active_goals)


def get_scheduled_minutes_for_goal(
    goal_id: int,
    start_date: date,
    end_date: date,
    db_path=None,
) -> int:
    """Calculate scheduled minutes associated with a goal over a date range.

    Overlapping intervals on each date are merged so time is not double-counted.
    """
    conn = get_connection(db_path)
    try:
        rows = conn.execute(
            """
            SELECT o.scheduled_date, o.start_time, o.end_time, t.estimated_minutes
            FROM task_occurrences o
            JOIN tasks t ON o.task_id = t.id
            WHERE t.goal_id = ?
              AND t.is_active = 1
              AND o.status != 'skipped'
              AND o.scheduled_date BETWEEN ? AND ?
            """,
            (goal_id, start_date.isoformat(), end_date.isoformat()),
        ).fetchall()
    finally:
        conn.close()

    by_date: dict[str, list[tuple[int, int]]] = {}
    unscheduled_minutes = 0

    for r in rows:
        if r["start_time"] and r["end_time"]:
            s = _time_to_minutes(r["start_time"])
            e = _time_to_minutes(r["end_time"])
            by_date.setdefault(r["scheduled_date"], []).append((s, e))
        elif r["estimated_minutes"]:
            unscheduled_minutes += r["estimated_minutes"]

    total = unscheduled_minutes
    for intervals in by_date.values():
        merged = _merge_intervals(intervals)
        total += sum(e - s for s, e in merged)

    return total


def check_workload_overload(start_of_week: date, db_path=None) -> dict[str, Any]:
    """Validate weekly feasibility and calculate workload overload indicators.

    Returns:
        dict containing capacity, fixed commitment minutes, flexible scheduled minutes,
        goal targets, unallocated capacity, and feasibility warning messages.
    """
    end_of_week = start_of_week + timedelta(days=6)
    weekly_capacity = get_weekly_available_planning_minutes(start_of_week, db_path=db_path)

    # Fixed and flexible scheduled commitments across the week (merged per day)
    total_fixed_minutes = 0
    total_scheduled_flexible_minutes = 0

    for day_offset in range(7):
        d = start_of_week + timedelta(days=day_offset)
        total_fixed_minutes += get_fixed_commitments_minutes(d, db_path=db_path)

        occs = get_occurrences(d, db_path=db_path)
        flex_occs = [
            o for o in occs
            if o["status"] != "skipped"
            and not bool(o["is_fixed"])
        ]
        scheduled_intervals = []
        unscheduled_minutes = 0
        for o in flex_occs:
            if o["start_time"] and o["end_time"]:
                scheduled_intervals.append((_time_to_minutes(o["start_time"]), _time_to_minutes(o["end_time"])))
            elif o["estimated_minutes"]:
                unscheduled_minutes += o["estimated_minutes"]

        day_flex = sum(e - s for s, e in _merge_intervals(scheduled_intervals)) + unscheduled_minutes
        total_scheduled_flexible_minutes += day_flex

    # Individual goal check
    active_goals = list_goals(active_only=True, db_path=db_path)
    goal_details = []
    for g in active_goals:
        scheduled = get_scheduled_minutes_for_goal(g.id, start_of_week, end_of_week, db_path=db_path)
        rem = max(0, g.target_minutes_per_week - scheduled)
        goal_details.append({
            "goal_id": g.id,
            "title": g.title,
            "target_minutes": g.target_minutes_per_week,
            "scheduled_minutes": scheduled,
            "remaining_target_minutes": rem,
            "fulfillment_pct": (scheduled / g.target_minutes_per_week * 100) if g.target_minutes_per_week > 0 else 100.0,
        })

    total_goal_targets = sum(g.target_minutes_per_week for g in active_goals)
    scheduled_goal_minutes = sum(d["scheduled_minutes"] for d in goal_details)
    remaining_goal_targets = sum(d["remaining_target_minutes"] for d in goal_details)

    # Total demand accounts for fixed commitments, already scheduled flexible tasks,
    # plus remaining unfulfilled goal targets (avoiding double-counting).
    total_demand_minutes = total_fixed_minutes + total_scheduled_flexible_minutes + remaining_goal_targets
    total_scheduled_minutes = total_fixed_minutes + total_scheduled_flexible_minutes

    remaining_capacity_for_goals = max(0, weekly_capacity - total_scheduled_minutes)
    unallocated_capacity = max(0, weekly_capacity - total_demand_minutes)
    overload_amount = max(0, total_demand_minutes - weekly_capacity)

    warnings: list[str] = []
    if overload_amount > 0:
        warnings.append(
            f"Workload overload detected: Planned demand ({total_fixed_minutes} min fixed + "
            f"{total_scheduled_flexible_minutes} min flexible scheduled + {remaining_goal_targets} min remaining goals = "
            f"{total_demand_minutes} min) exceeds total weekly capacity ({weekly_capacity} min) by {overload_amount} minutes "
            f"({overload_amount / 60:.1f} hours)."
        )

    return {
        "start_of_week": start_of_week.isoformat(),
        "end_of_week": end_of_week.isoformat(),
        "weekly_capacity_minutes": weekly_capacity,
        "fixed_commitments_minutes": total_fixed_minutes,
        "scheduled_flexible_minutes": total_scheduled_flexible_minutes,
        "total_scheduled_minutes": total_scheduled_minutes,
        "remaining_capacity_for_goals": remaining_capacity_for_goals,
        "total_goal_targets_minutes": total_goal_targets,
        "scheduled_goal_minutes": scheduled_goal_minutes,
        "remaining_goal_targets_minutes": remaining_goal_targets,
        "total_demand_minutes": total_demand_minutes,
        "unallocated_capacity_minutes": unallocated_capacity,
        "overload_amount_minutes": overload_amount,
        "is_overloaded": overload_amount > 0,
        "warnings": warnings,
        "goals": goal_details,
    }


# ---------------------------------------------------------------------------
# Exercise 07: Structured Planning Context for Future AI
# ---------------------------------------------------------------------------


def build_planning_context(target_date: date, db_path=None) -> PlanningContext:
    """Construct an AI-ready structured planning context for target_date.

    Gathers all relevant profile settings, constraints, goals, fixed commitments,
    flexible tasks, and existing schedules without modifying the database.
    """
    profile = get_profile(db_path=db_path)
    prefs = get_preferences(db_path=db_path)
    windows = get_availability_windows(weekday=target_date.weekday(), db_path=db_path)
    goals = list_goals(active_only=True, db_path=db_path)

    sleep_min, waking_min = calculate_sleep_and_waking_minutes(prefs.wake_up_time, prefs.bedtime)
    daily_available_min = get_available_planning_minutes(target_date, db_path=db_path)
    remaining_capacity = get_remaining_available_capacity(target_date, db_path=db_path)

    occs = get_occurrences(target_date, db_path=db_path)
    conflicts = detect_conflicts(target_date, db_path=db_path)

    # Classify occurrences
    fixed_commitments = []
    flexible_tasks = []
    scheduled_occurrences = []
    unscheduled_tasks = []
    completed_and_skipped = []

    for o in occs:
        occ_dict = {
            "occurrence_id": o["id"],
            "task_id": o["task_id"],
            "title": o["title"],
            "category": o["category"],
            "priority": o["priority"],
            "estimated_minutes": o["estimated_minutes"],
            "task_type": o["task_type"],
            "scheduled_date": o["scheduled_date"],
            "start_time": o["start_time"],
            "end_time": o["end_time"],
            "status": o["status"],
            "is_fixed": bool(o["is_fixed"]),
            "earliest_start_time": o["earliest_start_time"],
            "latest_end_time": o["latest_end_time"],
            "goal_id": o["goal_id"],
        }

        if o["status"] in ("completed", "skipped"):
            completed_and_skipped.append(occ_dict)
            continue

        if not o["start_time"]:
            unscheduled_tasks.append(occ_dict)
        else:
            scheduled_occurrences.append(occ_dict)

        if o["is_fixed"]:
            fixed_commitments.append(occ_dict)
        else:
            flexible_tasks.append(occ_dict)

    conflict_data = [
        {
            "occurrence_a": {"id": a["id"], "title": a["title"], "start_time": a["start_time"], "end_time": a["end_time"]},
            "occurrence_b": {"id": b["id"], "title": b["title"], "start_time": b["start_time"], "end_time": b["end_time"]},
        }
        for a, b in conflicts
    ]

    return PlanningContext(
        planning_date=target_date.isoformat(),
        profile={
            "display_name": profile.display_name,
            "roles": profile.roles,
            "custom_role": profile.custom_role,
            "short_term_objectives": profile.short_term_objectives,
            "long_term_objectives": profile.long_term_objectives,
            "timezone": profile.timezone,
        },
        active_goals=[asdict(g) for g in goals],
        daily_routine={
            "wake_up_time": prefs.wake_up_time,
            "bedtime": prefs.bedtime,
            "sleep_minutes": sleep_min,
            "total_waking_minutes": waking_min,
            "shower_start_time": prefs.shower_start_time,
            "shower_duration_minutes": prefs.shower_duration_minutes,
            "lunch_start_time": prefs.lunch_start_time,
            "lunch_duration_minutes": prefs.lunch_duration_minutes,
            "dinner_start_time": prefs.dinner_start_time,
            "dinner_duration_minutes": prefs.dinner_duration_minutes,
            "custom_routines": prefs.custom_routines or [],
        },
        weekly_availability=[asdict(w) for w in windows],
        productivity_preferences={
            "max_productive_minutes_per_day": prefs.max_productive_minutes_per_day,
            "preferred_focus_periods": prefs.preferred_focus_periods,
            "min_break_duration": prefs.min_break_duration,
            "preferred_transition_buffer": prefs.preferred_transition_buffer,
            "max_continuous_focus_duration": prefs.max_continuous_focus_duration,
        },
        scheduling_constraints={
            "configured_daily_capacity_minutes": daily_available_min,
            "hard_constraints": [
                "fixed_commitments_cannot_be_moved",
                "respect_availability_windows",
                "respect_earliest_start_and_latest_end_times",
                "completed_or_skipped_cannot_be_rescheduled",
            ],
            "soft_preferences": [
                "prefer_focus_periods",
                "insert_buffers_between_tasks",
                "avoid_scheduling_during_meal_breaks",
                "respect_max_continuous_focus_duration",
            ],
            "hard_constraints_details": {
                "fixed_activities_locked": True,
                "availability_windows_enforced": True,
                "task_time_bounds_enforced": True,
                "immutable_completed_or_skipped": True,
            },
            "soft_preferences_details": {
                "preferred_focus_periods": prefs.preferred_focus_periods,
                "max_productive_minutes_per_day": prefs.max_productive_minutes_per_day,
                "max_continuous_focus_duration_minutes": prefs.max_continuous_focus_duration,
                "min_break_duration_minutes": prefs.min_break_duration,
                "buffer_minutes_between_tasks": prefs.preferred_transition_buffer,
                "meal_breaks": {
                    "lunch": {
                        "start_time": prefs.lunch_start_time,
                        "duration_minutes": prefs.lunch_duration_minutes,
                    },
                    "dinner": {
                        "start_time": prefs.dinner_start_time,
                        "duration_minutes": prefs.dinner_duration_minutes,
                    },
                },
            },
        },
        fixed_commitments=fixed_commitments,
        flexible_tasks=flexible_tasks,
        scheduled_occurrences=scheduled_occurrences,
        unscheduled_tasks=unscheduled_tasks,
        completed_and_skipped=completed_and_skipped,
        remaining_available_capacity=remaining_capacity,
        existing_conflicts=conflict_data,
    )
