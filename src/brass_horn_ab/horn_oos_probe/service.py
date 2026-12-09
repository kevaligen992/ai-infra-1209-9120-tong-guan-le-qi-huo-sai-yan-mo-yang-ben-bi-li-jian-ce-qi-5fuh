from __future__ import annotations

import math
from typing import Mapping, Sequence

from .contracts import (
    EmptyArmSafetyReport,
    FeatureStatRef,
    OodProbeInput,
    OodProbeVerdict,
)


class HornOosProbeService:
    """Helmholtz free-energy OOD rejection probe and empty-arm safe evaluation handler."""

    KNOWN_INSTRUMENTS = frozenset(
        {
            "trumpet_bb",
            "trumpet_c",
            "french_horn",
            "euphonium",
            "tuba_c",
            "tuba_bb",
            "cornet_bb",
            "flugelhorn",
        }
    )

    def __init__(
        self,
        feature_refs: Mapping[str, FeatureStatRef] | None = None,
        temperature: float = 1.15,
        energy_threshold: float = -1.8,
        norm_threshold: float = 16.0,
        norm_weight: float = 0.35,
    ) -> None:
        self._feature_refs = dict(
            feature_refs
            or {
                "bore_clearance_um": FeatureStatRef(mean=11.5, std=2.4),
                "airseal_kpa_min": FeatureStatRef(mean=0.22, std=0.09),
                "luthier_tenure_yrs": FeatureStatRef(mean=8.0, std=3.5),
                "valve_stroke_mm": FeatureStatRef(mean=17.2, std=1.6),
            }
        )
        if temperature <= 0.0:
            raise ValueError("temperature must be positive")
        self._temperature = temperature
        self._energy_threshold = energy_threshold
        self._norm_threshold = norm_threshold
        self._norm_weight = norm_weight

    @staticmethod
    def _shifted_logsumexp_and_probs(logits: Sequence[float], temperature: float) -> tuple[float, list[float]]:
        if not logits:
            return 0.0, []
        scaled = [float(z) / temperature for z in logits]
        max_s = max(scaled)
        exps = [math.exp(v - max_s) for v in scaled]
        sum_exp = sum(exps)
        lse = max_s + math.log(sum_exp)
        probs = [e / sum_exp for e in exps]
        return lse, probs

    @classmethod
    def expected_calibration_error(
        cls,
        logits_batch: Sequence[Sequence[float]],
        labels: Sequence[int],
        temperature: float = 1.0,
        num_bins: int = 10,
    ) -> float:
        if not logits_batch or len(logits_batch) != len(labels):
            return 0.0
        bins: list[list[tuple[float, float]]] = [[] for _ in range(max(1, num_bins))]
        for logits, label in zip(logits_batch, labels):
            if not logits:
                continue
            _, probs = cls._shifted_logsumexp_and_probs(logits, temperature)
            pred_idx = max(range(len(probs)), key=lambda idx: probs[idx])
            conf = probs[pred_idx]
            correct = 1.0 if pred_idx == label else 0.0
            b_idx = min(len(bins) - 1, int(conf * len(bins)))
            bins[b_idx].append((conf, correct))

        total = sum(len(bucket) for bucket in bins)
        if total == 0:
            return 0.0
        ece = 0.0
        for bucket in bins:
            if not bucket:
                continue
            avg_conf = sum(c for c, _ in bucket) / len(bucket)
            avg_acc = sum(a for _, a in bucket) / len(bucket)
            ece += (len(bucket) / total) * abs(avg_acc - avg_conf)
        return round(ece, 6)

    def probe_sample(self, sample: OodProbeInput) -> OodProbeVerdict:
        if not sample.arm_logits:
            return OodProbeVerdict(
                request_id=sample.request_id,
                ood_rejected=True,
                helmholtz_energy=0.0,
                mahalanobis_norm_sq=0.0,
                combined_ood_score=0.0,
                calibrated_confidence=0.0,
                reason_code="OOD_EMPTY_LOGITS",
                calibrated_probs={},
            )

        for feat_val in sample.features.values():
            if not math.isfinite(float(feat_val)):
                return OodProbeVerdict(
                    request_id=sample.request_id,
                    ood_rejected=True,
                    helmholtz_energy=0.0,
                    mahalanobis_norm_sq=float("inf"),
                    combined_ood_score=float("inf"),
                    calibrated_confidence=0.0,
                    reason_code="OOD_NON_FINITE_FEATURE",
                    calibrated_probs={},
                )

        ordered_arms = sorted(sample.arm_logits)
        raw_logits = [float(sample.arm_logits[arm]) for arm in ordered_arms]
        if any(not math.isfinite(v) for v in raw_logits):
            return OodProbeVerdict(
                request_id=sample.request_id,
                ood_rejected=True,
                helmholtz_energy=0.0,
                mahalanobis_norm_sq=0.0,
                combined_ood_score=0.0,
                calibrated_confidence=0.0,
                reason_code="OOD_NON_FINITE_LOGIT",
                calibrated_probs={},
            )

        lse, probs = self._shifted_logsumexp_and_probs(raw_logits, self._temperature)
        helmholtz_energy = -self._temperature * lse
        calibrated_probs = {arm: round(p, 6) for arm, p in zip(ordered_arms, probs)}
        max_conf = max(probs) if probs else 0.0

        norm_sq = 0.0
        for name, ref in self._feature_refs.items():
            if name not in sample.features:
                continue
            std_safe = max(ref.std, 1e-6)
            z = (float(sample.features[name]) - ref.mean) / std_safe
            norm_sq += z * z

        combined_score = helmholtz_energy + self._norm_weight * norm_sq
        unknown_instrument = sample.instrument_type.strip().lower() not in self.KNOWN_INSTRUMENTS

        reasons: list[str] = []
        if norm_sq > self._norm_threshold:
            reasons.append("MAHALANOBIS_NORM_OOD")
        if helmholtz_energy > self._energy_threshold:
            reasons.append("HELMHOLTZ_FREE_ENERGY_OOD")
        if unknown_instrument and combined_score > (self._energy_threshold - 1.0):
            reasons.append("UNKNOWN_HORN_ARCH_OOD")

        ood_rejected = bool(reasons)
        reason_code = "|".join(reasons) if reasons else "IN_DISTRIBUTION_OK"

        return OodProbeVerdict(
            request_id=sample.request_id,
            ood_rejected=ood_rejected,
            helmholtz_energy=round(helmholtz_energy, 6),
            mahalanobis_norm_sq=round(norm_sq, 6),
            combined_ood_score=round(combined_score, 6),
            calibrated_confidence=round(max_conf, 6),
            reason_code=reason_code,
            calibrated_probs=calibrated_probs,
        )

    def evaluate_safe_arms(
        self,
        control_reworks: Sequence[bool],
        treatment_reworks: Sequence[bool],
        predicted_rework_flags: Sequence[bool] = (),
        actual_rework_flags: Sequence[bool] = (),
        ood_filtered_count: int = 0,
    ) -> EmptyArmSafetyReport:
        n_c = len(control_reworks)
        n_t = len(treatment_reworks)
        diagnostics: list[str] = []

        ctrl_rate = (sum(1 for x in control_reworks if x) / float(n_c)) if n_c > 0 else None
        treat_rate = (sum(1 for x in treatment_reworks if x) / float(n_t)) if n_t > 0 else None

        if n_c == 0 and n_t == 0:
            status = "ALL_OOD_FILTERED" if ood_filtered_count > 0 else "EMPTY_BOTH_ARMS"
            diagnostics.append("Both control and treatment arms contain zero valid observations")
            return EmptyArmSafetyReport(
                status_code=status,
                control_count=0,
                treatment_count=0,
                control_rework_rate=None,
                treatment_rework_rate=None,
                rework_precision=None,
                rework_recall=None,
                rework_f1=None,
                ood_filtered_count=ood_filtered_count,
                safe_for_decision=False,
                diagnostics=tuple(diagnostics),
            )

        if n_c == 0 or n_t == 0:
            status = "EMPTY_CONTROL_ARM" if n_c == 0 else "EMPTY_TREATMENT_ARM"
            diagnostics.append(f"Cannot compute arm uplift when {status}")
            return EmptyArmSafetyReport(
                status_code=status,
                control_count=n_c,
                treatment_count=n_t,
                control_rework_rate=round(ctrl_rate, 6) if ctrl_rate is not None else None,
                treatment_rework_rate=round(treat_rate, 6) if treat_rate is not None else None,
                rework_precision=None,
                rework_recall=None,
                rework_f1=None,
                ood_filtered_count=ood_filtered_count,
                safe_for_decision=False,
                diagnostics=tuple(diagnostics),
            )

        precision: float | None = None
        recall: float | None = None
        f1: float | None = None
        status = "ARMS_VALID_OK"

        if predicted_rework_flags and len(predicted_rework_flags) == len(actual_rework_flags):
            tp = sum(1 for p, a in zip(predicted_rework_flags, actual_rework_flags) if p and a)
            fp = sum(1 for p, a in zip(predicted_rework_flags, actual_rework_flags) if p and not a)
            fn = sum(1 for p, a in zip(predicted_rework_flags, actual_rework_flags) if not p and a)
            total_actual_pos = tp + fn
            total_pred_pos = tp + fp
            if total_actual_pos == 0 and total_pred_pos == 0:
                status = "ALL_NEGATIVE_ZERO_POSITIVE_SAFE"
                precision = 0.0
                recall = 0.0
                f1 = 0.0
                diagnostics.append("Zero positive rework cases in slice; P/R/F1 guarded from 0/0")
            else:
                precision = round(tp / float(total_pred_pos), 6) if total_pred_pos > 0 else 0.0
                recall = round(tp / float(total_actual_pos), 6) if total_actual_pos > 0 else 0.0
                f1 = (
                    round((2.0 * precision * recall) / (precision + recall), 6)
                    if (precision + recall) > 0.0
                    else 0.0
                )

        return EmptyArmSafetyReport(
            status_code=status,
            control_count=n_c,
            treatment_count=n_t,
            control_rework_rate=round(ctrl_rate, 6) if ctrl_rate is not None else None,
            treatment_rework_rate=round(treat_rate, 6) if treat_rate is not None else None,
            rework_precision=precision,
            rework_recall=recall,
            rework_f1=f1,
            ood_filtered_count=ood_filtered_count,
            safe_for_decision=True,
            diagnostics=tuple(diagnostics),
        )
