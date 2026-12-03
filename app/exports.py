"""Excel and CSV historical export module for Tempo Personal Analytics (Exercise 10).

All exports are generated in-memory and protected against formula injection.
"""

from __future__ import annotations

import io
import re
from datetime import date, datetime, timedelta
from typing import Any, Optional

import pandas as pd

from app.analytics import (
    generate_analytics_report,
    get_raw_activities,
    resolve_period_range,
)
from app.analytics_models import AnalyticsReport
from app.database import get_connection

INJECTION_CHARS = ("=", "+", "-", "@", "\t", "\r")


def sanitize_cell_value(val: Any) -> Any:
    """Protect against spreadsheet formula injection (CSV/Excel injection).
    
    Prepends a single quote if string value starts with formula characters.
    """
    if isinstance(val, str):
        if val and val[0] in INJECTION_CHARS:
            return f"'{val}"
    return val


def sanitize_dataframe(df: pd.DataFrame) -> pd.DataFrame:
    """Sanitize all text values in a DataFrame."""
    return df.map(sanitize_cell_value)


METRIC_DEFINITIONS = [
    {
        "Metric": "Task Completion Rate (%)",
        "Definition": "Completed planned activities / Total eligible planned activities × 100",
        "Notes": "Excludes unplanned activities from the denominator.",
    },
    {
        "Metric": "Time-based Plan Execution Rate (%)",
        "Definition": "Sum of actual minutes credited (capped at planned duration) / Total planned minutes × 100",
        "Notes": "Prevents over-duration activities from masking unexecuted activities.",
    },
    {
        "Metric": "Time Variance (minutes)",
        "Definition": "Actual recorded minutes − Planned minutes",
        "Notes": "Positive variance means activity took longer than planned; negative means shorter.",
    },
    {
        "Metric": "Actual Duration Source",
        "Definition": "'recorded' (user explicitly entered time), 'estimated' (planned duration accepted), 'unknown'",
        "Notes": "Distinguishes verified actual duration from estimated duration.",
    },
    {
        "Metric": "Data Recording Coverage (%)",
        "Definition": "Completed planned activities with actual duration recorded / Total completed activities × 100",
        "Notes": "Indicates completeness of historical time tracking.",
    },
]


def build_30min_interval_data(
    start_date: str,
    end_date: str,
    activities: list[dict[str, Any]],
) -> pd.DataFrame:
    """Generate 30-minute time-use breakdown allocated across intervals (00:00 to 24:00)."""
    s_d = date.fromisoformat(start_date)
    e_d = date.fromisoformat(end_date)
    days_count = (e_d - s_d).days + 1

    records = []

    # Map activities by scheduled_date
    act_by_date: dict[str, list[dict[str, Any]]] = {}
    for a in activities:
        act_by_date.setdefault(a["scheduled_date"], []).append(a)

    for d_idx in range(days_count):
        cur_d = s_d + timedelta(days=d_idx)
        d_str = cur_d.isoformat()
        day_acts = act_by_date.get(d_str, [])

        # 48 intervals of 30 mins: 00:00 to 24:00
        for slot in range(48):
            slot_s = slot * 30
            slot_e = slot_s + 30
            slot_s_time = f"{slot_s // 60:02d}:{slot_s % 60:02d}"
            slot_e_time = f"{slot_e // 60:02d}:{slot_e % 60:02d}"

            # Check matching activities in this slot
            matched = False
            for a in day_acts:
                s_str = a["actual_start"] or a["start_time"]
                e_str = a["actual_end"] or a["end_time"]
                if s_str and e_str:
                    try:
                        act_s = int(s_str[:2]) * 60 + int(s_str[3:5])
                        act_e = int(e_str[:2]) * 60 + int(e_str[3:5])
                        if act_e < act_s:
                            act_e += 1440
                        overlap_s = max(slot_s, act_s)
                        overlap_e = min(slot_e, act_e)
                        if overlap_s < overlap_e:
                            allocated = overlap_e - overlap_s
                            records.append({
                                "Date": d_str,
                                "Time Interval": f"{slot_s_time} - {slot_e_time}",
                                "Activity": a["title"],
                                "Category": a["category"],
                                "Duration (min)": allocated,
                                "Status": a["status"],
                                "Source": a["duration_source"],
                            })
                            matched = True
                    except Exception:
                        pass

            if not matched:
                records.append({
                    "Date": d_str,
                    "Time Interval": f"{slot_s_time} - {slot_e_time}",
                    "Activity": "(Unallocated / Unrecorded)",
                    "Category": "-",
                    "Duration (min)": 30,
                    "Status": "unrecorded",
                    "Source": "-",
                })

    return pd.DataFrame(records)


def export_analytics_excel(
    report: AnalyticsReport,
    include_notes: bool = False,
    include_30min_intervals: bool = False,
    all_time: bool = False,
    db_path=None,
) -> bytes:
    """Generate multi-sheet Excel (.xlsx) workbook in-memory."""
    start_d = "1970-01-01" if all_time else report.period.start_date
    end_d = "2099-12-31" if all_time else report.period.end_date

    acts = get_raw_activities(start_d, end_d, db_path=db_path)

    # 1. Summary sheet
    m = report.metrics
    summary_data = [
        {"Metric": "Analysis Period", "Value": report.period.label},
        {"Metric": "Start Date", "Value": report.period.start_date},
        {"Metric": "End Date", "Value": report.period.end_date},
        {"Metric": "Total Planned Activities", "Value": m.total_planned},
        {"Metric": "Completed Planned Activities", "Value": m.completed_planned},
        {"Metric": "Skipped Planned Activities", "Value": m.skipped_planned},
        {"Metric": "Pending Planned Activities", "Value": m.pending_planned},
        {"Metric": "Unplanned Activities Logged", "Value": m.unplanned_count},
        {"Metric": "Task Completion Rate (%)", "Value": m.completion_rate},
        {"Metric": "Planned Time (hours)", "Value": round(m.planned_minutes / 60.0, 1)},
        {"Metric": "Actual Time (hours)", "Value": round(m.actual_minutes / 60.0, 1)},
        {"Metric": "Recorded Actual Time (hours)", "Value": round(m.recorded_actual_minutes / 60.0, 1)},
        {"Metric": "Estimated Actual Time (hours)", "Value": round(m.estimated_actual_minutes / 60.0, 1)},
        {"Metric": "Unplanned Activity Time (hours)", "Value": round(m.unplanned_minutes / 60.0, 1)},
        {"Metric": "Time Variance (hours)", "Value": round(m.time_variance_minutes / 60.0, 1)},
        {"Metric": "Time-based Plan Execution Rate (%)", "Value": m.plan_execution_rate},
        {"Metric": "Data Recording Coverage (%)", "Value": m.data_coverage_rate},
    ]
    df_summary = pd.DataFrame(summary_data)

    # 2. Daily Activity Records
    activity_records = []
    for a in acts:
        rec = {
            "Date": a["scheduled_date"],
            "Activity": a["title"],
            "Category": a["category"],
            "Goal": a["goal_title"] or "-",
            "Original Start": a["original_start_time"] or a["start_time"] or "-",
            "Original End": a["original_end_time"] or a["end_time"] or "-",
            "Scheduled Start": a["start_time"] or "-",
            "Scheduled End": a["end_time"] or "-",
            "Actual Start": a["actual_start"] or "-",
            "Actual End": a["actual_end"] or "-",
            "Planned Minutes": a["planned_minutes"],
            "Actual Minutes": a["actual_minutes"] if a["actual_minutes"] is not None else "-",
            "Duration Source": a["duration_source"],
            "Status": a["status"],
            "Productive": "Yes" if a["is_productive"] else "No",
        }
        if include_notes:
            rec["Notes"] = a["notes"] or ""
        activity_records.append(rec)
    df_activities = pd.DataFrame(activity_records)

    # 3. Planned vs Actual (Daily Breakdown)
    df_pva = pd.DataFrame([
        {
            "Date": dp.date_str,
            "Weekday": dp.weekday_label,
            "Planned Hours": round(dp.planned_minutes / 60.0, 1),
            "Actual Hours": round(dp.actual_minutes / 60.0, 1),
            "Productive Hours": round(dp.productive_minutes / 60.0, 1),
            "Other Hours": round(dp.other_minutes / 60.0, 1),
            "Variance Hours": round((dp.actual_minutes - dp.planned_minutes) / 60.0, 1),
            "Completion Rate (%)": dp.completion_rate,
            "Mood": dp.mood or "-",
            "Energy": dp.energy or "-",
        }
        for dp in report.daily_series
    ])

    # 4. Category Summary
    df_cat = pd.DataFrame([
        {
            "Category": c.category,
            "Planned Hours": round(c.planned_minutes / 60.0, 1),
            "Actual Hours": round(c.actual_minutes / 60.0, 1),
            "Unplanned Hours": round(c.unplanned_minutes / 60.0, 1),
            "Variance Hours": round(c.variance_minutes / 60.0, 1),
            "Share of Recorded (%)": c.percentage_of_recorded,
        }
        for c in report.categories
    ])

    # 5. Personal Goals
    df_goals = pd.DataFrame([
        {
            "Goal": g.title,
            "Category": g.category or "-",
            "Priority": g.priority.title(),
            "Period Target Hours": round(g.target_minutes / 60.0, 1),
            "Actual Invested Hours": round(g.actual_minutes / 60.0, 1),
            "Remaining Target Hours": round(g.remaining_minutes / 60.0, 1),
            "Achievement Rate (%)": g.achievement_rate,
            "Deadline": g.deadline or "-",
        }
        for g in report.goals
    ])

    # 6. Wellbeing Checklist
    conn = get_connection(db_path)
    try:
        check_rows = conn.execute(
            """
            SELECT check_date, item_label, is_checked
            FROM daily_wellbeing_checks
            WHERE check_date BETWEEN ? AND ?
            ORDER BY check_date, item_id
            """,
            (start_d, end_d),
        ).fetchall()
        df_checklist = pd.DataFrame([
            {
                "Date": r["check_date"],
                "Item": r["item_label"],
                "Completed": "Yes" if r["is_checked"] else "No",
            }
            for r in check_rows
        ])

        # 7. Daily Reflection
        ref_rows = conn.execute(
            """
            SELECT reflection_date, mood, energy, went_well, improve_tomorrow, notes
            FROM daily_reflections
            WHERE reflection_date BETWEEN ? AND ?
            ORDER BY reflection_date
            """,
            (start_d, end_d),
        ).fetchall()
        ref_records = []
        for r in ref_rows:
            entry = {
                "Date": r["reflection_date"],
                "Mood (1-10)": r["mood"],
                "Energy (1-10)": r["energy"] if r["energy"] is not None else "-",
            }
            if include_notes:
                entry["What Went Well"] = r["went_well"] or ""
                entry["Improve Tomorrow"] = r["improve_tomorrow"] or ""
                entry["Notes"] = r["notes"] or ""
            ref_records.append(entry)
        df_reflection = pd.DataFrame(ref_records)
    finally:
        conn.close()

    # 8. Skipped Activities
    skipped_records = []
    for a in acts:
        if a["status"] == "skipped":
            entry = {
                "Date": a["scheduled_date"],
                "Activity": a["title"],
                "Category": a["category"],
                "Planned Minutes": a["planned_minutes"],
            }
            if include_notes:
                entry["Skip Reason"] = a["skip_reason"] or "No reason recorded"
            skipped_records.append(entry)
    df_skipped = pd.DataFrame(skipped_records)

    # 9. Unplanned Activities
    df_unplanned = pd.DataFrame([
        {
            "Date": a["scheduled_date"],
            "Activity": a["title"],
            "Category": a["category"],
            "Actual Minutes": a["actual_minutes"] or a["planned_minutes"],
            "Start Time": a["actual_start"] or a["start_time"] or "-",
            "End Time": a["actual_end"] or a["end_time"] or "-",
        }
        for a in acts
        if a["is_unplanned"]
    ])

    # 10. Metric Definitions
    df_definitions = pd.DataFrame(METRIC_DEFINITIONS)

    # Write to Excel in-memory
    output = io.BytesIO()
    with pd.ExcelWriter(output, engine="openpyxl") as writer:
        sanitize_dataframe(df_summary).to_excel(writer, sheet_name="Summary", index=False)
        sanitize_dataframe(df_activities).to_excel(writer, sheet_name="Daily Activity Records", index=False)
        sanitize_dataframe(df_pva).to_excel(writer, sheet_name="Planned vs Actual", index=False)
        sanitize_dataframe(df_cat).to_excel(writer, sheet_name="Category Summary", index=False)
        sanitize_dataframe(df_goals).to_excel(writer, sheet_name="Personal Goals", index=False)
        sanitize_dataframe(df_checklist).to_excel(writer, sheet_name="Wellbeing Checklist", index=False)
        sanitize_dataframe(df_reflection).to_excel(writer, sheet_name="Daily Reflection", index=False)
        sanitize_dataframe(df_skipped).to_excel(writer, sheet_name="Skipped Activities", index=False)
        sanitize_dataframe(df_unplanned).to_excel(writer, sheet_name="Unplanned Activities", index=False)
        sanitize_dataframe(df_definitions).to_excel(writer, sheet_name="Metric Definitions", index=False)

        if include_30min_intervals:
            df_intervals = build_30min_interval_data(start_d, end_d, acts)
            sanitize_dataframe(df_intervals).to_excel(writer, sheet_name="30min Time Use", index=False)

    return output.getvalue()


def export_analytics_csv(
    report: AnalyticsReport,
    include_notes: bool = False,
    all_time: bool = False,
    db_path=None,
) -> str:
    """Generate sanitized CSV export of activity records in-memory."""
    start_d = "1970-01-01" if all_time else report.period.start_date
    end_d = "2099-12-31" if all_time else report.period.end_date

    acts = get_raw_activities(start_d, end_d, db_path=db_path)

    records = []
    for a in acts:
        rec = {
            "Date": a["scheduled_date"],
            "Activity": a["title"],
            "Category": a["category"],
            "Goal": a["goal_title"] or "-",
            "Original Start": a["original_start_time"] or a["start_time"] or "-",
            "Original End": a["original_end_time"] or a["end_time"] or "-",
            "Scheduled Start": a["start_time"] or "-",
            "Scheduled End": a["end_time"] or "-",
            "Actual Start": a["actual_start"] or "-",
            "Actual End": a["actual_end"] or "-",
            "Planned Minutes": a["planned_minutes"],
            "Actual Minutes": a["actual_minutes"] if a["actual_minutes"] is not None else "-",
            "Duration Source": a["duration_source"],
            "Status": a["status"],
            "Productive": "Yes" if a["is_productive"] else "No",
        }
        if include_notes:
            rec["Notes"] = a["notes"] or ""
            rec["Skip Reason"] = a["skip_reason"] or ""
        records.append(rec)

    df = pd.DataFrame(records)
    sanitized_df = sanitize_dataframe(df)
    return sanitized_df.to_csv(index=False)
