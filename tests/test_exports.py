"""Tests for Excel and CSV export functionality (Exercise 10)."""

import io
from datetime import date
import openpyxl
import pandas as pd
import pytest

from app.analytics import generate_analytics_report
from app.database import get_connection, initialize_database
from app.exports import (
    export_analytics_csv,
    export_analytics_excel,
    sanitize_cell_value,
    sanitize_dataframe,
)
from app.history import complete_occurrence, skip_occurrence
from app.models import TaskCreate
from app.recurrence import generate_occurrences
from app.tasks import create_task


@pytest.fixture
def db(tmp_path):
    path = tmp_path / "export_test.db"
    initialize_database(path)
    return path


def test_sanitize_formula_injection():
    assert sanitize_cell_value("=SUM(A1:A10)") == "'=SUM(A1:A10)"
    assert sanitize_cell_value("+12345") == "'+12345"
    assert sanitize_cell_value("-Cmd|' /C calc'!A0") == "'-Cmd|' /C calc'!A0"
    assert sanitize_cell_value("@calc") == "'@calc"
    assert sanitize_cell_value("Normal Text") == "Normal Text"
    assert sanitize_cell_value(42) == 42


def test_excel_export_sheets_and_content(db):
    # Setup some test data
    create_task(TaskCreate(title="=Dangerous Task", category="Work", estimated_minutes=60, start_date="2026-12-01", preferred_time="09:00"), db_path=db)
    create_task(TaskCreate(title="Normal Task", category="Health", estimated_minutes=30, start_date="2026-12-01", preferred_time="11:00"), db_path=db)
    generate_occurrences(date(2026, 12, 1), date(2026, 12, 1), db_path=db)

    conn = get_connection(db)
    occs = conn.execute("SELECT id FROM task_occurrences ORDER BY id").fetchall()
    conn.close()

    complete_occurrence(occs[0]["id"], actual_minutes=60, notes="My secret note", db_path=db)
    skip_occurrence(occs[1]["id"], reason="Too tired", db_path=db)

    report = generate_analytics_report("week", anchor_date=date(2026, 12, 1), db_path=db)

    # Export Excel without notes and with 30-min intervals
    excel_bytes = export_analytics_excel(report, include_notes=False, include_30min_intervals=True, db_path=db)
    assert len(excel_bytes) > 0

    wb = openpyxl.load_workbook(io.BytesIO(excel_bytes))
    sheet_names = wb.sheetnames

    # Check that required sheets exist
    expected_sheets = [
        "Summary",
        "Daily Activity Records",
        "Planned vs Actual",
        "Category Summary",
        "Personal Goals",
        "Wellbeing Checklist",
        "Daily Reflection",
        "Skipped Activities",
        "Unplanned Activities",
        "Metric Definitions",
        "30min Time Use",
    ]
    for s in expected_sheets:
        assert s in sheet_names

    # Check formula injection sanitization in Daily Activity Records
    ws_act = wb["Daily Activity Records"]
    # Look for the task that started with =
    found_sanitized = False
    for row in ws_act.iter_rows(values_only=True):
        if row[1] and str(row[1]).startswith("'="):
            found_sanitized = True
            break
    assert found_sanitized, "Leading = was not sanitized with single quote!"


def test_csv_export_content_and_privacy(db):
    create_task(TaskCreate(title="Confidential Work", category="Work", estimated_minutes=45, start_date="2026-12-01", preferred_time="14:00"), db_path=db)
    generate_occurrences(date(2026, 12, 1), date(2026, 12, 1), db_path=db)

    conn = get_connection(db)
    occ = conn.execute("SELECT id FROM task_occurrences").fetchone()
    conn.close()

    complete_occurrence(occ["id"], actual_minutes=45, notes="Confidential notes content", db_path=db)

    report = generate_analytics_report("week", anchor_date=date(2026, 12, 1), db_path=db)

    # 1. Private notes excluded by default
    csv_str = export_analytics_csv(report, include_notes=False, db_path=db)
    assert "Confidential notes content" not in csv_str

    # 2. Private notes included when requested
    csv_with_notes = export_analytics_csv(report, include_notes=True, db_path=db)
    assert "Confidential notes content" in csv_with_notes
