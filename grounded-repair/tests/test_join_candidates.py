from __future__ import annotations

import unittest

from sqlharness_v2.join_candidates import (
    field_name_similarity,
    plausible_text_alias,
    score_candidate,
    types_compatible,
    value_containment,
)


class JoinCandidateTests(unittest.TestCase):
    def test_identifier_names_normalize(self) -> None:
        self.assertEqual(field_name_similarity("CustomerID", "customer_id"), 1.0)
        self.assertGreater(field_name_similarity("cust_id", "customerId"), 0.5)

    def test_value_containment_is_direction_agnostic(self) -> None:
        self.assertEqual(value_containment({"1", "2"}, {"1", "2", "3"}), 1.0)
        self.assertEqual(value_containment({"1", "2", "4"}, {"1", "2", "3"}), 2 / 3)

    def test_text_alias_block_preserves_plausible_aliases(self) -> None:
        self.assertTrue(plausible_text_alias("Paradise eLearning Academy", "Paradise eLearning Charter Academy"))
        self.assertTrue(plausible_text_alias("International Business Machines", "IBM"))
        self.assertFalse(plausible_text_alias("Boston", "California"))

    def test_incompatible_types_cannot_be_plausible(self) -> None:
        result = score_candidate(
            left_type="INTEGER",
            right_type="TEXT",
            left_name="customer_id",
            right_name="customer_id",
            left_values={"numeric:1"},
            right_values={"text:1"},
            left_non_null_count=1,
            right_non_null_count=1,
            left_is_primary_key=True,
            right_is_primary_key=False,
        )
        self.assertFalse(result.type_compatible)
        self.assertFalse(result.plausible)
        self.assertEqual(result.screening_score, 0.0)

    def test_overlap_plus_key_likeness_retains_candidate(self) -> None:
        result = score_candidate(
            left_type="INTEGER",
            right_type="INTEGER",
            left_name="id",
            right_name="owner",
            left_values={"1", "2", "3"},
            right_values={"1", "2"},
            left_non_null_count=3,
            right_non_null_count=2,
            left_is_primary_key=True,
            right_is_primary_key=False,
        )
        self.assertTrue(result.plausible)


if __name__ == "__main__":
    unittest.main()
