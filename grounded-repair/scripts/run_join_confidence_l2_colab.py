#!/usr/bin/env python3
"""Colab/GPU runner for the frozen L=2, z={1,2} JoinConf experiment."""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

import torch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from sqlharness_v2.cell_similarity import Cell, _type_family, normalize_cell_value  # noqa: E402
from sqlharness_v2.join_candidates import field_name_similarity, plausible_text_alias  # noqa: E402


def canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def request_id(kind: str, left: Cell, right: Cell) -> str:
    cells = sorted((left.to_dict(), right.to_dict()), key=canonical_json)
    material = {"kind": kind, "rubric_version": "join-key-equivalence-v0", "cells": cells}
    return hashlib.sha256(canonical_json(material).encode("utf-8")).hexdigest()


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.open(encoding="utf-8") if line.strip()]


def deterministic_or_astra_score(
    left: Cell,
    right: Cell,
    *,
    kind: str,
    retained_for_astra: bool,
    scores: dict[str, float],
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
    if retained_for_astra:
        identifier = request_id(kind, left, right)
        if identifier not in scores:
            raise KeyError(f"Missing Astra score {identifier} for retained pair")
        return scores[identifier]
    if kind == "field_name":
        return field_name_similarity(str(left.value), str(right.value))
    return 0.0


def latex_join_confidence(
    similarities: torch.Tensor,
    field_name_similarities: torch.Tensor,
    *,
    z: float,
    L: int,
) -> tuple[torch.Tensor, list[torch.Tensor], list[torch.Tensor]]:
    """Literal tensor form of the project's LaTeX recurrence."""

    left_rows, left_fields, right_rows, right_fields = similarities.shape
    field_denominator = left_rows * right_rows + 1
    record_denominator = left_fields * right_fields + 1
    field = (field_name_similarities + similarities.sum(dim=(0, 2))) / field_denominator
    field_levels = [field]
    record_levels: list[torch.Tensor] = []
    for _ in range(L):
        record = (
            (similarities * field[None, :, None, :]).pow(z).sum(dim=(1, 3))
            / record_denominator
        )
        record_levels.append(record)
        field = (
            field_name_similarities
            + (similarities * record[:, None, :, None]).pow(z).sum(dim=(0, 2))
        ) / field_denominator
        field_levels.append(field)
    return field, field_levels, record_levels


def self_check(device: torch.device) -> None:
    similarities = torch.tensor([[[[1.0]]]], device=device)
    names = torch.tensor([[1.0]], device=device)
    result_z1, fields_z1, records_z1 = latex_join_confidence(
        similarities, names, z=1.0, L=2
    )
    expected_z1 = (1.0, 0.5, 0.75, 0.375, 0.6875)
    actual_z1 = (
        fields_z1[0].item(), records_z1[0].item(), fields_z1[1].item(),
        records_z1[1].item(), result_z1.item(),
    )
    if any(abs(actual - expected) > 1e-7 for actual, expected in zip(actual_z1, expected_z1)):
        raise AssertionError((actual_z1, expected_z1))
    result_z2, _, _ = latex_join_confidence(similarities, names, z=2.0, L=2)
    if abs(result_z2.item() - 0.519073486328125) > 1e-7:
        raise AssertionError(result_z2.item())


def metric_receipt(
    scored: list[dict[str, Any]],
    gold_pair_ids: set[str],
) -> dict[str, Any]:
    table_groups: dict[tuple[str, str, str], list[dict[str, Any]]] = defaultdict(list)
    for row in scored:
        table_groups[(row["db_id"], row["left_table"], row["right_table"])].append(row)
    ranks: dict[str, tuple[int, int]] = {}
    for rows in table_groups.values():
        rows.sort(key=lambda row: (-row["join_confidence"], row["pair_id"]))
        for rank, row in enumerate(rows, 1):
            if row["pair_id"] in gold_pair_ids:
                ranks[row["pair_id"]] = (rank, len(rows))
    missing = sorted(gold_pair_ids - set(ranks))
    if missing:
        raise KeyError(f"Gold pairs absent from scores: {missing}")
    ordered = sorted(ranks.items())
    values = [rank for _, (rank, _) in ordered]
    return {
        "gold_pair_count": len(ordered),
        "mean_reciprocal_rank": sum(1 / rank for rank in values) / len(values),
        "hit_at_1": sum(rank <= 1 for rank in values) / len(values),
        "hit_at_3": sum(rank <= 3 for rank in values) / len(values),
        "mean_gold_percentile": sum(1 - (rank - 1) / max(total - 1, 1) for _, (rank, total) in ordered) / len(ordered),
        "pair_ranks": [
            {"pair_id": identifier, "rank": rank, "candidate_count": total}
            for identifier, (rank, total) in ordered
        ],
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--experiment", type=Path, default=ROOT / "experiments/join-confidence-l2-z-batch-01")
    args = parser.parse_args()
    config = json.loads((ROOT / "configs/join-confidence-l2-z-batch-01.json").read_text())
    prepared = args.experiment / "prepared"
    candidates_dir = args.experiment / "candidates"
    score_dir = args.experiment / "astra-scores"
    output = args.experiment / "results"
    output.mkdir(parents=True, exist_ok=True)

    requests = read_jsonl(args.experiment / "astra-requests/requests.jsonl")
    score_rows = read_jsonl(score_dir / "scores.jsonl")
    scores = {row["request_id"]: float(row["score"]) for row in score_rows}
    expected_ids = {row["request_id"] for row in requests}
    if set(scores) != expected_ids:
        raise RuntimeError(
            f"Similarity cache incomplete: {len(scores)}/{len(expected_ids)} requests scored"
        )
    pair_rows = read_jsonl(candidates_dir / "all-field-pair-scores.jsonl")
    pair_by_id = {row["pair_id"]: row for row in pair_rows}
    samples = json.loads((prepared / "sampled-tables.json").read_text())
    split = json.loads((prepared / "question-split.json").read_text())
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    self_check(device)
    print(f"device={device}; pairs={len(pair_rows)}; astra_scores={len(scores)}")

    groups: dict[tuple[str, str, str], list[dict[str, Any]]] = defaultdict(list)
    for row in pair_rows:
        groups[(row["db_id"], row["left_table"], row["right_table"])].append(row)
    all_results: dict[float, list[dict[str, Any]]] = {float(z): [] for z in config["z_values"]}

    for group_index, ((db_id, left_table, right_table), rows) in enumerate(sorted(groups.items()), 1):
        left_data = samples[db_id]["tables"][left_table]
        right_data = samples[db_id]["tables"][right_table]
        left_columns = left_data["columns"]
        right_columns = right_data["columns"]
        left_records = left_data["records"]
        right_records = right_data["records"]
        left_index = {column["name"]: index for index, column in enumerate(left_columns)}
        right_index = {column["name"]: index for index, column in enumerate(right_columns)}
        pair_lookup = {(row["left_field"], row["right_field"]): row for row in rows}
        similarity = torch.zeros(
            (len(left_records), len(left_columns), len(right_records), len(right_columns)),
            dtype=torch.float32,
            device=device,
        )
        name_similarity = torch.zeros(
            (len(left_columns), len(right_columns)), dtype=torch.float32, device=device
        )
        for left_column in left_columns:
            for right_column in right_columns:
                pair = pair_lookup[(left_column["name"], right_column["name"])]
                retained = bool(pair["retained_for_astra"])
                left_name = Cell(left_column["name"], "__field_name__", left_table, "TEXT")
                right_name = Cell(right_column["name"], "__field_name__", right_table, "TEXT")
                li = left_index[left_column["name"]]
                ri = right_index[right_column["name"]]
                name_similarity[li, ri] = deterministic_or_astra_score(
                    left_name,
                    right_name,
                    kind="field_name",
                    retained_for_astra=retained,
                    scores=scores,
                )
                for left_row, left_record in enumerate(left_records):
                    for right_row, right_record in enumerate(right_records):
                        left_cell = Cell(
                            left_record["values"].get(left_column["name"]),
                            left_column["name"], left_table, left_column["declared_type"],
                        )
                        right_cell = Cell(
                            right_record["values"].get(right_column["name"]),
                            right_column["name"], right_table, right_column["declared_type"],
                        )
                        similarity[left_row, li, right_row, ri] = deterministic_or_astra_score(
                            left_cell,
                            right_cell,
                            kind="cell_value",
                            retained_for_astra=retained,
                            scores=scores,
                        )
        for z in all_results:
            join_confidence, _, _ = latex_join_confidence(
                similarity, name_similarity, z=z, L=int(config["L"])
            )
            values = join_confidence.detach().cpu()
            for row in rows:
                all_results[z].append(
                    {
                        "pair_id": row["pair_id"],
                        "db_id": db_id,
                        "left_table": left_table,
                        "left_field": row["left_field"],
                        "right_table": right_table,
                        "right_field": row["right_field"],
                        "join_confidence": float(
                            values[left_index[row["left_field"]], right_index[row["right_field"]]].item()
                        ),
                    }
                )
        if group_index % 25 == 0 or group_index == len(groups):
            print(f"table_pairs={group_index}/{len(groups)}", flush=True)

    gold = {
        split_name: {
            pair_id
            for question in split[split_name]
            for pair_id in question["gold_join_pair_ids"]
        }
        for split_name in ("development", "validation")
    }
    metrics: dict[str, Any] = {"device": str(device), "L": int(config["L"]), "z": {}}
    for z, rows in all_results.items():
        path = output / f"join-confidence-z{z:g}.jsonl"
        with path.open("w", encoding="utf-8") as handle:
            for row in sorted(rows, key=lambda item: item["pair_id"]):
                handle.write(json.dumps(row, sort_keys=True) + "\n")
        metrics["z"][str(z)] = {
            split_name: metric_receipt(rows, gold_ids)
            for split_name, gold_ids in gold.items()
        }
    winner = max(
        all_results,
        key=lambda z: (
            metrics["z"][str(z)]["validation"]["mean_reciprocal_rank"],
            metrics["z"][str(z)]["validation"]["hit_at_1"],
            -z,
        ),
    )
    metrics["selected_z"] = winner
    (output / "metrics.json").write_text(json.dumps(metrics, indent=2) + "\n")
    print(json.dumps(metrics, indent=2))


if __name__ == "__main__":
    main()
