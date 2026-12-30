#!/usr/bin/env python3
"""Prepare a join-only repair pass over the original FK-blind frontier outputs."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sqlite3
import shutil
from collections import defaultdict
from pathlib import Path
from typing import Any

import sqlglot
from sqlglot import expressions as exp


ROOT = Path(__file__).resolve().parents[1]


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.open(encoding="utf-8") if line.strip()]


def sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def physical_tables(sql: str, real_tables: set[str]) -> list[str]:
    tree = sqlglot.parse_one(sql, read="sqlite")
    cte_names = {cte.alias_or_name.casefold() for cte in tree.find_all(exp.CTE)}
    actual = {table.casefold(): table for table in real_tables}
    found: set[str] = set()
    for table_expression in tree.find_all(exp.Table):
        name = table_expression.name.casefold()
        if name in cte_names:
            continue
        if name in actual:
            found.add(actual[name])
    return sorted(found, key=str.casefold)


def referenced_physical_fields(
    sql: str, database: dict[str, Any]
) -> list[tuple[str, str]]:
    """Return physical table fields referenced by SQL, preserving first-use order."""
    tree = sqlglot.parse_one(sql, read="sqlite")
    actual_tables = {
        str(table).casefold(): str(table) for table in database["tables"]
    }
    columns = {
        str(table): {
            str(column["name"]).casefold(): str(column["name"])
            for column in table_data["columns"]
        }
        for table, table_data in database["tables"].items()
    }
    cte_names = {cte.alias_or_name.casefold() for cte in tree.find_all(exp.CTE)}
    aliases: dict[str, str] = {}
    query_tables: list[str] = []
    for table_expression in tree.find_all(exp.Table):
        raw_name = table_expression.name.casefold()
        if raw_name in cte_names or raw_name not in actual_tables:
            continue
        table = actual_tables[raw_name]
        aliases[raw_name] = table
        aliases[table_expression.alias_or_name.casefold()] = table
        if table not in query_tables:
            query_tables.append(table)

    found: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for column in tree.find_all(exp.Column):
        table: str | None = None
        if column.table:
            table = aliases.get(column.table.casefold())
        else:
            matches = [
                candidate
                for candidate in query_tables
                if column.name.casefold() in columns[candidate]
            ]
            if len(matches) == 1:
                table = matches[0]
        if table is None:
            continue
        field = columns[table].get(column.name.casefold())
        if field is None:
            continue
        key = (table, field)
        folded = (table.casefold(), field.casefold())
        if folded not in seen:
            seen.add(folded)
            found.append(key)
    return found


def canonical_pair_id(
    db_id: str, left_table: str, left_field: str, right_table: str, right_field: str
) -> str:
    left = (left_table.casefold(), left_field.casefold())
    right = (right_table.casefold(), right_field.casefold())
    if right < left:
        left, right = right, left
    return f"{db_id}::{left[0]}.{left[1]}::{right[0]}.{right[1]}"


def quote_identifier(value: str) -> str:
    return '"' + value.replace('"', '""') + '"'


def normalized_field_name(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", value.casefold())


def load_uniqueness_profiles(
    samples: dict[str, Any], join_scores: list[dict[str, Any]]
) -> dict[tuple[str, str, str], dict[str, Any]]:
    requested: dict[str, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
    for row in join_scores:
        db_id = str(row["db_id"])
        requested[db_id][str(row["left_table"])].add(str(row["left_field"]))
        requested[db_id][str(row["right_table"])].add(str(row["right_field"]))

    profiles: dict[tuple[str, str, str], dict[str, Any]] = {}
    for db_id, tables in requested.items():
        database_path = Path(str(samples[db_id]["database_path"]))
        if not database_path.is_absolute():
            database_path = ROOT / database_path
        with sqlite3.connect(database_path) as connection:
            for table, fields in tables.items():
                for field in fields:
                    sql = (
                        f"SELECT COUNT({quote_identifier(field)}), "
                        f"COUNT(DISTINCT {quote_identifier(field)}) "
                        f"FROM {quote_identifier(table)}"
                    )
                    non_null_count, distinct_count = connection.execute(sql).fetchone()
                    uniqueness = (
                        distinct_count / non_null_count if non_null_count else 0.0
                    )
                    profiles[(db_id, table.casefold(), field.casefold())] = {
                        "non_null_count": int(non_null_count),
                        "distinct_count": int(distinct_count),
                        "uniqueness": uniqueness,
                        "fully_unique_non_null": bool(
                            non_null_count and distinct_count == non_null_count
                        ),
                    }
    return profiles


def load_shared_unique_anchors(
    samples: dict[str, Any],
    join_scores: list[dict[str, Any]],
    uniqueness_profiles: dict[tuple[str, str, str], dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    fields_by_database: dict[str, set[tuple[str, str]]] = defaultdict(set)
    rows_by_database: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in join_scores:
        db_id = str(row["db_id"])
        fields_by_database[db_id].add((str(row["left_table"]), str(row["left_field"])))
        fields_by_database[db_id].add((str(row["right_table"]), str(row["right_field"])))
        rows_by_database[db_id].append(row)

    shared_anchors: dict[str, dict[str, Any]] = {}
    for db_id, rows in rows_by_database.items():
        database_path = Path(str(samples[db_id]["database_path"]))
        if not database_path.is_absolute():
            database_path = ROOT / database_path
        anchors_by_name: dict[str, list[tuple[str, str]]] = defaultdict(list)
        for table, field in fields_by_database[db_id]:
            profile = uniqueness_profiles[(db_id, table.casefold(), field.casefold())]
            if profile["fully_unique_non_null"]:
                anchors_by_name[normalized_field_name(field)].append((table, field))

        containment_cache: dict[tuple[str, str, str, str], bool] = {}

        def fully_contained(
            connection: sqlite3.Connection,
            child_table: str,
            child_field: str,
            anchor_table: str,
            anchor_field: str,
        ) -> bool:
            cache_key = (
                child_table.casefold(),
                child_field.casefold(),
                anchor_table.casefold(),
                anchor_field.casefold(),
            )
            if cache_key not in containment_cache:
                sql = f"""
                    SELECT NOT EXISTS (
                        SELECT 1
                        FROM (
                            SELECT DISTINCT {quote_identifier(child_field)} AS value
                            FROM {quote_identifier(child_table)}
                            WHERE {quote_identifier(child_field)} IS NOT NULL
                            EXCEPT
                            SELECT {quote_identifier(anchor_field)} AS value
                            FROM {quote_identifier(anchor_table)}
                            WHERE {quote_identifier(anchor_field)} IS NOT NULL
                        )
                        LIMIT 1
                    )
                """
                containment_cache[cache_key] = bool(connection.execute(sql).fetchone()[0])
            return containment_cache[cache_key]

        with sqlite3.connect(database_path) as connection:
            for row in rows:
                left_profile = uniqueness_profiles[
                    (db_id, row["left_table"].casefold(), row["left_field"].casefold())
                ]
                right_profile = uniqueness_profiles[
                    (db_id, row["right_table"].casefold(), row["right_field"].casefold())
                ]
                if (
                    left_profile["fully_unique_non_null"]
                    or right_profile["fully_unique_non_null"]
                ):
                    continue
                left_name = normalized_field_name(str(row["left_field"]))
                right_name = normalized_field_name(str(row["right_field"]))
                if not left_name or left_name != right_name:
                    continue
                for anchor_table, anchor_field in anchors_by_name.get(left_name, []):
                    if fully_contained(
                        connection,
                        str(row["left_table"]),
                        str(row["left_field"]),
                        anchor_table,
                        anchor_field,
                    ) and fully_contained(
                        connection,
                        str(row["right_table"]),
                        str(row["right_field"]),
                        anchor_table,
                        anchor_field,
                    ):
                        shared_anchors[str(row["pair_id"])] = {
                            "table": anchor_table,
                            "field": anchor_field,
                            "normalized_field_name": left_name,
                            "left_fully_contained": True,
                            "right_fully_contained": True,
                        }
                        break
    return shared_anchors


def load_value_profiles(
    samples: dict[str, Any], selected_databases: set[str], max_distinct: int
) -> dict[str, dict[str, list[str]]]:
    profiles: dict[str, dict[str, list[str]]] = defaultdict(dict)
    for db_id in sorted(selected_databases):
        database_path = Path(str(samples[db_id]["database_path"]))
        if not database_path.is_absolute():
            database_path = ROOT / database_path
        with sqlite3.connect(database_path) as connection:
            for table, table_data in samples[db_id]["tables"].items():
                lines: list[str] = []
                for column in table_data["columns"]:
                    field = str(column["name"])
                    quoted_field = quote_identifier(field)
                    quoted_table = quote_identifier(table)
                    non_null_count, distinct_count = connection.execute(
                        f"SELECT COUNT({quoted_field}), COUNT(DISTINCT {quoted_field}) "
                        f"FROM {quoted_table}"
                    ).fetchone()
                    if 0 < distinct_count <= max_distinct:
                        values = [
                            row[0]
                            for row in connection.execute(
                                f"SELECT DISTINCT {quoted_field} FROM {quoted_table} "
                                f"WHERE {quoted_field} IS NOT NULL "
                                f"ORDER BY CAST({quoted_field} AS TEXT)"
                            )
                        ]
                        lines.append(
                            f"  {table}.{field}: exact distinct values = "
                            f"{json.dumps(values, ensure_ascii=False)}"
                        )
                    elif "CHAR" in str(column["declared_type"]).upper() or "TEXT" in str(
                        column["declared_type"]
                    ).upper():
                        min_length, max_length = connection.execute(
                            f"SELECT MIN(LENGTH({quoted_field})), MAX(LENGTH({quoted_field})) "
                            f"FROM {quoted_table} WHERE {quoted_field} IS NOT NULL"
                        ).fetchone()
                        samples_for_field = [
                            row[0]
                            for row in connection.execute(
                                f"SELECT {quoted_field} FROM {quoted_table} "
                                f"WHERE {quoted_field} IS NOT NULL "
                                f"ORDER BY {quoted_field} LIMIT 3"
                            )
                        ]
                        lines.append(
                            f"  {table}.{field}: non-null={non_null_count}, "
                            f"distinct={distinct_count}, text length={min_length}..{max_length}, "
                            f"examples={json.dumps(samples_for_field, ensure_ascii=False)}"
                        )
                profiles[db_id][table.casefold()] = lines
    return profiles


def existing_join_pairs(sql: str, db_id: str, database: dict[str, Any]) -> set[str]:
    tree = sqlglot.parse_one(sql, read="sqlite")
    tables = {name.casefold(): name for name in database["tables"]}
    columns = {
        table: {
            column["name"].casefold(): column["name"]
            for column in data["columns"]
        }
        for table, data in database["tables"].items()
    }
    aliases: dict[str, str] = {}
    query_tables: set[str] = set()
    for table_expression in tree.find_all(exp.Table):
        table = tables.get(table_expression.name.casefold())
        if table:
            aliases[table.casefold()] = table
            aliases[table_expression.alias_or_name.casefold()] = table
            query_tables.add(table)

    def resolve(column: exp.Column) -> tuple[str, str] | None:
        if column.table:
            table = aliases.get(column.table.casefold())
            if table and column.name.casefold() in columns[table]:
                return table, columns[table][column.name.casefold()]
            return None
        matches = [
            (table, columns[table][column.name.casefold()])
            for table in query_tables
            if column.name.casefold() in columns[table]
        ]
        return matches[0] if len(matches) == 1 else None

    pairs: set[str] = set()
    for equality in tree.find_all(exp.EQ):
        left_expression = equality.left
        right_expression = equality.right
        while isinstance(left_expression, (exp.Paren, exp.Cast, exp.TryCast)):
            left_expression = left_expression.this
        while isinstance(right_expression, (exp.Paren, exp.Cast, exp.TryCast)):
            right_expression = right_expression.this
        if not isinstance(left_expression, exp.Column) or not isinstance(right_expression, exp.Column):
            continue
        left = resolve(left_expression)
        right = resolve(right_expression)
        if left and right and left[0].casefold() != right[0].casefold():
            pairs.add(canonical_pair_id(db_id, left[0], left[1], right[0], right[1]))
    return pairs


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--baseline", type=Path, default=ROOT / "experiments/frontier-baseline")
    parser.add_argument("--join-experiment", type=Path, default=ROOT / "experiments/join-confidence-l2-z-batch-01")
    parser.add_argument("--output", type=Path, default=ROOT / "experiments/join-confidence-repair-z1")
    parser.add_argument("--top-k", type=int, default=3)
    parser.add_argument("--z", type=float)
    parser.add_argument("--L", type=int)
    parser.add_argument(
        "--require-unique-side",
        action="store_true",
        help=(
            "Keep a join candidate only when at least one field has no duplicate "
            "non-null values in the complete database table."
        ),
    )
    parser.add_argument(
        "--allow-shared-unique-anchor",
        action="store_true",
        help=(
            "Also keep two non-unique fields when they have the same normalized name "
            "and both are fully contained in a same-named unique field elsewhere in "
            "the database."
        ),
    )
    parser.add_argument(
        "--experiment-label",
        default="FK-blind frontier baseline plus JoinConf join-only repair",
    )
    parser.add_argument(
        "--workflow-mode",
        choices=(
            "join_only_repair",
            "guided_regeneration",
            "grounded_join_repair",
            "grounded_anchor_expansion",
        ),
        default="join_only_repair",
    )
    parser.add_argument("--database-id", action="append")
    parser.add_argument("--include-value-profiles", action="store_true")
    parser.add_argument("--max-profile-distinct", type=int, default=50)
    parser.add_argument(
        "--max-anchor-fields",
        type=int,
        default=12,
        help="Maximum first-SQL fields used as anchors in grounded_anchor_expansion.",
    )
    parser.add_argument(
        "--table-relevance-root",
        type=Path,
        help="Optional completed table-relevance experiment used to rank anchor expansions.",
    )
    parser.add_argument(
        "--min-table-relevance",
        type=int,
        default=50,
        help="Minimum 0-100 relevance score for a destination table.",
    )
    args = parser.parse_args()
    if args.allow_shared_unique_anchor and not args.require_unique_side:
        parser.error("--allow-shared-unique-anchor requires --require-unique-side")

    join_metrics = json.loads((args.join_experiment / "results/metrics.json").read_text())
    selected_z = float(args.z if args.z is not None else join_metrics["selected_z"])
    selected_L = int(args.L if args.L is not None else join_metrics["L"])
    join_scores = read_jsonl(args.join_experiment / f"results/join-confidence-z{selected_z:g}.jsonl")
    candidate_signals = {
        row["pair_id"]: row
        for row in read_jsonl(args.join_experiment / "candidates/all-field-pair-scores.jsonl")
    }
    samples = json.loads((args.join_experiment / "prepared/sampled-tables.json").read_text())
    selected_databases = set(args.database_id or samples)
    join_scores = [row for row in join_scores if row["db_id"] in selected_databases]
    uniqueness_profiles = load_uniqueness_profiles(samples, join_scores)
    shared_unique_anchors = load_shared_unique_anchors(
        samples, join_scores, uniqueness_profiles
    )
    value_profiles = (
        load_value_profiles(samples, selected_databases, args.max_profile_distinct)
        if args.include_value_profiles
        else {}
    )
    table_relevance: dict[str, dict[str, dict[str, Any]]] = defaultdict(dict)
    if args.table_relevance_root:
        answers_root = args.table_relevance_root / "results/answers"
        for answer_path in answers_root.glob("*.json"):
            answer = json.loads(answer_path.read_text())
            question_id = answer_path.stem
            for table_score in answer.get("tables", []):
                table_relevance[question_id][str(table_score["table"]).casefold()] = {
                    "relevance": int(table_score["relevance"]),
                    "reason": str(table_score["reason"]),
                }
    by_table_pair: dict[tuple[str, str, str], list[dict[str, Any]]] = defaultdict(list)
    by_field: dict[tuple[str, str, str], list[dict[str, Any]]] = defaultdict(list)
    for row in join_scores:
        left_uniqueness = uniqueness_profiles[
            (row["db_id"], row["left_table"].casefold(), row["left_field"].casefold())
        ]
        right_uniqueness = uniqueness_profiles[
            (row["db_id"], row["right_table"].casefold(), row["right_field"].casefold())
        ]
        row = {**row, **{key: candidate_signals[row["pair_id"]][key] for key in (
            "retained_for_astra", "screening_score", "name_similarity", "value_containment", "key_likeness"
        )},
            "left_uniqueness": left_uniqueness,
            "right_uniqueness": right_uniqueness,
            "passes_unique_side_check": bool(
                left_uniqueness["fully_unique_non_null"]
                or right_uniqueness["fully_unique_non_null"]
            ),
            "shared_unique_anchor": shared_unique_anchors.get(str(row["pair_id"])),
        }
        row["passes_candidate_rule"] = bool(
            row["passes_unique_side_check"]
            or (args.allow_shared_unique_anchor and row["shared_unique_anchor"])
        )
        by_table_pair[(row["db_id"], row["left_table"].casefold(), row["right_table"].casefold())].append(row)
        by_field[(row["db_id"], row["left_table"].casefold(), row["left_field"].casefold())].append(row)
        by_field[(row["db_id"], row["right_table"].casefold(), row["right_field"].casefold())].append(row)
    for rows in by_table_pair.values():
        rows.sort(key=lambda row: (-row["join_confidence"], row["pair_id"]))
        for rank, row in enumerate(rows, 1):
            row["rank_within_table_pair"] = rank
    for rows in by_field.values():
        rows.sort(key=lambda row: (-row["join_confidence"], row["pair_id"]))

    baseline_manifest = read_jsonl(args.baseline / "prompt-manifest.jsonl")
    gold = read_jsonl(args.baseline / "evaluator/gold.jsonl")
    if args.database_id:
        baseline_manifest = [
            item for item in baseline_manifest if item["db_id"] in selected_databases
        ]
        selected_question_ids = {str(item["question_id"]) for item in baseline_manifest}
        gold = [item for item in gold if str(item["question_id"]) in selected_question_ids]
    for directory in (
        args.output / "prompts",
        args.output / "sterile",
        args.output / "evaluator",
        args.output / "results/answers",
        args.output / "results/status",
        args.output / "results/raw",
        args.output / "receipts",
    ):
        directory.mkdir(parents=True, exist_ok=True)
    (args.output / "evaluator/gold.jsonl").write_text(
        "".join(json.dumps(row) + "\n" for row in gold), encoding="utf-8"
    )

    output_manifest: list[dict[str, Any]] = []
    repaired = 0
    no_op = 0
    parse_failures = 0
    for item in baseline_manifest:
        question_id = str(item["question_id"])
        db_id = str(item["db_id"])
        baseline_answer_path = args.baseline / "results/answers" / f"{question_id}.json"
        original_sql = json.loads(baseline_answer_path.read_text())["sql"]
        try:
            tables = physical_tables(original_sql, set(samples[db_id]["tables"]))
            anchor_fields = referenced_physical_fields(original_sql, samples[db_id])
            current_join_ids = existing_join_pairs(original_sql, db_id, samples[db_id])
        except Exception:
            tables = []
            anchor_fields = []
            current_join_ids = set()
            parse_failures += 1

        candidate_groups: list[dict[str, Any]] = []
        if args.workflow_mode == "grounded_anchor_expansion":
            for anchor_table, anchor_field in anchor_fields[: args.max_anchor_fields]:
                rows = by_field.get(
                    (db_id, anchor_table.casefold(), anchor_field.casefold()), []
                )
                eligible = [
                    row
                    for row in rows
                    if row["join_confidence"] > 0
                    and (not args.require_unique_side or row["passes_candidate_rule"])
                ]
                expanded: list[dict[str, Any]] = []
                for eligible_rank, row in enumerate(eligible, 1):
                    if (
                        row["left_table"].casefold() == anchor_table.casefold()
                        and row["left_field"].casefold() == anchor_field.casefold()
                    ):
                        other_table = str(row["right_table"])
                        other_field = str(row["right_field"])
                    else:
                        other_table = str(row["left_table"])
                        other_field = str(row["left_field"])
                    relevance_record = table_relevance.get(question_id, {}).get(
                        other_table.casefold()
                    )
                    relevance_score = (
                        int(relevance_record["relevance"])
                        if relevance_record is not None
                        else None
                    )
                    expanded.append(
                        {
                            **row,
                            "rank_within_anchor": eligible_rank,
                            "anchor_table": anchor_table,
                            "anchor_field": anchor_field,
                            "other_table": other_table,
                            "other_field": other_field,
                            "introduces_new_table": other_table.casefold()
                            not in {table.casefold() for table in tables},
                            "table_relevance": relevance_score,
                            "table_relevance_reason": (
                                relevance_record["reason"]
                                if relevance_record is not None
                                else None
                            ),
                            "combined_priority": (
                                float(row["join_confidence"])
                                * relevance_score
                                / 100.0
                                if relevance_score is not None
                                else None
                            ),
                        }
                    )
                if args.table_relevance_root:
                    expanded = [
                        row
                        for row in expanded
                        if not row["introduces_new_table"]
                        or (
                            row["table_relevance"] is not None
                            and row["table_relevance"] >= args.min_table_relevance
                        )
                    ]
                    expanded.sort(
                        key=lambda row: (
                            -(row["combined_priority"] or 0.0),
                            -row["join_confidence"],
                            row["pair_id"],
                        )
                    )
                new_table_candidates = [
                    row for row in expanded if row["introduces_new_table"]
                ]
                selected = (new_table_candidates or expanded)[: args.top_k]
                if selected:
                    candidate_groups.append(
                        {
                            "group_type": "anchor_expansion",
                            "anchor": [anchor_table, anchor_field],
                            "candidate_count": len(rows),
                            "eligible_candidate_count": len(eligible),
                            "candidates": selected,
                        }
                    )
        else:
            for left_index, left_table in enumerate(tables):
                for right_table in tables[left_index + 1 :]:
                    key = (db_id, left_table.casefold(), right_table.casefold())
                    if key not in by_table_pair:
                        key = (db_id, right_table.casefold(), left_table.casefold())
                    rows = by_table_pair.get(key, [])
                    eligible = [
                        row
                        for row in rows
                        if not args.require_unique_side or row["passes_candidate_rule"]
                    ]
                    for eligible_rank, row in enumerate(eligible, 1):
                        row["rank_within_eligible_table_pair"] = eligible_rank
                    retained = [row for row in eligible if row["retained_for_astra"]]
                    selected = list((retained or eligible)[: args.top_k])
                    selected_ids = {row["pair_id"] for row in selected}
                    if args.workflow_mode in ("join_only_repair", "grounded_join_repair"):
                        selected.extend(
                            row
                            for row in eligible
                            if row["pair_id"] in current_join_ids
                            and row["pair_id"] not in selected_ids
                        )
                    selected.sort(key=lambda row: row["rank_within_eligible_table_pair"])
                    if selected:
                        candidate_groups.append(
                            {
                                "group_type": "table_pair",
                                "tables": [left_table, right_table],
                                "candidate_count": len(rows),
                                "eligible_candidate_count": len(eligible),
                                "candidates": selected,
                            }
                        )

        prompt_path = args.output / "prompts" / f"{question_id}.txt"
        sterile = args.output / "sterile" / question_id
        sterile.mkdir(exist_ok=True)
        answer_path = args.output / "results/answers" / f"{question_id}.json"
        status_path = args.output / "results/status" / f"{question_id}.json"
        if candidate_groups or (
            args.workflow_mode == "grounded_anchor_expansion" and anchor_fields
        ):
            lines = []
            for group in candidate_groups:
                if group.get("group_type") == "anchor_expansion":
                    lines.append(
                        f"Anchor field {group['anchor'][0]}.{group['anchor'][1]} "
                        f"({group['candidate_count']} cross-table field pairs; "
                        f"{group['eligible_candidate_count']} eligible):"
                    )
                    for candidate in group["candidates"]:
                        new_marker = " NEW TABLE" if candidate["introduces_new_table"] else ""
                        relevance_text = (
                            f"; table_relevance={candidate['table_relevance']}/100"
                            f"; priority={candidate['combined_priority']:.10f}"
                            if candidate.get("table_relevance") is not None
                            else ""
                        )
                        lines.append(
                            f"  anchor rank {candidate['rank_within_anchor']}/"
                            f"{group['eligible_candidate_count']}{new_marker}: "
                            f"{candidate['anchor_table']}.{candidate['anchor_field']} = "
                            f"{candidate['other_table']}.{candidate['other_field']} "
                            f"[JoinConf={candidate['join_confidence']:.10f}; "
                            f"screen={candidate['screening_score']:.4f}; "
                            f"unique=({candidate['left_uniqueness']['fully_unique_non_null']}, "
                            f"{candidate['right_uniqueness']['fully_unique_non_null']}); "
                            f"shared_anchor="
                            f"{candidate['shared_unique_anchor']['table'] + '.' + candidate['shared_unique_anchor']['field'] if candidate['shared_unique_anchor'] else 'none'}"
                            f"{relevance_text}]"
                        )
                        if candidate.get("table_relevance_reason"):
                            lines.append(
                                f"    relevance reason: {candidate['table_relevance_reason']}"
                            )
                else:
                    lines.append(
                        f"Table pair {group['tables'][0]} ↔ {group['tables'][1]} "
                        f"({group['candidate_count']} possible column pairs; "
                        f"{group['eligible_candidate_count']} pass the unique-side check):"
                    )
                    for candidate in group["candidates"]:
                        current_marker = (
                            " CURRENTLY USED"
                            if args.workflow_mode in ("join_only_repair", "grounded_join_repair")
                            and candidate["pair_id"] in current_join_ids
                            else ""
                        )
                        lines.append(
                            f"  eligible rank {candidate['rank_within_eligible_table_pair']}/"
                            f"{group['eligible_candidate_count']} "
                            f"(original rank {candidate['rank_within_table_pair']}/"
                            f"{group['candidate_count']})"
                            f"{current_marker}: {candidate['left_table']}.{candidate['left_field']} = "
                            f"{candidate['right_table']}.{candidate['right_field']} "
                            f"[JoinConf={candidate['join_confidence']:.10f}; "
                            f"screen={candidate['screening_score']:.4f}; "
                            f"unique=({candidate['left_uniqueness']['fully_unique_non_null']}, "
                            f"{candidate['right_uniqueness']['fully_unique_non_null']}); "
                            f"shared_anchor="
                            f"{candidate['shared_unique_anchor']['table'] + '.' + candidate['shared_unique_anchor']['field'] if candidate['shared_unique_anchor'] else 'none'}]"
                        )
            base_prompt = Path(str(item["prompt_path"])).read_text(encoding="utf-8")
            if args.workflow_mode == "grounded_anchor_expansion":
                profile_fields = {
                    (table.casefold(), field.casefold())
                    for table, field in anchor_fields
                }
                candidate_profile_tables: set[str] = set()
                for group in candidate_groups:
                    for candidate in group["candidates"]:
                        profile_fields.add(
                            (candidate["left_table"].casefold(), candidate["left_field"].casefold())
                        )
                        profile_fields.add(
                            (candidate["right_table"].casefold(), candidate["right_field"].casefold())
                        )
                        if candidate["introduces_new_table"]:
                            candidate_profile_tables.add(candidate["other_table"].casefold())
                value_lines = []
                for table, table_lines in value_profiles.get(db_id, {}).items():
                    for line in table_lines:
                        if table.casefold() in candidate_profile_tables:
                            value_lines.append(line)
                            continue
                        prefix = line.strip().split(":", 1)[0]
                        if "." not in prefix:
                            continue
                        line_table, line_field = prefix.split(".", 1)
                        if (line_table.casefold(), line_field.casefold()) in profile_fields:
                            value_lines.append(line)
            else:
                value_lines = [
                    line
                    for table in tables
                    for line in value_profiles.get(db_id, {}).get(table.casefold(), [])
                ]
            value_section = (
                "\nVerified stored-value profiles from the complete database:\n"
                + "\n".join(value_lines)
                + "\n"
                if value_lines
                else ""
            )
            if args.workflow_mode == "join_only_repair":
                prompt = (
                    base_prompt
                    + "\nOriginal frontier-model SQL:\n```sql\n"
                    + original_sql
                    + "\n```\n\nInferred join evidence:\n"
                    + "\n".join(lines)
                    + "\n\nReview only whether the JOIN conditions in the original SQL use the correct "
                    "column relationships. These candidates are uncertain evidence, not declared "
                    "foreign keys. Preserve the original SELECT, filters, grouping, ordering, limits, "
                    "and table choices unless a join correction strictly requires a corresponding "
                    "qualification change. If no candidate provides concrete evidence of an error, "
                    "return the original SQL unchanged. Return only the required JSON object.\n"
                )
                mode = "model_join_review"
            elif args.workflow_mode == "grounded_join_repair":
                prompt = (
                    base_prompt
                    + "\nOriginal frontier-model SQL:\n```sql\n"
                    + original_sql
                    + "\n```\n\nInferred join evidence:\n"
                    + "\n".join(lines)
                    + value_section
                    + "\nReview the original SQL conservatively. Correct a JOIN relationship, "
                    "JOIN type, or stored literal only when the supplied join evidence or verified "
                    "value profile proves the original choice is inconsistent with the database. "
                    "Preserve every other SELECT expression, filter, grouping, ordering, limit, "
                    "and table choice. Exact stored values are case-sensitive. If the evidence does "
                    "not prove a correction, return the original SQL unchanged. Return only the "
                    "required JSON object.\n"
                )
                mode = "model_grounded_join_review"
            elif args.workflow_mode == "grounded_anchor_expansion":
                prompt = (
                    base_prompt
                    + "\nOriginal frontier-model SQL:\n```sql\n"
                    + original_sql
                    + "\n```\n\nAnchor-field join expansion evidence:\n"
                    + "\n".join(lines)
                    + value_section
                    + "\nReview the original SQL using two independent tests for every proposed "
                    "connection: the JoinConf evidence must make the field relationship structurally "
                    "credible, and the destination table must be relevant to answering the user’s "
                    "question. Determine relevance from the question, evidence, and the destination "
                    "table’s columns in the schema. A table that directly stores a requested measure, "
                    "time grain, entity, or attribute is more relevant than a table that only provides "
                    "a proxy for that concept. JoinConf alone does not establish question relevance. "
                    "If the first attempt uses a proxy table while a structurally credible candidate "
                    "directly stores the requested concept, replace that path. Do not add a table "
                    "merely because it is related to the question or provides a second way to enforce "
                    "a condition already represented by the original tables. A new table must supply "
                    "a question-named measure, time grain, entity, or attribute that the original "
                    "physical tables cannot directly supply. You may add a "
                    "previously unused table only when both tests pass and the added relationship "
                    "supplies information missing from the first attempt. You may also correct a stored "
                    "literal when the verified value profile proves the original assumption wrong. "
                    "Treat an original path as contradicted when its verified stored values cannot "
                    "contain the requested date, category, or other constraint and a relevant candidate "
                    "table directly represents that constraint. Never return the original SQL unchanged "
                    "when a complete verified value profile proves one of its filters can match no rows; "
                    "repair that path with a structurally credible, relevant candidate when one is supplied. "
                    "Preserve all other correct query logic. If the evidence does not prove a useful "
                    "correction, return the original SQL unchanged. Return only the required JSON object.\n"
                )
                mode = "model_grounded_anchor_expansion"
            else:
                prompt = (
                    base_prompt
                    + "\nInferred join evidence for the tables selected by the first planning pass:\n"
                    + "\n".join(lines)
                    + "\n\nGenerate the best SQL query from scratch. Use the ranked candidates as "
                    "uncertain evidence when choosing relationships between tables; they are not "
                    "declared foreign keys and may be wrong. Resolve the question, evidence, schema, "
                    "and join evidence together. Return only the required JSON object.\n"
                )
                mode = "model_joinconf_regeneration"
            prompt_path.write_text(prompt, encoding="utf-8")
            repaired += 1
        else:
            prompt_path.write_text(
                "No model call: no eligible join evidence was found.\n", encoding="utf-8"
            )
            answer_path.write_text(json.dumps({"sql": original_sql}, indent=2) + "\n")
            status_path.write_text(
                json.dumps(
                    {
                        "question_id": question_id,
                        "status": "completed",
                        "attempts": 0,
                        "latency_seconds": 0.0,
                        "answer_path": str(answer_path),
                        "mode": "baseline_no_op",
                    },
                    indent=2,
                )
                + "\n"
            )
            no_op += 1
            mode = "baseline_no_op"

        receipt = {
            "question_id": question_id,
            "db_id": db_id,
            "selected_z": selected_z,
            "L": selected_L,
            "baseline_sql": original_sql,
            "physical_tables": tables,
            "anchor_fields": [list(field) for field in anchor_fields],
            "candidate_groups": candidate_groups,
            "current_join_pair_ids": sorted(current_join_ids),
            "require_unique_side": args.require_unique_side,
            "allow_shared_unique_anchor": args.allow_shared_unique_anchor,
            "mode": mode,
        }
        receipt_path = args.output / "receipts" / f"{question_id}.json"
        receipt_path.write_text(json.dumps(receipt, indent=2) + "\n")
        output_manifest.append(
            {
                **item,
                "prompt_path": str(prompt_path),
                "sterile_directory": str(sterile),
                "prompt_sha256": sha256_text(prompt_path.read_text()),
                "baseline_answer_path": str(baseline_answer_path),
                "join_receipt_path": str(receipt_path),
                "mode": mode,
            }
        )

    (args.output / "prompt-manifest.jsonl").write_text(
        "".join(json.dumps(row) + "\n" for row in output_manifest), encoding="utf-8"
    )
    config = {
        "experiment": args.experiment_label,
        "examples": len(output_manifest),
        "model": "gpt-6-astra",
        "reasoning_effort": "medium",
        "selected_z": selected_z,
        "L": selected_L,
        (
            "top_k_per_anchor_field"
            if args.workflow_mode == "grounded_anchor_expansion"
            else "top_k_per_baseline_table_pair"
        ): args.top_k,
        "max_anchor_fields": args.max_anchor_fields,
        "table_relevance_root": (
            str(args.table_relevance_root) if args.table_relevance_root else None
        ),
        "min_table_relevance": args.min_table_relevance,
        "require_unique_side": args.require_unique_side,
        "allow_shared_unique_anchor": args.allow_shared_unique_anchor,
        "database_ids": sorted(selected_databases),
        "include_value_profiles": args.include_value_profiles,
        "max_profile_distinct": args.max_profile_distinct,
        "unique_side_rule": (
            "At least one field has distinct_count == non_null_count > 0 in the complete table"
            if args.require_unique_side
            else "disabled"
        ),
        "all_scored_field_pairs": len(join_scores),
        "field_pairs_passing_unique_side_check": sum(
            row["passes_unique_side_check"]
            for rows in by_table_pair.values()
            for row in rows
        ),
        "field_pairs_passing_shared_unique_anchor_check": sum(
            bool(row["shared_unique_anchor"])
            for rows in by_table_pair.values()
            for row in rows
        ),
        "field_pairs_passing_candidate_rule": sum(
            row["passes_candidate_rule"]
            for rows in by_table_pair.values()
            for row in rows
        ),
        "model_join_reviews": repaired,
        "baseline_no_ops": no_op,
        "baseline_sql_parse_failures": parse_failures,
        "workflow_mode": args.workflow_mode,
        "guardrail": (
            "JoinConf can change join conditions only; preserve other query logic"
            if args.workflow_mode == "join_only_repair"
            else (
                "Correct only proven join, join-type, or stored-literal errors; preserve all other baseline logic"
                if args.workflow_mode == "grounded_join_repair"
                else (
                    "Expand from first-SQL fields only when JoinConf and question relevance both support a new table"
                    if args.workflow_mode == "grounded_anchor_expansion"
                    else "regenerate from question, schema, evidence, and JoinConf candidates without exposing baseline SQL"
                )
            )
        ),
    }
    (args.output / "config.json").write_text(json.dumps(config, indent=2) + "\n")
    print(json.dumps(config, indent=2))


if __name__ == "__main__":
    main()
