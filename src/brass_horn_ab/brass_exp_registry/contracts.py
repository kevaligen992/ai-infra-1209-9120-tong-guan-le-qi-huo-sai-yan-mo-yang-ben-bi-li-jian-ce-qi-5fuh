from __future__ import annotations

from dataclasses import dataclass, field


class VersionConflictError(RuntimeError):
    """Raised when optimistic lock expected_version does not match current registry version."""

    def __init__(self, exp_id: str, expected_version: int, actual_version: int) -> None:
        super().__init__(
            f"Optimistic lock conflict for {exp_id}: expected_version={expected_version}, actual_version={actual_version}"
        )
        self.exp_id = exp_id
        self.expected_version = expected_version
        self.actual_version = actual_version


@dataclass(frozen=True)
class ExperimentSnapshot:
    exp_id: str
    layer_id: str
    version: int
    status: str
    control_arm: str
    config_hash: str
    payload: dict[str, object]
    updated_utc: str
    reason: str = ""

    def to_dict(self) -> dict[str, object]:
        return {
            "exp_id": self.exp_id,
            "layer_id": self.layer_id,
            "version": self.version,
            "status": self.status,
            "control_arm": self.control_arm,
            "config_hash": self.config_hash,
            "payload": dict(self.payload),
            "updated_utc": self.updated_utc,
            "reason": self.reason,
        }


@dataclass(frozen=True)
class InvalidationDispatch:
    target_module: str
    previous_config_hash: str
    new_config_hash: str
    cleared_entries: int
    dispatched_utc: str

    def to_dict(self) -> dict[str, object]:
        return {
            "target_module": self.target_module,
            "previous_config_hash": self.previous_config_hash,
            "new_config_hash": self.new_config_hash,
            "cleared_entries": self.cleared_entries,
            "dispatched_utc": self.dispatched_utc,
        }


@dataclass(frozen=True)
class RegistryTransitionResult:
    action: str
    snapshot: ExperimentSnapshot
    previous_config_hash: str
    new_config_hash: str
    invalidations: tuple[InvalidationDispatch, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, object]:
        return {
            "action": self.action,
            "snapshot": self.snapshot.to_dict(),
            "previous_config_hash": self.previous_config_hash,
            "new_config_hash": self.new_config_hash,
            "invalidations": [item.to_dict() for item in self.invalidations],
        }
