# ⏰ Tempo - Personal AI Time Manager

Tempo is a Python-based personal time management application built with SQLite and Streamlit.
It is designed to grow into an intelligent, AI-powered personal planner for professionals, students, freelancers, entrepreneurs or any other individuals.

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

### 8. Mathematical Scheduling & Optimization Engine (Part 09)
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
All 289 tests run in isolated temporary SQLite databases.
