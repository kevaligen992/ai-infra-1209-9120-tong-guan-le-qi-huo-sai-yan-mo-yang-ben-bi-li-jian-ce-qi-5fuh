from __future__ import annotations

import math
import unittest

from brass_horn_ab.horn_uplift_eval import HornUpliftEvalService, UpliftSample


class TestHornUpliftEval(unittest.TestCase):
    def setUp(self) -> None:
        self.svc = HornUpliftEvalService(temperature=1.15)

    def test_extreme_logits_plus_minus_500_match_decimal_oracle(self) -> None:
        for vec in ([500.0, 498.5, -500.0], [-500.0, -499.0, -505.0], [500.0, 500.0, -500.0]):
            probs = self.svc.shifted_softmax(vec, temperature=1.15)
            oracle = self.svc.decimal_oracle_softmax(vec, temperature=1.15, digits=50)
            self.assertTrue(all(math.isfinite(p) for p in probs))
            self.assertAlmostEqual(sum(probs), 1.0, places=9)
            for p_hat, p_ref in zip(probs, oracle):
                self.assertLess(abs(p_hat - p_ref), 1e-6)

    def test_shifted_logsumexp_translation_invariance(self) -> None:
        base = [1.2, -3.4, 5.6]
        shifted = [v + 400.0 for v in base]
        lse_base = self.svc.shifted_logsumexp(base)
        lse_shifted = self.svc.shifted_logsumexp(shifted)
        self.assertAlmostEqual(lse_shifted, lse_base + 400.0, places=9)

    def test_cuped_reduces_variance_with_correlated_covariate(self) -> None:
        ctrl = [
            UpliftSample(f"C{i}", outcome_seal_score=0.70 + 0.04 * i, pre_bore_score=0.60 + 0.04 * i)
            for i in range(6)
        ]
        treat = [
            UpliftSample(f"T{i}", outcome_seal_score=0.78 + 0.04 * i, pre_bore_score=0.60 + 0.04 * i)
            for i in range(6)
        ]
        report = self.svc.evaluate_uplift(ctrl, treat)
        self.assertEqual(report.status_code, "OK")
        self.assertGreater(report.cuped_theta, 0.5)
        self.assertGreater(report.variance_reduction_ratio, 0.5)
        self.assertAlmostEqual(report.cuped_uplift, 0.08, places=4)

    def test_cuped_constant_covariate_safe_zero_theta(self) -> None:
        ctrl = [UpliftSample(f"C{i}", outcome_seal_score=0.75 + 0.01 * i, pre_bore_score=0.70) for i in range(4)]
        treat = [UpliftSample(f"T{i}", outcome_seal_score=0.82 + 0.01 * i, pre_bore_score=0.70) for i in range(4)]
        report = self.svc.evaluate_uplift(ctrl, treat)
        self.assertEqual(report.cuped_theta, 0.0)
        self.assertTrue(math.isfinite(report.welch_t_stat))

    def test_empty_control_or_treatment_arm_safe(self) -> None:
        treat_only = self.svc.evaluate_uplift(
            [],
            [UpliftSample("T1", 0.90, 0.72, logits=(500.0, -500.0))],
        )
        ctrl_only = self.svc.evaluate_uplift(
            [UpliftSample("C1", 0.80, 0.70)],
            [],
        )
        self.assertEqual(treat_only.status_code, "EMPTY_CONTROL_ARM")
        self.assertEqual(ctrl_only.status_code, "EMPTY_TREATMENT_ARM")
        self.assertTrue(treat_only.calibration_samples[0].all_finite)

    def test_welch_ci_contains_cuped_uplift(self) -> None:
        ctrl = [UpliftSample(f"C{i}", 0.78 + 0.01 * (i % 3), 0.70) for i in range(5)]
        treat = [UpliftSample(f"T{i}", 0.88 + 0.01 * (i % 3), 0.70) for i in range(5)]
        report = self.svc.evaluate_uplift(ctrl, treat)
        self.assertLessEqual(report.ci_95_low, report.cuped_uplift)
        self.assertGreaterEqual(report.ci_95_high, report.cuped_uplift)
        self.assertGreater(report.welch_t_stat, 0.0)


if __name__ == "__main__":
    unittest.main()
