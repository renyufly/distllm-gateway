# 开发与教学进度

## 2026-12-08：首次启动

### 已完成

- 完整阅读根目录 AGENTS.md，按其 P0 优先、项目驱动教学与真实实验约束开展协作。
- 检查仓库：main 分支无历史提交，初始仅有未跟踪的 AGENTS.md；git diff 与暂存区 diff 均为空。
- 创建 design.md、progress.md、experiments.md，记录现状、首项任务与验收条件。未生成业务代码、安装依赖、创建云资源或推送提交。

### 已验证

- Windows 11 / amd64；Python 报告 16 个逻辑 CPU。物理内存和 GPU 枚举因 CIM 访问失败未确认。
- Go 1.27.1 windows/amd64；Python 3.13.5（D:\Anaconda3\python.exe）；Git 2.51.2；curl 8.22.0；uv 命令存在，版本未核实。
- 当前 Python 环境：httpx 0.28.1；vLLM、torch、FastAPI、Uvicorn 未安装。这不代表其他虚拟环境或远端状态。
- Docker CLI 29.9.3 / Compose v5.7.0；Docker Desktop Linux 引擎管道不存在，未连接成功。
- nvidia-smi、nvcc 未在 PATH 找到；WSL 查询返回 E_ACCESSDENIED。不能断定无 GPU 或无 WSL 发行版。
- 终端 curl 对 GitHub、vLLM 文档、PyPI、Go proxy 全部 DNS 解析失败；浏览工具可读取 vLLM 官方文档。
- 无代码和测试套件，未运行功能测试、Go race 或 benchmark，不宣称 M0 已完成。

### 用户能解释/实现的内容

用户自述有传统后端与计算机系统背景；Go/Python 熟悉度待确认。尚未进行讲解后的知识验收，不能把本次任务说明记为已掌握。

### 下一项最小任务：M0.1（P0/L3）

按 docs/design.md 的建议契约，用户先实现 workers/mock/server.py 的普通响应和 SSE 响应；导师可辅助 HTTP/JSON 脚手架，等待首段、逐段输出及 flush 逻辑由用户参与实现。本次仅布置，不预先代写。

验收：

1. curl 普通调用返回有效 chat.completion JSON。
2. curl -N 观察到非空内容事件逐段出现、结束事件及唯一 [DONE]。
3. 同一配置下，普通响应内容与流式拼接内容一致。
4. ttft_ms=200、token_interval_ms=50、output_tokens=4；客户端保存每段时间戳，首内容前有首段等待，后续内容有间隔。接受调度噪声，不以精确等于配置验收，不将配置值当实测值。
5. 无效 JSON/字段返回有界错误；能够解释 SSE 空行边界、flush、TTFT 与响应头时间的区别。

之后推进 M0.2：容量、失败/超时与取消测试，以及可固定种子的直连负载生成器。M0 完整验收后进入 M1。

### 阻塞与待验证

- M0.1 无 GPU/Docker 前置依赖；建议标准库实现，技术细节仍可根据用户反馈调整。
- GPU/云节点型号、显存、数量与节点数，预算及语言熟悉度已询问，等待用户补充；影响真实后端计划，不阻塞 mock。
- vLLM 版本、模型及对应 API/指标/cache events/connector 尚未核实，不做兼容性承诺。
- 网络失败可能来自执行环境限制，不能直接归因为用户机器网络故障。

## 2026-12-08：整体方案与面试覆盖审查

- 已重新阅读 AGENTS.md、设计、进度及实验记录；仓库仍无业务代码与测试，Git 文件未跟踪，不能据此作实现正确性结论。
- 结论：P0 主线合理，有 Serving 控制层项目价值；现有总图混合 P0/P1，原 design.md 尚缺 P0 请求全链路与契约。
- 已在 design.md 记录审查建议：P0 职责图、原子预留与 worker 代次、唯一队列归属、HTTP 提交与取消、软状态索引、特征降级、TTFT/TPOT SLO 区别、单网关范围、API 子集与指标标签约束。
- 已加入知识→实现/实验→面试验收映射，补充 continuous batching、PagedAttention 与 TP/PP/DP 的概念定位；未扩大代码范围，未记用户已掌握。
- 已在 experiments.md 补充实验有效性检查，所有实验仍为计划。
- 上述是静态审查建议，非用户逐项确认的实现方案；在开始相应模块前用请求例子落实接口与不变量。
- 下一项任务仍为 M0.1；GPU 资源、预算、语言熟悉度及 vLLM 版本仍待确认。P1 时间建议作为 P0 缓冲，未承诺 30 天交付所有进阶功能。

## 2026-12-08：完整架构文档

- 根据用户要求填充原为空文件的 docs/Architecture.md，作为全项目架构与模块功能入口。
- 已记录 P0 数据/控制路径、P1 PD 逻辑图、目录/模块职责、核心结构所有权、请求时序、并发不变量、故障矩阵、P1/P2 边界、配置/关闭流程、实验及学习验收映射。
- design.md 已添加架构入口；原设计与审查记录保留。版本依赖能力、资源条件和阶段内具体参数继续明确为待验证。
- 本次仅文档变更，未生成业务代码、执行性能实验或变更开发阶段。下一项最小任务仍为 M0.1，用户知识掌握状态无新增验收结论。

## 2026-12-08：开始实现 M0.1 HTTP 脚手架

### 已完成与已验证

- 创建 workers/mock/server.py、test_server.py、request.json、README.md 及最小 .gitignore。无新增依赖，无 GPU/外网要求。
- 普通 POST /v1/chat/completions 返回固定内容和独立请求 ID，模拟配置等待；请求子集、body/长度/编码、配置值有边界校验。stream=true 明确返回 501。
- 先写验收测试；首次因服务模块尚未创建报 ModuleNotFoundError。实现后沙箱内 HTTP 连接被 WinError 10013 拦截；获得本机测试执行权限后，8 项 unittest 全部通过。
- CLI + curl 冒烟验证普通内容正确、stream 请求返回 501；仅启动临时本机进程，验证后已关闭。未运行负载或性能实验，不将配置等待值当性能测量。
- Python 语法检查与 git diff --check 已执行；测试与脚本不访问外部站点。

### 决策与限制

- 尝试切换 codex/m0-mock 分支时 .git/HEAD.lock 写权限失败；复查仍为 main。无历史提交，未为 worktree 创建初始提交，也未提交/推送任何文件；本次修改留在当前工作目录。
- 线程数量尚无容量约束；断连不能立即中断模拟等待；HTTP/1.0 的连接关闭是教学脚手架取舍。上述均须在 M0.2/M1 对应阶段验证。
- 用户要求开始实现，按此前协作安排仅辅助 HTTP 脚手架，不替用户完成 SSE 核心循环。

### 下一项最小任务与知识验收

用户实现 workers/mock/server.py 中 handle_stream，按同目录 README.md 的六步说明发送 header、首段等待、内容事件/空行、逐段 flush、结束事件及唯一 [DONE]。

完成后将当前 501 测试替换为真实 SSE 测试：普通/流式内容一致、事件字段与 ID 一致、终止语义、首内容和间隔时间线；再完成 curl -N 观察。尚未验收用户是否掌握 SSE/TTFT，M0.1 尚未整体完成。

后续仍为 M0.2 容量/失败/取消及负载生成。GPU/节点/预算、语言熟悉度和 vLLM 版本仍待确认，不阻塞这一任务。

## 2026-12-08：SSE 实现指导

- 重新读取当前 handle_stream，发现其中在原 501 后新增了路径/Transfer-Encoding/Content-Length 检查；这些检查已在 handle_completion 完成，SSE 方法不应重复读取请求 body。保留用户修改，本次只提供讲解，不改业务代码。
- 讲解任务：共用请求元信息、SSE 响应头、data+JSON+双换行编码、首段与后续等待、逐段 flush、结束事件与唯一 [DONE]。
- 用户下一步仍是完成 handle_stream，再更新 501 测试并验收内容一致性/时间线。本次未运行功能测试，之前 8 项通过仅代表当时脚手架，不代表当前用户修改已经复验；不新增知识掌握结论。

## 2026-12-08：用户 SSE 实现审查

- 已读取用户当前实现并通过真实本机 HTTP 执行全套 8 项测试：7 项通过、1 项失败；worker 同时在 server.py:180 抛出 ValueError: too many values to unpack (expected 2)。
- 阻断问题一：config.tokens() 返回字符串片段序列，循环需要 enumerate；当前直接解包每个字符串，发送 200 header 后即异常退出，客户端可能看到 HTTP 200 但无有效内容。
- 阻断问题二：内容与 finish_reason 结束事件调用 self.send_json，会在已提交的 SSE 响应体内写入新的 HTTP 状态行/响应头，且没有 data/空行边界。应使用已定义的 send_event，两个位置都要改。
- 当前失败测试 test_stream_is_explicitly_unimplemented 仍断言 501，本身已不符合新的目标。修复实现后应替换为 SSE 解析/内容一致性/结束语义及时间线验收，不能仅将期望改成 200。
- 本次仅审查、运行测试并更新记录，未修改用户实现/测试。用户下一步修正两处核心问题，再补 SSE 测试；M0.1 未通过验收，未新增知识掌握结论。

## 2026-12-08：M0.1 功能验收通过，推进 M0.2a

### 已完成与证据

- 复查用户修正：enumerate 与 send_event 已正确用于内容及结束事件，之前两处阻断问题已消除。
- 导师将旧 501 测试替换为真实 SSE 验收，并增加单 token 与增量时间线测试；全套 10 项通过。新增测试是对用户已有实现的验收，未声称它们先于该实现编写。
- 配置 200/200/3 的一次客户端探测观察到首内容约 201.6 ms，间隔约 200.7/200.7 ms；仅为功能时间线，非 benchmark 或稳定性能指标。
- 独立启动 CLI，curl -N 验证 4 个内容事件、1 个结束事件、唯一 [DONE]、内容一致；临时进程已关闭。
- 仅更新过时方法说明，保留用户 SSE 核心逻辑；README/设计/架构状态已同步。SSE 验收通过不代表整个 M0 完成。

### 学习记录

用户已参与 SSE 编写并修正循环解包与发送函数问题，已讨论 enumerate、HTTP/SSE 流程。尚未完成独立解释/迁移实现的知识问答，不记作全部掌握。

### 下一项最小任务

- 用户实现 docs/m0-capacity-task.md 中的 M0.2a：MockConfig.capacity、server 级 BoundedSemaphore、非阻塞获取、429、普通/SSE 统一 finally 释放；先写新增失败测试再实现。
- 此次已完成需求解释、方案与验收任务布置，容量代码尚未编写。容量不限制连接/线程总数，不自动解决 sleep 内的即时取消。
- 后续顺序为故障/超时/取消注入、固定种子直连负载，再进入 M1。GPU 资源/预算与 vLLM 版本未决状态不变；无提交/推送。

## 2026-12-08：编写并运行容量测试

- 用户已实现容量主体。按本次请求新增 workers/mock/test_capacity.py（9 项测试），保留原 test_server.py（10 项）；只改测试与交接文档，未改 server.py 或用户 personal-memo.md。
- 真实 HTTP + 生产信号量，Event gate 稳定同步容量持有/请求结束；无任意 sleep 猜测、无替换 semaphore、无读取私有计数。
- 获准在沙箱外执行 python -B -m unittest discover -s workers/mock -p 'test_*.py' -v：19 项中 18 通过、1 失败。唯一失败为 capacity=0 应非法却未抛 ValueError。
- 已通过：正容量边界、CLI 传参、普通/SSE 共用过载保护、成功释放、capacity=2 接收两请求/拒绝第三个、非法请求不占用/释放许可、提交前后注入 OSError 的释放、不同 worker 的池独立。
- 静态定位：MockConfig.__post_init__ 的 lower 只对 output_tokens 取 1，capacity 应同样取 1。此项保留给用户修正后复测，不报告 M0.2a 已完成。
- 异常释放为受控 handler 注入；真实断连及时性/取消回收、可配置故障注入和负载基线尚未验收。
- 当前 Git 已有 main 历史（与早期无提交状态不同）；本次保留用户修改，不切分支、不提交/推送。知识掌握情况无新增独立验收结论。
- 下一项：用户修正 capacity 下界，重跑全套测试；通过后进入 M0.2b。

## 2026-12-08：M0.2a 通过，开始 M0.2b1

- 已确认用户修正 capacity 下界；先复测既有全部 19 项，结果全部通过。M0.2a 生成容量功能验收完成，真实取消尚未验收。
- 下一小任务为生成前 HTTP 503 注入，先不叠加流中断/延迟/随机故障。已在 docs/m0-failure-task.md 解释 400/429/503、配置结构、插入位置、finally 和测试要求。
- 延续用户要求导师编写测试的协作安排，新增 workers/mock/test_faults.py 四项；全套 23 项执行后，既有 19 项通过，新四项尚未通过（CLI 一项失败；三项测试因缺 failure_mode 接口报错，其中非法值测试有多个错误子用例）。没有跳过测试或掩盖红色状态。
- 本次不改 server.py，不替用户实现故障分支；测试先行已确认缺少能力。其余文档状态已同步；用户 personal-memo.md 保留不动。
- 用户下一步：MockConfig 增加字符串 failure_mode 与单独合法值校验，CLI 增加 choices/传参，预留成功后的 try 内增加 503/injected_failure 分支；普通/SSE 行为与 finally 保持原样。完成后目标为全套 23 项通过。
- 尚未进行本段知识验收或性能实验，不新增掌握结论。后续为流中断、真实超时/取消与固定种子负载基线；整个 M0 未完成。

## 2026-12-08：生成前 503 代码审查

- 读取用户新实现，原 23 项全部通过：程序化 MockConfig 的故障、普通/SSE 503 JSON、重复失败释放与请求校验顺序均正确。
- 静态发现 main 解析了 --failure-mode，却在创建 MockConfig 时遗漏 args.failure_mode；合法 CLI 启动不会启用故障。
- 新增 test_cli_http_error_mode_reaches_live_worker，使用临时真实 CLI 进程与 HTTP 请求复现 200 != 503。全套当前 24 项，23 通过、1 失败，临时进程已清理。
- 当前唯一阻断修正：创建 MockConfig 时传 failure_mode=args.failure_mode。用户修正并复测后才进入流中断任务；本次未改 server.py，不新增知识掌握/性能结论。
- failure_mode 校验当前位于整数循环内，会重复检查四次，属可整理项；错误消息 http_mode 与实际字段名不一致，整理时可一并修改。

## 2026-12-08：M0.2b1 通过，布置 M0.2b2

- 已确认用户补齐 CLI failure_mode 传参，校验已移出整数循环且错误字段名已改正；先运行原 24 项，全部通过。生成前 503 功能验收完成。
- 下一项只做 worker 主动截断 SSE：HTTP 200 + 前 N 个完整内容事件 + 无 stop/[DONE] + EOF。它不同于生成前 503，也不是客户端取消或 TCP RST。
- 已编写 docs/m0-stream-truncation-task.md，说明配置、生成前非流式拒绝、循环内 send_event 后 return、finally 释放与验收。延续用户要求导师编写测试的安排，新增四项 TruncatedStreamTests，未代写生产故障分支。
- 全套 28 项已实际执行：既有 24 项通过，新增四项尚未通过（CLI 无 truncate_stream 选项、MockConfig 无 fail_after_tokens 等接口）。新测试当前尚未进入实际截断路径，不记完成。
- 下一最小实现：扩展 failure_mode/CLI、追加 fail_after_tokens 并校验、非流式 400/stream_required、内容发送后按 index+1 判断并直接 return。修正后目标为全套 28 项通过。
- 未修改用户 server.py；未提交/推送。知识验收、真实取消/超时与负载基线仍待推进，整个 M0 未完成。

## 2026-12-08：流截断代码审查

- 用户已增加截断配置和循环退出；配置边界测试通过，但当前未整体通过。
- 实测 CLI 启动 AttributeError：定义 --fail-after-tokens 却读取 args.failure_after_tokens。正常模式/503 CLI 也因此退化，须修正为 args.fail_after_tokens。
- 实测配置截断 1/2/3 段时实际发送 2/3/4 段；条件在发送后使用 >，应为 >=。已有 return 与统一 finally 释放方向正确。
- 非流式模式拒绝放在 handle_non_stream，晚于容量预留；导师新增满载验证，复现 429 != 400，须将其前移到 acquire 之前。
- 完整执行 29 个测试方法：23 项通过、6 项存在失败，unittest 含子用例共报告 8 failures；CLI 临时进程均已退出。本次未修改用户 server.py。
- 下一最小任务：修正参数名、比较符与校验位置，并将 CLI --fail-after-tokens 默认值从 2 对齐为 1，再跑完整回归。M0.2b2 未通过，不进入真实取消任务；知识掌握无新增验收结论。

## 2026-12-08：截断验收与真实客户端超时/关闭

- 用户已修正 CLI 参数名、>= 数量判断和 acquire 前模式校验，原 29 项全部通过。
- CLI 默认值仍为 2；导师添加默认值端到端回归，先复现 2 != 1，再仅将默认值改为约定的 1；核心截断逻辑未改。
- 新增 test_cancellation.py 三项真实连接测试：首内容前读超时、首内容后显式关闭、普通响应头等待超时。没有 mock socket/sleep 或注入 OSError；观察真实写入错误/请求 finish，随后确认新请求可获取容量。
- 完整执行 33 项，全部通过。一次样本的关闭→handler finish 为 201.0/243.5/291.0 ms，均观察到写入错误；仅为测试配置下的功能时间线，非保证、分位数或优化成果。
- 当前能力是最终回收，time.sleep 期间即时取消尚未实现。客户端结束、写入发现断连、finally 释放、handler finish 必须区分，测试不代表 GPU 计算停止。
- 下一最小任务为 docs/m0-client-task.md：用户实现单请求客户端和准确结果分类/时间测量，导师继续辅助验收测试；本次尚未创建 benchmarks 代码。随后才做固定种子负载和直连基线，整个 M0 未完成。
- 已讨论相关机制但未进行新的独立知识问答，不记作掌握。无提交/推送，用户 personal-memo.md 保留不动。

## 2026-12-08：进入 M0.3a

- 先写 benchmarks/test_client.py，再运行确认 client 模块缺失；随后创建 client.py、独立 request.json、README.md。未新增依赖、未修改 worker 核心逻辑。
- 已实现标准库 HTTP/CLI、参数校验、安全结果字段、普通响应/HTTP 错误/超时/传输错误和有界 SSE 分帧；consume_sse 故意留 NotImplementedError，集中交给用户完成事件语义/测量/终态。
- 实测客户端 16 项：10 项通过，6 项 SSEClassificationTests 方法尚未通过（含畸形流子用例共报告 9 errors），均因消费函数未实现；没有跳过或伪报全通过。
- 修正两个测试夹具假设：CLI 使用独立临时普通请求，不依赖用户已改为 stream=true 的示例；Windows 不监听端口可能超时，使用真实服务端响应头前关闭来确定性验收 transport_error。生产异常分类未为这些假设而修改。
- 既有 worker 全部 33 项另行复测通过。新客户端测试需独立运行 -s benchmarks；两套合计 49 项，当前 43 项通过/6 项待实现。
- 下一最小任务：按 docs/m0-client-task.md 的八步实现 consume_sse，先普通内容/空事件/finish/DONE，再截断、取消和测量；连接清理由外层负责。目标两套全部通过后才做固定种子 trace 与负载基线。
- 未进行新的知识独立验收，不将看到说明记为掌握；无 benchmark 性能结论，无提交/推送，用户已有文件保留。

## 2026-12-08：consume_sse 编写指导

- 重新读取用户当前文件，consume_sse 中的 for iter_sse_data(response) 尚不构成合法 Python 循环；需要 for data in iter_sse_data(response):。
- 按用户询问提供完整函数参考，解释 DONE/finish 状态、单 choice 校验、非空内容计数、逐事件更新时间与取消/EOF 分类。未覆盖用户文件，未将提供参考记为用户独立掌握。
- 将参考函数仅在内存中替换后，运行六项 SSE 分类与三项分帧测试，9 项通过；该结果仅属于参考版本，原 client.py 的未完成语法及完整两套测试本次未复验，不宣称项目已全部通过。
- 下一项：用户完成当前函数并移除 NotImplementedError，再运行 benchmarks 16 项及 worker 33 项全量验收。

## 2026-12-08：M0.3a 通过，M0.3b trace 完成

- 复查用户 consume_sse，未发现阻断当前 mock 子集验收的问题；当前文件客户端16项、worker33项全部通过，M0.3a 功能完成。仅整理过时说明/未实现 CLI 提示，未代改用户事件核心逻辑。
- 按脚手架可辅助生成的协作约定，先写7项 trace 测试并确认缺模块，再实现 benchmarks/trace_generator.py。benchmarks 全部23项通过，结合本次worker33项，合计56项通过。
- 已生成 benchmarks/trace-demo.jsonl（8请求、seed42、共享请求0.5、间隔100ms），仅输入清单，未发压；分组按字符，未验证 tokenizer/KV。metadata记录运行时/生成器和取整后实际比例。
- docs/m0-trace-task.md 写明格式、取舍与下一任务。用户下一小任务为顺序重放：识别 metadata/request、调用 run_request、关联 trace_request_id、保存每请求终态与时间。先固定并发1闭环，不按计划偏移宣称开放环。
- 同时保留后续固定并发/开放环、固定种子直连原始结果和性能基线，M0尚未整体完成。无性能提升或知识独立掌握结论，无提交/推送，personal-memo.md未修改。

## 2026-12-08：M0.3c 顺序重放脚手架

- 重新读取交接与现有client/trace；按小任务协作说明调用链、输出结构和闭环边界。先写8项test_replayer测试，确认缺模块，再创建replayer.py。
- 已辅助实现trace全量有界校验、ID/偏移/API子集校验、原始字节hash、运行metadata/summary、公开mock配置声明、参数检查、拒绝覆盖和CLI；核心replay_requests明确未实现，交给用户完成。
- 运行benchmarks全套31项：原23项与新增4项前置检查通过，新增4个核心方法尚未通过（CLI1 failure，HTTP错误/截断、成功、超时/取消等子用例共5 errors），均对应NotImplementedError；没有跳过或掩盖。
- 结果可能只留metadata/部分结果且没有summary，已在任务与README说明未完成语义，不当作原始基线。没有创建长期服务、提交/推送或覆盖用户personal-memo.md。
- 用户下一项仅填replay_requests：counts初始化 → 记录实际开始 → run_request → 记录实际结束 → write_record → 累计status → 返回counts。目标benchmarks31+worker33共64项通过，然后实际重放8请求并保存参数/原始结果。
- 仍无固定并发或开放环发压、无性能结果；知识独立掌握状态无新增验收结论。

## 2026-12-08：顺序重放循环示范

- 读取用户当前循环：已开始遍历和调用 client，但未保存 run_request 返回值、结束时刻、JSONL记录与counts返回，尚未完整实现。
- 按用户要求提供完整 replay_requests 示例，仅在内存中替换参考函数运行7项重放API验收，全部通过；CLI子进程测试未包含，原用户文件未改，未声明整个项目通过。
- 讲解counts按终态初始化、保留measurement、使用相对单调时刻、逐请求写入并累计、循环外return。下一项是用户补全文件后运行benchmarks31项与worker33项，再实际保存8请求重放结果。

## 2026-12-08：M0.3c 通过，保存首份直连结果

- 复查用户当前循环，已保存measurement、实际时刻、逐请求JSONL及全部终态计数；完整benchmarks31项、worker33项共64项通过，CLI亦通过。
- 整理重放器过时说明；辅助实现run_m0_baseline.py并实际运行，输出目录排他创建，逐场景启动本机临时worker/CLI并关闭，保留完整参数、原始结果、trace/源码hash、环境及复现命令。
- 原始结果位于benchmarks/results/m0-sequential-20261208：正常模式3轮24次全部成功；503、截断、主动取消各8次；超时轮为2timeout+6HTTP429/worker_overloaded。7轮共56请求，均有完整metadata/8条result/summary。
- 校验所有运行完成、每轮8个唯一trace ID、实际时序为顺序、结果无payload、manifest源码hash与执行文件一致。实验结果不是配置推算，亦不报告稳定P99、并发吞吐或GPU加速。
- M0工程最小闭环完成（CPU mock、固定并发1），即时取消、并发>1、开放环及真实vLLM仍未实现/验证。尚未验收用户独立解释能力，不等同于知识全部掌握。
- 下一最小任务：用户解释超时轮为何2timeout+6次429，以及为何计划间隔100ms不等于10请求/s；之后进入M1最小单后端Go非流式代理，再补SSE与registry。Go1.27.1本次确认可用，GPU/云预算/vLLM版本未决不阻塞mock代理。
- 未修改用户personal-memo.md，未提交/推送或启动付费资源；全部临时服务由实验脚本关闭。后续实验复现使用新目录，保留当前结果。

## 2026-12-08：进入M1.1 Go非流式代理

- 按用户继续指令开始第一小步，不等待所有理论；M0结果解释仍待用户作答，不记为掌握。
- 创建go.mod（最低语言1.22.0，实际Go1.27.1）、cmd/gateway/main.go、internal/gateway/handler.go与handler_test.go、根README和m1-nonstream-task.md。只使用标准库，无模块下载/系统依赖安装。
- 先写7个顶层Go测试，运行确认NewHandler缺失；再实现构造/校验/启动/错误处理脚手架，forwardJSON明确501，交给用户完成。
- go build ./...和go vet ./...通过；普通go test中2项配置/请求校验通过，5项转发相关测试未通过。包括原body/固定endpoint、429/503、I/O错误与Body关闭、redirect及取消；未跳过或伪报全通过。
- 已实际尝试go test -race ./...，runtime/cgo报cc1.exe:64-bit mode not compiled in，构建失败。GCC位于C:\MinGW\bin，额外sandbox探测还有DLL重定位启动错误；不将其当业务bug或自动安装编译器，后续64位兼容工具链/Linux补验。
- 本次Go构建/测试使用GOTOOLCHAIN=local、GOPROXY=off；CLI默认本机8080和固定8001completion URL。当前SSE501，不可直接用SSE trace声称代理成功。
- 下一最小任务：用户仅补forwardJSON：NewRequestWithContext → h.client.Do → defer Body.Close → 有界读取 → 允许头/原状态/原body。完成后普通go test通过，再做Python mock真实集成；race限制单列。
- Python核心及M0原始结果未改，本次未重复运行64项Python测试；无Go代理性能结果。无提交/推送，personal-memo.md保留不动。

## 2026-12-08：M1.1 非流式转发参考实现

- 用户已开始填写 NewRequestWithContext，并导入 bytes；本次按要求提供完整 forwardJSON 参考，未覆盖用户函数。
- 使用临时 Go overlay 替换参考函数运行 go test -overlay <临时配置> -count=1 -v ./...，7个顶层测试全部通过，包括真实本机 HTTP 转发、取消传播及响应体关闭；执行后校验原 handler.go 未变。
- 验证的是参考实现，仓库中的用户函数仍未完成，不将 M1.1 记为完成；race 仍受已有 MinGW 64 位编译能力阻塞，本次未重复执行。没有性能结论。
- 下一最小任务：用户补全 forwardJSON 后运行 go test ./...，解释为何先有界读取、再 WriteHeader，以及为何 429/503 不属于 Client.Do 的网络错误；随后进行 Python mock 集成。

## 2026-12-08：M1.1真实实现与跨语言集成通过

- 用户已完成核心forwardJSON。审查发现NewRequestWithContext错误分支缺return，导师补一行并gofmt；该分支通常被构造时URL校验挡住，不将既有测试通过解释为所有分支均覆盖。
- 当前源码执行go test -count=1 ./...，7个顶层测试通过，不再是参考overlay结果。
- 新增benchmarks/check_gateway_nonstream.py，实际编译临时Go二进制，连接本机Python mock；200内容、上游503、超时504、stream=true暂501共4项全部通过。只终止脚本自建进程并清理临时产物；未记录性能数据。
- M1.1非流式功能验收完成，race仍因已有64位C编译环境问题待补。Python原64项本次未重跑，核心worker/client未改。
- 已讲解调用链和错误处理；未收到独立作答，不将阅读示范记为独立掌握。
- 下一最小任务为M1.2a：实现forwardSSE并接入stream=true分支，使用固定缓冲区逐块Read/Write/Flush。任务与验收见docs/m1-sse-task.md；SSE当前仍501，新增测试与流式集成尚待实现。M1.2b再细化慢客户端、超时和完整取消；registry尚未开始。

## 2026-12-08：M1.2a SSE示例讲解

- 用户已创建forwardSSE，但仍复制非流式ReadAll逻辑，且ServeHTTP的stream=true仍返回501。提供完整参考函数及分支接入示例，未覆盖用户代码。
- 示例区分非2xx有界错误响应与成功SSE流：校验媒体类型、32KiB缓冲、先处理n>0再判断EOF、Write/Flush及提交后异常终止；不重复发送上游请求，不补DONE。
- 本次仅提供示例及交接记录，未运行新SSE测试、不宣称参考代码或当前SSE通过验收。下一步由用户填入并接线，再新增同步流式验收并更新原501测试。独立掌握尚待作答，超时/慢客户端专项仍保留。

## 2026-12-08：SSE代码审查与M1.2a验收通过

- 用户已完成forwardSSE及stream=true接线，审查未发现当前任务范围内的新功能缺陷；保留核心实现，仅gofmt。初次go test失败来自旧stream-pending/501断言，已替换为独立流式验收，未改为接受任意状态。
- 新增internal/gateway/sse_test.go共7项顶层测试；门控真实HTTP首段到达、大于32KiB内容及末段伴EOF、503/媒体类型/超限、读取异常、Write/短写/Flush异常、真实断连取消、总超时提交前后语义均通过。现go test -count=1 -timeout 30s ./...共14项顶层测试通过，go vet ./...通过。
- 跨语言集成脚本从旧501断言升级为SSE success/truncated子场景，并增加stream=true上游503；现5项测试含6场景通过。普通JSON200/503/504回归保留。没有性能测量，未重跑原64项Python套件，race环境限制仍未解决。
- 入口日志不再误标nonstream，帮助文本明确总超时包含整个SSE。未修改personal-memo.md、未提交推送。
- M1.2a最小功能验收通过，非整个M1完成。下一最小任务M1.2b第一步：用户实现每次Write/Flush前更新写截止，真实慢客户端验收；详情docs/m1-stream-timeout-task.md。读取空闲超时、性能对照、registry与路由仍未完成。
- 用户已阅读SSE/ReadAll/缓冲解释，尚无独立作答或独立实现验收，不将其记为已掌握。
