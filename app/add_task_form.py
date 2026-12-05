"""Add Task form shared by the Daily Schedule's Add Task dialog.

Used by the "+ Add a new task" header button and by the "+" button on
Unallocated Time blocks (which prefill date, start time, and duration).
Kept out of app/main.py so it can be tested on its own.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta

import streamlit as st

from app.goals import list_goals
from app.models import STANDARD_CATEGORIES, TaskCreate, default_is_productive
from app.recurrence import generate_occurrences
from app.tasks import create_task, sync_duration, sync_end_time
from app.timeline import find_slot_conflicts

WEEKDAY_NAMES = [
    "Monday", "Tuesday", "Wednesday", "Thursday",
    "Friday", "Saturday", "Sunday",
]


def render_add_task_form(target_date: date, start_time: str | None = None, duration: int | None = None) -> None:
    """Render the Add Task fields; on success store a message and rerun the app."""
    st.caption("Create a one-time or recurring task with optional goal links and scheduling constraints.")

    task_type = st.radio(
        "Task type",
        ["one_time", "recurring"],
        format_func=lambda v: "One-time" if v == "one_time" else "Recurring",
        horizontal=True,
        key="atd_type",
    )

    recurrence_type = None
    weekday = None
    start_date = None
    has_end_date = False
    end_date = None
    due_date = None

    if task_type == "one_time":
        due_date = st.date_input("Date", value=target_date, key="atd_due_date")

    if task_type == "recurring":
        recurrence_type = st.selectbox(
            "Recurrence",
            ["daily", "weekdays", "weekly"],
            format_func=lambda value: {
                "daily": "Every day",
                "weekdays": "Every Monday–Friday",
                "weekly": "Every week on a selected day",
            }[value],
            key="atd_recurrence",
        )

        if recurrence_type == "weekly":
            weekday = st.selectbox(
                "Day of the week",
                list(range(7)),
                format_func=lambda i: WEEKDAY_NAMES[i],
                index=target_date.weekday(),
                key="atd_weekday",
            )

        start_date = st.date_input(
            "Start date", value=target_date if start_time else date.today(), key="atd_start_date",
        )
        has_end_date = st.checkbox("Set an end date", value=False, key="atd_has_end_date")

        if has_end_date:
            if "atd_end_date" in st.session_state and st.session_state["atd_end_date"] < start_date:
                st.session_state["atd_end_date"] = start_date

            end_date = st.date_input("End date", value=start_date, min_value=start_date, key="atd_end_date")

    add_is_fixed = st.checkbox(
        "🔒 Fixed Activity (e.g. appointment, class, meeting)",
        value=False,
        help="Fixed activities cannot be automatically moved by the AI planner.",
        key="atd_is_fixed",
    )

    active_goals_list = list_goals(active_only=True)
    add_goal_options = [None] + [g.id for g in active_goals_list]
    add_goal_labels = {None: "None (no goal)"}
    for g in active_goals_list:
        add_goal_labels[g.id] = f"{g.title} ({g.category or 'General'})"

    add_selected_goal = st.selectbox(
        "Associate with a goal (optional)",
        add_goal_options,
        format_func=lambda gid: add_goal_labels.get(gid, str(gid)),
        key="atd_goal",
    )

    has_preferred_time = st.checkbox("Set a preferred time", value=start_time is not None, key="atd_has_time")

    initial_dur = min(1440, max(1, int(duration))) if duration else 30
    if "atd_duration" not in st.session_state:
        st.session_state["atd_duration"] = initial_dur

    default_start_t = datetime.strptime(start_time, "%H:%M").time() if start_time else time(9, 0)
    if "atd_time" not in st.session_state:
        st.session_state["atd_time"] = default_start_t

    if "atd_end_time" not in st.session_state:
        st.session_state["atd_end_time"] = sync_end_time(
            st.session_state["atd_time"],
            st.session_state["atd_duration"],
        )

    def _on_atd_start_or_dur_change():
        s = st.session_state.get("atd_time", time(9, 0))
        d = st.session_state.get("atd_duration", 30)
        st.session_state["atd_end_time"] = sync_end_time(s, d)

    def _on_atd_end_change():
        s = st.session_state.get("atd_time", time(9, 0))
        e = st.session_state.get("atd_end_time", time(9, 30))
        st.session_state["atd_duration"] = sync_duration(s, e)

    add_earliest = None
    add_latest = None
    if not add_is_fixed:
        add_has_window = st.checkbox("Set earliest start and latest end window", value=False, key="atd_has_window")
        if add_has_window:
            c1_win, c2_win = st.columns(2)
            w_e = c1_win.time_input("Earliest start time", value=time(8, 0), key="atd_earliest")
            w_l = c2_win.time_input("Latest end time", value=time(18, 0), key="atd_latest")
            add_earliest = w_e.strftime("%H:%M")
            add_latest = w_l.strftime("%H:%M")

    title = st.text_input("Task title", placeholder="e.g. Complete AWS certification module", key="atd_title")

    priority_col, duration_col = st.columns(2)
    priority = priority_col.selectbox("Priority", ["low", "medium", "high"], index=1, format_func=str.capitalize, key="atd_priority")
    duration_minutes = duration_col.number_input(
        "Duration (minutes)", min_value=1, max_value=1440,
        step=5, key="atd_duration",
        on_change=_on_atd_start_or_dur_change,
    )

    category_col, prod_col = st.columns([3, 2], vertical_alignment="bottom")
    category = category_col.selectbox("Category", STANDARD_CATEGORIES, index=0, key="atd_category")
    is_productive = prod_col.checkbox(
        "Counts as productive",
        value=default_is_productive(category),
        key=f"atd_prod_{category}",
        help="Whether this activity counts toward your daily productive time budget.",
    )

    preferred_time = None
    if has_preferred_time:
        if "atd_end_time" not in st.session_state:
            st.session_state["atd_end_time"] = sync_end_time(
                st.session_state["atd_time"],
                st.session_state["atd_duration"],
            )
        c_st, c_et = st.columns(2)
        st_val = c_st.time_input("Start time", key="atd_time", on_change=_on_atd_start_or_dur_change)
        et_val = c_et.time_input("End time", key="atd_end_time", on_change=_on_atd_end_change)
        preferred_time = st_val

    # Warn (without blocking) when the slot collides with something.
    if preferred_time is not None:
        check_date = due_date if task_type == "one_time" else start_date
        if task_type == "recurring" and check_date is not None:
            rule_days = {"daily": range(7), "weekdays": range(5), "weekly": [weekday]}[recurrence_type]
            for _ in range(7):
                if check_date.weekday() in rule_days:
                    break
                check_date += timedelta(days=1)
        if check_date is not None and not (end_date and check_date > end_date):
            slot_conflicts = find_slot_conflicts(check_date, preferred_time.strftime("%H:%M"), int(duration_minutes))
            if slot_conflicts:
                st.warning(
                    f"**Possible scheduling conflicts on {check_date:%a, %b %d}**\n\n"
                    + "\n".join(f"- {c}" for c in slot_conflicts)
                    + "\n\nYou can still add the task."
                )

    if st.button("Add task", type="primary", key="atd_submit", width="stretch"):
        if not title.strip():
            st.error("Please enter a task title.")
            return
        try:
            task = TaskCreate(
                title=title.strip(),
                category=category,
                priority=priority,
                estimated_minutes=int(duration_minutes),
                task_type=task_type,
                recurrence_rule=recurrence_type if task_type == "recurring" else "none",
                recurrence_weekday=weekday if task_type == "recurring" and recurrence_type == "weekly" else None,
                preferred_time=preferred_time.strftime("%H:%M") if preferred_time is not None else None,
                start_date=start_date.isoformat() if task_type == "recurring" and start_date is not None else (due_date.isoformat() if task_type == "one_time" and due_date is not None else None),
                end_date=end_date.isoformat() if task_type == "recurring" and has_end_date and end_date is not None else None,
                is_fixed=add_is_fixed,
                earliest_start_time=add_earliest,
                latest_end_time=add_latest,
                goal_id=add_selected_goal,
                is_productive=is_productive,
            )

            create_task(task)

            if task_type == "recurring":
                generation_start = start_date
                generation_end = end_date if end_date is not None else date.today()
                if generation_end >= generation_start:
                    generate_occurrences(generation_start, generation_end)
            else:
                generate_occurrences(due_date, due_date)

        except ValueError as exc:
            st.error(str(exc))
        else:
            if task_type == "one_time":
                st.session_state["task_created"] = f"Task created for {due_date:%A, %B %d, %Y}."
            else:
                st.session_state["task_created"] = "Task created."
            st.rerun()
