# M0.2b1：确定性的生成前 HTTP 故障

状态：CLI 参数传递已修正，生成前故障的全部既有 24 项测试通过，M0.2b1 功能验收完成。下一任务为 [SSE 中途截断](m0-stream-truncation-task.md)。定位 P0/L3–L4；本任务不包含流中断、超时/真实取消。

## 目标与请求例子

让 mock 能稳定模拟不可用后端，为后续 Go 代理错误转发、资源释放及故障恢复测试做准备。相同参数每次复现相同结果，先不加入随机概率。

正常模式：请求合法 → 预留许可 → 普通/SSE 生成 → finally 释放。

故障模式：请求合法 → 预留许可 → 返回 503 JSON → finally 释放。

错误输入仍为 400；许可满仍为 429；配置故障才是 503。stream=true 不意味着必须返回 200 SSE：生成前尚未提交响应时，可以直接返回完整 HTTP 错误。

## 数据结构与实现位置

1. MockConfig 末尾增加 failure_mode: str = "none"，合法值仅 "none"、"http_error"，其他值抛 ValueError。保留现有四个位置参数兼容性，不更改默认正常行为。
2. CLI 增加 --failure-mode，choices=("none", "http_error")，默认 none。将它传入 MockConfig；不支持的命令行值由 argparse 拒绝。
3. handle_completion 获取 generation_slots 成功后，进入已有 try，在普通/SSE 分流之前判断 failure_mode。
4. http_error 时调用 send_problem(503, "injected_failure", "configured mock worker failure") 并 return。已有 finally 负责 release；不要在故障分支手动再释放。
5. 不添加请求正文中的故障字段，API 子集保持原状；故障来自 worker 配置，不从用户 prompt 猜测。

关键控制流程：

```text
校验请求
非阻塞预留；失败返回 429
try:
    如果配置 http_error:
        返回 503 JSON
        return
    原来的普通/SSE 分流
finally:
    释放许可
```

不能把故障判断放在 try/finally 外：获取成功后直接 return 会泄漏名额。也不能进入 handle_stream 已发送 200 后才试图改成 503。

## 已直接写好的测试

workers/mock/test_faults.py 新增四项，保留原 19 项：

- 未知/错误类型的 failure_mode 被拒绝。
- capacity=1，普通/SSE 连续触发 503；每次返回 JSON、不伪造 SSE/[DONE]，后续请求仍是 503 而非泄漏许可导致 429。
- 故障模式下非法输入仍先返回 400；随后合法请求触发 503。
- CLI 拒绝未知故障模式，而不是不认识参数。

Observer 仅在测试 handler.finish 发出完成信号，确保真实请求 finally 已结束；没有替换信号量或 mock 故障响应。现有正常模式测试保护默认 none 的行为。

先运行测试观察缺少配置接口的失败，再按上述位置实现，最后跑完整回归：

```powershell
python -B -m unittest discover -s workers/mock -p 'test_*.py' -v
```

实现前本任务测试应失败，不能将当前阶段标为通过，也不修改测试让它跳过。目标为全部 23 项通过。

## 手动验收（实现后）

```powershell
python -B workers/mock/server.py --port 8001 --capacity 1 --failure-mode http_error
```

另一个终端连续多次调用：

```powershell
curl.exe -i --max-time 5 http://127.0.0.1:8001/v1/chat/completions -H 'Content-Type: application/json' --data-binary '@workers/mock/request.json'
```

预期每次 503 与 injected_failure，不因许可泄漏变成 429。关闭并以默认模式重启后普通/SSE 仍成功；这只是重新启动的恢复，不是已实现动态配置切换。

## 学习验收与后续

解释：400/429/503 分别表示什么？为什么故障也先获取许可？try 内 return 为什么仍会释放？为什么已输出内容后不能改成 503？

随后推进：流中途截断且不伪造 [DONE] → 客户端超时/真实断连与回收时间线 → 固定种子负载工具。取消测试需区分客户端停止等待、本机检测断连、finally 执行完成，不把注入异常当真实即时取消。

## 最新审查：CLI 参数传递遗漏

最初四项故障测试及全部既有测试均通过，但其 CLI 用例只验证非法值拒绝，不能证明合法参数传入实际服务。新增 test_cli_http_error_mode_reaches_live_worker：以 --failure-mode http_error 启动临时 CLI 并真实请求，实际得到 200 而非 503，测试失败。

根因：main 创建 MockConfig 时只传了前四项，遗漏 args.failure_mode，故配置仍用默认 none。应传入 failure_mode=args.failure_mode 后重跑全套 24 项。核心 503 分支与 finally 路径已通过测试；本次未代改用户实现，临时子进程均已清理。

后续复测：用户已补 failure_mode=args.failure_mode，并整理了配置校验位置与字段名；24 项全部通过。上述记录保留为已解决问题的过程，不代表当前阻塞。
