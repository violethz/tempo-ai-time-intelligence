"""Benchmark script for Tempo Personal Analytics queries across 30 days, 365 days, and 3 years."""

import os
import random
import tempfile
import time
from datetime import date, timedelta
from pathlib import Path

from app.analytics import generate_analytics_report, get_year_heatmap_data
from app.database import get_connection, initialize_database
from app.exports import export_analytics_excel


def seed_benchmark_db(db_path: Path, num_days: int) -> None:
    """Populate database with synthetic activity and wellbeing records."""
    initialize_database(db_path)
    conn = get_connection(db_path)

    start_date = date(2024, 1, 1)
    categories = ["Work & Career", "Startup development", "Learning", "Health & Wellbeing", "Hobbies & Leisure", "Household Chores"]

    with conn:
        # Create a few goals
        conn.execute("INSERT INTO goals (id, title, category, priority, target_minutes_per_week) VALUES (1, 'Build startup', 'Startup development', 'high', 600)")
        conn.execute("INSERT INTO goals (id, title, category, priority, target_minutes_per_week) VALUES (2, 'Exercise regularly', 'Health & Wellbeing', 'medium', 240)")

        # Create tasks
        task_ids = []
        for i, cat in enumerate(categories):
            cur = conn.execute(
                """
                INSERT INTO tasks (title, category, priority, estimated_minutes, task_type, recurrence_rule, is_active, goal_id)
                VALUES (?, ?, 'medium', 60, 'recurring', 'daily', 1, ?)
                """,
                (f"Daily {cat}", cat, 1 if "Startup" in cat else (2 if "Health" in cat else None)),
            )
            task_ids.append(cur.lastrowid)

        # Generate occurrences across num_days
        for d_idx in range(num_days):
            cur_d = start_date + timedelta(days=d_idx)
            d_str = cur_d.isoformat()

            # Reflection
            mood = random.randint(6, 10)
            energy = random.randint(5, 9)
            conn.execute("INSERT INTO daily_reflections (reflection_date, mood, energy) VALUES (?, ?, ?)", (d_str, mood, energy))

            # 4-6 occurrences per day
            for t_idx, tid in enumerate(task_ids[:random.randint(4, len(task_ids))]):
                s_h = 8 + t_idx * 2
                s_time = f"{s_h:02d}:00"
                e_time = f"{s_h + 1:02d}:00"

                status = random.choices(["completed", "skipped", "pending"], weights=[0.8, 0.1, 0.1])[0]
                cur_occ = conn.execute(
                    """
                    INSERT INTO task_occurrences (task_id, scheduled_date, start_time, end_time, status, original_date, skip_reason)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (tid, d_str, s_time, e_time, status, d_str, "Low energy" if status == "skipped" else None),
                )
                occ_id = cur_occ.lastrowid

                if status == "completed":
                    act_m = random.choice([45, 60, 75])
                    conn.execute(
                        "INSERT INTO task_history (occurrence_id, actual_minutes, duration_source) VALUES (?, ?, 'recorded')",
                        (occ_id, act_m),
                    )

    conn.close()


def run_benchmark():
    datasets = [
        ("30 Days", 30),
        ("365 Days (1 Year)", 365),
        ("3 Years (1,095 Days)", 1095),
    ]

    results = []

    for name, num_days in datasets:
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "bench.db"
            print(f"Seeding {name} ({num_days} days)...")
            seed_start = time.perf_counter()
            seed_benchmark_db(db_path, num_days)
            seed_time = time.perf_counter() - seed_start

            anchor = date(2024, 1, 1) + timedelta(days=min(num_days - 1, 30))

            # 1. Weekly analytics report
            t0 = time.perf_counter()
            rep_week = generate_analytics_report("week", anchor_date=anchor, db_path=db_path)
            t_week = (time.perf_counter() - t0) * 1000

            # 2. Monthly analytics report
            t0 = time.perf_counter()
            rep_month = generate_analytics_report("month", anchor_date=anchor, db_path=db_path)
            t_month = (time.perf_counter() - t0) * 1000

            # 3. Year heatmap query
            t0 = time.perf_counter()
            hm = get_year_heatmap_data(2024, db_path=db_path)
            t_heatmap = (time.perf_counter() - t0) * 1000

            # 4. Excel export
            t0 = time.perf_counter()
            xl = export_analytics_excel(rep_week, include_notes=True, include_30min_intervals=True, db_path=db_path)
            t_export = (time.perf_counter() - t0) * 1000

            results.append({
                "Dataset": name,
                "Days": num_days,
                "Seed Time (s)": round(seed_time, 2),
                "Weekly Report (ms)": round(t_week, 2),
                "Monthly Report (ms)": round(t_month, 2),
                "Year Heatmap (ms)": round(t_heatmap, 2),
                "Excel Export (ms)": round(t_export, 2),
            })

    print("\n=== Benchmark Results ===")
    for r in results:
        print(f"Dataset: {r['Dataset']}")
        print(f"  Weekly Report:   {r['Weekly Report (ms)']} ms")
        print(f"  Monthly Report:  {r['Monthly Report (ms)']} ms")
        print(f"  Year Heatmap:    {r['Year Heatmap (ms)']} ms")
        print(f"  Excel Export:    {r['Excel Export (ms)']} ms")
        print()

    return results


if __name__ == "__main__":
    run_benchmark()
