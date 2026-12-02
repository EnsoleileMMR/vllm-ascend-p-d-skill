---
name: vllm-pd-aisbench
description: 根据已有 vLLM/vLLM-Ascend 服务脚本和容器内 aisbench，准备并串行测量纯 P、纯 D 与 E2E 性能，支持不限时延或按 TTFT/TPOT 自动搜索纯 P、纯 D 最佳已测点、固定矩阵、原生 aisbench.log 及曲线汇总。用于真实压测流程，不用于 PD 容量预测或自动并行调优。
---

# vLLM 纯 P、纯 D 与 E2E 测试

以用户服务脚本和 auto tool 为基准，不引入未经指定的部署或调优参数。只要求设计时不启动服务；要求执行测试时，在已有授权范围内完成配置、服务准备、测试及画图，不重复请求已经给出的许可。

## 选择执行方式

- 先确认启动脚本或当前服务的部署形态。纯 P、纯 D 均使用 PD 分离部署，可沿用用户已有的拓扑（如 1P1D、3P1D）。混部可执行用户明确选择的 E2E。
- 用户只提供混部脚本或当前为混部，却要求测纯 P 或纯 D 时，先确认是否切换到 PD 分离，以及 P 端和 D 端各用几张卡、如何分配实例和节点。用户已明确的内容无需重复确认。卡数与实例数分别记录，不根据 1P1D、3P1D 推断卡数。确认前可只读核对环境，暂停纯 P / 纯 D 的脚本准备和压测。用户选择保留混部时，只有明确选择 E2E 才执行 E2E。
- 用户确认切换后，可以基于其原脚本在工作目录生成 P、D、Proxy 启动文件。先核对可用卡、并行配置、版本兼容性、KV connector 和 Proxy 依赖，再按确认的分配准备；缺少关键依赖或分配无法运行时说明具体缺项。原始混部脚本保留。只有用户已授权启动时才拉起新服务，完成真实推理再发压。
- 纯 P、纯 D 默认按 [纯 P / 纯 D 按时延目标选点](references/adaptive-search.md) 使用自适应任务，可省略 search 对象。用户不需要输入并发上限或请求数。runner 探测并发，每点发 4×并发条请求，按时延约束选择最高吞吐点并画曲线。纯 P 还按 QPS 和 TTFT 推荐运行点。
- 给了明确并发列表或正 RR 时，使用下文固定矩阵。E2E 也用固定矩阵。
- AISBench 的 `DEFAULT_PERFORMANCE_TEST` 默认用 `"default_perf"`。只有用户明确要求稳态测试时，才在固定矩阵任务的 `config.DEFAULT_PERFORMANCE_TEST` 写 `"stable_stage"`，由准备脚本生成到各测点的 `config.py`。稳态指标读原生 `aisbench.log` 的 `Stage=stable`。当前自适应搜索及自动 CSV/曲线使用 `Stage=total`，用户同时要求稳态和自动选点时先说明支持范围。配置示例见 [稳态统计](references/task-format.md#稳态统计)。

## 输入与发现

收集服务器连接方式、容器名、服务脚本路径（PD 分离为 P/D/Proxy 或总启动入口，混部 E2E 为服务脚本）、工作目录、测试类型、场景输入输出长度和 prefix 重复率，以及启动或复用服务。固定矩阵另需并发列表、每点请求数或明确规则。自适应的时延目标可省略，省略时搜索吞吐平台并报告最高实测吞吐。请求速率默认 0，seed 默认 1024，prefix_num 默认 1。1k=1024 token。凭据不写入任务、脚本、报告或 skill。

纯 P 省略 TTFT 上限时，粗扫后在最高实测 QPS 的 95% 边界做有限二分。每个用例分别按峰值 QPS 的 90% 和 95% 选推荐并发。有 TTFT 上限时，在达标点中计算峰值和两档推荐。二分后若两档推荐并发之间有空档，可再补测一档，随后重算选点。

从选定脚本和运行配置识别模型名称、权重/tokenizer 路径、P 端 DP、并行方式、设备、网络、入口及 metrics 地址。多套脚本不得拼接。仅缺失且无法发现的内容才问用户。测试 --dp 等于 P 端 DP；混部取服务 DP。不是 D 端 DP、TP 或 API server 数量。

现场命令见 [references/operations.md](references/operations.md)。任务格式及工具使用见 [references/task-format.md](references/task-format.md)。默认使用 skill 自带的完整 [assets/aisbench_auto_tools_prefix](assets/aisbench_auto_tools_prefix/README.md)，含源码、GSM8K.jsonl、原始教程及 LICENSE，无需联网下载或要求用户另行提供目录。用户明确指定其他工具版本时用 --tool-source 覆盖，并读取该版本源码，不能假定 README 与实现一致。来源与校验值见 [references/tool-provenance.json](references/tool-provenance.json)。容器仍需已有 aisbench、模型/tokenizer 和运行依赖；本包不是容器镜像或离线依赖安装包。

## 固定测试语义

| mode | 输出长度 | repeat_rate | 前缀预热 | P prefix caching | D prefix caching |
|---|---|---|---|---|---|
| pure_p_no_prefix | 1 | 0 | 否 | 关闭 | 关闭 |
| pure_p_prefix | 1 | 用户提供 | --prefix_test | 开启 | 关闭 |
| pure_d | 用户提供 | 1.0 | --prefix_test | 开启 | 关闭 |
| e2e | 用户提供 | 用户提供 | 大于 0 时 --prefix_test | 保留指定配置 | 保留指定配置 |

无复用采用 normal 数据集，其余采用 prefix_cache。纯 D 的 1.0 是负载设置，不表示实测必然 100% 命中。固定矩阵仅汇总结果。自适应按自己的正式结果有效性检查和时延目标选点，命中率作为实测记录。E2EL、TTFT 保留客户端日志原始口径，不称为隔离出的内核计算时间。

只生成用户明确选择的 modes，不自动由批量 E2E 派生其他类型。改变缓存开关需要对应服务配置组；仅长度、prefix、并发改变时复用同组服务。除用户确认的 PD 拆分所需调整外，保持其余模型、量化、TP/DP/PCP、MTP、调度设置不变。拓扑、并行方式和上下文不足等必要服务修改必须显式记录。

## 固定矩阵执行流程

1. 发现服务器、容器、挂载、网卡、设备、现有服务及 aisbench 安装。区分 HTTP、Host 通信、分布式协调和 KV 传输地址；禁止全局替换所有 IP。
2. 复制原始服务脚本到 source_scripts；在 vllm/E2E、vllm/纯p、vllm/纯D 下准备工作副本。纯 P 两种模式放到纯p/无复用、纯p/有复用，避免覆盖。原脚本保留。
3. 固定矩阵保存 task.json。请求数来自用户值或明确规则，不按并发猜测。矩阵执行中不自动增删点。
4. 将 skill 的 scripts/ 与 assets/ 一起传到容器可访问位置，保持相对目录结构；运行 prepare_run.py，默认从自带 assets 复制干净源码至本轮 auto_tool，并按 case 生成独立工作目录、config.py、命令与数据集目录。它不启动负载，不联网获取源码。
5. 按部署依赖启动或复用对应配置组。服务日志直接写 logs/<类型>；P/D/Proxy 分别保存，混部写 server.log。检查健康并通过正式入口 curl 完成真实推理，等待首次编译，不靠固定 sleep 判定就绪。
6. 运行 run_matrix.py --mode <mode>，同一 aisbench 安装目录只能有一个压测任务。每点直接生成原生 aisbench.log，不添加 console.log、复制、重命名或二次归档。默认不重跑已完成点。
7. 单点进程失败记录退出码；服务仍可用则继续，服务不可用或设备异常则停止，不自动重启/重置。runner 使用 health_url 探测，设备状态由执行 agent 观察。固定矩阵只记录执行状态。
8. 所有配置组结束后运行 plot_results.py，生成 result/summary.csv 和 result/plots。缺字段留空、不补 0、不自动重测。

## 执行工作目录

```text
<工作目录>/vllm_bench_runs/<run_id>/
  task.json
  source_scripts/
  vllm/{E2E,纯p,纯D}/
  auto_tool/
  dataset/<类型>/<序列>/<prefix>/<case>/
  logs/{E2E,纯p,纯D}/
  result/<类型>/in262144_out1024/prefix90/c002_n240_rr0/
    aisbench.log
    config.py                       # case 工具副本的配置
    aisbench_test.py                 # 其余原生源码也在此工作目录
  plot_results.py
```

独立 case 目录避免日志被下一点清空；不能在单一目录跑完后复制日志。prepare 只复制源码资源，不复制历史日志、picked_ids.txt、outputs 或已有数据。对已核实版本，移除 case 副本 save_result 中对 save_log 的单次调用，禁用工具内置日志二次复制；保留原生 CSV 和详细输出。调用结构不同时先适配副本，不能静默忽略。任务记录兼容补丁，原工具源码不改。

共享 WORK_PATH 的模型配置和数据软链接会被修改，独立 case 仍须串行。数据目录按 case 隔离，避免文件名不含 seed/prefix_num 导致覆盖。picked_ids.txt 和随机抽样意味着相同 seed 不保证相同数据，不宣称跨并发数据相同。用户明确要求同数据比较时再实现配套前缀/正式文件复用，不能直接组合 --dataset 与 --prefix_test（当前版本前缀路径为空）。

## 记录与画图

纯 P、纯 D 自适应场景用 `publish_results.py` 导出独立的用户结果目录，按时延约束和模式分组，交付选点表、曲线、用例逐点表、命令和各测点原生 `aisbench.log`，以及整套 vLLM 启动文件和实际运行的服务日志。用户提供 PD 分离部署时，每个纯 P 缓存组都保留 P、D、Proxy 启动脚本和 Proxy Python 入口等必要依赖，直连 P 的用例也保留同一套配套文件。任务状态、数据集和执行工具留在独立工作目录。目录及命令见 [交付目录](references/adaptive-search.md#交付目录)。固定矩阵的逐点汇总使用 `plot_results.py`。

固定矩阵取正式表 Stage=total 的 Average：E2EL、TTFT、TPOT、ITL。Common Metric 取 Total Requests、Concurrency、Request Throughput(QPS)、Output Token Throughput、Total Token Throughput。纯 P 不记录 TPOT、ITL、Total Token Throughput。另存设置并发、长度、prefix、请求速率、日志路径。

E2EL 是单请求平均端到端总时长，不是 Benchmark Duration。Concurrency 是平均系统并发，命令并发单列；画图横轴用设置并发。时延统一 ms、QPS 为 req/s、吞吐为 token/s。按类型、输入输出、prefix、请求数策略、请求速率和轮次分组：固定请求数分别成组，明确指定的“并发×倍数”按同一规则成组并记录各点实际请求数。不跨场景连线。缺失项留空、不虚构失败点数据。

最终报告执行/未执行范围、原生日志位置、汇总和图表；仅准备时明确没有真实压测。不要附加结果验收、自动调优、容量预测或外部发布步骤。
