# DistLLM Gateway 设计记录

更新日期：2026-12-08。项目约束与教学协作以根目录 AGENTS.md 为准。

完整架构与模块功能入口见 [Architecture.md](Architecture.md)。本文件保留设计推导、局部方案与审查记录；具体实现变化需同步对应架构契约，不能把目标状态记为已实现。

## 目标与边界

约一个月完成可演示、可复现的 P0：HTTP/SSE 网关、后端池、Prefix-Aware 路由、SLO 准入及实验闭环。P1/P2 不阻塞 P0；mock 结果不代表真实 GPU 推理收益。核心索引、路由评分、状态机与实验分析优先由用户实现，导师解释、审查并辅助脚手架。

## 当前状态

初次检查时仓库仅有AGENTS.md。M0工程最小闭环通过64项验收并保存直连mock结果；当前M1.1已创建Go入口/HTTP校验与测试，转发核心待用户实现。用户独立知识验收仍待推进；尚无SSE代理、并发>1/开放环或真实推理结果。

## M0.1：单 worker HTTP/SSE 契约（已通过功能验收）

目标为 P0/L3：直接调用模拟后端，观察普通响应和流式响应，为 M1 判断网关是否正确转发建立参照。该 worker 不执行模型、不计算真实 KV Cache。

调用链：客户端 POST /v1/chat/completions → 校验并限制请求体 → 生成 request_id → 读取模拟参数 → 等待首段延迟 → 输出固定内容 → 正常结束或记录断连。

最小请求字段：model、messages、stream；首版仅支持单个 choice 和纯文本消息，明确拒绝不支持的输入。使用独立的 mock 模型名称，避免冒充真实模型。

建议结构：

- MockConfig：ttft_ms、token_interval_ms、output_tokens；均为有界非负配置，output_tokens 至少为 1。
- 请求解析结果：model、messages、stream，限制 body 大小和字段类型。
- 请求局部状态：request_id、开始时间、已发送模拟 token 数；不保存或记录原始 prompt。

普通响应一次性返回 chat.completion JSON；流式响应 Content-Type 为 text/event-stream，每个事件以空行分隔并及时 flush。内容事件使用 choices[0].delta.content，结束事件包含 finish_reason，最后发送 data: [DONE]。普通响应与流式响应拼接后的内容一致。

示例参数：ttft_ms=200、token_interval_ms=50、output_tokens=4。首个非空内容事件约在等待 200 ms 后可见，此后输出三次间隔；理想服务侧生成等待为 350 ms，客户端还会观察到 HTTP、调度及测量开销。这是配置推导，不是测量结果。

mock 约定一个内容事件对应一个模拟 token；此约定不能推广为真实引擎的 SSE chunk 与 tokenizer token 一一对应。HTTP header、role 事件、空内容、结束事件和 [DONE] 不计首 token。

## 实现取舍

导师建议 M0.1 使用 Python 标准库 http.server + ThreadingHTTPServer、json、time，无需下载依赖，适合当前网络限制和教学验证。限制为线程式阻塞模型，仅绑定本机，不用于高并发性能结论；写入异常可识别部分断连，但不能保证等待期间立即发现客户端取消。

备选 asyncio 原始 HTTP 会增加协议解析工作；FastAPI/Uvicorn 便于后续异步生命周期管理，但当前未安装且终端 DNS 失败。M0.1 暂不引入。需要严格取消传播与并发容量时，应专门评估实现方式，不把线程退出等同于即时取消。

M0.2 再增加原子容量预留/释放、过载响应、失败与超时注入及固定种子负载工具；最终必须验收成功、失败、取消分类与资源回收，之后进入 M1。M0.1 不代表整个 M0 完成。

## 指标约定

客户端使用单调时钟。TTFT 从发起请求到首个非空生成内容；TPOT=(最后 token 时间-首 token 时间)/(token 数-1)，少于两个 token 时为空。真实后端无法准确识别 token 时标为内容事件代理指标。分开记录成功、失败、超时、主动取消；部分输出后断流不能算成功。

## 真实后端版本门槛

当前 Python 环境未安装 vLLM/torch，远程节点未确认，故项目 vLLM 版本/commit、模型、精度、tokenizer、chat template、缓存块粒度均未锁定。API 兼容性、实际缓存指标名称与统计分母、cache events、KV connector 能力全部待所选版本官方文档和对应源码核实；暂不写适配代码。

2026-12-08 经浏览工具查阅官方入口（stable 是可变引用，不是项目版本锁定）：

- https://docs.vllm.ai/en/stable/getting_started/installation/gpu/ ：当前文档说明不原生支持 Windows；真实后端需验证 Linux/WSL 或远程环境。
- https://docs.vllm.ai/en/stable/serving/online_serving/ ：旧 serving/openai_compatible_server 入口重定向到此。仅确认文档入口可访问，未验证实际服务。

真实 GPU 接入前记录 vLLM tag/commit、镜像 digest（如使用）、驱动/CUDA/PyTorch、GPU 拓扑和模型版本。M0 不因这项等待而停工。

## 风险与未确认项

- 无法由 NVIDIA 命令缺失断定没有 GPU；本机 GPU、显存、内存及可用远程节点待确认。
- Docker 引擎未连接成功，WSL 枚举受限；二者不作为 M0 前置条件。
- 终端外网 DNS 失败，不能假定可安装依赖或下载权重。
- 用户 Go/Python 熟练度与云预算待补充；不创建付费资源。

## 2026-12-08 整体设计审查

性质：对 AGENTS.md 路线图与当前设计的静态审查。以下为导师建议及进入对应阶段前必须补齐的契约，不表示已经实现、压测通过或经用户逐项确认。

### 结论与定位

方向合理：HTTP/SSE 正确性 → 多后端与资源约束 → 缓存局部性 → 延迟预测与准入 → 公平实验，能形成 Serving 控制层的完整工程叙事。当前 design.md 仅细化 M0，尚不是完整 P0 实现规格；AGENTS.md 的总图混合 P0/P1，不能据此提前实现所有模块。

求职定位为 LLM Serving 网关与调度项目。分布式指请求路由到多个推理实例；P0 不包含分布式共识、多网关一致性、TP/PP 实现或跨节点 KV handoff。单机多进程也不是跨机验证。项目可支撑相关实习面试的项目讨论，但不能保证面试结果或代替通用基础考察。

### 建议的 P0 职责划分

```mermaid
flowchart LR
    C[客户端 / 负载生成器] --> G[HTTP/SSE Gateway]
    G --> S[调度协调：准入、排序、预留]
    S --> X[Registry：原子预留 / 释放]
    X --> G
    G --> W[Mock / Colocated vLLM Workers]
    W --> G
    G --> C
    R[路由策略：候选排序] --> S
    I[进程内 PrefixIndex：软状态] --> R
    P[延迟预测器] --> S
    M[异步健康与指标采集] --> X
    X --> R
    G -. 成功完成后 Observe .-> I
```

实线包含决策依赖与请求调用，实际 HTTP 字节只在客户端、Gateway、worker 间转发；索引、registry、预测器不传递响应字节。P1 的 Prefill/Decode 池与 KV connector 单独设计。

| 模块 | 应负责 | 不应承担 |
|---|---|---|
| Gateway | 请求限制、协议、上游连接、SSE、取消、生命周期收尾 | 自行修改缓存归属或引擎调度 |
| 调度协调 | 一次决策中的准入、候选尝试、容量预留、可选有界等待 | 持锁执行网络请求 |
| 路由策略 | 根据快照给健康且匹配模型的候选排序和理由 | 自行增加 inflight |
| Registry | worker 身份/代次、状态快照、预留与释放 | 将逻辑额度冒充 GPU 可用显存 |
| PrefixIndex | 命名空间内每 worker 的历史前缀估计及有界存储 | 宣称后端实际缓存目录 |
| Predictor | 带输入特征、有效期和误差记录的时间估计 | 保证 deadline 或伪造缺失指标 |

M1 可由一个调度函数完成协调，M3 复杂度出现后再独立成模块；不为了目录齐全提前生成空包。Router.Select 若保留该名称，必须明确其返回的是候选还是已获得的 reservation，不允许调用方猜测。

### 进入对应模块前必须补强的契约

1. **快照与原子预留（M1）**：排序后状态可能改变。Registry.TryReserve 必须在同一临界区检查 worker 代次、可调度状态与逻辑容量，并完成计数增加；失败可有界尝试其他候选。成功返回请求持有的 reservation，所有终止路径恰好释放一次。不在持锁期间做 I/O。旧请求释放不能改写重启后的新代次计数。
2. **队列与容量含义（M1/M3）**：区分网关等待、已派发未结束请求、引擎等待、引擎执行。P0 只定义一个网关排队归属；M1 可以直接拒绝，若引入等待必须有界，M3 复用它。inflight/capacity 是网关配置额度，需实验校准，不等于引擎的动态 batch 容量或 KV 显存。worker 指标异步采集，热路径不逐请求抓取 /metrics。
3. **提交、取消和收尾（M1）**：HTTP 状态/响应体已提交后不能改回 JSON 错误，即使尚未输出有效 token。P0 默认不做自动重试；未收到 token 也不证明后端没有开始生成。下游取消向上游传播，但本地释放 reservation 不证明 GPU 已停止；后端实际取消与回收需集成验证。区分总时限、首内容等待、流空闲和慢客户端写入限制，避免固定短总超时误杀合法长流。
4. **前缀语义与隔离（M2）**：tokenizer/chat template 与后端一致是前提；命名空间含模型 revision、adapter、隔离域与影响 KV 的设置。压缩树提供最长前缀估计，后端按块复用，二者不是相同数据结构。节点/worker 归属的 TTL、容量、代次与失效均须有界。成功请求仅 Observe 输入前缀的历史证据，不直接推断全部生成内容下次可复用；tokenization 失败时采用有标记的回退，不阻断普通代理。
5. **特征与降级（M2）**：明确每项特征的来源、采样时刻、单位、范围及缺失规则。引擎等待请求数不是排队 token 工作量；没有 token 级遥测就采用明确标注的请求数代理或回退。命中比例只是启发式，同命中比例的长短 prompt 节省时间不同，需要 M3 测量校准。健康状态不确定时不能因评分回退重新选择不可调度 worker。
6. **SLO 契约（M3）**：区分客户端端到端 SLO 与网关接收后的预算；客户端未提供可靠到达时间时不能声称掌握完整剩余预算。预测应计入已耗网关等待和可观测预处理开销，不能重复计费。初版准入预测 TTFT，联合 Goodput 还约束 TPOT，故必须同时报告两项违约，不能承诺 TTFT 准入能保证 Decode SLO。预测误差、冷启动与陈旧指标应触发保守估计或明确回退。
7. **网关实例与分布式范围（P0）**：先限定单网关进程、多 worker。所谓全局索引只覆盖该进程看到的请求；若多网关各有局部视图，额度和缓存估计会失真。多网关协调是后续范围，当前不引入 Redis/共识机制。
8. **兼容性与观测（M1）**：公布支持的 OpenAI API 子集；真实代理不得静默丢弃采样等语义字段。日志和指标避免原始 prompt、密钥以及 request_id/prefix 等高基数指标标签。request_id 放日志/trace；策略理由须包含有效特征和回退原因。

### 面试知识覆盖与验收证据

| 阶段 | 必须解释 | 必须自己做出的证据 |
|---|---|---|
| M0 | HTTP、SSE 分帧、flush、TTFT/TPOT/ITL、单调时钟 | 客户端事件时间线；普通/流式内容一致 |
| M1 | Go context、锁/原子、Transport 复用、背压与慢客户端、重试边界 | race + 故障/断流/取消/资源守恒测试；直连对照 |
| M2 | Prefill/Decode、KV 公式、PagedAttention、continuous batching、tokenization | 独立完成树的分裂/合并/隔离测试；解释为何树不是后端 KV 管理器 |
| M2 实验 | 局部性与负载均衡、TTL 软状态、块对齐 | Prefix-only 热点反例；预测与真实缓存统计分开 |
| M3 | 排队、工作量估计、误差、Early Rejection、公平性 | 相同 offered load 下 Goodput/拒绝/违约曲线；长请求等待分布 |
| M6 | 吞吐与延迟权衡、开放环与闭环、profiling、实验混杂因素 | 原始结果与复现命令；一个有证据的瓶颈或负结果 |
| P1 选做 | PD 状态与 KV 生命周期、传输下界、TP/PP/DP 概念差异 | 仅实际完成 connector 集成后声称 handoff，其他只作原理问答 |

L3 建议判据：能解释机制并独立完成局部实现；L4：能处理边界、并发与取舍并提供测试；L5：能用测量修正模型并解释适用范围。当前不记录任何知识项为已通过。

覆盖定位：服务端工程、Serving 系统与实验分析较强；CUDA/Triton 算子、NCCL/RDMA 实现、训练并行与大规模集群运维不在 P0 的实践覆盖中。补基本原理即可，不扩成新的主战模块。

### 工期与验证优先级建议

30 天应以 P0 闭环为承诺上限，原计划 M4/M5 的七天视为可被 P0、真实后端排障和实验占用的缓冲。M1→M2→M3 每步保留可运行版本；第二周尝试固定版本真实后端，资源不可用时明确保留阻塞项。验收以功能、测试和证据为准，日历不代表完成。

### 本次核对的官方依据

- https://docs.vllm.ai/en/stable/design/prefix_caching/ ：块级缓存、引用计数、淘汰与前缀匹配示例支持区分网关估计和后端缓存状态。
- https://docs.vllm.ai/en/stable/usage/metrics/ ：当前文档区分 running/waiting 请求数；不能据此直接得到排队 token 工作量。
- https://pkg.go.dev/net/http#Request.Context ：服务端请求 context 的取消条件；不构成后端 GPU 回收的证明。

以上 stable 文档用于概念核对，非项目已选版本的能力声明；真实集成仍需锁定版本并复核源码。

## 2026-12-08 M0.1 脚手架落地

- 采用标准库 ThreadingHTTPServer，固定本机监听，HTTP/1.0 显式关闭连接。连接复用验证留给 M1，不把 mock 当高并发服务器。
- MockConfig 为不可变配置：两类延迟各 0..5000 ms、输出 1..128、总模拟等待不超过 30 秒；普通响应一次性等待全部模拟生成时间。固定片段为 mock_0、空格+mock_1 等，后续 SSE 共用此规则。
- API 子集仅 model/messages/stream：model=mock-model，非空消息列表，system/user/assistant 角色和字符串 content，未知字段显式拒绝。不生成虚构 tokenizer usage。
- body 上限 16 KiB、socket 读写超时 5 秒；要求单一 Content-Length，不支持 Transfer-Encoding；错误不回显输入内容。socket 超时不代表 time.sleep 可及时取消。
- handle_stream 当前明确返回 501，核心等待/逐段写入/flush/结束事件交给用户完成；完整步骤见 workers/mock/README.md。当前测试通过不代表整个 M0.1 完成。
- 尚无容量控制、故障注入、严格取消或固定种子负载生成器。下一步先完成 SSE，再推进 M0.2。

## 2026-12-08 SSE 复查与 M0.2a 任务

- 用户已将循环改为 enumerate，内容与结束事件使用 send_event。真实 HTTP 测试确认普通/流式内容一致、事件信息一致、结束事件和唯一 [DONE]、单 token 边界及逐段等待；10 项测试通过，CLI/curl -N 冒烟通过。
- M0.1 只通过功能验收，不代表性能基线或完整 M0 完成。sleep 期间取消及时性仍未解决。
- 下一项 [M0.2a](m0-capacity-task.md) 建议用每 server 一个 BoundedSemaphore 管理生成容量，默认 capacity=2，1..1024，非阻塞预留，满载返回 429/worker_overloaded；只在成功获取后由统一 finally 释放，普通/SSE 共享许可。
- 以上容量方案是本次布置给用户的实现任务，尚未落地。它不限制 HTTP 连接/线程总数，不增加队列或第二份权威 inflight 计数；后续故障/取消与负载任务分别验收。

## 2026-12-08 容量代码与测试检查

用户已落实 server 级 BoundedSemaphore、CLI --capacity、校验后非阻塞准入、429 与普通/SSE 共用 finally 释放；导师按用户要求新增独立 test_capacity.py。全套 19 项中 18 通过，capacity=0 未抛 ValueError。该配置会创建无许可的池，必须修正 lower 的字段判断后再通过 M0.2a 验收。本次未修改用户容量实现；异常测试仅用 handler 注入 OSError 验证释放，不代表真实断连/取消及时性。

## 2026-12-08 M0.2a 复测与故障任务

capacity 下界已由用户修正，19 项既有测试全部通过。下一任务仅实现确定性生成前故障：failure_mode 默认 none，可选 http_error；校验请求和预留许可后，在已有 try 内返回 503 JSON/injected_failure，再由 finally 释放。CLI 使用固定 choices，不添加 prompt/request 故障字段，不引入概率或动态热更新。

导师已直接编写 test_faults.py 四项验收并观察其未通过，原因是 MockConfig 和 CLI 尚无 failure_mode。业务代码未变。下一目标为全部 23 项通过；流中断、超时和真实取消后续各自验收，见 [任务说明](m0-failure-task.md)。

## 2026-12-08 故障实现审查补充

用户已实现配置校验与 try 内 503 分支，原 23 项测试通过；新增合法 CLI 参数端到端测试后为 23/24 通过。main 创建 MockConfig 遗漏 args.failure_mode，导致命令行故障模式实际仍为 none。该配置入口未修正前不将本阶段标为完成。非法参数拒绝与合法参数实际生效须分别测试。

## 2026-12-08 503 复测与流截断任务

用户修正 CLI 参数传递并整理校验后，既有 24 项全部通过。下一任务增加确定性 truncate_stream：发送 fail_after_tokens 个完整内容事件后直接返回，不发送 finish/DONE；HTTP 200 保留且依靠连接关闭结束，不能把传输正常 EOF 当应用成功。

建议 fail_after_tokens 默认 1，整数 1..128；仅截断模式要求其严格小于 output_tokens。非流式请求在此模式明确返回 400/stream_required，避免默默忽略故障。已新增四项测试和 docs/m0-stream-truncation-task.md，尚未修改生产行为；全套现为 24/28 通过，新增四项尚未通过。

## 2026-12-08 流截断实现审查

用户主体已写；实测发现 CLI args.failure_after_tokens 拼写使启动失败、发送后使用 > 比较使内容多一段、stream_required 在预留后导致满载时语义变成 429。新增校验顺序测试复现最后一项；当前 29 项中 23 通过、6 项有失败，子用例合计 8 failures。CLI 默认截断数量也应与配置约定 1 对齐。return 与 finally 结构保留，修正上述问题后再验收；本次只加测试与记录。

## 2026-12-08 截断通过与真实取消观测

用户修正三处核心问题，原 29 项通过。新增默认截断数 CLI 回归先失败（2 != 1），导师仅将 --fail-after-tokens 默认值改为 1；未改用户核心生成逻辑。

新增 test_cancellation.py 通过真实连接观察 SSE 首内容前 timeout、首段后显式关闭、普通响应头 timeout；生产 sleep/socket 未 mock。finish 观察发生在真实请求 finally 之后，再验证 capacity=1 下新请求成功。当前只能证明有界配置下最终清理；未保证即时取消或真实引擎停止。

全套 33 项通过。下一任务 [单请求测量客户端](m0-client-task.md) 先区分 success/http_error/truncated/timeout/cancelled/transport_error/protocol_error，记录客户端时间点；负载生成、随机种子与汇总随后加入。

## 2026-12-08 M0.3a 客户端脚手架

采用标准库 http.client/json/time，先编写客户端验收并确认缺 client 模块，再实现 HTTP/CLI 与有界 SSE 分帧。输入先校验，网络阶段记录 monotonic；socket I/O timeout 不宣称总 deadline。结果不包含请求/输出正文，仅固定安全错误码和测量字段，普通响应无法观测的 TTFT/TPOT/token 数均为空。

iter_sse_data 负责 64 KiB 事件/1 MiB 总体限制、CRLF/注释/多行 data；consume_sse 负责语义、模拟 token 计数和终态，由用户完成。尚未实现的消费函数显式抛 NotImplementedError，不伪造失败分类；外层 finally 仍清理连接。

客户端 16 项中 10 已通过，6 项消费函数验收未完成；既有 worker 33 项复测通过。测试不依赖用户可改的请求示例；Windows 不监听端口可能表现为 timeout，传输错误改用真实 peer EOF 验收。下一最小任务与函数步骤见 m0-client-task.md，尚无并发负载工具。

## 2026-12-08 M0.3a 通过与 M0.3b trace

用户的 consume_sse 已在当前文件中完成，客户端 16 项与 worker 33 项全部通过；移除过时未实现说明，保留用户核心逻辑。

导师辅助实现 trace_generator.py：metadata 首行 + 请求 JSONL，局部 RNG、确定 ID、计划到达偏移、请求级共享分组。共享前缀按字符构造，输入等字符长度不等 token 长度；不声明缓存命中。floor(count*ratio) 后报告实际请求比例。生成器/运行时版本与文件 hash 用于复现，CLI 排他创建输出，不覆盖原文件。

新增 7 项测试通过，当前合计 56 项通过。8 请求示例仅为合成输入，不是性能结果。下一项顺序重放固定并发1，与真正开放环分开，见 m0-trace-task.md。

## 2026-12-08 M0.3c 重放脚手架

先写8项replayer验收并确认缺模块，再创建 replayer.py。load_trace全量有界校验原始JSONL并记录字节hash，错误输入不发请求/创建结果；输出排他创建，首行运行信息，逐请求结果，末行完整终态汇总。endpoint仅保存hash标识，worker参数声明标记未远程验证，不复制payload。

核心 replay_requests 留给用户完成顺序调用、实际时刻和状态计数；不另写HTTP/SSE，不按arrival_offset_ms发压。benchmarks现31项中27通过、4项核心验收未完成。运行中异常允许留下没有summary的部分文件，不能当完整实验；下一最小任务见 m0-replay-task.md。

## 2026-12-08 M0 最小闭环验收

用户完成顺序循环，benchmarks31+worker33共64项全部通过；导师辅助run_m0_baseline.py编排本机临时服务，保存正常3轮与503/截断/timeout/cancel各1轮，7轮共56请求，配置与源码/trace hash齐全。原始产物约53KiB，见benchmarks/results/m0-sequential-20261208。

正常24请求均成功；超时轮2次读取timeout后6次429，确认客户端退出并不立即回收worker名额。顺序闭环、warmup0、小样本、mock固定延迟，不能用作GPU加速或稳定P99结论。下一最小任务先由用户解释结果，再进入M1最小单后端Go代理；并发与开放环实验继续保留，不扩大成平台。

## 2026-12-08 M1.1：单后端非流式代理

开始M1不将未回答的M0知识验收标为掌握。仅增加Go标准库module、cmd/gateway入口、Handler与7项顶层测试；首个核心forwardJSON由用户完成。

Handler只持固定endpoint与共享Client，不增加worker池/计数。NewHandler复制一次client策略并禁自动redirect；ServeHTTP保留原bodybytes，只检查路径/方法/大小/JSON对象/stream能力，stream=true先501。普通响应按1MiB有界缓冲后提交，以便读取失败仍可返回502/504；此策略不能用于后续SSE。

请求context继承与Body关闭按Go1.27.1官方文档核验。入口Transport复用，但Python mock HTTP/1.0不能证明keep-alive收益。默认35秒上游/额外5秒下游写限额仅适用于本步普通响应，SSE阶段必须重新设计。

go build/vet通过；go test中2项校验通过、5项转发未通过（当前501）。race构建因现有cc1不支持64位失败，不安装工具、不声称通过。详细接口与小任务见m1-nonstream-task.md。

## 2026-12-08 M1.1完成验收，下一步M1.2a

用户完成forwardJSON；补齐创建请求失败分支的return并gofmt后，当前真实源码7项Go测试及4项Go进程→Python mock集成通过。集成覆盖200、上游503、超时504和SSE暂不支持501；不产生性能结论。race仍未通过环境构建。

下一步按m1-sse-task.md实现单后端字节流转发：固定缓冲区Read/Write/Flush，保留context与Body关闭。SSE成功路径不ReadAll、不重新请求、不补结束标记；错误响应继续有界缓冲。当前总超时仅作最小演示保护，慢客户端与细化超时另设M1.2b；本次未实现SSE。

## 2026-12-08：M1.2a最小流式转发通过

用户接入forwardSSE；固定32KiB缓冲逐块Write/Flush，先处理n>0后检查EOF，提交后错误以ErrAbortHandler中止。核心逻辑未改，仅gofmt；原请求校验的501断言已由独立SSE测试替代。入口日志/超时帮助文本更新为现有能力。

同步门控的真实HTTP测试证明首段早于流结束到达；另测大事件跨缓冲、n>0伴EOF、错误媒体类型/503/超限、Body关闭、读取/写入/flush失败和真实断连取消。真实总超时提交前504、提交后200状态保持且断流不追加JSON。Python客户端通过Go→mock区分success/truncated。

下一步仅增加每次SSE Write/Flush的截止时间，保留总请求超时；默认5s、Handler配置、不改构造接口是导师提出的初版设计，尚未实现。SetWriteDeadline覆盖原响应写期限，不能假设Server.WriteTimeout仍独立生效。详细任务及慢客户端真实TCP验收见m1-stream-timeout-task.md。
