"""Tests for Part 07: Chronological scheduling, timeline, rescheduling,
conflict detection, daily metrics, and AI scheduling architecture.
"""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from app.database import get_connection, initialize_database
from app.history import complete_occurrence, skip_occurrence
from app.models import TaskCreate
from app.recurrence import (
    calculate_end_time,
    generate_occurrences,
    get_occurrences,
)
from app.scheduling import (
    DailyMetrics,
    ScheduleProposal,
    _intervals_overlap,
    _merge_intervals,
    apply_proposals,
    compute_daily_metrics,
    detect_conflicts,
    reschedule_occurrence,
    validate_proposals,
)
from app.tasks import create_task, archive_task, update_task


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def db_path(tmp_path):
    """Isolated temporary database for each test."""
    path = tmp_path / "tempo_test7.db"
    initialize_database(path)
    return path


def make_task(db_path, title="Task", preferred_time=None, duration=60,
              task_type="recurring", rule="daily", weekday=None,
              start_date=None, end_date=None):
    return create_task(
        TaskCreate(
            title=title,
            task_type=task_type,
            recurrence_rule=rule if task_type == "recurring" else "none",
            recurrence_weekday=weekday,
            preferred_time=preferred_time,
            estimated_minutes=duration,
            start_date=start_date,
            end_date=end_date,
        ),
        db_path=db_path,
    )


def add_occurrence(db_path, task_id, scheduled_date, start_time, end_time,
                   status="pending"):
    conn = get_connection(db_path)
    try:
        with conn:
            conn.execute(
                """
                INSERT INTO task_occurrences
                    (task_id, scheduled_date, start_time, end_time, status)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(task_id, scheduled_date) DO UPDATE
                SET start_time=excluded.start_time,
                    end_time=excluded.end_time,
                    status=excluded.status
                """,
                (task_id, scheduled_date, start_time, end_time, status),
            )
            return conn.execute(
                "SELECT id FROM task_occurrences WHERE task_id=? AND scheduled_date=?",
                (task_id, scheduled_date),
            ).fetchone()["id"]
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Ex01 – Chronological ordering
# ---------------------------------------------------------------------------


class TestChronologicalOrdering:

    def test_scheduled_tasks_ordered_by_start_time(self, db_path):
        """Occurrences must be returned sorted earliest-first."""
        t1 = make_task(db_path, title="Late task", preferred_time="14:00", duration=60)
        t2 = make_task(db_path, title="Early task", preferred_time="08:00", duration=60)
        t3 = make_task(db_path, title="Mid task", preferred_time="11:00", duration=90)

        target = date(2026, 11, 11)
        generate_occurrences(target, target, db_path)
        occs = get_occurrences(target, db_path)

        assert len(occs) == 3
        times = [o["start_time"] for o in occs]
        assert times == sorted(times)
        assert times[0] == "08:00"
        assert times[1] == "11:00"
        assert times[2] == "14:00"

    def test_unscheduled_tasks_appear_last(self, db_path):
        """Tasks without a start time must follow all scheduled tasks."""
        make_task(db_path, title="Scheduled", preferred_time="09:00", duration=30)
        make_task(db_path, title="Unscheduled", preferred_time=None, duration=30)

        target = date(2026, 11, 11)
        generate_occurrences(target, target, db_path)
        occs = get_occurrences(target, db_path)

        assert len(occs) == 2
        assert occs[0]["start_time"] == "09:00"
        assert occs[1]["start_time"] is None

    def test_identical_start_times_deterministic(self, db_path):
        """Tasks with the same start time are sorted by id (deterministic)."""
        t1 = make_task(db_path, title="A", preferred_time="09:00", duration=30)
        t2 = make_task(db_path, title="B", preferred_time="09:00", duration=45)

        target = date(2026, 11, 11)
        generate_occurrences(target, target, db_path)
        occs = get_occurrences(target, db_path)

        assert len(occs) == 2
        # Both have same start_time; order by id means t1 < t2
        assert occs[0]["task_id"] == t1.id
        assert occs[1]["task_id"] == t2.id

    def test_completed_skipped_preserve_chronological_position(self, db_path):
        """Status changes must not alter sort order."""
        t1 = make_task(db_path, title="Early", preferred_time="08:00", duration=60)
        t2 = make_task(db_path, title="Late", preferred_time="12:00", duration=60)

        target = date(2026, 11, 11)
        generate_occurrences(target, target, db_path)
        occs = get_occurrences(target, db_path)
        # Complete the late task
        complete_occurrence(occs[1]["id"], db_path=db_path)

        occs_after = get_occurrences(target, db_path)
        assert occs_after[0]["title"] == "Early"
        assert occs_after[1]["title"] == "Late"

    def test_creation_order_irrelevant(self, db_path):
        """Tasks created later but with earlier times appear first."""
        # Create in reverse chronological order
        make_task(db_path, title="11:00 task", preferred_time="11:00", duration=60)
        make_task(db_path, title="09:00 task", preferred_time="09:00", duration=60)

        target = date(2026, 11, 11)
        generate_occurrences(target, target, db_path)
        occs = get_occurrences(target, db_path)

        assert occs[0]["start_time"] == "09:00"
        assert occs[1]["start_time"] == "11:00"


# ---------------------------------------------------------------------------
# Ex02 – End-time calculation
# ---------------------------------------------------------------------------


class TestEndTimeCalculation:

    def test_basic_end_time(self):
        assert calculate_end_time("09:00", 60) == "10:00"
        assert calculate_end_time("09:00", 90) == "10:30"
        assert calculate_end_time("23:00", 120) == "01:00"

    def test_cross_midnight(self):
        """Tasks that extend past midnight must calculate correctly."""
        assert calculate_end_time("23:30", 60) == "00:30"
        assert calculate_end_time("22:00", 180) == "01:00"

    def test_no_time_no_end(self):
        assert calculate_end_time(None, 60) is None
        assert calculate_end_time("09:00", None) is None

    def test_occurrence_stores_end_time(self, db_path):
        make_task(db_path, title="T", preferred_time="10:00", duration=45)
        target = date(2026, 11, 11)
        generate_occurrences(target, target, db_path)
        occs = get_occurrences(target, db_path)
        assert occs[0]["end_time"] == "10:45"


# ---------------------------------------------------------------------------
# Ex03 – Manual rescheduling (occurrence-level)
# ---------------------------------------------------------------------------


class TestManualRescheduling:

    def _make_pending_occurrence(self, db_path):
        task = make_task(db_path, title="T", preferred_time="09:00", duration=60)
        target = date(2026, 11, 11)
        generate_occurrences(target, target, db_path)
        occs = get_occurrences(target, db_path)
        return task, occs[0]["id"]

    def test_change_date(self, db_path):
        task, occ_id = self._make_pending_occurrence(db_path)
        reschedule_occurrence(occ_id, new_date="2026-11-15", db_path=db_path)

        conn = get_connection(db_path)
        try:
            row = conn.execute(
                "SELECT scheduled_date FROM task_occurrences WHERE id=?",
                (occ_id,),
            ).fetchone()
            assert row["scheduled_date"] == "2026-11-15"
        finally:
            conn.close()

    def test_change_start_time(self, db_path):
        task, occ_id = self._make_pending_occurrence(db_path)
        reschedule_occurrence(occ_id, new_start_time="14:00", db_path=db_path)

        conn = get_connection(db_path)
        try:
            row = conn.execute(
                "SELECT start_time, end_time FROM task_occurrences WHERE id=?",
                (occ_id,),
            ).fetchone()
            assert row["start_time"] == "14:00"
            assert row["end_time"] == "15:00"  # 60 min duration
        finally:
            conn.close()

    def test_change_duration_recalculates_end(self, db_path):
        task, occ_id = self._make_pending_occurrence(db_path)
        reschedule_occurrence(occ_id, new_duration_minutes=90, db_path=db_path)

        conn = get_connection(db_path)
        try:
            row = conn.execute(
                "SELECT start_time, end_time FROM task_occurrences WHERE id=?",
                (occ_id,),
            ).fetchone()
            assert row["start_time"] == "09:00"
            assert row["end_time"] == "10:30"
        finally:
            conn.close()

    def test_cannot_reschedule_completed(self, db_path):
        task, occ_id = self._make_pending_occurrence(db_path)
        complete_occurrence(occ_id, db_path=db_path)
        with pytest.raises(ValueError, match="completed"):
            reschedule_occurrence(occ_id, new_date="2026-11-20", db_path=db_path)

    def test_cannot_reschedule_skipped(self, db_path):
        task, occ_id = self._make_pending_occurrence(db_path)
        skip_occurrence(occ_id, db_path=db_path)
        with pytest.raises(ValueError, match="skipped"):
            reschedule_occurrence(occ_id, new_date="2026-11-20", db_path=db_path)

    def test_nonexistent_occurrence_raises(self, db_path):
        with pytest.raises(ValueError, match="does not exist"):
            reschedule_occurrence(99999, new_date="2026-11-20", db_path=db_path)

    def test_invalid_date_format_raises(self, db_path):
        task, occ_id = self._make_pending_occurrence(db_path)
        with pytest.raises(ValueError, match="YYYY-MM-DD"):
            reschedule_occurrence(occ_id, new_date="11-15-2026", db_path=db_path)

    def test_invalid_time_format_raises(self, db_path):
        task, occ_id = self._make_pending_occurrence(db_path)
        with pytest.raises(ValueError, match="HH:MM"):
            reschedule_occurrence(occ_id, new_start_time="9:00", db_path=db_path)

    def test_recurring_occurrence_rescheduled_independently(self, db_path):
        """Rescheduling one occurrence must NOT change the series."""
        task = make_task(db_path, title="Daily", preferred_time="08:00", duration=30)
        d1 = date(2026, 11, 11)
        d2 = date(2026, 11, 12)
        generate_occurrences(d1, d2, db_path)

        occ1 = get_occurrences(d1, db_path)[0]
        reschedule_occurrence(occ1["id"], new_start_time="10:00", db_path=db_path)

        # Day 2 occurrence must be unchanged
        occ2 = get_occurrences(d2, db_path)[0]
        assert occ2["start_time"] == "08:00"

    def test_one_time_task_rescheduled(self, db_path):
        """One-time task occurrence can also be rescheduled."""
        task = create_task(
            TaskCreate(
                title="One-off",
                task_type="one_time",
                preferred_time="10:00",
                estimated_minutes=60,
                start_date="2026-11-11",
            ),
            db_path=db_path,
        )
        occs = get_occurrences(date(2026, 11, 11), db_path)
        assert len(occs) == 1
        occ_id = occs[0]["id"]

        reschedule_occurrence(occ_id, new_date="2026-11-15", new_start_time="14:00",
                               db_path=db_path)

        conn = get_connection(db_path)
        try:
            row = conn.execute(
                "SELECT scheduled_date, start_time, end_time FROM task_occurrences WHERE id=?",
                (occ_id,),
            ).fetchone()
            assert row["scheduled_date"] == "2026-11-15"
            assert row["start_time"] == "14:00"
            assert row["end_time"] == "15:00"
        finally:
            conn.close()

    def test_persistence_after_occurrence_regeneration(self, db_path):
        """Manually rescheduled times must survive subsequent generate_occurrences calls."""
        task = make_task(db_path, title="T", preferred_time="08:00", duration=30)
        target = date(2026, 11, 11)
        generate_occurrences(target, target, db_path)
        occ = get_occurrences(target, db_path)[0]

        # Move it to 10:00
        reschedule_occurrence(occ["id"], new_start_time="10:00", db_path=db_path)

        # Re-run generation (idempotent — existing occurrence unchanged)
        generate_occurrences(target, target, db_path)

        conn = get_connection(db_path)
        try:
            row = conn.execute(
                "SELECT start_time FROM task_occurrences WHERE id=?",
                (occ["id"],),
            ).fetchone()
            assert row["start_time"] == "10:00"
        finally:
            conn.close()

    def test_unscheduled_task_can_be_assigned_time(self, db_path):
        """An unscheduled occurrence can have a time assigned via reschedule."""
        task = make_task(db_path, title="No time", preferred_time=None, duration=30)
        target = date(2026, 11, 11)
        generate_occurrences(target, target, db_path)
        occ = get_occurrences(target, db_path)[0]
        assert occ["start_time"] is None

        reschedule_occurrence(occ["id"], new_start_time="11:00", db_path=db_path)

        conn = get_connection(db_path)
        try:
            row = conn.execute(
                "SELECT start_time, end_time FROM task_occurrences WHERE id=?",
                (occ["id"],),
            ).fetchone()
            assert row["start_time"] == "11:00"
            assert row["end_time"] == "11:30"
        finally:
            conn.close()


# ---------------------------------------------------------------------------
# Ex04 – Conflict detection
# ---------------------------------------------------------------------------


class TestConflictDetection:

    def test_no_conflict_for_consecutive_tasks(self, db_path):
        """09:00–10:00 and 10:00–11:00 must NOT conflict."""
        t1 = make_task(db_path, title="A", preferred_time="09:00", duration=60)
        t2 = make_task(db_path, title="B", preferred_time="10:00", duration=60)
        target = date(2026, 11, 11)
        generate_occurrences(target, target, db_path)
        conflicts = detect_conflicts(target, db_path)
        assert len(conflicts) == 0

    def test_partial_overlap_detected(self, db_path):
        """09:00–10:30 overlaps with 10:00–11:00."""
        t1 = make_task(db_path, title="A", preferred_time="09:00", duration=90)
        t2 = make_task(db_path, title="B", preferred_time="10:00", duration=60)
        target = date(2026, 11, 11)
        generate_occurrences(target, target, db_path)
        conflicts = detect_conflicts(target, db_path)
        assert len(conflicts) == 1

    def test_full_overlap_detected(self, db_path):
        """09:00–11:00 fully contains 09:30–10:30."""
        t1 = make_task(db_path, title="Long", preferred_time="09:00", duration=120)
        t2 = make_task(db_path, title="Short", preferred_time="09:30", duration=60)
        target = date(2026, 11, 11)
        generate_occurrences(target, target, db_path)
        conflicts = detect_conflicts(target, db_path)
        assert len(conflicts) == 1

    def test_identical_start_time_conflict(self, db_path):
        """Two tasks starting at the same time are a conflict."""
        t1 = make_task(db_path, title="A", preferred_time="09:00", duration=30)
        t2 = make_task(db_path, title="B", preferred_time="09:00", duration=45)
        target = date(2026, 11, 11)
        generate_occurrences(target, target, db_path)
        conflicts = detect_conflicts(target, db_path)
        assert len(conflicts) == 1

    def test_skipped_occurrence_excluded(self, db_path):
        """Skipped occurrences do not participate in conflict detection."""
        t1 = make_task(db_path, title="A", preferred_time="09:00", duration=90)
        t2 = make_task(db_path, title="B", preferred_time="10:00", duration=60)
        target = date(2026, 11, 11)
        generate_occurrences(target, target, db_path)
        # Skip t1's occurrence
        occs = get_occurrences(target, db_path)
        occ_a = next(o for o in occs if o["task_id"] == t1.id)
        skip_occurrence(occ_a["id"], db_path=db_path)
        conflicts = detect_conflicts(target, db_path)
        assert len(conflicts) == 0

    def test_unscheduled_occurrence_excluded(self, db_path):
        """Occurrences without times are not checked for conflicts."""
        make_task(db_path, title="No time", preferred_time=None, duration=60)
        make_task(db_path, title="Scheduled", preferred_time="09:00", duration=60)
        target = date(2026, 11, 11)
        generate_occurrences(target, target, db_path)
        conflicts = detect_conflicts(target, db_path)
        assert len(conflicts) == 0

    def test_cross_midnight_conflict(self):
        """23:00–01:00 overlaps with 00:30–02:00."""
        # Test the internal overlap logic directly (no DB needed)
        from app.scheduling import _time_to_minutes
        sa = _time_to_minutes("23:00")
        ea = _time_to_minutes("01:00")  # wraps midnight
        sb = _time_to_minutes("00:30")
        eb = _time_to_minutes("02:00")
        assert _intervals_overlap(sa, ea, sb, eb)

    def test_cross_midnight_non_conflict(self):
        """23:00–00:00 does NOT overlap with 00:00–01:00."""
        from app.scheduling import _time_to_minutes
        sa = _time_to_minutes("23:00")
        ea = _time_to_minutes("00:00")  # exactly midnight
        sb = _time_to_minutes("00:00")
        eb = _time_to_minutes("01:00")
        assert not _intervals_overlap(sa, ea, sb, eb)

    def test_intervals_overlap_basic(self):
        assert _intervals_overlap(0, 60, 30, 90)       # partial
        assert _intervals_overlap(0, 60, 0, 60)        # identical
        assert not _intervals_overlap(0, 60, 60, 120)  # consecutive
        assert not _intervals_overlap(60, 120, 0, 60)  # consecutive reversed
        assert _intervals_overlap(0, 120, 30, 90)      # full containment


# ---------------------------------------------------------------------------
# Ex05 – Daily planning metrics
# ---------------------------------------------------------------------------


class TestDailyMetrics:

    def test_empty_schedule_safe(self, db_path):
        metrics = compute_daily_metrics(date(2026, 11, 11), db_path)
        assert metrics.total_tasks == 0
        assert metrics.completed_tasks == 0
        assert metrics.completion_pct == 0.0
        assert metrics.total_planned_minutes == 0
        assert metrics.remaining_planned_minutes == 0
        assert metrics.conflict_count == 0
        assert metrics.unscheduled_count == 0

    def test_basic_counts(self, db_path):
        t1 = make_task(db_path, title="A", preferred_time="09:00", duration=60)
        t2 = make_task(db_path, title="B", preferred_time="10:00", duration=60)
        target = date(2026, 11, 11)
        generate_occurrences(target, target, db_path)

        occs = get_occurrences(target, db_path)
        complete_occurrence(occs[0]["id"], db_path=db_path)

        m = compute_daily_metrics(target, db_path)
        assert m.total_tasks == 2
        assert m.completed_tasks == 1
        assert m.pending_tasks == 1
        assert abs(m.completion_pct - 50.0) < 0.01

    def test_no_double_counting_overlapping_intervals(self, db_path):
        """Overlapping tasks must not inflate total planned time."""
        t1 = make_task(db_path, title="A", preferred_time="09:00", duration=120)  # 09–11
        t2 = make_task(db_path, title="B", preferred_time="10:00", duration=120)  # 10–12
        target = date(2026, 11, 11)
        generate_occurrences(target, target, db_path)

        m = compute_daily_metrics(target, db_path)
        # Merged: 09:00–12:00 = 180 min, not 240
        assert m.total_planned_minutes == 180

    def test_remaining_planned_minutes(self, db_path):
        t1 = make_task(db_path, title="A", preferred_time="09:00", duration=60)
        t2 = make_task(db_path, title="B", preferred_time="10:00", duration=60)
        target = date(2026, 11, 11)
        generate_occurrences(target, target, db_path)

        occs = get_occurrences(target, db_path)
        complete_occurrence(occs[0]["id"], db_path=db_path)

        m = compute_daily_metrics(target, db_path)
        assert m.total_planned_minutes == 120
        assert m.remaining_planned_minutes == 60

    def test_conflict_count(self, db_path):
        t1 = make_task(db_path, title="A", preferred_time="09:00", duration=90)
        t2 = make_task(db_path, title="B", preferred_time="10:00", duration=60)
        target = date(2026, 11, 11)
        generate_occurrences(target, target, db_path)

        m = compute_daily_metrics(target, db_path)
        assert m.conflict_count == 1

    def test_unscheduled_count(self, db_path):
        make_task(db_path, title="No time", preferred_time=None, duration=30)
        make_task(db_path, title="Has time", preferred_time="09:00", duration=30)
        target = date(2026, 11, 11)
        generate_occurrences(target, target, db_path)

        m = compute_daily_metrics(target, db_path)
        assert m.unscheduled_count == 1

    def test_merge_intervals(self):
        # Non-overlapping
        assert _merge_intervals([(0, 60), (120, 180)]) == [(0, 60), (120, 180)]
        # Overlapping
        merged = _merge_intervals([(0, 60), (30, 90)])
        assert merged == [(0, 90)]
        # Fully contained
        merged = _merge_intervals([(0, 120), (30, 90)])
        assert merged == [(0, 120)]
        # Empty
        assert _merge_intervals([]) == []


# ---------------------------------------------------------------------------
# Ex06 – AI scheduling architecture
# ---------------------------------------------------------------------------


class TestSchedulingArchitecture:

    def test_schedule_proposal_dataclass(self):
        p = ScheduleProposal(
            task_id=1,
            occurrence_id=None,
            proposed_date="2026-11-11",
            proposed_start_time="09:00",
            proposed_end_time="10:00",
            duration_minutes=60,
            priority="high",
            reason="Fits morning block",
        )
        assert p.task_id == 1
        assert p.is_fixed is False

    def test_validate_proposals_no_conflicts(self):
        proposals = [
            ScheduleProposal(
                task_id=1, occurrence_id=None,
                proposed_date="2026-11-11",
                proposed_start_time="09:00", proposed_end_time="10:00",
                duration_minutes=60, priority="high", reason="Morning",
            ),
            ScheduleProposal(
                task_id=2, occurrence_id=None,
                proposed_date="2026-11-11",
                proposed_start_time="10:00", proposed_end_time="11:00",
                duration_minutes=60, priority="medium", reason="After",
            ),
        ]
        conflicts = validate_proposals(proposals)
        assert len(conflicts) == 0

    def test_validate_proposals_detects_conflict(self):
        proposals = [
            ScheduleProposal(
                task_id=1, occurrence_id=None,
                proposed_date="2026-11-11",
                proposed_start_time="09:00", proposed_end_time="10:30",
                duration_minutes=90, priority="high", reason="Overlap A",
            ),
            ScheduleProposal(
                task_id=2, occurrence_id=None,
                proposed_date="2026-11-11",
                proposed_start_time="10:00", proposed_end_time="11:00",
                duration_minutes=60, priority="medium", reason="Overlap B",
            ),
        ]
        conflicts = validate_proposals(proposals)
        assert len(conflicts) == 1

    def test_apply_proposals_creates_occurrence(self, db_path):
        task = make_task(db_path, title="T", preferred_time="09:00", duration=60)
        p = ScheduleProposal(
            task_id=task.id,
            occurrence_id=None,
            proposed_date="2026-11-11",
            proposed_start_time="09:00",
            proposed_end_time="10:00",
            duration_minutes=60,
            priority="medium",
            reason="Test",
        )
        written = apply_proposals([p], db_path=db_path)
        assert written == 1

        conn = get_connection(db_path)
        try:
            rows = conn.execute(
                "SELECT * FROM task_occurrences WHERE task_id=?",
                (task.id,),
            ).fetchall()
            assert len(rows) == 1
            assert rows[0]["scheduled_date"] == "2026-11-11"
            assert rows[0]["start_time"] == "09:00"
        finally:
            conn.close()

    def test_apply_proposals_updates_existing_occurrence(self, db_path):
        task = make_task(db_path, title="T", preferred_time="09:00", duration=60)
        target = date(2026, 11, 11)
        generate_occurrences(target, target, db_path)
        occ = get_occurrences(target, db_path)[0]

        p = ScheduleProposal(
            task_id=task.id,
            occurrence_id=occ["id"],
            proposed_date="2026-11-11",
            proposed_start_time="11:00",
            proposed_end_time="12:00",
            duration_minutes=60,
            priority="medium",
            reason="Move to afternoon",
        )
        apply_proposals([p], db_path=db_path)

        conn = get_connection(db_path)
        try:
            row = conn.execute(
                "SELECT start_time FROM task_occurrences WHERE id=?",
                (occ["id"],),
            ).fetchone()
            assert row["start_time"] == "11:00"
        finally:
            conn.close()

    def test_proposals_not_persisted_before_apply(self, db_path):
        """validate_proposals must not write to the DB."""
        task = make_task(db_path, title="T", preferred_time="09:00", duration=60)
        p = ScheduleProposal(
            task_id=task.id,
            occurrence_id=None,
            proposed_date="2026-11-25",
            proposed_start_time="09:00",
            proposed_end_time="10:00",
            duration_minutes=60,
            priority="medium",
            reason="Test",
        )
        validate_proposals([p])

        conn = get_connection(db_path)
        try:
            count = conn.execute(
                "SELECT COUNT(*) FROM task_occurrences WHERE task_id=?",
                (task.id,),
            ).fetchone()[0]
            assert count == 0
        finally:
            conn.close()


# ---------------------------------------------------------------------------
# Ex07 – Existing functionality preserved
# ---------------------------------------------------------------------------


class TestExistingFunctionalityPreserved:
    """Smoke tests to confirm Parts 01–06 still work after Part 07 changes."""

    def test_complete_and_reopen(self, db_path):
        from app.history import complete_occurrence, reopen_occurrence
        task = make_task(db_path, "Daily", "08:00", 30)
        target = date(2026, 11, 11)
        generate_occurrences(target, target, db_path)
        occ = get_occurrences(target, db_path)[0]

        complete_occurrence(occ["id"], db_path=db_path)
        occs = get_occurrences(target, db_path)
        assert occs[0]["status"] == "completed"

        reopen_occurrence(occ["id"], db_path=db_path)
        occs = get_occurrences(target, db_path)
        assert occs[0]["status"] == "pending"

    def test_skip_and_reopen(self, db_path):
        from app.history import skip_occurrence, reopen_occurrence
        task = make_task(db_path, "T", "09:00", 30)
        target = date(2026, 11, 11)
        generate_occurrences(target, target, db_path)
        occ = get_occurrences(target, db_path)[0]

        skip_occurrence(occ["id"], db_path=db_path)
        occs = get_occurrences(target, db_path)
        assert occs[0]["status"] == "skipped"

        reopen_occurrence(occ["id"], db_path=db_path)
        assert get_occurrences(target, db_path)[0]["status"] == "pending"

    def test_edit_task_still_works(self, db_path):
        task = make_task(db_path, "Original", "08:00", 30)
        updated = update_task(task.id, {"title": "Updated"}, db_path=db_path)
        assert updated.title == "Updated"

    def test_archive_task_still_works(self, db_path):
        task = make_task(db_path, "T", "08:00", 30)
        archive_task(task.id, db_path=db_path)
        from app.tasks import get_task
        t = get_task(task.id, db_path=db_path)
        assert t.is_active is False
