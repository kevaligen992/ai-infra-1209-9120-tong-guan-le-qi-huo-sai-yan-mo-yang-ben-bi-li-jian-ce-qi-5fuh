"""把检漏单渲染为人工可复查的 Markdown 单据（纯标准库字符串拼装）。"""

from __future__ import annotations

from typing import Any, Mapping

VERDICT_LABELS = {
    "STABLE": "稳定（未发现毛刺或持续回升）",
    "SPIKE_SUPPRESSED": "已抑制单点毛刺（基线未被拖偏，未触发误停）",
    "PERSISTENT_RISE_WATCH": "发现零返工后的持续轻微回升（预警，需复核）",
    "PERSISTENT_RISE_BREACH": "持续回升越过护栏（建议熔断回切）",
    "COMPLETED_WITH_STATION_FAULT": "部分工位故障隔离（其余工位结论有效）",
    "ALL_STATIONS_FAULT": "全部工位数据故障，本单无有效结论",
}

DISPOSITION_LABELS = {
    "NORMAL": "正常纳入基线",
    "SPIKE_EXCLUDED": "单点毛刺剔除",
    "PERSISTENT_RISE": "持续回升证据（保留）",
    "INVALID_NON_FINITE": "非法读数",
}

REASON_LABELS = {
    "LEAK_SINGLE_POINT_SPIKE_SUPPRESSED": "孤立单点毛刺，已按稳健 Hampel 规则剔除",
    "LEAK_GLITCH_RUN_SUPPRESSED": "极短毛刺游程且两侧回归正常，整段剔除",
    "PERSISTENT_LEAK_RISE_DETECTED": "多指标联合确认持续回升，未按毛刺抹除",
    "PERSISTENT_LEAK_RISE_BREACH": "持续回升达到熔断门限",
    "NEAR_ZERO_BASELINE_PERSISTENT_RISE": "贴零基线（零返工批）上的持续回升",
    "STATION_PROCESSING_FAULT": "工位分析异常，已隔离，不影响其他工位",
    "STATION_NO_VALID_DATA": "工位无有效读数（传感器/采集故障）",
    "DRIFT_INSUFFICIENT_HISTORY": "历史跨度/样本不足，漂移暂不判定",
    "LEAK_NON_FINITE_VALUE": "读数为 NaN/Inf/不可解析",
    "LEAK_RECORD_ACCEPTED": "记录正常接受",
}


def _as_dict(sheet: Mapping[str, Any] | Any) -> dict[str, Any]:
    if isinstance(sheet, Mapping):
        return dict(sheet)
    to_dict = getattr(sheet, "to_dict", None)
    if callable(to_dict):
        return dict(to_dict())
    raise TypeError("unsupported sheet payload")


def _fmt(value: Any, digits: int = 4) -> str:
    if isinstance(value, float):
        if value != value:
            return "NaN"
        return f"{value:.{digits}f}".rstrip("0").rstrip(".")
    return str(value)


def render_sheet_markdown(sheet: Mapping[str, Any] | Any, *, max_record_rows: int = 300) -> str:
    data = _as_dict(sheet)
    lines: list[str] = []
    lines.append("# 气密检漏单（可复查）")
    lines.append("")
    lines.append("| 项目 | 内容 |")
    lines.append("|---|---|")
    lines.append(f"| 检漏单号 | `{data.get('sheet_id', '')}` |")
    lines.append(f"| 送检批次键 | `{data.get('batch_key', '')}` |")
    lines.append(f"| 实验编号 | `{data.get('exp_id', '')}` |")
    lines.append(f"| 监测基准时刻(UTC) | {data.get('reference_utc', '')} |")
    lines.append(f"| 签发时刻(UTC) | {data.get('issued_utc', '')} |")
    lines.append(f"| 内容哈希 | `{data.get('content_hash', '')}` |")
    lines.append(f"| 策略指纹 | `{data.get('policy_fingerprint', '')}` |")
    verdict = str(data.get("verdict", ""))
    lines.append(f"| 总结论 | **{verdict}** {VERDICT_LABELS.get(verdict, '')} |")
    lines.append(f"| 告警标记 | {'是' if data.get('alert') else '否'} |")
    lines.append(
        f"| 样本汇总 | 收到 {data.get('received_count', 0)} / 有效 {data.get('valid_count', 0)} "
        f"/ 毛刺剔除 {data.get('spike_count', 0)} / 工位 {data.get('station_count', 0)} |"
    )
    lines.append("")

    codes = data.get("reason_codes", []) or []
    if codes:
        lines.append("## 结论依据码")
        lines.append("")
        for code in codes:
            lines.append(f"- `{code}`：{REASON_LABELS.get(str(code), '')}")
        lines.append("")

    policy = data.get("policy", {}) or {}
    if policy:
        lines.append("## 判定阈值（策略快照）")
        lines.append("")
        lines.append("| 参数 | 值 |")
        lines.append("|---|---|")
        for key, value in policy.items():
            lines.append(f"| `{key}` | {_fmt(value, 6) if isinstance(value, float) else value} |")
        lines.append("")

    spike_rows: list[dict[str, Any]] = []
    drift_blocks: list[dict[str, Any]] = []
    record_rows: list[dict[str, Any]] = []
    fault_stations = set(data.get("fault_station_ids", []) or [])

    for station in data.get("stations", []) or []:
        st = station if isinstance(station, Mapping) else _as_dict(station)
        lines.append(f"## 工位 `{st.get('station_id', '')}` — {st.get('status', '')}")
        if st.get("fault_code"):
            lines.append("")
            lines.append(f"> 工位故障已隔离：`{st.get('fault_code')}`；本工位结论不影响其他工位。")
        lines.append("")
        lines.append("| 实验臂 | 状态 | 收到 | 有效 | 基线中位数(kPa/min) | 稳健尺度 | 毛刺数 | 持续回升点数 | 漂移判定 |")
        lines.append("|---|---|---:|---:|---:|---:|---:|---:|---|")
        for channel in st.get("channels", []) or []:
            ch = channel if isinstance(channel, Mapping) else _as_dict(channel)
            drift = ch.get("drift", {}) or {}
            drift_text = "未确认"
            if drift.get("detected"):
                drift_text = "**已确认" + ("（越限）**" if drift.get("breach") else "（预警）**")
            lines.append(
                f"| `{ch.get('arm_id', '')}` | {ch.get('status', '')} | {ch.get('received_count', 0)} "
                f"| {ch.get('valid_count', 0)} | {_fmt(ch.get('baseline_median_kpa_min', 0))} "
                f"| {_fmt(ch.get('robust_scale_kpa_min', 0))} | {ch.get('spike_count', 0)} "
                f"| {ch.get('persistent_rise_count', 0)} | {drift_text} |"
            )
            for rec in ch.get("records", []) or []:
                rec_d = rec if isinstance(rec, Mapping) else _as_dict(rec)
                record_rows.append({"station": st.get("station_id"), **rec_d})
                if rec_d.get("disposition") == "SPIKE_EXCLUDED":
                    spike_rows.append({"station": st.get("station_id"), **rec_d})
            if drift.get("detected"):
                drift_blocks.append(
                    {
                        "station": st.get("station_id"),
                        "arm": ch.get("arm_id"),
                        **drift,
                    }
                )
        lines.append("")

    if drift_blocks:
        lines.append("## 持续回升（漂移）证据")
        lines.append("")
        lines.append(
            "| 工位/臂 | 早段基线 | 近段中位数 | 回升幅度 | 斜率(kPa/min/天) | 尾部连续抬升 | 近段点数 | 越限 |"
        )
        lines.append("|---|---:|---:|---:|---:|---:|---:|---|")
        for d in drift_blocks:
            lines.append(
                f"| `{d['station']}/{d['arm']}` | {_fmt(d.get('early_baseline_median', 0))} "
                f"| {_fmt(d.get('recent_median', 0))} | {_fmt(d.get('rise_delta', 0))} "
                f"| {_fmt(d.get('slope_kpa_min_per_day', 0), 6)} "
                f"| {d.get('tail_elevated_count', 0)} | {d.get('recent_point_count', 0)} "
                f"| {'是' if d.get('breach') else '否'} |"
            )
        lines.append("")

    if spike_rows:
        lines.append("## 被剔除的单点毛刺明细（不进入基线与漏率均值）")
        lines.append("")
        lines.append("| 记录ID | 工位 | 臂 | 时刻(UTC) | 原始漏率 | 稳健z | 处置依据 |")
        lines.append("|---|---|---|---|---:|---:|---|")
        for rec in spike_rows:
            lines.append(
                f"| `{rec.get('obs_id', '')}` | `{rec.get('station', '')}` | `{rec.get('arm_id', '')}` "
                f"| {rec.get('recorded_utc', '')} | {_fmt(rec.get('value_kpa_min', 0))} "
                f"| {_fmt(rec.get('robust_z', 0), 2)} | `{rec.get('reason_code', '')}` |"
            )
        lines.append("")

    lines.append("## 逐记录复查")
    lines.append("")
    if len(record_rows) <= max_record_rows:
        lines.append("| 记录ID | 工位 | 臂 | 时刻(UTC) | 漏率 | 处置 | 原因码 | 稳健z |")
        lines.append("|---|---|---|---|---:|---|---|---:|")
        for rec in record_rows:
            disp = str(rec.get("disposition", ""))
            label = DISPOSITION_LABELS.get(disp, disp)
            lines.append(
                f"| `{rec.get('obs_id', '')}` | `{rec.get('station', '')}` | `{rec.get('arm_id', '')}` "
                f"| {rec.get('recorded_utc', '')} | {_fmt(rec.get('value_kpa_min', 0))} "
                f"| {label} | `{rec.get('reason_code', '')}` | {_fmt(rec.get('robust_z', 0), 2)} |"
            )
    else:
        lines.append(
            f"逐记录判定共 {len(record_rows)} 条，超过 Markdown 行上限 {max_record_rows}；"
            "完整带证据的逐记录复查数据见同批 JSON 检漏单 `stations[].channels[].records`。"
        )
    lines.append("")
    lines.append("---")
    lines.append(
        "本单经由现有气密监测与熔断入口（`evaluate_airseal_and_breaker` / "
        "`breaker-check` / `/api/v1/brass/breaker/evaluate`）生成，"
        "批次内容哈希与台账哈希链可核验；同一批次重试只回读本单，不新增样本、不改写结论。"
    )
    lines.append("")
    return "\n".join(lines)
