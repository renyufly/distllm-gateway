# M0.3b：可复现合成请求 trace

状态：生成器已由导师辅助实现，7 项新增测试通过；与客户端 16 项、worker 33 项合计 56 项通过。只完成请求清单生成，没有发送并发负载或建立性能基线。定位 P0/L3。

## 目标与数据流程

参数 → 局部 random.Random(seed) → 确定共享组和合成文本 → metadata + request JSONL → 保存文件供不同策略复用。

同一生成器和 Python 版本、参数相同可得到相同记录；不宣称跨所有运行时版本仅凭 seed 就能字节一致。实际策略对比直接复用同一 trace 文件并记录 SHA256，不在每种策略运行前随意重新生成。

## 记录格式

第一行为 type=metadata，包含 schema_version、generator、python_version、seed、请求数、间隔、请求级共享比例、实际共享请求数/比例，以及 prefix_unit=characters、tokenizer=null。

后续每行为 type=request，包含：

- trace_request_id：确定性的请求标识，和客户端每次调用生成的 request_id 分开。
- arrival_offset_ms：从未来实验起点计算的计划到达偏移，此步只是计划，不是实际发出时间。
- shared_prefix_group：共享组为 shared，其他为 null；不是实际 KV 命中标签。
- input_chars：消息正文字符数，不含 chat template；不是 token 数。
- payload：可直接发送给 mock 的 model/messages/stream，不添加 worker 不支持的 max_tokens 等字段。

共享组使用同一段 448 字符构造前缀，其他请求使用等长独立文本，所有请求加等长不同后缀。等字符长度不保证等 token 长度/计算成本；前缀字符数是构造参数，不是最长公共前缀或真实缓存块长度。真实 M2 实验需按后端 tokenizer/template 重建或核验。

shared_count=floor(count*shared_ratio)。例如 10 请求 × 25% 只选 2 个，实际为 20%，metadata 同时报告请求比例与实现比例。请求级共享比例不能写成共享 token 比例。

## 实现与边界

benchmarks/trace_generator.py 提供 generate_trace(count=20, seed=42, shared_ratio=0.5, interval_ms=100)，返回 metadata 后跟请求的迭代器。局部 RNG 不改写全局随机状态。

限制：count 为 1..10000 整数；seed 为 0..2^32-1 整数；ratio 为有限 0..1；间隔为有限 0..3600000 ms。拒绝 bool 冒充数字。输出内容全为合成文本，不使用用户敏感 prompt。

CLI 默认写 stdout；指定 --output 时以排他创建方式写新文件，拒绝覆盖。父目录须已存在。文件输出 UTF-8/LF，记录不含动态生成时间，便于比较。异常退出后可能留有部分文件，不声称原子写入。

示例：

```powershell
python -B benchmarks/trace_generator.py --count 8 --seed 42 --shared-ratio 0.5 --interval-ms 100 --output benchmarks/my-trace.jsonl
python -B -m unittest discover -s benchmarks -p 'test_*.py' -v
```

已有 benchmarks/trace-demo.jsonl 为同参数示例，包含 1 行 metadata + 8 行请求；不要重复覆盖它。第一批只用少量请求验证字段和重放，不拿它报告稳定 P99。

## 已有验收

同种子相同记录、不同种子实际 payload 不同、局部 RNG 隔离、请求 ID 唯一、偏移序列正确、共享组数量与取整正确、字符长度一致、0/100% 共享及零间隔、非法参数、CLI JSONL 和拒绝覆盖。

## 用户下一项：M0.3c 顺序重放

先实现 replay_sequential(trace_path, endpoint, output_path)，调用已经通过验收的 run_request。先讨论再实现，不在本任务自动代写完整负载框架。

最小步骤：校验 metadata/version 与记录数 → 按文件顺序逐个请求 → 合并 trace_request_id 与客户端结果 → 每请求写一行结果 JSONL → 汇总所有终态计数。

这个版本相当于固定并发 1 的闭环功能基线：上一请求结束才发下一请求。明确不按 arrival_offset_ms 发压，不宣称开放环或 offered rate=1000/interval_ms。实际发送/完成时间另记；不同类型错误不能只统计成功。

输出使用新文件，记录 trace SHA256、运行模式、endpoint 的安全标识和完整 mock 参数；不保存真实敏感正文/API key。预热请求不混入测量窗口，时间和请求数口径需提前定义。协议失败、503、429、超时、主动取消与成功均保留结果。

顺序重放验收后，再实现有界固定并发，最后才是开放环调度；发压端限流/调度滞后必须显式记录，不能静默延迟到达并仍称开放环。M0 只有保存了直连原始结果与复现命令后才完成。

知识验收：为什么要复用同一 trace？为什么相同 seed 仍须记录代码/运行时版本？50% 共享请求为什么不等于50% token 命中？计划到达时间与实际发出时间有何区别？

## 最新实施位置

M0.3c 的精确接口、文件字段和循环步骤已写入 [顺序重放任务](m0-replay-task.md)。replayer.py 与8项验收测试已创建；4项输入/输出前置检查通过，4项循环行为待用户实现。本文 trace 生成能力已完成，不表示重放或性能基线已完成。
