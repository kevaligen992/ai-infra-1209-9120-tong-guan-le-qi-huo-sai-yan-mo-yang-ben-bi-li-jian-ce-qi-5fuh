from __future__ import annotations

import contextlib
import io
import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from brass_horn_ab import cli
from brass_horn_ab.pipeline import BrassLappingABPipeline
from brass_horn_ab.server import build_server


class TestEndToEndPipeline(unittest.TestCase):
    def setUp(self) -> None:
        self.repo_root = Path(__file__).resolve().parents[1]
        self.tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_unwritable_db_path_falls_back_to_memory(self) -> None:
        blocker_file = self.tmp_path / "blocker_file"
        blocker_file.write_text("not a directory", encoding="utf-8")
        pipeline = BrassLappingABPipeline(db_path=blocker_file / "nested.sqlite")
        try:
            self.assertTrue(pipeline.vault.status.degraded_to_memory)
            self.assertEqual(pipeline.vault.status.active_target, ":memory:")
            assign_data = json.loads(
                (self.repo_root / "sample_data" / "piston_assign_requests.json").read_text(encoding="utf-8")
            )
            res = pipeline.assign_technician(assign_data["requests"][0])
            self.assertEqual(res["status"], "ASSIGNED")
            self.assertTrue(pipeline.ledger.verify_chain().valid)
        finally:
            pipeline.close()

    def test_nominal_dispatch_to_rework_breaker_trip_and_control_rollback(self) -> None:
        pipeline = BrassLappingABPipeline(db_path=self.tmp_path / "e2e.sqlite")
        try:
            dirty = json.loads(
                (self.repo_root / "sample_data" / "airseal_dirty_breaker.json").read_text(encoding="utf-8")
            )
            assign_data = json.loads(
                (self.repo_root / "sample_data" / "piston_assign_requests.json").read_text(encoding="utf-8")
            )
            first_res = pipeline.assign_technician(assign_data["requests"][0])
            self.assertEqual(first_res["status"], "ASSIGNED")
            initial_hash = pipeline.ortho_matrix.config_hash

            breaker_out = pipeline.evaluate_airseal_and_breaker(
                exp_id=dirty["exp_id"],
                observations_raw=dirty["airseal_observations"],
                expected_weights=dirty["expected_weights"],
                reference_utc=dirty["reference_utc"],
                srm_counts_override=dirty["srm_counts"],
                auto_trip=True,
            )
            self.assertTrue(breaker_out["srm_override"]["srm_detected"])
            self.assertTrue(breaker_out["breaker"]["tripped"])
            self.assertIsNotNone(breaker_out["registry_transition"])
            new_hash = breaker_out["registry_transition"]["new_config_hash"]
            self.assertNotEqual(initial_hash, new_hash)
            self.assertEqual(pipeline.ortho_matrix.config_hash, new_hash)
            self.assertEqual(pipeline.cap_breaker.config_hash, new_hash)
            self.assertEqual(pipeline.ledger.config_hash, new_hash)

            post_trip_req = dict(assign_data["requests"][0])
            post_trip_req["request_id"] = "WO-POST-TRIP-01"
            post_res = pipeline.assign_technician(post_trip_req)
            monel_routing = [
                r for r in post_res["routing_decisions"] if r["exp_id"] == dirty["exp_id"]
            ][0]
            self.assertTrue(monel_routing["is_control_fallback"])
            self.assertEqual(monel_routing["assigned_arm"], dirty["control_arm"])
            self.assertEqual(monel_routing["reason_code"], "BREAKER_TRIPPED_CONTROL")
        finally:
            pipeline.close()

    def test_ood_request_safely_falls_back_to_control(self) -> None:
        pipeline = BrassLappingABPipeline(db_path=self.tmp_path / "ood.sqlite")
        try:
            dirty = json.loads(
                (self.repo_root / "sample_data" / "airseal_dirty_breaker.json").read_text(encoding="utf-8")
            )
            ood_res = pipeline.assign_technician(dirty["ood_request"])
            self.assertEqual(ood_res["status"], "OOD_FALLBACK_TO_CONTROL")
            self.assertTrue(ood_res["ood_probe"]["ood_rejected"])
            self.assertTrue(pipeline.ledger.verify_chain().valid)
        finally:
            pipeline.close()

    def test_cli_demo_and_degraded_subcommands(self) -> None:
        db_demo = str(self.tmp_path / "cli_demo.sqlite")
        db_deg = str(self.tmp_path / "cli_deg.sqlite")
        buf_demo = io.StringIO()
        buf_deg = io.StringIO()
        with contextlib.redirect_stdout(buf_demo):
            rc_demo = cli.main(["--db-path", db_demo, "demo"])
        with contextlib.redirect_stdout(buf_deg):
            rc_deg = cli.main(["--db-path", db_deg, "degraded"])
        self.assertEqual(rc_demo, 0)
        self.assertEqual(rc_deg, 0)
        self.assertEqual(json.loads(buf_demo.getvalue())["mode"], "demo")
        self.assertEqual(json.loads(buf_deg.getvalue())["mode"], "degraded")

    def test_http_server_routes_and_assign_breaker_roundtrip(self) -> None:
        httpd, pipeline = build_server(host="127.0.0.1", port=0, db_path=str(self.tmp_path / "srv.sqlite"))
        port = httpd.server_address[1]
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=3) as resp:
                self.assertEqual(resp.status, 200)
                health = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(health["status"], "ok")

            assign_data = json.loads(
                (self.repo_root / "sample_data" / "piston_assign_requests.json").read_text(encoding="utf-8")
            )
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/v1/brass/assign",
                data=json.dumps(assign_data["requests"][0]).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=3) as resp:
                self.assertEqual(resp.status, 200)
                assigned = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(assigned["status"], "ASSIGNED")

            stale_publish = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/v1/brass/policy/publish",
                data=json.dumps(
                    {
                        "exp_id": "EXP_MONEL_MICRON_FIT",
                        "layer_id": "monel_clearance_layer",
                        "control_arm": "ctrl_standard_paste",
                        "payload": {"slot_start": 0, "slot_end": 5000},
                        "expected_version": 0,
                    }
                ).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with self.assertRaises(urllib.error.HTTPError) as http_err:
                urllib.request.urlopen(stale_publish, timeout=3)
            self.assertEqual(http_err.exception.code, 409)

            export_path = str(self.tmp_path / "api_export.json")
            export_req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/v1/brass/ledger/export",
                data=json.dumps({"output_path": export_path}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(export_req, timeout=3) as resp:
                self.assertEqual(resp.status, 200)
                exported = json.loads(resp.read().decode("utf-8"))
                self.assertTrue(exported["chain_verified"])
                self.assertTrue(Path(export_path).is_file())
        finally:
            httpd.shutdown()
            httpd.server_close()
            pipeline.close()

    def test_ledger_verification_and_atomic_export_after_full_pipeline(self) -> None:
        pipeline = BrassLappingABPipeline(db_path=self.tmp_path / "export.sqlite")
        try:
            assign_data = json.loads(
                (self.repo_root / "sample_data" / "piston_assign_requests.json").read_text(encoding="utf-8")
            )
            for item in assign_data["requests"]:
                pipeline.assign_technician(item)
            export_file = self.tmp_path / "verified_ledger.json"
            res = pipeline.ledger.export_atomic_json(export_file)
            self.assertTrue(res.chain_verified)
            self.assertEqual(res.entry_count, len(assign_data["requests"]))
            self.assertTrue(export_file.is_file())
        finally:
            pipeline.close()


if __name__ == "__main__":
    unittest.main()
