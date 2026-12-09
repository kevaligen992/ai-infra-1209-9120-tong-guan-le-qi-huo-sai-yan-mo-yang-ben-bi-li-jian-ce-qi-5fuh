"""可复查气密检漏单的数据契约。

检漏单（LeakInspectionSheet）是检漏台三十日监测的唯一交付物：
- 每条送检记录都有可复查的处置结论（正常 / 单点毛刺剔除 / 持续回升 / 非法值）；
- 基线使用中位数 + MAD 稳健尺度，单点气枪吹屑毛刺无法拖偏基线；
- 零返工贴零基线上的持续回升由持久段 + 斜率 + 近段中位数联合确认，不会被抹成毛刺；
- 已签发检漏单按批次键持久化，同一批数据重试只回读原单，不新增样本、不改写结论。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

SCHEMA_VERSION = "leak-inspection-sheet-v1"

# 记录级处置码
DISPOSITION_NORMAL = "NORMAL"
DISPOSITION_SPIKE_EXCLUDED = "SPIKE_EXCLUDED"
DISPOSITION_PERSISTENT_RISE = "PERSISTENT_RISE"
DISPOSITION_INVALID = "INVALID_NON_FINITE"

# 检漏单总结论码
VERDICT_STABLE = "STABLE"
VERDICT_SPIKE_SUPPRESSED = "SPIKE_SUPPRESSED"
VERDICT_DRIFT_WATCH = "PERSISTENT_RISE_WATCH"
VERDICT_DRIFT_BREACH = "PERSISTENT_RISE_BREACH"
VERDICT_COMPLETED_WITH_FAULT = "COMPLETED_WITH_STATION_FAULT"
VERDICT_ALL_STATIONS_FAULT = "ALL_STATIONS_FAULT"

# 原因码
REASON_SPIKE_SUPPRESSED = "LEAK_SINGLE_POINT_SPIKE_SUPPRESSED"
REASON_GLITCH_RUN_SUPPRESSED = "LEAK_GLITCH_RUN_SUPPRESSED"
REASON_DRIFT_DETECTED = "PERSISTENT_LEAK_RISE_DETECTED"
REASON_DRIFT_BREACH = "PERSISTENT_LEAK_RISE_BREACH"
REASON_ZERO_BASELINE_RISE = "NEAR_ZERO_BASELINE_PERSISTENT_RISE"
REASON_STATION_FAULT = "STATION_PROCESSING_FAULT"
REASON_STATION_NO_VALID_DATA = "STATION_NO_VALID_DATA"
REASON_INSUFFICIENT_HISTORY = "DRIFT_INSUFFICIENT_HISTORY"

STATION_STATUS_OK = "OK"
STATION_STATUS_FAULT = "FAULT"
STATION_STATUS_NO_VALID_DATA = "NO_VALID_DATA"


@dataclass(frozen=True)
class LeakInspectionPolicy:
    """稳健基线与持续回升判定参数（均可由策略 JSON / 送检载荷覆盖）。"""

    spike_robust_z: float = 3.5
    robust_scale_floor_kpa_min: float = 0.01
    spike_run_max_len: int = 1
    spike_context_points: int = 4
    spike_context_z: float = 1.5
    persist_min_points: int = 4
    drift_recent_days: float = 7.0
    drift_recent_min_points: int = 4
    drift_recent_points: int = 6
    drift_min_samples: int = 8
    drift_min_span_days: float = 2.0
    drift_min_delta_kpa_min: float = 0.03
    drift_min_slope_kpa_min_per_day: float = 0.001
    drift_min_recent_level_kpa_min: float = 0.06
    drift_trip_level_kpa_min: float = 0.48
    drift_breach_delta_kpa_min: float = 0.20

    def to_dict(self) -> dict[str, float | int]:
        return {
            "spike_robust_z": self.spike_robust_z,
            "robust_scale_floor_kpa_min": self.robust_scale_floor_kpa_min,
            "spike_run_max_len": self.spike_run_max_len,
            "spike_context_points": self.spike_context_points,
            "spike_context_z": self.spike_context_z,
            "persist_min_points": self.persist_min_points,
            "drift_recent_days": self.drift_recent_days,
            "drift_recent_min_points": self.drift_recent_min_points,
            "drift_recent_points": self.drift_recent_points,
            "drift_min_samples": self.drift_min_samples,
            "drift_min_span_days": self.drift_min_span_days,
            "drift_min_delta_kpa_min": self.drift_min_delta_kpa_min,
            "drift_min_slope_kpa_min_per_day": self.drift_min_slope_kpa_min_per_day,
            "drift_min_recent_level_kpa_min": self.drift_min_recent_level_kpa_min,
            "drift_trip_level_kpa_min": self.drift_trip_level_kpa_min,
            "drift_breach_delta_kpa_min": self.drift_breach_delta_kpa_min,
        }

    @classmethod
    def from_mapping(cls, raw: MappingLike | None) -> "LeakInspectionPolicy":
        if not raw:
            return cls()
        fields = cls.__dataclass_fields__  # type: ignore[attr-defined]
        kwargs: dict[str, float | int] = {}
        for key, value in dict(raw).items():
            if key not in fields or value is None:
                continue
            default = fields[key].default
            if isinstance(default, bool):
                kwargs[key] = bool(value)  # type: ignore[arg-type]
            elif isinstance(default, int):
                kwargs[key] = int(value)
            else:
                kwargs[key] = float(value)
        return cls(**kwargs)  # type: ignore[arg-type]


MappingLike = dict[str, Any]


@dataclass(frozen=True)
class RecordDisposition:
    obs_id: str
    station_id: str
    arm_id: str
    recorded_utc: str
    value_kpa_min: float
    disposition: str
    reason_code: str
    robust_z: float = 0.0
    evidence: dict[str, float | int | str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "obs_id": self.obs_id,
            "station_id": self.station_id,
            "arm_id": self.arm_id,
            "recorded_utc": self.recorded_utc,
            "value_kpa_min": self.value_kpa_min,
            "disposition": self.disposition,
            "reason_code": self.reason_code,
            "robust_z": self.robust_z,
            "evidence": dict(self.evidence),
        }

    @classmethod
    def from_dict(cls, raw: MappingLike) -> "RecordDisposition":
        return cls(
            obs_id=str(raw["obs_id"]),
            station_id=str(raw.get("station_id", "default_station")),
            arm_id=str(raw.get("arm_id", "default_arm")),
            recorded_utc=str(raw["recorded_utc"]),
            value_kpa_min=float(raw.get("value_kpa_min", 0.0)),
            disposition=str(raw["disposition"]),
            reason_code=str(raw.get("reason_code", "")),
            robust_z=float(raw.get("robust_z", 0.0)),
            evidence=dict(raw.get("evidence", {})),
        )


@dataclass(frozen=True)
class DriftReport:
    detected: bool
    breach: bool
    reason_codes: tuple[str, ...]
    early_baseline_median: float
    recent_median: float
    rise_delta: float
    slope_kpa_min_per_day: float
    tail_elevated_count: int
    persistent_run_length: int
    recent_point_count: int
    early_point_count: int
    tail_median: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "detected": self.detected,
            "breach": self.breach,
            "reason_codes": list(self.reason_codes),
            "early_baseline_median": round(self.early_baseline_median, 6),
            "recent_median": round(self.recent_median, 6),
            "tail_median": round(self.tail_median, 6),
            "rise_delta": round(self.rise_delta, 6),
            "slope_kpa_min_per_day": round(self.slope_kpa_min_per_day, 8),
            "tail_elevated_count": self.tail_elevated_count,
            "persistent_run_length": self.persistent_run_length,
            "recent_point_count": self.recent_point_count,
            "early_point_count": self.early_point_count,
        }

    @classmethod
    def from_dict(cls, raw: MappingLike) -> "DriftReport":
        return cls(
            detected=bool(raw.get("detected", False)),
            breach=bool(raw.get("breach", False)),
            reason_codes=tuple(str(x) for x in raw.get("reason_codes", [])),
            early_baseline_median=float(raw.get("early_baseline_median", 0.0)),
            recent_median=float(raw.get("recent_median", 0.0)),
            rise_delta=float(raw.get("rise_delta", 0.0)),
            slope_kpa_min_per_day=float(raw.get("slope_kpa_min_per_day", 0.0)),
            tail_elevated_count=int(raw.get("tail_elevated_count", 0)),
            persistent_run_length=int(raw.get("persistent_run_length", 0)),
            recent_point_count=int(raw.get("recent_point_count", 0)),
            early_point_count=int(raw.get("early_point_count", 0)),
            tail_median=float(raw.get("tail_median", raw.get("recent_median", 0.0))),
        )


@dataclass(frozen=True)
class ChannelInspection:
    station_id: str
    arm_id: str
    status: str
    received_count: int
    valid_count: int
    baseline_median: float
    robust_scale_kpa_min: float
    spike_count: int
    persistent_rise_count: int
    drift: DriftReport
    dispositions: tuple[RecordDisposition, ...]
    reason_codes: tuple[str, ...] = ()
    fault_code: str | None = None
    spike_obs_ids: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "station_id": self.station_id,
            "arm_id": self.arm_id,
            "status": self.status,
            "fault_code": self.fault_code,
            "received_count": self.received_count,
            "valid_count": self.valid_count,
            "baseline_median_kpa_min": round(self.baseline_median, 6),
            "robust_scale_kpa_min": round(self.robust_scale_kpa_min, 6),
            "spike_count": self.spike_count,
            "persistent_rise_count": self.persistent_rise_count,
            "spike_obs_ids": list(self.spike_obs_ids),
            "drift": self.drift.to_dict(),
            "reason_codes": list(self.reason_codes),
            "records": [item.to_dict() for item in self.dispositions],
        }

    @classmethod
    def from_dict(cls, raw: MappingLike) -> "ChannelInspection":
        return cls(
            station_id=str(raw["station_id"]),
            arm_id=str(raw["arm_id"]),
            status=str(raw.get("status", STATION_STATUS_OK)),
            received_count=int(raw.get("received_count", 0)),
            valid_count=int(raw.get("valid_count", 0)),
            baseline_median=float(raw.get("baseline_median_kpa_min", 0.0)),
            robust_scale_kpa_min=float(raw.get("robust_scale_kpa_min", 0.0)),
            spike_count=int(raw.get("spike_count", 0)),
            persistent_rise_count=int(raw.get("persistent_rise_count", 0)),
            drift=DriftReport.from_dict(raw.get("drift", {})),
            dispositions=tuple(RecordDisposition.from_dict(x) for x in raw.get("records", [])),
            reason_codes=tuple(str(x) for x in raw.get("reason_codes", [])),
            fault_code=raw.get("fault_code"),
            spike_obs_ids=tuple(str(x) for x in raw.get("spike_obs_ids", [])),
        )


@dataclass(frozen=True)
class StationInspection:
    station_id: str
    status: str
    received_count: int
    valid_count: int
    spike_count: int
    persistent_rise_count: int
    channels: tuple[ChannelInspection, ...]
    reason_codes: tuple[str, ...] = ()
    fault_code: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "station_id": self.station_id,
            "status": self.status,
            "fault_code": self.fault_code,
            "received_count": self.received_count,
            "valid_count": self.valid_count,
            "spike_count": self.spike_count,
            "persistent_rise_count": self.persistent_rise_count,
            "reason_codes": list(self.reason_codes),
            "channels": [item.to_dict() for item in self.channels],
        }

    @classmethod
    def from_dict(cls, raw: MappingLike) -> "StationInspection":
        return cls(
            station_id=str(raw["station_id"]),
            status=str(raw.get("status", STATION_STATUS_OK)),
            received_count=int(raw.get("received_count", 0)),
            valid_count=int(raw.get("valid_count", 0)),
            spike_count=int(raw.get("spike_count", 0)),
            persistent_rise_count=int(raw.get("persistent_rise_count", 0)),
            channels=tuple(ChannelInspection.from_dict(x) for x in raw.get("channels", [])),
            reason_codes=tuple(str(x) for x in raw.get("reason_codes", [])),
            fault_code=raw.get("fault_code"),
        )


@dataclass(frozen=True)
class LeakInspectionSheet:
    sheet_id: str
    batch_key: str
    schema_version: str
    exp_id: str
    reference_utc: str
    issued_utc: str
    policy_fingerprint: str
    content_hash: str
    verdict: str
    alert: bool
    received_count: int
    valid_count: int
    spike_count: int
    station_count: int
    stations: tuple[StationInspection, ...]
    confirmed_spike_obs_ids: tuple[str, ...]
    drift_detected_arms: tuple[str, ...]
    drift_breach_arms: tuple[str, ...]
    fault_station_ids: tuple[str, ...]
    reason_codes: tuple[str, ...]
    policy: dict[str, float | int] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "sheet_id": self.sheet_id,
            "batch_key": self.batch_key,
            "exp_id": self.exp_id,
            "reference_utc": self.reference_utc,
            "issued_utc": self.issued_utc,
            "policy_fingerprint": self.policy_fingerprint,
            "content_hash": self.content_hash,
            "verdict": self.verdict,
            "alert": self.alert,
            "received_count": self.received_count,
            "valid_count": self.valid_count,
            "spike_count": self.spike_count,
            "station_count": self.station_count,
            "confirmed_spike_obs_ids": list(self.confirmed_spike_obs_ids),
            "drift_detected_arms": list(self.drift_detected_arms),
            "drift_breach_arms": list(self.drift_breach_arms),
            "fault_station_ids": list(self.fault_station_ids),
            "reason_codes": list(self.reason_codes),
            "policy": dict(self.policy),
            "stations": [item.to_dict() for item in self.stations],
        }

    @classmethod
    def from_dict(cls, raw: MappingLike) -> "LeakInspectionSheet":
        return cls(
            sheet_id=str(raw["sheet_id"]),
            batch_key=str(raw.get("batch_key", "")),
            schema_version=str(raw.get("schema_version", SCHEMA_VERSION)),
            exp_id=str(raw.get("exp_id", "")),
            reference_utc=str(raw.get("reference_utc", "")),
            issued_utc=str(raw.get("issued_utc", "")),
            policy_fingerprint=str(raw.get("policy_fingerprint", "")),
            content_hash=str(raw.get("content_hash", "")),
            verdict=str(raw.get("verdict", VERDICT_STABLE)),
            alert=bool(raw.get("alert", False)),
            received_count=int(raw.get("received_count", 0)),
            valid_count=int(raw.get("valid_count", 0)),
            spike_count=int(raw.get("spike_count", 0)),
            station_count=int(raw.get("station_count", 0)),
            stations=tuple(StationInspection.from_dict(x) for x in raw.get("stations", [])),
            confirmed_spike_obs_ids=tuple(str(x) for x in raw.get("confirmed_spike_obs_ids", [])),
            drift_detected_arms=tuple(str(x) for x in raw.get("drift_detected_arms", [])),
            drift_breach_arms=tuple(str(x) for x in raw.get("drift_breach_arms", [])),
            fault_station_ids=tuple(str(x) for x in raw.get("fault_station_ids", [])),
            reason_codes=tuple(str(x) for x in raw.get("reason_codes", [])),
            policy=dict(raw.get("policy", {})),
        )


@dataclass(frozen=True)
class LeakSheetSubmission:
    """一次送检（或重试）的幂等结果信封。"""

    sheet: LeakInspectionSheet
    batch_key: str
    idempotent_replay: bool
    new_sample_count: int
    stored_sample_count: int
    ledger_entry_id: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "batch_key": self.batch_key,
            "sheet_id": self.sheet.sheet_id,
            "idempotent_replay": self.idempotent_replay,
            "replayed": self.idempotent_replay,
            "new_sample_count": self.new_sample_count,
            "stored_sample_count": self.stored_sample_count,
            "ledger_entry_id": self.ledger_entry_id,
        }
