"""SQLite database layer for Tempo.

Time handling: all timestamps are stored as naive ISO 8601 strings in the
machine's LOCAL time (e.g. "2026-11-10T12:48:00"). Dates are "YYYY-MM-DD" and
times are "HH:MM". Explicit timezone handling is planned for a later mission.
"""

import os
import sqlite3
from pathlib import Path

# <project root>/data/tempo.db, computed from this file's location.
PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB_PATH = PROJECT_ROOT / "data" / "tempo.db"
DB_PATH_ENV_VAR = "TEMPO_DB_PATH"

SCHEMA = """
CREATE TABLE IF NOT EXISTS tasks (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    title               TEXT    NOT NULL CHECK (length(trim(title)) > 0),
    description         TEXT,
    category            TEXT,
    priority            TEXT    NOT NULL DEFAULT 'medium'
                                CHECK (priority IN ('low', 'medium', 'high')),
    estimated_minutes   INTEGER CHECK (estimated_minutes IS NULL
                                       OR estimated_minutes > 0),
    task_type           TEXT    NOT NULL DEFAULT 'one_time'
                                CHECK (task_type IN ('one_time', 'recurring')),
    recurrence_rule     TEXT    NOT NULL DEFAULT 'none'
                                CHECK (recurrence_rule IN ('none', 'daily', 'weekdays', 'weekly')),
    recurrence_weekday  INTEGER CHECK (recurrence_weekday IS NULL OR recurrence_weekday BETWEEN 0 AND 6),
    preferred_time      TEXT,   -- HH:MM
    deadline            TEXT,   -- ISO 8601 date or datetime
    created_at          TEXT    NOT NULL
                                DEFAULT (strftime('%Y-%m-%dT%H:%M:%S', 'now', 'localtime')),
    is_active           INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1)),
    start_date          TEXT,   -- YYYY-MM-DD
    end_date            TEXT,   -- YYYY-MM-DD
    is_fixed            INTEGER NOT NULL DEFAULT 0 CHECK (is_fixed IN (0, 1)),
    earliest_start_time TEXT,   -- HH:MM (for flexible tasks)
    latest_end_time     TEXT,   -- HH:MM (for flexible tasks)
    goal_id             INTEGER REFERENCES goals (id) ON DELETE SET NULL,
    is_unplanned        INTEGER NOT NULL DEFAULT 0 CHECK (is_unplanned IN (0, 1)),
    is_productive       INTEGER CHECK (is_productive IS NULL OR is_productive IN (0, 1))
);

CREATE TABLE IF NOT EXISTS task_occurrences (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id             INTEGER NOT NULL,
    scheduled_date      TEXT    NOT NULL,   -- YYYY-MM-DD
    start_time          TEXT,               -- planned start (HH:MM)
    end_time            TEXT,               -- planned end (HH:MM)
    status              TEXT    NOT NULL DEFAULT 'pending'
                                CHECK (status IN ('pending', 'completed', 'skipped')),
    completed_at        TEXT,               -- ISO 8601 local timestamp
    original_date       TEXT,               -- original date before manual rescheduling
    original_start_time TEXT,               -- original start time before rescheduling
    original_end_time   TEXT,               -- original end time before rescheduling
    skip_reason         TEXT,               -- optional reason if skipped
    is_fixed            INTEGER CHECK (is_fixed IS NULL OR is_fixed IN (0, 1)),
    earliest_start_time TEXT,               -- optional occurrence-level override
    latest_end_time     TEXT,               -- optional occurrence-level override
    FOREIGN KEY (task_id) REFERENCES tasks (id) ON DELETE CASCADE,
    UNIQUE (task_id, scheduled_date)
);

CREATE TABLE IF NOT EXISTS task_history (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    occurrence_id   INTEGER NOT NULL UNIQUE,   -- one occurrence -> one record
    actual_start    TEXT,
    actual_end      TEXT,
    actual_minutes  INTEGER CHECK (actual_minutes IS NULL OR actual_minutes >= 0),
    duration_source TEXT    NOT NULL DEFAULT 'unknown'
                            CHECK (duration_source IN ('recorded', 'estimated', 'unknown')),
    notes           TEXT,
    FOREIGN KEY (occurrence_id) REFERENCES task_occurrences (id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS user_profile (
    id                     INTEGER PRIMARY KEY CHECK (id = 1),
    display_name           TEXT,
    roles                  TEXT    NOT NULL DEFAULT '[]', -- JSON list of role strings
    custom_role            TEXT,
    short_term_objectives  TEXT,
    long_term_objectives   TEXT,
    timezone               TEXT    NOT NULL DEFAULT 'UTC',
    created_at             TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S', 'now', 'localtime')),
    updated_at             TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S', 'now', 'localtime'))
);

CREATE TABLE IF NOT EXISTS planning_preferences (
    id                             INTEGER PRIMARY KEY CHECK (id = 1),
    wake_up_time                   TEXT    NOT NULL DEFAULT '07:00',
    bedtime                        TEXT    NOT NULL DEFAULT '23:00',
    max_productive_minutes_per_day INTEGER NOT NULL DEFAULT 480 CHECK (max_productive_minutes_per_day > 0),
    preferred_focus_periods        TEXT    NOT NULL DEFAULT '["morning"]', -- JSON list
    shower_start_time              TEXT    DEFAULT NULL,
    shower_duration_minutes        INTEGER DEFAULT NULL CHECK (shower_duration_minutes IS NULL OR shower_duration_minutes >= 0),
    lunch_start_time               TEXT    DEFAULT '12:00',
    lunch_duration_minutes         INTEGER DEFAULT 60 CHECK (lunch_duration_minutes IS NULL OR lunch_duration_minutes >= 0),
    dinner_start_time              TEXT    DEFAULT '19:00',
    dinner_duration_minutes        INTEGER DEFAULT 60 CHECK (dinner_duration_minutes IS NULL OR dinner_duration_minutes >= 0),
    custom_routines                TEXT    NOT NULL DEFAULT '[]', -- JSON list of custom daily routines
    min_break_duration             INTEGER NOT NULL DEFAULT 15 CHECK (min_break_duration >= 0),
    preferred_transition_buffer    INTEGER NOT NULL DEFAULT 10 CHECK (preferred_transition_buffer >= 0),
    max_continuous_focus_duration  INTEGER NOT NULL DEFAULT 90 CHECK (max_continuous_focus_duration > 0),
    created_at                     TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S', 'now', 'localtime')),
    updated_at                     TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S', 'now', 'localtime'))
);

CREATE TABLE IF NOT EXISTS availability_windows (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    weekday      INTEGER NOT NULL CHECK (weekday BETWEEN 0 AND 6),
    start_time   TEXT    NOT NULL, -- HH:MM
    end_time     TEXT    NOT NULL, -- HH:MM
    is_available INTEGER NOT NULL DEFAULT 1 CHECK (is_available IN (0, 1))
);

CREATE TABLE IF NOT EXISTS goals (
    id                      INTEGER PRIMARY KEY AUTOINCREMENT,
    title                   TEXT    NOT NULL CHECK (length(trim(title)) > 0),
    description             TEXT,
    category                TEXT,
    priority                TEXT    NOT NULL DEFAULT 'medium' CHECK (priority IN ('low', 'medium', 'high')),
    target_minutes_per_week INTEGER NOT NULL DEFAULT 0 CHECK (target_minutes_per_week >= 0),
    deadline                TEXT,   -- YYYY-MM-DD
    preferred_days          TEXT    NOT NULL DEFAULT '[]', -- JSON list of ints 0-6
    is_active               INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1)),
    created_at              TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S', 'now', 'localtime')),
    updated_at              TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S', 'now', 'localtime'))
);

CREATE INDEX IF NOT EXISTS idx_occurrences_date
    ON task_occurrences (scheduled_date);
CREATE INDEX IF NOT EXISTS idx_occurrences_date_status
    ON task_occurrences (scheduled_date, status);
CREATE INDEX IF NOT EXISTS idx_occurrences_task
    ON task_occurrences (task_id);
CREATE INDEX IF NOT EXISTS idx_tasks_active
    ON tasks (is_active);
CREATE INDEX IF NOT EXISTS idx_avail_weekday
    ON availability_windows (weekday);
CREATE INDEX IF NOT EXISTS idx_goals_active
    ON goals (is_active);

CREATE TABLE IF NOT EXISTS api_usage (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    provider          TEXT    NOT NULL,
    model             TEXT    NOT NULL,
    request_timestamp TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S', 'now', 'localtime')),
    input_tokens      INTEGER NOT NULL DEFAULT 0,
    output_tokens     INTEGER NOT NULL DEFAULT 0,
    duration_seconds  REAL    NOT NULL DEFAULT 0.0,
    success           INTEGER NOT NULL DEFAULT 1 CHECK (success IN (0, 1)),
    purpose           TEXT    NOT NULL DEFAULT 'planning'
);

CREATE INDEX IF NOT EXISTS idx_api_usage_timestamp
    ON api_usage (request_timestamp);

-- Wellbeing data is deliberately kept apart from tasks and productivity
-- metrics. It is personal, stays local, and is never sent to AI providers.
CREATE TABLE IF NOT EXISTS daily_reflections (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    reflection_date  TEXT    NOT NULL UNIQUE,   -- YYYY-MM-DD, one per day
    mood             INTEGER NOT NULL CHECK (mood BETWEEN 1 AND 10),
    energy           INTEGER CHECK (energy IS NULL OR energy BETWEEN 1 AND 10),
    went_well        TEXT,
    improve_tomorrow TEXT,
    notes            TEXT,
    created_at       TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S', 'now', 'localtime')),
    updated_at       TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S', 'now', 'localtime'))
);

CREATE TABLE IF NOT EXISTS wellbeing_items (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    label      TEXT    NOT NULL CHECK (length(trim(label)) > 0),
    sort_order INTEGER NOT NULL DEFAULT 0,
    is_active  INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1)),
    created_at TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S', 'now', 'localtime')),
    updated_at TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S', 'now', 'localtime'))
);

-- A row exists only once the checklist was recorded for that day, so a
-- missing row ("no record") is distinguishable from is_checked = 0.
CREATE TABLE IF NOT EXISTS daily_wellbeing_checks (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    check_date TEXT    NOT NULL,   -- YYYY-MM-DD
    item_id    INTEGER NOT NULL,
    item_label TEXT    NOT NULL,   -- label snapshot at the time of recording
    is_checked INTEGER NOT NULL DEFAULT 0 CHECK (is_checked IN (0, 1)),
    updated_at TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S', 'now', 'localtime')),
    FOREIGN KEY (item_id) REFERENCES wellbeing_items (id) ON DELETE CASCADE,
    UNIQUE (check_date, item_id)
);

CREATE INDEX IF NOT EXISTS idx_wellbeing_checks_date
    ON daily_wellbeing_checks (check_date);

-- Routine Template Library (Part 10G)
CREATE TABLE IF NOT EXISTS routine_templates (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT    NOT NULL UNIQUE CHECK (length(trim(name)) > 0),
    description TEXT,
    activities  TEXT    NOT NULL DEFAULT '[]', -- JSON list of activities
    created_at  TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S', 'now', 'localtime')),
    updated_at  TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S', 'now', 'localtime'))
);

CREATE TABLE IF NOT EXISTS applied_routines (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    template_key       TEXT    NOT NULL,   -- "builtin:<slug>" or "custom:<id>"
    name               TEXT    NOT NULL CHECK (length(trim(name)) > 0),
    repeat_mode        TEXT    NOT NULL CHECK (repeat_mode IN ('today', 'daily', 'weekdays', 'custom')),
    weekdays           TEXT    NOT NULL DEFAULT '[]', -- JSON list of ints 0-6 (custom mode)
    start_date         TEXT    NOT NULL,   -- YYYY-MM-DD
    end_date           TEXT,               -- YYYY-MM-DD
    status             TEXT    NOT NULL DEFAULT 'active'
                               CHECK (status IN ('active', 'paused', 'removed')),
    paused_from        TEXT,               -- YYYY-MM-DD
    paused_until       TEXT,               -- optional automatic resume date
    resume_snapshot    TEXT,               -- JSON task data used to resume
    activities         TEXT    NOT NULL DEFAULT '[]', -- JSON snapshot as applied
    preferences_backup TEXT,               -- JSON prefs before approved changes (undo)
    applied_at         TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S', 'now', 'localtime')),
    updated_at         TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S', 'now', 'localtime')),
    removed_at         TEXT
);

-- Which tasks originated from which applied routine.
CREATE TABLE IF NOT EXISTS applied_routine_tasks (
    applied_routine_id INTEGER NOT NULL,
    task_id            INTEGER NOT NULL,
    PRIMARY KEY (applied_routine_id, task_id),
    FOREIGN KEY (applied_routine_id) REFERENCES applied_routines (id) ON DELETE CASCADE,
    FOREIGN KEY (task_id) REFERENCES tasks (id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_applied_routine_tasks_task
    ON applied_routine_tasks (task_id);

-- Daily Routine Overrides per date (Step 19)
CREATE TABLE IF NOT EXISTS daily_routine_overrides (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    target_date      TEXT    NOT NULL,  -- YYYY-MM-DD
    routine_type     TEXT    NOT NULL,  -- 'wake_up', 'bedtime', 'lunch', 'dinner', 'shower', 'custom'
    routine_key      TEXT    NOT NULL,  -- e.g. 'lunch', 'dinner', 'shower', 'wake_up', 'bedtime', or custom routine title
    start_time       TEXT,              -- HH:MM
    end_time         TEXT,              -- HH:MM
    duration_minutes INTEGER,
    created_at       TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S', 'now', 'localtime')),
    updated_at       TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S', 'now', 'localtime')),
    UNIQUE (target_date, routine_type, routine_key)
);

CREATE INDEX IF NOT EXISTS idx_routine_overrides_date
    ON daily_routine_overrides (target_date);
"""

DEFAULT_WELLBEING_ITEMS = [
    "Get sufficient sleep.",
    "Shower and eat properly.",
    "Walk outside for at least 20 minutes.",
    "Complete one important task.",
    "Listen to or play music I enjoy.",
    "Focus on myself instead of comparing myself with others.",
    "Learn a useful skill.",
]


def resolve_db_path(db_path=None):
    """Pick the database path: argument > TEMPO_DB_PATH env var > default."""
    if db_path is not None:
        return str(db_path)
    env_path = os.environ.get(DB_PATH_ENV_VAR)
    if env_path:
        return env_path
    return str(DEFAULT_DB_PATH)


def get_connection(db_path=None):
    """Return a SQLite connection with foreign keys enabled."""
    path = resolve_db_path(db_path)
    if path != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)

    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row  # access columns by name
    conn.execute("PRAGMA foreign_keys = ON")  # must be set per connection
    return conn


def _migrate_database(conn: sqlite3.Connection) -> None:
    """Apply incremental migrations to an existing database if needed."""
    # Tasks table migrations
    cursor = conn.execute("PRAGMA table_info(tasks)")
    task_columns = {row["name"] for row in cursor.fetchall()}
    if "start_date" not in task_columns:
        conn.execute("ALTER TABLE tasks ADD COLUMN start_date TEXT")
    if "end_date" not in task_columns:
        conn.execute("ALTER TABLE tasks ADD COLUMN end_date TEXT")
    if "is_fixed" not in task_columns:
        conn.execute("ALTER TABLE tasks ADD COLUMN is_fixed INTEGER NOT NULL DEFAULT 0 CHECK (is_fixed IN (0, 1))")
    if "earliest_start_time" not in task_columns:
        conn.execute("ALTER TABLE tasks ADD COLUMN earliest_start_time TEXT")
    if "latest_end_time" not in task_columns:
        conn.execute("ALTER TABLE tasks ADD COLUMN latest_end_time TEXT")
    if "goal_id" not in task_columns:
        conn.execute("ALTER TABLE tasks ADD COLUMN goal_id INTEGER REFERENCES goals (id) ON DELETE SET NULL")
    if "is_unplanned" not in task_columns:
        conn.execute("ALTER TABLE tasks ADD COLUMN is_unplanned INTEGER NOT NULL DEFAULT 0 CHECK (is_unplanned IN (0, 1))")
    if "is_productive" not in task_columns:
        conn.execute("ALTER TABLE tasks ADD COLUMN is_productive INTEGER CHECK (is_productive IS NULL OR is_productive IN (0, 1))")

    # Task occurrences migrations
    cursor_occ = conn.execute("PRAGMA table_info(task_occurrences)")
    occ_columns = {row["name"] for row in cursor_occ.fetchall()}
    if "original_date" not in occ_columns:
        conn.execute("ALTER TABLE task_occurrences ADD COLUMN original_date TEXT")
        conn.execute("UPDATE task_occurrences SET original_date = scheduled_date WHERE original_date IS NULL")
    if "is_fixed" not in occ_columns:
        conn.execute("ALTER TABLE task_occurrences ADD COLUMN is_fixed INTEGER CHECK (is_fixed IS NULL OR is_fixed IN (0, 1))")
    if "earliest_start_time" not in occ_columns:
        conn.execute("ALTER TABLE task_occurrences ADD COLUMN earliest_start_time TEXT")
    if "latest_end_time" not in occ_columns:
        conn.execute("ALTER TABLE task_occurrences ADD COLUMN latest_end_time TEXT")

    if "original_start_time" not in occ_columns:
        conn.execute("ALTER TABLE task_occurrences ADD COLUMN original_start_time TEXT")
    if "original_end_time" not in occ_columns:
        conn.execute("ALTER TABLE task_occurrences ADD COLUMN original_end_time TEXT")
    if "skip_reason" not in occ_columns:
        conn.execute("ALTER TABLE task_occurrences ADD COLUMN skip_reason TEXT")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_occurrences_date_status ON task_occurrences (scheduled_date, status)")

    # Task history migrations
    cursor_hist = conn.execute("PRAGMA table_info(task_history)")
    hist_columns = {row["name"] for row in cursor_hist.fetchall()}
    if "duration_source" not in hist_columns:
        conn.execute("ALTER TABLE task_history ADD COLUMN duration_source TEXT NOT NULL DEFAULT 'unknown' CHECK (duration_source IN ('recorded', 'estimated', 'unknown'))")
        conn.execute("UPDATE task_history SET duration_source = 'recorded' WHERE actual_minutes IS NOT NULL")

    # Planning preferences migrations
    cursor_pref = conn.execute("PRAGMA table_info(planning_preferences)")
    pref_columns = {row["name"] for row in cursor_pref.fetchall()}
    if "shower_start_time" not in pref_columns:
        conn.execute("ALTER TABLE planning_preferences ADD COLUMN shower_start_time TEXT DEFAULT NULL")
    if "shower_duration_minutes" not in pref_columns:
        conn.execute("ALTER TABLE planning_preferences ADD COLUMN shower_duration_minutes INTEGER DEFAULT NULL")
    if "custom_routines" not in pref_columns:
        conn.execute("ALTER TABLE planning_preferences ADD COLUMN custom_routines TEXT NOT NULL DEFAULT '[]'")


def initialize_database(db_path=None):
    """Create the required tables if they do not exist.
    
    Safe to call repeatedly: it only uses CREATE ... IF NOT EXISTS, so
    existing data is never deleted or duplicated. Runs migrations for
    existing databases to ensure schema is up to date.
    """
    conn = get_connection(db_path)
    try:
        with conn:  # commits on success, rolls back on error
            # Seed default wellbeing items only when the table is first
            # created, so items the user deleted never come back.
            had_wellbeing_items = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'wellbeing_items'"
            ).fetchone() is not None
            conn.executescript(SCHEMA)
            _migrate_database(conn)
            if not had_wellbeing_items:
                conn.executemany(
                    "INSERT INTO wellbeing_items (label, sort_order) VALUES (?, ?)",
                    [(label, i) for i, label in enumerate(DEFAULT_WELLBEING_ITEMS)],
                )
    finally:
        conn.close()
