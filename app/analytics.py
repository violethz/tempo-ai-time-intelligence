"""Personal Analytics and Time Intelligence computation engine for Tempo.

All database queries in this module are read-only and strictly parameterized.
"""

from __future__ import annotations

import calendar
from datetime import date, datetime, timedelta
from typing import Any, Optional

from app.analytics_models import (
    AnalyticsReport,
    CategoryAllocation,
    DailyTimePoint,
    ExecutionMetrics,
    GoalProgressAnalytics,
    LifeBalanceMetrics,
    PeriodComparison,
    PeriodRange,
    SchedulePatterns,
    WellbeingAnalytics,
)
from app.database import get_connection
from app.models import default_is_productive
from app.profiles import get_preferences

CATEGORY_COLORS = {
    "Startup development": "#4E79A7",
    "Learning & education": "#A05195",
    "Learning": "#A05195",
    "Career development": "#00B4D8",
    "Work & Career": "#00B4D8",
    "Music & hobbies": "#E69F00",
    "Music": "#E69F00",
    "Hobbies & Leisure": "#E69F00",
    "Health & exercise": "#57A667",
    "Health & Wellbeing": "#57A667",
    "Household chores": "#8C9BAE",
    "Household Chores": "#8C9BAE",
    "Social & Family": "#F28E2B",
    "Personal Care": "#D4A5A5",
    "Transportation": "#8D6E63",
    "Rest": "#79706E",
    "Other / Uncategorized": "#A0A0A0",
}

PRODUCTIVE_KEYWORDS = {"work", "career", "startup", "entrepreneurship", "learning", "study", "code", "development"}


def get_category_color(category: str) -> str:
    """Return mapped color or deterministic palette color for a category."""
    if category in CATEGORY_COLORS:
        return CATEGORY_COLORS[category]
    cat_lower = category.lower()
    for k, color in CATEGORY_COLORS.items():
        if k.lower() in cat_lower or cat_lower in k.lower():
            return color
    palette = ["#4E79A7", "#A05195", "#00B4D8", "#E69F00", "#57A667", "#8C9BAE", "#F28E2B", "#D4A5A5", "#79706E"]
    return palette[abs(hash(category)) % len(palette)]


def is_productive_category(category: Optional[str]) -> bool:
    """Determine if an activity category is classified as productive workload."""
    if not category:
        return False
    cat = category.strip().lower()
    return any(kw in cat for kw in PRODUCTIVE_KEYWORDS)


def resolve_period_range(
    period_type: str,
    anchor_date: Optional[date] = None,
    custom_start: Optional[date] = None,
    custom_end: Optional[date] = None,
) -> PeriodRange:
    """Calculate date boundaries and labels for day, week, month, year, or custom range."""
    anchor = anchor_date or date.today()

    if period_type == "day":
        start_d = anchor
        end_d = anchor
        label = anchor.strftime("%B %d, %Y")
        prev_start = start_d - timedelta(days=1)
        prev_end = end_d - timedelta(days=1)
        days = 1

    elif period_type == "week":
        # Monday to Sunday
        start_d = anchor - timedelta(days=anchor.weekday())
        end_d = start_d + timedelta(days=6)
        if start_d.year == end_d.year and start_d.month == end_d.month:
            label = f"{start_d.strftime('%B %d')} – {end_d.strftime('%d, %Y')}"
        elif start_d.year == end_d.year:
            label = f"{start_d.strftime('%B %d')} – {end_d.strftime('%B %d, %Y')}"
        else:
            label = f"{start_d.strftime('%B %d, %Y')} – {end_d.strftime('%B %d, %Y')}"
        prev_start = start_d - timedelta(days=7)
        prev_end = end_d - timedelta(days=7)
        days = 7

    elif period_type == "month":
        start_d = anchor.replace(day=1)
        last_day = calendar.monthrange(anchor.year, anchor.month)[1]
        end_d = anchor.replace(day=last_day)
        label = anchor.strftime("%B %Y")
        prev_month_last = start_d - timedelta(days=1)
        prev_start = prev_month_last.replace(day=1)
        prev_end = prev_month_last
        days = (end_d - start_d).days + 1

    elif period_type == "year":
        start_d = date(anchor.year, 1, 1)
        end_d = date(anchor.year, 12, 31)
        label = str(anchor.year)
        prev_start = date(anchor.year - 1, 1, 1)
        prev_end = date(anchor.year - 1, 12, 31)
        days = (end_d - start_d).days + 1

    else:  # custom
        start_d = custom_start or (anchor - timedelta(days=6))
        end_d = custom_end or anchor
        if start_d > end_d:
            start_d, end_d = end_d, start_d
        days = (end_d - start_d).days + 1
        label = f"{start_d.strftime('%b %d, %Y')} – {end_d.strftime('%b %d, %Y')}"
        prev_end = start_d - timedelta(days=1)
        prev_start = prev_end - timedelta(days=days - 1)

    return PeriodRange(
        start_date=start_d.isoformat(),
        end_date=end_d.isoformat(),
        period_type=period_type,
        label=label,
        prev_start_date=prev_start.isoformat(),
        prev_end_date=prev_end.isoformat(),
        days_count=days,
    )


def _compute_planned_minutes(start_time: Optional[str], end_time: Optional[str], estimated_minutes: Optional[int]) -> int:
    """Safely calculate planned minutes for an activity."""
    if start_time and end_time:
        try:
            sm = int(start_time[:2]) * 60 + int(start_time[3:5])
            em = int(end_time[:2]) * 60 + int(end_time[3:5])
            return (em - sm) if em >= sm else (1440 - sm + em)
        except (ValueError, TypeError):
            pass
    if estimated_minutes and estimated_minutes > 0:
        return estimated_minutes
    return 30


def get_raw_activities(start_date: str, end_date: str, db_path=None) -> list[dict[str, Any]]:
    """Retrieve raw activity occurrences and completion history for a date range."""
    conn = get_connection(db_path)
    try:
        rows = conn.execute(
            """
            SELECT
                o.id AS occurrence_id,
                o.task_id,
                o.scheduled_date,
                o.start_time,
                o.end_time,
                o.status,
                o.completed_at,
                o.original_date,
                o.original_start_time,
                o.original_end_time,
                o.skip_reason,
                t.title,
                t.description,
                t.category,
                t.priority,
                t.estimated_minutes,
                t.task_type,
                t.goal_id,
                t.is_unplanned,
                t.is_productive,
                g.title AS goal_title,
                g.category AS goal_category,
                h.id AS history_id,
                h.actual_start,
                h.actual_end,
                h.actual_minutes,
                h.duration_source,
                h.notes AS completion_notes
            FROM task_occurrences o
            JOIN tasks t ON o.task_id = t.id
            LEFT JOIN goals g ON t.goal_id = g.id
            LEFT JOIN task_history h ON o.id = h.occurrence_id
            WHERE o.scheduled_date BETWEEN ? AND ?
            ORDER BY o.scheduled_date, COALESCE(h.actual_start, o.start_time), o.id
            """,
            (start_date, end_date),
        ).fetchall()

        activities = []
        for r in rows:
            dur = _compute_planned_minutes(r["start_time"], r["end_time"], r["estimated_minutes"])
            orig_dur = _compute_planned_minutes(
                r["original_start_time"] or r["start_time"],
                r["original_end_time"] or r["end_time"],
                r["estimated_minutes"],
            )
            act_mins = r["actual_minutes"]
            is_unplanned = bool(r["is_unplanned"])

            activities.append({
                "occurrence_id": r["occurrence_id"],
                "task_id": r["task_id"],
                "scheduled_date": r["scheduled_date"],
                "start_time": r["start_time"],
                "end_time": r["end_time"],
                "original_date": r["original_date"] or r["scheduled_date"],
                "original_start_time": r["original_start_time"] or r["start_time"],
                "original_end_time": r["original_end_time"] or r["end_time"],
                "status": r["status"],
                "completed_at": r["completed_at"],
                "skip_reason": r["skip_reason"],
                "title": r["title"],
                "description": r["description"],
                "category": r["category"] or "Other / Uncategorized",
                "priority": r["priority"],
                "estimated_minutes": r["estimated_minutes"],
                "planned_minutes": dur,
                "original_planned_minutes": orig_dur,
                "task_type": r["task_type"],
                "goal_id": r["goal_id"],
                "goal_title": r["goal_title"],
                "is_unplanned": is_unplanned,
                "actual_start": r["actual_start"],
                "actual_end": r["actual_end"],
                "actual_minutes": act_mins,
                "duration_source": r["duration_source"] or ("recorded" if act_mins is not None else "unknown"),
                "notes": r["completion_notes"],
                "is_productive": bool(r["is_productive"]) if "is_productive" in r.keys() and r["is_productive"] is not None else default_is_productive(r["category"]),
            })
        return activities
    finally:
        conn.close()


def compute_execution_metrics(activities: list[dict[str, Any]]) -> ExecutionMetrics:
    """Compute core completion and execution rate metrics (Exercise 02)."""
    planned_items = [a for a in activities if not a["is_unplanned"]]
    unplanned_items = [a for a in activities if a["is_unplanned"]]

    total_planned = len(planned_items)
    completed_planned = len([a for a in planned_items if a["status"] == "completed"])
    skipped_planned = len([a for a in planned_items if a["status"] == "skipped"])
    pending_planned = len([a for a in planned_items if a["status"] == "pending"])
    unplanned_count = len(unplanned_items)

    completion_rate = (completed_planned / total_planned * 100.0) if total_planned > 0 else 0.0

    planned_minutes = sum(a["planned_minutes"] for a in planned_items)

    recorded_actual_minutes = 0
    estimated_actual_minutes = 0
    credited_minutes = 0
    completed_with_data = 0

    for a in planned_items:
        if a["status"] == "completed":
            act = a["actual_minutes"]
            if act is not None:
                completed_with_data += 1
                if a["duration_source"] == "estimated":
                    estimated_actual_minutes += act
                else:
                    recorded_actual_minutes += act
                credited_minutes += min(act, a["planned_minutes"])

    unplanned_minutes = sum(a["actual_minutes"] or a["planned_minutes"] for a in unplanned_items)
    recorded_actual_minutes += unplanned_minutes

    actual_minutes = recorded_actual_minutes + estimated_actual_minutes
    variance = actual_minutes - planned_minutes

    plan_execution_rate = (credited_minutes / planned_minutes * 100.0) if planned_minutes > 0 else 0.0

    all_completed_count = completed_planned + unplanned_count
    avg_dur = (actual_minutes / all_completed_count) if all_completed_count > 0 else 0.0

    coverage_rate = (completed_with_data / completed_planned * 100.0) if completed_planned > 0 else (100.0 if total_planned == 0 else 0.0)

    return ExecutionMetrics(
        total_planned=total_planned,
        completed_planned=completed_planned,
        skipped_planned=skipped_planned,
        pending_planned=pending_planned,
        unplanned_count=unplanned_count,
        completion_rate=round(completion_rate, 1),
        planned_minutes=planned_minutes,
        actual_minutes=actual_minutes,
        recorded_actual_minutes=recorded_actual_minutes,
        estimated_actual_minutes=estimated_actual_minutes,
        unplanned_minutes=unplanned_minutes,
        time_variance_minutes=variance,
        plan_execution_rate=round(plan_execution_rate, 1),
        avg_activity_minutes=round(avg_dur, 1),
        data_coverage_rate=round(coverage_rate, 1),
    )


def compute_category_allocations(activities: list[dict[str, Any]]) -> list[CategoryAllocation]:
    """Compute time breakdown by category (Exercise 03)."""
    cat_map: dict[str, dict[str, int]] = {}

    for a in activities:
        cat = a["category"]
        if cat not in cat_map:
            cat_map[cat] = {"planned": 0, "actual": 0, "unplanned": 0}

        if not a["is_unplanned"]:
            cat_map[cat]["planned"] += a["planned_minutes"]
            if a["status"] == "completed" and a["actual_minutes"] is not None:
                cat_map[cat]["actual"] += a["actual_minutes"]
        else:
            unp = a["actual_minutes"] or a["planned_minutes"]
            cat_map[cat]["unplanned"] += unp
            cat_map[cat]["actual"] += unp

    total_actual = sum(m["actual"] for m in cat_map.values())

    results = []
    for cat, m in cat_map.items():
        pct = (m["actual"] / total_actual * 100.0) if total_actual > 0 else 0.0
        results.append(
            CategoryAllocation(
                category=cat,
                planned_minutes=m["planned"],
                actual_minutes=m["actual"],
                unplanned_minutes=m["unplanned"],
                variance_minutes=m["actual"] - m["planned"],
                percentage_of_recorded=round(pct, 1),
                color=get_category_color(cat),
            )
        )

    # Sort descending by actual time, then planned time
    results.sort(key=lambda c: (c.actual_minutes, c.planned_minutes), reverse=True)
    return results


def compute_daily_series(
    start_date: str,
    end_date: str,
    activities: list[dict[str, Any]],
    db_path=None,
) -> list[DailyTimePoint]:
    """Calculate day-by-day metrics and wellbeing scores (Exercise 04)."""
    s_d = date.fromisoformat(start_date)
    e_d = date.fromisoformat(end_date)
    days_count = (e_d - s_d).days + 1

    # Map reflections by date
    conn = get_connection(db_path)
    try:
        ref_rows = conn.execute(
            "SELECT reflection_date, mood, energy FROM daily_reflections WHERE reflection_date BETWEEN ? AND ?",
            (start_date, end_date),
        ).fetchall()
        ref_map = {r["reflection_date"]: (r["mood"], r["energy"]) for r in ref_rows}
    finally:
        conn.close()

    # Group activities by date
    act_by_date: dict[str, list[dict[str, Any]]] = {}
    for a in activities:
        d = a["scheduled_date"]
        act_by_date.setdefault(d, []).append(a)

    series = []
    WEEKDAY_SHORT = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]

    for i in range(days_count):
        cur_d = s_d + timedelta(days=i)
        d_str = cur_d.isoformat()
        day_acts = act_by_date.get(d_str, [])

        p_mins = sum(a["planned_minutes"] for a in day_acts if not a["is_unplanned"])
        a_mins = sum(
            (a["actual_minutes"] or 0)
            for a in day_acts
            if a["status"] == "completed" or a["is_unplanned"]
        )

        prod_mins = sum(
            (a["actual_minutes"] or 0)
            for a in day_acts
            if (a["status"] == "completed" or a["is_unplanned"]) and a["is_productive"]
        )
        other_mins = max(0, a_mins - prod_mins)

        planned_count = len([a for a in day_acts if not a["is_unplanned"]])
        comp_count = len([a for a in day_acts if not a["is_unplanned"] and a["status"] == "completed"])
        rate = (comp_count / planned_count * 100.0) if planned_count > 0 else 0.0

        mood, energy = ref_map.get(d_str, (None, None))

        series.append(
            DailyTimePoint(
                date_str=d_str,
                weekday_label=WEEKDAY_SHORT[cur_d.weekday()],
                planned_minutes=p_mins,
                actual_minutes=a_mins,
                productive_minutes=prod_mins,
                other_minutes=other_mins,
                completion_rate=round(rate, 1),
                mood=mood,
                energy=energy,
            )
        )

    return series


def compute_goal_progress(
    start_date: str,
    end_date: str,
    activities: list[dict[str, Any]],
    period_type: str,
    db_path=None,
) -> list[GoalProgressAnalytics]:
    """Compute target achievement and trends for personal goals (Exercise 05)."""
    conn = get_connection(db_path)
    try:
        goals = conn.execute(
            """
            SELECT id, title, category, priority, target_minutes_per_week, deadline, is_active
            FROM goals
            ORDER BY priority = 'high' DESC, priority = 'medium' DESC, id
            """
        ).fetchall()

        if not goals:
            return []

        s_d = date.fromisoformat(start_date)
        e_d = date.fromisoformat(end_date)
        days = (e_d - s_d).days + 1
        weeks_factor = days / 7.0

        # Sum invested actual and planned minutes per goal in the period
        act_by_goal: dict[int, int] = {}
        plan_by_goal: dict[int, int] = {}
        for a in activities:
            gid = a["goal_id"]
            if gid:
                if not a["is_unplanned"]:
                    plan_by_goal[gid] = plan_by_goal.get(gid, 0) + a["planned_minutes"]
                if a["status"] == "completed":
                    act = a["actual_minutes"] if a["actual_minutes"] is not None else a["planned_minutes"]
                    act_by_goal[gid] = act_by_goal.get(gid, 0) + act

        # Fetch past 4 weeks history for trend
        trend_weeks = []
        for w in range(3, -1, -1):
            w_end = s_d - timedelta(days=w * 7)
            w_start = w_end - timedelta(days=6)
            trend_weeks.append((w_start.isoformat(), w_end.isoformat(), w_start.strftime("%b %d")))

        history_rows = conn.execute(
            """
            SELECT t.goal_id, o.scheduled_date, h.actual_minutes, o.start_time, o.end_time, t.estimated_minutes
            FROM task_occurrences o
            JOIN tasks t ON o.task_id = t.id
            LEFT JOIN task_history h ON o.id = h.occurrence_id
            WHERE t.goal_id IS NOT NULL AND o.status = 'completed' AND o.scheduled_date BETWEEN ? AND ?
            """,
            (trend_weeks[0][0], end_date),
        ).fetchall()

        results = []
        for g in goals:
            gid = g["id"]
            # Target scaling based on period duration
            weekly_tgt = g["target_minutes_per_week"]
            period_target = round(weekly_tgt * weeks_factor) if weekly_tgt > 0 else 0

            actual_m = act_by_goal.get(gid, 0)
            planned_m = plan_by_goal.get(gid, 0)
            remaining_m = max(0, period_target - actual_m)
            achieve_rate = (actual_m / period_target * 100.0) if period_target > 0 else (100.0 if actual_m > 0 else 0.0)

            # Build weekly history trend
            w_hist = []
            for ws, we, wlbl in trend_weeks:
                w_act = sum(
                    r["actual_minutes"] or _compute_planned_minutes(r["start_time"], r["end_time"], r["estimated_minutes"])
                    for r in history_rows
                    if r["goal_id"] == gid and ws <= r["scheduled_date"] <= we
                )
                w_hist.append({"week_label": wlbl, "minutes": w_act, "hours": round(w_act / 60.0, 1)})

            # Current week
            w_hist.append({"week_label": "Current", "minutes": actual_m, "hours": round(actual_m / 60.0, 1)})

            results.append(
                GoalProgressAnalytics(
                    goal_id=gid,
                    title=g["title"],
                    category=g["category"],
                    priority=g["priority"],
                    target_minutes=period_target,
                    actual_minutes=actual_m,
                    planned_minutes=planned_m,
                    remaining_minutes=remaining_m,
                    achievement_rate=round(achieve_rate, 1),
                    deadline=g["deadline"],
                    weekly_history=w_hist,
                )
            )

        return results
    finally:
        conn.close()


def compute_life_balance(
    activities: list[dict[str, Any]],
    daily_series: list[DailyTimePoint],
    categories: list[CategoryAllocation],
    db_path=None,
) -> LifeBalanceMetrics:
    """Compute workload balance and budget limits (Exercise 06)."""
    prefs = get_preferences(db_path=db_path)
    daily_budget = prefs.max_productive_minutes_per_day

    prod_mins = sum(a["actual_minutes"] or 0 for a in activities if (a["status"] == "completed" or a["is_unplanned"]) and a["is_productive"])
    total_mins = sum(a["actual_minutes"] or 0 for a in activities if a["status"] == "completed" or a["is_unplanned"])
    non_prod_mins = max(0, total_mins - prod_mins)

    # Days exceeding daily productive limit
    days_exceeding = sum(1 for dp in daily_series if dp.productive_minutes > daily_budget)

    return LifeBalanceMetrics(
        productive_minutes=prod_mins,
        non_productive_minutes=non_prod_mins,
        daily_budget_minutes=daily_budget,
        days_exceeding_budget=days_exceeding,
        category_breakdown=categories,
    )


def compute_wellbeing_analytics(
    start_date: str,
    end_date: str,
    db_path=None,
) -> WellbeingAnalytics:
    """Compute mood/energy averages and weekly checklist matrix (Exercise 07)."""
    conn = get_connection(db_path)
    try:
        ref_rows = conn.execute(
            """
            SELECT reflection_date, mood, energy
            FROM daily_reflections
            WHERE reflection_date BETWEEN ? AND ?
            ORDER BY reflection_date
            """,
            (start_date, end_date),
        ).fetchall()

        moods = [r["mood"] for r in ref_rows if r["mood"] is not None]
        energies = [r["energy"] for r in ref_rows if r["energy"] is not None]

        avg_mood = (sum(moods) / len(moods)) if moods else None
        avg_energy = (sum(energies) / len(energies)) if energies else None

        s_d = date.fromisoformat(start_date)
        e_d = date.fromisoformat(end_date)
        total_days = (e_d - s_d).days + 1

        # Wellbeing items
        items = conn.execute(
            "SELECT id, label FROM wellbeing_items WHERE is_active = 1 ORDER BY sort_order, id"
        ).fetchall()

        # Check records
        checks = conn.execute(
            """
            SELECT check_date, item_id, item_label, is_checked
            FROM daily_wellbeing_checks
            WHERE check_date BETWEEN ? AND ?
            """,
            (start_date, end_date),
        ).fetchall()

        check_map = {(c["check_date"], c["item_id"]): bool(c["is_checked"]) for c in checks}
        dates_with_checks = {c["check_date"] for c in checks}

        # Build matrix
        matrix = []
        frequencies = []

        date_list = [(s_d + timedelta(days=i)).isoformat() for i in range(min(total_days, 7))]

        for item in items:
            iid = item["id"]
            lbl = item["label"]
            statuses = []
            checked_count = 0
            eligible_days = 0

            for d_str in date_list:
                if (d_str, iid) in check_map:
                    val = check_map[(d_str, iid)]
                    statuses.append(val)
                    if val:
                        checked_count += 1
                    eligible_days += 1
                elif d_str in dates_with_checks:
                    statuses.append(False)
                    eligible_days += 1
                else:
                    statuses.append(None)  # not recorded

            matrix.append({
                "item_id": iid,
                "label": lbl,
                "days": statuses,
            })

            freq_rate = (checked_count / eligible_days * 100.0) if eligible_days > 0 else 0.0
            frequencies.append({
                "item_id": iid,
                "label": lbl,
                "checked_count": checked_count,
                "eligible_days": eligible_days,
                "rate": round(freq_rate, 1),
            })

        return WellbeingAnalytics(
            average_mood=round(avg_mood, 1) if avg_mood is not None else None,
            average_energy=round(avg_energy, 1) if avg_energy is not None else None,
            mood_observations=len(moods),
            energy_observations=len(energies),
            total_days=total_days,
            reflection_days_count=len(ref_rows),
            checklist_matrix=matrix,
            item_frequencies=frequencies,
        )
    finally:
        conn.close()


def compute_schedule_patterns(activities: list[dict[str, Any]]) -> SchedulePatterns:
    """Analyze skip reasons, times of day, and unplanned activities (Exercise 08)."""
    skipped = [a for a in activities if a["status"] == "skipped"]
    unplanned = [a for a in activities if a["is_unplanned"]]

    skip_reasons: dict[str, int] = {}
    skips_by_cat: dict[str, int] = {}
    skips_by_tod: dict[str, int] = {"Morning": 0, "Afternoon": 0, "Evening": 0}

    for a in skipped:
        reason = a["skip_reason"] or "No reason recorded"
        skip_reasons[reason] = skip_reasons.get(reason, 0) + 1

        cat = a["category"]
        skips_by_cat[cat] = skips_by_cat.get(cat, 0) + 1

        s_time = a["start_time"]
        if s_time:
            if s_time < "12:00":
                skips_by_tod["Morning"] += 1
            elif s_time < "18:00":
                skips_by_tod["Afternoon"] += 1
            else:
                skips_by_tod["Evening"] += 1

    # Completion by time of day for planned activities
    tod_stats = {
        "Morning": {"total": 0, "completed": 0},
        "Afternoon": {"total": 0, "completed": 0},
        "Evening": {"total": 0, "completed": 0},
    }
    for a in activities:
        if not a["is_unplanned"] and a["start_time"]:
            s_time = a["start_time"]
            bucket = "Morning" if s_time < "12:00" else ("Afternoon" if s_time < "18:00" else "Evening")
            tod_stats[bucket]["total"] += 1
            if a["status"] == "completed":
                tod_stats[bucket]["completed"] += 1

    # Most frequent unplanned activities
    unplanned_freq: dict[str, dict[str, Any]] = {}
    for a in unplanned:
        t = a["title"]
        mins = a["actual_minutes"] or a["planned_minutes"]
        if t not in unplanned_freq:
            unplanned_freq[t] = {"title": t, "count": 0, "minutes": 0}
        unplanned_freq[t]["count"] += 1
        unplanned_freq[t]["minutes"] += mins

    frequent_list = sorted(unplanned_freq.values(), key=lambda x: x["minutes"], reverse=True)

    return SchedulePatterns(
        skipped_count=len(skipped),
        skipped_planned_minutes=sum(a["planned_minutes"] for a in skipped),
        skip_reasons=skip_reasons,
        skips_by_category=skips_by_cat,
        skips_by_time_of_day=skips_by_tod,
        completion_by_time_of_day=tod_stats,
        unplanned_count=len(unplanned),
        unplanned_minutes=sum(a["actual_minutes"] or a["planned_minutes"] for a in unplanned),
        frequent_unplanned=frequent_list,
    )


def compute_period_comparison(
    current_metrics: ExecutionMetrics,
    prev_activities: list[dict[str, Any]],
) -> PeriodComparison:
    """Compare current period against the previous equivalent period."""
    prev_metrics = compute_execution_metrics(prev_activities)

    return PeriodComparison(
        current_planned_minutes=current_metrics.planned_minutes,
        prev_planned_minutes=prev_metrics.planned_minutes,
        planned_diff_minutes=current_metrics.planned_minutes - prev_metrics.planned_minutes,
        current_actual_minutes=current_metrics.actual_minutes,
        prev_actual_minutes=prev_metrics.actual_minutes,
        actual_diff_minutes=current_metrics.actual_minutes - prev_metrics.actual_minutes,
        current_completion_rate=current_metrics.completion_rate,
        prev_completion_rate=prev_metrics.completion_rate,
        completion_rate_diff=round(current_metrics.completion_rate - prev_metrics.completion_rate, 1),
        current_execution_rate=current_metrics.plan_execution_rate,
        prev_execution_rate=prev_metrics.plan_execution_rate,
        execution_rate_diff=round(current_metrics.plan_execution_rate - prev_metrics.plan_execution_rate, 1),
    )


def generate_analytics_report(
    period_type: str = "week",
    anchor_date: Optional[date] = None,
    custom_start: Optional[date] = None,
    custom_end: Optional[date] = None,
    db_path=None,
) -> AnalyticsReport:
    """Generate the full consolidated analytics report for a selected period."""
    period = resolve_period_range(period_type, anchor_date, custom_start, custom_end)

    curr_acts = get_raw_activities(period.start_date, period.end_date, db_path=db_path)
    prev_acts = get_raw_activities(period.prev_start_date, period.prev_end_date, db_path=db_path)

    metrics = compute_execution_metrics(curr_acts)
    comparison = compute_period_comparison(metrics, prev_acts)
    categories = compute_category_allocations(curr_acts)
    daily_series = compute_daily_series(period.start_date, period.end_date, curr_acts, db_path=db_path)
    goals = compute_goal_progress(period.start_date, period.end_date, curr_acts, period_type, db_path=db_path)
    balance = compute_life_balance(curr_acts, daily_series, categories, db_path=db_path)
    wellbeing = compute_wellbeing_analytics(period.start_date, period.end_date, db_path=db_path)
    patterns = compute_schedule_patterns(curr_acts)

    return AnalyticsReport(
        period=period,
        metrics=metrics,
        comparison=comparison,
        categories=categories,
        daily_series=daily_series,
        goals=goals,
        balance=balance,
        wellbeing=wellbeing,
        patterns=patterns,
    )


def get_year_heatmap_data(year: int, category_filter: Optional[str] = None, db_path=None) -> dict[str, Any]:
    """Retrieve daily actual hours for 365 days of a year for the heatmap (Exercise 04, 09)."""
    start_d = date(year, 1, 1).isoformat()
    end_d = date(year, 12, 31).isoformat()

    conn = get_connection(db_path)
    try:
        query = """
            SELECT o.scheduled_date, t.category, h.actual_minutes, o.start_time, o.end_time, t.estimated_minutes
            FROM task_occurrences o
            JOIN tasks t ON o.task_id = t.id
            LEFT JOIN task_history h ON o.id = h.occurrence_id
            WHERE o.scheduled_date BETWEEN ? AND ?
              AND (o.status = 'completed' OR t.is_unplanned = 1)
        """
        params = [start_d, end_d]
        if category_filter and category_filter != "All recorded activities":
            query += " AND t.category = ?"
            params.append(category_filter)

        rows = conn.execute(query, params).fetchall()

        daily_mins: dict[str, int] = {}
        monthly_mins: dict[int, int] = {m: 0 for m in range(1, 13)}

        for r in rows:
            act = r["actual_minutes"] or _compute_planned_minutes(r["start_time"], r["end_time"], r["estimated_minutes"])
            d_str = r["scheduled_date"]
            daily_mins[d_str] = daily_mins.get(d_str, 0) + act

            month_num = int(d_str[5:7])
            monthly_mins[month_num] += act

        monthly_hours = {m: round(monthly_mins[m] / 60.0, 1) for m in range(1, 13)}

        return {
            "year": year,
            "daily_minutes": daily_mins,
            "monthly_hours": monthly_hours,
        }
    finally:
        conn.close()
