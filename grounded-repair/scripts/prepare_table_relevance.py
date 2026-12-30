#!/usr/bin/env python3
"""Prepare isolated table-relevance scoring prompts from anchor candidates."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from typing import Any


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--candidate-experiment", type=Path, required=True)
    parser.add_argument("--join-experiment", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--question-id", action="append")
    args = parser.parse_args()

    samples = json.loads(
        (args.join_experiment / "prepared/sampled-tables.json").read_text()
    )
    manifest = read_jsonl(args.candidate_experiment / "prompt-manifest.jsonl")
    if args.question_id:
        selected = set(args.question_id)
        manifest = [row for row in manifest if str(row["question_id"]) in selected]

    for directory in (
        args.output / "prompts",
        args.output / "sterile",
        args.output / "results/answers",
        args.output / "results/status",
        args.output / "results/raw",
    ):
        directory.mkdir(parents=True, exist_ok=True)

    output_manifest: list[dict[str, Any]] = []
    for item in manifest:
        question_id = str(item["question_id"])
        db_id = str(item["db_id"])
        receipt = json.loads(
            (args.candidate_experiment / "receipts" / f"{question_id}.json").read_text()
        )
        candidate_tables = sorted(
            {
                str(candidate["other_table"])
                for group in receipt["candidate_groups"]
                if group.get("group_type") == "anchor_expansion"
                for candidate in group["candidates"]
                if candidate.get("introduces_new_table")
            },
            key=str.casefold,
        )
        if not candidate_tables:
            continue

        candidate_prompt = Path(str(item["prompt_path"])).read_text()
        base_prompt = candidate_prompt.split("\nOriginal frontier-model SQL:", 1)[0]
        if "\n\n" in base_prompt:
            base_prompt = base_prompt.split("\n\n", 1)[1]
        table_lines = []
        for table in candidate_tables:
            columns = [
                str(column["name"])
                for column in samples[db_id]["tables"][table]["columns"]
            ]
            table_lines.append(f"- {table}: {', '.join(columns)}")

        prompt = (
            "Assess which candidate database tables are relevant to the supplied question.\n\n"
            + base_prompt
            + "\n\nCandidate destination tables discovered through anchor-field JoinConf:\n"
            + "\n".join(table_lines)
            + "\n\nScore every candidate table from 0 to 100 for how directly it helps answer "
            "the user’s question. Judge relevance from the question, supplied evidence, table "
            "name, and column names. A table that directly stores a requested measure, time grain, "
            "entity, or attribute should score higher than a table that merely provides a related "
            "proxy. Do not score structural join plausibility; JoinConf handles that separately. "
            "Return every listed table exactly once.\n"
        )
        prompt_path = args.output / "prompts" / f"{question_id}.txt"
        prompt_path.write_text(prompt)
        sterile = args.output / "sterile" / question_id
        sterile.mkdir(exist_ok=True)
        output_manifest.append(
            {
                "question_id": question_id,
                "db_id": db_id,
                "difficulty": item.get("difficulty"),
                "candidate_tables": candidate_tables,
                "prompt_path": str(prompt_path),
                "sterile_directory": str(sterile),
                "prompt_sha256": sha256_text(prompt),
            }
        )

    (args.output / "prompt-manifest.jsonl").write_text(
        "".join(json.dumps(row) + "\n" for row in output_manifest)
    )
    config = {
        "candidate_experiment": str(args.candidate_experiment),
        "examples": len(output_manifest),
        "scoring": "question-conditioned table relevance from 0 to 100",
    }
    (args.output / "config.json").write_text(json.dumps(config, indent=2) + "\n")
    print(json.dumps(config, indent=2))


if __name__ == "__main__":
    main()
