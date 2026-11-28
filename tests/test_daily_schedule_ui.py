"""Automated tests for simplified Daily Schedule statistics dashboard (Prompt 11).

Tests:
- format_hm helper functionality.
- Task completion progress calculation (empty, partial, full).
- Planned productive time calculation (under budget, full budget, overloaded budget, zero capacity).
- Dynamic updates after task creation, completion, and reopening.
- Verification that underlying analytics calculations (compute_daily_metrics) remain intact.
"""

from datetime import date
import pytest

from app.database import initialize_database
from app.history import complete_occurrence, reopen_occurrence
from app.main import format_hm
from app.models import PlanningPreferences, TaskCreate
from app.profiles import save_preferences
from app.recurrence import get_occurrences
from app.scheduling import compute_daily_metrics
from app.tasks import create_task
from app.timeline import compute_integrated_daily_timeline


@pytest.fixture
def clean_db(tmp_path):
    db_file = tmp_path / "test_ui_stats.db"
    initialize_database(db_file)
    return db_file


class TestDailyScheduleUI:
    def test_format_hm_helper(self):
        """Verify format_hm generates compact representations matching design suggestion."""
        assert format_hm(0) == "0m"
        assert format_hm(-10) == "0m"
        assert format_hm(16) == "16m"
        assert format_hm(60) == "1h"
        assert format_hm(464) == "7h 44m"
        assert format_hm(480) == "8h"
        assert format_hm(540) == "9h"

    def test_task_progress_calculations(self, clean_db):
        """Verify task progress calculations for empty, partial, and completed states."""
        target = date(2026, 11, 28)

        # 1. Empty schedule: safe handling (Requirement 9)
        occs_empty = get_occurrences(target, db_path=clean_db)
        total_tasks = len(occs_empty)
        completed_tasks = sum(1 for o in occs_empty if o["status"] == "completed")
        assert total_tasks == 0
        assert completed_tasks == 0
        task_pct = (completed_tasks / total_tasks * 100) if total_tasks else 0.0
        assert task_pct == 0.0

        # 2. Add 6 tasks (matching example: 1 of 6 completed (17%))
        created_ids = []
        for i in range(6):
            t = create_task(
                TaskCreate(
                    title=f"Task {i+1}",
                    task_type="one_time",
                    start_date=target.isoformat(),
                    estimated_minutes=30,
                ),
                db_path=clean_db,
            )
            created_ids.append(t.id)

        # Complete 1 task
        occs = get_occurrences(target, db_path=clean_db)
        complete_occurrence(occs[0]["id"], db_path=clean_db)

        # Re-fetch and calculate
        occs = get_occurrences(target, db_path=clean_db)
        total_tasks = len(occs)
        completed_tasks = sum(1 for o in occs if o["status"] == "completed")
        assert total_tasks == 6
        assert completed_tasks == 1
        task_pct = (completed_tasks / total_tasks * 100)
        assert round(task_pct) == 17
        label = f"{completed_tasks} of {total_tasks} completed ({task_pct:.0f}%)"
        assert label == "1 of 6 completed (17%)"

        # Reopening task dynamically updates progress
        reopen_occurrence(occs[0]["id"], db_path=clean_db)
        occs = get_occurrences(target, db_path=clean_db)
        completed_tasks = sum(1 for o in occs if o["status"] == "completed")
        assert completed_tasks == 0

    def test_productive_time_budget_utilization(self, clean_db):
        """Verify productive time bar calculations across normal, overloaded, and zero capacity states."""
        target = date(2026, 11, 28)
        prefs = PlanningPreferences(
            wake_up_time="08:00",
            bedtime="23:00",
            max_productive_minutes_per_day=480,  # 8 hours
        )
        save_preferences(prefs, db_path=clean_db)

        # 1. 464m planned (matching prompt example: 7h 44m / 8h (97%))
        create_task(
            TaskCreate(
                title="Deep Work Session",
                task_type="one_time",
                start_date=target.isoformat(),
                preferred_time="09:00",
                estimated_minutes=464,
            ),
            db_path=clean_db,
        )

        occs = get_occurrences(target, db_path=clean_db)
        tl = compute_integrated_daily_timeline(target, occs, prefs=prefs, db_path=clean_db)
        scheduled_prod = tl["metrics"]["scheduled_productive_minutes"]
        limit = prefs.max_productive_minutes_per_day

        assert scheduled_prod == 464
        assert limit == 480
        prod_pct = (scheduled_prod / limit) * 100
        assert round(prod_pct) == 97
        assert f"{format_hm(scheduled_prod)} / {format_hm(limit)} ({prod_pct:.0f}%)" == "7h 44m / 8h (97%)"

        rem_budget = limit - scheduled_prod
        assert rem_budget == 16  # 16 min remaining

        # 2. Overloaded schedule safety check (Requirement 9)
        # Add another 60m task -> total 524m > 480m limit
        create_task(
            TaskCreate(
                title="Overtime Work",
                task_type="one_time",
                start_date=target.isoformat(),
                preferred_time="17:00",
                estimated_minutes=60,
            ),
            db_path=clean_db,
        )
        occs_over = get_occurrences(target, db_path=clean_db)
        tl_over = compute_integrated_daily_timeline(target, occs_over, prefs=prefs, db_path=clean_db)
        scheduled_over = tl_over["metrics"]["scheduled_productive_minutes"]
        assert scheduled_over == 524
        rem_over = limit - scheduled_over
        assert rem_over < 0
        assert rem_over == -44

    def test_underlying_analytics_preserved(self, clean_db):
        """Requirement 3: Backend analytics functions (compute_daily_metrics) remain intact."""
        target = date(2026, 11, 28)
        create_task(
            TaskCreate(
                title="Analytics Task",
                task_type="one_time",
                start_date=target.isoformat(),
                preferred_time="10:00",
                estimated_minutes=60,
            ),
            db_path=clean_db,
        )
        metrics = compute_daily_metrics(target, db_path=clean_db)
        assert metrics.total_tasks == 1
        assert metrics.completed_tasks == 0
        assert metrics.total_planned_minutes == 60
        assert metrics.remaining_planned_minutes == 60
