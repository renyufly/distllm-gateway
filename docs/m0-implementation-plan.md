# M0.1 HTTP 脚手架实施计划

日期：2026-12-08。依据：[Architecture.md](Architecture.md) 第 5.1/5.10 节与 [design.md](design.md) M0.1。

用户已要求开始实现；导师在当前会话执行脚手架，用户参与 SSE 核心循环，不另行请求重复批准。

## 范围与文件

- workers/mock/server.py：标准库 HTTP 服务、MockConfig、输入校验、固定普通响应。create_server(config, port=0) 返回尚未启动的本机 HTTPServer，供 CLI 和真实网络测试共用。
- workers/mock/test_server.py：unittest + http.client 验收真实 HTTP 行为，失败测试先于实现运行。
- workers/mock/request.json、README.md：可直接复现的请求与 SSE 学习任务。
- .gitignore：仅忽略 Python 缓存与本地虚拟环境。
- 更新设计、架构状态、进度及实验记录。

## 当前切片的约束

Python 标准库，无新依赖；仅监听 127.0.0.1；POST /v1/chat/completions；model 固定 mock-model；messages 为非空纯文本消息列表；仅接受 model/messages/stream。未知字段显式拒绝，stream 默认 false。stream=true 暂回 501，不视为 M0.1 完成。

请求 body 上限 16 KiB；读写 socket 超时 5 秒；要求单一 Content-Length，不支持 Transfer-Encoding；非 JSON Content-Type 返回 415，缺长度 411，超限 413，其他非法输入 400。路径不存在返回 404。HTTP/1.0 关闭连接界定生命周期，真实连接复用留给 M1。

MockConfig：ttft_ms 与 token_interval_ms 为 0..5000 的整数，output_tokens 为 1..128 的整数，总模拟等待不超过 30000 ms。普通响应等候 ttft_ms + (output_tokens-1)*token_interval_ms，固定内容为 mock_0 mock_1 …；这些片段是模拟 token，不提供虚构真实 tokenizer usage。

## 步骤与验收

- [x] 编写测试：普通响应结构/内容/唯一请求 ID；真实等待；输入类型/未知字段；body/长度/编码边界；显式 501；错误不反射敏感正文；配置边界。
- [x] 运行 python -m unittest discover -s workers/mock -p test_*.py -v，确认因缺少服务实现而不能通过，保留实际结果。
- [x] 实现最小 HTTP 脚手架，让上述测试通过。
- [x] 用 curl.exe + request.json 实际调用 CLI 启动的服务，检查 JSON 与 501；关闭自己启动的进程。
- [x] 自查输入、连接关闭与资源回收；更新文档与真实验证结果。不自动提交或推送。
- [x] 用户下一项：实现 handle_stream 的 header、首段等待、事件空行边界、每段 flush、结束事件与唯一 [DONE]，再增加 SSE 内容一致性和时间线测试。

## 审查重点与执行记录

重点覆盖：JSON 顶层非对象；布尔值误当整数；重复/异常长度与不支持的传输编码；输入回显泄露；不可控配置等待。测试必须穿过实际 HTTP 接口，不检查源码文本。

仓库无 HEAD，不具备 worktree 基点；保留未跟踪文件，不自动制造初始提交。隔离分支可用时在 codex/m0-mock 开发。实际执行结果追加在 progress.md 与 experiments.md。

执行记录：分支切换因 .git 写权限失败，仍为 main，保留修改但不提交。单测最初缺模块；实现后 sandbox socket 被拦截；获准在沙箱外运行后 8 项通过，CLI/curl 冒烟通过。只完成导师脚手架任务，用户 SSE 实现待验收。

后续验收：用户修正 SSE 后，导师补充验收测试，全套 10 项通过，CLI/curl -N 通过。M0.1 功能切片完成；下一项见 m0-capacity-task.md，整个 M0 仍未完成。
