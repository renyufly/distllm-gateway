# 环境与实验记录

## E000：启动环境检查（2026-12-08）

性质：环境检查，非性能实验。工作目录 D:\Code\distllm-gateway。

| 检查 | 结果 |
|---|---|
| 仓库 | main 无历史提交；初始仅 AGENTS.md，未跟踪；无现有测试 |
| 系统 | Python platform 报告 Windows 11 10.0.26200；16 逻辑 CPU |
| Go / Python | go1.27.1 windows/amd64 / Python 3.13.5 |
| Python 环境 | D:\Anaconda3\python.exe；httpx 0.28.1；无 vllm/torch/fastapi/uvicorn |
| GPU/CUDA | nvidia-smi、nvcc 不在 PATH；CIM 拒绝访问，实际硬件未确认 |
| 容器 | Docker CLI 29.9.3、Compose v5.7.0；Linux 引擎管道不存在 |
| WSL | wsl --list --verbose 返回 E_ACCESSDENIED，发行版情况未知 |
| 网络 | 以下四个站点 curl HTTP=000，错误为无法解析主机名；仅代表本次终端环境 |

复查命令（PowerShell，工具不存在时会报错，无需据此安装）：

```powershell
git status --short --branch
git diff --stat
git diff --cached --stat
go version
python --version
python -c "import sys, os, platform; print(sys.executable); print(platform.platform()); print(os.cpu_count())"
python -m pip show vllm torch fastapi uvicorn httpx
nvidia-smi --query-gpu=name,memory.total,driver_version --format=csv,noheader
nvcc --version
docker version
docker compose version
wsl --list --verbose
$networkTargets = @('https://github.com/vllm-project/vllm','https://docs.vllm.ai/','https://pypi.org/simple/','https://proxy.golang.org/')
foreach ($networkTarget in $networkTargets) {
    curl.exe -I --connect-timeout 5 --max-time 10 --silent --show-error --output NUL --write-out '%{url_effective} HTTP=%{http_code}\n' $networkTarget
}
```

## E001：单 mock worker 直连（计划，未运行）

先完成 M0.1 的普通响应与 SSE 正确性，再做 M0.2 的负载基线。当前没有启动命令或请求命令的实际成功记录；实现后补齐，不能将以下配置视为测量数据。

- 类型：CPU mock；无模型推理、无真实 KV 命中。
- 初始配置建议：ttft_ms=200、token_interval_ms=50、output_tokens=4。
- M0.1 保存客户端发起、首个非空内容、后续内容和结束时间，使用单调时钟。
- 先人工 curl，再使用按 SSE 空行边界解析的客户端；网络读取块不能直接当 SSE 事件。
- M0.2 固定请求 trace 与随机种子，记录容量、故障模式、warmup、重复次数、请求数、到达方式与超时。
- 输出原始 JSONL：request_id、状态、HTTP 状态、首内容/末内容/总延迟、模拟 token 数、错误类型；不保存原始敏感 prompt。
- 成功/失败/拒绝/超时/主动取消分别报告；超时在请求失败统计中明确计入，部分输出后断流不计成功。不要只统计成功请求的延迟而省略失败率。
- TTFT 不计 header、role 或空事件；少于两个内容 token 时 TPOT 为空。当前一事件一模拟 token 的约定仅对 mock 成立。
- 后续直连与网关比较复用同一配置和请求 trace，记录开销与波动，不预填性能提升数字。

真实 vLLM 实验另建记录，锁定后端版本/commit、模型、tokenizer/chat template、硬件与采样配置后再运行。

## 设计审查追加：实验有效性检查（计划，未运行）

- 固定 TTFT 的 M0 worker 只能验证协议与代理开销，无法验证 Prefix-Aware 的延迟收益。策略模拟需要独立、有界且参数可追溯的缓存/工作量模型；模拟假设与调度器估计分开，避免调度器按照同一公式打分又用该公式证明自己正确。真实收益仍需真实后端实验。
- Prefix 实验至少包含：无共享前缀（索引纯开销）、共享前缀（潜在收益）、热点倾斜（局部性反而增加等待）、淘汰/重启（估计失效）。短 prompt/长 decode 场景不应预设前缀路由有利。
- 真实缓存 counter 按实验窗口取增量，处理 worker 重启/计数器重置；多个 worker 的命中率按总命中量/总合格量计算，不简单平均百分比。无逐请求遥测时只报告聚合观察，不声称每次路由已证实命中。
- 开放环必须记录计划发送时间和实际发送时间；负载生成器达到并发上限时不能静默延迟请求、把实验变为闭环。记录发压端限流/调度滞后；只统计已发请求会漏掉负载不足问题。
- 性能对照须控制真实后端配置、输出长度、采样、缓存冷热、GPU 总资源和请求 trace。消融分别关闭前缀项、负载项、预测与准入，避免把更多资源的收益算作策略收益。
- Goodput 以预先声明的测量窗口和联合 TTFT/TPOT SLO 定义，超时/失败/拒绝不算成功；明确 warmup 与窗口边界/排空处理。初版只预测 TTFT 时，TPOT 仍独立测量。
- 误拒绝没有天然可观测的反事实标签；需要可控模拟 oracle、隔离重放或抽样对照，并说明它们受时变负载影响。不能直接把所有拒绝算作误拒绝或正确拒绝。
- P99 需报告样本数和重复波动，少量请求只作功能探测；发压机/worker 同机资源争用单列为局限。

## E002：M0.1 HTTP 脚手架验收（2026-12-08，已运行）

性质：正确性测试与 CLI 冒烟，非性能实验。Python 3.13.5 标准库，本机回环，无模型/GPU。

```powershell
python -B -m unittest discover -s workers/mock -p 'test_*.py' -v
python -B workers/mock/server.py --port 8001 --ttft-ms 200 --token-interval-ms 50 --output-tokens 4
```

启动命令需单独终端保持运行；另一终端执行：

```powershell
curl.exe --fail-with-body --max-time 5 http://127.0.0.1:8001/v1/chat/completions -H 'Content-Type: application/json' --data-binary '@workers/mock/request.json'
```

实测结果：

- 8 项 unittest 全通过。普通响应测试使用 ttft_ms=0、token_interval_ms=0、output_tokens=3；等待测试使用 60/30/3，检查完整响应前至少经过约定等待，不以精确毫秒作为验收。
- CLI 冒烟实际使用 --port 0（系统分配空闲端口）、0/0/4 参数，通过启动输出获取 endpoint，再执行上面的 curl 请求；content 为 mock_0 mock_1 mock_2 mock_3。
- 临时将请求对象 stream 设为 true，curl 观察到 HTTP 501 和 stream_not_implemented；原 request.json 保持 false。临时 worker 进程验证后关闭。
- 沙箱内 socket connect 返回 WinError 10013；本机测试在获准的沙箱外执行，未用跳过测试或 mock socket 冒充成功。
- SSE、并发容量、失败注入、取消回收和原始负载 JSONL 尚未实现/运行，E001 基线仍未完成。不报告 TTFT 分位数、吞吐或缓存收益。

## E003：用户 SSE 实现审查（2026-12-08，未通过）

执行 E002 的 unittest 命令，通过获准的沙箱外本机回环运行：8 项中 7 通过、test_stream_is_explicitly_unimplemented 失败（200 != 501）。该测试仍是旧契约，不是有效的 SSE 验收。

同次请求的 worker traceback 为 server.py:180 的字符串解包 ValueError；响应头已先发出 HTTP 200，但没有生成有效内容事件。HTTP 状态成功不能证明流成功。

静态审查另发现两处 send_json 应为 send_event；该问题当前被解包异常遮蔽，未声称已在真实流中走到。用户修复后再验收事件边界、内容、唯一 [DONE] 与时间线。本次未修改实现，无性能数据。

## E004：修正后的 SSE 验收（2026-12-08，已通过）

命令仍为 python -B -m unittest discover -s workers/mock -p 'test_*.py' -v。本机真实 HTTP，获准的沙箱外执行，无 GPU/外网；10 项全部通过。

- 普通/流式内容一致；所有 chunk 的 id/created 一致；object/model/choices 正确；只有一个 finish_reason=stop 事件与一个最后的 [DONE]；每帧有 data 前缀及双换行。
- 单 token 输出仍有完整结束事件；零等待与非零等待配置分别覆盖。
- 时间线配置：ttft_ms=200、token_interval_ms=200、output_tokens=3。一次实测首内容 201.6 ms，后续间隔 200.7/200.7 ms。客户端使用 monotonic 并按空行记录事件完成时间；测试用宽松的下界检查首段/间隔，观察结果仅为功能探测，不是分位数、吞吐或性能收益。
- CLI/curl -N 另用 200/50/4 配置、系统分配端口；观察到四个正确内容事件、一个 stop 结束事件、唯一 [DONE]，进程已清理。该探测未保存延迟样本或声称精确 TTFT。
- 未进行并发容量、断连回收、故障注入与负载基线。M0.2a 下一步测试需求见 m0-capacity-task.md；E001 仍未完成。

## E005：容量测试（2026-12-08，18 通过 / 1 失败）

执行 python -B -m unittest discover -s workers/mock -p 'test_*.py' -v，获准的沙箱外本机回环。原 10 项加新 9 项，共 19 项；唯一失败为 test_capacity_rejects_zero_negative_bool_and_out_of_range 的 capacity=0 子用例，ValueError 未抛出。其余 18 项通过。

新增测试用配置 0/0/1、capacity=1 或 2，通过测试 handler 的 Event gate 在真实生成准入后暂停请求，稳定构造满载，再显式放行并等待请求清理结束；不以任意 sleep 猜测并发关系。capacity=1024 仅作合法配置启动冒烟，不是 1024 并发负载实验。

异常测试在普通/SSE 生成入口、响应 header 提交前/后注入 ConnectionResetError，覆盖生产 acquire/finally/release 和 do_POST 错误路径。提交后客户端收到 200 空响应，测试将其视为截断，不接受伪造完成。未验证真实客户端断连速度，不宣称 GPU/模型资源回收。

CLI 测试使用 --capacity -1，确认配置校验返回退出码 2；没有启动持久进程或外部网络访问。本次是功能验收，无吞吐或缓存收益结论。下一步修正 capacity=0 后重跑。

## E006：容量复测与下一任务红色测试（2026-12-08）

运行同一 unittest discover 命令。加入新测试前，用户已修正 capacity 下界，19 项全部通过。

随后加入 test_faults.py 四项验收，再运行全套：23 项中既有 19 项通过；新增 CLI 用例失败（不认识 --failure-mode），新增其他三项因 MockConfig 缺少 failure_mode 参数未通过（报告共 8 个错误子用例）。这是下一任务尚未实现的明确红色状态，不是故障功能已验收。

新测试计划用 capacity=1 和 0/0/1 模拟参数，经真实 HTTP 连续请求生成前 503，并通过测试 finish 观察确认 finally 完成；但当前因缺配置接口，尚未进入该故障路径。未声称已观察 503 或资源释放。无吞吐/取消时延结论。

## E007：故障功能与 CLI 入口复核（2026-12-08）

用户实现后原 23 项通过；直接构造 failure_mode=http_error 的服务已观察到预期 503 JSON、400 校验优先及 capacity=1 连续请求不泄漏。

补充合法 CLI 参数端到端测试后，执行完整 unittest discover：24 项中 23 通过，test_cli_http_error_mode_reaches_live_worker 失败（200 != 503）。命令使用 --port 0 --ttft-ms 0 --token-interval-ms 0 --output-tokens 1 --capacity 1 --failure-mode http_error；在临时服务就绪后发送 stream=true 请求。实际仍生成正常 SSE，原因是 CLI 构造 MockConfig 未传故障参数。

临时进程和连接已清理；本次新增回归测试，未修改服务实现。无性能或真实取消结论。

## E008：生成前故障复测与流截断红色测试（2026-12-08）

用户修正 CLI 后执行完整 unittest discover，原 24 项全部通过，包括真实 CLI 启用 http_error 后返回 503。

新增四项 TruncatedStreamTests 后再运行：28 项中既有 24 项通过、新四项未通过。MockConfig 不接受 fail_after_tokens，CLI 尚无截断选项，故测试未运行到截断行为；失败含一个 CLI 启动断言与多个缺接口错误子用例。

新任务预设 0/0/4、capacity=1，分别截断在 1/2/3 个事件；HTTP/1.0 body EOF 本身可正常返回，验收需确认缺少 stop/[DONE]。这是待实现的功能验收配置，不是已经观察到截断结果。临时 CLI 进程均已清理；无性能或取消时延数据。

## E009：截断实现审查（2026-12-08，未通过）

用户实现后先跑原 28 项，报告 7 failures（含子用例）。CLI 因 args.failure_after_tokens 不存在启动失败，实际执行 --port 0 也复现同一 AttributeError。程序化配置截断 1/2/3 段，实际帧数为 2/3/4。

新增 test_stream_requirement_is_checked_before_capacity_admission：用真实信号量占满生成池后发送非流式请求，预期 400/stream_required，实际 429。测试未替换预留/释放代码。

重跑全套 29 个测试方法：23 项通过、6 项有失败，unittest 汇总 8 failures（含同一方法的三个数量子用例）。尚不能报告截断任务通过；本次无业务修复、无性能结论。

## E010：截断复测与真实客户端回收（2026-12-08，33 项通过）

原 29 项经用户修正后全部通过。新增 CLI 默认值回归观察 2 != 1；仅把默认值对齐为 1，再加入三项真实客户端测试，完整 unittest discover 共 33 项全部通过。

| 场景 | 模拟配置 TTFT/间隔/输出 | 客户端动作 | 关闭→handler finish（一次样本） |
|---|---|---|---|
| 首段后主动关闭 | 0/100/4，capacity=1 | 收到首个完整内容事件后关闭 response 和 socket | 201.0 ms |
| 普通响应超时 | 300/0/1，capacity=1 | 生成入口同步后以 50 ms 读上限等待 header，超时后关闭 | 243.5 ms |
| SSE 首内容超时 | 300/50/2，capacity=1 | 收到 header 后以 50 ms 读上限等待内容，超时后关闭 | 291.0 ms |

均观察到真实 OSError，实际请求 finally 执行结束后观察 handler.finish，随后新请求 HTTP 200 验证额度恢复。时间为单次样本，不等于精确 release 时刻，也不构成保证上界；测试用 2 秒等待清理的宽限仅适用于这些小配置，不能外推所有 30 秒模拟等待。

没有强制 TCP RST、没有模拟 socket/替换 sleep，也未验证实时中断等待。该结果明确展示客户端退出不等于 worker 立即释放。下一步客户端分类/测量与负载基线尚未实现；无吞吐或 GPU 收益结论。

## E011：M0.3a 脚手架验收（2026-12-08，部分完成）

先运行客户端测试，确认缺 client 模块；实现脚手架后，修正两项夹具问题：CLI 独立临时 JSON 请求，传输错误用真实 peer 在响应 header 前关闭（不假定 Windows 本机拒绝连接必在 200 ms 内返回）。

```powershell
python -B -m unittest discover -s benchmarks -p 'test_*.py' -v
python -B -m unittest discover -s workers/mock -p 'test_*.py' -v
```

最新实测：客户端 16 项中 10 通过，6 个 SSE 消费/分类测试方法因 NotImplementedError 未通过（含子用例共 9 errors）；worker 33 项全部通过。客户端正常模式、错误状态、header timeout、peer EOF、CLI 单行 JSON、有界分帧已验收；真实正常 SSE 的统计/截断/取消仍待用户实现，不能把新套件记为全通过。

测试基于本机回环，获准的沙箱外执行；未访问模型/GPU或外部网络。普通结果不记录内容，非流式 first_content/tpot/output_tokens 为空。未生成随机负载、原始 trace 或性能基线；M0 尚未完成。

## E012：讲解参考函数验证（2026-12-08）

为说明 consume_sse 写法，仅在内存中替换该函数，运行 test_client.SSEClassificationTests 六项及 SSEFramingTests 三项，9 项通过。真实本机 HTTP，未修改用户 client.py。该验证不等于用户当前文件或完整 49 项通过，不产生 benchmark 数据。

## E013：单请求验收与 trace 生成（2026-12-08）

用户完成 consume_sse 后，实际文件的客户端16项与worker33项均通过。随后先写7项trace测试并确认缺模块，实现生成器后 benchmarks 全套23项通过；本次两套共56项通过。

生成命令（输出文件已存在，不重复覆盖）：

```powershell
python -B benchmarks/trace_generator.py --count 8 --seed 42 --shared-ratio 0.5 --interval-ms 100 --output benchmarks/trace-demo.jsonl
```

产物：1行metadata + 8行请求；Python3.13.5、generator=distllm-synthetic-text-v1、4个共享组请求、构造前缀448字符、tokenizer=null。SHA256：8f018a17ab7cd0f4f7ade017b85ee7e22a381c00c5fd03b941b325bd366b47ae。

验证同种子记录一致、不同种子实际payload变化、共享取整/等字符长度、计划偏移、RNG隔离、CLI JSONL与拒绝覆盖。没有发送此trace、没有实际到达率/吞吐/分位数结果；计划间隔100ms不等于已验证10请求/s。下一步顺序重放后才保存直连测量结果，闭环与开放环另报。

## E014：顺序重放器脚手架验收（2026-12-08，部分完成）

先运行test_replayer确认缺模块；创建脚手架后，完整benchmarks命令执行31项，27项通过，4个核心行为测试方法未完成（unittest报告1 failure和5 errors，含子用例）。输入校验/hash、非法trace不创建输出、拒绝覆盖和参数校验已通过。

HTTP成功/503/截断/timeout/cancelled与真实CLI重放尚因replay_requests未实现而未通过；不能声称已实际重放demo或产生完整结果。测试的临时文件/服务自动清理，不访问外网。现有23项客户端/trace回归均通过，本次没有修改worker实现。

## E015：顺序循环参考验证（2026-12-08）

仅内存替换 replay_requests，真实本机HTTP运行7项API/输入输出验收，全部通过，含成功顺序、503/截断继续和超时/取消记录。CLI子进程测试未运行（会读取原文件），用户 replayer.py 未修改。此结果只属于示范版本，不是当前文件的完整回归或demo基线结果。

## E016：首轮直连mock功能基线（2026-12-08，已运行）

用户当前文件benchmarks31+worker33共64项全部通过。实验脚本实际运行并保存 [manifest](../benchmarks/results/m0-sequential-20261208/manifest.json) 与 [原始结果说明](../benchmarks/results/m0-sequential-20261208/README.md)。

```powershell
python -B benchmarks/run_m0_baseline.py --output-dir benchmarks/results/m0-sequential-20261208
```

该目录已存在，复现用新目录，不覆盖。Python3.13.5/Windows/本机回环，固定8请求trace、seed42、顺序闭环并发1、warmup0；正常配置200ms/50ms/4模拟token/capacity2，正常重复3次，其余每场景1次。配置、实际CLI命令、git HEAD及执行源码hash见manifest（新增脚本可能尚未提交，源码hash为实际版本依据）。

| 场景 | 结果 | 本次循环时长 |
|---|---|---|
| 正常1/2/3 | 每轮8success | 2931.3/2986.2/2894.8 ms |
| http_error | 8HTTP503 | 88.3 ms |
| 截断2段 | 8truncated | 2122.8 ms |
| TTFT300ms、read50ms | 2timeout + 6HTTP429/worker_overloaded | 197.5 ms |
| 两段后取消 | 8cancelled | 2112.5 ms |

正常24样本首内容201.8–236.1ms、模拟TPOT50.4–51.1ms；仅观测范围，不报告稳定P99或系统优化。超时后名额未即时释放导致429，未透明重试。7轮56请求、每轮8条result及summary、原始tracehash与当前源码hash均校验一致；约53KiB小型结果保留。

脚本结束每场景后终止自己的mock进程，包括可能仍有残余计算的超时场景；不以进程退出证明优雅请求回收。客户端/worker同机、HTTP/1.0连接关闭、固定模拟延迟、无GPU/真实缓存；计划偏移未执行，不代表开放环10请求/s。并发>1和真实vLLM对照留待后续，M0最小工程闭环通过而非完整性能工程完成。

## E017：Go代理脚手架验收（2026-12-08，部分完成）

环境Go1.27.1 windows/amd64，CGO_ENABLED=1；module最低语言声明1.22.0，无外部依赖。本次命令以GOTOOLCHAIN=local、GOPROXY=off执行，未下载工具链/模块。

先运行go test ./...复现NewHandler未定义；添加脚手架后，go build ./...与go vet ./...通过，go test ./...仍未通过：7个顶层测试中2个校验通过，5个转发相关测试及其子用例因forwardJSON占位501失败。不得记为网关转发已完成或已测开销。

go test -race ./...实际构建失败，runtime/cgo的cc1.exe报64-bit mode not compiled in。PATH现有GCC不满足本次race构建，未安装系统依赖；后续补验，不把普通测试结果替代race。

测试以httptest真实HTTP验证endpoint/状态/redirect/取消，受控RoundTripper仅用于稳定注入网络/读取错误并检查Body关闭，不冒充真实模型。Python64项本次未重跑（实现/结果未改）；M0基线保留，Go代理集成/性能对照待核心实现后运行。
# M1.1 参考实现验证（2026-12-08）

- 对象：聊天中提供的非流式 forwardJSON 参考实现；通过临时 Go overlay 注入，未改用户 handler.go。
- 命令：GOTOOLCHAIN=local、GOPROXY=off；go test -overlay <临时 overlay.json> -count=1 -v ./...。
- 结果：7个顶层 Go 测试全部通过，含固定 endpoint/原始 body、429/503、I/O 错误、响应大小限制、Body.Close、重定向不跟随及真实 HTTP 取消传播。
- 边界：这不是当前未完成函数的通过结果；未执行性能实验。race 的既有工具链阻塞仍未解决。

## E018：M1.1真实源码与Go→Python集成（2026-12-08）

- 功能验收，非性能实验。实际源码补一处错误分支return并gofmt；GOTOOLCHAIN=local、GOPROXY=off下执行go test -count=1 ./...，7项顶层测试通过。
- 复现：python -B benchmarks/check_gateway_nonstream.py -v。脚本离线编译临时Go网关，启动本机Python mock服务器，每例独立参数，使用临时端口；仅停止自身进程，二进制和日志在临时目录清理。
- 结果4/4：普通200且内容等于配置生成内容；http_error保留503/injected_failure；mock TTFT300ms、间隔0、网关总超时50ms返回504/upstream_timeout；stream=true明确501/stream_not_implemented。
- 正常配置TTFT10ms、间隔5ms、4模拟token；断言响应内容及状态，不以墙钟阈值宣称性能。超时用例不证明worker即时取消。race未复跑，旧工具链阻塞保留；原64项Python测试本轮未重跑。
- 此脚本最后一项是当前阶段的能力边界，SSE实现时必须更新为真实流式验收；不是永久要求拒绝stream=true。

## E019：SSE最小功能验收（2026-12-08）

- Go1.27.1、Python3.13.5，本机CPU mock，不是性能实验。复现：GOTOOLCHAIN=local/GOPROXY=off下go test -count=1 -timeout 30s ./...，以及python -B benchmarks/check_gateway_nonstream.py -v。
- 首次旧套件因stream-pending期待501失败，原因是能力已接入；移除该过时校验并新增7项顶层SSE测试后，共14项顶层Go测试通过；go vet ./...通过。
- 首段用上游等待release信号的真实HTTP验证，不靠窄sleep；大于70KB事件检查字节保持与末段EOF，受控I/O仅用于确定性读取/短写/flush异常与Body关闭。真实HTTP断连取消通过。
- 上游总超时500ms，分别验证未发响应头返回504、已发首事件保留200且客户端读取报错，没有JSON追加；不宣称500ms精度或上游引擎即时停止。
- 集成5项测试含6场景全部通过：非流式200、503、504，流式success、truncated、503。正常/截断mock TTFT10ms、间隔5ms、4模拟token，截断1段；使用已有Python客户端分类，不将字节读取块当token。
- 只运行并清理自建临时网关及mock；无长期后台进程、无结果数字或性能提升结论。慢客户端真实写阻塞与deadline、读取空闲超时尚未验收；race既有构建限制仍待处理。

