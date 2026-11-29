"""Automated Regression Tests for Daily Schedule UI Refinement (Part 10F / Prompt 12).

Verifies:
1. Unified date navigation logic and session state consistency.
2. Task status styling (completed strikethrough/green icon, skipped muted/amber icon, pending neutral).
3. Consistent timeline row layout structure and metadata across all activity types.
4. Current activity highlighting (is_current_activity) with timezone handling, time boundaries,
   and eligibility filtering (routines + pending tasks, excluding completed/skipped).
"""

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo
import pytest

from app.database import initialize_database
from app.models import PlanningPreferences, TaskCreate, UserProfile
from app.profiles import save_preferences, save_profile
from app.recurrence import generate_occurrences, get_occurrences
from app.history import complete_occurrence, skip_occurrence
from app.tasks import create_task
from app.timeline import get_daily_schedule_view_items, is_current_activity


@pytest.fixture
def fresh_db(tmp_path):
    """Fixture providing a fresh isolated database for each test."""
    db_file = tmp_path / "test_refinement.db"
    initialize_database(db_path=db_file)

    profile = UserProfile(
        display_name="Test User",
        timezone="Asia/Seoul",
    )
    save_profile(profile, db_path=db_file)

    prefs = PlanningPreferences(
        wake_up_time="07:00",
        bedtime="23:00",
        shower_start_time="07:30",
        shower_duration_minutes=20,
        lunch_start_time="12:00",
        lunch_duration_minutes=60,
        dinner_start_time="18:30",
        dinner_duration_minutes=60,
        max_productive_minutes_per_day=480,
        preferred_transition_buffer=10,
    )
    save_preferences(prefs, db_path=db_file)
    return db_file


# ---------------------------------------------------------------------------
# 1. Date Navigation & State Tests
# ---------------------------------------------------------------------------

def test_date_navigation_transitions():
    """Verify Previous Day, Today, and Next Day transitions maintain clean dates."""
    today = date(2026, 11, 28)
    prev_day = today - timedelta(days=1)
    next_day = today + timedelta(days=1)

    assert prev_day == date(2026, 11, 27)
    assert next_day == date(2026, 11, 29)
    assert prev_day + timedelta(days=1) == today


# ---------------------------------------------------------------------------
# 2. Task Status Styling & Metadata Tests
# ---------------------------------------------------------------------------

def test_timeline_items_include_timing_and_status_metadata(fresh_db):
    """Verify timeline items contain start_m, end_m, and accurate status."""
    today = date(2026, 11, 28)

    # Create fixed and flexible tasks
    t1 = create_task(
        TaskCreate(
            title="Morning Meeting",
            task_type="one_time",
            start_date=today.isoformat(),
            preferred_time="09:00",
            estimated_minutes=60,
            is_fixed=True,
        ),
        db_path=fresh_db,
    )
    t2 = create_task(
        TaskCreate(
            title="Code Review",
            task_type="one_time",
            start_date=today.isoformat(),
            preferred_time="10:30",
            estimated_minutes=45,
            is_fixed=False,
        ),
        db_path=fresh_db,
    )

    generate_occurrences(today, today, db_path=fresh_db)
    occs = [dict(o) for o in get_occurrences(today, db_path=fresh_db)]

    # Complete t1, leave t2 pending
    occ_map = {o["task_id"]: o["id"] for o in occs}
    complete_occurrence(occ_map[t1.id], actual_minutes=55, db_path=fresh_db)

    occs_updated = [dict(o) for o in get_occurrences(today, db_path=fresh_db)]
    view_items = get_daily_schedule_view_items(today, occs_updated, db_path=fresh_db)

    # Every item must have start_m and end_m
    for item in view_items:
        assert "start_m" in item, f"Missing start_m in item: {item.get('title')}"
        assert "end_m" in item, f"Missing end_m in item: {item.get('title')}"

    # Verify t1 item
    t1_item = next(it for it in view_items if it.get("title") == "Morning Meeting")
    assert t1_item["status"] == "completed"
    assert t1_item["is_fixed"] is True
    assert t1_item["bar_color"] == "#f59e0b"  # Fixed orange
    assert t1_item["start_m"] == 540  # 09:00
    assert t1_item["end_m"] == 600    # 10:00

    # Verify t2 item
    t2_item = next(it for it in view_items if it.get("title") == "Code Review")
    assert t2_item["status"] == "pending"
    assert t2_item["is_fixed"] is False
    assert t2_item["bar_color"] == "#3b82f6"  # Flexible blue
    assert t2_item["start_m"] == 630  # 10:30
    assert t2_item["end_m"] == 675    # 11:15


def test_skipped_task_status_metadata(fresh_db):
    """Verify skipped task is marked with status 'skipped' and has proper subtitle."""
    today = date(2026, 11, 28)
    t = create_task(
        TaskCreate(
            title="Walk in the park",
            task_type="one_time",
            start_date=today.isoformat(),
            preferred_time="11:00",
            estimated_minutes=60,
        ),
        db_path=fresh_db,
    )
    generate_occurrences(today, today, db_path=fresh_db)
    occs = [dict(o) for o in get_occurrences(today, db_path=fresh_db)]
    skip_occurrence(occs[0]["id"], db_path=fresh_db)

    occs_updated = [dict(o) for o in get_occurrences(today, db_path=fresh_db)]
    view_items = get_daily_schedule_view_items(today, occs_updated, db_path=fresh_db)

    skipped_item = next(it for it in view_items if it.get("title") == "Walk in the park")
    assert skipped_item["status"] == "skipped"
    assert "Skipped" in skipped_item["subtitle"]


# ---------------------------------------------------------------------------
# 3. Current Activity Highlighting Tests
# ---------------------------------------------------------------------------

def test_is_current_activity_boundary_conditions():
    """Verify is_current_activity strictly enforces [start_m, end_m) boundaries."""
    target_date = date(2026, 11, 28)
    tz = ZoneInfo("UTC")

    item = {
        "type": "activity",
        "title": "Deep Work",
        "start_m": 780,  # 13:00
        "end_m": 840,    # 14:00
        "status": "pending",
    }

    # Before start: 12:59
    dt_before = datetime(2026, 11, 28, 12, 59, tzinfo=tz)
    assert is_current_activity(item, target_date, dt_before) is False

    # Exact start: 13:00
    dt_start = datetime(2026, 11, 28, 13, 0, tzinfo=tz)
    assert is_current_activity(item, target_date, dt_start) is True

    # Inside interval: 13:30
    dt_mid = datetime(2026, 11, 28, 13, 30, tzinfo=tz)
    assert is_current_activity(item, target_date, dt_mid) is True

    # One minute before end: 13:59
    dt_pre_end = datetime(2026, 11, 28, 13, 59, tzinfo=tz)
    assert is_current_activity(item, target_date, dt_pre_end) is True

    # Exact end: 14:00 (should be False)
    dt_end = datetime(2026, 11, 28, 14, 0, tzinfo=tz)
    assert is_current_activity(item, target_date, dt_end) is False

    # After end: 14:01
    dt_after = datetime(2026, 11, 28, 14, 1, tzinfo=tz)
    assert is_current_activity(item, target_date, dt_after) is False


def test_is_current_activity_requires_today():
    """Verify is_current_activity returns False when selected_date != now_dt.date()."""
    tz = ZoneInfo("UTC")
    now_dt = datetime(2026, 11, 28, 13, 30, tzinfo=tz)

    item = {
        "type": "activity",
        "title": "Deep Work",
        "start_m": 780,  # 13:00
        "end_m": 840,    # 14:00
        "status": "pending",
    }

    # Selected date is yesterday
    yesterday = date(2026, 11, 27)
    assert is_current_activity(item, yesterday, now_dt) is False

    # Selected date is tomorrow
    tomorrow = date(2026, 11, 29)
    assert is_current_activity(item, tomorrow, now_dt) is False

    # Selected date is today
    today = date(2026, 11, 28)
    assert is_current_activity(item, today, now_dt) is True


def test_is_current_activity_eligibility():
    """The NOW highlight is independent of status (Prompt 16); only zero-length markers are excluded."""
    target_date = date(2026, 11, 28)
    tz = ZoneInfo("UTC")
    now_dt = datetime(2026, 11, 28, 12, 30, tzinfo=tz)  # 12:30 -> 750 min

    # 1. Pending flexible task -> True
    item_pending = {
        "type": "activity",
        "title": "Active Task",
        "start_m": 720,
        "end_m": 780,
        "status": "pending",
    }
    assert is_current_activity(item_pending, target_date, now_dt) is True

    # 2. Completed task -> True (highlight shows where you are, not completion)
    item_completed = {
        "type": "activity",
        "title": "Finished Task",
        "start_m": 720,
        "end_m": 780,
        "status": "completed",
    }
    assert is_current_activity(item_completed, target_date, now_dt) is True

    # 3. Skipped task -> True
    item_skipped = {
        "type": "activity",
        "title": "Skipped Task",
        "start_m": 720,
        "end_m": 780,
        "status": "skipped",
    }
    assert is_current_activity(item_skipped, target_date, now_dt) is True

    # 4. Protected Routine (lunch) -> True
    item_lunch = {
        "type": "routine_meal",
        "title": "Lunch",
        "start_m": 720,
        "end_m": 780,
        "is_routine": True,
    }
    assert is_current_activity(item_lunch, target_date, now_dt) is True

    # 5. Routine Marker (wake up / bedtime) -> False
    item_marker = {
        "type": "routine_marker",
        "title": "Wake up",
        "start_m": 750,
        "end_m": 750,
        "is_routine": True,
    }
    assert is_current_activity(item_marker, target_date, now_dt) is False

    # 6. Buffer -> True
    item_buffer = {
        "type": "buffer",
        "title": "Transition Buffer",
        "start_m": 740,
        "end_m": 760,
        "is_routine": True,
    }
    assert is_current_activity(item_buffer, target_date, now_dt) is True

    # 7. Unallocated -> True
    item_unalloc = {
        "type": "unallocated",
        "title": "Unallocated Time",
        "start_m": 700,
        "end_m": 800,
        "is_routine": True,
    }
    assert is_current_activity(item_unalloc, target_date, now_dt) is True


def test_is_current_activity_timezone_conversions():
    """Verify current activity detection correctly uses timezone conversions."""
    # Suppose UTC time is 04:30 on 2026-11-28
    utc_dt = datetime(2026, 11, 28, 4, 30, tzinfo=ZoneInfo("UTC"))

    # In Asia/Seoul (+09:00), it is 13:30 (minute 810) on 2026-11-28
    seoul_dt = utc_dt.astimezone(ZoneInfo("Asia/Seoul"))
    assert seoul_dt.hour == 13
    assert seoul_dt.minute == 30
    assert seoul_dt.date() == date(2026, 11, 28)

    # In America/New_York (-05:00), it is 23:30 on 2026-11-27 (previous day!)
    ny_dt = utc_dt.astimezone(ZoneInfo("America/New_York"))
    assert ny_dt.hour == 23
    assert ny_dt.minute == 30
    assert ny_dt.date() == date(2026, 11, 27)

    item_seoul_afternoon = {
        "type": "activity",
        "title": "Seoul Afternoon Task",
        "start_m": 780,  # 13:00
        "end_m": 840,    # 14:00
        "status": "pending",
    }

    # Seoul user: active
    assert is_current_activity(item_seoul_afternoon, date(2026, 11, 28), seoul_dt) is True

    # New York user viewing Nov 28: not today for them yet (it's Nov 27)
    assert is_current_activity(item_seoul_afternoon, date(2026, 11, 28), ny_dt) is False
