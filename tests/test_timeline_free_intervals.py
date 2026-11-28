"""Regression tests for timeline free interval calculation and virtual timeline blocks (Prompt 10).

Verifies:
1. Exact reproduction of the reported 2026-11-28 bug (Dinner overlapped by Transition Buffer and Unallocated Time).
2. Elimination of redundant transition buffers when routines or breaks already satisfy separation.
3. Correct placement of transition buffer and unallocated time exclusively within genuinely free intervals.
4. Exact duration matching between start/end times and displayed duration.
5. Handling of multiple routine blocks in activity gaps.
6. Handling of adjacent activities (zero gap, zero buffer).
7. Cross-midnight activity schedules.
8. Day time accounting 100% exact 1,440-minute balance without double-counting routine intervals.
"""

from datetime import date
import pytest

from app.database import initialize_database
from app.models import PlanningPreferences, TaskCreate
from app.profiles import save_preferences
from app.recurrence import get_occurrences
from app.tasks import create_task
from app.timeline import (
    compute_day_time_accounting,
    compute_integrated_daily_timeline,
    get_daily_schedule_view_items,
)


@pytest.fixture
def clean_db(tmp_path):
    db_file = tmp_path / "test_free_intervals.db"
    initialize_database(db_file)
    return db_file


class TestTimelineFreeIntervals:
    def test_reproduce_2026_11_28_reported_bug(self, clean_db):
        """Observed bug (2026-11-28):
        - 13:00–18:00: Develop the Tempo app
        - 18:00–19:00: Dinner
        - 18:00–18:10: Transition Buffer (BUG: overlapped Dinner)
        - 18:10–21:30: Unallocated Time (BUG: overlapped Dinner)
        - 21:30–22:30: Drum practice

        Fix requirement:
        - Dinner (18:00–19:00, 60m) is untouched.
        - No Transition Buffer overlaps Dinner.
        - Dinner satisfies separation, so 19:00–21:30 is Unallocated Time (150m).
        - No redundant transition buffer is added at 19:00.
        """
        target = date(2026, 11, 28)
        prefs = PlanningPreferences(
            wake_up_time="08:00",
            bedtime="23:00",
            dinner_start_time="18:00",
            dinner_duration_minutes=60,
            preferred_transition_buffer=10,
        )
        save_preferences(prefs, db_path=clean_db)

        # 1. Develop the Tempo app (13:00–18:00)
        create_task(
            TaskCreate(
                title="Develop the Tempo app",
                task_type="one_time",
                start_date=target.isoformat(),
                preferred_time="13:00",
                estimated_minutes=300,
            ),
            db_path=clean_db,
        )
        # 2. Drum practice (21:30–22:30)
        create_task(
            TaskCreate(
                title="Drum practice",
                task_type="one_time",
                start_date=target.isoformat(),
                preferred_time="21:30",
                estimated_minutes=60,
            ),
            db_path=clean_db,
        )

        occs = get_occurrences(target, db_path=clean_db)
        items = get_daily_schedule_view_items(target, occs, prefs=prefs, db_path=clean_db)

        # 1. Verify Dinner is present at 18:00–19:00 with 60 min duration
        dinner = next(it for it in items if it.get("title") == "Dinner")
        assert dinner["time_str"] == "18:00–19:00"
        assert dinner["duration_minutes"] == 60

        # 2. Verify NO Transition Buffer or Unallocated Time starts at 18:00
        assert not any(
            it.get("type") in ("buffer", "unallocated") and it.get("time_str", "").startswith("18:00")
            for it in items
        ), "Virtual block must not overlap Dinner at 18:00!"

        # 3. Verify Dinner already satisfied separation, so 19:00–21:30 is Unallocated Time (150m)
        unalloc = next(it for it in items if it.get("type") == "unallocated" and "19:00" in it.get("time_str", ""))
        assert unalloc["time_str"] == "19:00–21:30"
        assert unalloc["duration_minutes"] == 150
        assert unalloc["subtitle"] == "150 min"

        # 4. Verify no redundant buffer at 19:00
        assert not any(
            it.get("type") == "buffer" and "19:00" in it.get("time_str", "")
            for it in items
        ), "Redundant transition buffer must not be added after Dinner!"

        # 5. Integrated timeline check
        tl = compute_integrated_daily_timeline(target, occs, prefs=prefs, db_path=clean_db)
        for buf_s, buf_e in tl["allocated_buffers"]:
            # No buffer interval overlaps 18:00–19:00 (1080 to 1140)
            assert not (buf_s < 1140 and buf_e > 1080), f"Allocated buffer ({buf_s}, {buf_e}) overlaps Dinner!"

        # 6. Day time accounting 1,440-minute check
        accounting = compute_day_time_accounting(target, occs, prefs=prefs, db_path=clean_db)
        assert accounting["accounting_sum"] == 1440
        assert accounting["meal_minutes"] == 120  # Lunch (default 60) + Dinner (60)
        assert accounting["transition_buffer_minutes"] == 0  # No buffer between 18:00 and 21:30
        assert accounting["scheduled_flexible_minutes"] == 360  # 300 + 60

    def test_activity_with_gap_before_routine(self, clean_db):
        """When a task ends before dinner with a gap (e.g. 17:45 vs Dinner 18:00),
        the gap 17:45–18:00 receives a transition buffer (17:45–17:55) and unallocated time (17:55–18:00).
        After Dinner (18:00–19:00), 19:00–21:30 is unallocated time without redundant buffer.
        """
        target = date(2026, 11, 28)
        prefs = PlanningPreferences(
            wake_up_time="08:00",
            bedtime="23:00",
            dinner_start_time="18:00",
            dinner_duration_minutes=60,
            preferred_transition_buffer=10,
        )
        save_preferences(prefs, db_path=clean_db)

        # Task 13:00–17:45 (285 min)
        create_task(
            TaskCreate(
                title="Deep Work",
                task_type="one_time",
                start_date=target.isoformat(),
                preferred_time="13:00",
                estimated_minutes=285,
            ),
            db_path=clean_db,
        )
        # Task 21:30–22:30 (60 min)
        create_task(
            TaskCreate(
                title="Late Reading",
                task_type="one_time",
                start_date=target.isoformat(),
                preferred_time="21:30",
                estimated_minutes=60,
            ),
            db_path=clean_db,
        )

        occs = get_occurrences(target, db_path=clean_db)
        items = get_daily_schedule_view_items(target, occs, prefs=prefs, db_path=clean_db)

        # Transition buffer right after task Deep Work (17:45–17:55, 10 min)
        buf = next(it for it in items if it.get("type") == "buffer")
        assert buf["time_str"] == "17:45–17:55"
        assert buf["duration_minutes"] == 10

        # Remaining free time before Dinner (17:55–18:00, 5 min)
        unalloc_before = next(it for it in items if it.get("time_str") == "17:55–18:00")
        assert unalloc_before["duration_minutes"] == 5

        # Dinner is intact (18:00–19:00, 60 min)
        dinner = next(it for it in items if it.get("title") == "Dinner")
        assert dinner["time_str"] == "18:00–19:00"

        # After dinner is unallocated (19:00–21:30, 150 min)
        unalloc_after = next(it for it in items if it.get("time_str") == "19:00–21:30")
        assert unalloc_after["duration_minutes"] == 150

    def test_multiple_routine_blocks_in_gap(self, clean_db):
        """Between two activities, multiple routines (Lunch and Shower) occur.
        Every interval must be disjoint and displayed accurately without overlaps.
        """
        target = date(2026, 11, 28)
        prefs = PlanningPreferences(
            wake_up_time="08:00",
            bedtime="23:00",
            lunch_start_time="12:00",
            lunch_duration_minutes=60,
            shower_start_time="14:00",
            shower_duration_minutes=30,
            preferred_transition_buffer=10,
        )
        save_preferences(prefs, db_path=clean_db)

        # Task 1: 10:00–11:30 (90 min)
        create_task(
            TaskCreate(title="Morning Coding", task_type="one_time", start_date=target.isoformat(), preferred_time="10:00", estimated_minutes=90),
            db_path=clean_db,
        )
        # Task 2: 16:00–17:00 (60 min)
        create_task(
            TaskCreate(title="Afternoon Review", task_type="one_time", start_date=target.isoformat(), preferred_time="16:00", estimated_minutes=60),
            db_path=clean_db,
        )

        occs = get_occurrences(target, db_path=clean_db)
        items = get_daily_schedule_view_items(target, occs, prefs=prefs, db_path=clean_db)

        # 11:30–11:40: Transition Buffer (10m)
        buf1 = next(it for it in items if it.get("time_str") == "11:30–11:40")
        assert buf1["duration_minutes"] == 10

        # 11:40–12:00: Unallocated Time (20m)
        u1 = next(it for it in items if it.get("time_str") == "11:40–12:00")
        assert u1["duration_minutes"] == 20

        # 12:00–13:00: Lunch (60m)
        lunch = next(it for it in items if it.get("title") == "Lunch")
        assert lunch["time_str"] == "12:00–13:00"

        # 13:00–14:00: Unallocated Time (60m, no redundant buffer)
        u2 = next(it for it in items if it.get("time_str") == "13:00–14:00")
        assert u2["duration_minutes"] == 60

        # 14:00–14:30: Shower (30m)
        shower = next(it for it in items if "Shower" in it.get("title", ""))
        assert shower["time_str"] == "14:00–14:30"

        # 14:30–16:00: Unallocated Time (90m, no redundant buffer)
        u3 = next(it for it in items if it.get("time_str") == "14:30–16:00")
        assert u3["duration_minutes"] == 90

        # Accounting balance
        accounting = compute_day_time_accounting(target, occs, prefs=prefs, db_path=clean_db)
        assert accounting["accounting_sum"] == 1440
        assert accounting["meal_minutes"] == 120  # Lunch (60) + Dinner (default 60)
        assert accounting["shower_minutes"] == 30
        assert accounting["transition_buffer_minutes"] == 10

    def test_adjacent_activities_no_gap(self, clean_db):
        """When two activities are back-to-back (e.g. 10:00–11:00 and 11:00–12:00),
        no buffer or unallocated time should be generated between them.
        """
        target = date(2026, 11, 28)
        prefs = PlanningPreferences(
            wake_up_time="08:00",
            bedtime="23:00",
            preferred_transition_buffer=10,
        )
        save_preferences(prefs, db_path=clean_db)

        create_task(
            TaskCreate(title="Part 1", task_type="one_time", start_date=target.isoformat(), preferred_time="10:00", estimated_minutes=60),
            db_path=clean_db,
        )
        create_task(
            TaskCreate(title="Part 2", task_type="one_time", start_date=target.isoformat(), preferred_time="11:00", estimated_minutes=60),
            db_path=clean_db,
        )

        occs = get_occurrences(target, db_path=clean_db)
        items = get_daily_schedule_view_items(target, occs, prefs=prefs, db_path=clean_db)

        # Neither buffer nor unallocated time should exist between 10:00 and 12:00
        for it in items:
            if it.get("type") in ("buffer", "unallocated"):
                assert not ("11:00" in it.get("time_str", "")), f"Unexpected gap item at 11:00: {it}"

    def test_break_activity_satisfies_separation(self, clean_db):
        """When an explicit break activity exists between tasks, it satisfies separation,
        so no redundant transition buffer is added afterwards.
        """
        target = date(2026, 11, 28)
        prefs = PlanningPreferences(
            wake_up_time="08:00",
            bedtime="23:00",
            preferred_transition_buffer=10,
        )
        save_preferences(prefs, db_path=clean_db)

        # Task 10:00–11:00
        create_task(
            TaskCreate(title="Focus Sprint", task_type="one_time", start_date=target.isoformat(), preferred_time="10:00", estimated_minutes=60),
            db_path=clean_db,
        )
        # Break 11:00–11:20 (category="break", 20m)
        create_task(
            TaskCreate(title="Coffee Break", task_type="one_time", start_date=target.isoformat(), preferred_time="11:00", estimated_minutes=20, category="break"),
            db_path=clean_db,
        )
        # Task 11:30–12:00
        create_task(
            TaskCreate(title="Follow-up Call", task_type="one_time", start_date=target.isoformat(), preferred_time="11:30", estimated_minutes=30),
            db_path=clean_db,
        )

        occs = get_occurrences(target, db_path=clean_db)
        items = get_daily_schedule_view_items(target, occs, prefs=prefs, db_path=clean_db)

        # Between Focus Sprint (ends 11:00) and Coffee Break (starts 11:00): 0 gap
        # Between Coffee Break (ends 11:20) and Follow-up Call (starts 11:30): 10 min gap
        # Since Coffee Break is a break activity (20m >= 10m buffer), 11:20–11:30 is Unallocated Time, NOT Buffer!
        gap_item = next(it for it in items if it.get("time_str") == "11:20–11:30")
        assert gap_item["type"] == "unallocated"
        assert gap_item["duration_minutes"] == 10

    def test_cross_midnight_free_intervals(self, clean_db):
        """Cross-midnight activities and schedules must not produce negative durations or broken free intervals."""
        target = date(2026, 11, 28)
        prefs = PlanningPreferences(
            wake_up_time="07:00",
            bedtime="23:30",
            preferred_transition_buffer=10,
        )
        save_preferences(prefs, db_path=clean_db)

        # Cross-midnight activity: 23:00 to 01:00 (120m)
        t1 = create_task(
            TaskCreate(title="Late Night Shift", task_type="one_time", start_date=target.isoformat(), preferred_time="23:00", estimated_minutes=120),
            db_path=clean_db,
        )
        from app.database import get_connection
        conn = get_connection(clean_db)
        with conn:
            conn.execute("UPDATE task_occurrences SET end_time = '01:00' WHERE task_id = ?", (t1.id,))
        conn.close()

        # Follow-up activity in early morning: 02:00 to 03:00 (60m)
        create_task(
            TaskCreate(title="Early Inspection", task_type="one_time", start_date=target.isoformat(), preferred_time="02:00", estimated_minutes=60),
            db_path=clean_db,
        )

        occs = get_occurrences(target, db_path=clean_db)
        items = get_daily_schedule_view_items(target, occs, prefs=prefs, db_path=clean_db)

        late = next(it for it in items if it.get("title") == "Late Night Shift")
        assert late["duration_minutes"] == 120
        assert late["duration_minutes"] > 0

        # All items must have non-negative durations
        for it in items:
            dur = it.get("duration_minutes")
            if dur is not None:
                assert dur > 0, f"Duration must be positive, got {dur} for {it}"
