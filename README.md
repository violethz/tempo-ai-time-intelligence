# ⏰ Tempo - Personal AI Time Intelligence System

Tempo is a personal time management application built with SQLite and Streamlit.
It is designed to grow into an intelligent, AI-powered personal planner for professionals, students, freelancers, entrepreneurs or any other individuals.

* Daily Schedule
* Preferences
* Smart Planner
* AI Planner

---

## Features

### 1. Task Management
- **One-time & Recurring Tasks**: Daily, weekdays, or weekly on a specific day, with optional date boundaries.
- **Priority & Duration**: Low, medium, high priority; configurable duration in minutes.
- **Occurrence Status**: Track `pending`, `completed`, and `skipped` statuses with full undo/reopen capabilities.
- **History & Edit/Archive/Delete**: Edit task attributes, archive recurring series without losing past completion logs, or permanently delete tasks.

### 2. Chronological Scheduling & Daily Timeline
- **Chronological Sorting**: Daily occurrences are sorted earliest-first by scheduled start time (`ORDER BY o.start_time IS NULL, o.start_time, o.id`).
- **Timeline Display**: Clear time ranges (`HH:MM–HH:MM`), task durations, categories, priorities, and status badges.
- **Separated Unscheduled Section**: Tasks without fixed start times appear neatly separated beneath the timeline.
- **Cross-Midnight Handling**: Safely calculates end times that extend past midnight.

### 3. Manual Rescheduling
- **Occurrence-Level Rescheduling**: Change scheduled date, start time, or duration for a specific occurrence without altering the parent recurring rule or historical records.
- **Unscheduled Task Assignment**: Assign dates and times to unscheduled tasks directly from the daily schedule.
- **Immediate Refresh & Persistence**: All adjustments persist in SQLite and refresh the timeline immediately.

### 4. Schedule Conflict Detection
- **Reusable Backend Detection**: `detect_conflicts(target_date, db_path)` identifies overlapping intervals (partial overlap, full containment, identical start times, cross-midnight).
- **Consecutive Task Tolerance**: Consecutive tasks (e.g. 09:00–10:00 and 10:00–11:00) produce no conflict.
- **Dashboard Conflict Warning**: Visual conflict alert with review/acknowledgement flow for intentional overlaps.

### 5. Daily Planning Metrics
- **Comprehensive Daily Stats**: Total tasks, completed tasks, completion percentage, remaining planned duration, scheduling conflicts, and unscheduled count.
- **Overlap-Aware Occupied Time**: Merges overlapping intervals before summing occupied minutes so overlapping tasks are never double-counted.

### 6. AI Scheduling Architecture
- **Clean Decoupling**: Database access, recurrence reconciliation, schedule validation, and Streamlit presentation are cleanly separated.
- **ScheduleProposal Model**: Structured dataclass (`ScheduleProposal`) allowing AI engines to generate prospective slots with reasons and fixed/flexible tags.
- **Validation Pipeline**:
  ```text
  User goals and preferences
      → ScheduleProposal generation
      → validate_proposals() (conflict validation without DB writes)
      → User review and adjustment
      → User approval
      → apply_proposals() (SQLite persistence)
  ```

### 7. User Profiles and Planning Preferences
- **User Profile Management**: Manage name, multi-role configurations (`professional`, `student`, `freelancer`, `entrepreneur`, `custom`), timezone, and primary objectives.
- **Daily Routines & Availability**: Configure wake/sleep times with automatic daily sleep/waking calculations, daily focus periods, and meal break schedules. Supports day-of-week specific availability windows.
- **Personal Goals & Time Allocation**: Define SMART goals with category tags, weekly target hours, active/archive lifecycle, and associate tasks with goals (`ON DELETE SET NULL` task cascade).
- **Fixed vs. Flexible Constraints**: Designate activities as `is_fixed` (immovable anchors like meetings, lectures, classes) or flexible, with optional `earliest_start_time` and `latest_end_time` scheduling bounds.
- **Planning Preferences UI**: Dedicated 6-tab Streamlit interface ("User Profile", "Daily Routine", "Availability Windows", "Focus & Breaks", "Goals", "Workload & Feasibility") with real-time feedback and state persistence.
- **Workload Feasibility & Overload Detection**: Backend engine calculates gross waking time, routine deductions, net available planning minutes, and checks for daily/weekly capacity overload and goal weekly fulfillment.
- **Structured AI Planning Context**: `build_planning_context(target_date)` compiles complete contextual snapshots (`PlanningContext` with user profile, routines, weekly availability, active goals, fixed constraints, flexible tasks, and remaining minutes) serializable to JSON for LLM prompts in Part 09.

### 8. Mathematical Scheduling & Optimization Engine
- **Google OR-Tools CP-SAT Engine**: Generates optimal, constraint-safe daily schedules deterministically without requiring an LLM or external network APIs.
- **12 Hard Constraints**:
  1. Fixed appointments are immovable anchors.
  2. Completed and skipped occurrences cannot be rescheduled.
  3. Completed occurrences remain historical occupied blocks.
  4. Skipped occurrences consume zero planning capacity.
  5. Selected activities must strictly fit within availability windows or waking hours.
  6. Activity durations are preserved (tasks are indivisible).
  7. Earliest start and latest end bounds are enforced.
  8. Non-overlapping activities, protecting fixed events, meals, and sleep routines.
  9. Daily productive limit (`max_productive_minutes_per_day`) is respected.
  10. Recurring occurrence identities are preserved.
  11. Activities are never duplicated.
  12. Cross-midnight commitments are represented safely.
- **Routines, Buffers & Focus Periods**:
  - Meal breaks (lunch, dinner) are protected from work overlap.
  - Inter-task transition buffers (e.g. 10–15 min) are enforced between flexible tasks.
  - Tasks exceeding continuous focus limits are flagged rather than split.
- **Multi-Objective Planning Strategies**:
  - `Balanced`: Balances priority, goal progress, preferred focus windows, and deadline urgency.
  - `Priority-first`: Emphasizes high and medium priority items.
  - `Goal-oriented`: Maximizes time allocated to active personal goals and preferred weekdays.
- **Streamlit Smart Planner**:
  - Dedicated interactive UI with Before & After schedule comparison.
  - Manual start-time adjustments and per-proposal exclusion toggles.
  - Stale proposal detection against fresh SQLite state.
  - Atomic persistence (`apply_proposals()`).

### 9. AI-Powered Personalized Planner
- **Official Anthropic Python SDK Integration**: Configurable LLM provider (`anthropic`) with support for `claude-haiku-4-5-20251001` or configurable models, bounded timeouts (30s), typed error handling (401, 429, timeouts, downtime), and zero-credit offline heuristic fallback.
- **Pydantic Structured Recommendation Models**: Strictly validated inputs/outputs using Pydantic v2:
  - `PlanningIntent`: Parsed natural-language objective, focus areas, energy rhythms, and constraints.
  - `RecommendedActivity`: Actionable activities with durations, categories, priorities, reasoning, and optional goal/role linkages.
  - `AIPlanningRequest` & `AIPlanningResponse`: Context encapsulation and token metadata.
  - `PlanningConfigOverrides`: Toggles for transition buffers, focus blocks, continuous focus limits, and flexible activity relocation.
- **Natural-Language Intent Interpretation**: Converts colloquial daily prompts ("Heavy job search morning, light afternoon") into structured intent, reconciling requests against existing commitments.
- **Role-Grounded Recommendations**: Tailors recommendations across multiple simultaneous user roles (e.g., Job Seeker, Student, Entrepreneur, Parent), prioritizing active goals with unmet weekly targets while strictly respecting daily productive and available limits.
- **Prompt Engineering & Injection Defense**:
  - Sanitizes user requests and isolates them inside `<user_request>` delimited sections.
  - System prompts enforce strict JSON formatting and reject prompt injection instructions.
  - Resilient JSON extraction and 1-shot repair attempts.
- **Two-Stage Hybrid AI + CP-SAT Architecture**:
  1. *Generative AI Stage*: Produces candidate activities in memory with zero premature database mutations.
  2. *Mathematical CP-SAT Stage*: Solves exact conflict-free, buffer-respecting start/end times with deterministic guarantees.
- **Adaptive Daily Replanning (Exercise 08)**:
  - Timezone-aware current wall-clock time detection.
  - Prevents scheduling any activity in the past when replanning today (`start_time >= current_time`).
  - Preserves completed and skipped items in place while shifting unfinished flexible tasks forward.
- **API Usage & Cost Tracking (Exercise 09)**:
  - SQLite table `api_usage` tracks timestamps, token consumption, latency, and success/failure status.
  - Automated cost estimation for Claude Sonnet and Haiku models.
  - Streamlit diagnostics expander displays live usage stats and connection test ping.
- **Streamlit AI Planner Page**:
  - **Section 1**: Natural-language request prompt, date/role selectors, and solver preference toggles.
  - **Section 2**: Interactive card review with checkboxes, inline duration/priority editing, and custom activity additions with live capacity gauge.
  - **Section 3**: Chronological daily timeline visualization with visual badges for fixed, completed, focus, and AI-recommended items.
  - **Section 4**: Review, manual adjustment conflict validation (`validate_manual_proposals`), atomic SQLite persistence (`apply_ai_plan`), and full discard/reset.

### 10. UI/UX Refinement & Time Calculation Audit (Part 10C)
- **Notion-Style Minimalist Design**: Clean, compact, information-dense layout matching `daily-schedule.png` with color-coded left borders (slate for routines/buffers, blue for activities, orange for fixed commitments).
- **Compact Icon Action Controls**: Replaced bulky buttons with compact icon controls featuring accessible hover tooltips (Complete, Reopen, Edit, Reschedule, Delete, Archive).
- **Planned vs. Actual Duration Separation**: Preserves original planned durations when recording actual completed duration, distinguishing missing records (`None`) from zero-minute records (`0`).
- **Gap Classification & Distinction**: Strictly distinguishes explicit **Breaks**, configured **Transition Buffers**, and daytime **Unallocated Time**, eliminating misleading 1-hour breaks.
- **24-Hour (1,440-Minute) Day Accounting**: Complete non-overlapping daily partition (Sleep + Meals + Fixed + Flexible + Breaks + Buffers + Unavailable + Unallocated = 1,440m) with separate unscheduled workload tracking.
- **Retrospective Activity Recording**: `record_unplanned_activity()` allows users to log unplanned calls or impromptu tasks directly into historical completion records with `[Unplanned]` badging.
- **Occurrence-Level Deletion**: Enables deleting an individual occurrence of a recurring series without deleting the parent recurring task.
- **Unscheduled Tasks Management**: Dedicated section with total workload estimate, priority markers, and one-click transition into Smart Planner optimization.
- **Cross-Midnight Duration Safety**: Accurately computes duration and calendar constraints across day boundaries without negative values.

### 11. Daily Reflection & Wellbeing (Step 10F)
- **Daily Reflection**: Below the Daily Schedule timeline (after Bedtime). Mood (1–10) is the only required field; energy level, what went well, what to change tomorrow, and personal notes are optional. One editable record per date, loaded automatically when navigating dates.
- **Daily Wellbeing Checklist**: Seven editable self-care items with a daily `x / y` progress bar. Each toggle is saved immediately. Items can be added, renamed, and removed in **Planning Preferences → 🌿 Wellbeing**; removing an item with history archives it so past records are kept.
- **Missing vs. Unchecked**: Days without a record are stored as missing (`None`), distinct from recorded-but-unchecked items (`False`). Averages never count missing days as zero.
- **Separate & Local**: Stored in dedicated SQLite tables (`daily_reflections`, `wellbeing_items`, `daily_wellbeing_checks`), kept apart from task and productivity metrics, and never included in the AI planning context.
- **Analytics-Ready Retrieval** (`app/wellbeing.py`): `get_wellbeing_daily_series()`, `summarize_wellbeing()`, and `get_weekly_wellbeing_summary()` for the weekly/monthly Personal Analytics planned in Part 12.

### 12. Routine Template Library (Part 10G)
- **📚 Routine Templates page** (sidebar, after Planning Preferences) with six illustrative built-in routines: CEO Routine, Startup Founder, Job Seeker, Lifelong Learner, Artist & Musician, and Balanced Life. They are starting points, not verified schedules of specific people.
- **Preview & Customize**: Select or deselect activities, and edit names, start times, durations, categories, priorities, and fixed/flexible flags in an editable table. Apply to *today only*, *every day*, *weekdays*, or *custom days*, with optional start and end dates.
- **Apply via existing infrastructure**: Activities become ordinary tasks (`insert_task`, existing recurrence rules), so they appear in the Daily Schedule automatically, and flexible ones are optimized by the Smart Planner. Custom days map to `weekdays`/`daily` when possible, otherwise to one `weekly` task per day.
- **No duplicates, no silent overwrites**: Wake-up, bedtime, lunch, and dinner map onto Planning Preferences instead of becoming tasks. A value that already matches is skipped. A different value changes your preferences only if you approve it (existing values are unchecked by default). Activities that duplicate existing tasks, custom routines, meals, shower, or sleep are skipped.
- **Pre-apply checks**: Conflicts against existing tasks (next 14 applicable days), routine blocks, waking hours, and other activities in the routine must be acknowledged. Re-applying the same template for an overlapping period requires confirmation.
- **Atomic apply**: The routine record, its tasks, origin links (`applied_routine_tasks`), and approved preference changes are written in one transaction.
- **Applied Routine management**: Edit (rename; change activity times, durations, priorities, fixed flags), **Pause** (optionally with an automatic resume date), **Resume**, **Remove**, and **Undo**. Pause and remove delete only future *pending* occurrences, so completed/skipped history, past activities, and unrelated tasks are always preserved. Undo fully reverts an application (including approved preference changes) as long as nothing was completed or skipped yet.
- **My Templates**: Save any customized routine and reuse it later. Deleting a saved template never affects routines already applied from it.
- **Schema**: New tables `routine_templates`, `applied_routines`, and `applied_routine_tasks`, created idempotently by `initialize_database()`. Existing tables are unchanged. No LLM or external API is required.

### 13. Personal Analytics & Time Intelligence (Part 11)
- **📊 Dedicated Personal Analytics Page**:
  - Top navigation selector with Day, Week, Month, and Year periods.
  - Interactive period navigation (`◀`, `▶`) and date range display.
  - Export data dialog directly from the dashboard header.
- **5 Comprehensive Analytics Tabs**:
  1. **Overview**:
     - Key metric cards: Planned time, Actual time, Task completion rate, and Time-based Plan execution rate.
     - Actual-time data recording coverage indicator.
     - "Where did your time go?" interactive Plotly donut chart with center total hours and category share breakdown.
     - Planned vs. Actual grouped bar chart across days of the period.
     - Average daily mood and energy scores.
  2. **Time Allocation**:
     - Time Investment Portfolio with dual progress bars (planned vs. actual) and variance per category.
     - Workload distribution segmented bar: Productive time vs. Other recorded time.
     - Respects user-defined productive time limits and categories.
  3. **Personal Goals**:
     - Visual progress cards per goal with achievement percentages (support for >100%), target hours, actual hours, and remaining hours.
     - Weekly goal investment trend multi-line chart over recent weeks.
  4. **Wellbeing**:
     - Average mood, energy, and total recorded reflection days.
     - Daily mood and energy trend lines.
     - Weekly wellbeing checklist matrix displaying completion badges (✓ / –) across days of the week.
  5. **Schedule Patterns**:
     - Skipped activity stats, planned hours skipped, and skip reason distribution.
     - Task completion rates grouped by time of day (Morning, Afternoon, Evening).
     - Frequently logged unplanned activities with total duration and occurrence counts.
- **Year-in-Time Heatmap View**:
  - Contribution-style 52-week x 7-day heatmap grid filterable by category.
  - Monthly time investment bar chart showing total recorded hours across all 12 months.
- **Planned vs. Actual Time Tracking Architecture**:
  - Safe migrations adding `original_start_time`, `original_end_time`, and `skip_reason` to `task_occurrences`, and `duration_source` (`recorded`, `estimated`, `unknown`) to `task_history`.
  - Rescheduling preserves original dates and planned times.
  - Simple completion workflow allowing planned duration to be accepted as estimated actual time.
- **Multi-Sheet Excel and CSV Export**:
  - Export selected period or all historical records in-memory (`io.BytesIO`).
  - 10 structured Excel sheets: Summary, Daily Activity Records, Planned vs Actual, Category Summary, Personal Goals, Wellbeing Checklist, Daily Reflection, Skipped Activities, Unplanned Activities, Metric Definitions, and optional 30-minute interval time-use breakdown.
  - Built-in CSV/Excel formula injection protection (sanitizes `=, +, -, @, \t, \r`).
  - Privacy protection: reflection notes and skip reasons excluded by default.
- **Performance Optimized**:
  - Read-only parameterized queries.
  - Sub-35ms query execution even across 3 years (1,000+ days) of daily activity records.

### 14. Routine Overrides & Activity Classification (Step 19)
- **Daily Routine Overrides from Daily Schedule**:
  - Edit icon (`:material/edit:`) directly on routine blocks (Sleep/Wake-up, Shower, Lunch, Dinner, Custom Routines) in the Daily Schedule.
  - Interactive "Edit Routine" dialog allowing modification of start and end times.
  - Scope selection: apply changes to *This date only* (persisted in SQLite `daily_routine_overrides`) or *This date and future dates* (updates `planning_preferences`).
  - Overridden routine blocks display a green `Modified` badge and can be reset back to default with one click.
  - 24-hour daily time accounting, slot conflict detection, and buffer computations automatically reflect date-specific routine overrides.
- **Activity Categories and Productive Time**:
  - 9 standard categories: `Work & Career`, `Learning`, `Household Chores`, `Health & Wellbeing`, `Hobbies & Leisure`, `Social & Family`, `Personal Care`, `Transportation` (transit/commute), and `Rest`.
  - Independent `is_productive` classification: user override toggle when creating, editing, or logging tasks.
  - Sensible defaults: Household Chores, Personal Care, Transportation, and Rest default to non-productive; Work & Career, Learning, Health & Wellbeing, etc. default to productive.
  - Non-productive activities strictly occupy calendar time, participate in conflict detection, and participate in mathematical CP-SAT scheduling optimization without consuming daily productive limits.

---

## Installation & Setup

1. **Clone the repository**:
   ```bash
   git clone <repo-url>
   cd tempo
   ```

2. **Set up virtual environment**:
   ```bash
   python -m venv .venv
   # On Windows:
   .venv\Scripts\activate
   # On Unix/macOS:
   source .venv/bin/activate
   ```

3. **Install dependencies**:
   ```bash
   pip install -r requirements.txt
   ```

4. **Configure Environment (Optional for Live Anthropic Claude)**:
   Copy the example environment file:
   ```bash
   cp .env.example .env
   ```
   Set your API credentials in `.env` (or via environment variables):
   ```env
   ANTHROPIC_API_KEY=your_anthropic_api_key_here
   ANTHROPIC_MODEL=claude-haiku-4-5-20251001
   ```
   *Note: Tempo remains 100% functional offline without an API key using the deterministic CP-SAT Smart Planner and rule-based heuristic AI engine.*

---

## Running the Application

Launch the Streamlit dashboard:
```bash
python -m streamlit run app/main.py
```

CLI usage:
```bash
python -m app.console --help
```

---

## Running Automated Tests

Run the full automated test suite:
```bash
python -m pytest tests/ -v
```
All 328 tests run in isolated temporary SQLite databases with mocked LLM calls (zero API credit consumption).
