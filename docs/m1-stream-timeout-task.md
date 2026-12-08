# M1.2b 第一步：慢客户端写超时（待实现）

定位 P0/L4。M1.2a 的最小 SSE、首段发送、取消、异常及总超时已通过功能验收；本任务只增加下游写入保护，不增加 worker 池或重试。

## 为什么做

客户端连接还在但不继续读取时，Write/Flush 可能被阻塞。单请求同步转发提供背压，但还需要限制阻塞持续时间，避免长期占用连接、goroutine及上游资源。背压本身不等于资源泄漏。

当前 http.Client.Timeout=35s 覆盖整个上游请求，包括读取流；http.Server.WriteTimeout 是粗粒度写期限。持续有输出的长流也可能因总期限结束，这与“某次写入阻塞太久”不同。先保留已测的总上限，不直接设为0；上游读取空闲超时后续单独设计。

## 最小实现任务

1. 在 Handler 增加不可变的 streamWriteTimeout time.Duration 配置，NewHandler 初版默认5s，保持现有构造接口。先不加CLI开关；同包测试在启动服务前设置较短配置。
2. 在 SSE 的每次 w.Write(buffer[:n]) 前，用已有 ResponseController.SetWriteDeadline(time.Now().Add(h.streamWriteTimeout)) 设置新的写截止时刻。这一截止覆盖接下来的Write和Flush；下一块到来时重新设置。
3. 设置截止、Write或Flush失败时终止当前传输，仍执行defer Body.Close，不追加JSON、不重试、不新建按块goroutine。
4. 理解这是每次写操作的时间预算，不是精确的“每个字节无进展超时”。SetWriteDeadline会覆盖该响应原来的写期限；上游总超时仍保留，不能声称两个写期限自动取最小值。
5. 不改普通JSON路径，不提前加入完整空闲超时状态机。

## 验收

- 真实TCP客户端提交请求后停止读取，worker持续输出大于系统发送缓冲区的数据，确保实际形成写阻塞；仅暂停读取几个小事件不能证明超时有效。
- 在可清理的有界测试内，确认网关结束该请求、上游收到取消或连接关闭；不依赖固定平台的套接字缓冲区大小，不以这项功能测试宣称吞吐提升。
- 正常客户端仍完整收到DONE；取消、总超时前后语义、非流式回归全部通过。
- deadline须通过真实HTTP验收；httptest.ResponseRecorder不实现套接字deadline，已有受控writer测试需要显式提供SetWriteDeadline测试实现，不能忽略生产中的设置错误来迁就测试。

面试追问待作答：客户端保持连接却不读，为什么context可能还没取消？为什么每块开一个goroutine会削弱背压？为什么Client.Timeout与写期限不能互相替代？
