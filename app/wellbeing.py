"""Daily Reflection and Daily Wellbeing checklist operations for Tempo.

Wellbeing data is personal. It is stored only in the local SQLite database,
kept separate from task completion and productivity metrics, and is never
included in the AI planning context or sent to external AI APIs.

Missing vs. unchecked:
- A date with no reflection row has *no record* (mood/energy are None).
- A checklist item with no row for a date is *not recorded* (is_checked None),
  which is different from a recorded but unchecked item (is_checked False).

The range functions at the bottom are the building blocks for the weekly and
monthly Personal Analytics planned for Part 12.
"""

from __future__ import annotations

import sqlite3
from datetime import date, datetime, timedelta
from typing import Any

from app.database import DEFAULT_WELLBEING_ITEMS, get_connection
from app.models import DailyReflection, WellbeingItem

__all__ = [
    "DEFAULT_WELLBEING_ITEMS",
    "validate_reflection",
    "get_reflection",
    "save_reflection",
    "delete_reflection",
    "list_reflections",
    "list_wellbeing_items",
    "add_wellbeing_item",
    "update_wellbeing_item",
    "delete_wellbeing_item",
    "get_daily_checklist",
    "save_daily_checklist",
    "list_wellbeing_checks",
    "get_wellbeing_daily_series",
    "summarize_wellbeing",
    "get_weekly_wellbeing_summary",
]


def _iso(value: date | str, field_name: str = "date") -> str:
    """Normalize a date or YYYY-MM-DD string to a YYYY-MM-DD string."""
    if isinstance(value, datetime):
        value = value.date()
    if isinstance(value, date):
        return value.isoformat()
    try:
        return date.fromisoformat(str(value)).isoformat()
    except ValueError:
        raise ValueError(f"{field_name} must use YYYY-MM-DD format.") from None


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _clean_text(value: str | None) -> str | None:
    if value is None:
        return None
    value = str(value).strip()
    return value or None


def _validate_score(value: Any, field_name: str, required: bool) -> None:
    if value is None:
        if required:
            raise ValueError(f"{field_name} is required.")
        return
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 10:
        raise ValueError(f"{field_name} must be a whole number between 1 and 10.")


# ---------------------------------------------------------------------------
# Daily Reflection
# ---------------------------------------------------------------------------


def validate_reflection(reflection: DailyReflection) -> None:
    """Validate a reflection. Only the date and mood are required."""
    _iso(reflection.reflection_date, "Reflection date")
    _validate_score(reflection.mood, "Mood", required=True)
    _validate_score(reflection.energy, "Energy level", required=False)


def _reflection_from_row(row: sqlite3.Row) -> DailyReflection:
    return DailyReflection(
        id=row["id"],
        reflection_date=row["reflection_date"],
        mood=row["mood"],
        energy=row["energy"],
        went_well=row["went_well"],
        improve_tomorrow=row["improve_tomorrow"],
        notes=row["notes"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def get_reflection(target_date: date | str, db_path=None) -> DailyReflection | None:
    """Return the reflection for a date, or None when nothing was recorded."""
    conn = get_connection(db_path)
    try:
        row = conn.execute(
            "SELECT * FROM daily_reflections WHERE reflection_date = ?",
            (_iso(target_date),),
        ).fetchone()
        return _reflection_from_row(row) if row else None
    finally:
        conn.close()


def save_reflection(reflection: DailyReflection, db_path=None) -> DailyReflection:
    """Create or update the single reflection for reflection.reflection_date."""
    validate_reflection(reflection)
    day = _iso(reflection.reflection_date, "Reflection date")
    now = _now()
    conn = get_connection(db_path)
    try:
        with conn:
            conn.execute(
                """
                INSERT INTO daily_reflections
                    (reflection_date, mood, energy, went_well, improve_tomorrow, notes, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (reflection_date) DO UPDATE SET
                    mood = excluded.mood,
                    energy = excluded.energy,
                    went_well = excluded.went_well,
                    improve_tomorrow = excluded.improve_tomorrow,
                    notes = excluded.notes,
                    updated_at = excluded.updated_at
                """,
                (
                    day,
                    reflection.mood,
                    reflection.energy,
                    _clean_text(reflection.went_well),
                    _clean_text(reflection.improve_tomorrow),
                    _clean_text(reflection.notes),
                    now,
                    now,
                ),
            )
    finally:
        conn.close()
    return get_reflection(day, db_path=db_path)


def delete_reflection(target_date: date | str, db_path=None) -> bool:
    """Delete the reflection for a date. Returns True if a record was removed."""
    conn = get_connection(db_path)
    try:
        with conn:
            cur = conn.execute(
                "DELETE FROM daily_reflections WHERE reflection_date = ?",
                (_iso(target_date),),
            )
        return cur.rowcount > 0
    finally:
        conn.close()


def list_reflections(start_date: date | str, end_date: date | str, db_path=None) -> list[DailyReflection]:
    """Return recorded reflections in [start_date, end_date], oldest first."""
    conn = get_connection(db_path)
    try:
        rows = conn.execute(
            "SELECT * FROM daily_reflections WHERE reflection_date BETWEEN ? AND ? ORDER BY reflection_date",
            (_iso(start_date), _iso(end_date)),
        ).fetchall()
        return [_reflection_from_row(r) for r in rows]
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Wellbeing checklist items (customizable in Planning Preferences)
# ---------------------------------------------------------------------------


def _item_from_row(row: sqlite3.Row) -> WellbeingItem:
    return WellbeingItem(
        id=row["id"],
        label=row["label"],
        sort_order=row["sort_order"],
        is_active=bool(row["is_active"]),
    )


def _clean_label(label: str) -> str:
    cleaned = _clean_text(label)
    if not cleaned:
        raise ValueError("Checklist item cannot be empty.")
    return cleaned


def list_wellbeing_items(include_inactive: bool = False, db_path=None) -> list[WellbeingItem]:
    """Return checklist items in display order."""
    sql = "SELECT * FROM wellbeing_items"
    if not include_inactive:
        sql += " WHERE is_active = 1"
    sql += " ORDER BY sort_order, id"
    conn = get_connection(db_path)
    try:
        return [_item_from_row(r) for r in conn.execute(sql).fetchall()]
    finally:
        conn.close()


def add_wellbeing_item(label: str, db_path=None) -> WellbeingItem:
    """Append a new active checklist item."""
    cleaned = _clean_label(label)
    conn = get_connection(db_path)
    try:
        with conn:
            next_order = conn.execute(
                "SELECT COALESCE(MAX(sort_order), -1) + 1 FROM wellbeing_items"
            ).fetchone()[0]
            cur = conn.execute(
                "INSERT INTO wellbeing_items (label, sort_order) VALUES (?, ?)",
                (cleaned, next_order),
            )
            row = conn.execute("SELECT * FROM wellbeing_items WHERE id = ?", (cur.lastrowid,)).fetchone()
        return _item_from_row(row)
    finally:
        conn.close()


def update_wellbeing_item(item_id: int, label: str, db_path=None) -> WellbeingItem:
    """Rename a checklist item. Past records keep their original label snapshot."""
    cleaned = _clean_label(label)
    conn = get_connection(db_path)
    try:
        with conn:
            cur = conn.execute(
                "UPDATE wellbeing_items SET label = ?, updated_at = ? WHERE id = ?",
                (cleaned, _now(), item_id),
            )
            if cur.rowcount == 0:
                raise ValueError(f"Checklist item {item_id} does not exist.")
            row = conn.execute("SELECT * FROM wellbeing_items WHERE id = ?", (item_id,)).fetchone()
        return _item_from_row(row)
    finally:
        conn.close()


def delete_wellbeing_item(item_id: int, db_path=None) -> str:
    """Remove an item from the checklist while preserving history.

    Items with recorded history are deactivated ("archived") so past records
    stay intact; items that were never recorded are deleted outright.
    """
    conn = get_connection(db_path)
    try:
        with conn:
            exists = conn.execute("SELECT 1 FROM wellbeing_items WHERE id = ?", (item_id,)).fetchone()
            if not exists:
                raise ValueError(f"Checklist item {item_id} does not exist.")
            has_history = conn.execute(
                "SELECT 1 FROM daily_wellbeing_checks WHERE item_id = ? LIMIT 1", (item_id,)
            ).fetchone()
            if has_history:
                conn.execute(
                    "UPDATE wellbeing_items SET is_active = 0, updated_at = ? WHERE id = ?",
                    (_now(), item_id),
                )
                return "archived"
            conn.execute("DELETE FROM wellbeing_items WHERE id = ?", (item_id,))
            return "deleted"
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Daily checklist state
# ---------------------------------------------------------------------------


def get_daily_checklist(target_date: date | str, db_path=None) -> dict[str, Any]:
    """Return the checklist for a date.

    Includes every active item plus any archived item that was recorded on
    that date. Each item's is_checked is True/False when recorded and None
    when there is no record for that date.
    """
    day = _iso(target_date)
    conn = get_connection(db_path)
    try:
        rows = conn.execute(
            """
            SELECT i.id, i.label, i.sort_order, i.is_active,
                   c.is_checked, c.item_label
            FROM wellbeing_items i
            LEFT JOIN daily_wellbeing_checks c
                   ON c.item_id = i.id AND c.check_date = ?
            WHERE i.is_active = 1 OR c.id IS NOT NULL
            ORDER BY i.sort_order, i.id
            """,
            (day,),
        ).fetchall()
    finally:
        conn.close()

    items = [
        {
            "item_id": r["id"],
            # Archived items show the label as it was recorded that day.
            "label": r["label"] if r["is_active"] else (r["item_label"] or r["label"]),
            "is_active": bool(r["is_active"]),
            "is_checked": None if r["is_checked"] is None else bool(r["is_checked"]),
        }
        for r in rows
    ]
    return {
        "date": day,
        "recorded": any(i["is_checked"] is not None for i in items),
        "items": items,
        "checked_count": sum(1 for i in items if i["is_checked"]),
        "total": len(items),
    }


def save_daily_checklist(target_date: date | str, states: dict[int, bool], db_path=None) -> dict[str, Any]:
    """Record checked/unchecked states for a date (upsert per item).

    Pass the state of every displayed item so the whole day is recorded and
    unchecked items are stored explicitly rather than left missing.
    """
    day = _iso(target_date)
    now = _now()
    conn = get_connection(db_path)
    try:
        with conn:
            labels = {
                r["id"]: r["label"]
                for r in conn.execute("SELECT id, label FROM wellbeing_items").fetchall()
            }
            for item_id, checked in states.items():
                if item_id not in labels:
                    raise ValueError(f"Checklist item {item_id} does not exist.")
                conn.execute(
                    """
                    INSERT INTO daily_wellbeing_checks (check_date, item_id, item_label, is_checked, updated_at)
                    VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT (check_date, item_id) DO UPDATE SET
                        is_checked = excluded.is_checked,
                        updated_at = excluded.updated_at
                    """,
                    (day, item_id, labels[item_id], 1 if checked else 0, now),
                )
    finally:
        conn.close()
    return get_daily_checklist(day, db_path=db_path)


def list_wellbeing_checks(start_date: date | str, end_date: date | str, db_path=None) -> list[dict[str, Any]]:
    """Return raw recorded checklist rows in [start_date, end_date]."""
    conn = get_connection(db_path)
    try:
        rows = conn.execute(
            """
            SELECT check_date, item_id, item_label, is_checked
            FROM daily_wellbeing_checks
            WHERE check_date BETWEEN ? AND ?
            ORDER BY check_date, item_id
            """,
            (_iso(start_date), _iso(end_date)),
        ).fetchall()
        return [
            {
                "date": r["check_date"],
                "item_id": r["item_id"],
                "label": r["item_label"],
                "is_checked": bool(r["is_checked"]),
            }
            for r in rows
        ]
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Range retrieval for future weekly / monthly analytics (Part 12)
# ---------------------------------------------------------------------------


def get_wellbeing_daily_series(start_date: date | str, end_date: date | str, db_path=None) -> list[dict[str, Any]]:
    """Return one entry per calendar day in the range, including missing days.

    Days without a reflection have mood/energy None; days without a checklist
    record have checklist_recorded False and checked_count None.
    """
    start = date.fromisoformat(_iso(start_date))
    end = date.fromisoformat(_iso(end_date))
    if end < start:
        raise ValueError("end_date must not be before start_date.")

    reflections = {r.reflection_date: r for r in list_reflections(start, end, db_path=db_path)}
    checks_by_day: dict[str, list[dict[str, Any]]] = {}
    for c in list_wellbeing_checks(start, end, db_path=db_path):
        checks_by_day.setdefault(c["date"], []).append(c)

    series = []
    day = start
    while day <= end:
        key = day.isoformat()
        refl = reflections.get(key)
        checks = checks_by_day.get(key)
        series.append({
            "date": key,
            "has_reflection": refl is not None,
            "mood": refl.mood if refl else None,
            "energy": refl.energy if refl else None,
            "checklist_recorded": checks is not None,
            "checked_count": sum(1 for c in checks if c["is_checked"]) if checks else None,
            "recorded_item_count": len(checks) if checks else None,
            "checked_item_ids": [c["item_id"] for c in checks if c["is_checked"]] if checks else [],
        })
        day += timedelta(days=1)
    return series


def summarize_wellbeing(start_date: date | str, end_date: date | str, db_path=None) -> dict[str, Any]:
    """Aggregate reflections and checklist records over a date range.

    Averages only use days that were actually recorded; missing days are
    never counted as zero.
    """
    series = get_wellbeing_daily_series(start_date, end_date, db_path=db_path)
    moods = [d["mood"] for d in series if d["mood"] is not None]
    energies = [d["energy"] for d in series if d["energy"] is not None]

    per_item: dict[int, dict[str, Any]] = {}
    for c in list_wellbeing_checks(start_date, end_date, db_path=db_path):
        entry = per_item.setdefault(
            c["item_id"], {"item_id": c["item_id"], "label": c["label"], "checked_days": 0, "recorded_days": 0}
        )
        entry["label"] = c["label"]  # latest snapshot in the range
        entry["recorded_days"] += 1
        entry["checked_days"] += 1 if c["is_checked"] else 0

    return {
        "start_date": series[0]["date"],
        "end_date": series[-1]["date"],
        "total_days": len(series),
        "reflection_days": sum(1 for d in series if d["has_reflection"]),
        "average_mood": round(sum(moods) / len(moods), 2) if moods else None,
        "average_energy": round(sum(energies) / len(energies), 2) if energies else None,
        "checklist_days": sum(1 for d in series if d["checklist_recorded"]),
        "items": sorted(per_item.values(), key=lambda e: e["item_id"]),
        "daily": series,
    }


def get_weekly_wellbeing_summary(any_day_in_week: date | str, db_path=None) -> dict[str, Any]:
    """Summarize the Monday-to-Sunday week containing any_day_in_week."""
    day = date.fromisoformat(_iso(any_day_in_week))
    monday = day - timedelta(days=day.weekday())
    return summarize_wellbeing(monday, monday + timedelta(days=6), db_path=db_path)
