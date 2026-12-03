"""Personal Analytics and Time Intelligence Dashboard UI (Exercise 09).

Implements the 5 tabs, responsive metric cards, Plotly charts, heatmap, and export buttons.
"""

from __future__ import annotations

import calendar
from datetime import date, datetime, timedelta
from typing import Any, Optional

import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
import streamlit as st

from app.analytics import (
    generate_analytics_report,
    get_category_color,
    get_year_heatmap_data,
    resolve_period_range,
)
from app.analytics_models import AnalyticsReport
from app.exports import export_analytics_csv, export_analytics_excel

DARK_LAYOUT = dict(
    paper_bgcolor="rgba(0,0,0,0)",
    plot_bgcolor="rgba(0,0,0,0)",
    font=dict(color="#d1d5db", family="sans-serif", size=12),
    margin=dict(l=10, r=10, t=30, b=10),
)


def _fmt_hours(minutes: int) -> str:
    """Format minutes into human-readable hours string."""
    h = minutes / 60.0
    if h == int(h):
        return f"{int(h)}h"
    return f"{h:.1f}h"


def render_card(title: str, value: str, caption: str) -> None:
    """Render a clean dark metric card."""
    st.markdown(
        f"""
        <div style="background-color: #1e222b; border: 1px solid #2e3440; border-radius: 8px; padding: 16px 20px; margin-bottom: 12px;">
            <div style="color: #94a3b8; font-size: 13px; font-weight: 500; margin-bottom: 4px;">{title}</div>
            <div style="color: #f8fafc; font-size: 28px; font-weight: 700; line-height: 1.2;">{value}</div>
            <div style="color: #94a3b8; font-size: 12px; margin-top: 4px;">{caption}</div>
        </div>
        """,
        unsafe_allow_html=True,
    )


def render_personal_analytics_page(db_path=None) -> None:
    """Render the full Personal Analytics page in Streamlit."""
    st.header("Personal Analytics")
    st.caption("Understand your time. Design your life.")

    # State initialization for anchor date and period type
    if "pa_period_type" not in st.session_state:
        st.session_state["pa_period_type"] = "week"
    if "pa_anchor_date" not in st.session_state:
        st.session_state["pa_anchor_date"] = date.today()
    if "pa_demo_mode" not in st.session_state:
        st.session_state["pa_demo_mode"] = False

    # Period selectors
    p_cols = st.columns([1, 1, 1, 1, 2, 2], vertical_alignment="center")
    cur_p = st.session_state["pa_period_type"]

    if p_cols[0].button("Day", type="primary" if cur_p == "day" else "secondary", use_container_width=True):
        st.session_state["pa_period_type"] = "day"
        st.rerun()
    if p_cols[1].button("Week", type="primary" if cur_p == "week" else "secondary", use_container_width=True):
        st.session_state["pa_period_type"] = "week"
        st.rerun()
    if p_cols[2].button("Month", type="primary" if cur_p == "month" else "secondary", use_container_width=True):
        st.session_state["pa_period_type"] = "month"
        st.rerun()
    if p_cols[3].button("Year", type="primary" if cur_p == "year" else "secondary", use_container_width=True):
        st.session_state["pa_period_type"] = "year"
        st.rerun()

    # Period range resolution
    anchor = st.session_state["pa_anchor_date"]
    period = resolve_period_range(st.session_state["pa_period_type"], anchor_date=anchor)

    # Date navigation
    nav_col1, nav_col2, nav_col3, exp_col = st.columns([1, 4, 1, 3], vertical_alignment="center")
    if nav_col1.button("◀", key="pa_prev_btn", help="Previous period"):
        if cur_p == "day":
            st.session_state["pa_anchor_date"] -= timedelta(days=1)
        elif cur_p == "week":
            st.session_state["pa_anchor_date"] -= timedelta(days=7)
        elif cur_p == "month":
            first = anchor.replace(day=1)
            st.session_state["pa_anchor_date"] = (first - timedelta(days=1)).replace(day=1)
        elif cur_p == "year":
            st.session_state["pa_anchor_date"] = anchor.replace(year=anchor.year - 1)
        st.rerun()

    with nav_col2:
        st.markdown(f"**📅 {period.label}**")

    if nav_col3.button("▶", key="pa_next_btn", help="Next period"):
        if cur_p == "day":
            st.session_state["pa_anchor_date"] += timedelta(days=1)
        elif cur_p == "week":
            st.session_state["pa_anchor_date"] += timedelta(days=7)
        elif cur_p == "month":
            last_day = calendar.monthrange(anchor.year, anchor.month)[1]
            st.session_state["pa_anchor_date"] = (anchor.replace(day=last_day) + timedelta(days=1))
        elif cur_p == "year":
            st.session_state["pa_anchor_date"] = anchor.replace(year=anchor.year + 1)
        st.rerun()

    # Generate real analytics report
    report = generate_analytics_report(cur_p, anchor_date=anchor, db_path=db_path)

    # Export popover
    with exp_col:
        with st.popover("Export Data", icon=":material/download:"):
            st.caption("Export historical time data to Excel or CSV.")
            inc_notes = st.checkbox("Include private notes", value=False, help="Reflection notes and skip reasons")
            inc_30m = st.checkbox("Include 30-min interval breakdown", value=False)
            all_time = st.checkbox("Export all historical records", value=False)

            xl_bytes = export_analytics_excel(
                report,
                include_notes=inc_notes,
                include_30min_intervals=inc_30m,
                all_time=all_time,
                db_path=db_path,
            )
            st.download_button(
                "Download Excel (.xlsx)",
                data=xl_bytes,
                file_name=f"tempo_analytics_{period.start_date}.xlsx",
                mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                use_container_width=True,
            )

            csv_text = export_analytics_csv(report, include_notes=inc_notes, all_time=all_time, db_path=db_path)
            st.download_button(
                "Download CSV (.csv)",
                data=csv_text,
                file_name=f"tempo_activities_{period.start_date}.csv",
                mime="text/csv",
                use_container_width=True,
            )

    st.divider()

    # If Year view is selected, render the Year in Time heatmap view
    if cur_p == "year":
        _render_year_view(anchor.year, report, db_path=db_path)
        return

    # Tabs for Day, Week, Month, Custom
    t_overview, t_alloc, t_goals, t_wellbeing, t_patterns = st.tabs([
        "Overview",
        "Time Allocation",
        "Personal Goals",
        "Wellbeing",
        "Schedule Patterns",
    ])

    with t_overview:
        _render_overview_tab(report)

    with t_alloc:
        _render_time_allocation_tab(report)

    with t_goals:
        _render_personal_goals_tab(report)

    with t_wellbeing:
        _render_wellbeing_tab(report)

    with t_patterns:
        _render_schedule_patterns_tab(report)


# ===========================================================================
# TAB 1: OVERVIEW
# ===========================================================================
def _render_overview_tab(report: AnalyticsReport) -> None:
    m = report.metrics

    # 4 Metric Cards in 2x2 grid
    c1, c2 = st.columns(2)
    with c1:
        render_card("Planned time", _fmt_hours(m.planned_minutes), "Scheduled activities")
    with c2:
        render_card("Actual time", _fmt_hours(m.actual_minutes), "Recorded & estimated")

    c3, c4 = st.columns(2)
    with c3:
        render_card(
            "Task completion",
            f"{int(m.completion_rate)}%",
            f"{m.completed_planned} of {m.total_planned} tasks · {report.period.period_type}",
        )
    with c4:
        render_card("Plan execution", f"{int(m.plan_execution_rate)}%", "Time-based achievement")

    # Actual-time data coverage
    st.markdown(
        f"""
        <div style="display: flex; justify-content: space-between; margin-top: 10px; margin-bottom: 4px;">
            <span style="color: #94a3b8; font-size: 13px;">Actual-time data coverage</span>
            <span style="color: #f8fafc; font-size: 13px; font-weight: 600;">{int(m.data_coverage_rate)}%</span>
        </div>
        """,
        unsafe_allow_html=True,
    )
    st.progress(min(1.0, max(0.0, m.data_coverage_rate / 100.0)))

    st.markdown("<br>", unsafe_allow_html=True)
    st.subheader("Where did your time go?")

    if not report.categories or m.actual_minutes == 0:
        st.info("No recorded activity time in this period.")
    else:
        # Donut Chart with center label
        labels = [c.category for c in report.categories if c.actual_minutes > 0]
        values = [round(c.actual_minutes / 60.0, 1) for c in report.categories if c.actual_minutes > 0]
        colors = [c.color for c in report.categories if c.actual_minutes > 0]

        if values:
            col_chart, col_legend = st.columns([3, 2], vertical_alignment="center")
            with col_chart:
                fig_donut = go.Figure(
                    data=[
                        go.Pie(
                            labels=labels,
                            values=values,
                            hole=0.68,
                            marker=dict(colors=colors),
                            textinfo="none",
                            hoverinfo="label+value+percent",
                        )
                    ]
                )
                fig_donut.update_layout(
                    **DARK_LAYOUT,
                    showlegend=False,
                    height=300,
                    annotations=[
                        dict(
                            text=f"<b>{_fmt_hours(m.actual_minutes)}</b><br><span style='font-size:12px;color:#94a3b8;'>Recorded time</span>",
                            x=0.5,
                            y=0.5,
                            font_size=20,
                            font_color="#f8fafc",
                            showarrow=False,
                        )
                    ],
                )
                st.plotly_chart(fig_donut, use_container_width=True)

            with col_legend:
                for c in report.categories:
                    if c.actual_minutes > 0:
                        st.markdown(
                            f"""
                            <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 8px;">
                                <div><span style="display:inline-block; width:10px; height:10px; border-radius:50%; background-color:{c.color}; margin-right:8px;"></span><span style="color:#e2e8f0; font-size:14px;">{c.category}</span></div>
                                <span style="color:#94a3b8; font-size:14px; font-weight:600;">{int(c.percentage_of_recorded)}%</span>
                            </div>
                            """,
                            unsafe_allow_html=True,
                        )

    # Planned vs. actual time grouped bar chart
    st.subheader("Planned vs. actual time")
    st.caption("Weekly breakdown" if report.period.period_type == "week" else "Daily breakdown")

    if report.daily_series:
        days_df = pd.DataFrame([
            {
                "Day": dp.weekday_label if report.period.period_type == "week" else dp.date_str[5:],
                "Planned": round(dp.planned_minutes / 60.0, 1),
                "Actual": round(dp.actual_minutes / 60.0, 1),
            }
            for dp in report.daily_series
        ])

        fig_bars = go.Figure()
        fig_bars.add_trace(go.Bar(x=days_df["Day"], y=days_df["Planned"], name="Planned", marker_color="#205493"))
        fig_bars.add_trace(go.Bar(x=days_df["Day"], y=days_df["Actual"], name="Actual", marker_color="#2e7d32"))

        fig_bars.update_layout(
            **DARK_LAYOUT,
            barmode="group",
            height=280,
            yaxis=dict(ticksuffix="h", gridcolor="#2e3440"),
            xaxis=dict(gridcolor="rgba(0,0,0,0)"),
            legend=dict(orientation="h", yanchor="bottom", y=-0.25, xanchor="center", x=0.5),
        )
        st.plotly_chart(fig_bars, use_container_width=True)

    # Bottom Mood & Energy summary
    wb = report.wellbeing
    m_col, e_col = st.columns(2)
    with m_col:
        mood_str = f"{wb.average_mood} /10" if wb.average_mood is not None else "No data"
        st.markdown(f"<div style='color:#94a3b8;font-size:13px;'>Average mood</div><div style='color:#f8fafc;font-size:22px;font-weight:700;'>{mood_str}</div>", unsafe_allow_html=True)
    with e_col:
        energy_str = f"{wb.average_energy} /10" if wb.average_energy is not None else "No data"
        st.markdown(f"<div style='color:#94a3b8;font-size:13px;'>Average energy</div><div style='color:#f8fafc;font-size:22px;font-weight:700;'>{energy_str}</div>", unsafe_allow_html=True)


# ===========================================================================
# TAB 2: TIME ALLOCATION
# ===========================================================================
def _render_time_allocation_tab(report: AnalyticsReport) -> None:
    st.subheader("Time Investment Portfolio")
    st.caption("Compare your intentions with your actual time investment.")

    st.markdown(
        """
        <div style="display:flex; gap:16px; margin-bottom:16px;">
            <div><span style="display:inline-block; width:10px; height:10px; border-radius:50%; background-color:#475569; margin-right:6px;"></span><span style="color:#94a3b8; font-size:13px;">Planned</span></div>
            <div><span style="display:inline-block; width:10px; height:10px; border-radius:50%; background-color:#3b82f6; margin-right:6px;"></span><span style="color:#94a3b8; font-size:13px;">Actual</span></div>
        </div>
        """,
        unsafe_allow_html=True,
    )

    if not report.categories:
        st.info("No activity records available for this period.")
    else:
        for c in report.categories:
            act_h = c.actual_minutes / 60.0
            plan_h = c.planned_minutes / 60.0
            var_h = (c.actual_minutes - c.planned_minutes) / 60.0
            var_str = f"+{var_h:.1f}h variance" if var_h > 0 else f"{var_h:.1f}h variance"

            st.markdown(
                f"""
                <div style="margin-bottom: 16px;">
                    <div style="display: flex; justify-content: space-between; margin-bottom: 4px;">
                        <span style="color: #f8fafc; font-weight: 600; font-size: 14px;">{c.category}</span>
                        <span style="color: #94a3b8; font-size: 13px;">{act_h:.1f}h / {plan_h:.1f}h</span>
                    </div>
                </div>
                """,
                unsafe_allow_html=True,
            )
            # Planned bar
            st.progress(min(1.0, max(0.0, plan_h / max(plan_h, act_h, 1.0))))
            # Actual bar
            st.progress(min(1.0, max(0.0, act_h / max(plan_h, act_h, 1.0))))
            st.caption(var_str)

    st.divider()
    st.subheader("Workload distribution")

    bal = report.balance
    total_bal = bal.productive_minutes + bal.non_productive_minutes
    prod_h = bal.productive_minutes / 60.0
    other_h = bal.non_productive_minutes / 60.0

    prod_pct = (bal.productive_minutes / total_bal * 100.0) if total_bal > 0 else 50.0

    st.markdown(
        f"""
        <div style="display: flex; height: 16px; border-radius: 8px; overflow: hidden; margin-bottom: 12px;">
            <div style="width: {prod_pct}%; background-color: #3b82f6;"></div>
            <div style="width: {100 - prod_pct}%; background-color: #22c55e;"></div>
        </div>
        """,
        unsafe_allow_html=True,
    )

    b1, b2 = st.columns(2)
    with b1:
        st.markdown(f"<div style='color:#94a3b8;font-size:13px;'>Productive time</div><div style='color:#f8fafc;font-size:26px;font-weight:700;'>{prod_h:.1f}h</div>", unsafe_allow_html=True)
    with b2:
        st.markdown(f"<div style='color:#94a3b8;font-size:13px;'>Other recorded time</div><div style='color:#f8fafc;font-size:26px;font-weight:700;'>{other_h:.1f}h</div>", unsafe_allow_html=True)

    st.caption("Both types of time contribute to your life. This classification is for workload accounting only.")


# ===========================================================================
# TAB 3: PERSONAL GOALS
# ===========================================================================
def _render_personal_goals_tab(report: AnalyticsReport) -> None:
    st.subheader("My Goals")
    st.caption(f"{report.period.period_type.title()} time investment against personal targets")

    if not report.goals:
        st.info("No personal goals configured yet. Add goals in Planning Preferences.")
        return

    for g in report.goals:
        act_h = g.actual_minutes / 60.0
        tgt_h = g.target_minutes / 60.0
        rem_h = g.remaining_minutes / 60.0
        achieve_pct = int(g.achievement_rate)

        prog_val = min(1.0, max(0.0, g.actual_minutes / g.target_minutes)) if g.target_minutes > 0 else 1.0
        prog_color = "#22c55e" if g.achievement_rate >= 100 else "#3b82f6"
        status_note = "Time target reached" if g.achievement_rate >= 100 else f"{int(rem_h)}h remaining"

        deadline_str = f" · {g.deadline}" if g.deadline else " · Ongoing"

        st.markdown(
            f"""
            <div style="background-color: #1e222b; border: 1px solid #2e3440; border-radius: 8px; padding: 16px 20px; margin-bottom: 14px;">
                <div style="display: flex; justify-content: space-between; align-items: baseline;">
                    <div style="font-size: 16px; font-weight: 700; color: #f8fafc;">{g.title}</div>
                    <div style="font-size: 20px; font-weight: 700; color: {prog_color};">{achieve_pct}%</div>
                </div>
                <div style="color: #94a3b8; font-size: 12px; margin-bottom: 10px;">{g.category or 'General'}{deadline_str}</div>
            </div>
            """,
            unsafe_allow_html=True,
        )
        st.progress(prog_val)
        col_inv, col_rem = st.columns(2)
        with col_inv:
            st.caption(f"{int(act_h)}h invested / {int(tgt_h)}h target")
        with col_rem:
            st.markdown(f"<div style='text-align:right; color:#94a3b8; font-size:12px;'>{status_note}</div>", unsafe_allow_html=True)

    st.divider()
    st.subheader("Weekly goal investment trend")

    # Multi-line trend chart
    fig_goals = go.Figure()
    palette = ["#3b82f6", "#22c55e", "#f59e0b", "#ec4899", "#8b5cf6"]
    for i, g in enumerate(report.goals):
        if g.weekly_history:
            x_labels = [h["week_label"] for h in g.weekly_history]
            y_hours = [h["hours"] for h in g.weekly_history]
            fig_goals.add_trace(
                go.Scatter(
                    x=x_labels,
                    y=y_hours,
                    mode="lines+markers",
                    name=g.title,
                    line=dict(color=palette[i % len(palette)], width=2.5),
                    marker=dict(size=6),
                )
            )

    fig_goals.update_layout(
        **DARK_LAYOUT,
        height=300,
        yaxis=dict(ticksuffix="h", gridcolor="#2e3440"),
        xaxis=dict(gridcolor="rgba(0,0,0,0)"),
        legend=dict(orientation="h", yanchor="bottom", y=-0.25, xanchor="center", x=0.5),
    )
    st.plotly_chart(fig_goals, use_container_width=True)


# ===========================================================================
# TAB 4: WELLBEING
# ===========================================================================
def _render_wellbeing_tab(report: AnalyticsReport) -> None:
    st.subheader("Life & Wellbeing")
    st.caption("Your wellbeing matters as much as your productivity.")

    wb = report.wellbeing

    w1, w2, w3 = st.columns(3)
    with w1:
        render_card("Mood", f"{wb.average_mood or '-'}/10", f"{wb.mood_observations} recorded")
    with w2:
        render_card("Energy", f"{wb.average_energy or '-'}/10", f"{wb.energy_observations} recorded")
    with w3:
        render_card("Reflections", f"{wb.reflection_days_count}/{wb.total_days}", "Days tracked")

    st.subheader("Mood & energy trends")
    if report.daily_series:
        days_lbl = [dp.weekday_label if report.period.period_type == "week" else dp.date_str[5:] for dp in report.daily_series]
        mood_vals = [dp.mood for dp in report.daily_series]
        energy_vals = [dp.energy for dp in report.daily_series]

        fig_wb = go.Figure()
        fig_wb.add_trace(go.Scatter(x=days_lbl, y=mood_vals, mode="lines+markers", name="Mood", line=dict(color="#3b82f6", width=2.5), marker=dict(size=6)))
        fig_wb.add_trace(go.Scatter(x=days_lbl, y=energy_vals, mode="lines+markers", name="Energy", line=dict(color="#22c55e", width=2.5), marker=dict(size=6)))

        fig_wb.update_layout(
            **DARK_LAYOUT,
            height=280,
            yaxis=dict(range=[1, 10], gridcolor="#2e3440"),
            xaxis=dict(gridcolor="rgba(0,0,0,0)"),
            legend=dict(orientation="h", yanchor="bottom", y=-0.25, xanchor="center", x=0.5),
        )
        st.plotly_chart(fig_wb, use_container_width=True)

    st.divider()
    st.subheader("Weekly wellbeing checklist")

    if not wb.checklist_matrix:
        st.info("No checklist items configured.")
        return

    WEEKDAYS = ["M", "T", "W", "T", "F", "S", "S"]
    header_html = "".join(f"<th style='text-align:center; padding:8px; color:#94a3b8;'>{w}</th>" for w in WEEKDAYS)

    rows_html = ""
    for item in wb.checklist_matrix:
        tds = ""
        for day_val in item["days"]:
            if day_val is True:
                badge = "<span style='display:inline-block; width:24px; height:24px; line-height:24px; text-align:center; border-radius:6px; background-color:#064e3b; color:#34d399; font-size:13px; font-weight:bold;'>✓</span>"
            elif day_val is False:
                badge = "<span style='display:inline-block; width:24px; height:24px; line-height:24px; text-align:center; border-radius:6px; background-color:#1e293b; color:#64748b; font-size:13px;'>–</span>"
            else:
                badge = "<span style='display:inline-block; width:24px; height:24px; line-height:24px; text-align:center; border-radius:6px; background-color:#1e222b; color:#475569; font-size:13px;'>–</span>"
            tds += f"<td style='text-align:center; padding:8px;'>{badge}</td>"

        rows_html += f"<tr><td style='padding:8px 0; color:#f8fafc; font-size:14px;'>{item['label']}</td>{tds}</tr>"

    st.markdown(
        f"""
        <table style="width:100%; border-collapse:collapse; margin-top:10px;">
            <thead>
                <tr>
                    <th style="text-align:left; padding:8px 0; color:#94a3b8;"></th>
                    {header_html}
                </tr>
            </thead>
            <tbody>
                {rows_html}
            </tbody>
        </table>
        """,
        unsafe_allow_html=True,
    )


# ===========================================================================
# TAB 5: SCHEDULE PATTERNS
# ===========================================================================
def _render_schedule_patterns_tab(report: AnalyticsReport) -> None:
    st.subheader("Schedule Patterns")

    pat = report.patterns

    p1, p2 = st.columns(2)
    with p1:
        render_card("Skipped activities", str(pat.skipped_count), f"{_fmt_hours(pat.skipped_planned_minutes)} planned")
    with p2:
        render_card("Unplanned activities", str(pat.unplanned_count), f"{_fmt_hours(pat.unplanned_minutes)} recorded")

    st.subheader("Why were activities skipped?")
    if not pat.skip_reasons:
        st.info("No skipped activities in this period.")
    else:
        max_cnt = max(pat.skip_reasons.values())
        for reason, cnt in pat.skip_reasons.items():
            st.markdown(
                f"""
                <div style="display:flex; justify-content:space-between; margin-bottom:4px;">
                    <span style="color:#f8fafc; font-size:14px;">{reason}</span>
                    <span style="color:#94a3b8; font-size:14px; font-weight:600;">{cnt}</span>
                </div>
                """,
                unsafe_allow_html=True,
            )
            st.progress(min(1.0, max(0.0, cnt / max(1, max_cnt))))

    st.subheader("Task completion by time of day")
    tod = pat.completion_by_time_of_day
    tod_data = []
    for bucket in ["Morning", "Afternoon", "Evening"]:
        total = tod[bucket]["total"]
        comp = tod[bucket]["completed"]
        rate = (comp / total * 100.0) if total > 0 else 0.0
        tod_data.append({"Bucket": bucket, "Rate": rate})

    fig_tod = go.Figure(
        data=[
            go.Bar(
                x=[d["Bucket"] for d in tod_data],
                y=[d["Rate"] for d in tod_data],
                marker_color="#205493",
            )
        ]
    )
    fig_tod.update_layout(
        **DARK_LAYOUT,
        height=260,
        yaxis=dict(range=[0, 100], ticksuffix="%", gridcolor="#2e3440"),
        xaxis=dict(gridcolor="rgba(0,0,0,0)"),
    )
    st.plotly_chart(fig_tod, use_container_width=True)

    st.subheader("Frequently logged unplanned activities")
    if not pat.frequent_unplanned:
        st.info("No unplanned activities logged in this period.")
    else:
        for item in pat.frequent_unplanned[:6]:
            st.markdown(
                f"""
                <div style="display:flex; justify-content:space-between; padding:8px 0; border-bottom:1px solid #1e293b;">
                    <span style="color:#f8fafc; font-size:14px;">{item['title']}</span>
                    <span style="color:#94a3b8; font-size:14px; font-weight:600;">{item['minutes']} min</span>
                </div>
                """,
                unsafe_allow_html=True,
            )


# ===========================================================================
# YEAR VIEW: HEATMAP AND MONTHLY INVESTMENT
# ===========================================================================
def _render_year_view(year: int, report: AnalyticsReport, db_path=None) -> None:
    st.subheader("Your Year in Time")
    st.caption(f"{year} · Historical activity patterns")

    # Category selector for heatmap
    categories = ["All recorded activities"] + [c.category for c in report.categories]
    selected_cat = st.selectbox("Activity category", categories, key="pa_year_cat_filter")

    heatmap_data = get_year_heatmap_data(year, category_filter=selected_cat, db_path=db_path)

    # 52 weeks x 7 days grid
    d_mins = heatmap_data["daily_minutes"]

    # Render CSS grid heatmap
    st.markdown(
        """
        <div style="display:flex; justify-content:flex-end; align-items:center; gap:6px; margin-bottom:10px;">
            <span style="color:#94a3b8; font-size:12px;">Less time</span>
            <span style="width:12px; height:12px; border-radius:2px; background-color:#1e293b; display:inline-block;"></span>
            <span style="width:12px; height:12px; border-radius:2px; background-color:#064e3b; display:inline-block;"></span>
            <span style="width:12px; height:12px; border-radius:2px; background-color:#059669; display:inline-block;"></span>
            <span style="width:12px; height:12px; border-radius:2px; background-color:#10b981; display:inline-block;"></span>
            <span style="width:12px; height:12px; border-radius:2px; background-color:#34d399; display:inline-block;"></span>
            <span style="color:#94a3b8; font-size:12px;">More time</span>
        </div>
        """,
        unsafe_allow_html=True,
    )

    # Generate matrix of 7 days x 52 weeks
    start_of_year = date(year, 1, 1)
    day_offset = start_of_year.weekday()

    cells_by_day = {d: [] for d in range(7)}
    for w in range(53):
        for d in range(7):
            cur_date = start_of_year + timedelta(days=w * 7 + d - day_offset)
            if cur_date.year == year:
                mins = d_mins.get(cur_date.isoformat(), 0)
                if mins == 0:
                    bg = "#1e293b"
                elif mins <= 60:
                    bg = "#064e3b"
                elif mins <= 120:
                    bg = "#059669"
                elif mins <= 240:
                    bg = "#10b981"
                else:
                    bg = "#34d399"
                cells_by_day[d].append(f"<div style='width:12px; height:12px; border-radius:2px; background-color:{bg}; margin:2px;' title='{cur_date.isoformat()}: {mins} min'></div>")
            else:
                cells_by_day[d].append("<div style='width:12px; height:12px; margin:2px;'></div>")

    row_labels = ["M", "", "W", "", "F", "", "S"]
    grid_html = ""
    for d in range(7):
        row_cells = "".join(cells_by_day[d])
        grid_html += f"<div style='display:flex; align-items:center;'><span style='width:16px; font-size:11px; color:#94a3b8;'>{row_labels[d]}</span>{row_cells}</div>"

    st.markdown(f"<div style='overflow-x:auto; padding-bottom:12px;'>{grid_html}</div>", unsafe_allow_html=True)

    st.divider()
    st.subheader("Monthly time investment")

    months = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
    m_hours = [heatmap_data["monthly_hours"][m] for m in range(1, 13)]

    fig_month = go.Figure(
        data=[
            go.Bar(
                x=months,
                y=m_hours,
                marker_color="#205493",
                name="Recorded hours",
            )
        ]
    )
    fig_month.update_layout(
        **DARK_LAYOUT,
        height=300,
        yaxis=dict(ticksuffix="h", gridcolor="#2e3440"),
        xaxis=dict(gridcolor="rgba(0,0,0,0)"),
    )
    st.plotly_chart(fig_month, use_container_width=True)
