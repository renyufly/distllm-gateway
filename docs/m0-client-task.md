# M0.3a：单请求测量客户端

状态：用户已完成 consume_sse，客户端 16 项和 worker 33 项全部通过，M0.3a 功能验收完成。下一步 [M0.3b trace](m0-trace-task.md) 已辅助实现；负载重放/基线仍待推进。定位 P0/L3，不代表即时取消或性能收益。

## 为什么先做单请求

负载工具必须先区分成功、失败、超时与取消，才能正确计算延迟和吞吐。如果将 HTTP 200、EOF 或收到过部分内容当成功，截断请求会污染后续策略对照。

这次只实现 benchmarks/client.py 的单请求客户端和一行 JSON 结果，不写并发调度、到达率、百分位汇总或绘图。固定种子 trace 与开放环/闭环工具在后续小任务加入。

## 结构与调用链建议

建议函数：run_request(endpoint, payload, *, read_timeout_s=5.0, cancel_after_tokens=None) -> dict。使用标准库 http.client/json/time，或者项目后续明确采用的已有依赖；默认不增加下载依赖。

流程：记录单调开始时间 → 发送请求 → 读取 HTTP 状态 → 普通 JSON 或逐事件解析 SSE → 更新观测时间点 → 分类终态 → finally 关闭 response/connection → 返回结果。

read_timeout_s 是网络读取等待上限，不是端到端 deadline；结果必须注明这一语义。禁止只设置它却声称限制了整个请求时长。完整总时限在引入负载调度时另行确定。

SSE 按空行结束一个事件，识别 data 行，网络 read/chunk 不能直接当事件。限制单事件大小与总响应规模，不缓存完整长流。mock 仅支持一个 choice 的文本输出。

## 结果字段与分类

| 字段 | 口径 |
|---|---|
| request_id | 客户端生成的关联 ID，不含 prompt |
| status | success/http_error/truncated/timeout/cancelled/transport_error/protocol_error |
| http_status | 已获得状态时填数值，否则 null |
| elapsed_ms | 客户端发起到本次客户端处理结束 |
| first_content_ms | SSE 首非空 delta.content 到达时间相对发起；未观察到或非流式为 null |
| output_tokens | 当前 mock 的非空内容事件数；标注 simulated token，不假冒真实 tokenizer 数 |
| tpot_ms | 至少两个模拟 token 时 (last_content-first_content)/(count-1)，否则 null |
| done_received | 是否实际收到 [DONE]，不能推断或补造 |
| error_code | 有界固定原因，不记录原始正文、密钥或任意异常敏感内容 |

分类规则：

- 非 2xx 返回 http_error，保留 HTTP 状态与安全的 error code；503 不尝试按 SSE 解析。
- SSE 只有合法的完成事件和 [DONE] 才算成功；EOF 前未收到它们为 truncated，HTTP 200 不改变该结论。畸形 JSON/非法事件结构为 protocol_error。
- 网络读取超时为 timeout，并主动关闭本地资源；不等于 worker 已取消。
- 到达 cancel_after_tokens 后由本客户端明确停止读取并关闭连接，记 cancelled，不把客户端决定的取消当后端故障或成功。其他输入/资源限制的主动终止使用明确错误原因。
- 连接失败、读写异常为 transport_error；与已知主动取消/超时区分。
- 普通响应验证合法 JSON/完成结构后可记 success，但无法由整包到达推算真实 TTFT/TPOT，两者为空。

当前阶段优先输出正确分类和测量字段，先不用为成功请求自动重试。尤其已经收到内容后不能重新提交再拼接结果。

## 验收路径

先为分类和测量写测试，导师可按既有协作安排辅助测试文件：

1. none 模式：普通成功；SSE 完整生成 4 个模拟 token，first_content 非空、tpot 可计算。
2. http_error：返回 http_error/503，不产生伪首内容时间。
3. truncate_stream、fail_after_tokens=2：返回 truncated/200，计 2 个模拟 token、done_received=false。
4. ttft_ms=300、读取上限 50 ms：SSE 首内容前 timeout，计 0 个模拟 token；不把 200 header 当首内容。
5. 收到两个内容事件后由客户端主动关闭：cancelled，保留已经观察到的时间和计数；单独等待服务端清理后确认后续请求恢复。
6. role/空内容/finish/[DONE] 不增加 token 计数；单 token 时 tpot_ms=null；模拟事件数口径只适用于当前 mock。

最终输出一个安全的 JSON 结果，先逐个场景验证。验收后再生成固定种子请求 trace 和负载基线，不预填性能数字。

## 已知取消局限

现有 worker 的 time.sleep 不由客户端断连立即打断。test_cancellation.py 已用真实本机连接验证最终 cleanup 和 capacity 恢复；约 201–291 ms 的本次小样本不是保证上界。负载工具记录客户端终态，worker 清理时间另记，不能混为一个“取消耗时”。

学习追问：为什么 HTTP 200 + EOF 仍可能失败？为什么客户端 timeout 后 worker 还能占名额？为什么普通响应不能准确给出 TTFT？只统计成功请求的 P99 会掩盖什么？

## 当前代码与用户实现步骤

已创建 benchmarks/client.py、test_client.py、request.json 与 README.md。导师实现 run_request 的连接管理、结果初始化、普通 JSON/HTTP 错误/超时/传输错误和 CLI；iter_sse_data 已提供有界分帧。用户本次只实现 consume_sse(response, result, started, cancel_after_tokens)，原地更新 result，不返回另一份结果、不关闭连接，也不吞掉 TimeoutError/OSError；它们由外层统一分类和 finally 清理。

建议按下列顺序完成：

1. 删除 NotImplementedError，初始化 finish_seen=False；遍历 iter_sse_data(response) 得到每个完整 data 字符串。
2. 如果 data 为 [DONE]，先设置 done_received=True（这是实际观测），再检查是否已经看到合法完成事件；没有则抛 ProtocolError，有则置 status=success 并 return。
3. 其他 data 用 JSON 解析，校验是 chat.completion.chunk、单个 index=0 的 choice、delta 为字典、finish_reason 合法。坏 JSON/结构/content 类型通过 ProtocolError 或现有 JSON 异常交给外层，不打印正文。
4. delta.content 若存在必须是字符串。只有非空字符串增加 output_tokens；role 事件、空内容、结束事件均不计数。时间在客户端读到事件时用 monotonic 记录，不使用 created 作为延迟。
5. 每个非空内容事件计算 now_ms=(monotonic()-started)*1000；首次记录 first_content_ms，增加计数后，至少两个模拟 token 时更新 tpot_ms=(now_ms-first_content_ms)/(count-1)。逐事件更新，才能在后续超时/取消时保留部分测量。
6. finish_reason 为 stop/length/content_filter 时记录 finish_seen；不得将任意非空理由当完成。结束事件之后的额外内容、重复完成等不符合当前单 choice 契约的情况可明确拒绝；不把收到 finish 单独当全部成功，仍须等 [DONE]。
7. 处理完当前事件后，若达到非空内容数量的 cancel_after_tokens，置 status=cancelled、error_code=client_cancelled，并 return。外层 finally 会关闭连接，不等待 worker 清理，也不补造 [DONE]。
8. 循环自然结束仍没成功时置 status=truncated、error_code=missing_done。HTTP 200 保留，不改为成功。只有一个 token 时 tpot_ms 保持 null。

实现时先让 success/empty-content/single-token 路径通过，再处理 truncated、cancelled 与畸形事件；首内容前 timeout 只要真正开始读取且不吞异常，外层即可正确分类。result 的 token_count_kind 固定为 mock_content_events，非流式 output_tokens 为 null。

运行 benchmarks 套件后，再运行 worker 回归；合计目标为 49 项通过。目前正常 SSE 故意以 NotImplementedError 明示未完成，不能把这些红色测试写为通过。CLI 示例见 benchmarks/README.md。

最新验收：上述待实现说明为教学过程，用户已补全函数并通过实际文件的全部 16 项客户端测试；worker 33 项复测通过。参考函数验证不再是唯一证据。新增 trace 生成器后 benchmarks 套件增加 7 项，当前两套合计 56 项通过。
