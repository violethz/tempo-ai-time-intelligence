"""Routine Template Library (Part 10G).

Users preview a predefined (or saved) routine, customize it, and apply it.
Applying creates ordinary tasks through the existing task and recurrence
infrastructure, so the activities show up in the Daily Schedule and flexible
ones can be optimized by the Smart Planner.

Design notes:
- Built-in templates are illustrative routines, not verified schedules of
  specific individuals.
- Wake-up, bedtime, lunch and dinner map onto Planning Preferences instead of
  becoming tasks, so they never duplicate existing routine blocks. Existing
  preferences are changed only for fields the user explicitly approves.
- Applying is atomic: the routine record, its tasks, the links between them
  and any approved preference changes are written in one transaction.
- Pause and remove never deactivate tasks (inactive tasks are hidden from the
  Daily Schedule, which would hide past completions). Instead they end each
  task's date range and delete only future *pending* occurrences, so completed
  and skipped history is preserved. Resume creates a new task segment from a
  snapshot taken at pause time.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta
from typing import Any, Iterable

from app.database import get_connection
from app.models import PlanningPreferences, Task, TaskCreate, task_from_row
from app.profiles import get_preferences, validate_preferences, write_preferences
from app.recurrence import calculate_end_time, occurs_on_date
from app.scheduling import _intervals_overlap, _time_to_minutes
from app.tasks import PRIORITIES, get_task, insert_task, list_tasks, update_task

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

ACTIVITY_KINDS = ("activity", "wake", "bedtime", "lunch", "dinner")
KIND_LABELS = {
    "activity": "Activity",
    "wake": "Wake-up time",
    "bedtime": "Bedtime",
    "lunch": "Lunch",
    "dinner": "Dinner",
}
REPEAT_MODES = ("today", "daily", "weekdays", "custom")
REPEAT_LABELS = {
    "today": "Today only",
    "daily": "Every day",
    "weekdays": "Weekdays (Mon–Fri)",
    "custom": "Custom days",
}
WEEKDAY_SHORT = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]

# Approvable Planning Preference changes and the fields they touch.
PREFERENCE_FIELDS = {
    "wake": ("wake_up_time",),
    "bedtime": ("bedtime",),
    "lunch": ("lunch_start_time", "lunch_duration_minutes"),
    "dinner": ("dinner_start_time", "dinner_duration_minutes"),
}

# Days checked for conflicts and duplicates before applying.
CONFLICT_HORIZON_DAYS = 14


def _a(time_str, name, minutes, category, priority="medium", fixed=False, kind="activity"):
    return {
        "name": name,
        "start_time": time_str,
        "duration_minutes": minutes,
        "category": category,
        "priority": priority,
        "is_fixed": fixed,
        "kind": kind,
    }


BUILTIN_TEMPLATES: list[dict[str, Any]] = [
    {
        "key": "builtin:ceo",
        "name": "CEO Routine",
        "icon": ":material/business_center:",
        "description": "Strategic thinking, focused work, health, and family balance.",
        "activities": [
            _a("06:30", "Wake up", None, "Routine", kind="wake"),
            _a("07:00", "Exercise", 45, "Health", "high"),
            _a("08:00", "Breakfast & reading", 45, "Personal", "low"),
            _a("09:00", "Strategic planning", 60, "Work", "high"),
            _a("10:00", "Deep work", 120, "Work", "high"),
            _a("12:00", "Lunch", 60, "Meal", kind="lunch"),
            _a("13:00", "Meetings & business operations", 240, "Work", "medium", fixed=True),
            _a("17:00", "Daily review", 30, "Work", "medium"),
            _a("18:00", "Dinner & family time", 90, "Meal", kind="dinner"),
            _a("21:00", "Reading & relaxation", 60, "Personal", "low"),
            _a("22:30", "Bedtime", None, "Routine", kind="bedtime"),
        ],
    },
    {
        "key": "builtin:founder",
        "name": "Startup Founder",
        "icon": ":material/rocket_launch:",
        "description": "Product building, customer conversations, and business growth.",
        "activities": [
            _a("07:00", "Wake up", None, "Routine", kind="wake"),
            _a("07:30", "Workout", 45, "Health", "medium"),
            _a("08:30", "Plan top 3 priorities", 15, "Work", "high"),
            _a("09:00", "Product building (deep work)", 180, "Work", "high"),
            _a("12:00", "Lunch", 60, "Meal", kind="lunch"),
            _a("13:00", "Customer interviews", 60, "Work", "high", fixed=True),
            _a("14:00", "Team sync", 30, "Work", "medium", fixed=True),
            _a("14:30", "Growth & sales", 150, "Work", "high"),
            _a("17:00", "Metrics review", 30, "Work", "medium"),
            _a("19:00", "Dinner", 60, "Meal", kind="dinner"),
            _a("20:00", "Founder reading & learning", 45, "Learning", "low"),
            _a("23:00", "Bedtime", None, "Routine", kind="bedtime"),
        ],
    },
    {
        "key": "builtin:job_seeker",
        "name": "Job Seeker",
        "icon": ":material/work:",
        "description": "Applications, interview preparation, and skill development.",
        "activities": [
            _a("07:00", "Wake up", None, "Routine", kind="wake"),
            _a("07:30", "Morning walk", 30, "Health", "medium"),
            _a("08:30", "Job search & applications", 120, "Career", "high"),
            _a("10:30", "Skill development", 90, "Learning", "high"),
            _a("12:00", "Lunch", 60, "Meal", kind="lunch"),
            _a("13:00", "Interview practice", 60, "Career", "high"),
            _a("14:00", "Portfolio & project work", 120, "Career", "medium"),
            _a("16:30", "Networking & outreach", 45, "Career", "medium"),
            _a("18:30", "Dinner", 60, "Meal", kind="dinner"),
            _a("20:00", "Review & plan tomorrow", 20, "Personal", "low"),
            _a("23:00", "Bedtime", None, "Routine", kind="bedtime"),
        ],
    },
    {
        "key": "builtin:learner",
        "name": "Lifelong Learner",
        "icon": ":material/menu_book:",
        "description": "Reading, study, review, and hands-on projects.",
        "activities": [
            _a("06:30", "Wake up", None, "Routine", kind="wake"),
            _a("07:00", "Reading", 45, "Learning", "medium"),
            _a("08:00", "Focused study", 90, "Learning", "high"),
            _a("10:00", "Practice & exercises", 60, "Learning", "high"),
            _a("12:00", "Lunch", 60, "Meal", kind="lunch"),
            _a("13:30", "Project work", 120, "Learning", "medium"),
            _a("16:00", "Exercise", 45, "Health", "medium"),
            _a("18:30", "Dinner", 60, "Meal", kind="dinner"),
            _a("20:00", "Review & spaced repetition", 30, "Learning", "medium"),
            _a("21:00", "Journal", 15, "Personal", "low"),
            _a("22:30", "Bedtime", None, "Routine", kind="bedtime"),
        ],
    },
    {
        "key": "builtin:artist",
        "name": "Artist & Musician",
        "icon": ":material/music_note:",
        "description": "Creative work, instrument practice, and artistic inspiration.",
        "activities": [
            _a("08:00", "Wake up", None, "Routine", kind="wake"),
            _a("08:30", "Morning pages & sketching", 30, "Creative", "medium"),
            _a("09:30", "Creative work", 180, "Creative", "high"),
            _a("12:30", "Lunch", 60, "Meal", kind="lunch"),
            _a("13:30", "Instrument practice", 90, "Creative", "high"),
            _a("15:30", "Walk & inspiration", 45, "Health", "low"),
            _a("16:30", "Theory & technique study", 60, "Learning", "medium"),
            _a("19:00", "Dinner", 60, "Meal", kind="dinner"),
            _a("20:00", "Listening, galleries & reading", 60, "Creative", "low"),
            _a("23:30", "Bedtime", None, "Routine", kind="bedtime"),
        ],
    },
    {
        "key": "builtin:balanced",
        "name": "Balanced Life",
        "icon": ":material/favorite:",
        "description": "Balance between work, health, hobbies, and rest.",
        "activities": [
            _a("07:00", "Wake up", None, "Routine", kind="wake"),
            _a("07:30", "Stretch & mindfulness", 20, "Health", "medium"),
            _a("09:00", "Focused work", 180, "Work", "high"),
            _a("12:00", "Lunch", 60, "Meal", kind="lunch"),
            _a("13:00", "Work & admin", 180, "Work", "medium"),
            _a("16:30", "Exercise", 45, "Health", "medium"),
            _a("18:30", "Dinner", 60, "Meal", kind="dinner"),
            _a("19:30", "Hobby time", 60, "Personal", "low"),
            _a("21:00", "Wind down (no screens)", 30, "Personal", "low"),
            _a("23:00", "Bedtime", None, "Routine", kind="bedtime"),
        ],
    },
]


# ---------------------------------------------------------------------------
# Data structures
# ---------------------------------------------------------------------------


@dataclass
class RoutineActivity:
    """One customizable activity of a routine."""

    name: str
    start_time: str                      # HH:MM
    duration_minutes: int | None = None  # required for activity / lunch / dinner
    category: str | None = None
    priority: str = "medium"
    is_fixed: bool = False
    kind: str = "activity"
    include: bool = True

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "RoutineActivity":
        return cls(
            name=str(data.get("name") or "").strip(),
            start_time=str(data.get("start_time") or "").strip(),
            duration_minutes=data.get("duration_minutes"),
            category=data.get("category") or None,
            priority=data.get("priority") or "medium",
            is_fixed=bool(data.get("is_fixed", False)),
            kind=data.get("kind") or "activity",
            include=bool(data.get("include", True)),
        )


@dataclass
class RoutineRequest:
    """A customized routine the user wants to apply."""

    template_key: str
    name: str
    activities: list[RoutineActivity]
    repeat_mode: str = "daily"
    weekdays: list[int] = field(default_factory=list)  # custom mode only
    start_date: date = field(default_factory=date.today)
    end_date: date | None = None


@dataclass
class PreferenceChange:
    """A Planning Preference the routine would set; applied only if approved."""

    key: str                  # wake / bedtime / lunch / dinner
    label: str
    current: str | None       # human readable, None when not configured
    proposed: str
    overwrites: bool          # True when an existing value would change


@dataclass
class ApplicationPlan:
    """Read-only preview of what applying a routine would do."""

    request: RoutineRequest
    tasks: list[tuple[RoutineActivity, TaskCreate]] = field(default_factory=list)
    skipped: list[tuple[RoutineActivity, str]] = field(default_factory=list)
    preference_changes: list[PreferenceChange] = field(default_factory=list)
    conflicts: list[str] = field(default_factory=list)
    duplicate_of: dict[str, Any] | None = None  # existing applied routine

    @property
    def activity_count(self) -> int:
        return len({id(a) for a, _ in self.tasks})


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _norm(text: str | None) -> str:
    return " ".join(str(text or "").lower().replace("&", "and").split())


def _valid_hhmm(value: str) -> bool:
    try:
        return datetime.strptime(value, "%H:%M").strftime("%H:%M") == value
    except (TypeError, ValueError):
        return False


def _fmt_range(start: str, minutes: int | None) -> str:
    if not minutes:
        return start
    return f"{start}–{calculate_end_time(start, minutes)}"


def _as_date(value: date | str | None) -> date | None:
    if value is None or isinstance(value, date):
        return value
    return date.fromisoformat(value)


def describe_repeat(repeat_mode: str, weekdays: Iterable[int] = ()) -> str:
    if repeat_mode == "custom":
        return ", ".join(WEEKDAY_SHORT[d] for d in sorted(set(weekdays))) or "Custom days"
    return REPEAT_LABELS.get(repeat_mode, repeat_mode)


# ---------------------------------------------------------------------------
# Templates (built-in + My Templates)
# ---------------------------------------------------------------------------


def list_templates(db_path=None) -> list[dict[str, Any]]:
    """Return built-in templates followed by the user's saved templates."""
    templates = [dict(t, builtin=True) for t in BUILTIN_TEMPLATES]
    conn = get_connection(db_path)
    try:
        rows = conn.execute("SELECT * FROM routine_templates ORDER BY name COLLATE NOCASE").fetchall()
    finally:
        conn.close()
    for r in rows:
        templates.append({
            "key": f"custom:{r['id']}",
            "id": r["id"],
            "name": r["name"],
            "icon": ":material/bookmark:",
            "description": r["description"] or "My saved routine.",
            "activities": json.loads(r["activities"] or "[]"),
            "builtin": False,
        })
    return templates


def get_template(template_key: str, db_path=None) -> dict[str, Any] | None:
    return next((t for t in list_templates(db_path) if t["key"] == template_key), None)


def validate_activities(activities: list[RoutineActivity]) -> None:
    """Validate the activities a user customized."""
    if not any(a.include for a in activities):
        raise ValueError("Select at least one activity.")
    for a in activities:
        if not a.include:
            continue
        if not a.name:
            raise ValueError("Activity name cannot be empty.")
        if a.kind not in ACTIVITY_KINDS:
            raise ValueError(f"Invalid activity type for '{a.name}': {a.kind}")
        if not _valid_hhmm(a.start_time):
            raise ValueError(f"'{a.name}' start time must use HH:MM format.")
        if a.priority not in PRIORITIES:
            raise ValueError(f"Invalid priority for '{a.name}': {a.priority}")
        if a.kind in ("activity", "lunch", "dinner"):
            if type(a.duration_minutes) is not int or not 0 < a.duration_minutes <= 1440:
                raise ValueError(f"'{a.name}' duration must be between 1 and 1440 minutes.")


def save_my_template(
    name: str,
    activities: list[RoutineActivity],
    description: str | None = None,
    overwrite: bool = False,
    db_path=None,
) -> str:
    """Save a customized routine under My Templates. Returns its template key."""
    name = (name or "").strip()
    if not name:
        raise ValueError("Template name cannot be empty.")
    if any(_norm(t["name"]) == _norm(name) for t in BUILTIN_TEMPLATES):
        raise ValueError(f"'{name}' is a built-in template name. Choose another name.")
    kept = [a for a in activities if a.include]
    validate_activities(kept)
    payload = json.dumps([
        {k: v for k, v in asdict(a).items() if k != "include"} for a in kept
    ])
    now = _now()
    conn = get_connection(db_path)
    try:
        with conn:
            existing = conn.execute(
                "SELECT id FROM routine_templates WHERE name = ? COLLATE NOCASE", (name,)
            ).fetchone()
            if existing and not overwrite:
                raise ValueError(f"A template named '{name}' already exists.")
            if existing:
                conn.execute(
                    "UPDATE routine_templates SET description = ?, activities = ?, updated_at = ? WHERE id = ?",
                    (description, payload, now, existing["id"]),
                )
                return f"custom:{existing['id']}"
            cur = conn.execute(
                "INSERT INTO routine_templates (name, description, activities, created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
                (name, description, payload, now, now),
            )
            return f"custom:{cur.lastrowid}"
    finally:
        conn.close()


def delete_my_template(template_id: int, db_path=None) -> None:
    """Delete a saved template. Routines already applied from it are unaffected."""
    conn = get_connection(db_path)
    try:
        with conn:
            cur = conn.execute("DELETE FROM routine_templates WHERE id = ?", (template_id,))
            if cur.rowcount == 0:
                raise ValueError(f"Template {template_id} does not exist.")
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Planning (read-only preview)
# ---------------------------------------------------------------------------


def _recurrences(req: RoutineRequest) -> list[tuple[str, str, int | None]]:
    """Map the repeat choice onto existing recurrence rules.

    Returns (task_type, recurrence_rule, recurrence_weekday) tuples. Custom
    weekdays become one weekly task per day unless they equal Mon–Fri or the
    whole week.
    """
    if req.repeat_mode == "today":
        return [("one_time", "none", None)]
    if req.repeat_mode == "daily":
        return [("recurring", "daily", None)]
    if req.repeat_mode == "weekdays":
        return [("recurring", "weekdays", None)]
    days = sorted(set(req.weekdays))
    if days == list(range(7)):
        return [("recurring", "daily", None)]
    if days == list(range(5)):
        return [("recurring", "weekdays", None)]
    return [("recurring", "weekly", d) for d in days]


def _validate_request(req: RoutineRequest) -> None:
    if not (req.name or "").strip():
        raise ValueError("Routine name cannot be empty.")
    if req.repeat_mode not in REPEAT_MODES:
        raise ValueError(f"Invalid repeat option: {req.repeat_mode}")
    if req.repeat_mode == "custom":
        if not req.weekdays:
            raise ValueError("Choose at least one day for a custom routine.")
        if any(type(d) is not int or not 0 <= d <= 6 for d in req.weekdays):
            raise ValueError("Weekdays must be integers from 0 (Mon) to 6 (Sun).")
    if req.end_date is not None and req.repeat_mode != "today" and req.end_date < req.start_date:
        raise ValueError("End date cannot be earlier than start date.")
    validate_activities(req.activities)


def _applicable_dates(req: RoutineRequest) -> list[date]:
    """Dates (within the conflict horizon) on which the routine would occur."""
    if req.repeat_mode == "today":
        return [req.start_date]
    last = req.start_date + timedelta(days=CONFLICT_HORIZON_DAYS - 1)
    if req.end_date is not None:
        last = min(last, req.end_date)
    days = []
    d = req.start_date
    while d <= last:
        wd = d.weekday()
        if (
            req.repeat_mode == "daily"
            or (req.repeat_mode == "weekdays" and wd < 5)
            or (req.repeat_mode == "custom" and wd in req.weekdays)
        ):
            days.append(d)
        d += timedelta(days=1)
    return days


def _existing_items_on(day: date, tasks: list[Task], conn) -> list[dict[str, Any]]:
    """Existing timed activities on a date, without writing occurrences."""
    iso = day.isoformat()
    rows = conn.execute(
        """
        SELECT o.task_id, t.title, o.start_time, o.end_time
        FROM task_occurrences AS o JOIN tasks AS t ON t.id = o.task_id
        WHERE o.scheduled_date = ? AND t.is_active = 1 AND o.status != 'skipped'
        """,
        (iso,),
    ).fetchall()
    items = [
        {"task_id": r["task_id"], "title": r["title"], "start": r["start_time"], "end": r["end_time"]}
        for r in rows
    ]
    covered = {
        r["task_id"]
        for r in conn.execute(
            "SELECT task_id FROM task_occurrences WHERE scheduled_date = ? OR original_date = ?",
            (iso, iso),
        ).fetchall()
    }
    for t in tasks:
        if t.id in covered:
            continue
        on_day = occurs_on_date(t, day) if t.task_type == "recurring" else t.start_date == iso
        if on_day:
            items.append({
                "task_id": t.id,
                "title": t.title,
                "start": t.preferred_time,
                "end": calculate_end_time(t.preferred_time, t.estimated_minutes),
            })
    return items


def _preference_value(prefs: PlanningPreferences, kind: str) -> tuple[str | None, int | None]:
    if kind == "wake":
        return prefs.wake_up_time, None
    if kind == "bedtime":
        return prefs.bedtime, None
    if kind == "lunch":
        return prefs.lunch_start_time, prefs.lunch_duration_minutes
    return prefs.dinner_start_time, prefs.dinner_duration_minutes


def _apply_preference_changes(
    prefs: PlanningPreferences, activities: list[RoutineActivity], approved: set[str]
) -> PlanningPreferences:
    """Return a copy of prefs with approved routine-block changes applied."""
    updated = PlanningPreferences(**asdict(prefs))
    for a in activities:
        if not a.include or a.kind not in approved or a.kind == "activity":
            continue
        if a.kind == "wake":
            updated.wake_up_time = a.start_time
        elif a.kind == "bedtime":
            updated.bedtime = a.start_time
        elif a.kind == "lunch":
            updated.lunch_start_time, updated.lunch_duration_minutes = a.start_time, a.duration_minutes
        elif a.kind == "dinner":
            updated.dinner_start_time, updated.dinner_duration_minutes = a.start_time, a.duration_minutes
    return updated


def _routine_block_duplicate(name: str, prefs: PlanningPreferences) -> str | None:
    """Reason why an activity duplicates an existing Planning Preference block."""
    words = set(_norm(name).split())
    if "lunch" in words and prefs.lunch_start_time:
        return f"Lunch is already set in Planning Preferences ({_fmt_range(prefs.lunch_start_time, prefs.lunch_duration_minutes)})."
    if "dinner" in words and prefs.dinner_start_time:
        return f"Dinner is already set in Planning Preferences ({_fmt_range(prefs.dinner_start_time, prefs.dinner_duration_minutes)})."
    if "shower" in words and prefs.shower_start_time:
        return f"Shower is already set in Planning Preferences ({prefs.shower_start_time})."
    if words & {"sleep", "bedtime"} or _norm(name) in {"wake up", "wake-up", "wakeup"}:
        return "Sleep and wake-up are managed by your Planning Preferences."
    for cr in prefs.custom_routines or []:
        if _norm(cr.get("title")) == _norm(name):
            return f"'{cr.get('title')}' already exists as a daily routine in Planning Preferences."
    return None


def _outside_waking_hours(start: str, minutes: int, prefs: PlanningPreferences) -> bool:
    w = _time_to_minutes(prefs.wake_up_time)
    b = _time_to_minutes(prefs.bedtime)
    if b <= w:
        b += 1440
    s = _time_to_minutes(start)
    return not any(w <= s + shift and s + shift + minutes <= b for shift in (0, 1440))


def build_application_plan(
    req: RoutineRequest,
    approved_preferences: Iterable[str] = (),
    db_path=None,
) -> ApplicationPlan:
    """Preview what applying `req` would do. Never writes to the database."""
    req.start_date = _as_date(req.start_date)
    req.end_date = _as_date(req.end_date)
    _validate_request(req)
    approved = set(approved_preferences)
    plan = ApplicationPlan(request=req)
    prefs = get_preferences(db_path=db_path)
    included = [a for a in req.activities if a.include]

    # 1. Routine blocks -> Planning Preferences (never duplicated as tasks).
    for a in included:
        if a.kind == "activity":
            continue
        cur_start, cur_dur = _preference_value(prefs, a.kind)
        proposed = a.start_time if a.kind in ("wake", "bedtime") else _fmt_range(a.start_time, a.duration_minutes)
        current = None
        if cur_start:
            current = cur_start if a.kind in ("wake", "bedtime") else _fmt_range(cur_start, cur_dur)
        if current == proposed:
            plan.skipped.append((a, f"Matches your Planning Preferences ({current})."))
            continue
        plan.preference_changes.append(PreferenceChange(
            key=a.kind,
            label=KIND_LABELS[a.kind],
            current=current,
            proposed=proposed,
            overwrites=current is not None,
        ))
        if a.kind not in approved:
            reason = f"Keeps your current {KIND_LABELS[a.kind].lower()} ({current})." if current else "Not added (not approved)."
            plan.skipped.append((a, reason))

    effective_prefs = _apply_preference_changes(prefs, included, approved)

    # 2. Activities -> tasks, skipping duplicates of routine blocks and tasks.
    dates = _applicable_dates(req)
    existing_tasks = list_tasks(db_path=db_path)
    conn = get_connection(db_path)
    try:
        existing_by_date = {d: _existing_items_on(d, existing_tasks, conn) for d in dates}
    finally:
        conn.close()

    recurrences = _recurrences(req)
    candidates: list[RoutineActivity] = []
    for a in included:
        if a.kind != "activity":
            continue
        reason = _routine_block_duplicate(a.name, effective_prefs)
        if reason is None:
            for d in dates:
                same = next((i for i in existing_by_date[d] if _norm(i["title"]) == _norm(a.name)), None)
                if same:
                    reason = f"'{same['title']}' is already scheduled on {d:%a %b %d}."
                    break
        if reason is None and any(_norm(c.name) == _norm(a.name) for c in candidates):
            reason = "Listed more than once in this routine."
        if reason:
            plan.skipped.append((a, reason))
            continue
        candidates.append(a)
        description = f"From routine: {req.name.strip()}"
        for task_type, rule, weekday in recurrences:
            plan.tasks.append((a, TaskCreate(
                title=a.name,
                description=description,
                category=a.category,
                priority=a.priority,
                estimated_minutes=a.duration_minutes,
                task_type=task_type,
                recurrence_rule=rule,
                recurrence_weekday=weekday,
                preferred_time=a.start_time,
                start_date=req.start_date.isoformat(),
                end_date=req.end_date.isoformat() if req.end_date and task_type == "recurring" else None,
                is_fixed=a.is_fixed,
            )))

    # 3. Conflicts: waking hours, routine blocks, existing tasks, each other.
    found: dict[str, list[date]] = {}

    def note(message: str, day: date | None) -> None:
        found.setdefault(message, [])
        if day is not None:
            found[message].append(day)

    blocks = []
    for label, start, minutes in (
        ("Lunch", effective_prefs.lunch_start_time, effective_prefs.lunch_duration_minutes),
        ("Dinner", effective_prefs.dinner_start_time, effective_prefs.dinner_duration_minutes),
        ("Shower", effective_prefs.shower_start_time, effective_prefs.shower_duration_minutes),
    ):
        if start and minutes:
            blocks.append((label, start, minutes))
    for cr in effective_prefs.custom_routines or []:
        if cr.get("start_time") and cr.get("duration_minutes"):
            blocks.append((cr.get("title", "Routine"), cr["start_time"], cr["duration_minutes"]))

    def interval(start: str, minutes: int) -> tuple[int, int]:
        s = _time_to_minutes(start)
        return s, (s + minutes) % 1440

    for i, a in enumerate(candidates):
        a_rng = _fmt_range(a.start_time, a.duration_minutes)
        sa, ea = interval(a.start_time, a.duration_minutes)
        if _outside_waking_hours(a.start_time, a.duration_minutes, effective_prefs):
            note(f"{a.name} ({a_rng}) is outside your waking hours "
                 f"({effective_prefs.wake_up_time}–{effective_prefs.bedtime}).", None)
        for label, b_start, b_min in blocks:
            if _intervals_overlap(sa, ea, *interval(b_start, b_min)):
                note(f"{a.name} ({a_rng}) overlaps {label} ({_fmt_range(b_start, b_min)}).", None)
        for b in candidates[i + 1:]:
            if _intervals_overlap(sa, ea, *interval(b.start_time, b.duration_minutes)):
                note(f"{a.name} ({a_rng}) overlaps {b.name} "
                     f"({_fmt_range(b.start_time, b.duration_minutes)}) in this routine.", None)
        for d in dates:
            for item in existing_by_date[d]:
                if not item["start"] or not item["end"]:
                    continue
                if _intervals_overlap(sa, ea, _time_to_minutes(item["start"]), _time_to_minutes(item["end"])):
                    note(f"{a.name} ({a_rng}) overlaps existing '{item['title']}' "
                         f"({item['start']}–{item['end']})", d)

    for message, days in found.items():
        if days:
            first = min(days)
            more = f" and {len(days) - 1} more day(s)" if len(days) > 1 else ""
            message = f"{message} on {first:%a %b %d}{more}."
        plan.conflicts.append(message)

    # 4. Accidental duplicate application of the same template.
    for r in list_applied_routines(db_path=db_path):
        if r["template_key"] != req.template_key or r["status"] == "removed":
            continue
        r_start = date.fromisoformat(r["start_date"])
        r_end = date.fromisoformat(r["end_date"]) if r["end_date"] else None
        if r["repeat_mode"] == "today":
            r_end = r_start
        new_end = req.start_date if req.repeat_mode == "today" else req.end_date
        if (r_end is None or req.start_date <= r_end) and (new_end is None or r_start <= new_end):
            plan.duplicate_of = r
            break

    return plan


# ---------------------------------------------------------------------------
# Apply / undo
# ---------------------------------------------------------------------------


def apply_routine(
    req: RoutineRequest,
    approved_preferences: Iterable[str] = (),
    acknowledge_conflicts: bool = False,
    allow_duplicate: bool = False,
    db_path=None,
) -> int:
    """Atomically apply a customized routine. Returns the applied routine id."""
    approved = set(approved_preferences)
    plan = build_application_plan(req, approved, db_path=db_path)
    if plan.duplicate_of and not allow_duplicate:
        raise ValueError(
            f"'{plan.duplicate_of['name']}' is already applied for an overlapping period. "
            "Confirm to apply it again."
        )
    if plan.conflicts and not acknowledge_conflicts:
        raise ValueError("This routine has scheduling conflicts. Review and confirm them before applying.")

    approved_changes = {c.key for c in plan.preference_changes} & approved
    if not plan.tasks and not approved_changes:
        raise ValueError("Nothing to apply: every selected activity already exists or was not approved.")

    prefs_before = get_preferences(db_path=db_path)
    new_prefs = None
    backup = None
    if approved_changes:
        new_prefs = _apply_preference_changes(prefs_before, req.activities, approved_changes)
        validate_preferences(new_prefs)
        backup = json.dumps({
            f: getattr(prefs_before, f) for k in approved_changes for f in PREFERENCE_FIELDS[k]
        })

    snapshot = json.dumps([asdict(a) for a in req.activities if a.include])
    now = _now()
    conn = get_connection(db_path)
    try:
        with conn:
            cur = conn.execute(
                """
                INSERT INTO applied_routines (
                    template_key, name, repeat_mode, weekdays, start_date, end_date,
                    activities, preferences_backup, applied_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    req.template_key,
                    req.name.strip(),
                    req.repeat_mode,
                    json.dumps(sorted(set(req.weekdays)) if req.repeat_mode == "custom" else []),
                    req.start_date.isoformat(),
                    req.end_date.isoformat() if req.end_date and req.repeat_mode != "today" else None,
                    snapshot,
                    backup,
                    now,
                    now,
                ),
            )
            routine_id = cur.lastrowid
            for _, task_data in plan.tasks:
                task_id = insert_task(conn, task_data)
                conn.execute(
                    "INSERT INTO applied_routine_tasks (applied_routine_id, task_id) VALUES (?, ?)",
                    (routine_id, task_id),
                )
            if new_prefs is not None:
                write_preferences(conn, new_prefs)
        return routine_id
    finally:
        conn.close()


def _history_count(conn, routine_id: int) -> int:
    return conn.execute(
        """
        SELECT COUNT(*) FROM task_occurrences o
        JOIN applied_routine_tasks l ON l.task_id = o.task_id
        WHERE l.applied_routine_id = ? AND o.status IN ('completed', 'skipped')
        """,
        (routine_id,),
    ).fetchone()[0]


def undo_apply(routine_id: int, db_path=None) -> None:
    """Completely undo an application that has no recorded history yet.

    Deletes the routine's tasks and restores any Planning Preferences it
    changed. Once an activity was completed or skipped, use remove_routine().
    """
    routine = get_applied_routine(routine_id, db_path=db_path)
    if routine is None:
        raise ValueError(f"Applied routine {routine_id} does not exist.")
    restored_prefs = None
    if routine["preferences_backup"]:
        restored_prefs = get_preferences(db_path=db_path)
        for f, v in json.loads(routine["preferences_backup"]).items():
            setattr(restored_prefs, f, v)
    conn = get_connection(db_path)
    try:
        with conn:
            if _history_count(conn, routine_id):
                raise ValueError("This routine already has completed or skipped activities. Use Remove instead.")
            conn.execute(
                "DELETE FROM tasks WHERE id IN (SELECT task_id FROM applied_routine_tasks WHERE applied_routine_id = ?)",
                (routine_id,),
            )
            if restored_prefs is not None:
                write_preferences(conn, restored_prefs)
            conn.execute("DELETE FROM applied_routines WHERE id = ?", (routine_id,))
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Applied routine management
# ---------------------------------------------------------------------------


def _routine_from_row(row, conn) -> dict[str, Any]:
    r = dict(row)
    r["weekdays"] = json.loads(r["weekdays"] or "[]")
    r["activities"] = json.loads(r["activities"] or "[]")
    r["repeat_label"] = describe_repeat(r["repeat_mode"], r["weekdays"])
    r["task_ids"] = [
        x["task_id"] for x in conn.execute(
            "SELECT task_id FROM applied_routine_tasks WHERE applied_routine_id = ? ORDER BY task_id",
            (r["id"],),
        ).fetchall()
    ]
    r["completed_count"] = conn.execute(
        """
        SELECT COUNT(*) FROM task_occurrences o
        JOIN applied_routine_tasks l ON l.task_id = o.task_id
        WHERE l.applied_routine_id = ? AND o.status = 'completed'
        """,
        (r["id"],),
    ).fetchone()[0]
    r["has_history"] = _history_count(conn, r["id"]) > 0
    return r


def list_applied_routines(include_removed: bool = False, db_path=None) -> list[dict[str, Any]]:
    sql = "SELECT * FROM applied_routines"
    if not include_removed:
        sql += " WHERE status != 'removed'"
    sql += " ORDER BY applied_at DESC, id DESC"
    conn = get_connection(db_path)
    try:
        return [_routine_from_row(r, conn) for r in conn.execute(sql).fetchall()]
    finally:
        conn.close()


def get_applied_routine(routine_id: int, db_path=None) -> dict[str, Any] | None:
    conn = get_connection(db_path)
    try:
        row = conn.execute("SELECT * FROM applied_routines WHERE id = ?", (routine_id,)).fetchone()
        return _routine_from_row(row, conn) if row else None
    finally:
        conn.close()


def get_routine_for_task(task_id: int, db_path=None) -> dict[str, Any] | None:
    """Return the applied routine a task originated from, if any."""
    conn = get_connection(db_path)
    try:
        row = conn.execute(
            """
            SELECT r.* FROM applied_routines r
            JOIN applied_routine_tasks l ON l.applied_routine_id = r.id
            WHERE l.task_id = ?
            """,
            (task_id,),
        ).fetchone()
        return _routine_from_row(row, conn) if row else None
    finally:
        conn.close()


def get_current_routine_tasks(routine_id: int, on_date: date | None = None, db_path=None) -> list[Task]:
    """Tasks of the routine's current segment (not ended before on_date)."""
    on_date = on_date or date.today()
    routine = get_applied_routine(routine_id, db_path=db_path)
    if routine is None:
        raise ValueError(f"Applied routine {routine_id} does not exist.")
    tasks = [get_task(tid, db_path) for tid in routine["task_ids"]]
    current = []
    for t in tasks:
        if t is None or not t.is_active:
            continue
        if t.task_type == "one_time":
            current.append(t)
        elif t.end_date is None or date.fromisoformat(t.end_date) >= on_date:
            current.append(t)
    return sorted(current, key=lambda t: (t.preferred_time or "", t.id))


def _task_snapshot(task: Task) -> dict[str, Any]:
    return {
        "title": task.title,
        "description": task.description,
        "category": task.category,
        "priority": task.priority,
        "estimated_minutes": task.estimated_minutes,
        "task_type": task.task_type,
        "recurrence_rule": task.recurrence_rule,
        "recurrence_weekday": task.recurrence_weekday,
        "preferred_time": task.preferred_time,
        "start_date": task.start_date,
        "end_date": task.end_date,
        "is_fixed": task.is_fixed,
        "earliest_start_time": task.earliest_start_time,
        "latest_end_time": task.latest_end_time,
        "goal_id": task.goal_id,
    }


def _end_task_from(conn, task: Task, from_date: date) -> None:
    """Stop a task from from_date on while keeping its history.

    Deletes pending occurrences on/after from_date. Completed and skipped
    occurrences are never touched. A task that had not started and has no
    history is deleted; otherwise its date range ends before from_date.
    """
    iso = from_date.isoformat()
    conn.execute(
        "DELETE FROM task_occurrences WHERE task_id = ? AND status = 'pending' AND scheduled_date >= ?",
        (task.id, iso),
    )
    history = conn.execute(
        "SELECT MAX(scheduled_date) FROM task_occurrences WHERE task_id = ? AND status IN ('completed', 'skipped')",
        (task.id,),
    ).fetchone()[0]
    remaining = conn.execute(
        "SELECT COUNT(*) FROM task_occurrences WHERE task_id = ?", (task.id,)
    ).fetchone()[0]
    starts_later = task.start_date is None or task.start_date >= iso
    if starts_later and not remaining:
        conn.execute("DELETE FROM tasks WHERE id = ?", (task.id,))
        return
    if task.task_type != "recurring":
        return
    new_end = from_date - timedelta(days=1)
    if history and history >= iso:
        new_end = date.fromisoformat(history)
    if task.start_date and new_end < date.fromisoformat(task.start_date):
        new_end = date.fromisoformat(task.start_date)
    if task.end_date is None or date.fromisoformat(task.end_date) > new_end:
        conn.execute("UPDATE tasks SET end_date = ? WHERE id = ?", (new_end.isoformat(), task.id))


def pause_routine(
    routine_id: int,
    from_date: date | None = None,
    resume_on: date | None = None,
    db_path=None,
) -> None:
    """Pause a recurring routine from from_date (default today).

    Future pending occurrences are removed; history is preserved. If
    resume_on is given, the routine resumes automatically on that date.
    """
    from_date = _as_date(from_date) or date.today()
    resume_on = _as_date(resume_on)
    routine = get_applied_routine(routine_id, db_path=db_path)
    if routine is None:
        raise ValueError(f"Applied routine {routine_id} does not exist.")
    if routine["status"] != "active":
        raise ValueError("Only active routines can be paused.")
    if routine["repeat_mode"] == "today":
        raise ValueError("A one-day routine cannot be paused. Remove it instead.")
    if resume_on is not None and resume_on <= from_date:
        raise ValueError("Resume date must be after the pause date.")

    current = get_current_routine_tasks(routine_id, on_date=from_date, db_path=db_path)
    snapshot = json.dumps([_task_snapshot(t) for t in current])
    conn = get_connection(db_path)
    try:
        with conn:
            for t in current:
                _end_task_from(conn, t, from_date)
            conn.execute(
                """
                UPDATE applied_routines
                SET status = 'paused', paused_from = ?, paused_until = ?, resume_snapshot = ?, updated_at = ?
                WHERE id = ?
                """,
                (from_date.isoformat(), resume_on.isoformat() if resume_on else None, snapshot, _now(), routine_id),
            )
    finally:
        conn.close()


def resume_routine(routine_id: int, on_date: date | None = None, db_path=None) -> None:
    """Resume a paused routine from on_date (default today) as a new task segment."""
    on_date = _as_date(on_date) or date.today()
    routine = get_applied_routine(routine_id, db_path=db_path)
    if routine is None:
        raise ValueError(f"Applied routine {routine_id} does not exist.")
    if routine["status"] != "paused":
        raise ValueError("Only paused routines can be resumed.")
    if routine["end_date"] and on_date > date.fromisoformat(routine["end_date"]):
        raise ValueError("This routine's end date has already passed.")

    conn = get_connection(db_path)
    try:
        with conn:
            for snap in json.loads(routine["resume_snapshot"] or "[]"):
                start = max(on_date, date.fromisoformat(snap["start_date"])) if snap["start_date"] else on_date
                if snap["end_date"] and start > date.fromisoformat(snap["end_date"]):
                    continue
                snap["start_date"] = start.isoformat()
                task_id = insert_task(conn, TaskCreate(**snap))
                conn.execute(
                    "INSERT INTO applied_routine_tasks (applied_routine_id, task_id) VALUES (?, ?)",
                    (routine_id, task_id),
                )
            conn.execute(
                """
                UPDATE applied_routines
                SET status = 'active', paused_from = NULL, paused_until = NULL, resume_snapshot = NULL, updated_at = ?
                WHERE id = ?
                """,
                (_now(), routine_id),
            )
    finally:
        conn.close()


def resume_due_routines(today: date | None = None, db_path=None) -> list[int]:
    """Resume paused routines whose scheduled resume date has arrived."""
    today = _as_date(today) or date.today()
    resumed = []
    for r in list_applied_routines(db_path=db_path):
        if r["status"] == "paused" and r["paused_until"] and date.fromisoformat(r["paused_until"]) <= today:
            try:
                resume_routine(r["id"], on_date=date.fromisoformat(r["paused_until"]), db_path=db_path)
                resumed.append(r["id"])
            except ValueError:
                continue
    return resumed


def remove_routine(routine_id: int, from_date: date | None = None, db_path=None) -> None:
    """Remove a routine's future schedule from from_date (default today).

    Completed and skipped occurrences, past occurrences, and unrelated tasks
    are preserved. The routine stays in the list as 'removed' for reference.
    """
    from_date = _as_date(from_date) or date.today()
    routine = get_applied_routine(routine_id, db_path=db_path)
    if routine is None:
        raise ValueError(f"Applied routine {routine_id} does not exist.")
    if routine["status"] == "removed":
        raise ValueError("This routine was already removed.")
    current = []
    if routine["status"] == "active":
        current = get_current_routine_tasks(routine_id, on_date=from_date, db_path=db_path)
    conn = get_connection(db_path)
    try:
        with conn:
            for t in current:
                _end_task_from(conn, t, from_date)
            conn.execute(
                """
                UPDATE applied_routines
                SET status = 'removed', removed_at = ?, paused_until = NULL, resume_snapshot = NULL, updated_at = ?
                WHERE id = ?
                """,
                (_now(), _now(), routine_id),
            )
    finally:
        conn.close()


def rename_applied_routine(routine_id: int, name: str, db_path=None) -> None:
    name = (name or "").strip()
    if not name:
        raise ValueError("Routine name cannot be empty.")
    conn = get_connection(db_path)
    try:
        with conn:
            cur = conn.execute(
                "UPDATE applied_routines SET name = ?, updated_at = ? WHERE id = ?", (name, _now(), routine_id)
            )
            if cur.rowcount == 0:
                raise ValueError(f"Applied routine {routine_id} does not exist.")
    finally:
        conn.close()


ROUTINE_TASK_EDITABLE = {"title", "preferred_time", "estimated_minutes", "priority", "is_fixed", "category"}


def update_routine_activity(routine_id: int, task_id: int, changes: dict[str, Any], db_path=None) -> Task:
    """Edit one activity of an applied routine via the existing update_task()."""
    routine = get_applied_routine(routine_id, db_path=db_path)
    if routine is None or task_id not in routine["task_ids"]:
        raise ValueError("That activity does not belong to this routine.")
    unknown = set(changes) - ROUTINE_TASK_EDITABLE
    if unknown:
        raise ValueError(f"Unsupported routine activity fields: {sorted(unknown)}")
    return update_task(task_id, changes, db_path=db_path)
