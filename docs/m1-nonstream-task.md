# M1.1：单后端 Go 非流式代理

状态：Go入口、HTTP校验和验收测试已创建，forwardJSON由用户实现，当前显式返回501。定位P0/L3–L4；这是M1第一小步，不代表完整M1完成。

## 目标与调用链

```text
Python client → Go :8080 → mock worker :8001
                           ← 普通JSON/上游错误
             ← 原状态与响应体
```

同一份请求从直连改为经过网关，后端仍执行生成。网关不生成内容、不改模型/采样参数、不实现KV缓存，不用读取prompt来做业务响应。

本步仅stream=false或省略stream；stream=true在调用上游之前明确501。之后再实现SSE逐块转发、worker池、registry与调度，不一次生成整个项目。

## 设计与取舍

- Handler仅存固定upstream完整completion URL与共享http.Client。构造后不修改，不需要为本步添加锁。
- NewHandler校验配置并复制一次Client策略，保留共享Transport；禁止自动跟随重定向，防止一次派发意外变成另一个上游请求。307/308等原响应仍可返回给客户端。
- ServeHTTP已检查路径、POST、JSON Content-Type、16KiB body上限、JSON对象与stream类型。校验时保留原始[]byte，转发时不重新序列化，避免丢失采样等字段。model/messages的服务语义暂交后端验证。
- 普通响应在1MiB上限内读完后才提交下游状态，以便读取失败时返回502/504；这是明确的非流式实现。SSE后续不能复用整包缓冲逻辑。
- Client/Transport启动时创建一次，不在每请求创建；当前Python mock使用HTTP/1.0关闭连接，不能据此证明上游连接池复用收益。复用需HTTP/1.1测试后端/真实引擎单独验证。
- 无自动重试；未收到内容不代表上游未执行。上游429/503是有效HTTP响应，不能因非2xx就改成502。

## 文件与已提供内容

| 文件 | 职责 |
|---|---|
| go.mod | module=distllm-gateway，最低Go1.22.0；实际验证工具链Go1.27.1，无第三方依赖 |
| cmd/gateway/main.go | CLI、共享Transport/Client、HTTP服务、信号与限时Shutdown |
| internal/gateway/handler.go | Handler、配置校验、ServeHTTP、固定JSON错误及待实现forwardJSON |
| internal/gateway/handler_test.go | 请求边界、真实HTTP转发/状态/重定向/取消，以及受控I/O故障验收 |

入口默认listen=127.0.0.1:8080、upstream=http://127.0.0.1:8001/v1/chat/completions。上游总时限默认35秒，本步非流式；HTTP读header为5秒、读请求为10秒，下游写总限额为上游时限+5秒。加入SSE前必须重新设计总时限/首内容/流空闲/逐次写入限制，不能直接把这些总限额当长流策略。

## 用户任务：只补 forwardJSON

方法为 func (h *Handler) forwardJSON(w http.ResponseWriter, r *http.Request, body []byte)。当前body已经校验且完整保存。

按顺序完成：

1. 删除占位501，在imports加入bytes（标准库）。
2. 用http.NewRequestWithContext(r.Context(), http.MethodPost, h.upstream, bytes.NewReader(body))创建上游请求；目标只用h.upstream，不拼接下游Host/query。检查err，失败调用writeUpstreamError并return。
3. 只设置需要的请求Content-Type。不复制下游Authorization、Cookie、Host、Connection等任意头。当前worker无需认证，真实引擎密钥以后通过明确配置处理。
4. 使用h.client.Do(upstreamRequest)。err非nil调用writeUpstreamError并return；err为nil立即defer upstreamResponse.Body.Close()。不要把非2xx状态当网络错误。
5. 用io.ReadAll(io.LimitReader(upstreamResponse.Body, MaxResponseBytes+1))读取有界普通响应。读取错误由writeUpstreamError处理；超过MaxResponseBytes时返回502的固定错误，并return。此时还没向下游提交上游状态。
6. 按允许列表复制Content-Type、Content-Encoding、Retry-After、Location响应头。缺失的头不设置；不复制Connection、Transfer-Encoding、旧Content-Length或任意上游头。响应帧长度交给Go服务器处理。
7. w.WriteHeader(upstreamResponse.StatusCode)，然后w.Write(responseBody)。顺序必须是头字段→状态→响应体；Write失败后不要再写第二份JSON错误。

writeUpstreamError已提供：下游context取消时安静结束；上游deadline/网络超时映射504，其他传输或读取失败502。只允许在下游响应尚未提交时使用。

defer相当于“函数退出时清理”，Go没有Python的try/finally。关闭响应Body是本请求的责任；不要为复用连接无限读取超过上限的响应。

## 验收

7个顶层Go测试中，配置与请求校验2项通过，转发相关5项因占位501仍失败。后者覆盖：

- 原请求bytes/未知采样字段不变，使用固定endpoint而非用户URL/Host。
- 429/503原状态、body与必要头保留；hop头不转发。
- I/O失败502、deadline504、响应1MiB上限、成功/读取失败均Close Body。
- 不自动跟随上游重定向，保留其Location给调用方。
- 真实HTTP后端观察到取消，下游handler及时退出。这个Go context测试不代表Python sleep/GPU计算即时停止。

```powershell
go test ./...
go build ./...
go vet ./...
```

本次build/vet通过，test未通过（待实现核心）。首次测试先复现NewHandler缺失，再补脚手架，未跳过测试。

go test -race ./...已尝试，但本机C编译器报cc1.exe: 64-bit mode not compiled in，race构建失败。未安装系统依赖；后续在64位兼容C工具链或Linux环境补验，不得将普通测试通过写成race通过。普通Go构建/测试可继续使用本机Go1.27.1。

实现后再启动mock/gateway，并使用benchmarks/request.json（stream=false）通过现有client验收。SSE trace-demo.jsonl此阶段不可用于成功对照，待M1.2实现SSE后才能公平复用。

## 实现后的运行命令

```powershell
python -B workers/mock/server.py --port 8001
```

```powershell
go run ./cmd/gateway --listen 127.0.0.1:8080 --upstream http://127.0.0.1:8001/v1/chat/completions
```

```powershell
python -B benchmarks/client.py --endpoint http://127.0.0.1:8080/v1/chat/completions --request benchmarks/request.json
```

当前核心占位未完成时返回501是预期未完成状态，不记录为代理成功。Go服务Ctrl+C将停止接收新请求并最多等待5秒，耗尽后关闭残余连接；尚未加入registry排空状态。

## 需要解释的原理

HTTP Handler接口的ServeHTTP(w,r)负责每个请求；(h *Handler)是方法接收者，通过h访问固定配置。http.Client是网关调用上游的客户端，不是浏览器前端；http.ResponseWriter面向下游。

验收追问：为什么不能直接拿收到的*http.Request调用Client.Do？为什么要继承r.Context？为什么503不一定有err？为什么defer放在Do成功之后？为什么读取失败前不能先WriteHeader(200)？为什么SSE不能ReadAll？

## 官方依据与后续

已按安装版本核对[Go1.27.1 net/http](https://pkg.go.dev/net/http@go1.27.1)：Client/Transport复用、Do错误/Body生命周期、NewRequestWithContext的请求生命周期、ErrUseLastResponse。Go1.22.0为本模块声明的最低语言版本，不代表本次实际测试在1.22上运行过。

本步通过后进入M1.2 SSE有界逐块转发与flush/取消/异常流，再加入静态registry、健康检查、RR/Least Inflight和原子预留。M0的独立知识验收仍保留，不因开始新模块自动记为掌握。
