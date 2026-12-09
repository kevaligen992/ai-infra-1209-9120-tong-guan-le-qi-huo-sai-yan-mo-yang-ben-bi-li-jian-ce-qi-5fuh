from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class AirsealObservation:
    obs_id: str
    arm_id: str
    recorded_utc: str
    chamber_pa: float
    leak_kpa_per_min: float
    reworked_30d: bool = False
    station_id: str = "default_station"

    def to_dict(self) -> dict[str, object]:
        return {
            "obs_id": self.obs_id,
            "arm_id": self.arm_id,
            "recorded_utc": self.recorded_utc,
            "chamber_pa": self.chamber_pa,
            "leak_kpa_per_min": self.leak_kpa_per_min,
            "reworked_30d": self.reworked_30d,
            "station_id": self.station_id,
        }


@dataclass(frozen=True)
class SrmProbeResult:
    total_observed: int
    degrees_of_freedom: int
    chi_square_stat: float
    p_value: float
    alpha: float
    srm_detected: bool
    status_code: str
    arm_residuals: dict[str, float] = field(default_factory=dict)

    def to_dict(self) -> dict[str, object]:
        return {
            "total_observed": self.total_observed,
            "degrees_of_freedom": self.degrees_of_freedom,
            "chi_square_stat": self.chi_square_stat,
            "p_value": self.p_value,
            "alpha": self.alpha,
            "srm_detected": self.srm_detected,
            "status_code": self.status_code,
            "arm_residuals": dict(self.arm_residuals),
        }


@dataclass(frozen=True)
class WelfordChannelStats:
    channel_name: str
    count: int
    mean: float
    variance: float
    std_safe: float
    min_value: float
    max_value: float
    zero_variance_guarded: bool
    z_scores: tuple[float, ...] = ()

    def to_dict(self) -> dict[str, object]:
        return {
            "channel_name": self.channel_name,
            "count": self.count,
            "mean": self.mean,
            "variance": self.variance,
            "std_safe": self.std_safe,
            "min_value": self.min_value,
            "max_value": self.max_value,
            "zero_variance_guarded": self.zero_variance_guarded,
            "z_scores": list(self.z_scores),
        }


@dataclass(frozen=True)
class MonitorHealthReport:
    srm: SrmProbeResult
    chamber_pa_stats: WelfordChannelStats
    leak_rate_stats: WelfordChannelStats
    arm_leak_means: dict[str, float]
    all_finite: bool

    def to_dict(self) -> dict[str, object]:
        return {
            "srm": self.srm.to_dict(),
            "chamber_pa_stats": self.chamber_pa_stats.to_dict(),
            "leak_rate_stats": self.leak_rate_stats.to_dict(),
            "arm_leak_means": dict(self.arm_leak_means),
            "all_finite": self.all_finite,
        }
