from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class UpliftSample:
    work_order_id: str
    outcome_seal_score: float
    pre_bore_score: float
    reworked: bool = False
    logits: tuple[float, ...] = ()

    def to_dict(self) -> dict[str, object]:
        return {
            "work_order_id": self.work_order_id,
            "outcome_seal_score": self.outcome_seal_score,
            "pre_bore_score": self.pre_bore_score,
            "reworked": self.reworked,
            "logits": list(self.logits),
        }


@dataclass(frozen=True)
class LogitCalibrationResult:
    temperature: float
    log_sum_exp: float
    probabilities: tuple[float, ...]
    entropy: float
    max_probability: float
    all_finite: bool

    def to_dict(self) -> dict[str, object]:
        return {
            "temperature": self.temperature,
            "log_sum_exp": self.log_sum_exp,
            "probabilities": list(self.probabilities),
            "entropy": self.entropy,
            "max_probability": self.max_probability,
            "all_finite": self.all_finite,
        }


@dataclass(frozen=True)
class CupedUpliftReport:
    control_count: int
    treatment_count: int
    raw_control_mean: float
    raw_treatment_mean: float
    raw_uplift: float
    cuped_theta: float
    cuped_control_mean: float
    cuped_treatment_mean: float
    cuped_uplift: float
    variance_reduction_ratio: float
    welch_t_stat: float
    ci_95_low: float
    ci_95_high: float
    status_code: str
    calibration_samples: tuple[LogitCalibrationResult, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, object]:
        return {
            "control_count": self.control_count,
            "treatment_count": self.treatment_count,
            "raw_control_mean": self.raw_control_mean,
            "raw_treatment_mean": self.raw_treatment_mean,
            "raw_uplift": self.raw_uplift,
            "cuped_theta": self.cuped_theta,
            "cuped_control_mean": self.cuped_control_mean,
            "cuped_treatment_mean": self.cuped_treatment_mean,
            "cuped_uplift": self.cuped_uplift,
            "variance_reduction_ratio": self.variance_reduction_ratio,
            "welch_t_stat": self.welch_t_stat,
            "ci_95_low": self.ci_95_low,
            "ci_95_high": self.ci_95_high,
            "status_code": self.status_code,
            "calibration_samples": [c.to_dict() for c in self.calibration_samples],
        }
