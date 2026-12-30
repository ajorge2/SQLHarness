#!/usr/bin/env python3
"""Prepare isolated prompts and gold-only evaluator inputs for the frontier baseline."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sqlite3
from pathlib import Path


FOREIGN_KEY_SYNTAX = re.compile(r"\b(?:foreign\s+key|references)\b", re.IGNORECASE)


def sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def load_jsonl(path: Path) -> list[dict[str, object]]:
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def schema_ddl(database_path: Path, *, allow_foreign_keys: bool = False) -> str:
    connection = sqlite3.connect(f"file:{database_path}?mode=ro", uri=True)
    rows = connection.execute(
        "SELECT name, sql FROM sqlite_schema "
        "WHERE type = 'table' AND name NOT LIKE 'sqlite_%' AND sql IS NOT NULL "
        "ORDER BY name"
    ).fetchall()
    connection.close()
    ddl = ";\n\n".join(sql.rstrip().rstrip(";") for _, sql in rows) + ";"
    if not allow_foreign_keys and FOREIGN_KEY_SYNTAX.search(ddl):
        raise RuntimeError(f"Foreign-key syntax found in {database_path}")
    return ddl


def build_prompt(record: dict[str, object], ddl: str) -> str:
    evidence = str(record.get("evidence") or "").strip()
    evidence_block = evidence if evidence else "None provided."
    return (
        "Generate one SQLite query that answers the question using only the supplied "
        "database schema and evidence. Return only the required JSON object.\n\n"
        f"Question:\n{record['question']}\n\n"
        f"Evidence:\n{evidence_block}\n\n"
        f"Database schema:\n```sql\n{ddl}\n```\n"
    )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dataset", type=Path, required=True)
    parser.add_argument("--database-root", type=Path, required=True)
    parser.add_argument("--experiment-root", type=Path, required=True)
    parser.add_argument("--model", default="gpt-6-astra")
    parser.add_argument("--reasoning-effort", default="medium")
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--allow-foreign-keys", action="store_true")
    parser.add_argument(
        "--experiment-label",
        default="frontier baseline on explicit-join BIRD Mini-Dev examples",
    )
    args = parser.parse_args()

    records = load_jsonl(args.dataset)
    prompts_root = args.experiment_root / "prompts"
    sterile_root = args.experiment_root / "sterile"
    evaluator_root = args.experiment_root / "evaluator"
    results_root = args.experiment_root / "results"
    for directory in (
        prompts_root,
        sterile_root,
        evaluator_root,
        results_root / "raw",
        results_root / "answers",
        results_root / "status",
    ):
        directory.mkdir(parents=True, exist_ok=True)

    ddl_by_database: dict[str, str] = {}
    database_hash_by_database: dict[str, str] = {}
    prompt_manifest = []
    gold_records = []

    for record in records:
        question_id = str(record["question_id"])
        db_id = str(record["db_id"])
        database_path = args.database_root / db_id / f"{db_id}.sqlite"
        if not database_path.exists():
            raise FileNotFoundError(database_path)
        if db_id not in ddl_by_database:
            ddl_by_database[db_id] = schema_ddl(
                database_path,
                allow_foreign_keys=args.allow_foreign_keys,
            )
            database_hash_by_database[db_id] = sha256_file(database_path)

        prompt = build_prompt(record, ddl_by_database[db_id])
        if str(record["SQL"]) in prompt:
            raise RuntimeError(f"Gold SQL leaked into prompt for question {question_id}")
        prompt_path = prompts_root / f"{question_id}.txt"
        prompt_path.write_text(prompt)
        (sterile_root / question_id).mkdir(parents=True, exist_ok=True)
        prompt_manifest.append(
            {
                "question_id": question_id,
                "db_id": db_id,
                "difficulty": record["difficulty"],
                "prompt_path": str(prompt_path),
                "sterile_directory": str(sterile_root / question_id),
                "prompt_sha256": sha256_text(prompt),
                "database_sha256": database_hash_by_database[db_id],
            }
        )
        gold_records.append(
            {
                "question_id": question_id,
                "db_id": db_id,
                "difficulty": record["difficulty"],
                "gold_sql": record["SQL"],
            }
        )

    manifest_path = args.experiment_root / "prompt-manifest.jsonl"
    manifest_path.write_text("".join(json.dumps(item) + "\n" for item in prompt_manifest))
    (evaluator_root / "gold.jsonl").write_text(
        "".join(json.dumps(item) + "\n" for item in gold_records)
    )
    config = {
        "experiment": args.experiment_label,
        "examples": len(records),
        "model": args.model,
        "reasoning_effort": args.reasoning_effort,
        "parallel_workers": args.workers,
        "dataset": str(args.dataset),
        "database_root": str(args.database_root),
        "prompt_manifest": str(manifest_path),
        "gold_path": str(evaluator_root / "gold.jsonl"),
        "schema_context": (
            "original SQLite DDL including declared foreign keys"
            if args.allow_foreign_keys
            else "SQLite DDL with no declared foreign keys"
        ),
        "isolation": {
            "one_fresh_process_per_example": True,
            "ephemeral": True,
            "ignore_user_config": True,
            "ignore_rules": True,
            "project_doc_max_bytes": 0,
            "tools_disabled": True,
            "sterile_working_directory_per_example": True,
            "gold_excluded_from_prompt": True,
        },
    }
    (args.experiment_root / "config.json").write_text(json.dumps(config, indent=2) + "\n")
    print(json.dumps(config, indent=2))


if __name__ == "__main__":
    main()
