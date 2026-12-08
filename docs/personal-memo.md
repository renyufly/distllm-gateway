# 个人实施纪录

> Agent不得修改此文档。

# M0

## M0.1 

**做一个不运行模型、但能模拟 LLM 返回行为的 HTTP 服务，作为后续 Go 网关的测试后端。**

服务端 mock worker，它负责模拟生成内容。（模拟LLM 生成并返回内容）

例如，配置“首段等待 200 ms、后续间隔 50 ms、输出 4 段”，它就能模拟模型先等待、再逐步输出内容的过程。以后加入网关，我们可以比较直连和经过网关的表现，检查是否出现缓冲、延迟或断流。

| 部分         | 行为                                         | 当前状态               |
| ------------ | -------------------------------------------- | ---------------------- |
| 普通响应     | 等全部模拟内容生成完，一次性返回 JSON        | 已实现并测试           |
| SSE 流式响应 | 首段等待后逐段发送，每段及时 flush，最后结束 | workers\mock\README.md |

任务是补全 `handle_stream`

当前 SSE 的完整流程是：**客户端提交一个 JSON 请求，服务端返回一次 HTTP 响应头，然后在同一个响应体里持续发送事件，最后结束连接。**

```sh
客户端 POST，stream=true
        ↓
do_POST()
        ↓
handle_completion()
  检查路径、长度、Content-Type
  读取并解析 JSON
  校验 model/messages/stream
        ↓
handle_stream()
  发送响应头
  等待首段
  逐段发送内容事件
  发送结束事件
  发送 [DONE]
        ↓
关闭连接
```

请求头是 `Content-Type: application/json`。`stream=true` 表示希望服务端以流式方式返回。

- 整条流只发送这一份 HTTP 响应头。客户端知道响应开始了，但还没有收到有效生成内容，所以还不算 TTFT。
- 客户端从发起请求到收到这个首个非空内容事件的时间，才是本 mock 的 TTFT。
- 不能调用 `send_json()`，因为它会再次写 HTTP 响应头。
- 客户端按空行解析事件，再将 `delta.content` 拼接成。

结束需要**发送两个结束信号**：

- 先发送结束原因
- 再发送流终止标记

## **M0.2a：并发容量限制**

给 mock worker 加一个**“最多同时处理几个生成请求”的限制**

```
请求 A → 正在生成
请求 B → 正在生成
请求 C → 名额已满，返回 HTTP 429
```

A 或 B 结束后释放名额，下一个请求才可以进入。普通响应和 SSE 都占用名额，SSE 要等整条流发送结束才释放。

docs\m0-capacity-task.md

## **M0.2b1：模拟生成前失败**

给 mock worker 加一个**“故意返回错误”的开关**，模拟真实推理后端暂时不可用。

让 worker 能稳定返回 503，后续用于验证 Go 网关如何处理上游错误。

docs\m0-failure-task.md

## **M0.2b2：SSE 中途截断**

例如原本输出 4 段，现在配置只发 2 段：

```
HTTP 200
mock_0
 mock_1
关闭连接，不发送 stop 和 [DONE]
```

目的是让后续网关识别：**HTTP 200 不等于生成成功，部分输出后也可能失败。**

docs\m0-stream-truncation-task.md

## **M0.3a：单请求测量客户端**

benchmarks\client.py

做一个**“会测量、会判断结果的客户端” ** （客户端负责调用之前的 服务端mock）

- 模拟最终用户发起请求，同时记录延迟、输出数量和请求结果。
- 之后还能用相同请求分别直连 worker、经过网关，比较网关开销

```
测量客户端（Python）→ Go Gateway → mock / vLLM worker
```

并回答：

- 请求最终成功了吗？
- 多久收到第一段有效内容？
- 后续输出的平均间隔是多少？
- 是后端报错、流中断、超时，还是客户端主动取消？

```
读取事件
  ├─ 有效内容 → 更新计数和时间 → 继续
  ├─ finish   → 记录已结束     → 继续等 DONE
  ├─ 合法 DONE → success      → 返回
  ├─ 达到取消数量 → cancelled → 返回
  ├─ 非法数据 → 抛异常        → 外层记 protocol_error
  └─ 提前 EOF → truncated
```

## M0.3bc：固定种子请求 trace&顺序重放器

docs\m0-trace-task.md

**把已经生成的请求清单，真正发送给 mock worker，并保存每个请求的测量结果**

有两个工具：

- **trace 生成器**：负责准备固定的一批请求。
- **`run_request()`**：负责发送一个请求，判断结果并测量耗时。

“顺序重放”就是把它们接起来：

```
读取 trace
    ↓
取出请求 1 → 调用 run_request() → 保存结果
    ↓
取出请求 2 → 调用 run_request() → 保存结果
    ↓
直到全部完成

trace 请求清单 → 重放器 → client.run_request() → worker
                    ↓
               结果 JSONL
```

区别是：

- **client**：发送并测量一个请求。

- **重放器 (Trace Replayer)**：读取请求清单，多次调用 client，保存每次结果。

  > 以后增加并发，也主要修改重放器，client 继续负责单请求的协议、分类和测量

  > - **Trace**：记录下来的一系列请求及其顺序、时间等信息。
  > - **Replay**：按照这些记录，再执行一遍。**重复执行同一批请求**
  > - **Replayer**：负责执行这个过程的工具

benchmarks\replayer.py

把**“测一个请求”扩展成“按清单测一批请求”**。

已有的 `client.run_request()` 负责单个请求。

要写的循环负责：

```
从 trace 取出请求 1 → 调用 client → 保存结果
从 trace 取出请求 2 → 调用 client → 保存结果
……
最后统计各类结果的数量
```

例如，清单有 8 个请求，结果文件就应保存 8 条请求结果，并汇总：

```
成功：6
HTTP 错误：1
超时：1
```

> 后续就能用同一批请求分别测试直连 worker、Go 网关和不同路由策略。

## M0 **mock 顺序实验**

benchmarks\results\m0-sequential-20261208\README.md

# M1

