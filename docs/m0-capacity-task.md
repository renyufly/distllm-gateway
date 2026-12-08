# M0.2a：并发容量与资源释放

状态：用户已修正 capacity=0 校验，M0.2a 的 19 项测试全部通过；下一项为 [M0.2b1 故障注入](m0-failure-task.md)。定位：P0/L3–L4；前置为已通过的 M0.1 普通/SSE 功能验收。

## 为什么做

当前每个 HTTP 请求都可进入生成等待，服务没有生成并发上限。先模拟真实 worker 的有限接收能力，后续 Go 网关才能测试容量预留、背压与过载拒绝。

例子：capacity=2，A/B 正在生成，C 立即收到 HTTP 429；A 完成后 D 可以成功。此步不排队，不等待信号量，不重试。容量保护普通响应和 SSE，两种模式共享同一池。

## 设计与取舍

推荐 Python 标准库 threading.BoundedSemaphore，避免自己写非原子的“先检查计数，再增加”。capacity 个许可代表可同时处于生成/发送阶段的请求数；acquire(blocking=False) 将检查与扣减原子化，满额立即失败。BoundedSemaphore 可发现超过初始值的重复 release，但仍须靠正确的请求所有权避免逻辑错误。

不新增独立 inflight 计数作为第二份权威状态，不读取信号量私有字段。此步仅限制通过校验后生成中的请求；ThreadingHTTPServer 仍会为请求建立线程，慢读连接/HTTP 线程数不是本许可池能完全保护的，需后续单独限制或替换服务实现，不能宣称已完成全局资源保护。

## 要修改的位置

1. server.py：导入 threading；MockConfig 增加 capacity: int = 2，要求为 1..1024 的整数，拒绝 bool。
2. MockHTTPServer.__init__：每个 server 实例创建一次 BoundedSemaphore(config.capacity)，例如命名为 generation_slots；不能在每个请求里创建独立池。
3. CLI：增加 --capacity，默认 2，将参数传给 MockConfig；保留现有三项位置参数的兼容性。
4. handle_completion：完成全部 JSON/字段校验后、发送任何生成响应头或 sleep 前，尝试获取 generation_slots。
5. 获取失败：发送 429，code=worker_overloaded，立即 return；失败的请求没有许可，不应 release，也不要编造 Retry-After。
6. 获取成功：将普通/SSE 两种响应分支都放进同一个 try/finally；finally 中 release。现有正常响应代码可提取为 handle_non_stream，避免深层缩进，但不要改变返回内容。

控制流程为：

```text
解析并校验请求
如果非阻塞预留失败：
    返回 429
    退出
try：
    根据 stream 发送普通响应或 SSE
finally：
    释放本请求持有的许可
```

关键点：分支中的 return 不会跳过 finally；write 抛出的 OSError 也会先走 finally，再由 do_POST 处理。不能只在成功路径 release，也不能在请求还没发送完时提前 release。time.sleep 期间发现取消的及时性没有因此解决，需留到取消任务测量。

## 测试与验收（实现时先写失败测试）

容量测试已单独放入 workers/mock/test_capacity.py，保留 test_server.py 的 10 项回归测试，避免继续扩张单文件。以下为验收要求：

- 配置：capacity=0、负数、True、超过上限时拒绝；有效配置可启动。
- 过载：capacity=1，A 使用 SSE，先读到 A 的 200 header 作为已进入生成的同步点；A 的首段等待配置得足够长，B 此时请求应立即收到 429、worker_overloaded。
- 释放：读完 A 的 [DONE] 后等待服务端返回中的极短清理竞争，随后 C 可以成功；只在这个已知清理窗口允许有截止时间的小幅重试，不能用反复重试掩盖正常过载断言。
- 共享：A 为 SSE 时 B 的普通请求也被拒绝，反向也要验证；测试协调可用独立客户端线程与事件，不靠随意 sleep 猜测状态。
- 异常释放：在受控测试 handler 中注入生成/发送 OSError，使其跨过真实许可的 acquire/finally；随后新请求可成功。另保留真实断连集成检查，不能把注入异常等同于已验证即时取消。
- 无效请求：返回 400 后正常请求仍可获取许可；无效请求不应占用生成池。

运行：python -B -m unittest discover -s workers/mock -p 'test_*.py' -v。当前环境本机网络测试可能需要获准的沙箱外执行；未运行不写通过。

验收追问：为什么不能 if inflight < capacity 后直接 inflight += 1？信号量为什么要属于 server？为什么获取失败的请求不能 release？为什么 finally 不能保证 sleep 中的客户端取消会立即释放？

## 后续顺序

容量通过后继续 M0.2b：可复现的失败/超时/流中断注入与取消回收；再实现固定种子负载生成器和直连基线。此任务不启动 M1 网关，也不引入排队系统。

## 当前验收记录

新增 9 项容量测试：配置上下界、CLI 参数传递、两种模式共享/过载、成功释放、容量 2 接收两请求并拒绝第三个、无效请求不改变许可、响应提交前后 OSError 释放、worker 池独立。全部通过真实 HTTP 和生产信号量；测试中的 Event gate 只协调生成时机，不替换 acquire/release。

唯一失败：MockConfig.__post_init__ 的 lower 仅为 output_tokens 设为 1，capacity 仍允许 0。用户应将 capacity 纳入下界为 1 的字段后重跑全套。本次未修改业务代码，未声称新增测试先于用户实现编写。

异常释放采用测试 handler 注入 ConnectionResetError，覆盖真实 finally 路径；未把该测试当成真实客户端断连或即时取消实测。后两项留待 M0.2b。

后续复测：用户将 capacity 纳入下界为 1 的字段后，既有 19 项全部通过。以上失败记录保留为修正过程，不代表当前容量状态。
