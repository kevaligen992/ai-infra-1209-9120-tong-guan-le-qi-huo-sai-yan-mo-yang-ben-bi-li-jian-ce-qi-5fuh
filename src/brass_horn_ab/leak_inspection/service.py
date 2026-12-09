"""检漏单签发服务：分组、稳健判定、确定性编号与幂等持久化。

幂等语义
--------
- 批次键 ``batch_key`` 取显式 ``batch_id/submission_id/idempotency_key``，
  缺省时由“实验 + 基准时刻 + 策略指纹 + 规范化样本集合”的 SHA-256 派生，
  因此同一批数据无论重试多少次都命中同一批次。
- 已签发批次在 SQLite WAL 事务中以主键 ``batch_key`` 去重：重试直接回读首次
  签发的检漏单 JSON（含原 sheet_id / content_hash / 结论），样本表使用
  ``INSERT OR IGNORE``，新增样本数为 0，已签发结论不会被改写。
- 每个工位独立分析并捕获异常：故障工位只产出本工位的 FAULT 报告，不影响其他工位。
"""

from __future__ import annotations

import hashlib
import json
import threading
from collections.abc import Mapping as MappingABC
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Mapping, Sequence

from ..brass_wal_vault import BrassWalVault
from .contracts import (
    SCHEMA_VERSION,
    VERDICT_ALL_STATIONS_FAULT,
    VERDICT_COMPLETED_WITH_FAULT,
    VERDICT_DRIFT_BREACH,
    VERDICT_DRIFT_WATCH,
    VERDICT_SPIKE_SUPPRESSED,
    VERDICT_STABLE,
    LeakInspectionPolicy,
    LeakInspectionSheet,
    LeakSheetSubmission,
    StationInspection,
)
from .robust import TimedLeakPoint, analyze_channel, parse_utc_to_days

STATION_ALIASES = ("station_id", "station", "workstation_id", "station_code", "bench_id", "machine_id")
ARM_ALIASES = ("arm_id", "arm", "experiment_arm", "group_id")
OBS_ID_ALIASES = ("obs_id", "sample_id", "record_id", "reading_id", "id")
TIME_ALIASES = ("recorded_utc", "recorded_at", "timestamp", "measured_at", "time")
LEAK_ALIASES = ("leak_kpa_per_min", "leak_kpa_min", "leak_rate_kpa_per_min", "leak", "leak_value")


@dataclass(frozen=True, slots=True)
class NormalizedRecord:
    obs_id: str
    station_id: str
    arm_id: str
    recorded_utc: str
    leak_value: float
    finite: bool


def _now_utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _canonical_json(payload: Any) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _first_present(mapping: MappingABC[str, Any], keys: Sequence[str], default: Any = None) -> Any:
    for key in keys:
        if key in mapping and mapping[key] is not None:
            return mapping[key]
    return default


def normalize_record(raw: Any, index: int) -> NormalizedRecord:
    """把 AirsealObservation / dict / 任意属性对象归一为内部记录（热路径零额外字典拷贝）。"""
    if isinstance(raw, MappingABC):
        obs_id = str(_first_present(raw, OBS_ID_ALIASES, f"OBS-{index:07d}"))
        station_id = str(_first_present(raw, STATION_ALIASES, "default_station"))
        arm_id = str(_first_present(raw, ARM_ALIASES, "default_arm"))
        recorded_utc = str(_first_present(raw, TIME_ALIASES, "1970-01-01T00:00:00Z"))
        leak_raw = _first_present(raw, LEAK_ALIASES, None)
    else:
        # 数据类 / 普通对象直接取属性，避免对十万条记录逐个 to_dict() 再解析。
        obs_id = str(getattr(raw, "obs_id", f"OBS-{index:07d}"))
        station_id = str(getattr(raw, "station_id", "default_station") or "default_station")
        arm_id = str(getattr(raw, "arm_id", "default_arm") or "default_arm")
        recorded_utc = str(getattr(raw, "recorded_utc", "1970-01-01T00:00:00Z"))
        leak_raw = getattr(raw, "leak_kpa_per_min", None)

    finite = True
    try:
        leak_value = float(leak_raw)
        if leak_raw is None:
            finite = False
            leak_value = float("nan")
        elif leak_value != leak_value or leak_value in (float("inf"), float("-inf")):
            finite = False
    except (TypeError, ValueError):
        finite = False
        leak_value = float("nan")

    return NormalizedRecord(
        obs_id=obs_id,
        station_id=station_id or "default_station",
        arm_id=arm_id or "default_arm",
        recorded_utc=recorded_utc,
        leak_value=leak_value,
        finite=finite,
    )


def derive_batch_key(
    exp_id: str,
    reference_utc: str,
    records: Sequence[NormalizedRecord],
    policy: LeakInspectionPolicy,
    explicit_batch_id: str | None,
) -> str:
    if explicit_batch_id and str(explicit_batch_id).strip():
        # 显式批次号即送检幂等键：同一批数据重试命中同一批次与同一张已签发单。
        return str(explicit_batch_id).strip()
    rows = sorted(
        (r.obs_id, r.station_id, r.arm_id, r.recorded_utc, round(r.leak_value, 9) if r.finite else "nan")
        for r in records
    )
    fingerprint = _digest(
        _canonical_json(
            {
                "exp_id": exp_id,
                "reference_utc": reference_utc,
                "policy": policy.to_dict(),
                "records": rows,
            }
        )
    )[:20]
    return f"auto:{fingerprint}"


def safe_sheet_id(batch_key: str, content_hash: str) -> str:
    cleaned = "".join(ch if (ch.isalnum() or ch in "-_") else "_" for ch in batch_key)
    if len(cleaned) > 48:
        cleaned = cleaned[-48:]
    return f"LS-{cleaned}-{content_hash[:10]}"


class LeakInspectionService:
    """构建并签发可复查检漏单；可选 SQLite 持久化保证重试幂等。"""

    def __init__(
        self,
        vault: BrassWalVault | None = None,
        policy: LeakInspectionPolicy | Mapping[str, Any] | None = None,
    ) -> None:
        if policy is None:
            self._policy = LeakInspectionPolicy()
        elif isinstance(policy, LeakInspectionPolicy):
            self._policy = policy
        else:
            self._policy = LeakInspectionPolicy.from_mapping(policy)
        self._vault = vault
        self._lock = threading.RLock()
        self._memory_issued: dict[str, dict[str, Any]] = {}
        self._memory_samples: dict[str, int] = {}
        if self._vault is not None:
            self._init_schema()

    @property
    def policy(self) -> LeakInspectionPolicy:
        return self._policy

    def with_policy(self, policy: LeakInspectionPolicy | Mapping[str, Any]) -> "LeakInspectionService":
        """返回同存储、不同判定阈值的视图（用于策略换版复查，不影响已签发单）。"""
        new_service = LeakInspectionService(vault=self._vault, policy=policy)
        new_service._memory_issued = self._memory_issued
        new_service._memory_samples = self._memory_samples
        return new_service

    def _init_schema(self) -> None:
        def _create(conn: Any) -> None:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS leak_inspection_batches (
                    batch_key TEXT PRIMARY KEY,
                    batch_id TEXT NOT NULL DEFAULT '',
                    exp_id TEXT NOT NULL,
                    reference_utc TEXT NOT NULL,
                    sheet_id TEXT NOT NULL UNIQUE,
                    content_hash TEXT NOT NULL,
                    verdict TEXT NOT NULL,
                    issued_utc TEXT NOT NULL,
                    policy_fingerprint TEXT NOT NULL,
                    sample_count INTEGER NOT NULL,
                    sheet_json TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS leak_batch_samples (
                    batch_key TEXT NOT NULL,
                    obs_id TEXT NOT NULL,
                    station_id TEXT NOT NULL,
                    arm_id TEXT NOT NULL,
                    recorded_utc TEXT NOT NULL,
                    leak_kpa_per_min REAL,
                    PRIMARY KEY (batch_key, obs_id)
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_leak_batch_samples_station "
                "ON leak_batch_samples(station_id)"
            )

        assert self._vault is not None
        self._vault.run_immediate(_create)

    # ------------------------------------------------------------------ #
    # 纯分析：构建检漏单（不落库）
    # ------------------------------------------------------------------ #
    def build_sheet(
        self,
        *,
        exp_id: str,
        reference_utc: str,
        records: Sequence[Any] | Sequence[NormalizedRecord],
        batch_id: str | None = None,
        issued_utc: str | None = None,
        include_records: bool = True,
    ) -> LeakInspectionSheet:
        normalized = [
            r if isinstance(r, NormalizedRecord) else normalize_record(r, idx)
            for idx, r in enumerate(records)
        ]
        batch_key = derive_batch_key(exp_id, reference_utc, normalized, self._policy, batch_id)
        policy_fp = _digest(_canonical_json(self._policy.to_dict()))[:16]
        issued = issued_utc or _now_utc()

        grouped: dict[str, dict[str, list[NormalizedRecord]]] = {}
        for rec in normalized:
            grouped.setdefault(rec.station_id, {}).setdefault(rec.arm_id, []).append(rec)

        stations: list[StationInspection] = []
        all_spike_ids: list[str] = []
        drift_detected_arms: list[str] = []
        drift_breach_arms: list[str] = []
        fault_station_ids: list[str] = []
        sheet_reasons: list[str] = []
        total_valid = 0
        total_spikes = 0
        total_persistent = 0

        for station_id in sorted(grouped):
            channel_groups = grouped[station_id]
            station_record_total = sum(len(arm_records) for arm_records in channel_groups.values())
            channels: list[Any] = []
            station_reasons: list[str] = []
            station_received = 0
            station_valid = 0
            station_spikes = 0
            station_persistent = 0
            station_fault: str | None = None
            station_status = "OK"

            try:
                for arm_id in sorted(channel_groups):
                    arm_records = channel_groups[arm_id]
                    points = [
                        TimedLeakPoint(
                            obs_id=r.obs_id,
                            station_id=r.station_id,
                            arm_id=r.arm_id,
                            recorded_utc=r.recorded_utc,
                            t_day=_safe_days(r.recorded_utc),
                            value=r.leak_value,
                            finite=r.finite,
                        )
                        for r in arm_records
                    ]
                    channel = analyze_channel(
                        station_id, arm_id, points, self._policy, build_records=include_records
                    )
                    channels.append(channel)
                    station_received += channel.received_count
                    station_valid += channel.valid_count
                    station_spikes += channel.spike_count
                    station_persistent += channel.persistent_rise_count
                    all_spike_ids.extend(channel.spike_obs_ids)
                    if channel.drift.detected:
                        drift_detected_arms.append(f"{station_id}/{arm_id}")
                        station_reasons.extend(channel.drift.reason_codes)
                        if channel.drift.breach:
                            drift_breach_arms.append(f"{station_id}/{arm_id}")
                    station_reasons.extend(channel.reason_codes)
            except Exception as exc:  # 工位隔离边界：单工位故障不波及其余工位
                station_status = "FAULT"
                station_fault = f"{type(exc).__name__}: {exc}"
                fault_station_ids.append(station_id)
                station_reasons.append(f"STATION_PROCESSING_FAULT:{station_id}:{type(exc).__name__}")
                stations.append(
                    StationInspection(
                        station_id=station_id,
                        status="FAULT",
                        received_count=station_record_total,
                        valid_count=0,
                        spike_count=0,
                        persistent_rise_count=0,
                        channels=(),
                        reason_codes=tuple(station_reasons),
                        fault_code=station_fault,
                    )
                )
                continue

            if station_status == "OK" and all(ch.status != "OK" for ch in channels):
                station_status = "NO_VALID_DATA"
                fault_station_ids.append(station_id)

            total_valid += station_valid
            total_spikes += station_spikes
            total_persistent += station_persistent
            sheet_reasons.extend(station_reasons)
            stations.append(
                StationInspection(
                    station_id=station_id,
                    status=station_status,
                    received_count=station_received,
                    valid_count=station_valid,
                    spike_count=station_spikes,
                    persistent_rise_count=station_persistent,
                    channels=tuple(channels),
                    reason_codes=tuple(dict.fromkeys(station_reasons)),
                    fault_code=station_fault,
                )
            )

        verdict, alert = self._aggregate_verdict(
            stations, drift_breach_arms, drift_detected_arms, total_spikes, fault_station_ids
        )

        content_body = {
            "schema_version": SCHEMA_VERSION,
            "exp_id": exp_id,
            "reference_utc": reference_utc,
            "policy": self._policy.to_dict(),
            "stations": [s.to_dict() for s in stations],
        }
        content_hash = _digest(_canonical_json(content_body))[:16]
        sheet_id = safe_sheet_id(batch_key, content_hash)

        return LeakInspectionSheet(
            sheet_id=sheet_id,
            batch_key=batch_key,
            schema_version=SCHEMA_VERSION,
            exp_id=exp_id,
            reference_utc=reference_utc,
            issued_utc=issued,
            policy_fingerprint=policy_fp,
            content_hash=content_hash,
            verdict=verdict,
            alert=alert,
            received_count=len(normalized),
            valid_count=total_valid,
            spike_count=total_spikes,
            station_count=len(stations),
            stations=tuple(stations),
            confirmed_spike_obs_ids=tuple(dict.fromkeys(all_spike_ids)),
            drift_detected_arms=tuple(dict.fromkeys(drift_detected_arms)),
            drift_breach_arms=tuple(dict.fromkeys(drift_breach_arms)),
            fault_station_ids=tuple(dict.fromkeys(fault_station_ids)),
            reason_codes=tuple(dict.fromkeys(sheet_reasons)),
            policy=self._policy.to_dict(),
        )

    @staticmethod
    def _aggregate_verdict(
        stations: Sequence[StationInspection],
        drift_breach_arms: Sequence[str],
        drift_detected_arms: Sequence[str],
        spike_count: int,
        fault_station_ids: Sequence[str],
    ) -> tuple[str, bool]:
        if drift_breach_arms:
            return VERDICT_DRIFT_BREACH, True
        if drift_detected_arms:
            return VERDICT_DRIFT_WATCH, True
        if stations and all(s.status == "FAULT" for s in stations):
            return VERDICT_ALL_STATIONS_FAULT, True
        if fault_station_ids:
            return VERDICT_COMPLETED_WITH_FAULT, True
        if spike_count > 0:
            return VERDICT_SPIKE_SUPPRESSED, False
        return VERDICT_STABLE, False

    # ------------------------------------------------------------------ #
    # 幂等送检 + 持久化
    # ------------------------------------------------------------------ #
    def submit_batch(
        self,
        *,
        exp_id: str,
        reference_utc: str,
        records: Sequence[Any],
        batch_id: str | None = None,
        ledger_entry_id: str | None = None,
    ) -> LeakSheetSubmission:
        """签发或回读同一批次的检漏单；重试不新增样本、不改写结论。"""
        normalized = [normalize_record(r, idx) for idx, r in enumerate(records)]
        batch_key = derive_batch_key(exp_id, reference_utc, normalized, self._policy, batch_id)
        sheet = self.build_sheet(
            exp_id=exp_id,
            reference_utc=reference_utc,
            records=normalized,
            batch_id=batch_id,
        )
        entry_id = ledger_entry_id or f"LEAK_SHEET:{sheet.sheet_id}"

        if self._vault is None:
            with self._lock:
                existing = self._memory_issued.get(batch_key)
                if existing is not None:
                    stored_sheet = LeakInspectionSheet.from_dict(existing["sheet"])
                    return LeakSheetSubmission(
                        sheet=stored_sheet,
                        batch_key=batch_key,
                        idempotent_replay=True,
                        new_sample_count=0,
                        stored_sample_count=int(self._memory_samples.get(batch_key, 0)),
                        ledger_entry_id=entry_id,
                    )
                sheet_dict = sheet.to_dict()
                self._memory_issued[batch_key] = {"sheet": sheet_dict}
                self._memory_samples[batch_key] = len(normalized)
                return LeakSheetSubmission(
                    sheet=sheet,
                    batch_key=batch_key,
                    idempotent_replay=False,
                    new_sample_count=len(normalized),
                    stored_sample_count=len(normalized),
                    ledger_entry_id=entry_id,
                )

        def _tx(conn: Any) -> LeakSheetSubmission:
            row = conn.execute(
                "SELECT sheet_json, sample_count FROM leak_inspection_batches WHERE batch_key = ?",
                (batch_key,),
            ).fetchone()
            if row is not None:
                stored = LeakInspectionSheet.from_dict(json.loads(str(row["sheet_json"])))
                return LeakSheetSubmission(
                    sheet=stored,
                    batch_key=batch_key,
                    idempotent_replay=True,
                    new_sample_count=0,
                    stored_sample_count=int(row["sample_count"]),
                    ledger_entry_id=entry_id,
                )

            sheet_dict = sheet.to_dict()
            conn.execute(
                """
                INSERT INTO leak_inspection_batches
                    (batch_key, batch_id, exp_id, reference_utc, sheet_id, content_hash,
                     verdict, issued_utc, policy_fingerprint, sample_count, sheet_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    batch_key,
                    str(batch_id or ""),
                    exp_id,
                    reference_utc,
                    sheet.sheet_id,
                    sheet.content_hash,
                    sheet.verdict,
                    sheet.issued_utc,
                    sheet.policy_fingerprint,
                    len(normalized),
                    _canonical_json(sheet_dict),
                ),
            )
            # 批量写入样本（executemany 单事务），避免十万次逐行 execute 的尾时延。
            sample_rows = [
                (
                    batch_key,
                    rec.obs_id,
                    rec.station_id,
                    rec.arm_id,
                    rec.recorded_utc,
                    rec.leak_value if rec.finite else None,
                )
                for rec in normalized
            ]
            conn.executemany(
                """
                INSERT OR IGNORE INTO leak_batch_samples
                    (batch_key, obs_id, station_id, arm_id, recorded_utc, leak_kpa_per_min)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                sample_rows,
            )
            count_row = conn.execute(
                "SELECT COUNT(*) AS c FROM leak_batch_samples WHERE batch_key = ?",
                (batch_key,),
            ).fetchone()
            stored_count = int(count_row["c"])
            return LeakSheetSubmission(
                sheet=sheet,
                batch_key=batch_key,
                idempotent_replay=False,
                new_sample_count=stored_count,
                stored_sample_count=stored_count,
                ledger_entry_id=entry_id,
            )

        return self._vault.run_immediate(_tx)  # type: ignore[return-value]

    def get_issued_sheet(self, batch_key_or_id: str) -> LeakInspectionSheet | None:
        """按批次键或显式批次号复查已签发检漏单。"""
        if self._vault is None:
            with self._lock:
                existing = self._memory_issued.get(batch_key_or_id)
                if existing is not None:
                    return LeakInspectionSheet.from_dict(existing["sheet"])
            return None

        def _fetch(conn: Any) -> LeakInspectionSheet | None:
            row = conn.execute(
                "SELECT sheet_json FROM leak_inspection_batches WHERE batch_key = ? OR batch_id = ?",
                (batch_key_or_id, batch_key_or_id),
            ).fetchone()
            if row is None:
                return None
            return LeakInspectionSheet.from_dict(json.loads(str(row["sheet_json"])))

        return self._vault.run_readonly(_fetch)  # type: ignore[return-value]

    def stored_sample_count(self, batch_key: str) -> int:
        if self._vault is None:
            return int(self._memory_samples.get(batch_key, 0))

        def _count(conn: Any) -> int:
            row = conn.execute(
                "SELECT COUNT(*) AS c FROM leak_batch_samples WHERE batch_key = ?", (batch_key,)
            ).fetchone()
            return int(row["c"])

        return int(self._vault.run_readonly(_count))  # type: ignore[arg-type]

    def replay_compact(
        self,
        *,
        exp_id: str,
        reference_utc: str,
        records: Sequence[Any],
        batch_id: str | None = None,
    ) -> dict[str, Any]:
        """十万件回放用紧凑结果：只保留工位/臂聚合判定与毛刺 id，不构造逐记录单据。

        与签发用 :meth:`build_sheet` 共用同一套稳健判定核心，区别仅在于不落逐记录
        处置对象，使回放尾时延与峰值内存保持在常数级额外工作内存附近。
        """
        sheet = self.build_sheet(
            exp_id=exp_id,
            reference_utc=reference_utc,
            records=records,
            batch_id=batch_id,
            include_records=False,
        )
        return {
            "sheet_id": sheet.sheet_id,
            "batch_key": sheet.batch_key,
            "content_hash": sheet.content_hash,
            "verdict": sheet.verdict,
            "alert": sheet.alert,
            "received_count": sheet.received_count,
            "valid_count": sheet.valid_count,
            "spike_count": sheet.spike_count,
            "station_count": sheet.station_count,
            "confirmed_spike_obs_ids": list(sheet.confirmed_spike_obs_ids),
            "drift_detected_arms": list(sheet.drift_detected_arms),
            "drift_breach_arms": list(sheet.drift_breach_arms),
            "fault_station_ids": list(sheet.fault_station_ids),
            "reason_codes": list(sheet.reason_codes),
            "stations": [
                {
                    "station_id": station.station_id,
                    "status": station.status,
                    "received_count": station.received_count,
                    "valid_count": station.valid_count,
                    "spike_count": station.spike_count,
                    "persistent_rise_count": station.persistent_rise_count,
                    "channels": [
                        {
                            "arm_id": channel.arm_id,
                            "status": channel.status,
                            "received_count": channel.received_count,
                            "valid_count": channel.valid_count,
                            "baseline_median_kpa_min": round(channel.baseline_median, 6),
                            "robust_scale_kpa_min": round(channel.robust_scale_kpa_min, 6),
                            "spike_count": channel.spike_count,
                            "spike_obs_ids": list(channel.spike_obs_ids),
                            "drift": channel.drift.to_dict(),
                        }
                        for channel in station.channels
                    ],
                }
                for station in sheet.stations
            ],
        }


def _safe_days(ts_text: str) -> float:
    try:
        return parse_utc_to_days(ts_text)
    except (ValueError, TypeError):
        return 0.0
