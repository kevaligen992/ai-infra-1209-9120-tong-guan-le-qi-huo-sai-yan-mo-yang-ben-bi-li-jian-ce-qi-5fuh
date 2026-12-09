from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from brass_horn_ab.brass_exp_registry import (
    BrassExpRegistryService,
    VersionConflictError,
)
from brass_horn_ab.brass_wal_vault import BrassWalVault
from brass_horn_ab.lapping_cap_breaker import LappingCapBreakerService, ReworkEvent
from brass_horn_ab.piston_ab_ledger import PistonAbLedgerService
from brass_horn_ab.piston_ortho_matrix import LayerCandidate, PistonOrthoMatrixService


class TestBrassExpRegistry(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "registry.sqlite"
        self.vault = BrassWalVault(self.db_path)
        self.ortho = PistonOrthoMatrixService(initial_config_hash="seed-v1")
        self.breaker = LappingCapBreakerService(initial_config_hash="seed-v1")
        self.ledger = PistonAbLedgerService(self.vault, initial_config_hash="seed-v1")
        self.registry = BrassExpRegistryService(
            vault=self.vault,
            ortho_matrix=self.ortho,
            cap_breaker=self.breaker,
            ab_ledger=self.ledger,
        )

    def tearDown(self) -> None:
        self.vault.close()
        self.tmp.cleanup()

    def test_publish_and_version_increment(self) -> None:
        r1 = self.registry.publish_experiment(
            exp_id="EXP_MONEL",
            layer_id="monel_clearance_layer",
            control_arm="ctrl_paste",
            payload={"slot_start": 0, "slot_end": 5000},
            expected_version=0,
        )
        self.assertEqual(r1.snapshot.version, 1)
        r2 = self.registry.publish_experiment(
            exp_id="EXP_MONEL",
            layer_id="monel_clearance_layer",
            control_arm="ctrl_paste",
            payload={"slot_start": 0, "slot_end": 8000},
            expected_version=1,
        )
        self.assertEqual(r2.snapshot.version, 2)
        self.assertNotEqual(r1.new_config_hash, r2.new_config_hash)

    def test_optimistic_lock_rejects_stale_expected_version(self) -> None:
        self.registry.publish_experiment(
            exp_id="EXP_MONEL",
            layer_id="monel_clearance_layer",
            control_arm="ctrl_paste",
            payload={"slot_end": 5000},
            expected_version=0,
        )
        with self.assertRaises(VersionConflictError) as ctx:
            self.registry.publish_experiment(
                exp_id="EXP_MONEL",
                layer_id="monel_clearance_layer",
                control_arm="ctrl_paste",
                payload={"slot_end": 9000},
                expected_version=0,
            )
        self.assertEqual(ctx.exception.expected_version, 0)
        self.assertEqual(ctx.exception.actual_version, 1)

    def test_trip_circuit_breaker_updates_status_and_broadcasts_invalidation(self) -> None:
        pub = self.registry.publish_experiment(
            exp_id="EXP_MONEL",
            layer_id="monel_clearance_layer",
            control_arm="ctrl_paste",
            payload={"slot_end": 5000},
            expected_version=0,
        )
        self.ortho.arbitrate_layers(
            request_id="W1",
            piston_alloy="monel",
            candidates=[
                LayerCandidate(
                    layer_id="monel_clearance_layer",
                    alloy_scope="monel",
                    mutex_domain="piston_clearance_bench",
                    priority_rank=100,
                    spec_weight=0.9,
                    exp_id="EXP_MONEL",
                    assigned_arm="treat_slurry",
                    tech_pool=("LUTHIER-WEN",),
                )
            ],
            mutex_rules=(),
        )
        self.breaker.evaluate_breaker(
            "EXP_MONEL",
            "ctrl_paste",
            [ReworkEvent("E1", "EXP_MONEL", "treat_slurry", "2026-11-10T00:00:00Z", 0.2, False)],
            "2026-11-20T00:00:00Z",
        )
        self.ledger.summary_by_config()
        self.assertEqual(self.ortho.cache_size, 1)
        self.assertEqual(self.breaker.cache_size, 1)
        self.assertEqual(self.ledger.cache_size, 1)

        tripped = self.registry.trip_circuit_breaker(
            exp_id="EXP_MONEL",
            expected_version=pub.snapshot.version,
            trigger_reason="REWORK_RATE_BREACH",
        )
        self.assertEqual(tripped.snapshot.status, "TRIPPED")
        self.assertEqual(tripped.snapshot.version, 2)
        self.assertEqual(self.ortho.cache_size, 0)
        self.assertEqual(self.breaker.cache_size, 0)
        self.assertEqual(self.ledger.cache_size, 0)
        self.assertEqual(self.ortho.config_hash, tripped.new_config_hash)
        self.assertEqual(self.breaker.config_hash, tripped.new_config_hash)
        self.assertEqual(self.ledger.config_hash, tripped.new_config_hash)

    def test_rollback_restores_prior_version_and_invalidates_caches(self) -> None:
        self.registry.publish_experiment(
            exp_id="EXP_MONEL",
            layer_id="monel_clearance_layer",
            control_arm="ctrl_paste",
            payload={"slot_end": 5000},
            expected_version=0,
        )
        self.registry.trip_circuit_breaker("EXP_MONEL", expected_version=1, trigger_reason="SPIKE")
        rolled = self.registry.rollback_experiment(
            exp_id="EXP_MONEL",
            target_version=1,
            expected_version=2,
            reason="manual_restore_after_fix",
        )
        self.assertEqual(rolled.snapshot.version, 3)
        self.assertEqual(rolled.snapshot.status, "ACTIVE")
        self.assertEqual(rolled.snapshot.payload["slot_end"], 5000)
        self.assertEqual(self.ortho.config_hash, rolled.new_config_hash)

    def test_invalidation_events_persisted_in_sqlite(self) -> None:
        self.registry.publish_experiment(
            exp_id="EXP_MONEL",
            layer_id="monel_clearance_layer",
            control_arm="ctrl_paste",
            payload={"slot_end": 5000},
            expected_version=0,
        )
        events = self.registry.list_invalidation_events("EXP_MONEL")
        targets = {e["target_module"] for e in events}
        self.assertEqual(targets, {"piston_ortho_matrix", "lapping_cap_breaker", "piston_ab_ledger"})

    def test_wal_immediate_persistence_reopen_from_disk(self) -> None:
        self.registry.publish_experiment(
            exp_id="EXP_PERSIST",
            layer_id="monel_clearance_layer",
            control_arm="ctrl_paste",
            payload={"slot_end": 4000},
            expected_version=0,
        )
        self.vault.close()

        reopened_vault = BrassWalVault(self.db_path)
        try:
            reopened_reg = BrassExpRegistryService(reopened_vault)
            snap = reopened_reg.get_active("EXP_PERSIST")
            self.assertIsNotNone(snap)
            assert snap is not None
            self.assertEqual(snap.version, 1)
            self.assertEqual(snap.payload["slot_end"], 4000)
        finally:
            reopened_vault.close()
            self.vault = BrassWalVault(":memory:")


if __name__ == "__main__":
    unittest.main()
