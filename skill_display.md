---
display_name_zh: "纯P纯D性能寻优"
description_zh: "基于现有 vLLM / vLLM-Ascend 启动脚本运行 AISBench。纯 P、纯 D 自动扫描并发档位，分别寻找最高实测 QPS 和输出 token/s，也可分别在 TTFT、TPOT 上限内选择吞吐最高的达标点。纯 D 配置解码端监控后可采集 MTP 草稿 token 采信率。E2E 按指定并发执行固定矩阵，可设置请求速率。自动搜索和固定矩阵均支持稳态，每个稳态测点的正式请求数为设置并发的 10 倍。输出汇总 CSV、性能曲线和各测点的原生 AISBench 日志。作者：马明睿"
display_name_en: "Prefill and Decode Concurrency Search"
description_en: "Run AISBench using existing vLLM or vLLM-Ascend launch scripts. Prefill-only and decode-only tests automatically sweep concurrency to find the highest measured QPS and output tokens per second, respectively. Optional TTFT and TPOT limits restrict selection to test points that meet the corresponding limit. Decode-only tests can collect the MTP draft token acceptance rate when decode metrics endpoints are configured. End-to-end tests use a fixed concurrency matrix with an optional request rate. Both automatic searches and fixed matrices support steady-state testing, with 10 times the configured concurrency in measured requests per point. Outputs include CSV summaries, performance plots, and native AISBench logs for each test point."
---
