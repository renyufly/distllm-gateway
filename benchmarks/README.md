# M0.3a 单请求客户端

单请求普通/SSE、固定种子trace和顺序重放均已通过验收；已保存首轮直连mock功能基线。尚无并发>1或开放环负载，不代表GPU推理成果。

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

当前benchmarks31项（客户端16 + trace7 + 重放器8）与worker33项全部通过，共64项。CLI测试使用独立临时请求，不依赖用户正在编辑的worker请求示例。

## 合成 trace（不发送请求）

```powershell
python -B benchmarks/trace_generator.py --count 8 --seed 42 --shared-ratio 0.5 --interval-ms 100 --output benchmarks/my-trace.jsonl
```

首行为 metadata，后续为请求。--output 拒绝覆盖已有文件；默认省略 --output 则写 stdout。示例 [trace-demo.jsonl](trace-demo.jsonl) 已生成，不需重写。

共享比例指请求分组，按字符构造前缀，不是 token/KV 命中率。arrival_offset_ms 只是计划偏移。下一步 [顺序重放任务](../docs/m0-trace-task.md) 才调用客户端保存实际结果，当前不能据此报告到达率、吞吐或分位数。

## 顺序重放器

[M0.3c任务](../docs/m0-replay-task.md) 的replay_requests已由用户完成：复用run_request，记录相对时刻、原trace ID与完整测量结果，累计全部终态。计划偏移只保存，不按其sleep。

外层负责全量trace校验、运行头/汇总、参数检查与拒绝覆盖。只有包含最终summary的文件才是完整运行；因异常留下的部分文件不能当完整结果。

## 首轮直连功能基线

[原始结果与分析](results/m0-sequential-20261208/README.md) 包含正常3轮、503、截断、超时和主动取消，共7轮56请求；这是固定并发1的mock小样本，不报告稳定P99或GPU收益。

复现时使用一个新目录：

```powershell
python -B benchmarks/run_m0_baseline.py --output-dir benchmarks/results/my-m0-reproduction
```

脚本保存完整mock参数、trace/源码hash和每轮原始JSONL，仅启动并关闭自己的本机进程。超时轮的2次timeout与6次429均保留，不自动重试。没有可用GPU也可运行，真实后端/并发负载以后单独验证。
