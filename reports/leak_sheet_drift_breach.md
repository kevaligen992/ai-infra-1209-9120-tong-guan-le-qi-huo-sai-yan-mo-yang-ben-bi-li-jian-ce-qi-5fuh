# 气密检漏单（可复查）

| 项目 | 内容 |
|---|---|
| 检漏单号 | `LS-BATCH-DRIFT-BREACH-20261130-5ca0ebcd46` |
| 送检批次键 | `BATCH-DRIFT-BREACH-20261130` |
| 实验编号 | `EXP_MONEL_MICRON_FIT` |
| 监测基准时刻(UTC) | 2026-12-01T00:00:00Z |
| 签发时刻(UTC) | 2026-12-09T01:52:15Z |
| 内容哈希 | `5ca0ebcd46f7e6f8` |
| 策略指纹 | `fc2408948e1f8449` |
| 总结论 | **PERSISTENT_RISE_BREACH** 持续回升越过护栏（建议熔断回切） |
| 告警标记 | 是 |
| 样本汇总 | 收到 30 / 有效 30 / 毛刺剔除 0 / 工位 1 |

## 结论依据码

- `PERSISTENT_LEAK_RISE_DETECTED`：多指标联合确认持续回升，未按毛刺抹除
- `NEAR_ZERO_BASELINE_PERSISTENT_RISE`：贴零基线（零返工批）上的持续回升
- `PERSISTENT_LEAK_RISE_BREACH`：持续回升达到熔断门限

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

## 工位 `LEAK-ST-DRIFT-BREACH` — OK

| 实验臂 | 状态 | 收到 | 有效 | 基线中位数(kPa/min) | 稳健尺度 | 毛刺数 | 持续回升点数 | 漂移判定 |
|---|---|---:|---:|---:|---:|---:|---:|---|
| `drift_breach_grind` | OK | 30 | 30 | 0.02 | 0.01 | 0 | 10 | **已确认（越限）** |

## 持续回升（漂移）证据

| 工位/臂 | 早段基线 | 近段中位数 | 回升幅度 | 斜率(kPa/min/天) | 尾部连续抬升 | 近段点数 | 越限 |
|---|---:|---:|---:|---:|---:|---:|---|
| `LEAK-ST-DRIFT-BREACH/drift_breach_grind` | 0.018 | 0.51 | 0.447 | 0.020986 | 10 | 8 | 是 |

## 逐记录复查

| 记录ID | 工位 | 臂 | 时刻(UTC) | 漏率 | 处置 | 原因码 | 稳健z |
|---|---|---|---|---:|---|---|---:|
| `PB-001` | `LEAK-ST-DRIFT-BREACH` | `drift_breach_grind` | 2026-11-01T09:00:00Z | 0.012 | 正常纳入基线 | `LEAK_RECORD_ACCEPTED` | 0.8 |
| `PB-002` | `LEAK-ST-DRIFT-BREACH` | `drift_breach_grind` | 2026-11-02T09:00:00Z | 0.018 | 正常纳入基线 | `LEAK_RECORD_ACCEPTED` | 0.2 |
| `PB-003` | `LEAK-ST-DRIFT-BREACH` | `drift_breach_grind` | 2026-11-03T09:00:00Z | 0.015 | 正常纳入基线 | `LEAK_RECORD_ACCEPTED` | 0.5 |
| `PB-004` | `LEAK-ST-DRIFT-BREACH` | `drift_breach_grind` | 2026-11-04T09:00:00Z | 0.022 | 正常纳入基线 | `LEAK_RECORD_ACCEPTED` | 0.2 |
| `PB-005` | `LEAK-ST-DRIFT-BREACH` | `drift_breach_grind` | 2026-11-05T09:00:00Z | 0.01 | 正常纳入基线 | `LEAK_RECORD_ACCEPTED` | 1 |
| `PB-006` | `LEAK-ST-DRIFT-BREACH` | `drift_breach_grind` | 2026-11-06T09:00:00Z | 0.02 | 正常纳入基线 | `LEAK_RECORD_ACCEPTED` | 0 |
| `PB-007` | `LEAK-ST-DRIFT-BREACH` | `drift_breach_grind` | 2026-11-07T09:00:00Z | 0.016 | 正常纳入基线 | `LEAK_RECORD_ACCEPTED` | 0.4 |
| `PB-008` | `LEAK-ST-DRIFT-BREACH` | `drift_breach_grind` | 2026-11-08T09:00:00Z | 0.024 | 正常纳入基线 | `LEAK_RECORD_ACCEPTED` | 0.4 |
| `PB-009` | `LEAK-ST-DRIFT-BREACH` | `drift_breach_grind` | 2026-11-09T09:00:00Z | 0.014 | 正常纳入基线 | `LEAK_RECORD_ACCEPTED` | 0.6 |
| `PB-010` | `LEAK-ST-DRIFT-BREACH` | `drift_breach_grind` | 2026-11-10T09:00:00Z | 0.019 | 正常纳入基线 | `LEAK_RECORD_ACCEPTED` | 0.1 |
| `PB-011` | `LEAK-ST-DRIFT-BREACH` | `drift_breach_grind` | 2026-11-11T09:00:00Z | 0.017 | 正常纳入基线 | `LEAK_RECORD_ACCEPTED` | 0.3 |
| `PB-012` | `LEAK-ST-DRIFT-BREACH` | `drift_breach_grind` | 2026-11-12T09:00:00Z | 0.021 | 正常纳入基线 | `LEAK_RECORD_ACCEPTED` | 0.1 |
| `PB-013` | `LEAK-ST-DRIFT-BREACH` | `drift_breach_grind` | 2026-11-13T09:00:00Z | 0.013 | 正常纳入基线 | `LEAK_RECORD_ACCEPTED` | 0.7 |
| `PB-014` | `LEAK-ST-DRIFT-BREACH` | `drift_breach_grind` | 2026-11-14T09:00:00Z | 0.022 | 正常纳入基线 | `LEAK_RECORD_ACCEPTED` | 0.2 |
| `PB-015` | `LEAK-ST-DRIFT-BREACH` | `drift_breach_grind` | 2026-11-15T09:00:00Z | 0.018 | 正常纳入基线 | `LEAK_RECORD_ACCEPTED` | 0.2 |
| `PB-016` | `LEAK-ST-DRIFT-BREACH` | `drift_breach_grind` | 2026-11-16T09:00:00Z | 0.015 | 正常纳入基线 | `LEAK_RECORD_ACCEPTED` | 0.5 |
| `PB-017` | `LEAK-ST-DRIFT-BREACH` | `drift_breach_grind` | 2026-11-17T09:00:00Z | 0.02 | 正常纳入基线 | `LEAK_RECORD_ACCEPTED` | 0 |
| `PB-018` | `LEAK-ST-DRIFT-BREACH` | `drift_breach_grind` | 2026-11-18T09:00:00Z | 0.016 | 正常纳入基线 | `LEAK_RECORD_ACCEPTED` | 0.4 |
| `PB-019` | `LEAK-ST-DRIFT-BREACH` | `drift_breach_grind` | 2026-11-19T09:00:00Z | 0.012 | 正常纳入基线 | `LEAK_RECORD_ACCEPTED` | 0.8 |
| `PB-020` | `LEAK-ST-DRIFT-BREACH` | `drift_breach_grind` | 2026-11-20T09:00:00Z | 0.019 | 正常纳入基线 | `LEAK_RECORD_ACCEPTED` | 0.1 |
| `PB-RISE-01` | `LEAK-ST-DRIFT-BREACH` | `drift_breach_grind` | 2026-11-21T09:00:00Z | 0.24 | 持续回升证据（保留） | `PERSISTENT_LEAK_RISE_DETECTED` | 22 |
| `PB-RISE-02` | `LEAK-ST-DRIFT-BREACH` | `drift_breach_grind` | 2026-11-22T09:00:00Z | 0.29 | 持续回升证据（保留） | `PERSISTENT_LEAK_RISE_DETECTED` | 27 |
| `PB-RISE-03` | `LEAK-ST-DRIFT-BREACH` | `drift_breach_grind` | 2026-11-23T09:00:00Z | 0.34 | 持续回升证据（保留） | `PERSISTENT_LEAK_RISE_DETECTED` | 32 |
| `PB-RISE-04` | `LEAK-ST-DRIFT-BREACH` | `drift_breach_grind` | 2026-11-24T09:00:00Z | 0.39 | 持续回升证据（保留） | `PERSISTENT_LEAK_RISE_DETECTED` | 37 |
| `PB-RISE-05` | `LEAK-ST-DRIFT-BREACH` | `drift_breach_grind` | 2026-11-25T09:00:00Z | 0.44 | 持续回升证据（保留） | `PERSISTENT_LEAK_RISE_DETECTED` | 42 |
| `PB-RISE-06` | `LEAK-ST-DRIFT-BREACH` | `drift_breach_grind` | 2026-11-26T09:00:00Z | 0.49 | 持续回升证据（保留） | `PERSISTENT_LEAK_RISE_DETECTED` | 47 |
| `PB-RISE-07` | `LEAK-ST-DRIFT-BREACH` | `drift_breach_grind` | 2026-11-27T09:00:00Z | 0.53 | 持续回升证据（保留） | `PERSISTENT_LEAK_RISE_DETECTED` | 51 |
| `PB-RISE-08` | `LEAK-ST-DRIFT-BREACH` | `drift_breach_grind` | 2026-11-28T09:00:00Z | 0.57 | 持续回升证据（保留） | `PERSISTENT_LEAK_RISE_DETECTED` | 55 |
| `PB-RISE-09` | `LEAK-ST-DRIFT-BREACH` | `drift_breach_grind` | 2026-11-29T09:00:00Z | 0.6 | 持续回升证据（保留） | `PERSISTENT_LEAK_RISE_DETECTED` | 58 |
| `PB-RISE-10` | `LEAK-ST-DRIFT-BREACH` | `drift_breach_grind` | 2026-11-30T09:00:00Z | 0.63 | 持续回升证据（保留） | `PERSISTENT_LEAK_RISE_DETECTED` | 61 |

---
本单经由现有气密监测与熔断入口（`evaluate_airseal_and_breaker` / `breaker-check` / `/api/v1/brass/breaker/evaluate`）生成，批次内容哈希与台账哈希链可核验；同一批次重试只回读本单，不新增样本、不改写结论。
