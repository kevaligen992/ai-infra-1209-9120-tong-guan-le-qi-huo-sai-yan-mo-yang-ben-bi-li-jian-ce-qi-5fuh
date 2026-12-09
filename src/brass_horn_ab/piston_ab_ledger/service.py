from __future__ import annotations

import hashlib
import json
import os
import tempfile
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Mapping

from ..brass_wal_vault import BrassWalVault
from .contracts import (
    LedgerEntryRecord,
    LedgerExportResult,
    LedgerTamperError,
    LedgerVerificationReport,
)

GENESIS_HASH = "0" * 64


class PistonAbLedgerService:
    """SHA-256 hash-chained A/B decision and breaker trip ledger with atomic JSON export."""

    def __init__(self, vault: BrassWalVault, initial_config_hash: str = "seed-v1") -> None:
        self._vault = vault
        self._config_hash = initial_config_hash
        self._lock = threading.RLock()
        self._summary_cache: dict[str, dict[str, object]] = {}
        self._invalidation_log: list[dict[str, str]] = []
        self._init_schema()

    def _init_schema(self) -> None:
        def _create(conn):
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS piston_ab_ledger_entries (
                    seq_no INTEGER PRIMARY KEY AUTOINCREMENT,
                    entry_id TEXT NOT NULL UNIQUE,
                    event_kind TEXT NOT NULL,
                    config_hash TEXT NOT NULL,
                    prev_hash TEXT NOT NULL,
                    entry_hash TEXT NOT NULL,
                    recorded_utc TEXT NOT NULL,
                    payload_json TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_ab_ledger_kind_cfg
                ON piston_ab_ledger_entries(event_kind, config_hash)
                """
            )

        self._vault.run_immediate(_create)

    @property
    def config_hash(self) -> str:
        with self._lock:
            return self._config_hash

    @property
    def cache_size(self) -> int:
        with self._lock:
            return len(self._summary_cache)

    @property
    def invalidation_history(self) -> list[dict[str, str]]:
        with self._lock:
            return list(self._invalidation_log)

    def invalidate_cache(self, new_config_hash: str, reason: str = "config_updated") -> int:
        with self._lock:
            cleared = len(self._summary_cache)
            previous = self._config_hash
            self._summary_cache.clear()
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
    def compute_entry_hash(
        seq_no: int,
        entry_id: str,
        event_kind: str,
        config_hash: str,
        prev_hash: str,
        recorded_utc: str,
        payload_json: str,
    ) -> str:
        canonical = json.dumps(
            {
                "seq_no": seq_no,
                "entry_id": entry_id,
                "event_kind": event_kind,
                "config_hash": config_hash,
                "prev_hash": prev_hash,
                "recorded_utc": recorded_utc,
                "payload_json": payload_json,
            },
            sort_keys=True,
            separators=(",", ":"),
        )
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    def append_entry(
        self,
        entry_id: str,
        event_kind: str,
        payload: Mapping[str, object],
        config_hash: str | None = None,
        recorded_utc: str | None = None,
    ) -> LedgerEntryRecord:
        if not entry_id:
            raise ValueError("entry_id must not be empty")
        if not event_kind:
            raise ValueError("event_kind must not be empty")

        active_cfg = config_hash or self.config_hash
        ts = recorded_utc or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        payload_json = json.dumps(dict(payload), sort_keys=True, ensure_ascii=False, separators=(",", ":"))

        def _insert(conn):
            existing = conn.execute(
                """
                SELECT seq_no, entry_id, event_kind, config_hash, prev_hash, entry_hash, recorded_utc, payload_json
                FROM piston_ab_ledger_entries
                WHERE entry_id = ?
                """,
                (entry_id,),
            ).fetchone()
            if existing is not None:
                return LedgerEntryRecord(
                    seq_no=int(existing["seq_no"]),
                    entry_id=str(existing["entry_id"]),
                    event_kind=str(existing["event_kind"]),
                    config_hash=str(existing["config_hash"]),
                    prev_hash=str(existing["prev_hash"]),
                    entry_hash=str(existing["entry_hash"]),
                    recorded_utc=str(existing["recorded_utc"]),
                    payload=json.loads(str(existing["payload_json"])),
                )

            last_row = conn.execute(
                "SELECT seq_no, entry_hash FROM piston_ab_ledger_entries ORDER BY seq_no DESC LIMIT 1"
            ).fetchone()
            next_seq = (int(last_row["seq_no"]) + 1) if last_row else 1
            prev_hash = str(last_row["entry_hash"]) if last_row else GENESIS_HASH
            entry_hash = self.compute_entry_hash(
                seq_no=next_seq,
                entry_id=entry_id,
                event_kind=event_kind,
                config_hash=active_cfg,
                prev_hash=prev_hash,
                recorded_utc=ts,
                payload_json=payload_json,
            )
            conn.execute(
                """
                INSERT INTO piston_ab_ledger_entries
                (seq_no, entry_id, event_kind, config_hash, prev_hash, entry_hash, recorded_utc, payload_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (next_seq, entry_id, event_kind, active_cfg, prev_hash, entry_hash, ts, payload_json),
            )
            return LedgerEntryRecord(
                seq_no=next_seq,
                entry_id=entry_id,
                event_kind=event_kind,
                config_hash=active_cfg,
                prev_hash=prev_hash,
                entry_hash=entry_hash,
                recorded_utc=ts,
                payload=json.loads(payload_json),
            )

        record = self._vault.run_immediate(_insert)
        with self._lock:
            self._summary_cache.clear()
        return record  # type: ignore[return-value]

    def list_entries(self, event_kind: str | None = None) -> list[LedgerEntryRecord]:
        def _fetch(conn):
            if event_kind:
                rows = conn.execute(
                    """
                    SELECT seq_no, entry_id, event_kind, config_hash, prev_hash, entry_hash, recorded_utc, payload_json
                    FROM piston_ab_ledger_entries
                    WHERE event_kind = ?
                    ORDER BY seq_no ASC
                    """,
                    (event_kind,),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT seq_no, entry_id, event_kind, config_hash, prev_hash, entry_hash, recorded_utc, payload_json
                    FROM piston_ab_ledger_entries
                    ORDER BY seq_no ASC
                    """
                ).fetchall()
            return [
                LedgerEntryRecord(
                    seq_no=int(r["seq_no"]),
                    entry_id=str(r["entry_id"]),
                    event_kind=str(r["event_kind"]),
                    config_hash=str(r["config_hash"]),
                    prev_hash=str(r["prev_hash"]),
                    entry_hash=str(r["entry_hash"]),
                    recorded_utc=str(r["recorded_utc"]),
                    payload=json.loads(str(r["payload_json"])),
                )
                for r in rows
            ]

        return self._vault.run_readonly(_fetch)  # type: ignore[return-value]

    def verify_chain(self) -> LedgerVerificationReport:
        def _verify(conn):
            rows = conn.execute(
                """
                SELECT seq_no, entry_id, event_kind, config_hash, prev_hash, entry_hash, recorded_utc, payload_json
                FROM piston_ab_ledger_entries
                ORDER BY seq_no ASC
                """
            ).fetchall()
            expected_prev = GENESIS_HASH
            expected_seq = 1
            for row in rows:
                seq_no = int(row["seq_no"])
                if seq_no != expected_seq:
                    return LedgerVerificationReport(
                        valid=False,
                        checked_count=expected_seq - 1,
                        head_hash=expected_prev,
                        broken_seq=seq_no,
                        reason=f"SEQUENCE_GAP_EXPECTED_{expected_seq}_GOT_{seq_no}",
                    )
                if str(row["prev_hash"]) != expected_prev:
                    return LedgerVerificationReport(
                        valid=False,
                        checked_count=seq_no - 1,
                        head_hash=expected_prev,
                        broken_seq=seq_no,
                        reason="PREV_HASH_MISMATCH",
                    )
                recomputed = self.compute_entry_hash(
                    seq_no=seq_no,
                    entry_id=str(row["entry_id"]),
                    event_kind=str(row["event_kind"]),
                    config_hash=str(row["config_hash"]),
                    prev_hash=str(row["prev_hash"]),
                    recorded_utc=str(row["recorded_utc"]),
                    payload_json=str(row["payload_json"]),
                )
                if recomputed != str(row["entry_hash"]):
                    return LedgerVerificationReport(
                        valid=False,
                        checked_count=seq_no - 1,
                        head_hash=expected_prev,
                        broken_seq=seq_no,
                        reason="ENTRY_HASH_TAMPERED",
                    )
                expected_prev = str(row["entry_hash"])
                expected_seq += 1

            return LedgerVerificationReport(
                valid=True,
                checked_count=len(rows),
                head_hash=expected_prev,
                broken_seq=None,
                reason="CHAIN_VALID",
            )

        return self._vault.run_readonly(_verify)  # type: ignore[return-value]

    def summary_by_config(self) -> dict[str, object]:
        with self._lock:
            if self._config_hash in self._summary_cache:
                cached = dict(self._summary_cache[self._config_hash])
                cached["cache_hit"] = True
                return cached

        entries = self.list_entries()
        by_kind: dict[str, int] = {}
        for item in entries:
            by_kind[item.event_kind] = by_kind.get(item.event_kind, 0) + 1
        report = self.verify_chain()
        summary = {
            "config_hash": self.config_hash,
            "total_entries": len(entries),
            "counts_by_kind": by_kind,
            "chain_valid": report.valid,
            "head_hash": report.head_hash,
            "cache_hit": False,
        }
        with self._lock:
            self._summary_cache[self._config_hash] = dict(summary)
        return summary

    def export_atomic_json(self, output_path: str | Path) -> LedgerExportResult:
        verification = self.verify_chain()
        if not verification.valid:
            raise LedgerTamperError(
                f"Cannot export tampered ledger at seq={verification.broken_seq}: {verification.reason}"
            )

        entries = self.list_entries()
        payload = {
            "schema_version": "brass-ab-ledger-v1",
            "config_hash": self.config_hash,
            "head_hash": verification.head_hash,
            "entry_count": len(entries),
            "chain_verified": True,
            "invalidation_history": self.invalidation_history,
            "entries": [item.to_dict() for item in entries],
        }
        encoded = (json.dumps(payload, indent=2, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8")

        dest = Path(output_path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix=".ledger_", suffix=".tmp", dir=str(dest.parent))
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(encoded)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_name, dest)
        except Exception:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)
            raise

        return LedgerExportResult(
            output_path=str(dest),
            entry_count=len(entries),
            head_hash=verification.head_hash,
            config_hash=self.config_hash,
            chain_verified=True,
            bytes_written=len(encoded),
            invalidation_count=len(self.invalidation_history),
        )
