"""Automated test suite for Tempo Part 10C: UI/UX Refinement, Time Calculation Audit, and Scheduling Improvements.

Tests:
- Planned vs actual duration separation
- Missing vs zero actual duration
- Complete occurrence with actual start/end times
- Occurrence history updates
- Retrospective unplanned activity recording
- Occurrence deletion without deleting recurring series
- Distinction between Breaks, Transition Buffers, and Unallocated Time
- 1,440-minute daily accounting balance
- Remaining capacity for today vs future vs past
- Cross-midnight duration handling
- Unscheduled tasks workload separation
"""

from __future__ import annotations

from datetime import date, datetime, timedelta

import pytest

from app.database import get_connection, initialize_database
from app.history import (
    complete_occurrence,
    get_task_history,
    record_unplanned_activity,
    reopen_occurrence,
    skip_occurrence,
    update_occurrence_history,
)
from app.models import PlanningPreferences, TaskCreate
from app.profiles import save_preferences
from app.recurrence import generate_occurrences, get_occurrences
from app.tasks import create_task, delete_occurrence, get_task
from app.timeline import (
    compute_day_time_accounting,
    format_duration_display,
    get_daily_schedule_view_items,
)


@pytest.fixture
def db_path(tmp_path):
    """Create an isolated temporary SQLite database for each test."""
    path = tmp_path / "tempo_part10c_test.db"
    initialize_database(path)
    return path


class TestPart10CTimeAudit:

    def test_planned_vs_actual_duration_separation(self, db_path):
        """Planned and actual duration must remain strictly separate concepts (Exercise 04)."""
        target = date(2026, 11, 25)
        task = create_task(
            TaskCreate(
                title="Drum Lesson",
                task_type="one_time",
                start_date=target.isoformat(),
                preferred_time="10:00",
                estimated_minutes=60,
                is_fixed=True,
            ),
            db_path=db_path,
        )
        occs = get_occurrences(target, db_path=db_path)
        assert len(occs) == 1
        occ = occs[0]
        assert occ["start_time"] == "10:00"
        assert occ["end_time"] == "11:00"

        # Complete with actual 45 minutes
        complete_occurrence(
            occ["id"],
            actual_minutes=45,
            notes="Session ended 15 min early",
            db_path=db_path,
        )

        # Occurrence planned times must remain unchanged
        updated_occs = get_occurrences(target, db_path=db_path)
        assert len(updated_occs) == 1
        u = updated_occs[0]
        assert u["start_time"] == "10:00"
        assert u["end_time"] == "11:00"
        assert u["estimated_minutes"] == 60
        # Actual duration must be accessible and recorded as 45
        assert u["actual_minutes"] == 45
        assert u["notes"] == "Session ended 15 min early"

        # View items subtitle reflects planned vs actual
        items = get_daily_schedule_view_items(target, updated_occs, db_path=db_path)
        drum_item = next(it for it in items if it["title"] == "Drum Lesson")
        assert "Planned: 60 min" in drum_item["subtitle"]
        assert "Actual: 45 min" in drum_item["subtitle"]

    def test_missing_vs_zero_actual_duration(self, db_path):
        """Missing actual duration is distinct from zero actual minutes (Exercise 04)."""
        target = date(2026, 11, 25)
        t1 = create_task(
            TaskCreate(title="Task A", task_type="one_time", start_date=target.isoformat(), estimated_minutes=30),
            db_path=db_path,
        )
        t2 = create_task(
            TaskCreate(title="Task B", task_type="one_time", start_date=target.isoformat(), estimated_minutes=30),
            db_path=db_path,
        )
        occs = get_occurrences(target, db_path=db_path)
        occ1 = next(o for o in occs if o["task_id"] == t1.id)
        occ2 = next(o for o in occs if o["task_id"] == t2.id)

        # Complete Task A without recording actual duration (None)
        complete_occurrence(occ1["id"], actual_minutes=None, db_path=db_path)
        # Complete Task B with explicitly recorded 0 minutes
        complete_occurrence(occ2["id"], actual_minutes=0, db_path=db_path)

        updated = get_occurrences(target, db_path=db_path)
        u1 = next(o for o in updated if o["id"] == occ1["id"])
        u2 = next(o for o in updated if o["id"] == occ2["id"])

        assert u1["actual_minutes"] is None
        assert u2["actual_minutes"] == 0

        accounting = compute_day_time_accounting(target, updated, db_path=db_path)
        assert accounting["missing_actual_count"] == 1
        assert accounting["total_recorded_actual_minutes"] == 0

    def test_complete_occurrence_with_actual_times(self, db_path):
        """Support recording actual start and end times on completion (Exercise 08)."""
        target = date(2026, 11, 25)
        task = create_task(
            TaskCreate(
                title="Client Review",
                task_type="one_time",
                start_date=target.isoformat(),
                preferred_time="14:00",
                estimated_minutes=60,
            ),
            db_path=db_path,
        )
        occ = get_occurrences(target, db_path=db_path)[0]

        # Completed from 14:10 to 14:55 (45 min)
        complete_occurrence(
            occ["id"],
            actual_start="14:10",
            actual_end="14:55",
            notes="Late start",
            db_path=db_path,
        )

        history = get_task_history(task.id, db_path=db_path)
        assert len(history) == 1
        assert history[0]["actual_start"] == "14:10"
        assert history[0]["actual_end"] == "14:55"
        assert history[0]["actual_minutes"] == 45
        assert history[0]["notes"] == "Late start"

    def test_update_occurrence_history(self, db_path):
        """Allow updating completion history without altering completion status."""
        target = date(2026, 11, 25)
        task = create_task(
            TaskCreate(title="Study", task_type="one_time", start_date=target.isoformat(), estimated_minutes=60),
            db_path=db_path,
        )
        occ = get_occurrences(target, db_path=db_path)[0]
        complete_occurrence(occ["id"], actual_minutes=50, db_path=db_path)

        # Update actual duration to 55
        update_occurrence_history(occ["id"], actual_minutes=55, notes="Corrected timer", db_path=db_path)

        u = get_occurrences(target, db_path=db_path)[0]
        assert u["status"] == "completed"
        assert u["actual_minutes"] == 55
        assert u["notes"] == "Corrected timer"

    def test_record_unplanned_activity(self, db_path):
        """Retrospectively log unplanned activity directly as completed (Exercise 08)."""
        target = date(2026, 11, 25)
        occ_id = record_unplanned_activity(
            title="Emergency Server Fix",
            target_date=target.isoformat(),
            duration_minutes=40,
            category="work",
            start_time="15:00",
            end_time="15:40",
            notes="Hotfix deployment",
            db_path=db_path,
        )
        assert occ_id > 0

        occs = get_occurrences(target, db_path=db_path)
        occ = next(o for o in occs if o["id"] == occ_id)
        assert occ["title"] == "Emergency Server Fix"
        assert occ["status"] == "completed"
        assert occ["is_unplanned"] == 1
        assert occ["actual_minutes"] == 40
        assert occ["start_time"] == "15:00"
        assert occ["end_time"] == "15:40"

        # In daily schedule view items, shows [Unplanned] badge
        items = get_daily_schedule_view_items(target, occs, db_path=db_path)
        unplanned_item = next(it for it in items if it["title"] == "Emergency Server Fix")
        assert "[Unplanned]" in unplanned_item["subtitle"]

    def test_delete_occurrence_only(self, db_path):
        """Deleting an occurrence must not delete the parent recurring series (Exercise 03)."""
        task = create_task(
            TaskCreate(
                title="Weekly Sync",
                task_type="recurring",
                recurrence_rule="daily",
                start_date="2026-11-20",
                end_date="2026-11-22",
                estimated_minutes=30,
            ),
            db_path=db_path,
        )
        generate_occurrences(date(2026, 11, 20), date(2026, 11, 22), db_path=db_path)

        occs_d20 = get_occurrences(date(2026, 11, 20), db_path=db_path)
        occs_d21 = get_occurrences(date(2026, 11, 21), db_path=db_path)
        occs_d22 = get_occurrences(date(2026, 11, 22), db_path=db_path)
        assert len(occs_d20) == 1
        assert len(occs_d21) == 1
        assert len(occs_d22) == 1

        # Delete only Nov 21 occurrence
        delete_occurrence(occs_d21[0]["id"], db_path=db_path)

        # Nov 21 is gone, Nov 20 and 22 remain, parent task is intact
        assert len(get_occurrences(date(2026, 11, 21), db_path=db_path)) == 0
        assert len(get_occurrences(date(2026, 11, 20), db_path=db_path)) == 1
        assert len(get_occurrences(date(2026, 11, 22), db_path=db_path)) == 1
        assert get_task(task.id, db_path=db_path) is not None

    def test_distinguish_breaks_buffers_and_unallocated(self, db_path):
        """Distinguish between Transition Buffer and Unallocated Time without classifying all gaps as breaks (Exercise 05)."""
        target = date(2026, 11, 25)
        save_preferences(
            PlanningPreferences(
                wake_up_time="07:00",
                bedtime="23:00",
                lunch_start_time="12:00",
                lunch_duration_minutes=60,
                preferred_transition_buffer=15,
            ),
            db_path=db_path,
        )

        # AWS Study 09:00–10:00
        create_task(
            TaskCreate(title="AWS Study", task_type="one_time", start_date=target.isoformat(), preferred_time="09:00", estimated_minutes=60),
            db_path=db_path,
        )
        # Drum Lesson 11:00–12:00
        create_task(
            TaskCreate(title="Drum Lesson", task_type="one_time", start_date=target.isoformat(), preferred_time="11:00", estimated_minutes=60, is_fixed=True),
            db_path=db_path,
        )

        occs = get_occurrences(target, db_path=db_path)
        items = get_daily_schedule_view_items(target, occs, db_path=db_path)

        # Between 10:00 and 11:00 (60m gap):
        # Must have: 10:00–10:15 Transition Buffer (15m)
        # Must have: 10:15–11:00 Unallocated Time (45m)
        # Must NOT have: a 60-minute Break
        titles = [it["title"] for it in items]
        assert "Transition Buffer" in titles
        assert "Unallocated Time" in titles
        assert "Break" not in titles

        buffer_item = next(it for it in items if it["title"] == "Transition Buffer")
        assert buffer_item["time_str"] == "10:00–10:15"
        assert buffer_item["duration_minutes"] == 15

        # The gap after the buffer (other unallocated blocks also cover the rest of the waking day)
        unalloc_item = next(it for it in items if it["title"] == "Unallocated Time" and it["start_m"] == 615)
        assert unalloc_item["time_str"] == "10:15–11:00"
        assert unalloc_item["duration_minutes"] == 45

    def test_day_time_accounting_1440_balance(self, db_path):
        """Daily accounting must partition the 1,440-minute day with 100% exact balance (Exercise 07)."""
        target = date(2026, 11, 25)
        save_preferences(
            PlanningPreferences(
                wake_up_time="07:00",
                bedtime="23:00",
                lunch_start_time="12:00",
                lunch_duration_minutes=60,
                dinner_start_time="19:00",
                dinner_duration_minutes=60,
                preferred_transition_buffer=10,
                max_productive_minutes_per_day=480,
            ),
            db_path=db_path,
        )

        # Scheduled task 09:00–10:30 (90 min)
        create_task(
            TaskCreate(title="Coding", task_type="one_time", start_date=target.isoformat(), preferred_time="09:00", estimated_minutes=90),
            db_path=db_path,
        )
        # Unscheduled task (45 min)
        create_task(
            TaskCreate(title="Research paper", task_type="one_time", start_date=target.isoformat(), estimated_minutes=45),
            db_path=db_path,
        )

        occs = get_occurrences(target, db_path=db_path)
        accounting = compute_day_time_accounting(target, occs, db_path=db_path)

        # Verify 1,440-minute sum
        assert accounting["total_day_minutes"] == 1440
        assert accounting["accounting_sum"] == 1440
        assert accounting["sleep_minutes"] == (7 * 60) + (1 * 60)  # 00:00-07:00 + 23:00-24:00 = 480m
        assert accounting["meal_minutes"] == 120  # Lunch 60 + Dinner 60
        assert accounting["scheduled_flexible_minutes"] == 90
        assert accounting["unallocated_minutes"] > 0

        # Unscheduled workload is separate and not double-counted into 1440
        assert accounting["estimated_unscheduled_workload_minutes"] == 45

    def test_cross_midnight_duration_handling(self, db_path):
        """Cross-midnight activities must not produce negative durations (Exercise 04)."""
        target = date(2026, 11, 25)
        task = create_task(
            TaskCreate(
                title="Night Shift Session",
                task_type="one_time",
                start_date=target.isoformat(),
                preferred_time="23:00",
                estimated_minutes=120,
            ),
            db_path=db_path,
        )
        # Occurrence scheduled 23:00 to 01:00
        conn = get_connection(db_path)
        with conn:
            conn.execute("UPDATE task_occurrences SET end_time = '01:00' WHERE task_id = ?", (task.id,))
        conn.close()

        occs = get_occurrences(target, db_path=db_path)
        items = get_daily_schedule_view_items(target, occs, db_path=db_path)
        night_item = next(it for it in items if it["title"] == "Night Shift Session")
        assert night_item["duration_minutes"] == 120
        assert night_item["duration_minutes"] > 0
