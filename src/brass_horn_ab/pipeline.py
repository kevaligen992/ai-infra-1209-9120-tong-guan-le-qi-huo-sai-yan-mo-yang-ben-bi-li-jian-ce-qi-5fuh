from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Mapping, Sequence

from .airseal_srm_monitor import AirsealObservation, AirsealSrmMonitorService
from .brass_exp_registry import BrassExpRegistryService, ExperimentSnapshot
from .brass_req_router import ArmSpec, BrassRequestRouter, ExperimentWindowSpec, RoutingRequest
from .brass_wal_vault import BrassWalVault
from .horn_oos_probe import FeatureStatRef, HornOosProbeService, OodProbeInput
from .horn_uplift_eval import HornUpliftEvalService, UpliftSample
from .lapping_cap_breaker import BreakerPolicy, LappingCapBreakerService, ReworkEvent
from .piston_ab_ledger import PistonAbLedgerService
from .piston_ortho_matrix import LayerCandidate, MutexDirective, PistonOrthoMatrixService


def _default_repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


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
    ) -> dict[str, Any]:
        observations = [
            AirsealObservation(
                obs_id=str(item["obs_id"]),
                arm_id=str(item["arm_id"]),
                recorded_utc=str(item["recorded_utc"]),
                chamber_pa=float(item["chamber_pa"]),
                leak_kpa_per_min=float(item["leak_kpa_per_min"]),
                reworked_30d=bool(item.get("reworked_30d", False)),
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
        breaker_decision = self._cap_breaker.evaluate_breaker(
            exp_id=exp_id,
            control_arm=control_arm,
            events=events,
            reference_utc=reference_utc,
        )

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
                },
                config_hash=transition.new_config_hash,
                recorded_utc=reference_utc,
            )
            ledger_trip_dict = trip_entry.to_dict()

        return {
            "exp_id": exp_id,
            "monitor": monitor_report.to_dict(),
            "srm_override": srm_override.to_dict() if srm_override else None,
            "breaker": breaker_decision.to_dict(),
            "registry_transition": transition_dict,
            "ledger_trip_entry": ledger_trip_dict,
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
