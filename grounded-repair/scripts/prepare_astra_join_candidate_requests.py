#!/usr/bin/env python3
"""Build the deduplicated Astra request manifest for retained join candidates."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from typing import Any

from sqlharness_v2.cell_similarity import Cell, _type_family, normalize_cell_value
from sqlharness_v2.join_candidates import plausible_text_alias


ROOT = Path(__file__).resolve().parents[1]


def canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def request_id(kind: str, left: Cell, right: Cell) -> str:
    cells = sorted((left.to_dict(), right.to_dict()), key=canonical_json)
    material = {"kind": kind, "rubric_version": "join-key-equivalence-v0", "cells": cells}
    return hashlib.sha256(canonical_json(material).encode("utf-8")).hexdigest()


def add_request(
    requests: dict[str, dict[str, Any]],
    *,
    kind: str,
    pair_id: str,
    left: Cell,
    right: Cell,
) -> None:
    identifier = request_id(kind, left, right)
    if identifier not in requests:
        cells = sorted((left.to_dict(), right.to_dict()), key=canonical_json)
        requests[identifier] = {
            "request_id": identifier,
            "kind": kind,
            "left_cell": cells[0],
            "right_cell": cells[1],
            "field_pair_ids": [],
        }
    if pair_id not in requests[identifier]["field_pair_ids"]:
        requests[identifier]["field_pair_ids"].append(pair_id)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--prepared",
        type=Path,
        default=ROOT / "experiments/join-confidence-l2-z-batch-01/prepared",
    )
    parser.add_argument(
        "--candidates",
        type=Path,
        default=ROOT / "experiments/join-confidence-l2-z-batch-01/candidates/astra-candidates.jsonl",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=ROOT / "experiments/join-confidence-l2-z-batch-01/astra-requests",
    )
    args = parser.parse_args()

    samples = json.loads((args.prepared / "sampled-tables.json").read_text(encoding="utf-8"))
    candidates = [json.loads(line) for line in args.candidates.open(encoding="utf-8") if line.strip()]
    requests: dict[str, dict[str, Any]] = {}
    counters = {
        "cell_comparisons": 0,
        "deterministic_missing": 0,
        "deterministic_exact": 0,
        "deterministic_unequal_non_text": 0,
        "deterministic_lexical_rejection": 0,
        "astra_text_entries": 0,
    }

    for pair in candidates:
        left_name = Cell(pair["left_field"], "__field_name__", pair["left_table"], "TEXT")
        right_name = Cell(pair["right_field"], "__field_name__", pair["right_table"], "TEXT")
        if normalize_cell_value(left_name) != normalize_cell_value(right_name):
            add_request(
                requests,
                kind="field_name",
                pair_id=pair["pair_id"],
                left=left_name,
                right=right_name,
            )

        left_records = samples[pair["db_id"]]["tables"][pair["left_table"]]["records"]
        right_records = samples[pair["db_id"]]["tables"][pair["right_table"]]["records"]
        for left_record in left_records:
            for right_record in right_records:
                counters["cell_comparisons"] += 1
                left = Cell(
                    left_record["values"].get(pair["left_field"]),
                    pair["left_field"],
                    pair["left_table"],
                    pair["left_declared_type"],
                )
                right = Cell(
                    right_record["values"].get(pair["right_field"]),
                    pair["right_field"],
                    pair["right_table"],
                    pair["right_declared_type"],
                )
                left_normalized = normalize_cell_value(left)
                right_normalized = normalize_cell_value(right)
                if left_normalized is None or right_normalized is None:
                    counters["deterministic_missing"] += 1
                elif left_normalized == right_normalized:
                    counters["deterministic_exact"] += 1
                elif _type_family(left) != "text" or _type_family(right) != "text":
                    counters["deterministic_unequal_non_text"] += 1
                elif not plausible_text_alias(left.value, right.value):
                    counters["deterministic_lexical_rejection"] += 1
                else:
                    counters["astra_text_entries"] += 1
                    add_request(
                        requests,
                        kind="cell_value",
                        pair_id=pair["pair_id"],
                        left=left,
                        right=right,
                    )

    ordered = sorted(requests.values(), key=lambda item: item["request_id"])
    for request in ordered:
        request["field_pair_ids"].sort()
    args.output.mkdir(parents=True, exist_ok=True)
    with (args.output / "requests.jsonl").open("w", encoding="utf-8") as handle:
        for request in ordered:
            handle.write(json.dumps(request, ensure_ascii=False, sort_keys=True) + "\n")
    summary = {
        "candidate_field_pairs": len(candidates),
        **counters,
        "unique_astra_requests": len(ordered),
        "field_name_requests": sum(item["kind"] == "field_name" for item in ordered),
        "cell_value_requests": sum(item["kind"] == "cell_value" for item in ordered),
        "suggested_batch_size": 100,
        "projected_model_calls": (len(ordered) + 99) // 100,
    }
    (args.output / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
