"""Command-line interface for development and testing.

============================================================
TEMPO — COMMAND-LINE INTERFACE (CLI) REFERENCE
============================================================

Run all commands from the project root directory.

GENERAL
-------
python -m app.console --help
python -m app.console <command> --help

1. INITIALIZE DATABASE
----------------------
python -m app.console init-db

2. ADD TASK
-----------
# Add a simple one-time task:
python -m app.console add --title "AI Quant Lab"

# Add a high-priority task with duration:
python -m app.console add --title "AI Quant Lab" --priority high --duration 120

# Add a task with category, description, and deadline:
python -m app.console add --title "Finish project" --description "Complete tests" --category project --deadline 2026-11-30

# Add a daily recurring task:
python -m app.console add --title "Morning stretching" --type recurring --repeat daily --time 08:30 --duration 15

# Add a weekday recurring task (Monday-Friday):
python -m app.console add --title "Read news" --type recurring --repeat weekdays --time 09:00 --duration 20

# Add a weekly recurring task (Wednesday = 2):
python -m app.console add --title "Drum practice" --type recurring --repeat weekly --weekday 2 --time 18:00 --duration 60

# Add a recurring task with date range:
python -m app.console add --title "Drum class" --type recurring --repeat weekly --weekday 2 --start-date 2026-11-11 --end-date 2026-12-02

Available priorities: low, medium, high
Available task types: one_time, recurring
Available recurrence rules: none, daily, weekdays, weekly
Weekday numbers: 0=Mon, 1=Tue, 2=Wed, 3=Thu, 4=Fri, 5=Sat, 6=Sun

3. LIST TASKS / OCCURRENCES
---------------------------
# List active tasks:
python -m app.console list

# List all tasks, including archived:
python -m app.console list --all

# List high-priority tasks:
python -m app.console list --priority high

# List tasks in a category:
python -m app.console list --category project

# Combine filters:
python -m app.console list --priority high --category project

# List scheduled occurrences for a specific date:
python -m app.console list --date 2026-11-16

Note: Priority/category filters do not apply when --date is used.

4. SHOW TASK DETAILS
--------------------
python -m app.console show 1

5. UPDATE TASK
--------------
# Change title:
python -m app.console update 1 --title "Updated task title"

# Change priority:
python -m app.console update 1 --priority high

# Change estimated duration:
python -m app.console update 1 --duration 90

# Change preferred time:
python -m app.console update 1 --time 10:30

# Change deadline:
python -m app.console update 1 --deadline 2026-12-01

# Change description and category:
python -m app.console update 1 --description "New description" --category learning

# Change a recurring task from daily to weekdays:
python -m app.console update 1 --repeat weekdays

# Change a recurring task to weekly on Friday:
python -m app.console update 1 --repeat weekly --weekday 4

Note: The current CLI cannot clear --weekday back to NULL.
This requires a future improvement to the update command.

6. ARCHIVE TASK
-----------------------
# Archive a task without deleting its history:
python -m app.commands archive 1

7. GENERATE RECURRING OCCURRENCES
---------------------------------
# Generate occurrences for a date range (inclusive):
python -m app.console generate --from 2026-11-16 --to 2026-11-22

# Generate occurrences for a single date:
python -m app.console generate --from 2026-11-16 --to 2026-11-16

Running generation repeatedly does not create duplicates.

8. COMPLETE OCCURRENCE
----------------------
# Mark an occurrence as completed:
python -m app.console complete 1

# Complete with actual duration:
python -m app.console complete 1 --actual-minutes 25

# Complete with duration and notes:
python -m app.console complete 1 --actual-minutes 25 --notes "Finished early"

Note: The ID here is an OCCURRENCE ID, not a TASK ID.

9. SKIP OCCURRENCE
------------------
python -m app.console skip 1

Note: Only pending occurrences can be skipped.

10. VIEW TASK HISTORY
---------------------
# Show completion history for task ID 1:
python -m app.console history 1

Note: The ID here is a TASK ID, not an occurrence ID.

============================================================
IMPORTANT NOTES
============================================================

- All dates use YYYY-MM-DD format.
- All times use 24-hour HH:MM format.
- Durations are expressed in minutes.
- Task IDs and occurrence IDs are different.
- Task definitions are stored in the tasks table.
- Scheduled instances are stored in task_occurrences.
- Completion records are stored in task_history.
- Recurring tasks require --type recurring and --repeat.
- One-time tasks are not yet automatically scheduled.
- Archived tasks are preserved in the database.
- Use python -m app.console <command> --help for command options.

"""

import argparse
import sys
from datetime import date, datetime

from app.database import initialize_database
from app.models import TaskCreate
from app.tasks import (
    create_task,
    get_task,
    list_tasks,
    update_task,
    archive_task,
    delete_task,
)
from app.recurrence import(generate_occurrences, get_occurrences,)
from app.history import(complete_occurrence, skip_occurrence, get_task_history,)

PRIORITIES = ["low", "medium", "high"]
TASK_TYPES = ["one_time", "recurring"]
RECURRENCE_RULES = ["none", "daily", "weekdays", "weekly"]


def validate_date(value: str) -> date:
    """Parse a date in YYYY-MM-DD format."""

    try:
        parsed = datetime.strptime(value, "%Y-%m-%d").date()    
        if parsed.isoformat() != value:
            raise ValueError
        return parsed
    except ValueError as exc:
        raise argparse.ArgumentTypeError(
            f"Invalid date format: '{value}'. Expected YYYY-MM-DD."
        ) from exc


def validate_time(value: str) -> str:
    """Validate a time in 24-hour HH:MM format."""
    try:
        parsed = datetime.strptime(value, "%H:%M")
        if parsed.strftime("%H:%M") != value:
            raise ValueError
        return value
    except ValueError as exc:
        raise argparse.ArgumentTypeError(
            f"Invalid time format: '{value}'. Expected HH:MM."
        ) from exc


def positive_integer(value: str) -> int:
    """Parse a strictly positive integer."""
    try:
        number = int(value)
        if number <= 0:
            raise ValueError
        return number
    except ValueError as exc:
        raise argparse.ArgumentTypeError(
            "Value must be a positive integer."
        ) from exc


def nonnegative_integer(value: str) -> int:
    """Parse a non-negative integer."""
    try:
        number = int(value)
        if number < 0:
            raise ValueError
        return number
    except ValueError as exc:
        raise argparse.ArgumentTypeError(
            "Value must be a non-negative integer."
        ) from exc


def build_parser() -> argparse.ArgumentParser:
    """Build the Tempo command-line argument parser."""
    parser = argparse.ArgumentParser(prog="tempo", description="Tempo - Personal AI Time Manager",)
    subparsers = parser.add_subparsers(dest="command", required=True, help="Available commands",)

    # init-db
    subparsers.add_parser("init-db", help="Initialize the SQLite database",)

    # add
    add_parser = subparsers.add_parser("add", help="Create a new task")
    add_parser.add_argument("--title", required=True, help="Task title")
    add_parser.add_argument("--description", help="Optional task description")
    add_parser.add_argument("--category", help="Task category")
    add_parser.add_argument("--priority", type=str.lower, choices=PRIORITIES, default="medium", help="Task priority")
    add_parser.add_argument("--duration", type=positive_integer, help="Estimated duration in minutes")
    add_parser.add_argument("--type", dest="task_type", type=str.lower, choices=TASK_TYPES, default="one_time", help="Task type (one-time or recurring)")
    add_parser.add_argument("--repeat", type=str.lower, choices=RECURRENCE_RULES, default="none", help="Repeat period (daily, weekly, monthly, yearly)")
    add_parser.add_argument("--weekday", type=int, choices=range(7), help="Weekly recurrence: 0=Monday, 6=Sunday")
    add_parser.add_argument("--time", type=validate_time, help="Preferred start time (HH:MM)")
    add_parser.add_argument("--deadline", type=validate_date, help="Task deadline (YYYY-MM-DD)")
    add_parser.add_argument("--start-date", type=validate_date, help="Recurrence start date (YYYY-MM-DD)")
    add_parser.add_argument("--end-date", type=validate_date, help="Recurrence end date (YYYY-MM-DD)")

    # list
    list_parser = subparsers.add_parser("list", help="List tasks or scheduled occurrences")
    list_parser.add_argument("--date", type=validate_date, help="Show occurrences scheduled for a date")
    list_parser.add_argument("--category", help="Filter tasks by category (e.g., project, routine, study)")
    list_parser.add_argument("--priority", type=str.lower, choices=PRIORITIES, help="Filter tasks by priority")
    list_parser.add_argument("--all", action="store_true", help="Include archived tasks")

    # show
    show_parser = subparsers.add_parser("show", help="Show task details")
    show_parser.add_argument("task_id", type=positive_integer)  # positional argument: python cli.py show 5

    # update
    update_parser = subparsers.add_parser("update", help="Update an existing task")
    update_parser.add_argument("task_id", type=positive_integer)
    update_parser.add_argument("--title")
    update_parser.add_argument("--description")
    update_parser.add_argument("--category")
    update_parser.add_argument("--priority", choices=PRIORITIES)
    update_parser.add_argument("--duration", type=positive_integer)
    update_parser.add_argument("--type", dest="task_type", choices=TASK_TYPES)
    update_parser.add_argument("--repeat", choices=RECURRENCE_RULES)
    update_parser.add_argument("--weekday", type=int, choices=range(7))
    update_parser.add_argument("--time", type=validate_time)
    update_parser.add_argument("--deadline", type=validate_date)
    update_parser.add_argument("--start-date", type=validate_date, help="Recurrence start date (YYYY-MM-DD)")
    update_parser.add_argument("--end-date", type=validate_date, help="Recurrence end date (YYYY-MM-DD)")

    # archive
    archive_parser = subparsers.add_parser("archive", help="Archive a task without deleting its history")
    archive_parser.add_argument("task_id", type=positive_integer)

    # delete
    delete_parser = subparsers.add_parser("delete", help="Permanently delete a task")
    delete_parser.add_argument("task_id", type=positive_integer)

    # generate
    generate_parser = subparsers.add_parser("generate", help="Generate recurring task occurrences")
    generate_parser.add_argument("--from", dest="start_date", type=validate_date, required=True)
    generate_parser.add_argument("--to", dest="end_date", type=validate_date, required=True)

    # complete
    complete_parser = subparsers.add_parser("complete", help="Complete a scheduled occurrence")
    complete_parser.add_argument("occurrence_id", type=positive_integer, help="ID of the occurrence to complete")
    complete_parser.add_argument("--actual-minutes", type=nonnegative_integer)
    complete_parser.add_argument("--notes")

    # skip
    skip_parser = subparsers.add_parser("skip", help="Skip a scheduled occurrence")
    skip_parser.add_argument("occurrence_id", type=positive_integer)

    # history
    history_parser = subparsers.add_parser("history", help="Show task completion history")
    history_parser.add_argument("task_id", type=positive_integer)

    return parser


def execute_command(args: argparse.Namespace) -> None:
    """Execute the selected CLI command."""

    if args.command == "init-db":
        initialize_database()
        print("Database initialized successfully.")
    elif args.command == "add":
        task = create_task(
            TaskCreate(
                title=args.title,
                description=args.description,
                category=args.category,
                priority=args.priority,
                estimated_minutes=args.duration,
                task_type=args.task_type,
                recurrence_rule=args.repeat,
                recurrence_weekday=args.weekday,
                preferred_time=args.time,
                deadline=(args.deadline.isoformat() if args.deadline else None),
                start_date=(args.start_date.isoformat() if args.start_date else None),
                end_date=(args.end_date.isoformat() if args.end_date else None),
            )
        )
        print(f"Task created: [{task.id}] {task.title}")

    elif args.command == "list":
        if args.date:
            occurrences = get_occurrences(args.date)
            if not occurrences:
                print("No occurrences scheduled.")
                return
            for occurrence in occurrences:
                print(
                    f"[{occurrence['id']}] "
                    f"{occurrence['title']} | "
                    f"{occurrence['start_time'] or '--:--'} | "
                    f"{occurrence['status']}"
                )
        else:
            tasks = list_tasks(
                active_only=not args.all,
                priority=args.priority,
                category=args.category,
            )
            if not tasks:
                print("No tasks found.")
                return
            for task in tasks:
                print(
                    f"[{task.id}] {task.title} | "
                    f"{task.priority} | "
                    f"{task.task_type}"
                )

    elif args.command == "show":
        task = get_task(args.task_id)
        if task is None:
            raise ValueError(f"Task {args.task_id} does not exist.")
        for field, value in vars(task).items():
            print(f"{field}: {value}")

    elif args.command == "update":
        field_mapping = {
            "title": "title",
            "description": "description",
            "category": "category",
            "priority": "priority",
            "duration": "estimated_minutes",
            "task_type": "task_type",
            "repeat": "recurrence_rule",
            "weekday": "recurrence_weekday",
            "time": "preferred_time",
            "deadline": "deadline",
            "start_date": "start_date",
            "end_date": "end_date",
        }
        changes = {}
        for argument, field in field_mapping.items():
            value = getattr(args, argument)
            if value is not None:
                if argument in ("deadline", "start_date", "end_date"):
                    value = value.isoformat()
                changes[field] = value
        task = update_task(args.task_id, changes)
        print(f"Task updated: [{task.id}] {task.title}")

    elif args.command == "archive":
        archive_task(args.task_id)
        print(f"Task {args.task_id} archived.")

    elif args.command == "delete":
        delete_task(args.task_id)
        print(f"Task {args.task_id} permanently deleted.")

    elif args.command == "generate":
        count = generate_occurrences(
            args.start_date,
            args.end_date
        )
        print(f"Generated {count} new occurrences.")

    elif args.command == "complete":
        complete_occurrence(
            args.occurrence_id,
            actual_minutes=args.actual_minutes,
            notes=args.notes
        )
        print(f"Occurrence {args.occurrence_id} completed.")

    elif args.command == "skip":
        skip_occurrence(args.occurrence_id)
        print(f"Occurrence {args.occurrence_id} skipped.")

    elif args.command == "history":
        history = get_task_history(args.task_id)
        if not history:
            print("No completion history found.")
            return
        for record in history:
            print(
                f"{record['scheduled_date']} | "
                f"{record['status']} | "
                f"{record['actual_minutes']} min | "
                f"{record['notes'] or ''}"
            )


def main() -> int:
    """CLI entry point."""

    parser = build_parser()
    args = parser.parse_args()
    try:
        execute_command(args)
        return 0
    except (ValueError, TypeError) as exc:
        print(f"Error: {exc}", file=sys.stderr) # send error msg to the Standard Error stream instead of std output stream
        return 1


if __name__ == "__main__":
    sys.exit(main())