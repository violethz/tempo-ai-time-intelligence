"""Unified Timeline & Visual Integration of Planning Preferences (Part 10B).

Dynamically derives routine blocks, available/unavailable windows, buffers,
and productive capacity from saved Planning Preferences and renders them
consistently across Daily Schedule, Smart Planner, and AI Planner.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from typing import Any

from app.models import PlanningPreferences
from app.optimizer import (
    _intervals_overlap,
    _merge_intervals,
    _minutes_to_time,
    _time_to_minutes,
)
from app.profiles import get_availability_windows, get_preferences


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

    wake_m = _time_to_minutes(prefs.wake_up_time or "08:00")
    sleep_m = _time_to_minutes(prefs.bedtime or "22:00")

    routine_blocks: list[dict[str, Any]] = []

    # 1. Pre-wake sleep block: 00:00 -> wake_up_time
    if wake_m > 0:
        routine_blocks.append({
            "type": "routine_sleep",
            "title": f"🌙 Sleep / Rest (Wake-up: {prefs.wake_up_time})",
            "start_time": "00:00",
            "end_time": prefs.wake_up_time,
            "start_m": 0,
            "end_m": wake_m,
            "duration_minutes": wake_m,
            "badge": "Sleep / Rest",
            "is_routine": True,
            "is_fixed": True,
        })

    # 2. Lunch break
    if prefs.lunch_start_time and prefs.lunch_duration_minutes > 0:
        ls_m = _time_to_minutes(prefs.lunch_start_time)
        le_m = min(1440, ls_m + prefs.lunch_duration_minutes)
        routine_blocks.append({
            "type": "routine_meal",
            "title": f"🍽️ Lunch Break ({prefs.lunch_duration_minutes}m)",
            "start_time": prefs.lunch_start_time,
            "end_time": _minutes_to_time(le_m),
            "start_m": ls_m,
            "end_m": le_m,
            "duration_minutes": prefs.lunch_duration_minutes,
            "badge": "Protected Routine",
            "is_routine": True,
            "is_fixed": True,
        })

    # 3. Dinner break
    if prefs.dinner_start_time and prefs.dinner_duration_minutes > 0:
        ds_m = _time_to_minutes(prefs.dinner_start_time)
        de_m = min(1440, ds_m + prefs.dinner_duration_minutes)
        routine_blocks.append({
            "type": "routine_meal",
            "title": f"🍽️ Dinner Break ({prefs.dinner_duration_minutes}m)",
            "start_time": prefs.dinner_start_time,
            "end_time": _minutes_to_time(de_m),
            "start_m": ds_m,
            "end_m": de_m,
            "duration_minutes": prefs.dinner_duration_minutes,
            "badge": "Protected Routine",
            "is_routine": True,
            "is_fixed": True,
        })

    # 4. Post-bedtime sleep block: bedtime -> 24:00
    if sleep_m < 1440:
        routine_blocks.append({
            "type": "routine_sleep",
            "title": f"🌙 Sleep / Rest (Bedtime: {prefs.bedtime})",
            "start_time": prefs.bedtime,
            "end_time": "24:00",
            "start_m": sleep_m,
            "end_m": 1440,
            "duration_minutes": 1440 - sleep_m,
            "badge": "Sleep / Rest",
            "is_routine": True,
            "is_fixed": True,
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

    # Insert buffers / breaks between tasks
    allocated_buffer_intervals: list[tuple[int, int]] = []
    for i in range(len(day_tasks) - 1):
        curr_e = day_tasks[i]["end_m"]
        next_s = day_tasks[i + 1]["start_m"]
        gap = next_s - curr_e
        if gap >= 5:  # Noticeable gap
            gap_type = "buffer" if gap <= buffer_min else "break"
            gap_title = (
                f"⏱️ Transition Buffer ({gap}m)"
                if gap_type == "buffer"
                else f"☕ Allocated Break ({gap}m)"
            )
            allocated_buffer_intervals.append((curr_e, next_s))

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
    - Breaks (between daytime activities when gap >= 5m)
    - Lunch (e.g. 12:00–13:00)
    - Dinner (e.g. 18:00–19:00)
    - Bedtime (at bedtime, e.g. 23:00)
    """
    if prefs is None:
        prefs = get_preferences(db_path=db_path)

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
        "subtitle": "From Planning Preferences",
        "bar_color": "#64748b",
        "sort_m": wake_m - 0.1,
        "is_routine": True,
    })

    # 2. Lunch break
    lunch_start = prefs.lunch_start_time
    lunch_dur = prefs.lunch_duration_minutes or 0
    lunch_s_m = _time_to_minutes(lunch_start) if lunch_start else -1
    lunch_e_m = lunch_s_m + lunch_dur if lunch_start and lunch_dur > 0 else -1

    if lunch_start and lunch_dur > 0:
        items.append({
            "type": "routine_meal",
            "time_str": f"{lunch_start}–{_minutes_to_time(lunch_e_m)}",
            "title": "Lunch",
            "subtitle": "From Planning Preferences",
            "bar_color": "#64748b",
            "sort_m": lunch_s_m,
            "duration_minutes": lunch_dur,
            "is_routine": True,
        })

    # 3. Dinner break
    dinner_start = prefs.dinner_start_time
    dinner_dur = prefs.dinner_duration_minutes or 0
    dinner_s_m = _time_to_minutes(dinner_start) if dinner_start else -1
    dinner_e_m = dinner_s_m + dinner_dur if dinner_start and dinner_dur > 0 else -1

    if dinner_start and dinner_dur > 0:
        items.append({
            "type": "routine_meal",
            "time_str": f"{dinner_start}–{_minutes_to_time(dinner_e_m)}",
            "title": "Dinner",
            "subtitle": "From Planning Preferences",
            "bar_color": "#64748b",
            "sort_m": dinner_s_m,
            "duration_minutes": dinner_dur,
            "is_routine": True,
        })

    # 4. Bedtime marker
    items.append({
        "type": "routine_marker",
        "time_str": bed_time,
        "title": "Bedtime",
        "subtitle": "From Planning Preferences",
        "bar_color": "#64748b",
        "sort_m": bed_m + 0.1,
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
            e_m = _time_to_minutes(et_val) if et_val else s_m + dur
            scheduled_occs.append({
                "occurrence": row,
                "start_m": s_m,
                "end_m": e_m,
                "start_time": st_val,
                "end_time": et_val or _minutes_to_time(e_m),
                "duration": dur,
            })

    scheduled_occs.sort(key=lambda x: x["start_m"])

    # Insert activities and breaks between consecutive activities
    for i, act in enumerate(scheduled_occs):
        row = act["occurrence"]
        is_fixed = bool(row.get("is_fixed", False))
        title = row.get("title", "Task")
        dur = act["duration"]
        time_str = f"{act['start_time']}–{act['end_time']}"

        if is_fixed:
            subtitle = f"{dur} min · Fixed appointment"
            bar_color = "#f59e0b"  # Orange
            item_type = "fixed"
        else:
            subtitle = f"{dur} min"
            bar_color = "#3b82f6"  # Blue
            item_type = "activity"

        items.append({
            "type": item_type,
            "time_str": time_str,
            "title": title,
            "subtitle": subtitle,
            "bar_color": bar_color,
            "sort_m": act["start_m"],
            "occurrence": row,
            "is_routine": False,
            "is_fixed": is_fixed,
            "status": row.get("status", "pending"),
            "duration_minutes": dur,
        })

        # Check gap to next activity for break insertion
        if i < len(scheduled_occs) - 1:
            next_act = scheduled_occs[i + 1]
            gap_s = act["end_m"]
            gap_e = next_act["start_m"]
            gap_dur = gap_e - gap_s

            if gap_dur >= 5:
                is_lunch_gap = (lunch_s_m != -1 and abs(gap_s - lunch_s_m) <= 5 and abs(gap_e - lunch_e_m) <= 5)
                is_dinner_gap = (dinner_s_m != -1 and abs(gap_s - dinner_s_m) <= 5 and abs(gap_e - dinner_e_m) <= 5)
                if not is_lunch_gap and not is_dinner_gap:
                    items.append({
                        "type": "break",
                        "time_str": f"{_minutes_to_time(gap_s)}–{_minutes_to_time(gap_e)}",
                        "title": "Break",
                        "subtitle": f"{gap_dur} min",
                        "bar_color": "#64748b",
                        "sort_m": gap_s + 0.05,
                        "is_routine": True,
                        "duration_minutes": gap_dur,
                    })

    items.sort(key=lambda x: x["sort_m"])
    return items



