# 气密检漏单（可复查）

| 项目 | 内容 |
|---|---|
| 检漏单号 | `LS-BATCH-PRECISION-DRIFT-20261130-fc4b745af0` |
| 送检批次键 | `BATCH-PRECISION-DRIFT-20261130` |
| 实验编号 | `EXP_MONEL_MICRON_FIT` |
| 监测基准时刻(UTC) | 2026-12-01T00:00:00Z |
| 签发时刻(UTC) | 2026-12-09T01:52:15Z |
| 内容哈希 | `fc4b745af026df27` |
| 策略指纹 | `fc2408948e1f8449` |
| 总结论 | **PERSISTENT_RISE_WATCH** 发现零返工后的持续轻微回升（预警，需复核） |
| 告警标记 | 是 |
| 样本汇总 | 收到 30 / 有效 30 / 毛刺剔除 0 / 工位 1 |

## 结论依据码

- `PERSISTENT_LEAK_RISE_DETECTED`：多指标联合确认持续回升，未按毛刺抹除
- `NEAR_ZERO_BASELINE_PERSISTENT_RISE`：贴零基线（零返工批）上的持续回升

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

## 工位 `LEAK-ST-PRECISION-TEMP` — OK

| 实验臂 | 状态 | 收到 | 有效 | 基线中位数(kPa/min) | 稳健尺度 | 毛刺数 | 持续回升点数 | 漂移判定 |
|---|---|---:|---:|---:|---:|---:|---:|---|
| `constant_temp_grind` | OK | 30 | 30 | 0.02 | 0.01 | 0 | 9 | **已确认（预警）** |

## 持续回升（漂移）证据

| 工位/臂 | 早段基线 | 近段中位数 | 回升幅度 | 斜率(kPa/min/天) | 尾部连续抬升 | 近段点数 | 越限 |
|---|---:|---:|---:|---:|---:|---:|---|
| `LEAK-ST-PRECISION-TEMP/constant_temp_grind` | 0.018 | 0.1185 | 0.087 | 0.004487 | 10 | 8 | 否 |

## 逐记录复查

| 记录ID | 工位 | 臂 | 时刻(UTC) | 漏率 | 处置 | 原因码 | 稳健z |
|---|---|---|---|---:|---|---|---:|
| `PG-001` | `LEAK-ST-PRECISION-TEMP` | `constant_temp_grind` | 2026-11-01T08:00:00Z | 0.012 | 正常纳入基线 | `LEAK_RECORD_ACCEPTED` | 0.8 |
| `PG-002` | `LEAK-ST-PRECISION-TEMP` | `constant_temp_grind` | 2026-11-02T08:00:00Z | 0.018 | 正常纳入基线 | `LEAK_RECORD_ACCEPTED` | 0.2 |
| `PG-003` | `LEAK-ST-PRECISION-TEMP` | `constant_temp_grind` | 2026-11-03T08:00:00Z | 0.015 | 正常纳入基线 | `LEAK_RECORD_ACCEPTED` | 0.5 |
| `PG-004` | `LEAK-ST-PRECISION-TEMP` | `constant_temp_grind` | 2026-11-04T08:00:00Z | 0.022 | 正常纳入基线 | `LEAK_RECORD_ACCEPTED` | 0.2 |
| `PG-005` | `LEAK-ST-PRECISION-TEMP` | `constant_temp_grind` | 2026-11-05T08:00:00Z | 0.01 | 正常纳入基线 | `LEAK_RECORD_ACCEPTED` | 1 |
| `PG-006` | `LEAK-ST-PRECISION-TEMP` | `constant_temp_grind` | 2026-11-06T08:00:00Z | 0.02 | 正常纳入基线 | `LEAK_RECORD_ACCEPTED` | 0 |
| `PG-007` | `LEAK-ST-PRECISION-TEMP` | `constant_temp_grind` | 2026-11-07T08:00:00Z | 0.016 | 正常纳入基线 | `LEAK_RECORD_ACCEPTED` | 0.4 |
| `PG-008` | `LEAK-ST-PRECISION-TEMP` | `constant_temp_grind` | 2026-11-08T08:00:00Z | 0.024 | 正常纳入基线 | `LEAK_RECORD_ACCEPTED` | 0.4 |
| `PG-009` | `LEAK-ST-PRECISION-TEMP` | `constant_temp_grind` | 2026-11-09T08:00:00Z | 0.014 | 正常纳入基线 | `LEAK_RECORD_ACCEPTED` | 0.6 |
| `PG-010` | `LEAK-ST-PRECISION-TEMP` | `constant_temp_grind` | 2026-11-10T08:00:00Z | 0.019 | 正常纳入基线 | `LEAK_RECORD_ACCEPTED` | 0.1 |
| `PG-011` | `LEAK-ST-PRECISION-TEMP` | `constant_temp_grind` | 2026-11-11T08:00:00Z | 0.017 | 正常纳入基线 | `LEAK_RECORD_ACCEPTED` | 0.3 |
| `PG-012` | `LEAK-ST-PRECISION-TEMP` | `constant_temp_grind` | 2026-11-12T08:00:00Z | 0.021 | 正常纳入基线 | `LEAK_RECORD_ACCEPTED` | 0.1 |
| `PG-013` | `LEAK-ST-PRECISION-TEMP` | `constant_temp_grind` | 2026-11-13T08:00:00Z | 0.013 | 正常纳入基线 | `LEAK_RECORD_ACCEPTED` | 0.7 |
| `PG-014` | `LEAK-ST-PRECISION-TEMP` | `constant_temp_grind` | 2026-11-14T08:00:00Z | 0.022 | 正常纳入基线 | `LEAK_RECORD_ACCEPTED` | 0.2 |
| `PG-015` | `LEAK-ST-PRECISION-TEMP` | `constant_temp_grind` | 2026-11-15T08:00:00Z | 0.018 | 正常纳入基线 | `LEAK_RECORD_ACCEPTED` | 0.2 |
| `PG-016` | `LEAK-ST-PRECISION-TEMP` | `constant_temp_grind` | 2026-11-16T08:00:00Z | 0.015 | 正常纳入基线 | `LEAK_RECORD_ACCEPTED` | 0.5 |
| `PG-017` | `LEAK-ST-PRECISION-TEMP` | `constant_temp_grind` | 2026-11-17T08:00:00Z | 0.02 | 正常纳入基线 | `LEAK_RECORD_ACCEPTED` | 0 |
| `PG-018` | `LEAK-ST-PRECISION-TEMP` | `constant_temp_grind` | 2026-11-18T08:00:00Z | 0.016 | 正常纳入基线 | `LEAK_RECORD_ACCEPTED` | 0.4 |
| `PG-019` | `LEAK-ST-PRECISION-TEMP` | `constant_temp_grind` | 2026-11-19T08:00:00Z | 0.012 | 正常纳入基线 | `LEAK_RECORD_ACCEPTED` | 0.8 |
| `PG-020` | `LEAK-ST-PRECISION-TEMP` | `constant_temp_grind` | 2026-11-20T08:00:00Z | 0.019 | 正常纳入基线 | `LEAK_RECORD_ACCEPTED` | 0.1 |
| `PG-RISE-01` | `LEAK-ST-PRECISION-TEMP` | `constant_temp_grind` | 2026-11-21T08:00:00Z | 0.045 | 正常纳入基线 | `LEAK_RECORD_ACCEPTED` | 2.5 |
| `PG-RISE-02` | `LEAK-ST-PRECISION-TEMP` | `constant_temp_grind` | 2026-11-22T08:00:00Z | 0.058 | 持续回升证据（保留） | `PERSISTENT_LEAK_RISE_DETECTED` | 3.8 |
| `PG-RISE-03` | `LEAK-ST-PRECISION-TEMP` | `constant_temp_grind` | 2026-11-23T08:00:00Z | 0.072 | 持续回升证据（保留） | `PERSISTENT_LEAK_RISE_DETECTED` | 5.2 |
| `PG-RISE-04` | `LEAK-ST-PRECISION-TEMP` | `constant_temp_grind` | 2026-11-24T08:00:00Z | 0.085 | 持续回升证据（保留） | `PERSISTENT_LEAK_RISE_DETECTED` | 6.5 |
| `PG-RISE-05` | `LEAK-ST-PRECISION-TEMP` | `constant_temp_grind` | 2026-11-25T08:00:00Z | 0.098 | 持续回升证据（保留） | `PERSISTENT_LEAK_RISE_DETECTED` | 7.8 |
| `PG-RISE-06` | `LEAK-ST-PRECISION-TEMP` | `constant_temp_grind` | 2026-11-26T08:00:00Z | 0.112 | 持续回升证据（保留） | `PERSISTENT_LEAK_RISE_DETECTED` | 9.2 |
| `PG-RISE-07` | `LEAK-ST-PRECISION-TEMP` | `constant_temp_grind` | 2026-11-27T08:00:00Z | 0.125 | 持续回升证据（保留） | `PERSISTENT_LEAK_RISE_DETECTED` | 10.5 |
| `PG-RISE-08` | `LEAK-ST-PRECISION-TEMP` | `constant_temp_grind` | 2026-11-28T08:00:00Z | 0.14 | 持续回升证据（保留） | `PERSISTENT_LEAK_RISE_DETECTED` | 12 |
| `PG-RISE-09` | `LEAK-ST-PRECISION-TEMP` | `constant_temp_grind` | 2026-11-29T08:00:00Z | 0.155 | 持续回升证据（保留） | `PERSISTENT_LEAK_RISE_DETECTED` | 13.5 |
| `PG-RISE-10` | `LEAK-ST-PRECISION-TEMP` | `constant_temp_grind` | 2026-11-30T08:00:00Z | 0.172 | 持续回升证据（保留） | `PERSISTENT_LEAK_RISE_DETECTED` | 15.2 |

---
本单经由现有气密监测与熔断入口（`evaluate_airseal_and_breaker` / `breaker-check` / `/api/v1/brass/breaker/evaluate`）生成，批次内容哈希与台账哈希链可核验；同一批次重试只回读本单，不新增样本、不改写结论。
