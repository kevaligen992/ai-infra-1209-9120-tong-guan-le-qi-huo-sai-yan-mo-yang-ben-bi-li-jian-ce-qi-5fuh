from __future__ import annotations

import math
import unittest

from brass_horn_ab.airseal_srm_monitor import (
    AirsealObservation,
    AirsealSrmMonitorService,
)


class TestAirsealSrmMonitor(unittest.TestCase):
    def setUp(self) -> None:
        self.monitor = AirsealSrmMonitorService(srm_alpha=0.001, welford_eps=1e-8)

    def test_srm_balanced_traffic_passes(self) -> None:
        res = self.monitor.probe_srm(
            observed_counts={"ctrl": 505, "treat": 495},
            expected_weights={"ctrl": 0.5, "treat": 0.5},
        )
        self.assertFalse(res.srm_detected)
        self.assertEqual(res.status_code, "SRM_BALANCED")
        self.assertGreater(res.p_value, 0.5)

    def test_srm_skewed_traffic_alerts(self) -> None:
        res = self.monitor.probe_srm(
            observed_counts={"ctrl": 420, "treat": 180},
            expected_weights={"ctrl": 0.5, "treat": 0.5},
        )
        self.assertTrue(res.srm_detected)
        self.assertEqual(res.status_code, "SRM_ALERT_SKEW")
        self.assertLess(res.p_value, 0.001)
        self.assertAlmostEqual(res.chi_square_stat, 96.0, places=4)

    def test_welford_high_offset_1e5_stability(self) -> None:
        vals = [100000.0 + 1e-4 * idx for idx in range(1, 21)]
        stats = self.monitor.welford_channel_stats("chamber_pa", vals)
        self.assertEqual(stats.count, 20)
        self.assertGreater(stats.variance, 0.0)
        self.assertTrue(math.isfinite(stats.std_safe))
        self.assertFalse(stats.zero_variance_guarded)
        self.assertTrue(all(math.isfinite(z) for z in stats.z_scores))
        self.assertAlmostEqual(sum(stats.z_scores), 0.0, places=9)

    def test_welford_zero_variance_constant_batch_guarded(self) -> None:
        stats = self.monitor.welford_channel_stats("leak_const", [0.25] * 12)
        self.assertTrue(stats.zero_variance_guarded)
        self.assertEqual(stats.variance, 0.0)
        self.assertAlmostEqual(stats.std_safe, math.sqrt(1e-8), places=12)
        self.assertTrue(all(z == 0.0 for z in stats.z_scores))

    def test_srm_empty_and_zero_weight_edge_cases(self) -> None:
        empty_obs = self.monitor.probe_srm({}, {"ctrl": 0.5, "treat": 0.5})
        zero_wt = self.monitor.probe_srm({"ctrl": 10}, {"ctrl": 0.0})
        self.assertEqual(empty_obs.status_code, "EMPTY_OBSERVATIONS")
        self.assertFalse(empty_obs.srm_detected)
        self.assertEqual(zero_wt.status_code, "ZERO_EXPECTED_WEIGHT")
        self.assertFalse(zero_wt.srm_detected)

    def test_monitor_observations_aggregates_arm_leak_means(self) -> None:
        obs = [
            AirsealObservation("O1", "ctrl", "2026-11-10T00:00:00Z", 100000.1, 0.20, False),
            AirsealObservation("O2", "ctrl", "2026-11-11T00:00:00Z", 100000.2, 0.22, False),
            AirsealObservation("O3", "treat", "2026-11-12T00:00:00Z", 100000.8, 0.60, True),
            AirsealObservation("O4", "treat", "2026-11-13T00:00:00Z", 100000.9, 0.64, True),
        ]
        report = self.monitor.monitor_observations(obs, {"ctrl": 0.5, "treat": 0.5})
        self.assertTrue(report.all_finite)
        self.assertAlmostEqual(report.arm_leak_means["ctrl"], 0.21, places=5)
        self.assertAlmostEqual(report.arm_leak_means["treat"], 0.62, places=5)


if __name__ == "__main__":
    unittest.main()
