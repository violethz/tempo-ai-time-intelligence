"""Tests for one-time task scheduling, occurrence creation, duplicate prevention, and rescheduling."""

from datetime import date
import pytest

from app.database import get_connection, initialize_database
from app.history import complete_occurrence, skip_occurrence
from app.models import TaskCreate
from app.recurrence import (
    create_one_time_occurrence,
    generate_occurrences,
    get_occurrences,
    reschedule_one_time_occurrence,
    reschedule_one_time_task,
)
from app.tasks import create_task, get_task, update_task


@pytest.fixture
def db_path(tmp_path):
    path = tmp_path / "tempo_one_time_test.db"
    initialize_database(path)
    return path


@pytest.fixture
def sample_one_time_task(db_path):
    return create_task(
        TaskCreate(
            title="File Tax Return",
            estimated_minutes=60,
            task_type="one_time",
            preferred_time="14:00",
        ),
        db_path=db_path,
    )


class TestCreateOneTimeOccurrence:
    """Requirement 2 & 5: Creation, dates/times, and validation."""

    def test_create_one_time_occurrence_with_string_date(
        self, sample_one_time_task, db_path
    ):
        occ_id = create_one_time_occurrence(
            sample_one_time_task.id,
            "2026-11-20",
            db_path=db_path,
        )
        assert isinstance(occ_id, int)

        conn = get_connection(db_path)
        try:
            row = conn.execute(
                "SELECT * FROM task_occurrences WHERE id = ?",
                (occ_id,),
            ).fetchone()
            assert row is not None
            assert row["task_id"] == sample_one_time_task.id
            assert row["scheduled_date"] == "2026-11-20"
            assert row["start_time"] == "14:00"
            assert row["end_time"] == "15:00"
            assert row["status"] == "pending"
        finally:
            conn.close()

    def test_create_one_time_occurrence_with_date_object(
        self, sample_one_time_task, db_path
    ):
        occ_id = create_one_time_occurrence(
            sample_one_time_task.id,
            date(2026, 11, 22),
            db_path=db_path,
        )
        conn = get_connection(db_path)
        try:
            row = conn.execute(
                "SELECT * FROM task_occurrences WHERE id = ?",
                (occ_id,),
            ).fetchone()
            assert row["scheduled_date"] == "2026-11-22"
        finally:
            conn.close()

    def test_atomic_creation_with_start_date(self, db_path):
        """create_task with start_date atomically creates task and occurrence."""
        task = create_task(
            TaskCreate(
                title="Doctor Appointment",
                estimated_minutes=30,
                task_type="one_time",
                preferred_time="09:30",
                start_date="2026-11-25",
            ),
            db_path=db_path,
        )
        assert task.id is not None

        conn = get_connection(db_path)
        try:
            rows = conn.execute(
                "SELECT * FROM task_occurrences WHERE task_id = ?",
                (task.id,),
            ).fetchall()
            assert len(rows) == 1
            assert rows[0]["scheduled_date"] == "2026-11-25"
            assert rows[0]["start_time"] == "09:30"
            assert rows[0]["end_time"] == "10:00"
            assert rows[0]["status"] == "pending"
        finally:
            conn.close()

    def test_generate_occurrences_creates_one_time_occurrence(self, db_path):
        """generate_occurrences handles one-time tasks matching due date."""
        task = create_task(
            TaskCreate(
                title="Dentist Visit",
                estimated_minutes=45,
                task_type="one_time",
                preferred_time="11:00",
                start_date="2026-11-18",
            ),
            db_path=db_path,
        )
        # Clear occurrence to test generate_occurrences directly
        conn = get_connection(db_path)
        try:
            with conn:
                conn.execute(
                    "DELETE FROM task_occurrences WHERE task_id = ?",
                    (task.id,),
                )
        finally:
            conn.close()

        target = date(2026, 11, 18)
        inserted = generate_occurrences(target, target, db_path=db_path)
        assert inserted == 1

        occs = get_occurrences(target, db_path=db_path)
        matched = [o for o in occs if o["task_id"] == task.id]
        assert len(matched) == 1
        assert matched[0]["title"] == "Dentist Visit"
        assert matched[0]["start_time"] == "11:00"
        assert matched[0]["end_time"] == "11:45"
        assert matched[0]["task_type"] == "one_time"

    def test_unscheduled_preferred_time_has_none_start_end(self, db_path):
        task = create_task(
            TaskCreate(
                title="Read Book",
                estimated_minutes=30,
                task_type="one_time",
                preferred_time=None,
            ),
            db_path=db_path,
        )
        occ_id = create_one_time_occurrence(task.id, "2026-11-20", db_path=db_path)
        conn = get_connection(db_path)
        try:
            row = conn.execute(
                "SELECT * FROM task_occurrences WHERE id = ?",
                (occ_id,),
            ).fetchone()
            assert row["start_time"] is None
            assert row["end_time"] is None
        finally:
            conn.close()


class TestDuplicatePrevention:
    """Requirement 2 & 5: Preventing duplicate occurrences."""

    def test_create_duplicate_occurrence_raises_value_error(
        self, sample_one_time_task, db_path
    ):
        create_one_time_occurrence(
            sample_one_time_task.id,
            "2026-11-20",
            db_path=db_path,
        )
        with pytest.raises(ValueError, match="already exists"):
            create_one_time_occurrence(
                sample_one_time_task.id,
                "2026-11-20",
                db_path=db_path,
            )

    def test_generate_occurrences_does_not_duplicate(
        self, sample_one_time_task, db_path
    ):
        target = date(2026, 11, 20)
        create_one_time_occurrence(sample_one_time_task.id, target, db_path=db_path)

        inserted = generate_occurrences(target, target, db_path=db_path)
        assert inserted == 0

        conn = get_connection(db_path)
        try:
            count = conn.execute(
                "SELECT COUNT(*) FROM task_occurrences WHERE task_id = ?",
                (sample_one_time_task.id,),
            ).fetchone()[0]
            assert count == 1
        finally:
            conn.close()


class TestRescheduling:
    """Requirement 4 & 5: Rescheduling and preserving completion history."""

    def test_reschedule_pending_occurrence(
        self, sample_one_time_task, db_path
    ):
        occ_id = create_one_time_occurrence(
            sample_one_time_task.id,
            "2026-11-20",
            db_path=db_path,
        )
        reschedule_one_time_occurrence(occ_id, "2026-11-25", db_path=db_path)

        conn = get_connection(db_path)
        try:
            row = conn.execute(
                "SELECT scheduled_date FROM task_occurrences WHERE id = ?",
                (occ_id,),
            ).fetchone()
            assert row["scheduled_date"] == "2026-11-25"

            task = get_task(sample_one_time_task.id, db_path=db_path)
            assert task.start_date == "2026-11-25"
        finally:
            conn.close()

    def test_reschedule_via_update_task(self, sample_one_time_task, db_path):
        create_one_time_occurrence(
            sample_one_time_task.id,
            "2026-11-20",
            db_path=db_path,
        )
        update_task(
            sample_one_time_task.id,
            {"start_date": "2026-11-28"},
            db_path=db_path,
        )

        conn = get_connection(db_path)
        try:
            rows = conn.execute(
                "SELECT scheduled_date, status FROM task_occurrences WHERE task_id = ?",
                (sample_one_time_task.id,),
            ).fetchall()
            assert len(rows) == 1
            assert rows[0]["scheduled_date"] == "2026-11-28"
            assert rows[0]["status"] == "pending"
        finally:
            conn.close()

    def test_reschedule_one_time_task_helper(
        self, sample_one_time_task, db_path
    ):
        create_one_time_occurrence(
            sample_one_time_task.id,
            "2026-11-20",
            db_path=db_path,
        )
        reschedule_one_time_task(
            sample_one_time_task.id,
            "2026-11-27",
            db_path=db_path,
        )
        conn = get_connection(db_path)
        try:
            row = conn.execute(
                "SELECT scheduled_date FROM task_occurrences WHERE task_id = ?",
                (sample_one_time_task.id,),
            ).fetchone()
            assert row["scheduled_date"] == "2026-11-27"
        finally:
            conn.close()

    def test_cannot_reschedule_completed_occurrence(
        self, sample_one_time_task, db_path
    ):
        occ_id = create_one_time_occurrence(
            sample_one_time_task.id,
            "2026-11-20",
            db_path=db_path,
        )
        complete_occurrence(occ_id, actual_minutes=45, db_path=db_path)

        with pytest.raises(ValueError, match="completed"):
            reschedule_one_time_occurrence(occ_id, "2026-11-25", db_path=db_path)

        with pytest.raises(ValueError, match="completed"):
            update_task(
                sample_one_time_task.id,
                {"start_date": "2026-11-25"},
                db_path=db_path,
            )

        # Occurrence date and history remain preserved
        conn = get_connection(db_path)
        try:
            occ = conn.execute(
                "SELECT scheduled_date, status FROM task_occurrences WHERE id = ?",
                (occ_id,),
            ).fetchone()
            assert occ["scheduled_date"] == "2026-11-20"
            assert occ["status"] == "completed"

            hist = conn.execute(
                "SELECT actual_minutes FROM task_history WHERE occurrence_id = ?",
                (occ_id,),
            ).fetchone()
            assert hist["actual_minutes"] == 45
        finally:
            conn.close()

    def test_cannot_reschedule_skipped_occurrence(
        self, sample_one_time_task, db_path
    ):
        occ_id = create_one_time_occurrence(
            sample_one_time_task.id,
            "2026-11-20",
            db_path=db_path,
        )
        skip_occurrence(occ_id, db_path=db_path)

        with pytest.raises(ValueError, match="skipped"):
            reschedule_one_time_occurrence(occ_id, "2026-11-25", db_path=db_path)

        with pytest.raises(ValueError, match="skipped"):
            update_task(
                sample_one_time_task.id,
                {"start_date": "2026-11-25"},
                db_path=db_path,
            )


class TestValidationAndInvalidInputs:
    """Requirement 5: Invalid inputs and constraints."""

    def test_nonexistent_task_raises(self, db_path):
        with pytest.raises(ValueError, match="does not exist"):
            create_one_time_occurrence(99999, "2026-11-20", db_path=db_path)

    def test_recurring_task_raises(self, db_path):
        rec_task = create_task(
            TaskCreate(
                title="Daily Workout",
                task_type="recurring",
                recurrence_rule="daily",
            ),
            db_path=db_path,
        )
        with pytest.raises(ValueError, match="not 'one_time'"):
            create_one_time_occurrence(rec_task.id, "2026-11-20", db_path=db_path)

    def test_invalid_date_format_raises(self, sample_one_time_task, db_path):
        with pytest.raises(ValueError, match="YYYY-MM-DD"):
            create_one_time_occurrence(
                sample_one_time_task.id,
                "20-11-2026",
                db_path=db_path,
            )

        with pytest.raises(ValueError, match="YYYY-MM-DD"):
            create_one_time_occurrence(
                sample_one_time_task.id,
                "not-a-date",
                db_path=db_path,
            )

    def test_reschedule_nonexistent_occurrence_raises(self, db_path):
        with pytest.raises(ValueError, match="does not exist"):
            reschedule_one_time_occurrence(88888, "2026-11-25", db_path=db_path)


class TestPersistence:
    """Requirement 5: Persistence across connections."""

    def test_persistence_across_connections(self, db_path):
        task = create_task(
            TaskCreate(
                title="Clean Garage",
                estimated_minutes=90,
                task_type="one_time",
                preferred_time="10:00",
                start_date="2026-11-29",
            ),
            db_path=db_path,
        )

        # Open completely fresh connection
        conn2 = get_connection(db_path)
        try:
            row = conn2.execute(
                """
                SELECT o.id, o.scheduled_date, o.start_time, o.end_time, o.status, t.title
                FROM task_occurrences o
                JOIN tasks t ON o.task_id = t.id
                WHERE o.task_id = ?
                """,
                (task.id,),
            ).fetchone()
            assert row is not None
            assert row["title"] == "Clean Garage"
            assert row["scheduled_date"] == "2026-11-29"
            assert row["start_time"] == "10:00"
            assert row["end_time"] == "11:30"
            assert row["status"] == "pending"
        finally:
            conn2.close()
