# 纯 P / 纯 D 按时延目标选点

在 PD 分离部署中，纯 P 和纯 D 默认使用自适应任务，search 可省略，或用来覆盖搜索预算。开始准备服务前按 [选择执行方式](../SKILL.md#选择执行方式) 确认部署形态。用户给场景长度和纯 P 复用策略。TTFT/TPOT 目标独立可选，统计列默认 Average。并发上限由搜索过程和内部预算决定。每点默认发并发数 4 倍的正式请求，按 `default_perf` 读取 `Stage=total`。指定 `stable_stage` 时，每点发并发数 10 倍的正式请求，按 `Stage=stable` 统计。预热请求另计。保留原有固定矩阵入口以执行用户指定的测试点。

## 准备与运行

先按 [现场操作](operations.md) 读取并准备实际服务。用户指定工具时，将其目录作为 --tool-source，读取其中的 config.py、aisbench_test.py、default_api.py 和数据生成源码，确认版本、流式接口、参数。从服务脚本和工具配置提取无凭据的配置。示例中的地址、DP和设备数 均为占位值，按现场发现填入。

~~~json
{
  "modes": ["pure_p_no_prefix", "pure_d"],
  "scenarios": [{
    "input_len": "16k",
    "output_len": "1k",
    "ttft_ms": 20000,
    "ttft_stat": "Average",
    "tpot_ms": 20,
    "tpot_stat": "Average"
  }],
  "search": {"max_p_concurrency_midpoints": 3},
  "dp": 1,
  "npu_num": 8,
  "config": {
    "WORK_PATH": "/actual/benchmark",
    "MODEL_NAME": "actual-served-model",
    "MODEL_PATH": "/actual/tokenizer",
    "HOST_IP": "actual-proxy-host",
    "HOST_PORT": "actual-proxy-port",
    "URL": "",
    "POD_INFO": ["actual-p-worker:port"],
    "D_POD_INFO": ["actual-d-worker:port"]
  },
  "health_url": "http://actual-host:port/health"
}
~~~

使用 pure_p_prefix 时，场景还需 repeat_rate。Average、P90、P99 可按 CASE 分别设置，默认 Average。tpot_goal 默认为 ceiling；明确要求贴近指定值时可用 closest。groups 可按 mode 覆盖 config、dp、npu_num、health_url。P benchmark 的 --dp 取 P 端 DP。seed 和 prefix_num 默认分别为 1024、1。搜索默认使用 `default_perf`。明确要求稳态时，将任务或对应配置组的 `config.DEFAULT_PERFORMANCE_TEST` 设为 `"stable_stage"`。自适应搜索固定 RR=0。确认 traffic_cfg 或数据时间戳没有覆盖不限速行为。正 RR 的测试使用固定矩阵。自适应任务可省略 request_rate 或写 0，concurrency、data_num、data_num_rule、rounds 由流程派生。E2E 使用固定矩阵任务。

纯 P 和纯 D 每场景的倍增粗扫默认最多 13 档，从并发 1 至 4096。可用 `search.max_coarse_points` 在 3–13 档内调整。纯 P 的并发二分默认最多 3 次，由 `search.max_p_concurrency_midpoints` 控制。纯 D 有 TPOT 目标时默认最多补测 3 个并发中点，由 `search.max_d_midpoints` 控制。不设 TPOT 目标时纯 D 只跑粗扫。两个中点预算均可设为 0–12。纯 P 另可补测 1 个推荐点附近的并发，`search.max_p_recommendation_neighbors` 设为 0 可关闭。到点数预算时记录是否仍在增长。脚本需要 Python 3.9+，原生工具的测试环境需有 Bash，制图需 matplotlib。

~~~bash
python3 /path/to/skill/scripts/prepare_run.py \
  --task /work/input.json \
  --tool-source /path/to/selected/aisbench_auto_tools_prefix \
  --run-dir /work/vllm_bench_runs/run_001

# 启动或复用当前配置组，确认 Proxy/实际流式入口能真实推理后
python3 /work/vllm_bench_runs/run_001/run_search.py \
  --run-dir /work/vllm_bench_runs/run_001 --mode pure_p_no_prefix

# 按需切换纯 D 缓存组并重新检查就绪
python3 /work/vllm_bench_runs/run_001/run_search.py \
  --run-dir /work/vllm_bench_runs/run_001 --mode pure_d

python3 /work/vllm_bench_runs/run_001/plot_results.py \
  --result-dir /work/vllm_bench_runs/run_001/result
~~~

准备阶段生成计划，不运行负载。runner 用独立点目录、原生 aisbench.log 和共享 WORK_PATH 锁执行，并持续写 task.json。缓存开关按 SKILL.md 的表选组。runner 在健康探测失败时停止，执行者观察设备故障并中止发压。保留已有进度，确认服务再次就绪后可继续已保存的完整点。中断点已有原生日志时用新轮次或新 run 保留原证据。P、D、Proxy 服务日志直接写入各自日志文件。

工作副本保留 Bash pipeline 的真实退出码，记录正式/预热数据路径，并通过环境表达式生成 API 配置。指定的工具源码若与支持的调用结构不同，先按现场源码适配同等行为。鉴权通过 VLLM_BENCH_API_KEY 注入，源配置含凭据时只取脱敏字段。服务脚本、工具和数据生成依赖仍来自用户部署。

## 不限时延模式

不限时延时，省略对应的目标字段。纯 P 和纯 D 都以 RR=0 粗扫，粗扫在确认三档吞吐平台、预算用完或运行异常时停止。纯 P 粗扫后按下文的 95% QPS 门槛补测并发，报告最高 QPS 点和推荐点。纯 D 取粗扫中全局输出 token/s 最高点。并列点比较较低 TTFT 或 TPOT，再取较低并发。图上保留实测时延、平台和整条曲线。

平台确认覆盖连续三个有效倍增点。以 16、32、64 为例，32 单点收益小只记现象，继续测 64。三档的 (最大吞吐−最小吞吐)/最小吞吐 ≤5% 时，记录观测到的平台，所有已测有效点仍可参与选点。最高点有波动回落时保留原始曲线。客户端平台的硬件或服务端归因另看分端指标。

批量含无复用和有复用纯 P 时，按模式给不同任务文件。纯 D 的重复率固定为 1.0，长度和其余配置一致的 E2E 前缀变体可共享一次纯 D 测量，汇总中明确引用同一结果。

## 纯 P 决策

1. 固定输出 1 和 RR=0，按 1、2、4、8…粗扫。最近连续三个有效点的 QPS 跨度（最大值−最小值）÷最小值 ≤5% 时，按观察到的平台停止。如果先用完预算，报告预算内未确认平台。单档增幅小或回落时继续扫。
2. 有 TTFT 上限时，首次有效超限即停止倍增。若有达标点，且超限档 QPS 高于当前最佳达标 QPS 超过 5%，再在最近达标并发和超限并发之间做整数二分。有效中点按是否达标更新边界。无效点仍占预算，边界保持，下一轮可测距中点最近的未测整数。区间相邻、没有未测整数或预算用完时停止。没有达标点时报告最低有效 TTFT 和原生日志。
3. 不设 TTFT 上限时，粗扫结束后以最高实测 QPS 的 95% 为门槛。右边界取最小的已测达标并发，左边界取其下方最近的有效未达标并发。测向下取整的中点，有效结果加入已测集合，再按最新峰值重新划定边界。无效点占用预算，下一轮改测距中点最近的未测整数。两边界相邻、并发 1 达标、缺少有效左边界、区间内无未测整数或补测预算用完时停止。
4. 从所有有效且满足 TTFT 上限的已测点取最高完成 QPS。不设上限时全部有效点参加。相同 QPS 时优先更低 TTFT，再取更低设置并发。
5. 从步骤 4 的有效已测点中，分别筛出 QPS 达到峰值 90% 和达到峰值 95% 的候选。对每组独立找最低 TTFT，在最低值和相对最低值增幅不到 5% 的点中取最高 QPS。TTFT 使用场景指定的统计列，默认 Average。每个用例有一个最高吞吐点和两个按门槛区分的推荐点，多个角色可以对应同一档并发。
6. 如果初步 90% 推荐并发小于 95% 推荐并发，且两档之间还有未测整数，补测离 90% 推荐点最近的一档。有效点加入结果后，按相同的 TTFT 上限和 QPS 规则重算峰值和两档推荐。失败的邻近点仍记录，最多尝试一档。

旧版已准备的自适应任务沿用启动时的搜索策略。新任务使用上述并发搜索。

## 纯 D 决策

1. 固定 RR=0、CASE 输出长度（至少两个 token）、prefix_cache、repeat_rate=1.0、prefix_test。P 开启前缀缓存，D 关闭。每点用对应前缀先预热，正式阶段按统计模式发请求，默认 4×并发，稳态 10×并发。
2. 倍增粗扫。出现第一个 TPOT 超限点仍继续，直到连续三个有效档位的全局输出 token/s 按同一 5% 规则趋平，或到内部预算。能取得 D 端运行、排队、KV 及抢占指标时一起保留，用于解释平台。
3. ceiling 模式下只选一端达标、一端超限、超限端全局输出吞吐高于当前最佳达标点、且还有整数中点的相邻区间。优先超限端吞吐最高的区间，测向下取整的中点。每次补点后重算，默认最多 3 点。如果所有已测点都达标或都超限，保留直接选点结果或最低实测 TPOT。
4. 取 TPOT 达标的最高全局输出 token/s，同值时优先更低 TPOT、再取更低并发。closest 模式优先补跨越目标或靠近目标的区间，按 |实测TPOT−目标TPOT| 的最小值选点，返回带符号偏差。同偏差取更高吞吐，再取更低并发。

## 验证、指标和交付

默认读取 `Stage=total`，成功请求数和总请求数须等于设定请求数。稳态读取 `Stage=stable`，稳态窗口的总请求数须大于 0 且不超过设定请求数，成功数须等于稳态样本数。两种模式均要求相应统计阶段的失败数为 0，并验证所需指标和实际输出 token 长度。输入同时保留设定和实测，随 CASE 对 chat template 的要求核对。有效测量的时延超过目标仍保留，异常点跳过选点。单点异常且服务健康时，粗扫继续。纯 P TTFT/纯 D TPOT 用选定列与目标比较，等于目标算达标，计算前统一成 ms。

QPS 取 Common Metric 的 Request Throughput，可用成功请求数/Benchmark Duration 秒数核对。纯 D 吞吐取 Common Metric 的 Output Token Throughput，可用正式总生成 token/Benchmark Duration 秒数核对。实际前缀命中按正式窗口内命中增量/查询增量，HBM 与外部缓存分别统计。原生工具未提供完整指标或 POD_INFO 未明确指向 P 端时，相关字段留空。

纯 D 在前缀预热结束、正式 AISBench 命令开始前与正常结束后，分别采集 `D_POD_INFO` 中所有 D 实例的 Prometheus token 计数。将各端点、各 engine 的增量相加，用采信 token 总增量除以草稿 token 总增量。正式窗口内须独占这些 D 实例的推理流量。未配置 D 端点、任一端点不可读、计数重置或草稿增量为零时，MTP 三列留空。

result/summary.csv 每个实测点一行，保留配置、正式指标、测量状态和日志位置。`repeat rate` 用百分数显示，Prefill HBM Hit Rate 固定保留两位小数。set concurrency 是设置并发，Concurrency 沿用 AISBench Common Metric 中的实测平均在途并发。request rate 是设定 RR，Request Throughput 是实测完成 QPS。粗扫和补点阶段、决策、统计列、数据校验值等可从 task.json 追溯。result/plots 保留粗扫和补点、平台、目标线及选点标记。纯 P 图显示完成 QPS 和平均 TTFT，纯 D 图显示全局输出 token/s 和平均 TPOT。有效测点标注实测吞吐和平均时延，数值保留两位小数。按非平均时延选点时，将目标写在图注中。历史限速曲线仍可读取。

单独运行 summarize_cases.py 汇总一个或多个已准备的自适应任务。case_summary.csv 与 summary.csv 采用同一套指标列。纯 P 的最高吞吐点、90% 推荐点和 95% 推荐点各占一行，point_type 分别为 peak、recommended_90 和 recommended_95。即使推荐点重合也各有一行。汇总附运行目录、选点状态和停止原因。两张表的缓存命中统计均紧接在 Benchmark Duration 前面。逐点表以原生日志路径收尾，场景汇总表在日志路径后追加 status 和 stop_reason。纯 D 沿用原选点口径，并在 `summary.csv`、`case_summary.csv` 和导出的用例 `points.csv` 中记录 `MTP Accepted Tokens`、`MTP Draft Tokens`、`MTP Draft Acceptance Rate`。选点汇总使用同一测点的 MTP 数据。TPOT closest 任务的推荐点取最接近目标的已测点，最高点取全体有效点的最高输出吞吐。未完成的场景列出状态，选点留空。旧任务的纯 P 汇总使用 RR=0 的已测点，按当前规则选点。历史 CSV 可以原样保留。

~~~bash
python3 /path/to/skill/scripts/summarize_cases.py \
  --run-dir /work/vllm_bench_runs/run_001 \
  --run-dir /work/vllm_bench_runs/run_002 \
  --output /work/case_summary.csv
~~~

## 两轮纯 P 对照图

第二轮汇总时，在 plot_results.py 的 --result-dir 之外，用 --reference-result-dir 指向同用例的第一轮不限时延 result 目录。若纯 P 有复用和无复用分开跑，可重复指定该参数。对照使用相同部署、模式、输入输出长度、前缀比例和时延统计列。两轮曲线独立显示，第一轮曲线可延伸到第二轮首个 TTFT 超限点之后，并标出吞吐平台。参考数据只用于展示，不参与第二轮选点。没有确认平台时，图中注明原因。

## 交付目录

在与用户交付目录分开的位置执行压测，跨工作目录汇总时用 `publish_results.py`。同一批次内的无复用和有复用纯 P 汇入同一个时延约束组。平均 TTFT 25 秒用 `TTFT_25s`，平均 TPOT 50 ms 用 `TPOT_50ms`，非平均统计量加入目录名，例如 `TPOT_P99_50ms`。

```text
<结果总目录>/
  不限时延/
    纯P/
      summary.csv
      plots/128k-1k-prefix50.png
      cases/128k-1k-prefix50/
        points.csv
        commands.txt
        aisbench_logs/
          coarse/c008_n32_rr0/aisbench.log
          refine/c012_n48_rr0/aisbench.log
      vllm/有复用/{run_p.sh,run_d.sh,start_proxy.sh,load_balance_proxy_server_example.py,p.log}
    纯D/
      summary.csv
      plots/
      cases/
      vllm/
  TTFT_25s/纯P/{summary.csv,plots/,cases/,vllm/}
  TPOT_50ms/纯D/{summary.csv,plots/,cases/,vllm/}
```

按原始场景长度命名用例，逐点表保留实际发压长度、阶段、起止时间、时延、吞吐和服务目录。汇总区分 `peak`、`recommended_90` 和 `recommended_95`，未完成用例保留状态。纯 D 的 prefix100 是负载值，实测命中率另列。命令文件记录实际发压的命令，不放凭据。曲线叠加匹配的不限 TTFT 轮数据用于对照。

执行时每个测点直接写原生 `aisbench.log`。导出时将已有日志原样复制到对应的 `cases/<用例>/aisbench_logs/<阶段>/<测点>/aisbench.log`，同一用例的粗扫和补测分目录保存。中止测点已有日志也随结果交付。逐点表和选点汇总的 `aisbench_log_path` 是相对结果总目录的路径。没有原生日志时留空。

每个服务配置组归档用户提供的完整启动文件。PD 分离时包含 P、D、Proxy 的脚本和 Proxy Python 入口等启动依赖。纯 P 直连时仍保留同一部署的 D、Proxy 配套文件，日志仅归档本批实际运行的进程。不同前缀缓存配置各自保存实际 P 脚本和完整配套文件。跨用例或轮次复用同一次服务启动时，CSV 引用已有归档。服务清单是 JSON 数组，每项用 `group` 指定归档组，例如 `不限时延/纯P`，`label` 可细分 `无复用` 和 `有复用`，`files` 列出实际启动文件和日志的绝对路径，`companion_files` 列出同一部署中未启动分段的脚本和启动依赖，`run_dirs` 列出使用该服务的工作目录。配套文件沿用该部署的节点和网络配置。

```bash
python3 /path/to/skill/scripts/publish_results.py \
  --run-dir /work/batch/uncapped \
  --run-dir /work/batch/ttft25 \
  --services /work/batch/services.json \
  --output /work/batch_results
```

更新本批已经导出的结果时使用 `--replace`。历史批次和执行工作目录使用不同路径。交付目录只放分组表、图、测试命令、原生 AISBench 日志及服务证据。运行时的数据、工具和日志在独立工作目录解析。任务完成并确认交付物齐全后，可释放本次临时数据和工具副本。
