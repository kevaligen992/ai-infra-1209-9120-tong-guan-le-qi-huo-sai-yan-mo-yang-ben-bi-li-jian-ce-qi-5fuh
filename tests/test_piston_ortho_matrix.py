from __future__ import annotations

import unittest

from brass_horn_ab.piston_ortho_matrix import (
    LayerCandidate,
    MutexDirective,
    PistonOrthoMatrixService,
)


class TestPistonOrthoMatrix(unittest.TestCase):
    def setUp(self) -> None:
        self.svc = PistonOrthoMatrixService(initial_config_hash="cfg-v1")
        self.monel_cand = LayerCandidate(
            layer_id="monel_clearance_layer",
            alloy_scope="monel",
            mutex_domain="piston_clearance_bench",
            priority_rank=100,
            spec_weight=0.92,
            exp_id="EXP_MONEL",
            assigned_arm="treat_diamond_slurry",
            tech_pool=("LUTHIER-WEN", "LUTHIER-ZHAO"),
        )
        self.ss_cand = LayerCandidate(
            layer_id="stainless_finish_layer",
            alloy_scope="all",
            mutex_domain="piston_clearance_bench",
            priority_rank=90,
            spec_weight=0.84,
            exp_id="EXP_SS",
            assigned_arm="treat_boron_carbide",
            tech_pool=("LUTHIER-QIAN", "LUTHIER-SUN"),
        )
        self.wash_cand = LayerCandidate(
            layer_id="ultrasonic_wash_layer",
            alloy_scope="all",
            mutex_domain="wash_ortho_domain",
            priority_rank=60,
            spec_weight=0.70,
            exp_id="EXP_WASH",
            assigned_arm="treat_cavitation_40khz",
            tech_pool=("LUTHIER-WEN", "LUTHIER-QIAN"),
        )
        self.rules = (
            MutexDirective(
                rule_id="RULE_MONEL_PRIORITY",
                mutex_domain="piston_clearance_bench",
                winning_layer="monel_clearance_layer",
                suppressed_layers=("stainless_finish_layer",),
                priority_rank=100,
                spec_weight=0.92,
                reason="Monel takes precedence",
            ),
            MutexDirective(
                rule_id="RULE_SS_SECONDARY",
                mutex_domain="piston_clearance_bench",
                winning_layer="stainless_finish_layer",
                suppressed_layers=(),
                priority_rank=90,
                spec_weight=0.84,
                reason="Stainless fallback",
            ),
        )

    def test_order_invariant_mutex_arbitration(self) -> None:
        res_forward = self.svc.arbitrate_layers(
            request_id="WO-001",
            piston_alloy="monel",
            candidates=[self.monel_cand, self.ss_cand, self.wash_cand],
            mutex_rules=self.rules,
            use_cache=False,
        )
        res_reversed = self.svc.arbitrate_layers(
            request_id="WO-001",
            piston_alloy="monel",
            candidates=[self.wash_cand, self.ss_cand, self.monel_cand],
            mutex_rules=tuple(reversed(self.rules)),
            use_cache=False,
        )
        self.assertEqual(res_forward.signature_digest, res_reversed.signature_digest)
        self.assertEqual(res_forward.recommended_tech_id, res_reversed.recommended_tech_id)
        self.assertEqual(
            [a.layer_id for a in res_forward.active_layers],
            [a.layer_id for a in res_reversed.active_layers],
        )

    def test_monel_takes_priority_over_stainless_in_same_domain(self) -> None:
        res = self.svc.arbitrate_layers(
            request_id="WO-002",
            piston_alloy="monel",
            candidates=[self.ss_cand, self.monel_cand],
            mutex_rules=self.rules,
        )
        self.assertEqual(len(res.active_layers), 1)
        self.assertEqual(res.active_layers[0].layer_id, "monel_clearance_layer")
        self.assertEqual(len(res.suppressed_layers), 1)
        self.assertEqual(res.suppressed_layers[0].disposition, "MUTEX_SUPPRESSED")
        self.assertEqual(len(res.conflict_audits), 1)
        self.assertEqual(res.conflict_audits[0].applied_rule_id, "RULE_MONEL_PRIORITY")

    def test_orthogonal_domains_both_remain_active(self) -> None:
        res = self.svc.arbitrate_layers(
            request_id="WO-003",
            piston_alloy="monel",
            candidates=[self.monel_cand, self.wash_cand],
            mutex_rules=self.rules,
        )
        active_ids = {slot.layer_id for slot in res.active_layers}
        self.assertEqual(active_ids, {"monel_clearance_layer", "ultrasonic_wash_layer"})
        self.assertEqual(len(res.conflict_audits), 0)

    def test_alloy_scope_ineligibility_filtering(self) -> None:
        res = self.svc.arbitrate_layers(
            request_id="WO-004",
            piston_alloy="nickel_plated",
            candidates=[self.monel_cand, self.wash_cand],
            mutex_rules=self.rules,
        )
        self.assertEqual([s.layer_id for s in res.active_layers], ["ultrasonic_wash_layer"])
        self.assertEqual(res.suppressed_layers[0].disposition, "ALLOY_SCOPE_INELIGIBLE")

    def test_cache_hit_and_config_hash_invalidation(self) -> None:
        first = self.svc.arbitrate_layers(
            request_id="WO-005",
            piston_alloy="monel",
            candidates=[self.monel_cand, self.wash_cand],
            mutex_rules=self.rules,
        )
        second = self.svc.arbitrate_layers(
            request_id="WO-005",
            piston_alloy="monel",
            candidates=[self.monel_cand, self.wash_cand],
            mutex_rules=self.rules,
        )
        self.assertFalse(first.cache_hit)
        self.assertTrue(second.cache_hit)
        self.assertEqual(self.svc.cache_size, 1)

        cleared = self.svc.invalidate_cache("cfg-v2", reason="breaker_trip")
        self.assertEqual(cleared, 1)
        self.assertEqual(self.svc.config_hash, "cfg-v2")
        self.assertEqual(self.svc.cache_size, 0)
        third = self.svc.arbitrate_layers(
            request_id="WO-005",
            piston_alloy="monel",
            candidates=[self.monel_cand, self.wash_cand],
            mutex_rules=self.rules,
        )
        self.assertFalse(third.cache_hit)
        self.assertEqual(third.config_hash, "cfg-v2")

    def test_deterministic_technician_selection_from_pool(self) -> None:
        cand_a = LayerCandidate(
            layer_id="monel_clearance_layer",
            alloy_scope="monel",
            mutex_domain="piston_clearance_bench",
            priority_rank=100,
            spec_weight=0.92,
            exp_id="EXP_MONEL",
            assigned_arm="treat_diamond_slurry",
            tech_pool=("LUTHIER-ZHAO", "LUTHIER-WEN"),
        )
        res1 = self.svc.arbitrate_layers("WO-POOL", "monel", [cand_a], self.rules, use_cache=False)
        res2 = self.svc.arbitrate_layers("WO-POOL", "monel", [self.monel_cand], self.rules, use_cache=False)
        self.assertEqual(res1.recommended_tech_id, res2.recommended_tech_id)


if __name__ == "__main__":
    unittest.main()
