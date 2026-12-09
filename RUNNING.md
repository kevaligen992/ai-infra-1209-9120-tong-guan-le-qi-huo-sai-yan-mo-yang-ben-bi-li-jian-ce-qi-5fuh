# 本地运行

当前项目为 Python 3.11 纯标准库工程（零第三方依赖），当前执行环境不提供 Docker，无需创建 `.venv`，也不要运行 `pip` / `uv install` 或 `docker compose`。

直接运行测试（0 秒启动）：

```sh
PYTHONPATH=src python3 -m unittest discover -s tests -p "test_*.py" -v
```

若当前环境已预装 `pytest`，也可直接运行：

```sh
PYTHONPATH=src python3 -m pytest -q
```

请优先使用仓库自带的 CLI 子命令（如 `demo`/`run`、`bench`、`fuzz`/`fault-replay`）进行终端探测、压测与对抗验证；启动服务时直接沿用 README 里的本地命令，去掉 `docker compose exec -T app`。

## 检漏单专项验证（本次新增）

```sh
# 四组场景载荷位于 sample_data/leak_sheet/，组合夹具为 sample_data/leak_sheet_scenarios.json
PYTHONPATH=src python3 -m brass_horn_ab.cli leak-sheet \
  --input sample_data/leak_sheet/airgun_spike.json \
  --out /tmp/sheet.json --markdown /tmp/sheet.md

# 同一 batch_id 重试：应返回 idempotent_replay=true、同一 sheet_id/content_hash、new_sample_count=0
PYTHONPATH=src python3 -m brass_horn_ab.cli --db-path /tmp/leak.sqlite leak-sheet \
  --input sample_data/leak_sheet/airgun_spike.json

# 十万件回放尾时延/峰值内存判据（输出 criterion_overall_pass）
PYTHONPATH=src python3 -m brass_horn_ab.cli bench --records 100000 --stations 8 --runs 11

# 单故障工位隔离演练（输出 isolation_ok=true）
PYTHONPATH=src python3 -m brass_horn_ab.cli fault-replay --records 8000 --stations 4
```

专项回归测试（含幂等跨进程、HTTP 往返、CLI 导出、10 万件精度/尾时延/内存）：

```sh
PYTHONPATH=src python3 -m unittest tests.test_leak_inspection -v
```
