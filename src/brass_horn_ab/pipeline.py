from __future__ import annotations

import dataclasses
import json
import math
import os
from pathlib import Path
from typing import Any, Mapping, Sequence

from .airseal_srm_monitor import AirsealObservation, AirsealSrmMonitorService
from .brass_exp_registry import BrassExpRegistryService, ExperimentSnapshot
from .brass_req_router import ArmSpec, BrassRequestRouter, ExperimentWindowSpec, RoutingRequest
from .brass_wal_vault import BrassWalVault
from .horn_oos_probe import FeatureStatRef, HornOosProbeService, OodProbeInput
from .horn_uplift_eval import HornUpliftEvalService, UpliftSample
from .leak_inspection import DISPOSITION_INVALID, LeakInspectionPolicy, LeakInspectionService
from .lapping_cap_breaker import BreakerPolicy, LappingCapBreakerService, ReworkEvent
from .piston_ab_ledger import PistonAbLedgerService
from .piston_ortho_matrix import LayerCandidate, MutexDirective, PistonOrthoMatrixService


def _default_repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _station_id_from_raw(item: Mapping[str, Any], default: str = "default_station") -> str:
    for key in ("station_id", "station", "workstation_id", "station_code", "bench_id", "machine_id"):
        value = item.get(key)
        if value is not None and str(value).strip():
            return str(value)
    return default


def _safe_float(value: Any) -> float:
    """宽松数值解析：None/空串/不可解析/Inf 统一为 NaN，交由稳健层标记为非法读数。"""
    if value is None or value == "":
        return float("nan")
    try:
        result = float(value)
    except (TypeError, ValueError):
        return float("nan")
    if not math.isfinite(result):
        return float("nan")
    return result


class BrassLappingABPipeline:
    """End-to-end orchestrator for brass piston lapping A/B dispatch and air-seal circuit-breaking."""

    def __init__(
        self,
        db_path: str | Path | None = None,
        policy_path: str | Path | None = None,
        layers_path: str | Path | None = None,
    ) -> None:
        root = _default_repo_root()
        resolved_db = db_path or os.environ.get("BRASS_AB_DB_PATH") or str(root / "data" / "brass_horn_ab.sqlite")
        resolved_policy = Path(
            policy_path or os.environ.get("BRASS_AB_POLICY_PATH") or (root / "configs" / "brass_ab_policy.json")
        )
        resolved_layers = Path(
            layers_path or os.environ.get("BRASS_AB_LAYERS_PATH") or (root / "configs" / "luthier_layers_seed.json")
        )

        self._policy_cfg = json.loads(resolved_policy.read_text(encoding="utf-8"))
        self._layers_cfg = json.loads(resolved_layers.read_text(encoding="utf-8"))

        self._vault = BrassWalVault(resolved_db)
        self._router = BrassRequestRouter(
            total_slots=int(self._policy_cfg.get("total_slots", 10000)),
            global_salt=str(self._policy_cfg.get("salt_prefix", "horn-lapping-2026")),
        )
        self._ortho_matrix = PistonOrthoMatrixService(initial_config_hash="seed-v1")
        self._srm_monitor = AirsealSrmMonitorService(
            srm_alpha=float(self._policy_cfg.get("srm_alpha", 0.001)),
            welford_eps=float(self._policy_cfg.get("welford_eps", 1e-8)),
        )
        bp_raw = self._policy_cfg.get("breaker_policy", {})
        self._breaker_policy = BreakerPolicy(
            window_days=int(bp_raw.get("window_days", 30)),
            min_observations=int(bp_raw.get("min_observations", 8)),
            max_rework_rate=float(bp_raw.get("max_rework_rate", 0.14)),
            max_rework_uplift=float(bp_raw.get("max_rework_uplift", 0.06)),
            max_mean_leak_kpa_min=float(bp_raw.get("max_mean_leak_kpa_min", 0.48)),
            wilson_z=float(bp_raw.get("wilson_z", 1.96)),
        )
        self._cap_breaker = LappingCapBreakerService(policy=self._breaker_policy, initial_config_hash="seed-v1")

        sheet_raw = self._policy_cfg.get("leak_inspection_policy", {})
        self._leak_policy = LeakInspectionPolicy.from_mapping(sheet_raw)
        self._leak_inspector = LeakInspectionService(vault=self._vault, policy=self._leak_policy)

        up_raw = self._policy_cfg.get("uplift_policy", {})
        self._uplift_eval = HornUpliftEvalService(temperature=float(up_raw.get("temperature", 1.15)))

        feat_refs = {
            name: FeatureStatRef(mean=float(vals["mean"]), std=float(vals["std"]))
            for name, vals in self._policy_cfg.get("feature_reference", {}).items()
        }
        self._oos_probe = HornOosProbeService(
            feature_refs=feat_refs,
            temperature=float(up_raw.get("temperature", 1.15)),
            energy_threshold=float(up_raw.get("ood_energy_threshold", -1.8)),
            norm_threshold=float(up_raw.get("ood_norm_threshold", 16.0)),
            norm_weight=float(up_raw.get("ood_norm_weight", 0.35)),
        )
        self._ledger = PistonAbLedgerService(self._vault, initial_config_hash="seed-v1")
        self._registry = BrassExpRegistryService(
            vault=self._vault,
            ortho_matrix=self._ortho_matrix,
            cap_breaker=self._cap_breaker,
            ab_ledger=self._ledger,
        )

        self._layer_meta: dict[str, dict[str, Any]] = {}
        self._mutex_rules: tuple[MutexDirective, ...] = self._load_mutex_rules()
        self._seed_initial_experiments()

    @property
    def vault(self) -> BrassWalVault:
        return self._vault

    @property
    def router(self) -> BrassRequestRouter:
        return self._router

    @property
    def ortho_matrix(self) -> PistonOrthoMatrixService:
        return self._ortho_matrix

    @property
    def srm_monitor(self) -> AirsealSrmMonitorService:
        return self._srm_monitor

    @property
    def cap_breaker(self) -> LappingCapBreakerService:
        return self._cap_breaker

    @property
    def leak_inspector(self) -> LeakInspectionService:
        return self._leak_inspector

    def get_issued_leak_sheet(self, batch_key: str) -> dict[str, Any] | None:
        sheet = self._leak_inspector.get_issued_sheet(batch_key)
        return sheet.to_dict() if sheet is not None else None

    @property
    def uplift_eval(self) -> HornUpliftEvalService:
        return self._uplift_eval

    @property
    def oos_probe(self) -> HornOosProbeService:
        return self._oos_probe

    @property
    def ledger(self) -> PistonAbLedgerService:
        return self._ledger

    @property
    def registry(self) -> BrassExpRegistryService:
        return self._registry

    def _load_mutex_rules(self) -> tuple[MutexDirective, ...]:
        rules = []
        for raw in self._layers_cfg.get("mutex_rules", []):
            rules.append(
                MutexDirective(
                    rule_id=str(raw["rule_id"]),
                    mutex_domain=str(raw["mutex_domain"]),
                    winning_layer=str(raw["winning_layer"]),
                    suppressed_layers=tuple(str(x) for x in raw.get("suppressed_layers", [])),
                    priority_rank=int(raw["priority_rank"]),
                    spec_weight=float(raw["spec_weight"]),
                    reason=str(raw.get("reason", "")),
                )
            )
        return tuple(rules)

    def _seed_initial_experiments(self) -> None:
        for layer in self._layers_cfg.get("layers", []):
            layer_id = str(layer["layer_id"])
            self._layer_meta[layer_id] = {
                "alloy_scope": str(layer["alloy_scope"]),
                "mutex_domain": str(layer["mutex_domain"]),
                "priority_rank": int(layer["priority_rank"]),
                "spec_weight": float(layer["spec_weight"]),
                "layer_salt": str(layer["layer_salt"]),
            }
            for exp in layer.get("experiments", []):
                exp_id = str(exp["exp_id"])
                if self._registry.get_active(exp_id) is None:
                    payload = {
                        "layer_id": layer_id,
                        "alloy_scope": str(layer["alloy_scope"]),
                        "mutex_domain": str(layer["mutex_domain"]),
                        "priority_rank": int(layer["priority_rank"]),
                        "spec_weight": float(layer["spec_weight"]),
                        "layer_salt": str(layer["layer_salt"]),
                        "exp_start_utc": str(exp["exp_start_utc"]),
                        "exp_end_utc": str(exp["exp_end_utc"]),
                        "slot_start": int(exp["slot_start"]),
                        "slot_end": int(exp["slot_end"]),
                        "arms": exp.get("arms", []),
                    }
                    self._registry.publish_experiment(
                        exp_id=exp_id,
                        layer_id=layer_id,
                        control_arm=str(exp["control_arm"]),
                        payload=payload,
                        expected_version=0,
                        status=str(exp.get("status", "ACTIVE")),
                        reason="initial_seed",
                    )

    def _active_window_specs(self) -> list[ExperimentWindowSpec]:
        specs: list[ExperimentWindowSpec] = []
        for snap in self._registry.list_active():
            p = snap.payload
            arms = tuple(
                ArmSpec(
                    arm_id=str(a["arm_id"]),
                    weight=float(a["weight"]),
                    tech_pool=tuple(str(t) for t in a.get("tech_pool", [])),
                    is_control=(str(a["arm_id"]) == snap.control_arm),
                )
                for a in p.get("arms", [])  # type: ignore[union-attr]
            )
            specs.append(
                ExperimentWindowSpec(
                    exp_id=snap.exp_id,
                    layer_id=snap.layer_id,
                    version=snap.version,
                    exp_start_utc=str(p["exp_start_utc"]),
                    exp_end_utc=str(p["exp_end_utc"]),
                    slot_start=int(p["slot_start"]),  # type: ignore[arg-type]
                    slot_end=int(p["slot_end"]),  # type: ignore[arg-type]
                    layer_salt=str(p.get("layer_salt", snap.layer_id)),
                    control_arm=snap.control_arm,
                    arms=arms,
                    status=snap.status,
                )
            )
        return specs

    def assign_technician(self, request_payload: Mapping[str, Any]) -> dict[str, Any]:
        req_id = str(request_payload["request_id"])
        ood_verdict = self._oos_probe.probe_sample(
            OodProbeInput(
                request_id=req_id,
                instrument_type=str(request_payload.get("instrument_type", "trumpet_bb")),
                features={k: float(v) for k, v in dict(request_payload.get("features", {})).items()},
                arm_logits={k: float(v) for k, v in dict(request_payload.get("arm_logits", {})).items()},
            )
        )
        if ood_verdict.ood_rejected:
            roster = self._policy_cfg.get("technician_roster", [])
            fallback_tech = str(roster[0]["tech_id"]) if roster else "LUTHIER-WEN"
            ledger_entry = self._ledger.append_entry(
                entry_id=f"assign:{req_id}",
                event_kind="OOD_CONTROL_FALLBACK",
                payload={
                    "request_id": req_id,
                    "recommended_tech_id": fallback_tech,
                    "ood_verdict": ood_verdict.to_dict(),
                },
            )
            return {
                "request_id": req_id,
                "status": "OOD_FALLBACK_TO_CONTROL",
                "recommended_tech_id": fallback_tech,
                "ood_probe": ood_verdict.to_dict(),
                "routing_decisions": [],
                "ortho_matrix": None,
                "ledger_entry": ledger_entry.to_dict(),
            }

        req = RoutingRequest(
            request_id=req_id,
            work_order_key=str(request_payload["work_order_key"]),
            instrument_type=str(request_payload.get("instrument_type", "trumpet_bb")),
            piston_alloy=str(request_payload.get("piston_alloy", "monel")),
            request_utc=str(request_payload["request_utc"]),
            override_salt=str(request_payload.get("override_salt", "")),
        )
        specs = self._active_window_specs()
        decisions = self._router.route_experiment(req, specs)

        candidates: list[LayerCandidate] = []
        active_by_exp: dict[str, ExperimentSnapshot] = {s.exp_id: s for s in self._registry.list_active()}
        for dec in decisions:
            snap = active_by_exp.get(dec.exp_id)
            meta = self._layer_meta.get(dec.layer_id, {})
            payload_meta = snap.payload if snap else {}
            candidates.append(
                LayerCandidate(
                    layer_id=dec.layer_id,
                    alloy_scope=str(payload_meta.get("alloy_scope", meta.get("alloy_scope", "all"))),
                    mutex_domain=str(payload_meta.get("mutex_domain", meta.get("mutex_domain", dec.layer_id))),
                    priority_rank=int(payload_meta.get("priority_rank", meta.get("priority_rank", 50))),
                    spec_weight=float(payload_meta.get("spec_weight", meta.get("spec_weight", 0.5))),
                    exp_id=dec.exp_id,
                    assigned_arm=dec.assigned_arm,
                    tech_pool=dec.tech_pool,
                    is_control_fallback=dec.is_control_fallback,
                )
            )

        matrix_res = self._ortho_matrix.arbitrate_layers(
            request_id=req_id,
            piston_alloy=req.piston_alloy,
            candidates=candidates,
            mutex_rules=self._mutex_rules,
        )
        ledger_entry = self._ledger.append_entry(
            entry_id=f"assign:{req_id}",
            event_kind="ORTHO_ASSIGNMENT",
            payload={
                "request_id": req_id,
                "piston_alloy": req.piston_alloy,
                "recommended_tech_id": matrix_res.recommended_tech_id,
                "config_hash": matrix_res.config_hash,
                "active_layers": [a.to_dict() for a in matrix_res.active_layers],
            },
        )
        return {
            "request_id": req_id,
            "status": "ASSIGNED",
            "recommended_tech_id": matrix_res.recommended_tech_id,
            "ood_probe": ood_verdict.to_dict(),
            "routing_decisions": [d.to_dict() for d in decisions],
            "ortho_matrix": matrix_res.to_dict(),
            "ledger_entry": ledger_entry.to_dict(),
        }

    def evaluate_airseal_and_breaker(
        self,
        exp_id: str,
        observations_raw: Sequence[Mapping[str, Any]],
        expected_weights: Mapping[str, float],
        reference_utc: str,
        srm_counts_override: Mapping[str, int] | None = None,
        auto_trip: bool = True,
        batch_id: str | None = None,
        default_station_id: str | None = None,
    ) -> dict[str, Any]:
        station_default = str(default_station_id).strip() if default_station_id and str(default_station_id).strip() else "default_station"
        observations = [
            AirsealObservation(
                obs_id=str(item["obs_id"]),
                arm_id=str(item.get("arm_id") or "default_arm"),
                recorded_utc=str(item["recorded_utc"]),
                chamber_pa=_safe_float(item.get("chamber_pa", 100000.0)),
                leak_kpa_per_min=_safe_float(item.get("leak_kpa_per_min")),
                reworked_30d=bool(item.get("reworked_30d", False)),
                station_id=_station_id_from_raw(item, station_default),
            )
            for item in observations_raw
        ]
        monitor_report = self._srm_monitor.monitor_observations(observations, expected_weights)
        srm_override = None
        if srm_counts_override is not None:
            srm_override = self._srm_monitor.probe_srm(
                {str(k): int(v) for k, v in srm_counts_override.items()},
                expected_weights,
            )

        snap = self._registry.get_active(exp_id)
        control_arm = snap.control_arm if snap is not None else "ctrl_standard_paste"
        events = [
            ReworkEvent(
                event_id=obs.obs_id,
                exp_id=exp_id,
                arm_id=obs.arm_id,
                recorded_utc=obs.recorded_utc,
                leak_kpa_per_min=obs.leak_kpa_per_min,
                reworked_30d=obs.reworked_30d,
            )
            for obs in observations
        ]

        # 1) 签发（或幂等回读）可复查检漏单：稳健基线、毛刺剔除、持续回升判定、批次留痕。
        submission = self._leak_inspector.submit_batch(
            exp_id=exp_id,
            reference_utc=reference_utc,
            records=observations,
            batch_id=batch_id,
        )
        sheet = submission.sheet

        # 2) 台账只登记一次签发凭证；同 entry_id 重试由哈希链台账幂等返回原记录。
        ledger_sheet_entry = self._ledger.append_entry(
            entry_id=submission.ledger_entry_id,
            event_kind="LEAK_INSPECTION_SHEET_ISSUED",
            payload={
                "sheet_id": sheet.sheet_id,
                "batch_key": sheet.batch_key,
                "content_hash": sheet.content_hash,
                "policy_fingerprint": sheet.policy_fingerprint,
                "verdict": sheet.verdict,
                "alert": sheet.alert,
                "received_count": sheet.received_count,
                "valid_count": sheet.valid_count,
                "spike_count": sheet.spike_count,
                "idempotent_replay": submission.idempotent_replay,
                "new_sample_count": submission.new_sample_count,
                "stored_sample_count": submission.stored_sample_count,
                "reason_codes": list(sheet.reason_codes),
            },
            config_hash=self._ledger.config_hash,
            recorded_utc=sheet.issued_utc,
        )

        # 3) 原始熔断决策（不经稳健化）保留为复查对照，入口与历史行为完全一致。
        raw_decision = self._cap_breaker.evaluate_breaker(
            exp_id=exp_id,
            control_arm=control_arm,
            events=events,
            reference_utc=reference_utc,
        )

        # 4) 稳健化熔断决策：确认的单点毛刺与非法读数不进入漏率均值；持续回升越限
        #    沿同一熔断入口追加理由并触发既有回切/广播/台账链路。
        invalid_obs_ids = [
            disp.obs_id
            for station in sheet.stations
            for channel in station.channels
            for disp in channel.dispositions
            if disp.disposition == DISPOSITION_INVALID
        ]
        robust_excluded_ids = tuple(
            dict.fromkeys([*sheet.confirmed_spike_obs_ids, *invalid_obs_ids])
        )

        breach_reasons: list[str] = []
        breach_arm_ids: list[str] = []
        for station in sheet.stations:
            for channel in station.channels:
                if channel.drift.breach:
                    breach_ref = f"{station.station_id}/{channel.arm_id}"
                    breach_reasons.append(
                        f"PERSISTENT_LEAK_RISE_BREACH:{breach_ref}:"
                        f"recent_median={channel.drift.recent_median:.4f},"
                        f"delta={channel.drift.rise_delta:.4f},"
                        f"tail_n={channel.drift.tail_elevated_count}"
                    )
                    if channel.arm_id not in breach_arm_ids:
                        breach_arm_ids.append(channel.arm_id)

        breaker_decision = self._cap_breaker.evaluate_breaker(
            exp_id=exp_id,
            control_arm=control_arm,
            events=events,
            reference_utc=reference_utc,
            spike_event_ids=robust_excluded_ids,
            extra_trip_reasons=breach_reasons,
            extra_trip_arms=breach_arm_ids,
        )

        # 预警级漂移码透传到熔断决策原因中（不改变 tripped），保证同一入口可复查。
        watch_codes = [
            code
            for code in sheet.reason_codes
            if code in {
                "PERSISTENT_LEAK_RISE_DETECTED",
                "NEAR_ZERO_BASELINE_PERSISTENT_RISE",
                "DRIFT_INSUFFICIENT_HISTORY",
                "STATION_NO_VALID_DATA",
                "STATION_PROCESSING_FAULT",
            }
            and code not in breaker_decision.reason_codes
        ]
        if watch_codes and not breaker_decision.tripped:
            breaker_output = dataclasses.replace(
                breaker_decision,
                reason_codes=tuple(breaker_decision.reason_codes) + tuple(watch_codes),
            )
        else:
            breaker_output = breaker_decision

        transition_dict: dict[str, Any] | None = None
        ledger_trip_dict: dict[str, Any] | None = None
        if breaker_decision.tripped and auto_trip and snap is not None and snap.status == "ACTIVE":
            reason_str = ";".join(breaker_decision.reason_codes)
            transition = self._registry.trip_circuit_breaker(
                exp_id=exp_id,
                expected_version=snap.version,
                trigger_reason=reason_str,
            )
            transition_dict = transition.to_dict()
            trip_entry = self._ledger.append_entry(
                entry_id=f"trip:{exp_id}:v{transition.snapshot.version}",
                event_kind="BREAKER_TRIP_ROLLBACK",
                payload={
                    "exp_id": exp_id,
                    "new_version": transition.snapshot.version,
                    "new_config_hash": transition.new_config_hash,
                    "control_arm": transition.snapshot.control_arm,
                    "reason_codes": list(breaker_decision.reason_codes),
                    "leak_sheet_id": sheet.sheet_id,
                    "leak_sheet_content_hash": sheet.content_hash,
                },
                config_hash=transition.new_config_hash,
                recorded_utc=reference_utc,
            )
            ledger_trip_dict = trip_entry.to_dict()

        sheet_dict = sheet.to_dict()
        return {
            "exp_id": exp_id,
            "monitor": monitor_report.to_dict(),
            "srm_override": srm_override.to_dict() if srm_override else None,
            "breaker": breaker_output.to_dict(),
            "breaker_raw": raw_decision.to_dict(),
            "leak_sheet": sheet_dict,
            # 别名兼容不同调用方对“检漏单”的命名。
            "leak_inspection_sheet": sheet_dict,
            "inspection_sheet": sheet_dict,
            "leak_sheet_submission": submission.to_dict(),
            "leak_sheet_replay": submission.idempotent_replay,
            "registry_transition": transition_dict,
            "ledger_trip_entry": ledger_trip_dict,
            "ledger_sheet_entry": ledger_sheet_entry.to_dict(),
        }

    def evaluate_uplift(
        self,
        control_raw: Sequence[Mapping[str, Any]],
        treatment_raw: Sequence[Mapping[str, Any]],
    ) -> dict[str, Any]:
        ctrl_samples = [
            UpliftSample(
                work_order_id=str(item["work_order_id"]),
                outcome_seal_score=float(item["outcome_seal_score"]),
                pre_bore_score=float(item["pre_bore_score"]),
                reworked=bool(item.get("reworked", False)),
                logits=tuple(float(z) for z in item.get("logits", [])),
            )
            for item in control_raw
        ]
        treat_samples = [
            UpliftSample(
                work_order_id=str(item["work_order_id"]),
                outcome_seal_score=float(item["outcome_seal_score"]),
                pre_bore_score=float(item["pre_bore_score"]),
                reworked=bool(item.get("reworked", False)),
                logits=tuple(float(z) for z in item.get("logits", [])),
            )
            for item in treatment_raw
        ]
        uplift_report = self._uplift_eval.evaluate_uplift(ctrl_samples, treat_samples)
        safety_report = self._oos_probe.evaluate_safe_arms(
            control_reworks=[s.reworked for s in ctrl_samples],
            treatment_reworks=[s.reworked for s in treat_samples],
        )
        return {
            "uplift": uplift_report.to_dict(),
            "empty_arm_safety": safety_report.to_dict(),
        }

    def status_snapshot(self) -> dict[str, Any]:
        return {
            "vault_status": self._vault.status.to_dict(),
            "active_experiments": [snap.to_dict() for snap in self._registry.list_active()],
            "ortho_config_hash": self._ortho_matrix.config_hash,
            "breaker_config_hash": self._cap_breaker.config_hash,
            "ledger_config_hash": self._ledger.config_hash,
            "ledger_verification": self._ledger.verify_chain().to_dict(),
        }

    def close(self) -> None:
        self._vault.close()
