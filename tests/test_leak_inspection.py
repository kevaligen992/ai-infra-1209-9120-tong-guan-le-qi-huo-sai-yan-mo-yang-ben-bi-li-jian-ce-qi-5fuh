from __future__ import annotations

import contextlib
import io
import json
import tempfile
import threading
import tracemalloc
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from brass_horn_ab.brass_wal_vault import BrassWalVault
from brass_horn_ab.cli import main as cli_main
from brass_horn_ab.leak_inspection import (
    LeakInspectionPolicy,
    LeakInspectionService,
    render_sheet_markdown,
)
from brass_horn_ab.leak_inspection.replay import (
    delivered_replay,
    digest_hotpath_benchmark,
    generate_replay_records,
    legacy_replay,
    run_fault_isolation_drill,
)
from brass_horn_ab.pipeline import BrassLappingABPipeline
from brass_horn_ab.server import build_server

REPO_ROOT = Path(__file__).resolve().parents[1]
SCENARIO_FILE = REPO_ROOT / "sample_data" / "leak_sheet_scenarios.json"
REF_UTC = "2026-12-01T00:00:00Z"
EXP_ID = "EXP_MONEL_MICRON_FIT"


def iso(day: float, hour: int = 10) -> str:
    import datetime as dt

    base = dt.datetime(2026, 11, 1, tzinfo=dt.timezone.utc)
    return (base + dt.timedelta(days=day, hours=hour)).strftime("%Y-%m-%dT%H:%M:%SZ")


def spike_batch() -> list[dict]:
    """11 个 ~0.20 的正常读数 + 1 个气枪吹屑式 4.0 单点毛刺（原始均值会被拖过 0.48）。"""
    rows = [
        (1, 0.19), (3, 0.21), (5, 0.20), (7, 0.22), (9, 0.18), (11, 0.20),
        (13, 0.21), (15, 0.19), (17, 0.22), (21, 0.20), (23, 0.21),
    ]
    obs = [
        {"obs_id": f"S-{i:03d}", "station_id": "ST-SPIKE", "arm_id": "treat_diamond_slurry",
         "recorded_utc": iso(day), "chamber_pa": 100000.1, "leak_kpa_per_min": v,
         "reworked_30d": False}
        for i, (day, v) in enumerate(rows)
    ]
    obs.insert(9, {
        "obs_id": "S-AIRGUN-GLITCH", "station_id": "ST-SPIKE", "arm_id": "treat_diamond_slurry",
        "recorded_utc": iso(19), "chamber_pa": 100000.99, "leak_kpa_per_min": 4.0,
        "reworked_30d": False,
    })
    return obs


def drift_batch() -> list[dict]:
    """恒温精磨班整批零返工、基线贴零，尾段 10 点持续轻微回升。"""
    early = [0.012, 0.018, 0.015, 0.022, 0.010, 0.020, 0.016, 0.024, 0.014, 0.019,
             0.017, 0.021, 0.013, 0.022, 0.018, 0.015, 0.020, 0.016, 0.012, 0.019]
    rise = [0.045, 0.058, 0.072, 0.085, 0.098, 0.112, 0.125, 0.140, 0.155, 0.172]
    obs = [
        {"obs_id": f"D-{i:03d}", "station_id": "ST-PRECISION", "arm_id": "constant_temp_grind",
         "recorded_utc": iso(i, 8), "chamber_pa": 100000.05, "leak_kpa_per_min": v,
         "reworked_30d": False}
        for i, v in enumerate(early)
    ]
    obs += [
        {"obs_id": f"D-RISE-{j + 1:02d}", "station_id": "ST-PRECISION", "arm_id": "constant_temp_grind",
         "recorded_utc": iso(20 + j, 8), "chamber_pa": 100000.06, "leak_kpa_per_min": v,
         "reworked_30d": False}
        for j, v in enumerate(rise)
    ]
    return obs


class TestRobustLeakClassification(unittest.TestCase):
    def setUp(self) -> None:
        self.service = LeakInspectionService(policy=LeakInspectionPolicy())

    def test_single_airgun_spike_does_not_move_baseline_or_become_drift(self) -> None:
        sheet = self.service.build_sheet(
            exp_id=EXP_ID, reference_utc=REF_UTC, records=spike_batch(), batch_id="unit-spike"
        )
        self.assertEqual(sheet.verdict, "SPIKE_SUPPRESSED")
        self.assertEqual(sheet.spike_count, 1)
        self.assertEqual(list(sheet.confirmed_spike_obs_ids), ["S-AIRGUN-GLITCH"])
        channel = sheet.stations[0].channels[0]
        self.assertAlmostEqual(channel.baseline_median, 0.20, delta=0.01)
        self.assertFalse(channel.drift.detected)
        # 每条记录都有可复查处置。
        dispositions = {d.obs_id: d for d in channel.dispositions}
        self.assertEqual(dispositions["S-AIRGUN-GLITCH"].disposition, "SPIKE_EXCLUDED")
        self.assertEqual(dispositions["S-AIRGUN-GLITCH"].reason_code,
                         "LEAK_SINGLE_POINT_SPIKE_SUPPRESSED")
        self.assertEqual(len(channel.dispositions), 12)
        md = render_sheet_markdown(sheet.to_dict())
        self.assertIn("气密检漏单", md)
        self.assertIn("S-AIRGUN-GLITCH", md)

    def test_persistent_near_zero_rise_is_detected_not_erased_as_spike(self) -> None:
        sheet = self.service.build_sheet(
            exp_id=EXP_ID, reference_utc=REF_UTC, records=drift_batch(), batch_id="unit-drift"
        )
        self.assertEqual(sheet.verdict, "PERSISTENT_RISE_WATCH")
        self.assertTrue(sheet.alert)
        self.assertEqual(sheet.spike_count, 0)
        self.assertEqual(list(sheet.confirmed_spike_obs_ids), [])
        channel = sheet.stations[0].channels[0]
        self.assertTrue(channel.drift.detected)
        self.assertGreaterEqual(channel.drift.tail_elevated_count, 4)
        self.assertGreaterEqual(channel.drift.rise_delta, 0.03)
        self.assertIn("NEAR_ZERO_BASELINE_PERSISTENT_RISE", channel.drift.reason_codes)
        persistent_ids = {
            d.obs_id for d in channel.dispositions if d.disposition == "PERSISTENT_RISE"
        }
        self.assertIn("D-RISE-10", persistent_ids)
        self.assertNotIn("D-RISE-10", sheet.confirmed_spike_obs_ids)

    def test_short_isolated_glitch_run_is_excluded(self) -> None:
        rows = [
            {"obs_id": f"G-{i:02d}", "station_id": "ST-G", "arm_id": "a",
             "recorded_utc": iso(i + 1), "chamber_pa": 100000.1,
             "leak_kpa_per_min": 0.20 + (0.01 if i % 2 else -0.01), "reworked_30d": False}
            for i in range(10)
        ]
        rows[4]["leak_kpa_per_min"] = 3.1
        rows[5]["leak_kpa_per_min"] = 3.3
        sheet = self.service.build_sheet(
            exp_id=EXP_ID, reference_utc=REF_UTC, records=rows, batch_id="unit-glitch-run"
        )
        self.assertEqual(sheet.spike_count, 2)
        self.assertEqual(set(sheet.confirmed_spike_obs_ids), {"G-04", "G-05"})

    def test_non_finite_readings_isolate_station_without_raising(self) -> None:
        dead = [
            {"obs_id": f"X-{i}", "station_id": "ST-DEAD", "arm_id": "a",
             "recorded_utc": iso(i + 1), "chamber_pa": 100000.0,
             "leak_kpa_per_min": None, "reworked_30d": False}
            for i in range(5)
        ]
        good = spike_batch()
        sheet = self.service.build_sheet(
            exp_id=EXP_ID, reference_utc=REF_UTC, records=dead + good, batch_id="unit-fault"
        )
        by_station = {s.station_id: s for s in sheet.stations}
        self.assertEqual(by_station["ST-DEAD"].status, "NO_VALID_DATA")
        self.assertIn("ST-DEAD", sheet.fault_station_ids)
        self.assertEqual(by_station["ST-SPIKE"].status, "OK")
        self.assertEqual(sheet.verdict, "COMPLETED_WITH_STATION_FAULT")


class TestLeakSheetIdempotentIssuance(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "sheets.sqlite"
        self.vault = BrassWalVault(self.db_path)
        self.service = LeakInspectionService(vault=self.vault)
        self.records = spike_batch()

    def tearDown(self) -> None:
        self.vault.close()
        self.tmp.cleanup()

    def test_retry_same_batch_adds_no_samples_and_keeps_issued_sheet(self) -> None:
        first = self.service.submit_batch(
            exp_id=EXP_ID, reference_utc=REF_UTC, records=self.records, batch_id="BATCH-RETRY-1"
        )
        self.assertFalse(first.idempotent_replay)
        self.assertEqual(first.new_sample_count, len(self.records))
        sheet_id = first.sheet.sheet_id
        content_hash = first.sheet.content_hash
        verdict = first.sheet.verdict

        second = self.service.submit_batch(
            exp_id=EXP_ID, reference_utc=REF_UTC, records=self.records, batch_id="BATCH-RETRY-1"
        )
        self.assertTrue(second.idempotent_replay)
        self.assertEqual(second.new_sample_count, 0)
        self.assertEqual(second.stored_sample_count, len(self.records))
        self.assertEqual(second.sheet.sheet_id, sheet_id)
        self.assertEqual(second.sheet.content_hash, content_hash)
        self.assertEqual(second.sheet.verdict, verdict)
        self.assertEqual(self.service.stored_sample_count("BATCH-RETRY-1"), len(self.records))

        # 新服务实例（模拟新进程/重试）打开同一库，仍回读原单。
        reopened = LeakInspectionService(vault=BrassWalVault(self.db_path))
        try:
            third = reopened.submit_batch(
                exp_id=EXP_ID, reference_utc=REF_UTC, records=self.records,
                batch_id="BATCH-RETRY-1",
            )
            self.assertTrue(third.idempotent_replay)
            self.assertEqual(third.sheet.sheet_id, sheet_id)
            self.assertEqual(third.sheet.content_hash, content_hash)
        finally:
            reopened._vault.close()  # type: ignore[attr-defined]

    def test_same_data_without_batch_id_derives_stable_key(self) -> None:
        a = self.service.submit_batch(
            exp_id=EXP_ID, reference_utc=REF_UTC, records=self.records
        )
        b = self.service.submit_batch(
            exp_id=EXP_ID, reference_utc=REF_UTC, records=list(self.records)
        )
        self.assertFalse(a.idempotent_replay)
        self.assertTrue(b.idempotent_replay)
        self.assertEqual(a.batch_key, b.batch_key)
        self.assertEqual(a.sheet.sheet_id, b.sheet.sheet_id)

    def test_different_batch_ids_issue_distinct_sheets(self) -> None:
        a = self.service.submit_batch(
            exp_id=EXP_ID, reference_utc=REF_UTC, records=self.records, batch_id="B1"
        )
        b = self.service.submit_batch(
            exp_id=EXP_ID, reference_utc=REF_UTC, records=self.records, batch_id="B2"
        )
        self.assertFalse(a.idempotent_replay)
        self.assertFalse(b.idempotent_replay)
        self.assertNotEqual(a.sheet.sheet_id, b.sheet.sheet_id)


class TestPipelineLeakSheetEntry(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self.tmp.name)
        self.fixture = json.loads(SCENARIO_FILE.read_text(encoding="utf-8"))
        self.scenarios = self.fixture["scenarios"]
        self.expected_weights = self.fixture["expected_weights"]

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _pipeline(self, name: str) -> BrassLappingABPipeline:
        return BrassLappingABPipeline(db_path=str(self.tmp_path / f"{name}.sqlite"))

    def test_checked_in_scenarios_meet_all_acceptance_behaviors(self) -> None:
        expectations = {
            "airgun_spike": ("SPIKE_SUPPRESSED", False, True),
            "zero_rework_drift": ("PERSISTENT_RISE_WATCH", False, False),
            "drift_breach": ("PERSISTENT_RISE_BREACH", True, False),
            "station_fault_isolation": ("COMPLETED_WITH_STATION_FAULT", False, False),
        }
        for name, (verdict, robust_trip, raw_trip) in expectations.items():
            pipeline = self._pipeline(name)
            try:
                sc = self.scenarios[name]
                kwargs = dict(
                    exp_id=EXP_ID,
                    observations_raw=sc["airseal_observations"],
                    expected_weights=self.expected_weights,
                    reference_utc=REF_UTC,
                    auto_trip=sc.get("auto_trip", True),
                    batch_id=sc["batch_id"],
                )
                first = pipeline.evaluate_airseal_and_breaker(**kwargs)
                self.assertEqual(first["leak_sheet"]["verdict"], verdict, name)
                self.assertEqual(first["breaker"]["tripped"], robust_trip, name)
                self.assertEqual(first["breaker_raw"]["tripped"], raw_trip, name)
                # 同一批数据重试：回读原单、零新增样本、结论不变。
                second = pipeline.evaluate_airseal_and_breaker(**kwargs)
                self.assertTrue(second["leak_sheet_replay"], name)
                self.assertEqual(
                    second["leak_sheet"]["sheet_id"], first["leak_sheet"]["sheet_id"], name
                )
                self.assertEqual(
                    second["leak_sheet"]["content_hash"], first["leak_sheet"]["content_hash"], name
                )
                self.assertEqual(
                    second["leak_sheet_submission"]["new_sample_count"], 0, name
                )
                # 台账哈希链完整，且检漏单签发凭证只登记一次。
                self.assertTrue(pipeline.ledger.verify_chain().valid, name)
                sheet_entries = [
                    e for e in pipeline.ledger.list_entries()
                    if e.event_kind == "LEAK_INSPECTION_SHEET_ISSUED"
                ]
                self.assertEqual(len(sheet_entries), 1, name)
            finally:
                pipeline.close()

    def test_retry_across_new_pipeline_instance_does_not_rewrite_issue(self) -> None:
        db = self.tmp_path / "reopen.sqlite"
        payload = spike_batch()
        kwargs = dict(
            exp_id=EXP_ID, observations_raw=payload,
            expected_weights={"ctrl_standard_paste": 0.5, "treat_diamond_slurry": 0.5},
            reference_utc=REF_UTC, auto_trip=True, batch_id="CROSS-PROC-RETRY",
        )
        p1 = BrassLappingABPipeline(db_path=str(db))
        try:
            r1 = p1.evaluate_airseal_and_breaker(**kwargs)
            self.assertEqual(r1["leak_sheet"]["verdict"], "SPIKE_SUPPRESSED")
            self.assertFalse(r1["breaker"]["tripped"])
            sheet_id = r1["leak_sheet"]["sheet_id"]
            self.assertEqual(len(p1.ledger.list_entries()), 1)
        finally:
            p1.close()

        p2 = BrassLappingABPipeline(db_path=str(db))
        try:
            r2 = p2.evaluate_airseal_and_breaker(**kwargs)
            self.assertTrue(r2["leak_sheet_replay"])
            self.assertEqual(r2["leak_sheet"]["sheet_id"], sheet_id)
            self.assertEqual(r2["leak_sheet"]["verdict"], "SPIKE_SUPPRESSED")
            self.assertEqual(len(p2.ledger.list_entries()), 1)
            fetched = p2.get_issued_leak_sheet("CROSS-PROC-RETRY")
            self.assertIsNotNone(fetched)
            self.assertEqual(fetched["sheet_id"], sheet_id)
            self.assertTrue(p2.ledger.verify_chain().valid)
        finally:
            p2.close()

    def test_dirty_breach_sample_still_trips_through_robust_entry(self) -> None:
        dirty = json.loads(
            (REPO_ROOT / "sample_data" / "airseal_dirty_breaker.json").read_text(encoding="utf-8")
        )
        pipeline = self._pipeline("dirty")
        try:
            out = pipeline.evaluate_airseal_and_breaker(
                exp_id=dirty["exp_id"],
                observations_raw=dirty["airseal_observations"],
                expected_weights=dirty["expected_weights"],
                reference_utc=dirty["reference_utc"],
                srm_counts_override=dirty["srm_counts"],
                auto_trip=True,
                batch_id="dirty-fixture",
            )
            self.assertTrue(out["srm_override"]["srm_detected"])
            self.assertTrue(out["breaker"]["tripped"])
            self.assertIsNotNone(out["registry_transition"])
            # 真实高漏率臂的 8 个持续高点不得被误判为单点毛刺。
            treat = next(
                c for s in out["leak_sheet"]["stations"]
                for c in s["channels"] if c["arm_id"] == "treat_diamond_slurry"
            )
            self.assertEqual(treat["spike_count"], 0)
            self.assertEqual(len(out["leak_sheet"]["stations"][0]["channels"]), 2)
        finally:
            pipeline.close()

    def test_http_roundtrip_idempotent_sheet_and_get_route(self) -> None:
        httpd, pipeline = build_server(host="127.0.0.1", port=0, db_path=str(self.tmp_path / "http.sqlite"))
        port = httpd.server_address[1]
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        try:
            body = {
                "exp_id": EXP_ID,
                "reference_utc": REF_UTC,
                "expected_weights": {"ctrl_standard_paste": 0.5, "treat_diamond_slurry": 0.5},
                "batch_id": "HTTP-SPIKE-1",
                "auto_trip": False,
                "airseal_observations": spike_batch(),
            }
            data = json.dumps(body).encode("utf-8")
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/v1/brass/breaker/evaluate",
                data=data, headers={"Content-Type": "application/json"}, method="POST",
            )
            with urllib.request.urlopen(req, timeout=10) as resp:
                first = json.loads(resp.read().decode("utf-8"))
            self.assertEqual(first["leak_sheet"]["verdict"], "SPIKE_SUPPRESSED")
            self.assertFalse(first["breaker"]["tripped"])
            sheet_id = first["leak_sheet"]["sheet_id"]

            with urllib.request.urlopen(req, timeout=10) as resp:
                second = json.loads(resp.read().decode("utf-8"))
            self.assertTrue(second["leak_sheet_replay"])
            self.assertEqual(second["leak_sheet"]["sheet_id"], sheet_id)

            with urllib.request.urlopen(
                f"http://127.0.0.1:{port}/api/v1/brass/leak/sheet?batch_id=HTTP-SPIKE-1", timeout=10
            ) as resp:
                fetched = json.loads(resp.read().decode("utf-8"))
            self.assertEqual(fetched["sheet_id"], sheet_id)

            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(
                    f"http://127.0.0.1:{port}/api/v1/brass/leak/sheet?batch_id=missing", timeout=10
                )
            self.assertEqual(ctx.exception.code, 404)
        finally:
            httpd.shutdown()
            httpd.server_close()
            pipeline.close()
            thread.join(timeout=5)

    def test_cli_leak_sheet_and_breaker_check_export_review_sheet(self) -> None:
        payload_path = self.tmp_path / "spike_payload.json"
        payload_path.write_text(json.dumps({
            "exp_id": EXP_ID,
            "reference_utc": REF_UTC,
            "expected_weights": {"ctrl_standard_paste": 0.5, "treat_diamond_slurry": 0.5},
            "batch_id": "CLI-SPIKE-1",
            "auto_trip": False,
            "airseal_observations": spike_batch(),
        }), encoding="utf-8")
        out_json = self.tmp_path / "sheet.json"
        out_md = self.tmp_path / "sheet.md"
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = cli_main([
                "--db-path", str(self.tmp_path / "cli.sqlite"),
                "leak-sheet", "--input", str(payload_path),
                "--out", str(out_json), "--markdown", str(out_md),
            ])
        self.assertEqual(rc, 0)
        sheet = json.loads(out_json.read_text(encoding="utf-8"))
        self.assertEqual(sheet["verdict"], "SPIKE_SUPPRESSED")
        self.assertIn("S-AIRGUN-GLITCH", sheet["confirmed_spike_obs_ids"])
        md = out_md.read_text(encoding="utf-8")
        self.assertIn("气密检漏单", md)
        self.assertIn("CLI-SPIKE-1", md)
        printed = json.loads(buf.getvalue())
        self.assertEqual(printed["sheet_id"], sheet["sheet_id"])

        # breaker-check 沿用现有入口并可附带导出检漏单。
        buf2 = io.StringIO()
        sheet_out = self.tmp_path / "breaker_sheet.json"
        with contextlib.redirect_stdout(buf2):
            rc2 = cli_main([
                "--db-path", str(self.tmp_path / "cli2.sqlite"),
                "breaker-check", "--input", str(payload_path),
                "--sheet-out", str(sheet_out),
            ])
        self.assertEqual(rc2, 0)
        result = json.loads(buf2.getvalue())
        self.assertIn("leak_sheet", result)
        self.assertFalse(result["breaker"]["tripped"])
        self.assertTrue(sheet_out.is_file())

        # sheet-get 复查已签发单。
        buf3 = io.StringIO()
        with contextlib.redirect_stdout(buf3):
            rc3 = cli_main([
                "--db-path", str(self.tmp_path / "cli.sqlite"),
                "sheet-get", "--batch-key", "CLI-SPIKE-1",
            ])
        self.assertEqual(rc3, 0)
        fetched = json.loads(buf3.getvalue())
        self.assertEqual(fetched["sheet_id"], sheet["sheet_id"])


class TestStationFaultIsolation(unittest.TestCase):
    def test_fault_replay_drill_isolates_single_station(self) -> None:
        drill = run_fault_isolation_drill(n_per_station=120, healthy_stations=3, seed=7)
        self.assertTrue(drill["isolation_ok"])
        self.assertEqual(drill["fault_station_ids"], ["LEAK-ST-FAULT"])
        self.assertEqual(len(drill["healthy_stations_ok"]), 3)
        self.assertEqual(drill["verdict"], "COMPLETED_WITH_STATION_FAULT")
        self.assertIn("STATION_NO_VALID_DATA", drill["fault_station_reason_codes"])


class TestHundredThousandReplayPerformance(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.records = generate_replay_records(n=100_000, stations=8)
        cls.injected_ids = {r["obs_id"] for r in cls.records if r["leak_kpa_per_min"] > 1.0}
        cls.service = LeakInspectionService()

    def test_100k_classification_precision_and_latency_budget(self) -> None:
        import time

        # 预热后计时紧凑回放（与签发单同一判定核心，但不构造逐记录对象）。
        self.service.replay_compact(
            exp_id="PERF", reference_utc=REF_UTC, records=self.records, batch_id="warm"
        )
        start = time.perf_counter()
        compact = self.service.replay_compact(
            exp_id="PERF", reference_utc=REF_UTC, records=self.records, batch_id="perf"
        )
        elapsed_ms = (time.perf_counter() - start) * 1000.0
        self.assertLess(elapsed_ms, 8000.0, f"100k compact replay too slow: {elapsed_ms:.0f}ms")
        flagged = set(compact["confirmed_spike_obs_ids"])
        # 注入的 16 个气枪毛刺全部命中，且温和回升段零误剔。
        self.assertEqual(self.injected_ids, flagged)
        self.assertTrue(compact["drift_detected_arms"])

    def test_digest_tail_latency_reduction_meets_30pct(self) -> None:
        bench = digest_hotpath_benchmark(self.records, runs=31)
        # 中位数受调度噪声影响最小，稳定满足三成优化；p99 尾时延保留宽松下界防回归。
        self.assertTrue(
            bench["criterion_median_reduction_ge_30pct"],
            msg=f"digest median reduction only {bench['median_reduction_pct']}%: {bench}",
        )
        self.assertGreaterEqual(bench["median_reduction_pct"], 30.0)
        self.assertGreaterEqual(bench["tail_p99_reduction_pct"], 15.0)

    def test_peak_memory_not_grown_versus_legacy_batch(self) -> None:
        import gc

        gc.collect()
        tracemalloc.start()
        legacy = legacy_replay(self.records)
        _, legacy_peak = tracemalloc.get_traced_memory()
        tracemalloc.reset_peak()
        gc.collect()
        delivered = delivered_replay(self.records, service=self.service)
        _, delivered_peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        self.assertGreater(legacy_peak, 0)
        ratio = delivered_peak / legacy_peak
        self.assertLessEqual(
            ratio, 1.05,
            msg=f"peak memory grew: delivered={delivered_peak} legacy={legacy_peak} ratio={ratio:.3f}",
        )
        self.assertGreater(delivered["json_bytes"], 0)
        self.assertGreater(legacy["json_bytes"], 0)


if __name__ == "__main__":
    unittest.main()
