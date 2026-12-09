from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Sequence

from .brass_req_router import ArmSpec, ExperimentWindowSpec
from .leak_inspection import render_sheet_markdown
from .leak_inspection.replay import benchmark_replay, run_fault_isolation_drill
from .pipeline import BrassLappingABPipeline


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _write_review_sheet(result: dict[str, object], sheet_out: str, sheet_md: str) -> None:
    sheet = result.get("leak_sheet")
    if not isinstance(sheet, dict):
        return
    if sheet_out:
        out_path = Path(sheet_out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(sheet, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    if sheet_md:
        md_path = Path(sheet_md)
        md_path.parent.mkdir(parents=True, exist_ok=True)
        md_path.write_text(render_sheet_markdown(sheet), encoding="utf-8")


def _batch_id_from_raw(raw: dict[str, object]) -> str | None:
    for key in ("batch_id", "submission_id", "idempotency_key", "batch_key"):
        value = raw.get(key)
        if value:
            return str(value)
    return None


def _run_demo(pipeline: BrassLappingABPipeline) -> dict[str, object]:
    root = _repo_root()
    assign_data = json.loads((root / "sample_data" / "piston_assign_requests.json").read_text(encoding="utf-8"))
    eval_data = json.loads((root / "sample_data" / "horn_ab_eval.json").read_text(encoding="utf-8"))

    assignments = [pipeline.assign_technician(req) for req in assign_data["requests"]]
    uplift = pipeline.evaluate_uplift(eval_data["control_records"], eval_data["treatment_records"])
    extreme_cal = [
        pipeline.uplift_eval.calibrate_logits(vec).to_dict()
        for vec in eval_data.get("extreme_logit_vectors", [])
    ]
    return {
        "mode": "demo",
        "assignments": assignments,
        "uplift": uplift,
        "extreme_logit_calibration": extreme_cal,
        "status": pipeline.status_snapshot(),
    }


def _run_degraded(pipeline: BrassLappingABPipeline) -> dict[str, object]:
    root = _repo_root()
    dirty = json.loads((root / "sample_data" / "airseal_dirty_breaker.json").read_text(encoding="utf-8"))

    overlap_specs = [
        ExperimentWindowSpec(
            exp_id=str(item["exp_id"]),
            layer_id="monel_clearance_layer",
            version=int(item["version"]),
            exp_start_utc=str(item["exp_start_utc"]),
            exp_end_utc=str(item["exp_end_utc"]),
            slot_start=int(item["slot_start"]),
            slot_end=int(item["slot_end"]),
            layer_salt="salt-monel-clr-v1",
            control_arm=str(dirty["control_arm"]),
            arms=(
                ArmSpec(arm_id=str(dirty["control_arm"]), weight=0.5, is_control=True),
                ArmSpec(arm_id=str(dirty["treatment_arm"]), weight=0.5),
            ),
        )
        for item in dirty["overlapping_windows"]
    ]
    overlap_report = pipeline.router.detect_window_conflicts(overlap_specs)

    breaker_res = pipeline.evaluate_airseal_and_breaker(
        exp_id=str(dirty["exp_id"]),
        observations_raw=dirty["airseal_observations"],
        expected_weights=dirty["expected_weights"],
        reference_utc=str(dirty["reference_utc"]),
        srm_counts_override=dirty["srm_counts"],
        auto_trip=True,
    )
    ood_res = pipeline.assign_technician(dirty["ood_request"])
    empty_arm_res = pipeline.oos_probe.evaluate_safe_arms(
        control_reworks=[],
        treatment_reworks=[True, False],
        ood_filtered_count=1,
    )
    return {
        "mode": "degraded",
        "window_overlap": overlap_report.to_dict(),
        "airseal_breaker": breaker_res,
        "ood_dispatch": ood_res,
        "empty_arm_safety": empty_arm_res.to_dict(),
        "status": pipeline.status_snapshot(),
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="brass-horn-ab",
        description="Brass instrument piston lapping A/B dispatch and air-seal rework circuit-breaker CLI",
    )
    parser.add_argument("--db-path", default=":memory:", help="SQLite database path (defaults to :memory:)")
    subparsers = parser.add_subparsers(dest="command", required=True)

    subparsers.add_parser("demo", help="Run nominal workshop dispatch and CUPED uplift demo")
    subparsers.add_parser("degraded", help="Run degraded SRM skew, breaker trip, overlap, and OOD demo")

    assign_cmd = subparsers.add_parser("assign", help="Assign technician for a JSON request file")
    assign_cmd.add_argument("--input", required=True, help="Path to JSON request payload")

    breaker_cmd = subparsers.add_parser("breaker-check", help="Evaluate air-seal rework breaker from JSON payload")
    breaker_cmd.add_argument("--input", required=True, help="Path to air-seal observations JSON")
    breaker_cmd.add_argument("--sheet-out", default="", help="Write reviewable leak sheet JSON to this path")
    breaker_cmd.add_argument("--sheet-md", default="", help="Write human-readable leak sheet Markdown to this path")

    sheet_cmd = subparsers.add_parser("leak-sheet", help="Issue (or idempotently replay) a reviewable leak inspection sheet")
    sheet_cmd.add_argument("--input", required=True, help="Path to air-seal observations JSON payload")
    sheet_cmd.add_argument("--out", default="", help="Write the leak sheet JSON to this path")
    sheet_cmd.add_argument("--markdown", default="", help="Write the leak sheet as Markdown to this path")
    sheet_cmd.add_argument("--auto-trip", dest="auto_trip", action="store_true", default=True)
    sheet_cmd.add_argument("--no-auto-trip", dest="auto_trip", action="store_false")

    sheet_get_cmd = subparsers.add_parser("sheet-get", help="Fetch an already issued leak sheet by batch key/id")
    sheet_get_cmd.add_argument("--batch-key", required=True, help="Batch key or explicit batch id")
    sheet_get_cmd.add_argument("--out", default="", help="Write the fetched sheet JSON to this path")

    eval_cmd = subparsers.add_parser("eval", help="Run shifted LogSumExp and CUPED uplift evaluation")
    eval_cmd.add_argument("--input", required=True, help="Path to uplift eval JSON")

    ledger_cmd = subparsers.add_parser("ledger-verify", help="Verify hash chain and optionally export JSON")
    ledger_cmd.add_argument("--export", default="", help="Optional atomic JSON export path")

    bench_cmd = subparsers.add_parser("bench", help="100k-record replay tail-latency and memory benchmark")
    bench_cmd.add_argument("--records", type=int, default=100_000, help="Number of replay records")
    bench_cmd.add_argument("--stations", type=int, default=8, help="Number of leak stations")
    bench_cmd.add_argument("--runs", type=int, default=11, help="Timed replay runs per implementation")

    fault_cmd = subparsers.add_parser("fault-replay", help="Multi-station replay with one faulty station for isolation drill")
    fault_cmd.add_argument("--records", type=int, default=8_000, help="Total healthy-station records")
    fault_cmd.add_argument("--stations", type=int, default=4, help="Number of healthy stations")

    return parser


def _load_payload(path: str) -> dict[str, object]:
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError("JSON payload must be an object")
    return raw


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    pipeline = BrassLappingABPipeline(db_path=args.db_path)
    try:
        if args.command == "demo":
            result = _run_demo(pipeline)
        elif args.command == "degraded":
            result = _run_degraded(pipeline)
        elif args.command == "assign":
            raw = _load_payload(args.input)
            reqs = raw["requests"] if isinstance(raw.get("requests"), list) else [raw]
            result = {"assignments": [pipeline.assign_technician(r) for r in reqs]}
        elif args.command in ("breaker-check", "leak-sheet"):
            raw = _load_payload(args.input)
            batch_id = _batch_id_from_raw(raw)
            auto_trip = bool(raw.get("auto_trip", args.auto_trip if args.command == "leak-sheet" else True))
            result = pipeline.evaluate_airseal_and_breaker(
                exp_id=str(raw["exp_id"]),
                observations_raw=raw["airseal_observations"],
                expected_weights=raw.get("expected_weights", {}),
                reference_utc=str(raw["reference_utc"]),
                srm_counts_override=raw.get("srm_counts"),
                auto_trip=auto_trip,
                batch_id=batch_id,
                default_station_id=(
                    str(raw.get("station_id") or raw.get("station") or "") or None
                ),
            )
            if args.command == "breaker-check":
                _write_review_sheet(result, args.sheet_out, args.sheet_md)
                print(json.dumps(result, indent=2, ensure_ascii=False))
            else:
                sheet = result["leak_sheet"]
                if args.out:
                    out_path = Path(args.out)
                    out_path.parent.mkdir(parents=True, exist_ok=True)
                    out_path.write_text(
                        json.dumps(sheet, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
                    )
                if args.markdown:
                    md_path = Path(args.markdown)
                    md_path.parent.mkdir(parents=True, exist_ok=True)
                    md_path.write_text(render_sheet_markdown(sheet), encoding="utf-8")
                print(json.dumps(sheet, indent=2, ensure_ascii=False))
        elif args.command == "sheet-get":
            sheet = pipeline.get_issued_leak_sheet(args.batch_key)
            if sheet is None:
                print(json.dumps({"error": "LEAK_SHEET_NOT_FOUND", "batch_key": args.batch_key},
                                 ensure_ascii=False))
                return 3
            if args.out:
                out_path = Path(args.out)
                out_path.parent.mkdir(parents=True, exist_ok=True)
                out_path.write_text(json.dumps(sheet, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
            print(json.dumps(sheet, indent=2, ensure_ascii=False))
        elif args.command == "eval":
            raw = _load_payload(args.input)
            result = pipeline.evaluate_uplift(raw["control_records"], raw["treatment_records"])
        elif args.command == "ledger-verify":
            verification = pipeline.ledger.verify_chain().to_dict()
            export_res = (
                pipeline.ledger.export_atomic_json(args.export).to_dict() if args.export else None
            )
            result = {"verification": verification, "export": export_res}
        elif args.command == "bench":
            result = {"mode": "bench_replay", **benchmark_replay(
                n=args.records, stations=args.stations, runs=args.runs
            )}
        elif args.command == "fault-replay":
            result = {"mode": "fault_replay", **run_fault_isolation_drill(
                n_per_station=max(1, args.records // max(1, args.stations)),
                healthy_stations=args.stations,
            )}
        else:
            parser.error(f"Unknown command: {args.command}")
            return 2

        if args.command not in ("breaker-check", "leak-sheet", "sheet-get"):
            print(json.dumps(result, indent=2, ensure_ascii=False))
        return 0
    finally:
        pipeline.close()


if __name__ == "__main__":
    raise SystemExit(main())
