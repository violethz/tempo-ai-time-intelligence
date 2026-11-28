"""Tests for Daily Routine: Shower time and custom daily routines."""

from datetime import date, datetime
import pytest

from app.database import initialize_database
from app.models import PlanningPreferences, TaskCreate
from app.profiles import get_preferences, save_preferences, validate_preferences
from app.tasks import create_task
from app.workload import get_available_planning_minutes, build_planning_context
from app.timeline import (
    compute_day_time_accounting,
    compute_integrated_daily_timeline,
    get_daily_schedule_view_items,
)
from app.optimizer import optimize_daily_schedule, OptimizationConfig


@pytest.fixture
def clean_db(tmp_path):
    db_file = tmp_path / "test_routines.db"
    initialize_database(str(db_file))
    return str(db_file)


class TestDailyRoutineCustom:
    def test_save_and_retrieve_shower_and_custom_routines(self, clean_db):
        """Preferences should persist shower settings and custom routines."""
        prefs = PlanningPreferences(
            wake_up_time="06:30",
            bedtime="22:30",
            max_productive_minutes_per_day=480,
            shower_start_time="07:00",
            shower_duration_minutes=25,
            lunch_start_time="12:00",
            lunch_duration_minutes=45,
            dinner_start_time="18:30",
            dinner_duration_minutes=60,
            custom_routines=[
                {
                    "id": "cr1",
                    "title": "Morning Meditation",
                    "start_time": "07:30",
                    "duration_minutes": 20,
                    "icon": "🧘",
                },
                {
                    "id": "cr2",
                    "title": "Evening Dog Walk",
                    "start_time": "20:00",
                    "duration_minutes": 30,
                    "icon": "🐕",
                },
            ],
        )
        saved = save_preferences(prefs, db_path=clean_db)
        assert saved.shower_start_time == "07:00"
        assert saved.shower_duration_minutes == 25
        assert len(saved.custom_routines) == 2
        assert saved.custom_routines[0]["title"] == "Morning Meditation"
        assert saved.custom_routines[0]["icon"] == "🧘"

        reloaded = get_preferences(db_path=clean_db)
        assert reloaded.shower_start_time == "07:00"
        assert reloaded.shower_duration_minutes == 25
        assert len(reloaded.custom_routines) == 2
        assert reloaded.custom_routines[1]["title"] == "Evening Dog Walk"
        assert reloaded.custom_routines[1]["duration_minutes"] == 30

    def test_capacity_reduction_excludes_shower_and_custom_routines(self, clean_db):
        """Shower and custom daily routines must be deducted from available planning capacity."""
        target = date(2026, 11, 30)

        # Base case: Wake 07:00 -> 23:00 (960 min waking), meals = 60 + 60 = 120 min.
        # Max productive minutes = 960 to avoid capping.
        base_prefs = PlanningPreferences(
            wake_up_time="07:00",
            bedtime="23:00",
            max_productive_minutes_per_day=960,
            lunch_start_time="12:00",
            lunch_duration_minutes=60,
            dinner_start_time="19:00",
            dinner_duration_minutes=60,
            shower_start_time=None,
            shower_duration_minutes=None,
            custom_routines=[],
        )
        save_preferences(base_prefs, db_path=clean_db)
        cap_base = get_available_planning_minutes(target, db_path=clean_db)
        assert cap_base == 840  # 960 waking - 120 meals

        # Add shower (30 min)
        with_shower = PlanningPreferences(
            wake_up_time="07:00",
            bedtime="23:00",
            max_productive_minutes_per_day=960,
            lunch_start_time="12:00",
            lunch_duration_minutes=60,
            dinner_start_time="19:00",
            dinner_duration_minutes=60,
            shower_start_time="07:30",
            shower_duration_minutes=30,
            custom_routines=[],
        )
        save_preferences(with_shower, db_path=clean_db)
        cap_shower = get_available_planning_minutes(target, db_path=clean_db)
        assert cap_shower == 810  # 840 - 30 = 810 (shower excluded from capacity!)

        # Add custom routine (45 min Gym)
        with_custom = PlanningPreferences(
            wake_up_time="07:00",
            bedtime="23:00",
            max_productive_minutes_per_day=960,
            lunch_start_time="12:00",
            lunch_duration_minutes=60,
            dinner_start_time="19:00",
            dinner_duration_minutes=60,
            shower_start_time="07:30",
            shower_duration_minutes=30,
            custom_routines=[
                {"id": "gym1", "title": "Gym Workout", "start_time": "17:00", "duration_minutes": 45, "icon": "💪"}
            ],
        )
        save_preferences(with_custom, db_path=clean_db)
        cap_all = get_available_planning_minutes(target, db_path=clean_db)
        assert cap_all == 765  # 810 - 45 = 765

    def test_timeline_rendering_includes_shower_and_custom_routines(self, clean_db):
        """Integrated timeline and daily schedule view items must show shower and custom routines."""
        target = date(2026, 11, 30)
        prefs = PlanningPreferences(
            wake_up_time="07:00",
            bedtime="23:00",
            shower_start_time="07:15",
            shower_duration_minutes=30,
            lunch_start_time="12:00",
            lunch_duration_minutes=60,
            dinner_start_time="19:00",
            dinner_duration_minutes=60,
            custom_routines=[
                {"id": "c1", "title": "Morning Yoga", "start_time": "08:00", "duration_minutes": 30, "icon": "🧘"}
            ],
        )
        save_preferences(prefs, db_path=clean_db)

        # Integrated timeline check
        tl = compute_integrated_daily_timeline(target, [], prefs=prefs, db_path=clean_db)
        routine_titles = [item["title"] for item in tl["combined_timeline"] if item.get("is_routine")]
        assert any("Shower" in t for t in routine_titles)
        assert any("Morning Yoga" in t for t in routine_titles)

        # Daily schedule view items check (mockup style)
        view_items = get_daily_schedule_view_items(target, [], prefs=prefs, db_path=clean_db)
        view_titles = [item["title"] for item in view_items if item.get("is_routine")]
        assert any("Shower" in t for t in view_titles)
        assert any("Morning Yoga" in t for t in view_titles)

    def test_24_hour_accounting_exact_balance_with_shower(self, clean_db):
        """24-hour accounting partition must sum to exactly 1440 min with shower and custom routines."""
        target = date(2026, 11, 30)
        prefs = PlanningPreferences(
            wake_up_time="07:00",
            bedtime="23:00",
            shower_start_time="07:30",
            shower_duration_minutes=30,
            lunch_start_time="12:00",
            lunch_duration_minutes=60,
            dinner_start_time="19:00",
            dinner_duration_minutes=60,
            custom_routines=[
                {"id": "r1", "title": "Reading", "start_time": "21:00", "duration_minutes": 45, "icon": "📖"}
            ],
        )
        save_preferences(prefs, db_path=clean_db)

        accounting = compute_day_time_accounting(target, [], prefs=prefs, db_path=clean_db)
        assert accounting["total_day_minutes"] == 1440
        assert accounting["accounting_sum"] == 1440
        assert accounting["shower_minutes"] == 30
        assert accounting["meal_minutes"] == 120
        assert accounting["custom_routine_minutes"] == 45
        assert accounting["routine_minutes"] == 195  # 120 + 30 + 45
        assert accounting["unallocated_minutes"] > 0

    def test_optimizer_avoids_shower_and_custom_routines(self, clean_db):
        """CP-SAT optimizer must not schedule flexible tasks on top of shower or custom routines."""
        target = date(2026, 11, 30)
        prefs = PlanningPreferences(
            wake_up_time="07:00",
            bedtime="23:00",
            shower_start_time="08:00",
            shower_duration_minutes=60,  # 08:00 - 09:00 shower
            lunch_start_time="12:00",
            lunch_duration_minutes=60,
            dinner_start_time="19:00",
            dinner_duration_minutes=60,
            custom_routines=[
                {"id": "c1", "title": "Gym", "start_time": "14:00", "duration_minutes": 60, "icon": "💪"}  # 14:00 - 15:00 Gym
            ],
        )
        save_preferences(prefs, db_path=clean_db)

        # Create flexible task that takes 60 min
        create_task(
            TaskCreate(
                title="Deep Work Task",
                task_type="one_time",
                start_date=target.isoformat(),
                estimated_minutes=60,
            ),
            db_path=clean_db,
        )

        ctx = build_planning_context(target, db_path=clean_db)
        res = optimize_daily_schedule(ctx, config=OptimizationConfig(respect_meal_breaks=True))
        assert res.solver_status in ("OPTIMAL", "FEASIBLE")
        assert len(res.proposed_schedule) == 1

        sched_start = res.proposed_schedule[0].proposed_start_time
        sched_end = res.proposed_schedule[0].proposed_end_time
        # Must not overlap 08:00-09:00 (Shower) or 14:00-15:00 (Gym)
        assert not (sched_start < "09:00" and sched_end > "08:00"), f"Overlapped shower: {sched_start}-{sched_end}"
        assert not (sched_start < "15:00" and sched_end > "14:00"), f"Overlapped gym: {sched_start}-{sched_end}"
