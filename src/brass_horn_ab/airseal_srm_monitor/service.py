from __future__ import annotations

import math
from typing import Mapping, Sequence

from .contracts import (
    AirsealObservation,
    MonitorHealthReport,
    SrmProbeResult,
    WelfordChannelStats,
)


class AirsealSrmMonitorService:
    """Chi-square SRM probe and Welford single-pass valve air-leakage variance monitor."""

    def __init__(self, srm_alpha: float = 0.001, welford_eps: float = 1e-8) -> None:
        if not (0.0 < srm_alpha < 1.0):
            raise ValueError("srm_alpha must be in (0, 1)")
        if welford_eps <= 0.0:
            raise ValueError("welford_eps must be positive")
        self._srm_alpha = srm_alpha
        self._welford_eps = welford_eps

    @staticmethod
    def _gamma_p_series(a: float, x: float) -> float:
        if x <= 0.0:
            return 0.0
        ap = a
        term = 1.0 / a
        total = term
        for _ in range(250):
            ap += 1.0
            term *= x / ap
            total += term
            if abs(term) < abs(total) * 1e-14:
                break
        return total * math.exp(-x + a * math.log(x) - math.lgamma(a))

    @staticmethod
    def _gamma_q_cf(a: float, x: float) -> float:
        tiny = 1e-30
        b = x + 1.0 - a
        c = 1.0 / tiny
        d = 1.0 / max(abs(b), tiny)
        if b < 0.0:
            d = -d
        h = d
        for idx in range(1, 250):
            an = -idx * (idx - a)
            b += 2.0
            d = an * d + b
            if abs(d) < tiny:
                d = tiny
            c = b + an / c
            if abs(c) < tiny:
                c = tiny
            d = 1.0 / d
            delta = d * c
            h *= delta
            if abs(delta - 1.0) < 1e-14:
                break
        return math.exp(-x + a * math.log(x) - math.lgamma(a)) * h

    @classmethod
    def chi_square_survival(cls, chi2_val: float, df: int) -> float:
        if df <= 0:
            return 1.0
        if chi2_val <= 0.0:
            return 1.0
        a = 0.5 * df
        x = 0.5 * chi2_val
        if x < a + 1.0:
            q = 1.0 - cls._gamma_p_series(a, x)
        else:
            q = cls._gamma_q_cf(a, x)
        return max(0.0, min(1.0, q))

    def probe_srm(
        self,
        observed_counts: Mapping[str, int],
        expected_weights: Mapping[str, float],
    ) -> SrmProbeResult:
        if not expected_weights:
            return SrmProbeResult(
                total_observed=0,
                degrees_of_freedom=0,
                chi_square_stat=0.0,
                p_value=1.0,
                alpha=self._srm_alpha,
                srm_detected=False,
                status_code="NO_EXPECTED_ARMS",
                arm_residuals={},
            )

        positive_arms = {arm: float(w) for arm, w in expected_weights.items() if float(w) > 0.0}
        if not positive_arms:
            return SrmProbeResult(
                total_observed=sum(int(v) for v in observed_counts.values()),
                degrees_of_freedom=0,
                chi_square_stat=0.0,
                p_value=1.0,
                alpha=self._srm_alpha,
                srm_detected=False,
                status_code="ZERO_EXPECTED_WEIGHT",
                arm_residuals={},
            )

        total_weight = sum(positive_arms.values())
        total_observed = sum(max(0, int(observed_counts.get(arm, 0))) for arm in positive_arms)
        if total_observed <= 0:
            return SrmProbeResult(
                total_observed=0,
                degrees_of_freedom=max(0, len(positive_arms) - 1),
                chi_square_stat=0.0,
                p_value=1.0,
                alpha=self._srm_alpha,
                srm_detected=False,
                status_code="EMPTY_OBSERVATIONS",
                arm_residuals={arm: 0.0 for arm in positive_arms},
            )

        df = max(0, len(positive_arms) - 1)
        if df == 0:
            return SrmProbeResult(
                total_observed=total_observed,
                degrees_of_freedom=0,
                chi_square_stat=0.0,
                p_value=1.0,
                alpha=self._srm_alpha,
                srm_detected=False,
                status_code="SINGLE_ARM_OK",
                arm_residuals={arm: 0.0 for arm in positive_arms},
            )

        chi2_stat = 0.0
        residuals: dict[str, float] = {}
        for arm in sorted(positive_arms):
            expected = total_observed * (positive_arms[arm] / total_weight)
            obs = float(max(0, int(observed_counts.get(arm, 0))))
            diff = obs - expected
            contrib = (diff * diff) / expected
            chi2_stat += contrib
            residuals[arm] = round(diff / math.sqrt(expected), 6)

        p_value = self.chi_square_survival(chi2_stat, df)
        srm_detected = p_value < self._srm_alpha
        status = "SRM_ALERT_SKEW" if srm_detected else "SRM_BALANCED"
        return SrmProbeResult(
            total_observed=total_observed,
            degrees_of_freedom=df,
            chi_square_stat=round(chi2_stat, 8),
            p_value=p_value,
            alpha=self._srm_alpha,
            srm_detected=srm_detected,
            status_code=status,
            arm_residuals=residuals,
        )

    def welford_channel_stats(self, channel_name: str, values: Sequence[float]) -> WelfordChannelStats:
        finite_vals = [float(v) for v in values if math.isfinite(float(v))]
        count = len(finite_vals)
        if count == 0:
            return WelfordChannelStats(
                channel_name=channel_name,
                count=0,
                mean=0.0,
                variance=0.0,
                std_safe=math.sqrt(self._welford_eps),
                min_value=0.0,
                max_value=0.0,
                zero_variance_guarded=True,
                z_scores=(),
            )

        anchor = finite_vals[0]
        shifted_mean = 0.0
        m2 = 0.0
        min_v = anchor
        max_v = anchor
        for idx, val in enumerate(finite_vals, start=1):
            centered = val - anchor
            delta = centered - shifted_mean
            shifted_mean += delta / idx
            delta2 = centered - shifted_mean
            m2 += delta * delta2
            if val < min_v:
                min_v = val
            if val > max_v:
                max_v = val

        mean = anchor + shifted_mean
        variance = max(0.0, m2 / count)
        zero_guarded = variance <= 1e-18
        std_safe = math.sqrt(variance + self._welford_eps)
        z_scores = tuple(((val - anchor) - shifted_mean) / std_safe for val in finite_vals)
        return WelfordChannelStats(
            channel_name=channel_name,
            count=count,
            mean=mean,
            variance=variance,
            std_safe=std_safe,
            min_value=min_v,
            max_value=max_v,
            zero_variance_guarded=zero_guarded,
            z_scores=z_scores,
        )

    def monitor_observations(
        self,
        observations: Sequence[AirsealObservation],
        expected_weights: Mapping[str, float],
    ) -> MonitorHealthReport:
        arm_counts: dict[str, int] = {}
        arm_leak_acc: dict[str, list[float]] = {}
        chamber_vals: list[float] = []
        leak_vals: list[float] = []

        for obs in observations:
            arm_counts[obs.arm_id] = arm_counts.get(obs.arm_id, 0) + 1
            if math.isfinite(obs.chamber_pa):
                chamber_vals.append(float(obs.chamber_pa))
            if math.isfinite(obs.leak_kpa_per_min):
                leak_vals.append(float(obs.leak_kpa_per_min))
                arm_leak_acc.setdefault(obs.arm_id, []).append(float(obs.leak_kpa_per_min))

        srm_result = self.probe_srm(arm_counts, expected_weights)
        chamber_stats = self.welford_channel_stats("chamber_pa", chamber_vals)
        leak_stats = self.welford_channel_stats("leak_kpa_per_min", leak_vals)

        arm_leak_means: dict[str, float] = {}
        for arm_id, vals in sorted(arm_leak_acc.items()):
            arm_stats = self.welford_channel_stats(f"leak_{arm_id}", vals)
            arm_leak_means[arm_id] = round(arm_stats.mean, 6)

        all_finite = (
            math.isfinite(srm_result.chi_square_stat)
            and math.isfinite(srm_result.p_value)
            and math.isfinite(chamber_stats.std_safe)
            and all(math.isfinite(z) for z in chamber_stats.z_scores)
            and math.isfinite(leak_stats.std_safe)
            and all(math.isfinite(z) for z in leak_stats.z_scores)
        )
        return MonitorHealthReport(
            srm=srm_result,
            chamber_pa_stats=chamber_stats,
            leak_rate_stats=leak_stats,
            arm_leak_means=arm_leak_means,
            all_finite=all_finite,
        )
