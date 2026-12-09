from __future__ import annotations

import hashlib
import json
import math
import threading
from datetime import datetime, timedelta, timezone
from typing import Sequence

from .contracts import (
    ArmReworkSummary,
    BreakerDecision,
    BreakerPolicy,
    ReworkEvent,
    RollbackDirective,
)


class LappingCapBreakerService:
    """30-day air-seal rework guardrail circuit-breaker cached by config_hash."""

    def __init__(self, policy: BreakerPolicy | None = None, initial_config_hash: str = "seed-v1") -> None:
        self._policy = policy or BreakerPolicy()
        self._config_hash = initial_config_hash
        self._lock = threading.RLock()
        self._cache: dict[tuple[str, str, str, str], BreakerDecision] = {}
        self._invalidation_log: list[dict[str, str]] = []

    @property
    def policy(self) -> BreakerPolicy:
        with self._lock:
            return self._policy

    @property
    def config_hash(self) -> str:
        with self._lock:
            return self._config_hash

    @property
    def cache_size(self) -> int:
        with self._lock:
            return len(self._cache)

    @property
    def invalidation_history(self) -> list[dict[str, str]]:
        with self._lock:
            return list(self._invalidation_log)

    def invalidate_cache(
        self,
        new_config_hash: str,
        new_policy: BreakerPolicy | None = None,
        reason: str = "config_updated",
    ) -> int:
        with self._lock:
            cleared = len(self._cache)
            previous = self._config_hash
            self._cache.clear()
            self._config_hash = new_config_hash
            if new_policy is not None:
                self._policy = new_policy
            self._invalidation_log.append(
                {
                    "previous_config_hash": previous,
                    "new_config_hash": new_config_hash,
                    "cleared_entries": str(cleared),
                    "reason": reason,
                }
            )
            return cleared

    @staticmethod
    def _parse_utc(ts_text: str) -> datetime:
        cleaned = ts_text.strip()
        if cleaned.endswith("Z") or cleaned.endswith("z"):
            cleaned = cleaned[:-1] + "+00:00"
        dt = datetime.fromisoformat(cleaned)
        if dt.tzinfo is None:
            return dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)

    @staticmethod
    def wilson_interval(successes: int, total: int, z: float = 1.96) -> tuple[float, float]:
        if total <= 0:
            return 0.0, 1.0
        p_hat = successes / float(total)
        z2 = z * z
        denom = 1.0 + z2 / total
        center = (p_hat + z2 / (2.0 * total)) / denom
        half_width = (z * math.sqrt((p_hat * (1.0 - p_hat) + z2 / (4.0 * total)) / total)) / denom
        return max(0.0, center - half_width), min(1.0, center + half_width)

    @staticmethod
    def _events_digest(events: Sequence[ReworkEvent], policy: BreakerPolicy) -> str:
        payload = json.dumps(
            {
                "policy": policy.to_dict(),
                "events": sorted(
                    [
                        (
                            e.event_id,
                            e.exp_id,
                            e.arm_id,
                            e.recorded_utc,
                            round(e.leak_kpa_per_min, 6),
                            e.reworked_30d,
                        )
                        for e in events
                    ]
                ),
            },
            sort_keys=True,
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]

    def evaluate_breaker(
        self,
        exp_id: str,
        control_arm: str,
        events: Sequence[ReworkEvent],
        reference_utc: str,
        use_cache: bool = True,
    ) -> BreakerDecision:
        with self._lock:
            active_hash = self._config_hash
            active_policy = self._policy
            ref_dt = self._parse_utc(reference_utc)
            ref_norm = ref_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
            cache_key = (active_hash, exp_id, ref_norm, self._events_digest(events, active_policy))
            if use_cache and cache_key in self._cache:
                cached = self._cache[cache_key]
                return BreakerDecision(
                    exp_id=cached.exp_id,
                    config_hash=cached.config_hash,
                    reference_utc=cached.reference_utc,
                    tripped=cached.tripped,
                    cache_hit=True,
                    control_arm=cached.control_arm,
                    arm_summaries=cached.arm_summaries,
                    excluded_outside_window=cached.excluded_outside_window,
                    rollback_directive=cached.rollback_directive,
                    reason_codes=cached.reason_codes,
                )

        window_start = ref_dt - timedelta(days=active_policy.window_days)
        by_arm: dict[str, list[ReworkEvent]] = {}
        excluded = 0
        for ev in events:
            if ev.exp_id != exp_id:
                continue
            ev_dt = self._parse_utc(ev.recorded_utc)
            if not (window_start <= ev_dt < ref_dt):
                excluded += 1
                continue
            by_arm.setdefault(ev.arm_id, []).append(ev)

        summaries: list[ArmReworkSummary] = []
        ctrl_rate = 0.0
        for arm_id in sorted(by_arm):
            arm_events = by_arm[arm_id]
            n = len(arm_events)
            reworks = sum(1 for item in arm_events if item.reworked_30d)
            rate = reworks / float(n) if n > 0 else 0.0
            low, high = self.wilson_interval(reworks, n, z=active_policy.wilson_z)
            mean_leak = sum(item.leak_kpa_per_min for item in arm_events) / float(n) if n > 0 else 0.0
            summary = ArmReworkSummary(
                arm_id=arm_id,
                sample_count=n,
                rework_count=reworks,
                rework_rate=round(rate, 6),
                wilson_lower=round(low, 6),
                wilson_upper=round(high, 6),
                mean_leak_kpa_min=round(mean_leak, 6),
            )
            summaries.append(summary)
            if arm_id == control_arm:
                ctrl_rate = rate

        tripped_arms: list[str] = []
        reasons: list[str] = []
        total_window_events = sum(s.sample_count for s in summaries)

        for summary in summaries:
            if summary.arm_id == control_arm:
                continue
            if summary.sample_count < active_policy.min_observations:
                continue
            uplift_rework = summary.rework_rate - ctrl_rate
            arm_tripped = False
            if summary.rework_rate > active_policy.max_rework_rate:
                reasons.append(
                    f"REWORK_RATE_BREACH:{summary.arm_id}:{summary.rework_rate:.3f}>{active_policy.max_rework_rate:.3f}"
                )
                arm_tripped = True
            if uplift_rework > active_policy.max_rework_uplift:
                reasons.append(
                    f"REWORK_UPLIFT_BREACH:{summary.arm_id}:+{uplift_rework:.3f}>{active_policy.max_rework_uplift:.3f}"
                )
                arm_tripped = True
            if summary.mean_leak_kpa_min > active_policy.max_mean_leak_kpa_min:
                reasons.append(
                    f"AIRSEAL_LEAK_SPIKE:{summary.arm_id}:{summary.mean_leak_kpa_min:.3f}>{active_policy.max_mean_leak_kpa_min:.3f}"
                )
                arm_tripped = True
            if arm_tripped:
                tripped_arms.append(summary.arm_id)

        tripped = bool(tripped_arms)
        directive: RollbackDirective | None = None
        if tripped:
            directive = RollbackDirective(
                exp_id=exp_id,
                target_control_arm=control_arm,
                tripped_arms=tuple(sorted(tripped_arms)),
                trigger_reasons=tuple(reasons),
                issued_utc=ref_norm,
            )
        elif total_window_events == 0:
            reasons.append("NO_WINDOW_EVENTS")
        else:
            reasons.append("GUARDRAIL_HEALTHY")

        decision = BreakerDecision(
            exp_id=exp_id,
            config_hash=active_hash,
            reference_utc=ref_norm,
            tripped=tripped,
            cache_hit=False,
            control_arm=control_arm,
            arm_summaries=tuple(summaries),
            excluded_outside_window=excluded,
            rollback_directive=directive,
            reason_codes=tuple(reasons),
        )

        with self._lock:
            if use_cache and active_hash == self._config_hash:
                self._cache[cache_key] = decision
        return decision
