> 本地环境准备见 [RUNNING.md](RUNNING.md)。当前执行环境不提供 Docker，不要先尝试 `docker compose`。

# 铜管乐器活塞研磨技师推荐正交分流与气密返工熔断引擎 (`brass_horn_ab`)

基于 Python 3.11 纯标准库构建的纯后端 A/B 实验分流与气密返工熔断引擎，面向管乐维修工坊派单员处理铜管乐器（小号、圆号、上低音号、大号、短号等）活塞研磨技师推荐请求，完成确定性盐值正交分流、互斥域优先级仲裁、气密检验 SRM 与 Welford 方差监控、30 日气密返工率自动熔断回切与防篡改哈希链台账记录。

## 核心特性

- **零第三方依赖**：仅依赖 Python 3.11 标准库（`hashlib`、`sqlite3`、`http.server`、`decimal`、`math`、`dataclasses`、`unittest`），`requirements.txt` 与 `pyproject.toml` 均不声明外部运行时包。
- **确定性正交分流与半开时间窗校验**：基于 SHA-256 加盐槽位（`0..9999`）与 UTC 半开区间 `[exp_start_utc, exp_end_utc)` 执行分流，自动识别时间与槽位重叠冲突并降级至对照组。
- **互斥域顺序无关优先级仲裁**：对蒙乃尔合金（Monel）、不锈钢（Stainless Steel）等活塞层执行规范排序优先级裁决，输出冲突审计记录，按 `config_hash` 缓存。
- **SRM 监控与 Welford 稳健统计**：卡方检验（Pearson Chi-square）检测流量分配偏斜；Welford 单趟方差归约免疫 `100000 Pa` 高偏移抵消与零方差常数批除零。
- **30 日气密返工率护栏自动熔断**：采用 Wilson 置信区间与最小样本门限监控 30 日气密返工率与平均漏气率，超标时自动在 SQLite WAL 乐观锁注册表中切换为 `TRIPPED` 状态并回切对照组，同时向仲裁矩阵、熔断器与审计台账广播 `config_hash` 缓存失效。
- **可复查气密检漏单与稳健基线 (`leak_inspection`)**：在既有检漏/熔断入口内签发逐记录可复查的检漏单——中位数 + MAD 稳健基线与邻域上下文确认把气枪吹屑的**单点毛刺**剔除在基线与漏率均值之外（不拖偏基线、不误停）；游程/尾部持久段 + 回升幅度 + OLS 斜率联合确认零返工贴零基线上的**持续回升**（预警或经同一熔断入口越限回切），绝不把持续回升抹成毛刺。按工位独立分组实现**故障工位隔离**；检漏单按批次键 + 内容哈希在 SQLite 中不可变签发，**同一批数据重试送检只回读原单**（零新增样本、不改写已签发结论、台账凭证幂等）。十万件回放提供 `bench`（尾时延/峰值内存判据）与 `fault-replay`（工位隔离演练）命令，事件摘要 O(n) 化后尾时延降低约四成以上、紧凑回放峰值内存约为旧批量实现的 45%。
- **平移 LogSumExp/Softmax 校准、CUPED 增益评估与 Helmholtz 自由能 OOD 拒识**：`±500` 极端 Logits 相对 50 位 `Decimal` 基线误差 `< 1e-6`；基于 Helmholtz 自由能与标准化特征距离拦截分布外乐器/磨损样本；空对照组或全负样本下安全输出评估状态码。

## 目录结构

```text
9120/
├── configs/
│   ├── brass_ab_policy.json
│   └── luthier_layers_seed.json
├── docs/
│   ├── DESIGN.md
│   └── SPEC.md
├── sample_data/
│   ├── piston_assign_requests.json
│   ├── airseal_dirty_breaker.json
│   ├── leak_sheet_scenarios.json   # 四组检漏场景的组合测试夹具
│   ├── leak_sheet/                 # 可直接经 leak-sheet/breaker-check 送检的独立载荷
│   │   ├── airgun_spike.json
│   │   ├── zero_rework_drift.json
│   │   ├── drift_breach.json
│   │   └── station_fault_isolation.json
│   └── horn_ab_eval.json
├── reports/                        # 已生成的示例检漏单（JSON+Markdown）与 bench/fault-replay 证据
├── src/brass_horn_ab/
│   ├── brass_wal_vault.py
│   ├── pipeline.py
│   ├── cli.py
│   ├── server.py
│   ├── brass_req_router/
│   ├── piston_ortho_matrix/
│   ├── airseal_srm_monitor/
│   ├── lapping_cap_breaker/
│   ├── leak_inspection/          # 可复查检漏单：稳健基线、毛刺/持续回升分离、幂等签发、10 万件回放
│   ├── horn_uplift_eval/
│   ├── brass_exp_registry/
│   ├── piston_ab_ledger/
│   └── horn_oos_probe/
└── tests/
```

## 快速运行

### 运行测试套件

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -p "test_*.py" -v
```

### 运行 CLI 演示

```bash
# 正常派单与 CUPED 增益评估演示
PYTHONPATH=src python3 -m brass_horn_ab.cli demo

# 脏数据退化场景演示（时间窗重叠、SRM 偏斜、1e5 Pa 偏移、气密返工自动熔断、OOD 拒识、空样本组保护）
PYTHONPATH=src python3 -m brass_horn_ab.cli degraded
```

### 可复查检漏单（毛刺抑制 / 持续回升 / 幂等重试 / 回放压测）

四组验收场景（气枪单点毛刺、零返工贴零基线持续回升、回升越限熔断、单工位故障隔离）以可直接
送检的独立载荷放在 `sample_data/leak_sheet/{airgun_spike,zero_rework_drift,drift_breach,station_fault_isolation}.json`
（同内容的组合夹具 `sample_data/leak_sheet_scenarios.json` 供测试批量读取），载荷形状与
`breaker-check` 完全同构（`exp_id` / `reference_utc` / `airseal_observations` / 可选 `batch_id`）。

```bash
# 直接签发检漏单：stdout 即检漏单 JSON，同时导出 JSON 与中文 Markdown 复查单
PYTHONPATH=src python3 -m brass_horn_ab.cli --db-path /tmp/leak.sqlite leak-sheet \
  --input sample_data/leak_sheet/airgun_spike.json \
  --out /tmp/leak_sheet.json --markdown /tmp/leak_sheet.md

# 沿用既有熔断入口：返回 monitor + 稳健化 breaker + leak_sheet，可顺带导出复查单
PYTHONPATH=src python3 -m brass_horn_ab.cli --db-path /tmp/leak.sqlite breaker-check \
  --input sample_data/leak_sheet/airgun_spike.json \
  --sheet-out /tmp/sheet.json --sheet-md /tmp/sheet.md

# 同一 batch_id 重试：返回同一张已签发单（idempotent_replay=true，零新增样本）
PYTHONPATH=src python3 -m brass_horn_ab.cli --db-path /tmp/leak.sqlite sheet-get \
  --batch-key BATCH-AIRGUN-SPIKE-20261130

# 十万件回放：尾时延（旧批量参照 vs 交付紧凑核心 + 摘要热点）与峰值内存判据
PYTHONPATH=src python3 -m brass_horn_ab.cli bench --records 100000 --stations 8 --runs 11

# 多工位回放 + 单故障工位隔离演练
PYTHONPATH=src python3 -m brass_horn_ab.cli fault-replay --records 8000 --stations 4
```

HTTP 侧沿用既有入口：`POST /api/v1/brass/breaker/evaluate`（或 `/api/v1/brass/airseal/monitor`）
的响应新增 `leak_sheet`；按批次复查已签发单：

```bash
curl -s "http://127.0.0.1:8000/api/v1/brass/leak/sheet?batch_id=BATCH-AIRGUN-SPIKE-20261130"
```

仓库 `reports/` 下附有本次环境实际生成的三张示例检漏单（`leak_sheet_*.json/.md`）与
`bench_100k_replay.json`、`fault_replay_isolation.json` 证据。

### 启动 HTTP JSON 服务

```bash
PYTHONPATH=src python3 -m brass_horn_ab.server --host 0.0.0.0 --port 8000
```

Docker Compose 默认将容器内 `8000` 端口映射到宿主机 `22120` 端口：

```bash
docker compose up --build -d
curl -s http://127.0.0.1:22120/healthz
curl -s http://127.0.0.1:22120/routes
```
