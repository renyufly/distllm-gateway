# M0.1：本地 mock worker

仅模拟 HTTP completion，不加载模型、不计算真实 token 或 KV Cache。依赖 Python 标准库，仅绑定 127.0.0.1。普通 JSON、SSE、生成容量、503 与流截断已通过现有验收；真实客户端超时/关闭后最终回收已验证，即时取消尚未实现。不作为高并发服务器或性能成果。

## 启动与普通请求

在仓库根目录的 PowerShell 中启动：

```powershell
python -B workers/mock/server.py --port 8001 --ttft-ms 200 --token-interval-ms 50 --output-tokens 4
```

保持该终端运行，在另一终端调用（使用 curl.exe，避免 PowerShell 别名）：

```powershell
curl.exe --fail-with-body --max-time 5 http://127.0.0.1:8001/v1/chat/completions -H 'Content-Type: application/json' --data-binary '@workers/mock/request.json'
```

预期 content 为 `mock_0 mock_1 mock_2 mock_3`。普通响应等候配置推导的 350 ms 后一次性输出；这不意味着已测得客户端 TTFT=350 ms，非流式客户端只能看到完整结果到达时间。Ctrl+C 停止服务。

仅支持 model/messages/stream；未知参数会显式拒绝，不能作为完整 OpenAI API 替代。model 固定 mock-model，messages 为非空列表，消息只接受 system/user/assistant 角色和字符串 content。请求最大 16 KiB，必须带 Content-Length，不支持 chunked 请求上传。

配置限制：两类延迟各为 0..5000 ms 整数，输出为 1..128 个模拟 token，总模拟等待不超过 30 秒。--capacity 默认 2，合法范围为 1..1024。生成并发超额返回 429；读写 socket 超时 5 秒，不会中断 time.sleep，等待中的客户端断连需后续专门处理。生成许可不限制 HTTP 线程总数，勿用于高并发性能结论。

## 运行当前验收测试

```powershell
python -B -m unittest discover -s workers/mock -p 'test_*.py' -v
```

测试通过真实本机 HTTP 请求检查普通/SSE、容量、503/截断及真实客户端超时/关闭后最终回收，不要求外网/GPU。当前 33 项全部通过；包含 CLI 显式/默认截断数量。取消观测只保证这些有界配置下最终回收，不保证立刻停止生成。负载基线尚未完成。

## 已实现：handle_stream 流程复习

学习目标为 P0/L3：理解发送响应头、发送有效内容、flush 与完成请求是不同事件。用户已实现 server.py 中的 handle_stream，复用 `self.server.config` 和 `config.tokens()`；以下保留实现流程用于复习。

执行顺序：

1. 创建本请求共用的 id、created 与 model，发送 200，设置 Content-Type 为 text/event-stream、Cache-Control 为 no-cache、Connection 为 close，结束响应头；不要为未知长度的流填写整个响应 Content-Length。
2. 等待 ttft_ms，再发送首个非空内容事件。模拟片段来自 config.tokens()，片段内自带后续空格，不能额外拼空格。
3. 后续每个片段发送前等待 token_interval_ms；每个事件后立即 flush，不能等全部片段生成完再写。
4. 内容事件的 object 为 chat.completion.chunk，choices[0] 包含 index=0、delta.content 与 finish_reason=null。事件格式如下，JSON 后必须有两个换行：

```text
data: {"id":"...","object":"chat.completion.chunk","created":0,"model":"mock-model","choices":[{"index":0,"delta":{"content":"mock_0"},"finish_reason":null}]}

```

5. 发送 delta={}、finish_reason="stop" 的结束事件，最后发送 `data: [DONE]\n\n` 并 flush；同一请求的 id/created 保持一致。`\n` 在此表示真实换行字符，不能输出反斜杠加字母 n。
6. 写入断连由现有 do_POST 的 OSError 收尾处理；此阶段不要添加自动重试或伪造完成事件。

可以先把 JSON 编码成 UTF-8 bytes，再写入 self.wfile；HTTP 字节流没有一次 write 对应一次网络包的保证，flush 也不保证客户端立即显示。

手动验证：将 request.json 的 stream 改为 true，用上面的 curl 命令加 `-N` 观察逐段出现。旧 501 测试已替换为真实 SSE 测试，验证普通内容与流式拼接一致、结束事件及唯一 [DONE]、首内容/后续内容的时间线。

首个有效内容前收到响应头不算 TTFT；测试按空行解析 SSE，不能把 socket read 当事件。一个事件一个模拟 token 仅为这个 mock 的约定。

验收追问：为什么需要空行边界？flush 能保证什么？首内容已发出后失败为什么不能换成 500 JSON？普通响应客户端为什么不能测到真实的首 token 生成时刻？

## 已通过：M0.2a 并发容量

实现任务、临界区和测试要求见 [M0.2a 任务说明](../../docs/m0-capacity-task.md)。已有 server 级信号量、非阻塞获取与 finally 释放；capacity=0 校验已修正并通过验收。

## 已通过：M0.2b1 生成前 503

按 [故障任务说明](../../docs/m0-failure-task.md) 已完成配置入口与 try 内 503 分支。使用 --failure-mode http_error 稳定返回 503 JSON，普通/SSE 请求共用规则，finally 释放已通过验收。

## 已通过：M0.2b2 SSE 中途截断

按 [流截断任务说明](../../docs/m0-stream-truncation-task.md) 已修正：CLI 参数传递、发送数量、校验顺序与默认值。使用 --failure-mode truncate_stream --fail-after-tokens 2，stream=true 时只输出两个内容事件，无 stop/[DONE]。

## 客户端超时/关闭与下一项

test_cancellation.py 使用真实 socket，覆盖首内容前读取超时、首内容后主动关闭与普通响应头超时，检查请求最终清理后新请求恢复。当前等待不会被立即打断，通常后续写入才发现断连。

下一项见 [M0.3a 单请求测量客户端](../../docs/m0-client-task.md)，先实现准确分类与时间点，再做并发负载。
