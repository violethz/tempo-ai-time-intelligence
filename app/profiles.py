"""User profile, daily routines, and weekly availability operations for Tempo."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from typing import Optional

from app.database import get_connection
from app.models import (
    VALID_ROLES,
    AvailabilityWindow,
    PlanningPreferences,
    UserProfile,
)

FOCUS_PERIODS = {"morning", "afternoon", "evening"}


def _validate_time_str(time_str: str, field_name: str) -> None:
    """Validate that time_str is an exact HH:MM formatted string."""
    if not isinstance(time_str, str):
        raise ValueError(f"{field_name} must use HH:MM format.")
    try:
        parsed = datetime.strptime(time_str, "%H:%M")
        if parsed.strftime("%H:%M") != time_str:
            raise ValueError
    except (ValueError, TypeError):
        raise ValueError(f"{field_name} must use HH:MM format.") from None


def _time_to_minutes(hhmm: str) -> int:
    """Convert HH:MM string to minutes since midnight."""
    h, m = hhmm.split(":")
    return int(h) * 60 + int(m)


# ---------------------------------------------------------------------------
# Exercise 01: User Profile CRUD and Validation
# ---------------------------------------------------------------------------


def validate_profile(profile: UserProfile) -> None:
    """Validate user profile fields."""
    if not isinstance(profile.roles, list):
        raise ValueError("Roles must be provided as a list.")

    for role in profile.roles:
        if role not in VALID_ROLES:
            raise ValueError(f"Invalid role: {role}. Supported roles: {list(VALID_ROLES.keys())}")

    if "other" in profile.roles:
        if profile.custom_role is not None and not isinstance(profile.custom_role, str):
            raise ValueError("Custom role must be a string.")

    if not isinstance(profile.timezone, str) or not profile.timezone.strip():
        raise ValueError("Timezone cannot be empty.")


def get_profile(db_path=None) -> UserProfile:
    """Retrieve the single local user profile.

    If no profile exists yet, creates and returns a default profile.
    """
    conn = get_connection(db_path)
    try:
        row = conn.execute("SELECT * FROM user_profile WHERE id = 1").fetchone()
        if row is None:
            now = datetime.now().isoformat(timespec="seconds")
            default_profile = UserProfile(
                display_name=None,
                roles=[],
                custom_role=None,
                short_term_objectives=None,
                long_term_objectives=None,
                timezone="UTC",
                created_at=now,
                updated_at=now,
            )
            with conn:
                conn.execute(
                    """
                    INSERT INTO user_profile (
                        id, display_name, roles, custom_role,
                        short_term_objectives, long_term_objectives,
                        timezone, created_at, updated_at
                    )
                    VALUES (1, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        default_profile.display_name,
                        json.dumps(default_profile.roles),
                        default_profile.custom_role,
                        default_profile.short_term_objectives,
                        default_profile.long_term_objectives,
                        default_profile.timezone,
                        now,
                        now,
                    ),
                )
            return default_profile

        roles = json.loads(row["roles"]) if row["roles"] else []
        return UserProfile(
            display_name=row["display_name"],
            roles=roles,
            custom_role=row["custom_role"],
            short_term_objectives=row["short_term_objectives"],
            long_term_objectives=row["long_term_objectives"],
            timezone=row["timezone"] or "UTC",
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )
    finally:
        conn.close()


def save_profile(profile: UserProfile, db_path=None) -> UserProfile:
    """Validate and persist the user profile."""
    validate_profile(profile)
    now = datetime.now().isoformat(timespec="seconds")
    conn = get_connection(db_path)
    try:
        with conn:
            conn.execute(
                """
                INSERT INTO user_profile (
                    id, display_name, roles, custom_role,
                    short_term_objectives, long_term_objectives,
                    timezone, created_at, updated_at
                )
                VALUES (1, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    display_name = excluded.display_name,
                    roles = excluded.roles,
                    custom_role = excluded.custom_role,
                    short_term_objectives = excluded.short_term_objectives,
                    long_term_objectives = excluded.long_term_objectives,
                    timezone = excluded.timezone,
                    updated_at = excluded.updated_at
                """,
                (
                    profile.display_name,
                    json.dumps(profile.roles),
                    profile.custom_role,
                    profile.short_term_objectives,
                    profile.long_term_objectives,
                    profile.timezone,
                    now,
                    now,
                ),
            )
        return get_profile(db_path=db_path)
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Exercise 02: Planning Preferences CRUD and Validation
# ---------------------------------------------------------------------------


def calculate_sleep_and_waking_minutes(wake_up_time: str, bedtime: str) -> tuple[int, int]:
    """Calculate sleep minutes and total waking minutes in a 24-hour cycle.

    Handles overnight sleep correctly: e.g. bedtime 23:00, wake_up 07:00 -> 480 min sleep,
    960 min waking.
    """
    wake_m = _time_to_minutes(wake_up_time)
    bed_m = _time_to_minutes(bedtime)

    if bed_m >= wake_m:
        # e.g. sleep begins at 23:00 (1380), wake up at 07:00 (420)
        sleep_minutes = (1440 - bed_m) + wake_m
    else:
        # e.g. bedtime 01:00 (60), wake up 09:00 (540)
        sleep_minutes = wake_m - bed_m

    waking_minutes = 1440 - sleep_minutes
    return sleep_minutes, waking_minutes


def validate_preferences(prefs: PlanningPreferences) -> None:
    """Validate daily routine and energy preferences."""
    _validate_time_str(prefs.wake_up_time, "Wake-up time")
    _validate_time_str(prefs.bedtime, "Bedtime")

    if prefs.wake_up_time == prefs.bedtime:
        raise ValueError("Wake-up time and bedtime cannot be identical.")

    if type(prefs.max_productive_minutes_per_day) is not int or prefs.max_productive_minutes_per_day <= 0:
        raise ValueError("Maximum productive minutes must be a positive integer.")

    _, waking_minutes = calculate_sleep_and_waking_minutes(prefs.wake_up_time, prefs.bedtime)
    if prefs.max_productive_minutes_per_day > waking_minutes:
        raise ValueError(
            f"Maximum productive minutes ({prefs.max_productive_minutes_per_day}) "
            f"cannot exceed total waking minutes ({waking_minutes})."
        )

    if not isinstance(prefs.preferred_focus_periods, list):
        raise ValueError("Preferred focus periods must be a list.")
    for p in prefs.preferred_focus_periods:
        if p not in FOCUS_PERIODS:
            raise ValueError(f"Invalid focus period: {p}. Allowed: {sorted(FOCUS_PERIODS)}")

    if prefs.shower_start_time is not None:
        _validate_time_str(prefs.shower_start_time, "Shower start time")
    if prefs.shower_duration_minutes is not None:
        if type(prefs.shower_duration_minutes) is not int or prefs.shower_duration_minutes < 0:
            raise ValueError("Shower duration must be a non-negative integer.")

    if prefs.lunch_start_time is not None:
        _validate_time_str(prefs.lunch_start_time, "Lunch start time")
    if prefs.lunch_duration_minutes is not None:
        if type(prefs.lunch_duration_minutes) is not int or prefs.lunch_duration_minutes < 0:
            raise ValueError("Lunch duration must be a non-negative integer.")

    if prefs.dinner_start_time is not None:
        _validate_time_str(prefs.dinner_start_time, "Dinner start time")
    if prefs.dinner_duration_minutes is not None:
        if type(prefs.dinner_duration_minutes) is not int or prefs.dinner_duration_minutes < 0:
            raise ValueError("Dinner duration must be a non-negative integer.")

    if not isinstance(prefs.custom_routines, list):
        raise ValueError("Custom routines must be a list.")
    for r in prefs.custom_routines:
        if not isinstance(r, dict):
            raise ValueError("Each custom routine must be a dictionary.")
        if not r.get("title") or not str(r["title"]).strip():
            raise ValueError("Custom routine title cannot be empty.")
        if "start_time" in r and r["start_time"] is not None:
            _validate_time_str(r["start_time"], f"Custom routine '{r.get('title')}' start time")
        dur = r.get("duration_minutes")
        if dur is not None and (type(dur) is not int or dur < 0):
            raise ValueError(f"Custom routine '{r.get('title')}' duration must be a non-negative integer.")

    if type(prefs.min_break_duration) is not int or prefs.min_break_duration < 0:
        raise ValueError("Minimum break duration must be a non-negative integer.")

    if type(prefs.preferred_transition_buffer) is not int or prefs.preferred_transition_buffer < 0:
        raise ValueError("Transition buffer must be a non-negative integer.")

    if type(prefs.max_continuous_focus_duration) is not int or prefs.max_continuous_focus_duration <= 0:
        raise ValueError("Maximum continuous focus duration must be a positive integer.")


def get_preferences(db_path=None) -> PlanningPreferences:
    """Retrieve planning preferences. If none exists, creates default row."""
    conn = get_connection(db_path)
    try:
        row = conn.execute("SELECT * FROM planning_preferences WHERE id = 1").fetchone()
        if row is None:
            now = datetime.now().isoformat(timespec="seconds")
            default_prefs = PlanningPreferences(
                wake_up_time="07:00",
                bedtime="23:00",
                max_productive_minutes_per_day=480,
                preferred_focus_periods=["morning"],
                shower_start_time=None,
                shower_duration_minutes=None,
                lunch_start_time="12:00",
                lunch_duration_minutes=60,
                dinner_start_time="19:00",
                dinner_duration_minutes=60,
                custom_routines=[],
                min_break_duration=15,
                preferred_transition_buffer=10,
                max_continuous_focus_duration=90,
                created_at=now,
                updated_at=now,
            )
            with conn:
                conn.execute(
                    """
                    INSERT INTO planning_preferences (
                        id, wake_up_time, bedtime, max_productive_minutes_per_day,
                        preferred_focus_periods, shower_start_time, shower_duration_minutes,
                        lunch_start_time, lunch_duration_minutes,
                        dinner_start_time, dinner_duration_minutes, custom_routines,
                        min_break_duration, preferred_transition_buffer,
                        max_continuous_focus_duration, created_at, updated_at
                    )
                    VALUES (1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        default_prefs.wake_up_time,
                        default_prefs.bedtime,
                        default_prefs.max_productive_minutes_per_day,
                        json.dumps(default_prefs.preferred_focus_periods),
                        default_prefs.shower_start_time,
                        default_prefs.shower_duration_minutes,
                        default_prefs.lunch_start_time,
                        default_prefs.lunch_duration_minutes,
                        default_prefs.dinner_start_time,
                        default_prefs.dinner_duration_minutes,
                        json.dumps(default_prefs.custom_routines),
                        default_prefs.min_break_duration,
                        default_prefs.preferred_transition_buffer,
                        default_prefs.max_continuous_focus_duration,
                        now,
                        now,
                    ),
                )
            return default_prefs

        row_keys = row.keys()
        periods = json.loads(row["preferred_focus_periods"]) if row["preferred_focus_periods"] else []
        custom_routines = []
        if "custom_routines" in row_keys and row["custom_routines"]:
            try:
                custom_routines = json.loads(row["custom_routines"])
            except Exception:
                custom_routines = []
        shower_s = row["shower_start_time"] if "shower_start_time" in row_keys else None
        shower_d = row["shower_duration_minutes"] if "shower_duration_minutes" in row_keys else None

        return PlanningPreferences(
            wake_up_time=row["wake_up_time"],
            bedtime=row["bedtime"],
            max_productive_minutes_per_day=row["max_productive_minutes_per_day"],
            preferred_focus_periods=periods,
            shower_start_time=shower_s,
            shower_duration_minutes=shower_d,
            lunch_start_time=row["lunch_start_time"],
            lunch_duration_minutes=row["lunch_duration_minutes"],
            dinner_start_time=row["dinner_start_time"],
            dinner_duration_minutes=row["dinner_duration_minutes"],
            custom_routines=custom_routines,
            min_break_duration=row["min_break_duration"],
            preferred_transition_buffer=row["preferred_transition_buffer"],
            max_continuous_focus_duration=row["max_continuous_focus_duration"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )
    finally:
        conn.close()


def save_preferences(prefs: PlanningPreferences, db_path=None) -> PlanningPreferences:
    """Validate and persist planning preferences."""
    validate_preferences(prefs)
    now = datetime.now().isoformat(timespec="seconds")
    conn = get_connection(db_path)
    try:
        with conn:
            conn.execute(
                """
                INSERT INTO planning_preferences (
                    id, wake_up_time, bedtime, max_productive_minutes_per_day,
                    preferred_focus_periods, shower_start_time, shower_duration_minutes,
                    lunch_start_time, lunch_duration_minutes,
                    dinner_start_time, dinner_duration_minutes, custom_routines,
                    min_break_duration, preferred_transition_buffer,
                    max_continuous_focus_duration, created_at, updated_at
                )
                VALUES (1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    wake_up_time = excluded.wake_up_time,
                    bedtime = excluded.bedtime,
                    max_productive_minutes_per_day = excluded.max_productive_minutes_per_day,
                    preferred_focus_periods = excluded.preferred_focus_periods,
                    shower_start_time = excluded.shower_start_time,
                    shower_duration_minutes = excluded.shower_duration_minutes,
                    lunch_start_time = excluded.lunch_start_time,
                    lunch_duration_minutes = excluded.lunch_duration_minutes,
                    dinner_start_time = excluded.dinner_start_time,
                    dinner_duration_minutes = excluded.dinner_duration_minutes,
                    custom_routines = excluded.custom_routines,
                    min_break_duration = excluded.min_break_duration,
                    preferred_transition_buffer = excluded.preferred_transition_buffer,
                    max_continuous_focus_duration = excluded.max_continuous_focus_duration,
                    updated_at = excluded.updated_at
                """,
                (
                    prefs.wake_up_time,
                    prefs.bedtime,
                    prefs.max_productive_minutes_per_day,
                    json.dumps(prefs.preferred_focus_periods),
                    prefs.shower_start_time,
                    prefs.shower_duration_minutes,
                    prefs.lunch_start_time,
                    prefs.lunch_duration_minutes,
                    prefs.dinner_start_time,
                    prefs.dinner_duration_minutes,
                    json.dumps(prefs.custom_routines or []),
                    prefs.min_break_duration,
                    prefs.preferred_transition_buffer,
                    prefs.max_continuous_focus_duration,
                    now,
                    now,
                ),
            )
        return get_preferences(db_path=db_path)
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Exercise 02: Weekly Availability Windows CRUD and Validation
# ---------------------------------------------------------------------------


def validate_availability_windows(windows: list[AvailabilityWindow]) -> None:
    """Validate a list of availability windows.

    - Weekdays must be between 0 (Monday) and 6 (Sunday).
    - start_time < end_time in HH:MM format.
    - Multiple windows on the same weekday cannot overlap (consecutive is allowed).
    """
    by_weekday: dict[int, list[tuple[int, int]]] = {}

    for w in windows:
        if type(w.weekday) is not int or not 0 <= w.weekday <= 6:
            raise ValueError(f"Weekday must be an integer between 0 and 6, got {w.weekday}.")

        _validate_time_str(w.start_time, f"Window start time ({w.start_time})")
        _validate_time_str(w.end_time, f"Window end time ({w.end_time})")

        s = _time_to_minutes(w.start_time)
        e = _time_to_minutes(w.end_time)

        if s >= e:
            raise ValueError(
                f"Window start time ({w.start_time}) must be earlier than end time ({w.end_time})."
            )

        by_weekday.setdefault(w.weekday, []).append((s, e))

    # Check for overlaps within each weekday
    for day, intervals in by_weekday.items():
        sorted_intervals = sorted(intervals)
        for i in range(len(sorted_intervals) - 1):
            cur_s, cur_e = sorted_intervals[i]
            next_s, next_e = sorted_intervals[i + 1]
            if cur_e > next_s:
                raise ValueError(
                    f"Overlapping availability windows detected on weekday {day}: "
                    f"[{sorted_intervals[i]}] and [{sorted_intervals[i + 1]}]."
                )


def get_availability_windows(
    weekday: int | None = None,
    db_path=None,
) -> list[AvailabilityWindow]:
    """Retrieve availability windows, optionally filtered by weekday."""
    conn = get_connection(db_path)
    try:
        query = "SELECT * FROM availability_windows"
        params = []
        if weekday is not None:
            query += " WHERE weekday = ?"
            params.append(weekday)
        query += " ORDER BY weekday, start_time"

        rows = conn.execute(query, params).fetchall()
        return [
            AvailabilityWindow(
                id=row["id"],
                weekday=row["weekday"],
                start_time=row["start_time"],
                end_time=row["end_time"],
                is_available=bool(row["is_available"]),
            )
            for row in rows
        ]
    finally:
        conn.close()


def save_availability_windows(
    windows: list[AvailabilityWindow],
    replace_all: bool = False,
    db_path=None,
) -> None:
    """Validate and persist availability windows.

    If replace_all is True, wipes existing windows and writes the new list.
    """
    validate_availability_windows(windows)
    conn = get_connection(db_path)
    try:
        with conn:
            if replace_all:
                conn.execute("DELETE FROM availability_windows")

            for w in windows:
                if w.id is not None and not replace_all:
                    conn.execute(
                        """
                        UPDATE availability_windows
                        SET weekday = ?, start_time = ?, end_time = ?, is_available = ?
                        WHERE id = ?
                        """,
                        (w.weekday, w.start_time, w.end_time, 1 if w.is_available else 0, w.id),
                    )
                else:
                    conn.execute(
                        """
                        INSERT INTO availability_windows (weekday, start_time, end_time, is_available)
                        VALUES (?, ?, ?, ?)
                        """,
                        (w.weekday, w.start_time, w.end_time, 1 if w.is_available else 0),
                    )
    finally:
        conn.close()
