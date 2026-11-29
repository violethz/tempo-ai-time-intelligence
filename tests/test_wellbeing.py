"""Tests for Step 10F: Daily Reflection & Daily Wellbeing checklist."""

from __future__ import annotations

import sqlite3
from datetime import date

import pytest

from app.database import DEFAULT_WELLBEING_ITEMS, get_connection, initialize_database
from app.models import DailyReflection, TaskCreate
from app.scheduling import compute_daily_metrics
from app.tasks import create_task
from app.wellbeing import (
    add_wellbeing_item,
    delete_reflection,
    delete_wellbeing_item,
    get_daily_checklist,
    get_reflection,
    get_weekly_wellbeing_summary,
    get_wellbeing_daily_series,
    list_reflections,
    list_wellbeing_checks,
    list_wellbeing_items,
    save_daily_checklist,
    save_reflection,
    summarize_wellbeing,
    update_wellbeing_item,
)
from app.workload import build_planning_context

DAY = date(2026, 11, 25)  # a Wednesday


@pytest.fixture
def db(tmp_path):
    path = tmp_path / "wellbeing.db"
    initialize_database(path)
    return path


# ---------------------------------------------------------------------------
# Schema & migrations
# ---------------------------------------------------------------------------


class TestMigrations:
    def test_fresh_database_seeds_default_items(self, db):
        items = list_wellbeing_items(db_path=db)
        assert [i.label for i in items] == DEFAULT_WELLBEING_ITEMS
        assert all(i.is_active for i in items)

    def test_repeated_initialization_does_not_duplicate_items(self, db):
        for _ in range(3):
            initialize_database(db)
        assert len(list_wellbeing_items(include_inactive=True, db_path=db)) == len(DEFAULT_WELLBEING_ITEMS)

    def test_deleted_defaults_are_not_reseeded(self, db):
        for item in list_wellbeing_items(db_path=db):
            delete_wellbeing_item(item.id, db_path=db)
        initialize_database(db)
        assert list_wellbeing_items(include_inactive=True, db_path=db) == []

    def test_existing_database_gains_tables_and_keeps_data(self, tmp_path):
        old = tmp_path / "old.db"
        conn = sqlite3.connect(str(old))
        conn.executescript("""
            CREATE TABLE tasks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                priority TEXT NOT NULL DEFAULT 'medium',
                task_type TEXT NOT NULL DEFAULT 'one_time',
                recurrence_rule TEXT NOT NULL DEFAULT 'none',
                recurrence_weekday INTEGER,
                preferred_time TEXT,
                deadline TEXT,
                created_at TEXT NOT NULL DEFAULT '2026-11-10T12:00:00',
                is_active INTEGER NOT NULL DEFAULT 1
            );
            INSERT INTO tasks (title) VALUES ('Existing task');
        """)
        conn.commit()
        conn.close()

        initialize_database(old)
        initialize_database(old)

        conn = get_connection(old)
        tables = {r["name"] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        titles = [r["title"] for r in conn.execute("SELECT title FROM tasks")]
        conn.close()
        assert {"daily_reflections", "wellbeing_items", "daily_wellbeing_checks"} <= tables
        assert titles == ["Existing task"]
        assert len(list_wellbeing_items(db_path=old)) == len(DEFAULT_WELLBEING_ITEMS)

    def test_one_reflection_per_date_enforced(self, db):
        conn = get_connection(db)
        conn.execute("INSERT INTO daily_reflections (reflection_date, mood) VALUES ('2026-11-25', 5)")
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("INSERT INTO daily_reflections (reflection_date, mood) VALUES ('2026-11-25', 6)")
        conn.close()


# ---------------------------------------------------------------------------
# Daily Reflection
# ---------------------------------------------------------------------------


class TestReflection:
    def test_missing_reflection_returns_none(self, db):
        assert get_reflection(DAY, db_path=db) is None

    def test_mood_only_save(self, db):
        saved = save_reflection(DailyReflection(reflection_date=DAY.isoformat(), mood=7), db_path=db)
        assert saved.mood == 7
        assert saved.energy is None
        assert saved.went_well is None and saved.improve_tomorrow is None and saved.notes is None

    def test_edit_keeps_single_record_and_created_at(self, db):
        first = save_reflection(DailyReflection(reflection_date=DAY.isoformat(), mood=4), db_path=db)
        second = save_reflection(
            DailyReflection(reflection_date=DAY, mood=8, energy=6, went_well="  Walked by the river  ", notes="   "),
            db_path=db,
        )
        assert second.id == first.id
        assert second.created_at == first.created_at
        assert (second.mood, second.energy) == (8, 6)
        assert second.went_well == "Walked by the river"
        assert second.notes is None  # blank text is stored as missing
        assert len(list_reflections(DAY, DAY, db_path=db)) == 1

    @pytest.mark.parametrize("mood,energy", [(0, None), (11, None), (None, None), (True, None), (5.5, None), (5, 0), (5, 11)])
    def test_invalid_scores_rejected(self, db, mood, energy):
        with pytest.raises(ValueError):
            save_reflection(DailyReflection(reflection_date=DAY.isoformat(), mood=mood, energy=energy), db_path=db)
        assert get_reflection(DAY, db_path=db) is None

    def test_invalid_date_rejected(self, db):
        with pytest.raises(ValueError):
            save_reflection(DailyReflection(reflection_date="25/11/2026", mood=5), db_path=db)

    def test_dates_are_independent(self, db):
        save_reflection(DailyReflection(reflection_date="2026-11-24", mood=3), db_path=db)
        save_reflection(DailyReflection(reflection_date="2026-11-25", mood=9), db_path=db)
        assert get_reflection("2026-11-24", db_path=db).mood == 3
        assert get_reflection("2026-11-25", db_path=db).mood == 9
        assert [r.reflection_date for r in list_reflections("2026-11-01", "2026-11-30", db_path=db)] == [
            "2026-11-24", "2026-11-25",
        ]

    def test_delete_reflection(self, db):
        save_reflection(DailyReflection(reflection_date=DAY.isoformat(), mood=5), db_path=db)
        assert delete_reflection(DAY, db_path=db) is True
        assert get_reflection(DAY, db_path=db) is None
        assert delete_reflection(DAY, db_path=db) is False


# ---------------------------------------------------------------------------
# Checklist items
# ---------------------------------------------------------------------------


class TestChecklistItems:
    def test_add_update_and_order(self, db):
        new = add_wellbeing_item("  Call a friend  ", db_path=db)
        assert new.label == "Call a friend"
        assert list_wellbeing_items(db_path=db)[-1].id == new.id

        renamed = update_wellbeing_item(new.id, "Call family", db_path=db)
        assert renamed.label == "Call family"

    def test_empty_labels_rejected(self, db):
        with pytest.raises(ValueError):
            add_wellbeing_item("   ", db_path=db)
        first = list_wellbeing_items(db_path=db)[0]
        with pytest.raises(ValueError):
            update_wellbeing_item(first.id, "", db_path=db)

    def test_unknown_item_rejected(self, db):
        with pytest.raises(ValueError):
            update_wellbeing_item(9999, "x", db_path=db)
        with pytest.raises(ValueError):
            delete_wellbeing_item(9999, db_path=db)

    def test_delete_without_history_removes_item(self, db):
        item = add_wellbeing_item("Temporary", db_path=db)
        assert delete_wellbeing_item(item.id, db_path=db) == "deleted"
        assert item.id not in {i.id for i in list_wellbeing_items(include_inactive=True, db_path=db)}

    def test_delete_with_history_archives_and_preserves_records(self, db):
        item = list_wellbeing_items(db_path=db)[0]
        save_daily_checklist(DAY, {item.id: True}, db_path=db)

        assert delete_wellbeing_item(item.id, db_path=db) == "archived"
        assert item.id not in {i.id for i in list_wellbeing_items(db_path=db)}
        assert list_wellbeing_checks(DAY, DAY, db_path=db)[0]["is_checked"] is True

        # Still shown on the day it was recorded, but not on other days.
        on_day = {i["item_id"]: i for i in get_daily_checklist(DAY, db_path=db)["items"]}
        assert on_day[item.id]["is_active"] is False and on_day[item.id]["is_checked"] is True
        other = {i["item_id"] for i in get_daily_checklist("2026-11-26", db_path=db)["items"]}
        assert item.id not in other

    def test_rename_keeps_historical_label_snapshot(self, db):
        item = list_wellbeing_items(db_path=db)[0]
        save_daily_checklist(DAY, {item.id: True}, db_path=db)
        update_wellbeing_item(item.id, "Sleep 7+ hours", db_path=db)

        assert list_wellbeing_checks(DAY, DAY, db_path=db)[0]["label"] == "Get sufficient sleep."
        current = {i["item_id"]: i["label"] for i in get_daily_checklist(DAY, db_path=db)["items"]}
        assert current[item.id] == "Sleep 7+ hours"


# ---------------------------------------------------------------------------
# Daily checklist state
# ---------------------------------------------------------------------------


class TestDailyChecklist:
    def test_missing_day_is_not_recorded(self, db):
        cl = get_daily_checklist(DAY, db_path=db)
        assert cl["recorded"] is False
        assert cl["checked_count"] == 0
        assert cl["total"] == len(DEFAULT_WELLBEING_ITEMS)
        assert all(i["is_checked"] is None for i in cl["items"])

    def test_unchecked_is_distinct_from_missing(self, db):
        ids = [i.id for i in list_wellbeing_items(db_path=db)]
        states = {item_id: idx < 3 for idx, item_id in enumerate(ids)}
        cl = save_daily_checklist(DAY, states, db_path=db)

        assert cl["recorded"] is True
        assert cl["checked_count"] == 3
        assert [i["is_checked"] for i in cl["items"]] == [True, True, True, False, False, False, False]

    def test_toggle_updates_in_place(self, db):
        item_id = list_wellbeing_items(db_path=db)[0].id
        save_daily_checklist(DAY, {item_id: True}, db_path=db)
        save_daily_checklist(DAY, {item_id: False}, db_path=db)
        rows = list_wellbeing_checks(DAY, DAY, db_path=db)
        assert len(rows) == 1 and rows[0]["is_checked"] is False

    def test_days_are_independent(self, db):
        item_id = list_wellbeing_items(db_path=db)[0].id
        save_daily_checklist("2026-11-24", {item_id: True}, db_path=db)
        assert get_daily_checklist("2026-11-25", db_path=db)["recorded"] is False
        assert get_daily_checklist("2026-11-24", db_path=db)["checked_count"] == 1

    def test_unknown_item_rejected(self, db):
        with pytest.raises(ValueError):
            save_daily_checklist(DAY, {9999: True}, db_path=db)


# ---------------------------------------------------------------------------
# Range retrieval for future analytics
# ---------------------------------------------------------------------------


class TestAnalyticsRetrieval:
    def test_daily_series_includes_missing_days(self, db):
        save_reflection(DailyReflection(reflection_date="2026-11-23", mood=6, energy=4), db_path=db)
        series = get_wellbeing_daily_series("2026-11-23", "2026-11-25", db_path=db)

        assert [d["date"] for d in series] == ["2026-11-23", "2026-11-24", "2026-11-25"]
        assert series[0]["has_reflection"] and series[0]["mood"] == 6
        assert series[1]["has_reflection"] is False and series[1]["mood"] is None
        assert series[1]["checklist_recorded"] is False and series[1]["checked_count"] is None

    def test_invalid_range_rejected(self, db):
        with pytest.raises(ValueError):
            get_wellbeing_daily_series("2026-11-25", "2026-11-24", db_path=db)

    def test_summary_averages_ignore_missing_days(self, db):
        save_reflection(DailyReflection(reflection_date="2026-11-23", mood=5, energy=5), db_path=db)
        save_reflection(DailyReflection(reflection_date="2026-11-24", mood=8), db_path=db)
        summary = summarize_wellbeing("2026-11-23", "2026-11-29", db_path=db)

        assert summary["total_days"] == 7
        assert summary["reflection_days"] == 2
        assert summary["average_mood"] == 6.5
        assert summary["average_energy"] == 5.0  # day without energy is not counted as 0

    def test_weekly_summary_aggregates_items(self, db):
        items = list_wellbeing_items(db_path=db)
        walk = items[2].id
        save_daily_checklist("2026-11-23", {i.id: i.id == walk for i in items}, db_path=db)
        save_daily_checklist("2026-11-25", {i.id: i.id == walk for i in items}, db_path=db)
        save_daily_checklist("2026-11-26", {i.id: False for i in items}, db_path=db)

        week = get_weekly_wellbeing_summary(DAY, db_path=db)
        assert (week["start_date"], week["end_date"]) == ("2026-11-23", "2026-11-29")
        assert week["checklist_days"] == 3
        walk_stats = next(e for e in week["items"] if e["item_id"] == walk)
        assert walk_stats["checked_days"] == 2
        assert walk_stats["recorded_days"] == 3

    def test_empty_week_summary(self, db):
        week = get_weekly_wellbeing_summary(DAY, db_path=db)
        assert week["average_mood"] is None and week["average_energy"] is None
        assert week["reflection_days"] == 0 and week["checklist_days"] == 0


# ---------------------------------------------------------------------------
# Separation from productivity metrics and AI context
# ---------------------------------------------------------------------------


class TestSeparationAndPrivacy:
    def test_task_metrics_unaffected_by_wellbeing(self, db):
        create_task(TaskCreate(title="Write report", preferred_time="09:00", deadline=DAY.isoformat()), db_path=db)
        before = compute_daily_metrics(DAY, db_path=db)

        ids = [i.id for i in list_wellbeing_items(db_path=db)]
        save_daily_checklist(DAY, {i: True for i in ids}, db_path=db)
        save_reflection(DailyReflection(reflection_date=DAY.isoformat(), mood=9), db_path=db)

        assert compute_daily_metrics(DAY, db_path=db) == before

    def test_reflection_not_in_ai_planning_context(self, db):
        save_reflection(
            DailyReflection(reflection_date=DAY.isoformat(), mood=3, notes="PRIVATE-NOTE-XYZ"),
            db_path=db,
        )
        context_json = build_planning_context(DAY, db_path=db).to_json()
        assert "PRIVATE-NOTE-XYZ" not in context_json
        assert "reflection" not in context_json.lower()
        assert "wellbeing" not in context_json.lower()


# ---------------------------------------------------------------------------
# Streamlit UI smoke tests
# ---------------------------------------------------------------------------


class TestWellbeingUI:
    @pytest.fixture
    def app(self, db, monkeypatch):
        from streamlit.delta_generator_singletons import get_dg_singleton_instance
        from streamlit.testing.v1 import AppTest

        # Other tests import app.main in bare mode, where `st.form` marks the
        # shared main container as a form; AppTest then reuses that container
        # and rejects every st.button. Clear the stale form marker first.
        monkeypatch.setattr(get_dg_singleton_instance().main_dg, "_form_data", None)
        monkeypatch.setenv("TEMPO_DB_PATH", str(db))
        at = AppTest.from_file("../app/main.py", default_timeout=60)
        at.session_state["selected_date"] = DAY
        return at.run()

    def test_sections_render_on_daily_schedule(self, app):
        assert not app.exception
        headers = [m.value for m in app.markdown]
        assert "#### 🌙 Daily Reflection" in headers
        assert "#### 🌿 Daily Wellbeing" in headers
        assert len([c for c in app.checkbox if (c.key or "").startswith("wb_2026-11-25_")]) == len(DEFAULT_WELLBEING_ITEMS)

    def test_mood_only_save_from_ui(self, app, db):
        app.slider(key="refl_mood_2026-11-25").set_value(8)
        app.button(key="refl_save_2026-11-25").click().run()

        assert not app.exception
        saved = get_reflection(DAY, db_path=db)
        assert saved.mood == 8 and saved.energy is None and saved.notes is None
        assert "Daily reflection saved successfully." in [s.value for s in app.success]

    def test_checkbox_toggle_persists(self, app, db):
        first_id = list_wellbeing_items(db_path=db)[0].id
        app.checkbox(key=f"wb_2026-11-25_{first_id}").check().run()

        assert not app.exception
        cl = get_daily_checklist(DAY, db_path=db)
        assert cl["recorded"] is True and cl["checked_count"] == 1
        # Every displayed item is recorded, so unchecked items are explicit.
        assert all(i["is_checked"] is not None for i in cl["items"])
