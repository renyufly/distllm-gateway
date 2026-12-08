# M0.2b2：SSE 中途截断

状态：三处核心问题已由用户修正并通过原 29 项测试；导师补默认值回归并将 CLI 默认截断数对齐为 1，全部测试现为 33 项通过（含真实超时/关闭观测）。定位 P0/L3–L4；不包含 TCP RST、随机故障或即时取消保证。下一项见 [单请求测量客户端](m0-client-task.md)。

## 为什么做

真实后端可能已发送 200 和部分内容后失败。后续 Go 网关与负载工具必须将其识别为未完成，不能补造 [DONE]、返回第二份 JSON 错误或透明重试已输出内容的请求。

例子：output_tokens=4、fail_after_tokens=2，只输出 mock_0 和空格+mock_1，再关闭响应。不发送 stop 结束事件，不发送 [DONE]。HTTP 200 仅说明响应头成功，不能证明生成完成。当前 HTTP/1.0 按关闭连接界定 body，curl 可能正常退出，仍须检查应用层结束标记。

## 配置与兼容性

- failure_mode 扩展为 none/http_error/truncate_stream。
- MockConfig 末尾增加 fail_after_tokens: int = 1，合法整数范围 1..128，拒绝 bool；原有位置参数兼容。
- 只有 truncate_stream 模式额外要求 fail_after_tokens < output_tokens，确保确实只输出部分内容。其他模式不使用该参数的截断逻辑，既有 output_tokens=1 的正常/503 测试仍应通过。
- CLI 增加 --fail-after-tokens，更新 --failure-mode 的 choices，并把两个参数显式传入 MockConfig；避免重复遗漏 CLI 到实际配置的传递。
- truncate_stream 只适用于 stream=true。非流式请求在请求校验后、获取许可前返回 400 JSON，code=stream_required；不能静默忽略故障开关。其他无效输入仍由现有校验处理。

## 核心实现位置

在 handle_stream 的循环中，每次 send_event 成功后检查：若当前模式为 truncate_stream 且已发送数量达到 fail_after_tokens，直接 return。

注意：enumerate 的 index 从 0 开始，已发送数量是 index+1。检查必须在事件写入/flush 之后；只用 break 会落到循环后的 stop 和 [DONE]，把故障伪装成成功。

现有 self.close_connection=True 保持不变；方法返回后，handle_completion 的 finally 释放许可，再由 HTTP 生命周期关闭连接。不手动重复 release，不在终止分支调用 send_json/send_problem，不把截断检查放到只判断 http_error 的生成前分支中。

## 已写测试与验收

test_faults.py 新增 TruncatedStreamTests 四项：

1. 数量为 0、负数、bool、浮点、超过上限或不小于输出数时配置拒绝。
2. output_tokens=4，分别截断在 1/2/3 段，检查准确内容、SSE 边界、null finish_reason、无 [DONE]、无嵌入 HTTP 响应；capacity=1 连续请求证明没有泄漏名额。
3. 非流式请求明确返回 stream_required；之后流式仍可获取名额并按配置截断。
4. 以真实 CLI 启动 truncate_stream/--fail-after-tokens 2，验证两个参数确实生效。

测试中的 finish 观察只用于等待真实 finally 完成，不注入截断行为或替换信号量。保留既有 24 项正常/容量/503 回归。运行完整命令，目标为 28 项通过：

```powershell
python -B -m unittest discover -s workers/mock -p 'test_*.py' -v
```

## 实现后的手动验证

```powershell
python -B workers/mock/server.py --port 8001 --output-tokens 4 --failure-mode truncate_stream --fail-after-tokens 2
```

在请求文件中设 stream=true，然后 curl.exe -N 调用。应只看到两个内容事件并结束连接；重复请求结果一致。不要仅凭 curl 退出码或 HTTP 200 判成功。

## 面试验收与后续

解释：return 与 break 在此有何差别？为什么不发 stop/[DONE]？为什么无法改成 503？方法返回后哪个 finally 执行、谁关闭连接？客户端如何区分完成与截断？

下一小步才是真实客户端超时/断连和许可回收时间线；之后实现固定种子负载工具，区分成功、失败、主动取消与超时。worker 主动截断不是客户端取消，不能混用实验结论。

## 用户实现审查

- CLI 定义 --fail-after-tokens，但传参读取 args.failure_after_tokens，实际启动抛 AttributeError，须改 args.fail_after_tokens。CLI 默认值当前 2，需与本任务/MockConfig 的默认 1 对齐。
- send_event 后条件使用 index+1 > fail_after_tokens，会多发一段，须用 >=。return 位置和 finally 释放归属正确，但数量未达契约。
- stream_required 当前在 handle_non_stream 内，晚于容量获取；满载时返回 429 而非 400。移到请求校验成功之后、acquire 之前；不要让无效模式请求参与容量竞争。
- 导师新增满载时仍先校验 stream_required 的测试，实际复现 429 != 400。最新共 29 个测试方法，23 项通过、6 项有失败（unittest 计入子用例后报告 8 failures），尚未验收完成。未修改用户生产代码。

复测结果：上述核心问题已修正，原 29 项通过。新增默认截断数端到端测试先复现 CLI=2/约定=1，再仅将 CLI 默认值改为 1；该回归及新增真实客户端关闭测试均通过。以上失败条目为历史审查记录，当前截断功能验收完成。
