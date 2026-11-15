"""
Run with:
    python -m streamlit run app/main.py
"""

import streamlit as st
from datetime import date, time

from app.history import complete_occurrence, skip_occurrence
from app.models import TaskCreate
from app.recurrence import generate_occurrences, get_occurrences
from app.tasks import create_task, archive_task, delete_task, get_task, update_task

st.set_page_config(page_title="Tempo — Personal AI Time Manager", layout="wide")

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

col1, col2, col3 = st.columns(3)
col1.metric("Total tasks", total_tasks)
col2.metric("Completed", completed_tasks)
col3.metric("Progress", f"{progress:.0f}%")


WEEKDAY_NAMES = [
    "Monday", "Tuesday", "Wednesday", "Thursday",
    "Friday", "Saturday", "Sunday",
]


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


# ---------------------------------------------------------------------------
# Daily schedule
# ---------------------------------------------------------------------------

st.subheader("Daily schedule")

if not occurrences:
    st.info("No tasks scheduled for this date.")
else:
    st.caption(f"{total_tasks} task{'s' if total_tasks != 1 else ''}")

    # get_occurrences() already returns occurrences ordered by start time.
    for occurrence in occurrences:
        is_completed = occurrence["status"] == "completed"
        title = (
            f"~~{occurrence['title']}~~"
            if is_completed
            else occurrence["title"]
        )

        with st.container(border=True):
            time_col, title_col, priority_col, status_col, action_col = (
                st.columns([1, 3, 1, 1, 3])
            )

            time_col.write(
                format_start_time(occurrence["start_time"])
            )
            title_col.write(title)
            priority_col.caption(occurrence["priority"])
            status_col.caption(occurrence["status"])

            with action_col:
                if occurrence["status"] == "pending":
                    btn_cols = st.columns(5)

                    if btn_cols[0].button(
                        "Complete",
                        key=f"complete_{occurrence['id']}",
                    ):
                        try:
                            complete_occurrence(occurrence["id"])
                        except ValueError as exc:
                            st.error(str(exc))
                        else:
                            st.rerun()

                    if btn_cols[1].button(
                        "Skip",
                        key=f"skip_{occurrence['id']}",
                    ):
                        try:
                            skip_occurrence(occurrence["id"])
                        except ValueError as exc:
                            st.error(str(exc))
                        else:
                            st.rerun()

                    if btn_cols[2].button(
                        "Edit",
                        key=f"edit_{occurrence['id']}",
                    ):
                        edit_task_dialog(occurrence["task_id"])

                    if btn_cols[3].button(
                        "Delete",
                        key=f"delete_{occurrence['id']}",
                    ):
                        confirm_delete_task(
                            occurrence["task_id"],
                            occurrence["title"],
                        )

                    if btn_cols[4].button(
                        "Archive",
                        key=f"archive_{occurrence['id']}",
                    ):
                        confirm_archive_task(
                            occurrence["task_id"],
                            occurrence["title"],
                        )
                else:
                    # Completed/skipped: show Edit, Delete, Archive
                    btn_cols = st.columns(3)

                    if btn_cols[0].button(
                        "Edit",
                        key=f"edit_{occurrence['id']}",
                    ):
                        edit_task_dialog(occurrence["task_id"])

                    if btn_cols[1].button(
                        "Delete",
                        key=f"delete_{occurrence['id']}",
                    ):
                        confirm_delete_task(
                            occurrence["task_id"],
                            occurrence["title"],
                        )

                    if btn_cols[2].button(
                        "Archive",
                        key=f"archive_{occurrence['id']}",
                    ):
                        confirm_archive_task(
                            occurrence["task_id"],
                            occurrence["title"],
                        )


# ---------------------------------------------------------------------------
# Add a new task
# ---------------------------------------------------------------------------
st.divider()
st.subheader("Add a new task")
st.caption("Create a one-time or recurring task.")

if st.session_state.pop("task_created", False):
    st.success("Task created.")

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

        except ValueError as exc:
            st.error(str(exc))

        else:
            st.session_state["task_created"] = True
            st.rerun()
