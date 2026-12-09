from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from brass_horn_ab.brass_wal_vault import BrassWalVault
from brass_horn_ab.piston_ab_ledger import (
    LedgerTamperError,
    PistonAbLedgerService,
)


class TestPistonAbLedger(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.vault = BrassWalVault(Path(self.tmp.name) / "ledger.sqlite")
        self.ledger = PistonAbLedgerService(self.vault, initial_config_hash="cfg-v1")

    def tearDown(self) -> None:
        self.vault.close()
        self.tmp.cleanup()

    def test_hash_chain_links_prev_and_entry_hashes(self) -> None:
        e1 = self.ledger.append_entry("E1", "ORTHO_ASSIGNMENT", {"tech": "LUTHIER-WEN"})
        e2 = self.ledger.append_entry("E2", "BREAKER_TRIP_ROLLBACK", {"exp_id": "EXP_MONEL"})
        self.assertEqual(e1.prev_hash, "0" * 64)
        self.assertEqual(e2.prev_hash, e1.entry_hash)
        report = self.ledger.verify_chain()
        self.assertTrue(report.valid)
        self.assertEqual(report.checked_count, 2)
        self.assertEqual(report.head_hash, e2.entry_hash)

    def test_append_idempotent_for_duplicate_entry_id(self) -> None:
        first = self.ledger.append_entry("E-DUP", "ORTHO_ASSIGNMENT", {"tech": "LUTHIER-WEN"})
        second = self.ledger.append_entry("E-DUP", "ORTHO_ASSIGNMENT", {"tech": "LUTHIER-ZHAO"})
        self.assertEqual(first.seq_no, second.seq_no)
        self.assertEqual(first.entry_hash, second.entry_hash)
        self.assertEqual(len(self.ledger.list_entries()), 1)

    def test_tamper_detection_catches_payload_modification(self) -> None:
        self.ledger.append_entry("E1", "ORTHO_ASSIGNMENT", {"tech": "LUTHIER-WEN"})
        self.ledger.append_entry("E2", "ORTHO_ASSIGNMENT", {"tech": "LUTHIER-ZHAO"})
        self.vault.run_immediate(
            lambda conn: conn.execute(
                "UPDATE piston_ab_ledger_entries SET payload_json = ? WHERE seq_no = 1",
                ('{"tech":"TAMPERED"}',),
            )
        )
        report = self.ledger.verify_chain()
        self.assertFalse(report.valid)
        self.assertEqual(report.broken_seq, 1)
        self.assertEqual(report.reason, "ENTRY_HASH_TAMPERED")
        with self.assertRaises(LedgerTamperError):
            self.ledger.export_atomic_json(Path(self.tmp.name) / "blocked.json")

    def test_tamper_detection_catches_prev_hash_or_gap(self) -> None:
        self.ledger.append_entry("E1", "ORTHO_ASSIGNMENT", {"tech": "LUTHIER-WEN"})
        self.ledger.append_entry("E2", "ORTHO_ASSIGNMENT", {"tech": "LUTHIER-ZHAO"})
        self.vault.run_immediate(
            lambda conn: conn.execute("DELETE FROM piston_ab_ledger_entries WHERE seq_no = 1")
        )
        report = self.ledger.verify_chain()
        self.assertFalse(report.valid)
        self.assertEqual(report.broken_seq, 2)

    def test_atomic_json_export_succeeds_on_valid_chain(self) -> None:
        self.ledger.append_entry("E1", "ORTHO_ASSIGNMENT", {"tech": "LUTHIER-WEN"})
        out_path = Path(self.tmp.name) / "exports" / "ab_ledger.json"
        res = self.ledger.export_atomic_json(out_path)
        self.assertTrue(res.chain_verified)
        self.assertEqual(res.entry_count, 1)
        self.assertTrue(out_path.is_file())
        parsed = json.loads(out_path.read_text(encoding="utf-8"))
        self.assertEqual(parsed["entry_count"], 1)
        self.assertEqual(parsed["head_hash"], res.head_hash)

    def test_summary_cache_invalidated_on_config_hash_change(self) -> None:
        self.ledger.append_entry("E1", "ORTHO_ASSIGNMENT", {"tech": "LUTHIER-WEN"})
        s1 = self.ledger.summary_by_config()
        s2 = self.ledger.summary_by_config()
        self.assertFalse(s1["cache_hit"])
        self.assertTrue(s2["cache_hit"])
        cleared = self.ledger.invalidate_cache("cfg-v2", reason="policy_publish")
        self.assertEqual(cleared, 1)
        s3 = self.ledger.summary_by_config()
        self.assertFalse(s3["cache_hit"])
        self.assertEqual(s3["config_hash"], "cfg-v2")


if __name__ == "__main__":
    unittest.main()
