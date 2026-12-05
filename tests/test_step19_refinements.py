"""Tests for Step 19: Routine Overrides and Activity Categories / Productive Time."""

from datetime import date, timedelta
import pytest

from app.database import get_connection, initialize_database
from app.history import complete_occurrence, record_unplanned_activity
from app.models import (
    DEFAULT_NON_PRODUCTIVE_CATEGORIES,
    STANDARD_CATEGORIES,
    PlanningPreferences,
    TaskCreate,
    default_is_productive,
)
from app.optimizer import OptimizationConfig, optimize_daily_schedule
from app.profiles import get_preferences, save_preferences
from app.recurrence import generate_occurrences, get_occurrences
from app.tasks import create_task, get_task, update_task
from app.timeline import (
    compute_day_time_accounting,
    compute_integrated_daily_timeline,
    delete_daily_routine_override,
    find_slot_conflicts,
    get_daily_routine_overrides,
    get_routine_and_preference_intervals,
    save_daily_routine_override,
    update_future_routine_preference,
)
from app.workload import build_planning_context


@pytest.fixture
def db(tmp_path):
    path = tmp_path / "step19_test.db"
    initialize_database(path)
    return path


# ===========================================================================
# 1. Daily Routine Overrides per Date
# ===========================================================================

def test_daily_routine_override_crud(db):
    target = date(2026, 12, 10)
    other = date(2026, 12, 11)

    # 1. Initial state: no overrides
    assert get_daily_routine_overrides(target, db_path=db) == {}

    # 2. Save override for Lunch: 13:00 to 14:00 (60 min)
    save_daily_routine_override(
        target,
        routine_type="lunch",
        routine_key="lunch",
        start_time="13:00",
        end_time="14:00",
        duration_minutes=60,
        db_path=db,
    )

    ovs = get_daily_routine_overrides(target, db_path=db)
    assert "lunch" in ovs
    assert ovs["lunch"]["start_time"] == "13:00"
    assert ovs["lunch"]["end_time"] == "14:00"

    # Other date remains unaffected
    assert get_daily_routine_overrides(other, db_path=db) == {}

    # 3. Delete override
    delete_daily_routine_override(target, "lunch", "lunch", db_path=db)
    assert get_daily_routine_overrides(target, db_path=db) == {}


def test_timeline_reflects_routine_override(db):
    target = date(2026, 12, 10)
    next_day = date(2026, 12, 11)

    # Default lunch is 12:00–13:00
    save_preferences(PlanningPreferences(lunch_start_time="12:00", lunch_duration_minutes=60), db_path=db)

    # Override target date lunch to 13:00–14:00
    save_daily_routine_override(
        target,
        routine_type="lunch",
        routine_key="lunch",
        start_time="13:00",
        end_time="14:00",
        duration_minutes=60,
        db_path=db,
    )

    tl_target = compute_integrated_daily_timeline(target, [], db_path=db)
    lunch_block = next((i for i in tl_target["combined_timeline"] if i.get("routine_key") == "lunch"), None)
    assert lunch_block is not None
    assert lunch_block["start_time"] == "13:00"
    assert lunch_block["end_time"] == "14:00"
    assert lunch_block["is_overridden"] is True
    assert lunch_block["default_time"] == "12:00–13:00"

    # Next day still has default 12:00–13:00 and is not overridden
    tl_next = compute_integrated_daily_timeline(next_day, [], db_path=db)
    lunch_next = next((i for i in tl_next["combined_timeline"] if i.get("routine_key") == "lunch"), None)
    assert lunch_next is not None
    assert lunch_next["start_time"] == "12:00"
    assert lunch_next["end_time"] == "13:00"
    assert lunch_next["is_overridden"] is False


def test_conflict_detection_uses_routine_override(db):
    target = date(2026, 12, 10)
    save_preferences(PlanningPreferences(lunch_start_time="12:00", lunch_duration_minutes=60), db_path=db)

    # Move lunch to 13:00–14:00 on target date
    save_daily_routine_override(
        target,
        routine_type="lunch",
        routine_key="lunch",
        start_time="13:00",
        end_time="14:00",
        duration_minutes=60,
        db_path=db,
    )

    # Slot at 12:00–13:00 now has NO lunch conflict on target date
    c_12 = find_slot_conflicts(target, "12:00", 60, db_path=db)
    assert not any("Lunch" in c for c in c_12)

    # Slot at 13:00–14:00 DOES have a conflict with overridden Lunch
    c_13 = find_slot_conflicts(target, "13:00", 60, db_path=db)
    assert any("Lunch" in c for c in c_13)


def test_update_future_routine_preference(db):
    save_preferences(PlanningPreferences(lunch_start_time="12:00", lunch_duration_minutes=60), db_path=db)

    # User applies changes to future dates
    update_future_routine_preference("lunch", "lunch", "12:30", "13:30", 60, db_path=db)

    prefs = get_preferences(db_path=db)
    assert prefs.lunch_start_time == "12:30"
    assert prefs.lunch_duration_minutes == 60


# ===========================================================================
# 2. Activity Categories & Productive Time
# ===========================================================================

def test_standard_categories_and_defaults():
    assert "Work & Career" in STANDARD_CATEGORIES
    assert "Learning" in STANDARD_CATEGORIES
    assert "Household Chores" in STANDARD_CATEGORIES
    assert "Health & Wellbeing" in STANDARD_CATEGORIES
    assert "Hobbies & Leisure" in STANDARD_CATEGORIES
    assert "Social & Family" in STANDARD_CATEGORIES
    assert "Personal Care" in STANDARD_CATEGORIES
    assert "Transportation" in STANDARD_CATEGORIES
    assert "Rest" in STANDARD_CATEGORIES

    # Non-productive defaults
    assert default_is_productive("Household Chores") is False
    assert default_is_productive("Personal Care") is False
    assert default_is_productive("Transportation") is False
    assert default_is_productive("Rest") is False

    # Productive defaults
    assert default_is_productive("Work & Career") is True
    assert default_is_productive("Learning") is True
    assert default_is_productive("Health & Wellbeing") is True
    assert default_is_productive("Hobbies & Leisure") is True
    assert default_is_productive("Social & Family") is True


def test_create_and_edit_task_with_is_productive(db):
    # 1. Chores with default non-productive
    t1 = create_task(TaskCreate(title="Laundry", category="Household Chores", estimated_minutes=45), db_path=db)
    assert t1.category == "Household Chores"
    assert default_is_productive(t1.category) is False

    # 2. Chores with user override to productive
    t2 = create_task(TaskCreate(title="Deep Cleaning", category="Household Chores", estimated_minutes=90, is_productive=True), db_path=db)
    assert t2.is_productive is True

    # 3. Work with user override to non-productive
    t3 = create_task(TaskCreate(title="Casual Reading", category="Work & Career", estimated_minutes=30, is_productive=False), db_path=db)
    assert t3.is_productive is False

    # 4. Edit task to change category and is_productive
    updated = update_task(t1.id, {"category": "Work & Career", "is_productive": True}, db_path=db)
    assert updated.category == "Work & Career"
    assert updated.is_productive is True


def test_optimizer_respects_non_productive_activities(db):
    target = date(2026, 12, 10)
    save_preferences(PlanningPreferences(wake_up_time="08:00", bedtime="20:00", max_productive_minutes_per_day=120), db_path=db)

    # Create 1 productive task (120 min) and 1 non-productive chore (60 min)
    t_work = create_task(TaskCreate(title="Project Report", category="Work & Career", estimated_minutes=120, start_date="2026-12-10", is_productive=True), db_path=db)
    t_chore = create_task(TaskCreate(title="Clean Room", category="Household Chores", estimated_minutes=60, start_date="2026-12-10", is_productive=False), db_path=db)

    generate_occurrences(target, target, db_path=db)

    context = build_planning_context(target, db_path=db)
    res = optimize_daily_schedule(context, OptimizationConfig())

    assert res.solver_status in ("OPTIMAL", "FEASIBLE")
    assert len(res.proposed_schedule) == 2

    # Check non-overlapping: both are scheduled and do not overlap
    p_work = next(p for p in res.proposed_schedule if p.task_id == t_work.id)
    p_chore = next(p for p in res.proposed_schedule if p.task_id == t_chore.id)

    sm_w = int(p_work.proposed_start_time[:2]) * 60 + int(p_work.proposed_start_time[3:5])
    em_w = int(p_work.proposed_end_time[:2]) * 60 + int(p_work.proposed_end_time[3:5])
    sm_c = int(p_chore.proposed_start_time[:2]) * 60 + int(p_chore.proposed_start_time[3:5])
    em_c = int(p_chore.proposed_end_time[:2]) * 60 + int(p_chore.proposed_end_time[3:5])

    assert em_w <= sm_c or em_c <= sm_w, "Work and Chore must not overlap!"


def test_unplanned_activity_with_category_and_productive_flag(db):
    target = "2026-12-10"
    occ_id = record_unplanned_activity(
        title="Unplanned Chores",
        target_date=target,
        duration_minutes=30,
        category="Household Chores",
        is_productive=False,
        db_path=db,
    )

    conn = get_connection(db)
    row = conn.execute(
        "SELECT t.category, t.is_productive FROM task_occurrences o JOIN tasks t ON o.task_id = t.id WHERE o.id = ?",
        (occ_id,),
    ).fetchone()
    conn.close()

    assert row["category"] == "Household Chores"
    assert row["is_productive"] == 0


def test_non_productive_tasks_do_not_show_completion_buttons_in_ui(db, monkeypatch):
    from streamlit.delta_generator_singletons import get_dg_singleton_instance
    from streamlit.testing.v1 import AppTest

    monkeypatch.setattr(get_dg_singleton_instance().main_dg, "_form_data", None)
    monkeypatch.setenv("TEMPO_DB_PATH", str(db))

    target = date(2026, 12, 10)
    # 1. Productive task: Coding
    t_prod = create_task(TaskCreate(title="Coding", category="Work & Career", estimated_minutes=60, start_date="2026-12-10", preferred_time="09:00", is_productive=True), db_path=db)
    # 2. Non-productive task: Subway
    t_nonprod = create_task(TaskCreate(title="Subway", category="Transportation", estimated_minutes=45, start_date="2026-12-10", preferred_time="10:30", is_productive=False), db_path=db)

    generate_occurrences(target, target, db_path=db)
    occs = get_occurrences(target, db_path=db)
    occ_prod = next(o for o in occs if o["task_id"] == t_prod.id)
    occ_nonprod = next(o for o in occs if o["task_id"] == t_nonprod.id)

    at = AppTest.from_file("../app/main.py", default_timeout=60)
    at.session_state["selected_date"] = target
    at.run()

    # Productive task has "Mark as complete" button: ds_pending_{occ_id} and quick complete / skip
    assert at.button(key=f"ds_pending_{occ_prod['id']}") is not None
    assert at.button(key=f"pop_comp_det_{occ_prod['id']}") is not None
    assert at.button(key=f"pop_comp_{occ_prod['id']}") is not None
    assert at.button(key=f"pop_skip_{occ_prod['id']}") is not None

    # Non-productive task does NOT have completion or skip buttons
    all_btn_keys = {b.key for b in at.button if b.key}
    assert f"ds_pending_{occ_nonprod['id']}" not in all_btn_keys
    assert f"pop_comp_det_{occ_nonprod['id']}" not in all_btn_keys
    assert f"pop_comp_{occ_nonprod['id']}" not in all_btn_keys
    assert f"pop_skip_{occ_nonprod['id']}" not in all_btn_keys

    # But non-productive task DOES have Edit, Reschedule, Delete
    assert f"pop_edit_{occ_nonprod['id']}" in all_btn_keys
    assert f"pop_resched_{occ_nonprod['id']}" in all_btn_keys
    assert f"pop_del_{occ_nonprod['id']}" in all_btn_keys

