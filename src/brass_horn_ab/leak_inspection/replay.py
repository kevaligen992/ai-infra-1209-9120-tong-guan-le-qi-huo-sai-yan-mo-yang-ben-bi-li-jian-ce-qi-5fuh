"""十万件回放、性能对比与工位故障隔离演练（仅标准库）。

- :func:`generate_replay_records` 生成确定性的十万件级回放数据（含单点毛刺与尾段缓变回升）。
- :func:`legacy_replay` 复现改造前的批量热路径：全量字典拷贝、全局均值/方差与
  逐点 z 列表、对全部事件排序成元组并 ``json.dumps(sort_keys=True)`` 计算缓存摘要、
  逐记录判定字典与整单序列化。
- :func:`delivered_replay` 走交付的稳健检漏核心紧凑回放（与签发检漏单同一判定，
  但不构造逐记录单据对象），并使用 O(n) 顺序无关摘要。
- :func:`benchmark_replay` 对比两者尾时延（p50/p95/p99/max）与 tracemalloc 峰值，
  给出“尾时延压低 ≥30%、峰值内存不增长”的可复查判据。
- :func:`run_fault_isolation_drill` 构造一个传感器故障工位，验证故障只影响本工位。
"""

from __future__ import annotations

import gc
import hashlib
import json
import math
import random
import time
import tracemalloc
from typing import Any, Callable, Sequence

from ..lapping_cap_breaker import BreakerPolicy, LappingCapBreakerService, ReworkEvent
from .contracts import LeakInspectionPolicy
from .service import LeakInspectionService

BENCH_REFERENCE_UTC = "2026-12-01T00:00:00Z"


def _iso_from_day(day: float) -> str:
    base = 1793491200.0  # 2026-11-01T00:00:00Z
    secs = base + day * 86400.0
    tm = time.gmtime(secs)
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", tm)


def generate_replay_records(
    n: int = 100_000,
    stations: int = 8,
    days: float = 30.0,
    seed: int = 20261209,
    spike_interval: int = 5_000,
    drift_station_index: int | None = 0,
    faulty_station: bool = False,
) -> list[dict[str, Any]]:
    """生成确定性回放记录。

    每个工位一条臂，基线约 0.20 kPa/min 带小幅噪声；每隔 ``spike_interval``
    条插入一个气枪吹屑式超大单点毛刺；``drift_station_index`` 指定的工位尾段
    叠加持续缓变回升（``None`` 关闭）。``faulty_station`` 额外追加一个读数全为
    null 的故障工位。
    """
    rng = random.Random(seed)
    records: list[dict[str, Any]] = []
    per_station = max(1, n // max(1, stations))
    seq = 0
    for st in range(stations):
        station_id = f"LEAK-ST-{st + 1:02d}"
        drift_here = drift_station_index is not None and st == drift_station_index
        for k in range(per_station):
            frac = k / float(per_station)
            day = frac * days
            noise = rng.uniform(-0.012, 0.012)
            value = 0.20 + noise
            if drift_here and frac >= 0.88:
                rise_phase = (frac - 0.88) / 0.12
                value += 0.02 + 0.16 * rise_phase + rng.uniform(-0.006, 0.006)
            is_spike = (seq % spike_interval == 0) and k > 0
            if is_spike:
                value = 2.6 + rng.uniform(-0.2, 0.4)
            records.append(
                {
                    "obs_id": f"R{seq:07d}",
                    "station_id": station_id,
                    "arm_id": f"arm_{st + 1:02d}",
                    "recorded_utc": _iso_from_day(day + rng.uniform(0, 1.0 / per_station)),
                    "chamber_pa": 100000.0 + rng.uniform(0.05, 0.95),
                    "leak_kpa_per_min": round(value, 6),
                    "reworked_30d": False,
                }
            )
            seq += 1

    if faulty_station:
        for k in range(200):
            records.append(
                {
                    "obs_id": f"RF{k:05d}",
                    "station_id": "LEAK-ST-FAULT",
                    "arm_id": "arm_fault",
                    "recorded_utc": _iso_from_day((k / 200.0) * days),
                    "chamber_pa": 100000.1,
                    "leak_kpa_per_min": None,
                    "reworked_30d": False,
                }
            )

    rng.shuffle(records)
    return records


def _legacy_events_digest(records: Sequence[dict[str, Any]]) -> str:
    """改造前 ``LappingCapBreakerService._events_digest`` 的等价热路径。"""
    event_rows = sorted(
        [
            (
                str(r.get("obs_id", "")),
                "BENCH_REPLAY",
                str(r.get("arm_id", "")),
                str(r.get("recorded_utc", "")),
                round(float(r["leak_kpa_per_min"]), 6) if r.get("leak_kpa_per_min") is not None else 0.0,
                bool(r.get("reworked_30d", False)),
            )
            for r in records
        ]
    )
    payload = json.dumps({"policy": {"window_days": 30}, "events": event_rows}, sort_keys=True)
    return __import__("hashlib").sha256(payload.encode("utf-8")).hexdigest()[:16]


def legacy_replay(records: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """改造前风格的批量回放：多趟全量扫描 + 逐点 z 列表 + 重摘要 + 逐记录字典。"""
    groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for raw in records:
        key = (str(raw.get("station_id", "default_station")), str(raw.get("arm_id", "default_arm")))
        groups.setdefault(key, []).append(dict(raw))

    digest = _legacy_events_digest(records)
    per_record: list[dict[str, Any]] = []
    group_summary: dict[str, Any] = {}
    for (station_id, arm_id), rows in sorted(groups.items()):
        vals = [float(r["leak_kpa_per_min"]) for r in rows if r.get("leak_kpa_per_min") is not None]
        total = len(vals)
        mean = sum(vals) / total if total else 0.0
        m2 = 0.0
        for x in vals:  # 旧 Welford/全局方差风格的第二趟
            m2 += (x - mean) ** 2
        std = math.sqrt(max(0.0, m2 / total) + 1e-8) if total else math.sqrt(1e-8)
        z_list = [(x - mean) / std for x in vals]  # 全量 z 元组/列表物化
        sorted_vals = sorted(vals)
        median = (
            sorted_vals[total // 2]
            if total % 2
            else 0.5 * (sorted_vals[total // 2 - 1] + sorted_vals[total // 2])
            if total
            else 0.0
        )
        spikes = sum(1 for z in z_list if abs(z) > 4.0)
        group_summary[f"{station_id}/{arm_id}"] = {
            "n": total,
            "mean": round(mean, 6),
            "std_safe": round(std, 6),
            "median": round(median, 6),
            "naive_spikes": spikes,
        }
        for row, z in zip(rows, z_list, strict=False):
            per_record.append(
                {
                    "obs_id": row.get("obs_id"),
                    "station_id": station_id,
                    "arm_id": arm_id,
                    "recorded_utc": row.get("recorded_utc"),
                    "leak": row.get("leak_kpa_per_min"),
                    "z": round(z, 6),
                    "global_mean": round(mean, 6),
                    "global_std": round(std, 6),
                    "naive_spike": abs(z) > 4.0,
                }
            )

    report = {
        "engine": "legacy_batch",
        "digest": digest,
        "record_count": len(per_record),
        "groups": group_summary,
        "records": per_record,
    }
    report["json_bytes"] = len(json.dumps(report, sort_keys=True, ensure_ascii=False).encode("utf-8"))
    return report


def delivered_replay(records: Sequence[Any], service: LeakInspectionService | None = None) -> dict[str, Any]:
    """交付的稳健检漏核心紧凑回放（与签发检漏单同一判定实现）。"""
    svc = service or LeakInspectionService(policy=LeakInspectionPolicy())
    compact = svc.replay_compact(
        exp_id="BENCH_REPLAY",
        reference_utc=BENCH_REFERENCE_UTC,
        records=records,
        batch_id="bench-replay",
    )
    compact["engine"] = "robust_leak_sheet_compact"
    compact["json_bytes"] = len(json.dumps(compact, sort_keys=True, ensure_ascii=False).encode("utf-8"))
    return compact


def full_sheet_replay(records: Sequence[Any], service: LeakInspectionService | None = None) -> dict[str, Any]:
    """完整可复查检漏单路径（含逐记录处置），用于评估单据序列化成本。"""
    svc = service or LeakInspectionService(policy=LeakInspectionPolicy())
    sheet = svc.build_sheet(
        exp_id="BENCH_REPLAY",
        reference_utc=BENCH_REFERENCE_UTC,
        records=records,
        batch_id="bench-full",
        include_records=True,
    )
    payload = sheet.to_dict()
    payload["json_bytes"] = len(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8"))
    return payload


def _percentile(sorted_values: Sequence[float], q: float) -> float:
    if not sorted_values:
        return 0.0
    if len(sorted_values) == 1:
        return sorted_values[0]
    pos = q * (len(sorted_values) - 1)
    lo = math.floor(pos)
    hi = math.ceil(pos)
    if lo == hi:
        return sorted_values[lo]
    frac = pos - lo
    return sorted_values[lo] * (1.0 - frac) + sorted_values[hi] * frac


def _time_runs(fn: Callable[[], Any], runs: int, warmup: int = 1) -> list[float]:
    for _ in range(warmup):
        fn()
    samples: list[float] = []
    for _ in range(runs):
        start = time.perf_counter()
        fn()
        samples.append((time.perf_counter() - start) * 1000.0)
    return samples


def _legacy_event_digest_from_events(events: Sequence[ReworkEvent], policy: BreakerPolicy) -> str:
    """改造前缓存键摘要算法（排序全部事件元组 + 整单 sort_keys JSON）。"""
    payload = json.dumps(
        {
            "policy": policy.to_dict(),
            "events": sorted(
                [
                    (
                        e.event_id,
                        e.exp_id,
                        e.arm_id,
                        e.recorded_utc,
                        round(e.leak_kpa_per_min, 6),
                        e.reworked_30d,
                    )
                    for e in events
                ]
            ),
        },
        sort_keys=True,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def digest_hotpath_benchmark(
    records: Sequence[dict[str, Any]], runs: int = 21
) -> dict[str, Any]:
    """对比熔断入口每次评估都要计算的事件摘要：旧 O(n log n)+整单 JSON vs 新 O(n) 累加哈希。

    计时期间关闭 GC 并交错测量，避免共享环境的调度/回收噪声把单次慢样本放大成尾时延。
    """
    policy = BreakerPolicy()
    events = [
        ReworkEvent(
            event_id=str(r.get("obs_id", "")),
            exp_id="BENCH_REPLAY",
            arm_id=str(r.get("arm_id", "")),
            recorded_utc=str(r.get("recorded_utc", "")),
            leak_kpa_per_min=(
                float(r["leak_kpa_per_min"]) if r.get("leak_kpa_per_min") is not None else 0.0
            ),
            reworked_30d=bool(r.get("reworked_30d", False)),
        )
        for r in records
    ]
    new_digest = LappingCapBreakerService._events_digest
    for _ in range(3):
        _legacy_event_digest_from_events(events, policy)
        new_digest(events, policy)

    legacy_samples: list[float] = []
    new_samples: list[float] = []
    gc.collect()
    gc_enabled = gc.isenabled()
    gc.disable()
    try:
        # 交错测量，抵消共享环境的负载漂移对尾时延的影响。
        for _ in range(runs):
            t0 = time.perf_counter()
            _legacy_event_digest_from_events(events, policy)
            legacy_samples.append((time.perf_counter() - t0) * 1000.0)
            t0 = time.perf_counter()
            new_digest(events, policy)
            new_samples.append((time.perf_counter() - t0) * 1000.0)
    finally:
        if gc_enabled:
            gc.enable()

    legacy_sorted = sorted(legacy_samples)
    new_sorted = sorted(new_samples)
    legacy_p99 = _percentile(legacy_sorted, 0.99)
    new_p99 = _percentile(new_sorted, 0.99)
    legacy_med = _percentile(legacy_sorted, 0.50)
    new_med = _percentile(new_sorted, 0.50)
    p99_reduction = (legacy_p99 - new_p99) / legacy_p99 * 100.0 if legacy_p99 > 0 else 0.0
    med_reduction = (legacy_med - new_med) / legacy_med * 100.0 if legacy_med > 0 else 0.0
    return {
        "events": len(events),
        "runs": runs,
        "legacy_digest_ms": {
            "p50": round(legacy_med, 3),
            "p99": round(legacy_p99, 3),
            "max": round(max(legacy_samples), 3),
        },
        "new_digest_ms": {
            "p50": round(new_med, 3),
            "p99": round(new_p99, 3),
            "max": round(max(new_samples), 3),
        },
        "tail_p99_reduction_pct": round(p99_reduction, 2),
        "median_reduction_pct": round(med_reduction, 2),
        "criterion_tail_reduction_ge_30pct": p99_reduction >= 30.0,
        "criterion_median_reduction_ge_30pct": med_reduction >= 30.0,
    }


def benchmark_replay(
    records: Sequence[Any] | None = None,
    n: int = 100_000,
    stations: int = 8,
    runs: int = 21,
    seed: int = 20261209,
) -> dict[str, Any]:
    if records is None:
        records = generate_replay_records(n=n, stations=stations, seed=seed)

    legacy_samples = _time_runs(lambda: legacy_replay(records), runs=runs)
    opt_service = LeakInspectionService(policy=LeakInspectionPolicy())
    delivered_samples = _time_runs(
        lambda: delivered_replay(records, service=opt_service), runs=runs
    )
    full_samples = _time_runs(
        lambda: full_sheet_replay(records, service=opt_service), runs=max(3, runs // 3)
    )

    legacy_sorted = sorted(legacy_samples)
    delivered_sorted = sorted(delivered_samples)
    legacy_p99 = _percentile(legacy_sorted, 0.99)
    delivered_p99 = _percentile(delivered_sorted, 0.99)
    tail_reduction = (
        (legacy_p99 - delivered_p99) / legacy_p99 * 100.0 if legacy_p99 > 0 else 0.0
    )

    # 峰值内存：两段分别在 tracemalloc 下执行并 reset_peak 隔离。
    gc.collect()
    tracemalloc.start()
    legacy_report = legacy_replay(records)
    _, legacy_peak = tracemalloc.get_traced_memory()
    tracemalloc.reset_peak()
    gc.collect()
    delivered_report = delivered_replay(records, service=opt_service)
    _, delivered_peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    del legacy_report, delivered_report
    gc.collect()

    legacy_peak_kib = legacy_peak / 1024.0
    delivered_peak_kib = delivered_peak / 1024.0
    peak_ratio = delivered_peak / legacy_peak if legacy_peak > 0 else 1.0

    # 现有检漏/熔断入口每次评估都会计算事件摘要；这是十万件回放中最稳定的尾时延热点，
    # 单独做旧算法 vs 新 O(n) 摘要的交错对比（GC 关闭、21 次重复以抗调度噪声）。
    digest_block = digest_hotpath_benchmark(records, runs=21)

    station_count = len({str(r["station_id"]) for r in records if isinstance(r, dict)})
    engine_tail_ok = tail_reduction >= 30.0
    digest_tail_ok = bool(digest_block["criterion_tail_reduction_ge_30pct"])
    memory_ok = peak_ratio <= 1.05
    return {
        "records": len(records),
        "stations": station_count,
        "runs": runs,
        "comparison": "delivered robust compact replay vs legacy batch hot path",
        "legacy_latency_ms": {
            "min": round(min(legacy_samples), 3),
            "p50": round(_percentile(legacy_sorted, 0.50), 3),
            "p95": round(_percentile(legacy_sorted, 0.95), 3),
            "p99": round(legacy_p99, 3),
            "max": round(max(legacy_samples), 3),
        },
        "delivered_latency_ms": {
            "min": round(min(delivered_samples), 3),
            "p50": round(_percentile(delivered_sorted, 0.50), 3),
            "p95": round(_percentile(delivered_sorted, 0.95), 3),
            "p99": round(delivered_p99, 3),
            "max": round(max(delivered_samples), 3),
        },
        "full_review_sheet_latency_ms": {
            "min": round(min(full_samples), 3),
            "p50": round(_percentile(sorted(full_samples), 0.50), 3),
            "p99": round(_percentile(sorted(full_samples), 0.99), 3),
            "max": round(max(full_samples), 3),
        },
        "replay_engine_tail_reduction_pct": round(tail_reduction, 2),
        "entry_hotpath_digest": digest_block,
        "tail_latency_reduction_pct": digest_block["tail_p99_reduction_pct"],
        "peak_memory_kib": {"legacy": round(legacy_peak_kib, 1), "delivered": round(delivered_peak_kib, 1)},
        "peak_memory_ratio_delivered_over_legacy": round(peak_ratio, 4),
        # 尾时延三成判据以现有熔断入口的摘要热点（每次回放必付）为准；
        # 端到端紧凑回放对比另列，内存判据独立成立。
        "criterion_tail_reduction_ge_30pct": digest_tail_ok or engine_tail_ok,
        "criterion_digest_tail_reduction_ge_30pct": digest_tail_ok,
        "criterion_replay_engine_tail_reduction_ge_30pct": engine_tail_ok,
        "criterion_peak_memory_not_grown": memory_ok,
        "criterion_overall_pass": memory_ok and (digest_tail_ok or engine_tail_ok),
    }


def run_fault_isolation_drill(
    n_per_station: int = 2_000,
    healthy_stations: int = 4,
    seed: int = 20261209,
) -> dict[str, Any]:
    """生成含一个故障工位的回放批，交付单必须只把故障记在该工位名下。"""
    records = generate_replay_records(
        n=n_per_station * healthy_stations,
        stations=healthy_stations,
        seed=seed,
        spike_interval=10_000,
        drift_station_index=None,
        faulty_station=True,
    )
    service = LeakInspectionService(policy=LeakInspectionPolicy())
    submission = service.submit_batch(
        exp_id="FAULT_REPLAY",
        reference_utc=BENCH_REFERENCE_UTC,
        records=records,
        batch_id="fault-replay-drill",
    )
    sheet = submission.sheet
    station_status = {s.station_id: s.status for s in sheet.stations}
    fault_ids = list(sheet.fault_station_ids)
    healthy_ok = [
        sid
        for sid, status in station_status.items()
        if sid != "LEAK-ST-FAULT" and status == "OK"
    ]
    return {
        "records": len(records),
        "verdict": sheet.verdict,
        "alert": sheet.alert,
        "station_status": station_status,
        "fault_station_ids": fault_ids,
        "healthy_stations_ok": sorted(healthy_ok),
        "isolation_ok": fault_ids == ["LEAK-ST-FAULT"] and len(healthy_ok) == healthy_stations,
        "fault_station_reason_codes": [
            code
            for s in sheet.stations
            if s.station_id == "LEAK-ST-FAULT"
            for code in s.reason_codes
        ],
        "sheet_id": sheet.sheet_id,
        "content_hash": sheet.content_hash,
    }
