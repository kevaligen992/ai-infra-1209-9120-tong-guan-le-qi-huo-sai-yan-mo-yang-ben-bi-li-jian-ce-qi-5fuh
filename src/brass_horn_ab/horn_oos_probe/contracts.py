from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class FeatureStatRef:
    mean: float
    std: float

    def to_dict(self) -> dict[str, float]:
        return {"mean": self.mean, "std": self.std}


@dataclass(frozen=True)
class OodProbeInput:
    request_id: str
    instrument_type: str
    features: dict[str, float]
    arm_logits: dict[str, float]

    def to_dict(self) -> dict[str, object]:
        return {
            "request_id": self.request_id,
            "instrument_type": self.instrument_type,
            "features": dict(self.features),
            "arm_logits": dict(self.arm_logits),
        }


@dataclass(frozen=True)
class OodProbeVerdict:
    request_id: str
    ood_rejected: bool
    helmholtz_energy: float
    mahalanobis_norm_sq: float
    combined_ood_score: float
    calibrated_confidence: float
    reason_code: str
    calibrated_probs: dict[str, float] = field(default_factory=dict)

    def to_dict(self) -> dict[str, object]:
        return {
            "request_id": self.request_id,
            "ood_rejected": self.ood_rejected,
            "helmholtz_energy": self.helmholtz_energy,
            "mahalanobis_norm_sq": self.mahalanobis_norm_sq,
            "combined_ood_score": self.combined_ood_score,
            "calibrated_confidence": self.calibrated_confidence,
            "reason_code": self.reason_code,
            "calibrated_probs": dict(self.calibrated_probs),
        }


@dataclass(frozen=True)
class EmptyArmSafetyReport:
    status_code: str
    control_count: int
    treatment_count: int
    control_rework_rate: float | None
    treatment_rework_rate: float | None
    rework_precision: float | None
    rework_recall: float | None
    rework_f1: float | None
    ood_filtered_count: int
    safe_for_decision: bool
    diagnostics: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, object]:
        return {
            "status_code": self.status_code,
            "control_count": self.control_count,
            "treatment_count": self.treatment_count,
            "control_rework_rate": self.control_rework_rate,
            "treatment_rework_rate": self.treatment_rework_rate,
            "rework_precision": self.rework_precision,
            "rework_recall": self.rework_recall,
            "rework_f1": self.rework_f1,
            "ood_filtered_count": self.ood_filtered_count,
            "safe_for_decision": self.safe_for_decision,
            "diagnostics": list(self.diagnostics),
        }
