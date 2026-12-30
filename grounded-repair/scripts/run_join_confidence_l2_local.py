#!/usr/bin/env python3
"""Dependency-free local runner for the frozen L=2, z={1,2} JoinConf experiment."""

from __future__ import annotations

import hashlib
import json
import sys
import argparse
from collections import defaultdict
from pathlib import Path
from typing import Any

import numpy as np


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from sqlharness_v2.cell_similarity import Cell, _type_family, normalize_cell_value  # noqa: E402
from sqlharness_v2.join_candidates import field_name_similarity, plausible_text_alias  # noqa: E402


EXPERIMENT = ROOT / "experiments/join-confidence-l2-z-batch-01"


def compute_numpy_join_confidence(
    similarities: np.ndarray,
    field_name_similarities: np.ndarray,
    *,
    z: float,
    L: int,
) -> np.ndarray:
    left_rows, left_fields, right_rows, right_fields = similarities.shape
    field = (
        field_name_similarities + similarities.sum(axis=(0, 2))
    ) / (left_rows * right_rows + 1)
    for _ in range(L):
        record = np.power(
            similarities * field[None, :, None, :], z
        ).sum(axis=(1, 3)) / (left_fields * right_fields + 1)
        field = (
            field_name_similarities
            + np.power(
                similarities * record[:, None, :, None], z
            ).sum(axis=(0, 2))
        ) / (left_rows * right_rows + 1)
    return field


def canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def request_id(kind: str, left: Cell, right: Cell) -> str:
    cells = sorted((left.to_dict(), right.to_dict()), key=canonical_json)
    material = {"kind": kind, "rubric_version": "join-key-equivalence-v0", "cells": cells}
    return hashlib.sha256(canonical_json(material).encode()).hexdigest()


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.open(encoding="utf-8") if line.strip()]


def similarity(
    left: Cell,
    right: Cell,
    *,
    kind: str,
    retained: bool,
    astra_scores: dict[str, float],
) -> float:
    left_normalized = normalize_cell_value(left)
    right_normalized = normalize_cell_value(right)
    if left_normalized is None or right_normalized is None:
        return 0.0
    if left_normalized == right_normalized:
        return 1.0
    if kind == "cell_value":
        if _type_family(left) != "text" or _type_family(right) != "text":
            return 0.0
        if not plausible_text_alias(left.value, right.value):
            return 0.0
    if retained:
        identifier = request_id(kind, left, right)
        if identifier not in astra_scores:
            raise KeyError(identifier)
        return astra_scores[identifier]
    if kind == "field_name":
        return field_name_similarity(str(left.value), str(right.value))
    return 0.0


def metrics(rows: list[dict[str, Any]], gold_ids: set[str]) -> dict[str, Any]:
    groups: dict[tuple[str, str, str], list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        groups[(row["db_id"], row["left_table"], row["right_table"])].append(row)
    found: dict[str, tuple[int, int]] = {}
    for group in groups.values():
        group.sort(key=lambda row: (-row["join_confidence"], row["pair_id"]))
        for rank, row in enumerate(group, 1):
            if row["pair_id"] in gold_ids:
                found[row["pair_id"]] = (rank, len(group))
    if set(found) != gold_ids:
        raise RuntimeError(f"Missing gold scores: {sorted(gold_ids - set(found))}")
    ranked = sorted(found.items())
    return {
        "gold_pair_count": len(ranked),
        "mean_reciprocal_rank": sum(1 / rank for _, (rank, _) in ranked) / len(ranked),
        "hit_at_1": sum(rank == 1 for _, (rank, _) in ranked) / len(ranked),
        "hit_at_3": sum(rank <= 3 for _, (rank, _) in ranked) / len(ranked),
        "mean_gold_percentile": sum(
            1 - (rank - 1) / max(total - 1, 1) for _, (rank, total) in ranked
        ) / len(ranked),
        "pair_ranks": [
            {"pair_id": identifier, "rank": rank, "candidate_count": total}
            for identifier, (rank, total) in ranked
        ],
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--z", type=float, action="append")
    parser.add_argument("--L", type=int)
    args = parser.parse_args()
    config = json.loads((ROOT / "configs/join-confidence-l2-z-batch-01.json").read_text())
    active_L = int(args.L if args.L is not None else config["L"])
    active_z_values = [float(z) for z in (args.z or config["z_values"])]
    samples = json.loads((EXPERIMENT / "prepared/sampled-tables.json").read_text())
    split = json.loads((EXPERIMENT / "prepared/question-split.json").read_text())
    pair_rows = read_jsonl(EXPERIMENT / "candidates/all-field-pair-scores.jsonl")
    request_rows = read_jsonl(EXPERIMENT / "astra-requests/requests.jsonl")
    score_rows = read_jsonl(EXPERIMENT / "astra-scores/scores.jsonl")
    astra_scores = {row["request_id"]: float(row["score"]) for row in score_rows}
    expected = {row["request_id"] for row in request_rows}
    if set(astra_scores) != expected:
        raise RuntimeError(f"Incomplete Astra cache: {len(astra_scores)}/{len(expected)}")

    groups: dict[tuple[str, str, str], list[dict[str, Any]]] = defaultdict(list)
    for row in pair_rows:
        groups[(row["db_id"], row["left_table"], row["right_table"])].append(row)
    all_results: dict[float, list[dict[str, Any]]] = {z: [] for z in active_z_values}
    for group_number, ((db_id, left_table, right_table), rows) in enumerate(sorted(groups.items()), 1):
        left_data = samples[db_id]["tables"][left_table]
        right_data = samples[db_id]["tables"][right_table]
        left_columns = left_data["columns"]
        right_columns = right_data["columns"]
        left_records = left_data["records"]
        right_records = right_data["records"]
        pair_lookup = {(row["left_field"], row["right_field"]): row for row in rows}
        field_names: list[list[float]] = []
        for left_column in left_columns:
            name_row: list[float] = []
            for right_column in right_columns:
                pair = pair_lookup[(left_column["name"], right_column["name"])]
                name_row.append(
                    similarity(
                        Cell(left_column["name"], "__field_name__", left_table, "TEXT"),
                        Cell(right_column["name"], "__field_name__", right_table, "TEXT"),
                        kind="field_name",
                        retained=bool(pair["retained_for_astra"]),
                        astra_scores=astra_scores,
                    )
                )
            field_names.append(name_row)

        tensor: list[list[list[list[float]]]] = []
        for left_record in left_records:
            left_row: list[list[list[float]]] = []
            for left_column in left_columns:
                left_field: list[list[float]] = []
                for right_record in right_records:
                    right_row: list[float] = []
                    for right_column in right_columns:
                        pair = pair_lookup[(left_column["name"], right_column["name"])]
                        right_row.append(
                            similarity(
                                Cell(
                                    left_record["values"].get(left_column["name"]),
                                    left_column["name"], left_table, left_column["declared_type"],
                                ),
                                Cell(
                                    right_record["values"].get(right_column["name"]),
                                    right_column["name"], right_table, right_column["declared_type"],
                                ),
                                kind="cell_value",
                                retained=bool(pair["retained_for_astra"]),
                                astra_scores=astra_scores,
                            )
                        )
                    left_field.append(right_row)
                left_row.append(left_field)
            tensor.append(left_row)

        tensor_array = np.asarray(tensor, dtype=np.float32)
        field_name_array = np.asarray(field_names, dtype=np.float32)
        for z in all_results:
            joins = compute_numpy_join_confidence(
                tensor_array, field_name_array, z=z, L=active_L
            )
            left_index = {column["name"]: index for index, column in enumerate(left_columns)}
            right_index = {column["name"]: index for index, column in enumerate(right_columns)}
            for row in rows:
                all_results[z].append(
                    {
                        "pair_id": row["pair_id"],
                        "db_id": db_id,
                        "left_table": left_table,
                        "left_field": row["left_field"],
                        "right_table": right_table,
                        "right_field": row["right_field"],
                        "join_confidence": float(joins[
                            left_index[row["left_field"]], right_index[row["right_field"]]
                        ]),
                    }
                )
        if group_number % 25 == 0 or group_number == len(groups):
            print(f"table_pairs={group_number}/{len(groups)}", flush=True)

    output = EXPERIMENT / "results"
    output.mkdir(exist_ok=True)
    gold = {
        name: {
            pair_id
            for question in split[name]
            for pair_id in question["gold_join_pair_ids"]
        }
        for name in ("development", "validation")
    }
    receipt: dict[str, Any] = {"L": active_L, "z": {}}
    for z, rows in all_results.items():
        with (output / f"join-confidence-z{z:g}.jsonl").open("w") as handle:
            for row in sorted(rows, key=lambda item: item["pair_id"]):
                handle.write(json.dumps(row, sort_keys=True) + "\n")
        receipt["z"][str(z)] = {name: metrics(rows, ids) for name, ids in gold.items()}
    receipt["selected_z"] = max(
        all_results,
        key=lambda z: (
            receipt["z"][str(z)]["validation"]["mean_reciprocal_rank"],
            receipt["z"][str(z)]["validation"]["hit_at_1"],
            -z,
        ),
    )
    (output / "metrics.json").write_text(json.dumps(receipt, indent=2) + "\n")
    print(json.dumps(receipt, indent=2))


if __name__ == "__main__":
    main()
