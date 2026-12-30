#!/usr/bin/env python3
"""Freeze labels, all cross-table field pairs, and sampled records for L=2."""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import sqlite3
from collections import Counter
from pathlib import Path
from typing import Any, Iterable

import sqlglot
from sqlglot import expressions as exp


ROOT = Path(__file__).resolve().parents[1]


def quote_identifier(value: str) -> str:
    return '"' + value.replace('"', '""') + '"'


def json_safe(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, bytes):
        return {"encoding": "hex", "value": value.hex()}
    return str(value)


def write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def write_jsonl(path: Path, values: Iterable[dict[str, Any]]) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    count = 0
    with path.open("w", encoding="utf-8") as handle:
        for value in values:
            handle.write(json.dumps(value, ensure_ascii=False, sort_keys=True) + "\n")
            count += 1
    return count


def database_paths(database_root: Path) -> dict[str, Path]:
    paths: dict[str, Path] = {}
    for path in sorted(set(database_root.rglob("*.sqlite")) | set(database_root.rglob("*.db"))):
        db_id = path.parent.name
        if db_id in paths:
            raise ValueError(f"Multiple database files for {db_id}")
        paths[db_id] = path
    return paths


def read_schema(path: Path) -> dict[str, list[dict[str, Any]]]:
    connection = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    tables = [
        row[0]
        for row in connection.execute(
            "SELECT name FROM sqlite_schema WHERE type='table' "
            "AND name NOT LIKE 'sqlite_%' ORDER BY name"
        )
    ]
    schema: dict[str, list[dict[str, Any]]] = {}
    for table in tables:
        schema[table] = [
            {
                "name": row[1],
                "declared_type": row[2] or None,
                "not_null": bool(row[3]),
                "primary_key_position": int(row[5]),
            }
            for row in connection.execute(f"PRAGMA table_info({quote_identifier(table)})")
        ]
    connection.close()
    return schema


def canonical_field_pair(
    db_id: str,
    left_table: str,
    left_field: str,
    right_table: str,
    right_field: str,
) -> tuple[str, str, str, str, str]:
    left = (left_table.casefold(), left_field.casefold())
    right = (right_table.casefold(), right_field.casefold())
    if right < left:
        left, right = right, left
    return (db_id, left[0], left[1], right[0], right[1])


def pair_id(pair: tuple[str, str, str, str, str]) -> str:
    return f"{pair[0]}::{pair[1]}.{pair[2]}::{pair[3]}.{pair[4]}"


def _column_from_expression(expression: exp.Expression) -> exp.Column | None:
    while isinstance(expression, (exp.Paren, exp.Cast, exp.TryCast)):
        expression = expression.this
    return expression if isinstance(expression, exp.Column) else None


def parse_gold_joins(
    db_id: str,
    sql: str,
    schema: dict[str, list[dict[str, Any]]],
) -> tuple[list[tuple[str, str, str, str, str]], list[str]]:
    tree = sqlglot.parse_one(sql, read="sqlite")
    actual_tables = {table.casefold(): table for table in schema}
    actual_columns = {
        table: {column["name"].casefold(): column["name"] for column in columns}
        for table, columns in schema.items()
    }
    aliases: dict[str, str] = {}
    query_tables: set[str] = set()
    for table_expression in tree.find_all(exp.Table):
        table = actual_tables.get(table_expression.name.casefold())
        if table is None:
            continue
        query_tables.add(table)
        aliases[table.casefold()] = table
        aliases[table_expression.alias_or_name.casefold()] = table

    unresolved: list[str] = []

    def resolve(column: exp.Column) -> tuple[str, str] | None:
        requested_field = column.name.casefold()
        if column.table:
            table = aliases.get(column.table.casefold())
            if table is None:
                unresolved.append(column.sql(dialect="sqlite"))
                return None
            field = actual_columns[table].get(requested_field)
            if field is None:
                unresolved.append(column.sql(dialect="sqlite"))
                return None
            return table, field
        matches = [
            (table, columns[requested_field])
            for table, columns in actual_columns.items()
            if table in query_tables and requested_field in columns
        ]
        if len(matches) == 1:
            return matches[0]
        unresolved.append(column.sql(dialect="sqlite"))
        return None

    pairs: set[tuple[str, str, str, str, str]] = set()
    for equality in tree.find_all(exp.EQ):
        left_column = _column_from_expression(equality.left)
        right_column = _column_from_expression(equality.right)
        if left_column is None or right_column is None:
            continue
        left = resolve(left_column)
        right = resolve(right_column)
        if left is None or right is None or left[0].casefold() == right[0].casefold():
            continue
        pairs.add(canonical_field_pair(db_id, left[0], left[1], right[0], right[1]))
    return sorted(pairs), sorted(set(unresolved))


def freeze_question_split(
    examples: list[dict[str, Any]],
    *,
    seed: int,
    development_size: int,
    validation_size: int,
) -> dict[str, list[dict[str, Any]]]:
    shuffled = list(examples)
    random.Random(seed).shuffle(shuffled)
    development = shuffled[:development_size]
    development_pairs = {
        pair for example in development for pair in example["gold_join_pair_ids"]
    }
    validation: list[dict[str, Any]] = []
    for example in shuffled[development_size:]:
        if development_pairs.isdisjoint(example["gold_join_pair_ids"]):
            validation.append(example)
            if len(validation) == validation_size:
                break
    if len(validation) != validation_size:
        raise RuntimeError("Could not construct a leakage-free validation split")
    selected_ids = {example["question_id"] for example in development + validation}
    held_out = [example for example in examples if example["question_id"] not in selected_ids]
    return {
        "development": development,
        "validation": validation,
        "held_out": held_out,
    }


def deterministic_table_seed(seed: int, db_id: str, table: str) -> int:
    material = f"{seed}:{db_id}:{table}".encode("utf-8")
    return int.from_bytes(hashlib.sha256(material).digest()[:8], "big")


def sample_table_rows(
    connection: sqlite3.Connection,
    table: str,
    columns: list[dict[str, Any]],
    *,
    sample_size: int,
    seed: int,
) -> tuple[int, list[dict[str, Any]]]:
    rng = random.Random(seed)
    selected: list[tuple[int, tuple[Any, ...]]] = []
    total = 0
    query = f"SELECT * FROM {quote_identifier(table)}"
    for index, row in enumerate(connection.execute(query)):
        total = index + 1
        if index < sample_size:
            selected.append((index, row))
        else:
            replacement = rng.randint(0, index)
            if replacement < sample_size:
                selected[replacement] = (index, row)
    selected.sort(key=lambda item: item[0])
    names = [column["name"] for column in columns]
    return total, [
        {
            "source_row_offset": index,
            "values": {name: json_safe(value) for name, value in zip(names, row)},
        }
        for index, row in selected
    ]


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--config",
        type=Path,
        default=ROOT / "configs/join-confidence-l2-z-batch-01.json",
    )
    parser.add_argument(
        "--dataset",
        type=Path,
        default=ROOT / "data/join-confidence/mini_dev_explicit_join_388.jsonl",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=ROOT / "experiments/join-confidence-l2-z-batch-01/prepared",
    )
    args = parser.parse_args()

    config = json.loads(args.config.read_text(encoding="utf-8"))
    seed = int(config["random_seed"])
    database_root = ROOT / config["database_scope"]["root"]
    paths = database_paths(database_root)
    schemas = {db_id: read_schema(path) for db_id, path in paths.items()}

    examples: list[dict[str, Any]] = []
    eligible_examples: list[dict[str, Any]] = []
    parse_diagnostics: list[dict[str, Any]] = []
    with args.dataset.open(encoding="utf-8") as handle:
        for line in handle:
            source = json.loads(line)
            pairs, unresolved = parse_gold_joins(
                source["db_id"], source["SQL"], schemas[source["db_id"]]
            )
            normalized = {
                "question_id": int(source["question_id"]),
                "db_id": source["db_id"],
                "difficulty": source.get("difficulty"),
                "gold_join_pair_ids": [pair_id(pair) for pair in pairs],
            }
            examples.append(normalized)
            if pairs:
                eligible_examples.append(normalized)
            if unresolved or not pairs:
                parse_diagnostics.append(
                    {
                        "question_id": source["question_id"],
                        "unresolved_columns": unresolved,
                        "has_resolvable_field_pair_join": bool(pairs),
                    }
                )

    split_config = config["question_split"]
    split = freeze_question_split(
        eligible_examples,
        seed=seed,
        development_size=int(split_config["development"]),
        validation_size=int(split_config["validation"]),
    )
    selected_ids = {
        example["question_id"]
        for name in ("development", "validation")
        for example in split[name]
    }
    split["held_out"] = [
        example for example in examples if example["question_id"] not in selected_ids
    ]
    positive_ids = {
        name: {
            pair
            for example in split[name]
            for pair in example["gold_join_pair_ids"]
        }
        for name in ("development", "validation")
    }

    field_pairs: list[dict[str, Any]] = []
    per_database_counts: Counter[str] = Counter()
    for db_id, schema in schemas.items():
        tables = sorted(schema, key=str.casefold)
        for left_index, left_table in enumerate(tables):
            for right_table in tables[left_index + 1 :]:
                for left_field in schema[left_table]:
                    for right_field in schema[right_table]:
                        canonical = canonical_field_pair(
                            db_id,
                            left_table,
                            left_field["name"],
                            right_table,
                            right_field["name"],
                        )
                        identifier = pair_id(canonical)
                        field_pairs.append(
                            {
                                "pair_id": identifier,
                                "db_id": db_id,
                                "left_table": left_table,
                                "left_field": left_field["name"],
                                "left_declared_type": left_field["declared_type"],
                                "right_table": right_table,
                                "right_field": right_field["name"],
                                "right_declared_type": right_field["declared_type"],
                                "development_gold": identifier in positive_ids["development"],
                                "validation_gold": identifier in positive_ids["validation"],
                            }
                        )
                        per_database_counts[db_id] += 1

    sample_size = int(config["monte_carlo"]["rows_per_table"])
    sampled_databases: dict[str, Any] = {}
    for db_id, path in paths.items():
        connection = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        table_samples: dict[str, Any] = {}
        for table, columns in schemas[db_id].items():
            row_count, records = sample_table_rows(
                connection,
                table,
                columns,
                sample_size=sample_size,
                seed=deterministic_table_seed(seed, db_id, table),
            )
            table_samples[table] = {
                "row_count": row_count,
                "columns": columns,
                "sampled_record_count": len(records),
                "records": records,
            }
        connection.close()
        sampled_databases[db_id] = {
            "database_path": str(path.relative_to(ROOT)),
            "tables": table_samples,
        }

    args.output.mkdir(parents=True, exist_ok=True)
    write_json(
        args.output / "question-split.json",
        {
            "experiment_id": config["experiment_id"],
            "seed": seed,
            "development": split["development"],
            "validation": split["validation"],
            "held_out_question_ids": [item["question_id"] for item in split["held_out"]],
        },
    )
    write_json(
        args.output / "all-question-gold-joins.json",
        {
            "purpose": "in-sample hyperparameter optimization; not held-out evaluation",
            "questions": examples,
            "eligible_question_count": len(eligible_examples),
        },
    )
    write_json(args.output / "gold-parse-diagnostics.json", parse_diagnostics)
    field_pair_count = write_jsonl(args.output / "field-pairs.jsonl", field_pairs)
    write_json(args.output / "sampled-tables.json", sampled_databases)
    write_json(
        args.output / "preparation-summary.json",
        {
            "experiment_id": config["experiment_id"],
            "dataset_questions": len(examples),
            "field_pair_label_eligible_questions": len(eligible_examples),
            "split_counts": {name: len(items) for name, items in split.items()},
            "gold_join_pair_counts": {name: len(values) for name, values in positive_ids.items()},
            "gold_parse_diagnostics": len(parse_diagnostics),
            "database_count": len(paths),
            "cross_table_field_pair_count": field_pair_count,
            "field_pairs_by_database": dict(sorted(per_database_counts.items())),
            "rows_per_table_cap": sample_size,
            "z_count": len(config["z_values"]),
            "L": config["L"],
        },
    )
    print(json.dumps(json.loads((args.output / "preparation-summary.json").read_text()), indent=2))


if __name__ == "__main__":
    main()
