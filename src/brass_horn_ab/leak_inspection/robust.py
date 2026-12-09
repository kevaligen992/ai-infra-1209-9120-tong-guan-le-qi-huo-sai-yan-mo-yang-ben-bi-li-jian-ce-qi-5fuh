"""稳健基线与“单点毛刺 vs 持续回升”判定核心（纯标准库、单趟线性扫描为主）。

设计要点
--------
1. 基线抗污染：以中位数为中心、1.4826·MAD 为稳健尺度，并设置绝对尺度下限，
   单个气枪吹屑毛刺（即使数值极大）对中位数/MAD 几乎无影响，无法拖偏基线。
2. 毛刺与缓变分离：先按 Hampel 稳健带标记候选点，再按时间顺序做游程分解——
   长度为 1 的孤立候选（或两侧回归正常的极短游程）判为 ``SPIKE_EXCLUDED``；
   长度达到持久门限的候选游程判为 ``PERSISTENT_RISE`` 并保留为漂移证据，
   绝不能把持续回升整段抹成毛刺。
3. 贴零基线可分辨：MAD 为零时启用绝对尺度下限；漂移由“早段中位数 vs 近段中位数
   + 尾部连续抬升点数 + OLS 日斜率/近段水平”联合确认，零返工后的轻微回升同样可见。
4. 可复查：每个点都输出处置码、稳健 z 与证据；所有阈值来自 :class:`LeakInspectionPolicy`。
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Sequence

from .contracts import (
    DISPOSITION_INVALID,
    DISPOSITION_NORMAL,
    DISPOSITION_PERSISTENT_RISE,
    DISPOSITION_SPIKE_EXCLUDED,
    REASON_DRIFT_BREACH,
    REASON_DRIFT_DETECTED,
    REASON_GLITCH_RUN_SUPPRESSED,
    REASON_INSUFFICIENT_HISTORY,
    REASON_SPIKE_SUPPRESSED,
    REASON_ZERO_BASELINE_RISE,
    REASON_STATION_NO_VALID_DATA,
    STATION_STATUS_NO_VALID_DATA,
    STATION_STATUS_OK,
    ChannelInspection,
    DriftReport,
    LeakInspectionPolicy,
    RecordDisposition,
)

MAD_CONSISTENCY = 1.4826
ROUND = 6


@dataclass(frozen=True, slots=True)
class TimedLeakPoint:
    """按时间排序后的单个检漏读数（内部紧凑表示，避免重复字典分配）。"""

    obs_id: str
    station_id: str
    arm_id: str
    recorded_utc: str
    t_day: float
    value: float
    finite: bool


def parse_utc_to_days(ts_text: str) -> float:
    """ISO-8601（含 Z / 偏移）归一到 UTC 后，返回距 epoch 的天数（浮点）。

    对回放中最常见的 ``YYYY-MM-DDTHH:MM:SS[.f]Z`` 走切片快路径，避免十万次
    ``datetime.fromisoformat`` 的解释器开销；带显式偏移的时间戳回退标准解析。
    """
    s = str(ts_text).strip()
    if len(s) >= 19 and s[4] == "-" and s[7] == "-" and s[10] in ("T", " ") and s[13] == ":" and s[16] == ":":
        try:
            year = int(s[0:4])
            month = int(s[5:7])
            day = int(s[8:10])
            hour = int(s[11:13])
            minute = int(s[14:16])
            second = int(s[17:19])
            rest = s[19:]
            if rest.endswith(("Z", "z")):
                rest = rest[:-1]
            # 可选小数秒（<1 秒，对天级排序/斜率无影响）；若出现时区偏移则回退通用路径。
            if rest and rest[0] == ".":
                tail = rest[1:]
                digits = ""
                for ch in tail:
                    if ch.isdigit():
                        digits += ch
                    else:
                        break
                rest = tail[len(digits):]
            if rest:
                raise ValueError("offset/unsupported timestamp suffix")
            dt = datetime(year, month, day, hour, minute, second, tzinfo=timezone.utc)
            return dt.timestamp() / 86400.0
        except (ValueError, TypeError):
            pass
    cleaned = s
    if cleaned.endswith("Z") or cleaned.endswith("z"):
        cleaned = cleaned[:-1] + "+00:00"
    dt = datetime.fromisoformat(cleaned)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    else:
        dt = dt.astimezone(timezone.utc)
    return dt.timestamp() / 86400.0


def median_sorted(sorted_values: Sequence[float]) -> float:
    n = len(sorted_values)
    if n == 0:
        return 0.0
    mid = n // 2
    if n % 2 == 1:
        return float(sorted_values[mid])
    return 0.5 * (float(sorted_values[mid - 1]) + float(sorted_values[mid]))


def robust_center_scale(values: Sequence[float], floor: float) -> tuple[float, float, float]:
    """返回 (中位数, 稳健尺度 max(1.4826*MAD, floor), 原始 MAD)。"""
    if not values:
        return 0.0, floor, 0.0
    ordered = sorted(values)
    center = median_sorted(ordered)
    abs_dev = sorted(abs(v - center) for v in ordered)
    mad = median_sorted(abs_dev)
    scale = max(MAD_CONSISTENCY * mad, floor)
    return center, scale, mad


def _empty_drift() -> DriftReport:
    return DriftReport(
        detected=False,
        breach=False,
        reason_codes=(),
        early_baseline_median=0.0,
        recent_median=0.0,
        rise_delta=0.0,
        slope_kpa_min_per_day=0.0,
        tail_elevated_count=0,
        persistent_run_length=0,
        recent_point_count=0,
        early_point_count=0,
    )


def _drift_analysis(
    ordered_clean: Sequence[TimedLeakPoint],
    baseline_median: float,
    robust_scale: float,
    policy: LeakInspectionPolicy,
    trailing_persistent_run: int,
) -> DriftReport:
    n = len(ordered_clean)
    if n < policy.drift_min_samples:
        return _empty_drift()

    last_t = ordered_clean[-1].t_day
    cut_t = last_t - policy.drift_recent_days
    split = 0
    while split < n and ordered_clean[split].t_day < cut_t:
        split += 1
    recent = ordered_clean[split:]
    early = ordered_clean[:split]

    if len(recent) < policy.drift_recent_min_points or len(early) < 2:
        recent_k = min(policy.drift_recent_points, max(1, n // 3))
        if recent_k >= n:
            recent_k = max(1, n - 2)
        split = n - recent_k
        early = ordered_clean[:split]
        recent = ordered_clean[split:]

    if not early or not recent:
        return _empty_drift()

    early_median = median_sorted(sorted(p.value for p in early))
    recent_median = median_sorted(sorted(p.value for p in recent))

    # OLS 斜率（天），单趟求和，避免 O(n^2) 的 Theil-Sen。
    mean_t = sum(p.t_day for p in ordered_clean) / n
    mean_v = sum(p.value for p in ordered_clean) / n
    sxx = 0.0
    sxy = 0.0
    for p in ordered_clean:
        dt = p.t_day - mean_t
        dv = p.value - mean_v
        sxx += dt * dt
        sxy += dt * dv
    slope = sxy / sxx if sxx > 0.0 else 0.0

    # 尾部连续抬升点数：从最后一个点向前，连续高于“早段基线 + 抬升地板”。
    elevation_floor = max(policy.drift_min_delta_kpa_min * 0.5, 0.5 * robust_scale)
    elevated_line = early_median + elevation_floor
    tail_count = tail_elevated_count(ordered_clean, elevated_line)
    tail_segment = ordered_clean[n - tail_count:] if tail_count > 0 else ()
    tail_median = median_sorted(sorted(p.value for p in tail_segment)) if tail_segment else recent_median
    # 回升幅度以“持续抬升尾段”的中位数对早段基线度量，避免固定近窗被未起涨部分稀释。
    rise_delta = tail_median - early_median

    span_days = ordered_clean[-1].t_day - ordered_clean[0].t_day
    enough_history = span_days >= policy.drift_min_span_days or n >= policy.drift_min_samples * 2

    detected = (
        enough_history
        and tail_count >= policy.persist_min_points
        and rise_delta >= policy.drift_min_delta_kpa_min
        and (
            slope >= policy.drift_min_slope_kpa_min_per_day
            or tail_median >= policy.drift_min_recent_level_kpa_min
        )
    )
    if not detected:
        codes: tuple[str, ...] = ()
        if n >= policy.drift_min_samples and not enough_history:
            codes = (REASON_INSUFFICIENT_HISTORY,)
        return DriftReport(
            detected=False,
            breach=False,
            reason_codes=codes,
            early_baseline_median=early_median,
            recent_median=recent_median,
            rise_delta=rise_delta,
            slope_kpa_min_per_day=slope,
            tail_elevated_count=tail_count,
            persistent_run_length=trailing_persistent_run,
            recent_point_count=len(recent),
            early_point_count=len(early),
            tail_median=tail_median,
        )

    breach = (
        tail_median >= policy.drift_trip_level_kpa_min
        or rise_delta >= policy.drift_breach_delta_kpa_min
    )
    codes = [REASON_DRIFT_DETECTED]
    if early_median <= max(policy.robust_scale_floor_kpa_min * 2.0, policy.drift_min_recent_level_kpa_min):
        codes.append(REASON_ZERO_BASELINE_RISE)
    if breach:
        codes.append(REASON_DRIFT_BREACH)
    return DriftReport(
        detected=True,
        breach=breach,
        reason_codes=tuple(codes),
        early_baseline_median=early_median,
        recent_median=recent_median,
        rise_delta=rise_delta,
        slope_kpa_min_per_day=slope,
        tail_elevated_count=tail_count,
        persistent_run_length=trailing_persistent_run,
        recent_point_count=len(recent),
        early_point_count=len(early),
        tail_median=tail_median,
    )


def tail_elevated_count(points: Sequence[TimedLeakPoint], elevated_line: float) -> int:
    """从序列末端向前统计连续高于 ``elevated_line`` 的点数。"""
    count = 0
    for point in reversed(points):
        if point.value > elevated_line:
            count += 1
        else:
            break
    return count


def analyze_channel(
    station_id: str,
    arm_id: str,
    raw_points: Sequence[TimedLeakPoint],
    policy: LeakInspectionPolicy,
    build_records: bool = True,
) -> ChannelInspection:
    """对单个 (工位, 实验臂) 时间序列做稳健基线 + 毛刺/漂移判定。

    ``build_records=False`` 时只返回聚合判定（计数/基线/漂移/毛刺 id 集合），
    不构造逐记录处置对象，供十万件紧凑回放压测使用。
    """
    ordered = sorted(raw_points, key=lambda p: (p.t_day, p.obs_id))
    received = len(ordered)
    invalid_points = [p for p in ordered if not p.finite or not math.isfinite(p.value)]
    valid_points = [p for p in ordered if p.finite and math.isfinite(p.value)]

    def _invalid_disposition(p: TimedLeakPoint) -> RecordDisposition:
        return RecordDisposition(
            obs_id=p.obs_id,
            station_id=p.station_id,
            arm_id=p.arm_id,
            recorded_utc=p.recorded_utc,
            value_kpa_min=0.0,
            disposition=DISPOSITION_INVALID,
            reason_code="LEAK_NON_FINITE_VALUE",
            robust_z=0.0,
            evidence={"detail": "NaN/Inf/unparseable leak reading"},
        )

    if not valid_points:
        return ChannelInspection(
            station_id=station_id,
            arm_id=arm_id,
            status=STATION_STATUS_NO_VALID_DATA,
            received_count=received,
            valid_count=0,
            baseline_median=0.0,
            robust_scale_kpa_min=policy.robust_scale_floor_kpa_min,
            spike_count=0,
            persistent_rise_count=0,
            drift=_empty_drift(),
            dispositions=tuple(_invalid_disposition(p) for p in invalid_points) if build_records else (),
            reason_codes=(REASON_STATION_NO_VALID_DATA,),
            fault_code=None,
        )

    values = [p.value for p in valid_points]
    center0, scale0, _mad0 = robust_center_scale(values, policy.robust_scale_floor_kpa_min)

    # 第一轮：Hampel 稳健带候选。
    robust_z: list[float] = [abs(p.value - center0) / scale0 for p in valid_points]
    candidate = [rz >= policy.spike_robust_z for rz in robust_z]

    # 游程分解 + 邻域上下文确认：单点毛刺必须“极端且周围回归基线”；
    # 嵌在抬升邻域中的候选（缓变回升的破碎候选段）一律保留为持续回升证据。
    labels: list[str] = [DISPOSITION_NORMAL] * len(valid_points)
    reason_by_idx: dict[int, str] = {}
    evidence_run: dict[int, int] = {}
    context_evidence: dict[int, dict[str, float | int]] = {}
    spike_idx: set[int] = set()
    persistent_idx: set[int] = set()

    def _context_deviation(run_i: int, run_j: int) -> tuple[float, int]:
        lo = max(0, run_i - policy.spike_context_points)
        hi = min(n_valid, run_j + 1 + policy.spike_context_points)
        ctx_values = [
            valid_points[k].value
            for k in list(range(lo, run_i)) + list(range(run_j + 1, hi))
        ]
        if not ctx_values:
            return 0.0, 0
        ctx_median = median_sorted(sorted(ctx_values))
        return abs(ctx_median - center0) / scale0, len(ctx_values)

    i = 0
    n_valid = len(valid_points)
    while i < n_valid:
        if not candidate[i]:
            i += 1
            continue
        j = i
        while j + 1 < n_valid and candidate[j + 1]:
            j += 1
        run_len = j - i + 1
        ctx_z, ctx_n = _context_deviation(i, j)
        context_at_baseline = ctx_z <= policy.spike_context_z
        for k in range(i, j + 1):
            context_evidence[k] = {"context_z": round(ctx_z, ROUND), "context_n": ctx_n}

        if run_len == 1 and context_at_baseline:
            # 典型气枪吹屑单点毛刺：自身极端，邻近读数回到稳健基线。
            labels[i] = DISPOSITION_SPIKE_EXCLUDED
            reason_by_idx[i] = REASON_SPIKE_SUPPRESSED
            spike_idx.add(i)
            evidence_run[i] = 1
        elif run_len <= max(2, policy.spike_run_max_len + 1) and context_at_baseline:
            # 极短毛刺游程且邻域回归正常：视为抖动群，整段剔除。
            for k in range(i, j + 1):
                labels[k] = DISPOSITION_SPIKE_EXCLUDED
                reason_by_idx[k] = REASON_GLITCH_RUN_SUPPRESSED
                spike_idx.add(k)
                evidence_run[k] = run_len
        elif run_len >= policy.persist_min_points or not context_at_baseline:
            # 长候选游程，或邻域本身已抬升（缓变回升的破碎段/起始段）：
            # 判为持续回升，保留全部点，绝不抹成毛刺。
            for k in range(i, j + 1):
                labels[k] = DISPOSITION_PERSISTENT_RISE
                persistent_idx.add(k)
                evidence_run[k] = run_len
        else:
            # 灰区短游程且上下文无法确认基线：保守保留为正常观测，交漂移趋势判定。
            for k in range(i, j + 1):
                labels[k] = DISPOSITION_NORMAL
                evidence_run[k] = run_len
        i = j + 1

    # 用剔除毛刺后的干净序列重估基线（持续回升点仍是有效测量，保留在序列中）。
    clean_points = [p for idx, p in enumerate(valid_points) if idx not in spike_idx]
    clean_values = [p.value for p in clean_points]
    baseline_median, robust_scale, _mad = robust_center_scale(
        clean_values, policy.robust_scale_floor_kpa_min
    )

    trailing_persistent_run = 0
    for idx in range(n_valid - 1, -1, -1):
        if idx in persistent_idx:
            trailing_persistent_run += 1
        else:
            break

    drift = _drift_analysis(
        clean_points,
        baseline_median,
        robust_scale,
        policy,
        trailing_persistent_run,
    )

    # 保护网：一旦确认持续回升，抬升尾段内残留的“单点毛刺”判定一律改判为持续回升，
    # 确保缓变微漏不会在稳健带边缘被破碎候选游程抹成毛刺。
    if drift.detected:
        protect_line = baseline_median + max(
            policy.drift_min_delta_kpa_min * 0.5, 0.5 * robust_scale
        )
        protected_tail = tail_elevated_count(valid_points, protect_line)
        if protected_tail >= policy.persist_min_points:
            protected_start = n_valid - protected_tail
            for idx in range(protected_start, n_valid):
                if idx in spike_idx:
                    spike_idx.discard(idx)
                    persistent_idx.add(idx)
                    labels[idx] = DISPOSITION_PERSISTENT_RISE
                    reason_by_idx[idx] = REASON_DRIFT_DETECTED
                    evidence_run[idx] = max(int(evidence_run.get(idx, 1)), protected_tail)

    channel_reasons: list[str] = []
    if spike_idx:
        channel_reasons.append(REASON_SPIKE_SUPPRESSED)
    if any(code == REASON_GLITCH_RUN_SUPPRESSED for code in reason_by_idx.values()):
        channel_reasons.append(REASON_GLITCH_RUN_SUPPRESSED)
    channel_reasons.extend(drift.reason_codes)

    dispositions: tuple[RecordDisposition, ...] = ()
    if build_records:
        # 按已排序的 ordered 单趟产出处置，天然时间有序，无需再次解析时间戳排序。
        disposition_list: list[RecordDisposition] = []
        valid_cursor = 0
        for p in ordered:
            if not p.finite or not math.isfinite(p.value):
                disposition_list.append(_invalid_disposition(p))
                continue
            idx = valid_cursor
            valid_cursor += 1
            label = labels[idx]
            if label == DISPOSITION_SPIKE_EXCLUDED:
                code = reason_by_idx.get(idx, REASON_SPIKE_SUPPRESSED)
            elif label == DISPOSITION_PERSISTENT_RISE:
                code = REASON_DRIFT_DETECTED
            else:
                code = "LEAK_RECORD_ACCEPTED"
            disposition_list.append(
                RecordDisposition(
                    obs_id=p.obs_id,
                    station_id=p.station_id,
                    arm_id=p.arm_id,
                    recorded_utc=p.recorded_utc,
                    value_kpa_min=round(p.value, 9),
                    disposition=label,
                    reason_code=code,
                    robust_z=round(robust_z[idx], ROUND),
                    evidence={
                        "robust_center_kpa_min": round(center0, ROUND),
                        "robust_scale_kpa_min": round(scale0, ROUND),
                        "run_length": int(evidence_run.get(idx, 1 if candidate[idx] else 0)),
                        **context_evidence.get(idx, {}),
                    },
                )
            )
        dispositions = tuple(disposition_list)

    return ChannelInspection(
        station_id=station_id,
        arm_id=arm_id,
        status=STATION_STATUS_OK,
        received_count=received,
        valid_count=len(valid_points),
        baseline_median=baseline_median,
        robust_scale_kpa_min=robust_scale,
        spike_count=len(spike_idx),
        persistent_rise_count=len(persistent_idx),
        drift=drift,
        dispositions=dispositions,
        reason_codes=tuple(dict.fromkeys(channel_reasons)),
        spike_obs_ids=tuple(valid_points[k].obs_id for k in sorted(spike_idx)),
    )
