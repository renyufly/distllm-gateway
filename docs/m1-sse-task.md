# M1.2a：单后端最小 SSE 转发（功能验收通过）

2026-12-08更新：用户已完成；新增7项顶层SSE Go测试与真实Python客户端成功/截断集成通过，原非流式回归保留。下文记录原任务，下一小步见[m1-stream-timeout-task.md](m1-stream-timeout-task.md)。未报告性能或race通过。

定位：P0/L4。M1.1 已通过普通响应及 mock 集成验收；本任务开始支持 stream=true，不增加 worker 池或重试。

## 动机与调用链

普通响应可以有界读完再提交。SSE 若沿用 ReadAll，客户端会等生成结束后才看到全部输出，破坏流式体验。

请求例子：同一个 /v1/chat/completions，JSON 中 stream=true。ServeHTTP 校验原始请求 → forwardSSE → 共享 Client.Do → 上游响应头 → 循环 Read/Write/Flush → EOF 或取消 → 关闭上游 Body。

## 数据结构与取舍

- 继续复用 Handler 的固定 upstream、共享 client 和请求 context。
- 新函数签名：func (h *Handler) forwardSSE(w http.ResponseWriter, r *http.Request, body []byte)。先创建函数，再将 ServeHTTP 的 stream=true 分支改为调用它并 return；保留非流式分支。
- 使用固定 32 KiB []byte 缓冲区，不累计完整输出。一次 Read 可能只有半个事件或多个事件；HTTP 分块、读取块、SSE 事件、模型 token 不能等同。
- 字节透传，不解析生成内容、不重写事件、不补 [DONE]。客户端已有 SSE 解析与截断检测逻辑。
- 使用 http.NewResponseController(w).Flush() 及时推动下游发送并检查错误；flush 不保证客户端立刻收到或立即显示。
- 同步 Write 让慢客户端对上游读取形成背压，不添加无界 channel 或每块新 goroutine。
- 当前 35s Client.Timeout 和 Server.WriteTimeout 仍是粗粒度有界保护，仅用于最小 mock 演示。流式读取/写入空闲超时、慢客户端和完整取消验收放在 M1.2b，不宣称 M1 已全部完成。

## 小型实现任务

1. 类似 forwardJSON 创建携带 r.Context() 的 POST，保留原始 body，设置 Content-Type，再调用共享 client；成功拿到响应后立即 defer Body.Close。
2. 上游非 2xx 时，有界读取并返回原状态和错误体，不重新发起请求。可抽取现有普通响应写回逻辑复用，但不可调用 forwardJSON 再请求一次。
3. 成功响应先校验 Content-Type 为 text/event-stream（用 mime.ParseMediaType 兼容参数）；类型不符时在提交前返回 502。
4. 设置下游 Content-Type: text/event-stream、Cache-Control: no-cache，写入上游成功状态码。不要复制上游 Connection、Transfer-Encoding、Content-Length。
5. 循环读取：先处理 n > 0 的字节，检查 Write 和 Flush 错误，再处理读取错误。Read 可以同时返回 n > 0 和 io.EOF，不能丢掉最后的数据。
6. EOF 结束；客户端取消或写失败时退出并关闭上游 Body。提交后的上游异常不能调用 writeError 改状态码或把 JSON 错误追加到 SSE；需要终止传输。明确区分正常 EOF 和读取异常，后者可使用 net/http 的 ErrAbortHandler 终止响应。

## 验收安排

实现时新增独立 SSE Go 测试，不删除既有非流式断言。集成脚本目前的 stream=501 用例届时替换为真正的流式验收。

- 第一个事件在上游结束前已到达客户端；测试用同步信号阻止后续输出，不靠很窄的 sleep 时间断言。
- SSE 字节跨 Read 边界后仍原样到达，保留 [DONE]；同时覆盖 n>0 与 EOF。
- stream=true 的上游 503 仍返回普通 JSON 503；错误 Content-Type 在提交前返回 502。
- 用现有 Python 客户端通过网关识别 success 与 truncated，网关不凭空补结束标记。
- 下游断连能取消上游；超时或异常发生在提交前后分别验证，提交后不追加 JSON。
- 原7项Go测试、非流式集成回归与新SSE测试通过后，再进入M1.2b的慢客户端与超时细化。

面试验收待作答：为什么只 Write 不够？为什么不能将一次 Read 当成一个 token？为什么输出首个 token 后不能透明重试？
