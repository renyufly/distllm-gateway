# DistLLM Gateway 完整架构与模块功能

更新日期：2026-12-08。状态：架构设计稿，M0.1 HTTP/SSE、M0.2a 容量及 M0.2b 故障已通过现有验收，真实客户端超时/关闭后的最终回收已观察；即时取消未实现。现有 33 项测试通过，下一步 M0.3a 单请求测量客户端，负载基线尚未完成。其余模块仍为目标行为，实际状态以 progress.md 为准。

## 1. 文档定位与项目目标

本项目面向 LLM Serving 网关与调度：让客户端请求在多个推理实例之间获得正确转发，并探索缓存局部性、负载均衡与 SLO 之间的权衡。约一个月优先形成可运行、可测试、可复现的 P0，不宣称生产级。

| 文档 | 负责内容 |
|---|---|
| [AGENTS.md](../AGENTS.md) | 长期开发、教学、范围和实验诚实性约束 |
| Architecture.md | 整体架构、模块功能、调用链、状态归属与验收要求 |
| [design.md](design.md) | 设计推导、具体方案、取舍与审查记录 |
| [progress.md](progress.md) | 实际完成/验证状态、用户掌握情况、阻塞与下一步 |
| [experiments.md](experiments.md) | 环境、实验配置、复现命令、原始结果入口与分析 |

本文在已讨论方案上补齐模块契约；接口名称与字段是建议，进入对应模块时再结合请求例子落实，不提前生成全部包和代码。技术决策变化先更新相关设计，不能把计划写成实现事实。

## 2. 范围、技术栈与部署假设

### 2.1 交付层级

| 层级 | 目标能力 | 交付边界 |
|---|---|---|
| P0 主线 | OpenAI API 子集代理、SSE、worker 池、健康检查、RR/Least Inflight、Radix Tree、Prefix-Aware、SLO 准入、benchmark | 单网关进程、多 colocated 推理实例；真实 vLLM 验证依赖资源 |
| P1 进阶 | mock PD 状态机、多级 KV 成本模拟、可用缓存事件、真实 connector handoff、传输实验 | 分别标记 mock、synthetic tensor、真实引擎集成；不阻塞 P0 |
| P2 可选 | 自研真实 offload/store、模型降级、拓扑感知、K8s 资源管理、RDMA 深入优化 | P0 完成且用户明确同意后另行设计 |

P0 的“分布式”指请求分发到多个独立推理实例，不包含多网关共识、TP/PP 实现或跨机 KV handoff。单机多进程只称单机验证。P0 的“全局前缀索引”仅对该网关进程所见请求全局。

### 2.2 技术与依赖

- Go：HTTP/SSE、并发、连接池、registry、路由、准入、索引、结构化日志和指标接口。优先标准库。
- Python：mock worker、负载生成、tokenization/真实后端适配及实验脚本。M0.1 建议用标准库；后续异步依赖按需要选择。
- vLLM：负责模型执行、continuous batching、GPU KV 管理及受支持的 connector。项目版本/commit、模型与指标能力尚未锁定。
- Docker Compose：可选的本地编排工具，不作为 M0 前置条件。
- Prometheus 格式指标：提供可抓取接口；不强制先部署完整监控栈。
- P0 不引入 Redis、Kafka、K8s、服务网格或自研 GPU 算子。

### 2.3 资源分级

| 环境 | 可验证范围 | 不可据此声称 |
|---|---|---|
| CPU only | mock 代理、调度、并发、准入、模拟与 TCP tensor 实验 | 真实推理加速、GPU 缓存命中 |
| 单 GPU | 真实单实例代理；显存允许时多实例功能 | 多 GPU 扩展、跨机收益 |
| 单机多 GPU | 多实例真实路由、兼容 connector 实验 | 跨物理节点传输 |
| 多 GPU 节点 | 真实跨机 connector 与端到端实验 | 未实际启用的 RDMA/GPUDirect |

本机 GPU、远程资源及预算仍待确认。环境检查结果见 experiments.md；本文不据命令缺失推断没有 GPU，不启动付费资源。

## 3. 总体架构

### 3.1 P0：HTTP 数据路径

```mermaid
flowchart LR
    C[Client / Load Generator] -->|HTTP 请求| G[Go Gateway]
    G -->|HTTP 请求| W1[Mock / vLLM Worker 1]
    G -->|HTTP 请求| W2[Mock / vLLM Worker 2]
    W1 -->|JSON / SSE| G
    W2 -->|JSON / SSE| G
    G -->|JSON / SSE| C
```

Gateway 参与 HTTP 数据路径。普通推理由同一个 worker 完成 Prefill 和 Decode；P0 不转运 KV tensor，也不改变引擎内部 batch 调度。

### 3.2 P0：控制与决策依赖

```mermaid
flowchart TD
    G[Gateway 请求生命周期] --> S[Scheduler 调度协调]
    S --> R[Router 候选排序]
    S --> A[Admission 准入与有界等待]
    A --> P[Predictor 延迟估计]
    S --> X[Registry 原子预留与释放]
    X -->|状态快照| R
    X -->|状态快照| P
    T[Tokenization 与命名空间] --> I[PrefixIndex 进程内软状态]
    I -->|预测可复用长度| R
    I -->|预测可复用长度| P
    M[异步健康与指标采集] --> X
    W[Workers] -->|健康 / 指标 / 可选事件| M
    G -->|成功请求历史| I
    G --> O[日志 / 指标 / 实验观测]
    S --> O
```

箭头表示调用或数据依赖，不表示请求依次流经所有节点。只有 Gateway 与 worker 交换 HTTP 响应字节；热路径不逐请求抓取 worker 指标。

### 3.3 P1：PD 扩展

```mermaid
flowchart LR
    C[Client] --> G[Gateway]
    G --> O[PD Coordinator]
    O --> P[Prefill Pool]
    O --> D[Decode Pool]
    P -.受支持 Connector 的 KV 数据面.-> D
    P -->|控制状态 / metadata| O
    D -->|输出与状态| G
    G --> C
```

此图为逻辑职责。实际请求形态、首 token 归属、传输触发与输出路径取决于锁定版本的官方示例，尚待验证。不能把两次独立 completion 串联成真正 PD。大块 KV tensor 应在 worker 数据面传输，Go 只编排元数据和生命周期。

## 4. 目录与模块功能总表

以下目录按阶段创建，不预先堆放空文件；表中的模块是功能归属，不要求每项都成为独立服务或 Go interface。

| 位置 | 模块 | 阶段 | 主要功能 |
|---|---|---|---|
| cmd/gateway/ | 启动入口 | M1 | 加载配置、组装依赖、启动 HTTP 与后台采集、信号处理、优雅关闭 |
| internal/gateway/ | 协议与请求生命周期 | M1 | body 限制、API 子集校验、上游调用、JSON/SSE 转发、取消、超时、错误与收尾 |
| internal/registry/ | worker 状态与资源预留 | M1 | 静态注册、健康/摘除、快照、代次、原子预留/释放、指标有效期 |
| internal/router/ | 候选排序 | M1–M3 | RR、Least Inflight、Prefix-only、Prefix+Load、Latency-aware、选择理由 |
| internal/scheduler/ | 调度协调 | M1–M3 | 串联准入/排序/预留，有界重选、deadline 复查、结果返回；初版可先是函数 |
| internal/prefix/ | 并发压缩 Radix Tree | M2 | token 前缀查询、worker 归属、Observe、分裂/合并、TTL、失效、容量限制 |
| internal/admission/ | 准入与队列 | M3 | SLO 判断、Early Rejection、有界等待、取消出队、长短请求公平性 |
| internal/predictor/ | 时间成本估计 | M3 | queue/prefill/overhead 估计、校准、误差与降级；P1 增加传输成本 |
| internal/metrics/ | 观测 | M1–M6 | 请求/错误/队列/inflight/决策/延迟指标、低基数标签、后端指标适配 |
| workers/mock/ | 模拟后端 | M0 | 普通/SSE、可配置延迟与容量、失败/超时/断流、取消观测 |
| workers/vllm/ | 真实引擎接入 | M2 起 | 版本清单、启动脚本、模型/template/tokenizer 校验、指标映射、兼容性冒烟测试 |
| benchmarks/ | 负载与分析 | M0–M6 | 固定种子 trace、开放环/闭环、SSE 解析、原始结果、统计与消融 |
| configs/ | 配置 | 按阶段 | worker/模型、策略权重、限额、时限、指标有效期、可选 Compose |
| experiments/cache_tiers/ | 多级缓存模拟 | M5/P1 | block、LRU、引用计数、pin、异步迁移、成本与容量守恒 |
| experiments/kv_transfer/ | 传输实验 | M5/P1 | synthetic tensor TCP 或真实 connector 实验、校验、传输指标 |
| docs/ | 设计与交接 | 全程 | 架构、设计、进度、原始实验入口、限制与面试证据 |

Tokenization 先归属于 M2 请求预处理/真实后端适配；只有实现出现真实复用需求时再决定独立包。PD 状态机位置在 M4 开始时确定，不提前创建第二套框架。

## 5. P0 模块详细设计

### 5.1 Gateway：HTTP、SSE 与生命周期

对外目标：POST /v1/chat/completions，支持 stream=false/true；GET /v1/models 可选。健康、就绪和 /metrics 是运维接口，与模型 API 分开：进程存活不等于存在可调度 worker。

首版明确仅支持的模型、纯文本 messages 与单个 choice 等子集。真实代理保留受支持的采样/输出预算字段，不能因重新编码静默丢弃语义。不支持的请求显式报错；多模态、tools 等在没有实现前不宣称兼容。

具体功能：

- 在预处理前限制 body、输入规模和请求时限；生成或校验有界 request_id，不信任外部传入值的长度。
- 复用长期存在的 HTTP Client/Transport 与连接池；上游 endpoint 只能来自配置中的 registry。
- 绑定下游 context 与上游请求；结束时关闭响应 body，释放 reservation 与其他请求资源。
- SSE 逐块有界转发并及时 flush，不缓存完整输出；网络读取块不等于 SSE 事件，更不等于模型 token。
- 需要观测内容事件时用有界增量解析器，限制事件大小；解析与转发的职责分开，避免重编码改变流内容。
- 处理慢客户端、上游断连、畸形流、非 2xx、空流及不完整结束；不能把异常 EOF 当成功。
- 分开配置请求总时限、响应头/首内容等待、流空闲、下游写入限制；不以很短的固定总超时处理所有长流。

HTTP 状态或响应体已提交后不能改回普通 JSON 错误，也不能补造 [DONE] 冒充成功。P0 默认不自动重试；未收到 token 不证明上游未执行。流结束语义以支持的后端契约为准。

### 5.2 Registry：身份、健康、快照与预留

建议 worker 记录：worker_id、endpoint、model/config identity、generation、health、draining、capacity、inflight、metrics、observed_at。health 与 metrics_freshness 分开：指标过期不必然表示 worker 不健康。

状态转移建议为 Unknown → Healthy ↔ Unhealthy，另有 Draining 摘除标记。启动时未经检查不参与调度；健康失败/恢复阈值与探测时限配置化。短暂不可达不自动证明进程重启。

- Snapshot：返回路由所需的一致快照；调用方不持有内部可变指针。
- TryReserve：在同一临界区复查 worker 身份/代次、健康、摘除状态和容量，并增加 inflight。
- Release：按 reservation 身份释放且幂等，不能出现负数；旧代次释放不污染新代次。
- UpdateHealth/UpdateMetrics：异步更新，忽略失序或旧代次数据。
- Drain：停止接收新请求，允许已有请求完成；关闭预算耗尽后取消。

generation 用于隔离不同 worker 生命周期。检测方式需依赖可信实例标识或显式重新注册；只凭同一 endpoint 恢复不能可靠识别重启。无法确认时可保守清理该 worker 前缀估计，但不能随意清零仍有请求持有的预留计数。

capacity/inflight 是网关逻辑请求额度，需实验校准，不等于 GPU 显存、引擎 batch size 或实际运行请求数。后端实际超载依然要处理。采集与网络 I/O 不在 registry 锁内执行。

### 5.3 Router：可解释的候选排序

Router 只读取特征并返回候选/分数/理由，不增加 inflight；所有策略首先过滤模型不匹配、不可调度的 worker。示意接口为 Rank(request_features, snapshots) → candidates，实际签名按实现确定。

| 策略 | 排序依据 | 用途与限制 |
|---|---|---|
| Round Robin | 对合格候选轮转 | 最简单基线；仍遵守容量预留 |
| Least Inflight | 网关 inflight；初期对照保持容量一致 | 不反映请求长短与引擎实际工作量 |
| Prefix-only | 预测可复用前缀 | 消融与热点反例；不绕过健康/容量限制 |
| Prefix+Load | 归一化的局部性与负载特征 | M2 主策略，权重可配置 |
| Latency-aware | 预测 TTFT 较小者优先 | M3，依赖测量校准与特征有效性 |

M2 初版评分：score = alpha × hit_ratio + beta × available_capacity - gamma × normalized_queue_load。hit_ratio 在输入长度大于零时为对齐后的预测复用 token 数/输入 token 数；available_capacity 是逻辑额度余量比例，不是空闲显存。

queue_load 优先使用可靠 token 工作量；只有 waiting request count 时明确标注代理特征，没有可靠值时不填零假装空闲。特征规范记录来源、单位、时间戳、范围、截断与缺失规则。必要指标缺失/过期时回退 Least Inflight，并记录原因。

相同 hit_ratio 不意味着相同时间收益；热点保护结合负载惩罚与容量约束。权重没有预设最优值，通过对照实验确定；健康过滤不因回退而放松。

### 5.4 Scheduler：决策与预留的协调者

输入为请求特征、context 与 deadline，输出为包含 reservation 的 dispatch decision 或明确拒绝原因。它负责连接模块，不拥有第二份 inflight、缓存目录或隐式队列。

执行顺序：读取快照 → 查询可用特征 → 路由排序/准入 → TryReserve → 复查剩余预算 → 返回决策。容量竞争失败时有界尝试其他候选，不能持锁做预测、tokenization 或网络操作；获得预留后若请求已取消，立即释放。

M1 可先无队列，满载直接拒绝。若等待，只由 admission 所属的一个有界网关队列管理；M3 复用它，不重复排队。调度理由随决策返回，方便日志与实验分析。

### 5.5 Tokenization 与缓存命名空间

目标为生成与实际后端一致的输入 token 序列。记录模型/tokenizer revision、chat template、special tokens、adapter、隔离域与影响 KV 的设置；可将不可变配置映射为有界 namespace ID。

M2 开始时在“受支持的后端接口”与“使用同版本 tokenizer/template 的 Python 适配”之间验证具体方式，不能假定某个版本必有 tokenize API。复用进程与模型对象，避免每请求启动 Python；限制并发、超时和输入规模。其耗时计入网关开销。

失败时回退不依赖前缀的调度，记录精度和原因。若暂用文本近似，所有输出标为近似，不能声称精确 token/KV 命中；跨模型、adapter、租户的相同文本不能自动共享归属。

### 5.6 PrefixIndex：并发压缩 Radix Tree

键为 namespace 内的 token ID 序列。初版每 namespace 一棵逻辑树，使用 RWMutex 保证正确性；是否分片由 profiling 决定。

建议节点由压缩边标签、按首 token 索引的 children，以及 worker-generation 归属信息构成。归属记录最近观察时刻和可估计的覆盖范围；节点路径长度不自动证明其所有 worker 都缓存了整条路径，查询必须逐 worker 验证覆盖范围。

功能：

- Lookup：返回各 worker 的最长预测复用长度；查询时排除过期/失效归属。
- Observe：成功完成后观察实际发给该 worker 的输入 token 前缀，更新历史软状态；取消/失败默认不新增归属。
- Insert/Split：处理完整匹配、部分边匹配、新分支及请求短于原有边的情况。
- Delete/Merge：删除归属、清理空节点、合并单子节点，保持压缩树不变量。
- InvalidateWorker：重启、摘除或显式失效时移除对应 worker-generation 的估计。
- TTL/容量：限制节点、归属项及持有的 token/字节预算，清理工作有界；只限制节点数无法约束超长边内存。

对普通块缓存的初始估计为 floor(LCP/block_size) × block_size；block_size 及特殊模型约束必须来自所选版本配置，不能把对齐结果当实际命中。chat template、后端特殊限制和缓存淘汰仍可能使估计偏高。

优先复制必要 token 数据，避免切片意外保留巨型请求缓冲。Lookup 的路径比较目标为随被比较 token 长度增长，但返回 worker 候选和维护归属还有额外成本，不能无条件宣称所有操作均 O(m)。

该树不保存 tensor，也不替代引擎 block hash/KV manager。P1 若接入可信 cache events，可校正软状态；必须处理事件失序、丢失、重复与重启，不能假设事件永远可靠。

### 5.7 Predictor：可校准的 TTFT 估计

初版使用可解释经验模型：从当前调度时刻到首内容的预测剩余时间 = worker_queue_ms + prefill_ms + remaining_overhead_ms。网关已等待/预处理耗时单独计入，不与剩余项重复累加。

特征包括输入长度、预测复用长度、并发、可观测队列、worker identity/config 及指标年龄。通过直连与网关测量按区间拟合或校准；未命中 token 数不是精确 FLOPs，长上下文 attention、continuous batching 与 Decode 干扰会改变耗时。

输出应包含预测值、特征有效性、模型版本及校准样本信息；校准不足时不输出伪精确置信区间。记录预测误差、低估比例与负载区间，冷启动/陈旧特征时保守估计或回退固定限制。

P1 才扩展 Prefill/Decode 排队、KV 传输及同步项，不在 P0 加入无法测量的传输参数。

### 5.8 Admission：SLO、有界排队与拒绝

默认 SLO 预算从网关接收请求开始计算；客户端端到端 TTFT 由负载工具独立测量。若以后支持客户端 deadline，需明确协议、可信度与时钟语义，不直接比较不同主机单调时间。

判据为 elapsed_gateway_ms + predicted_remaining_ms + safety_margin_ms ≤ slo_budget_ms；选择有望满足预算的合格候选并预留。预测只是决策依据，不保证 deadline。

如果没有可用候选，按配置立即拒绝或进入唯一有界队列：

- 同时约束请求数、请求 body 总预算，以及可可靠估计时的 token 工作量；限制最长等待。
- 等待中取消/超时立即出队并释放内存；唤醒后重新预测、排序与预留，不能长期占用 worker 容量等待。
- 公平性先考虑 FIFO 与最大等待保护；若引入按长度优先，必须配 aging/长请求保留机会并比较饥饿情况。具体策略在 M3 实验后确定。
- 拒绝理由区分容量不足、无法满足预算、无健康后端；对外状态语义见第 8 节。

初版准入预测 TTFT；TPOT 独立测量，不能声称保证联合 SLO。报告拒绝率、违约率与 Goodput，不能仅展示成功请求延迟。误拒绝需有反事实估计方法，无法直接从一次拒绝判定。

### 5.9 Observability：日志、指标与健康采集

结构化日志字段建议为 request_id、worker_id/generation、model namespace、policy、decision_reason、fallback_reason、排队/首内容/总时长和最终状态。request_id 用于日志关联，不作为 Prometheus 标签；不记录原始 prompt、API key 或 token ID 序列。

指标类别：请求成功/失败/拒绝/取消、HTTP 状态、gateway queue、逻辑 inflight/capacity、健康/指标年龄、路由与回退次数、预测误差、网关与客户端分别测量的延迟。模型/worker 标签应受配置约束，避免用户输入造成无限基数。

后台采集设置超时、间隔与失败处理，指标缺失保持 Unknown 而非自动补零。引擎指标名称/单位/类型按版本映射；聚合缓存命中统计不能自动归因到单次请求。pprof 若启用仅在本地或受控管理地址暴露。

### 5.10 Mock Worker 与真实 vLLM 适配

MockConfig 包括首内容延迟、内容间隔、输出数、容量及确定性的故障模式。模拟一个内容事件对应一个模拟 token；固定响应模式不声称真实模型输出。支持非流式/SSE 一致性，以及过载、首内容前失败、流中断、超时与取消测试。

M0.1 的 ThreadingHTTPServer 仅供功能验证，等待期间不保证即时检测断连。M0.2 明确测量取消检测和资源回收的上界，必要时更换实现；不能用 mock 局限掩盖 Go 取消传播缺陷。

真实适配先固定 vLLM tag/commit、模型/tokenizer revision、精度、GPU 数、驱动/CUDA/PyTorch、引擎配置和镜像 digest（如使用）。先跑直连普通/SSE，再测代理；随后验证 prefix caching 和指标。cache events、tokenize API、PD connector 与 offload 全部按该版本官方文档和源码核实。

## 6. 核心数据结构与所有权

| 结构 | 关键内容 | 所有者 / 生命周期 |
|---|---|---|
| RequestContext | request_id、接收时间、context/deadline、模型/namespace、输入特征、完成状态 | Gateway；一个请求 |
| WorkerRecord | endpoint、generation、健康、draining、容量、计数、指标时间戳 | Registry；一个 worker 代次 |
| WorkerSnapshot | 用于排序的不可变状态与有效性 | Registry 生成；一次决策 |
| Candidate | worker/generation、分数/预测、理由 | Router/Predictor；一次排序 |
| Reservation | reservation_id、worker_id、generation、释放状态 | Registry 创建，请求持有；一次预留 |
| DispatchDecision | reservation、策略理由、预测与剩余预算 | Scheduler；一次派发 |
| PrefixNode/Ownership | 边 token、子节点、worker-generation 覆盖/时间 | PrefixIndex；受 TTL/容量约束 |
| QueueEntry | 请求引用、预算、入队时刻、取消标记 | Admission；仅等待期间 |
| RequestObservation | 最终状态、时间点、输入/输出计数及预测 | 观测模块；不含敏感正文 |
| KVHandle（P1） | request_id、源/目的代次、布局、后端 metadata、有效期 | PD Coordinator；直到确认清理 |

引擎 KV tensor 归引擎与 connector 所有。关闭 HTTP 连接不自动证明 tensor 回收；前缀历史也不应绑定请求对象而无限延长其生命周期。

## 7. P0 请求全链路

```mermaid
sequenceDiagram
    participant C as Client
    participant G as Gateway
    participant S as Scheduler
    participant I as PrefixIndex
    participant X as Registry
    participant W as Worker
    C->>G: POST completions
    G->>G: 限制/校验、context、可选 tokenization
    G->>S: 请求特征与预算
    S->>X: Snapshot
    X-->>S: worker 状态与有效期
    S->>I: Lookup（M2 起）
    I-->>S: 每 worker 预测复用长度
    S->>S: 排序与准入（M3 起）
    S->>X: TryReserve(worker, generation)
    X-->>S: reservation / 竞争失败
    S-->>G: 已预留决策 / 拒绝
    G->>W: 绑定 context 的上游请求
    W-->>G: JSON 或 SSE
    G-->>C: 有界转发并 flush
    G->>I: 成功完成时 Observe（M2 起）
    G->>X: Release reservation（所有终止路径）
    G->>G: 记录最终状态与测量
```

图为成功主路径。拒绝不调用 worker；预留竞争失败由调度器有界重选；所有失败路径进入统一收尾。Observe 不是资源释放前提，不能因索引更新失败泄漏 reservation；退出的 defer/统一清理独立保障释放。

P0 生命周期建议为 Received → Validated → Waiting（可选）→ Reserved → Dispatched → Streaming/Receiving → Succeeded；任意阶段可按实际事件终止为 Rejected、Failed、TimedOut 或 Cancelled。HTTPCommitted 是独立标记，不等同于收到有效 token。终态只记录一次，结果分类与 HTTP 状态不能简单一一对应。

## 8. 失败、并发与资源不变量

### 8.1 不变量

1. 每代次逻辑 inflight 始终在 [0, capacity] 内；一次有效 reservation 对应一次增加和至多一次释放。
2. 路由快照可陈旧，但预留成功必须满足当时的健康、代次与容量约束。
3. 不持共享状态锁执行网络、tokenization、sleep 或等待客户端写入。
4. body、SSE 解析缓冲、队列、索引、goroutine/后台任务与存储结果均有界或有明确保留策略。
5. 已取消/过期请求不得继续排队或新派发；竞争窗口中的预留由持有者释放。
6. namespace 不跨隔离域；过期/旧代次归属不作为有效前缀证据。
7. HTTP 提交后的错误不伪造成功结束；终态观测和资源清理彼此独立。

### 8.2 故障处理矩阵

以下 HTTP 映射为网关自有错误的目标契约，具体响应体在 M1 落实；worker 已返回的错误尽量保留其语义并过滤敏感内容。

| 事件 | 目标行为 | 必须验证 |
|---|---|---|
| 无效请求 / body 超限 | 400 / 413，不调用 worker | body 与错误输出有界 |
| 模型不支持 | 明确的客户端错误，M1 固定状态码 | 不静默换模型 |
| 配额满 / 本地队列满 / SLO 准入拒绝 | 429 + 有界原因 | 不输出伪造 Retry-After |
| 无健康后端 | 503 | 回退不绕过健康限制 |
| 上游连接失败 / 无效响应 | 提交前 502；提交后终止流 | 不透明重试，不泄漏预留 |
| 网关时限到期 | 提交前 504；提交后终止流 | 取消上游、移出队列、记录超时 |
| 客户端取消 / 慢写超限 | 停止处理并取消上游 | 不必尝试向已断开的客户端写 JSON |
| worker 重启 / 指标失效 | 清理或降级对应软状态 | 旧代次事件/释放不影响新状态 |
| 优雅关闭 | 停止新准入、取消等待、限时排空活动请求 | 计数归零、后台任务退出 |

健康检查不能防止检查后立刻故障，所有上游 I/O 仍需错误处理。本地资源释放与后端生成停止分别验证。

## 9. P1：PD、缓存层级与传输模块

### 9.1 PD Coordinator

功能为区分 Prefill/Decode pool、关联 request_id、协调阶段、预留和超时。状态机：Queued → Prefilling → KVReady → Decoding → Finished；任意非终态可进入 Failed/Cancelled，重复事件不能重复释放或重复启动阶段。

先实现 mock，明确每阶段资源：队列位置、Prefill 配额、KV handle/占用、Decode 配额。防止无界 Prefill 产出：启动前确保有界 Decode 接收预算或有界 KV 中间存储额度；不长期持有一侧资源等待另一侧而形成死锁。

KVHandle 为逻辑标识，包含源/目的 worker-generation、模型/布局、后端 metadata、有效期与状态，不是可跨进程解引用的指针。失败/取消须有幂等清理与超时兜底，确认传输/计算结束前不能错误复用 buffer。

真实模式先跑所选版本官方最小 connector 示例，再适配控制层。逐项验证采样状态、position、输出预算、首 token 归属、流式结果、布局和清理协议；以相同总 GPU 资源对照 colocated greedy 基线，允许解释浮点差异。

### 9.2 多级 KV 成本模拟

位于独立实验中，以 block 管理模拟 HBM/DRAM/Remote 位置、容量、引用计数、pin 状态、LRU 与传输状态。状态建议为 Resident → Moving → Resident，失败回滚；传输期间双份缓冲等占用按实际模型分别记账，不因逻辑位置变化凭空释放容量。

活跃或传输中的块不得驱逐；重复换入需合并或幂等；取消、驱逐、完成回调竞争时保持容量与引用计数守恒。依据 estimated_recompute_ms 与 estimated_restore_ms 比较是否复用，所有模拟延迟记录来源/假设。

真实 offload 优先通过兼容 LMCache/引擎 connector 集成；自研真实 KV store/offload 为 P2。mmap/共享内存不等于 CUDA pinned memory，也不自动支持异步 GPU DMA。

### 9.3 KV 传输与数据面实验

独立 TCP 实验传输 synthetic KV-shaped tensor 时，记录 shape、dtype、字节数、校验、分块、超时与资源释放；未接入引擎就不称为真实 KV handoff。

普通均匀 GQA 模型近似每 token KV 字节数：2 × layers × kv_heads × head_dim × dtype_bytes。32 层、8 KV heads、128 head_dim、BF16 为 128 KiB/token。TP 分片、padding、量化、布局和混合架构需单独校正，不能套用于所有模型。

传输时间下界约为 bytes/effective_bandwidth，另计排队、同步、序列化和拷贝。真实 connector 实验记录 transport、拓扑、buffer 位置、实际字节数、有效带宽和完成通知；只有跨物理节点实测才称跨机验证。

## 10. P2 可选扩展与触发条件

P0 完成且用户明确同意后启动，不预建目录或承诺月内交付。

| 扩展 | 对应功能 | 前置与边界 |
|---|---|---|
| K8s 部署 | gateway/vLLM readiness、预热、优雅摘除 | 先复用现有注册/观测契约 |
| 弹性伸缩 | 基于排队 token、SLO 与稳定窗口扩缩 | 指标可靠；KV 占用不能单独决定扩容；评估冷启动 |
| HAMi/MIG | 资源共享/分区实验 | 区分硬件隔离、软件机制和时间片 |
| InferenceService controller | 幂等 reconcile、模型存储、就绪、注册/摘除 | 确有管理需求后才写 CRD/controller |
| 自研 Store/offload | 真实 buffer 生命周期、持久/共享层 | 独立设计与实测，不以模拟替代 |
| 拓扑/RDMA | 通信路径选择与传输优化 | 有真实硬件和基线，核实是否启用 RDMA/GPUDirect |
| 模型降级 | 显式选择另一服务质量/模型 | 用户授权并标明实际模型，不能静默改变契约 |

## 11. 配置、启动与关闭

配置至少覆盖监听地址、允许模型/worker、容量、策略与权重、body/队列/索引预算、各类时限、健康采集间隔、指标有效期及日志等级。拒绝负容量、负时限、重复 worker ID 和不一致模型映射；未知/缺失关键字段启动失败。配置格式在 M1 选定，优先易验证的小格式，不预设热更新。

启动流程：校验配置 → 创建 registry 与策略 → 创建共享 Transport → 启动受控后台采集 → 启动 HTTP → 依据健康状态逐步可调度。就绪策略要区分存活、模型可用与暂时满载，不能因瞬时满载反复摘除进程。

关闭流程：停止新准入 → 取消等待请求 → 限时等待活动请求 → 取消残余上游 → 停止采集/清理任务 → 关闭空闲连接并退出。所有后台任务接受同一根 context，便于测试退出与泄漏。

## 12. 测试、benchmark 与验收

### 12.1 正确性测试

| 层级 | 覆盖范围 | 验收证据 |
|---|---|---|
| 单测 | 树分裂/合并/隔离/TTL/上限、评分、预测单位、准入与状态机 | 正常与边界用例，可注入时钟避免长 sleep |
| 并发测试 | 预留/释放、重启代次、Observe/Lookup/删除、取消竞争 | Go race；计数/容量不变量断言 |
| HTTP 集成 | 普通/SSE、拆分/合并事件、空内容、断流、慢客户端、取消、故障恢复 | 客户端观测与 worker 资源回收记录 |
| 真实后端 | API 子集、tokenization、缓存指标、取消、可选 connector | 固定版本与启动配置，可选标签运行 |
| 故障注入 | 超时、上游掉线、指标失效、重复/旧代次事件、关闭 | 无资源泄漏，不错误报告成功 |

完成 Go 实现后运行相关测试及 go test -race ./...；平台或工具链不满足 race 前提时明确报告并在支持环境补测，不把未运行写为通过。文档检查不代替功能测试。

### 12.2 Benchmark 模块功能

生成可重放请求 trace；按固定种子记录到达、输入/输出长度与前缀关系。支持开放环到达率和闭环固定并发，分别报告；记录计划/实际发送时刻和发压端限流，防止默默变成另一种负载模型。

场景包括随机前缀、共享系统提示词、热点、长短混合、突发、淘汰与重启。共享前缀请求比例可设置 0/25/50/75/100%，另报实际共享 token 比例。先 2 worker，资源允许再扩 4 worker。

对照顺序为直连、RR、Least Inflight、Prefix-only、Prefix+Load、Latency-aware、Latency-aware + SLO；同一 trace、模型/版本、GPU 总资源、精度、采样、缓存冷热、预热与输出分布。分别消融索引/前缀项/负载项/预测/准入，不预设所有策略都有收益。

原始 JSONL/CSV 记录成功/失败/拒绝/超时/取消、时间点、长度与错误；失败率不能被成功延迟掩盖。禁止写入敏感正文，不提交大型结果/权重/虚拟环境。

### 12.3 指标口径

- 客户端 TTFT：从发起请求到首个有效生成内容，排除 header、role、空内容和结束事件；真实 token 不可准确观测时标为首内容代理值。
- TPOT：(末 token 时间-首 token 时间)/(输出 token 数-1)，至少两个 token；只能测内容事件时明确为代理指标。ITL 不将任意 SSE chunk 当 token。
- 吞吐：分别为请求/s 与输出 token/s；计数依据明确，不从字符数伪造 token 数。
- Goodput：测量窗口内同时满足预先声明 TTFT/TPOT SLO 的成功请求数/s；规定窗口边界、排空与 warmup 处理。
- 缓存：网关预测复用比例、请求级命中、后端 cached/eligible token 统计分别命名；counter 按窗口取增量并处理重启，跨 worker 使用总分子/总分母。
- 分位数：报告 P50/P95/P99、样本数、重复次数与波动；少量样本不能支撑稳定 P99 结论。
- 预测：误差、低估/漏拒绝与误拒绝估计方法；误拒绝需模拟 oracle/重放/抽样对照，不能从被拒绝本身直接得出。

## 13. 阶段交付与学习验收

| 阶段 | 最小交付 | 知识与面试验收 |
|---|---|---|
| M0 | mock 普通/SSE、延迟/容量/故障、固定种子直连负载 | HTTP/SSE、TTFT/TPOT、成功/失败/取消区分 |
| M1 | 代理、registry、RR/Least Inflight、取消、背压与测试 | 画出完整流转；解释原子预留、连接池、慢客户端与提交边界 |
| M2 | 压缩树、前缀策略、隔离/失效、热点对照、资源允许时真实验证 | 独立写分裂/合并；解释 tokenization、块缓存、PagedAttention、batching 与局部性 |
| M3 | 时间预测、SLO 准入、有限等待/拒绝、公平性与消融 | 解释误差、长短请求公平、拒绝与 Goodput 的权衡 |
| M4/P1 | mock PD；资源允许时真实 connector | 状态机、KV handle、采样/输出语义、清理幂等性 |
| M5/P1 | 多级模拟、synthetic 或真实传输实验 | KV 大小、容量守恒、传输成本及拓扑边界 |
| M6 | 启动与复现文档、原始结果、profiling、真实简历描述 | 从证据解释一个收益、负结果或瓶颈，不背诵指标数字 |

核心任务优先由用户完成：路由评分、Radix Tree、准入关键决策、状态机与实验分析；导师解释设计、辅助脚手架、审查并组织测试。阅读、能解释、能独立实现、能用实验修正分别记录，不默认等同。

30 天优先保留 M0–M3 与 M6 的闭环；M4/M5 可让位于核心排障和真实实验。知识覆盖侧重 Serving 控制层；TP/PP/DP、CUDA/NCCL/RDMA 先理解边界，未实现部分不写成项目成果。

## 14. 当前未决事项与参考入口

| 未决事项 | 何时解决 | 未确认时的策略 |
|---|---|---|
| GPU/节点/预算、Go/Python 熟练度 | 持续确认，真实后端前必须明确 | 先推进 CPU mock，不创建付费资源 |
| vLLM tag/commit、模型、精度与硬件兼容 | 首次真实接入前 | 所有引擎特有 API/指标标待验证 |
| tokenizer/template 获取方式、block_size 与布局 | M2 前 | 无精确特征就回退，近似单独标注 |
| 健康阈值、容量、TTL、权重与时限 | 各模块实现/基线测量时 | 参数化，不宣称默认值最优 |
| 公平队列、校准与安全余量 | M3 | 比较基线后决策，不承诺预测保证 |
| cache events、connector、LMCache/Mooncake 兼容 | P1 实验前 | 跑固定版本官方示例，不编造接口 |

官方入口用于后续按版本核验，不表示兼容性已验证：

- [vLLM 仓库](https://github.com/vllm-project/vllm) 与 [官方文档](https://docs.vllm.ai/)。
- [vLLM Prefix Caching 设计](https://docs.vllm.ai/en/stable/design/prefix_caching/) 与 [指标说明](https://docs.vllm.ai/en/stable/usage/metrics/)。stable 是可变引用，真实实验须补版本固定链接。
- [Go net/http](https://pkg.go.dev/net/http) 与 [httputil](https://pkg.go.dev/net/http/httputil)，实现时匹配本地 Go 版本。
- [LMCache](https://github.com/LMCache/LMCache)、[Mooncake](https://github.com/kvcache-ai/Mooncake)、[HAMi](https://github.com/Project-HAMi/HAMi)，分别用于有条件的 P1/P2 验证。
