"""Regression tests for Prompt 17 improvements:
1. Fix duration updates for completed tasks (preserve completion status & history, separate planned/actual).
2. Fix fixed activity updates (persist change, update timeline indicator, Smart Planner/AI Planner respect status).
3. Enable personal goal editing (prefilled edit dialog, update all fields, preserve task associations).
4. Synchronize start time, end time, and duration (bidirectional sync, midnight crossing, circular update prevention).
"""

from datetime import date, datetime, time, timedelta
from pathlib import Path
import pytest
from streamlit.testing.v1 import AppTest

from app.database import get_connection, initialize_database
from app.goals import create_goal, get_goal, update_goal
from app.history import complete_occurrence
from app.models import GoalCreate, TaskCreate
from app.optimizer import optimize_daily_schedule
from app.workload import build_planning_context
from app.recurrence import generate_occurrences, get_occurrences
from app.tasks import (
    create_task,
    get_task,
    sync_duration,
    sync_end_time,
    update_task,
)
from app.timeline import (
    compute_day_time_accounting,
    get_daily_schedule_view_items,
)


@pytest.fixture
def test_db(tmp_path):
    """Create a temporary initialized database for testing."""
    db_file = tmp_path / "test_prompt17.db"
    db_path = str(db_file)
    initialize_database(db_path)
    return db_path


class TestItem1DurationUpdatesForCompletedTasks:
    """Test 1: Fix Duration Updates for Completed Tasks."""

    def test_one_time_task_duration_edit_when_completed(self, test_db):
        today = date.today()
        # 1. Create a 30-min one-time task scheduled at 09:00
        task = create_task(
            TaskCreate(
                title="Client Review",
                task_type="one_time",
                start_date=today.isoformat(),
                preferred_time="09:00",
                estimated_minutes=30,
            ),
            db_path=test_db,
        )

        # Occurrence initially has end_time 09:30
        occs = get_occurrences(today, db_path=test_db)
        assert len(occs) == 1
        occ = dict(occs[0])
        assert occ["status"] == "pending"
        assert occ["start_time"] == "09:00"
        assert occ["end_time"] == "09:30"
        assert occ["estimated_minutes"] == 30

        # 2. Complete the occurrence with actual minutes = 45 and notes
        complete_occurrence(
            occ["id"],
            actual_minutes=45,
            notes="Took longer due to questions",
            db_path=test_db,
        )

        completed_occ = dict(get_occurrences(today, db_path=test_db)[0])
        assert completed_occ["status"] == "completed"
        assert completed_occ["completed_at"] is not None
        assert completed_occ["actual_minutes"] == 45
        assert completed_occ["notes"] == "Took longer due to questions"
        orig_completed_at = completed_occ["completed_at"]

        # 3. Edit task duration to 60 minutes
        updated_task = update_task(
            task.id,
            {"estimated_minutes": 60},
            db_path=test_db,
        )
        assert updated_task.estimated_minutes == 60

        # 4. Verify occurrence end_time updated immediately to 10:00
        occs_after = get_occurrences(today, db_path=test_db)
        occ_after = dict(occs_after[0])
        assert occ_after["status"] == "completed"
        assert occ_after["completed_at"] == orig_completed_at
        assert occ_after["start_time"] == "09:00"
        assert occ_after["end_time"] == "10:00"
        assert occ_after["estimated_minutes"] == 60
        # Historical record preserved
        assert occ_after["actual_minutes"] == 45
        assert occ_after["notes"] == "Took longer due to questions"

        # 5. Verify Daily Schedule timeline reflects updated duration & end time
        view_items = get_daily_schedule_view_items(today, occs_after, db_path=test_db)
        act_items = [it for it in view_items if it.get("title") == "Client Review"]
        assert len(act_items) == 1
        act = act_items[0]
        assert act["time_str"] == "09:00–10:00"
        assert act["duration_minutes"] == 60
        assert "Planned: 60 min · Actual: 45 min" in act["subtitle"]

        # 6. Verify accounting keeps planned duration and actual recorded duration separate
        accounting = compute_day_time_accounting(today, occs_after, db_path=test_db)
        assert accounting["total_recorded_actual_minutes"] == 45
        assert accounting["completed_count"] == 1
        assert accounting["planned_vs_actual_diff"] == (45 - 60)  # -15

    def test_recurring_task_duration_edit_when_completed(self, test_db):
        today = date.today()
        # 1. Create recurring daily task
        task = create_task(
            TaskCreate(
                title="Daily Standup",
                task_type="recurring",
                recurrence_rule="daily",
                start_date=today.isoformat(),
                preferred_time="10:00",
                estimated_minutes=15,
            ),
            db_path=test_db,
        )
        generate_occurrences(today, today, db_path=test_db)

        occs = get_occurrences(today, db_path=test_db)
        occ = dict(occs[0])
        assert occ["start_time"] == "10:00"
        assert occ["end_time"] == "10:15"

        # 2. Complete occurrence
        complete_occurrence(occ["id"], actual_minutes=20, db_path=test_db)

        # 3. Update task duration to 30 min
        update_task(task.id, {"estimated_minutes": 30}, db_path=test_db)

        # 4. Verify completed occurrence has end_time 10:30 and status completed
        occ_after = dict(get_occurrences(today, db_path=test_db)[0])
        assert occ_after["status"] == "completed"
        assert occ_after["start_time"] == "10:00"
        assert occ_after["end_time"] == "10:30"
        assert occ_after["actual_minutes"] == 20


class TestItem2FixFixedActivityUpdates:
    """Test 2: Fix Fixed Activity Updates."""

    def test_fixed_activity_toggle_persists_and_updates_timeline(self, test_db):
        today = date.today()
        # 1. Create a fixed task
        task = create_task(
            TaskCreate(
                title="Board Meeting",
                task_type="one_time",
                start_date=today.isoformat(),
                preferred_time="14:00",
                estimated_minutes=60,
                is_fixed=True,
            ),
            db_path=test_db,
        )

        occs = get_occurrences(today, db_path=test_db)
        assert bool(occs[0]["is_fixed"]) is True

        # Timeline indicator should show Fixed
        view_items = get_daily_schedule_view_items(today, occs, db_path=test_db)
        act = [it for it in view_items if it.get("title") == "Board Meeting"][0]
        assert act["type"] == "fixed"
        assert act["is_fixed"] is True
        assert "🔒 Fixed Activity" in act["subtitle"]
        assert act["bar_color"] == "#f59e0b"

        # 2. Edit task to flexible (is_fixed = False)
        update_task(task.id, {"is_fixed": False}, db_path=test_db)

        # Occurrence is_fixed in DB must be 0
        occs_after = get_occurrences(today, db_path=test_db)
        assert bool(occs_after[0]["is_fixed"]) is False

        # Timeline indicator must immediately update to flexible (blue)
        view_items_after = get_daily_schedule_view_items(today, occs_after, db_path=test_db)
        act_after = [it for it in view_items_after if it.get("title") == "Board Meeting"][0]
        assert act_after["type"] == "activity"
        assert act_after["is_fixed"] is False
        assert "🔒 Fixed Activity" not in act_after["subtitle"]
        assert act_after["bar_color"] == "#3b82f6"

        # 3. Edit task back to fixed (is_fixed = True)
        update_task(task.id, {"is_fixed": True}, db_path=test_db)
        occs_re_fixed = get_occurrences(today, db_path=test_db)
        assert bool(occs_re_fixed[0]["is_fixed"]) is True

    def test_smart_planner_respects_updated_fixed_status(self, test_db):
        today = date.today()
        # Create fixed task
        task = create_task(
            TaskCreate(
                title="Dentist",
                task_type="one_time",
                start_date=today.isoformat(),
                preferred_time="11:00",
                estimated_minutes=60,
                is_fixed=True,
            ),
            db_path=test_db,
        )
        occs = get_occurrences(today, db_path=test_db)
        assert bool(occs[0]["is_fixed"]) is True

        # When fixed, context has it as fixed commitment
        ctx_fixed = build_planning_context(today, db_path=test_db)
        assert any(t.get("task_id") == task.id for t in ctx_fixed.fixed_commitments)

        # Now edit task to flexible
        update_task(task.id, {"is_fixed": False}, db_path=test_db)

        # Run optimizer for today
        ctx_flex = build_planning_context(today, db_path=test_db)
        assert not any(t.get("task_id") == task.id for t in ctx_flex.fixed_commitments)
        assert any(t.get("task_id") == task.id for t in ctx_flex.flexible_tasks)

        result = optimize_daily_schedule(ctx_flex)
        assert result is not None
        assert result.solver_status in ("OPTIMAL", "FEASIBLE")

    def test_recurring_task_fixed_activity_toggle(self, test_db):
        today = date.today()
        task = create_task(
            TaskCreate(
                title="Team Sync",
                task_type="recurring",
                recurrence_rule="daily",
                start_date=today.isoformat(),
                preferred_time="10:00",
                estimated_minutes=30,
                is_fixed=True,
            ),
            db_path=test_db,
        )
        generate_occurrences(today, today, db_path=test_db)
        occs = get_occurrences(today, db_path=test_db)
        assert bool(occs[0]["is_fixed"]) is True

        # Toggle to flexible
        update_task(task.id, {"is_fixed": False}, db_path=test_db)
        occs_after = get_occurrences(today, db_path=test_db)
        assert bool(occs_after[0]["is_fixed"]) is False


class TestItem3EnablePersonalGoalEditing:
    """Test 3: Enable Personal Goal Editing."""

    def test_update_goal_fields_and_preserve_associations(self, test_db):
        # 1. Create a goal
        goal = create_goal(
            GoalCreate(
                title="Learn Python",
                description="Study basic and advanced Python",
                category="Education",
                priority="medium",
                target_minutes_per_week=180,
                deadline="2026-12-31",
                preferred_days=[0, 2, 4],
            ),
            db_path=test_db,
        )

        # 2. Associate a task with this goal
        task = create_task(
            TaskCreate(
                title="Solve LeetCode",
                task_type="one_time",
                start_date=date.today().isoformat(),
                estimated_minutes=45,
                goal_id=goal.id,
            ),
            db_path=test_db,
        )

        # 3. Update all goal fields
        updated = update_goal(
            goal.id,
            {
                "title": "Master Python & Cloud",
                "description": "Deep dive into asyncio, testing, and AWS",
                "category": "Career",
                "priority": "high",
                "target_minutes_per_week": 360,
                "deadline": "2027-06-30",
                "preferred_days": [1, 3, 5],
            },
            db_path=test_db,
        )

        assert updated.title == "Master Python & Cloud"
        assert updated.description == "Deep dive into asyncio, testing, and AWS"
        assert updated.category == "Career"
        assert updated.priority == "high"
        assert updated.target_minutes_per_week == 360
        assert updated.deadline == "2027-06-30"
        assert updated.preferred_days == [1, 3, 5]

        # 4. Verify task association is intact
        persisted_task = get_task(task.id, db_path=test_db)
        assert persisted_task.goal_id == goal.id


def _form_script(target_date, start_time, duration):
    from app.add_task_form import render_add_task_form
    render_add_task_form(target_date, start_time, duration)


class TestItem4SynchronizeStartEndAndDuration:
    """Test 4: Synchronize Start Time, End Time, and Duration."""

    def test_sync_end_time_calculation(self):
        # Normal duration
        assert sync_end_time(time(9, 0), 30) == time(9, 30)
        assert sync_end_time(time(14, 15), 45) == time(15, 0)

        # Crossing midnight
        assert sync_end_time(time(23, 0), 120) == time(1, 0)
        assert sync_end_time(time(23, 45), 30) == time(0, 15)

        # 24 hours
        assert sync_end_time(time(9, 0), 1440) == time(9, 0)

    def test_sync_duration_calculation(self):
        # Normal duration
        assert sync_duration(time(9, 0), time(9, 30)) == 30
        assert sync_duration(time(14, 15), time(15, 0)) == 45

        # Crossing midnight
        assert sync_duration(time(23, 0), time(1, 0)) == 120
        assert sync_duration(time(23, 45), time(0, 15)) == 30

        # Full day (same start and end)
        assert sync_duration(time(9, 0), time(9, 0)) == 1440

    def test_app_add_task_form_time_sync(self, test_db, monkeypatch):
        """Test Add Task dialog widgets synchronization in AppTest."""
        monkeypatch.setenv("TEMPO_DB_PATH", str(test_db))
        today = date(2026, 6, 1)

        at = AppTest.from_function(
            _form_script,
            args=(today, "13:00", 120),
            default_timeout=30,
        ).run()

        assert not at.exception
        assert at.checkbox(key="atd_has_time").value is True
        assert at.time_input(key="atd_time").value == time(13, 0)
        assert at.number_input(key="atd_duration").value == 120
        # End time calculated automatically to 15:00
        assert at.time_input(key="atd_end_time").value == time(15, 0)

        # Changing duration to 60 updates end time to 14:00
        at.number_input(key="atd_duration").set_value(60).run()
        assert not at.exception
        assert at.time_input(key="atd_end_time").value == time(14, 0)

        # Changing end time to 14:30 updates duration to 90 min
        at.time_input(key="atd_end_time").set_value(time(14, 30)).run()
        assert not at.exception
        assert at.number_input(key="atd_duration").value == 90
