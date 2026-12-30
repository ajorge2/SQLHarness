#!/usr/bin/env python3
"""Score every FK-blind cross-table field pair with cheap candidate signals."""

from __future__ import annotations

import argparse
import json
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from sqlharness_v2.join_candidates import normalized_values, score_candidate


ROOT = Path(__file__).resolve().parents[1]


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    with path.open(encoding="utf-8") as handle:
        return [json.loads(line) for line in handle if line.strip()]


def write_jsonl(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as handle:
        for row in rows:
            handle.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--prepared",
        type=Path,
        default=ROOT / "experiments/join-confidence-l2-z-batch-01/prepared",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=ROOT / "experiments/join-confidence-l2-z-batch-01/candidates",
    )
    args = parser.parse_args()

    config = json.loads(
        (ROOT / "configs/join-confidence-l2-z-batch-01.json").read_text(encoding="utf-8")
    )
    safety_top_k = int(config["candidate_screening"]["astra_safety_net_top_k_per_table_pair"])

    samples = json.loads((args.prepared / "sampled-tables.json").read_text(encoding="utf-8"))
    pairs = read_jsonl(args.prepared / "field-pairs.jsonl")
    cache: dict[tuple[str, str, str], tuple[set[str], int, bool]] = {}

    def field_profile(db_id: str, table: str, field: str) -> tuple[set[str], int, bool]:
        key = (db_id, table, field)
        if key in cache:
            return cache[key]
        table_data = samples[db_id]["tables"][table]
        column = next(item for item in table_data["columns"] if item["name"] == field)
        records = table_data["records"]
        values = normalized_values(
            records,
            table=table,
            field=field,
            declared_type=column["declared_type"],
        )
        non_null = sum(record["values"].get(field) is not None for record in records)
        profile = (values, non_null, bool(column["primary_key_position"]))
        cache[key] = profile
        return profile

    scored: list[dict[str, Any]] = []
    for pair in pairs:
        left_values, left_non_null, left_pk = field_profile(
            pair["db_id"], pair["left_table"], pair["left_field"]
        )
        right_values, right_non_null, right_pk = field_profile(
            pair["db_id"], pair["right_table"], pair["right_field"]
        )
        signals = score_candidate(
            left_type=pair["left_declared_type"],
            right_type=pair["right_declared_type"],
            left_name=pair["left_field"],
            right_name=pair["right_field"],
            left_values=left_values,
            right_values=right_values,
            left_non_null_count=left_non_null,
            right_non_null_count=right_non_null,
            left_is_primary_key=left_pk,
            right_is_primary_key=right_pk,
        )
        scored.append({**pair, **signals.to_dict()})

    by_table_pair: dict[tuple[str, str, str], list[dict[str, Any]]] = defaultdict(list)
    for row in scored:
        by_table_pair[(row["db_id"], row["left_table"], row["right_table"])].append(row)
    for rows in by_table_pair.values():
        rows.sort(key=lambda row: (-row["screening_score"], row["pair_id"]))
        for rank, row in enumerate(rows, 1):
            row["rank_within_table_pair"] = rank
            row["retained_for_astra"] = bool(row["plausible"] or rank <= safety_top_k)

    scored.sort(key=lambda row: (row["db_id"], row["left_table"], row["right_table"], row["rank_within_table_pair"]))
    plausible = [row for row in scored if row["plausible"]]
    astra_candidates = [row for row in scored if row["retained_for_astra"]]
    gold = [row for row in scored if row["development_gold"] or row["validation_gold"]]

    def gold_metrics(rows: list[dict[str, Any]]) -> dict[str, Any]:
        if not rows:
            return {"count": 0}
        ranks = [row["rank_within_table_pair"] for row in rows]
        return {
            "count": len(rows),
            "retained_as_plausible": sum(row["plausible"] for row in rows),
            "plausible_recall": sum(row["plausible"] for row in rows) / len(rows),
            "retained_for_astra": sum(row["retained_for_astra"] for row in rows),
            "astra_candidate_recall": sum(row["retained_for_astra"] for row in rows) / len(rows),
            "hit_at_1": sum(rank <= 1 for rank in ranks) / len(ranks),
            "hit_at_3": sum(rank <= 3 for rank in ranks) / len(ranks),
            "hit_at_10": sum(rank <= 10 for rank in ranks) / len(ranks),
            "mean_reciprocal_rank": sum(1 / rank for rank in ranks) / len(ranks),
            "ranks": ranks,
        }

    summary = {
        "all_cross_table_field_pairs": len(scored),
        "plausible_candidates": len(plausible),
        "retention_rate": len(plausible) / len(scored),
        "astra_safety_net_top_k_per_table_pair": safety_top_k,
        "astra_candidates": len(astra_candidates),
        "astra_candidate_retention_rate": len(astra_candidates) / len(scored),
        "gold_metrics": {
            "all_frozen": gold_metrics(gold),
            "development": gold_metrics([row for row in gold if row["development_gold"]]),
            "validation": gold_metrics([row for row in gold if row["validation_gold"]]),
        },
        "plausible_by_database": dict(sorted(Counter(row["db_id"] for row in plausible).items())),
        "limitations": [
            "Value containment uses the frozen 16-row table samples and is therefore a noisy lower bound.",
            "The screening score is a ranking heuristic, not a calibrated probability.",
            "Astra has not yet judged the retained ambiguous candidates.",
        ],
    }
    args.output.mkdir(parents=True, exist_ok=True)
    write_jsonl(args.output / "all-field-pair-scores.jsonl", scored)
    write_jsonl(args.output / "plausible-candidates.jsonl", plausible)
    write_jsonl(args.output / "astra-candidates.jsonl", astra_candidates)
    write_jsonl(args.output / "frozen-gold-pair-receipts.jsonl", gold)
    (args.output / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
