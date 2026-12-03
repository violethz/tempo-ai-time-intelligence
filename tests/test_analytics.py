"""Comprehensive test suite for Tempo's Personal Analytics and Time Intelligence engine."""

from datetime import date, timedelta
import pytest

from app.database import get_connection, initialize_database
from app.history import (
    complete_occurrence,
    detect_overlapping_activities,
    record_unplanned_activity,
    skip_occurrence,
    update_occurrence_history,
)
from app.tasks import create_task
from app.models import DailyReflection, TaskCreate
from app.recurrence import generate_occurrences
from app.wellbeing import save_daily_checklist, save_reflection
from app.analytics import (
    compute_category_allocations,
    compute_execution_metrics,
    generate_analytics_report,
    get_raw_activities,
    get_year_heatmap_data,
    resolve_period_range,
)


@pytest.fixture
def db(tmp_path):
    path = tmp_path / "analytics_test.db"
    initialize_database(path)
    return path


def test_resolve_period_range():
    # Day
    p_day = resolve_period_range("day", anchor_date=date(2026, 12, 2))
    assert p_day.start_date == "2026-12-02"
    assert p_day.end_date == "2026-12-02"
    assert p_day.prev_start_date == "2026-12-01"

    # Week (Nov 30 - Dec 6, 2026)
    p_week = resolve_period_range("week", anchor_date=date(2026, 12, 2))
    assert p_week.start_date == "2026-11-30"
    assert p_week.end_date == "2026-12-06"
    assert p_week.prev_start_date == "2026-11-23"
    assert p_week.prev_end_date == "2026-11-29"

    # Month (December 2026)
    p_month = resolve_period_range("month", anchor_date=date(2026, 12, 15))
    assert p_month.start_date == "2026-12-01"
    assert p_month.end_date == "2026-12-31"
    assert p_month.prev_start_date == "2026-11-01"
    assert p_month.prev_end_date == "2026-11-30"

    # Year (2026)
    p_year = resolve_period_range("year", anchor_date=date(2026, 6, 1))
    assert p_year.start_date == "2026-01-01"
    assert p_year.end_date == "2026-12-31"
    assert p_year.prev_start_date == "2025-01-01"


def test_empty_period_zero_denominators(db):
    report = generate_analytics_report("week", anchor_date=date(2026, 12, 2), db_path=db)
    assert report.metrics.total_planned == 0
    assert report.metrics.completion_rate == 0.0
    assert report.metrics.plan_execution_rate == 0.0
    assert report.metrics.planned_minutes == 0
    assert report.metrics.actual_minutes == 0
    assert report.metrics.data_coverage_rate == 100.0  # no items
    assert len(report.categories) == 0


def test_planned_vs_actual_and_execution_rate(db):
    # Task 1: 60 mins planned, completed with 45 mins recorded
    create_task(TaskCreate(title="Deep Work", category="Work", estimated_minutes=60, start_date="2026-12-01", preferred_time="09:00"), db_path=db)
    # Task 2: 30 mins planned, completed with accept_planned_as_estimated
    create_task(TaskCreate(title="Standup", category="Work", estimated_minutes=30, start_date="2026-12-01", preferred_time="11:00"), db_path=db)
    # Task 3: 60 mins planned, skipped with reason
    create_task(TaskCreate(title="Gym", category="Health", estimated_minutes=60, start_date="2026-12-01", preferred_time="17:00"), db_path=db)
    # Task 4: 45 mins planned, pending
    create_task(TaskCreate(title="Reading", category="Learning", estimated_minutes=45, start_date="2026-12-01", preferred_time="20:00"), db_path=db)

    generate_occurrences(date(2026, 12, 1), date(2026, 12, 1), db_path=db)

    conn = get_connection(db)
    occs = conn.execute("SELECT id, task_id FROM task_occurrences ORDER BY task_id").fetchall()
    conn.close()

    # Complete t1 with 45 mins
    complete_occurrence(occs[0]["id"], actual_minutes=45, db_path=db)

    # Complete t2 with estimated
    complete_occurrence(occs[1]["id"], accept_planned_as_estimated=True, db_path=db)

    # Skip t3 with reason
    skip_occurrence(occs[2]["id"], reason="Low energy", db_path=db)

    # Log unplanned activity: 30 mins
    record_unplanned_activity("Emergency Fix", "2026-12-01", 30, category="Work", db_path=db)

    report = generate_analytics_report("week", anchor_date=date(2026, 12, 1), db_path=db)
    m = report.metrics

    # Total planned should exclude unplanned: 4
    assert m.total_planned == 4
    assert m.completed_planned == 2
    assert m.skipped_planned == 1
    assert m.pending_planned == 1
    assert m.unplanned_count == 1

    # Task completion rate: 2 / 4 = 50.0%
    assert m.completion_rate == 50.0

    # Planned minutes: 60 + 30 + 60 + 45 = 195
    assert m.planned_minutes == 195

    # Actual minutes: 45 (t1 recorded) + 30 (t2 estimated) + 30 (unplanned) = 105
    assert m.actual_minutes == 105
    assert m.recorded_actual_minutes == 75  # 45 + 30 unplanned
    assert m.estimated_actual_minutes == 30

    # Credited towards plan: min(45, 60) + min(30, 30) = 75
    # Execution rate: 75 / 195 * 100 = 38.5%
    assert m.plan_execution_rate == round(75 / 195 * 100, 1)

    # Coverage rate: both completed planned tasks have actual/estimated data -> 100%
    assert m.data_coverage_rate == 100.0


def test_category_allocation(db):
    create_task(TaskCreate(title="Coding", category="Startup development", estimated_minutes=120, start_date="2026-12-01", preferred_time="10:00"), db_path=db)
    generate_occurrences(date(2026, 12, 1), date(2026, 12, 1), db_path=db)

    conn = get_connection(db)
    occ = conn.execute("SELECT id FROM task_occurrences").fetchone()
    conn.close()
    complete_occurrence(occ["id"], actual_minutes=120, db_path=db)

    report = generate_analytics_report("day", anchor_date=date(2026, 12, 1), db_path=db)
    cats = report.categories
    assert len(cats) == 1
    assert cats[0].category == "Startup development"
    assert cats[0].actual_minutes == 120
    assert cats[0].percentage_of_recorded == 100.0


def test_goal_progress_tracking(db):
    conn = get_connection(db)
    conn.execute(
        "INSERT INTO goals (id, title, category, priority, target_minutes_per_week) VALUES (1, 'Launch startup', 'Startup', 'high', 300)"
    )
    conn.commit()
    conn.close()

    create_task(TaskCreate(title="MVP features", category="Startup", estimated_minutes=150, start_date="2026-12-01", preferred_time="10:00", goal_id=1), db_path=db)
    generate_occurrences(date(2026, 12, 1), date(2026, 12, 1), db_path=db)

    conn = get_connection(db)
    occ = conn.execute("SELECT id FROM task_occurrences").fetchone()
    conn.close()
    complete_occurrence(occ["id"], actual_minutes=180, db_path=db)

    report = generate_analytics_report("week", anchor_date=date(2026, 12, 1), db_path=db)
    assert len(report.goals) == 1
    g = report.goals[0]
    assert g.title == "Launch startup"
    assert g.target_minutes == 300
    assert g.actual_minutes == 180
    assert g.remaining_minutes == 120
    assert g.achievement_rate == 60.0


def test_wellbeing_analytics(db):
    save_reflection(DailyReflection(reflection_date="2026-12-01", mood=8, energy=7, notes="Great day"), db_path=db)
    save_reflection(DailyReflection(reflection_date="2026-12-02", mood=6, energy=5, notes="Tired"), db_path=db)
    save_daily_checklist(date(2026, 12, 1), {1: True, 2: False}, db_path=db)

    report = generate_analytics_report("week", anchor_date=date(2026, 12, 1), db_path=db)
    wb = report.wellbeing
    assert wb.average_mood == 7.0
    assert wb.average_energy == 6.0
    assert wb.reflection_days_count == 2
    assert len(wb.checklist_matrix) > 0


def test_overlapping_activities_detection(db):
    create_task(TaskCreate(title="Meeting A", category="Work", estimated_minutes=60, start_date="2026-12-01", preferred_time="10:00"), db_path=db)
    create_task(TaskCreate(title="Meeting B", category="Work", estimated_minutes=60, start_date="2026-12-01", preferred_time="10:30"), db_path=db)
    generate_occurrences(date(2026, 12, 1), date(2026, 12, 1), db_path=db)

    overlaps = detect_overlapping_activities("2026-12-01", db_path=db)
    assert len(overlaps) == 1
    assert overlaps[0]["overlap_minutes"] == 30


def test_year_heatmap_data(db):
    create_task(TaskCreate(title="Coding", category="Learning", estimated_minutes=60, start_date="2026-05-15", preferred_time="10:00"), db_path=db)
    generate_occurrences(date(2026, 5, 15), date(2026, 5, 15), db_path=db)

    conn = get_connection(db)
    occ = conn.execute("SELECT id FROM task_occurrences").fetchone()
    conn.close()
    complete_occurrence(occ["id"], actual_minutes=60, db_path=db)

    data = get_year_heatmap_data(2026, db_path=db)
    assert data["daily_minutes"]["2026-05-15"] == 60
    assert data["monthly_hours"][5] == 1.0


class TestPersonalAnalyticsUI:
    @pytest.fixture
    def app(self, db, monkeypatch):
        from streamlit.delta_generator_singletons import get_dg_singleton_instance
        from streamlit.testing.v1 import AppTest

        monkeypatch.setattr(get_dg_singleton_instance().main_dg, "_form_data", None)
        monkeypatch.setenv("TEMPO_DB_PATH", str(db))
        at = AppTest.from_file("../app/main.py", default_timeout=60)
        at.run()
        at.sidebar.radio[0].set_value("📊 Personal Analytics").run()
        return at

    def test_personal_analytics_page_renders(self, app):
        assert not app.exception
        headers = [h.value for h in app.header]
        assert "Personal Analytics" in headers

    def test_period_switch_renders_without_exception(self, app):
        # Switch to Month
        month_btn = next((b for b in app.button if b.label == "Month"), None)
        if month_btn:
            month_btn.click().run()
            assert not app.exception

        # Switch to Year
        year_btn = next((b for b in app.button if b.label == "Year"), None)
        if year_btn:
            year_btn.click().run()
            assert not app.exception
            assert any("Your Year in Time" in s.value for s in app.subheader)

