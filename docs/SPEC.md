# 技术规格与数据契约 (`brass_horn_ab`)

## 1. 核心数据契约与精度约定

### 1.1 请求分流与时间窗契约 (`brass_req_router`)
- **槽位哈希空间**：`slot_id = int.from_bytes(sha256(f"{global_salt}|{layer_salt}|{override_salt}|{work_order_key}")[:8], "big") % total_slots`，默认 `total_slots = 10000`（`[0, 10000)`）。
- **UTC 半开时间窗**：所有 ISO-8601 时间戳（含 `Z`、`+08:00` 等偏移）统一转换至 UTC 比较，生效判定严格遵守 `exp_start_utc <= request_utc < exp_end_utc`。
- **重叠冲突隔离**：同一 `layer_id` 下任意两条活跃记录若同时满足时间交集非空且槽位交集 `[max(s1, s2), min(e1, e2))` 非空，或出现 `start >= end` 倒置窗，全部标记入 `quarantined_exp_ids` 并降级至 `control_arm`。

### 1.2 正交互斥仲裁契约 (`piston_ortho_matrix`)
- **作用域匹配**：`alloy_scope` 仅在等于 `"all"`、`*"` 或与 `piston_alloy` 一致时参与本域竞争；不匹配层输出 `ALLOY_SCOPE_INELIGIBLE`。
- **顺序无关仲裁键**：`(-priority_rank, -round(spec_weight, 8), layer_id, exp_id)`。同一 `mutex_domain` 内按此键与规则优先级确定唯一胜出层（`ACTIVE_ORTHOGONAL`），其余层记录 `MUTEX_SUPPRESSED` 与 `ArbitrationAudit`。
- **缓存键与失效**：内存缓存键包含当前 `config_hash`、材质与候选/规则规范摘要；收到 `invalidate_cache(new_config_hash)` 后立即清空旧缓存并切换至新 `config_hash`。

### 1.3 SRM 与 Welford 气密监控契约 (`airseal_srm_monitor`)
- **卡方 SRM 检验**：$\chi^2 = \sum_i \frac{(O_i - E_i)^2}{E_i}$，其中 $E_i = N \cdot \frac{w_i}{\sum_k w_k}$，自由度 $df = K - 1$。使用不完全伽马级数与连分式计算上尾 $p$ 值，当 $p < \alpha$（默认 `0.001`）触发 `SRM_ALERT_SKEW`。
- **Welford 单趟统计**：逐步更新 $\delta = x_n - \mu_{n-1}$、$\mu_n = \mu_{n-1} + \delta / n$、$M_{2,n} = M_{2,n-1} + \delta (x_n - \mu_n)$，方差 $\sigma^2 = \max(0, M_2 / n)$，安全标准差 $\sigma_{\text{safe}} = \sqrt{\sigma^2 + \varepsilon}$（$\varepsilon = 10^{-8}$），免疫 `1e5 Pa` 大偏移抵消与零方差常数批除零。

### 1.4 30 日气密返工熔断契约 (`lapping_cap_breaker`)
- **滚动窗口**：统计 `ref_utc - 30 days <= recorded_utc < ref_utc` 区间内的有效返工与漏气记录。
- **触发门限**：当非对照组分支样本数达到 `min_observations`（默认 `8`）且命中以下任一条件时触发熔断：
  1. `rework_rate > max_rework_rate`（默认 `0.14`）
  2. `rework_rate - control_rework_rate > max_rework_uplift`（默认 `0.06`）
  3. `mean_leak_kpa_min > max_mean_leak_kpa_min`（默认 `0.48`）
- **Wilson 区间**：针对二项返工率输出 95% Wilson 置信区间 `[wilson_lower, wilson_upper]` 供工坊调度复核。

### 1.5 数值稳定校准、CUPED 与 OOD 拒识契约 (`horn_uplift_eval` & `horn_oos_probe`)
- **平移 LogSumExp / Softmax**：对输入向量 $z$ 先缩放 $s_i = z_i / T$ 并减去 $m = \max(s)$，确保在 `±500` 量级下无溢出/下溢，相对 50 位 `Decimal` 参考基线最大绝对误差 `< 1e-6`。
- **CUPED 方差缩减**：基于历史缸套/技师基准分 $X$ 计算混合斜率 $\hat{\theta} = \text{Cov}(Y, X) / \text{Var}(X)$（当 $\text{Var}(X) \le 10^{-12}$ 时 $\hat{\theta} = 0$），构造调整结果 $Y_{\text{cuped}} = Y - \hat{\theta}(X - \bar{X})$ 并输出 Welch 95% 置信区间。
- **Helmholtz 自由能 OOD 拒识**：计算 $E(z) = -T \cdot \text{LogSumExp}(z / T)$ 与标准化特征距离平方 $D^2(x) = \sum_j ((x_j - \mu_j) / \max(\sigma_j, 10^{-6}))^2$，超出自由能阈值、距离阈值或未知乐器结构组合阈值时直接触发 OOD 拒识并安全回退对照组。
- **空实验组安全保护**：当对照组、实验组或正例数为零时，返回 `EMPTY_CONTROL_ARM`、`EMPTY_TREATMENT_ARM`、`ALL_OOD_FILTERED` 或 `ALL_NEGATIVE_ZERO_POSITIVE_SAFE`，不抛出 `ZeroDivisionError`。

### 1.6 乐观锁注册表与防篡改哈希链 (`brass_exp_registry` & `piston_ab_ledger`)
- **乐观锁事务**：`publish_experiment`、`trip_circuit_breaker`、`rollback_experiment` 均在 SQLite WAL `BEGIN IMMEDIATE` 中核对 `expected_version == current_version`，不匹配则抛出 `VersionConflictError`（HTTP `409`）。
- **SHA-256 哈希链**：每条台账记录以规范化 JSON `(seq_no, entry_id, event_kind, config_hash, prev_hash, recorded_utc, payload_json)` 计算 `entry_hash`；导出前强制调用 `verify_chain()`，若链断裂或载荷被篡改则拒绝导出并抛出 `LedgerTamperError`。

### 1.7 可复查气密检漏单契约 (`leak_inspection`)
- **沿用现有入口**：检漏单由既有 `BrassLappingABPipeline.evaluate_airseal_and_breaker`（CLI `breaker-check` / 新增 `leak-sheet`、HTTP `POST /api/v1/brass/breaker/evaluate` 与 `POST /api/v1/brass/airseal/monitor`）在原 SRM/Welford 监测与 30 日熔断之外签发，响应字段为 `leak_sheet`（别名 `leak_inspection_sheet` / `inspection_sheet`）；已签发单可经 `GET /api/v1/brass/leak/sheet?batch_key=...` 或 CLI `sheet-get --batch-key` 复查。
- **批次幂等与不可改写**：批次键优先取显式 `batch_id` / `submission_id` / `idempotency_key` / `batch_key`，缺省时由 `(exp_id, reference_utc, 策略指纹, 规范化样本集合)` 的 SHA-256 派生 `auto:<hash20>`。SQLite 表 `leak_inspection_batches` 以 `batch_key` 为主键保存首次签发的不可变 `sheet_json`（含 `sheet_id`、`content_hash`、结论），`leak_batch_samples` 以 `(batch_key, obs_id)` 去重。同一批数据重试只回读原单：`leak_sheet_submission.idempotent_replay=true`、`new_sample_count=0`、`sheet_id/content_hash/verdict` 与首次完全一致；台账以 `entry_id=f"LEAK_SHEET:{sheet_id}"` 追加 `LEAK_INSPECTION_SHEET_ISSUED` 凭证，重复 `entry_id` 由哈希链台账幂等返回原记录，不新增链节。跨进程用同一 SQLite 库重试同样命中。
- **稳健基线（单点毛刺不拖偏）**：按 `(station_id, arm_id)` 分组并以 `(recorded_utc, obs_id)` 确定性排序；稳健中心为中位数，稳健尺度 `scale = max(1.4826·MAD, robust_scale_floor_kpa_min=0.01)`，单个气枪吹屑超大毛刺对二者几乎无影响。Hampel 候选为 `|x - center| / scale ≥ spike_robust_z (3.5)`；再做游程分解与邻域上下文确认——候选点前后各 `spike_context_points=4` 个邻点的中位数稳健 z `≤ spike_context_z (1.5)` 时，长度 1 的孤立点（或长度 ≤2 且两侧回归基线的短游程）判为 `SPIKE_EXCLUDED`（原因码 `LEAK_SINGLE_POINT_SPIKE_SUPPRESSED` / `LEAK_GLITCH_RUN_SUPPRESSED`），其 `obs_id` 经 `LappingCapBreakerService.evaluate_breaker(spike_event_ids=...)` 从该臂**漏率均值**中剔除（返工计数、Wilson 区间与 `min_observations` 门限仍按全部窗口记录保守统计），因此单次毛刺既拖不偏基线也不能触发 `AIRSEAL_LEAK_SPIKE` 误停。
- **贴零基线持续回升（不被抹成毛刺）**：早段由近 `drift_recent_days=7` 天切分（不足时回退末 `drift_recent_points=6` 点），尾部从末点向前统计连续高于 `early_median + max(0.5·drift_min_delta, 0.5·scale)` 的点数 `tail_elevated_count`，并以该抬升尾段中位数 `tail_median` 度量回升幅度。确认条件：样本数 `≥ drift_min_samples=8`、时间跨度 `≥ drift_min_span_days=2` 天（或 ≥16 点）、尾部连续抬升 `≥ persist_min_points=4`、`tail_delta ≥ drift_min_delta_kpa_min=0.03`，且 OLS 斜率 `≥ drift_min_slope_kpa_min_per_day=0.001` kPa/min/天或 `tail_median ≥ drift_min_recent_level_kpa_min=0.06`；命中输出 `PERSISTENT_LEAK_RISE_DETECTED`，早段中位数贴近零时附加 `NEAR_ZERO_BASELINE_PERSISTENT_RISE`。长度 ≥4 的候选游程或邻域本身抬升的破碎候选段一律判 `PERSISTENT_RISE` 保留；漂移确认后还有尾段保护网，将抬升尾段内残留的毛刺改判为持续回升。`breach` 条件为 `tail_median ≥ drift_trip_level_kpa_min (0.48)` 或 `tail_delta ≥ drift_breach_delta_kpa_min (0.20)`，此时沿同一熔断入口以 `extra_trip_reasons=["PERSISTENT_LEAK_RISE_BREACH:<station>/<arm>:..."]`、`extra_trip_arms=[<arm_id>]` 调用 `evaluate_breaker`，复用既有 `RollbackDirective`、SQLite 乐观锁熔断、`config_hash` 失效广播与 `BREAKER_TRIP_ROLLBACK` 台账链路；未越限为 `PERSISTENT_RISE_WATCH` 预警（不改变 `tripped`，原因码透传到 `breaker.reason_codes`）。
- **故障工位隔离**：每个工位独立分析并在服务层捕获异常；读数为 `NaN/Inf/None/不可解析` 的记录标 `INVALID_NON_FINITE`，整工位无有效读数时状态 `NO_VALID_DATA`（原因码 `STATION_NO_VALID_DATA`），分析异常时状态 `FAULT`（`STATION_PROCESSING_FAULT:<station>:<Error>`）。任一工位故障只登记在该工位与 `fault_station_ids`，其余工位的基线、毛刺与漂移结论照常产出。检漏单总结论优先级：`PERSISTENT_RISE_BREACH` > `PERSISTENT_RISE_WATCH` > `ALL_STATIONS_FAULT` > `COMPLETED_WITH_STATION_FAULT` > `SPIKE_SUPPRESSED` > `STABLE`；`alert` 对预警/越限/工位故障为真。
- **十万件回放性能与内存**：熔断缓存键的事件摘要改为 O(n) 时间、O(1) 辅助空间的顺序无关 128 位累加 SHA-256（替代旧实现的全量事件元组排序 + `json.dumps(sort_keys=True)`），十万事件 p99 尾时延降低约 40%–65%（`cli bench` 实测）。紧凑回放 `LeakInspectionService.replay_compact` 与签发单共用同一判定核心但不构造逐记录处置对象，十万件约 0.5 s；`tracemalloc` 峰值约为旧批量字典/全量 z/整单序列化参照实现的 0.45（峰值内存不增长）。完整可复查检漏单仍含全部逐记录 `dispositions` 与证据，十万件单次入口（含 SQLite 原子落库与样本批量写入）约 2–3 s。
- **可复查产物**：检漏单为自描述 JSON（`schema_version=leak-inspection-sheet-v1`、`sheet_id`、`batch_key`、`content_hash`、`policy` 快照、工位/臂统计、漂移证据、毛刺明细、逐记录处置与 `evidence`），并可用 `render_sheet_markdown` 渲染中文《气密检漏单》；场景夹具 `sample_data/leak_sheet_scenarios.json` 与示例单据 `reports/leak_sheet_*.{json,md}`、`reports/bench_100k_replay.json`、`reports/fault_replay_isolation.json` 供复查。

## 2. 状态码与退化原因码清单
| 代码 | 产生模块 | 含义 |
|---|---|---|
| `ASSIGNED_IN_WINDOW` | `brass_req_router` | 命中半开时间窗与槽位范围并分配实验臂 |
| `OUTSIDE_HALF_OPEN_WINDOW` | `brass_req_router` | 请求 UTC 时刻不在 `[start, end)` 内，回退对照组 |
| `WINDOW_OVERLAP_CONFLICT` | `brass_req_router` | 检测到同层时间/槽位重叠或倒置窗，隔离回退对照组 |
| `BREAKER_TRIPPED_CONTROL` | `brass_req_router` | 实验已被熔断，强制分配至对照组 |
| `SRM_ALERT_SKEW` | `airseal_srm_monitor` | 卡方 $p < \alpha$，存在显著分流样本比例失衡 |
| `REWORK_RATE_BREACH` | `lapping_cap_breaker` | 30 日气密返工率超阈值触发熔断 |
| `OOD_NON_FINITE_FEATURE` | `horn_oos_probe` | 输入特征含 `NaN`/`Inf` 非有限值，拒识并回退对照组 |
| `MAHALANOBIS_NORM_OOD` | `horn_oos_probe` | 活塞间隙/漏气特征偏离参考分布，触发 OOD 拒识 |
| `HELMHOLTZ_FREE_ENERGY_OOD` | `horn_oos_probe` | Logits 自由能高于门限，缺乏证据支持，触发 OOD 拒识 |
| `EMPTY_CONTROL_ARM` | `horn_oos_probe` | 对照组样本为空，安全中止增益计算 |
| `ALL_NEGATIVE_ZERO_POSITIVE_SAFE` | `horn_oos_probe` | 切片全负样本无正例，精确率/召回率/F1 安全置 `0.0` |
| `ENTRY_HASH_TAMPERED` | `piston_ab_ledger` | 台账载荷或元数据与 SHA-256 摘要不符，阻断原子导出 |
| `LEAK_SINGLE_POINT_SPIKE_SUPPRESSED` | `leak_inspection` | 气枪吹屑等孤立单点毛刺经稳健基线+邻域确认后剔除，不进基线/漏率均值 |
| `LEAK_GLITCH_RUN_SUPPRESSED` | `leak_inspection` | 两侧回归基线的极短毛刺游程整段剔除 |
| `PERSISTENT_LEAK_RISE_DETECTED` | `leak_inspection` | 尾部连续抬升+幅度+斜率/水平联合确认的持续回升，保留为漂移证据 |
| `PERSISTENT_LEAK_RISE_BREACH` | `leak_inspection` / `lapping_cap_breaker` | 持续回升达到护栏，沿既有熔断入口追加理由并触发回切 |
| `NEAR_ZERO_BASELINE_PERSISTENT_RISE` | `leak_inspection` | 零返工贴零基线上的持续轻微回升被成功分辨 |
| `STATION_NO_VALID_DATA` / `STATION_PROCESSING_FAULT` | `leak_inspection` | 单工位无有效读数或分析异常，故障隔离不影响其他工位 |
| `LEAK_INSPECTION_SHEET_ISSUED` | `piston_ab_ledger` | 检漏单签发凭证台账事件（按 `LEAK_SHEET:<sheet_id>` 幂等） |
| `LEAK_SHEET_NOT_FOUND` | CLI / HTTP | 按批次键复查已签发检漏单不存在（CLI 退出码 3 / HTTP 404） |
