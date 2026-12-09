from __future__ import annotations

import hashlib
from datetime import datetime, timezone
from typing import Sequence

from .contracts import (
    ArmSpec,
    ExperimentWindowSpec,
    RoutingDecision,
    RoutingRequest,
    WindowConflict,
    WindowOverlapReport,
)


class BrassRequestRouter:
    """Deterministic SHA-256 salted slot router with UTC half-open window & overlap guards."""

    def __init__(self, total_slots: int = 10000, global_salt: str = "horn-lapping-2026") -> None:
        if total_slots <= 0:
            raise ValueError("total_slots must be positive")
        self._total_slots = total_slots
        self._global_salt = global_salt

    @property
    def total_slots(self) -> int:
        return self._total_slots

    @staticmethod
    def parse_utc_timestamp(ts_text: str) -> datetime:
        cleaned = ts_text.strip()
        if not cleaned:
            raise ValueError("empty timestamp")
        if cleaned.endswith("Z") or cleaned.endswith("z"):
            cleaned = cleaned[:-1] + "+00:00"
        parsed = datetime.fromisoformat(cleaned)
        if parsed.tzinfo is None:
            return parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)

    @classmethod
    def format_utc(cls, dt: datetime) -> str:
        utc_dt = dt.astimezone(timezone.utc)
        return utc_dt.strftime("%Y-%m-%dT%H:%M:%SZ")

    def compute_slot(self, work_order_key: str, layer_salt: str, override_salt: str = "") -> int:
        if not work_order_key:
            raise ValueError("work_order_key must not be empty")
        material = f"{self._global_salt}|{layer_salt}|{override_salt}|{work_order_key}".encode("utf-8")
        digest = hashlib.sha256(material).digest()
        raw_int = int.from_bytes(digest[:8], byteorder="big", signed=False)
        return raw_int % self._total_slots

    def _validate_single_window(self, spec: ExperimentWindowSpec) -> tuple[datetime | None, datetime | None, list[WindowConflict]]:
        conflicts: list[WindowConflict] = []
        try:
            start_dt = self.parse_utc_timestamp(spec.exp_start_utc)
            end_dt = self.parse_utc_timestamp(spec.exp_end_utc)
        except ValueError as exc:
            conflicts.append(
                WindowConflict(
                    exp_id=spec.exp_id,
                    left_version=spec.version,
                    right_version=spec.version,
                    conflict_kind="MALFORMED_UTC",
                    detail=str(exc),
                )
            )
            return None, None, conflicts

        if start_dt >= end_dt:
            conflicts.append(
                WindowConflict(
                    exp_id=spec.exp_id,
                    left_version=spec.version,
                    right_version=spec.version,
                    conflict_kind="INVERTED_OR_EMPTY_WINDOW",
                    detail=f"[{spec.exp_start_utc}, {spec.exp_end_utc}) is empty or inverted",
                )
            )

        if spec.slot_start < 0 or spec.slot_end > self._total_slots or spec.slot_start >= spec.slot_end:
            conflicts.append(
                WindowConflict(
                    exp_id=spec.exp_id,
                    left_version=spec.version,
                    right_version=spec.version,
                    conflict_kind="INVALID_SLOT_RANGE",
                    detail=f"slot range [{spec.slot_start}, {spec.slot_end}) outside [0, {self._total_slots})",
                )
            )
        return start_dt, end_dt, conflicts

    def detect_window_conflicts(self, specs: Sequence[ExperimentWindowSpec]) -> WindowOverlapReport:
        parsed_bounds: list[tuple[ExperimentWindowSpec, datetime, datetime]] = []
        conflicts: list[WindowConflict] = []
        quarantined: set[str] = set()

        for spec in specs:
            if spec.status.upper() in {"TRIPPED", "ROLLED_BACK", "ARCHIVED"}:
                continue
            start_dt, end_dt, local_issues = self._validate_single_window(spec)
            if local_issues:
                conflicts.extend(local_issues)
                quarantined.add(spec.exp_id)
                continue
            assert start_dt is not None and end_dt is not None
            parsed_bounds.append((spec, start_dt, end_dt))

        ordered = sorted(
            parsed_bounds,
            key=lambda item: (item[0].layer_id, item[0].exp_id, item[0].version, item[1]),
        )
        for idx in range(len(ordered)):
            left_spec, left_start, left_end = ordered[idx]
            for jdx in range(idx + 1, len(ordered)):
                right_spec, right_start, right_end = ordered[jdx]
                if left_spec.layer_id != right_spec.layer_id:
                    continue
                time_overlap_start = max(left_start, right_start)
                time_overlap_end = min(left_end, right_end)
                if time_overlap_start >= time_overlap_end:
                    continue
                slot_overlap_start = max(left_spec.slot_start, right_spec.slot_start)
                slot_overlap_end = min(left_spec.slot_end, right_spec.slot_end)
                if slot_overlap_start >= slot_overlap_end:
                    continue
                kind = "SAME_EXP_VERSION_OVERLAP" if left_spec.exp_id == right_spec.exp_id else "LAYER_SLOT_TIME_OVERLAP"
                conflicts.append(
                    WindowConflict(
                        exp_id=left_spec.exp_id,
                        left_version=left_spec.version,
                        right_version=right_spec.version,
                        conflict_kind=kind,
                        detail=(
                            f"layer={left_spec.layer_id} {left_spec.exp_id}:v{left_spec.version} "
                            f"overlaps {right_spec.exp_id}:v{right_spec.version} "
                            f"slots [{slot_overlap_start}, {slot_overlap_end})"
                        ),
                        overlap_start_utc=self.format_utc(time_overlap_start),
                        overlap_end_utc=self.format_utc(time_overlap_end),
                    )
                )
                quarantined.add(left_spec.exp_id)
                quarantined.add(right_spec.exp_id)

        return WindowOverlapReport(
            has_conflicts=bool(conflicts),
            quarantined_exp_ids=tuple(sorted(quarantined)),
            conflicts=tuple(conflicts),
        )

    @staticmethod
    def _select_arm_by_slot(slot_id: int, spec: ExperimentWindowSpec) -> ArmSpec:
        span = spec.slot_end - spec.slot_start
        offset = slot_id - spec.slot_start
        total_weight = sum(max(0.0, arm.weight) for arm in spec.arms)
        if total_weight <= 0.0 or not spec.arms:
            return ArmSpec(arm_id=spec.control_arm, weight=1.0, is_control=True)

        scaled_pos = (offset + 0.5) / float(span)
        cumulative = 0.0
        for arm in spec.arms:
            cumulative += max(0.0, arm.weight) / total_weight
            if scaled_pos < cumulative:
                return arm
        return spec.arms[-1]

    def route_experiment(
        self,
        request: RoutingRequest,
        specs: Sequence[ExperimentWindowSpec],
        reject_on_overlap: bool = True,
    ) -> list[RoutingDecision]:
        req_dt = self.parse_utc_timestamp(request.request_utc)
        req_utc_str = self.format_utc(req_dt)
        overlap_report = self.detect_window_conflicts(specs)
        quarantined = set(overlap_report.quarantined_exp_ids) if reject_on_overlap else set()

        decisions: list[RoutingDecision] = []
        ordered_specs = sorted(specs, key=lambda s: (s.layer_id, s.exp_id, s.version))
        for spec in ordered_specs:
            slot_id = self.compute_slot(request.work_order_key, spec.layer_salt, request.override_salt)
            control_pool = tuple(
                arm.tech_pool for arm in spec.arms if arm.arm_id == spec.control_arm
            )
            fallback_pool = control_pool[0] if control_pool else ()

            if spec.exp_id in quarantined:
                decisions.append(
                    RoutingDecision(
                        request_id=request.request_id,
                        layer_id=spec.layer_id,
                        exp_id=spec.exp_id,
                        version=spec.version,
                        slot_id=slot_id,
                        assigned_arm=spec.control_arm,
                        is_control_fallback=True,
                        reason_code="WINDOW_OVERLAP_CONFLICT",
                        normalized_request_utc=req_utc_str,
                        tech_pool=fallback_pool,
                    )
                )
                continue

            if spec.status.upper() in {"TRIPPED", "ROLLED_BACK"}:
                decisions.append(
                    RoutingDecision(
                        request_id=request.request_id,
                        layer_id=spec.layer_id,
                        exp_id=spec.exp_id,
                        version=spec.version,
                        slot_id=slot_id,
                        assigned_arm=spec.control_arm,
                        is_control_fallback=True,
                        reason_code=f"BREAKER_{spec.status.upper()}_CONTROL",
                        normalized_request_utc=req_utc_str,
                        tech_pool=fallback_pool,
                    )
                )
                continue

            start_dt = self.parse_utc_timestamp(spec.exp_start_utc)
            end_dt = self.parse_utc_timestamp(spec.exp_end_utc)
            if not (start_dt <= req_dt < end_dt):
                decisions.append(
                    RoutingDecision(
                        request_id=request.request_id,
                        layer_id=spec.layer_id,
                        exp_id=spec.exp_id,
                        version=spec.version,
                        slot_id=slot_id,
                        assigned_arm=spec.control_arm,
                        is_control_fallback=True,
                        reason_code="OUTSIDE_HALF_OPEN_WINDOW",
                        normalized_request_utc=req_utc_str,
                        tech_pool=fallback_pool,
                    )
                )
                continue

            if not (spec.slot_start <= slot_id < spec.slot_end):
                decisions.append(
                    RoutingDecision(
                        request_id=request.request_id,
                        layer_id=spec.layer_id,
                        exp_id=spec.exp_id,
                        version=spec.version,
                        slot_id=slot_id,
                        assigned_arm=spec.control_arm,
                        is_control_fallback=True,
                        reason_code="OUTSIDE_SLOT_RANGE",
                        normalized_request_utc=req_utc_str,
                        tech_pool=fallback_pool,
                    )
                )
                continue

            chosen_arm = self._select_arm_by_slot(slot_id, spec)
            decisions.append(
                RoutingDecision(
                    request_id=request.request_id,
                    layer_id=spec.layer_id,
                    exp_id=spec.exp_id,
                    version=spec.version,
                    slot_id=slot_id,
                    assigned_arm=chosen_arm.arm_id,
                    is_control_fallback=(chosen_arm.arm_id == spec.control_arm),
                    reason_code="ASSIGNED_IN_WINDOW",
                    normalized_request_utc=req_utc_str,
                    tech_pool=chosen_arm.tech_pool,
                )
            )
        return decisions
