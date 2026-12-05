"""Unified Timeline & Visual Integration of Planning Preferences (Part 10B).

Dynamically derives routine blocks, available/unavailable windows, buffers,
and productive capacity from saved Planning Preferences and renders them
consistently across Daily Schedule, Smart Planner, and AI Planner.
"""

from __future__ import annotations

import re
from datetime import date, datetime, time, timedelta, tzinfo
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError, available_timezones

from app.models import PlanningPreferences, default_is_productive
from app.optimizer import (
    _intervals_overlap,
    _merge_intervals,
    _minutes_to_time,
    _time_to_minutes,
)
from app.database import get_connection
from app.profiles import get_availability_windows, get_preferences, save_preferences
from app.recurrence import existing_timed_items_on


def get_daily_routine_overrides(target_date: str | date, db_path=None) -> dict[str, dict[str, Any]]:
    """Return a mapping of routine_key -> override dict for target_date."""
    d_str = target_date.isoformat() if isinstance(target_date, (date, datetime)) else str(target_date)
    conn = get_connection(db_path)
    try:
        rows = conn.execute(
            """
            SELECT id, target_date, routine_type, routine_key, start_time, end_time, duration_minutes
            FROM daily_routine_overrides
            WHERE target_date = ?
            """,
            (d_str,),
        ).fetchall()
        return {r["routine_key"]: dict(r) for r in rows}
    finally:
        conn.close()


def save_daily_routine_override(
    target_date: str | date,
    routine_type: str,
    routine_key: str,
    start_time: str,
    end_time: str,
    duration_minutes: int | None = None,
    db_path=None,
) -> None:
    """Save an override for a specific date's routine block."""
    d_str = target_date.isoformat() if isinstance(target_date, (date, datetime)) else str(target_date)
    if duration_minutes is None and start_time and end_time:
        sm = int(start_time[:2]) * 60 + int(start_time[3:5])
        em = int(end_time[:2]) * 60 + int(end_time[3:5])
        duration_minutes = (em - sm) if em >= sm else (1440 - sm + em)

    now_iso = datetime.now().isoformat(timespec="seconds")
    conn = get_connection(db_path)
    try:
        with conn:
            conn.execute(
                """
                INSERT INTO daily_routine_overrides (
                    target_date, routine_type, routine_key, start_time, end_time, duration_minutes, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (target_date, routine_type, routine_key) DO UPDATE SET
                    start_time = excluded.start_time,
                    end_time = excluded.end_time,
                    duration_minutes = excluded.duration_minutes,
                    updated_at = excluded.updated_at
                """,
                (d_str, routine_type, routine_key, start_time, end_time, duration_minutes, now_iso),
            )
    finally:
        conn.close()


def delete_daily_routine_override(
    target_date: str | date,
    routine_type: str,
    routine_key: str,
    db_path=None,
) -> None:
    """Reset a date's routine block back to default."""
    d_str = target_date.isoformat() if isinstance(target_date, (date, datetime)) else str(target_date)
    conn = get_connection(db_path)
    try:
        with conn:
            conn.execute(
                "DELETE FROM daily_routine_overrides WHERE target_date = ? AND routine_type = ? AND routine_key = ?",
                (d_str, routine_type, routine_key),
            )
    finally:
        conn.close()


def update_future_routine_preference(
    routine_type: str,
    routine_key: str,
    start_time: str,
    end_time: str,
    duration_minutes: int,
    db_path=None,
) -> None:
    """Update global planning preferences when user applies changes to future dates."""
    prefs = get_preferences(db_path=db_path)
    w_time = prefs.wake_up_time
    b_time = prefs.bedtime
    l_start = prefs.lunch_start_time
    l_dur = prefs.lunch_duration_minutes
    d_start = prefs.dinner_start_time
    d_dur = prefs.dinner_duration_minutes
    s_start = prefs.shower_start_time
    s_dur = prefs.shower_duration_minutes
    c_routines = list(prefs.custom_routines or [])

    if routine_type == "wake_up":
        w_time = end_time or start_time
    elif routine_type == "bedtime":
        b_time = start_time
    elif routine_type == "lunch":
        l_start = start_time
        l_dur = duration_minutes
    elif routine_type == "dinner":
        d_start = start_time
        d_dur = duration_minutes
    elif routine_type == "shower":
        s_start = start_time
        s_dur = duration_minutes
    elif routine_type == "custom":
        new_cr = []
        for cr in c_routines:
            if cr.get("title") == routine_key:
                new_cr.append({**cr, "start_time": start_time, "duration_minutes": duration_minutes})
            else:
                new_cr.append(cr)
        c_routines = new_cr

    save_preferences(
        PlanningPreferences(
            wake_up_time=w_time,
            bedtime=b_time,
            max_productive_minutes_per_day=prefs.max_productive_minutes_per_day,
            preferred_focus_periods=prefs.preferred_focus_periods,
            shower_start_time=s_start,
            shower_duration_minutes=s_dur,
            lunch_start_time=l_start,
            lunch_duration_minutes=l_dur,
            dinner_start_time=d_start,
            dinner_duration_minutes=d_dur,
            custom_routines=c_routines,
            min_break_duration=prefs.min_break_duration,
            preferred_transition_buffer=prefs.preferred_transition_buffer,
            max_continuous_focus_duration=prefs.max_continuous_focus_duration,
        ),
        db_path=db_path,
    )


def compute_gap_free_intervals(
    gap_start: int,
    gap_end: int,
    occupied_intervals: list[tuple[int, int]],
) -> list[tuple[int, int]]:
    """Given an interval [gap_start, gap_end], calculate genuinely free intervals
    by subtracting all occupied intervals (meals, routines, personal care, unavailable windows, tasks).
    Returns list of (start_m, end_m) with duration >= 5 minutes.
    """
    if gap_end <= gap_start:
        return []

    clamped_occ: list[tuple[int, int]] = []
    for s, e in occupied_intervals:
        cs = max(gap_start, s)
        ce = min(gap_end, e)
        if ce > cs:
            clamped_occ.append((cs, ce))

    merged_occ = _merge_intervals(clamped_occ)

    free_intervals: list[tuple[int, int]] = []
    curr = gap_start
    for occ_s, occ_e in merged_occ:
        if occ_s > curr:
            free_intervals.append((curr, occ_s))
        curr = max(curr, occ_e)
    if curr < gap_end:
        free_intervals.append((curr, gap_end))

    return [(s, e) for s, e in free_intervals if (e - s) >= 5]


def get_routine_and_break_occupied_intervals(
    prefs: PlanningPreferences | None,
    avail_windows: list[Any] | None = None,
    weekday: int = 0,
    target_date: date | None = None,
    db_path=None,
) -> list[tuple[int, int]]:
    """Collect all routine blocks (lunch, dinner, shower, custom routines) and
    unavailable windows as occupied intervals.
    """
    occupied: list[tuple[int, int]] = []
    if not prefs:
        return occupied

    overrides = get_daily_routine_overrides(target_date, db_path=db_path) if target_date else {}

    # Lunch
    l_ov = overrides.get("lunch")
    l_start = l_ov["start_time"] if l_ov else prefs.lunch_start_time
    l_dur = l_ov["duration_minutes"] if l_ov else prefs.lunch_duration_minutes
    if l_start and (l_dur or 0) > 0:
        ls = _time_to_minutes(l_start)
        occupied.append((ls, ls + l_dur))

    # Dinner
    d_ov = overrides.get("dinner")
    d_start = d_ov["start_time"] if d_ov else prefs.dinner_start_time
    d_dur = d_ov["duration_minutes"] if d_ov else prefs.dinner_duration_minutes
    if d_start and (d_dur or 0) > 0:
        ds = _time_to_minutes(d_start)
        occupied.append((ds, ds + d_dur))

    # Shower
    s_ov = overrides.get("shower")
    s_start = s_ov["start_time"] if s_ov else prefs.shower_start_time
    s_dur = s_ov["duration_minutes"] if s_ov else prefs.shower_duration_minutes
    if s_start and (s_dur or 0) > 0:
        ss = _time_to_minutes(s_start)
        occupied.append((ss, ss + s_dur))

    # Custom routines
    for cr in (prefs.custom_routines or []):
        cr_key = cr.get("title", "Routine")
        cr_ov = overrides.get(cr_key)
        c_start = cr_ov["start_time"] if cr_ov else cr.get("start_time")
        c_dur = cr_ov["duration_minutes"] if cr_ov else (cr.get("duration_minutes") or 0)
        if c_start and c_dur > 0:
            cs = _time_to_minutes(c_start)
            occupied.append((cs, cs + c_dur))

    # Unavailable windows
    if avail_windows:
        for w in avail_windows:
            w_day = getattr(w, "weekday", None)
            is_avail = getattr(w, "is_available", True)
            if w_day == weekday and not is_avail:
                ws = _time_to_minutes(w.start_time)
                we = _time_to_minutes(w.end_time)
                if we > ws:
                    occupied.append((ws, we))

    return occupied


def get_routine_and_preference_intervals(
    target_date: date,
    prefs: PlanningPreferences | None = None,
    db_path=None,
) -> dict[str, Any]:
    """Dynamically derive routine blocks and availability intervals from preferences.

    Never creates duplicate database records; strictly calculates in-memory intervals.
    """
    if prefs is None:
        prefs = get_preferences(db_path=db_path)

    overrides = get_daily_routine_overrides(target_date, db_path=db_path)

    # 1. Pre-wake sleep block: 00:00 -> wake_up_time
    default_wake = prefs.wake_up_time or "08:00"
    wake_ov = overrides.get("wake_up")
    wake_time = (wake_ov["end_time"] or wake_ov["start_time"]) if wake_ov else default_wake
    wake_m = _time_to_minutes(wake_time)

    # Bedtime
    default_bed = prefs.bedtime or "22:00"
    bed_ov = overrides.get("bedtime")
    bed_time = bed_ov["start_time"] if bed_ov else default_bed
    sleep_m = _time_to_minutes(bed_time)

    routine_blocks: list[dict[str, Any]] = []

    if wake_m > 0:
        routine_blocks.append({
            "type": "routine_sleep",
            "title": f"🌙 Sleep / Rest (Wake-up: {wake_time})",
            "start_time": "00:00",
            "end_time": wake_time,
            "start_m": 0,
            "end_m": wake_m,
            "duration_minutes": wake_m,
            "badge": "Sleep / Rest",
            "is_routine": True,
            "is_fixed": True,
            "routine_type": "wake_up",
            "routine_key": "wake_up",
            "routine_icon": "🌙",
            "routine_name": "Wake-up / Sleep",
            "default_time": f"00:00–{default_wake}",
            "is_overridden": bool(wake_ov),
        })

    # 2. Shower routine
    s_ov = overrides.get("shower")
    default_ss = prefs.shower_start_time
    default_sdur = prefs.shower_duration_minutes or 0
    shower_start = s_ov["start_time"] if s_ov else default_ss
    shower_dur = s_ov["duration_minutes"] if s_ov else default_sdur
    if shower_start and shower_dur and shower_dur > 0:
        ss_m = _time_to_minutes(shower_start)
        se_m = min(1440, ss_m + shower_dur)
        default_se = _minutes_to_time(_time_to_minutes(default_ss) + default_sdur) if default_ss and default_sdur else ""
        routine_blocks.append({
            "type": "routine_personal",
            "title": f"🚿 Shower ({shower_dur}m)",
            "start_time": shower_start,
            "end_time": _minutes_to_time(se_m),
            "start_m": ss_m,
            "end_m": se_m,
            "duration_minutes": shower_dur,
            "badge": "Protected Routine",
            "is_routine": True,
            "is_fixed": True,
            "routine_type": "shower",
            "routine_key": "shower",
            "routine_icon": "🚿",
            "routine_name": "Shower",
            "default_time": f"{default_ss}–{default_se}",
            "is_overridden": bool(s_ov),
        })

    # 3. Lunch break
    l_ov = overrides.get("lunch")
    default_ls = prefs.lunch_start_time
    default_ldur = prefs.lunch_duration_minutes or 0
    lunch_start = l_ov["start_time"] if l_ov else default_ls
    lunch_dur = l_ov["duration_minutes"] if l_ov else default_ldur
    if lunch_start and lunch_dur and lunch_dur > 0:
        ls_m = _time_to_minutes(lunch_start)
        le_m = min(1440, ls_m + lunch_dur)
        default_le = _minutes_to_time(_time_to_minutes(default_ls) + default_ldur) if default_ls and default_ldur else ""
        routine_blocks.append({
            "type": "routine_meal",
            "title": f"🍽️ Lunch Break ({lunch_dur}m)",
            "start_time": lunch_start,
            "end_time": _minutes_to_time(le_m),
            "start_m": ls_m,
            "end_m": le_m,
            "duration_minutes": lunch_dur,
            "badge": "Protected Routine",
            "is_routine": True,
            "is_fixed": True,
            "routine_type": "lunch",
            "routine_key": "lunch",
            "routine_icon": "🍴",
            "routine_name": "Lunch",
            "default_time": f"{default_ls}–{default_le}",
            "is_overridden": bool(l_ov),
        })

    # 4. Dinner break
    d_ov = overrides.get("dinner")
    default_ds = prefs.dinner_start_time
    default_ddur = prefs.dinner_duration_minutes or 0
    dinner_start = d_ov["start_time"] if d_ov else default_ds
    dinner_dur = d_ov["duration_minutes"] if d_ov else default_ddur
    if dinner_start and dinner_dur and dinner_dur > 0:
        ds_m = _time_to_minutes(dinner_start)
        de_m = min(1440, ds_m + dinner_dur)
        default_de = _minutes_to_time(_time_to_minutes(default_ds) + default_ddur) if default_ds and default_ddur else ""
        routine_blocks.append({
            "type": "routine_meal",
            "title": f"🍽️ Dinner ({dinner_dur}m)",
            "start_time": dinner_start,
            "end_time": _minutes_to_time(de_m),
            "start_m": ds_m,
            "end_m": de_m,
            "duration_minutes": dinner_dur,
            "badge": "Protected Routine",
            "is_routine": True,
            "is_fixed": True,
            "routine_type": "dinner",
            "routine_key": "dinner",
            "routine_icon": "🍽️",
            "routine_name": "Dinner",
            "default_time": f"{default_ds}–{default_de}",
            "is_overridden": bool(d_ov),
        })

    # 5. Custom daily routines
    for cr in (prefs.custom_routines or []):
        cr_title = cr.get("title", "Routine")
        cr_ov = overrides.get(cr_title)
        default_cs = cr.get("start_time")
        default_cdur = cr.get("duration_minutes") or 0
        c_start = cr_ov["start_time"] if cr_ov else default_cs
        c_dur = cr_ov["duration_minutes"] if cr_ov else default_cdur
        if c_start and c_dur and c_dur > 0:
            cs_m = _time_to_minutes(c_start)
            ce_m = min(1440, cs_m + c_dur)
            icon = cr.get("icon", "✨")
            default_ce = _minutes_to_time(_time_to_minutes(default_cs) + default_cdur) if default_cs and default_cdur else ""
            routine_blocks.append({
                "type": "routine_custom",
                "title": f"{icon} {cr_title} ({c_dur}m)",
                "start_time": c_start,
                "end_time": _minutes_to_time(ce_m),
                "start_m": cs_m,
                "end_m": ce_m,
                "duration_minutes": c_dur,
                "badge": "Protected Routine",
                "is_routine": True,
                "is_fixed": True,
                "routine_type": "custom",
                "routine_key": cr_title,
                "routine_icon": icon,
                "routine_name": cr_title,
                "default_time": f"{default_cs}–{default_ce}",
                "is_overridden": bool(cr_ov),
            })

    # 6. Post-bedtime sleep block: bedtime -> 24:00
    if sleep_m < 1440:
        routine_blocks.append({
            "type": "routine_sleep",
            "title": f"🌙 Sleep / Rest (Bedtime: {bed_time})",
            "start_time": bed_time,
            "end_time": "24:00",
            "start_m": sleep_m,
            "end_m": 1440,
            "duration_minutes": 1440 - sleep_m,
            "badge": "Sleep / Rest",
            "is_routine": True,
            "is_fixed": True,
            "routine_type": "bedtime",
            "routine_key": "bedtime",
            "routine_icon": "🌙",
            "routine_name": "Bedtime / Sleep",
            "default_time": f"{default_bed}–24:00",
            "is_overridden": bool(bed_ov),
        })

    # 5. Availability Windows for target_date's weekday
    windows = get_availability_windows(db_path=db_path)
    weekday_idx = target_date.weekday()
    day_windows = [w for w in windows if w.weekday == weekday_idx]

    unavailable_blocks: list[dict[str, Any]] = []
    if day_windows:
        # Check explicitly unavailable windows or gaps outside available windows
        avail_intervals = []
        for w in day_windows:
            ws = _time_to_minutes(w.start_time)
            we = _time_to_minutes(w.end_time)
            if w.is_available:
                avail_intervals.append((ws, we))
            else:
                unavailable_blocks.append({
                    "type": "unavailable_window",
                    "title": "⛔ Unavailable Planning Window",
                    "start_time": w.start_time,
                    "end_time": w.end_time,
                    "start_m": ws,
                    "end_m": we,
                    "duration_minutes": we - ws,
                    "badge": "Unavailable Window",
                    "is_routine": True,
                    "is_fixed": True,
                })

    routine_blocks.sort(key=lambda b: b["start_m"])
    return {
        "wake_up_time": prefs.wake_up_time,
        "bedtime": prefs.bedtime,
        "routine_blocks": routine_blocks,
        "unavailable_blocks": unavailable_blocks,
        "max_productive_minutes_per_day": prefs.max_productive_minutes_per_day,
        "preferred_transition_buffer": prefs.preferred_transition_buffer,
        "min_break_duration": prefs.min_break_duration,
        "max_continuous_focus_duration": prefs.max_continuous_focus_duration,
        "preferred_focus_periods": prefs.preferred_focus_periods or ["morning"],
    }


def compute_integrated_daily_timeline(
    target_date: date,
    activities: list[dict[str, Any] | Any],
    prefs: PlanningPreferences | None = None,
    db_path=None,
) -> dict[str, Any]:
    """Merge routine preferences, availability, and tasks into a unified chronological timeline.

    Overlapping routine blocks and activities are detected clearly without double-counting.
    """
    if prefs is None:
        prefs = get_preferences(db_path=db_path)

    pref_data = get_routine_and_preference_intervals(target_date, prefs=prefs, db_path=db_path)
    routine_blocks = pref_data["routine_blocks"]
    unavailable_blocks = pref_data["unavailable_blocks"]
    buffer_min = pref_data["preferred_transition_buffer"]
    max_productive = pref_data["max_productive_minutes_per_day"]

    # Normalize activities
    normalized_acts: list[dict[str, Any]] = []
    scheduled_task_intervals: list[tuple[int, int]] = []
    scheduled_productive_min = 0

    for a in activities:
        # Support dicts, SQLite rows, or ScheduleProposal objects
        if hasattr(a, "task_id"):
            # ScheduleProposal
            st_str = a.proposed_start_time
            et_str = a.proposed_end_time
            dur = a.duration_minutes or 30
            title = getattr(a, "title", None) or a.reason or f"Activity #{a.task_id}"
            is_fixed = bool(a.is_fixed)
            prio = a.priority
            cat = getattr(a, "category", "general")
            status = "pending"
            occ_id = a.occurrence_id
            task_id = a.task_id
        else:
            # Occurrence dict / row
            row_dict = dict(a) if not isinstance(a, dict) else a
            st_str = row_dict.get("start_time")
            et_str = row_dict.get("end_time")
            dur = row_dict.get("estimated_minutes") or 30
            title = row_dict.get("title", "Task")
            is_fixed = bool(row_dict.get("is_fixed", False))
            prio = row_dict.get("priority", "medium")
            cat = row_dict.get("category", "general")
            status = row_dict.get("status", "pending")
            occ_id = row_dict.get("occurrence_id") or row_dict.get("id")
            task_id = row_dict.get("task_id")

        if st_str:
            sm = _time_to_minutes(st_str)
            em = _time_to_minutes(et_str) if et_str else sm + dur
            act_dict = {
                "type": "fixed_commitment" if is_fixed else "flexible_task",
                "title": title,
                "start_time": st_str,
                "end_time": et_str or _minutes_to_time(em),
                "start_m": sm,
                "end_m": em,
                "duration_minutes": em - sm,
                "priority": prio,
                "category": cat,
                "status": status,
                "is_fixed": is_fixed,
                "occurrence_id": occ_id,
                "task_id": task_id,
                "badge": "🔒 Fixed Commitment" if is_fixed else "🔄 Flexible Task",
                "is_routine": False,
                "overlaps_with": [],
            }
            normalized_acts.append(act_dict)

            if status != "skipped":
                scheduled_task_intervals.append((sm, em))
                scheduled_productive_min += (em - sm)
        else:
            # Unscheduled activity
            normalized_acts.append({
                "type": "unscheduled_task",
                "title": title,
                "start_time": None,
                "end_time": None,
                "start_m": 9999,
                "end_m": 9999,
                "duration_minutes": dur,
                "priority": prio,
                "category": cat,
                "status": status,
                "is_fixed": is_fixed,
                "occurrence_id": occ_id,
                "task_id": task_id,
                "badge": "Unscheduled",
                "is_routine": False,
                "overlaps_with": [],
            })

    # Check overlaps between activities and routine blocks (without double counting)
    preference_conflicts: list[str] = []
    for act in normalized_acts:
        if act["start_time"]:
            s = act["start_m"]
            e = act["end_m"]
            for r in routine_blocks + unavailable_blocks:
                rs = r["start_m"]
                re = r["end_m"]
                if _intervals_overlap(s, e, rs, re):
                    act["overlaps_with"].append(r["title"])
                    conflict_msg = (
                        f"'{act['title']}' ({act['start_time']}–{act['end_time']}) "
                        f"overlaps with {r['title']} ({r['start_time']}–{r['end_time']})."
                    )
                    if conflict_msg not in preference_conflicts:
                        preference_conflicts.append(conflict_msg)

    # Combine scheduled tasks and routine blocks into a single chronological stream
    all_scheduled = [a for a in normalized_acts if a["start_time"]]
    combined_timeline: list[dict[str, Any]] = []

    # Add routine blocks
    for r in routine_blocks:
        combined_timeline.append(dict(r))

    # Add unavailable blocks
    for u in unavailable_blocks:
        combined_timeline.append(dict(u))

    # Add scheduled activities
    for a in all_scheduled:
        combined_timeline.append(dict(a))

    # Sort strictly chronologically by start time
    combined_timeline.sort(key=lambda item: (item["start_m"], not item.get("is_routine", False), item.get("title", "")))

    # Calculate allocated transition buffers / breaks between consecutive daytime tasks
    timeline_with_buffers: list[dict[str, Any]] = []
    waking_s = _time_to_minutes(pref_data["wake_up_time"] or "08:00")
    waking_e = _time_to_minutes(pref_data["bedtime"] or "22:00")

    day_tasks = [
        item for item in combined_timeline
        if not item.get("is_routine") and waking_s <= item["start_m"] < waking_e
    ]
    day_tasks.sort(key=lambda x: x["start_m"])

    # Insert buffers / breaks between tasks within genuinely free intervals
    allocated_buffer_intervals: list[tuple[int, int]] = []
    avail_windows = get_availability_windows(db_path=db_path)
    routine_occupied = get_routine_and_break_occupied_intervals(
        prefs, avail_windows=avail_windows, weekday=target_date.weekday(), target_date=target_date, db_path=db_path
    )

    for i in range(len(day_tasks) - 1):
        curr_e = day_tasks[i]["end_m"]
        next_s = day_tasks[i + 1]["start_m"]
        if next_s > curr_e:
            free_ints = compute_gap_free_intervals(curr_e, next_s, routine_occupied)
            for f_s, f_e in free_ints:
                # Only allocate buffer if immediately following task without intervening routine/break
                if abs(f_s - curr_e) <= 2 and buffer_min > 0:
                    buf_len = min(f_e - f_s, buffer_min)
                    if buf_len >= 5:
                        allocated_buffer_intervals.append((f_s, f_s + buf_len))

    # Merge overlapping task intervals for accurate non-double-counted occupied minutes
    merged_task_intervals = _merge_intervals(scheduled_task_intervals)
    true_occupied_minutes = sum(e - s for s, e in merged_task_intervals)
    remaining_productive_cap = max(0, max_productive - true_occupied_minutes)

    return {
        "target_date": target_date.isoformat(),
        "preferences": pref_data,
        "combined_timeline": combined_timeline,
        "unscheduled_activities": [a for a in normalized_acts if not a["start_time"]],
        "preference_conflicts": preference_conflicts,
        "allocated_buffers": allocated_buffer_intervals,
        "metrics": {
            "daily_productive_limit": max_productive,
            "scheduled_productive_minutes": true_occupied_minutes,
            "remaining_capacity_minutes": remaining_productive_cap,
            "wake_up_time": pref_data["wake_up_time"],
            "bedtime": pref_data["bedtime"],
            "total_tasks_scheduled": len(all_scheduled),
        },
    }


def render_preferences_summary_bar(timeline_data: dict[str, Any]) -> None:
    """Render top metrics showing wake/sleep times, productive limits, and capacity."""
    import streamlit as st

    m = timeline_data["metrics"]
    prefs = timeline_data["preferences"]

    st.markdown("##### ⚙️ Daily Routine & Planning Capacity")
    col1, col2, col3, col4 = st.columns(4)
    col1.metric("Waking Window", f"{m['wake_up_time']} – {m['bedtime']}")
    col2.metric("Daily Productive Limit", f"{m['daily_productive_limit']}m", f"{m['daily_productive_limit'] / 60:.1f}h")
    col3.metric("Scheduled Productive Time", f"{m['scheduled_productive_minutes']}m", f"{m['scheduled_productive_minutes'] / 60:.1f}h")
    col4.metric("Remaining Capacity", f"{m['remaining_capacity_minutes']}m", f"{m['remaining_capacity_minutes'] / 60:.1f}h")

    # Productive limit progress bar
    pct = min(1.0, m["scheduled_productive_minutes"] / max(1, m["daily_productive_limit"]))
    st.progress(
        pct,
        text=f"Productive Time: {m['scheduled_productive_minutes']}m / {m['daily_productive_limit']}m limit ({pct * 100:.0f}%)",
    )

    # Routine conflict warning banner
    conflicts = timeline_data["preference_conflicts"]
    if conflicts:
        with st.expander(f"⚠️ Routine Conflicts Detected ({len(conflicts)})", expanded=True):
            st.warning("The following activities overlap with your configured routine blocks:")
            for c in conflicts:
                st.write(f"- {c}")
            st.caption("ℹ️ Tempo preserves your existing schedule without auto-rescheduling. You can adjust task times manually or use the Smart Planner / AI Planner to resolve conflicts.")


def render_routine_card(item: dict[str, Any]) -> None:
    """Render a protected routine block (sleep, meal, or unavailable window) with distinct visual styling."""
    import streamlit as st

    itype = item.get("type")
    st_t = item.get("start_time")
    et_t = item.get("end_time")
    dur = item.get("duration_minutes", 0)
    title = item.get("title", "")

    if itype == "routine_sleep":
        with st.container(border=True):
            st.markdown(
                f"**🌙 {st_t} – {et_t}** ({dur} min) &nbsp;|&nbsp; "
                f"**{title}** &nbsp;`:gray-badge[Sleep / Rest]`"
            )
    elif itype == "routine_meal":
        with st.container(border=True):
            st.markdown(
                f"**🍽️ {st_t} – {et_t}** ({dur} min) &nbsp;|&nbsp; "
                f"**{title}** &nbsp;`:blue-badge[Protected Routine]`"
            )
    elif itype == "unavailable_window":
        with st.container(border=True):
            st.markdown(
                f"**⛔ {st_t} – {et_t}** ({dur} min) &nbsp;|&nbsp; "
                f"**{title}** &nbsp;`:red-badge[Unavailable Window]`"
            )
    elif itype == "buffer":
        st.caption(f"&nbsp;&nbsp;&nbsp;&nbsp;⏱️ **{st_t} – {et_t}** ({dur}m) &nbsp;·&nbsp; _{title}_")


def format_duration_display(minutes: int) -> str:
    """Format minutes into human-friendly duration matching the UI mockup (e.g. '7h 30m', '8 hours')."""
    if minutes <= 0:
        return "0 min"
    hours = minutes // 60
    mins = minutes % 60
    if hours > 0 and mins == 0:
        return f"{hours} hour" if hours == 1 else f"{hours} hours"
    if hours > 0:
        return f"{hours}h {mins}m"
    return f"{mins} min"


def get_daily_schedule_view_items(
    target_date: date,
    occurrences: list[dict[str, Any] | Any],
    prefs: PlanningPreferences | None = None,
    db_path=None,
) -> list[dict[str, Any]]:
    """Build the clean chronological display stream matching daily-schedule.png.

    Includes:
    - Wake up (at wake_up_time, e.g. 06:30)
    - Activities (with blue bar for flexible, orange bar for fixed)
    - Distinguishes Transition Buffers vs Unallocated Time (Exercise 05)
    - Explicit breaks (tasks categorized as break or titled Break)
    - Displays planned vs actual duration when recorded (Exercise 04)
    - Identifies retrospectively logged unplanned activities (Exercise 08)
    - Lunch (e.g. 12:00–13:00)
    - Dinner (e.g. 18:00–19:00)
    - Bedtime (at bedtime, e.g. 23:00)
    """
    if prefs is None:
        prefs = get_preferences(db_path=db_path)

    avail_windows = get_availability_windows(db_path=db_path)
    routine_occupied = get_routine_and_break_occupied_intervals(
        prefs, avail_windows=avail_windows, weekday=target_date.weekday(), target_date=target_date, db_path=db_path
    )

    wake_time = prefs.wake_up_time or "08:00"
    bed_time = prefs.bedtime or "22:00"
    wake_m = _time_to_minutes(wake_time)
    bed_m = _time_to_minutes(bed_time)

    items: list[dict[str, Any]] = []

    # 1. Wake up marker
    items.append({
        "type": "routine_marker",
        "time_str": wake_time,
        "title": "Wake up",
        "subtitle": "Daily routine",
        "bar_color": "#64748b",
        "sort_m": wake_m - 0.1,
        "start_m": wake_m,
        "end_m": wake_m,
        "is_routine": True,
    })

    # 2. Shower routine
    shower_start = prefs.shower_start_time
    shower_dur = prefs.shower_duration_minutes or 0
    shower_s_m = _time_to_minutes(shower_start) if shower_start else -1
    shower_e_m = shower_s_m + shower_dur if shower_start and shower_dur > 0 else -1

    if shower_start and shower_dur > 0:
        items.append({
            "type": "routine_personal",
            "time_str": f"{shower_start}–{_minutes_to_time(shower_e_m)}",
            "title": "🚿 Shower",
            "subtitle": "Daily routine",
            "bar_color": "#64748b",
            "sort_m": shower_s_m,
            "start_m": shower_s_m,
            "end_m": shower_e_m,
            "duration_minutes": shower_dur,
            "is_routine": True,
        })

    # 3. Lunch break
    lunch_start = prefs.lunch_start_time
    lunch_dur = prefs.lunch_duration_minutes or 0
    lunch_s_m = _time_to_minutes(lunch_start) if lunch_start else -1
    lunch_e_m = lunch_s_m + lunch_dur if lunch_start and lunch_dur > 0 else -1

    if lunch_start and lunch_dur > 0:
        items.append({
            "type": "routine_meal",
            "time_str": f"{lunch_start}–{_minutes_to_time(lunch_e_m)}",
            "title": "Lunch",
            "subtitle": "Daily routine",
            "bar_color": "#64748b",
            "sort_m": lunch_s_m,
            "start_m": lunch_s_m,
            "end_m": lunch_e_m,
            "duration_minutes": lunch_dur,
            "is_routine": True,
        })

    # 4. Dinner break
    dinner_start = prefs.dinner_start_time
    dinner_dur = prefs.dinner_duration_minutes or 0
    dinner_s_m = _time_to_minutes(dinner_start) if dinner_start else -1
    dinner_e_m = dinner_s_m + dinner_dur if dinner_start and dinner_dur > 0 else -1

    if dinner_start and dinner_dur > 0:
        items.append({
            "type": "routine_meal",
            "time_str": f"{dinner_start}–{_minutes_to_time(dinner_e_m)}",
            "title": "Dinner",
            "subtitle": "Daily routine",
            "bar_color": "#64748b",
            "sort_m": dinner_s_m,
            "start_m": dinner_s_m,
            "end_m": dinner_e_m,
            "duration_minutes": dinner_dur,
            "is_routine": True,
        })

    # 5. Custom daily routines
    custom_routine_intervals = []
    for cr in (prefs.custom_routines or []):
        c_start = cr.get("start_time")
        c_dur = cr.get("duration_minutes") or 0
        if c_start and c_dur > 0:
            cs_m = _time_to_minutes(c_start)
            ce_m = cs_m + c_dur
            custom_routine_intervals.append((cs_m, ce_m))
            icon = cr.get("icon", "✨")
            title = cr.get("title", "Routine")
            items.append({
                "type": "routine_custom",
                "time_str": f"{c_start}–{_minutes_to_time(ce_m)}",
                "title": f"{icon} {title}",
                "subtitle": "Daily routine",
                "bar_color": "#64748b",
                "sort_m": cs_m,
                "start_m": cs_m,
                "end_m": ce_m,
                "duration_minutes": c_dur,
                "is_routine": True,
            })

    # 4. Bedtime marker
    items.append({
        "type": "routine_marker",
        "time_str": bed_time,
        "title": "Bedtime",
        "subtitle": "Daily routine",
        "bar_color": "#64748b",
        "sort_m": bed_m + 0.1,
        "start_m": bed_m,
        "end_m": bed_m,
        "is_routine": True,
    })

    # 5. Scheduled Activities
    scheduled_occs = []
    for occ in occurrences:
        row = dict(occ) if not isinstance(occ, dict) else occ
        st_val = row.get("start_time")
        et_val = row.get("end_time")
        if st_val:
            s_m = _time_to_minutes(st_val)
            dur = row.get("estimated_minutes") or 30
            if et_val:
                e_m = _time_to_minutes(et_val)
                # Compute slot duration handling cross-midnight
                slot_dur = (e_m - s_m) if e_m >= s_m else (1440 - s_m + e_m)
                if slot_dur > 0:
                    dur = slot_dur
            else:
                e_m = s_m + dur

            scheduled_occs.append({
                "occurrence": row,
                "start_m": s_m,
                "end_m": e_m,
                "start_time": st_val,
                "end_time": et_val or _minutes_to_time(e_m),
                "duration": dur,
            })

    scheduled_occs.sort(key=lambda x: x["start_m"])

    buffer_pref = prefs.preferred_transition_buffer or 0
    day_end_m = bed_m if bed_m > wake_m else bed_m + 1440

    def add_gap_items(gap_s: int, gap_e: int, after_activity: bool) -> None:
        """Classify a waking-time gap into transition buffer and unallocated time."""
        gap_s = max(gap_s, wake_m)
        gap_e = min(gap_e, day_end_m)
        if gap_e <= gap_s:
            return
        for f_s, f_e in compute_gap_free_intervals(gap_s, gap_e, routine_occupied):
            free_dur = f_e - f_s
            if free_dur < 5:
                continue

            # Determine if transition buffer is needed:
            # Only add buffer if immediately following a non-break activity
            # and not already satisfied by an existing routine or break (Requirement 3)
            buffer_needed = 0
            if buffer_pref > 0:
                if after_activity and abs(f_s - gap_s) <= 2:
                    buffer_needed = buffer_pref
                else:
                    # Preceded by a routine or break; check if routine duration already satisfies separation
                    preceding_routine = next(
                        (r for r in routine_occupied if abs(r[1] - f_s) <= 2),
                        None,
                    )
                    if preceding_routine:
                        r_dur = preceding_routine[1] - preceding_routine[0]
                        if r_dur < buffer_pref:
                            buffer_needed = buffer_pref - r_dur

            buf_len = min(free_dur, buffer_needed)
            if buf_len > 0:
                items.append({
                    "type": "buffer",
                    "time_str": f"{_minutes_to_time(f_s)}–{_minutes_to_time(f_s + buf_len)}",
                    "title": "Transition Buffer",
                    "subtitle": f"{buf_len} min",
                    "bar_color": "#64748b",
                    "sort_m": f_s + 0.05,
                    "start_m": f_s,
                    "end_m": f_s + buf_len,
                    "is_routine": True,
                    "duration_minutes": buf_len,
                })
            rem_s = f_s + buf_len
            rem_dur = f_e - rem_s
            if rem_dur >= 5:
                items.append({
                    "type": "unallocated",
                    "time_str": f"{_minutes_to_time(rem_s)}–{_minutes_to_time(f_e)}",
                    "title": "Unallocated Time",
                    "subtitle": f"{rem_dur} min",
                    "bar_color": "#6b7280",
                    "sort_m": rem_s + 0.05,
                    "start_m": rem_s,
                    "end_m": f_e,
                    "is_routine": False,
                    "duration_minutes": rem_dur,
                })

    # Free time between waking up and the first activity (or bedtime).
    add_gap_items(wake_m, scheduled_occs[0]["start_m"] if scheduled_occs else day_end_m, after_activity=False)

    # Insert activities, buffers, and unallocated time (Exercise 04 & 05)
    running_end = None
    for i, act in enumerate(scheduled_occs):
        row = act["occurrence"]
        is_fixed = bool(row.get("is_fixed", False))
        title = row.get("title", "Task")
        dur = act["duration"]
        time_str = f"{act['start_time']}–{act['end_time']}"
        category = str(row.get("category", "")).lower()
        is_break_task = category in ("break", "rest") or title.lower().startswith("break")
        actual_min = row.get("actual_minutes")

        # Planned vs actual duration string (Exercise 04)
        if actual_min is not None:
            dur_display = f"Planned: {dur} min · Actual: {actual_min} min"
        else:
            dur_display = f"{dur} min"

        if is_break_task:
            subtitle = dur_display
            bar_color = "#64748b"
            item_type = "break"
        elif is_fixed:
            subtitle = f"{dur_display} · 🔒 Fixed Activity"
            bar_color = "#f59e0b"  # Orange
            item_type = "fixed"
        else:
            subtitle = dur_display  # the blue bar and legend already mark it as flexible
            bar_color = "#3b82f6"  # Blue
            item_type = "activity"

        if row.get("is_unplanned"):
            subtitle += " · [Unplanned]"

        if row.get("status") == "skipped":
            subtitle += " · Skipped"

        items.append({
            "type": item_type,
            "time_str": time_str,
            "title": title,
            "subtitle": subtitle,
            "bar_color": bar_color,
            "sort_m": act["start_m"],
            "start_m": act["start_m"],
            "end_m": act["end_m"],
            "occurrence": row,
            "is_routine": False,
            "is_fixed": is_fixed,
            "status": row.get("status", "pending"),
            "duration_minutes": dur,
            "actual_minutes": actual_min,
            "is_productive": bool(row["is_productive"]) if row.get("is_productive") is not None else default_is_productive(row.get("category")),
            "is_unplanned": bool(row.get("is_unplanned", False)),
            "notes": row.get("notes"),
        })

        # Gap classification after this activity (Exercise 05 & Prompt 10).
        # Cross-midnight activities end on the next day; overlapping activities
        # use the latest end so no free time is reported inside them.
        act_end = act["end_m"] if act["end_m"] > act["start_m"] else act["end_m"] + 1440
        ends_last = running_end is None or act_end >= running_end
        running_end = act_end if running_end is None else max(running_end, act_end)
        next_start = scheduled_occs[i + 1]["start_m"] if i < len(scheduled_occs) - 1 else day_end_m
        add_gap_items(running_end, next_start, after_activity=ends_last and not is_break_task)

    items.sort(key=lambda x: x["sort_m"])
    return items


def is_current_activity(
    item: dict[str, Any],
    selected_date: date,
    now_dt: datetime,
) -> bool:
    """Return True if now_dt falls inside the item's time interval on selected_date.

    The highlight shows where you are in the day, so it is independent of
    completion status: completed and skipped activities are highlighted too.

    Conditions:
    1. selected_date must match now_dt.date() (only today's schedule).
    2. Routines (meals, shower, custom), activities (flexible, fixed, break),
       transition buffers, and unallocated time are eligible. Instantaneous
       markers (wake up, bedtime) are not.
    3. The current minute must fall within [start_m, end_m). Intervals that
       cross midnight count until midnight on selected_date.
    """
    if selected_date != now_dt.date():
        return False

    if item.get("type", "") not in CURRENT_ELIGIBLE_TYPES:
        return False

    start_m = item.get("start_m")
    end_m = item.get("end_m")
    if start_m is None or end_m is None:
        return False
    if end_m < start_m:
        end_m += 1440  # crosses midnight
    if end_m <= start_m:
        return False

    cur_m = now_dt.hour * 60 + now_dt.minute
    return start_m <= cur_m < end_m


# Which item wins when several intervals contain "now": activities over
# routines over free time. Ties go to the later-starting (more specific) item.
CURRENT_PRIORITY = {
    "activity": 3, "fixed": 3, "break": 3,
    "routine_personal": 2, "routine_meal": 2, "routine_custom": 2,
    "buffer": 1, "unallocated": 1,
}
CURRENT_ELIGIBLE_TYPES = frozenset(CURRENT_PRIORITY)


def find_current_item_index(
    items: list[dict[str, Any]],
    selected_date: date,
    now_dt: datetime,
) -> int | None:
    """Index of the single timeline item to highlight as NOW, or None."""
    best = None
    best_key = None
    for idx, item in enumerate(items):
        if not is_current_activity(item, selected_date, now_dt):
            continue
        key = (CURRENT_PRIORITY[item["type"]], item.get("start_m", 0))
        if best_key is None or key > best_key:
            best, best_key = idx, key
    return best


def resolve_timezone(tz_name: str | None) -> tzinfo:
    """Resolve a user's configured timezone to a tzinfo.

    Accepts IANA names ("Asia/Seoul"). Free-text values saved by older
    versions (e.g. "Korea Time - Seoul") are matched by city name. If nothing
    matches, falls back to the machine's local timezone (the same clock used
    for stored timestamps), never silently to UTC.
    """
    name = (tz_name or "").strip()
    if name:
        try:
            return ZoneInfo(name)
        except (ZoneInfoNotFoundError, ValueError):
            pass
        cities = {z.rsplit("/", 1)[-1].replace("_", " ").lower(): z for z in available_timezones() if "/" in z}
        words = [w for w in re.split(r"[^A-Za-z_]+", name) if len(w) >= 3]
        for size in (2, 1):  # prefer two-word cities ("New York") over single words
            for i in range(len(words) - size + 1):
                candidate = " ".join(words[i:i + size]).replace("_", " ").lower()
                if candidate in cities:
                    return ZoneInfo(cities[candidate])
    return datetime.now().astimezone().tzinfo


def now_in_timezone(tz_name: str | None) -> datetime:
    """Current time in the user's configured timezone."""
    return datetime.now(resolve_timezone(tz_name))


def find_slot_conflicts(
    target_date: date,
    start_time: str,
    duration_minutes: int,
    prefs: PlanningPreferences | None = None,
    db_path=None,
) -> list[str]:
    """Human-readable conflicts for a proposed slot. Read-only.

    Checks existing activities on target_date (including recurring ones not
    generated yet), routine blocks and unavailable windows from Planning
    Preferences, and the waking window.
    """
    if prefs is None:
        prefs = get_preferences(db_path=db_path)
    s = _time_to_minutes(start_time)
    e = s + duration_minutes
    end_str = _minutes_to_time(e)
    conflicts: list[str] = []

    for item in existing_timed_items_on(target_date, db_path=db_path):
        if not item["start"] or not item["end"]:
            continue
        o_s = _time_to_minutes(item["start"])
        o_e = _time_to_minutes(item["end"])
        if o_e <= o_s:
            o_e += 1440
        if _intervals_overlap(s, e, o_s, o_e):
            conflicts.append(f"Overlaps '{item['title']}' ({item['start']}–{item['end']}).")

    overrides = get_daily_routine_overrides(target_date, db_path=db_path)
    l_ov = overrides.get("lunch")
    d_ov = overrides.get("dinner")
    s_ov = overrides.get("shower")

    blocks = [
        ("Lunch", l_ov["start_time"] if l_ov else prefs.lunch_start_time, l_ov["duration_minutes"] if l_ov else prefs.lunch_duration_minutes),
        ("Dinner", d_ov["start_time"] if d_ov else prefs.dinner_start_time, d_ov["duration_minutes"] if d_ov else prefs.dinner_duration_minutes),
        ("Shower", s_ov["start_time"] if s_ov else prefs.shower_start_time, s_ov["duration_minutes"] if s_ov else prefs.shower_duration_minutes),
    ] + [
        (
            cr.get("title", "Routine"),
            overrides.get(cr.get("title", "Routine"))["start_time"] if cr.get("title", "Routine") in overrides else cr.get("start_time"),
            overrides.get(cr.get("title", "Routine"))["duration_minutes"] if cr.get("title", "Routine") in overrides else cr.get("duration_minutes"),
        )
        for cr in (prefs.custom_routines or [])
    ]
    for label, b_start, b_dur in blocks:
        if b_start and b_dur:
            b_s = _time_to_minutes(b_start)
            if _intervals_overlap(s, e, b_s, b_s + b_dur):
                conflicts.append(f"Overlaps your {label} routine ({b_start}–{_minutes_to_time(b_s + b_dur)}).")

    for w in get_availability_windows(db_path=db_path):
        if w.weekday == target_date.weekday() and not w.is_available:
            if _intervals_overlap(s, e, _time_to_minutes(w.start_time), _time_to_minutes(w.end_time)):
                conflicts.append(f"Falls in an unavailable window ({w.start_time}–{w.end_time}).")

    wake_m = _time_to_minutes(prefs.wake_up_time or "07:00")
    bed_m = _time_to_minutes(prefs.bedtime or "23:00")
    day_end = bed_m if bed_m > wake_m else bed_m + 1440
    if not (wake_m <= s and e <= day_end):
        conflicts.append(
            f"{start_time}–{end_str} is outside your waking hours ({prefs.wake_up_time}–{prefs.bedtime})."
        )
    return conflicts


def compute_day_time_accounting(
    target_date: date,
    occurrences: list[dict[str, Any] | Any],
    prefs: PlanningPreferences | None = None,
    db_path=None,
) -> dict[str, Any]:
    """Compute exact, mutually exclusive 24-hour (1,440-minute) day accounting metrics (Exercise 07).

    Guarantees:
    sleep + meals + fixed + flexible + breaks + buffers + unavailable_waking + unallocated == 1440.
    Unscheduled workload is reported separately.
    Actual metrics and remaining capacity are calculated without double counting.
    """
    if prefs is None:
        prefs = get_preferences(db_path=db_path)

    overrides = get_daily_routine_overrides(target_date, db_path=db_path)

    wake_ov = overrides.get("wake_up")
    wake_time = (wake_ov["end_time"] or wake_ov["start_time"]) if wake_ov else (prefs.wake_up_time or "07:00")
    wake_m = _time_to_minutes(wake_time)

    bed_ov = overrides.get("bedtime")
    bed_time = bed_ov["start_time"] if bed_ov else (prefs.bedtime or "23:00")
    bed_m = _time_to_minutes(bed_time)

    if bed_m <= wake_m:
        bed_m = 1440

    # 1. Sleep intervals: [0, wake_m) and [bed_m, 1440)
    sleep_intervals: list[tuple[int, int]] = []
    if wake_m > 0:
        sleep_intervals.append((0, wake_m))
    if bed_m < 1440:
        sleep_intervals.append((bed_m, 1440))
    sleep_minutes = sum(e - s for s, e in sleep_intervals)
    waking_minutes = max(0, bed_m - wake_m)

    # 2. Meal intervals within waking window
    l_ov = overrides.get("lunch")
    l_start = l_ov["start_time"] if l_ov else prefs.lunch_start_time
    l_dur = l_ov["duration_minutes"] if l_ov else prefs.lunch_duration_minutes

    d_ov = overrides.get("dinner")
    d_start = d_ov["start_time"] if d_ov else prefs.dinner_start_time
    d_dur = d_ov["duration_minutes"] if d_ov else prefs.dinner_duration_minutes

    meal_intervals: list[tuple[int, int]] = []
    if l_start and l_dur:
        ls = _time_to_minutes(l_start)
        le = min(1440, ls + l_dur)
        if wake_m <= ls < bed_m:
            meal_intervals.append((max(wake_m, ls), min(bed_m, le)))

    if d_start and d_dur:
        ds = _time_to_minutes(d_start)
        de = min(1440, ds + d_dur)
        if wake_m <= ds < bed_m:
            meal_intervals.append((max(wake_m, ds), min(bed_m, de)))

    merged_meals = _merge_intervals(meal_intervals)
    meal_minutes = sum(e - s for s, e in merged_meals)

    # Shower intervals
    s_ov = overrides.get("shower")
    s_start = s_ov["start_time"] if s_ov else prefs.shower_start_time
    s_dur = s_ov["duration_minutes"] if s_ov else prefs.shower_duration_minutes

    shower_intervals: list[tuple[int, int]] = []
    if s_start and s_dur:
        ss = _time_to_minutes(s_start)
        se = min(1440, ss + s_dur)
        if wake_m <= ss < bed_m:
            shower_intervals.append((max(wake_m, ss), min(bed_m, se)))
    merged_shower = _merge_intervals(shower_intervals)
    shower_minutes = sum(e - s for s, e in merged_shower)

    # Custom routine intervals
    custom_routine_intervals: list[tuple[int, int]] = []
    for cr in (prefs.custom_routines or []):
        cr_key = cr.get("title", "Routine")
        cr_ov = overrides.get(cr_key)
        c_start = cr_ov["start_time"] if cr_ov else cr.get("start_time")
        c_dur = cr_ov["duration_minutes"] if cr_ov else (cr.get("duration_minutes") or 0)
        if c_start and c_dur:
            cs = _time_to_minutes(c_start)
            ce = min(1440, cs + int(c_dur))
            if wake_m <= cs < bed_m:
                custom_routine_intervals.append((max(wake_m, cs), min(bed_m, ce)))
    merged_custom_routines = _merge_intervals(custom_routine_intervals)
    custom_routine_minutes = sum(e - s for s, e in merged_custom_routines)

    routine_minutes = meal_minutes + shower_minutes + custom_routine_minutes

    # 3. Scheduled task occurrences
    fixed_intervals: list[tuple[int, int]] = []
    flex_intervals: list[tuple[int, int]] = []
    break_intervals: list[tuple[int, int]] = []

    unscheduled_workload = 0
    actual_recorded_minutes = 0
    completed_count = 0
    skipped_count = 0
    pending_count = 0
    missing_actual_count = 0
    planned_vs_actual_diff = 0
    actual_by_category: dict[str, int] = {}
    actual_by_goal: dict[str, int] = {}

    for occ in occurrences:
        row = dict(occ) if not isinstance(occ, dict) else occ
        st = row.get("start_time")
        et = row.get("end_time")
        status = row.get("status", "pending")
        is_fixed = bool(row.get("is_fixed", False))
        cat = str(row.get("category") or "general")
        goal_title = str(row.get("goal_title") or row.get("goal_id") or "No goal")
        est_min = row.get("estimated_minutes") or 30
        actual_min = row.get("actual_minutes")
        title = str(row.get("title", ""))
        is_break = cat.lower() in ("break", "rest") or title.lower().startswith("break")

        if status == "completed":
            completed_count += 1
            if actual_min is not None:
                actual_recorded_minutes += actual_min
                planned_vs_actual_diff += (actual_min - est_min)
                actual_by_category[cat] = actual_by_category.get(cat, 0) + actual_min
                if row.get("goal_id"):
                    actual_by_goal[goal_title] = actual_by_goal.get(goal_title, 0) + actual_min
            else:
                missing_actual_count += 1
        elif status == "skipped":
            skipped_count += 1
        else:
            pending_count += 1

        if st:
            sm = _time_to_minutes(st)
            em = _time_to_minutes(et) if et else sm + est_min
            if em < sm:
                em = 1440  # clamp to midnight boundary for target_date
            clamped_s = max(wake_m, min(bed_m, sm))
            clamped_e = max(wake_m, min(bed_m, em))
            if clamped_e > clamped_s and status != "skipped":
                if is_break:
                    break_intervals.append((clamped_s, clamped_e))
                elif is_fixed:
                    fixed_intervals.append((clamped_s, clamped_e))
                else:
                    flex_intervals.append((clamped_s, clamped_e))
        else:
            if status != "skipped":
                unscheduled_workload += est_min

    merged_fixed = _merge_intervals(fixed_intervals)
    fixed_minutes = sum(e - s for s, e in merged_fixed)

    merged_flex = _merge_intervals(flex_intervals)
    flexible_minutes = sum(e - s for s, e in merged_flex)

    merged_breaks = _merge_intervals(break_intervals)
    break_minutes = sum(e - s for s, e in merged_breaks)

    # 4. Transition buffers between daytime tasks
    all_day_tasks = []
    for occ in occurrences:
        row = dict(occ) if not isinstance(occ, dict) else occ
        st = row.get("start_time")
        if st and row.get("status") != "skipped":
            sm = _time_to_minutes(st)
            et = row.get("end_time")
            em = _time_to_minutes(et) if et else sm + (row.get("estimated_minutes") or 30)
            if em < sm:
                em = 1440
            if wake_m <= sm < bed_m:
                all_day_tasks.append((sm, min(bed_m, em)))

    all_day_tasks.sort(key=lambda x: x[0])
    avail_windows = get_availability_windows(db_path=db_path)
    routine_occupied = get_routine_and_break_occupied_intervals(
        prefs, avail_windows=avail_windows, weekday=target_date.weekday(), target_date=target_date, db_path=db_path
    )
    buffer_pref = prefs.preferred_transition_buffer or 0
    buffer_intervals: list[tuple[int, int]] = []
    if buffer_pref > 0 and len(all_day_tasks) > 1:
        for i in range(len(all_day_tasks) - 1):
            curr_end = all_day_tasks[i][1]
            next_start = all_day_tasks[i + 1][0]
            if next_start > curr_end:
                free_ints = compute_gap_free_intervals(curr_end, next_start, routine_occupied)
                for f_s, f_e in free_ints:
                    if abs(f_s - curr_end) <= 2:
                        buf_len = min(f_e - f_s, buffer_pref)
                        if buf_len > 0:
                            buffer_intervals.append((f_s, f_s + buf_len))
                    else:
                        preceding_routine = next(
                            (r for r in routine_occupied if abs(r[1] - f_s) <= 2),
                            None,
                        )
                        if preceding_routine:
                            r_dur = preceding_routine[1] - preceding_routine[0]
                            if r_dur < buffer_pref:
                                buf_len = min(f_e - f_s, buffer_pref - r_dur)
                                if buf_len > 0:
                                    buffer_intervals.append((f_s, f_s + buf_len))

    merged_buffers = _merge_intervals(buffer_intervals)
    buffer_minutes = sum(e - s for s, e in merged_buffers)

    # 5. Unavailable waking windows from availability preferences
    day_avail = [w for w in avail_windows if w.weekday == target_date.weekday() and not w.is_available]
    unavail_intervals: list[tuple[int, int]] = []
    for w in day_avail:
        ws = _time_to_minutes(w.start_time)
        we = _time_to_minutes(w.end_time)
        c_s = max(wake_m, min(bed_m, ws))
        c_e = max(wake_m, min(bed_m, we))
        if c_e > c_s:
            unavail_intervals.append((c_s, c_e))

    merged_unavail = _merge_intervals(unavail_intervals)
    unavailable_waking_minutes = sum(e - s for s, e in merged_unavail)

    # 6. Unallocated time: complete 1,440-minute day balance
    occupied_so_far = (
        sleep_minutes
        + meal_minutes
        + shower_minutes
        + custom_routine_minutes
        + fixed_minutes
        + flexible_minutes
        + break_minutes
        + buffer_minutes
        + unavailable_waking_minutes
    )
    unallocated_minutes = max(0, 1440 - occupied_so_far)

    # 7. Remaining capacity calculations (Exercise 07)
    today = date.today()
    if target_date > today:
        remaining_available_capacity = unallocated_minutes
    elif target_date == today:
        now_dt = datetime.now()
        now_m = now_dt.hour * 60 + now_dt.minute
        if now_m >= bed_m:
            remaining_available_capacity = 0
        else:
            effective_start = max(wake_m, now_m)
            remaining_waking_total = max(0, bed_m - effective_start)
            # Subtract remaining scheduled items from now until bed_m
            occupied_remaining = 0
            for s, e in (
                merged_meals
                + merged_shower
                + merged_custom_routines
                + merged_fixed
                + merged_flex
                + merged_breaks
                + merged_buffers
            ):
                if e > effective_start and s < bed_m:
                    occupied_remaining += (min(bed_m, e) - max(effective_start, s))
            remaining_available_capacity = max(0, remaining_waking_total - occupied_remaining)
    else:
        # Historical date: reporting only, 0 forward capacity
        remaining_available_capacity = 0

    max_prod = prefs.max_productive_minutes_per_day or 480
    scheduled_productive = fixed_minutes + flexible_minutes
    remaining_productive_allowance = max(0, max_prod - scheduled_productive)

    return {
        "target_date": target_date.isoformat(),
        # 1440-minute planned accounting
        "total_day_minutes": 1440,
        "sleep_minutes": sleep_minutes,
        "waking_minutes": waking_minutes,
        "meal_minutes": meal_minutes,
        "shower_minutes": shower_minutes,
        "custom_routine_minutes": custom_routine_minutes,
        "routine_minutes": routine_minutes,
        "scheduled_fixed_minutes": fixed_minutes,
        "scheduled_flexible_minutes": flexible_minutes,
        "planned_break_minutes": break_minutes,
        "transition_buffer_minutes": buffer_minutes,
        "unavailable_waking_minutes": unavailable_waking_minutes,
        "unallocated_minutes": unallocated_minutes,
        "accounting_sum": occupied_so_far + unallocated_minutes,
        # Unscheduled workload (separate from 1440 calendar minutes)
        "estimated_unscheduled_workload_minutes": unscheduled_workload,
        # Actual time metrics
        "total_recorded_actual_minutes": actual_recorded_minutes,
        "completed_count": completed_count,
        "skipped_count": skipped_count,
        "pending_count": pending_count,
        "missing_actual_count": missing_actual_count,
        "planned_vs_actual_diff": planned_vs_actual_diff,
        "actual_by_category": actual_by_category,
        "actual_by_goal": actual_by_goal,
        # Remaining capacity metrics
        "remaining_unallocated_calendar_time": unallocated_minutes,
        "remaining_available_scheduling_capacity": remaining_available_capacity,
        "remaining_productive_time_allowance": remaining_productive_allowance,
        "scheduled_productive_minutes": scheduled_productive,
        "daily_productive_limit": max_prod,
    }



