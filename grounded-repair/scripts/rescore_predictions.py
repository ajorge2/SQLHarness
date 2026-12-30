#!/usr/bin/env python3
"""Re-run the published SQL against BIRD's databases and recount the score.

Makes no model calls. Uses the comparison rule of BIRD's execution-accuracy
evaluator: a query is correct when set(predicted_rows) == set(gold_rows).
"""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import sqlite3
import time
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def load_jsonl(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def run(database: str, sql: str, timeout: float) -> set | None:
    """Return the set of result rows, or None on an error or timeout."""
    connection = sqlite3.connect(f"file:{database}?mode=ro", uri=True)
    deadline = time.monotonic() + timeout
    connection.set_progress_handler(lambda: time.monotonic() > deadline, 10_000)
    try:
        return set(connection.execute(sql).fetchall())
    except sqlite3.Error:
        return None
    finally:
        connection.close()


def score(work: tuple[str, str, str, str, str, float]) -> tuple[str, bool, bool, bool]:
    question_id, database, gold_sql, baseline_sql, harness_sql, timeout = work
    gold = run(database, gold_sql, timeout)
    baseline = run(database, baseline_sql, timeout)
    harness = baseline if harness_sql == baseline_sql else run(database, harness_sql, timeout)
    ok = gold is not None
    return question_id, ok, ok and baseline == gold, ok and harness == gold


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, required=True, help="BIRD's mini_dev_sqlite.jsonl")
    parser.add_argument("--database-root", type=Path, required=True, help="BIRD's dev_databases folder")
    parser.add_argument("--predictions", type=Path, default=ROOT / "results/predictions.jsonl")
    parser.add_argument("--timeout-seconds", type=float, default=60.0)
    parser.add_argument("--workers", type=int, default=6)
    args = parser.parse_args()

    gold = {str(row["question_id"]): row for row in load_jsonl(args.dataset)}
    published = {row["question_id"]: row for row in load_jsonl(args.predictions)}
    for question_id, row in published.items():
        if question_id not in gold or gold[question_id]["db_id"] != row["db_id"]:
            parser.error(
                "The dataset does not match these predictions. Use the October 2026 "
                "release of BIRD Mini-Dev (question IDs 0 to 499)."
            )

    work = []
    for question_id, row in published.items():
        database = args.database_root / row["db_id"] / f"{row['db_id']}.sqlite"
        if not database.exists():
            parser.error(f"Missing database: {database}")
        work.append((question_id, str(database.resolve()), gold[question_id]["SQL"],
                     row["baseline_sql"], row["sqlharness_sql"], args.timeout_seconds))

    with concurrent.futures.ProcessPoolExecutor(max_workers=args.workers) as executor:
        results = list(executor.map(score, work))

    total = len(results)
    baseline = sum(row[2] for row in results)
    harness = sum(row[3] for row in results)
    differs = [
        row[0] for row in results
        if (row[2], row[3]) != (published[row[0]]["baseline_correct"], published[row[0]]["sqlharness_correct"])
    ]
    print(f"Model alone:     {baseline}/{total} ({baseline / total:.1%})")
    print(f"With SQLHarness: {harness}/{total} ({harness / total:.1%})")
    print(f"Corrected: {sum(row[3] and not row[2] for row in results)}")
    print(f"Made incorrect: {sum(row[2] and not row[3] for row in results)}")
    print(f"Gold queries that failed or timed out: {[row[0] for row in results if not row[1]] or 'none'}")
    print(f"Questions that differ from the published result: {differs or 'none'}")


if __name__ == "__main__":
    main()
