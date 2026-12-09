from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from typing import Mapping

from ..brass_wal_vault import BrassWalVault
from ..lapping_cap_breaker.service import LappingCapBreakerService
from ..piston_ab_ledger.service import PistonAbLedgerService
from ..piston_ortho_matrix.service import PistonOrthoMatrixService
from .contracts import (
    ExperimentSnapshot,
    InvalidationDispatch,
    RegistryTransitionResult,
    VersionConflictError,
)


class BrassExpRegistryService:
    """SQLite WAL optimistic-lock experiment registry with config_hash invalidation broadcast."""

    def __init__(
        self,
        vault: BrassWalVault,
        ortho_matrix: PistonOrthoMatrixService | None = None,
        cap_breaker: LappingCapBreakerService | None = None,
        ab_ledger: PistonAbLedgerService | None = None,
    ) -> None:
        self._vault = vault
        self._ortho_matrix = ortho_matrix
        self._cap_breaker = cap_breaker
        self._ab_ledger = ab_ledger
        self._init_schema()

    def _init_schema(self) -> None:
        def _create(conn):
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS brass_exp_active (
                    exp_id TEXT PRIMARY KEY,
                    layer_id TEXT NOT NULL,
                    version INTEGER NOT NULL,
                    status TEXT NOT NULL,
                    control_arm TEXT NOT NULL,
                    config_hash TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    updated_utc TEXT NOT NULL,
                    reason TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS brass_exp_versions (
                    exp_id TEXT NOT NULL,
                    version INTEGER NOT NULL,
                    layer_id TEXT NOT NULL,
                    status TEXT NOT NULL,
                    control_arm TEXT NOT NULL,
                    config_hash TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    updated_utc TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    PRIMARY KEY (exp_id, version)
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS brass_invalidation_events (
                    event_seq INTEGER PRIMARY KEY AUTOINCREMENT,
                    exp_id TEXT NOT NULL,
                    action TEXT NOT NULL,
                    target_module TEXT NOT NULL,
                    previous_config_hash TEXT NOT NULL,
                    new_config_hash TEXT NOT NULL,
                    cleared_entries INTEGER NOT NULL,
                    dispatched_utc TEXT NOT NULL
                )
                """
            )

        self._vault.run_immediate(_create)

    @staticmethod
    def _now_utc() -> str:
        return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    @staticmethod
    def compute_config_hash(
        exp_id: str,
        layer_id: str,
        version: int,
        status: str,
        control_arm: str,
        payload: Mapping[str, object],
    ) -> str:
        canonical = json.dumps(
            {
                "exp_id": exp_id,
                "layer_id": layer_id,
                "version": version,
                "status": status,
                "control_arm": control_arm,
                "payload": dict(payload),
            },
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        )
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]

    def _broadcast_invalidation(
        self,
        exp_id: str,
        action: str,
        previous_hash: str,
        new_hash: str,
        now_utc: str,
    ) -> tuple[InvalidationDispatch, ...]:
        dispatches: list[InvalidationDispatch] = []
        targets: list[tuple[str, object]] = []
        if self._ortho_matrix is not None:
            targets.append(("piston_ortho_matrix", self._ortho_matrix))
        if self._cap_breaker is not None:
            targets.append(("lapping_cap_breaker", self._cap_breaker))
        if self._ab_ledger is not None:
            targets.append(("piston_ab_ledger", self._ab_ledger))

        for name, svc in targets:
            cleared = int(svc.invalidate_cache(new_hash, reason=f"{action}:{exp_id}"))  # type: ignore[attr-defined]
            dispatches.append(
                InvalidationDispatch(
                    target_module=name,
                    previous_config_hash=previous_hash,
                    new_config_hash=new_hash,
                    cleared_entries=cleared,
                    dispatched_utc=now_utc,
                )
            )

        if dispatches:
            def _record(conn):
                for item in dispatches:
                    conn.execute(
                        """
                        INSERT INTO brass_invalidation_events
                        (exp_id, action, target_module, previous_config_hash, new_config_hash, cleared_entries, dispatched_utc)
                        VALUES (?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            exp_id,
                            action,
                            item.target_module,
                            item.previous_config_hash,
                            item.new_config_hash,
                            item.cleared_entries,
                            item.dispatched_utc,
                        ),
                    )

            self._vault.run_immediate(_record)

        return tuple(dispatches)

    def get_active(self, exp_id: str) -> ExperimentSnapshot | None:
        def _fetch(conn):
            row = conn.execute(
                """
                SELECT exp_id, layer_id, version, status, control_arm, config_hash, payload_json, updated_utc, reason
                FROM brass_exp_active
                WHERE exp_id = ?
                """,
                (exp_id,),
            ).fetchone()
            if row is None:
                return None
            return ExperimentSnapshot(
                exp_id=str(row["exp_id"]),
                layer_id=str(row["layer_id"]),
                version=int(row["version"]),
                status=str(row["status"]),
                control_arm=str(row["control_arm"]),
                config_hash=str(row["config_hash"]),
                payload=json.loads(str(row["payload_json"])),
                updated_utc=str(row["updated_utc"]),
                reason=str(row["reason"]),
            )

        return self._vault.run_readonly(_fetch)  # type: ignore[return-value]

    def list_active(self) -> list[ExperimentSnapshot]:
        def _fetch_all(conn):
            rows = conn.execute(
                """
                SELECT exp_id, layer_id, version, status, control_arm, config_hash, payload_json, updated_utc, reason
                FROM brass_exp_active
                ORDER BY exp_id ASC
                """
            ).fetchall()
            return [
                ExperimentSnapshot(
                    exp_id=str(row["exp_id"]),
                    layer_id=str(row["layer_id"]),
                    version=int(row["version"]),
                    status=str(row["status"]),
                    control_arm=str(row["control_arm"]),
                    config_hash=str(row["config_hash"]),
                    payload=json.loads(str(row["payload_json"])),
                    updated_utc=str(row["updated_utc"]),
                    reason=str(row["reason"]),
                )
                for row in rows
            ]

        return self._vault.run_readonly(_fetch_all)  # type: ignore[return-value]

    def list_invalidation_events(self, exp_id: str | None = None) -> list[dict[str, object]]:
        def _fetch(conn):
            if exp_id:
                rows = conn.execute(
                    """
                    SELECT event_seq, exp_id, action, target_module, previous_config_hash,
                           new_config_hash, cleared_entries, dispatched_utc
                    FROM brass_invalidation_events
                    WHERE exp_id = ?
                    ORDER BY event_seq ASC
                    """,
                    (exp_id,),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT event_seq, exp_id, action, target_module, previous_config_hash,
                           new_config_hash, cleared_entries, dispatched_utc
                    FROM brass_invalidation_events
                    ORDER BY event_seq ASC
                    """
                ).fetchall()
            return [dict(row) for row in rows]

        return self._vault.run_readonly(_fetch)  # type: ignore[return-value]

    def publish_experiment(
        self,
        exp_id: str,
        layer_id: str,
        control_arm: str,
        payload: Mapping[str, object],
        expected_version: int,
        status: str = "ACTIVE",
        reason: str = "publish_update",
    ) -> RegistryTransitionResult:
        if expected_version < 0:
            raise ValueError("expected_version must be non-negative")
        now_utc = self._now_utc()

        def _tx(conn):
            row = conn.execute(
                "SELECT version, config_hash FROM brass_exp_active WHERE exp_id = ?",
                (exp_id,),
            ).fetchone()
            current_version = int(row["version"]) if row is not None else 0
            previous_hash = str(row["config_hash"]) if row is not None else "uninitialized"
            if expected_version != current_version:
                raise VersionConflictError(exp_id, expected_version, current_version)

            next_version = current_version + 1
            new_hash = self.compute_config_hash(exp_id, layer_id, next_version, status, control_arm, payload)
            payload_json = json.dumps(dict(payload), sort_keys=True, ensure_ascii=False)

            conn.execute(
                """
                INSERT INTO brass_exp_active
                (exp_id, layer_id, version, status, control_arm, config_hash, payload_json, updated_utc, reason)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(exp_id) DO UPDATE SET
                    layer_id = excluded.layer_id,
                    version = excluded.version,
                    status = excluded.status,
                    control_arm = excluded.control_arm,
                    config_hash = excluded.config_hash,
                    payload_json = excluded.payload_json,
                    updated_utc = excluded.updated_utc,
                    reason = excluded.reason
                """,
                (exp_id, layer_id, next_version, status, control_arm, new_hash, payload_json, now_utc, reason),
            )
            conn.execute(
                """
                INSERT INTO brass_exp_versions
                (exp_id, version, layer_id, status, control_arm, config_hash, payload_json, updated_utc, reason)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (exp_id, next_version, layer_id, status, control_arm, new_hash, payload_json, now_utc, reason),
            )
            snapshot = ExperimentSnapshot(
                exp_id=exp_id,
                layer_id=layer_id,
                version=next_version,
                status=status,
                control_arm=control_arm,
                config_hash=new_hash,
                payload=dict(payload),
                updated_utc=now_utc,
                reason=reason,
            )
            return snapshot, previous_hash

        snapshot, previous_hash = self._vault.run_immediate(_tx)  # type: ignore[misc]
        invalidations = self._broadcast_invalidation(exp_id, "publish", previous_hash, snapshot.config_hash, now_utc)
        return RegistryTransitionResult(
            action="publish",
            snapshot=snapshot,
            previous_config_hash=previous_hash,
            new_config_hash=snapshot.config_hash,
            invalidations=invalidations,
        )

    def trip_circuit_breaker(
        self,
        exp_id: str,
        expected_version: int,
        trigger_reason: str,
    ) -> RegistryTransitionResult:
        now_utc = self._now_utc()

        def _tx(conn):
            row = conn.execute(
                """
                SELECT layer_id, version, control_arm, config_hash, payload_json
                FROM brass_exp_active
                WHERE exp_id = ?
                """,
                (exp_id,),
            ).fetchone()
            if row is None:
                raise KeyError(f"Unknown experiment: {exp_id}")
            current_version = int(row["version"])
            if expected_version != current_version:
                raise VersionConflictError(exp_id, expected_version, current_version)

            previous_hash = str(row["config_hash"])
            layer_id = str(row["layer_id"])
            control_arm = str(row["control_arm"])
            payload = json.loads(str(row["payload_json"]))
            payload["tripped_to_control"] = True
            payload["trip_reason"] = trigger_reason
            next_version = current_version + 1
            new_hash = self.compute_config_hash(exp_id, layer_id, next_version, "TRIPPED", control_arm, payload)
            payload_json = json.dumps(payload, sort_keys=True, ensure_ascii=False)

            conn.execute(
                """
                UPDATE brass_exp_active
                SET version = ?, status = ?, config_hash = ?, payload_json = ?, updated_utc = ?, reason = ?
                WHERE exp_id = ?
                """,
                (next_version, "TRIPPED", new_hash, payload_json, now_utc, trigger_reason, exp_id),
            )
            conn.execute(
                """
                INSERT INTO brass_exp_versions
                (exp_id, version, layer_id, status, control_arm, config_hash, payload_json, updated_utc, reason)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (exp_id, next_version, layer_id, "TRIPPED", control_arm, new_hash, payload_json, now_utc, trigger_reason),
            )
            snapshot = ExperimentSnapshot(
                exp_id=exp_id,
                layer_id=layer_id,
                version=next_version,
                status="TRIPPED",
                control_arm=control_arm,
                config_hash=new_hash,
                payload=payload,
                updated_utc=now_utc,
                reason=trigger_reason,
            )
            return snapshot, previous_hash

        snapshot, previous_hash = self._vault.run_immediate(_tx)  # type: ignore[misc]
        invalidations = self._broadcast_invalidation(
            exp_id, "circuit_break", previous_hash, snapshot.config_hash, now_utc
        )
        return RegistryTransitionResult(
            action="circuit_break",
            snapshot=snapshot,
            previous_config_hash=previous_hash,
            new_config_hash=snapshot.config_hash,
            invalidations=invalidations,
        )

    def rollback_experiment(
        self,
        exp_id: str,
        target_version: int,
        expected_version: int,
        reason: str = "operator_rollback",
    ) -> RegistryTransitionResult:
        now_utc = self._now_utc()

        def _tx(conn):
            active_row = conn.execute(
                "SELECT version, config_hash FROM brass_exp_active WHERE exp_id = ?",
                (exp_id,),
            ).fetchone()
            if active_row is None:
                raise KeyError(f"Unknown experiment: {exp_id}")
            current_version = int(active_row["version"])
            if expected_version != current_version:
                raise VersionConflictError(exp_id, expected_version, current_version)
            previous_hash = str(active_row["config_hash"])

            target_row = conn.execute(
                """
                SELECT layer_id, status, control_arm, payload_json
                FROM brass_exp_versions
                WHERE exp_id = ? AND version = ?
                """,
                (exp_id, target_version),
            ).fetchone()
            if target_row is None:
                raise KeyError(f"Target version v{target_version} not found for {exp_id}")

            layer_id = str(target_row["layer_id"])
            control_arm = str(target_row["control_arm"])
            payload = json.loads(str(target_row["payload_json"]))
            payload["rolled_back_from_version"] = current_version
            payload["restored_from_version"] = target_version
            next_version = current_version + 1
            restored_status = "ACTIVE" if str(target_row["status"]) == "ACTIVE" else "ROLLED_BACK"
            new_hash = self.compute_config_hash(exp_id, layer_id, next_version, restored_status, control_arm, payload)
            payload_json = json.dumps(payload, sort_keys=True, ensure_ascii=False)

            conn.execute(
                """
                UPDATE brass_exp_active
                SET version = ?, status = ?, control_arm = ?, config_hash = ?, payload_json = ?, updated_utc = ?, reason = ?
                WHERE exp_id = ?
                """,
                (next_version, restored_status, control_arm, new_hash, payload_json, now_utc, reason, exp_id),
            )
            conn.execute(
                """
                INSERT INTO brass_exp_versions
                (exp_id, version, layer_id, status, control_arm, config_hash, payload_json, updated_utc, reason)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    exp_id,
                    next_version,
                    layer_id,
                    restored_status,
                    control_arm,
                    new_hash,
                    payload_json,
                    now_utc,
                    reason,
                ),
            )
            snapshot = ExperimentSnapshot(
                exp_id=exp_id,
                layer_id=layer_id,
                version=next_version,
                status=restored_status,
                control_arm=control_arm,
                config_hash=new_hash,
                payload=payload,
                updated_utc=now_utc,
                reason=reason,
            )
            return snapshot, previous_hash

        snapshot, previous_hash = self._vault.run_immediate(_tx)  # type: ignore[misc]
        invalidations = self._broadcast_invalidation(exp_id, "rollback", previous_hash, snapshot.config_hash, now_utc)
        return RegistryTransitionResult(
            action="rollback",
            snapshot=snapshot,
            previous_config_hash=previous_hash,
            new_config_hash=snapshot.config_hash,
            invalidations=invalidations,
        )
