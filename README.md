# vllm-pd-aisbench｜自动化纯 P、纯 D 压测

## 功能

* **自动化压测**。基于现有 vLLM-Ascend E2E 启动脚本，使用内置的 `aisbench_auto_tools_prefix` 调用 AISBench，自动扫描纯 P、纯 D 并发。
* **按需设置时延约束**。纯 P 支持 TTFT 上限，纯 D 支持 TPOT 上限，两项独立可选。设定上限时选取达标的最高吞吐实测点，**未设上限时选取最高吞吐实测点**。固定矩阵可按需启用稳态统计，默认使用 `default_perf`，启用后从原生 `aisbench.log` 查看 `Stage=stable` 指标。[稳态配置说明](references/task-format.md#稳态统计)
* **按用例交付结果**。输出最高吞吐点、纯 P 推荐点、吞吐与时延曲线、CSV 汇总及逐点数据，并保留原生 `aisbench.log`。

## 结果图展示

示例为 16k 输入、1k 场景输出、前缀重复率为 0 的纯 P 测试结果。横轴为设置并发数，上图显示 QPS，下图显示 TTFT（ms），测点数值保留两位小数。绿色五角星标出推荐点，紫色三角形标出实测 QPS 最高点。

![纯 P 16k–1k、prefix0 的 QPS 与 TTFT 曲线](docs/images/16k-1k-prefix0.png)

以 4k–2k、16k–1k、64k–1k 和 128k–1k 四个前缀重复率为 0 的纯 P 用例为例，技能为每个用例生成性能曲线和逐点 CSV，并将各用例的最高实测 QPS 点及 90%／95% 推荐点统一写入汇总 CSV。

![四个纯 P 用例的最高 QPS 点与推荐点汇总](docs/images/pure-p-summary.png)

## 安装

将仓库克隆到 Codex 的用户技能目录，目录名使用 `vllm-pd-aisbench`。

```bash
git clone https://github.com/EnsoleileMMR/vllm-ascend-p-d-skill.git ~/.codex/skills/vllm-pd-aisbench
```

目标容器需已有 AISBench、模型及 tokenizer。准备和执行脚本需要 Python 3.9+，内置工具使用 Bash，制图需要 matplotlib。

## 怎么用

提供 **服务器 IP、容器名、启动脚本路径**，再写明测试用例和时延要求。将下面示例中的占位内容替换为实际信息。

```text
使用 $vllm-pd-aisbench，测纯 P 无复用和纯 D。
服务器 IP <IP>，容器 <容器名>，启动脚本 <总入口或 P/D/Proxy 脚本路径>。
允许启动服务。压测工作目录 /work/aisbench-runs，结果放 /work/aisbench-results。
用例为 16k 输入、1k 输出。纯 P 平均 TTFT ≤ 25 秒，纯 D 平均 TPOT ≤ 50 ms。
```

某一项没有时延要求，就把对应目标写成「不限」。测纯 P 有复用时，再填写前缀重复率。

> **部署怎么选**　已有 1P1D、3P1D 等 PD 分离部署可直接沿用。如果手上只有混部脚本却要测纯 P／纯 D，技能会先确认是否拆分、P/D 各用几张卡，以及实例和节点怎么分配。确认后可在工作目录准备 P、D、Proxy 启动脚本。保留混部时可选择 E2E。

## 结果目录

结果按「时延目标 / 模式」归档。例如，平均 TTFT 上限 25 秒的结果在 `TTFT_25s/纯P/`，平均 TPOT 上限 50 ms 的结果在 `TPOT_50ms/纯D/`，性能摸高在 `不限时延/纯P/` 或 `不限时延/纯D/`。

```text
<结果目录>/TTFT_25s/纯P/         # 纯 P 示例，纯 D 目录结构相同
├── summary.csv                  # 每个用例的最高点、适用的推荐点和选点状态
├── plots/16k-1k-prefix0.png     # 并发与吞吐、时延的关系
├── cases/16k-1k-prefix0/
│   ├── points.csv               # 每个并发点的实测指标和状态
│   ├── commands.txt             # 实际压测命令
│   └── aisbench_logs/           # 分粗扫、补测归档各点的原生 aisbench.log
└── vllm/                        # 服务启动脚本、依赖和实际运行的服务日志
```

先看 `summary.csv` 找最高点和推荐点，再看 `plots/` 判断吞吐和时延如何随并发变化。需要复盘某个点时，从 `points.csv` 找到对应日志。

---

## 测试原理（从此处开始下面的内容可以不看）

### 纯 P、纯 D 和 E2E 的参数

| 测试模式 | P 端前缀缓存 | D 端前缀缓存 | `--dataset_type` | `--repeat_rate` | `--prefix_test` | 输出长度 |
| --- | --- | --- | --- | --- | --- | --- |
| 纯 P 无复用 | `--no-enable-prefix-caching` | `--no-enable-prefix-caching` | `normal` | `0` | 省略 | `1` token |
| 纯 P 有复用 | `--enable-prefix-caching` | `--no-enable-prefix-caching` | `prefix_cache` | 用户指定，例如 `0.5` | 传入，执行前缀预热 | `1` token |
| 纯 D | `--enable-prefix-caching` | `--no-enable-prefix-caching` | `prefix_cache` | 固定 `1.0` | 传入，执行前缀预热 | 用户指定 |
| E2E | 沿用服务配置 | 沿用服务配置 | 零复用 `normal`，复用 `prefix_cache` | 用户指定 | 重复率大于 `0` 时传入 | 用户指定 |

**自动扫并发**　按 `1、2、4、8…` 倍增，默认最多粗扫 11 档，有合适区间时最多做 3 次整数中点补测。纯 P 的首个 TTFT 超限点会结束粗扫。纯 D 遇到 TPOT 超限会继续扫，直到确认吞吐平台或用完预算；不限 TPOT 时直接从粗扫结果选点。纯 P 另给达到峰值 QPS 90% 和 95% 的推荐点，两档之间符合条件时最多再补 1 个点。

缓存开关以容器内 `vllm serve --help` 为准。部分版本使用 `--disable-prefix-caching` 关闭前缀缓存。

### 1. 倍增粗扫，直到达到停止条件

每个用例按 `1 → 2 → 4 → 8 → … → 1024` 提高设置并发，默认最多 **11 档**。自适应搜索不限请求速率，每档发送 `4 × 并发` 条正式请求。例如并发 32 发 128 条，前缀预热另计。

| 何时停止倍增并发 | 怎么判断 |
| --- | --- |
| 观察到吞吐平台 | 最近连续 3 个粗扫点都有效，且 `(最高吞吐 − 最低吞吐) ÷ 最低吞吐 ≤ 5%`。纯 P 看 QPS，纯 D 看输出 token/s |
| 纯 P 首次超出 TTFT 上限 | 首个有效超限点结束粗扫，并作为可能的二分上界 |
| 用完预算或运行中止 | 默认粗扫完 11 档后结束。服务不可用或设备异常时中止发压 |

纯 D 即使扫到第一个 TPOT 超限点，也会继续粗扫。有效的超限点保留在曲线和逐点表里，供后续确定补测区间。

### 2. 有可用区间时，补测整数中点

| 场景 | 怎么找区间和下一档 |
| --- | --- |
| **纯 P，有 TTFT 上限** | 已有达标点，且首个超限点的 QPS 比当前最佳达标点高出超过 5% 时，在最近达标并发和首个超限并发之间取整数中点。新点达标就抬高下界，超限就降低上界 |
| **纯 P，不限 TTFT** | 以当前最高实测 QPS 的 95% 为门槛。用达到门槛的最小已测并发作上界，其下方最近的有效未达门槛点作下界。每次有效补测后重算峰值和边界 |
| **纯 D，有 TPOT 上限** | 将有效测点按并发排序，在相邻两点中找一端达标、一端超限的区间，且超限端输出吞吐要高于当前最佳达标点。优先补超限端吞吐最高的区间，每次测完重新评估 |
| **纯 D，不限 TPOT** | 粗扫结束后直接选点，无中点补测 |

默认最多尝试 **3 次**中点补测，区间内没有可测档位时提前结束。例如，纯 P 在并发 16 达标、32 超限且满足补测条件时，先测 24。24 达标就往 `[24, 32]` 补 28，24 超限就往 `[16, 24]` 补 20。E2E 和指定并发列表的固定矩阵按给定点执行。

### 3. 输出最高点和推荐点

| 结果字段 | 怎么选 |
| --- | --- |
| **纯 P `peak`** | 从有效候选中取最高完成 QPS。有 TTFT 上限时，候选必须达标 |
| **纯 P `recommended_90` / `recommended_95`** | 分别筛出达到 `peak` QPS 的 90% 或 95% 的候选。每组先找最低 TTFT，再从最低点和比它高不到 5% 的点中取最高 QPS。如果两档之间还有符合条件的未测并发，最多额外补测 1 档，再重新选点 |
| **纯 D `peak`** | 从有效候选中取最高全局输出 token/s。有 TPOT 上限时，候选必须达标。这就是默认的纯 D 最终选点 |

吞吐相同时，优先取时延更低的点，再取并发更低的点。无达标点时，汇总保留状态和停止原因，选点留空。默认每个用例最多尝试 **纯 P 15 个测点（11＋3＋1）**、**带 TPOT 上限的纯 D 14 个测点（11＋3）**。

## 怎么读 CSV、曲线和原生日志

### CSV 先看哪几列

- **`summary.csv` 看结论。** 按 `case` 找用例，再看 `point_type`。`peak` 是最高吞吐选点，纯 P 的 `recommended_90`、`recommended_95` 是两档推荐点。看这一行的 `set concurrency`、吞吐和时延即可。没有选点时，查 `status` 和 `stop_reason`。
- **`points.csv` 看过程。** 每个并发测点一行，`stage` 区分粗扫 `coarse` 和补测 `refine`。先看 `measurement_status` 是否为 `valid`，再看 `latency_pass` 是否达标。需要复盘时，按这行的 `aisbench_log_path` 找原生日志。

| 列组 | CSV 原始标头 |
| --- | --- |
| 汇总表专有 | `case`、`point_type`、`status`、`stop_reason` |
| 逐点表专有 | `stage`、`started_at`、`finished_at` |
| 用例和负载 | `mode`、`scenario_id`、`input_tokens`、`output_tokens`、`repeat rate`、`set concurrency`、`set requests`、`request rate` |
| 实际并发和吞吐 | `Concurrency`、`Max Concurrency`、`Request Throughput (req/s)`、`Output Token Throughput (token/s)`、`Total Token Throughput (token/s)` |
| 时延 | `E2EL Average (ms)`、`TTFT Average (ms)`、`TPOT Average (ms)`、`ITL Average (ms)`、`TTFT P90 (ms)`、`TTFT P99 (ms)`、`TPOT P90 (ms)`、`TPOT P99 (ms)` |
| 请求和 token 统计 | `Total Requests`、`Success Requests`、`Failed Requests`、`Total Output Tokens`、`Total Input Tokens`、`Benchmark Duration (ms)` |
| 前缀命中 | `Prefill HBM Hits`、`Prefill HBM Queries`、`Prefill HBM Hit Rate`、`Prefill External Hits`、`Prefill External Queries`、`Prefill External Hit Rate` |
| 目标和有效性 | `latency_target_ms`、`observed_latency_ms`、`latency_pass`、`measurement_status`、`execution_status` |
| 回查文件 | `aisbench_log_path`、`vllm_service` |

`set concurrency` 是压测设置的并发，也是图的横轴。`Concurrency` 是 AISBench 记录的平均在途并发。`observed_latency_ms` 是实际用于判断达标的时延值，可能取平均值、P90 或 P99。缺失或不适用的值留空，例如纯 P 的 TPOT。

### 曲线怎么看

| 图 | 上半部分 | 下半部分 |
| --- | --- | --- |
| 纯 P | 完成请求吞吐，单位 QPS | 平均 TTFT，单位 ms |
| 纯 D | 全局输出吞吐，单位 token/s | 平均 TPOT，单位 ms |

两部分共用同一个并发横轴。先按图例找最高点或推荐点，再沿同一档并发对照吞吐与时延。空心方框标出补测点，阴影标出观测到的吞吐平台。平均时延上限有水平虚线。按 P90 或 P99 选点时，目标写在图标题里，达标情况看 CSV 中的 `observed_latency_ms` 和 `latency_pass`，图上的时延曲线仍展示平均值。

### `aisbench.log` 在哪

压测时每个测点单独写一份原生 `aisbench.log`。自适应结果导出后，`summary.csv` 和 `points.csv` 的 `aisbench_log_path` 都从**结果总目录**起算。例如，并发 16、正式请求 64 的纯 P 粗扫日志在：

```text
<结果总目录>/TTFT_25s/纯P/cases/16k-1k-prefix0/aisbench_logs/coarse/c016_n64_rr0/aisbench.log
```

补测日志在同一用例的 `aisbench_logs/refine/` 下。导出前的自适应日志在 `<工作目录>/vllm_bench_runs/<run_id>/result/adaptive/` 的各测点目录中。固定矩阵日志在同一执行目录的 `result/` 下，用 `result/summary.csv` 回查。打开日志时，如同时有预热和正式结果，查看正式阶段的 `Stage=total` 统计表及对应的 `Common Metric`。
