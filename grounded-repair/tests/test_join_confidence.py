from __future__ import annotations

import unittest

from sqlharness_v2.join_confidence import compute_join_confidence


class JoinConfidenceEquationTests(unittest.TestCase):
    def test_l2_matches_hand_calculation_at_z1(self) -> None:
        trace = compute_join_confidence(
            [[[[1.0]]]],
            [[1.0]],
            z=1.0,
            L=2,
        )
        self.assertEqual(trace.field_confidences[0], [[1.0]])
        self.assertEqual(trace.record_confidences[0], [[0.5]])
        self.assertEqual(trace.field_confidences[1], [[0.75]])
        self.assertEqual(trace.record_confidences[1], [[0.375]])
        self.assertEqual(trace.join_confidence, [[0.6875]])

    def test_l2_uses_z_in_both_weighted_updates(self) -> None:
        trace = compute_join_confidence(
            [[[[1.0]]]],
            [[1.0]],
            z=2.0,
            L=2,
        )
        self.assertAlmostEqual(trace.record_confidences[0][0][0], 0.5)
        self.assertAlmostEqual(trace.field_confidences[1][0][0], 0.625)
        self.assertAlmostEqual(trace.record_confidences[1][0][0], 0.1953125)
        self.assertAlmostEqual(trace.join_confidence[0][0], 0.519073486328125)

    def test_join_conf_is_field_conf_at_requested_l(self) -> None:
        trace = compute_join_confidence(
            [[[[0.75, 0.0]], [[0.25, 1.0]]]],
            [[0.5, 0.0], [0.0, 1.0]],
            z=1.25,
            L=2,
        )
        self.assertIs(trace.join_confidence, trace.field_confidences[2])
        self.assertEqual(len(trace.join_confidence), 2)
        self.assertEqual(len(trace.join_confidence[0]), 2)

    def test_rejects_z_below_latex_domain(self) -> None:
        with self.assertRaises(ValueError):
            compute_join_confidence([[[[1.0]]]], [[1.0]], z=0.99, L=2)


if __name__ == "__main__":
    unittest.main()
