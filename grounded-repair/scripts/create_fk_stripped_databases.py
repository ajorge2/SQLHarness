#!/usr/bin/env python3
"""Create verified SQLite copies with foreign-key declarations removed."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import sqlite3
from pathlib import Path


IDENTIFIER = r'(?:`(?:``|[^`])+`|"(?:""|[^"])+"|\[[^\]]+\]|[A-Za-z_][A-Za-z0-9_$]*)'
REFERENCE = re.compile(
    rf"\breferences\s+{IDENTIFIER}"
    r"(?:\s*\([^)]*\))?"
    r"(?:"
    r"\s+on\s+(?:delete|update)\s+(?:cascade|restrict|set\s+null|set\s+default|no\s+action)"
    r"|\s+match\s+[A-Za-z_][A-Za-z0-9_$]*"
    r"|\s+(?:not\s+)?deferrable"
    r"|\s+initially\s+(?:deferred|immediate)"
    r")*",
    flags=re.IGNORECASE | re.DOTALL,
)
TABLE_FOREIGN_KEY = re.compile(r"\bforeign\s+key\s*\(", flags=re.IGNORECASE)


def quote_identifier(value: str) -> str:
    return '"' + value.replace('"', '""') + '"'


def split_top_level_items(body: str) -> list[str]:
    items: list[str] = []
    start = 0
    depth = 0
    quote: str | None = None
    line_comment = False
    block_comment = False
    index = 0

    while index < len(body):
        char = body[index]
        following = body[index + 1] if index + 1 < len(body) else ""

        if line_comment:
            if char == "\n":
                line_comment = False
            index += 1
            continue

        if block_comment:
            if char == "*" and following == "/":
                block_comment = False
                index += 2
            else:
                index += 1
            continue

        if quote:
            if quote == "[":
                if char == "]":
                    quote = None
                index += 1
                continue
            if char == quote:
                if following == quote:
                    index += 2
                    continue
                quote = None
            index += 1
            continue

        if char == "-" and following == "-":
            line_comment = True
            index += 2
            continue
        if char == "/" and following == "*":
            block_comment = True
            index += 2
            continue
        if char in {'"', "'", "`", "["}:
            quote = char
            index += 1
            continue
        if char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
        elif char == "," and depth == 0:
            items.append(body[start:index])
            start = index + 1
        index += 1

    items.append(body[start:])
    return items


def strip_foreign_keys(create_sql: str) -> str:
    open_paren = create_sql.find("(")
    close_paren = create_sql.rfind(")")
    if open_paren < 0 or close_paren <= open_paren:
        raise ValueError(f"Cannot locate CREATE TABLE body: {create_sql}")

    prefix = create_sql[: open_paren + 1]
    body = create_sql[open_paren + 1 : close_paren]
    suffix = create_sql[close_paren:]
    retained: list[str] = []

    for item in split_top_level_items(body):
        if TABLE_FOREIGN_KEY.search(item):
            continue
        cleaned = REFERENCE.sub("", item).rstrip()
        if cleaned.strip():
            retained.append(cleaned)

    transformed = prefix + ",".join(retained) + suffix
    if TABLE_FOREIGN_KEY.search(transformed) or REFERENCE.search(transformed):
        raise ValueError(f"Foreign-key syntax remained after transformation: {transformed}")
    return transformed


def table_names(connection: sqlite3.Connection) -> list[str]:
    return [
        row[0]
        for row in connection.execute(
            "SELECT name FROM sqlite_schema "
            "WHERE type = 'table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
        )
    ]


def foreign_key_count(connection: sqlite3.Connection, tables: list[str]) -> int:
    return sum(
        len(connection.execute(f"PRAGMA foreign_key_list({quote_identifier(table)})").fetchall())
        for table in tables
    )


def object_counts(connection: sqlite3.Connection) -> dict[str, int]:
    return {
        kind: connection.execute(
            "SELECT COUNT(*) FROM sqlite_schema WHERE type = ?", (kind,)
        ).fetchone()[0]
        for kind in ("table", "index", "view", "trigger")
    }


def row_counts(connection: sqlite3.Connection, tables: list[str]) -> dict[str, int]:
    return {
        table: connection.execute(
            f"SELECT COUNT(*) FROM {quote_identifier(table)}"
        ).fetchone()[0]
        for table in tables
    }


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def create_copy(source: Path, destination: Path) -> dict[str, object]:
    source_connection = sqlite3.connect(f"file:{source}?mode=ro", uri=True)
    tables = table_names(source_connection)
    source_foreign_keys = foreign_key_count(source_connection, tables)
    source_objects = object_counts(source_connection)
    source_rows = row_counts(source_connection, tables)
    source_connection.close()

    destination.parent.mkdir(parents=True, exist_ok=True)
    for suffix in ("-wal", "-shm"):
        Path(str(destination) + suffix).unlink(missing_ok=True)
    shutil.copy2(source, destination)

    connection = sqlite3.connect(destination)
    connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    connection.execute("PRAGMA journal_mode = DELETE")
    definitions = connection.execute(
        "SELECT name, sql FROM sqlite_schema "
        "WHERE type = 'table' AND name NOT LIKE 'sqlite_%' AND sql IS NOT NULL"
    ).fetchall()
    changed_tables: list[str] = []

    connection.execute("PRAGMA writable_schema = ON")
    connection.execute("BEGIN IMMEDIATE")
    for table_name, create_sql in definitions:
        if not connection.execute(
            f"PRAGMA foreign_key_list({quote_identifier(table_name)})"
        ).fetchall():
            continue
        stripped_sql = strip_foreign_keys(create_sql)
        connection.execute(
            "UPDATE sqlite_schema SET sql = ? WHERE type = 'table' AND name = ?",
            (stripped_sql, table_name),
        )
        changed_tables.append(table_name)
    schema_version = connection.execute("PRAGMA schema_version").fetchone()[0]
    connection.execute(f"PRAGMA schema_version = {schema_version + 1}")
    connection.commit()
    connection.execute("PRAGMA writable_schema = OFF")
    connection.close()
    for suffix in ("-wal", "-shm"):
        Path(str(destination) + suffix).unlink(missing_ok=True)

    verification = sqlite3.connect(f"file:{destination}?mode=ro", uri=True)
    destination_tables = table_names(verification)
    remaining_foreign_keys = foreign_key_count(verification, destination_tables)
    destination_objects = object_counts(verification)
    destination_rows = row_counts(verification, destination_tables)
    integrity = verification.execute("PRAGMA integrity_check").fetchone()[0]
    verification.close()

    if remaining_foreign_keys != 0:
        raise RuntimeError(f"{destination}: {remaining_foreign_keys} foreign keys remained")
    if tables != destination_tables:
        raise RuntimeError(f"{destination}: table inventory changed")
    if source_objects != destination_objects:
        raise RuntimeError(f"{destination}: schema object counts changed")
    if source_rows != destination_rows:
        raise RuntimeError(f"{destination}: row counts changed")
    if integrity != "ok":
        raise RuntimeError(f"{destination}: integrity_check returned {integrity!r}")

    return {
        "db_id": source.stem,
        "source_path": str(source),
        "destination_path": str(destination),
        "source_bytes": source.stat().st_size,
        "destination_bytes": destination.stat().st_size,
        "source_sha256": sha256(source),
        "destination_sha256": sha256(destination),
        "tables": len(tables),
        "changed_tables": changed_tables,
        "foreign_keys_before": source_foreign_keys,
        "foreign_keys_after": remaining_foreign_keys,
        "row_counts_verified": True,
        "schema_object_counts_verified": True,
        "integrity_check": integrity,
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source-root", type=Path, required=True)
    parser.add_argument("--destination-root", type=Path, required=True)
    args = parser.parse_args()

    source_databases = sorted(args.source_root.glob("*/*.sqlite"))
    if not source_databases:
        raise SystemExit(f"No SQLite databases found under {args.source_root}")

    reports = []
    for source in source_databases:
        destination = args.destination_root / source.parent.name / source.name
        print(f"Creating {destination}", flush=True)
        reports.append(create_copy(source, destination))

    manifest = {
        "purpose": "BIRD Mini-Dev SQLite copies with declared foreign keys removed",
        "source_root": str(args.source_root),
        "database_count": len(reports),
        "foreign_keys_before": sum(item["foreign_keys_before"] for item in reports),
        "foreign_keys_after": sum(item["foreign_keys_after"] for item in reports),
        "databases": reports,
    }
    manifest_path = args.destination_root / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n")
    print(json.dumps(manifest, indent=2), flush=True)


if __name__ == "__main__":
    main()
