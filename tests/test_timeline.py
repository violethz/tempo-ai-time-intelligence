"""Automated test suite for Tempo Part 10B: Visual Integration of Planning Preferences.

Tests dynamic routine derivation, availability windows, visual type separation,
overlap detection without double-counting, and isolation from task completion metrics.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta

import pytest

from app.database import initialize_database
from app.models import AvailabilityWindow, PlanningPreferences, TaskCreate
from app.profiles import save_availability_windows, save_preferences
from app.recurrence import generate_occurrences, get_occurrences
from app.scheduling import (
    ScheduleProposal,
    compute_daily_metrics,
    reschedule_occurrence,
)
from app.tasks import create_task
from app.timeline import (
    compute_integrated_daily_timeline,
    get_routine_and_preference_intervals,
)


@pytest.fixture
def db_path(tmp_path):
    """Create an isolated temporary SQLite database for each test."""
    path = tmp_path / "tempo_timeline_test.db"
    initialize_database(path)
    return path


class TestTimelinePreferencesIntegration:

    def test_dynamic_routine_derivation_from_preferences(self, db_path):
        target = date(2026, 11, 23)
        save_preferences(
            PlanningPreferences(
                wake_up_time="07:30",
                bedtime="23:00",
                lunch_start_time="12:30",
                lunch_duration_minutes=45,
                dinner_start_time="19:00",
                dinner_duration_minutes=60,
                max_productive_minutes_per_day=450,
            ),
            db_path=db_path,
        )

        res = get_routine_and_preference_intervals(target, db_path=db_path)
        blocks = res["routine_blocks"]

        # Must have 4 routine blocks: Pre-wake sleep, lunch, dinner, post-bedtime sleep
        assert len(blocks) == 4
        types = [b["type"] for b in blocks]
        assert types == ["routine_sleep", "routine_meal", "routine_meal", "routine_sleep"]

        # Verify exact times
        assert blocks[0]["start_time"] == "00:00"
        assert blocks[0]["end_time"] == "07:30"

        assert blocks[1]["start_time"] == "12:30"
        assert blocks[1]["end_time"] == "13:15"

        assert blocks[2]["start_time"] == "19:00"
        assert blocks[2]["end_time"] == "20:00"

        assert blocks[3]["start_time"] == "23:00"
        assert blocks[3]["end_time"] == "24:00"

    def test_availability_windows_integration(self, db_path):
        target = date(2026, 11, 23)  # Monday (weekday=0)
        save_preferences(
            PlanningPreferences(wake_up_time="08:00", bedtime="22:00"),
            db_path=db_path,
        )
        save_availability_windows(
            [
                AvailabilityWindow(weekday=0, start_time="09:00", end_time="12:00", is_available=True),
                AvailabilityWindow(weekday=0, start_time="14:00", end_time="16:00", is_available=False),
            ],
            db_path=db_path,
        )

        res = get_routine_and_preference_intervals(target, db_path=db_path)
        unavail = res["unavailable_blocks"]
        assert len(unavail) == 1
        assert unavail[0]["start_time"] == "14:00"
        assert unavail[0]["end_time"] == "16:00"
        assert unavail[0]["type"] == "unavailable_window"

    def test_distinct_visual_styles_in_combined_timeline(self, db_path):
        target = date(2026, 11, 23)
        save_preferences(
            PlanningPreferences(
                wake_up_time="08:00",
                bedtime="22:00",
                lunch_start_time="12:00",
                lunch_duration_minutes=60,
            ),
            db_path=db_path,
        )
        # Create fixed task and flexible task
        task_fixed = create_task(
            TaskCreate(
                title="Dentist",
                task_type="one_time",
                start_date=target.isoformat(),
                estimated_minutes=60,
                preferred_time="10:00",
                is_fixed=True,
            ),
            db_path=db_path,
        )
        task_flex = create_task(
            TaskCreate(
                title="Coding",
                task_type="one_time",
                start_date=target.isoformat(),
                estimated_minutes=60,
            ),
            db_path=db_path,
        )
        generate_occurrences(target, target, db_path=db_path)
        occs = get_occurrences(target, db_path=db_path)
        for o in occs:
            if o["task_id"] == task_flex.id:
                reschedule_occurrence(o["id"], new_date=target.isoformat(), new_start_time="14:00", new_duration_minutes=60, db_path=db_path)

        occs_updated = get_occurrences(target, db_path=db_path)
        tl = compute_integrated_daily_timeline(target, occs_updated, db_path=db_path)

        combined = tl["combined_timeline"]
        types = {item["type"] for item in combined}

        assert "routine_sleep" in types
        assert "routine_meal" in types
        assert "fixed_commitment" in types
        assert "flexible_task" in types

        # Check badges
        fixed_items = [i for i in combined if i["type"] == "fixed_commitment"]
        flex_items = [i for i in combined if i["type"] == "flexible_task"]
        assert len(fixed_items) == 1
        assert "Fixed" in fixed_items[0]["badge"]
        assert len(flex_items) == 1
        assert "Flexible" in flex_items[0]["badge"]

    def test_overlap_detection_without_double_counting(self, db_path):
        target = date(2026, 11, 23)
        save_preferences(
            PlanningPreferences(
                wake_up_time="08:00",
                bedtime="22:00",
                lunch_start_time="12:00",
                lunch_duration_minutes=60,
                max_productive_minutes_per_day=480,
            ),
            db_path=db_path,
        )
        # Create meeting that overlaps with Lunch break (12:30 - 13:30)
        create_task(
            TaskCreate(
                title="Lunch Meeting",
                task_type="one_time",
                start_date=target.isoformat(),
                estimated_minutes=60,
                preferred_time="12:30",
                is_fixed=True,
            ),
            db_path=db_path,
        )
        generate_occurrences(target, target, db_path=db_path)
        occs = get_occurrences(target, db_path=db_path)

        tl = compute_integrated_daily_timeline(target, occs, db_path=db_path)

        # Overlap conflict detected
        assert len(tl["preference_conflicts"]) >= 1
        assert any("Lunch Break" in c for c in tl["preference_conflicts"])

        # Overlapping activity has overlaps_with tag
        meeting = [i for i in tl["combined_timeline"] if i.get("title") == "Lunch Meeting"][0]
        assert len(meeting["overlaps_with"]) >= 1

        # Scheduled productive minutes does NOT double count
        # Meeting is 60 minutes
        assert tl["metrics"]["scheduled_productive_minutes"] == 60
        assert tl["metrics"]["remaining_capacity_minutes"] == 480 - 60

    def test_virtual_routine_blocks_do_not_create_db_records(self, db_path):
        target = date(2026, 11, 23)
        save_preferences(
            PlanningPreferences(wake_up_time="08:00", bedtime="22:00", lunch_start_time="12:00", lunch_duration_minutes=60),
            db_path=db_path,
        )
        compute_integrated_daily_timeline(target, [], db_path=db_path)

        # Ensure database task occurrences table is still completely empty
        occs = get_occurrences(target, db_path=db_path)
        assert len(occs) == 0

    def test_virtual_routine_blocks_do_not_alter_task_metrics(self, db_path):
        target = date(2026, 11, 23)
        save_preferences(
            PlanningPreferences(wake_up_time="08:00", bedtime="22:00", lunch_start_time="12:00", lunch_duration_minutes=60),
            db_path=db_path,
        )
        create_task(
            TaskCreate(
                title="Real Task",
                task_type="one_time",
                start_date=target.isoformat(),
                estimated_minutes=30,
            ),
            db_path=db_path,
        )
        generate_occurrences(target, target, db_path=db_path)

        metrics = compute_daily_metrics(target, db_path=db_path)
        # Total tasks must remain exactly 1, NOT including sleep or lunch
        assert metrics.total_tasks == 1
        assert metrics.completed_tasks == 0

    def test_preferences_change_updates_timeline_without_restart(self, db_path):
        target = date(2026, 11, 23)
        save_preferences(PlanningPreferences(wake_up_time="07:00", bedtime="21:00"), db_path=db_path)
        tl1 = compute_integrated_daily_timeline(target, [], db_path=db_path)
        assert tl1["metrics"]["wake_up_time"] == "07:00"
        assert tl1["metrics"]["bedtime"] == "21:00"

        # User updates preferences in the same session
        save_preferences(PlanningPreferences(wake_up_time="09:00", bedtime="23:30"), db_path=db_path)
        tl2 = compute_integrated_daily_timeline(target, [], db_path=db_path)
        assert tl2["metrics"]["wake_up_time"] == "09:00"
        assert tl2["metrics"]["bedtime"] == "23:30"

    def test_preferences_change_does_not_auto_reschedule(self, db_path):
        target = date(2026, 11, 23)
        save_preferences(PlanningPreferences(wake_up_time="08:00", bedtime="22:00"), db_path=db_path)
        task = create_task(
            TaskCreate(
                title="Early Morning Task",
                task_type="one_time",
                start_date=target.isoformat(),
                estimated_minutes=60,
                preferred_time="08:30",
                is_fixed=True,
            ),
            db_path=db_path,
        )
        generate_occurrences(target, target, db_path=db_path)

        # Later, user changes wake up time to 09:00 (causing a conflict with 08:30 task)
        save_preferences(PlanningPreferences(wake_up_time="09:00", bedtime="22:00"), db_path=db_path)

        occs = get_occurrences(target, db_path=db_path)
        # Task must still be at 08:30, NOT automatically rescheduled!
        assert occs[0]["start_time"] == "08:30"

        # But conflict is surfaced in timeline
        tl = compute_integrated_daily_timeline(target, occs, db_path=db_path)
        assert len(tl["preference_conflicts"]) >= 1
        assert any("Early Morning Task" in c for c in tl["preference_conflicts"])
