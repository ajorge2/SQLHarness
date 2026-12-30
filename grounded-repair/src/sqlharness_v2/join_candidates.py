"""Cheap, auditable screening signals for plausible cross-table joins."""

from __future__ import annotations

import math
import re
from dataclasses import asdict, dataclass
from difflib import SequenceMatcher
from typing import Any, Iterable

from sqlharness_v2.cell_similarity import Cell, normalize_cell_value


NUMERIC_TOKENS = ("INT", "REAL", "NUM", "DEC", "FLOAT", "DOUBLE")
TEXT_TOKENS = ("CHAR", "CLOB", "TEXT")
TEMPORAL_TOKENS = ("DATE", "TIME")


def type_family(declared_type: str | None) -> str:
    declared = (declared_type or "").upper()
    if any(token in declared for token in NUMERIC_TOKENS):
        return "numeric"
    if any(token in declared for token in TEMPORAL_TOKENS):
        return "temporal"
    if any(token in declared for token in TEXT_TOKENS):
        return "text"
    if "BLOB" in declared:
        return "binary"
    return "unknown"


def types_compatible(left: str | None, right: str | None) -> bool:
    left_family = type_family(left)
    right_family = type_family(right)
    return left_family == right_family or "unknown" in (left_family, right_family)


def name_tokens(name: str) -> list[str]:
    separated = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", name)
    return re.findall(r"[a-z0-9]+", separated.casefold())


def field_name_similarity(left: str, right: str) -> float:
    left_tokens = name_tokens(left)
    right_tokens = name_tokens(right)
    left_compact = "".join(left_tokens)
    right_compact = "".join(right_tokens)
    if not left_compact or not right_compact:
        return 0.0
    if left_compact == right_compact:
        return 1.0
    sequence = SequenceMatcher(None, left_compact, right_compact, autojunk=False).ratio()
    left_set = set(left_tokens)
    right_set = set(right_tokens)
    token_jaccard = len(left_set & right_set) / len(left_set | right_set)

    def without_id(tokens: list[str]) -> list[str]:
        return [token for token in tokens if token not in {"id", "key", "code", "no", "num", "number"}]

    left_base = "".join(without_id(left_tokens))
    right_base = "".join(without_id(right_tokens))
    identifier_base = 1.0 if left_base and left_base == right_base else 0.0
    return max(sequence, token_jaccard, identifier_base)


def plausible_text_alias(left: Any, right: Any) -> bool:
    """High-recall lexical block before asking Astra about text equivalence."""

    left_text = " ".join(re.findall(r"[a-z0-9]+", str(left).casefold()))
    right_text = " ".join(re.findall(r"[a-z0-9]+", str(right).casefold()))
    if not left_text or not right_text:
        return False
    left_tokens = set(left_text.split())
    right_tokens = set(right_text.split())
    if left_tokens & right_tokens:
        return True
    if min(len(left_text), len(right_text)) >= 4 and (
        left_text in right_text or right_text in left_text
    ):
        return True
    left_acronym = "".join(token[0] for token in left_text.split())
    right_acronym = "".join(token[0] for token in right_text.split())
    if len(left_acronym) >= 2 and (
        left_acronym == right_text.replace(" ", "")
        or right_acronym == left_text.replace(" ", "")
    ):
        return True
    return SequenceMatcher(None, left_text, right_text, autojunk=False).ratio() >= 0.58


def normalized_values(
    records: Iterable[dict[str, Any]],
    *,
    table: str,
    field: str,
    declared_type: str | None,
) -> set[str]:
    values: set[str] = set()
    for record in records:
        cell = Cell(record["values"].get(field), field, table, declared_type)
        normalized = normalize_cell_value(cell)
        if normalized is not None:
            values.add(normalized)
    return values


def value_containment(left_values: set[str], right_values: set[str]) -> float:
    if not left_values or not right_values:
        return 0.0
    intersection = len(left_values & right_values)
    return intersection / min(len(left_values), len(right_values))


def sample_uniqueness(values: set[str], non_null_count: int, is_primary_key: bool) -> float:
    if is_primary_key:
        return 1.0
    if non_null_count <= 0:
        return 0.0
    return min(1.0, len(values) / non_null_count)


@dataclass(frozen=True)
class CandidateSignals:
    type_compatible: bool
    name_similarity: float
    value_containment: float
    left_key_likeness: float
    right_key_likeness: float
    key_likeness: float
    low_cardinality_penalty: float
    screening_score: float
    plausible: bool

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def score_candidate(
    *,
    left_type: str | None,
    right_type: str | None,
    left_name: str,
    right_name: str,
    left_values: set[str],
    right_values: set[str],
    left_non_null_count: int,
    right_non_null_count: int,
    left_is_primary_key: bool,
    right_is_primary_key: bool,
) -> CandidateSignals:
    compatible = types_compatible(left_type, right_type)
    name_score = field_name_similarity(left_name, right_name)
    containment = value_containment(left_values, right_values)
    left_key = sample_uniqueness(left_values, left_non_null_count, left_is_primary_key)
    right_key = sample_uniqueness(right_values, right_non_null_count, right_is_primary_key)
    key_score = max(left_key, right_key)
    low_cardinality = (
        0.35
        if max(len(left_values), len(right_values)) <= 4
        and not (left_is_primary_key or right_is_primary_key)
        else 0.0
    )
    raw_score = 0.45 * containment + 0.30 * name_score + 0.25 * key_score
    screening_score = max(0.0, raw_score - low_cardinality) if compatible else 0.0
    plausible = compatible and (
        (containment >= 0.20 and key_score >= 0.50)
        or (name_score >= 0.72 and key_score >= 0.25)
        or name_score >= 0.90
    )
    return CandidateSignals(
        type_compatible=compatible,
        name_similarity=round(name_score, 6),
        value_containment=round(containment, 6),
        left_key_likeness=round(left_key, 6),
        right_key_likeness=round(right_key, 6),
        key_likeness=round(key_score, 6),
        low_cardinality_penalty=low_cardinality,
        screening_score=round(screening_score, 6),
        plausible=plausible,
    )
