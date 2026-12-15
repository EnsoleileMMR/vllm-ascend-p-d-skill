# 固定矩阵任务格式与执行

纯 P、纯 D 默认使用 [自适应任务格式](adaptive-search.md)。有显式并发列表、正 RR 或 E2E 场景时使用固定矩阵，提供并发列表。`default_perf` 测点另外需要请求数或请求数规则。

三个脚本使用 Python 3。准备和执行仅标准库，画图依赖 matplotlib。容器内执行，所有路径为容器内绝对路径。可用 SSH 或远程工具，不依赖特定插件。skill 已包含完整 assets/aisbench_auto_tools_prefix；上传 skill 时保留 scripts/ 和 assets/ 的相对结构，默认使用自带工具，无需访问 GitHub。aisbench 本体、模型/tokenizer 和 Python 依赖由已有容器提供，不包含在此源码包中。

```json
{
  "modes": ["pure_p_no_prefix", "pure_p_prefix", "pure_d", "e2e"],
  "scenarios": [
    {"input_len": "256k", "output_len": "1k", "repeat_rate": 0.9},
    {"input_len": "128k", "output_len": "2k", "repeat_rate": 0.8}
  ],
  "concurrency": [2, 8, 16, 32],
  "data_num": 240,
  "request_rate": 0,
  "seed": 1024,
  "prefix_num": 1,
  "rounds": 1,
  "dp": 1,
  "config": {
    "WORK_PATH": "/actual/benchmark",
    "MODEL_NAME": "actual-served-name",
    "MODEL_PATH": "/actual/weights",
    "HOST_IP": "actual-service-ip",
    "HOST_PORT": "actual-proxy-port",
    "URL": "",
    "API_KEY": "",
    "DEFAULT_PERFORMANCE_TEST": "default_perf",
    "POD_INFO": ["actual-p-ip:actual-p-port"],
    "D_POD_INFO": ["actual-d-ip:actual-d-port"]
  },
  "health_url": "http://actual-service-ip:actual-port/actual-health-path"
}
```

data_num 可替换为 `"data_num_rule": {"concurrency_multiplier": 4}`，不能同时给二者。场景可用 data_num 覆盖。repeat_rate 支持 0.9、"90%"，长度 k 为1024倍。rounds>1 时后缀 _r01 等。未指定模式不生成。

可选 groups 字典按 mode 覆盖 dp、config、health_url；每组先由 agent 启动并验证对应服务，再分别执行该 mode。run_matrix 不管理服务。脚本路径和节点信息可为附加字段，不存凭据。API_KEY 必须空，需要鉴权时设置运行环境 VLLM_BENCH_API_KEY，生成配置仅引用该变量。

纯 D 将所有实际 D 端 metrics 地址以 `host:port` 形式填入 `config.D_POD_INFO` 或 `groups.pure_d.config.D_POD_INFO`，每个端点只填一次。正式发压窗口独占 D 实例的推理流量。采集使用每个端点的 `/metrics`，指标口径见 [验证、指标和交付](adaptive-search.md#验证指标和交付)。运行 `plot_results.py` 后，每个纯 D 测点目录的 `points.csv` 和总 `result/summary.csv` 均带 MTP 三列。

## 稳态统计

用户未指定统计模式时，任务中的 `config.DEFAULT_PERFORMANCE_TEST` 可省略，各测点的 `config.py` 默认使用 `"default_perf"`。用户明确要求稳态时，在任务的 `config` 对象中设置 `"DEFAULT_PERFORMANCE_TEST": "stable_stage"`，各测点会生成对应配置：

```python
DEFAULT_PERFORMANCE_TEST = "stable_stage"
```

内置工具会将该值传给 `ais_bench --summarizer`。准备脚本将每个稳态测点的正式请求数设为其 `--concurrency` 的 10 倍。例如，并发列表 `[2, 8, 16, 32]` 对应请求数 `[20, 80, 160, 320]`。稳态测点可省略 `data_num` 和 `data_num_rule`。已有任务或场景指定请求数时，稳态测点仍按 10 倍计算。`task.json` 的 `cases` 记录实际 `data_num` 和 `request_count_policy: "concurrency_x10"`。运行后在原生 `aisbench.log` 检查 `Stage=stable`。自适应搜索按 `Stage=stable` 选点并导出结果。固定矩阵的 `plot_results.py` 采集 `Stage=total`，其稳态指标以原生日志为准。需要同时保留全程和稳态两种口径时，分别记录对应数据。

## 执行命令

```bash
python3 /path/to/skill/scripts/prepare_run.py \
  --task /path/to/input_task.json \
  --run-dir /work/vllm_bench_runs/run_001

# agent 启动本组服务，完成 curl 推理后执行：
python3 /work/vllm_bench_runs/run_001/run_matrix.py \
  --run-dir /work/vllm_bench_runs/run_001 --mode e2e

# 全部配置组结束：
python3 /work/vllm_bench_runs/run_001/plot_results.py \
  --result-dir /work/vllm_bench_runs/run_001/result
```

prepare 不启动负载，已有 run-dir 拒绝覆盖。--tool-source 可省略，默认 skill/assets/aisbench_auto_tools_prefix；只有用户明确指定其他版本时才传该选项。先复制完整干净源码到 auto_tool，再准备各 case 副本，跳过 .git、缓存、历史日志、picked_ids.txt 和 outputs。每点独立 DATASET_PATH/OUTPUT_DIR，日志直接原生写入 cwd，不复制日志。

runner 默认跳过 completed（只表示进程返回0）。中断点已有日志不覆盖，应明确新建轮次/run。health_url 必填；stdout 继承终端，不另存 console.log。只更新 task.json 执行状态。共享 WORK_PATH 使用独占锁；意外残留时先确认没有其他压测，再人工移除锁。

plot_results 输出 summary.csv、plots。正式结果直接来自表格，不读取尾部工具字典。每 case 一行，缺表保留元数据、字段留空。横轴用设置并发，按类型、长度、prefix、请求数策略、速率和轮次分组。固定请求数分别成组，并发×倍数按实际规则成组，各点请求数仍记录。无需 task.json 也能从约定目录读取参数，此时无法推断请求数生成规则，按固定请求数成组。
