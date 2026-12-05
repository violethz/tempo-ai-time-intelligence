"""Mathematical Scheduling and Optimization Engine for Tempo using Google OR-Tools CP-SAT.

Implements deterministic daily schedule optimization, respecting hard constraints,
soft preferences, multi-objective priorities, and goal alignments.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta
from typing import Any, Optional

from ortools.sat.python import cp_model

from app.database import get_connection
from app.models import PlanningContext, default_is_productive
from app.scheduling import (
    ScheduleProposal,
    _intervals_overlap,
    _merge_intervals,
    _time_to_minutes,
    detect_conflicts,
)


def _minutes_to_time(minutes: int) -> str:
    """Convert minutes from midnight to HH:MM string."""
    m = max(0, minutes) % 1440
    hours = m // 60
    mins = m % 60
    return f"{hours:02d}:{mins:02d}"


# ---------------------------------------------------------------------------
# Exercise 02: Optimization Input & Output Models
# ---------------------------------------------------------------------------


@dataclass
class OptimizationConfig:
    """Configuration parameters for the mathematical scheduling engine."""

    planning_date: Optional[str] = None
    max_solver_runtime_seconds: float = 10.0
    planning_strategy: str = "balanced"  # balanced | priority_first | goal_oriented
    objective_weights: Optional[dict[str, int]] = None
    allow_moving_flexible_activities: bool = True
    include_unscheduled_activities: bool = True
    random_seed: int = 42
    respect_buffers: bool = True
    respect_focus_periods: bool = True
    respect_meal_breaks: bool = True
    enforce_continuous_focus_limit: bool = True

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class UnscheduledActivity:
    """An activity that could not be scheduled, with diagnostic rationale."""

    task_id: int
    occurrence_id: Optional[int] = None
    title: str = ""
    duration_minutes: int = 0
    priority: str = "medium"
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class OptimizationDiagnostics:
    """Solver telemetry, constraint counts, and diagnostics."""

    solver_status: str = "UNKNOWN"
    wall_clock_time_seconds: float = 0.0
    user_time_seconds: float = 0.0
    objective_value: Optional[float] = None
    best_objective_bound: Optional[float] = None
    num_variables: int = 0
    num_constraints: int = 0
    warnings: list[str] = field(default_factory=list)
    conflicts: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class OptimizationResult:
    """Complete output produced by the mathematical optimization engine."""

    solver_status: str
    proposed_schedule: list[ScheduleProposal] = field(default_factory=list)
    unscheduled_activities: list[UnscheduledActivity] = field(default_factory=list)
    planned_activity_minutes: int = 0
    remaining_capacity_minutes: int = 0
    goal_contributions: dict[int, int] = field(default_factory=dict)
    objective_score: Optional[float] = None
    runtime_seconds: float = 0.0
    diagnostics: OptimizationDiagnostics = field(default_factory=OptimizationDiagnostics)

    def to_dict(self) -> dict[str, Any]:
        return {
            "solver_status": self.solver_status,
            "proposed_schedule": [asdict(p) for p in self.proposed_schedule],
            "unscheduled_activities": [asdict(u) for u in self.unscheduled_activities],
            "planned_activity_minutes": self.planned_activity_minutes,
            "remaining_capacity_minutes": self.remaining_capacity_minutes,
            "goal_contributions": self.goal_contributions,
            "objective_score": self.objective_score,
            "runtime_seconds": self.runtime_seconds,
            "diagnostics": self.diagnostics.to_dict(),
        }

    def to_json(self, indent: int = 2) -> str:
        return json.dumps(self.to_dict(), indent=indent)


# ---------------------------------------------------------------------------
# Exercise 05: Multi-Objective Strategy Weights
# ---------------------------------------------------------------------------


STRATEGY_WEIGHTS: dict[str, dict[str, int]] = {
    "balanced": {
        "scheduled_bonus": 200,
        "priority_high": 600,
        "priority_medium": 300,
        "priority_low": 100,
        "deadline_imminent": 400,
        "goal_linked": 350,
        "goal_preferred_day": 200,
        "focus_period_match": 250,
        "preserve_start_time": 150,
    },
    "priority_first": {
        "scheduled_bonus": 100,
        "priority_high": 1200,
        "priority_medium": 400,
        "priority_low": 50,
        "deadline_imminent": 600,
        "goal_linked": 150,
        "goal_preferred_day": 100,
        "focus_period_match": 150,
        "preserve_start_time": 100,
    },
    "goal_oriented": {
        "scheduled_bonus": 150,
        "priority_high": 400,
        "priority_medium": 200,
        "priority_low": 50,
        "deadline_imminent": 300,
        "goal_linked": 900,
        "goal_preferred_day": 500,
        "focus_period_match": 300,
        "preserve_start_time": 100,
    },
}


# ---------------------------------------------------------------------------
# Exercises 03, 04, 05: CP-SAT Optimization Solver Implementation
# ---------------------------------------------------------------------------


def optimize_daily_schedule(
    planning_context: PlanningContext,
    config: Optional[OptimizationConfig] = None,
) -> OptimizationResult:
    """Generate an optimal daily schedule proposal using Google OR-Tools CP-SAT.

    Does NOT modify the database. Produces ScheduleProposal objects ready
    for user review, adjustment, or atomic persistence.

    Enforces all 12 hard constraints:
    1. Fixed appointments cannot be moved.
    2. Completed and skipped occurrences cannot be rescheduled.
    3. Existing completed activities remain historical occupied intervals.
    4. Skipped activities do not occupy future planning capacity.
    5. Selected activities must fit inside valid availability windows.
    6. Activity durations must be preserved (indivisible tasks).
    7. Earliest start and latest finish constraints must be respected.
    8. Scheduled activities cannot overlap protected intervals or each other.
    9. Maximum productive minutes per day must be respected.
    10. Existing recurring occurrence identities must be preserved.
    11. Activities must not be duplicated.
    12. Cross-midnight commitments are represented correctly.
    """
    if config is None:
        config = OptimizationConfig()

    target_date_str = config.planning_date or planning_context.planning_date
    target_d = date.fromisoformat(target_date_str)
    strategy = config.planning_strategy if config.planning_strategy in STRATEGY_WEIGHTS else "balanced"
    weights = config.objective_weights or STRATEGY_WEIGHTS[strategy]

    model = cp_model.CpModel()
    diagnostics = OptimizationDiagnostics()

    # 1. Determine Protected Intervals (Hard Constraints 1, 2, 3, 4, 5, 8, 12)
    # Time horizon: 0 to 1440 minutes (24h)
    HORIZON = 1440

    # 1a. Sleep Routine: Non-waking hours
    routine = planning_context.daily_routine
    wake_time_str = routine.get("wake_up_time", "07:00")
    sleep_time_str = routine.get("bedtime", "23:00")
    wake_m = _time_to_minutes(wake_time_str)
    sleep_m = _time_to_minutes(sleep_time_str)

    sleep_intervals: list[tuple[int, int]] = []
    effective_sleep_m = 1440 if sleep_m == 0 else sleep_m
    if effective_sleep_m > wake_m:
        # Awake from wake_m to effective_sleep_m
        if wake_m > 0:
            sleep_intervals.append((0, wake_m))
        if effective_sleep_m < HORIZON:
            sleep_intervals.append((effective_sleep_m, HORIZON))
    else:
        # Bedtime during early morning (e.g. 01:00) and wake up later (e.g. 09:00)
        sleep_intervals.append((effective_sleep_m, wake_m))

    # 1b. Availability Windows
    # If explicit availability windows are configured, hours outside are unavailable
    weekly_windows = planning_context.weekly_availability
    available_windows = [
        w for w in weekly_windows
        if w.get("is_available", True)
    ]

    window_blocked: list[tuple[int, int]] = []
    if weekly_windows:
        if available_windows:
            parsed_windows = []
            for w in available_windows:
                ws = _time_to_minutes(w["start_time"])
                we = _time_to_minutes(w["end_time"])
                if we > ws:
                    parsed_windows.append((ws, we))
            merged_available = _merge_intervals(parsed_windows)

            # Invert available intervals into blocked intervals across [0, 1440]
            cur = 0
            for ws, we in merged_available:
                if ws > cur:
                    window_blocked.append((cur, ws))
                cur = max(cur, we)
            if cur < HORIZON:
                window_blocked.append((cur, HORIZON))
        else:
            # Explicitly configured as unavailable on this day
            window_blocked.append((0, HORIZON))
    else:
        # If no availability windows configured at all, default working window is bounded by waking hours
        window_blocked.extend(sleep_intervals)

    # 1c. Configured Meal Breaks and Protected Routines (Exercise 04 + Shower & Custom Routines)
    meal_intervals: list[tuple[int, int]] = []
    if config.respect_meal_breaks:
        lunch_s = routine.get("lunch_start_time")
        lunch_d = routine.get("lunch_duration_minutes") or 0
        if lunch_s and lunch_d > 0:
            ls = _time_to_minutes(lunch_s)
            meal_intervals.append((ls, ls + lunch_d))

        dinner_s = routine.get("dinner_start_time")
        dinner_d = routine.get("dinner_duration_minutes") or 0
        if dinner_s and dinner_d > 0:
            ds = _time_to_minutes(dinner_s)
            meal_intervals.append((ds, ds + dinner_d))

        shower_s = routine.get("shower_start_time")
        shower_d = routine.get("shower_duration_minutes") or 0
        if shower_s and shower_d > 0:
            ss = _time_to_minutes(shower_s)
            meal_intervals.append((ss, ss + shower_d))

        for cr in routine.get("custom_routines") or []:
            cs = cr.get("start_time")
            cd = cr.get("duration_minutes") or 0
            if cs and cd > 0:
                c_start_m = _time_to_minutes(cs)
                meal_intervals.append((c_start_m, c_start_m + cd))

    # 1d. Fixed Appointments (Hard Constraint 1)
    fixed_intervals: list[tuple[int, int]] = []
    for f in planning_context.fixed_commitments:
        if f.get("status") == "skipped":
            continue
        st = f.get("start_time")
        et = f.get("end_time")
        if st and et:
            fs = _time_to_minutes(st)
            fe = _time_to_minutes(et)
            if fe > fs:
                fixed_intervals.append((fs, fe))
            elif fe < fs:
                # Cross-midnight fixed activity from earlier
                fixed_intervals.append((fs, HORIZON))
                fixed_intervals.append((0, fe))

    # 1e. Completed Activities (Hard Constraint 2, 3)
    completed_intervals: list[tuple[int, int]] = []
    for c in planning_context.completed_and_skipped:
        if c.get("status") == "completed":
            st = c.get("start_time")
            et = c.get("end_time")
            if st and et:
                cs = _time_to_minutes(st)
                ce = _time_to_minutes(et)
                if ce > cs:
                    completed_intervals.append((cs, ce))

    # Combine and merge all protected intervals
    all_protected = _merge_intervals(
        window_blocked + meal_intervals + fixed_intervals + completed_intervals
    )

    # Convert protected intervals to CP-SAT fixed intervals for AddNoOverlap
    no_overlap_intervals = []
    for idx, (ps, pe) in enumerate(all_protected):
        p_dur = pe - ps
        if p_dur > 0:
            p_start = model.NewConstant(ps)
            p_end = model.NewConstant(pe)
            p_interval = model.NewIntervalVar(p_start, p_dur, p_end, f"protected_{idx}")
            no_overlap_intervals.append(p_interval)

    # 2. Daily Productive Limit & Preferences (Hard Constraint 9, Exercise 04)
    prod_prefs = planning_context.productivity_preferences
    max_productive_min = prod_prefs.get("max_productive_minutes_per_day", 480)
    buffer_min = prod_prefs.get("preferred_transition_buffer", 0) if config.respect_buffers else 0
    min_break = prod_prefs.get("min_break_duration", 15)
    max_continuous_focus = prod_prefs.get("max_continuous_focus_duration", 90)

    # Productive fixed and completed minutes count toward daily productive limit (Exercise 00 audit)
    existing_productive_min = 0
    for f in planning_context.fixed_commitments:
        if f.get("status") != "skipped" and f.get("start_time") and f.get("end_time"):
            dur = f.get("estimated_minutes") or (_time_to_minutes(f["end_time"]) - _time_to_minutes(f["start_time"]))
            f_prod = bool(f["is_productive"]) if f.get("is_productive") is not None else default_is_productive(f.get("category"))
            if dur > 0 and f_prod:
                existing_productive_min += dur

    for c in planning_context.completed_and_skipped:
        if c.get("status") == "completed" and c.get("start_time") and c.get("end_time"):
            dur = c.get("estimated_minutes") or (_time_to_minutes(c["end_time"]) - _time_to_minutes(c["start_time"]))
            c_prod = bool(c["is_productive"]) if c.get("is_productive") is not None else default_is_productive(c.get("category"))
            if dur > 0 and c_prod:
                existing_productive_min += dur

    effective_max_productive = max(0, max_productive_min - existing_productive_min)

    # Preferred focus periods (Exercise 04, 05)
    preferred_focus = prod_prefs.get("preferred_focus_periods", ["morning"])
    focus_windows: list[tuple[int, int]] = []
    if config.respect_focus_periods:
        if "morning" in preferred_focus:
            focus_windows.append((9 * 60, 12 * 60))  # 09:00 - 12:00
        if "afternoon" in preferred_focus:
            focus_windows.append((13 * 60, 17 * 60))  # 13:00 - 17:00
        if "evening" in preferred_focus:
            focus_windows.append((18 * 60, 21 * 60))  # 18:00 - 21:00

    # Active goals lookup for weighting
    active_goals_by_id = {g["id"]: g for g in planning_context.active_goals}

    # 3. Candidate Flexible Activities (Hard Constraints 6, 7, 10, 11)
    # Gather candidates from flexible_tasks and unscheduled_tasks
    candidates: list[dict[str, Any]] = []
    seen_occ_ids: set[int] = set()
    seen_task_ids: set[int] = set()

    all_flex = list(planning_context.flexible_tasks)
    if config.include_unscheduled_activities:
        for u in planning_context.unscheduled_tasks:
            if not u.get("is_fixed"):
                all_flex.append(u)

    unscheduled_activities: list[UnscheduledActivity] = []

    for task_item in all_flex:
        occ_id = task_item.get("occurrence_id")
        t_id = task_item.get("task_id")
        title = task_item.get("title", f"Task {t_id}")
        dur = task_item.get("estimated_minutes") or 30

        # Avoid duplicates (Hard Constraint 11)
        if occ_id is not None:
            if occ_id in seen_occ_ids:
                continue
            seen_occ_ids.add(occ_id)
        elif t_id in seen_task_ids:
            continue
        seen_task_ids.add(t_id)

        # Check continuous focus limit incompatibility (Exercise 04)
        category_str = (task_item.get("category") or "").lower()
        is_focus_task = category_str in ("focus", "deep work", "study", "engineering", "coding", "writing")
        if config.enforce_continuous_focus_limit and is_focus_task and dur > max_continuous_focus:
            unscheduled_activities.append(
                UnscheduledActivity(
                    task_id=t_id,
                    occurrence_id=occ_id,
                    title=title,
                    duration_minutes=dur,
                    priority=task_item.get("priority", "medium"),
                    reason=f"Exceeds maximum continuous focus limit ({dur}m > {max_continuous_focus}m).",
                )
            )
            continue

        # Check earliest / latest bounds (Hard Constraint 7)
        earliest_m = 0
        latest_m = HORIZON

        if task_item.get("earliest_start_time"):
            earliest_m = max(earliest_m, _time_to_minutes(task_item["earliest_start_time"]))

        if task_item.get("latest_end_time"):
            latest_m = min(latest_m, _time_to_minutes(task_item["latest_end_time"]))

        if earliest_m + dur > latest_m:
            unscheduled_activities.append(
                UnscheduledActivity(
                    task_id=t_id,
                    occurrence_id=occ_id,
                    title=title,
                    duration_minutes=dur,
                    priority=task_item.get("priority", "medium"),
                    reason=f"Cannot fit within time bounds ({task_item.get('earliest_start_time')}–{task_item.get('latest_end_time')}).",
                )
            )
            continue

        # If not allowed to move existing flexible activities and already scheduled:
        orig_start = task_item.get("start_time")
        if not config.allow_moving_flexible_activities and orig_start:
            earliest_m = _time_to_minutes(orig_start)
            latest_m = earliest_m + dur

        is_prod = (
            bool(task_item["is_productive"])
            if task_item.get("is_productive") is not None
            else default_is_productive(task_item.get("category"))
        )

        candidates.append({
            "task_id": t_id,
            "occurrence_id": occ_id,
            "title": title,
            "duration": dur,
            "priority": task_item.get("priority", "medium"),
            "category": task_item.get("category", "general"),
            "is_productive": is_prod,
            "is_focus": is_focus_task,
            "earliest_m": earliest_m,
            "latest_m": latest_m,
            "orig_start": orig_start,
            "goal_id": task_item.get("goal_id"),
        })

    # 4. Build Decision Variables for Candidates (Exercise 03)
    candidate_vars: list[dict[str, Any]] = []
    objective_terms: list[Any] = []
    productive_durations: list[Any] = []

    for idx, c in enumerate(candidates):
        dur = c["duration"]
        earliest_m = c["earliest_m"]
        latest_m = c["latest_m"]

        presence_var = model.NewBoolVar(f"presence_{idx}")
        start_var = model.NewIntVar(earliest_m, max(earliest_m, latest_m - dur), f"start_{idx}")
        end_var = model.NewIntVar(earliest_m + dur, latest_m, f"end_{idx}")

        # Interval variable (exact activity duration)
        interval_var = model.NewOptionalIntervalVar(
            start_var, dur, end_var, presence_var, f"interval_{idx}"
        )
        model.Add(end_var == start_var + dur).OnlyEnforceIf(presence_var)
        no_overlap_intervals.append(interval_var)

        # Weight calculation for candidate (Exercise 05)
        prio_key = f"priority_{c['priority'].lower()}"
        base_prio_weight = weights.get(prio_key, weights.get("priority_medium", 300))
        bonus_weight = weights.get("scheduled_bonus", 200)

        total_weight = base_prio_weight + bonus_weight

        # Goal contribution weight (scaled by remaining target, Exercise 00 audit)
        goal_id = c.get("goal_id")
        if goal_id and goal_id in active_goals_by_id:
            g = active_goals_by_id[goal_id]
            base_goal_wt = weights.get("goal_linked", 350)
            target_min = g.get("target_weekly_minutes") or g.get("target_minutes") or 0
            current_min = g.get("current_weekly_minutes") or g.get("current_minutes") or 0
            if target_min > 0:
                rem = max(0, target_min - current_min)
                if rem > 0:
                    scale = min(1.0, rem / target_min)
                    total_weight += int(base_goal_wt * scale)
                else:
                    total_weight += int(base_goal_wt * 0.1)
            else:
                total_weight += base_goal_wt

            if target_d.weekday() in g.get("preferred_days", []):
                total_weight += weights.get("goal_preferred_day", 200)

        # Deadline weight (check if today is near deadline)
        # Add term to objective
        term = presence_var * total_weight

        # Retain existing start time preference
        if c["orig_start"] is not None:
            orig_m = _time_to_minutes(c["orig_start"])
            if orig_m >= earliest_m and orig_m + dur <= latest_m:
                keep_var = model.NewBoolVar(f"keep_start_{idx}")
                model.Add(start_var == orig_m).OnlyEnforceIf(keep_var)
                model.Add(keep_var <= presence_var)
                term += keep_var * weights.get("preserve_start_time", 150)

        # Focus period preference
        if focus_windows:
            for f_idx, (f_start, f_end) in enumerate(focus_windows):
                if dur <= (f_end - f_start):
                    focus_match_var = model.NewBoolVar(f"focus_match_{idx}_{f_idx}")
                    model.Add(start_var >= f_start).OnlyEnforceIf(focus_match_var)
                    model.Add(end_var <= f_end).OnlyEnforceIf(focus_match_var)
                    model.Add(focus_match_var <= presence_var)
                    term += focus_match_var * weights.get("focus_period_match", 200)

        objective_terms.append(term)
        if c.get("is_productive", True):
            productive_durations.append(presence_var * dur)

        candidate_vars.append({
            "candidate": c,
            "presence": presence_var,
            "start": start_var,
            "end": end_var,
        })

    # 5. Add Overlap, Inter-Task Buffers, and Productive Limits Constraints
    if no_overlap_intervals:
        model.AddNoOverlap(no_overlap_intervals)

    # Inter-activity transition buffers and consecutive focus limits (Exercise 04, 00 audit)
    if len(candidate_vars) > 1:
        for i in range(len(candidate_vars)):
            for j in range(i + 1, len(candidate_vars)):
                c_i = candidate_vars[i]
                c_j = candidate_vars[j]
                b_ij = model.NewBoolVar(f"before_{i}_{j}")

                # Determine minimum separation gap
                gap = buffer_min
                # If both are focus tasks and combined duration exceeds continuous limit:
                if (c_i["candidate"]["is_focus"] and c_j["candidate"]["is_focus"] and
                        (c_i["candidate"]["duration"] + c_j["candidate"]["duration"] > max_continuous_focus)):
                    gap = max(gap, min_break)

                if gap > 0:
                    model.Add(c_j["start"] >= c_i["end"] + gap).OnlyEnforceIf([b_ij, c_i["presence"], c_j["presence"]])
                    model.Add(c_i["start"] >= c_j["end"] + gap).OnlyEnforceIf([b_ij.Not(), c_i["presence"], c_j["presence"]])

    if productive_durations:
        model.Add(sum(productive_durations) <= effective_max_productive)

    if objective_terms:
        model.Maximize(sum(objective_terms))

    # 6. Solve Model
    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = config.max_solver_runtime_seconds
    solver.parameters.random_seed = config.random_seed
    solver.parameters.num_workers = 1  # Deterministic execution

    status = solver.Solve(model)
    status_name = solver.StatusName(status)

    diagnostics.solver_status = status_name
    diagnostics.wall_clock_time_seconds = solver.WallTime()
    diagnostics.user_time_seconds = solver.UserTime()
    diagnostics.num_variables = len(model.Proto().variables)
    diagnostics.num_constraints = len(model.Proto().constraints)

    if status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        diagnostics.objective_value = solver.ObjectiveValue()
        diagnostics.best_objective_bound = solver.BestObjectiveBound()
    else:
        diagnostics.warnings.append(f"Solver terminated with status: {status_name}")

    # 7. Extract Proposed Schedule & Unscheduled Activities
    proposed_schedule: list[ScheduleProposal] = []
    goal_contributions: dict[int, int] = {}
    planned_minutes = 0

    if status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        for item in candidate_vars:
            c = item["candidate"]
            is_present = solver.BooleanValue(item["presence"])
            if is_present:
                s_min = solver.Value(item["start"])
                e_min = solver.Value(item["end"])
                s_time = _minutes_to_time(s_min)
                e_time = _minutes_to_time(e_min)

                # Formulate human-readable reason
                reasons = [f"{c['priority'].capitalize()} priority"]
                if c.get("goal_id"):
                    g_title = active_goals_by_id.get(c["goal_id"], {}).get("title", f"Goal #{c['goal_id']}")
                    reasons.append(f"Contributes to goal '{g_title}'")
                    goal_contributions[c["goal_id"]] = goal_contributions.get(c["goal_id"], 0) + c["duration"]

                for f_start, f_end in focus_windows:
                    if s_min >= f_start and e_min <= f_end:
                        reasons.append("Scheduled during preferred focus period")
                        break

                reason_str = "Scheduled by Smart Planner (" + ", ".join(reasons) + ")"

                proposal = ScheduleProposal(
                    task_id=c["task_id"],
                    occurrence_id=c["occurrence_id"],
                    proposed_date=target_date_str,
                    proposed_start_time=s_time,
                    proposed_end_time=e_time,
                    duration_minutes=c["duration"],
                    priority=c["priority"],
                    reason=reason_str,
                    is_fixed=False,
                )
                proposed_schedule.append(proposal)
                planned_minutes += c["duration"]
            else:
                unscheduled_activities.append(
                    UnscheduledActivity(
                        task_id=c["task_id"],
                        occurrence_id=c["occurrence_id"],
                        title=c["title"],
                        duration_minutes=c["duration"],
                        priority=c["priority"],
                        reason="Lower priority or excluded due to capacity / productive limits.",
                    )
                )
                # Unselected existing flexible activities generate an unschedule proposal (Exercise 00 audit)
                if c["orig_start"] is not None and config.allow_moving_flexible_activities:
                    proposed_schedule.append(
                        ScheduleProposal(
                            task_id=c["task_id"],
                            occurrence_id=c["occurrence_id"],
                            proposed_date=target_date_str,
                            proposed_start_time=None,
                            proposed_end_time=None,
                            duration_minutes=c["duration"],
                            priority=c["priority"],
                            reason="Unscheduled by Smart Planner to make room for higher-value activities.",
                            is_fixed=False,
                        )
                    )
    else:
        # If solver found no solution, all candidates are unscheduled
        for item in candidate_vars:
            c = item["candidate"]
            unscheduled_activities.append(
                UnscheduledActivity(
                    task_id=c["task_id"],
                    occurrence_id=c["occurrence_id"],
                    title=c["title"],
                    duration_minutes=c["duration"],
                    priority=c["priority"],
                    reason=f"Solver status {status_name}: could not be scheduled.",
                )
            )
            if c["orig_start"] is not None and config.allow_moving_flexible_activities:
                proposed_schedule.append(
                    ScheduleProposal(
                        task_id=c["task_id"],
                        occurrence_id=c["occurrence_id"],
                        proposed_date=target_date_str,
                        proposed_start_time=None,
                        proposed_end_time=None,
                        duration_minutes=c["duration"],
                        priority=c["priority"],
                        reason="Unscheduled by Smart Planner (solver found no feasible solution).",
                        is_fixed=False,
                    )
                )

    # 8. Sort proposed schedule chronologically
    proposed_schedule.sort(key=lambda p: (p.proposed_start_time or "99:99", p.task_id))

    # 9. Independent Validation (Exercise 06)
    # Check no overlaps among proposed schedule and fixed commitments
    all_final_intervals: list[tuple[int, int]] = []
    for f in fixed_intervals:
        all_final_intervals.append(f)

    for p in proposed_schedule:
        if p.proposed_start_time and p.proposed_end_time:
            ps = _time_to_minutes(p.proposed_start_time)
            pe = _time_to_minutes(p.proposed_end_time)
            all_final_intervals.append((ps, pe))

    # Check overlaps
    for i in range(len(all_final_intervals)):
        for j in range(i + 1, len(all_final_intervals)):
            s1, e1 = all_final_intervals[i]
            s2, e2 = all_final_intervals[j]
            if _intervals_overlap(s1, e1, s2, e2):
                diagnostics.conflicts.append(
                    f"Conflict detected between interval {s1}–{e1} and {s2}–{e2}."
                )

    remaining_cap = max(0, min(planning_context.remaining_available_capacity - planned_minutes, effective_max_productive - planned_minutes))

    return OptimizationResult(
        solver_status=status_name,
        proposed_schedule=proposed_schedule,
        unscheduled_activities=unscheduled_activities,
        planned_activity_minutes=planned_minutes,
        remaining_capacity_minutes=remaining_cap,
        goal_contributions=goal_contributions,
        objective_score=diagnostics.objective_value,
        runtime_seconds=diagnostics.wall_clock_time_seconds,
        diagnostics=diagnostics,
    )


# ---------------------------------------------------------------------------
# Exercise 06: Fresh State & Stale Proposal Validation
# ---------------------------------------------------------------------------


def validate_proposals_against_current_db(
    proposals: list[ScheduleProposal],
    db_path=None,
) -> tuple[bool, list[str]]:
    """Validate a set of proposals against the fresh SQLite database state.

    Ensures that tasks still exist, occurrences have not been modified or
    marked completed/skipped, and no new conflicting fixed commitments exist.

    Returns:
        (is_valid, list of rejection reasons)
    """
    if not proposals:
        return True, []

    conn = get_connection(db_path)
    errors: list[str] = []

    try:
        for p in proposals:
            if p.occurrence_id is not None:
                row = conn.execute(
                    "SELECT id, status, is_fixed, scheduled_date, start_time FROM task_occurrences WHERE id = ?",
                    (p.occurrence_id,),
                ).fetchone()
                if row is None:
                    errors.append(f"Occurrence {p.occurrence_id} no longer exists in database.")
                    continue
                if row["status"] != "pending":
                    errors.append(
                        f"Occurrence {p.occurrence_id} has been marked {row['status']} and cannot be rescheduled."
                    )
                if row["is_fixed"]:
                    errors.append(f"Occurrence {p.occurrence_id} is a fixed appointment and cannot be moved.")
            else:
                task_row = conn.execute(
                    "SELECT id, is_active FROM tasks WHERE id = ?",
                    (p.task_id,),
                ).fetchone()
                if task_row is None:
                    errors.append(f"Task {p.task_id} no longer exists in database.")
                elif not task_row["is_active"]:
                    errors.append(f"Task {p.task_id} is archived/inactive.")

        # Check for scheduling conflicts on target dates
        target_dates = {p.proposed_date for p in proposals if p.proposed_date}
        for td in target_dates:
            target_d = date.fromisoformat(td)
            existing_conflicts = detect_conflicts(target_d, db_path=db_path)
            if existing_conflicts:
                errors.append(f"Database already has existing conflicts on {td}.")

    finally:
        conn.close()

    return len(errors) == 0, errors


def validate_manual_proposals(
    proposals: list[ScheduleProposal | dict[str, Any]],
    planning_context: PlanningContext,
) -> tuple[bool, list[str]]:
    """Validate manual proposal adjustments against fixed commitments, working hours,
    and mutual overlaps before approval (Exercise 00 audit).

    Returns:
        (is_valid, list of issues)
    """
    issues: list[str] = []

    # 1. Gather protected intervals from planning context
    fixed_intervals: list[tuple[int, int, str]] = []
    for f in planning_context.fixed_commitments:
        if f.get("status") != "skipped" and f.get("start_time") and f.get("end_time"):
            fs = _time_to_minutes(f["start_time"])
            fe = _time_to_minutes(f["end_time"])
            fixed_intervals.append((fs, fe, f.get("title", "Fixed activity")))

    completed_intervals: list[tuple[int, int, str]] = []
    for c in planning_context.completed_and_skipped:
        if c.get("status") == "completed" and c.get("start_time") and c.get("end_time"):
            cs = _time_to_minutes(c["start_time"])
            ce = _time_to_minutes(c["end_time"])
            completed_intervals.append((cs, ce, c.get("title", "Completed activity")))

    routine = planning_context.daily_routine or {}
    waking_s = _time_to_minutes(routine.get("wake_up_time", "08:00"))
    sleep_s = _time_to_minutes(routine.get("bedtime", "22:00"))

    active_proposals: list[tuple[int, int, str, int | None]] = []

    for idx, p in enumerate(proposals):
        p_dict = p if isinstance(p, dict) else {
            "task_id": p.task_id,
            "occurrence_id": p.occurrence_id,
            "start_time": p.proposed_start_time,
            "end_time": p.proposed_end_time,
            "duration": p.duration_minutes,
            "is_fixed": p.is_fixed,
        }
        st = p_dict.get("start_time") or p_dict.get("proposed_start_time")
        et = p_dict.get("end_time") or p_dict.get("proposed_end_time")
        dur = p_dict.get("duration") or p_dict.get("duration_minutes") or 0
        title = p_dict.get("title") or f"Activity #{p_dict.get('task_id', idx + 1)}"

        if not st:
            continue

        if not et:
            issues.append(f"Proposed activity '{title}' has a start time but is missing an end time.")
            continue

        ps = _time_to_minutes(st)
        pe = _time_to_minutes(et)

        if ps >= pe:
            issues.append(f"Proposed activity '{title}' start time ({st}) must be before end time ({et}).")
            continue

        if dur > 0 and (pe - ps) != dur:
            issues.append(f"Proposed activity '{title}' duration ({pe - ps}m) does not match expected duration ({dur}m).")

        if ps < waking_s:
            issues.append(f"Proposed activity '{title}' ({st}) starts before wake-up time ({routine.get('wake_up_time', '08:00')}).")
        if pe > sleep_s:
            issues.append(f"Proposed activity '{title}' ({et}) ends after bedtime ({routine.get('bedtime', '22:00')}).")

        for fs, fe, f_title in fixed_intervals:
            if _intervals_overlap(ps, pe, fs, fe):
                issues.append(
                    f"Proposed activity '{title}' ({st}–{et}) conflicts with fixed commitment '{f_title}' ({_minutes_to_time(fs)}–{_minutes_to_time(fe)})."
                )

        for cs, ce, c_title in completed_intervals:
            if _intervals_overlap(ps, pe, cs, ce):
                issues.append(
                    f"Proposed activity '{title}' ({st}–{et}) conflicts with completed activity '{c_title}' ({_minutes_to_time(cs)}–{_minutes_to_time(ce)})."
                )

        active_proposals.append((ps, pe, title, p_dict.get("task_id")))

    for i in range(len(active_proposals)):
        for j in range(i + 1, len(active_proposals)):
            ps1, pe1, title1, _ = active_proposals[i]
            ps2, pe2, title2, _ = active_proposals[j]
            if _intervals_overlap(ps1, pe1, ps2, pe2):
                issues.append(
                    f"Mutual conflict detected between '{title1}' ({_minutes_to_time(ps1)}–{_minutes_to_time(pe1)}) and '{title2}' ({_minutes_to_time(ps2)}–{_minutes_to_time(pe2)})."
                )

    return len(issues) == 0, issues

