# 气密检漏单（可复查）

| 项目 | 内容 |
|---|---|
| 检漏单号 | `LS-BATCH-AIRGUN-SPIKE-20261130-59d13e7c41` |
| 送检批次键 | `BATCH-AIRGUN-SPIKE-20261130` |
| 实验编号 | `EXP_MONEL_MICRON_FIT` |
| 监测基准时刻(UTC) | 2026-12-01T00:00:00Z |
| 签发时刻(UTC) | 2026-12-09T01:52:15Z |
| 内容哈希 | `59d13e7c4109e1ce` |
| 策略指纹 | `fc2408948e1f8449` |
| 总结论 | **SPIKE_SUPPRESSED** 已抑制单点毛刺（基线未被拖偏，未触发误停） |
| 告警标记 | 否 |
| 样本汇总 | 收到 12 / 有效 12 / 毛刺剔除 1 / 工位 1 |

## 结论依据码

- `LEAK_SINGLE_POINT_SPIKE_SUPPRESSED`：孤立单点毛刺，已按稳健 Hampel 规则剔除

## 判定阈值（策略快照）

| 参数 | 值 |
|---|---|
| `spike_robust_z` | 3.5 |
| `robust_scale_floor_kpa_min` | 0.01 |
| `spike_run_max_len` | 1 |
| `spike_context_points` | 4 |
| `spike_context_z` | 1.5 |
| `persist_min_points` | 4 |
| `drift_recent_days` | 7 |
| `drift_recent_min_points` | 4 |
| `drift_recent_points` | 6 |
| `drift_min_samples` | 8 |
| `drift_min_span_days` | 2 |
| `drift_min_delta_kpa_min` | 0.03 |
| `drift_min_slope_kpa_min_per_day` | 0.001 |
| `drift_min_recent_level_kpa_min` | 0.06 |
| `drift_trip_level_kpa_min` | 0.48 |
| `drift_breach_delta_kpa_min` | 0.2 |

## 工位 `LEAK-ST-AIRGUN` — OK

| 实验臂 | 状态 | 收到 | 有效 | 基线中位数(kPa/min) | 稳健尺度 | 毛刺数 | 持续回升点数 | 漂移判定 |
|---|---|---:|---:|---:|---:|---:|---:|---|
| `treat_diamond_slurry` | OK | 12 | 12 | 0.2 | 0.0148 | 1 | 0 | 未确认 |

## 被剔除的单点毛刺明细（不进入基线与漏率均值）

| 记录ID | 工位 | 臂 | 时刻(UTC) | 原始漏率 | 稳健z | 处置依据 |
|---|---|---|---|---:|---:|---|
| `ASG-SPIKE-001` | `LEAK-ST-AIRGUN` | `treat_diamond_slurry` | 2026-11-20T10:00:00Z | 4 | 255.97 | `LEAK_SINGLE_POINT_SPIKE_SUPPRESSED` |

## 逐记录复查

| 记录ID | 工位 | 臂 | 时刻(UTC) | 漏率 | 处置 | 原因码 | 稳健z |
|---|---|---|---|---:|---|---|---:|
| `ASG-001` | `LEAK-ST-AIRGUN` | `treat_diamond_slurry` | 2026-11-02T10:00:00Z | 0.19 | 正常纳入基线 | `LEAK_RECORD_ACCEPTED` | 1.01 |
| `ASG-002` | `LEAK-ST-AIRGUN` | `treat_diamond_slurry` | 2026-11-04T10:00:00Z | 0.21 | 正常纳入基线 | `LEAK_RECORD_ACCEPTED` | 0.34 |
| `ASG-003` | `LEAK-ST-AIRGUN` | `treat_diamond_slurry` | 2026-11-06T10:00:00Z | 0.2 | 正常纳入基线 | `LEAK_RECORD_ACCEPTED` | 0.34 |
| `ASG-004` | `LEAK-ST-AIRGUN` | `treat_diamond_slurry` | 2026-11-08T10:00:00Z | 0.22 | 正常纳入基线 | `LEAK_RECORD_ACCEPTED` | 1.01 |
| `ASG-005` | `LEAK-ST-AIRGUN` | `treat_diamond_slurry` | 2026-11-10T10:00:00Z | 0.18 | 正常纳入基线 | `LEAK_RECORD_ACCEPTED` | 1.69 |
| `ASG-006` | `LEAK-ST-AIRGUN` | `treat_diamond_slurry` | 2026-11-12T10:00:00Z | 0.2 | 正常纳入基线 | `LEAK_RECORD_ACCEPTED` | 0.34 |
| `ASG-007` | `LEAK-ST-AIRGUN` | `treat_diamond_slurry` | 2026-11-14T10:00:00Z | 0.21 | 正常纳入基线 | `LEAK_RECORD_ACCEPTED` | 0.34 |
| `ASG-008` | `LEAK-ST-AIRGUN` | `treat_diamond_slurry` | 2026-11-16T10:00:00Z | 0.19 | 正常纳入基线 | `LEAK_RECORD_ACCEPTED` | 1.01 |
| `ASG-009` | `LEAK-ST-AIRGUN` | `treat_diamond_slurry` | 2026-11-18T10:00:00Z | 0.22 | 正常纳入基线 | `LEAK_RECORD_ACCEPTED` | 1.01 |
| `ASG-SPIKE-001` | `LEAK-ST-AIRGUN` | `treat_diamond_slurry` | 2026-11-20T10:00:00Z | 4 | 单点毛刺剔除 | `LEAK_SINGLE_POINT_SPIKE_SUPPRESSED` | 255.97 |
| `ASG-010` | `LEAK-ST-AIRGUN` | `treat_diamond_slurry` | 2026-11-22T10:00:00Z | 0.2 | 正常纳入基线 | `LEAK_RECORD_ACCEPTED` | 0.34 |
| `ASG-011` | `LEAK-ST-AIRGUN` | `treat_diamond_slurry` | 2026-11-24T10:00:00Z | 0.21 | 正常纳入基线 | `LEAK_RECORD_ACCEPTED` | 0.34 |

---
本单经由现有气密监测与熔断入口（`evaluate_airseal_and_breaker` / `breaker-check` / `/api/v1/brass/breaker/evaluate`）生成，批次内容哈希与台账哈希链可核验；同一批次重试只回读本单，不新增样本、不改写结论。
