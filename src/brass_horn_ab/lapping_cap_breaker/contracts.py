from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class BreakerPolicy:
    window_days: int = 30
    min_observations: int = 8
    max_rework_rate: float = 0.14
    max_rework_uplift: float = 0.06
    max_mean_leak_kpa_min: float = 0.48
    wilson_z: float = 1.96

    def to_dict(self) -> dict[str, object]:
        return {
            "window_days": self.window_days,
            "min_observations": self.min_observations,
            "max_rework_rate": self.max_rework_rate,
            "max_rework_uplift": self.max_rework_uplift,
            "max_mean_leak_kpa_min": self.max_mean_leak_kpa_min,
            "wilson_z": self.wilson_z,
        }


@dataclass(frozen=True)
class ReworkEvent:
    event_id: str
    exp_id: str
    arm_id: str
    recorded_utc: str
    leak_kpa_per_min: float
    reworked_30d: bool

    def to_dict(self) -> dict[str, object]:
        return {
            "event_id": self.event_id,
            "exp_id": self.exp_id,
            "arm_id": self.arm_id,
            "recorded_utc": self.recorded_utc,
            "leak_kpa_per_min": self.leak_kpa_per_min,
            "reworked_30d": self.reworked_30d,
        }


@dataclass(frozen=True)
class ArmReworkSummary:
    arm_id: str
    sample_count: int
    rework_count: int
    rework_rate: float
    wilson_lower: float
    wilson_upper: float
    mean_leak_kpa_min: float
    robust_excluded_spike_count: int = 0

    def to_dict(self) -> dict[str, object]:
        return {
            "arm_id": self.arm_id,
            "sample_count": self.sample_count,
            "rework_count": self.rework_count,
            "rework_rate": self.rework_rate,
            "wilson_lower": self.wilson_lower,
            "wilson_upper": self.wilson_upper,
            "mean_leak_kpa_min": self.mean_leak_kpa_min,
            "robust_excluded_spike_count": self.robust_excluded_spike_count,
        }


@dataclass(frozen=True)
class RollbackDirective:
    exp_id: str
    target_control_arm: str
    tripped_arms: tuple[str, ...]
    trigger_reasons: tuple[str, ...]
    issued_utc: str
    next_action: str = "ROLLBACK_TO_CONTROL_AND_INVALIDATE"

    def to_dict(self) -> dict[str, object]:
        return {
            "exp_id": self.exp_id,
            "target_control_arm": self.target_control_arm,
            "tripped_arms": list(self.tripped_arms),
            "trigger_reasons": list(self.trigger_reasons),
            "issued_utc": self.issued_utc,
            "next_action": self.next_action,
        }


@dataclass(frozen=True)
class BreakerDecision:
    exp_id: str
    config_hash: str
    reference_utc: str
    tripped: bool
    cache_hit: bool
    control_arm: str
    arm_summaries: tuple[ArmReworkSummary, ...]
    excluded_outside_window: int
    rollback_directive: RollbackDirective | None = None
    reason_codes: tuple[str, ...] = field(default_factory=tuple)
    spike_event_ids: tuple[str, ...] = ()
    extra_trip_reasons: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, object]:
        return {
            "exp_id": self.exp_id,
            "config_hash": self.config_hash,
            "reference_utc": self.reference_utc,
            "tripped": self.tripped,
            "cache_hit": self.cache_hit,
            "control_arm": self.control_arm,
            "arm_summaries": [item.to_dict() for item in self.arm_summaries],
            "excluded_outside_window": self.excluded_outside_window,
            "rollback_directive": self.rollback_directive.to_dict() if self.rollback_directive else None,
            "reason_codes": list(self.reason_codes),
            "spike_event_ids": list(self.spike_event_ids),
            "extra_trip_reasons": list(self.extra_trip_reasons),
        }
