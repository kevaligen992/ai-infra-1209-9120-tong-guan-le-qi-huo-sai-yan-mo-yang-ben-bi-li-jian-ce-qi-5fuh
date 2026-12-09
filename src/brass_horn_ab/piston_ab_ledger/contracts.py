from __future__ import annotations

from dataclasses import dataclass, field


class LedgerTamperError(RuntimeError):
    """Raised when SHA-256 ledger hash-chain verification fails."""


@dataclass(frozen=True)
class LedgerEntryRecord:
    seq_no: int
    entry_id: str
    event_kind: str
    config_hash: str
    prev_hash: str
    entry_hash: str
    recorded_utc: str
    payload: dict[str, object]

    def to_dict(self) -> dict[str, object]:
        return {
            "seq_no": self.seq_no,
            "entry_id": self.entry_id,
            "event_kind": self.event_kind,
            "config_hash": self.config_hash,
            "prev_hash": self.prev_hash,
            "entry_hash": self.entry_hash,
            "recorded_utc": self.recorded_utc,
            "payload": dict(self.payload),
        }


@dataclass(frozen=True)
class LedgerVerificationReport:
    valid: bool
    checked_count: int
    head_hash: str
    broken_seq: int | None = None
    reason: str = "CHAIN_VALID"

    def to_dict(self) -> dict[str, object]:
        return {
            "valid": self.valid,
            "checked_count": self.checked_count,
            "head_hash": self.head_hash,
            "broken_seq": self.broken_seq,
            "reason": self.reason,
        }


@dataclass(frozen=True)
class LedgerExportResult:
    output_path: str
    entry_count: int
    head_hash: str
    config_hash: str
    chain_verified: bool
    bytes_written: int
    invalidation_count: int = 0
    warnings: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, object]:
        return {
            "output_path": self.output_path,
            "entry_count": self.entry_count,
            "head_hash": self.head_hash,
            "config_hash": self.config_hash,
            "chain_verified": self.chain_verified,
            "bytes_written": self.bytes_written,
            "invalidation_count": self.invalidation_count,
            "warnings": list(self.warnings),
        }
