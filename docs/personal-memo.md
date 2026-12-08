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



`[DONE]` **并不是 SSE 标准协议规定的结束标记，而是 OpenAI Chat Completions 等兼容接口定义的应用层结束标记。**

```
data: {"choices":[{"delta":{"content":"Hello"}}]}
data: {"choices":[{"delta":{"content":" world"}}]}
data: {"choices":[{"delta":{"content":"!"}}]}
data: {"choices":[{"delta":{},"finish_reason":"stop"}]}

data: [DONE]
```

客户端依次收到：

| 事件 | 内容                | 含义                 |
| ---- | ------------------- | -------------------- |
| 1    | Hello               | 增量文本             |
| 2    | world               | 增量文本             |
| 3    | !                   | 增量文本             |
| 4    | finish_reason: stop | 模型正常停止生成     |
| 5    | [DONE]              | 整个应用层事件流结束 |

注意，每一个 SSE 事件后面的空行 `\n\n` 是 SSE 事件的分隔符

- 如果仅仅依赖连接结束，应用层不一定能准确判断模型是否完成了生成。而 `[DONE]` 提供了一个明确的应用层结束信号。

| 机制              | 所属层次          | 含义                   |
| ----------------- | ----------------- | ---------------------- |
| `finish_reason`   | LLM 应用层        | 模型为什么停止生成     |
| `[DONE]`          | LLM 应用层        | 整个事件流结束         |
| `io.EOF`          | Go I/O 层         | 当前数据流已经读完     |
| `ErrAbortHandler` | Go HTTP Server 层 | 异常中止当前 HTTP 响应 |

常见的 `finish_reason`：

| 值               | 含义               |
| ---------------- | ------------------ |
| `stop`           | 模型正常停止       |
| `length`         | 达到生成长度限制   |
| `tool_calls`     | 模型生成了工具调用 |
| `content_filter` | 内容被过滤         |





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

结果在 benchmarks\results

benchmarks\results\m0-sequential-20261208\README.md

# M1

## M1.1 **单后端 Go 非流式代理**

- 继承请求 Context 能让取消信号控制上游请求生命周期
- **只支持非流式、单 worker**

**把普通 JSON 请求转发给固定 worker，再把结果返回给客户端**。

```
Python client → Go Gateway → mock worker
              ←           ←
```

- 生成内容的仍然是 worker；网关负责接收、检查、转发和处理网络错误。

| 文件                               | 职责                                                         |
| ---------------------------------- | ------------------------------------------------------------ |
| `cmd/gateway/main.go`              | 程序入口：读取启动参数、创建共享 HTTP Client、启动与关闭服务 |
| `internal/gateway/handler.go`      | **处理 HTTP 请求**：校验输入、调用转发方法、返回错误         |
| `internal/gateway/handler_test.go` | 验证请求校验、转发、错误状态、资源关闭和取消传播             |

- `http.Client` 是 **Go 网关内部向 worker 发请求的工具**

```
请求进入 :8080
    ↓
ServeHTTP()
  检查路径、POST、Content-Type
  限制请求体大小
  检查 JSON 和 stream 字段
    ↓
forwardJSON()       ← 现在要实现这里
  向固定 worker 发请求
  读取 worker 响应
  返回原状态和响应内容
```

> | 对比维度       | net/http         | Gin          | Chi          |
> | -------------- | ---------------- | ------------ | ------------ |
> | 类型           | Go 标准库        | Web 框架     | 轻量路由库   |
> | 外部依赖       | 无               | 较多         | 少           |
> | 路由管理       | Go 1.22 后较完善 | 完善         | 完善         |
> | JSON 参数绑定  | 手动             | 内置         | 手动         |
> | 参数校验       | 手动             | 内置支持     | 手动         |
> | SSE 流式响应   | 原生支持         | 支持         | 原生支持     |
> | 反向代理       | 原生支持         | 可集成       | 原生集成方便 |
> | 底层 HTTP 控制 | 直接             | 通过封装层   | 直接         |
> | 标准库兼容性   | 原生             | 需要部分适配 | 原生         |
> | 框架耦合度     | 低               | 相对较高     | 低           |
> | CRUD 后端      | 适合             | 非常适合     | 适合         |
> | LLM 网关       | 非常适合         | 适合         | 非常适合     |
>
> - 对于 LLM 网关，模型推理时间、网络延迟、连接管理和请求处理策略通常比框架本身的路由开销更重要。
>
> - **核心网关使用** `net/http`**，路由层可以使用 Chi，暂时不必引入 Gin。**
>
> - Data Plane（数据平面） 负责真正的 LLM 请求处理，属于高频核心链路。
>
>   推荐使用 net/http 或 Chi。
>
> - Control Plane（控制平面）  负责用户、权限、配置、供应商和计费管理，属于传统后台管理系统。
>
>   这部分使用 Gin 就非常合适。

## **M1.2a：SSE 流式转发**

docs\m1-sse-task.md

```
worker 响应体 → buffer → 客户端
                  ↑
             每轮重复使用
```

```
从 worker 读一批字节
    ↓
有数据就写给客户端并 Flush
    ↓
正常 EOF？结束
其他读取错误？中止
没有错误？继续下一轮
```





# 指标

| 指标 | 全称                  | 含义                                           |
| ---- | --------------------- | ---------------------------------------------- |
| TTFT | Time to First Token   | 从请求开始到收到第一个 Token 的时间            |
| TPOT | Time per Output Token | 首个 Token 之后，平均每个输出 Token 所需的时间 |
