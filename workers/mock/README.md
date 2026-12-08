# M0.1：本地 mock worker

仅模拟 HTTP completion，不加载模型、不计算真实 token 或 KV Cache。依赖 Python 标准库，仅绑定 127.0.0.1。普通 JSON、SSE 与生成并发容量已通过功能验收。严格取消和可配置故障注入尚未实现，不作为高并发服务器或性能成果。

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

测试通过真实本机 HTTP 请求检查普通响应、配置等待、输入校验、请求长度边界、SSE 内容/结束语义、单 token 边界和逐段到达时间，不要求外网/GPU。test_server.py 的 10 项与 test_capacity.py 的 9 项均通过；test_faults.py 已加入下一任务的 4 项测试，因故障功能未实现而未通过。当前共 23 项，19 项通过；整个 M0 尚未完成。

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

## 下一项：M0.2b1 生成前 503

按 [故障任务说明](../../docs/m0-failure-task.md) 增加 failure_mode 配置与 CLI，以及预留成功后 try 内的故障分支。test_faults.py 已写好并确认当前缺少该能力，不要跳过测试或将红色测试当成既有功能退化。
