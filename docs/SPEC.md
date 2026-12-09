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
