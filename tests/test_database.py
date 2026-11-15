import sqlite3
import pytest

from app.database import get_connection, initialize_database


@pytest.fixture
def db_path(tmp_path):
    """A fresh, initialized temporary database (never the real data/tempo.db)."""
    path = tmp_path / "test.db"
    initialize_database(path)
    return path


def test_initialize_twice(db_path):
    conn = get_connection(db_path)
    conn.execute("INSERT INTO tasks (title) VALUES ('keep me')")
    conn.commit()
    conn.close()

    initialize_database(db_path)  # second run must not delete or duplicate

    conn = get_connection(db_path)
    rows = conn.execute("SELECT title FROM tasks").fetchall()
    conn.close()
    assert [r["title"] for r in rows] == ["keep me"]


def test_foreign_keys_enabled(db_path):
    conn = get_connection(db_path)
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO task_occurrences (task_id, scheduled_date) "
            "VALUES (?, ?)",
            (9999, "2026-11-11"),  # no task with id 9999 exists
        )
    conn.close()


def test_invalid_recurrence(db_path):
    conn = get_connection(db_path)
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO tasks (title, task_type, recurrence_rule) "
            "VALUES (?, ?, ?)",
            ("Bad rule", "recurring", "hourly"),  # unsupported rule
        )
    conn.close()


def test_new_database_contains_both_columns(db_path):
    conn = get_connection(db_path)
    columns = {row["name"] for row in conn.execute("PRAGMA table_info(tasks)").fetchall()}
    conn.close()
    assert "start_date" in columns
    assert "end_date" in columns


def test_existing_database_migrates_successfully(tmp_path):
    old_db_path = tmp_path / "old.db"
    old_schema = """
    CREATE TABLE tasks (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        title TEXT NOT NULL,
        priority TEXT NOT NULL DEFAULT 'medium',
        task_type TEXT NOT NULL DEFAULT 'one_time',
        recurrence_rule TEXT NOT NULL DEFAULT 'none',
        recurrence_weekday INTEGER,
        preferred_time TEXT,
        deadline TEXT,
        created_at TEXT NOT NULL DEFAULT '2026-11-10T12:00:00',
        is_active INTEGER NOT NULL DEFAULT 1
    );
    """
    conn = sqlite3.connect(str(old_db_path))
    conn.executescript(old_schema)
    conn.execute("INSERT INTO tasks (title) VALUES ('Existing Old Task')")
    conn.commit()
    conn.close()

    initialize_database(old_db_path)

    conn = get_connection(old_db_path)
    columns = {row["name"] for row in conn.execute("PRAGMA table_info(tasks)").fetchall()}
    row = conn.execute("SELECT * FROM tasks WHERE title = 'Existing Old Task'").fetchone()
    conn.close()

    assert "start_date" in columns
    assert "end_date" in columns
    assert row["title"] == "Existing Old Task"
    assert row["start_date"] is None
    assert row["end_date"] is None


def test_repeated_initialization_is_safe(db_path):
    for _ in range(3):
        initialize_database(db_path)

    conn = get_connection(db_path)
    columns = {row["name"] for row in conn.execute("PRAGMA table_info(tasks)").fetchall()}
    conn.close()
    assert "start_date" in columns
    assert "end_date" in columns


def test_existing_data_is_preserved_during_migration(tmp_path):
    mig_db_path = tmp_path / "mig_test.db"
    old_schema = """
    CREATE TABLE tasks (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        title TEXT NOT NULL,
        task_type TEXT NOT NULL DEFAULT 'recurring',
        recurrence_rule TEXT NOT NULL DEFAULT 'daily',
        is_active INTEGER NOT NULL DEFAULT 1
    );
    CREATE TABLE task_occurrences (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        task_id INTEGER NOT NULL,
        scheduled_date TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'completed',
        FOREIGN KEY (task_id) REFERENCES tasks (id)
    );
    CREATE TABLE task_history (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        occurrence_id INTEGER NOT NULL UNIQUE,
        actual_minutes INTEGER,
        notes TEXT,
        FOREIGN KEY (occurrence_id) REFERENCES task_occurrences (id)
    );
    """
    conn = sqlite3.connect(str(mig_db_path))
    conn.executescript(old_schema)
    conn.execute("INSERT INTO tasks (id, title) VALUES (1, 'Preserve Me')")
    conn.execute("INSERT INTO task_occurrences (id, task_id, scheduled_date, status) VALUES (1, 1, '2026-11-10', 'completed')")
    conn.execute("INSERT INTO task_history (occurrence_id, actual_minutes, notes) VALUES (1, 45, 'Went well')")
    conn.commit()
    conn.close()

    initialize_database(mig_db_path)

    conn = get_connection(mig_db_path)
    task_row = conn.execute("SELECT * FROM tasks WHERE id = 1").fetchone()
    occ_row = conn.execute("SELECT * FROM task_occurrences WHERE id = 1").fetchone()
    hist_row = conn.execute("SELECT * FROM task_history WHERE occurrence_id = 1").fetchone()
    conn.close()

    assert task_row["title"] == "Preserve Me"
    assert task_row["start_date"] is None
    assert task_row["end_date"] is None
    assert occ_row["scheduled_date"] == "2026-11-10"
    assert occ_row["status"] == "completed"
    assert hist_row["actual_minutes"] == 45
    assert hist_row["notes"] == "Went well"