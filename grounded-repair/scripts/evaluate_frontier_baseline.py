#!/usr/bin/env python3
"""Score frontier-baseline answers with a pinned official BIRD EX evaluator."""

from __future__ import annotations

import argparse
import concurrent.futures
import importlib
import json
import statistics
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path


def load_jsonl(path: Path) -> list[dict[str, object]]:
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def evaluate_one(
    evaluator_directory: str,
    predicted_sql: str,
    gold_sql: str,
    database_path: str,
    question_id: str,
    timeout_seconds: float,
) -> dict[str, object]:
    sys.path.insert(0, evaluator_directory)
    evaluation = importlib.import_module("evaluation_ex")
    started = time.time()
    result = evaluation.execute_model(
        predicted_sql,
        gold_sql,
        database_path,
        question_id,
        timeout_seconds,
        "SQLite",
    )
    return {
        "question_id": question_id,
        "execution_correct": bool(result["res"]),
        "evaluation_seconds": round(time.time() - started, 3),
    }


def read_usage(raw_directory: Path, attempt: int) -> dict[str, int]:
    path = raw_directory / f"attempt-{attempt}.events.jsonl"
    if not path.exists():
        return {}
    for line in reversed(path.read_text().splitlines()):
        event = json.loads(line)
        if event.get("type") == "turn.completed":
            return {key: int(value) for key, value in event.get("usage", {}).items()}
    return {}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--experiment-root", type=Path, required=True)
    parser.add_argument("--database-root", type=Path, required=True)
    parser.add_argument("--evaluator-directory", type=Path, required=True)
    parser.add_argument("--evaluator-commit", required=True)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--timeout-seconds", type=float, default=60.0)
    parser.add_argument(
        "--database-variant",
        default="foreign-key declarations removed; contents unchanged",
    )
    args = parser.parse_args()

    manifest = load_jsonl(args.experiment_root / "prompt-manifest.jsonl")
    gold = {
        str(item["question_id"]): item
        for item in load_jsonl(args.experiment_root / "evaluator" / "gold.jsonl")
    }
    answers_root = args.experiment_root / "results" / "answers"
    status_root = args.experiment_root / "results" / "status"
    raw_root = args.experiment_root / "results" / "raw"

    per_example: list[dict[str, object]] = []
    scoreable: list[tuple[str, str, str, str, str, float]] = []
    metadata: dict[str, dict[str, object]] = {}
    for item in manifest:
        question_id = str(item["question_id"])
        status_path = status_root / f"{question_id}.json"
        answer_path = answers_root / f"{question_id}.json"
        status = json.loads(status_path.read_text()) if status_path.exists() else {}
        base = {
            "question_id": question_id,
            "db_id": item["db_id"],
            "difficulty": item["difficulty"],
            "generation_status": status.get("status", "missing"),
            "generation_attempts": status.get("attempts", 0),
            "generation_latency_seconds": status.get("latency_seconds"),
            "usage": read_usage(raw_root / question_id, int(status.get("attempts", 0))),
        }
        metadata[question_id] = base
        if status.get("status") == "completed" and answer_path.exists():
            predicted_sql = json.loads(answer_path.read_text())["sql"]
            gold_item = gold[question_id]
            database_path = (
                args.database_root
                / str(item["db_id"])
                / f"{item['db_id']}.sqlite"
            ).resolve()
            scoreable.append(
                (
                    str(args.evaluator_directory.resolve()),
                    predicted_sql,
                    str(gold_item["gold_sql"]),
                    str(database_path),
                    question_id,
                    args.timeout_seconds,
                )
            )
        else:
            per_example.append({**base, "execution_correct": False})

    with concurrent.futures.ProcessPoolExecutor(max_workers=args.workers) as executor:
        futures = [executor.submit(evaluate_one, *work) for work in scoreable]
        for future in concurrent.futures.as_completed(futures):
            result = future.result()
            per_example.append({**metadata[str(result["question_id"])], **result})

    order = {str(item["question_id"]): index for index, item in enumerate(manifest)}
    per_example.sort(key=lambda item: order[str(item["question_id"])])
    by_difficulty: dict[str, list[bool]] = defaultdict(list)
    by_database: dict[str, list[bool]] = defaultdict(list)
    usage_totals: Counter[str] = Counter()
    latencies: list[float] = []
    for item in per_example:
        correct = bool(item["execution_correct"])
        by_difficulty[str(item["difficulty"])].append(correct)
        by_database[str(item["db_id"])].append(correct)
        usage_totals.update(item.get("usage", {}))
        if item.get("generation_latency_seconds") is not None:
            latencies.append(float(item["generation_latency_seconds"]))

    total = len(per_example)
    correct = sum(bool(item["execution_correct"]) for item in per_example)
    summary = {
        "evaluation": "official BIRD Mini-Dev execution accuracy (EX)",
        "evaluator_commit": args.evaluator_commit,
        "comparison_rule": "set(predicted_rows) == set(gold_rows)",
        "database_variant": args.database_variant,
        "examples": total,
        "generation_completed": sum(
            item["generation_status"] == "completed" for item in per_example
        ),
        "execution_correct": correct,
        "execution_accuracy": correct / total if total else 0.0,
        "accuracy_by_difficulty": {
            key: sum(values) / len(values) for key, values in sorted(by_difficulty.items())
        },
        "accuracy_by_database": {
            key: sum(values) / len(values) for key, values in sorted(by_database.items())
        },
        "difficulty_counts": dict(Counter(str(item["difficulty"]) for item in per_example)),
        "model_usage": dict(usage_totals),
        "generation_latency_seconds": {
            "mean": statistics.fmean(latencies) if latencies else None,
            "median": statistics.median(latencies) if latencies else None,
            "maximum": max(latencies) if latencies else None,
        },
        "per_example": per_example,
    }
    output = args.experiment_root / "results" / "evaluation-summary.json"
    output.write_text(json.dumps(summary, indent=2) + "\n")
    print(json.dumps({key: value for key, value in summary.items() if key != "per_example"}, indent=2))


if __name__ == "__main__":
    main()
