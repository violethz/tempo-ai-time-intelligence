"""Streamlit UI for AI Personal Planner (Part 10, Exercises 07 & 09).

Provides interactive, 4-stage personal planning workflow:
Section A: Planning request & context configuration
Section B: Activity review, customization & multi-role balancing
Section C: CP-SAT schedule optimization & timeline visualization
Section D: Plan review, conflict validation & atomic SQLite persistence
"""

from __future__ import annotations

import streamlit as st
from datetime import date, datetime, timedelta
from typing import Any

from app.ai import (
    apply_ai_plan,
    interpret_planning_intent,
    recommend_activities,
    run_hybrid_planning_pipeline,
)
from app.ai_models import (
    PlanningConfigOverrides,
    PlanningIntent,
    RecommendedActivity,
)
from app.database import get_connection
from app.llm import AnthropicProvider, get_llm_provider
from app.models import PlanningPreferences
from app.optimizer import (
    _minutes_to_time,
    _time_to_minutes,
    validate_manual_proposals,
    validate_proposals_against_current_db,
)
from app.profiles import get_preferences, get_profile
from app.recurrence import generate_occurrences
from app.usage import estimate_cost, get_api_usage_summary, get_recent_api_calls
from app.workload import build_planning_context


def render_ai_planner_page(db_path=None) -> None:
    st.header("🤖 AI-Powered Personal Planner")
    st.caption("Intelligent intent interpretation, multi-role recommendations, and mathematical schedule optimization")

    # Display any success message from previous transaction
    if "ai_planner_applied_msg" in st.session_state:
        st.success(st.session_state.pop("ai_planner_applied_msg"))

    # -----------------------------------------------------------------------
    # Section A: Planning Request & Provider Status
    # -----------------------------------------------------------------------
    st.subheader("1. Planning Request & Context")

    # API Connectivity & Diagnostics expander
    with st.expander("⚙️ LLM Provider & API Usage Stats", expanded=False):
        prov = get_llm_provider()
        col_prov1, col_prov2 = st.columns([2, 1])
        with col_prov1:
            if prov is not None:
                st.markdown(f"**Configured Provider:** Anthropic Claude (`{getattr(prov, 'model', 'default')}`)")
            else:
                st.warning("No Anthropic API key configured. AI Planner is operating in **Offline Heuristic Mode**.")

        with col_prov2:
            if st.button("🔌 Test API Connection", use_container_width=True):
                if prov is not None:
                    with st.spinner("Pinging Anthropic API..."):
                        ok, msg = prov.verify_connectivity()
                        if ok:
                            st.success(msg)
                        else:
                            st.error(msg)
                else:
                    st.info("Operating offline. Set ANTHROPIC_API_KEY in your environment to enable Claude.")

        # Usage summary
        usage_sum = get_api_usage_summary(db_path=db_path)
        u1, u2, u3, u4 = st.columns(4)
        u1.metric("API Calls", usage_sum["total_requests"])
        u2.metric("Total Tokens", f"{usage_sum['total_tokens']:,}")
        u3.metric("Est. Cost (USD)", f"${usage_sum['estimated_cost_usd']:.4f}")
        u4.metric("Avg Latency", f"{usage_sum['avg_duration_seconds']:.2f}s")

        recent_calls = get_recent_api_calls(limit=5, db_path=db_path)
        if recent_calls:
            st.caption("Recent API Requests")
            st.dataframe(
                [
                    {
                        "Timestamp": c["request_timestamp"],
                        "Purpose": c["purpose"],
                        "Tokens": f"{c['input_tokens']} in / {c['output_tokens']} out",
                        "Time": f"{c['duration_seconds']:.2f}s",
                        "Cost": f"${c['estimated_cost_usd']:.5f}",
                        "Status": "✅ Success" if c["success"] else "❌ Failed",
                    }
                    for c in recent_calls
                ],
                use_container_width=True,
            )

    # Date and Role Selection
    row1_c1, row1_c2 = st.columns([1, 2])
    with row1_c1:
        selected_date = st.date_input("Target Date", value=date.today(), key="ai_planner_target_date")
    
    # Invalidate cached plan if date changed
    if st.session_state.get("ai_planner_last_date") != selected_date:
        st.session_state["ai_planner_last_date"] = selected_date
        st.session_state.pop("ai_planner_response", None)
        st.session_state.pop("ai_planner_opt_result", None)
        st.session_state.pop("ai_planner_custom_activities", None)

    # Make sure occurrences exist for target date
    generate_occurrences(selected_date, selected_date, db_path=db_path)
    ctx = build_planning_context(selected_date, db_path=db_path)

    profile_roles = (ctx.profile or {}).get("roles", [])
    with row1_c2:
        selected_roles = st.multiselect(
            "Plan across User Roles",
            options=profile_roles if profile_roles else ["General", "Professional", "Student", "Job Seeker", "Entrepreneur"],
            default=profile_roles if profile_roles else ["General"],
            help="Distributes recommendations across your active roles and responsibilities.",
        )

    # Natural-language user prompt
    user_prompt = st.text_area(
        "What would you like to accomplish today?",
        placeholder="e.g. Focus on job applications this morning, prep for technical interview in the afternoon, and keep up with my French learning goal.",
        help="Describe your priorities, energy level, constraints, or specific focus areas.",
        key="ai_planner_user_prompt",
    )

    # Configuration overrides
    with st.expander("🛠️ Optimization Preferences & Overrides", expanded=False):
        ov_c1, ov_c2 = st.columns(2)
        with ov_c1:
            respect_buffers = st.toggle("Respect transition buffers between activities", value=True)
            respect_focus_periods = st.toggle("Align high-focus tasks with preferred focus periods", value=True)
        with ov_c2:
            enforce_continuous = st.toggle("Enforce continuous focus limit with breaks", value=True)
            allow_moving_flex = st.toggle("Allow rescheduling existing flexible tasks", value=True)

    config_overrides = PlanningConfigOverrides(
        respect_buffers=respect_buffers,
        respect_focus_periods=respect_focus_periods,
        enforce_continuous_focus_limit=enforce_continuous,
        allow_moving_flexible_activities=allow_moving_flex,
    )

    # Capacity indicator
    st.info(
        f"📅 **Context for {selected_date.strftime('%A, %b %d')}:** "
        f"Remaining Capacity: **{ctx.remaining_available_capacity}m** | "
        f"Fixed Commitments: **{len(ctx.fixed_commitments)}** | "
        f"Active Goals: **{len(ctx.active_goals)}**"
    )

    # Recommendation Trigger
    if st.button("✨ Generate AI Recommendations", type="primary", use_container_width=True):
        with st.spinner("Analyzing intent and generating personalized recommendations..."):
            prov = get_llm_provider()
            intent = interpret_planning_intent(user_prompt, ctx, provider=prov)
            ai_resp = recommend_activities(ctx, intent, selected_roles=selected_roles, provider=prov)
            st.session_state["ai_planner_response"] = ai_resp
            st.session_state["ai_planner_selected_indices"] = list(range(len(ai_resp.recommended_activities)))
            st.session_state.pop("ai_planner_opt_result", None)
            st.rerun()

    ai_resp: AIPlanningResponse | None = st.session_state.get("ai_planner_response")
    if not ai_resp:
        st.caption("Enter your goals above and click 'Generate AI Recommendations' to begin.")
        return

    # -----------------------------------------------------------------------
    # Section B: Activity Review & Customization
    # -----------------------------------------------------------------------
    st.markdown("---")
    st.subheader("2. Review & Customize Recommendations")

    st.markdown(f"**Intent Summary:** {ai_resp.intent.primary_goal}")
    if ai_resp.summary:
        st.caption(f"💡 {ai_resp.summary}")

    # Active recommendations list
    recs = ai_resp.recommended_activities
    if "ai_planner_custom_activities" not in st.session_state:
        st.session_state["ai_planner_custom_activities"] = []
    custom_acts: list[RecommendedActivity] = st.session_state["ai_planner_custom_activities"]

    all_candidate_recs = recs + custom_acts
    selected_indices: list[int] = st.session_state.get("ai_planner_selected_indices", list(range(len(all_candidate_recs))))

    st.write(f"**Recommended Activities ({len(all_candidate_recs)} candidates):**")

    # Table/Card display
    total_selected_minutes = 0
    new_selected_indices = []

    for idx, act in enumerate(all_candidate_recs):
        is_selected_initial = idx in selected_indices
        with st.container():
            c_check, c_title, c_dur, c_prio, c_role = st.columns([0.5, 3, 1, 1, 1.5])
            with c_check:
                is_checked = st.checkbox("", value=is_selected_initial, key=f"rec_check_{idx}")
                if is_checked:
                    new_selected_indices.append(idx)
                    total_selected_minutes += act.duration_minutes
            with c_title:
                st.markdown(f"**{act.title}**")
                if act.description:
                    st.caption(act.description)
                if act.reasoning:
                    st.caption(f"_{act.reasoning}_")
            with c_dur:
                st.write(f"⏱️ {act.duration_minutes}m")
            with c_prio:
                badge_color = "red" if act.priority == "high" else ("orange" if act.priority == "medium" else "gray")
                st.markdown(f":{badge_color}[{act.priority.upper()}]")
            with c_role:
                badge_text = act.role_name or (f"Goal #{act.goal_id}" if act.goal_id else act.category)
                st.info(badge_text)

    st.session_state["ai_planner_selected_indices"] = new_selected_indices

    # Capacity comparison bar
    cap_pct = min(100.0, (total_selected_minutes / max(1, ctx.remaining_available_capacity)) * 100)
    st.progress(
        cap_pct / 100.0,
        text=f"Selected Activities: {total_selected_minutes}m / Available Capacity: {ctx.remaining_available_capacity}m ({cap_pct:.0f}%)",
    )
    if total_selected_minutes > ctx.remaining_available_capacity:
        st.warning("⚠️ Selected activities exceed remaining available capacity. Some may be unscheduled by the optimizer.")

    # Add Custom Activity form
    with st.expander("➕ Add Custom Activity", expanded=False):
        with st.form("add_custom_act_form"):
            ca_c1, ca_c2 = st.columns([3, 1])
            with ca_c1:
                ca_title = st.text_input("Activity Title", placeholder="e.g. Follow up with recruiter")
            with ca_c2:
                ca_dur = st.number_input("Duration (min)", min_value=15, max_value=360, value=30, step=15)
            ca_c3, ca_c4 = st.columns(2)
            with ca_c3:
                ca_prio = st.selectbox("Priority", ["high", "medium", "low"], index=1)
            with ca_c4:
                ca_cat = st.selectbox("Category", ["focus", "admin", "health", "learning", "general"], index=0)
            if st.form_submit_button("Add Activity"):
                if ca_title.strip():
                    new_act = RecommendedActivity(
                        title=ca_title.strip(),
                        duration_minutes=int(ca_dur),
                        priority=ca_prio,
                        category=ca_cat,
                        reasoning="User manually added activity.",
                    )
                    st.session_state["ai_planner_custom_activities"].append(new_act)
                    # Automatically select it
                    st.session_state["ai_planner_selected_indices"].append(len(all_candidate_recs))
                    st.rerun()

    # -----------------------------------------------------------------------
    # Section C: Mathematical CP-SAT Schedule Optimization
    # -----------------------------------------------------------------------
    st.markdown("---")
    st.subheader("3. Schedule Optimization (CP-SAT)")

    if st.button("⚡ Optimize Schedule", type="primary", use_container_width=True):
        selected_acts = [all_candidate_recs[i] for i in new_selected_indices]
        with st.spinner("Running CP-SAT solver to compute optimal conflict-free schedule..."):
            _, opt_result = run_hybrid_planning_pipeline(
                ctx,
                user_message=user_prompt,
                selected_recommendations=selected_acts,
                selected_roles=selected_roles,
                config_overrides=config_overrides,
                db_path=db_path,
            )
            st.session_state["ai_planner_opt_result"] = opt_result
            st.session_state.pop("ai_planner_manual_time_edits", None)
            st.rerun()

    opt_res = st.session_state.get("ai_planner_opt_result")
    if not opt_res:
        st.caption("Select your desired activities and click 'Optimize Schedule'.")
        return

    # Diagnostics banner
    d1, d2, d3, d4 = st.columns(4)
    status_icon = "✅" if opt_res.solver_status in ("OPTIMAL", "FEASIBLE") else "⚠️"
    d1.metric("Solver Status", f"{status_icon} {opt_res.solver_status}")
    d2.metric("Planned Time", f"{opt_res.planned_activity_minutes}m")
    d3.metric("Remaining Free", f"{opt_res.remaining_capacity_minutes}m")
    d4.metric("Solver Runtime", f"{opt_res.runtime_seconds:.3f}s")

    # Chronological Schedule View
    st.write("#### 🗓️ Optimized Daily Timeline")
    
    # Merge fixed commitments, completed, and proposals chronologically
    timeline_items = []
    for f in ctx.fixed_commitments:
        if f.get("status") != "skipped" and f.get("start_time") and f.get("end_time"):
            timeline_items.append({
                "type": "fixed",
                "title": f.get("title"),
                "start": f["start_time"],
                "end": f["end_time"],
                "duration": f.get("estimated_minutes", 0),
                "badge": "🔒 Fixed Commitment",
                "color": "#e0e0e0",
            })

    for c in ctx.completed_and_skipped:
        if c.get("status") == "completed" and c.get("start_time") and c.get("end_time"):
            timeline_items.append({
                "type": "completed",
                "title": c.get("title"),
                "start": c["start_time"],
                "end": c["end_time"],
                "duration": c.get("estimated_minutes", 0),
                "badge": "✅ Completed",
                "color": "#d4edda",
            })

    time_edits = st.session_state.get("ai_planner_manual_time_edits", {})

    for p in opt_res.proposed_schedule:
        if p.proposed_start_time:
            key_id = f"prop_{p.task_id}_{p.occurrence_id}"
            current_start = time_edits.get(key_id, p.proposed_start_time)
            badge = "✨ AI Recommendation" if p.task_id < 0 else "🔄 Existing Flexible Task"
            timeline_items.append({
                "type": "proposal",
                "proposal": p,
                "key_id": key_id,
                "title": getattr(p, "title", f"Activity #{p.task_id}"),
                "start": current_start,
                "end": p.proposed_end_time,
                "duration": p.duration_minutes,
                "badge": badge,
                "reason": p.reason,
            })

    timeline_items.sort(key=lambda x: (x["start"] or "99:99", x["title"]))

    # Render Timeline Items
    for item in timeline_items:
        with st.container():
            if item["type"] in ("fixed", "completed"):
                st.markdown(
                    f"**{item['start']} – {item['end']}** ({item['duration']}m) | "
                    f"**{item['title']}** `{item['badge']}`"
                )
            else:
                p = item["proposal"]
                col_t1, col_t2, col_t3 = st.columns([1.5, 3.5, 1])
                with col_t1:
                    new_st = st.text_input(
                        "Start (HH:MM)",
                        value=item["start"] or "",
                        key=f"edit_st_{item['key_id']}",
                        label_visibility="collapsed",
                    )
                    if new_st != item["start"]:
                        if "ai_planner_manual_time_edits" not in st.session_state:
                            st.session_state["ai_planner_manual_time_edits"] = {}
                        st.session_state["ai_planner_manual_time_edits"][item["key_id"]] = new_st
                with col_t2:
                    st.markdown(f"**{item['title']}** `{item['badge']}`")
                    if item.get("reason"):
                        st.caption(item["reason"])
                with col_t3:
                    st.write(f"⏱️ {item['duration']}m")

    # Unscheduled activities display
    if opt_res.unscheduled_activities:
        with st.expander(f"⚠️ Unscheduled Activities ({len(opt_res.unscheduled_activities)})", expanded=True):
            for u in opt_res.unscheduled_activities:
                st.write(f"- **{u.title}** ({u.duration_minutes}m): _{u.reason}_")

    # -----------------------------------------------------------------------
    # Section D: Review, Validation & Approval
    # -----------------------------------------------------------------------
    st.markdown("---")
    st.subheader("4. Review & Approval")

    # Reconstruct modified proposals for validation
    adjusted_proposals = []
    for p in opt_res.proposed_schedule:
        key_id = f"prop_{p.task_id}_{p.occurrence_id}"
        adj_st = time_edits.get(key_id, p.proposed_start_time)
        adj_et = p.proposed_end_time
        if adj_st and adj_st != p.proposed_start_time:
            try:
                dt_s = datetime.strptime(adj_st, "%H:%M")
                adj_et = (dt_s + timedelta(minutes=p.duration_minutes or 30)).strftime("%H:%M")
            except ValueError:
                pass

        adjusted_proposals.append(
            p.__class__(
                task_id=p.task_id,
                occurrence_id=p.occurrence_id,
                proposed_date=p.proposed_date,
                proposed_start_time=adj_st,
                proposed_end_time=adj_et,
                duration_minutes=p.duration_minutes,
                priority=p.priority,
                reason=p.reason,
                is_fixed=p.is_fixed,
            )
        )

    # Validate manual edits
    is_valid_manual, manual_issues = validate_manual_proposals(adjusted_proposals, ctx)
    if not is_valid_manual:
        st.error("Validation issues detected in manual schedule adjustments:")
        for issue in manual_issues:
            st.error(f"- {issue}")

    btn_col1, btn_col2 = st.columns([2, 1])
    with btn_col1:
        if st.button(
            "✅ Apply AI Schedule to Calendar",
            type="primary",
            disabled=not is_valid_manual,
            use_container_width=True,
        ):
            try:
                selected_acts = [all_candidate_recs[i] for i in new_selected_indices]
                written = apply_ai_plan(
                    adjusted_proposals,
                    new_activities=selected_acts,
                    target_date=selected_date,
                    db_path=db_path,
                )
                st.session_state["ai_planner_applied_msg"] = (
                    f"🎉 Successfully applied {written} schedule entries to {selected_date}! "
                    f"Your calendar is now updated."
                )
                st.session_state.pop("ai_planner_response", None)
                st.session_state.pop("ai_planner_opt_result", None)
                st.session_state.pop("ai_planner_manual_time_edits", None)
                st.session_state.pop("ai_planner_custom_activities", None)
                st.rerun()
            except Exception as e:
                st.error(f"Failed to apply plan: {str(e)}")

    with btn_col2:
        if st.button("❌ Discard Plan", use_container_width=True):
            st.session_state.pop("ai_planner_response", None)
            st.session_state.pop("ai_planner_opt_result", None)
            st.session_state.pop("ai_planner_manual_time_edits", None)
            st.session_state.pop("ai_planner_custom_activities", None)
            st.rerun()
