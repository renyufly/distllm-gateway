# M0.3a：单请求测量客户端

状态：下一项用户实现任务，尚未编写客户端。前置：mock 普通/SSE、容量、503、截断及客户端超时/关闭后的最终回收验收已通过；不代表即时取消或性能基线完成。定位 P0/L3。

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
