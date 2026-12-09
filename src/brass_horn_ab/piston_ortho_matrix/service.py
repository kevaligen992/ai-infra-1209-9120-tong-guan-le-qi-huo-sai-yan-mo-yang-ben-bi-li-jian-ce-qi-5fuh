from __future__ import annotations

import hashlib
import json
import threading
from typing import Sequence

from .contracts import (
    ArbitrationAudit,
    LayerCandidate,
    MutexDirective,
    OrthogonalMatrixResult,
    ResolvedLayerSlot,
)


class PistonOrthoMatrixService:
    """Order-invariant orthogonal layer & mutual-exclusion priority arbitrator cached by config_hash."""

    def __init__(self, initial_config_hash: str = "seed-v1") -> None:
        self._config_hash = initial_config_hash
        self._lock = threading.RLock()
        self._cache: dict[tuple[str, str, str, str], OrthogonalMatrixResult] = {}
        self._invalidation_log: list[dict[str, str]] = []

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

    def invalidate_cache(self, new_config_hash: str, reason: str = "config_updated") -> int:
        with self._lock:
            cleared = len(self._cache)
            previous = self._config_hash
            self._cache.clear()
            self._config_hash = new_config_hash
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
    def _alloy_matches(alloy_scope: str, piston_alloy: str) -> bool:
        scope = alloy_scope.strip().lower()
        target = piston_alloy.strip().lower()
        return scope in {"all", "*", target}

    @staticmethod
    def _canonical_candidate_key(candidate: LayerCandidate) -> tuple[int, float, str, str]:
        return (
            -candidate.priority_rank,
            -round(candidate.spec_weight, 8),
            candidate.layer_id,
            candidate.exp_id,
        )

    @staticmethod
    def _canonical_rule_key(rule: MutexDirective) -> tuple[int, float, str, str]:
        return (
            -rule.priority_rank,
            -round(rule.spec_weight, 8),
            rule.winning_layer,
            rule.rule_id,
        )

    @staticmethod
    def _choose_tech_from_pool(candidate: LayerCandidate, request_id: str) -> str:
        if not candidate.tech_pool:
            return "LUTHIER-UNASSIGNED"
        ordered_pool = sorted(candidate.tech_pool)
        material = f"{request_id}|{candidate.layer_id}|{candidate.assigned_arm}".encode("utf-8")
        idx = int.from_bytes(hashlib.sha256(material).digest()[:4], "big") % len(ordered_pool)
        return ordered_pool[idx]

    @staticmethod
    def _build_cache_key(
        config_hash: str,
        piston_alloy: str,
        candidates: Sequence[LayerCandidate],
        rules: Sequence[MutexDirective],
    ) -> tuple[str, str, str, str]:
        cand_sig = json.dumps(
            sorted(
                [
                    (
                        c.layer_id,
                        c.alloy_scope,
                        c.mutex_domain,
                        c.priority_rank,
                        round(c.spec_weight, 8),
                        c.exp_id,
                        c.assigned_arm,
                        list(sorted(c.tech_pool)),
                        c.is_control_fallback,
                    )
                    for c in candidates
                ]
            ),
            sort_keys=True,
        )
        rule_sig = json.dumps(
            sorted(
                [
                    (
                        r.rule_id,
                        r.mutex_domain,
                        r.winning_layer,
                        list(sorted(r.suppressed_layers)),
                        r.priority_rank,
                        round(r.spec_weight, 8),
                    )
                    for r in rules
                ]
            ),
            sort_keys=True,
        )
        return (
            config_hash,
            piston_alloy.strip().lower(),
            hashlib.sha256(cand_sig.encode("utf-8")).hexdigest()[:16],
            hashlib.sha256(rule_sig.encode("utf-8")).hexdigest()[:16],
        )

    def arbitrate_layers(
        self,
        request_id: str,
        piston_alloy: str,
        candidates: Sequence[LayerCandidate],
        mutex_rules: Sequence[MutexDirective],
        use_cache: bool = True,
    ) -> OrthogonalMatrixResult:
        with self._lock:
            active_hash = self._config_hash
            cache_key = self._build_cache_key(active_hash, piston_alloy, candidates, mutex_rules)
            if use_cache and cache_key in self._cache:
                cached = self._cache[cache_key]
                return OrthogonalMatrixResult(
                    request_id=request_id,
                    piston_alloy=cached.piston_alloy,
                    config_hash=cached.config_hash,
                    cache_hit=True,
                    active_layers=cached.active_layers,
                    suppressed_layers=cached.suppressed_layers,
                    conflict_audits=cached.conflict_audits,
                    recommended_tech_id=cached.recommended_tech_id,
                    signature_digest=cached.signature_digest,
                )

        sorted_candidates = sorted(candidates, key=self._canonical_candidate_key)
        sorted_rules = sorted(mutex_rules, key=self._canonical_rule_key)

        eligible: list[LayerCandidate] = []
        suppressed: list[ResolvedLayerSlot] = []
        audits: list[ArbitrationAudit] = []

        for cand in sorted_candidates:
            if not self._alloy_matches(cand.alloy_scope, piston_alloy):
                suppressed.append(
                    ResolvedLayerSlot(
                        layer_id=cand.layer_id,
                        mutex_domain=cand.mutex_domain,
                        exp_id=cand.exp_id,
                        assigned_arm=cand.assigned_arm,
                        selected_tech_id=self._choose_tech_from_pool(cand, request_id),
                        disposition="ALLOY_SCOPE_INELIGIBLE",
                        priority_rank=cand.priority_rank,
                    )
                )
                continue
            eligible.append(cand)

        by_domain: dict[str, list[LayerCandidate]] = {}
        for cand in eligible:
            by_domain.setdefault(cand.mutex_domain, []).append(cand)

        active_slots: list[ResolvedLayerSlot] = []
        for domain in sorted(by_domain):
            domain_cands = sorted(by_domain[domain], key=self._canonical_candidate_key)
            domain_rules = [r for r in sorted_rules if r.mutex_domain == domain]
            cand_by_layer = {c.layer_id: c for c in domain_cands}

            winner: LayerCandidate | None = None
            winner_rule_id = "PRIORITY_RANK_ARBITRATION"
            winner_reason = "Highest deterministic priority tuple in mutex domain"

            for rule in domain_rules:
                if rule.winning_layer in cand_by_layer:
                    winner = cand_by_layer[rule.winning_layer]
                    winner_rule_id = rule.rule_id
                    winner_reason = rule.reason
                    break

            if winner is None:
                winner = domain_cands[0]

            active_slots.append(
                ResolvedLayerSlot(
                    layer_id=winner.layer_id,
                    mutex_domain=domain,
                    exp_id=winner.exp_id,
                    assigned_arm=winner.assigned_arm,
                    selected_tech_id=self._choose_tech_from_pool(winner, request_id),
                    disposition="ACTIVE_ORTHOGONAL",
                    priority_rank=winner.priority_rank,
                )
            )

            for rival in domain_cands:
                if rival.layer_id == winner.layer_id:
                    continue
                suppressed.append(
                    ResolvedLayerSlot(
                        layer_id=rival.layer_id,
                        mutex_domain=domain,
                        exp_id=rival.exp_id,
                        assigned_arm=rival.assigned_arm,
                        selected_tech_id=self._choose_tech_from_pool(rival, request_id),
                        disposition="MUTEX_SUPPRESSED",
                        priority_rank=rival.priority_rank,
                    )
                )
                audits.append(
                    ArbitrationAudit(
                        mutex_domain=domain,
                        winning_layer=winner.layer_id,
                        suppressed_layer=rival.layer_id,
                        applied_rule_id=winner_rule_id,
                        priority_tuple=(winner.priority_rank, round(winner.spec_weight, 6), winner.layer_id),
                        reason=winner_reason,
                    )
                )

        active_sorted = tuple(sorted(active_slots, key=lambda s: (-s.priority_rank, s.mutex_domain, s.layer_id)))
        suppressed_sorted = tuple(sorted(suppressed, key=lambda s: (-s.priority_rank, s.mutex_domain, s.layer_id)))
        audits_sorted = tuple(sorted(audits, key=lambda a: (a.mutex_domain, a.winning_layer, a.suppressed_layer)))

        recommended_tech = active_sorted[0].selected_tech_id if active_sorted else "LUTHIER-DEFAULT"
        sig_payload = json.dumps(
            {
                "config_hash": active_hash,
                "active": [a.to_dict() for a in active_sorted],
                "suppressed": [s.to_dict() for s in suppressed_sorted],
            },
            sort_keys=True,
        )
        sig_digest = hashlib.sha256(sig_payload.encode("utf-8")).hexdigest()[:16]

        result = OrthogonalMatrixResult(
            request_id=request_id,
            piston_alloy=piston_alloy,
            config_hash=active_hash,
            cache_hit=False,
            active_layers=active_sorted,
            suppressed_layers=suppressed_sorted,
            conflict_audits=audits_sorted,
            recommended_tech_id=recommended_tech,
            signature_digest=sig_digest,
        )

        with self._lock:
            if use_cache and active_hash == self._config_hash:
                self._cache[cache_key] = result
        return result
