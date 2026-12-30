from __future__ import annotations

import concurrent.futures
import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from sqlharness_v2.cell_similarity import (
    AstraCellSimilarityJudge,
    Cell,
    CellSimilarity,
    _validate_model_payload,
    build_rubric_prompt,
    score_cell_similarity,
)


ROOT = Path(__file__).resolve().parents[1]


class FakeJudge:
    def __init__(self) -> None:
        self.calls = 0

    def judge(self, left: Cell, right: Cell) -> CellSimilarity:
        self.calls += 1
        return CellSimilarity(0.5, 0.6, "Ambiguous alias.", "fake")


class CellSimilarityTests(unittest.TestCase):
    def test_exact_normalized_match_bypasses_astra(self) -> None:
        judge = FakeJudge()
        result = score_cell_similarity(
            Cell("  Acme   Corp ", "customer_name", "customers", "TEXT"),
            Cell("acme corp", "name", "orders", "TEXT"),
            ambiguous_judge=judge,
        )
        self.assertEqual(result.score, 1.0)
        self.assertEqual(result.method, "deterministic_exact")
        self.assertEqual(judge.calls, 0)

    def test_missing_value_is_zero_without_astra(self) -> None:
        judge = FakeJudge()
        result = score_cell_similarity(
            Cell(None, "customer_id", "customers", "INTEGER"),
            Cell(42, "customer_id", "orders", "INTEGER"),
            ambiguous_judge=judge,
        )
        self.assertEqual(result.score, 0.0)
        self.assertEqual(result.method, "deterministic_missing")
        self.assertEqual(judge.calls, 0)

    def test_ambiguous_pair_is_delegated(self) -> None:
        judge = FakeJudge()
        result = score_cell_similarity(
            Cell("International Business Machines", "legal_name", "companies", "TEXT"),
            Cell("IBM", "issuer", "trades", "TEXT"),
            ambiguous_judge=judge,
        )
        self.assertEqual(result.score, 0.5)
        self.assertEqual(judge.calls, 1)

    def test_prompt_grades_equivalence_not_relatedness(self) -> None:
        prompt = build_rubric_prompt(
            Cell("Boston", "city", "customers", "TEXT"),
            Cell("Massachusetts", "state", "orders", "TEXT"),
        )
        self.assertIn("Judge equivalence, not topical relatedness", prompt)
        self.assertIn('"field_name": "city"', prompt)
        self.assertIn('"field_name": "state"', prompt)

    def test_payload_business_rules_are_validated(self) -> None:
        self.assertEqual(
            _validate_model_payload({"score": 0.75, "confidence": 0.9, "reason": "Alias"}),
            (0.75, 0.9, "Alias"),
        )
        with self.assertRaises(ValueError):
            _validate_model_payload({"score": 0.8, "confidence": 0.9, "reason": "Alias"})

    def test_astra_result_is_cached_symmetrically(self) -> None:
        calls: list[list[str]] = []

        def fake_runner(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
            calls.append(command)
            answer_path = Path(command[command.index("--output-last-message") + 1])
            answer_path.write_text(
                json.dumps({"score": 0.75, "confidence": 0.9, "reason": "Known abbreviation."}),
                encoding="utf-8",
            )
            return subprocess.CompletedProcess(command, 0, '{"type":"turn.completed"}\n', "")

        with tempfile.TemporaryDirectory() as directory:
            judge = AstraCellSimilarityJudge(
                output_schema=ROOT / "schemas/cell-similarity-v0.schema.json",
                trace_root=Path(directory),
                runner=fake_runner,
            )
            left = Cell("International Business Machines", "legal_name", "companies", "TEXT")
            right = Cell("IBM", "issuer", "trades", "TEXT")
            first = judge.judge(left, right)
            second = judge.judge(right, left)
            self.assertFalse(first.cache_hit)
            self.assertTrue(second.cache_hit)
            self.assertEqual(first.cache_key, second.cache_key)
            self.assertEqual(len(calls), 1)

    def test_concurrent_duplicate_pairs_make_one_model_call(self) -> None:
        calls = 0

        def fake_runner(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
            nonlocal calls
            calls += 1
            answer_path = Path(command[command.index("--output-last-message") + 1])
            answer_path.write_text(
                json.dumps({"score": 0.5, "confidence": 0.7, "reason": "Ambiguous."}),
                encoding="utf-8",
            )
            return subprocess.CompletedProcess(command, 0, '{"type":"turn.completed"}\n', "")

        with tempfile.TemporaryDirectory() as directory:
            judge = AstraCellSimilarityJudge(
                output_schema=ROOT / "schemas/cell-similarity-v0.schema.json",
                trace_root=Path(directory),
                runner=fake_runner,
            )
            left = Cell("Alpha LLC", "name", "customers", "TEXT")
            right = Cell("Alpha", "customer", "orders", "TEXT")
            with concurrent.futures.ThreadPoolExecutor(max_workers=8) as executor:
                results = list(executor.map(lambda _: judge.judge(left, right), range(8)))
            self.assertEqual(calls, 1)
            self.assertEqual(sum(result.cache_hit for result in results), 7)


if __name__ == "__main__":
    unittest.main()
