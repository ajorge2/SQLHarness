#!/usr/bin/env python3
"""GPU coarse-to-fine search over JoinConf propagation depth L and exponent z."""

from __future__ import annotations

import json
import math
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

import torch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from sqlharness_v2.cell_similarity import Cell  # noqa: E402
from run_join_confidence_l2_colab import (  # noqa: E402
    deterministic_or_astra_score,
    read_jsonl,
)


EXPERIMENT = ROOT / "experiments/join-confidence-l2-z-batch-01"
L_VALUES = (2, 4, 8, 16, 32, 64, 128, 256)
INITIAL_Z = (1.0, 1.5, 2.0, 3.0, 4.0, 6.0, 8.0, 12.0, 16.0)
REFINEMENT_ROUNDS = 6
MIN_Z_INTERVAL = 0.01


def objective(metric: dict[str, float]) -> tuple[float, float, float]:
    return (
        metric["mean_reciprocal_rank"],
        metric["hit_at_1"],
        metric["mean_normalized_margin"],
    )


def build_tensors(
    samples: dict[str, Any],
    pair_rows: list[dict[str, Any]],
    astra_scores: dict[str, float],
    gold_occurrences: Counter[str],
    device: torch.device,
) -> list[dict[str, Any]]:
    groups: dict[tuple[str, str, str], list[dict[str, Any]]] = defaultdict(list)
    for row in pair_rows:
        groups[(row["db_id"], row["left_table"], row["right_table"])].append(row)
    output: list[dict[str, Any]] = []
    for group_number, ((db_id, left_table, right_table), rows) in enumerate(sorted(groups.items()), 1):
        group_gold = [row for row in rows if row["pair_id"] in gold_occurrences]
        if not group_gold:
            continue
        left_data = samples[db_id]["tables"][left_table]
        right_data = samples[db_id]["tables"][right_table]
        left_columns = left_data["columns"]
        right_columns = right_data["columns"]
        left_records = left_data["records"]
        right_records = right_data["records"]
        pair_lookup = {(row["left_field"], row["right_field"]): row for row in rows}
        field_names = torch.zeros(
            (len(left_columns), len(right_columns)), dtype=torch.float32, device=device
        )
        similarities = torch.zeros(
            (len(left_records), len(left_columns), len(right_records), len(right_columns)),
            dtype=torch.float32,
            device=device,
        )
        pair_ids: list[str] = []
        gold_positions: list[dict[str, Any]] = []
        for left_index, left_column in enumerate(left_columns):
            for right_index, right_column in enumerate(right_columns):
                pair = pair_lookup[(left_column["name"], right_column["name"])]
                pair_ids.append(pair["pair_id"])
                retained = bool(pair["retained_for_astra"])
                field_names[left_index, right_index] = deterministic_or_astra_score(
                    Cell(left_column["name"], "__field_name__", left_table, "TEXT"),
                    Cell(right_column["name"], "__field_name__", right_table, "TEXT"),
                    kind="field_name",
                    retained_for_astra=retained,
                    scores=astra_scores,
                )
                if pair["pair_id"] in gold_occurrences:
                    gold_positions.append(
                        {
                            "pair_id": pair["pair_id"],
                            "flat_index": left_index * len(right_columns) + right_index,
                            "weight": gold_occurrences[pair["pair_id"]],
                        }
                    )
                for left_row, left_record in enumerate(left_records):
                    for right_row, right_record in enumerate(right_records):
                        similarities[left_row, left_index, right_row, right_index] = (
                            deterministic_or_astra_score(
                                Cell(
                                    left_record["values"].get(left_column["name"]),
                                    left_column["name"], left_table, left_column["declared_type"],
                                ),
                                Cell(
                                    right_record["values"].get(right_column["name"]),
                                    right_column["name"], right_table, right_column["declared_type"],
                                ),
                                kind="cell_value",
                                retained_for_astra=retained,
                                scores=astra_scores,
                            )
                        )
        output.append(
            {
                "db_id": db_id,
                "left_table": left_table,
                "right_table": right_table,
                "similarities": similarities,
                "field_names": field_names,
                "pair_ids": pair_ids,
                "gold_positions": gold_positions,
            }
        )
        print(
            f"tensor {len(output)}: {db_id}.{left_table}↔{right_table} "
            f"shape={tuple(similarities.shape)} gold={len(gold_positions)}",
            flush=True,
        )
    return output


def field_metrics(
    field: torch.Tensor,
    pair_ids: list[str],
    gold_positions: list[dict[str, Any]],
) -> list[dict[str, float]]:
    values = field.flatten()
    maximum = float(values.max().item())
    minimum = float(values.min().item())
    span = maximum - minimum
    output = []
    for gold in gold_positions:
        index = int(gold["flat_index"])
        gold_score = values[index]
        greater = int((values > gold_score).sum().item())
        tied_before = sum(
            1
            for other_index, pair_id in enumerate(pair_ids)
            if other_index != index
            and float(values[other_index].item()) == float(gold_score.item())
            and pair_id < gold["pair_id"]
        )
        rank = 1 + greater + tied_before
        competitor_values = torch.cat((values[:index], values[index + 1 :]))
        strongest_competitor = float(competitor_values.max().item())
        normalized_margin = (
            (float(gold_score.item()) - strongest_competitor) / span if span > 0 else 0.0
        )
        output.append(
            {
                "rank": float(rank),
                "candidate_count": float(values.numel()),
                "weight": float(gold["weight"]),
                "normalized_margin": normalized_margin,
            }
        )
    return output


def summarize(items: list[dict[str, float]]) -> dict[str, float]:
    total_weight = sum(item["weight"] for item in items)
    return {
        "gold_occurrences": total_weight,
        "unique_gold_pairs": float(len(items)),
        "mean_reciprocal_rank": sum(item["weight"] / item["rank"] for item in items) / total_weight,
        "hit_at_1": sum(item["weight"] for item in items if item["rank"] == 1) / total_weight,
        "hit_at_3": sum(item["weight"] for item in items if item["rank"] <= 3) / total_weight,
        "mean_gold_percentile": sum(
            item["weight"]
            * (1 - (item["rank"] - 1) / max(item["candidate_count"] - 1, 1))
            for item in items
        )
        / total_weight,
        "mean_normalized_margin": sum(
            item["weight"] * item["normalized_margin"] for item in items
        )
        / total_weight,
    }


def evaluate_z(
    z: float,
    tensors: list[dict[str, Any]],
) -> dict[int, dict[str, float]]:
    collected: dict[int, list[dict[str, float]]] = {L: [] for L in L_VALUES}
    for group in tensors:
        S = group["similarities"]
        names = group["field_names"]
        left_rows, left_fields, right_rows, right_fields = S.shape
        field = (names + S.sum(dim=(0, 2))) / (left_rows * right_rows + 1)
        stable_rounds = 0
        captured: dict[int, torch.Tensor] = {}
        for level in range(1, max(L_VALUES) + 1):
            record = (S * field[None, :, None, :]).pow(z).sum(dim=(1, 3)) / (
                left_fields * right_fields + 1
            )
            next_field = (
                names + (S * record[:, None, :, None]).pow(z).sum(dim=(0, 2))
            ) / (left_rows * right_rows + 1)
            maximum_change = float((next_field - field).abs().max().item())
            field = next_field
            stable_rounds = stable_rounds + 1 if maximum_change < 1e-12 else 0
            if level in L_VALUES:
                captured[level] = field.clone()
            if stable_rounds >= 3:
                for L in L_VALUES:
                    if L > level:
                        captured[L] = field
                break
        for L in L_VALUES:
            collected[L].extend(
                field_metrics(captured[L], group["pair_ids"], group["gold_positions"])
            )
    return {L: summarize(items) for L, items in collected.items()}


def refinement_candidates(
    evaluated: list[float],
    metrics: dict[str, dict[str, dict[str, float]]],
) -> set[float]:
    ordered = sorted(evaluated)
    proposed: set[float] = set()
    for L in L_VALUES:
        best = max(ordered, key=lambda z: objective(metrics[str(z)][str(L)]))
        index = ordered.index(best)
        neighbors = []
        if index > 0:
            neighbors.append(ordered[index - 1])
        if index + 1 < len(ordered):
            neighbors.append(ordered[index + 1])
        elif best == ordered[-1]:
            neighbors.append(best * 2)
        for neighbor in neighbors:
            midpoint = (best + neighbor) / 2
            if abs(best - neighbor) >= MIN_Z_INTERVAL:
                proposed.add(round(midpoint, 6))
    return {z for z in proposed if z >= 1 and z not in set(evaluated)}


def main() -> None:
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    print(f"device={device}; gpu={torch.cuda.get_device_name(0) if device.type == 'cuda' else 'none'}")
    samples = json.loads((EXPERIMENT / "prepared/sampled-tables.json").read_text())
    labels = json.loads((EXPERIMENT / "prepared/all-question-gold-joins.json").read_text())
    pair_rows = read_jsonl(EXPERIMENT / "candidates/all-field-pair-scores.jsonl")
    requests = read_jsonl(EXPERIMENT / "astra-requests/requests.jsonl")
    score_rows = read_jsonl(EXPERIMENT / "astra-scores/scores.jsonl")
    scores = {row["request_id"]: float(row["score"]) for row in score_rows}
    if set(scores) != {row["request_id"] for row in requests}:
        raise RuntimeError("Astra cache is incomplete")
    gold_occurrences: Counter[str] = Counter(
        pair_id
        for question in labels["questions"]
        for pair_id in question["gold_join_pair_ids"]
    )
    tensors = build_tensors(samples, pair_rows, scores, gold_occurrences, device)
    metrics: dict[str, dict[str, dict[str, float]]] = {}
    stages: list[dict[str, Any]] = []
    pending = set(INITIAL_Z)
    for stage in range(REFINEMENT_ROUNDS + 1):
        stage_values = sorted(pending)
        if not stage_values:
            break
        print(f"stage={stage} evaluating_z={stage_values}", flush=True)
        for z in stage_values:
            metrics[str(z)] = {str(L): value for L, value in evaluate_z(z, tensors).items()}
            print(
                f"z={z:g} "
                + " ".join(
                    f"L{L}:MRR={metrics[str(z)][str(L)]['mean_reciprocal_rank']:.6f}"
                    for L in L_VALUES
                ),
                flush=True,
            )
        evaluated = sorted(float(z) for z in metrics)
        winners = {
            str(L): max(
                evaluated, key=lambda z: objective(metrics[str(z)][str(L)])
            )
            for L in L_VALUES
        }
        stages.append({"stage": stage, "evaluated_z": stage_values, "winners_by_L": winners})
        pending = refinement_candidates(evaluated, metrics)

    combinations = [
        (objective(metric), L, float(z), metric)
        for z, by_L in metrics.items()
        for L_text, metric in by_L.items()
        for L in [int(L_text)]
    ]
    _, winning_L, winning_z, winning_metric = max(
        combinations,
        key=lambda item: (item[0], -item[1], -item[2]),
    )
    output = {
        "device": str(device),
        "gpu": torch.cuda.get_device_name(0) if device.type == "cuda" else None,
        "label_policy": "all 344 resolvable questions; in-sample hyperparameter optimization",
        "L_values": list(L_VALUES),
        "initial_z_values": list(INITIAL_Z),
        "refinement_rounds": REFINEMENT_ROUNDS,
        "stages": stages,
        "metrics": metrics,
        "winner": {"L": winning_L, "z": winning_z, "metrics": winning_metric},
    }
    output_path = EXPERIMENT / "results/full-L-z-search.json"
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(output, indent=2) + "\n")
    print(json.dumps(output["winner"], indent=2))


if __name__ == "__main__":
    main()
