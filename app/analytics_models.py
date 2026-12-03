"""Data models for Tempo's Personal Analytics and Time Intelligence engine."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Any, Optional


@dataclass
class PeriodRange:
    """Represents a date range for analytics."""

    start_date: str          # YYYY-MM-DD
    end_date: str            # YYYY-MM-DD
    period_type: str         # "day" | "week" | "month" | "year" | "custom"
    label: str               # e.g. "November 30 – December 6, 2026"
    prev_start_date: str     # YYYY-MM-DD
    prev_end_date: str       # YYYY-MM-DD
    days_count: int


@dataclass
class ExecutionMetrics:
    """Core schedule execution and completion metrics (Exercise 02)."""

    total_planned: int = 0
    completed_planned: int = 0
    skipped_planned: int = 0
    pending_planned: int = 0
    unplanned_count: int = 0
    completion_rate: float = 0.0          # completed / total_planned * 100

    planned_minutes: int = 0
    actual_minutes: int = 0
    recorded_actual_minutes: int = 0      # explicitly recorded
    estimated_actual_minutes: int = 0     # accepted as estimated
    unplanned_minutes: int = 0
    time_variance_minutes: int = 0        # actual_minutes - planned_minutes
    plan_execution_rate: float = 0.0      # sum(min(act, plan)) / planned * 100

    avg_activity_minutes: float = 0.0
    data_coverage_rate: float = 0.0       # completed with recorded/estimated time / completed_planned * 100


@dataclass
class CategoryAllocation:
    """Time allocation per activity category (Exercise 03)."""

    category: str
    planned_minutes: int = 0
    actual_minutes: int = 0
    unplanned_minutes: int = 0
    variance_minutes: int = 0
    percentage_of_recorded: float = 0.0
    color: str = "#4E79A7"


@dataclass
class DailyTimePoint:
    """Planned vs actual time for a single day."""

    date_str: str            # YYYY-MM-DD
    weekday_label: str       # Mon, Tue, etc.
    planned_minutes: int = 0
    actual_minutes: int = 0
    productive_minutes: int = 0
    other_minutes: int = 0
    completion_rate: float = 0.0
    mood: Optional[int] = None
    energy: Optional[int] = None


@dataclass
class GoalProgressAnalytics:
    """Personal goal tracking and progress in the period (Exercise 05)."""

    goal_id: int
    title: str
    category: Optional[str]
    priority: str
    target_minutes: int
    actual_minutes: int
    planned_minutes: int
    remaining_minutes: int
    achievement_rate: float       # actual / target * 100
    deadline: Optional[str] = None
    weekly_history: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class LifeBalanceMetrics:
    """Productive vs non-productive time and balance (Exercise 06)."""

    productive_minutes: int = 0
    non_productive_minutes: int = 0
    daily_budget_minutes: int = 480
    days_exceeding_budget: int = 0
    category_breakdown: list[CategoryAllocation] = field(default_factory=list)


@dataclass
class WellbeingAnalytics:
    """Mood, energy, and checklist analytics (Exercise 07)."""

    average_mood: Optional[float] = None
    average_energy: Optional[float] = None
    mood_observations: int = 0
    energy_observations: int = 0
    total_days: int = 0
    reflection_days_count: int = 0
    checklist_matrix: list[dict[str, Any]] = field(default_factory=list)  # item -> [status per day]
    item_frequencies: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class SchedulePatterns:
    """Skipped activities and unplanned pattern analytics (Exercise 08)."""

    skipped_count: int = 0
    skipped_planned_minutes: int = 0
    skip_reasons: dict[str, int] = field(default_factory=dict)
    skips_by_category: dict[str, int] = field(default_factory=dict)
    skips_by_time_of_day: dict[str, int] = field(default_factory=dict)  # morning, afternoon, evening
    completion_by_time_of_day: dict[str, dict[str, int]] = field(default_factory=dict)
    unplanned_count: int = 0
    unplanned_minutes: int = 0
    frequent_unplanned: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class PeriodComparison:
    """Comparison against the previous equivalent period."""

    current_planned_minutes: int = 0
    prev_planned_minutes: int = 0
    planned_diff_minutes: int = 0

    current_actual_minutes: int = 0
    prev_actual_minutes: int = 0
    actual_diff_minutes: int = 0

    current_completion_rate: float = 0.0
    prev_completion_rate: float = 0.0
    completion_rate_diff: float = 0.0

    current_execution_rate: float = 0.0
    prev_execution_rate: float = 0.0
    execution_rate_diff: float = 0.0


@dataclass
class AnalyticsReport:
    """Complete aggregated analytics payload for a given period."""

    period: PeriodRange
    metrics: ExecutionMetrics
    comparison: PeriodComparison
    categories: list[CategoryAllocation]
    daily_series: list[DailyTimePoint]
    goals: list[GoalProgressAnalytics]
    balance: LifeBalanceMetrics
    wellbeing: WellbeingAnalytics
    patterns: SchedulePatterns
