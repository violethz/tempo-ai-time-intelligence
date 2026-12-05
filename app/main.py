"""Tempo - Personal AI Time Manager

Run with:
    python -m streamlit run app/main.py
"""

import pandas as pd
import streamlit as st
import sys
from datetime import date, datetime, time, timedelta
from typing import Any
from zoneinfo import available_timezones

# Silence harmless Windows Proactor connection-reset noise on client browser refresh/close
if sys.platform.startswith("win"):
    try:
        import asyncio.proactor_events

        _orig_call_connection_lost = asyncio.proactor_events._ProactorBasePipeTransport._call_connection_lost

        def _silenced_call_connection_lost(self, exc):
            try:
                _orig_call_connection_lost(self, exc)
            except (ConnectionResetError, OSError):
                pass

        asyncio.proactor_events._ProactorBasePipeTransport._call_connection_lost = _silenced_call_connection_lost
    except Exception:
        pass

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

from app.add_task_form import render_add_task_form
from app.analytics_ui import render_personal_analytics_page
from app.database import get_connection, initialize_database
from app.goals import (
    archive_goal,
    create_goal,
    delete_goal,
    get_goal,
    list_goals,
    update_goal,
)
from app.history import (
    complete_occurrence,
    record_unplanned_activity,
    reopen_occurrence,
    skip_occurrence,
    update_occurrence_history,
)
from app.models import (
    DEFAULT_NON_PRODUCTIVE_CATEGORIES,
    STANDARD_CATEGORIES,
    VALID_ROLES,
    AvailabilityWindow,
    DailyReflection,
    GoalCreate,
    PlanningPreferences,
    TaskCreate,
    UserProfile,
    default_is_productive,
)
from app.optimizer import (
    OptimizationConfig,
    OptimizationResult,
    optimize_daily_schedule,
    validate_proposals_against_current_db,
)
from app.profiles import (
    calculate_sleep_and_waking_minutes,
    get_availability_windows,
    get_preferences,
    get_profile,
    save_availability_windows,
    save_preferences,
    save_profile,
)
from app.recurrence import generate_occurrences, get_occurrences
from app.routines import (
    KIND_LABELS,
    REPEAT_LABELS,
    WEEKDAY_SHORT,
    RoutineActivity,
    RoutineRequest,
    apply_routine,
    build_application_plan,
    delete_my_template,
    get_applied_routine,
    get_current_routine_tasks,
    list_applied_routines,
    list_templates,
    pause_routine,
    remove_routine,
    rename_applied_routine,
    resume_due_routines,
    resume_routine,
    save_my_template,
    undo_apply,
    update_routine_activity,
)
from app.scheduling import (
    ScheduleProposal,
    apply_proposals,
    compute_daily_metrics,
    detect_conflicts,
    reschedule_occurrence,
)
from app.tasks import (
    archive_task,
    create_task,
    delete_occurrence,
    delete_task,
    get_task,
    sync_duration,
    sync_end_time,
    update_task,
)
from app.timeline import (
    compute_day_time_accounting,
    compute_integrated_daily_timeline,
    delete_daily_routine_override,
    format_duration_display,
    find_current_item_index,
    find_slot_conflicts,
    get_daily_schedule_view_items,
    now_in_timezone,
    render_preferences_summary_bar,
    render_routine_card,
    resolve_timezone,
    save_daily_routine_override,
    update_future_routine_preference,
)
from app.wellbeing import (
    add_wellbeing_item,
    delete_wellbeing_item,
    get_daily_checklist,
    get_reflection,
    get_weekly_wellbeing_summary,
    list_wellbeing_items,
    save_daily_checklist,
    save_reflection,
    update_wellbeing_item,
)
from app.workload import build_planning_context, check_workload_overload

st.set_page_config(page_title="Tempo - Personal AI Time Manager", layout="wide")

# Ensure database tables and incremental migrations are up to date
initialize_database()
# Resume paused routines whose user-chosen resume date has arrived
resume_due_routines()

st.title("Tempo")
st.caption("Your personal AI time manager")

WEEKDAY_NAMES = [
    "Monday", "Tuesday", "Wednesday", "Thursday",
    "Friday", "Saturday", "Sunday",
]

# ---------------------------------------------------------------------------
# Navigation
# ---------------------------------------------------------------------------
nav_options = [
    "📅 Daily Schedule",
    "📊 Personal Analytics",
    "⚙️ Planning Preferences",
    "📚 Routine Templates",
    "🧠 Smart Planner",
    "✨ AI Planner",
]
default_nav_idx = 0
if "nav_selection_override" in st.session_state:
    override_val = st.session_state.pop("nav_selection_override")
    if override_val in nav_options:
        default_nav_idx = nav_options.index(override_val)

nav_selection = st.sidebar.radio(
    "Navigation",
    nav_options,
    index=default_nav_idx,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def format_time_range(start, end):
    """Return 'HH:MM–HH:MM' or just 'HH:MM' if no end, or '' if neither."""
    if not start:
        return ""
    start_str = str(start)[:5]
    if end:
        return f"{start_str}–{str(end)[:5]}"
    return start_str


def format_hm(minutes: int) -> str:
    """Format minutes into compact 'Xh Ym', 'Xh', or 'Ym' string."""
    if minutes <= 0:
        return "0m"
    h = minutes // 60
    m = minutes % 60
    if h > 0 and m > 0:
        return f"{h}h {m}m"
    elif h > 0:
        return f"{h}h"
    return f"{m}m"


def get_field(row, key, default=None):
    """Read an optional field from an occurrence row, tolerating its absence."""
    try:
        value = row[key]
    except (KeyError, IndexError, TypeError):
        return default
    return default if value is None else value


def run_status_action(action, occurrence_id):
    """Complete or skip one occurrence, then refresh the dashboard."""
    try:
        action(occurrence_id)
    except ValueError as exc:
        st.error(str(exc))
    else:
        st.rerun()


def set_save_confirmation(section_key: str, message: str) -> None:
    """Record a save confirmation message for a specific section in session state."""
    st.session_state["save_confirmation"] = {
        "section": section_key,
        "message": message,
    }


def render_save_confirmation(section_key: str) -> None:
    """Render the save confirmation immediately below the button if active for this section, then clear it."""
    conf = st.session_state.get("save_confirmation")
    if conf and conf.get("section") == section_key:
        st.success(conf["message"])
        del st.session_state["save_confirmation"]


# ===========================================================================
# DAILY REFLECTION & DAILY WELLBEING (Step 10F)
# Personal data: stored locally only, never added to the AI planning context.
# ===========================================================================
MOOD_LABELS = {
    1: "😞 Very low", 2: "😞 Very low",
    3: "🙁 Low", 4: "🙁 Low",
    5: "😐 Okay", 6: "😐 Okay",
    7: "🙂 Good", 8: "🙂 Good",
    9: "😄 Very good", 10: "😄 Very good",
}


def render_daily_reflection(target_date: date) -> None:
    """Compact, editable reflection for one date. Only mood is required."""
    existing = get_reflection(target_date)
    k = target_date.isoformat()

    with st.container(border=True):
        st.markdown("#### 🌙 Daily Reflection")
        st.caption("Take a moment to reflect on your day.")

        mood = st.slider(
            "How did you feel today?",
            min_value=1, max_value=10,
            value=existing.mood if existing else 5,
            key=f"refl_mood_{k}",
        )
        st.caption(f"{MOOD_LABELS[mood]} · {mood}/10")

        rate_energy = st.toggle(
            "Rate energy level",
            value=bool(existing and existing.energy is not None),
            key=f"refl_energy_on_{k}",
        )
        energy = None
        if rate_energy:
            energy = st.slider(
                "Energy level",
                min_value=1, max_value=10,
                value=(existing.energy if existing and existing.energy else 5),
                key=f"refl_energy_{k}",
            )

        went_well = st.text_area(
            "What went well today? (optional)",
            value=(existing.went_well or "") if existing else "",
            placeholder="Something I am happy about today...",
            height=80, key=f"refl_well_{k}",
        )
        improve = st.text_area(
            "What could I do differently tomorrow? (optional)",
            value=(existing.improve_tomorrow or "") if existing else "",
            placeholder="Something I would like to improve...",
            height=80, key=f"refl_improve_{k}",
        )
        notes = st.text_area(
            "Personal notes (optional)",
            value=(existing.notes or "") if existing else "",
            placeholder="Anything on your mind...",
            height=80, key=f"refl_notes_{k}",
        )

        if st.button("Save Reflection", type="primary", key=f"refl_save_{k}"):
            try:
                save_reflection(DailyReflection(
                    reflection_date=k,
                    mood=int(mood),
                    energy=int(energy) if energy is not None else None,
                    went_well=went_well,
                    improve_tomorrow=improve,
                    notes=notes,
                ))
                set_save_confirmation("reflection", "Daily reflection saved successfully.")
                st.rerun()
            except ValueError as e:
                st.error(str(e))

        render_save_confirmation("reflection")
        if existing:
            st.caption(f"Last saved {existing.updated_at[:16].replace('T', ' ')} · stored locally only.")
        else:
            st.caption("No reflection recorded for this day yet · stored locally only.")


def _save_wellbeing_checklist(day_iso: str, item_ids: list[int]) -> None:
    """on_change callback: record the whole day's checklist so unchecked items are explicit."""
    save_daily_checklist(day_iso, {
        item_id: bool(st.session_state.get(f"wb_{day_iso}_{item_id}", False))
        for item_id in item_ids
    })


def render_daily_wellbeing(target_date: date) -> None:
    """Compact Daily Wellbeing checklist for one date; each toggle is saved immediately."""
    checklist = get_daily_checklist(target_date)
    k = checklist["date"]
    items = checklist["items"]

    with st.container(border=True):
        st.markdown("#### 🌿 Daily Wellbeing")
        st.caption("Small things that make life better.")

        if not items:
            st.info("No checklist items yet. Add some in Planning Preferences → 🌿 Wellbeing.")
            return

        done, total = checklist["checked_count"], checklist["total"]
        h_left, h_right = st.columns(2)
        h_left.markdown(f"**{done} / {total}**")
        if checklist["recorded"]:
            status = "Completed today" if target_date == date.today() else "Completed this day"
        else:
            status = "Not recorded yet"
        h_right.markdown(
            f"<div style='text-align:right;color:#9ca3af;font-size:0.85rem;'>{status}</div>",
            unsafe_allow_html=True,
        )
        st.progress(done / total if total else 0.0)

        item_ids = [i["item_id"] for i in items]
        for item in items:
            label = f"~~{item['label']}~~" if item["is_checked"] else item["label"]
            if not item["is_active"]:
                label += " *(removed item)*"
            st.checkbox(
                label,
                value=bool(item["is_checked"]),
                key=f"wb_{k}_{item['item_id']}",
                on_change=_save_wellbeing_checklist,
                args=(k, item_ids),
            )

        st.caption("You don't need to complete every item. Notice what you did to take care of yourself today.")

        week = get_weekly_wellbeing_summary(target_date)
        week_start = date.fromisoformat(week["start_date"])
        week_end = date.fromisoformat(week["end_date"])
        parts = [f"Checklist recorded {week['checklist_days']}/7 days"]
        if week["average_mood"] is not None:
            parts.append(f"avg mood {week['average_mood']:.1f}/10")
        if week["average_energy"] is not None:
            parts.append(f"avg energy {week['average_energy']:.1f}/10")
        st.caption(f"This week ({week_start:%b %d} – {week_end:%b %d}): " + " · ".join(parts))


# ===========================================================================
# PAGE 1: DAILY SCHEDULE
# ===========================================================================
if nav_selection == "📅 Daily Schedule":
    # 1. Flash notifications
    if st.session_state.pop("task_updated", False):
        st.success("Task updated successfully.")
    if st.session_state.pop("task_deleted", False):
        st.success("Task permanently deleted.")
    if st.session_state.pop("task_archived", False):
        st.success("Task archived successfully.")
    if st.session_state.pop("occurrence_rescheduled", False):
        st.success("Occurrence rescheduled successfully.")
    if "task_completed_msg" in st.session_state:
        st.success(st.session_state.pop("task_completed_msg"))
    if "history_updated_msg" in st.session_state:
        st.success(st.session_state.pop("history_updated_msg"))
    if "unplanned_logged_msg" in st.session_state:
        st.success(st.session_state.pop("unplanned_logged_msg"))
    if "task_created" in st.session_state:
        created_message = st.session_state.pop("task_created")
        st.success(created_message if isinstance(created_message, str) else "Task created.")

    # 2. Date selection & Preferences
    prefs = get_preferences()
    profile = get_profile()
    if "selected_date" not in st.session_state:
        st.session_state["selected_date"] = date.today()
    selected_date = st.session_state["selected_date"]

    generate_occurrences(selected_date, selected_date)
    occurrences = [dict(o) for o in get_occurrences(selected_date)]

    # Preserve backend analytics calculations (Requirement 3)
    metrics = compute_daily_metrics(selected_date)
    timeline_data = compute_integrated_daily_timeline(selected_date, occurrences, prefs=prefs)

    # 3. Date header & compact waking window (Requirements 1 & 4)
    wake_str = prefs.wake_up_time or "08:00"
    bed_str = prefs.bedtime or "22:00"
    col_d_left, col_d_right = st.columns([5, 1.8], vertical_alignment="top")
    with col_d_left:
        st.markdown(f"<h3 style='margin: 0 0 6px 0; font-weight: 700; font-size: 1.5rem;'>{selected_date:%A, %B %d, %Y}</h3>", unsafe_allow_html=True)
        with st.container(horizontal=True):
            if st.button("‹", key="btn_prev_day", help="Previous day"):
                st.session_state["selected_date"] = selected_date - timedelta(days=1)
                st.session_state["selected_date_picker"] = st.session_state["selected_date"]
                st.rerun()
            if st.button("Today", key="btn_today", help="Today"):
                st.session_state["selected_date"] = date.today()
                st.session_state["selected_date_picker"] = st.session_state["selected_date"]
                st.rerun()
            if st.button("›", key="btn_next_day", help="Next day"):
                st.session_state["selected_date"] = selected_date + timedelta(days=1)
                st.session_state["selected_date_picker"] = st.session_state["selected_date"]
                st.rerun()
        st.caption(f"☼ {wake_str} — {bed_str} · Waking hours")
    with col_d_right:
        def _on_cal_change():
            st.session_state["selected_date"] = st.session_state["selected_date_picker"]

        if "selected_date_picker" not in st.session_state or st.session_state["selected_date_picker"] != selected_date:
            st.session_state["selected_date_picker"] = selected_date

        st.date_input(
            "Select date",
            key="selected_date_picker",
            on_change=_on_cal_change,
            label_visibility="collapsed",
        )

    # 4. Task progress bar (Green - Requirement 1 & 9)
    total_tasks = len(occurrences)
    completed_tasks = sum(1 for o in occurrences if o.get("status") == "completed")
    if total_tasks > 0:
        task_pct = (completed_tasks / total_tasks) * 100
        task_progress_text = f"{completed_tasks} of {total_tasks} completed ({task_pct:.0f}%)"
    else:
        task_pct = 0.0
        task_progress_text = "0 of 0 completed (0%)"

    st.html(f"""
    <div style="margin-top: 14px; margin-bottom: 12px;">
        <div style="display: flex; justify-content: space-between; align-items: baseline; margin-bottom: 6px;">
            <span style="font-weight: 600; font-size: 0.95rem;">Task progress</span>
            <span style="font-size: 0.85rem; color: #9ca3af; font-variant-numeric: tabular-nums;">{task_progress_text}</span>
        </div>
        <div style="width: 100%; height: 7px; background-color: rgba(150, 150, 150, 0.2); border-radius: 4px; overflow: hidden;">
            <div style="width: {min(100.0, max(0.0, task_pct))}%; height: 100%; background-color: #10b981; border-radius: 4px; transition: width 0.3s ease;"></div>
        </div>
    </div>
    """)

    # 5. Planned productive time bar (Blue - Requirement 2 & 9)
    scheduled_productive = timeline_data["metrics"].get("scheduled_productive_minutes", 0)
    daily_limit = prefs.max_productive_minutes_per_day or 480
    if daily_limit > 0:
        prod_pct = (scheduled_productive / daily_limit) * 100
    else:
        prod_pct = 0.0

    prod_text = f"{format_hm(scheduled_productive)} / {format_hm(daily_limit)} ({prod_pct:.0f}%)"
    rem_budget = daily_limit - scheduled_productive
    if rem_budget > 0:
        if rem_budget < 60:
            rem_caption = f"{rem_budget} min of productive time budget remaining"
        else:
            rem_caption = f"{format_hm(rem_budget)} of productive time budget remaining"
    elif rem_budget == 0:
        rem_caption = "Productive time budget fully utilized (0 min remaining)"
    else:
        rem_caption = f"⚠️ Over productive time budget by {format_hm(abs(rem_budget))}"

    st.html(f"""
    <div style="margin-bottom: 14px;">
        <div style="display: flex; justify-content: space-between; align-items: baseline; margin-bottom: 6px;">
            <span style="font-weight: 600; font-size: 0.95rem;">Planned productive time</span>
            <span style="font-size: 0.85rem; color: #9ca3af; font-variant-numeric: tabular-nums;">{prod_text}</span>
        </div>
        <div style="width: 100%; height: 7px; background-color: rgba(150, 150, 150, 0.2); border-radius: 4px; overflow: hidden;">
            <div style="width: {min(100.0, max(0.0, prod_pct))}%; height: 100%; background-color: #3b82f6; border-radius: 4px; transition: width 0.3s ease;"></div>
        </div>
        <div style="font-size: 0.8rem; color: #9ca3af; margin-top: 5px;">
            {rem_caption}
        </div>
    </div>
    """)

    # 6. Compact Status Row: Conflicts + Unscheduled tasks (Requirement 5)
    conflicts = detect_conflicts(selected_date)
    pref_conflicts = timeline_data.get("preference_conflicts", [])
    total_conflicts = len(conflicts) + len(pref_conflicts)
    unscheduled = [dict(o) if not isinstance(o, dict) else o for o in occurrences if not o.get("start_time")]
    unsched_count = len(unscheduled)

    if total_conflicts == 0:
        conflict_html = """
        <span style="display: inline-flex; align-items: center; gap: 6px; color: #10b981; font-size: 0.88rem; font-weight: 500;">
            <span style="display: inline-flex; align-items: center; justify-content: center; width: 14px; height: 14px; border-radius: 50%; border: 1.5px solid #10b981; font-size: 9px; line-height: 1; font-weight: 700;">✓</span>
            No scheduling conflicts
        </span>
        """
    else:
        conflict_html = f"""
        <span style="display: inline-flex; align-items: center; gap: 6px; color: #f59e0b; font-size: 0.88rem; font-weight: 600;">
            ⚠️ {total_conflicts} scheduling conflict{'s' if total_conflicts > 1 else ''}
        </span>
        """

    unscheduled_html = f"""
    <span style="display: inline-flex; align-items: center; gap: 6px; color: #9ca3af; font-size: 0.88rem;">
        <span style="font-size: 1.1rem; line-height: 1; color: #9ca3af;">⁝≡</span>
        {unsched_count} unscheduled task{'s' if unsched_count != 1 else ''}
    </span>
    """

    st.html(f"""
    <div style="display: flex; justify-content: space-between; align-items: center; padding: 4px 0 10px 0;">
        <div>{conflict_html}</div>
        <div>{unscheduled_html}</div>
    </div>
    """)

    if total_conflicts > 0:
        with st.expander(f"⚠️ View Scheduling Conflict Details ({total_conflicts})", expanded=False):
            for a, b in conflicts:
                st.write(f"- **{a['title']}** ({a['start_time']}–{a['end_time']}) overlaps with **{b['title']}** ({b['start_time']}–{b['end_time']})")
            for pc in pref_conflicts:
                st.write(f"- {pc}")

    st.divider()

    # -----------------------------------------------------------------------
    # Dialogs
    # -----------------------------------------------------------------------

    @st.dialog("Edit task")
    def edit_task_dialog(task_id, occurrence_id=None):
        """Open a dialog to edit a task's properties."""
        task = get_task(task_id)
        if task is None:
            st.error("Task not found.")
            return

        st.caption(f"Editing: {task.title}")

        new_title = st.text_input("Title", value=task.title)
        new_description = st.text_area(
            "Description",
            value=task.description or "",
            help="Optional description for this task.",
        )
        cat_options = list(STANDARD_CATEGORIES)
        if task.category and task.category not in cat_options:
            cat_options.append(task.category)
        cur_cat_idx = cat_options.index(task.category) if task.category in cat_options else 0

        c_cat, c_prod = st.columns([3, 2], vertical_alignment="bottom")
        new_category = c_cat.selectbox(
            "Category",
            cat_options,
            index=cur_cat_idx,
            key=f"edit_cat_{task_id}",
        )
        init_prod = task.is_productive if task.is_productive is not None else default_is_productive(new_category)
        new_is_prod = c_prod.checkbox(
            "Counts as productive",
            value=init_prod,
            key=f"edit_prod_{task_id}",
            help="Whether this activity counts toward your daily productive time budget.",
        )

        priority_options = ["low", "medium", "high"]
        new_priority = st.selectbox(
            "Priority",
            priority_options,
            index=priority_options.index(task.priority),
            format_func=str.capitalize,
        )

        k_dur = f"edit_dur_{task_id}"
        k_start = f"edit_pref_time_{task_id}"
        k_end = f"edit_end_time_{task_id}"
        k_has_pref = f"edit_has_pref_{task_id}"

        cur_dur = int(task.estimated_minutes or 30)
        cur_start = time(9, 0)
        has_time_val = task.preferred_time is not None

        if occurrence_id:
            conn_occ = get_connection()
            try:
                occ_row = conn_occ.execute(
                    "SELECT start_time, end_time, status FROM task_occurrences WHERE id = ?",
                    (occurrence_id,),
                ).fetchone()
                if occ_row and occ_row["start_time"]:
                    parts = occ_row["start_time"].split(":")
                    cur_start = time(int(parts[0]), int(parts[1]))
                    has_time_val = True
                    if occ_row["end_time"]:
                        sm = int(parts[0]) * 60 + int(parts[1])
                        em_parts = occ_row["end_time"].split(":")
                        em = int(em_parts[0]) * 60 + int(em_parts[1])
                        cur_dur = (em - sm) if em >= sm else (1440 - sm + em)
            finally:
                conn_occ.close()
        elif task.preferred_time:
            parts = task.preferred_time.split(":")
            cur_start = time(int(parts[0]), int(parts[1]))

        if k_dur not in st.session_state:
            st.session_state[k_dur] = cur_dur
        if k_start not in st.session_state:
            st.session_state[k_start] = cur_start

        if k_end not in st.session_state:
            st.session_state[k_end] = sync_end_time(
                st.session_state[k_start],
                st.session_state[k_dur],
            )

        def _on_edit_start_or_dur_change():
            s = st.session_state.get(k_start, time(9, 0))
            d = st.session_state.get(k_dur, 30)
            st.session_state[k_end] = sync_end_time(s, d)

        def _on_edit_end_change():
            s = st.session_state.get(k_start, time(9, 0))
            e = st.session_state.get(k_end, time(9, 30))
            st.session_state[k_dur] = sync_duration(s, e)

        new_estimated_minutes = st.number_input(
            "Duration (minutes)",
            min_value=1,
            max_value=1440,
            step=5,
            key=k_dur,
            on_change=_on_edit_start_or_dur_change,
        )

        # Fixed vs Flexible scheduling (Ex04)
        new_is_fixed = st.checkbox(
            "🔒 Fixed Activity (e.g. appointment, meeting, class)",
            value=bool(task.is_fixed),
            help="Fixed activities cannot be automatically moved by the AI planner.",
        )

        # Goal association (Ex03)
        active_goals = list_goals(active_only=True)
        goal_options = [None] + [g.id for g in active_goals]
        goal_labels = {None: "None (no goal)"}
        for g in active_goals:
            goal_labels[g.id] = f"{g.title} ({g.category or 'General'})"

        cur_goal_idx = goal_options.index(task.goal_id) if task.goal_id in goal_options else 0
        new_goal_id = st.selectbox(
            "Associated goal",
            goal_options,
            index=cur_goal_idx,
            format_func=lambda gid: goal_labels.get(gid, str(gid)),
        )

        has_preferred_time = st.checkbox(
            "Set a preferred time",
            value=has_time_val,
            key=k_has_pref,
        )
        new_preferred_time = None
        if has_preferred_time:
            if k_end not in st.session_state:
                st.session_state[k_end] = sync_end_time(
                    st.session_state[k_start],
                    st.session_state[k_dur],
                )
            c_st, c_et = st.columns(2)
            st_val = c_st.time_input(
                "Start time",
                key=k_start,
                on_change=_on_edit_start_or_dur_change,
            )
            et_val = c_et.time_input(
                "End time",
                key=k_end,
                on_change=_on_edit_end_change,
            )
            new_preferred_time = st_val

        # Earliest start & latest end for flexible tasks
        new_earliest = None
        new_latest = None
        if not new_is_fixed:
            has_flex_window = st.checkbox(
                "Set flexible scheduling window (earliest start / latest end)",
                value=bool(task.earliest_start_time or task.latest_end_time),
            )
            if has_flex_window:
                e_default = time(8, 0)
                if task.earliest_start_time:
                    p = task.earliest_start_time.split(":")
                    e_default = time(int(p[0]), int(p[1]))
                l_default = time(18, 0)
                if task.latest_end_time:
                    p = task.latest_end_time.split(":")
                    l_default = time(int(p[0]), int(p[1]))

                c_e, c_l = st.columns(2)
                e_val = c_e.time_input("Earliest start", value=e_default)
                l_val = c_l.time_input("Latest end", value=l_default)
                new_earliest = e_val.strftime("%H:%M")
                new_latest = l_val.strftime("%H:%M")

        # Recurrence fields (only for recurring tasks)
        new_recurrence_rule = task.recurrence_rule
        new_recurrence_weekday = task.recurrence_weekday
        new_start_date = None
        new_end_date = None

        if task.task_type == "recurring":
            recurrence_options = ["daily", "weekdays", "weekly"]
            new_recurrence_rule = st.selectbox(
                "Recurrence",
                recurrence_options,
                index=recurrence_options.index(task.recurrence_rule)
                if task.recurrence_rule in recurrence_options
                else 0,
                format_func=lambda value: {
                    "daily": "Every day",
                    "weekdays": "Every Monday–Friday",
                    "weekly": "Every week on a selected day",
                }[value],
                key=f"edit_recurrence_{task_id}",
            )

            if new_recurrence_rule == "weekly":
                new_recurrence_weekday = st.selectbox(
                    "Day of the week",
                    list(range(7)),
                    index=task.recurrence_weekday
                    if task.recurrence_weekday is not None
                    else 0,
                    format_func=lambda i: WEEKDAY_NAMES[i],
                    key=f"edit_weekday_{task_id}",
                )
            else:
                new_recurrence_weekday = None

            current_start = (
                date.fromisoformat(task.start_date)
                if task.start_date
                else date.today()
            )
            new_start_date = st.date_input(
                "Start date",
                value=current_start,
                key=f"edit_start_date_{task_id}",
            )

            has_end = st.checkbox(
                "Set an end date",
                value=task.end_date is not None,
                key=f"edit_has_end_{task_id}",
            )
            if has_end:
                current_end = (
                    date.fromisoformat(task.end_date)
                    if task.end_date
                    else new_start_date
                )
                if current_end < new_start_date:
                    current_end = new_start_date
                new_end_date = st.date_input(
                    "End date",
                    value=current_end,
                    min_value=new_start_date,
                    key=f"edit_end_date_{task_id}",
                )

        save_col, cancel_col = st.columns(2)

        if save_col.button("Save", type="primary", use_container_width=True, key=f"save_edit_task_{task_id}"):
            changes = {}

            if new_title.strip() != task.title:
                if not new_title.strip():
                    st.error("Title cannot be empty.")
                    return
                changes["title"] = new_title.strip()

            desc_value = new_description.strip() or None
            if desc_value != task.description:
                changes["description"] = desc_value

            cat_value = new_category.strip() or None
            if cat_value != task.category:
                changes["category"] = cat_value
            if new_is_prod != task.is_productive:
                changes["is_productive"] = new_is_prod

            if new_priority != task.priority:
                changes["priority"] = new_priority

            final_duration = int(st.session_state.get(k_dur, new_estimated_minutes))
            if final_duration != task.estimated_minutes:
                changes["estimated_minutes"] = final_duration

            pref_time_str = (
                new_preferred_time.strftime("%H:%M")
                if has_preferred_time and new_preferred_time is not None
                else None
            )
            if pref_time_str != task.preferred_time:
                changes["preferred_time"] = pref_time_str

            if new_is_fixed != bool(task.is_fixed):
                changes["is_fixed"] = new_is_fixed

            if new_earliest != task.earliest_start_time:
                changes["earliest_start_time"] = new_earliest
            if new_latest != task.latest_end_time:
                changes["latest_end_time"] = new_latest

            if new_goal_id != task.goal_id:
                changes["goal_id"] = new_goal_id

            if task.task_type == "recurring":
                if new_recurrence_rule != task.recurrence_rule:
                    changes["recurrence_rule"] = new_recurrence_rule

                if new_recurrence_weekday != task.recurrence_weekday:
                    changes["recurrence_weekday"] = new_recurrence_weekday

                start_str = new_start_date.isoformat() if new_start_date else None
                if start_str != task.start_date:
                    changes["start_date"] = start_str

                end_str = new_end_date.isoformat() if new_end_date else None
                if end_str != task.end_date:
                    changes["end_date"] = end_str

            occ_changed = False
            new_st = pref_time_str
            new_et = sync_end_time(new_preferred_time, final_duration).strftime("%H:%M") if new_preferred_time else None

            if occurrence_id:
                conn_chk = get_connection()
                try:
                    occ_row = conn_chk.execute(
                        "SELECT start_time, end_time, is_fixed FROM task_occurrences WHERE id = ?",
                        (occurrence_id,),
                    ).fetchone()
                    if occ_row:
                        if occ_row["start_time"] != new_st or occ_row["end_time"] != new_et or bool(occ_row["is_fixed"]) != new_is_fixed:
                            occ_changed = True
                finally:
                    conn_chk.close()

            if not changes and not occ_changed:
                st.info("No changes detected.")
                return

            try:
                if changes:
                    update_task(task_id, changes)
                if occurrence_id:
                    conn_up = get_connection()
                    try:
                        with conn_up:
                            conn_up.execute(
                                """
                                UPDATE task_occurrences
                                SET start_time = ?,
                                    end_time = ?,
                                    is_fixed = ?
                                WHERE id = ?
                                """,
                                (new_st, new_et, 1 if new_is_fixed else 0, occurrence_id),
                            )
                            conn_up.execute(
                                """
                                UPDATE task_history
                                SET actual_minutes = CASE WHEN duration_source = 'estimated' THEN ? ELSE actual_minutes END,
                                    actual_start = CASE WHEN duration_source = 'estimated' AND actual_start IS NOT NULL AND ? IS NOT NULL THEN ? ELSE actual_start END,
                                    actual_end = CASE WHEN duration_source = 'estimated' AND actual_end IS NOT NULL AND ? IS NOT NULL THEN ? ELSE actual_end END
                                WHERE occurrence_id = ?
                                """,
                                (final_duration, new_st, new_st, new_et, new_et, occurrence_id),
                            )
                    finally:
                        conn_up.close()
            except ValueError as exc:
                st.error(str(exc))
            else:
                for k in (k_dur, k_start, k_end, k_has_pref):
                    st.session_state.pop(k, None)
                st.session_state["task_updated"] = True
                st.rerun()

        if cancel_col.button("Cancel", use_container_width=True):
            for k in (k_dur, k_start, k_end, k_has_pref):
                st.session_state.pop(k, None)
            st.rerun()


    @st.dialog("Reschedule occurrence")
    def reschedule_occurrence_dialog(occurrence_id, task_title, current_date,
                                      current_start, current_duration, current_is_fixed):
        """Allow the user to move a single occurrence to a new date/time."""
        st.caption(f"Rescheduling: {task_title}")
        st.info("Changes apply only to **this occurrence**.")

        default_date = date.fromisoformat(current_date) if current_date else date.today()
        new_date = st.date_input("Date", value=default_date, key=f"rs_date_{occurrence_id}")

        has_time = st.checkbox(
            "Set a start time",
            value=current_start is not None,
            key=f"rs_has_time_{occurrence_id}",
        )
        new_start = None
        if has_time:
            default_start = time(9, 0)
            if current_start:
                parts = str(current_start)[:5].split(":")
                default_start = time(int(parts[0]), int(parts[1]))
            new_start = st.time_input(
                "Start time",
                value=default_start,
                key=f"rs_start_{occurrence_id}",
            )

        new_duration = st.number_input(
            "Duration (minutes)",
            min_value=1,
            max_value=1440,
            value=current_duration or 30,
            step=5,
            key=f"rs_duration_{occurrence_id}",
        )

        new_is_fixed = st.checkbox(
            "Fixed occurrence",
            value=bool(current_is_fixed),
            key=f"rs_fixed_{occurrence_id}",
        )

        save_col, cancel_col = st.columns(2)
        if save_col.button("Save", type="primary", use_container_width=True, key=f"save_resched_{occurrence_id}"):
            try:
                reschedule_occurrence(
                    occurrence_id,
                    new_date=new_date.isoformat(),
                    new_start_time=new_start.strftime("%H:%M") if new_start else None,
                    new_duration_minutes=int(new_duration),
                    is_fixed=new_is_fixed,
                )
            except ValueError as exc:
                st.error(str(exc))
            else:
                st.session_state["occurrence_rescheduled"] = True
                st.rerun()

        if cancel_col.button("Cancel", use_container_width=True):
            st.rerun()


    @st.dialog("Complete activity with details")
    def complete_occurrence_dialog(occurrence_id, task_title, planned_minutes):
        st.caption(f"Activity: **{task_title}**")
        st.info("Record actual time spent and optional completion notes.")

        act_mins = st.number_input(
            "Actual duration (minutes)",
            min_value=0,
            max_value=1440,
            value=int(planned_minutes or 30),
            step=5,
            key=f"act_dur_{occurrence_id}",
        )
        c_ts, c_te = st.columns(2)
        act_s = c_ts.text_input("Actual start time (HH:MM, optional)", key=f"act_s_{occurrence_id}")
        act_e = c_te.text_input("Actual end time (HH:MM, optional)", key=f"act_e_{occurrence_id}")
        use_estimated = st.checkbox("Accept planned duration as estimated actual time", value=False, key=f"act_est_{occurrence_id}")
        notes = st.text_area("Notes (optional)", key=f"act_notes_{occurrence_id}")

        b_save, b_cancel = st.columns(2)
        if b_save.button("Complete activity", type="primary", use_container_width=True):
            try:
                complete_occurrence(
                    occurrence_id,
                    actual_minutes=int(act_mins) if not use_estimated else None,
                    notes=notes.strip() if notes else None,
                    actual_start=act_s.strip() if act_s else None,
                    actual_end=act_e.strip() if act_e else None,
                    duration_source="estimated" if use_estimated else "recorded",
                    accept_planned_as_estimated=use_estimated,
                )
            except ValueError as exc:
                st.error(str(exc))
            else:
                st.session_state["task_completed_msg"] = f"Activity '{task_title}' marked complete ({act_mins} min recorded)."
                st.rerun()

        if b_cancel.button("Cancel", use_container_width=True):
            st.rerun()


    @st.dialog("Skip activity")
    def skip_occurrence_dialog(occurrence_id, task_title):
        st.caption(f"Activity: **{task_title}**")
        st.info("Skipping preserves your scheduled plan without consuming time.")
        reason_choice = st.selectbox(
            "Skip reason (optional)",
            ["(None)", "Changed priorities", "Low energy", "Unexpected commitments", "Rescheduled", "Other"],
            key=f"skip_reason_sel_{occurrence_id}",
        )
        custom_reason = ""
        if reason_choice == "Other":
            custom_reason = st.text_input("Specify reason", key=f"skip_reason_custom_{occurrence_id}")

        final_reason = custom_reason.strip() if reason_choice == "Other" else (None if reason_choice == "(None)" else reason_choice)
        b_skip, b_cancel = st.columns(2)
        if b_skip.button("Confirm skip", type="primary", use_container_width=True):
            try:
                skip_occurrence(occurrence_id, reason=final_reason)
            except ValueError as exc:
                st.error(str(exc))
            else:
                st.session_state["task_completed_msg"] = f"Activity '{task_title}' skipped."
                st.rerun()
        if b_cancel.button("Cancel", use_container_width=True):
            st.rerun()


    @st.dialog("Edit completion history")
    def edit_history_dialog(occurrence_id, task_title, current_actual, current_notes):
        st.caption(f"Activity: **{task_title}**")
        st.info("Update actual duration or notes without altering completion status.")

        act_mins = st.number_input(
            "Actual duration (minutes)",
            min_value=0,
            max_value=1440,
            value=int(current_actual or 30),
            step=5,
            key=f"edit_hist_dur_{occurrence_id}",
        )
        notes = st.text_area("Notes", value=current_notes or "", key=f"edit_hist_notes_{occurrence_id}")

        b_save, b_cancel = st.columns(2)
        if b_save.button("Save changes", type="primary", use_container_width=True):
            try:
                update_occurrence_history(
                    occurrence_id,
                    actual_minutes=int(act_mins),
                    notes=notes.strip() if notes else None,
                )
            except ValueError as exc:
                st.error(str(exc))
            else:
                st.session_state["history_updated_msg"] = "Completion history updated."
                st.rerun()

        if b_cancel.button("Cancel", use_container_width=True):
            st.rerun()


    @st.dialog("Edit Routine")
    def edit_routine_dialog(
        target_date: str,
        routine_type: str,
        routine_key: str,
        routine_name: str,
        routine_icon: str,
        current_start: str,
        current_end: str,
        default_start: str,
        default_end: str,
        is_overridden: bool = False,
    ):
        st.caption("Daily Schedule · Edit Routine")
        st.subheader(f"{routine_icon} {routine_name}")

        c_s, c_e = st.columns(2)
        s_val = c_s.text_input("Start time", value=current_start or "", key=f"ert_s_{routine_key}")
        e_val = c_e.text_input("End time", value=current_end or "", key=f"ert_e_{routine_key}")

        st.caption(f"Default routine: {default_start}–{default_end}")

        st.markdown("**Apply changes to**")
        scope = st.radio(
            "Apply changes to",
            ["This date only", "This date and future dates"],
            index=0,
            label_visibility="collapsed",
            key=f"ert_scope_{routine_key}",
        )

        b_cols = st.columns([3, 2, 2] if is_overridden else [3, 2])
        if b_cols[0].button("Save changes", type="primary", use_container_width=True):
            try:
                s_t = s_val.strip()
                e_t = e_val.strip()
                datetime.strptime(s_t, "%H:%M")
                datetime.strptime(e_t, "%H:%M")
                sm = int(s_t[:2]) * 60 + int(s_t[3:5])
                em = int(e_t[:2]) * 60 + int(e_t[3:5])
                dur = (em - sm) if em >= sm else (1440 - sm + em)

                if scope == "This date only":
                    save_daily_routine_override(
                        target_date,
                        routine_type,
                        routine_key,
                        start_time=s_t,
                        end_time=e_t,
                        duration_minutes=dur,
                    )
                    st.session_state["task_completed_msg"] = f"Routine '{routine_name}' updated for {target_date}."
                else:
                    update_future_routine_preference(
                        routine_type,
                        routine_key,
                        start_time=s_t,
                        end_time=e_t,
                        duration_minutes=dur,
                    )
                    delete_daily_routine_override(target_date, routine_type, routine_key)
                    st.session_state["task_completed_msg"] = f"Routine '{routine_name}' updated for future dates."
                st.rerun()
            except ValueError:
                st.error("Times must be in valid HH:MM format (e.g. 13:00).")

        if is_overridden:
            if b_cols[1].button("Reset to default", use_container_width=True):
                delete_daily_routine_override(target_date, routine_type, routine_key)
                st.session_state["task_completed_msg"] = f"Routine '{routine_name}' reset to default for {target_date}."
                st.rerun()
            if b_cols[2].button("Cancel", use_container_width=True):
                st.rerun()
        else:
            if b_cols[1].button("Cancel", use_container_width=True):
                st.rerun()


    @st.dialog("Log unplanned activity")
    def log_unplanned_activity_dialog(target_date):
        st.caption(f"Date: **{target_date}**")
        st.info("Record an activity that occurred outside of your planned schedule.")

        title = st.text_input("Activity title", placeholder="e.g. Unexpected call, Extra drum practice", key="unplan_title")
        c_cat, c_prod = st.columns([3, 2], vertical_alignment="bottom")
        category = c_cat.selectbox("Category", STANDARD_CATEGORIES, index=0, key="unplan_cat")
        is_prod = c_prod.checkbox("Counts as productive", value=default_is_productive(category), key=f"unplan_prod_{category}")
        dur = st.number_input("Duration (minutes)", min_value=1, max_value=1440, value=30, step=5, key="unplan_dur")
        c_ts, c_te = st.columns(2)
        st_t = c_ts.text_input("Start time (HH:MM, optional)", key="unplan_st")
        et_t = c_te.text_input("End time (HH:MM, optional)", key="unplan_et")

        active_goals = list_goals(active_only=True)
        goal_opts = [None] + [g.id for g in active_goals]
        goal_labels = {None: "None (no goal)"}
        for g in active_goals:
            goal_labels[g.id] = f"{g.title} ({g.category or 'General'})"
        sel_goal = st.selectbox("Associated goal (optional)", goal_opts, format_func=lambda gid: goal_labels.get(gid, str(gid)), key="unplan_goal")
        notes = st.text_area("Notes (optional)", key="unplan_notes")

        b_save, b_cancel = st.columns(2)
        if b_save.button("Log activity", type="primary", use_container_width=True):
            try:
                record_unplanned_activity(
                    title=title,
                    target_date=target_date.isoformat(),
                    duration_minutes=int(dur),
                    category=category,
                    start_time=st_t.strip() if st_t else None,
                    end_time=et_t.strip() if et_t else None,
                    notes=notes.strip() if notes else None,
                    goal_id=sel_goal,
                    is_productive=is_prod,
                )
            except ValueError as exc:
                st.error(str(exc))
            else:
                st.session_state["unplanned_logged_msg"] = f"Logged unplanned activity: '{title}' ({dur} min)."
                st.rerun()

        if b_cancel.button("Cancel", use_container_width=True):
            st.rerun()


    @st.dialog("Delete activity?")
    def confirm_delete_occurrence_or_task(occurrence_id, task_id, task_title, is_recurring):
        if is_recurring:
            st.warning(f"**'{task_title}'** is a recurring activity.")
            st.write("Do you want to delete only this single occurrence, or permanently delete the entire recurring series?")
            b1, b2 = st.columns(2)
            if b1.button("This occurrence only", type="primary", use_container_width=True):
                try:
                    delete_occurrence(occurrence_id)
                except ValueError as exc:
                    st.error(str(exc))
                else:
                    st.session_state["task_deleted"] = True
                    st.rerun()
            if b2.button("Entire recurring series", use_container_width=True):
                try:
                    delete_task(task_id)
                except ValueError as exc:
                    st.error(str(exc))
                else:
                    st.session_state["task_deleted"] = True
                    st.rerun()
        else:
            st.error(f"Are you sure you want to permanently delete **'{task_title}'**?")
            b1, b2 = st.columns(2)
            if b1.button("Permanently delete", type="primary", use_container_width=True):
                try:
                    delete_task(task_id)
                except ValueError as exc:
                    st.error(str(exc))
                else:
                    st.session_state["task_deleted"] = True
                    st.rerun()
            if b2.button("Cancel", use_container_width=True):
                st.rerun()


    @st.dialog("Delete task?")
    def confirm_delete_task(task_id, task_title):
        st.error(f"⚠️ Are you sure you want to permanently delete '{task_title}'?")
        confirm_col, cancel_col = st.columns(2)
        if confirm_col.button("Permanently delete", type="primary", use_container_width=True):
            try:
                delete_task(task_id)
            except ValueError as exc:
                st.error(str(exc))
            else:
                st.session_state["task_deleted"] = True
                st.rerun()

        if cancel_col.button("Cancel", use_container_width=True):
            st.rerun()


    @st.dialog("Archive task?")
    def confirm_archive_task(task_id, task_title):
        st.warning(f"Are you sure you want to archive '{task_title}'?")
        confirm_col, cancel_col = st.columns(2)
        if confirm_col.button("Yes, archive task", type="primary", use_container_width=True):
            try:
                archive_task(task_id)
            except ValueError as exc:
                st.error(str(exc))
            else:
                st.session_state["task_archived"] = True
                st.rerun()

        if cancel_col.button("Cancel", use_container_width=True):
            st.rerun()

    # -----------------------------------------------------------------------
    # 📅 Daily Schedule — visual timeline matching design-suggestion.png
    # -----------------------------------------------------------------------
    @st.dialog("Add a new task")
    def add_task_dialog(target_date: date, start_time: str | None = None, duration: int | None = None):
        """The single Add Task dialog, used by the header button and the "+"
        on Unallocated Time blocks (which prefill date, start time, and duration)."""
        render_add_task_form(target_date, start_time, duration)

    def open_add_task_dialog(target_date: date, start_time: str | None = None, duration: int | None = None) -> None:
        """Open the Add Task dialog with fresh fields (prefills apply each time)."""
        for k in [k for k in st.session_state if str(k).startswith("atd_")]:
            del st.session_state[k]
        add_task_dialog(target_date, start_time, duration)

    # Buttons inside the auto-refreshing timeline fragment must not open dialogs
    # directly: the fragment's next refresh would close them (and lose input).
    # They record a request and rerun the full app, which opens the dialog here,
    # outside the fragment.
    def request_dialog(name: str, **kwargs: Any) -> None:
        st.session_state["ds_pending_dialog"] = (name, kwargs)
        st.rerun()

    DS_DIALOGS = {
        "add_task": open_add_task_dialog,
        "edit_task": edit_task_dialog,
        "reschedule": reschedule_occurrence_dialog,
        "complete": complete_occurrence_dialog,
        "skip": skip_occurrence_dialog,
        "edit_history": edit_history_dialog,
        "delete": confirm_delete_occurrence_or_task,
        "archive": confirm_archive_task,
        "edit_routine": edit_routine_dialog,
    }
    pending_dialog = st.session_state.pop("ds_pending_dialog", None)
    if pending_dialog:
        DS_DIALOGS[pending_dialog[0]](**pending_dialog[1])

    # -----------------------------------------------------------------------
    # 📅 Daily Schedule — visual timeline matching suggested-ui-layout.png
    # -----------------------------------------------------------------------
    unscheduled = [dict(o) if not isinstance(o, dict) else o for o in occurrences if not o.get("start_time")]

    col_hdr_l, col_hdr_r = st.columns([3, 3], vertical_alignment="center")
    with col_hdr_l:
        st.markdown("<h3 style='margin: 0; font-weight: 700; font-size: 1.35rem;'>Daily Schedule</h3>", unsafe_allow_html=True)
        st.html("""
        <div style="font-size: 0.82rem; color: #9ca3af; margin-top: 3px;">
            <span style="color: #9ca3af;">●</span> Routine &nbsp;&nbsp;
            <span style="color: #3b82f6;">●</span> Flexible &nbsp;&nbsp;
            <span style="color: #f59e0b;">●</span> Fixed &nbsp;&nbsp;
            <span style="color: #6b7280;">○</span> Unallocated
        </div>
        """)
    with col_hdr_r, st.container(horizontal=True, horizontal_alignment="right"):
        if st.button("Add a new task", icon=":material/add:", key="ds_add_task",
                     help="Create a one-time or recurring task"):
            open_add_task_dialog(selected_date)
        if st.button("Log unplanned activity", icon=":material/add:", key="ds_log_unplanned",
                     help="Retrospectively log an activity not on the schedule (Exercise 08)"):
            log_unplanned_activity_dialog(selected_date)

    @st.fragment(run_every=60)
    def render_daily_schedule_timeline(target_date: date, occs: list[dict[str, Any]], p_prefs: Any, p_profile: Any):
        view_items = get_daily_schedule_view_items(target_date, occs, prefs=p_prefs)

        # "Now" in the user's configured timezone; only today's schedule is
        # highlighted, independent of completion status.
        now_dt = now_in_timezone(getattr(p_profile, "timezone", None))
        active_idx = find_current_item_index(view_items, target_date, now_dt)

        # Inject CSS for left-border cards, shared row layout, NOW highlight, and status buttons
        st.html("""
        <style>
        .ds-card {
            border-left: 3px solid var(--bar-color, #64748b);
            padding-left: 12px;
            min-height: 28px;
        }
        .ds-card .ds-title {
            font-weight: 600;
            font-size: 0.95rem;
            margin: 0;
            line-height: 1.3;
        }
        .ds-card .ds-subtitle {
            color: #9ca3af;
            font-size: 0.8rem;
            margin: 2px 0 0 0;
            line-height: 1.2;
        }
        /* Unallocated time: muted gray text and a dashed gray indicator */
        .ds-card.ds-unallocated {
            border-left: 3px dashed #6b7280;
        }
        .ds-card.ds-unallocated .ds-title {
            color: #9ca3af;
            font-weight: 500;
        }
        /* Shared row alignment & NOW highlight (subtle green tint works in light and dark) */
        div[class*="st-key-ds_row_"] {
            border: 1px solid transparent !important;
            border-radius: 8px !important;
            padding: 5px 10px !important;
            margin-bottom: 3px !important;
        }
        div[class*="st-key-ds_active_"] {
            border: 1px solid rgba(16, 185, 129, 0.40) !important;
            background-color: rgba(16, 185, 129, 0.10) !important;
            border-radius: 8px !important;
            padding: 5px 10px !important;
            margin-bottom: 3px !important;
        }
        /* Status icon button colors */
        div[class*="st-key-ds_done_"] button {
            color: #10b981 !important;
        }
        div[class*="st-key-ds_done_"] button:hover {
            color: #059669 !important;
        }
        div[class*="st-key-ds_skip_"] button {
            color: #f59e0b !important;
        }
        div[class*="st-key-ds_skip_"] button:hover {
            color: #d97706 !important;
        }
        div[class*="st-key-ds_pending_"] button {
            color: #9ca3af !important;
        }
        div[class*="st-key-ds_pending_"] button:hover {
            color: #e5e7eb !important;
        }
        </style>
        """)

        if not view_items:
            st.info("No routine blocks or tasks scheduled for this date.")
            return

        for idx, item in enumerate(view_items):
            item_type = item.get("type", "")
            is_routine = item.get("is_routine", False)
            bar_color = item.get("bar_color", "#64748b")
            time_str = item.get("time_str", "")
            title = item.get("title", "")
            subtitle = item.get("subtitle", "")
            is_now = (idx == active_idx)
            container_key = f"ds_active_{idx}" if is_now else f"ds_row_{idx}"

            with st.container(key=container_key):
                col_time, col_card, col_actions = st.columns([1.1, 5.4, 1.1], vertical_alignment="center")

                with col_time:
                    if is_now:
                        st.markdown(
                            f"<div style='font-size: 0.85rem; font-variant-numeric: tabular-nums; line-height: 1.3;'>"
                            f"<span style='font-weight: 600;'>{time_str}</span><br>"
                            f"<span style='color: #10b981; font-size: 0.78rem; font-weight: 700; letter-spacing: 0.5px;'>● NOW</span>"
                            f"</div>",
                            unsafe_allow_html=True,
                        )
                    else:
                        st.markdown(
                            f"<div style='color: #9ca3af; font-size: 0.85rem; font-variant-numeric: tabular-nums; line-height: 1.3;'>"
                            f"{time_str}"
                            f"</div>",
                            unsafe_allow_html=True,
                        )

                with col_card:
                    if is_routine or item_type in ("buffer", "unallocated"):
                        extra_class = " ds-unallocated" if item_type == "unallocated" else ""
                        badge_html = " <span style='display:inline-block; font-size:11px; color:#10b981; background:rgba(16,185,129,0.15); padding:1px 6px; border-radius:4px; margin-left:6px;'>Modified</span>" if item.get("is_overridden") else ""
                        st.html(f"""
                        <div class="ds-card{extra_class}" style="--bar-color: {bar_color};">
                            <p class="ds-title">{title}{badge_html}</p>
                            <p class="ds-subtitle">{subtitle}</p>
                        </div>
                        """)
                    else:
                        occ = item.get("occurrence", {})
                        status = item.get("status", "pending")
                        is_fixed = item.get("is_fixed", False)
                        lock_icon = "🔒 " if is_fixed else ""

                        if status == "completed":
                            title_html = f"<p class='ds-title' style='text-decoration: line-through; color: #6b7280;'>{lock_icon}{title}</p>"
                        elif status == "skipped":
                            title_html = f"<p class='ds-title' style='color: #6b7280;'>{lock_icon}{title}</p>"
                        else:
                            title_html = f"<p class='ds-title'>{lock_icon}{title}</p>"

                        st.html(f"""
                        <div class="ds-card" style="--bar-color: {bar_color};">
                            {title_html}
                            <p class="ds-subtitle">{subtitle}</p>
                        </div>
                        """)

                with col_actions:
                    if item_type == "unallocated":
                        with st.container(horizontal=True, horizontal_alignment="right"):
                            if st.button("", key=f"ds_quick_add_{item['start_m']}", icon=":material/add:",
                                         help="Add a task in this free time"):
                                request_dialog(
                                    "add_task",
                                    target_date=target_date,
                                    start_time=time_str.split("–")[0],
                                    duration=int(item.get("duration_minutes") or 30),
                                )
                    elif is_routine:
                        with st.container(horizontal=True, horizontal_alignment="right"):
                            if st.button("", key=f"ds_edit_rt_{idx}", icon=":material/edit:",
                                         help=f"Edit {item.get('routine_name', 'routine')} for this date"):
                                request_dialog(
                                    "edit_routine",
                                    target_date=target_date.isoformat(),
                                    routine_type=item.get("routine_type", "custom"),
                                    routine_key=item.get("routine_key", item.get("title")),
                                    routine_name=item.get("routine_name", item.get("title")),
                                    routine_icon=item.get("routine_icon", "✨"),
                                    current_start=item.get("start_time"),
                                    current_end=item.get("end_time"),
                                    default_start=item.get("default_start", item.get("start_time")),
                                    default_end=item.get("default_end", item.get("end_time")),
                                    is_overridden=item.get("is_overridden", False),
                                )
                    if not is_routine and item_type not in ("buffer", "unallocated"):
                        occ = item.get("occurrence", {})
                        occ_id = occ.get("id")
                        task_id = occ.get("task_id")
                        status = item.get("status", "pending")
                        is_fixed = item.get("is_fixed", False)
                        dur = item.get("duration_minutes") or 30

                        if occ_id is not None:
                            is_prod = item.get("is_productive")
                            if is_prod is None:
                                is_prod = bool(occ.get("is_productive")) if occ.get("is_productive") is not None else default_is_productive(occ.get("category"))

                            if is_prod:
                                act_cols = st.columns([1, 1], vertical_alignment="center")
                                with act_cols[0]:
                                    if status == "completed":
                                        if st.button("", key=f"ds_done_{occ_id}",
                                                     icon=":material/check_circle:",
                                                     help="Completed (click to reopen)"):
                                            run_status_action(reopen_occurrence, occ_id)
                                    elif status == "skipped":
                                        if st.button("", key=f"ds_skip_{occ_id}",
                                                     icon=":material/skip_next:",
                                                     help="Skipped (click to reopen)"):
                                            run_status_action(reopen_occurrence, occ_id)
                                    else:
                                        if st.button("", key=f"ds_pending_{occ_id}",
                                                     icon=":material/radio_button_unchecked:",
                                                     help="Mark as complete"):
                                            run_status_action(complete_occurrence, occ_id)

                                with act_cols[1]:
                                    pop_container = st.container()
                            else:
                                with st.container(horizontal=True, horizontal_alignment="right"):
                                    pop_container = st.container()

                            with pop_container:
                                with st.popover("⋮", help="More actions"):
                                    if status == "pending" and is_prod:
                                        if st.button("Complete with details...", key=f"pop_comp_det_{occ_id}",
                                                     icon=":material/task_alt:",
                                                     help="Record actual duration, times, and notes"):
                                            request_dialog("complete", occurrence_id=occ_id, task_title=occ.get("title", title), planned_minutes=dur)
                                        if st.button("Quick complete", key=f"pop_comp_{occ_id}",
                                                     icon=":material/check:",
                                                     help="Complete with planned duration accepted as estimated"):
                                            run_status_action(complete_occurrence, occ_id, accept_planned_as_estimated=True)
                                        if st.button("Skip activity", key=f"pop_skip_{occ_id}",
                                                     icon=":material/skip_next:",
                                                     help="Mark activity as skipped"):
                                            request_dialog("skip", occurrence_id=occ_id, task_title=occ.get("title", title))
                                    elif status == "completed":
                                        if st.button("Edit completion history", key=f"pop_edithist_{occ_id}",
                                                     icon=":material/history_edu:",
                                                     help="Update actual duration or notes"):
                                            request_dialog("edit_history", occurrence_id=occ_id, task_title=occ.get("title", title), current_actual=occ.get("actual_minutes"), current_notes=occ.get("notes"))
                                        if st.button("Reopen activity", key=f"pop_reopen_{occ_id}",
                                                     icon=":material/undo:",
                                                     help="Reopen to pending status"):
                                            run_status_action(reopen_occurrence, occ_id)
                                    elif status == "skipped":
                                        if st.button("Reopen activity", key=f"pop_reopen2_{occ_id}",
                                                     icon=":material/undo:",
                                                     help="Reopen to pending status"):
                                            run_status_action(reopen_occurrence, occ_id)

                                    if st.button("Edit activity", key=f"pop_edit_{occ_id}",
                                                 icon=":material/edit:",
                                                 help="Edit task properties"):
                                        request_dialog("edit_task", task_id=task_id, occurrence_id=occ_id)

                                    if status == "pending":
                                        if st.button("Reschedule", key=f"pop_resched_{occ_id}",
                                                     icon=":material/schedule:",
                                                     help="Change date, time, or duration"):
                                            request_dialog(
                                                "reschedule",
                                                occurrence_id=occ_id,
                                                task_title=occ.get("title", title),
                                                current_date=occ.get("scheduled_date"),
                                                current_start=occ.get("start_time"),
                                                current_duration=dur,
                                                current_is_fixed=is_fixed,
                                            )

                                    is_recurring = occ.get("task_type") == "recurring"
                                    if st.button("Delete...", key=f"pop_del_{occ_id}",
                                                 icon=":material/delete:",
                                                 help="Delete single occurrence or entire task"):
                                        request_dialog("delete", occurrence_id=occ_id, task_id=task_id, task_title=occ.get("title", title), is_recurring=is_recurring)

                                    if st.button("Archive task", key=f"pop_arch_{occ_id}",
                                                 icon=":material/inventory_2:",
                                                 help="Archive task from active schedule"):
                                        request_dialog("archive", task_id=task_id, task_title=occ.get("title", title))

                                    if is_fixed:
                                        st.caption("🔒 Fixed Activity")

    render_daily_schedule_timeline(selected_date, occurrences, prefs, profile)

    # -------------------------------------------------------------------
    # Unscheduled Tasks Section (Exercise 06)
    # -------------------------------------------------------------------
    if unscheduled:
        st.divider()
        total_unsched_min = sum(o.get("estimated_minutes") or 30 for o in unscheduled)
        u_col1, u_col2 = st.columns([4, 2])
        with u_col1:
            st.markdown(f"#### 📋 Unscheduled Tasks ({len(unscheduled)})")
            st.caption(
                f"Estimated workload: **{format_duration_display(total_unsched_min)}** · "
                "Not consuming scheduled calendar slots until a time slot is assigned."
            )
        with u_col2:
            if st.button("Optimize in Smart Planner", icon=":material/psychology:", help="Include eligible unscheduled tasks in CP-SAT optimization"):
                st.session_state["nav_selection_override"] = "🧠 Smart Planner"
                st.rerun()

        PRIO_ICONS = {"high": "🔴", "medium": "🟡", "low": "🟢"}
        for occ in unscheduled:
            u_id = occ["id"]
            u_tid = occ["task_id"]
            u_dur = occ.get("estimated_minutes") or 30
            u_title = occ.get("title", "Task")
            u_prio = str(occ.get("priority", "medium")).lower()
            u_cat = occ.get("category") or "General"
            u_fixed = bool(occ.get("is_fixed", False))
            u_status = occ.get("status", "pending")
            u_bar = "#f59e0b" if u_fixed else "#3b82f6"

            meta_parts = [f"{u_dur} min", u_cat, f"{PRIO_ICONS.get(u_prio, '')} {u_prio.capitalize()}"]
            if u_fixed:
                meta_parts.append("🔒 Fixed Activity")
            if occ.get("goal_id"):
                meta_parts.append("🎯 Goal linked")
            if occ.get("task_type") == "recurring":
                meta_parts.append("Recurring")
            u_subtitle = " · ".join(meta_parts)
            u_lock = "🔒 " if u_fixed else ""

            uc_time, uc_card, uc_actions = st.columns([1.2, 5, 1.5])
            with uc_time:
                st.markdown("<span style='color:#9ca3af;font-size:0.85rem;'>Unscheduled</span>", unsafe_allow_html=True)
            with uc_card:
                st.html(f"""
                <div class="ds-card" style="--bar-color: {u_bar};">
                    <p class="ds-title">{u_lock}{u_title}</p>
                    <p class="ds-subtitle">{u_subtitle}</p>
                </div>
                """)
            with uc_actions:
                ua_c1, ua_c2 = st.columns([1, 1])
                with ua_c1:
                    if st.button("", key=f"unsched_sch_{u_id}", icon=":material/schedule:", help="Assign scheduled start time"):
                        reschedule_occurrence_dialog(
                            occurrence_id=u_id,
                            task_title=u_title,
                            current_date=occ.get("scheduled_date"),
                            current_start=None,
                            current_duration=u_dur,
                            current_is_fixed=u_fixed,
                        )
                with ua_c2:
                    with st.popover("⋮", use_container_width=True, help="More options for unscheduled task"):
                        if st.button("Edit activity", key=f"u_edit_{u_id}", icon=":material/edit:", help="Edit task properties"):
                            edit_task_dialog(u_tid, occurrence_id=u_id)
                        is_rec = occ.get("task_type") == "recurring"
                        if st.button("Delete...", key=f"u_del_{u_id}", icon=":material/delete:", help="Delete occurrence or task"):
                            confirm_delete_occurrence_or_task(u_id, u_tid, u_title, is_rec)
                        if st.button("Archive task", key=f"u_arch_{u_id}", icon=":material/inventory_2:", help="Archive task"):
                            confirm_archive_task(u_tid, u_title)

    # -------------------------------------------------------------------
    # Comprehensive 24-Hour Time Accounting Breakdown (Exercise 07)
    # -------------------------------------------------------------------
    accounting = compute_day_time_accounting(selected_date, occurrences, prefs=prefs)
    with st.expander("⏱️ 24-Hour Time Accounting & Capacity Breakdown", expanded=False):
        st.caption("Exact, non-overlapping partition of the 1,440-minute day + actual time tracking.")

        ac1, ac2, ac3, ac4 = st.columns(4)
        ac1.metric("Waking Window", f"{prefs.wake_up_time or '07:00'} – {prefs.bedtime or '23:00'}", f"{accounting['waking_minutes']} min")
        ac2.metric("Sleep / Rest", f"{accounting['sleep_minutes']} min", f"{accounting['sleep_minutes']/60:.1f}h")
        routine_total = accounting.get("routine_minutes", accounting["meal_minutes"])
        ac3.metric("Routines & Meals", f"{routine_total} min", f"{routine_total/60:.1f}h")
        ac4.metric("Transition Buffers", f"{accounting['transition_buffer_minutes']} min")

        ac5, ac6, ac7, ac8 = st.columns(4)
        ac5.metric("Scheduled Fixed", f"{accounting['scheduled_fixed_minutes']} min")
        ac6.metric("Scheduled Flexible", f"{accounting['scheduled_flexible_minutes']} min")
        ac7.metric("Planned Breaks", f"{accounting['planned_break_minutes']} min")
        ac8.metric("Unallocated Time", f"{accounting['unallocated_minutes']} min", f"{accounting['unallocated_minutes']/60:.1f}h")

        st.markdown(f"""
        <div style="font-size: 0.82rem; color: #9ca3af; margin-4px 0 12px 0;">
            ✓ 24-Hour Balance Check: Sleep ({accounting['sleep_minutes']}m) + Routines/Meals ({routine_total}m) + Fixed ({accounting['scheduled_fixed_minutes']}m) + Flexible ({accounting['scheduled_flexible_minutes']}m) + Breaks ({accounting['planned_break_minutes']}m) + Buffers ({accounting['transition_buffer_minutes']}m) + Unavailable ({accounting['unavailable_waking_minutes']}m) + Unallocated ({accounting['unallocated_minutes']}m) = <b>{accounting['accounting_sum']} / 1,440 min (100%)</b>
        </div>
        """, unsafe_allow_html=True)

        st.markdown("##### 📊 Actual Time & Remaining Capacity (Exercise 07)")
        rc1, rc2, rc3, rc4 = st.columns(4)
        rc1.metric("Recorded Actual Time", f"{accounting['total_recorded_actual_minutes']} min", f"{accounting['completed_count']} completed")
        rc2.metric("Remaining Capacity", f"{accounting['remaining_available_scheduling_capacity']} min", "Forward available" if selected_date >= date.today() else "Historical (0m)")
        rc3.metric("Productive Allowance", f"{accounting['remaining_productive_time_allowance']} min", f"of {accounting['daily_productive_limit']}m limit")
        rc4.metric("Unscheduled Workload", f"{accounting['estimated_unscheduled_workload_minutes']} min", "Estimated (calendar-independent)")

        if accounting["actual_by_category"]:
            st.caption("Actual time by category: " + ", ".join(f"**{cat}**: {m}m" for cat, m in accounting["actual_by_category"].items()))
        if accounting["missing_actual_count"] > 0:
            st.caption(f"ℹ️ {accounting['missing_actual_count']} completed activity{' has' if accounting['missing_actual_count'] == 1 else 'ies have'} no actual duration recorded.")

    # -------------------------------------------------------------------
    # Daily Reflection & Daily Wellbeing
    # -------------------------------------------------------------------
    st.divider()
    refl_col, wb_col = st.columns([2, 2], gap="medium")
    with refl_col:
        render_daily_reflection(selected_date)
    with wb_col:
        render_daily_wellbeing(selected_date)


# ===========================================================================
# PAGE 2: PLANNING PREFERENCES & USER PROFILE (Ex 05)
# ===========================================================================
elif nav_selection == "⚙️ Planning Preferences":
    st.header("⚙️ Planning Preferences & User Profile")
    st.caption("Configure personal goals, daily routines, availability windows, and workload parameters for the planner.")

    tab1, tab2, tab3, tab4, tab5, tab6, tab7 = st.tabs([
        "👤 Profile & Roles",
        "⏰ Daily Routine",
        "🗓️ Weekly Availability",
        "⚡ Energy & Productivity",
        "🎯 Personal Goals",
        "📊 Workload & Capacity",
        "🌿 Wellbeing",
    ])

    current_profile = get_profile()
    current_prefs = get_preferences()

    # -----------------------------------------------------------------------
    # TAB 1: Profile & Roles (Ex 01)
    # -----------------------------------------------------------------------
    with tab1:
        st.subheader("Personal Profile")

        # Active Saved Profile Overview Card
        saved_roles_display = [VALID_ROLES.get(r, r) for r in current_profile.roles] if current_profile.roles else []
        with st.container(border=True):
            st.markdown(f"### 👤 {current_profile.display_name or 'Active Profile'}")
            c_info1, c_info2 = st.columns(2)
            if saved_roles_display:
                c_info1.markdown(f"**Active Roles**: {', '.join(saved_roles_display)}")
            else:
                c_info1.markdown("**Active Roles**: _No roles assigned yet_")

            if current_profile.custom_role:
                c_info1.markdown(f"**Custom Role**: _{current_profile.custom_role}_")

            c_info2.markdown(f"**Timezone**: `{current_profile.timezone or 'UTC'}`")
            if current_profile.updated_at:
                c_info2.caption(f"Last saved: {current_profile.updated_at}")

            if current_profile.short_term_objectives or current_profile.long_term_objectives:
                st.divider()
                if current_profile.short_term_objectives:
                    st.markdown(f"**Short-term Objectives (3–6 mo)**:  \n{current_profile.short_term_objectives}")
                if current_profile.long_term_objectives:
                    st.markdown(f"**Long-term Vision (1–3 yr)**:  \n{current_profile.long_term_objectives}")

        st.markdown("#### Edit Profile & Roles")
        p_name = st.text_input("Display name", value=current_profile.display_name or "")

        role_keys = list(VALID_ROLES.keys())
        p_roles = st.multiselect(
            "Occupational or lifestyle roles",
            options=role_keys,
            default=[r for r in current_profile.roles if r in role_keys],
            format_func=lambda r: VALID_ROLES.get(r, r),
            help="You can select multiple roles simultaneously.",
        )

        p_custom = None
        if "other" in p_roles:
            p_custom = st.text_input("Custom role description", value=current_profile.custom_role or "")

        p_short = st.text_area("Short-term objectives (3–6 months)", value=current_profile.short_term_objectives or "")
        p_long = st.text_area("Long-term vision (1–3 years)", value=current_profile.long_term_objectives or "")
        # IANA names only, so the timeline's current-time highlight resolves correctly.
        tz_options = sorted(z for z in available_timezones() if "/" in z) + ["UTC"]
        resolved_tz = str(resolve_timezone(current_profile.timezone))
        if resolved_tz not in tz_options:
            # Unrecognized legacy value: keep it as the default rather than silently switching to UTC.
            resolved_tz = current_profile.timezone or "UTC"
            if resolved_tz not in tz_options:
                tz_options.insert(0, resolved_tz)
        p_tz = st.selectbox(
            "Timezone",
            tz_options,
            index=tz_options.index(resolved_tz),
            help="Used to highlight the current time in your Daily Schedule.",
        )

        if st.button("Save Profile", type="primary"):
            try:
                updated_prof = UserProfile(
                    display_name=p_name.strip() or None,
                    roles=p_roles,
                    custom_role=p_custom.strip() if p_custom else None,
                    short_term_objectives=p_short.strip() or None,
                    long_term_objectives=p_long.strip() or None,
                    timezone=p_tz.strip() or "UTC",
                )
                save_profile(updated_prof)
                set_save_confirmation("profile", "User profile saved successfully.")
                st.rerun()
            except ValueError as e:
                st.error(str(e))

        render_save_confirmation("profile")

    # -----------------------------------------------------------------------
    # TAB 2: Daily Routine (Ex 02)
    # -----------------------------------------------------------------------
    @st.dialog("➕ Add Daily Routine")
    def add_custom_routine_dialog():
        st.caption("Define a new daily routine to reserve in your schedule.")
        r_title = st.text_input("Routine Name *", placeholder="e.g. Morning Meditation, Gym, Walk Dog, Skincare", key="cr_title")
        c_time, c_dur = st.columns(2)
        r_start = c_time.time_input("Start Time", value=time(8, 0), key="cr_start")
        r_dur = c_dur.number_input("Duration (minutes)", min_value=5, max_value=360, value=30, step=5, key="cr_dur")
        r_icon = st.selectbox("Icon", ["✨", "🧘", "🏃", "☕", "🐕", "📖", "🍳", "🪴", "💊", "🎯", "🚶", "💪", "🚲", "🎨"], key="cr_icon")

        c_save, c_cancel = st.columns(2)
        if c_save.button("Add Routine", type="primary", use_container_width=True):
            if not r_title.strip():
                st.error("Routine name cannot be empty.")
            else:
                import uuid
                new_item = {
                    "id": str(uuid.uuid4())[:8],
                    "title": r_title.strip(),
                    "start_time": r_start.strftime("%H:%M"),
                    "duration_minutes": int(r_dur),
                    "icon": r_icon,
                }
                cur_list = list(st.session_state.get("pref_custom_routines", []))
                cur_list.append(new_item)
                st.session_state["pref_custom_routines"] = cur_list
                st.rerun()
        if c_cancel.button("Cancel", use_container_width=True):
            st.rerun()

    with tab2:
        st.subheader("Daily Routine & Rest")

        w_col, b_col = st.columns(2)
        cur_w = datetime.strptime(current_prefs.wake_up_time, "%H:%M").time()
        cur_b = datetime.strptime(current_prefs.bedtime, "%H:%M").time()

        new_wake = w_col.time_input("Wake-up time", value=cur_w)
        new_bed = b_col.time_input("Bedtime", value=cur_b)

        sleep_m, waking_m = calculate_sleep_and_waking_minutes(
            new_wake.strftime("%H:%M"), new_bed.strftime("%H:%M")
        )
        st.info(f"🛌 **Sleep duration**: {sleep_m // 60}h {sleep_m % 60}m  ·  ☀️ **Total waking time**: {waking_m // 60}h {waking_m % 60}m")

        st.markdown("#### 🍽️ Meals")
        l_col1, l_col2 = st.columns(2)
        cur_lunch_t = datetime.strptime(current_prefs.lunch_start_time or "12:00", "%H:%M").time()
        new_lunch_t = l_col1.time_input("Lunch start time", value=cur_lunch_t)
        new_lunch_dur = l_col2.number_input("Lunch duration (minutes)", min_value=0, max_value=240, value=current_prefs.lunch_duration_minutes or 60, step=15)

        d_col1, d_col2 = st.columns(2)
        cur_dinner_t = datetime.strptime(current_prefs.dinner_start_time or "19:00", "%H:%M").time()
        new_dinner_t = d_col1.time_input("Dinner start time", value=cur_dinner_t)
        new_dinner_dur = d_col2.number_input("Dinner duration (minutes)", min_value=0, max_value=240, value=current_prefs.dinner_duration_minutes or 60, step=15)

        st.markdown("#### 🚿 Shower & Personal Care")
        sh_col1, sh_col2 = st.columns(2)
        cur_shower_t = datetime.strptime(current_prefs.shower_start_time or "21:30", "%H:%M").time()
        has_shower = current_prefs.shower_start_time is not None and (current_prefs.shower_duration_minutes or 0) > 0
        new_shower_t = sh_col1.time_input("Shower start time", value=cur_shower_t, key="new_shower_time")
        new_shower_dur = sh_col2.number_input(
            "Shower duration (minutes, 0 to disable)",
            min_value=0,
            max_value=180,
            value=current_prefs.shower_duration_minutes if (current_prefs.shower_duration_minutes is not None) else 30,
            step=5,
            key="new_shower_duration",
        )
        saved_shower_start = new_shower_t.strftime("%H:%M") if new_shower_dur > 0 else None
        saved_shower_dur = int(new_shower_dur) if new_shower_dur > 0 else None

        st.markdown("#### 📋 Custom Daily Routines")
        st.caption("Add personal routines (e.g. workout, meditation, dog walk). These time blocks will be reserved in your daily schedule and excluded from working capacity.")

        if "pref_custom_routines" not in st.session_state:
            st.session_state["pref_custom_routines"] = list(current_prefs.custom_routines or [])

        custom_routines = st.session_state["pref_custom_routines"]
        if custom_routines:
            for idx, r in enumerate(custom_routines):
                c_box = st.container(border=True)
                r_c1, r_c2, r_c3, r_c4 = c_box.columns([1, 4, 3, 1])
                r_c1.markdown(f"### {r.get('icon', '✨')}")
                r_c2.markdown(f"**{r['title']}**")
                s_m = _time_to_minutes(r['start_time'])
                e_m = s_m + int(r['duration_minutes'])
                r_c3.markdown(f"⏰ `{r['start_time']} – {_minutes_to_time(e_m)}` ({r['duration_minutes']} min)")
                if r_c4.button("🗑️", key=f"del_cr_{idx}_{r.get('id', idx)}", help="Remove routine"):
                    st.session_state["pref_custom_routines"].pop(idx)
                    st.rerun()
        else:
            st.info("No custom daily routines configured yet. Click **[+] Add Daily Routine** below to add one.")

        if st.button("Add Daily Routine", icon=":material/add:", help="Add a custom daily routine"):
            add_custom_routine_dialog()

        st.divider()
        save_clicked = st.button("Save Daily Routine", type="primary")
        if save_clicked:
            try:
                new_p = PlanningPreferences(
                    wake_up_time=new_wake.strftime("%H:%M"),
                    bedtime=new_bed.strftime("%H:%M"),
                    max_productive_minutes_per_day=current_prefs.max_productive_minutes_per_day,
                    preferred_focus_periods=current_prefs.preferred_focus_periods,
                    shower_start_time=saved_shower_start,
                    shower_duration_minutes=saved_shower_dur,
                    lunch_start_time=new_lunch_t.strftime("%H:%M"),
                    lunch_duration_minutes=int(new_lunch_dur),
                    dinner_start_time=new_dinner_t.strftime("%H:%M"),
                    dinner_duration_minutes=int(new_dinner_dur),
                    custom_routines=st.session_state.get("pref_custom_routines", []),
                    min_break_duration=current_prefs.min_break_duration,
                    preferred_transition_buffer=current_prefs.preferred_transition_buffer,
                    max_continuous_focus_duration=current_prefs.max_continuous_focus_duration,
                )
                save_preferences(new_p)
                st.session_state["pref_custom_routines"] = list(new_p.custom_routines)
                set_save_confirmation("daily_routine", "Daily routine saved successfully.")
                st.rerun()
            except ValueError as e:
                st.error(str(e))

        render_save_confirmation("daily_routine")

    # -----------------------------------------------------------------------
    # TAB 3: Weekly Availability Windows (Ex 02)
    # -----------------------------------------------------------------------
    with tab3:
        st.subheader("Weekly Planning Availability")
        st.caption("Configure available planning hours for each day of the week. Multiple windows per day are supported.")

        windows = get_availability_windows()
        if windows:
            for w in windows:
                w_day_name = WEEKDAY_NAMES[w.weekday]
                st.markdown(f"- **{w_day_name}**: {w.start_time} – {w.end_time} {'(Available)' if w.is_available else '(Unavailable)'}")
        else:
            st.info("No custom windows configured. The planner falls back to your daily productive hours within waking time.")

        st.markdown("#### Add availability window")
        aw_c1, aw_c2, aw_c3 = st.columns(3)
        aw_day = aw_c1.selectbox("Day", list(range(7)), format_func=lambda i: WEEKDAY_NAMES[i], key="aw_day")
        aw_start = aw_c2.time_input("Window start", value=time(9, 0), key="aw_start")
        aw_end = aw_c3.time_input("Window end", value=time(17, 0), key="aw_end")

        c_add, c_reset = st.columns(2)
        if c_add.button("Add Window"):
            try:
                new_win = AvailabilityWindow(
                    weekday=aw_day,
                    start_time=aw_start.strftime("%H:%M"),
                    end_time=aw_end.strftime("%H:%M"),
                    is_available=True,
                )
                save_availability_windows(windows + [new_win], replace_all=True)
                set_save_confirmation("weekly_availability", "Weekly availability saved successfully.")
                st.rerun()
            except ValueError as e:
                st.error(str(e))

        if c_reset.button("Clear all windows"):
            save_availability_windows([], replace_all=True)
            set_save_confirmation("weekly_availability", "Weekly availability saved successfully.")
            st.rerun()

        render_save_confirmation("weekly_availability")

    # -----------------------------------------------------------------------
    # TAB 4: Energy & Productivity Preferences (Ex 02)
    # -----------------------------------------------------------------------
    with tab4:
        st.subheader("Energy & Focus Preferences")

        max_prod = st.number_input(
            "Maximum productive minutes per day",
            min_value=30,
            max_value=1440,
            value=current_prefs.max_productive_minutes_per_day,
            step=30,
            help="Caps total scheduled work per day to prevent burnout.",
        )

        focus_opts = ["morning", "afternoon", "evening"]
        focus_periods = st.multiselect(
            "Preferred peak focus periods",
            options=focus_opts,
            default=current_prefs.preferred_focus_periods,
            format_func=str.capitalize,
        )

        c_b1, c_b2, c_b3 = st.columns(3)
        min_break = c_b1.number_input("Minimum break duration (min)", min_value=0, max_value=120, value=current_prefs.min_break_duration, step=5)
        buffer_min = c_b2.number_input("Transition buffer between tasks (min)", min_value=0, max_value=60, value=current_prefs.preferred_transition_buffer, step=5)
        max_focus = c_b3.number_input("Max continuous focus duration (min)", min_value=15, max_value=240, value=current_prefs.max_continuous_focus_duration, step=15)

        if st.button("Save Productivity Preferences", type="primary"):
            try:
                updated_prefs = PlanningPreferences(
                    wake_up_time=current_prefs.wake_up_time,
                    bedtime=current_prefs.bedtime,
                    max_productive_minutes_per_day=int(max_prod),
                    preferred_focus_periods=focus_periods,
                    shower_start_time=current_prefs.shower_start_time,
                    shower_duration_minutes=current_prefs.shower_duration_minutes,
                    lunch_start_time=current_prefs.lunch_start_time,
                    lunch_duration_minutes=current_prefs.lunch_duration_minutes,
                    dinner_start_time=current_prefs.dinner_start_time,
                    dinner_duration_minutes=current_prefs.dinner_duration_minutes,
                    custom_routines=current_prefs.custom_routines or [],
                    min_break_duration=int(min_break),
                    preferred_transition_buffer=int(buffer_min),
                    max_continuous_focus_duration=int(max_focus),
                )
                save_preferences(updated_prefs)
                set_save_confirmation("productivity", "Productivity preferences saved successfully.")
                st.rerun()
            except ValueError as e:
                st.error(str(e))

        render_save_confirmation("productivity")

    # -----------------------------------------------------------------------
    # TAB 5: Personal Goals (Ex 03)
    # -----------------------------------------------------------------------
    with tab5:
        st.subheader("🎯 Personal Goals")
        st.caption("Manage target time allocations for high-level personal and professional goals.")

        @st.dialog("Edit Goal")
        def edit_goal_dialog(goal):
            st.caption(f"Editing: **{goal.title}**")

            new_title = st.text_input("Goal Title", value=goal.title, key=f"eg_title_{goal.id}")
            new_desc = st.text_area("Description", value=goal.description or "", key=f"eg_desc_{goal.id}")
            new_cat = st.text_input("Category", value=goal.category or "", key=f"eg_cat_{goal.id}")

            gc1, gc2 = st.columns(2)
            prio_opts = ["low", "medium", "high"]
            prio_idx = prio_opts.index(goal.priority) if goal.priority in prio_opts else 1
            new_prio = gc1.selectbox("Priority", prio_opts, index=prio_idx, format_func=str.capitalize, key=f"eg_prio_{goal.id}")
            new_tmin = gc2.number_input(
                "Target minutes per week",
                min_value=0,
                max_value=10080,
                value=goal.target_minutes_per_week,
                step=30,
                key=f"eg_tmin_{goal.id}",
            )

            cur_dl = date.fromisoformat(goal.deadline) if goal.deadline else None
            new_deadline = st.date_input("Target Deadline (optional)", value=cur_dl, key=f"eg_deadline_{goal.id}")
            new_days = st.multiselect(
                "Preferred Days",
                list(range(7)),
                default=goal.preferred_days if goal.preferred_days else [],
                format_func=lambda i: WEEKDAY_NAMES[i],
                key=f"eg_days_{goal.id}",
            )

            save_col, cancel_col = st.columns(2)
            if save_col.button("Save", type="primary", use_container_width=True, key=f"eg_save_{goal.id}"):
                if not new_title.strip():
                    st.error("Goal title cannot be empty.")
                    return

                changes = {}
                if new_title.strip() != goal.title:
                    changes["title"] = new_title.strip()
                desc_val = new_desc.strip() or None
                if desc_val != goal.description:
                    changes["description"] = desc_val
                cat_val = new_cat.strip() or None
                if cat_val != goal.category:
                    changes["category"] = cat_val
                if new_prio != goal.priority:
                    changes["priority"] = new_prio
                if int(new_tmin) != goal.target_minutes_per_week:
                    changes["target_minutes_per_week"] = int(new_tmin)
                dl_val = new_deadline.isoformat() if new_deadline else None
                if dl_val != goal.deadline:
                    changes["deadline"] = dl_val
                if sorted(new_days) != sorted(goal.preferred_days or []):
                    changes["preferred_days"] = sorted(new_days)

                if not changes:
                    st.info("No changes detected.")
                    return

                try:
                    update_goal(goal.id, changes)
                except ValueError as exc:
                    st.error(str(exc))
                else:
                    set_save_confirmation("goals", f"Goal '{new_title.strip()}' updated successfully.")
                    st.rerun()

            if cancel_col.button("Cancel", use_container_width=True, key=f"eg_cancel_{goal.id}"):
                st.rerun()

        all_goals = list_goals(active_only=False)

        if all_goals:
            for g in all_goals:
                with st.expander(f"{'🟢' if g.is_active else '⚪'} **{g.title}** ({g.target_minutes_per_week} min/week · {g.priority.capitalize()} priority)"):
                    st.write(g.description or "No description.")
                    st.write(f"Category: **{g.category or 'General'}**  ·  Deadline: **{g.deadline or 'None'}**")

                    g_col1, g_col_edit, g_col2 = st.columns(3)
                    if g.is_active:
                        if g_col1.button("Archive Goal", key=f"arch_goal_{g.id}"):
                            archive_goal(g.id)
                            set_save_confirmation("goals", "Goal archived successfully.")
                            st.rerun()
                    else:
                        if g_col1.button("Reactivate Goal", key=f"react_goal_{g.id}"):
                            update_goal(g.id, {"is_active": True})
                            set_save_confirmation("goals", "Goal reactivated successfully.")
                            st.rerun()

                    if g_col_edit.button("Edit Goal", key=f"edit_goal_{g.id}"):
                        edit_goal_dialog(g)

                    if g_col2.button("Delete Goal", key=f"del_goal_{g.id}", type="primary"):
                        delete_goal(g.id)
                        set_save_confirmation("goals", "Goal deleted successfully.")
                        st.rerun()
        else:
            st.info("No goals defined yet. Create your first goal below!")

        render_save_confirmation("goals")

        st.markdown("#### Create a new goal")
        with st.form("create_goal_form", clear_on_submit=True):
            g_title = st.text_input("Goal Title", placeholder="e.g. Learn AWS Cloud Architecture")
            g_desc = st.text_area("Description", placeholder="e.g. Complete hands-on labs and achieve Solutions Architect Associate")
            g_cat = st.text_input("Category", placeholder="e.g. Career, Education, Fitness")

            gc1, gc2 = st.columns(2)
            g_priority = gc1.selectbox("Priority", ["low", "medium", "high"], index=1, format_func=str.capitalize)
            g_target_min = gc2.number_input("Target minutes per week", min_value=0, max_value=10080, value=300, step=30)

            g_deadline = st.date_input("Target Deadline (optional)", value=None)
            g_days = st.multiselect("Preferred Days", list(range(7)), format_func=lambda i: WEEKDAY_NAMES[i])

            if st.form_submit_button("Create Goal", type="primary"):
                try:
                    gc = GoalCreate(
                        title=g_title.strip(),
                        description=g_desc.strip() or None,
                        category=g_cat.strip() or None,
                        priority=g_priority,
                        target_minutes_per_week=int(g_target_min),
                        deadline=g_deadline.isoformat() if g_deadline else None,
                        preferred_days=g_days,
                    )
                    create_goal(gc)
                    set_save_confirmation("goal_create", "Goal created successfully.")
                    st.rerun()
                except ValueError as exc:
                    st.error(str(exc))

        render_save_confirmation("goal_create")

    # -----------------------------------------------------------------------
    # TAB 6: Workload & Capacity Validation (Ex 06)
    # -----------------------------------------------------------------------
    with tab6:
        st.subheader("📊 Workload Feasibility & Capacity")
        st.caption("Validates whether your weekly goals and fixed commitments fit within your realistic capacity.")

        ref_date = st.date_input("Week start date", value=date.today())
        # Align to Monday of that week
        monday = ref_date - timedelta(days=ref_date.weekday())
        st.caption(f"Analyzing week: {monday:%B %d} – {monday + timedelta(days=6):%B %d, %Y}")

        workload = check_workload_overload(monday)

        c1, c2, c3, c4 = st.columns(4)
        c1.metric("Weekly capacity", f"{workload['weekly_capacity_minutes']} min", f"{workload['weekly_capacity_minutes'] / 60:.1f} hrs")
        c2.metric("Fixed commitments", f"{workload['fixed_commitments_minutes']} min", f"{workload['fixed_commitments_minutes'] / 60:.1f} hrs")
        c3.metric("Goal targets", f"{workload['total_goal_targets_minutes']} min", f"{workload['total_goal_targets_minutes'] / 60:.1f} hrs")
        c4.metric("Unallocated capacity", f"{workload['unallocated_capacity_minutes']} min", f"{workload['unallocated_capacity_minutes'] / 60:.1f} hrs")

        if workload["is_overloaded"]:
            for w in workload["warnings"]:
                st.warning(f"⚠️ {w}")
        else:
            st.success("✅ Workload is feasible! Your weekly commitments fit comfortably inside your available hours.")

        st.markdown("#### Goal Time Allocation Progress")
        if workload["goals"]:
            for gd in workload["goals"]:
                pct = gd["fulfillment_pct"]
                st.write(f"**{gd['title']}**: {gd['scheduled_minutes']} / {gd['target_minutes']} min ({pct:.0f}%)")
                st.progress(min(1.0, pct / 100.0))
        else:
            st.info("No active goals to track.")

    # -----------------------------------------------------------------------
    # TAB 7: Daily Wellbeing Checklist Items (Step 10F)
    # -----------------------------------------------------------------------
    with tab7:
        st.subheader("🌿 Daily Wellbeing Checklist")
        st.caption(
            "Customize the small daily habits that help you take care of yourself. "
            "This is for self-care, not performance: it is kept separate from task and productivity metrics. "
            "Removing an item keeps its past records."
        )

        wb_items = list_wellbeing_items()
        if wb_items:
            for item in wb_items:
                wi_c1, wi_c2 = st.columns([8, 1], vertical_alignment="bottom")
                wi_c1.text_input(
                    "Checklist item", value=item.label,
                    key=f"wb_item_label_{item.id}", label_visibility="collapsed",
                )
                if wi_c2.button("", key=f"wb_item_del_{item.id}", icon=":material/delete:", help="Remove from checklist"):
                    delete_wellbeing_item(item.id)
                    set_save_confirmation("wellbeing_items", "Checklist item removed successfully.")
                    st.rerun()

            if st.button("Save Checklist Items", type="primary"):
                edited = {item.id: st.session_state.get(f"wb_item_label_{item.id}", item.label).strip() for item in wb_items}
                if any(not label for label in edited.values()):
                    st.error("Checklist item cannot be empty.")
                else:
                    for item in wb_items:
                        if edited[item.id] != item.label:
                            update_wellbeing_item(item.id, edited[item.id])
                    set_save_confirmation("wellbeing_items", "Wellbeing checklist saved successfully.")
                    st.rerun()

            render_save_confirmation("wellbeing_items")
        else:
            st.info("Your checklist is empty. Add an item below.")

        st.markdown("#### Add a checklist item")
        with st.form("add_wellbeing_item_form", clear_on_submit=True):
            new_wb_label = st.text_input("New item", placeholder="e.g. Call a friend or family member")
            if st.form_submit_button("Add Item"):
                try:
                    add_wellbeing_item(new_wb_label)
                    set_save_confirmation("wellbeing_add", "Checklist item added successfully.")
                    st.rerun()
                except ValueError as exc:
                    st.error(str(exc))

        render_save_confirmation("wellbeing_add")


# ===========================================================================
# PAGE: PERSONAL ANALYTICS (Part 11)
# ===========================================================================
elif nav_selection == "📊 Personal Analytics":
    render_personal_analytics_page()


# ===========================================================================
# PAGE: ROUTINE TEMPLATES (Part 10G)
# ===========================================================================
elif nav_selection == "📚 Routine Templates":
    st.header("📚 Routine Templates")
    st.caption(
        "Find a routine that fits the life you want to live. Templates are illustrative "
        "starting points, not verified schedules of specific people."
    )

    templates = list_templates()
    if not any(t["key"] == st.session_state.get("rt_selected") for t in templates):
        st.session_state["rt_selected"] = templates[0]["key"]
    selected_key = st.session_state["rt_selected"]

    def render_template_cards(items: list[dict[str, Any]]) -> None:
        cols = st.columns(3)
        for i, t in enumerate(items):
            with cols[i % 3], st.container(border=True):
                is_sel = t["key"] == selected_key
                check = " :green[:material/check_circle:]" if is_sel else ""
                st.markdown(f"{t['icon']} **{t['name']}**{check}")
                st.caption(t["description"])
                b1, b2 = st.columns([3, 1]) if not t["builtin"] else (st.container(), None)
                if b1.button("Selected" if is_sel else "Preview", key=f"rt_pick_{t['key']}",
                             disabled=is_sel, width="stretch"):
                    st.session_state["rt_selected"] = t["key"]
                    st.rerun()
                if b2 is not None and b2.button("", key=f"rt_del_{t['key']}", icon=":material/delete:",
                                                help="Delete this saved template (applied routines are kept)"):
                    delete_my_template(t["id"])
                    set_save_confirmation("routine_templates", "Template deleted successfully.")
                    st.rerun()

    render_template_cards([t for t in templates if t["builtin"]])
    my_templates = [t for t in templates if not t["builtin"]]
    if my_templates:
        st.markdown("#### My Templates")
        render_template_cards(my_templates)
    render_save_confirmation("routine_templates")

    # -----------------------------------------------------------------------
    # Preview & customize
    # -----------------------------------------------------------------------
    template = next(t for t in templates if t["key"] == selected_key)
    st.divider()
    st.subheader(f"{template['name']} — Preview")
    st.caption(
        "Select the activities you want and adjust names, times, durations, and priorities. "
        "Wake-up, bedtime, lunch, and dinner map onto your Planning Preferences instead of becoming tasks."
    )

    kind_by_label = {v: k for k, v in KIND_LABELS.items()}
    editor_df = pd.DataFrame([
        {
            "Include": True,
            "Time": datetime.strptime(a["start_time"], "%H:%M").time(),
            "Activity": a["name"],
            "Minutes": a.get("duration_minutes"),
            "Category": a.get("category"),
            "Priority": a.get("priority", "medium"),
            "Fixed": bool(a.get("is_fixed")),
            "Type": KIND_LABELS[a.get("kind", "activity")],
        }
        for a in template["activities"]
    ])
    edited_df = st.data_editor(
        editor_df,
        key=f"rt_editor_{selected_key}",
        hide_index=True,
        width="stretch",
        num_rows="dynamic",
        column_config={
            "Include": st.column_config.CheckboxColumn("✓", width="small", default=True),
            "Time": st.column_config.TimeColumn("Time", format="HH:mm", step=300, required=True),
            "Activity": st.column_config.TextColumn("Activity", required=True),
            "Minutes": st.column_config.NumberColumn("Minutes", min_value=1, max_value=1440, step=5),
            "Category": st.column_config.TextColumn("Category"),
            "Priority": st.column_config.SelectboxColumn("Priority", options=["low", "medium", "high"], default="medium"),
            "Fixed": st.column_config.CheckboxColumn("🔒 Fixed", help="Fixed activities are never moved by the Smart Planner", default=False),
            "Type": st.column_config.SelectboxColumn("Type", options=list(KIND_LABELS.values()), default="Activity"),
        },
    )

    def _cell(value):
        return None if value is None or (not isinstance(value, (list, dict)) and pd.isna(value)) else value

    rt_activities = []
    for row in edited_df.to_dict("records"):
        name = _cell(row.get("Activity"))
        if not name or not str(name).strip():
            continue
        t_val = _cell(row.get("Time"))
        minutes = _cell(row.get("Minutes"))
        rt_activities.append(RoutineActivity(
            name=str(name).strip(),
            start_time=t_val.strftime("%H:%M") if t_val is not None else "",
            duration_minutes=int(minutes) if minutes is not None else None,
            category=_cell(row.get("Category")),
            priority=_cell(row.get("Priority")) or "medium",
            is_fixed=bool(_cell(row.get("Fixed"))),
            kind=kind_by_label.get(_cell(row.get("Type")) or "Activity", "activity"),
            include=bool(_cell(row.get("Include"))),
        ))

    rt_name = st.text_input("Routine name", value=template["name"], key=f"rt_name_{selected_key}")
    repeat_mode = st.radio(
        "Apply routine to", list(REPEAT_LABELS), format_func=REPEAT_LABELS.get,
        index=2, horizontal=True, key="rt_repeat",
    )
    rt_weekdays: list[int] = []
    if repeat_mode == "custom":
        rt_weekdays = st.pills(
            "Days", list(range(7)), format_func=lambda d: WEEKDAY_SHORT[d],
            selection_mode="multi", default=[0, 2, 4], key="rt_days",
        ) or []
    dc1, dc2, _dc3 = st.columns([1, 1, 2])
    rt_start = dc1.date_input("Date" if repeat_mode == "today" else "Start date", value=date.today(), key="rt_start")
    rt_end = None
    if repeat_mode != "today":
        with dc2:
            if st.toggle("Set end date", key="rt_has_end"):
                rt_end = st.date_input("End date", value=rt_start + timedelta(days=30), key="rt_end")

    rt_request = RoutineRequest(
        template_key=selected_key,
        name=rt_name,
        activities=rt_activities,
        repeat_mode=repeat_mode,
        weekdays=list(rt_weekdays),
        start_date=rt_start,
        end_date=rt_end,
    )

    plan = None
    try:
        # First pass lists preference changes; approvals then shape the real plan.
        base_plan = build_application_plan(rt_request)
        pref_key = lambda c: f"rt_pref_{selected_key}_{c.key}"  # noqa: E731
        approved = {
            c.key for c in base_plan.preference_changes
            if st.session_state.get(pref_key(c), not c.overwrites)
        }
        plan = build_application_plan(rt_request, approved)
    except ValueError as exc:
        st.error(str(exc))

    if plan is not None:
        if plan.preference_changes:
            st.markdown("**Planning Preferences**")
            st.caption("Your existing settings are kept unless you approve a change here.")
            for c in plan.preference_changes:
                verb = "Update" if c.overwrites else "Set"
                current = c.current or "not set"
                st.checkbox(
                    f"{verb} {c.label.lower()}: {current} → {c.proposed}",
                    value=not c.overwrites,
                    key=pref_key(c),
                )

        st.markdown(
            f"**{plan.activity_count} activities** will be added as **{len(plan.tasks)} task(s)** · "
            f"{REPEAT_LABELS[repeat_mode] if repeat_mode != 'custom' else ', '.join(WEEKDAY_SHORT[d] for d in sorted(rt_weekdays))}"
            f" · from {rt_start:%b %d, %Y}" + (f" to {rt_end:%b %d, %Y}" if rt_end else "")
        )
        for a, reason in plan.skipped:
            st.caption(f"⏭️ {a.name} — {reason}")

        ack_conflicts = True
        if plan.conflicts:
            st.warning("**Scheduling conflicts found**\n\n" + "\n".join(f"- {c}" for c in plan.conflicts))
            ack_conflicts = st.checkbox("I reviewed these conflicts and want to apply anyway", key="rt_ack_conflicts")

        allow_dup = True
        if plan.duplicate_of:
            d = plan.duplicate_of
            st.warning(
                f"**{d['name']}** is already applied ({d['repeat_label']}, from {d['start_date']}). "
                "Applying it again may duplicate activities."
            )
            allow_dup = st.checkbox("Apply it again anyway", key="rt_allow_dup")

        if st.button("Apply Selected Routine", type="primary", width="stretch",
                     disabled=not (ack_conflicts and allow_dup) or (not plan.tasks and not approved)):
            try:
                rid = apply_routine(
                    rt_request, approved,
                    acknowledge_conflicts=ack_conflicts, allow_duplicate=allow_dup,
                )
                st.session_state["rt_last_applied"] = rid
                set_save_confirmation("routine_apply", "Routine applied successfully. It now appears in your Daily Schedule.")
                st.rerun()
            except ValueError as exc:
                st.error(str(exc))

        render_save_confirmation("routine_apply")
        last_id = st.session_state.get("rt_last_applied")
        last = get_applied_routine(last_id) if last_id else None
        if last and not last["has_history"]:
            if st.button(f"Undo applying “{last['name']}”", icon=":material/undo:", key="rt_undo_last"):
                undo_apply(last_id)
                st.session_state.pop("rt_last_applied", None)
                set_save_confirmation("routine_apply", "Routine application undone.")
                st.rerun()

    with st.expander("Save as My Template"):
        mt_name = st.text_input("Template name", value=f"My {template['name']}" if template["builtin"] else template["name"],
                                key=f"rt_mt_name_{selected_key}")
        mt_desc = st.text_input("Description (optional)", key=f"rt_mt_desc_{selected_key}")
        mt_overwrite = st.checkbox("Replace an existing template with the same name", key=f"rt_mt_over_{selected_key}")
        if st.button("Save Template", key=f"rt_mt_save_{selected_key}"):
            try:
                new_key = save_my_template(mt_name, rt_activities, description=mt_desc or None, overwrite=mt_overwrite)
                st.session_state["rt_selected"] = new_key
                set_save_confirmation("my_template", "Template saved successfully.")
                st.rerun()
            except ValueError as exc:
                st.error(str(exc))
        render_save_confirmation("my_template")

    # -----------------------------------------------------------------------
    # Applied routine management
    # -----------------------------------------------------------------------
    st.divider()
    ar_h1, ar_h2 = st.columns([3, 1], vertical_alignment="bottom")
    ar_h1.subheader("Applied Routines")
    show_removed = ar_h2.toggle("Show removed", key="rt_show_removed")
    render_save_confirmation("routine_manage")

    applied = list_applied_routines(include_removed=show_removed)
    if not applied:
        st.info("No routines applied yet. Preview a template above and apply it.")

    STATUS_BADGES = {
        "active": ":green-badge[Active]",
        "paused": ":orange-badge[Paused]",
        "removed": ":gray-badge[Removed]",
    }
    for r in applied:
        rid = r["id"]
        with st.container(border=True):
            info_col, act_col = st.columns([3, 2], vertical_alignment="center")
            with info_col:
                st.markdown(f"**{r['name']}** {STATUS_BADGES[r['status']]}")
                if r["repeat_mode"] == "today":
                    period = r["start_date"]
                else:
                    period = f"{r['start_date']} → {r['end_date'] or 'ongoing'}"
                st.caption(
                    f"{r['repeat_label']} · {period} · {len(r['task_ids'])} linked task(s) · "
                    f"{r['completed_count']} completed"
                )
                if r["status"] == "paused":
                    resume_note = f" · resumes automatically on {r['paused_until']}" if r["paused_until"] else ""
                    st.caption(f"⏸️ Paused since {r['paused_from']}{resume_note}")

            with act_col, st.container(horizontal=True):
                if r["status"] == "active" and r["repeat_mode"] != "today":
                    with st.popover("Pause", icon=":material/pause:"):
                        st.caption("Future pending activities are removed. Completed history is kept.")
                        auto = st.toggle("Resume automatically", key=f"rt_auto_{rid}")
                        resume_on = None
                        if auto:
                            resume_on = st.date_input("Resume on", value=date.today() + timedelta(days=7), key=f"rt_resume_on_{rid}")
                        if st.button("Pause routine", key=f"rt_pause_{rid}", type="primary"):
                            try:
                                pause_routine(rid, resume_on=resume_on)
                                set_save_confirmation("routine_manage", f"“{r['name']}” paused successfully.")
                                st.rerun()
                            except ValueError as exc:
                                st.error(str(exc))
                if r["status"] == "paused":
                    if st.button("Resume", key=f"rt_resume_{rid}", icon=":material/play_arrow:"):
                        try:
                            resume_routine(rid)
                            set_save_confirmation("routine_manage", f"“{r['name']}” resumed successfully.")
                            st.rerun()
                        except ValueError as exc:
                            st.error(str(exc))
                if r["status"] != "removed":
                    with st.popover("Remove", icon=":material/delete:"):
                        st.caption(
                            "Removes this routine's activities from today onward. Past and completed "
                            "activities and your other tasks are kept."
                        )
                        if st.button("Remove routine", key=f"rt_remove_{rid}", type="primary"):
                            remove_routine(rid)
                            set_save_confirmation("routine_manage", f"“{r['name']}” removed successfully.")
                            st.rerun()
                if r["status"] != "removed" and not r["has_history"]:
                    if st.button("Undo", key=f"rt_undo_{rid}", icon=":material/undo:",
                                 help="Delete everything this routine created and restore changed preferences"):
                        undo_apply(rid)
                        set_save_confirmation("routine_manage", f"“{r['name']}” undone successfully.")
                        st.rerun()

            if r["status"] == "active":
                with st.expander("Edit routine"):
                    new_name = st.text_input("Routine name", value=r["name"], key=f"rt_rename_{rid}")
                    current_tasks = get_current_routine_tasks(rid)
                    edit_df = pd.DataFrame([
                        {
                            "task_id": t.id,
                            "Time": datetime.strptime(t.preferred_time, "%H:%M").time() if t.preferred_time else None,
                            "Activity": t.title,
                            "Minutes": t.estimated_minutes,
                            "Priority": t.priority,
                            "Fixed": bool(t.is_fixed),
                            "Repeats": WEEKDAY_SHORT[t.recurrence_weekday] if t.recurrence_rule == "weekly" else t.recurrence_rule.replace("none", "once"),
                        }
                        for t in current_tasks
                    ])
                    if current_tasks:
                        edited_tasks = st.data_editor(
                            edit_df,
                            key=f"rt_edit_tasks_{rid}",
                            hide_index=True,
                            width="stretch",
                            disabled=["task_id", "Repeats"],
                            column_order=["Time", "Activity", "Minutes", "Priority", "Fixed", "Repeats"],
                            column_config={
                                "Time": st.column_config.TimeColumn("Time", format="HH:mm", step=300, required=True),
                                "Activity": st.column_config.TextColumn("Activity", required=True),
                                "Minutes": st.column_config.NumberColumn("Minutes", min_value=1, max_value=1440, step=5, required=True),
                                "Priority": st.column_config.SelectboxColumn("Priority", options=["low", "medium", "high"], required=True),
                                "Fixed": st.column_config.CheckboxColumn("🔒 Fixed"),
                            },
                        )
                    if st.button("Save Routine Changes", key=f"rt_save_edit_{rid}", type="primary"):
                        try:
                            if new_name.strip() != r["name"]:
                                rename_applied_routine(rid, new_name)
                            if current_tasks:
                                originals = {t.id: t for t in current_tasks}
                                for row in edited_tasks.to_dict("records"):
                                    t = originals[int(row["task_id"])]
                                    changes = {}
                                    new_time = row["Time"].strftime("%H:%M") if _cell(row["Time"]) is not None else t.preferred_time
                                    if new_time != t.preferred_time:
                                        changes["preferred_time"] = new_time
                                    if str(row["Activity"]).strip() != t.title:
                                        changes["title"] = str(row["Activity"]).strip()
                                    if _cell(row["Minutes"]) is not None and int(row["Minutes"]) != t.estimated_minutes:
                                        changes["estimated_minutes"] = int(row["Minutes"])
                                    if row["Priority"] != t.priority:
                                        changes["priority"] = row["Priority"]
                                    if bool(row["Fixed"]) != bool(t.is_fixed):
                                        changes["is_fixed"] = bool(row["Fixed"])
                                    if changes:
                                        update_routine_activity(rid, t.id, changes)
                            set_save_confirmation("routine_manage", "Routine updated successfully.")
                            st.rerun()
                        except ValueError as exc:
                            st.error(str(exc))


# ===========================================================================
# PAGE 3: SMART PLANNER (Part 09: Mathematical Optimization Engine)
# ===========================================================================
elif nav_selection == "🧠 Smart Planner":
    st.header("🧠 Smart Planner (Math Optimization Engine)")
    st.caption("Automatically compute an optimal, constraint-safe daily schedule using Google OR-Tools CP-SAT.")

    if "smart_planner_applied_msg" in st.session_state:
        st.success(st.session_state.pop("smart_planner_applied_msg"))

    # 1. Planning Date Selector
    col_d1, col_d2 = st.columns([2, 3])
    with col_d1:
        plan_date = st.date_input("Target Planning Date", value=date.today(), key="smart_plan_date")

    # 2. Build Fresh Planning Context
    ctx = build_planning_context(plan_date)

    with col_d2:
        user_prof = ctx.profile
        roles_str = ", ".join([VALID_ROLES.get(r, r) for r in user_prof.get("roles", [])]) or "None"
        st.info(f"👤 **{user_prof.get('display_name') or 'Default Profile'}** · Roles: {roles_str} · Timezone: `{user_prof.get('timezone', 'UTC')}`")

    # 3. Available Planning Capacity & Commitments Overview
    c_m1, c_m2, c_m3, c_m4 = st.columns(4)
    daily_cap = ctx.scheduling_constraints.get("configured_daily_capacity_minutes", 0)
    c_m1.metric("Daily Configured Capacity", f"{daily_cap} min", f"{daily_cap / 60:.1f} hrs")
    c_m2.metric("Fixed Commitments", f"{len(ctx.fixed_commitments)} activities")
    c_m3.metric("Flexible Scheduled", f"{len(ctx.flexible_tasks)} activities")
    c_m4.metric("Unscheduled Backlog", f"{len(ctx.unscheduled_tasks)} activities")

    # Active Goals pill display
    if ctx.active_goals:
        goal_labels = [f"🎯 {g['title']} ({g['target_minutes_per_week']}m/wk)" for g in ctx.active_goals]
        st.caption("Active Goals: " + " · ".join(goal_labels))

    st.divider()

    # 4. Planning Configuration & Strategy Selector
    st.subheader("Optimization Controls")
    c_opt1, c_opt2 = st.columns([2, 3])
    with c_opt1:
        strategy_choice = st.selectbox(
            "Planning Strategy",
            ["balanced", "priority_first", "goal_oriented"],
            index=0,
            format_func=lambda s: {
                "balanced": "⚖️ Balanced (Priority + Goals + Focus Periods)",
                "priority_first": "🔥 Priority-First (High & Urgent Tasks First)",
                "goal_oriented": "🎯 Goal-Oriented (Maximize Goal Allocations)",
            }.get(s, s),
            help="Select the objective weight profile used by the CP-SAT solver.",
        )
    with c_opt2:
        with st.expander("Advanced Optimization Parameters", expanded=False):
            max_runtime = st.slider("Max Solver Runtime (seconds)", min_value=1.0, max_value=30.0, value=10.0, step=1.0)
            include_unscheduled = st.checkbox("Include unscheduled activities from backlog", value=True)
            allow_moving = st.checkbox("Allow moving existing flexible activities", value=True)
            respect_buffers = st.checkbox("Enforce transition buffers between activities", value=True)
            respect_focus = st.checkbox("Reward preferred focus periods", value=True)
            respect_meals = st.checkbox("Protect lunch and dinner routines", value=True)

    if st.button("⚡ Optimize My Schedule", type="primary", use_container_width=True):
        config = OptimizationConfig(
            planning_date=plan_date.isoformat(),
            max_solver_runtime_seconds=float(max_runtime),
            planning_strategy=strategy_choice,
            allow_moving_flexible_activities=allow_moving,
            include_unscheduled_activities=include_unscheduled,
            respect_buffers=respect_buffers,
            respect_focus_periods=respect_focus,
            respect_meal_breaks=respect_meals,
        )

        with st.spinner("Solving mathematical scheduling model with Google OR-Tools CP-SAT..."):
            result = optimize_daily_schedule(ctx, config=config)

        # Cache in session state
        st.session_state["smart_planner_result"] = result
        st.session_state["smart_planner_proposals"] = result.proposed_schedule
        st.session_state["smart_planner_excluded"] = set()
        st.session_state["smart_planner_time_adjustments"] = {}
        st.session_state["smart_planner_date_str"] = plan_date.isoformat()

    # 5. Render Optimization Results
    if "smart_planner_result" in st.session_state:
        res: OptimizationResult = st.session_state["smart_planner_result"]
        proposals: list[ScheduleProposal] = st.session_state.get("smart_planner_proposals", [])
        excluded_ids: set[int] = st.session_state.get("smart_planner_excluded", set())
        time_adjustments: dict[int, str] = st.session_state.get("smart_planner_time_adjustments", {})

        st.divider()
        st.subheader("Optimization Results & Proposed Schedule")

        # Status Banner
        status_color = "🟢" if res.solver_status == "OPTIMAL" else ("🟡" if res.solver_status == "FEASIBLE" else "🔴")
        diag = res.diagnostics
        st.markdown(
            f"### {status_color} Solver Status: **{res.solver_status}**  \n"
            f"**Runtime**: `{res.runtime_seconds:.3f}s` · **Variables**: `{diag.num_variables}` · **Constraints**: `{diag.num_constraints}`"
            + (f" · **Objective Score**: `{res.objective_score:.0f}`" if res.objective_score is not None else "")
        )

        if diag.conflicts:
            for conf in diag.conflicts:
                st.error(f"❌ Constraint Violation: {conf}")

        # Metrics Row
        r_c1, r_c2, r_c3 = st.columns(3)
        r_c1.metric("Planned Duration", f"{res.planned_activity_minutes} min", f"{res.planned_activity_minutes / 60:.1f} hrs")
        r_c2.metric("Remaining Available Capacity", f"{res.remaining_capacity_minutes} min", f"{res.remaining_capacity_minutes / 60:.1f} hrs")
        goal_mins = sum(res.goal_contributions.values())
        r_c3.metric("Goal Contribution", f"{goal_mins} min", f"{len(res.goal_contributions)} active goals")

        # Tabs: Proposed Schedule vs Comparison vs Diagnostics
        tab_prop, tab_comp, tab_unsch = st.tabs([
            "📋 Proposed Schedule & Adjustments",
            "⚖️ Before & After Comparison",
            "🔍 Unscheduled Activities & Diagnostics",
        ])

        with tab_prop:
            st.markdown("#### Review, Adjust, or Exclude Proposals")
            st.caption("Uncheck activities you wish to exclude, or fine-tune proposed start times before approval.")

            if not proposals:
                st.info("No flexible activities were proposed for scheduling.")
            else:
                for idx, p in enumerate(proposals):
                    key_id = p.occurrence_id if p.occurrence_id is not None else -p.task_id
                    is_excluded = key_id in excluded_ids

                    with st.container(border=True):
                        p_col1, p_col2, p_col3 = st.columns([1, 4, 2])
                        with p_col1:
                            include_checked = st.checkbox(
                                "Include",
                                value=not is_excluded,
                                key=f"prop_inc_{idx}_{key_id}",
                                label_visibility="collapsed",
                            )
                            if include_checked == is_excluded:
                                if include_checked:
                                    excluded_ids.discard(key_id)
                                else:
                                    excluded_ids.add(key_id)
                                st.session_state["smart_planner_excluded"] = excluded_ids
                                st.rerun()

                        with p_col2:
                            strike = "~~" if is_excluded else ""
                            st.markdown(f"**{strike}{p.priority.capitalize()} Priority · {p.duration_minutes} min{strike}**")
                            st.caption(f"_{p.reason}_")

                        with p_col3:
                            curr_val = time_adjustments.get(key_id, p.proposed_start_time or "")
                            new_time = st.text_input(
                                "Start Time",
                                value=curr_val,
                                key=f"prop_time_{idx}_{key_id}",
                                disabled=is_excluded,
                            )
                            if new_time != curr_val:
                                time_adjustments[key_id] = new_time
                                st.session_state["smart_planner_time_adjustments"] = time_adjustments

        with tab_comp:
            st.markdown("#### Schedule Timeline Comparison")
            col_before, col_after = st.columns(2)
            with col_before:
                st.markdown("##### 📅 Current Schedule (Before)")
                cur_occs = [dict(o) if not isinstance(o, dict) else o for o in get_occurrences(plan_date)]
                cur_tl = compute_integrated_daily_timeline(plan_date, cur_occs)
                if not cur_tl["combined_timeline"]:
                    st.write("_No occurrences currently scheduled for this date._")
                else:
                    for item in cur_tl["combined_timeline"]:
                        if item.get("is_routine"):
                            render_routine_card(item)
                        else:
                            fixed_tag = " `[FIXED]`" if bool(item.get("is_fixed")) else " `[FLEXIBLE]`"
                            st.write(f"- **{item['start_time']}–{item['end_time']}**: {item['title']} ({item.get('priority', 'medium')}){fixed_tag}")

            with col_after:
                st.markdown("##### 🚀 Proposed Schedule (After)")
                active_props = [
                    p for p in proposals
                    if (p.occurrence_id if p.occurrence_id is not None else -p.task_id) not in excluded_ids
                ]
                fixed_occs = [o for o in cur_occs if o.get("is_fixed")]
                prop_tl = compute_integrated_daily_timeline(plan_date, active_props + fixed_occs)
                for item in prop_tl["combined_timeline"]:
                    if item.get("is_routine"):
                        render_routine_card(item)
                    else:
                        fixed_tag = " `[FIXED]`" if bool(item.get("is_fixed")) else " `[PROPOSED]`"
                        st.write(f"- **{item['start_time']}–{item['end_time']}**: {item['title']}{fixed_tag}")

        with tab_unsch:
            st.markdown("#### Unscheduled Activities")
            if not res.unscheduled_activities:
                st.success("🎉 All candidate activities were successfully scheduled!")
            else:
                for u in res.unscheduled_activities:
                    with st.container(border=True):
                        st.markdown(f"**{u.title}** ({u.duration_minutes} min · {u.priority.capitalize()} priority)")
                        st.write(f"Reason: _{u.reason}_")

            st.markdown("#### Solver Diagnostics")
            st.json(res.diagnostics.to_dict())

        st.divider()

        # Action Buttons
        act_c1, act_c2, act_c3 = st.columns([3, 2, 2])
        with act_c1:
            approve_disabled = (len(diag.conflicts) > 0) or (len(proposals) == 0)
            if st.button("✅ Approve & Apply Schedule", type="primary", disabled=approve_disabled, use_container_width=True):
                # Prepare final proposals
                final_proposals: list[ScheduleProposal] = []
                for p in proposals:
                    key_id = p.occurrence_id if p.occurrence_id is not None else -p.task_id
                    if key_id in excluded_ids:
                        continue
                    adjusted_start = time_adjustments.get(key_id, p.proposed_start_time)
                    dur = p.duration_minutes or 30
                    adjusted_end = p.proposed_end_time
                    if adjusted_start:
                        try:
                            s_dt = datetime.strptime(adjusted_start, "%H:%M")
                            adjusted_end = (s_dt + timedelta(minutes=dur)).strftime("%H:%M")
                        except ValueError:
                            pass

                    final_proposals.append(
                        ScheduleProposal(
                            task_id=p.task_id,
                            occurrence_id=p.occurrence_id,
                            proposed_date=p.proposed_date,
                            proposed_start_time=adjusted_start,
                            proposed_end_time=adjusted_end,
                            duration_minutes=dur,
                            priority=p.priority,
                            reason=p.reason,
                            is_fixed=p.is_fixed,
                        )
                    )

                # Revalidate against fresh DB state (Exercise 06)
                is_valid, rejection_errors = validate_proposals_against_current_db(final_proposals)
                if not is_valid:
                    st.error("Stale schedule rejected! Underlying database state changed:")
                    for err in rejection_errors:
                        st.error(f"- {err}")
                else:
                    try:
                        written = apply_proposals(final_proposals)
                        st.session_state["smart_planner_applied_msg"] = f"🎉 Successfully applied {written} schedule proposal(s) to {plan_date}!"
                        st.session_state.pop("smart_planner_result", None)
                        st.session_state.pop("smart_planner_proposals", None)
                        st.session_state.pop("smart_planner_excluded", None)
                        st.session_state.pop("smart_planner_time_adjustments", None)
                        st.rerun()
                    except ValueError as e:
                        st.error(f"Failed to apply proposals: {str(e)}")

        with act_c2:
            if st.button("🔄 Regenerate", use_container_width=True):
                st.session_state.pop("smart_planner_result", None)
                st.rerun()

        with act_c3:
            if st.button("❌ Discard Proposals", use_container_width=True):
                st.session_state.pop("smart_planner_result", None)
                st.session_state.pop("smart_planner_proposals", None)
                st.session_state.pop("smart_planner_excluded", None)
                st.session_state.pop("smart_planner_time_adjustments", None)
                st.rerun()

# ===========================================================================
# PAGE 4: AI PLANNER (Part 10)
# ===========================================================================
elif nav_selection == "✨ AI Planner":
    from app.ai_ui import render_ai_planner_page
    render_ai_planner_page()

