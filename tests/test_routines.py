"""Tests for Part 10G: Routine Template Library."""

from __future__ import annotations

import json
from datetime import date, timedelta

import pytest

import app.routines as routines_module
from app.database import get_connection, initialize_database
from app.history import complete_occurrence, skip_occurrence
from app.models import TaskCreate
from app.profiles import get_preferences, save_preferences
from app.recurrence import generate_occurrences, get_occurrences
from app.routines import (
    BUILTIN_TEMPLATES,
    RoutineActivity,
    RoutineRequest,
    apply_routine,
    build_application_plan,
    delete_my_template,
    get_applied_routine,
    get_current_routine_tasks,
    get_routine_for_task,
    get_template,
    list_applied_routines,
    list_templates,
    pause_routine,
    remove_routine,
    rename_applied_routine,
    resume_due_routines,
    resume_routine,
    save_my_template,
    undo_apply,
    update_routine_activity,
)
from app.tasks import create_task, get_task, list_tasks
from app.workload import build_planning_context

MONDAY = date(2026, 12, 7)


@pytest.fixture
def db(tmp_path):
    path = tmp_path / "routines.db"
    initialize_database(path)
    return path


def act(name, start, minutes=30, kind="activity", **kw):
    return RoutineActivity(name=name, start_time=start, duration_minutes=minutes, kind=kind, **kw)


def request(activities, mode="daily", weekdays=(), start=MONDAY, end=None, key="builtin:test", name="Test Routine"):
    return RoutineRequest(
        template_key=key, name=name, activities=list(activities), repeat_mode=mode,
        weekdays=list(weekdays), start_date=start, end_date=end,
    )


def template_request(key, mode="weekdays", start=MONDAY, end=None):
    t = next(t for t in BUILTIN_TEMPLATES if t["key"] == key)
    acts = [RoutineActivity.from_dict(a) for a in t["activities"]]
    return request(acts, mode=mode, start=start, end=end, key=key, name=t["name"])


def occurrences_on(day, db):
    generate_occurrences(day, day, db_path=db)
    return [dict(o) for o in get_occurrences(day, db_path=db)]


def count(db, table):
    conn = get_connection(db)
    try:
        return conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Templates
# ---------------------------------------------------------------------------


class TestTemplates:
    def test_six_builtin_templates(self):
        names = [t["name"] for t in BUILTIN_TEMPLATES]
        assert names == [
            "CEO Routine", "Startup Founder", "Job Seeker",
            "Lifelong Learner", "Artist & Musician", "Balanced Life",
        ]

    @pytest.mark.parametrize("template", BUILTIN_TEMPLATES, ids=lambda t: t["key"])
    def test_builtin_template_shape(self, template):
        assert template["description"]
        acts = [RoutineActivity.from_dict(a) for a in template["activities"]]
        routines_module.validate_activities(acts)
        kinds = {a.kind for a in acts}
        assert {"wake", "bedtime", "lunch", "dinner", "activity"} <= kinds
        assert any(a.is_fixed for a in acts) or any(not a.is_fixed for a in acts)
        for a in acts:
            assert a.category and a.priority in {"low", "medium", "high"}

    @pytest.mark.parametrize("template", BUILTIN_TEMPLATES, ids=lambda t: t["key"])
    def test_builtin_templates_are_internally_conflict_free(self, db, template):
        req = template_request(template["key"])
        plan = build_application_plan(req, {"wake", "bedtime", "lunch", "dinner"}, db_path=db)
        assert plan.conflicts == []
        assert plan.tasks

    def test_my_templates_crud(self, db):
        key = save_my_template("Morning Focus", [act("Deep work", "09:00", 90)], description="Mine", db_path=db)
        saved = get_template(key, db_path=db)
        assert saved["name"] == "Morning Focus" and not saved["builtin"]
        assert saved["activities"][0]["name"] == "Deep work"

        with pytest.raises(ValueError, match="already exists"):
            save_my_template("morning focus", [act("X", "10:00")], db_path=db)
        same = save_my_template("Morning Focus", [act("Reading", "10:00")], overwrite=True, db_path=db)
        assert same == key
        assert get_template(key, db_path=db)["activities"][0]["name"] == "Reading"

        delete_my_template(saved["id"], db_path=db)
        assert get_template(key, db_path=db) is None

    def test_my_template_rejects_builtin_name_and_empty(self, db):
        with pytest.raises(ValueError):
            save_my_template("CEO Routine", [act("X", "10:00")], db_path=db)
        with pytest.raises(ValueError):
            save_my_template("  ", [act("X", "10:00")], db_path=db)
        with pytest.raises(ValueError):
            save_my_template("Nothing", [act("X", "10:00", include=False)], db_path=db)

    def test_my_template_only_saves_included_activities(self, db):
        key = save_my_template("Picked", [act("Keep", "09:00"), act("Drop", "10:00", include=False)], db_path=db)
        assert [a["name"] for a in get_template(key, db_path=db)["activities"]] == ["Keep"]

    def test_applying_my_template(self, db):
        key = save_my_template("Evening", [act("Guitar", "20:00", 45)], db_path=db)
        acts = [RoutineActivity.from_dict(a) for a in get_template(key, db_path=db)["activities"]]
        rid = apply_routine(request(acts, key=key, name="Evening"), db_path=db)
        assert get_applied_routine(rid, db_path=db)["template_key"] == key


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------


class TestValidation:
    @pytest.mark.parametrize("activity", [
        act("", "09:00"),
        act("Bad time", "9:00"),
        act("Zero", "09:00", 0),
        act("No duration", "09:00", None),
        act("Bad priority", "09:00", priority="urgent"),
        act("Bad kind", "09:00", kind="nap"),
    ])
    def test_invalid_activities(self, db, activity):
        with pytest.raises(ValueError):
            build_application_plan(request([activity]), db_path=db)

    def test_nothing_selected(self, db):
        with pytest.raises(ValueError, match="at least one"):
            build_application_plan(request([act("A", "09:00", include=False)]), db_path=db)

    def test_bad_repeat_and_dates(self, db):
        with pytest.raises(ValueError):
            build_application_plan(request([act("A", "09:00")], mode="hourly"), db_path=db)
        with pytest.raises(ValueError):
            build_application_plan(request([act("A", "09:00")], mode="custom", weekdays=[]), db_path=db)
        with pytest.raises(ValueError):
            build_application_plan(request([act("A", "09:00")], mode="custom", weekdays=[7]), db_path=db)
        with pytest.raises(ValueError):
            build_application_plan(request([act("A", "09:00")], end=MONDAY - timedelta(days=1)), db_path=db)
        with pytest.raises(ValueError):
            build_application_plan(request([act("A", "09:00")], name=" "), db_path=db)

    def test_plan_never_writes(self, db):
        build_application_plan(template_request("builtin:ceo"), {"wake", "dinner"}, db_path=db)
        assert count(db, "tasks") == 0
        assert count(db, "applied_routines") == 0
        assert get_preferences(db_path=db).wake_up_time == "07:00"


# ---------------------------------------------------------------------------
# Repeat options
# ---------------------------------------------------------------------------


class TestRepeat:
    def _rules(self, db, **kw):
        apply_routine(request([act("Practice", "09:00")], **kw), db_path=db)
        return sorted((t.task_type, t.recurrence_rule, t.recurrence_weekday) for t in list_tasks(db_path=db))

    def test_today_only(self, db):
        assert self._rules(db, mode="today") == [("one_time", "none", None)]
        assert [o["title"] for o in occurrences_on(MONDAY, db)] == ["Practice"]
        assert occurrences_on(MONDAY + timedelta(days=1), db) == []

    def test_daily(self, db):
        assert self._rules(db, mode="daily") == [("recurring", "daily", None)]

    def test_weekdays(self, db):
        assert self._rules(db, mode="weekdays") == [("recurring", "weekdays", None)]
        assert occurrences_on(MONDAY + timedelta(days=5), db) == []  # Saturday

    def test_custom_days_create_weekly_tasks(self, db):
        assert self._rules(db, mode="custom", weekdays=[0, 2, 4]) == [
            ("recurring", "weekly", 0), ("recurring", "weekly", 2), ("recurring", "weekly", 4),
        ]
        assert occurrences_on(MONDAY + timedelta(days=1), db) == []  # Tuesday
        assert len(occurrences_on(MONDAY + timedelta(days=2), db)) == 1  # Wednesday

    def test_custom_mon_to_fri_uses_weekdays_rule(self, db):
        assert self._rules(db, mode="custom", weekdays=[4, 3, 2, 1, 0]) == [("recurring", "weekdays", None)]

    def test_custom_all_days_uses_daily_rule(self, db):
        assert self._rules(db, mode="custom", weekdays=list(range(7))) == [("recurring", "daily", None)]

    def test_start_and_end_dates(self, db):
        end = MONDAY + timedelta(days=3)
        apply_routine(request([act("Practice", "09:00")], start=MONDAY, end=end), db_path=db)
        task = list_tasks(db_path=db)[0]
        assert (task.start_date, task.end_date) == (MONDAY.isoformat(), end.isoformat())
        assert occurrences_on(MONDAY - timedelta(days=1), db) == []
        assert occurrences_on(end, db)
        assert occurrences_on(end + timedelta(days=1), db) == []


# ---------------------------------------------------------------------------
# Planning Preferences: no duplicates, no silent overwrites
# ---------------------------------------------------------------------------


class TestPreferenceBlocks:
    def test_matching_lunch_is_not_duplicated(self, db):
        plan = build_application_plan(request([act("Lunch", "12:00", 60, kind="lunch"), act("Work", "09:00", 60)]), db_path=db)
        assert [t.title for _, t in plan.tasks] == ["Work"]
        assert not plan.preference_changes
        assert any(a.name == "Lunch" and "Matches" in reason for a, reason in plan.skipped)

    def test_different_lunch_requires_approval(self, db):
        req = request([act("Lunch", "12:30", 45, kind="lunch"), act("Work", "09:00", 60)])
        plan = build_application_plan(req, db_path=db)
        change = plan.preference_changes[0]
        assert change.key == "lunch" and change.overwrites
        assert change.current == "12:00–13:00" and change.proposed == "12:30–13:15"

        apply_routine(req, db_path=db)  # not approved
        prefs = get_preferences(db_path=db)
        assert (prefs.lunch_start_time, prefs.lunch_duration_minutes) == ("12:00", 60)
        assert all(t.title != "Lunch" for t in list_tasks(db_path=db))

    def test_approved_change_updates_preferences_and_undo_restores(self, db):
        req = request([act("Wake", "06:30", None, kind="wake"), act("Lunch", "12:30", 45, kind="lunch"), act("Work", "09:00", 60)])
        rid = apply_routine(req, {"wake", "lunch"}, db_path=db)
        prefs = get_preferences(db_path=db)
        assert (prefs.wake_up_time, prefs.lunch_start_time, prefs.lunch_duration_minutes) == ("06:30", "12:30", 45)
        assert prefs.bedtime == "23:00"  # untouched

        undo_apply(rid, db_path=db)
        prefs = get_preferences(db_path=db)
        assert (prefs.wake_up_time, prefs.lunch_start_time, prefs.lunch_duration_minutes) == ("07:00", "12:00", 60)

    def test_unset_meal_is_a_new_setting_not_an_overwrite(self, db):
        prefs = get_preferences(db_path=db)
        prefs.dinner_start_time, prefs.dinner_duration_minutes = None, None
        save_preferences(prefs, db_path=db)
        plan = build_application_plan(request([act("Dinner", "18:30", 60, kind="dinner")]), db_path=db)
        assert plan.preference_changes[0].current is None
        assert plan.preference_changes[0].overwrites is False

    def test_wake_and_bedtime_never_become_tasks(self, db):
        plan = build_application_plan(template_request("builtin:ceo"), {"wake", "bedtime", "lunch", "dinner"}, db_path=db)
        titles = {t.title for _, t in plan.tasks}
        assert not titles & {"Wake up", "Bedtime", "Lunch", "Dinner & family time"}

    @pytest.mark.parametrize("name", ["Lunch break", "Dinner", "Sleep", "Wake up"])
    def test_activity_named_like_routine_block_is_skipped(self, db, name):
        plan = build_application_plan(request([act(name, "21:00", 30), act("Other", "09:00")]), db_path=db)
        assert [t.title for _, t in plan.tasks] == ["Other"]

    def test_custom_routine_and_shower_are_not_duplicated(self, db):
        prefs = get_preferences(db_path=db)
        prefs.custom_routines = [{"title": "Meditation", "start_time": "06:45", "duration_minutes": 15}]
        prefs.shower_start_time, prefs.shower_duration_minutes = "07:15", 15
        save_preferences(prefs, db_path=db)
        plan = build_application_plan(
            request([act("meditation", "08:00", 15), act("Morning shower", "08:30", 15), act("Read", "09:00")]),
            db_path=db,
        )
        assert [t.title for _, t in plan.tasks] == ["Read"]

    def test_invalid_approved_preferences_roll_back(self, db):
        req = request([act("Wake", "22:59", None, kind="wake"), act("Work", "09:00", 60)])
        with pytest.raises(ValueError):
            apply_routine(req, {"wake"}, acknowledge_conflicts=True, db_path=db)
        assert count(db, "tasks") == 0
        assert count(db, "applied_routines") == 0
        assert get_preferences(db_path=db).wake_up_time == "07:00"


# ---------------------------------------------------------------------------
# Conflicts and duplicates
# ---------------------------------------------------------------------------


class TestConflictsAndDuplicates:
    def test_existing_task_duplicate_is_skipped(self, db):
        create_task(TaskCreate(title="Exercise", task_type="recurring", recurrence_rule="daily",
                               preferred_time="18:00", estimated_minutes=30, start_date="2026-12-01"), db_path=db)
        plan = build_application_plan(request([act("exercise", "07:00", 45), act("Read", "21:00")]), db_path=db)
        assert [t.title for _, t in plan.tasks] == ["Read"]
        assert any("already scheduled" in r for _, r in plan.skipped)

    def test_duplicate_within_routine_is_skipped(self, db):
        plan = build_application_plan(request([act("Read", "08:00"), act("read", "21:00")]), db_path=db)
        assert len(plan.tasks) == 1

    def test_conflict_with_existing_task_requires_acknowledgement(self, db):
        create_task(TaskCreate(title="Doctor", preferred_time="10:30", estimated_minutes=30,
                               start_date=(MONDAY + timedelta(days=2)).isoformat(), is_fixed=True), db_path=db)
        req = request([act("Deep work", "10:00", 120)])
        plan = build_application_plan(req, db_path=db)
        assert len(plan.conflicts) == 1 and "Doctor" in plan.conflicts[0]
        assert "Wed Dec 09" in plan.conflicts[0]

        with pytest.raises(ValueError, match="conflicts"):
            apply_routine(req, db_path=db)
        assert count(db, "applied_routines") == 0
        apply_routine(req, acknowledge_conflicts=True, db_path=db)
        assert get_task(1, db_path=db).title == "Doctor"  # existing task untouched

    def test_conflict_with_routine_block_and_each_other(self, db):
        plan = build_application_plan(
            request([act("Meeting", "11:30", 60), act("Calls", "11:45", 30)]), db_path=db,
        )
        assert any("Lunch" in c for c in plan.conflicts)
        assert any("in this routine" in c for c in plan.conflicts)

    def test_outside_waking_hours(self, db):
        plan = build_application_plan(request([act("Late gaming", "23:30", 60)]), db_path=db)
        assert any("waking hours" in c for c in plan.conflicts)

    def test_consecutive_activities_do_not_conflict(self, db):
        plan = build_application_plan(request([act("A", "09:00", 60), act("B", "10:00", 60)]), db_path=db)
        assert plan.conflicts == []

    def test_duplicate_application_blocked_unless_confirmed(self, db):
        req = template_request("builtin:ceo")
        apply_routine(req, db_path=db)
        plan = build_application_plan(template_request("builtin:ceo"), db_path=db)
        assert plan.duplicate_of is not None
        with pytest.raises(ValueError, match="already applied"):
            apply_routine(template_request("builtin:ceo"), db_path=db)

    def test_non_overlapping_period_is_not_a_duplicate(self, db):
        apply_routine(template_request("builtin:ceo", end=MONDAY + timedelta(days=6)), db_path=db)
        later = template_request("builtin:ceo", start=MONDAY + timedelta(days=7))
        assert build_application_plan(later, db_path=db).duplicate_of is None

    def test_removed_routine_is_not_a_duplicate(self, db):
        rid = apply_routine(template_request("builtin:ceo"), db_path=db)
        remove_routine(rid, from_date=MONDAY, db_path=db)
        assert build_application_plan(template_request("builtin:ceo"), db_path=db).duplicate_of is None


# ---------------------------------------------------------------------------
# Apply: atomicity, tracking, integration
# ---------------------------------------------------------------------------


class TestApply:
    def test_apply_tracks_tasks_and_shows_in_daily_schedule(self, db):
        create_task(TaskCreate(title="Unrelated", preferred_time="20:00", estimated_minutes=30,
                               start_date=MONDAY.isoformat()), db_path=db)
        rid = apply_routine(template_request("builtin:ceo"), db_path=db)
        routine = get_applied_routine(rid, db_path=db)
        assert routine["status"] == "active" and len(routine["task_ids"]) == 7
        assert get_routine_for_task(routine["task_ids"][0], db_path=db)["id"] == rid
        assert get_routine_for_task(1, db_path=db) is None  # unrelated task

        titles = {o["title"] for o in occurrences_on(MONDAY, db)}
        assert {"Exercise", "Deep work", "Meetings & business operations", "Unrelated"} <= titles
        assert all(get_task(t, db_path=db).description == "From routine: CEO Routine" for t in routine["task_ids"])

    def test_fixed_and_flexible_flags(self, db):
        rid = apply_routine(template_request("builtin:ceo"), db_path=db)
        tasks = {get_task(t, db_path=db).title: get_task(t, db_path=db) for t in get_applied_routine(rid, db_path=db)["task_ids"]}
        assert tasks["Meetings & business operations"].is_fixed
        assert not tasks["Deep work"].is_fixed

    def test_flexible_activities_reach_smart_planner_context(self, db):
        apply_routine(template_request("builtin:ceo", mode="today"), db_path=db)
        ctx = build_planning_context(MONDAY, db_path=db)
        flexible = {t.get("title") for t in ctx.flexible_tasks}
        fixed = {t.get("title") for t in ctx.fixed_commitments}
        assert "Deep work" in flexible
        assert "Meetings & business operations" in fixed

    def test_customized_names_times_and_priorities_are_used(self, db):
        acts = [act("Write book", "08:00", 90, priority="high", category="Creative", is_fixed=True),
                act("Skip me", "08:00", include=False)]
        apply_routine(request(acts), db_path=db)
        (task,) = list_tasks(db_path=db)
        assert (task.title, task.preferred_time, task.estimated_minutes, task.priority, task.category, task.is_fixed) == (
            "Write book", "08:00", 90, "high", "Creative", True,
        )

    def test_apply_is_atomic(self, db, monkeypatch):
        calls = {"n": 0}
        real_insert = routines_module.insert_task

        def flaky_insert(conn, data):
            calls["n"] += 1
            if calls["n"] == 3:
                raise RuntimeError("boom")
            return real_insert(conn, data)

        monkeypatch.setattr(routines_module, "insert_task", flaky_insert)
        with pytest.raises(RuntimeError):
            apply_routine(template_request("builtin:ceo"), {"wake"}, db_path=db)
        assert count(db, "tasks") == 0
        assert count(db, "task_occurrences") == 0
        assert count(db, "applied_routines") == 0
        assert count(db, "applied_routine_tasks") == 0
        assert get_preferences(db_path=db).wake_up_time == "07:00"

    def test_nothing_to_apply(self, db):
        with pytest.raises(ValueError, match="Nothing to apply"):
            apply_routine(request([act("Lunch", "12:00", 60, kind="lunch")]), db_path=db)

    def test_existing_tasks_are_never_modified(self, db):
        existing = create_task(TaskCreate(title="Gym", task_type="recurring", recurrence_rule="daily",
                                          preferred_time="07:00", estimated_minutes=60, start_date="2026-12-01"), db_path=db)
        before = get_task(existing.id, db_path=db)
        rid = apply_routine(template_request("builtin:balanced"), acknowledge_conflicts=True, db_path=db)
        remove_routine(rid, from_date=MONDAY, db_path=db)
        assert get_task(existing.id, db_path=db) == before


# ---------------------------------------------------------------------------
# Undo / pause / resume / remove / edit
# ---------------------------------------------------------------------------


class TestManagement:
    def _apply(self, db, mode="daily"):
        return apply_routine(request([act("Practice", "09:00", 60), act("Review", "17:00", 30)], mode=mode), db_path=db)

    def _complete_first(self, db, day, title="Practice"):
        occ = next(o for o in occurrences_on(day, db) if o["title"] == title)
        complete_occurrence(occ["id"], actual_minutes=55, db_path=db)
        return occ["id"]

    def test_undo_removes_everything_but_unrelated_tasks(self, db):
        create_task(TaskCreate(title="Unrelated", start_date=MONDAY.isoformat()), db_path=db)
        rid = self._apply(db)
        occurrences_on(MONDAY, db)
        undo_apply(rid, db_path=db)
        assert get_applied_routine(rid, db_path=db) is None
        assert [t.title for t in list_tasks(db_path=db)] == ["Unrelated"]

    def test_undo_blocked_after_history(self, db):
        rid = self._apply(db)
        self._complete_first(db, MONDAY)
        with pytest.raises(ValueError, match="Remove"):
            undo_apply(rid, db_path=db)
        assert get_applied_routine(rid, db_path=db)["has_history"]

    def test_remove_preserves_history_and_past(self, db):
        rid = self._apply(db)
        occ_id = self._complete_first(db, MONDAY)
        tuesday = MONDAY + timedelta(days=1)
        skip_id = next(o for o in occurrences_on(tuesday, db) if o["title"] == "Review")["id"]
        skip_occurrence(skip_id, db_path=db)
        occurrences_on(MONDAY + timedelta(days=4), db)  # future pending occurrence

        remove_routine(rid, from_date=MONDAY + timedelta(days=2), db_path=db)

        routine = get_applied_routine(rid, db_path=db)
        assert routine["status"] == "removed" and routine["removed_at"]
        monday_occ = {o["title"]: o for o in occurrences_on(MONDAY, db)}
        assert monday_occ["Practice"]["status"] == "completed" and monday_occ["Practice"]["actual_minutes"] == 55
        assert monday_occ["Practice"]["id"] == occ_id
        assert {o["title"] for o in occurrences_on(tuesday, db)} == {"Practice", "Review"}
        assert occurrences_on(MONDAY + timedelta(days=2), db) == []
        assert occurrences_on(MONDAY + timedelta(days=4), db) == []
        assert list_applied_routines(db_path=db) == []
        assert [r["id"] for r in list_applied_routines(include_removed=True, db_path=db)] == [rid]
        with pytest.raises(ValueError):
            remove_routine(rid, db_path=db)

    def test_remove_before_start_deletes_unstarted_tasks(self, db):
        rid = self._apply(db)
        remove_routine(rid, from_date=MONDAY - timedelta(days=3), db_path=db)
        assert list_tasks(db_path=db, active_only=False) == []
        assert get_applied_routine(rid, db_path=db)["status"] == "removed"

    def test_remove_today_only_routine_keeps_completed(self, db):
        rid = self._apply(db, mode="today")
        self._complete_first(db, MONDAY)
        remove_routine(rid, from_date=MONDAY, db_path=db)
        assert [o["title"] for o in occurrences_on(MONDAY, db)] == ["Practice"]

    def test_pause_and_resume(self, db):
        rid = self._apply(db)
        self._complete_first(db, MONDAY)
        pause_from = MONDAY + timedelta(days=2)
        pause_routine(rid, from_date=pause_from, db_path=db)

        assert get_applied_routine(rid, db_path=db)["status"] == "paused"
        assert occurrences_on(pause_from, db) == []
        assert occurrences_on(MONDAY, db)[0]["status"] == "completed"  # history visible

        resume_on = MONDAY + timedelta(days=5)
        resume_routine(rid, on_date=resume_on, db_path=db)
        routine = get_applied_routine(rid, db_path=db)
        assert routine["status"] == "active" and len(routine["task_ids"]) == 4  # two segments
        assert occurrences_on(MONDAY + timedelta(days=3), db) == []  # paused gap stays empty
        assert {o["title"] for o in occurrences_on(resume_on, db)} == {"Practice", "Review"}
        assert len(get_current_routine_tasks(rid, on_date=resume_on, db_path=db)) == 2

    def test_pause_keeps_customizations_on_resume(self, db):
        rid = self._apply(db)
        task_id = get_current_routine_tasks(rid, on_date=MONDAY, db_path=db)[0].id
        update_routine_activity(rid, task_id, {"preferred_time": "08:15"}, db_path=db)
        pause_routine(rid, from_date=MONDAY + timedelta(days=1), db_path=db)
        resume_routine(rid, on_date=MONDAY + timedelta(days=3), db_path=db)
        times = {o["start_time"] for o in occurrences_on(MONDAY + timedelta(days=3), db)}
        assert "08:15" in times

    def test_pause_rules(self, db):
        today_rid = self._apply(db, mode="today")
        with pytest.raises(ValueError, match="one-day"):
            pause_routine(today_rid, from_date=MONDAY, db_path=db)
        rid = apply_routine(request([act("Walk", "18:00")], key="builtin:other"), db_path=db)
        with pytest.raises(ValueError, match="Resume date"):
            pause_routine(rid, from_date=MONDAY, resume_on=MONDAY, db_path=db)
        pause_routine(rid, from_date=MONDAY, db_path=db)
        with pytest.raises(ValueError, match="Only active"):
            pause_routine(rid, from_date=MONDAY, db_path=db)
        with pytest.raises(ValueError, match="Only paused"):
            resume_routine(today_rid, db_path=db)

    def test_resume_due_routines(self, db):
        rid = self._apply(db)
        pause_routine(rid, from_date=MONDAY + timedelta(days=1), resume_on=MONDAY + timedelta(days=4), db_path=db)
        assert resume_due_routines(today=MONDAY + timedelta(days=3), db_path=db) == []
        assert resume_due_routines(today=MONDAY + timedelta(days=6), db_path=db) == [rid]
        assert get_applied_routine(rid, db_path=db)["status"] == "active"
        assert {o["title"] for o in occurrences_on(MONDAY + timedelta(days=4), db)} == {"Practice", "Review"}
        assert occurrences_on(MONDAY + timedelta(days=2), db) == []

    def test_resume_after_end_date_fails(self, db):
        rid = apply_routine(request([act("Walk", "18:00")], end=MONDAY + timedelta(days=2)), db_path=db)
        pause_routine(rid, from_date=MONDAY + timedelta(days=1), db_path=db)
        with pytest.raises(ValueError, match="end date"):
            resume_routine(rid, on_date=MONDAY + timedelta(days=5), db_path=db)

    def test_remove_paused_routine(self, db):
        rid = self._apply(db)
        pause_routine(rid, from_date=MONDAY + timedelta(days=1), resume_on=MONDAY + timedelta(days=3), db_path=db)
        remove_routine(rid, from_date=MONDAY + timedelta(days=2), db_path=db)
        routine = get_applied_routine(rid, db_path=db)
        assert routine["status"] == "removed" and routine["paused_until"] is None
        assert resume_due_routines(today=MONDAY + timedelta(days=10), db_path=db) == []

    def test_edit_activity_and_rename(self, db):
        rid = self._apply(db)
        occurrences_on(MONDAY + timedelta(days=1), db)
        practice = next(t for t in get_current_routine_tasks(rid, on_date=MONDAY, db_path=db) if t.title == "Practice")
        update_routine_activity(rid, practice.id, {"preferred_time": "10:00", "estimated_minutes": 45, "priority": "high"}, db_path=db)
        occ = next(o for o in occurrences_on(MONDAY + timedelta(days=1), db) if o["title"] == "Practice")
        assert (occ["start_time"], occ["end_time"]) == ("10:00", "10:45")

        rename_applied_routine(rid, "Morning Practice", db_path=db)
        assert get_applied_routine(rid, db_path=db)["name"] == "Morning Practice"
        with pytest.raises(ValueError):
            rename_applied_routine(rid, "  ", db_path=db)

    def test_edit_rejects_foreign_task_and_fields(self, db):
        other = create_task(TaskCreate(title="Unrelated", start_date=MONDAY.isoformat()), db_path=db)
        rid = self._apply(db)
        with pytest.raises(ValueError, match="does not belong"):
            update_routine_activity(rid, other.id, {"title": "Hacked"}, db_path=db)
        own = get_applied_routine(rid, db_path=db)["task_ids"][0]
        with pytest.raises(ValueError, match="Unsupported"):
            update_routine_activity(rid, own, {"start_date": "2027-01-01"}, db_path=db)

    def test_deleting_my_template_keeps_applied_routine(self, db):
        key = save_my_template("Mine", [act("Sketch", "08:00")], db_path=db)
        acts = [RoutineActivity.from_dict(a) for a in get_template(key, db_path=db)["activities"]]
        rid = apply_routine(request(acts, key=key, name="Mine"), db_path=db)
        delete_my_template(int(key.split(":")[1]), db_path=db)
        assert get_applied_routine(rid, db_path=db)["status"] == "active"
        assert occurrences_on(MONDAY, db)


# ---------------------------------------------------------------------------
# Migration
# ---------------------------------------------------------------------------


class TestMigration:
    def test_tables_created_idempotently_and_data_preserved(self, db):
        rid = apply_routine(request([act("Practice", "09:00")]), db_path=db)
        for _ in range(3):
            initialize_database(db)
        assert get_applied_routine(rid, db_path=db)["task_ids"]
        conn = get_connection(db)
        tables = {r["name"] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        conn.close()
        assert {"routine_templates", "applied_routines", "applied_routine_tasks"} <= tables

    def test_deleting_task_cleans_link_only(self, db):
        rid = apply_routine(request([act("Practice", "09:00"), act("Review", "17:00")]), db_path=db)
        from app.tasks import delete_task
        delete_task(get_applied_routine(rid, db_path=db)["task_ids"][0], db_path=db)
        assert len(get_applied_routine(rid, db_path=db)["task_ids"]) == 1


# ---------------------------------------------------------------------------
# Streamlit UI smoke tests
# ---------------------------------------------------------------------------


class TestRoutineTemplatesUI:
    @pytest.fixture
    def app(self, db, monkeypatch):
        from streamlit.delta_generator_singletons import get_dg_singleton_instance
        from streamlit.testing.v1 import AppTest

        # See tests/test_wellbeing.py: a bare-mode import of app.main elsewhere
        # leaves a stale form marker on Streamlit's shared main container.
        monkeypatch.setattr(get_dg_singleton_instance().main_dg, "_form_data", None)
        monkeypatch.setenv("TEMPO_DB_PATH", str(db))
        at = AppTest.from_file("../app/main.py", default_timeout=60)
        at.run()
        at.sidebar.radio[0].set_value("📚 Routine Templates").run()
        return at

    def test_page_renders_templates_and_preview(self, app):
        assert not app.exception
        assert app.header[0].value == "📚 Routine Templates"
        assert "CEO Routine — Preview" in [s.value for s in app.subheader]
        assert app.button(key="rt_pick_builtin:founder")

    def test_apply_from_ui_then_undo(self, app, db):
        assert "CEO Routine — Preview" in [s.value for s in app.subheader]
        apply_btn = next(b for b in app.button if b.label == "Apply Selected Routine")
        apply_btn.click().run()

        assert not app.exception
        assert "Routine applied successfully. It now appears in your Daily Schedule." in [s.value for s in app.success]
        (routine,) = list_applied_routines(db_path=db)
        assert routine["name"] == "CEO Routine" and routine["repeat_mode"] == "weekdays"
        assert get_preferences(db_path=db).wake_up_time == "07:00"  # no silent overwrite

        app.button(key="rt_undo_last").click().run()
        assert not app.exception
        assert list_applied_routines(db_path=db) == []
        assert list_tasks(db_path=db) == []

    def test_custom_days_selection(self, app):
        app.radio(key="rt_repeat").set_value("custom").run()
        assert not app.exception
        assert any("Mon, Wed, Fri" in m.value for m in app.markdown)

    def test_manage_applied_routine_from_ui(self, app, db):
        rid = apply_routine(request([act("Practice", "09:00", 60)], start=date.today()), db_path=db)
        app.run()
        app.button(key=f"rt_pause_{rid}").click().run()
        assert not app.exception
        assert get_applied_routine(rid, db_path=db)["status"] == "paused"

        app.session_state[f"rt_auto_{rid}"] = False
        app.button(key=f"rt_resume_{rid}").click().run()
        assert get_applied_routine(rid, db_path=db)["status"] == "active"

        app.text_input(key=f"rt_rename_{rid}").set_value("Morning Practice")
        app.button(key=f"rt_save_edit_{rid}").click().run()
        assert not app.exception
        assert get_applied_routine(rid, db_path=db)["name"] == "Morning Practice"

        app.button(key=f"rt_remove_{rid}").click().run()
        assert not app.exception
        assert get_applied_routine(rid, db_path=db)["status"] == "removed"
        assert "“Morning Practice” removed successfully." in [s.value for s in app.success]
