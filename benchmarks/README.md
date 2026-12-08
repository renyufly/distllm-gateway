# M0.3a 单请求客户端

单请求普通/SSE 分类和测量、固定种子 trace 已通过验收；顺序重放器输入输出脚手架已写，replay_requests 核心循环待用户完成。尚无并发负载或 benchmark 基线。

## 普通请求

在仓库根目录启动 mock：

```powershell
python -B workers/mock/server.py --port 8001
```

另一个终端运行：

```powershell
python -B benchmarks/client.py --endpoint http://127.0.0.1:8001/v1/chat/completions --request benchmarks/request.json
```

stdout 仅输出一行结果 JSON，不含 prompt/生成内容。普通响应仅测 elapsed_ms，first_content_ms、tpot_ms 和 output_tokens 为 null，不能从完整字符串推算首 token 或真实 token 数。

成功结果退出码为 0；已分类失败为 1；非法选项为 2。read_timeout 是 socket I/O 超时，不是整个请求总 deadline，输出 timeout_kind=socket_io。

故障模式 http_error 的非 2xx 响应优先按 HTTP 错误分类，stream=true 也不尝试把 503 JSON 当 SSE 解析。只输出固定安全错误原因，不复制任意上游错误正文。

## 单请求实现与学习记录

用户已完成 client.py 的 consume_sse：复用 iter_sse_data 迭代完整事件，校验事件、计数和分类，外层负责连接清理。实现推导见 [M0.3a 任务](../docs/m0-client-task.md)。CLI 的过时未实现提示已移除。

分帧上限为单事件 64 KiB、总响应 1 MiB；超限为协议/资源错误。分帧函数支持 CRLF、注释和多行 data，并丢弃 EOF 前未以空行结束的事件；EOF 最终应由消费函数判定为未完成。

## 验收

从仓库根目录分别运行两个测试套件（仅运行 worker 套件不会覆盖新客户端）：

```powershell
python -B -m unittest discover -s benchmarks -p 'test_*.py' -v
python -B -m unittest discover -s workers/mock -p 'test_*.py' -v
```

当前 benchmarks 31 项（客户端16 + trace7 + 重放器8）：27 通过，4 项重放循环未完成（含子用例报告1 failure、5 errors）。worker 33 项此前通过，重放器本次尚未改动其实现。CLI 测试使用独立临时请求，不依赖用户正在编辑的 worker 请求示例。

## 合成 trace（不发送请求）

```powershell
python -B benchmarks/trace_generator.py --count 8 --seed 42 --shared-ratio 0.5 --interval-ms 100 --output benchmarks/my-trace.jsonl
```

首行为 metadata，后续为请求。--output 拒绝覆盖已有文件；默认省略 --output 则写 stdout。示例 [trace-demo.jsonl](trace-demo.jsonl) 已生成，不需重写。

共享比例指请求分组，按字符构造前缀，不是 token/KV 命中率。arrival_offset_ms 只是计划偏移。下一步 [顺序重放任务](../docs/m0-trace-task.md) 才调用客户端保存实际结果，当前不能据此报告到达率、吞吐或分位数。

## 顺序重放器任务

[M0.3c 任务](../docs/m0-replay-task.md) 集中在 replayer.py 的 replay_requests：调用 run_request，记录相对时刻、原 trace ID 与完整测量结果，累计 STATUSES 数量。不要另写网络逻辑或按计划偏移 sleep。

脚手架已负责全量 trace 校验、运行头/汇总、参数检查与拒绝覆盖。核心函数当前明确抛 NotImplementedError，结果可能只有 metadata，不能把它当成功结果。完成核心后两套共64项应通过，再保存真实顺序重放数据。
