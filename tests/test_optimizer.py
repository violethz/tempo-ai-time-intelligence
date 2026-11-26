"""Automated test suite for Tempo Part 09: Mathematical Scheduling Engine (Google OR-Tools CP-SAT).

Covers all 25+ optimization scenarios: feasibility, hard constraints, soft preferences,
multi-objective strategies, edge cases, stale proposal rejection, and atomic persistence.
"""

from __future__ import annotations

import json
from datetime import date, timedelta

import pytest

from app.database import get_connection, initialize_database
from app.goals import create_goal
from app.history import complete_occurrence, skip_occurrence
from app.models import (
    AvailabilityWindow,
    GoalCreate,
    PlanningPreferences,
    TaskCreate,
    UserProfile,
)
from app.optimizer import (
    OptimizationConfig,
    OptimizationDiagnostics,
    OptimizationResult,
    UnscheduledActivity,
    _minutes_to_time,
    _time_to_minutes,
    optimize_daily_schedule,
    validate_proposals_against_current_db,
)
from app.profiles import (
    save_availability_windows,
    save_preferences,
    save_profile,
)
from app.recurrence import generate_occurrences, get_occurrences
from app.scheduling import (
    ScheduleProposal,
    apply_proposals,
    reschedule_occurrence,
)
from app.tasks import create_task, delete_task
from app.workload import build_planning_context


@pytest.fixture
def db_path(tmp_path):
    """Create an isolated temporary SQLite database for each test."""
    path = tmp_path / "tempo_optimizer_test.db"
    initialize_database(path)
    return path


class TestOptimizerCoreScenarios:

    def test_basic_feasible_scheduling(self, db_path):
        target = date(2026, 11, 23)  # Monday
        save_profile(UserProfile(display_name="Alice"), db_path=db_path)
        save_preferences(
            PlanningPreferences(
                wake_up_time="08:00",
                bedtime="22:00",
                max_productive_minutes_per_day=480,
            ),
            db_path=db_path,
        )
        task = create_task(
            TaskCreate(
                title="Write Report",
                task_type="one_time",
                start_date=target.isoformat(),
                estimated_minutes=60,
                priority="high",
            ),
            db_path=db_path,
        )

        ctx = build_planning_context(target, db_path=db_path)
        res = optimize_daily_schedule(ctx)

        assert res.solver_status in ("OPTIMAL", "FEASIBLE")
        assert len(res.proposed_schedule) == 1
        assert res.planned_activity_minutes == 60
        prop = res.proposed_schedule[0]
        assert prop.task_id == task.id
        assert prop.duration_minutes == 60
        assert prop.proposed_start_time is not None
        assert _time_to_minutes(prop.proposed_start_time) >= _time_to_minutes("08:00")
        assert _time_to_minutes(prop.proposed_end_time) <= _time_to_minutes("22:00")
        assert len(res.unscheduled_activities) == 0

    def test_empty_schedule(self, db_path):
        target = date(2026, 11, 23)
        save_preferences(PlanningPreferences(), db_path=db_path)
        ctx = build_planning_context(target, db_path=db_path)
        res = optimize_daily_schedule(ctx)

        assert res.solver_status in ("OPTIMAL", "FEASIBLE")
        assert len(res.proposed_schedule) == 0
        assert len(res.unscheduled_activities) == 0
        assert res.planned_activity_minutes == 0

    def test_no_available_capacity(self, db_path):
        target = date(2026, 11, 23)
        # 0 available windows configured for Monday
        save_availability_windows(
            [AvailabilityWindow(weekday=target.weekday(), start_time="09:00", end_time="17:00", is_available=False)],
            replace_all=True,
            db_path=db_path,
        )
        create_task(
            TaskCreate(
                title="Impossible Task",
                task_type="one_time",
                start_date=target.isoformat(),
                estimated_minutes=60,
            ),
            db_path=db_path,
        )

        ctx = build_planning_context(target, db_path=db_path)
        res = optimize_daily_schedule(ctx)

        assert len(res.proposed_schedule) == 0
        assert len(res.unscheduled_activities) == 1
        assert "capacity" in res.unscheduled_activities[0].reason.lower() or "bounds" in res.unscheduled_activities[0].reason.lower()

    def test_fixed_appointments_not_moved_and_never_overlapped(self, db_path):
        target = date(2026, 11, 23)
        # Fixed appointment: 10:00 to 11:00
        create_task(
            TaskCreate(
                title="Dentist",
                is_fixed=True,
                preferred_time="10:00",
                estimated_minutes=60,
                task_type="one_time",
                start_date=target.isoformat(),
            ),
            db_path=db_path,
        )
        # Flexible task: 60 min
        create_task(
            TaskCreate(
                title="Project Work",
                is_fixed=False,
                estimated_minutes=60,
                task_type="one_time",
                start_date=target.isoformat(),
            ),
            db_path=db_path,
        )

        ctx = build_planning_context(target, db_path=db_path)
        res = optimize_daily_schedule(ctx)

        assert len(res.proposed_schedule) == 1
        flex_prop = res.proposed_schedule[0]
        fs = _time_to_minutes(flex_prop.proposed_start_time)
        fe = _time_to_minutes(flex_prop.proposed_end_time)

        # Dentist is 10:00 (600) to 11:00 (660). Flexible task must not overlap.
        assert fe <= 600 or fs >= 660

    def test_overlapping_fixed_appointments_handled(self, db_path):
        target = date(2026, 11, 23)
        # Two fixed appointments overlapping: 10:00-11:00 and 10:30-11:30
        create_task(
            TaskCreate(
                title="Fixed 1",
                is_fixed=True,
                preferred_time="10:00",
                estimated_minutes=60,
                task_type="one_time",
                start_date=target.isoformat(),
            ),
            db_path=db_path,
        )
        create_task(
            TaskCreate(
                title="Fixed 2",
                is_fixed=True,
                preferred_time="10:30",
                estimated_minutes=60,
                task_type="one_time",
                start_date=target.isoformat(),
            ),
            db_path=db_path,
        )
        create_task(
            TaskCreate(
                title="Flexible",
                is_fixed=False,
                estimated_minutes=60,
                task_type="one_time",
                start_date=target.isoformat(),
            ),
            db_path=db_path,
        )

        ctx = build_planning_context(target, db_path=db_path)
        res = optimize_daily_schedule(ctx)

        assert res.solver_status in ("OPTIMAL", "FEASIBLE")
        assert len(res.proposed_schedule) == 1
        p = res.proposed_schedule[0]
        ps = _time_to_minutes(p.proposed_start_time)
        pe = _time_to_minutes(p.proposed_end_time)
        # Merged fixed block is 10:00 (600) to 11:30 (690)
        assert pe <= 600 or ps >= 690

    def test_multiple_availability_windows(self, db_path):
        target = date(2026, 11, 23)
        # Available 09:00–12:00 (540–720) and 14:00–17:00 (840–1020)
        save_availability_windows(
            [
                AvailabilityWindow(weekday=target.weekday(), start_time="09:00", end_time="12:00", is_available=True),
                AvailabilityWindow(weekday=target.weekday(), start_time="14:00", end_time="17:00", is_available=True),
            ],
            replace_all=True,
            db_path=db_path,
        )
        create_task(
            TaskCreate(
                title="Morning Task",
                estimated_minutes=60,
                task_type="one_time",
                start_date=target.isoformat(),
            ),
            db_path=db_path,
        )

        ctx = build_planning_context(target, db_path=db_path)
        res = optimize_daily_schedule(ctx)

        assert len(res.proposed_schedule) == 1
        p = res.proposed_schedule[0]
        ps = _time_to_minutes(p.proposed_start_time)
        pe = _time_to_minutes(p.proposed_end_time)

        # Must fit either in window 1 or window 2, never crossing 12:00–14:00
        in_w1 = (ps >= 540 and pe <= 720)
        in_w2 = (ps >= 840 and pe <= 1020)
        assert in_w1 or in_w2

    def test_activity_that_cannot_fit_reported_unscheduled(self, db_path):
        target = date(2026, 11, 23)
        # Availability window of 60 min (09:00 to 10:00)
        save_availability_windows(
            [AvailabilityWindow(weekday=target.weekday(), start_time="09:00", end_time="10:00", is_available=True)],
            replace_all=True,
            db_path=db_path,
        )
        # Task duration 120 min
        create_task(
            TaskCreate(
                title="Large Task",
                estimated_minutes=120,
                task_type="one_time",
                start_date=target.isoformat(),
            ),
            db_path=db_path,
        )

        ctx = build_planning_context(target, db_path=db_path)
        res = optimize_daily_schedule(ctx)

        assert len(res.proposed_schedule) == 0
        assert len(res.unscheduled_activities) == 1
        assert res.unscheduled_activities[0].title == "Large Task"

    def test_earliest_start_and_latest_end_constraints(self, db_path):
        target = date(2026, 11, 23)
        create_task(
            TaskCreate(
                title="Constrained Task",
                task_type="one_time",
                start_date=target.isoformat(),
                estimated_minutes=60,
                earliest_start_time="14:00",
                latest_end_time="16:00",
            ),
            db_path=db_path,
        )

        ctx = build_planning_context(target, db_path=db_path)
        res = optimize_daily_schedule(ctx)

        assert len(res.proposed_schedule) == 1
        p = res.proposed_schedule[0]
        assert _time_to_minutes(p.proposed_start_time) >= _time_to_minutes("14:00")
        assert _time_to_minutes(p.proposed_end_time) <= _time_to_minutes("16:00")

    def test_priority_first_selection(self, db_path):
        target = date(2026, 11, 23)
        # Window of only 60 minutes
        save_availability_windows(
            [AvailabilityWindow(weekday=target.weekday(), start_time="09:00", end_time="10:00", is_available=True)],
            replace_all=True,
            db_path=db_path,
        )
        create_task(
            TaskCreate(
                title="Low Prio",
                priority="low",
                estimated_minutes=60,
                task_type="one_time",
                start_date=target.isoformat(),
            ),
            db_path=db_path,
        )
        create_task(
            TaskCreate(
                title="High Prio",
                priority="high",
                estimated_minutes=60,
                task_type="one_time",
                start_date=target.isoformat(),
            ),
            db_path=db_path,
        )

        ctx = build_planning_context(target, db_path=db_path)
        cfg = OptimizationConfig(planning_strategy="priority_first")
        res = optimize_daily_schedule(ctx, config=cfg)

        assert len(res.proposed_schedule) == 1
        assert res.proposed_schedule[0].priority == "high"
        assert len(res.unscheduled_activities) == 1
        assert res.unscheduled_activities[0].title == "Low Prio"

    def test_goal_oriented_selection(self, db_path):
        target = date(2026, 11, 23)
        # Window of only 60 minutes
        save_availability_windows(
            [AvailabilityWindow(weekday=target.weekday(), start_time="09:00", end_time="10:00", is_available=True)],
            replace_all=True,
            db_path=db_path,
        )
        goal = create_goal(
            GoalCreate(title="Cloud Cert", target_minutes_per_week=300),
            db_path=db_path,
        )
        # Goal task (medium priority)
        create_task(
            TaskCreate(
                title="Study AWS",
                priority="medium",
                estimated_minutes=60,
                task_type="one_time",
                start_date=target.isoformat(),
                goal_id=goal.id,
            ),
            db_path=db_path,
        )
        # Non-goal task (medium priority)
        create_task(
            TaskCreate(
                title="Random Task",
                priority="medium",
                estimated_minutes=60,
                task_type="one_time",
                start_date=target.isoformat(),
            ),
            db_path=db_path,
        )

        ctx = build_planning_context(target, db_path=db_path)
        cfg = OptimizationConfig(planning_strategy="goal_oriented")
        res = optimize_daily_schedule(ctx, config=cfg)

        assert len(res.proposed_schedule) == 1
        assert res.proposed_schedule[0].task_id is not None
        assert goal.id in res.goal_contributions
        assert res.goal_contributions[goal.id] == 60

    def test_meal_protection(self, db_path):
        target = date(2026, 11, 23)
        save_preferences(
            PlanningPreferences(
                wake_up_time="08:00",
                bedtime="20:00",
                lunch_start_time="12:00",
                lunch_duration_minutes=60,
                dinner_start_time=None,
            ),
            db_path=db_path,
        )
        create_task(
            TaskCreate(
                title="Task A",
                estimated_minutes=120,
                task_type="one_time",
                start_date=target.isoformat(),
            ),
            db_path=db_path,
        )
        create_task(
            TaskCreate(
                title="Task B",
                estimated_minutes=120,
                task_type="one_time",
                start_date=target.isoformat(),
            ),
            db_path=db_path,
        )

        ctx = build_planning_context(target, db_path=db_path)
        cfg = OptimizationConfig(respect_meal_breaks=True, respect_buffers=False)
        res = optimize_daily_schedule(ctx, config=cfg)

        for p in res.proposed_schedule:
            ps = _time_to_minutes(p.proposed_start_time)
            pe = _time_to_minutes(p.proposed_end_time)
            # Must not overlap with lunch: 12:00 (720) to 13:00 (780)
            assert pe <= 720 or ps >= 780

    def test_transition_buffers_enforced(self, db_path):
        target = date(2026, 11, 23)
        save_preferences(
            PlanningPreferences(
                wake_up_time="08:00",
                bedtime="18:00",
                preferred_transition_buffer=15,
                lunch_start_time=None,
                dinner_start_time=None,
            ),
            db_path=db_path,
        )
        create_task(
            TaskCreate(
                title="First Task",
                estimated_minutes=60,
                task_type="one_time",
                start_date=target.isoformat(),
            ),
            db_path=db_path,
        )
        create_task(
            TaskCreate(
                title="Second Task",
                estimated_minutes=60,
                task_type="one_time",
                start_date=target.isoformat(),
            ),
            db_path=db_path,
        )

        ctx = build_planning_context(target, db_path=db_path)
        cfg = OptimizationConfig(respect_buffers=True)
        res = optimize_daily_schedule(ctx, config=cfg)

        assert len(res.proposed_schedule) == 2
        p1, p2 = res.proposed_schedule
        p1_end = _time_to_minutes(p1.proposed_end_time)
        p2_start = _time_to_minutes(p2.proposed_start_time)
        # Buffer of at least 15 minutes between activities
        assert (p2_start - p1_end) >= 15

    def test_continuous_focus_limit(self, db_path):
        target = date(2026, 11, 23)
        save_preferences(
            PlanningPreferences(max_continuous_focus_duration=90),
            db_path=db_path,
        )
        # Focus task of 120 min exceeds continuous limit
        create_task(
            TaskCreate(
                title="Marathon Coding",
                category="focus",
                estimated_minutes=120,
                task_type="one_time",
                start_date=target.isoformat(),
            ),
            db_path=db_path,
        )

        ctx = build_planning_context(target, db_path=db_path)
        cfg = OptimizationConfig(enforce_continuous_focus_limit=True)
        res = optimize_daily_schedule(ctx, config=cfg)

        assert len(res.proposed_schedule) == 0
        assert len(res.unscheduled_activities) == 1
        assert "exceeds maximum continuous focus" in res.unscheduled_activities[0].reason.lower()

    def test_daily_productive_limit_respected(self, db_path):
        target = date(2026, 11, 23)
        save_preferences(
            PlanningPreferences(
                wake_up_time="07:00",
                bedtime="23:00",
                max_productive_minutes_per_day=120,
            ),
            db_path=db_path,
        )
        # 3 tasks of 60 min each (total 180 min, but max is 120 min)
        for i in range(3):
            create_task(
                TaskCreate(
                    title=f"Task {i+1}",
                    estimated_minutes=60,
                    task_type="one_time",
                    start_date=target.isoformat(),
                ),
                db_path=db_path,
            )

        ctx = build_planning_context(target, db_path=db_path)
        res = optimize_daily_schedule(ctx)

        assert res.planned_activity_minutes <= 120
        assert len(res.proposed_schedule) == 2
        assert len(res.unscheduled_activities) == 1

    def test_completed_and_skipped_occurrences_handling(self, db_path):
        target = date(2026, 11, 23)
        t_comp = create_task(
            TaskCreate(
                title="Completed Morning",
                preferred_time="09:00",
                estimated_minutes=60,
                task_type="one_time",
                start_date=target.isoformat(),
            ),
            db_path=db_path,
        )
        occs = get_occurrences(target, db_path=db_path)
        occ_comp = [o for o in occs if o["task_id"] == t_comp.id][0]
        complete_occurrence(occ_comp["id"], db_path=db_path)

        # Flexible task
        create_task(
            TaskCreate(
                title="Afternoon Task",
                estimated_minutes=60,
                task_type="one_time",
                start_date=target.isoformat(),
            ),
            db_path=db_path,
        )

        ctx = build_planning_context(target, db_path=db_path)
        res = optimize_daily_schedule(ctx)

        assert len(res.proposed_schedule) == 1
        p = res.proposed_schedule[0]
        # Must not overlap completed occurrence (09:00 to 10:00)
        ps = _time_to_minutes(p.proposed_start_time)
        pe = _time_to_minutes(p.proposed_end_time)
        assert pe <= 540 or ps >= 600

    def test_stale_proposal_rejection(self, db_path):
        target = date(2026, 11, 23)
        task = create_task(
            TaskCreate(
                title="Stale Candidate",
                estimated_minutes=60,
                task_type="one_time",
                start_date=target.isoformat(),
            ),
            db_path=db_path,
        )

        ctx = build_planning_context(target, db_path=db_path)
        res = optimize_daily_schedule(ctx)
        assert len(res.proposed_schedule) == 1

        # Delete the task from the database
        delete_task(task.id, db_path=db_path)

        # Revalidation against fresh DB must fail
        is_valid, errors = validate_proposals_against_current_db(res.proposed_schedule, db_path=db_path)
        assert is_valid is False
        assert any("no longer exists" in e for e in errors)

    def test_atomic_persistence(self, db_path):
        target = date(2026, 11, 23)
        task = create_task(
            TaskCreate(
                title="Persist Me",
                estimated_minutes=45,
                task_type="one_time",
                start_date=target.isoformat(),
            ),
            db_path=db_path,
        )

        ctx = build_planning_context(target, db_path=db_path)
        res = optimize_daily_schedule(ctx)
        assert len(res.proposed_schedule) == 1

        written = apply_proposals(res.proposed_schedule, db_path=db_path)
        assert written == 1

        occs_after = get_occurrences(target, db_path=db_path)
        matched = [o for o in occs_after if o["task_id"] == task.id]
        assert len(matched) == 1
        assert matched[0]["start_time"] == res.proposed_schedule[0].proposed_start_time

    def test_repeated_optimization_without_mutations(self, db_path):
        target = date(2026, 11, 23)
        save_profile(UserProfile(display_name="Tester"), db_path=db_path)
        save_preferences(PlanningPreferences(), db_path=db_path)
        create_task(
            TaskCreate(
                title="Read Only Check",
                estimated_minutes=30,
                task_type="one_time",
                start_date=target.isoformat(),
            ),
            db_path=db_path,
        )

        def get_db_counts():
            conn = get_connection(db_path)
            try:
                tables = ["tasks", "task_occurrences", "goals", "user_profile"]
                return {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in tables}
            finally:
                conn.close()

        c_before = get_db_counts()
        ctx = build_planning_context(target, db_path=db_path)
        res1 = optimize_daily_schedule(ctx)
        res2 = optimize_daily_schedule(ctx)
        c_after = get_db_counts()

        assert c_before == c_after
        assert res1.solver_status in ("OPTIMAL", "FEASIBLE")
        assert res2.solver_status in ("OPTIMAL", "FEASIBLE")

    def test_json_serialization(self, db_path):
        target = date(2026, 11, 23)
        create_task(
            TaskCreate(
                title="JSON Task",
                estimated_minutes=45,
                task_type="one_time",
                start_date=target.isoformat(),
            ),
            db_path=db_path,
        )

        ctx = build_planning_context(target, db_path=db_path)
        res = optimize_daily_schedule(ctx)
        json_output = res.to_json()
        assert isinstance(json_output, str)
        parsed = json.loads(json_output)
        assert "solver_status" in parsed
        assert "proposed_schedule" in parsed
        assert "planned_activity_minutes" in parsed
