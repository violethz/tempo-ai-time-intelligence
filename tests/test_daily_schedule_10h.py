"""Tests for Prompt 16 / Step 10H: Daily Schedule UI refinements.

- Flexible activities no longer carry a redundant "Flexible Activity" label.
- Current-time (NOW) highlight: timezone resolution, status independence,
  all interval types, cross-midnight, and single-item priority.
- Unallocated time covers the whole waking window.
- Slot conflict detection for the Add Task dialog.
- Add Task dialog (header button and "+" on Unallocated Time).
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from app.database import get_connection, initialize_database
from app.models import AvailabilityWindow, PlanningPreferences, TaskCreate
from app.profiles import get_preferences, save_availability_windows, save_preferences
from app.recurrence import existing_timed_items_on, generate_occurrences, get_occurrences
from app.tasks import create_task, list_tasks
from app.timeline import (
    find_current_item_index,
    find_slot_conflicts,
    get_daily_schedule_view_items,
    is_current_activity,
    now_in_timezone,
    resolve_timezone,
)

DAY = date(2026, 12, 7)  # Monday


@pytest.fixture
def db(tmp_path):
    path = tmp_path / "ui10h.db"
    initialize_database(path)
    return path


def at(hh, mm, day=DAY, tz="Asia/Seoul"):
    return datetime(day.year, day.month, day.day, hh, mm, tzinfo=ZoneInfo(tz))


def items_for(db, day=DAY):
    generate_occurrences(day, day, db_path=db)
    occs = [dict(o) for o in get_occurrences(day, db_path=db)]
    return get_daily_schedule_view_items(day, occs, db_path=db)


def add(db, title, start, minutes, **kw):
    return create_task(TaskCreate(title=title, preferred_time=start, estimated_minutes=minutes,
                                  start_date=kw.pop("start_date", DAY.isoformat()), **kw), db_path=db)


def blocks(items, kind):
    return [it["time_str"] for it in items if it["type"] == kind]


# ---------------------------------------------------------------------------
# 1. Redundant labels
# ---------------------------------------------------------------------------


class TestLabels:
    def test_flexible_subtitle_is_duration_only(self, db):
        add(db, "Write", "09:00", 60)
        item = next(it for it in items_for(db) if it.get("title") == "Write")
        assert item["subtitle"] == "60 min"
        assert item["bar_color"] == "#3b82f6"

    def test_fixed_label_kept(self, db):
        add(db, "Class", "09:00", 60, is_fixed=True)
        item = next(it for it in items_for(db) if it.get("title") == "Class")
        assert "Fixed Activity" in item["subtitle"]


# ---------------------------------------------------------------------------
# 2. Current-time highlight
# ---------------------------------------------------------------------------


class TestTimezone:
    @pytest.mark.parametrize("value,expected", [
        ("Asia/Seoul", "Asia/Seoul"),
        ("Korea Time  - Seoul", "Asia/Seoul"),           # legacy free-text value (root cause)
        ("Pacific Time - Los Angeles", "America/Los_Angeles"),
        ("new york", "America/New_York"),
        ("UTC", "UTC"),
    ])
    def test_resolves_iana_and_free_text(self, value, expected):
        assert str(resolve_timezone(value)) == expected

    @pytest.mark.parametrize("value", [None, "", "Nowhere Land"])
    def test_unknown_falls_back_to_local_time_not_utc(self, value):
        local_offset = datetime.now().astimezone().utcoffset()
        assert datetime.now(resolve_timezone(value)).utcoffset() == local_offset

    def test_now_in_timezone(self):
        now = now_in_timezone("Asia/Seoul")
        assert now.utcoffset() == timedelta(hours=9)


class TestCurrentHighlight:
    def item(self, kind, start, end, **kw):
        return {"type": kind, "start_m": start, "end_m": end, **kw}

    @pytest.mark.parametrize("kind", ["activity", "fixed", "break", "routine_meal", "routine_personal",
                                      "routine_custom", "buffer", "unallocated"])
    def test_all_interval_types_eligible(self, kind):
        assert is_current_activity(self.item(kind, 600, 660), DAY, at(10, 30))

    @pytest.mark.parametrize("status", ["pending", "completed", "skipped"])
    def test_independent_of_status(self, status):
        assert is_current_activity(self.item("activity", 600, 660, status=status), DAY, at(10, 0))

    def test_markers_never_highlighted(self):
        assert not is_current_activity(self.item("routine_marker", 600, 600), DAY, at(10, 0))

    def test_only_today(self):
        it = self.item("activity", 600, 660)
        assert not is_current_activity(it, DAY + timedelta(days=1), at(10, 0))
        assert not is_current_activity(it, DAY - timedelta(days=1), at(10, 0))

    def test_cross_midnight_interval(self):
        late = self.item("activity", 23 * 60 + 30, 30)  # 23:30–00:30
        assert is_current_activity(late, DAY, at(23, 45))
        assert not is_current_activity(late, DAY, at(23, 0))

    def test_activity_wins_over_routine_and_free_time(self):
        items = [
            self.item("unallocated", 540, 720),
            self.item("routine_meal", 600, 660),
            self.item("activity", 610, 640, status="completed"),
        ]
        assert find_current_item_index(items, DAY, at(10, 20)) == 2
        assert find_current_item_index(items, DAY, at(10, 50)) == 1
        assert find_current_item_index(items, DAY, at(11, 30)) == 0
        assert find_current_item_index(items, DAY, at(12, 30)) is None
        assert find_current_item_index(items, DAY + timedelta(days=1), at(10, 20)) is None

    def test_timezone_changes_which_item_is_now(self, db):
        add(db, "Morning", "09:00", 60)
        items = items_for(db)
        utc_now = datetime(2026, 12, 7, 0, 30, tzinfo=ZoneInfo("UTC"))  # 09:30 in Seoul
        seoul = find_current_item_index(items, DAY, utc_now.astimezone(ZoneInfo("Asia/Seoul")))
        assert items[seoul]["title"] == "Morning"
        assert find_current_item_index(items, DAY, utc_now) is None  # 00:30 UTC: before waking

    def test_every_waking_minute_has_a_highlight(self, db):
        """With no overlaps, some row is NOW at every minute between wake-up and bedtime."""
        add(db, "Write", "09:00", 60)
        add(db, "Gym", "17:00", 45, is_fixed=True)
        items = items_for(db)
        for minute in range(7 * 60, 23 * 60):
            now = at(minute // 60, minute % 60)
            assert find_current_item_index(items, DAY, now) is not None, f"no highlight at {now:%H:%M}"
        assert find_current_item_index(items, DAY, at(6, 59)) is None
        assert find_current_item_index(items, DAY, at(23, 0)) is None


# ---------------------------------------------------------------------------
# 3. Unallocated time coverage
# ---------------------------------------------------------------------------


class TestUnallocatedCoverage:
    def test_free_day_between_routines(self, db):
        # Defaults: wake 07:00, lunch 12:00–13:00, dinner 19:00–20:00, bed 23:00
        assert blocks(items_for(db), "unallocated") == ["07:00–12:00", "13:00–19:00", "20:00–23:00"]
        assert blocks(items_for(db), "buffer") == []

    def test_leading_and_trailing_gaps(self, db):
        add(db, "Write", "09:00", 60)
        add(db, "Read", "21:00", 60)
        items = items_for(db)
        assert blocks(items, "unallocated") == [
            "07:00–09:00", "10:10–12:00", "13:00–19:00", "20:00–21:00", "22:10–23:00",
        ]
        assert blocks(items, "buffer") == ["10:00–10:10", "22:00–22:10"]

    def test_no_free_time_outside_waking_hours(self, db):
        add(db, "Early", "05:00", 30)
        items = items_for(db)
        assert all(it["start_m"] >= 7 * 60 for it in items if it["type"] in ("unallocated", "buffer"))
        assert all(it["end_m"] <= 23 * 60 for it in items if it["type"] in ("unallocated", "buffer"))

    def test_overlapping_activities_leave_no_free_time_inside(self, db):
        add(db, "Long", "09:00", 180)   # 09:00–12:00
        add(db, "Short", "09:30", 30)   # contained
        free = blocks(items_for(db), "unallocated")
        assert "10:00–12:00" not in free and "10:10–12:00" not in free

    def test_unavailable_window_is_not_free(self, db):
        save_availability_windows([AvailabilityWindow(weekday=DAY.weekday(), start_time="14:00",
                                                      end_time="16:00", is_available=False)], db_path=db)
        assert blocks(items_for(db), "unallocated") == ["07:00–12:00", "13:00–14:00", "16:00–19:00", "20:00–23:00"]


# ---------------------------------------------------------------------------
# 4. Slot conflicts for the Add Task dialog
# ---------------------------------------------------------------------------


class TestSlotConflicts:
    def test_free_slot(self, db):
        assert find_slot_conflicts(DAY, "14:00", 60, db_path=db) == []

    def test_existing_task(self, db):
        add(db, "Dentist", "14:30", 30, is_fixed=True)
        (msg,) = find_slot_conflicts(DAY, "14:00", 60, db_path=db)
        assert "Dentist" in msg and "14:30–15:00" in msg

    def test_back_to_back_is_fine(self, db):
        add(db, "Dentist", "15:00", 30)
        assert find_slot_conflicts(DAY, "14:00", 60, db_path=db) == []

    def test_recurring_task_not_generated_yet(self, db):
        create_task(TaskCreate(title="Standup", task_type="recurring", recurrence_rule="weekdays",
                               preferred_time="09:00", estimated_minutes=15, start_date="2026-12-01"), db_path=db)
        assert any("Standup" in c for c in find_slot_conflicts(DAY, "09:10", 30, db_path=db))
        assert find_slot_conflicts(DAY + timedelta(days=5), "09:10", 30, db_path=db) == []  # Saturday

    def test_skipped_occurrences_ignored(self, db):
        from app.history import skip_occurrence
        add(db, "Maybe", "14:00", 60)
        occ = items_for(db)
        skip_occurrence(next(o["occurrence"]["id"] for o in occ if o.get("title") == "Maybe"), db_path=db)
        assert find_slot_conflicts(DAY, "14:00", 60, db_path=db) == []

    def test_routine_and_waking_hours(self, db):
        assert any("Lunch" in c for c in find_slot_conflicts(DAY, "11:30", 60, db_path=db))
        assert any("waking hours" in c for c in find_slot_conflicts(DAY, "22:30", 60, db_path=db))
        assert any("waking hours" in c for c in find_slot_conflicts(DAY, "06:00", 30, db_path=db))

    def test_check_is_read_only(self, db):
        create_task(TaskCreate(title="Daily", task_type="recurring", recurrence_rule="daily",
                               preferred_time="09:00", estimated_minutes=15, start_date="2026-12-01"), db_path=db)
        existing_timed_items_on(DAY, db_path=db)
        find_slot_conflicts(DAY, "09:00", 30, db_path=db)
        conn = get_connection(db)
        assert conn.execute("SELECT COUNT(*) FROM task_occurrences").fetchone()[0] == 0
        conn.close()


# ---------------------------------------------------------------------------
# 5. Streamlit UI: Add Task dialog entry points and NOW highlight
# ---------------------------------------------------------------------------


class TestDailyScheduleUI:
    @pytest.fixture
    def app(self, db, monkeypatch):
        from streamlit.delta_generator_singletons import get_dg_singleton_instance
        from streamlit.testing.v1 import AppTest

        monkeypatch.setattr(get_dg_singleton_instance().main_dg, "_form_data", None)
        monkeypatch.setenv("TEMPO_DB_PATH", str(db))
        test_app = AppTest.from_file("../app/main.py", default_timeout=60)
        test_app.session_state["selected_date"] = DAY
        return test_app

    def test_header_buttons_and_no_bottom_form(self, app):
        app.run()
        assert not app.exception
        labels = [b.label for b in app.button]
        assert "Add a new task" in labels and "Log unplanned activity" in labels
        assert "Add a new task" not in [s.value for s in app.subheader]
        assert not any("Flexible Activity" in m.value for m in app.markdown)

    def test_header_button_opens_dialog_for_selected_date(self, app):
        app.run()
        app.button(key="ds_add_task").click().run()
        assert not app.exception
        assert app.date_input(key="atd_due_date").value == DAY
        assert app.checkbox(key="atd_has_time").value is False
        assert app.number_input(key="atd_duration").value == 30

    def test_plus_on_unallocated_opens_prefilled_dialog(self, app, db):
        add(db, "Dentist", "15:00", 30, is_fixed=True)
        app.run()
        # 13:00–15:00 is free between Lunch and the Dentist
        app.button(key=f"ds_quick_add_{13 * 60}").click().run()
        assert not app.exception
        assert app.date_input(key="atd_due_date").value == DAY
        assert app.checkbox(key="atd_has_time").value is True
        assert app.time_input(key="atd_time").value.strftime("%H:%M") == "13:00"
        assert app.number_input(key="atd_duration").value == 120
        assert not app.warning


    def test_now_highlight_rendered(self, app, db, monkeypatch):
        import app.timeline as timeline_module

        add(db, "Write", "09:00", 60, )
        monkeypatch.setattr(timeline_module, "now_in_timezone", lambda tz: at(9, 30))
        app.run()
        assert not app.exception
        now_rows = [m.value for m in app.markdown if "● NOW" in m.value]
        assert len(now_rows) == 1 and "09:00–10:00" in now_rows[0]

    def test_no_highlight_on_other_days(self, app, monkeypatch):
        import app.timeline as timeline_module

        monkeypatch.setattr(timeline_module, "now_in_timezone", lambda tz: at(9, 30, day=DAY + timedelta(days=1)))
        app.run()
        assert not any("● NOW" in m.value for m in app.markdown)


def _form_script(target_date, start_time, duration):
    from app.add_task_form import render_add_task_form

    render_add_task_form(target_date, start_time, duration)


class TestAddTaskForm:
    """The dialog body, run directly (AppTest reruns the whole script, which
    would close a real dialog after the first interaction)."""

    @pytest.fixture
    def form(self, db, monkeypatch):
        from streamlit.testing.v1 import AppTest

        monkeypatch.setenv("TEMPO_DB_PATH", str(db))

        def make(start_time=None, duration=None):
            return AppTest.from_function(
                _form_script, args=(DAY, start_time, duration), default_timeout=30,
            ).run()

        return make

    def test_creates_one_time_task(self, form, db):
        at_ = form()
        at_.text_input(key="atd_title").set_value("Plan the week")
        at_.selectbox(key="atd_priority").set_value("high")
        at_.button(key="atd_submit").click().run()
        assert not at_.exception
        (task,) = list_tasks(db_path=db)
        assert (task.title, task.priority, task.start_date, task.estimated_minutes, task.preferred_time) == (
            "Plan the week", "high", DAY.isoformat(), 30, None,
        )
        assert at_.session_state["task_created"] == "Task created for Monday, December 07, 2026."
        assert [o["title"] for o in (dict(r) for r in get_occurrences(DAY, db_path=db))] == ["Plan the week"]

    def test_empty_title_is_rejected(self, form, db):
        at_ = form()
        at_.button(key="atd_submit").click().run()
        assert "Please enter a task title." in [e.value for e in at_.error]
        assert list_tasks(db_path=db) == []

    def test_validation_errors_are_shown(self, form, db):
        at_ = form()
        at_.checkbox(key="atd_has_window").check().run()
        at_.time_input(key="atd_earliest").set_value(datetime.strptime("18:00", "%H:%M").time())
        at_.time_input(key="atd_latest").set_value(datetime.strptime("09:00", "%H:%M").time())
        at_.text_input(key="atd_title").set_value("Bad window")
        at_.button(key="atd_submit").click().run()
        assert any("Earliest start time cannot be later" in e.value for e in at_.error)
        assert list_tasks(db_path=db) == []

    def test_prefilled_slot_warns_and_can_be_adjusted(self, form, db):
        add(db, "Dentist", "15:00", 30, is_fixed=True)
        at_ = form("13:00", 120)
        assert not at_.warning
        at_.number_input(key="atd_duration").set_value(150).run()  # now runs into the Dentist
        assert any("Dentist" in w.value and "Mon, Dec 07" in w.value for w in at_.warning)

        at_.text_input(key="atd_title").set_value("Deep work")
        at_.button(key="atd_submit").click().run()  # a warning never blocks creation
        assert not at_.exception
        created = next(t for t in list_tasks(db_path=db) if t.title == "Deep work")
        assert (created.preferred_time, created.estimated_minutes, created.start_date) == ("13:00", 150, DAY.isoformat())

    def test_recurring_warning_checks_first_matching_day(self, form, db):
        add(db, "Saturday class", "10:00", 60, start_date=(DAY + timedelta(days=5)).isoformat())
        at_ = form("10:00", 30)
        at_.radio(key="atd_type").set_value("recurring").run()
        at_.selectbox(key="atd_recurrence").set_value("weekly").run()
        at_.selectbox(key="atd_weekday").set_value(5).run()  # Saturday
        assert any("Saturday class" in w.value and "Sat, Dec 12" in w.value for w in at_.warning)
