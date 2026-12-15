# 现场操作

## 发现（只读）

宿主机执行（CONTAINER 来自本轮输入）：
```bash
hostname
ifconfig
ip route
docker ps --no-trunc
docker inspect --format '{{.HostConfig.NetworkMode}}' "$CONTAINER"
docker inspect --format '{{json .Mounts}}' "$CONTAINER"
npu-smi info
ss -lntp
```
ifconfig 不存在时使用 ip addr。读取脚本及引用文件，检查 local_ip/HCCL_IF_IP、HCCL_SOCKET_IFNAME/GLOO_SOCKET_IFNAME/TP_SOCKET_IFNAME、master/DP 地址、proxy P/D 地址、KV 端口和 connector 文件。0.0.0.0 是监听地址，不作为请求地址。管理 IP 不一定是通信 IP，ifconfig 不证明 UB/RDMA 通路。设备和端口占用用于决定如何启动本任务服务，不能清理他人进程。

容器内执行：
```bash
pwd
command -v ais_bench
python3 -m pip show ais-bench-benchmark
ais_bench --help
```
确认 WORK_PATH 下有 ais_bench/benchmark/configs/models/vllm_api 和 ais_bench/datasets/gsm8k。pip Location 仅供定位，不直接当根目录。阅读真实工具的 config.py、default_api.py、generate_dataset.py、save_file.py，再执行 --help。

## 服务准备

对照脚本、进程 argv 和日志，防止旧脚本冒充运行配置。读取进程环境仅选择网络/设备变量，不导出完整环境。记录版本、模型、并行参数、缓存、设备、入口及脚本路径，不保存密码。

从混部切换到 PD 分离时，按 [选择执行方式](../SKILL.md#选择执行方式) 确认拓扑和 P/D 卡数。为两端确定并记录节点、设备范围、实例数和并行配置，核对当前版本所需的 KV connector、通信地址、可用端口及 Proxy 路由，并在工作目录保留本次变更。使用已确认配置做实际推理检查，确认入口和下游分段可用后再发压。

原始脚本放 source_scripts，工作副本放 vllm/<类型>。纯 P 两种缓存模式可在纯p下分组，日志分组同理。仅生成用户选择的类型。按 connector 依赖启动；服务 stdout/stderr 直接写 p.log/d.log/proxy.log，混部写 server.log。不固定要求 P/D 谁先启动，以当前部署为准。

用户提供 PD 分离脚本时，为纯 P 无复用、有复用各保存完整启动文件组，包括实际 P 脚本、同一部署的 D 和 Proxy 脚本及 Proxy Python 入口等依赖。直连 P 时将未启动分段登记为配套文件，按实际进程保留服务日志。

使用实际健康接口，不假设 proxy /health 存在。以下是变量模板：
```bash
curl --noproxy '*' -fsS --max-time 10 "http://$P_IP:$P_PORT/health"
curl --noproxy '*' -fsS --max-time 10 "http://$D_IP:$D_PORT/health"
curl --noproxy '*' -fsS --max-time 10 "$PROXY_HEALTH_URL"
curl --noproxy '*' -fsS --max-time 10 "http://$P_IP:$P_PORT/metrics"
curl --noproxy '*' -fsS --max-time 3600 \
  -H 'Content-Type: application/json' \
  --data @smoke_request.json "$CHAT_COMPLETIONS_URL"
```
smoke_request.json 使用实际模型名、简单 messages、max_tokens=1（或版本支持的参数）、stream=false；鉴权从安全来源带入，不落盘或输出。等真实推理及首次编译完成才开始测试。此为服务准备，不是性能结果有效性检查。

## 测试与异常

每点命令在 task.json 中，cwd 为独立 case 目录。纯 P 输出1，纯 D repeat_rate=1.0 且 --prefix_test；不传 --repeat 1。当前版本预热输出1、request_rate=0、并发=prefix_num if dp==1 else dp。正式测试使用用户输出/并发，日志有两组表。--repeat 在 prefix_cache 分支不生效。

固定矩阵的原生 shell tee 管道可能掩盖 ais_bench 非零退出码，外层 completed 只表示进程返回 0。自适应任务在工作副本中传递管道退出状态，并据正式表验证请求和指标。健康丢失或设备异常时停止，保存已有原生日志，不自动重启。恢复跳过 completed；中断点已有日志时默认不覆盖，为复测新建轮次或 run。

若 --num-warmups 不支持，先核对版本，只在工作副本做兼容修正并记录，不升级整个环境。继承模板 retry 等参数，不擅自改变。AISBench 默认使用 `default_perf`，用户明确要求时按 [稳态统计](task-format.md#稳态统计) 在任务中启用 `stable_stage`，自适应搜索和固定矩阵均按并发数的 10 倍发正式请求。

同种模式、长度和 prefix 的重复场景可能变成同一负载，prepare 去重。没有表或字段时 CSV 留空。固定矩阵只做汇总，自适应把所需字段缺失的点标成异常。异常点不自动重测。
