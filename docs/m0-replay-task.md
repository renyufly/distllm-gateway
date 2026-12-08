# M0.3c：顺序重放器

状态：用户已完成核心循环，benchmarks31项与worker33项共64项全部通过；首轮8请求trace的直连mock结果已保存。定位P0/L3，固定并发1功能基线不代表并发容量或GPU收益。

## 目标与边界

复用 client.run_request，把同一份 trace 逐个发送给 worker，保存每个请求的终态与时间。它是固定并发 1 的闭环执行，不按 arrival_offset_ms 等待，不声称开放环、固定 offered load 或推理优化。

```text
加载并校验 trace → 创建新结果文件 → 写运行信息
    → 对每个请求调用 run_request → 写一条结果 → 累计终态
    → 校验总数 → 写最终汇总
```

本步骤不写新 HTTP/SSE 客户端、不自动重试、不丢弃失败、不做分位数或 Goodput 分析。超时/主动取消之后 worker 可能仍在清理，因此闭环的下一个请求也可能收到 429；按实际结果记录，不能偷偷重试等成功。

## 已有脚手架

- benchmarks/replayer.py 的 load_trace：读取最多 16 MiB、10000 请求，单行最多 64 KiB，验证 metadata schema_version=1、计数、ID 唯一、偏移有序、文本 API 子集及 mock 16 KiB body 上限。返回 metadata、requests 与原始字节 SHA256。
- replay_sequential：先校验 trace/参数，再排他创建输出文件；写运行信息，调用用户循环，核对所有请求都计入终态，然后写 summary。
- write_record：一条 JSONL 并 flush；不包含原始 payload，客户端 measurement 已过滤正文。
- CLI：--trace、--endpoint、--output；可选读取超时、主动取消阈值与声明的 mock 参数文件。
- 所有网络、SSE、分类和连接清理均复用 client.run_request。

## 用户本次只实现一个函数

replay_requests(requests, endpoint, output, started, *, read_timeout_s, cancel_after_tokens) → counts。

输入 requests 已全部校验，output 已打开，started 为运行时单调时钟起点。模块中已有 STATUSES、run_request、time 和 write_record，不需额外依赖。

步骤：

1. 删除 NotImplementedError，为 STATUSES 的每个状态创建初始为 0 的 counts 字典。
2. 遍历 requests，每个 row 包含 trace_request_id、arrival_offset_ms 与 payload。
3. 调用前记录 actual_start_offset_ms=(time.monotonic()-started)*1000。
4. 调用一次 run_request(endpoint, row["payload"], read_timeout_s=read_timeout_s, cancel_after_tokens=cancel_after_tokens)，保留完整 measurement。不要自己再判断 HTTP 200 或重复解析 SSE。
5. 调用后记录 actual_end_offset_ms，随后构造并 write_record 一条结果，见下表。
6. 按 measurement["status"] 将对应 counts 加 1。失败也是已完成的客户端请求，不 break、不跳过、不重试。
7. 循环结束后返回 counts。最终 summary 由 replay_sequential 写，不在本函数重复写。

| 结果字段 | 值 |
|---|---|
| type | result |
| trace_request_id | 原 row 的稳定请求 ID |
| planned_arrival_offset_ms | 原 row 的 arrival_offset_ms，仅保留参照，不执行 |
| actual_start_offset_ms | 本次调用前相对 started 的时间 |
| actual_end_offset_ms | 本次调用返回后相对 started 的时间 |
| measurement | 原样保存 run_request 返回的结果字典 |

trace_request_id 是跨策略关联标识，measurement.request_id 是本次调用 ID，两者都保留。不要把输入 payload 或正文复制进输出，也不要覆盖 measurement 的客户端耗时字段。

## 输出契约与未完成运行

首行 run_metadata：trace hash、sequential_closed_loop、concurrency=1、planned_arrivals_used=false、warmup_requests=0、读取时限、取消选项、安全 endpoint 哈希标识、trace 元数据和 worker 参数声明。

worker_config 若未提供，明确 null/not_recorded；提供时要求完整六个公开 mock 字段，标记 caller_supplied_unverified，不声称已远程核实。基线实验必须另行提供并核对完整启动配置。

末行 run_summary：requested_requests、completed_requests、全部终态 counts、循环总 elapsed_ms。completed_requests 包含失败/取消，不是成功数。总时间不含 trace 解析和运行头写入，不据此直接宣称引擎吞吐。

输出文件存在就拒绝覆盖。核心循环尚未实现或运行异常时可能只留下 metadata/部分结果，没有最终 summary；这属于未完成运行，不能当完整实验或继续追加冒充成功。修正后使用新的输出路径，不要求用户删除文件。

## 验收

新增 test_replayer.py 共 8 项：trace/原始字节hash、输入错误不创建结果、拒绝覆盖、参数校验、顺序时序与安全元数据、503/截断保留且继续、timeout/cancelled 保留、真实 CLI 不等待一小时计划偏移。核心循环未实现的当前红色状态已实际运行确认。

```powershell
python -B -m unittest discover -s benchmarks -p 'test_*.py' -v
python -B -m unittest discover -s workers/mock -p 'test_*.py' -v
```

目标为 benchmarks 31 项 + worker 33 项共 64 项通过。通过后再实际重放 trace-demo.jsonl，核对 8 个请求对应 8 条结果（另有运行头和汇总），保存完整 mock 参数、原始结果与复现命令，不能用测试代替基线记录。

## 实现后的启动例子

```powershell
python -B workers/mock/server.py --port 8001 --ttft-ms 200 --token-interval-ms 50 --output-tokens 4 --capacity 2
```

另一个终端（当前核心未实现前不要当作成功命令）：

```powershell
python -B benchmarks/replayer.py --trace benchmarks/trace-demo.jsonl --endpoint http://127.0.0.1:8001/v1/chat/completions --output benchmarks/my-sequential-results.jsonl
```

CLI 完整重放且全部成功退出 0；完成但有请求失败退出 1；配置/输入错误或核心未实现退出 2。读时限是 socket I/O 上限，不是端到端 deadline。预热为 0 的本次功能例子不得解释为稳态 GPU 性能。

学习追问：为什么保留两个 request ID？为什么 503 后还要继续？为什么计划间隔 100 ms 不等于这个重放器施加 10 请求/s？为什么 timeout 后下一个请求可能是 429？

## 最新验收

用户补全measurement、结束时刻、逐请求结果和counts返回后，实际文件及CLI全部通过。已用run_m0_baseline.py实际运行正常3轮与4种异常场景，7轮共56请求，完整配置与结果见 [首轮记录](../benchmarks/results/m0-sequential-20261208/README.md)。此前未实现说明为过程记录，当前核心已完成。
