
"""Tests for task edit, delete, archive, and recurrence reconciliation."""

from datetime import date, timedelta

import pytest

from app.database import initialize_database, get_connection
from app.models import TaskCreate
from app.recurrence import (
    generate_occurrences,
    get_occurrences,
    reconcile_task_occurrences,
)
from app.tasks import (
    create_task,
    get_task,
    update_task,
    archive_task,
    delete_task,
)


@pytest.fixture
def db_path(tmp_path):
    path = tmp_path / "tempo_test.db"
    initialize_database(path)
    return path


@pytest.fixture
def recurring_weekly_task(db_path):
    """Create a recurring weekly task (Mondays) with occurrences."""
    task = create_task(
        TaskCreate(
            title="Weekly standup",
            estimated_minutes=30,
            task_type="recurring",
            recurrence_rule="weekly",
            recurrence_weekday=0,  # Monday
            preferred_time="09:00",
        ),
        db_path=db_path,
    )
    # Generate occurrences for a 2-week window starting from a known Monday
    monday = date(2026, 11, 16)  # This is a Monday
    generate_occurrences(monday, monday + timedelta(days=13), db_path=db_path)
    return task


@pytest.fixture
def recurring_daily_task(db_path):
    """Create a recurring daily task with occurrences."""
    task = create_task(
        TaskCreate(
            title="Daily review",
            estimated_minutes=15,
            task_type="recurring",
            recurrence_rule="daily",
            preferred_time="18:00",
        ),
        db_path=db_path,
    )
    start = date(2026, 11, 16)
    generate_occurrences(start, start + timedelta(days=6), db_path=db_path)
    return task


# ------------------------------------------------------------------ Edit --

class TestEditTask:
    """Tests for editing task properties."""

    def test_edit_title(self, recurring_daily_task, db_path):
        update_task(
            recurring_daily_task.id,
            {"title": "Evening review"},
            db_path=db_path,
        )
        task = get_task(recurring_daily_task.id, db_path=db_path)
        assert task.title == "Evening review"

    def test_edit_priority(self, recurring_daily_task, db_path):
        update_task(
            recurring_daily_task.id,
            {"priority": "high"},
            db_path=db_path,
        )
        task = get_task(recurring_daily_task.id, db_path=db_path)
        assert task.priority == "high"

    def test_edit_preferred_time_updates_pending_occurrences(
        self, recurring_daily_task, db_path
    ):
        """Changing preferred_time should update pending occurrence times."""
        update_task(
            recurring_daily_task.id,
            {"preferred_time": "20:00"},
            db_path=db_path,
        )

        start = date(2026, 11, 16)
        occs = get_occurrences(start, db_path=db_path)
        for occ in occs:
            if occ["task_id"] == recurring_daily_task.id:
                assert occ["start_time"] == "20:00"

    def test_edit_weekday_removes_old_generates_new(
        self, recurring_weekly_task, db_path
    ):
        """Changing weekday from Monday to Wednesday should remove Monday
        pending occurrences and generate Wednesday ones within the same
        window.  Reconciliation only covers [min_pending, max_existing],
        so Wednesdays beyond the original Monday window are not created."""
        monday1 = date(2026, 11, 16)
        monday2 = date(2026, 11, 23)

        # Verify Monday occurrences exist before edit
        occ_before = get_occurrences(monday1, db_path=db_path)
        monday_occs = [
            o for o in occ_before
            if o["task_id"] == recurring_weekly_task.id
        ]
        assert len(monday_occs) == 1

        # Change weekday to Wednesday (2)
        update_task(
            recurring_weekly_task.id,
            {"recurrence_weekday": 2},
            db_path=db_path,
        )

        # Monday occurrences should be gone
        occ_mon1 = get_occurrences(monday1, db_path=db_path)
        occ_mon2 = get_occurrences(monday2, db_path=db_path)
        assert not [
            o for o in occ_mon1
            if o["task_id"] == recurring_weekly_task.id
        ]
        assert not [
            o for o in occ_mon2
            if o["task_id"] == recurring_weekly_task.id
        ]

        # Wednesday Nov 18 is inside the original [Nov 16, Nov 23] window
        wed1 = date(2026, 11, 18)
        occ_wed1 = get_occurrences(wed1, db_path=db_path)

        assert [
            o for o in occ_wed1
            if o["task_id"] == recurring_weekly_task.id
        ]

    def test_edit_preserves_completed_occurrences(
        self, recurring_weekly_task, db_path
    ):
        """Completed/skipped occurrences must survive a weekday change."""
        monday1 = date(2026, 11, 16)

        # Complete the first Monday occurrence
        occs = get_occurrences(monday1, db_path=db_path)
        monday_occ = [
            o for o in occs
            if o["task_id"] == recurring_weekly_task.id
        ][0]

        conn = get_connection(db_path)
        try:
            with conn:
                conn.execute(
                    "UPDATE task_occurrences SET status = 'completed' WHERE id = ?",
                    (monday_occ["id"],),
                )
                conn.execute(
                    "INSERT INTO task_history (occurrence_id, actual_minutes) VALUES (?, ?)",
                    (monday_occ["id"], 25),
                )
        finally:
            conn.close()

        # Now change weekday to Wednesday
        update_task(
            recurring_weekly_task.id,
            {"recurrence_weekday": 2},
            db_path=db_path,
        )

        # The completed Monday occurrence should still exist
        conn = get_connection(db_path)
        try:
            row = conn.execute(
                "SELECT status FROM task_occurrences WHERE id = ?",
                (monday_occ["id"],),
            ).fetchone()
            assert row is not None
            assert row["status"] == "completed"

            # And history should be preserved
            hist = conn.execute(
                "SELECT actual_minutes FROM task_history WHERE occurrence_id = ?",
                (monday_occ["id"],),
            ).fetchone()
            assert hist is not None
            assert hist["actual_minutes"] == 25
        finally:
            conn.close()

    def test_edit_recurrence_rule_from_weekly_to_daily(
        self, recurring_weekly_task, db_path
    ):
        """Switching from weekly to daily should generate daily occurrences."""
        update_task(
            recurring_weekly_task.id,
            {"recurrence_rule": "daily", "recurrence_weekday": None},
            db_path=db_path,
        )

        # Should now have occurrences every day in the window
        tuesday = date(2026, 11, 17)
        occs = get_occurrences(tuesday, db_path=db_path)
        assert [
            o for o in occs
            if o["task_id"] == recurring_weekly_task.id
        ]

    def test_edit_invalid_field_raises(self, recurring_daily_task, db_path):
        with pytest.raises(ValueError, match="Unknown or non-editable"):
            update_task(
                recurring_daily_task.id,
                {"created_at": "2020-01-01"},
                db_path=db_path,
            )


# ---------------------------------------------------------------- Delete --

class TestDeleteTask:
    """Tests for permanent task deletion."""

    def test_delete_removes_occurrences(self, recurring_daily_task, db_path):
        task_id = recurring_daily_task.id
        delete_task(task_id, db_path=db_path)

        conn = get_connection(db_path)
        try:
            count = conn.execute(
                "SELECT COUNT(*) FROM task_occurrences WHERE task_id = ?",
                (task_id,),
            ).fetchone()[0]
            assert count == 0
        finally:
            conn.close()

    def test_delete_removes_history(self, recurring_daily_task, db_path):
        """History should cascade-delete when the task is deleted."""
        task_id = recurring_daily_task.id

        # Complete one occurrence to create history
        start = date(2026, 11, 16)
        occs = get_occurrences(start, db_path=db_path)
        occ = [o for o in occs if o["task_id"] == task_id][0]

        conn = get_connection(db_path)
        try:
            with conn:
                conn.execute(
                    "UPDATE task_occurrences SET status = 'completed' WHERE id = ?",
                    (occ["id"],),
                )
                conn.execute(
                    "INSERT INTO task_history (occurrence_id, actual_minutes) VALUES (?, ?)",
                    (occ["id"], 15),
                )
        finally:
            conn.close()

        delete_task(task_id, db_path=db_path)

        conn = get_connection(db_path)
        try:
            hist_count = conn.execute(
                "SELECT COUNT(*) FROM task_history WHERE occurrence_id = ?",
                (occ["id"],),
            ).fetchone()[0]
            assert hist_count == 0
        finally:
            conn.close()

    def test_delete_nonexistent_raises(self, db_path):
        with pytest.raises(ValueError, match="does not exist"):
            delete_task(9999, db_path=db_path)

    def test_delete_task_not_in_get_task(self, recurring_daily_task, db_path):
        delete_task(recurring_daily_task.id, db_path=db_path)
        assert get_task(recurring_daily_task.id, db_path=db_path) is None


# --------------------------------------------------------------- Archive --

class TestArchiveTask:
    """Tests for archiving tasks."""

    def test_archive_sets_inactive(self, recurring_daily_task, db_path):
        archive_task(recurring_daily_task.id, db_path=db_path)
        task = get_task(recurring_daily_task.id, db_path=db_path)
        assert task is not None
        assert task.is_active is False

    def test_archived_task_hidden_from_occurrences(
        self, recurring_daily_task, db_path
    ):
        """get_occurrences filters out inactive tasks."""
        start = date(2026, 11, 16)

        occs_before = get_occurrences(start, db_path=db_path)
        assert any(
            o["task_id"] == recurring_daily_task.id for o in occs_before
        )

        archive_task(recurring_daily_task.id, db_path=db_path)

        occs_after = get_occurrences(start, db_path=db_path)
        assert not any(
            o["task_id"] == recurring_daily_task.id for o in occs_after
        )

    def test_archived_task_preserves_completed_history(
        self, recurring_daily_task, db_path
    ):
        """Archive preserves completed occurrences and their history."""
        task_id = recurring_daily_task.id
        start = date(2026, 11, 16)
        occs = get_occurrences(start, db_path=db_path)
        occ = [o for o in occs if o["task_id"] == task_id][0]

        conn = get_connection(db_path)
        try:
            with conn:
                conn.execute(
                    "UPDATE task_occurrences SET status = 'completed' WHERE id = ?",
                    (occ["id"],),
                )
                conn.execute(
                    "INSERT INTO task_history (occurrence_id, actual_minutes) VALUES (?, ?)",
                    (occ["id"], 15),
                )
        finally:
            conn.close()

        archive_task(task_id, db_path=db_path)

        conn = get_connection(db_path)
        try:
            row = conn.execute(
                "SELECT status FROM task_occurrences WHERE id = ?",
                (occ["id"],),
            ).fetchone()
            assert row is not None
            assert row["status"] == "completed"

            hist = conn.execute(
                "SELECT actual_minutes FROM task_history WHERE occurrence_id = ?",
                (occ["id"],),
            ).fetchone()
            assert hist is not None
            assert hist["actual_minutes"] == 15
        finally:
            conn.close()

    def test_archived_task_removes_pending_occurrences(
        self, recurring_daily_task, db_path
    ):
        """Archiving removes all pending occurrences."""
        task_id = recurring_daily_task.id

        archive_task(task_id, db_path=db_path)

        conn = get_connection(db_path)
        try:
            pending = conn.execute(
                "SELECT COUNT(*) FROM task_occurrences WHERE task_id = ? AND status = 'pending'",
                (task_id,),
            ).fetchone()[0]
            assert pending == 0
        finally:
            conn.close()

    def test_archive_does_not_generate_new_occurrences(
        self, recurring_daily_task, db_path
    ):
        """After archiving, generate_occurrences should not create new ones."""
        task_id = recurring_daily_task.id
        archive_task(task_id, db_path=db_path)

        # Try to generate new occurrences
        future = date(2026, 12, 1)
        generate_occurrences(future, future + timedelta(days=7), db_path=db_path)

        conn = get_connection(db_path)
        try:
            count = conn.execute(
                "SELECT COUNT(*) FROM task_occurrences WHERE task_id = ? AND status = 'pending'",
                (task_id,),
            ).fetchone()[0]
            assert count == 0
        finally:
            conn.close()

    def test_archive_nonexistent_raises(self, db_path):
        with pytest.raises(ValueError, match="does not exist"):
            archive_task(9999, db_path=db_path)


# --------------------------------------------------------- Reconciliation --

class TestReconciliation:
    """Tests for occurrence reconciliation after edits."""

    def test_no_duplicates_on_repeated_generation(
        self, recurring_daily_task, db_path
    ):
        """Running generate_occurrences twice should not create duplicates."""
        start = date(2026, 11, 16)
        end = start + timedelta(days=6)

        generate_occurrences(start, end, db_path=db_path)
        generate_occurrences(start, end, db_path=db_path)

        conn = get_connection(db_path)
        try:
            count = conn.execute(
                "SELECT COUNT(*) FROM task_occurrences WHERE task_id = ?",
                (recurring_daily_task.id,),
            ).fetchone()[0]
            # 7 days of occurrences
            assert count == 7
        finally:
            conn.close()

    def test_reconcile_updates_start_time(
        self, recurring_daily_task, db_path
    ):
        """Reconciliation should update start_time for pending occurrences."""
        task = get_task(recurring_daily_task.id, db_path=db_path)

        # Verify initial preferred_time
        assert task.preferred_time == "18:00"

        # Manually update the task's preferred_time in DB
        conn = get_connection(db_path)
        try:
            with conn:
                conn.execute(
                    "UPDATE tasks SET preferred_time = ? WHERE id = ?",
                    ("07:00", task.id),
                )
        finally:
            conn.close()

        # Reconcile
        updated_task = get_task(task.id, db_path=db_path)
        reconcile_task_occurrences(updated_task, db_path=db_path)

        conn = get_connection(db_path)
        try:
            rows = conn.execute(
                "SELECT start_time FROM task_occurrences WHERE task_id = ? AND status = 'pending'",
                (task.id,),
            ).fetchall()
            for row in rows:
                assert row["start_time"] == "07:00"
        finally:
            conn.close()

    def test_reconcile_skipped_occurrences_preserved(
        self, recurring_daily_task, db_path
    ):
        """Skipped occurrences survive reconciliation."""
        start = date(2026, 11, 16)
        occs = get_occurrences(start, db_path=db_path)
        occ = [o for o in occs if o["task_id"] == recurring_daily_task.id][0]

        conn = get_connection(db_path)
        try:
            with conn:
                conn.execute(
                    "UPDATE task_occurrences SET status = 'skipped' WHERE id = ?",
                    (occ["id"],),
                )
        finally:
            conn.close()

        task = get_task(recurring_daily_task.id, db_path=db_path)
        reconcile_task_occurrences(task, db_path=db_path)

        conn = get_connection(db_path)
        try:
            row = conn.execute(
                "SELECT status FROM task_occurrences WHERE id = ?",
                (occ["id"],),
            ).fetchone()
            assert row is not None
            assert row["status"] == "skipped"
        finally:
            conn.close()

    def test_edit_start_date_removes_out_of_range_occurrences(self, db_path):
        """Setting start_date should remove pending occurrences before it."""
        task = create_task(
            TaskCreate(
                title="Bounded task",
                estimated_minutes=20,
                task_type="recurring",
                recurrence_rule="daily",
            ),
            db_path=db_path,
        )

        start = date(2026, 11, 16)
        generate_occurrences(start, start + timedelta(days=6), db_path=db_path)

        # Now set start_date to Nov 19 — occurrences before that should be removed
        update_task(
            task.id,
            {"start_date": "2026-11-19"},
            db_path=db_path,
        )

        conn = get_connection(db_path)
        try:
            rows = conn.execute(
                "SELECT scheduled_date FROM task_occurrences WHERE task_id = ? AND status = 'pending' ORDER BY scheduled_date",
                (task.id,),
            ).fetchall()

            dates = [row["scheduled_date"] for row in rows]
            for d in dates:
                assert d >= "2026-11-19"
        finally:
            conn.close()

    def test_edit_end_date_removes_out_of_range_occurrences(self, db_path):
        """Setting end_date should remove pending occurrences after it."""
        task = create_task(
            TaskCreate(
                title="End-bounded task",
                estimated_minutes=20,
                task_type="recurring",
                recurrence_rule="daily",
            ),
            db_path=db_path,
        )

        start = date(2026, 11, 16)
        generate_occurrences(start, start + timedelta(days=6), db_path=db_path)

        # Set end_date to Nov 19
        update_task(
            task.id,
            {"end_date": "2026-11-19"},
            db_path=db_path,
        )

        conn = get_connection(db_path)
        try:
            rows = conn.execute(
                "SELECT scheduled_date FROM task_occurrences WHERE task_id = ? AND status = 'pending' ORDER BY scheduled_date",
                (task.id,),
            ).fetchall()

            dates = [row["scheduled_date"] for row in rows]
            for d in dates:
                assert d <= "2026-11-19"
        finally:
            conn.close()
