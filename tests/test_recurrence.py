
"""Tests for Tempo's recurring task generation."""

from datetime import date

import pytest

from app.database import get_connection, initialize_database
from app.models import TaskCreate
from app.tasks import create_task, archive_task, update_task
from app.history import complete_occurrence, get_task_history
from app.recurrence import (
    occurs_on_date,
    calculate_end_time,
    generate_occurrences,
    get_occurrences,
    reconcile_task_occurrences,
)


@pytest.fixture
def db_path(tmp_path):
    """Create a fresh temporary database for each test."""

    path = tmp_path / "tempo_test.db"
    initialize_database(path)
    return path


def make_recurring_task(
    db_path,
    title="Test task",
    rule="daily",
    weekday=None,
    preferred_time="08:30",
    duration=15,
):
    """Create a recurring task for testing."""

    return create_task(
        TaskCreate(
            title=title,
            task_type="recurring",
            recurrence_rule=rule,
            recurrence_weekday=weekday,
            preferred_time=preferred_time,
            estimated_minutes=duration,
        ),
        db_path=db_path,
    )


def test_daily_task_generates_seven_occurrences(db_path):
    make_recurring_task(db_path)

    count = generate_occurrences(
        date(2026, 11, 9),
        date(2026, 11, 15),
        db_path,
    )

    assert count == 7

    conn = get_connection(db_path)
    try:
        total = conn.execute(
            "SELECT COUNT(*) FROM task_occurrences"
        ).fetchone()[0]
        assert total == 7
    finally:
        conn.close()


def test_weekdays_task_generates_five_occurrences(db_path):
    make_recurring_task(db_path, rule="weekdays")

    count = generate_occurrences(
        date(2026, 11, 9),
        date(2026, 11, 15),
        db_path,
    )

    assert count == 5

    assert get_occurrences(date(2026, 11, 14), db_path) == []
    assert get_occurrences(date(2026, 11, 15), db_path) == []


def test_weekly_task_generates_on_selected_weekday(db_path):
    task = make_recurring_task(
        db_path,
        rule="weekly",
        weekday=2,  # Wednesday
    )

    assert occurs_on_date(task, date(2026, 11, 11))
    assert not occurs_on_date(task, date(2026, 11, 12))

    count = generate_occurrences(
        date(2026, 11, 9),
        date(2026, 11, 22),
        db_path,
    )

    assert count == 2

    assert len(get_occurrences(date(2026, 11, 11), db_path)) == 1
    assert len(get_occurrences(date(2026, 11, 18), db_path)) == 1


def test_inactive_task_generates_no_occurrences(db_path):
    task = make_recurring_task(db_path)

    archive_task(task.id, db_path)

    count = generate_occurrences(
        date(2026, 11, 9),
        date(2026, 11, 15),
        db_path,
    )

    assert count == 0


def test_generation_is_idempotent(db_path):
    make_recurring_task(db_path)

    first_count = generate_occurrences(
        date(2026, 11, 9),
        date(2026, 11, 15),
        db_path,
    )

    second_count = generate_occurrences(
        date(2026, 11, 9),
        date(2026, 11, 15),
        db_path,
    )

    assert first_count == 7
    assert second_count == 0

    conn = get_connection(db_path)
    try:
        total = conn.execute(
            "SELECT COUNT(*) FROM task_occurrences"
        ).fetchone()[0]

        assert total == 7
    finally:
        conn.close()


def test_invalid_date_range_raises_error(db_path):
    with pytest.raises(ValueError):
        generate_occurrences(
            date(2026, 11, 15),
            date(2026, 11, 9),
            db_path,
        )


def test_occurrence_start_and_end_times(db_path):
    make_recurring_task(
        db_path,
        preferred_time="08:30",
        duration=45,
    )

    generate_occurrences(
        date(2026, 11, 11),
        date(2026, 11, 11),
        db_path,
    )

    occurrences = get_occurrences(
        date(2026, 11, 11),
        db_path,
    )

    assert len(occurrences) == 1
    assert occurrences[0]["start_time"] == "08:30"
    assert occurrences[0]["end_time"] == "09:15"
    assert occurrences[0]["status"] == "pending"


def test_completed_occurrence_is_not_reset(db_path):
    make_recurring_task(db_path)

    target = date(2026, 11, 11)

    generate_occurrences(target, target, db_path)

    conn = get_connection(db_path)
    try:
        with conn:
            conn.execute(
                """
                UPDATE task_occurrences
                SET status = 'completed',
                    completed_at = '2026-11-11T08:45:00'
                WHERE scheduled_date = ?
                """,
                (target.isoformat(),),
            )
    finally:
        conn.close()

    count = generate_occurrences(target, target, db_path)

    occurrences = get_occurrences(target, db_path)

    assert count == 0
    assert len(occurrences) == 1
    assert occurrences[0]["status"] == "completed"
    assert (
        occurrences[0]["completed_at"]
        == "2026-11-11T08:45:00"
    )


def test_task_without_preferred_time(db_path):
    make_recurring_task(
        db_path,
        preferred_time=None,
        duration=30,
    )

    generate_occurrences(
        date(2026, 11, 11),
        date(2026, 11, 11),
        db_path,
    )

    occurrences = get_occurrences(
        date(2026, 11, 11),
        db_path,
    )

    assert len(occurrences) == 1
    assert occurrences[0]["start_time"] is None
    assert occurrences[0]["end_time"] is None


def test_calculate_end_time():
    assert calculate_end_time("08:30", 15) == "08:45"
    assert calculate_end_time("09:45", 30) == "10:15"
    assert calculate_end_time("23:30", 60) == "00:30"
    assert calculate_end_time(None, 30) is None
    assert calculate_end_time("08:30", None) is None


def test_multiple_recurring_tasks(db_path):
    make_recurring_task(
        db_path,
        title="Morning stretching",
        rule="daily",
    )

    make_recurring_task(
        db_path,
        title="Read news",
        rule="weekdays",
    )

    count = generate_occurrences(
        date(2026, 11, 9),
        date(2026, 11, 15),
        db_path,
    )

    assert count == 12


def test_one_time_task_is_not_generated(db_path):
    create_task(
        TaskCreate(
            title="Finish AI Quant Lab",
            task_type="one_time",
            recurrence_rule="none",
            deadline="2026-11-13",
        ),
        db_path=db_path,
    )

    count = generate_occurrences(
        date(2026, 11, 9),
        date(2026, 11, 15),
        db_path,
    )

    assert count == 0


def test_weekly_wednesday_date_range_produces_four_occurrences(db_path):
    # Weekly Wednesday task from Nov 4 to Nov 25 produces exactly 4 occurrences: Nov 4, 11, 18, 25
    task = create_task(
        TaskCreate(
            title="Drum class",
            task_type="recurring",
            recurrence_rule="weekly",
            recurrence_weekday=2,
            start_date="2026-11-04",
            end_date="2026-11-25",
        ),
        db_path=db_path,
    )

    count = generate_occurrences(
        date(2026, 11, 1),
        date(2026, 11, 30),
        db_path,
    )
    assert count == 4

    conn = get_connection(db_path)
    try:
        rows = conn.execute(
            "SELECT scheduled_date FROM task_occurrences WHERE task_id = ? ORDER BY scheduled_date",
            (task.id,),
        ).fetchall()
        dates = [r["scheduled_date"] for r in rows]
        assert dates == ["2026-11-04", "2026-11-11", "2026-11-18", "2026-11-25"]
    finally:
        conn.close()


def test_no_occurrences_before_start_date_or_after_end_date(db_path):
    task = create_task(
        TaskCreate(
            title="Bounded daily",
            task_type="recurring",
            recurrence_rule="daily",
            start_date="2026-11-10",
            end_date="2026-11-12",
        ),
        db_path=db_path,
    )

    count = generate_occurrences(
        date(2026, 11, 1),
        date(2026, 11, 20),
        db_path,
    )
    assert count == 3

    assert not occurs_on_date(task, date(2026, 11, 9))
    assert occurs_on_date(task, date(2026, 11, 10))
    assert occurs_on_date(task, date(2026, 11, 11))
    assert occurs_on_date(task, date(2026, 11, 12))
    assert not occurs_on_date(task, date(2026, 11, 13))


def test_date_boundaries_are_inclusive(db_path):
    task = create_task(
        TaskCreate(
            title="Inclusive check",
            task_type="recurring",
            recurrence_rule="daily",
            start_date="2026-11-15",
            end_date="2026-11-16",
        ),
        db_path=db_path,
    )
    assert occurs_on_date(task, date(2026, 11, 15))
    assert occurs_on_date(task, date(2026, 11, 16))

    count = generate_occurrences(
        date(2026, 11, 15),
        date(2026, 11, 16),
        db_path,
    )
    assert count == 2


def test_recurrence_without_end_date_continues_normally(db_path):
    task = create_task(
        TaskCreate(
            title="Open-ended task",
            task_type="recurring",
            recurrence_rule="daily",
            start_date="2026-11-10",
            end_date=None,
        ),
        db_path=db_path,
    )

    count = generate_occurrences(
        date(2026, 11, 8),
        date(2026, 11, 15),
        db_path,
    )
    # Nov 10, 11, 12, 13, 14, 15 = 6 occurrences
    assert count == 6
    assert occurs_on_date(task, date(2026, 12, 31))


def test_start_date_equals_end_date_works(db_path):
    # Wednesday 2026-11-11
    task_match = create_task(
        TaskCreate(
            title="Single matching day",
            task_type="recurring",
            recurrence_rule="weekly",
            recurrence_weekday=2,
            start_date="2026-11-11",
            end_date="2026-11-11",
        ),
        db_path=db_path,
    )
    assert occurs_on_date(task_match, date(2026, 11, 11))
    assert not occurs_on_date(task_match, date(2026, 11, 12))

    count = generate_occurrences(
        date(2026, 11, 1),
        date(2026, 11, 30),
        db_path,
    )
    assert count == 1

    # Single day non-matching weekday (Thursday 2026-11-12 with weekday 2 = Wednesday)
    task_no_match = create_task(
        TaskCreate(
            title="Single non-matching day",
            task_type="recurring",
            recurrence_rule="weekly",
            recurrence_weekday=2,
            start_date="2026-11-12",
            end_date="2026-11-12",
        ),
        db_path=db_path,
    )
    assert not occurs_on_date(task_no_match, date(2026, 11, 12))


def test_repeated_generation_does_not_create_duplicates_with_date_range(db_path):
    create_task(
        TaskCreate(
            title="Idempotence check",
            task_type="recurring",
            recurrence_rule="daily",
            start_date="2026-11-10",
            end_date="2026-11-15",
        ),
        db_path=db_path,
    )

    first = generate_occurrences(date(2026, 11, 1), date(2026, 11, 20), db_path)
    second = generate_occurrences(date(2026, 11, 1), date(2026, 11, 20), db_path)
    assert first == 6
    assert second == 0


def test_completed_occurrence_history_preserved_when_recurrence_dates_change(db_path):
    task = create_task(
        TaskCreate(
            title="Task with history",
            task_type="recurring",
            recurrence_rule="daily",
            start_date="2026-11-01",
            end_date="2026-11-10",
        ),
        db_path=db_path,
    )

    generate_occurrences(date(2026, 11, 1), date(2026, 11, 10), db_path)

    # Complete the occurrence on 2026-11-08
    conn = get_connection(db_path)
    occ = conn.execute(
        "SELECT id FROM task_occurrences WHERE task_id = ? AND scheduled_date = '2026-11-08'",
        (task.id,),
    ).fetchone()
    occ_id = occ["id"]
    conn.close()

    complete_occurrence(occ_id, actual_minutes=30, notes="Completed on 8th", db_path=db_path)

    # Update task end_date to earlier: 2026-11-05
    update_task(task.id, {"end_date": "2026-11-05"}, db_path=db_path)

    conn = get_connection(db_path)
    try:
        # Completed occurrence on 2026-11-08 must still exist
        preserved_occ = conn.execute(
            "SELECT * FROM task_occurrences WHERE id = ?",
            (occ_id,),
        ).fetchone()
        assert preserved_occ is not None
        assert preserved_occ["status"] == "completed"

        # Pending occurrences after 2026-11-05 (e.g. 2026-11-06, 07, 09, 10) must be removed
        pending_after = conn.execute(
            "SELECT * FROM task_occurrences WHERE task_id = ? AND scheduled_date > '2026-11-05' AND status = 'pending'",
            (task.id,),
        ).fetchall()
        assert len(pending_after) == 0

        # Pending occurrences within range [2026-11-01, 2026-11-05] must still exist
        pending_within = conn.execute(
            "SELECT * FROM task_occurrences WHERE task_id = ? AND scheduled_date <= '2026-11-05'",
            (task.id,),
        ).fetchall()
        assert len(pending_within) == 5
    finally:
        conn.close()

    # History record is intact
    history = get_task_history(task.id, db_path=db_path)
    assert len(history) == 1
    assert history[0]["actual_minutes"] == 30
    assert history[0]["notes"] == "Completed on 8th"
