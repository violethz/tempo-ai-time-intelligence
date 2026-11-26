"""Tests for Part 08: User Profiles, Daily Routines, Weekly Availability,
Personal Goals, Fixed & Flexible Scheduling, Workload Validation, and PlanningContext.
"""

from __future__ import annotations

import json
from datetime import date, timedelta

import pytest

from app.database import get_connection, initialize_database
from app.goals import (
    archive_goal,
    create_goal,
    delete_goal,
    get_goal,
    get_tasks_for_goal,
    link_task_to_goal,
    list_goals,
    update_goal,
    validate_goal,
)
from app.models import (
    AvailabilityWindow,
    GoalCreate,
    PlanningContext,
    PlanningPreferences,
    TaskCreate,
    UserProfile,
)
from app.scheduling import ScheduleProposal
from app.profiles import (
    calculate_sleep_and_waking_minutes,
    get_availability_windows,
    get_preferences,
    get_profile,
    save_availability_windows,
    save_preferences,
    save_profile,
    validate_availability_windows,
    validate_preferences,
    validate_profile,
)
from app.recurrence import generate_occurrences, get_occurrences
from app.scheduling import (
    apply_proposals,
    detect_conflicts,
    reschedule_occurrence,
)
from app.tasks import create_task, get_task, list_tasks, update_task
from app.workload import (
    build_planning_context,
    check_workload_overload,
    get_available_planning_minutes,
    get_fixed_commitments_minutes,
    get_remaining_available_capacity,
    get_scheduled_minutes_for_goal,
    get_total_weekly_goal_targets,
    get_weekly_available_planning_minutes,
)


@pytest.fixture
def db_path(tmp_path):
    """Isolated temporary database for each test."""
    path = tmp_path / "tempo_part8_test.db"
    initialize_database(path)
    return path


# ---------------------------------------------------------------------------
# Exercise 00: Regressions & Edge Cases Verification
# ---------------------------------------------------------------------------


class TestExercise00Regressions:

    def test_moving_recurring_occurrence_does_not_regenerate(self, db_path):
        """Moving a recurring occurrence to another date must NOT regenerate the original occurrence."""
        task = create_task(
            TaskCreate(
                title="Daily Workout",
                task_type="recurring",
                recurrence_rule="daily",
                preferred_time="07:00",
                estimated_minutes=45,
            ),
            db_path=db_path,
        )

        d1 = date(2026, 11, 10)
        d2 = date(2026, 11, 12)
        generate_occurrences(d1, d2, db_path=db_path)

        occs_d1 = get_occurrences(d1, db_path=db_path)
        assert len(occs_d1) == 1
        occ_id = occs_d1[0]["id"]

        # Move the occurrence from Nov 10 to Nov 15
        reschedule_occurrence(occ_id, new_date="2026-11-15", db_path=db_path)

        # Confirm it is no longer on Nov 10
        assert len(get_occurrences(d1, db_path=db_path)) == 0

        # Now re-run occurrence generation for Nov 10
        inserted = generate_occurrences(d1, d1, db_path=db_path)
        assert inserted == 0

        # Confirm Nov 10 STILL has 0 occurrences (original occurrence was NOT regenerated)
        occs_d1_after = get_occurrences(d1, db_path=db_path)
        assert len(occs_d1_after) == 0

        # And Nov 15 has the moved occurrence
        occs_d_target = get_occurrences(date(2026, 11, 15), db_path=db_path)
        assert len(occs_d_target) == 1
        assert occs_d_target[0]["id"] == occ_id

    def test_apply_proposals_is_atomic_and_rolls_back_on_failure(self, db_path):
        """If any proposal in a batch fails, none of them should be committed."""
        task1 = create_task(TaskCreate(title="Task 1", estimated_minutes=30), db_path=db_path)
        task2 = create_task(TaskCreate(title="Task 2", estimated_minutes=30), db_path=db_path)

        # Batch: Proposal 1 is valid, Proposal 2 references non-existent task_id 99999
        proposals = [
            ScheduleProposal(
                task_id=task1.id,
                occurrence_id=None,
                proposed_date="2026-11-20",
                proposed_start_time="09:00",
                proposed_end_time="09:30",
                duration_minutes=30,
                priority="high",
                reason="Morning slot",
            ),
            ScheduleProposal(
                task_id=99999,  # Invalid task!
                occurrence_id=None,
                proposed_date="2026-11-20",
                proposed_start_time="10:00",
                proposed_end_time="10:30",
                duration_minutes=30,
                priority="low",
                reason="Invalid slot",
            ),
        ]

        with pytest.raises(ValueError, match="does not exist"):
            apply_proposals(proposals, db_path=db_path)

        # Verify atomic rollback: Task 1 should have NO occurrence created
        occs = get_occurrences(date(2026, 11, 20), db_path=db_path)
        assert len(occs) == 0


# ---------------------------------------------------------------------------
# Exercise 01: User Profile CRUD and Validation
# ---------------------------------------------------------------------------


class TestUserProfile:

    def test_get_default_profile(self, db_path):
        prof = get_profile(db_path=db_path)
        assert prof.timezone == "UTC"
        assert prof.roles == []
        assert prof.display_name is None

    def test_save_and_update_profile(self, db_path):
        prof = UserProfile(
            display_name="Alex Kim",
            roles=["job_seeker", "student"],
            short_term_objectives="Complete portfolio and interview prep",
            long_term_objectives="Senior AI Engineer",
            timezone="America/New_York",
        )
        saved = save_profile(prof, db_path=db_path)
        assert saved.display_name == "Alex Kim"
        assert "job_seeker" in saved.roles
        assert "student" in saved.roles
        assert saved.timezone == "America/New_York"

        # Update display name and add role
        saved.display_name = "Alex"
        saved.roles.append("freelancer")
        updated = save_profile(saved, db_path=db_path)
        assert updated.display_name == "Alex"
        assert len(updated.roles) == 3

    def test_multiple_role_selection(self, db_path):
        prof = UserProfile(
            display_name="Jordan",
            roles=["employed_professional", "aspiring_entrepreneur"],
        )
        saved = save_profile(prof, db_path=db_path)
        assert len(saved.roles) == 2
        assert "aspiring_entrepreneur" in saved.roles

    def test_custom_role_validation(self, db_path):
        prof = UserProfile(roles=["other"], custom_role="Community Organizer")
        saved = save_profile(prof, db_path=db_path)
        assert saved.custom_role == "Community Organizer"

    def test_invalid_role_raises_error(self, db_path):
        prof = UserProfile(roles=["astronaut"])
        with pytest.raises(ValueError, match="Invalid role"):
            save_profile(prof, db_path=db_path)

    def test_empty_timezone_raises_error(self, db_path):
        prof = UserProfile(timezone="   ")
        with pytest.raises(ValueError, match="Timezone cannot be empty"):
            save_profile(prof, db_path=db_path)


# ---------------------------------------------------------------------------
# Exercise 02: Daily Routines and Weekly Availability
# ---------------------------------------------------------------------------


class TestDailyRoutinesAndAvailability:

    def test_get_default_preferences(self, db_path):
        prefs = get_preferences(db_path=db_path)
        assert prefs.wake_up_time == "07:00"
        assert prefs.bedtime == "23:00"
        assert prefs.max_productive_minutes_per_day == 480
        assert prefs.min_break_duration == 15

    def test_overnight_sleep_calculation(self):
        # Bedtime 23:00, wake-up 07:00 -> 8 hours (480 min) sleep, 16 hours (960 min) waking
        sleep_m, waking_m = calculate_sleep_and_waking_minutes("07:00", "23:00")
        assert sleep_m == 480
        assert waking_m == 960

        # Bedtime 01:00, wake-up 08:30 -> 7.5 hours (450 min) sleep, 16.5 hours (990 min) waking
        sleep_m2, waking_m2 = calculate_sleep_and_waking_minutes("08:30", "01:00")
        assert sleep_m2 == 450
        assert waking_m2 == 990

    def test_save_preferences(self, db_path):
        prefs = PlanningPreferences(
            wake_up_time="06:30",
            bedtime="22:30",
            max_productive_minutes_per_day=420,
            preferred_focus_periods=["morning", "afternoon"],
            lunch_start_time="12:30",
            lunch_duration_minutes=45,
            dinner_start_time="19:30",
            dinner_duration_minutes=60,
            min_break_duration=20,
            preferred_transition_buffer=15,
            max_continuous_focus_duration=60,
        )
        saved = save_preferences(prefs, db_path=db_path)
        assert saved.wake_up_time == "06:30"
        assert saved.max_productive_minutes_per_day == 420
        assert saved.preferred_focus_periods == ["morning", "afternoon"]
        assert saved.preferred_transition_buffer == 15

    def test_preferences_validation_rules(self):
        # Identical wake and bed
        with pytest.raises(ValueError, match="identical"):
            validate_preferences(PlanningPreferences(wake_up_time="08:00", bedtime="08:00"))

        # Productive minutes exceeding waking minutes
        with pytest.raises(ValueError, match="cannot exceed total waking minutes"):
            validate_preferences(PlanningPreferences(
                wake_up_time="08:00", bedtime="22:00", max_productive_minutes_per_day=900  # waking is 840 min
            ))

        # Invalid focus period
        with pytest.raises(ValueError, match="Invalid focus period"):
            validate_preferences(PlanningPreferences(preferred_focus_periods=["midnight"]))

    def test_availability_windows_persistence(self, db_path):
        windows = [
            AvailabilityWindow(weekday=0, start_time="09:00", end_time="12:00"),
            AvailabilityWindow(weekday=0, start_time="13:00", end_time="17:00"),
            AvailabilityWindow(weekday=5, start_time="10:00", end_time="14:00"),
        ]
        save_availability_windows(windows, replace_all=True, db_path=db_path)

        mon_windows = get_availability_windows(weekday=0, db_path=db_path)
        assert len(mon_windows) == 2
        assert mon_windows[0].start_time == "09:00"
        assert mon_windows[1].start_time == "13:00"

        sat_windows = get_availability_windows(weekday=5, db_path=db_path)
        assert len(sat_windows) == 1

    def test_overlapping_availability_windows_rejected(self):
        windows = [
            AvailabilityWindow(weekday=1, start_time="09:00", end_time="12:00"),
            AvailabilityWindow(weekday=1, start_time="11:30", end_time="14:00"),
        ]
        with pytest.raises(ValueError, match="Overlapping availability windows"):
            validate_availability_windows(windows)

    def test_consecutive_availability_windows_allowed(self):
        windows = [
            AvailabilityWindow(weekday=1, start_time="09:00", end_time="12:00"),
            AvailabilityWindow(weekday=1, start_time="12:00", end_time="15:00"),
        ]
        validate_availability_windows(windows)  # Should not raise


# ---------------------------------------------------------------------------
# Exercise 03: Goals CRUD and Task Relationships
# ---------------------------------------------------------------------------


class TestGoalsAndTaskRelationships:

    def test_create_and_get_goal(self, db_path):
        goal = create_goal(
            GoalCreate(
                title="Launch SaaS MVP",
                description="Build and deploy minimal functional prototype",
                category="Entrepreneurship",
                priority="high",
                target_minutes_per_week=600,
                deadline="2026-12-31",
                preferred_days=[0, 2, 4],
            ),
            db_path=db_path,
        )
        assert goal.id is not None
        assert goal.title == "Launch SaaS MVP"
        assert goal.target_minutes_per_week == 600
        assert goal.is_active is True
        assert goal.preferred_days == [0, 2, 4]

    def test_update_and_archive_goal(self, db_path):
        goal = create_goal(GoalCreate(title="Original Goal", target_minutes_per_week=120), db_path=db_path)
        updated = update_goal(goal.id, {"title": "Updated Goal", "target_minutes_per_week": 180}, db_path=db_path)
        assert updated.title == "Updated Goal"
        assert updated.target_minutes_per_week == 180

        archive_goal(goal.id, db_path=db_path)
        fetched = get_goal(goal.id, db_path=db_path)
        assert fetched.is_active is False

        # Active-only listing excludes archived
        active_goals = list_goals(active_only=True, db_path=db_path)
        assert goal.id not in [g.id for g in active_goals]

    def test_delete_goal_sets_task_goal_id_to_null(self, db_path):
        goal = create_goal(GoalCreate(title="Fitness", target_minutes_per_week=150), db_path=db_path)
        task = create_task(TaskCreate(title="Gym session", goal_id=goal.id), db_path=db_path)
        assert task.goal_id == goal.id

        delete_goal(goal.id, db_path=db_path)
        assert get_goal(goal.id, db_path=db_path) is None

        refetched_task = get_task(task.id, db_path=db_path)
        assert refetched_task.goal_id is None  # CASCADE SET NULL

    def test_link_task_to_goal(self, db_path):
        goal = create_goal(GoalCreate(title="Study AWS", target_minutes_per_week=300), db_path=db_path)
        task = create_task(TaskCreate(title="AWS Lab 1"), db_path=db_path)
        assert task.goal_id is None

        link_task_to_goal(task.id, goal.id, db_path=db_path)
        t = get_task(task.id, db_path=db_path)
        assert t.goal_id == goal.id

        goal_tasks = get_tasks_for_goal(goal.id, db_path=db_path)
        assert len(goal_tasks) == 1
        assert goal_tasks[0].id == task.id

        # Unlink
        link_task_to_goal(task.id, None, db_path=db_path)
        assert get_task(task.id, db_path=db_path).goal_id is None


# ---------------------------------------------------------------------------
# Exercise 04: Fixed and Flexible Scheduling
# ---------------------------------------------------------------------------


class TestFixedAndFlexibleScheduling:

    def test_create_fixed_task(self, db_path):
        task = create_task(
            TaskCreate(
                title="Dentist Appointment",
                is_fixed=True,
                preferred_time="14:00",
                estimated_minutes=45,
                task_type="one_time",
                start_date="2026-11-20",
            ),
            db_path=db_path,
        )
        assert task.is_fixed is True

        occs = get_occurrences(date(2026, 11, 20), db_path=db_path)
        assert len(occs) == 1
        assert bool(occs[0]["is_fixed"]) is True

    def test_create_flexible_task_with_window(self, db_path):
        task = create_task(
            TaskCreate(
                title="Code Review",
                is_fixed=False,
                earliest_start_time="09:00",
                latest_end_time="17:00",
                estimated_minutes=60,
            ),
            db_path=db_path,
        )
        assert task.is_fixed is False
        assert task.earliest_start_time == "09:00"
        assert task.latest_end_time == "17:00"

    def test_invalid_flexible_window_rejected(self):
        with pytest.raises(ValueError, match="cannot be later than"):
            create_task(
                TaskCreate(
                    title="Invalid",
                    earliest_start_time="16:00",
                    latest_end_time="10:00",
                )
            )

    def test_occurrence_level_fixed_override(self, db_path):
        # Create flexible recurring task
        task = create_task(
            TaskCreate(
                title="Team Sync",
                task_type="recurring",
                recurrence_rule="daily",
                is_fixed=False,
                preferred_time="10:00",
                estimated_minutes=30,
            ),
            db_path=db_path,
        )
        target = date(2026, 11, 18)
        generate_occurrences(target, target, db_path=db_path)
        occ = get_occurrences(target, db_path=db_path)[0]
        assert bool(occ["is_fixed"]) is False

        # Override this specific occurrence to fixed
        reschedule_occurrence(occ["id"], is_fixed=True, db_path=db_path)

        occs_after = get_occurrences(target, db_path=db_path)
        assert bool(occs_after[0]["is_fixed"]) is True


# ---------------------------------------------------------------------------
# Exercise 06: Workload Feasibility and Capacity Calculations
# ---------------------------------------------------------------------------


class TestWorkloadFeasibility:

    def test_capacity_calculations_with_availability_windows(self, db_path):
        # Set availability window for Monday (weekday 0): 09:00 to 17:00 = 8 hours (480 min)
        save_availability_windows(
            [AvailabilityWindow(weekday=0, start_time="09:00", end_time="17:00")],
            replace_all=True,
            db_path=db_path,
        )
        mon = date(2026, 11, 16)  # Monday
        assert get_available_planning_minutes(mon, db_path=db_path) == 480

    def test_fixed_commitments_minutes(self, db_path):
        target = date(2026, 11, 16)
        create_task(
            TaskCreate(
                title="Doctor",
                is_fixed=True,
                task_type="one_time",
                preferred_time="10:00",
                estimated_minutes=60,
                start_date=target.isoformat(),
            ),
            db_path=db_path,
        )
        create_task(
            TaskCreate(
                title="Lecture",
                is_fixed=True,
                task_type="one_time",
                preferred_time="14:00",
                estimated_minutes=90,
                start_date=target.isoformat(),
            ),
            db_path=db_path,
        )
        assert get_fixed_commitments_minutes(target, db_path=db_path) == 150

    def test_remaining_available_capacity(self, db_path):
        target = date(2026, 11, 16)
        save_availability_windows(
            [AvailabilityWindow(weekday=target.weekday(), start_time="09:00", end_time="17:00")],
            replace_all=True,
            db_path=db_path,
        )
        # 480 min capacity
        create_task(
            TaskCreate(
                title="Meeting",
                preferred_time="10:00",
                estimated_minutes=120,
                task_type="one_time",
                start_date=target.isoformat(),
            ),
            db_path=db_path,
        )
        assert get_remaining_available_capacity(target, db_path=db_path) == 360

    def test_workload_overload_warning(self, db_path):
        monday = date(2026, 11, 16)
        # Give user only 300 minutes total per week (5 hours)
        save_preferences(PlanningPreferences(max_productive_minutes_per_day=60), db_path=db_path)
        # Create a goal requiring 600 minutes
        create_goal(GoalCreate(title="Big Goal", target_minutes_per_week=600), db_path=db_path)

        workload = check_workload_overload(monday, db_path=db_path)
        assert workload["is_overloaded"] is True
        assert len(workload["warnings"]) == 1
        assert "Workload overload detected" in workload["warnings"][0]


# ---------------------------------------------------------------------------
# Exercise 07: Structured Planning Context for Future AI
# ---------------------------------------------------------------------------


class TestPlanningContext:

    def test_build_planning_context_structure_and_json(self, db_path):
        target = date(2026, 11, 16)
        save_profile(UserProfile(display_name="Sarah", roles=["freelancer"]), db_path=db_path)
        create_goal(GoalCreate(title="Client Delivery", target_minutes_per_week=400), db_path=db_path)

        create_task(
            TaskCreate(
                title="Consulting Call",
                is_fixed=True,
                preferred_time="11:00",
                estimated_minutes=60,
                task_type="one_time",
                start_date=target.isoformat(),
            ),
            db_path=db_path,
        )

        ctx = build_planning_context(target, db_path=db_path)
        assert isinstance(ctx, PlanningContext)
        assert ctx.planning_date == target.isoformat()
        assert ctx.profile["display_name"] == "Sarah"
        assert len(ctx.active_goals) == 1
        assert len(ctx.fixed_commitments) == 1

        # Test JSON serialization
        json_str = ctx.to_json()
        assert isinstance(json_str, str)
        parsed = json.loads(json_str)
        assert parsed["planning_date"] == target.isoformat()
        assert parsed["profile"]["roles"] == ["freelancer"]
        assert len(parsed["fixed_commitments"]) == 1


# ---------------------------------------------------------------------------
# Part 08B: Completeness Audit & Scheduling Constraints Tests
# ---------------------------------------------------------------------------


class TestPart08BAudit:

    def test_explicit_job_seeker_role(self, db_path):
        prof = UserProfile(
            display_name="Job Hunter",
            roles=["job_seeker"],
            short_term_objectives="Land Python role",
            long_term_objectives="Principal Architect",
            timezone="UTC",
        )
        saved = save_profile(prof, db_path=db_path)
        assert "job_seeker" in saved.roles

        fetched = get_profile(db_path=db_path)
        assert "job_seeker" in fetched.roles
        assert fetched.display_name == "Job Hunter"

    def test_separate_short_and_long_term_objectives(self, db_path):
        prof = UserProfile(
            display_name="Dev",
            roles=["employed_professional"],
            short_term_objectives="Complete Part 08B by Friday",
            long_term_objectives="Launch SaaS product in 2 years",
        )
        save_profile(prof, db_path=db_path)

        fetched = get_profile(db_path=db_path)
        assert fetched.short_term_objectives == "Complete Part 08B by Friday"
        assert fetched.long_term_objectives == "Launch SaaS product in 2 years"

    def test_preferences_focus_and_break_parameters(self, db_path):
        prefs = PlanningPreferences(
            wake_up_time="06:30",
            bedtime="22:30",
            max_productive_minutes_per_day=450,
            max_continuous_focus_duration=75,
            min_break_duration=20,
            preferred_transition_buffer=15,
        )
        save_preferences(prefs, db_path=db_path)

        fetched = get_preferences(db_path=db_path)
        assert fetched.max_productive_minutes_per_day == 450
        assert fetched.max_continuous_focus_duration == 75
        assert fetched.min_break_duration == 20
        assert fetched.preferred_transition_buffer == 15

    def test_goal_parameters_completeness(self, db_path):
        gc = GoalCreate(
            title="Master Cloud Architecture",
            description="AWS Solutions Architect",
            category="Career",
            priority="high",
            target_minutes_per_week=480,
            deadline="2026-12-31",
            preferred_days=[0, 2, 4],
        )
        goal = create_goal(gc, db_path=db_path)
        assert goal.priority == "high"
        assert goal.target_minutes_per_week == 480
        assert goal.deadline == "2026-12-31"
        assert goal.preferred_days == [0, 2, 4]

        fetched = get_goal(goal.id, db_path=db_path)
        assert fetched is not None
        assert fetched.priority == "high"
        assert fetched.target_minutes_per_week == 480
        assert fetched.deadline == "2026-12-31"
        assert fetched.preferred_days == [0, 2, 4]

    def test_focus_periods_not_deducted_from_available_time(self, db_path):
        target = date(2026, 11, 16)
        # 16 hours waking (07:00 to 23:00 = 960 min)
        save_preferences(
            PlanningPreferences(
                wake_up_time="07:00",
                bedtime="23:00",
                lunch_start_time=None,
                dinner_start_time=None,
                max_productive_minutes_per_day=960,
                preferred_focus_periods=["morning", "afternoon", "evening"],
            ),
            db_path=db_path,
        )
        # Even with 3 focus periods configured, available time is NOT reduced by them
        avail = get_available_planning_minutes(target, db_path=db_path)
        assert avail == 960

    def test_existing_flexible_tasks_not_counted_twice_in_workload(self, db_path):
        monday = date(2026, 11, 16)
        # Create goal with 300 min/week target
        goal = create_goal(
            GoalCreate(title="Cloud Study", target_minutes_per_week=300),
            db_path=db_path,
        )
        # Create task linked to that goal with 120 min duration
        task = create_task(
            TaskCreate(
                title="Study Chapter 1",
                task_type="one_time",
                start_date=monday.isoformat(),
                preferred_time="10:00",
                estimated_minutes=120,
                goal_id=goal.id,
            ),
            db_path=db_path,
        )
        workload = check_workload_overload(monday, db_path=db_path)
        # Scheduled flexible minutes is 120
        assert workload["scheduled_flexible_minutes"] == 120
        # Scheduled towards goal is 120
        assert workload["scheduled_goal_minutes"] == 120
        # Remaining goal target is 180 (300 - 120)
        assert workload["remaining_goal_targets_minutes"] == 180
        # Total demand = 0 fixed + 120 scheduled flexible + 180 remaining goal = 300 min (NOT 420!)
        assert workload["total_demand_minutes"] == 300

    def test_daily_productive_time_limit_respected(self, db_path):
        target = date(2026, 11, 16)
        save_preferences(
            PlanningPreferences(
                wake_up_time="06:00",
                bedtime="23:00",
                max_productive_minutes_per_day=360,
            ),
            db_path=db_path,
        )
        assert get_available_planning_minutes(target, db_path=db_path) == 360

    def test_fixed_activity_cannot_be_moved_by_proposals(self, db_path):
        target = date(2026, 11, 16)
        task = create_task(
            TaskCreate(
                title="Doctor Appointment",
                is_fixed=True,
                preferred_time="10:00",
                estimated_minutes=60,
                task_type="one_time",
                start_date=target.isoformat(),
            ),
            db_path=db_path,
        )
        occs = get_occurrences(target, db_path=db_path)
        occ_id = occs[0]["id"]

        # Attempt to move the fixed occurrence to 14:00 on the same day
        proposal = ScheduleProposal(
            occurrence_id=occ_id,
            task_id=task.id,
            proposed_date=target.isoformat(),
            proposed_start_time="14:00",
            proposed_end_time="15:00",
        )
        with pytest.raises(ValueError, match="Fixed activity cannot be moved"):
            apply_proposals([proposal], db_path=db_path)

        # Attempt to move to a different date
        proposal_diff_date = ScheduleProposal(
            occurrence_id=occ_id,
            task_id=task.id,
            proposed_date="2026-11-17",
            proposed_start_time="10:00",
            proposed_end_time="11:00",
        )
        with pytest.raises(ValueError, match="Fixed activity cannot be moved"):
            apply_proposals([proposal_diff_date], db_path=db_path)

    def test_fixed_activity_requires_valid_scheduled_time(self, db_path):
        # Attempt to create fixed task without preferred_time
        with pytest.raises(ValueError, match="Fixed activities require a valid scheduled time"):
            create_task(
                TaskCreate(
                    title="Unscheduled Fixed",
                    is_fixed=True,
                    preferred_time=None,
                ),
                db_path=db_path,
            )

        # Attempt proposal with is_fixed=True and no start time
        with pytest.raises(ValueError, match="Fixed activities require a valid scheduled time"):
            apply_proposals(
                [
                    ScheduleProposal(
                        task_id=999,
                        proposed_date="2026-11-16",
                        proposed_start_time=None,
                        is_fixed=True,
                    )
                ],
                db_path=db_path,
            )

    def test_completed_and_skipped_occurrences_cannot_be_rescheduled(self, db_path):
        target = date(2026, 11, 16)
        task = create_task(
            TaskCreate(
                title="Review RFC",
                preferred_time="10:00",
                estimated_minutes=60,
                task_type="one_time",
                start_date=target.isoformat(),
            ),
            db_path=db_path,
        )
        occs = get_occurrences(target, db_path=db_path)
        occ_id = occs[0]["id"]

        from app.history import complete_occurrence, skip_occurrence
        complete_occurrence(occ_id, db_path=db_path)

        proposal = ScheduleProposal(
            occurrence_id=occ_id,
            task_id=task.id,
            proposed_date=target.isoformat(),
            proposed_start_time="11:00",
            proposed_end_time="12:00",
        )
        with pytest.raises(ValueError, match="Cannot reschedule completed occurrence"):
            apply_proposals([proposal], db_path=db_path)

        # Test skipped with another occurrence
        task2 = create_task(
            TaskCreate(
                title="Review Design",
                preferred_time="15:00",
                estimated_minutes=30,
                task_type="one_time",
                start_date=target.isoformat(),
            ),
            db_path=db_path,
        )
        occs2 = get_occurrences(target, db_path=db_path)
        occ2 = [o for o in occs2 if o["task_id"] == task2.id][0]
        skip_occurrence(occ2["id"], db_path=db_path)

        proposal2 = ScheduleProposal(
            occurrence_id=occ2["id"],
            task_id=task2.id,
            proposed_date=target.isoformat(),
            proposed_start_time="16:00",
            proposed_end_time="16:30",
        )
        with pytest.raises(ValueError, match="Cannot reschedule skipped occurrence"):
            apply_proposals([proposal2], db_path=db_path)

    def test_planning_context_builder_is_read_only(self, db_path):
        target = date(2026, 11, 16)
        save_profile(UserProfile(display_name="Tester"), db_path=db_path)
        save_preferences(PlanningPreferences(), db_path=db_path)
        create_task(
            TaskCreate(
                title="Test Task",
                task_type="one_time",
                start_date=target.isoformat(),
                preferred_time="09:00",
                estimated_minutes=30,
            ),
            db_path=db_path,
        )

        from app.database import get_connection

        def get_all_counts():
            conn = get_connection(db_path)
            try:
                tables = ["tasks", "task_occurrences", "goals", "user_profile", "planning_preferences", "availability_windows"]
                return {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in tables}
            finally:
                conn.close()

        counts_before = get_all_counts()
        ctx = build_planning_context(target, db_path=db_path)
        counts_after = get_all_counts()

        assert counts_before == counts_after
        assert isinstance(ctx, PlanningContext)

    def test_planning_context_distinguishes_hard_constraints_from_soft_preferences(self, db_path):
        target = date(2026, 11, 16)
        ctx = build_planning_context(target, db_path=db_path)

        constraints = ctx.scheduling_constraints
        assert "hard_constraints" in constraints
        assert "soft_preferences" in constraints
        assert "hard_constraints_details" in constraints
        assert "soft_preferences_details" in constraints

        assert constraints["hard_constraints_details"]["fixed_activities_locked"] is True
        assert constraints["hard_constraints_details"]["immutable_completed_or_skipped"] is True
        assert "lunch" in constraints["soft_preferences_details"]["meal_breaks"]

