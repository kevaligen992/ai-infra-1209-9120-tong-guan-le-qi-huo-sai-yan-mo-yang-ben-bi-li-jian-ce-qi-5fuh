from __future__ import annotations

import unittest

from brass_horn_ab.lapping_cap_breaker import (
    BreakerPolicy,
    LappingCapBreakerService,
    ReworkEvent,
)


class TestLappingCapBreaker(unittest.TestCase):
    def setUp(self) -> None:
        self.policy = BreakerPolicy(
            window_days=30,
            min_observations=6,
            max_rework_rate=0.15,
            max_rework_uplift=0.08,
            max_mean_leak_kpa_min=0.45,
        )
        self.breaker = LappingCapBreakerService(policy=self.policy, initial_config_hash="cfg-v1")
        self.ref_utc = "2026-11-25T12:00:00Z"

    def test_healthy_rework_rate_does_not_trip(self) -> None:
        events = [
            ReworkEvent(f"C{i}", "EXP_MONEL", "ctrl", "2026-11-10T10:00:00Z", 0.20, False)
            for i in range(6)
        ] + [
            ReworkEvent(f"T{i}", "EXP_MONEL", "treat", "2026-11-15T10:00:00Z", 0.22, False)
            for i in range(6)
        ]
        decision = self.breaker.evaluate_breaker("EXP_MONEL", "ctrl", events, self.ref_utc)
        self.assertFalse(decision.tripped)
        self.assertIsNone(decision.rollback_directive)
        self.assertEqual(decision.reason_codes, ("GUARDRAIL_HEALTHY",))

    def test_rework_rate_spike_trips_and_emits_rollback_directive(self) -> None:
        events = [
            ReworkEvent(f"C{i}", "EXP_MONEL", "ctrl", "2026-11-10T10:00:00Z", 0.20, False)
            for i in range(6)
        ] + [
            ReworkEvent(f"T{i}", "EXP_MONEL", "treat", "2026-11-18T10:00:00Z", 0.62, i < 4)
            for i in range(6)
        ]
        decision = self.breaker.evaluate_breaker("EXP_MONEL", "ctrl", events, self.ref_utc)
        self.assertTrue(decision.tripped)
        self.assertIsNotNone(decision.rollback_directive)
        assert decision.rollback_directive is not None
        self.assertEqual(decision.rollback_directive.target_control_arm, "ctrl")
        self.assertIn("treat", decision.rollback_directive.tripped_arms)

    def test_30_day_half_open_window_excludes_stale_events(self) -> None:
        events = [
            ReworkEvent(f"OLD{i}", "EXP_MONEL", "treat", "2026-10-01T00:00:00Z", 0.90, True)
            for i in range(8)
        ] + [
            ReworkEvent(f"ATEND", "EXP_MONEL", "treat", self.ref_utc, 0.90, True)
        ]
        decision = self.breaker.evaluate_breaker("EXP_MONEL", "ctrl", events, self.ref_utc)
        self.assertFalse(decision.tripped)
        self.assertEqual(decision.excluded_outside_window, 9)

    def test_minimum_sample_guard_prevents_early_trip(self) -> None:
        events = [
            ReworkEvent(f"T{i}", "EXP_MONEL", "treat", "2026-11-20T10:00:00Z", 0.80, True)
            for i in range(3)
        ]
        decision = self.breaker.evaluate_breaker("EXP_MONEL", "ctrl", events, self.ref_utc)
        self.assertFalse(decision.tripped)

    def test_wilson_interval_bounds_valid(self) -> None:
        low0, high0 = self.breaker.wilson_interval(0, 10)
        low5, high5 = self.breaker.wilson_interval(5, 10)
        low10, high10 = self.breaker.wilson_interval(10, 10)
        self.assertGreaterEqual(low0, 0.0)
        self.assertLess(low5, 0.5)
        self.assertGreater(high5, 0.5)
        self.assertLessEqual(high10, 1.0)

    def test_breaker_cache_hit_and_invalidation(self) -> None:
        events = [
            ReworkEvent(f"C{i}", "EXP_MONEL", "ctrl", "2026-11-18T10:00:00Z", 0.25, i == 0)
            for i in range(10)
        ] + [
            ReworkEvent(f"T{i}", "EXP_MONEL", "treat", "2026-11-18T10:00:00Z", 0.30, i == 0)
            for i in range(10)
        ]
        first = self.breaker.evaluate_breaker("EXP_MONEL", "ctrl", events, self.ref_utc)
        second = self.breaker.evaluate_breaker("EXP_MONEL", "ctrl", events, self.ref_utc)
        self.assertFalse(first.cache_hit)
        self.assertTrue(second.cache_hit)
        self.assertFalse(second.tripped)

        strict_policy = BreakerPolicy(
            window_days=30,
            min_observations=6,
            max_rework_rate=0.08,
            max_rework_uplift=0.05,
            max_mean_leak_kpa_min=0.45,
        )
        cleared = self.breaker.invalidate_cache("cfg-v2", new_policy=strict_policy, reason="tighten_guardrail")
        self.assertEqual(cleared, 1)
        third = self.breaker.evaluate_breaker("EXP_MONEL", "ctrl", events, self.ref_utc)
        self.assertFalse(third.cache_hit)
        self.assertEqual(third.config_hash, "cfg-v2")
        self.assertTrue(third.tripped)


if __name__ == "__main__":
    unittest.main()
