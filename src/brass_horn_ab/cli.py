from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Sequence

from .brass_req_router import ArmSpec, ExperimentWindowSpec
from .pipeline import BrassLappingABPipeline


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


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

    eval_cmd = subparsers.add_parser("eval", help="Run shifted LogSumExp and CUPED uplift evaluation")
    eval_cmd.add_argument("--input", required=True, help="Path to uplift eval JSON")

    ledger_cmd = subparsers.add_parser("ledger-verify", help="Verify hash chain and optionally export JSON")
    ledger_cmd.add_argument("--export", default="", help="Optional atomic JSON export path")
    return parser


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
            raw = json.loads(Path(args.input).read_text(encoding="utf-8"))
            reqs = raw["requests"] if isinstance(raw, dict) and "requests" in raw else [raw]
            result = {"assignments": [pipeline.assign_technician(r) for r in reqs]}
        elif args.command == "breaker-check":
            raw = json.loads(Path(args.input).read_text(encoding="utf-8"))
            result = pipeline.evaluate_airseal_and_breaker(
                exp_id=str(raw["exp_id"]),
                observations_raw=raw["airseal_observations"],
                expected_weights=raw["expected_weights"],
                reference_utc=str(raw["reference_utc"]),
                srm_counts_override=raw.get("srm_counts"),
                auto_trip=bool(raw.get("auto_trip", True)),
            )
        elif args.command == "eval":
            raw = json.loads(Path(args.input).read_text(encoding="utf-8"))
            result = pipeline.evaluate_uplift(raw["control_records"], raw["treatment_records"])
        elif args.command == "ledger-verify":
            verification = pipeline.ledger.verify_chain().to_dict()
            export_res = (
                pipeline.ledger.export_atomic_json(args.export).to_dict() if args.export else None
            )
            result = {"verification": verification, "export": export_res}
        else:
            parser.error(f"Unknown command: {args.command}")
            return 2

        print(json.dumps(result, indent=2, ensure_ascii=False))
        return 0
    finally:
        pipeline.close()


if __name__ == "__main__":
    raise SystemExit(main())
