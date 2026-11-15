
"""Integration tests for Tempo's console interface."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from app.database import get_connection


PROJECT_ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def db_path(tmp_path):
    """Create a separate database for each test."""
    return tmp_path / "tempo_test.db"


def run_console(db_path, *arguments):
    """Execute Tempo's console as a subprocess."""

    env = os.environ.copy()
    env["TEMPO_DB_PATH"] = str(db_path)

    return subprocess.run(
        [sys.executable, "-m", "app.console", *arguments],
        cwd=PROJECT_ROOT,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=15,
        check=False,
    )


def initialize(db_path):
    """Initialize the test database."""
    result = run_console(db_path, "init-db")
    assert result.returncode == 0, result.stderr


def add_daily_task(db_path):
    """Create a daily recurring task."""

    return run_console(
        db_path,
        "add",
        "--title", "Morning stretching",
        "--type", "recurring",
        "--repeat", "daily",
        "--time", "08:30",
        "--duration", "15",
        "--priority", "medium",
    )


def test_init_db(db_path):
    result = run_console(db_path, "init-db")

    assert result.returncode == 0
    assert "initialized" in result.stdout.lower()
    assert db_path.exists()


def test_init_db_is_idempotent(db_path):
    first = run_console(db_path, "init-db")
    second = run_console(db_path, "init-db")

    assert first.returncode == 0
    assert second.returncode == 0


def test_add_task(db_path):
    initialize(db_path)

    result = add_daily_task(db_path)

    assert result.returncode == 0
    assert "Task created" in result.stdout

    conn = get_connection(db_path)
    try:
        row = conn.execute(
            "SELECT * FROM tasks WHERE title = ?",
            ("Morning stretching",),
        ).fetchone()

        assert row is not None
        assert row["priority"] == "medium"
        assert row["task_type"] == "recurring"
        assert row["recurrence_rule"] == "daily"
        assert row["estimated_minutes"] == 15
    finally:
        conn.close()


def test_add_one_time_task(db_path):
    initialize(db_path)

    result = run_console(
        db_path,
        "add",
        "--title", "AI Quant Lab",
        "--priority", "high",
        "--duration", "120",
    )

    assert result.returncode == 0

    conn = get_connection(db_path)
    try:
        row = conn.execute(
            "SELECT * FROM tasks WHERE title = ?",
            ("AI Quant Lab",),
        ).fetchone()

        assert row is not None
        assert row["task_type"] == "one_time"
        assert row["priority"] == "high"
    finally:
        conn.close()


def test_list_tasks(db_path):
    initialize(db_path)
    add_daily_task(db_path)

    result = run_console(db_path, "list")

    assert result.returncode == 0
    assert "Morning stretching" in result.stdout


def test_show_task(db_path):
    initialize(db_path)
    add_daily_task(db_path)

    result = run_console(db_path, "show", "1")

    assert result.returncode == 0
    assert "Morning stretching" in result.stdout
    assert "recurring" in result.stdout


def test_update_task(db_path):
    initialize(db_path)
    add_daily_task(db_path)

    result = run_console(
        db_path,
        "update",
        "1",
        "--priority", "high",
        "--duration", "30",
    )

    assert result.returncode == 0
    assert "updated" in result.stdout.lower()

    conn = get_connection(db_path)
    try:
        row = conn.execute(
            "SELECT * FROM tasks WHERE id = 1"
        ).fetchone()

        assert row["priority"] == "high"
        assert row["estimated_minutes"] == 30
    finally:
        conn.close()


def test_delete_archives_task(db_path):
    initialize(db_path)
    add_daily_task(db_path)

    result = run_console(db_path, "archive", "1")

    assert result.returncode == 0
    assert "archived" in result.stdout.lower()

    conn = get_connection(db_path)
    try:
        row = conn.execute(
            "SELECT is_active FROM tasks WHERE id = 1"
        ).fetchone()

        assert row["is_active"] == 0
    finally:
        conn.close()

    active = run_console(db_path, "list")
    assert "Morning stretching" not in active.stdout

    all_tasks = run_console(db_path, "list", "--all")
    assert "Morning stretching" in all_tasks.stdout


def test_generate_occurrences(db_path):
    initialize(db_path)
    add_daily_task(db_path)

    result = run_console(
        db_path,
        "generate",
        "--from", "2026-11-16",
        "--to", "2026-11-22",
    )

    assert result.returncode == 0
    assert "7 new occurrences" in result.stdout

    conn = get_connection(db_path)
    try:
        count = conn.execute(
            "SELECT COUNT(*) FROM task_occurrences"
        ).fetchone()[0]

        assert count == 7
    finally:
        conn.close()


def test_generate_is_idempotent(db_path):
    initialize(db_path)
    add_daily_task(db_path)

    arguments = (
        "generate",
        "--from", "2026-11-16",
        "--to", "2026-11-22",
    )

    first = run_console(db_path, *arguments)
    second = run_console(db_path, *arguments)

    assert first.returncode == 0
    assert second.returncode == 0
    assert "0 new occurrences" in second.stdout


def test_list_occurrences_by_date(db_path):
    initialize(db_path)
    add_daily_task(db_path)

    run_console(
        db_path,
        "generate",
        "--from", "2026-11-16",
        "--to", "2026-11-16",
    )

    result = run_console(
        db_path,
        "list",
        "--date", "2026-11-16",
    )

    assert result.returncode == 0
    assert "Morning stretching" in result.stdout
    assert "08:30" in result.stdout
    assert "pending" in result.stdout


def test_complete_occurrence(db_path):
    initialize(db_path)
    add_daily_task(db_path)

    run_console(
        db_path,
        "generate",
        "--from", "2026-11-16",
        "--to", "2026-11-16",
    )

    result = run_console(
        db_path,
        "complete",
        "1",
        "--actual-minutes", "20",
        "--notes", "Good session",
    )

    assert result.returncode == 0, result.stderr
    assert "completed" in result.stdout.lower()

    conn = get_connection(db_path)
    try:
        occurrence = conn.execute(
            "SELECT status FROM task_occurrences WHERE id = 1"
        ).fetchone()

        history = conn.execute(
            "SELECT * FROM task_history WHERE occurrence_id = 1"
        ).fetchone()

        assert occurrence["status"] == "completed"
        assert history["actual_minutes"] == 20
        assert history["notes"] == "Good session"
    finally:
        conn.close()


def test_skip_occurrence(db_path):
    initialize(db_path)
    add_daily_task(db_path)

    run_console(
        db_path,
        "generate",
        "--from", "2026-11-16",
        "--to", "2026-11-16",
    )

    result = run_console(db_path, "skip", "1")

    assert result.returncode == 0
    assert "skipped" in result.stdout.lower()

    conn = get_connection(db_path)
    try:
        row = conn.execute(
            "SELECT status FROM task_occurrences WHERE id = 1"
        ).fetchone()

        assert row["status"] == "skipped"
    finally:
        conn.close()


def test_history_command(db_path):
    initialize(db_path)
    add_daily_task(db_path)

    run_console(
        db_path,
        "generate",
        "--from", "2026-11-16",
        "--to", "2026-11-16",
    )

    # Complete the occurrence and verify success
    completion = run_console(
        db_path,
        "complete",
        "1",
        "--actual-minutes", "25",
    )

    assert completion.returncode == 0, completion.stderr

    # Check the completion history
    result = run_console(db_path, "history", "1")

    assert result.returncode == 0
    assert "2026-11-16" in result.stdout
    assert "25 min" in result.stdout


@pytest.mark.parametrize(
    "arguments",
    [
        ("add", "--title", "Invalid", "--priority", "urgent"),
        ("add", "--title", "Invalid", "--duration", "-5"),
        ("add", "--title", "Invalid", "--time", "25:00"),
        ("add", "--title", "Invalid", "--type", "recurring"),
        ("add", "--title", "Bad dates", "--type", "recurring", "--repeat", "daily", "--start-date", "2026-11-20", "--end-date", "2026-11-10"),
        ("add", "--title", "Bad start", "--type", "recurring", "--repeat", "daily", "--start-date", "invalid"),
        ("add", "--title", "Bad end", "--type", "recurring", "--repeat", "daily", "--end-date", "2026-13-40"),
        ("list", "--date", "2026-13-40"),
        ("generate", "--from", "2026-11-22", "--to", "2026-11-16"),
        ("show", "9999"),
        ("complete", "9999"),
        ("skip", "9999"),
    ],
)
def test_invalid_commands(db_path, arguments):
    initialize(db_path)

    result = run_console(db_path, *arguments)

    assert result.returncode != 0


def test_console_add_recurring_task_with_date_range(db_path):
    initialize(db_path)

    result = run_console(
        db_path,
        "add",
        "--title", "Drum class",
        "--type", "recurring",
        "--repeat", "weekly",
        "--weekday", "2",
        "--start-date", "2026-11-11",
        "--end-date", "2026-12-02",
    )

    assert result.returncode == 0
    assert "Task created" in result.stdout

    show_result = run_console(db_path, "show", "1")
    assert show_result.returncode == 0
    assert "start_date: 2026-11-11" in show_result.stdout
    assert "end_date: 2026-12-02" in show_result.stdout


def test_console_update_recurring_task_date_range(db_path):
    initialize(db_path)

    run_console(
        db_path,
        "add",
        "--title", "Drum class",
        "--type", "recurring",
        "--repeat", "weekly",
        "--weekday", "2",
        "--start-date", "2026-11-11",
        "--end-date", "2026-12-02",
    )

    update_result = run_console(
        db_path,
        "update",
        "1",
        "--end-date", "2026-12-16",
    )
    assert update_result.returncode == 0
    assert "Task updated" in update_result.stdout

    show_result = run_console(db_path, "show", "1")
    assert "end_date: 2026-12-16" in show_result.stdout

    # Reject update where end-date is earlier than start-date
    bad_update = run_console(
        db_path,
        "update",
        "1",
        "--end-date", "2026-11-01",
    )
    assert bad_update.returncode != 0


def test_console_delete_task(db_path):
    initialize(db_path)
    add_daily_task(db_path)

    result = run_console(db_path, "delete", "1")
    assert result.returncode == 0
    assert "deleted" in result.stdout.lower()

    show = run_console(db_path, "show", "1")
    assert show.returncode != 0


def test_help_command(db_path):
    result = run_console(db_path, "--help")

    assert result.returncode == 0
    assert "add" in result.stdout
    assert "list" in result.stdout
    assert "generate" in result.stdout
    assert "complete" in result.stdout


def test_missing_command(db_path):
    result = run_console(db_path)

    assert result.returncode != 0
    assert "usage:" in result.stderr.lower()
