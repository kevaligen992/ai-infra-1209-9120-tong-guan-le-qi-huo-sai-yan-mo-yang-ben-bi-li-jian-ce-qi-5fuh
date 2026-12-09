from __future__ import annotations

import unittest

from brass_horn_ab.brass_req_router import (
    ArmSpec,
    BrassRequestRouter,
    ExperimentWindowSpec,
    RoutingRequest,
)


class TestBrassReqRouter(unittest.TestCase):
    def setUp(self) -> None:
        self.router = BrassRequestRouter(total_slots=10000, global_salt="horn-lapping-2026")
        self.base_spec = ExperimentWindowSpec(
            exp_id="EXP_MONEL_MICRON_FIT",
            layer_id="monel_clearance_layer",
            version=1,
            exp_start_utc="2026-11-01T00:00:00Z",
            exp_end_utc="2026-12-01T00:00:00Z",
            slot_start=0,
            slot_end=10000,
            layer_salt="salt-monel-clr-v1",
            control_arm="ctrl_standard_paste",
            arms=(
                ArmSpec(arm_id="ctrl_standard_paste", weight=0.5, tech_pool=("LUTHIER-WEN",), is_control=True),
                ArmSpec(arm_id="treat_diamond_slurry", weight=0.5, tech_pool=("LUTHIER-ZHAO",)),
            ),
            status="ACTIVE",
        )

    def test_deterministic_sha256_salted_bucketing(self) -> None:
        slot_a = self.router.compute_slot("serial-BACH-180-8821", "salt-monel-clr-v1")
        slot_b = self.router.compute_slot("serial-BACH-180-8821", "salt-monel-clr-v1")
        slot_other_layer = self.router.compute_slot("serial-BACH-180-8821", "salt-ultrasonic-v1")
        self.assertEqual(slot_a, slot_b)
        self.assertGreaterEqual(slot_a, 0)
        self.assertLess(slot_a, 10000)
        self.assertNotEqual(slot_a, slot_other_layer)

    def test_utc_half_open_window_boundaries(self) -> None:
        at_start = RoutingRequest(
            request_id="R-START",
            work_order_key="serial-001",
            instrument_type="trumpet_bb",
            piston_alloy="monel",
            request_utc="2026-11-01T08:00:00+08:00",
        )
        at_end = RoutingRequest(
            request_id="R-END",
            work_order_key="serial-001",
            instrument_type="trumpet_bb",
            piston_alloy="monel",
            request_utc="2026-12-01T00:00:00Z",
        )
        dec_start = self.router.route_experiment(at_start, [self.base_spec])[0]
        dec_end = self.router.route_experiment(at_end, [self.base_spec])[0]
        self.assertEqual(dec_start.reason_code, "ASSIGNED_IN_WINDOW")
        self.assertEqual(dec_start.normalized_request_utc, "2026-11-01T00:00:00Z")
        self.assertEqual(dec_end.reason_code, "OUTSIDE_HALF_OPEN_WINDOW")
        self.assertTrue(dec_end.is_control_fallback)
        self.assertEqual(dec_end.assigned_arm, "ctrl_standard_paste")

    def test_overlap_conflict_detection_and_quarantine(self) -> None:
        overlapping_v2 = ExperimentWindowSpec(
            exp_id="EXP_MONEL_MICRON_FIT",
            layer_id="monel_clearance_layer",
            version=2,
            exp_start_utc="2026-11-15T08:00:00+08:00",
            exp_end_utc="2026-12-15T00:00:00Z",
            slot_start=2500,
            slot_end=7500,
            layer_salt="salt-monel-clr-v1",
            control_arm="ctrl_standard_paste",
            arms=self.base_spec.arms,
            status="ACTIVE",
        )
        report = self.router.detect_window_conflicts([self.base_spec, overlapping_v2])
        self.assertTrue(report.has_conflicts)
        self.assertIn("EXP_MONEL_MICRON_FIT", report.quarantined_exp_ids)
        self.assertEqual(report.conflicts[0].conflict_kind, "SAME_EXP_VERSION_OVERLAP")

        req = RoutingRequest(
            request_id="R-OVLP",
            work_order_key="serial-002",
            instrument_type="trumpet_bb",
            piston_alloy="monel",
            request_utc="2026-11-20T00:00:00Z",
        )
        decisions = self.router.route_experiment(req, [self.base_spec, overlapping_v2])
        self.assertTrue(all(d.reason_code == "WINDOW_OVERLAP_CONFLICT" for d in decisions))
        self.assertTrue(all(d.is_control_fallback for d in decisions))

    def test_inverted_or_malformed_window_flagged(self) -> None:
        inverted = ExperimentWindowSpec(
            exp_id="EXP_BAD_WINDOW",
            layer_id="monel_clearance_layer",
            version=1,
            exp_start_utc="2026-12-01T00:00:00Z",
            exp_end_utc="2026-11-01T00:00:00Z",
            slot_start=0,
            slot_end=5000,
            layer_salt="salt-bad",
            control_arm="ctrl_standard_paste",
            arms=self.base_spec.arms,
        )
        report = self.router.detect_window_conflicts([inverted])
        self.assertTrue(report.has_conflicts)
        self.assertEqual(report.conflicts[0].conflict_kind, "INVERTED_OR_EMPTY_WINDOW")
        self.assertIn("EXP_BAD_WINDOW", report.quarantined_exp_ids)

    def test_tripped_status_routes_to_control_fallback(self) -> None:
        tripped_spec = ExperimentWindowSpec(
            exp_id=self.base_spec.exp_id,
            layer_id=self.base_spec.layer_id,
            version=2,
            exp_start_utc=self.base_spec.exp_start_utc,
            exp_end_utc=self.base_spec.exp_end_utc,
            slot_start=0,
            slot_end=10000,
            layer_salt=self.base_spec.layer_salt,
            control_arm=self.base_spec.control_arm,
            arms=self.base_spec.arms,
            status="TRIPPED",
        )
        req = RoutingRequest(
            request_id="R-TRIP",
            work_order_key="serial-999",
            instrument_type="tuba_c",
            piston_alloy="monel",
            request_utc="2026-11-10T12:00:00Z",
        )
        dec = self.router.route_experiment(req, [tripped_spec])[0]
        self.assertTrue(dec.is_control_fallback)
        self.assertEqual(dec.assigned_arm, "ctrl_standard_paste")
        self.assertEqual(dec.reason_code, "BREAKER_TRIPPED_CONTROL")

    def test_slot_distribution_covers_both_arms(self) -> None:
        counts = {"ctrl_standard_paste": 0, "treat_diamond_slurry": 0}
        for idx in range(200):
            req = RoutingRequest(
                request_id=f"R-{idx}",
                work_order_key=f"horn-serial-{idx}",
                instrument_type="trumpet_bb",
                piston_alloy="monel",
                request_utc="2026-11-10T12:00:00Z",
            )
            dec = self.router.route_experiment(req, [self.base_spec])[0]
            counts[dec.assigned_arm] += 1
        self.assertGreater(counts["ctrl_standard_paste"], 70)
        self.assertGreater(counts["treat_diamond_slurry"], 70)


if __name__ == "__main__":
    unittest.main()
