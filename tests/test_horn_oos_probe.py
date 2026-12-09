from __future__ import annotations

import unittest

from brass_horn_ab.horn_oos_probe import (
    FeatureStatRef,
    HornOosProbeService,
    OodProbeInput,
)


class TestHornOosProbe(unittest.TestCase):
    def setUp(self) -> None:
        self.probe = HornOosProbeService(
            feature_refs={
                "bore_clearance_um": FeatureStatRef(mean=11.5, std=2.4),
                "airseal_kpa_min": FeatureStatRef(mean=0.22, std=0.09),
                "luthier_tenure_yrs": FeatureStatRef(mean=8.0, std=3.5),
                "valve_stroke_mm": FeatureStatRef(mean=17.2, std=1.6),
            },
            temperature=1.15,
            energy_threshold=-1.8,
            norm_threshold=16.0,
            norm_weight=0.35,
        )

    def test_in_distribution_horn_sample_accepted(self) -> None:
        verdict = self.probe.probe_sample(
            OodProbeInput(
                request_id="WO-IN-01",
                instrument_type="trumpet_bb",
                features={
                    "bore_clearance_um": 12.0,
                    "airseal_kpa_min": 0.23,
                    "luthier_tenure_yrs": 8.5,
                    "valve_stroke_mm": 17.1,
                },
                arm_logits={"ctrl": 1.4, "treat": 2.1},
            )
        )
        self.assertFalse(verdict.ood_rejected)
        self.assertEqual(verdict.reason_code, "IN_DISTRIBUTION_OK")
        self.assertLess(verdict.helmholtz_energy, -1.8)

    def test_helmholtz_energy_and_mahalanobis_reject_ood_sample(self) -> None:
        verdict = self.probe.probe_sample(
            OodProbeInput(
                request_id="WO-OOD-01",
                instrument_type="subcontrabass_experimental",
                features={
                    "bore_clearance_um": 95.0,
                    "airseal_kpa_min": 4.8,
                    "luthier_tenure_yrs": 0.2,
                    "valve_stroke_mm": 44.0,
                },
                arm_logits={"ctrl": -5.0, "treat": -4.9},
            )
        )
        self.assertTrue(verdict.ood_rejected)
        self.assertIn("MAHALANOBIS_NORM_OOD", verdict.reason_code)
        self.assertIn("HELMHOLTZ_FREE_ENERGY_OOD", verdict.reason_code)

    def test_non_finite_feature_or_logit_rejected(self) -> None:
        verdict = self.probe.probe_sample(
            OodProbeInput(
                request_id="WO-NAN",
                instrument_type="trumpet_bb",
                features={"bore_clearance_um": float("nan")},
                arm_logits={"ctrl": 1.0, "treat": 2.0},
            )
        )
        self.assertTrue(verdict.ood_rejected)
        self.assertEqual(verdict.reason_code, "OOD_NON_FINITE_FEATURE")

    def test_temperature_calibration_reduces_ece(self) -> None:
        logits_batch = [
            [8.0, 0.0],
            [0.0, 8.0],
            [8.0, 0.0],
            [0.0, 8.0],
            [8.0, 0.0],
            [0.0, 8.0],
        ]
        labels = [0, 1, 1, 0, 0, 1]
        ece_raw = self.probe.expected_calibration_error(logits_batch, labels, temperature=1.0)
        ece_cal = self.probe.expected_calibration_error(logits_batch, labels, temperature=10.0)
        self.assertLess(ece_cal, ece_raw)

    def test_empty_arm_and_all_ood_filtered_safety(self) -> None:
        empty_ctrl = self.probe.evaluate_safe_arms(control_reworks=[], treatment_reworks=[False, True])
        all_ood = self.probe.evaluate_safe_arms(control_reworks=[], treatment_reworks=[], ood_filtered_count=3)
        self.assertEqual(empty_ctrl.status_code, "EMPTY_CONTROL_ARM")
        self.assertFalse(empty_ctrl.safe_for_decision)
        self.assertEqual(all_ood.status_code, "ALL_OOD_FILTERED")
        self.assertFalse(all_ood.safe_for_decision)

    def test_all_negative_zero_positive_rework_safe(self) -> None:
        report = self.probe.evaluate_safe_arms(
            control_reworks=[False, False, False],
            treatment_reworks=[False, False, False],
            predicted_rework_flags=[False, False, False, False],
            actual_rework_flags=[False, False, False, False],
        )
        self.assertEqual(report.status_code, "ALL_NEGATIVE_ZERO_POSITIVE_SAFE")
        self.assertEqual(report.rework_precision, 0.0)
        self.assertEqual(report.rework_recall, 0.0)
        self.assertEqual(report.rework_f1, 0.0)
        self.assertTrue(report.safe_for_decision)


if __name__ == "__main__":
    unittest.main()
