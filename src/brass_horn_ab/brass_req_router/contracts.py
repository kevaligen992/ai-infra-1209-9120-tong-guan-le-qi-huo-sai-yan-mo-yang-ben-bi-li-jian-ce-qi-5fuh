from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class ArmSpec:
    arm_id: str
    weight: float
    tech_pool: tuple[str, ...] = ()
    is_control: bool = False

    def __post_init__(self) -> None:
        if not self.arm_id:
            raise ValueError("arm_id must not be empty")
        if self.weight < 0.0:
            raise ValueError(f"arm weight must be non-negative: {self.weight}")

    def to_dict(self) -> dict[str, object]:
        return {
            "arm_id": self.arm_id,
            "weight": self.weight,
            "tech_pool": list(self.tech_pool),
            "is_control": self.is_control,
        }


@dataclass(frozen=True)
class ExperimentWindowSpec:
    exp_id: str
    layer_id: str
    version: int
    exp_start_utc: str
    exp_end_utc: str
    slot_start: int
    slot_end: int
    layer_salt: str
    control_arm: str
    arms: tuple[ArmSpec, ...]
    status: str = "ACTIVE"

    def to_dict(self) -> dict[str, object]:
        return {
            "exp_id": self.exp_id,
            "layer_id": self.layer_id,
            "version": self.version,
            "exp_start_utc": self.exp_start_utc,
            "exp_end_utc": self.exp_end_utc,
            "slot_start": self.slot_start,
            "slot_end": self.slot_end,
            "layer_salt": self.layer_salt,
            "control_arm": self.control_arm,
            "arms": [arm.to_dict() for arm in self.arms],
            "status": self.status,
        }


@dataclass(frozen=True)
class RoutingRequest:
    request_id: str
    work_order_key: str
    instrument_type: str
    piston_alloy: str
    request_utc: str
    override_salt: str = ""

    def to_dict(self) -> dict[str, object]:
        return {
            "request_id": self.request_id,
            "work_order_key": self.work_order_key,
            "instrument_type": self.instrument_type,
            "piston_alloy": self.piston_alloy,
            "request_utc": self.request_utc,
            "override_salt": self.override_salt,
        }


@dataclass(frozen=True)
class WindowConflict:
    exp_id: str
    left_version: int
    right_version: int
    conflict_kind: str
    detail: str
    overlap_start_utc: str = ""
    overlap_end_utc: str = ""

    def to_dict(self) -> dict[str, object]:
        return {
            "exp_id": self.exp_id,
            "left_version": self.left_version,
            "right_version": self.right_version,
            "conflict_kind": self.conflict_kind,
            "detail": self.detail,
            "overlap_start_utc": self.overlap_start_utc,
            "overlap_end_utc": self.overlap_end_utc,
        }


@dataclass(frozen=True)
class WindowOverlapReport:
    has_conflicts: bool
    quarantined_exp_ids: tuple[str, ...]
    conflicts: tuple[WindowConflict, ...] = ()

    def to_dict(self) -> dict[str, object]:
        return {
            "has_conflicts": self.has_conflicts,
            "quarantined_exp_ids": list(self.quarantined_exp_ids),
            "conflicts": [item.to_dict() for item in self.conflicts],
        }


@dataclass(frozen=True)
class RoutingDecision:
    request_id: str
    layer_id: str
    exp_id: str
    version: int
    slot_id: int
    assigned_arm: str
    is_control_fallback: bool
    reason_code: str
    normalized_request_utc: str
    tech_pool: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, object]:
        return {
            "request_id": self.request_id,
            "layer_id": self.layer_id,
            "exp_id": self.exp_id,
            "version": self.version,
            "slot_id": self.slot_id,
            "assigned_arm": self.assigned_arm,
            "is_control_fallback": self.is_control_fallback,
            "reason_code": self.reason_code,
            "normalized_request_utc": self.normalized_request_utc,
            "tech_pool": list(self.tech_pool),
        }
