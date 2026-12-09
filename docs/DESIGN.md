# 铜管乐器活塞研磨技师推荐正交分流与气密返工熔断引擎设计文档

## 1. 项目定位与核心目标
- **应用领域**：AI/ML - 搜索与推荐（A/B 实验正交分流、离线增益评估与线上质量护栏熔断）
- **工程定位**：基于 Python 3.11 纯标准库与 SQLite WAL 持久化构建的纯后端服务，完成铜管活塞研磨技师推荐请求的正交实验分流、互斥优先级仲裁、气密监测与自动熔断回切凭证签发。
- **目标场景**：管乐维修工坊派单员发起活塞研磨技师推荐请求后，系统按乐器材质与工艺实验层执行确定性分桶并记录防篡改台账；当后续气密压缩漏气率或 30 日返工率异常飙升时，自动触发熔断回切并失效下游缓存。

## 2. 系统模块划分与调用入口
| 子系统模块 | 核心职责 | 对外入口 | 核心实现 | 测试套件 |
|---|---|---|---|---|
| `brass_req_router` | SHA-256 加盐槽位分流、UTC 半开时间窗过滤与重叠冲突隔离 | `POST /api/v1/brass/assign` / `cli.py` | `src/brass_horn_ab/brass_req_router/service.py` | `tests/test_brass_req_router.py` |
| `piston_ortho_matrix` | 正交层与互斥域顺序无关优先级仲裁及 `config_hash` 缓存 | `POST /api/v1/brass/assign` / `BrassLappingABPipeline.assign_technician` | `src/brass_horn_ab/piston_ortho_matrix/service.py` | `tests/test_piston_ortho_matrix.py` |
| `airseal_srm_monitor` | 卡方 SRM 流量偏斜探针与 Welford 气密压缩方差在线监控 | `POST /api/v1/brass/airseal/monitor` / `BrassLappingABPipeline.evaluate_airseal_and_breaker` | `src/brass_horn_ab/airseal_srm_monitor/service.py` | `tests/test_airseal_srm_monitor.py` |
| `leak_inspection` | 可复查检漏单：中位数/MAD 稳健基线、单点毛刺邻域确认剔除、贴零基线持续回升检测、批次幂等签发与工位故障隔离、10 万件回放基准 | `cli.py leak-sheet` / `sheet-get` / `bench` / `fault-replay`、`POST /api/v1/brass/breaker/evaluate`（响应 `leak_sheet`）、`GET /api/v1/brass/leak/sheet` | `src/brass_horn_ab/leak_inspection/` | `tests/test_leak_inspection.py` |
| `lapping_cap_breaker` | 30 日气密返工率 Wilson 护栏监测与自动熔断回切指令签发 | `POST /api/v1/brass/breaker/evaluate` / `cli.py breaker-check` | `src/brass_horn_ab/lapping_cap_breaker/service.py` | `tests/test_lapping_cap_breaker.py` |
| `horn_uplift_eval` | 平移 LogSumExp/Softmax 校准与 CUPED/Welch 试验增益估计 | `POST /api/v1/brass/eval/uplift` / `cli.py eval` | `src/brass_horn_ab/horn_uplift_eval/service.py` | `tests/test_horn_uplift_eval.py` |
| `brass_exp_registry` | SQLite WAL 乐观锁实验发布/熔断/回滚与 `config_hash` 失效广播 | `POST /api/v1/brass/policy/publish` / `POST /api/v1/brass/policy/rollback` | `src/brass_horn_ab/brass_exp_registry/service.py` | `tests/test_brass_exp_registry.py` |
| `piston_ab_ledger` | SHA-256 哈希链分流与熔断凭证台账、篡改核验及原子 JSON 导出 | `POST /api/v1/brass/ledger/export` / `cli.py ledger-verify` | `src/brass_horn_ab/piston_ab_ledger/service.py` | `tests/test_piston_ab_ledger.py` |
| `horn_oos_probe` | Helmholtz 自由能 OOD 分布外拒识与空组安全评估 | `POST /api/v1/brass/assign` / `POST /api/v1/brass/eval/uplift` | `src/brass_horn_ab/horn_oos_probe/service.py` | `tests/test_horn_oos_probe.py` |

## 3. 关键边界条件与防错设计
| 边界场景 | 潜在风险 | 本项目设计策略 | 代码实现 | 验证测试 |
|---|---|---|---|---|
| 同层同槽位实验时间窗重叠或时区混用 | 同一工单在不同请求间落入不同版本试验组，或交界时刻重复/漏判 | 统一归一化至 UTC，按 `[exp_start_utc, exp_end_utc)` 半开区间判定并检测区间重叠，命中冲突即隔离并回切对照组 | `src/brass_horn_ab/brass_req_router/service.py` | `tests/test_brass_req_router.py::TestBrassReqRouter::test_overlap_conflict_detection_and_quarantine` |
| 多条材质互斥规则输入顺序变化 | 蒙乃尔与不锈钢研磨工位冲突时随配置顺序改变仲裁结果 | 按 `(-priority_rank, -spec_weight, layer_id, exp_id)` 规范排序仲裁，保存完整抑制审计条目 | `src/brass_horn_ab/piston_ortho_matrix/service.py` | `tests/test_piston_ortho_matrix.py::TestPistonOrthoMatrix::test_order_invariant_mutex_arbitration` |
| 气压腔高基准偏移（`1e5 Pa`）与常数特征方差 | 朴素平方均值差出现负方差 `NaN`，常数序列归一化除零 | Welford 单趟在线归约维护均值与 `m2`，将保护项 `eps` 置于开方内部 | `src/brass_horn_ab/airseal_srm_monitor/service.py` | `tests/test_airseal_srm_monitor.py::TestAirsealSrmMonitor::test_welford_high_offset_1e5_stability` |
| 气枪吹屑单点毛刺污染三十日基线、零返工贴零基线掩盖轻微回升 | 全局均值/标准差把单点毛刺计入基线并 inflated 尺度，缓变微漏被掩住；或把持续回升整段误判为毛刺 | 中位数+MAD 稳健基线与绝对尺度地板；Hampel 候选叠加邻域上下文确认，孤立点/极短回归游程才剔除并从熔断漏率均值排除；尾部连续抬升+幅度+斜率联合确认持续回升并设尾段保护网；越限沿原熔断入口追加理由回切 | `src/brass_horn_ab/leak_inspection/robust.py`、`service.py`、`pipeline.py` | `tests/test_leak_inspection.py::TestRobustLeakClassification` |
| 同一批数据重试送检导致样本重复、已签发结论被改写 | 重试追加样本/重复签发，基线与台账结论漂移 | 批次键（显式 batch_id 或内容哈希派生）+ `leak_inspection_batches` 不可变单据 + `(batch_key,obs_id)` 样本去重；重试回读原单（`idempotent_replay`、`new_sample_count=0`），台账按 `LEAK_SHEET:<sheet_id>` 幂等 | `src/brass_horn_ab/leak_inspection/service.py`、`piston_ab_ledger/service.py` | `tests/test_leak_inspection.py::TestLeakSheetIdempotentIssuance`、`TestPipelineLeakSheetEntry::test_retry_across_new_pipeline_instance_does_not_rewrite_issue` |
| 十万件回放尾时延/内存压力与单工位故障扩散 | 全量排序+整单 JSON 摘要、逐记录字典多份拷贝；一个工位异常拖垮整批 | 事件摘要改 O(n) 顺序无关累加哈希；紧凑回放不构造逐记录对象；按工位独立 try/except 与数据级 `NO_VALID_DATA` 隔离，故障只登记本工位 | `lapping_cap_breaker/service.py::_events_digest`、`leak_inspection/replay.py`、`leak_inspection/service.py` | `tests/test_leak_inspection.py::TestHundredThousandReplayPerformance`、`TestStationFaultIsolation` |
| 极端高置信或大值 Logits（`±500`）指数溢出 | 直接 `exp(x)` 产生 `OverflowError`、`Inf` 或 `0/0` `NaN` | 先减去局部最大值 `max(x)` 再计算指数和与 Softmax，并与 50 位 `Decimal` 参考值保持 `< 1e-6` 误差 | `src/brass_horn_ab/horn_uplift_eval/service.py` | `tests/test_horn_uplift_eval.py::TestHornUpliftEval::test_extreme_logits_plus_minus_500_match_decimal_oracle` |
| 未知铜管乐器架构或极端磨损噪声样本 | 未校准 Softmax 给出高置信错误放行 | 计算温度缩放概率、Helmholtz 自由能及对角标准化特征距离并实施显式 OOD 拒识回退对照组 | `src/brass_horn_ab/horn_oos_probe/service.py` | `tests/test_horn_oos_probe.py::TestHornOosProbe::test_helmholtz_energy_and_mahalanobis_reject_ood_sample` |
| 空试验组或全零正例评估切片 | 评估指标计算发生 `0/0` 除零异常 | 显式区分空对照组、空实验组、全 OOD 过滤与零正例状态码，保证返回有限安全结果 | `src/brass_horn_ab/horn_oos_probe/service.py` | `tests/test_horn_oos_probe.py::TestHornOosProbe::test_empty_arm_and_all_ood_filtered_safety` |
| 策略换版/熔断并发提交与陈旧缓存复用 | 旧版本写覆盖新版本配置，且下游矩阵与熔断器继续命中陈旧缓存 | SQLite WAL 下 `BEGIN IMMEDIATE` 校验 `expected_version`，提交后同步向三个下游模块广播新 `config_hash` 失效 | `src/brass_horn_ab/brass_exp_registry/service.py` | `tests/test_brass_exp_registry.py::TestBrassExpRegistry::test_trip_circuit_breaker_updates_status_and_broadcasts_invalidation` |
| 不可写数据库路径降级与台账篡改拦截 | 容器只读卷导致服务启动崩溃，或账本篡改后仍被导出 | 路径不可写时自动切换 `:memory:` 保障服务可用；导出前先核验 SHA-256 哈希链，异常即阻断导出 | `src/brass_horn_ab/brass_wal_vault.py` | `tests/test_end_to_end.py::TestEndToEndPipeline::test_unwritable_db_path_falls_back_to_memory` |

## 4. 核心一致性与工程不变式
- **版本单调与失效广播一致性**：`brass_exp_registry` 每次发布、熔断或回滚都会使 `version` 严格递增并生成新 `config_hash`，在同次调度流程内同步清空并更新 `piston_ortho_matrix`、`lapping_cap_breaker` 与 `piston_ab_ledger` 的 `config_hash`。
- **确定性分流与哈希链不可抵赖性**：相同 `work_order_key`、`layer_salt` 与策略版本下，分流槽位与技师指派完全可重放；台账记录通过 `prev_hash -> entry_hash` 串联，任何单条修改或删除都会被 `verify_chain` 检出。

## 5. 当前范围与运行边界
- 本项目为纯 Python 3.11 标准库后端引擎，提供 CLI 与 `ThreadingHTTPServer` JSON API，不包含 Web 前端页面或外网消息队列依赖。
- 实验配置与样本数据通过本地 JSON 文件加载与 SQLite WAL 持久化，暂不对接外部工坊实时 PLC 传感器总线。
