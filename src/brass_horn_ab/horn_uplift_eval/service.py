from __future__ import annotations

import math
from decimal import Decimal, getcontext
from typing import Sequence

from .contracts import (
    CupedUpliftReport,
    LogitCalibrationResult,
    UpliftSample,
)


class HornUpliftEvalService:
    """Shifted LogSumExp/Softmax calibration and CUPED/Welch uplift estimator."""

    def __init__(self, temperature: float = 1.15, min_variance_floor: float = 1e-12) -> None:
        if temperature <= 0.0:
            raise ValueError("temperature must be positive")
        self._temperature = temperature
        self._min_variance_floor = min_variance_floor

    @property
    def temperature(self) -> float:
        return self._temperature

    @staticmethod
    def shifted_logsumexp(logits: Sequence[float]) -> float:
        if not logits:
            return 0.0
        vals = [float(x) for x in logits]
        max_val = max(vals)
        if not math.isfinite(max_val):
            raise ValueError("logits contain non-finite value")
        acc = sum(math.exp(x - max_val) for x in vals)
        return max_val + math.log(acc)

    @classmethod
    def shifted_softmax(cls, logits: Sequence[float], temperature: float = 1.0) -> tuple[float, ...]:
        if not logits:
            return ()
        if temperature <= 0.0:
            raise ValueError("temperature must be positive")
        scaled = [float(x) / temperature for x in logits]
        lse = cls.shifted_logsumexp(scaled)
        probs = [math.exp(v - lse) for v in scaled]
        total = sum(probs)
        if total <= 0.0:
            uniform = 1.0 / len(probs)
            return tuple(uniform for _ in probs)
        return tuple(p / total for p in probs)

    @staticmethod
    def decimal_oracle_softmax(logits: Sequence[float], temperature: float = 1.0, digits: int = 50) -> tuple[float, ...]:
        if not logits:
            return ()
        ctx = getcontext()
        old_prec = ctx.prec
        ctx.prec = max(50, digits)
        try:
            temp_dec = Decimal(str(temperature))
            scaled = [Decimal(str(x)) / temp_dec for x in logits]
            max_dec = max(scaled)
            exps = [(v - max_dec).exp() for v in scaled]
            denom = sum(exps)
            return tuple(float(e / denom) for e in exps)
        finally:
            ctx.prec = old_prec

    def calibrate_logits(self, logits: Sequence[float], temperature: float | None = None) -> LogitCalibrationResult:
        temp = self._temperature if temperature is None else temperature
        if not logits:
            return LogitCalibrationResult(
                temperature=temp,
                log_sum_exp=0.0,
                probabilities=(),
                entropy=0.0,
                max_probability=0.0,
                all_finite=True,
            )
        scaled = [float(x) / temp for x in logits]
        lse = self.shifted_logsumexp(scaled)
        probs = self.shifted_softmax(logits, temperature=temp)
        entropy = -sum(p * math.log(p) for p in probs if p > 0.0)
        all_finite = math.isfinite(lse) and math.isfinite(entropy) and all(math.isfinite(p) for p in probs)
        return LogitCalibrationResult(
            temperature=temp,
            log_sum_exp=lse,
            probabilities=probs,
            entropy=entropy,
            max_probability=max(probs),
            all_finite=all_finite,
        )

    @staticmethod
    def _mean_and_var(values: Sequence[float]) -> tuple[float, float]:
        n = len(values)
        if n == 0:
            return 0.0, 0.0
        mean = 0.0
        m2 = 0.0
        for idx, x in enumerate(values, start=1):
            delta = x - mean
            mean += delta / idx
            m2 += delta * (x - mean)
        var = max(0.0, m2 / max(1, n - 1)) if n > 1 else 0.0
        return mean, var

    def _compute_cuped_theta(self, y_vals: Sequence[float], x_vals: Sequence[float]) -> float:
        n = len(y_vals)
        if n < 2 or len(x_vals) != n:
            return 0.0
        mean_x, var_x = self._mean_and_var(x_vals)
        mean_y, _ = self._mean_and_var(y_vals)
        if var_x <= self._min_variance_floor:
            return 0.0
        cov = sum((y - mean_y) * (x - mean_x) for y, x in zip(y_vals, x_vals)) / (n - 1)
        return cov / var_x

    def evaluate_uplift(
        self,
        control_samples: Sequence[UpliftSample],
        treatment_samples: Sequence[UpliftSample],
    ) -> CupedUpliftReport:
        cal_results = tuple(
            self.calibrate_logits(sample.logits)
            for sample in list(control_samples) + list(treatment_samples)
            if sample.logits
        )

        n_c = len(control_samples)
        n_t = len(treatment_samples)
        if n_c == 0 or n_t == 0:
            status = "EMPTY_BOTH_ARMS" if (n_c == 0 and n_t == 0) else (
                "EMPTY_CONTROL_ARM" if n_c == 0 else "EMPTY_TREATMENT_ARM"
            )
            return CupedUpliftReport(
                control_count=n_c,
                treatment_count=n_t,
                raw_control_mean=0.0,
                raw_treatment_mean=0.0,
                raw_uplift=0.0,
                cuped_theta=0.0,
                cuped_control_mean=0.0,
                cuped_treatment_mean=0.0,
                cuped_uplift=0.0,
                variance_reduction_ratio=0.0,
                welch_t_stat=0.0,
                ci_95_low=0.0,
                ci_95_high=0.0,
                status_code=status,
                calibration_samples=cal_results,
            )

        y_c = [float(s.outcome_seal_score) for s in control_samples]
        y_t = [float(s.outcome_seal_score) for s in treatment_samples]
        x_c = [float(s.pre_bore_score) for s in control_samples]
        x_t = [float(s.pre_bore_score) for s in treatment_samples]

        raw_c_mean, raw_c_var = self._mean_and_var(y_c)
        raw_t_mean, raw_t_var = self._mean_and_var(y_t)
        raw_uplift = raw_t_mean - raw_c_mean

        pooled_y = y_c + y_t
        pooled_x = x_c + x_t
        pooled_x_mean, _ = self._mean_and_var(pooled_x)
        theta = self._compute_cuped_theta(pooled_y, pooled_x)

        adj_c = [y - theta * (x - pooled_x_mean) for y, x in zip(y_c, x_c)]
        adj_t = [y - theta * (x - pooled_x_mean) for y, x in zip(y_t, x_t)]

        cuped_c_mean, cuped_c_var = self._mean_and_var(adj_c)
        cuped_t_mean, cuped_t_var = self._mean_and_var(adj_t)
        cuped_uplift = cuped_t_mean - cuped_c_mean

        raw_se2 = (raw_c_var / n_c) + (raw_t_var / n_t)
        cuped_se2 = (cuped_c_var / n_c) + (cuped_t_var / n_t)
        if raw_se2 > self._min_variance_floor:
            var_red = max(0.0, min(1.0, (raw_se2 - cuped_se2) / raw_se2))
        else:
            var_red = 0.0

        se_safe = math.sqrt(max(cuped_se2, self._min_variance_floor))
        welch_t = cuped_uplift / se_safe
        ci_half = 1.96 * se_safe

        return CupedUpliftReport(
            control_count=n_c,
            treatment_count=n_t,
            raw_control_mean=round(raw_c_mean, 6),
            raw_treatment_mean=round(raw_t_mean, 6),
            raw_uplift=round(raw_uplift, 6),
            cuped_theta=round(theta, 6),
            cuped_control_mean=round(cuped_c_mean, 6),
            cuped_treatment_mean=round(cuped_t_mean, 6),
            cuped_uplift=round(cuped_uplift, 6),
            variance_reduction_ratio=round(var_red, 6),
            welch_t_stat=round(welch_t, 6),
            ci_95_low=round(cuped_uplift - ci_half, 6),
            ci_95_high=round(cuped_uplift + ci_half, 6),
            status_code="OK",
            calibration_samples=cal_results,
        )
