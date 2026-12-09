from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class LayerCandidate:
    layer_id: str
    alloy_scope: str
    mutex_domain: str
    priority_rank: int
    spec_weight: float
    exp_id: str
    assigned_arm: str
    tech_pool: tuple[str, ...] = ()
    is_control_fallback: bool = False

    def to_dict(self) -> dict[str, object]:
        return {
            "layer_id": self.layer_id,
            "alloy_scope": self.alloy_scope,
            "mutex_domain": self.mutex_domain,
            "priority_rank": self.priority_rank,
            "spec_weight": self.spec_weight,
            "exp_id": self.exp_id,
            "assigned_arm": self.assigned_arm,
            "tech_pool": list(self.tech_pool),
            "is_control_fallback": self.is_control_fallback,
        }


@dataclass(frozen=True)
class MutexDirective:
    rule_id: str
    mutex_domain: str
    winning_layer: str
    suppressed_layers: tuple[str, ...]
    priority_rank: int
    spec_weight: float
    reason: str

    def to_dict(self) -> dict[str, object]:
        return {
            "rule_id": self.rule_id,
            "mutex_domain": self.mutex_domain,
            "winning_layer": self.winning_layer,
            "suppressed_layers": list(self.suppressed_layers),
            "priority_rank": self.priority_rank,
            "spec_weight": self.spec_weight,
            "reason": self.reason,
        }


@dataclass(frozen=True)
class ArbitrationAudit:
    mutex_domain: str
    winning_layer: str
    suppressed_layer: str
    applied_rule_id: str
    priority_tuple: tuple[int, float, str]
    reason: str

    def to_dict(self) -> dict[str, object]:
        return {
            "mutex_domain": self.mutex_domain,
            "winning_layer": self.winning_layer,
            "suppressed_layer": self.suppressed_layer,
            "applied_rule_id": self.applied_rule_id,
            "priority_tuple": list(self.priority_tuple),
            "reason": self.reason,
        }


@dataclass(frozen=True)
class ResolvedLayerSlot:
    layer_id: str
    mutex_domain: str
    exp_id: str
    assigned_arm: str
    selected_tech_id: str
    disposition: str
    priority_rank: int

    def to_dict(self) -> dict[str, object]:
        return {
            "layer_id": self.layer_id,
            "mutex_domain": self.mutex_domain,
            "exp_id": self.exp_id,
            "assigned_arm": self.assigned_arm,
            "selected_tech_id": self.selected_tech_id,
            "disposition": self.disposition,
            "priority_rank": self.priority_rank,
        }


@dataclass(frozen=True)
class OrthogonalMatrixResult:
    request_id: str
    piston_alloy: str
    config_hash: str
    cache_hit: bool
    active_layers: tuple[ResolvedLayerSlot, ...]
    suppressed_layers: tuple[ResolvedLayerSlot, ...]
    conflict_audits: tuple[ArbitrationAudit, ...] = field(default_factory=tuple)
    recommended_tech_id: str = ""
    signature_digest: str = ""

    def to_dict(self) -> dict[str, object]:
        return {
            "request_id": self.request_id,
            "piston_alloy": self.piston_alloy,
            "config_hash": self.config_hash,
            "cache_hit": self.cache_hit,
            "active_layers": [item.to_dict() for item in self.active_layers],
            "suppressed_layers": [item.to_dict() for item in self.suppressed_layers],
            "conflict_audits": [item.to_dict() for item in self.conflict_audits],
            "recommended_tech_id": self.recommended_tech_id,
            "signature_digest": self.signature_digest,
        }
