"""
Run with:
    python -m streamlit run app/main.py
"""

import streamlit as st
from datetime import date, time

from app.history import complete_occurrence, skip_occurrence
from app.models import TaskCreate
from app.recurrence import get_occurrences
from app.tasks import create_task

st.set_page_config(page_title="Tempo — Personal AI Time Manager", layout="wide")

st.title("Tempo")
st.caption("Your personal AI time manager")

st.write(f"Today's date: {date.today()}")

selected_date = st.sidebar.date_input("Select a date", value=date.today())

occurrences = get_occurrences(selected_date)

total_tasks = len(occurrences)
completed_tasks = sum(1 for o in occurrences if o["status"] == "completed")
progress = (completed_tasks / total_tasks * 100) if total_tasks else 0

st.subheader(f"Schedule for {selected_date:%A, %B %d, %Y}")

col1, col2, col3 = st.columns(3)
col1.metric("Total tasks", total_tasks)
col2.metric("Completed", completed_tasks)
col3.metric("Progress", f"{progress:.0f}%")


def format_start_time(value):
    """Return HH:MM for a start time, or 'Unscheduled' when there is none."""
    if not value:
        return "Unscheduled"
    if hasattr(value, "strftime"):
        return value.strftime("%H:%M")
    return str(value)[:5]


st.subheader("Daily schedule")

if not occurrences:
    st.info("No tasks scheduled for this date.")
else:
    st.caption(f"{total_tasks} task{'s' if total_tasks != 1 else ''}")

    # get_occurrences() already returns occurrences ordered by start time.
    for occurrence in occurrences:
        is_completed = occurrence["status"] == "completed"
        title = f"~~{occurrence['title']}~~" if is_completed else occurrence["title"]

        with st.container(border=True):
            time_col, title_col, priority_col, status_col, action_col = st.columns(
                [1, 4, 1, 1, 2]
            )
            time_col.write(format_start_time(occurrence["start_time"]))
            title_col.write(title)
            priority_col.caption(occurrence["priority"])
            status_col.caption(occurrence["status"])

            # Buttons only for pending occurrences. They use the occurrence id
            # (one scheduled instance), not the task id, so completing one
            # date never affects the other dates of a recurring task.
            if occurrence["status"] == "pending":
                complete_col, skip_col = action_col.columns(2)
                action = None

                if complete_col.button(
                    "Complete", key=f"complete_{occurrence['id']}"
                ):
                    action = complete_occurrence
                elif skip_col.button("Skip", key=f"skip_{occurrence['id']}"):
                    action = skip_occurrence

                if action is not None:
                    try:
                        action(occurrence["id"])
                    except ValueError as exc:
                        st.error(str(exc))
                    else:
                        st.rerun()


# ---------------------------------------------------------------------------
# Add a new task
# ---------------------------------------------------------------------------
st.divider()
st.subheader("Add a new task")
st.caption("Create a one-time or recurring task.")

if st.session_state.pop("task_created", False):
    st.success("Task created.")

WEEKDAY_NAMES = [
    "Monday", "Tuesday", "Wednesday", "Thursday",
    "Friday", "Saturday", "Sunday",
]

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
start_date = None
has_end_date = False
end_date = None

if task_type == "recurring":
    recurrence_type = st.selectbox(
        "Recurrence",
        ["daily", "weekdays", "weekly"],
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

        except ValueError as exc:
            st.error(str(exc))

        else:
            st.session_state["task_created"] = True
            st.rerun()