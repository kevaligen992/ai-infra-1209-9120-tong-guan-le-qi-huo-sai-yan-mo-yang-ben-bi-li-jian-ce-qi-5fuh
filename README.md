> 本地环境准备见 [RUNNING.md](RUNNING.md)。当前执行环境不提供 Docker，不要先尝试 `docker compose`。

# 铜管乐器活塞研磨技师推荐正交分流与气密返工熔断引擎 (`brass_horn_ab`)

基于 Python 3.11 纯标准库构建的纯后端 A/B 实验分流与气密返工熔断引擎，面向管乐维修工坊派单员处理铜管乐器（小号、圆号、上低音号、大号、短号等）活塞研磨技师推荐请求，完成确定性盐值正交分流、互斥域优先级仲裁、气密检验 SRM 与 Welford 方差监控、30 日气密返工率自动熔断回切与防篡改哈希链台账记录。

## 核心特性

- **零第三方依赖**：仅依赖 Python 3.11 标准库（`hashlib`、`sqlite3`、`http.server`、`decimal`、`math`、`dataclasses`、`unittest`），`requirements.txt` 与 `pyproject.toml` 均不声明外部运行时包。
- **确定性正交分流与半开时间窗校验**：基于 SHA-256 加盐槽位（`0..9999`）与 UTC 半开区间 `[exp_start_utc, exp_end_utc)` 执行分流，自动识别时间与槽位重叠冲突并降级至对照组。
- **互斥域顺序无关优先级仲裁**：对蒙乃尔合金（Monel）、不锈钢（Stainless Steel）等活塞层执行规范排序优先级裁决，输出冲突审计记录，按 `config_hash` 缓存。
- **SRM 监控与 Welford 稳健统计**：卡方检验（Pearson Chi-square）检测流量分配偏斜；Welford 单趟方差归约免疫 `100000 Pa` 高偏移抵消与零方差常数批除零。
- **30 日气密返工率护栏自动熔断**：采用 Wilson 置信区间与最小样本门限监控 30 日气密返工率与平均漏气率，超标时自动在 SQLite WAL 乐观锁注册表中切换为 `TRIPPED` 状态并回切对照组，同时向仲裁矩阵、熔断器与审计台账广播 `config_hash` 缓存失效。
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
│   └── horn_ab_eval.json
├── src/brass_horn_ab/
│   ├── brass_wal_vault.py
│   ├── pipeline.py
│   ├── cli.py
│   ├── server.py
│   ├── brass_req_router/
│   ├── piston_ortho_matrix/
│   ├── airseal_srm_monitor/
│   ├── lapping_cap_breaker/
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
