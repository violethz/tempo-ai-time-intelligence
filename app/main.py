"""
Run with:
    python -m streamlit run app/main.py
"""

import streamlit as st
from datetime import date, time

from app.history import complete_occurrence, reopen_occurrence, skip_occurrence
from app.models import TaskCreate
from app.recurrence import generate_occurrences, get_occurrences
from app.scheduling import (
    compute_daily_metrics,
    detect_conflicts,
    reschedule_occurrence,
)
from app.tasks import create_task, archive_task, delete_task, get_task, update_task

st.set_page_config(page_title="Tempo - Personal AI Time Manager", layout="wide")

st.title("Tempo")
st.caption("Your personal AI time manager")

st.write(f"Today's date: {date.today()}")

selected_date = st.sidebar.date_input("Select a date", value=date.today())

generate_occurrences(selected_date, selected_date)
occurrences = get_occurrences(selected_date)

total_tasks = len(occurrences)
completed_tasks = sum(1 for o in occurrences if o["status"] == "completed")
progress = (completed_tasks / total_tasks * 100) if total_tasks else 0

st.subheader(f"Schedule for {selected_date:%A, %B %d, %Y}")

# ---------------------------------------------------------------------------
# Daily planning metrics  (Ex05)
# ---------------------------------------------------------------------------

metrics = compute_daily_metrics(selected_date)

col1, col2, col3, col4 = st.columns(4)
col1.metric("Total tasks", metrics.total_tasks)
col2.metric("Completed", metrics.completed_tasks)
col3.metric("Progress", f"{metrics.completion_pct:.0f}%")
col4.metric("Remaining", f"{metrics.remaining_planned_minutes} min")

col5, col6, col7 = st.columns(3)
col5.metric("Planned time", f"{metrics.total_planned_minutes} min")
col6.metric("Conflicts", metrics.conflict_count)
col7.metric("Unscheduled", metrics.unscheduled_count)

# Conflict banner
conflicts = detect_conflicts(selected_date)
if conflicts:
    conflict_lines = []
    for a, b in conflicts:
        conflict_lines.append(
            f"**{a['title']}** ({a['start_time']}–{a['end_time']}) "
            f"overlaps with **{b['title']}** ({b['start_time']}–{b['end_time']})"
        )
    st.warning(
        "⚠️ **Schedule conflicts detected** — review and adjust if needed:\n\n"
        + "\n\n".join(f"- {line}" for line in conflict_lines)
    )
    with st.expander("Acknowledge conflicts"):
        st.info(
            "These conflicts are shown for your review. "
            "You can intentionally keep overlapping tasks (e.g. background listening "
            "while working) by dismissing this notice."
        )
        if st.button("I've reviewed the conflicts"):
            st.success("Conflicts acknowledged. Your schedule remains unchanged.")


WEEKDAY_NAMES = [
    "Monday", "Tuesday", "Wednesday", "Thursday",
    "Friday", "Saturday", "Sunday",
]


def format_time_range(start, end):
    """Return 'HH:MM–HH:MM' or just 'HH:MM' if no end, or '' if neither."""
    if not start:
        return ""
    start_str = str(start)[:5]
    if end:
        return f"{start_str}–{str(end)[:5]}"
    return start_str


def format_start_time(value):
    """Return HH:MM for a start time, or 'Unscheduled' when there is none."""
    if not value:
        return "Unscheduled"
    if hasattr(value, "strftime"):
        return value.strftime("%H:%M")
    return str(value)[:5]


# ---------------------------------------------------------------------------
# Dialogs
# ---------------------------------------------------------------------------

@st.dialog("Edit task")
def edit_task_dialog(task_id):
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
    new_category = st.text_input(
        "Category",
        value=task.category or "",
        help="Optional category (e.g., work, health, project).",
    )

    priority_options = ["low", "medium", "high"]
    new_priority = st.selectbox(
        "Priority",
        priority_options,
        index=priority_options.index(task.priority),
        format_func=str.capitalize,
    )

    new_estimated_minutes = st.number_input(
        "Duration (minutes)",
        min_value=1,
        max_value=1440,
        value=task.estimated_minutes or 30,
        step=5,
    )

    has_preferred_time = st.checkbox(
        "Set a preferred time",
        value=task.preferred_time is not None,
        key=f"edit_has_pref_{task_id}",
    )
    new_preferred_time = None
    if has_preferred_time:
        default_time = time(9, 0)
        if task.preferred_time:
            parts = task.preferred_time.split(":")
            default_time = time(int(parts[0]), int(parts[1]))
        new_preferred_time = st.time_input(
            "Preferred time",
            value=default_time,
            key=f"edit_pref_time_{task_id}",
        )

    # Task type is read-only — switching between one_time/recurring is
    # complex and would require rewriting the occurrence model.
    st.text_input(
        "Task type",
        value="One-time" if task.task_type == "one_time" else "Recurring",
        disabled=True,
        help="Task type cannot be changed after creation.",
    )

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

    if save_col.button("Save", type="primary", use_container_width=True):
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

        if new_priority != task.priority:
            changes["priority"] = new_priority

        if new_estimated_minutes != task.estimated_minutes:
            changes["estimated_minutes"] = int(new_estimated_minutes)

        pref_time_str = (
            new_preferred_time.strftime("%H:%M")
            if new_preferred_time is not None
            else None
        )
        if pref_time_str != task.preferred_time:
            changes["preferred_time"] = pref_time_str

        if task.task_type == "recurring":
            if new_recurrence_rule != task.recurrence_rule:
                changes["recurrence_rule"] = new_recurrence_rule

            if new_recurrence_weekday != task.recurrence_weekday:
                changes["recurrence_weekday"] = new_recurrence_weekday

            start_str = (
                new_start_date.isoformat() if new_start_date else None
            )
            if start_str != task.start_date:
                changes["start_date"] = start_str

            end_str = new_end_date.isoformat() if new_end_date else None
            if end_str != task.end_date:
                changes["end_date"] = end_str

        if not changes:
            st.info("No changes detected.")
            return

        try:
            update_task(task_id, changes)
        except ValueError as exc:
            st.error(str(exc))
        else:
            st.session_state["task_updated"] = True
            st.rerun()

    if cancel_col.button("Cancel", use_container_width=True):
        st.rerun()


@st.dialog("Reschedule occurrence")
def reschedule_occurrence_dialog(occurrence_id, task_title, current_date,
                                  current_start, current_duration):
    """Allow the user to move a single occurrence to a new date/time."""
    st.caption(f"Rescheduling: {task_title}")
    st.info(
        "Changes apply only to **this occurrence**. "
        "The recurring series is not affected."
    )

    # Date
    default_date = (
        date.fromisoformat(current_date) if current_date else date.today()
    )
    new_date = st.date_input("Date", value=default_date, key=f"rs_date_{occurrence_id}")

    # Start time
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

    # Duration
    new_duration = st.number_input(
        "Duration (minutes)",
        min_value=1,
        max_value=1440,
        value=current_duration or 30,
        step=5,
        key=f"rs_duration_{occurrence_id}",
    )

    save_col, cancel_col = st.columns(2)
    if save_col.button("Save", type="primary", use_container_width=True):
        try:
            reschedule_occurrence(
                occurrence_id,
                new_date=new_date.isoformat(),
                new_start_time=new_start.strftime("%H:%M") if new_start else None,
                new_duration_minutes=int(new_duration),
            )
        except ValueError as exc:
            st.error(str(exc))
        else:
            st.session_state["occurrence_rescheduled"] = True
            st.rerun()

    if cancel_col.button("Cancel", use_container_width=True):
        st.rerun()


@st.dialog("Delete task?")
def confirm_delete_task(task_id, task_title):
    """Permanently delete a task, its occurrences, and history."""
    st.error(
        f"⚠️ Are you sure you want to **permanently delete** "
        f"'{task_title}'?"
    )

    st.caption(
        "This will permanently remove the task, all its occurrences, "
        "and completion history. This action cannot be undone."
    )

    confirm_col, cancel_col = st.columns(2)

    if confirm_col.button(
        "Permanently delete",
        type="primary",
        use_container_width=True,
    ):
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
    """Archive a task, removing it from the active schedule."""
    st.warning(
        f"Are you sure you want to archive '{task_title}' "
        "and remove it from your active schedule?"
    )

    st.caption(
        "This will archive the entire task, including its recurring "
        "schedule. Existing completion history will be preserved."
    )

    confirm_col, cancel_col = st.columns(2)

    if confirm_col.button(
        "Yes, archive task",
        type="primary",
        use_container_width=True,
    ):
        try:
            archive_task(task_id)
        except ValueError as exc:
            st.error(str(exc))
        else:
            st.session_state["task_archived"] = True
            st.rerun()

    if cancel_col.button("Cancel", use_container_width=True):
        st.rerun()


# ---------------------------------------------------------------------------
# Success banners (shown after dialog actions trigger rerun)
# ---------------------------------------------------------------------------

if st.session_state.pop("task_updated", False):
    st.success("Task updated successfully.")

if st.session_state.pop("task_deleted", False):
    st.success("Task permanently deleted.")

if st.session_state.pop("task_archived", False):
    st.success("Task archived successfully.")

if st.session_state.pop("occurrence_rescheduled", False):
    st.success("Occurrence rescheduled successfully.")


# ---------------------------------------------------------------------------
# Daily schedule (Ex02 – timeline)
# ---------------------------------------------------------------------------

# Card styling: pill buttons, green Complete, red-outlined Delete, and a
# right-aligned status badge. Scoped to the schedule cards via their keys.
st.markdown(
    """
    <style>
    [class*="st-key-card_"] button {
        border-radius: 999px; font-weight: 600; white-space: nowrap;
    }
    [class*="st-key-card_"] button p { white-space: nowrap; }

    /* Action row: one flex row, buttons keep a fixed size and wrap as a
       whole when the page gets narrow. */
    [class*="st-key-actions_"] {
        flex-direction: row !important;
        flex-wrap: wrap !important;
        gap: 0.5rem !important;
    }
    [class*="st-key-actions_"] > div {
        width: auto !important;
        flex: 0 0 auto !important;
    }
    [class*="st-key-actions_"] > [class*="st-key-complete_"],
    [class*="st-key-actions_"] > [class*="st-key-completed_"] { width: 9rem !important; }
    [class*="st-key-actions_"] > [class*="st-key-skip_"],
    [class*="st-key-actions_"] > [class*="st-key-skipped_"]  { width: 7rem !important; }
    [class*="st-key-actions_"] > [class*="st-key-edit_"]     { width: 6rem !important; }
    [class*="st-key-actions_"] > [class*="st-key-reschedule_"] { width: 9.5rem !important; }
    [class*="st-key-actions_"] > [class*="st-key-delete_"]   { width: 6.75rem !important; }
    [class*="st-key-actions_"] > [class*="st-key-archive_"]  { width: 7.5rem !important; }

    /* Green only once the occurrence is completed ("completed_" key). */
    [class*="st-key-card_"] [class*="st-key-completed_"] button {
        background-color: #16a34a; border-color: #16a34a; color: #ffffff;
    }
    [class*="st-key-card_"] [class*="st-key-completed_"] button p { color: #ffffff; }
    [class*="st-key-card_"] [class*="st-key-completed_"] button:hover {
        background-color: #15803d; border-color: #15803d; color: #ffffff;
    }

    /* Orange only once the occurrence is skipped ("skipped_" key). */
    [class*="st-key-card_"] [class*="st-key-skipped_"] button {
        background-color: #f59e0b; border-color: #f59e0b; color: #1f1300;
    }
    [class*="st-key-card_"] [class*="st-key-skipped_"] button p { color: #1f1300; }
    [class*="st-key-card_"] [class*="st-key-skipped_"] button:hover {
        background-color: #d97706; border-color: #d97706; color: #1f1300;
    }

    [class*="st-key-card_"] [class*="st-key-delete_"] button {
        background-color: transparent; border-color: #ef4444; color: #ef4444;
    }
    [class*="st-key-card_"] [class*="st-key-delete_"] button p { color: #ef4444; }
    [class*="st-key-card_"] [class*="st-key-delete_"] button:hover {
        background-color: rgba(239, 68, 68, 0.12);
        border-color: #ef4444; color: #ef4444;
    }

    [class*="st-key-badge_"] { display: flex; justify-content: flex-end; }
    </style>
    """,
    unsafe_allow_html=True,
)

STATUS_BADGES = {
    "pending": ":gray-badge[Pending]",
    "completed": ":green-badge[Completed]",
    "skipped": ":orange-badge[Skipped]",
}

PRIORITY_ICONS = {
    "high": "🔴",
    "medium": "🟡",
    "low": "🟢",
}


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


def render_occurrence_card(occurrence):
    """Render one task occurrence card in the daily timeline."""
    occ_id = occurrence["id"]
    task_id = occurrence["task_id"]
    status = occurrence["status"]

    title = occurrence["title"]
    if status == "completed":
        title = f"~~{title}~~"

    # Time range display (Ex02)
    start_t = occurrence["start_time"]
    end_t = occurrence.get("end_time") if hasattr(occurrence, "__getitem__") else None
    try:
        end_t = occurrence["end_time"]
    except (KeyError, TypeError):
        end_t = None

    time_range = format_time_range(start_t, end_t)

    # Meta line: time range · duration · category · priority
    meta = []
    if time_range:
        meta.append(time_range)
    minutes = get_field(occurrence, "estimated_minutes")
    if minutes:
        meta.append(f"{minutes} min")
    category = get_field(occurrence, "category")
    if category:
        meta.append(category)
    priority = str(occurrence["priority"])
    icon = PRIORITY_ICONS.get(priority, "")
    meta.append(f"{icon} {priority.capitalize()} priority")
    if get_field(occurrence, "task_type") == "recurring":
        meta.append("Recurring")

    with st.container(border=True, key=f"card_{occ_id}"):
        info_col, badge_col = st.columns([5, 1])

        with info_col:
            st.markdown(f"**{title}**")
            st.caption(" · ".join(meta))

        with badge_col:
            with st.container(key=f"badge_{occ_id}"):
                st.markdown(
                    STATUS_BADGES.get(
                        status, f":gray-badge[{str(status).capitalize()}]"
                    )
                )

        with st.container(key=f"actions_{occ_id}"):
            if status == "completed":
                if st.button(
                    "Completed",
                    key=f"completed_{occ_id}",
                    type="primary",
                    icon=":material/check:",
                    use_container_width=True,
                ):
                    run_status_action(reopen_occurrence, occ_id)
            else:
                if st.button(
                    "Complete",
                    key=f"complete_{occ_id}",
                    disabled=(status != "pending"),
                    use_container_width=True,
                ):
                    run_status_action(complete_occurrence, occ_id)

            if status == "skipped":
                if st.button(
                    "Skipped",
                    key=f"skipped_{occ_id}",
                    type="primary",
                    icon=":material/skip_next:",
                    use_container_width=True,
                ):
                    run_status_action(reopen_occurrence, occ_id)
            else:
                if st.button(
                    "Skip",
                    key=f"skip_{occ_id}",
                    disabled=(status != "pending"),
                    use_container_width=True,
                ):
                    run_status_action(skip_occurrence, occ_id)

            if st.button(
                "Edit",
                key=f"edit_{occ_id}",
                icon=":material/edit:",
                use_container_width=True,
            ):
                edit_task_dialog(task_id)

            # Reschedule button (Ex03) — only for pending occurrences
            if status == "pending":
                if st.button(
                    "Reschedule",
                    key=f"reschedule_{occ_id}",
                    icon=":material/schedule:",
                    use_container_width=True,
                ):
                    reschedule_occurrence_dialog(
                        occurrence_id=occ_id,
                        task_title=occurrence["title"],
                        current_date=occurrence["scheduled_date"],
                        current_start=occurrence["start_time"],
                        current_duration=get_field(occurrence, "estimated_minutes") or 30,
                    )

            if st.button(
                "Delete",
                key=f"delete_{occ_id}",
                icon=":material/delete:",
                use_container_width=True,
            ):
                confirm_delete_task(task_id, occurrence["title"])

            if st.button(
                "Archive",
                key=f"archive_{occ_id}",
                icon=":material/inventory_2:",
                use_container_width=True,
            ):
                confirm_archive_task(task_id, occurrence["title"])


# Separate scheduled and unscheduled tasks (Ex02)
scheduled = [o for o in occurrences if o["start_time"]]
unscheduled = [o for o in occurrences if not o["start_time"]]

st.subheader("Daily schedule")

if not occurrences:
    st.info("No tasks scheduled for this date.")
else:
    if scheduled:
        st.caption(f"⏰ **Timeline** — {len(scheduled)} scheduled task{'s' if len(scheduled) != 1 else ''}")
        for occurrence in scheduled:
            render_occurrence_card(occurrence)

    if unscheduled:
        st.markdown("---")
        st.caption(f"📋 **Unscheduled** — {len(unscheduled)} task{'s' if len(unscheduled) != 1 else ''}")
        for occurrence in unscheduled:
            render_occurrence_card(occurrence)


# ---------------------------------------------------------------------------
# Add a new task
# ---------------------------------------------------------------------------
st.divider()
st.subheader("Add a new task")
st.caption("Create a one-time or recurring task.")

created_message = st.session_state.pop("task_created", None)
if created_message:
    st.success(created_message if isinstance(created_message, str) else "Task created.")

# Outside the form so that changing it reruns the app and reveals the
# recurrence fields immediately.
task_type = st.radio(
    "Task type",
    ["one_time", "recurring"],
    format_func=lambda v: "One-time" if v == "one_time" else "Recurring",
    horizontal=True,
    key="add_task_type",
)

recurrence_type = None
weekday = None
start_date = None
has_end_date = False
end_date = None
due_date = None

if task_type == "one_time":
    due_date = st.date_input("Date", value=selected_date)

if task_type == "recurring":
    recurrence_type = st.selectbox(
        "Recurrence",
        ["daily", "weekdays", "weekly"],
        format_func=lambda value: {
            "daily": "Every day",
            "weekdays": "Every Monday–Friday",
            "weekly": "Every week on a selected day",
        }[value],
        key="add_task_recurrence",
    )

    if recurrence_type == "weekly":
        weekday = st.selectbox(
            "Day of the week",
            list(range(7)),  # Monday = 0 ... Sunday = 6
            format_func=lambda i: WEEKDAY_NAMES[i],
            key="add_task_weekday",
        )

    start_date = st.date_input(
        "Start date",
        value=date.today(),
        key="add_task_start_date",
    )

    has_end_date = st.checkbox(
        "Set an end date",
        value=False,
        key="add_task_has_end_date",
    )

    if has_end_date:
        if (
            "add_task_end_date" in st.session_state
            and st.session_state["add_task_end_date"] < start_date
        ):
            st.session_state["add_task_end_date"] = start_date

        end_date = st.date_input(
            "End date",
            value=start_date,
            min_value=start_date,
            key="add_task_end_date",
        )

has_preferred_time = st.checkbox("Set a preferred time", value=False)

with st.form("add_task_form", clear_on_submit=True):
    title = st.text_input("Task title", placeholder="e.g. Practice Python")

    priority_col, duration_col = st.columns(2)
    priority = priority_col.selectbox(
        "Priority",
        ["low", "medium", "high"],
        index=1,
        format_func=str.capitalize,
    )
    duration_minutes = duration_col.number_input(
        "Duration (minutes)", min_value=1, max_value=1440, value=30, step=5
    )

    preferred_time = None
    if has_preferred_time:
        preferred_time = st.time_input("Preferred time", value=time(9, 0))

    submitted = st.form_submit_button("Add task")

if submitted:
    if not title.strip():
        st.error("Please enter a task title.")
    else:
        try:
            task = TaskCreate(
                title=title.strip(),
                priority=priority,
                estimated_minutes=int(duration_minutes),
                task_type=task_type,
                recurrence_rule=(
                    recurrence_type if task_type == "recurring" else "none"
                ),
                recurrence_weekday=(
                    weekday
                    if task_type == "recurring" and recurrence_type == "weekly"
                    else None
                ),
                preferred_time=(
                    preferred_time.strftime("%H:%M")
                    if preferred_time is not None
                    else None
                ),
                start_date=(
                    start_date.isoformat()
                    if task_type == "recurring" and start_date is not None
                    else due_date.isoformat()
                    if task_type == "one_time" and due_date is not None
                    else None
                ),
                end_date=(
                    end_date.isoformat()
                    if task_type == "recurring" and has_end_date and end_date is not None
                    else None
                ),
            )

            create_task(task)

            if task_type == "recurring":
                generation_start = start_date
                generation_end = end_date if end_date is not None else date.today()

                if generation_end >= generation_start:
                    generate_occurrences(generation_start, generation_end)
            else:
                # One-time task: create its single occurrence on the chosen date.
                generate_occurrences(due_date, due_date)

        except ValueError as exc:
            st.error(str(exc))

        else:
            if task_type == "one_time":
                st.session_state["task_created"] = (
                    f"Task created for {due_date:%A, %B %d, %Y}. "
                    "Select that date in the sidebar to see it."
                )
            else:
                st.session_state["task_created"] = "Task created."
            st.rerun()
