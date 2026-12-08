# DistLLM Gateway

面向LLM Serving的网关与缓存感知调度教学项目。约一个月优先完成P0；当前只使用CPU mock，不宣称真实推理加速或生产级。

- 已有：Python mock普通/SSE、容量/故障、单请求测量、固定种子trace、顺序重放及[原始功能基线](benchmarks/results/m0-sequential-20261208/README.md)。M0的64项测试已通过。
- 已通过：M1.1非流式代理和M1.2a最小SSE转发；14项顶层Go测试与5项Go到Python mock集成测试（含成功/截断子场景）。
- 后续：SSE与后端池、Prefix-Aware、SLO准入和公平实验。P1/P2不阻塞P0。

## 文档入口

[协作约束](AGENTS.md) · [完整架构](docs/Architecture.md) · [设计](docs/design.md) · [进度与交接](docs/progress.md) · [实验](docs/experiments.md)

当前实现任务：[M1.2b慢客户端写超时](docs/m1-stream-timeout-task.md)。Go1.27.1、Python3.13.5在本机已检查；vLLM版本/GPU资源仍待确认。

## 测试

从仓库根目录执行：

```powershell
python -B -m unittest discover -s workers/mock -p 'test_*.py' -v
python -B -m unittest discover -s benchmarks -p 'test_*.py' -v
go test ./...
python -B benchmarks/check_gateway_nonstream.py -v
```

当前14项顶层Go测试与5项跨语言集成测试通过。集成脚本保留原文件名，已同时覆盖非流式和SSE；临时编译网关、启动本机mock、使用临时端口并清理自建服务，不采集性能结果。race构建因本机C编译器不支持64位失败，后续需补验，未安装系统依赖。

## 本地运行

mock可独立运行：

```powershell
python -B workers/mock/server.py --port 8001
python -B benchmarks/client.py --endpoint http://127.0.0.1:8001/v1/chat/completions --request benchmarks/request.json
```

另一个终端启动Go网关：

```powershell
go run ./cmd/gateway --listen 127.0.0.1:8080 --upstream http://127.0.0.1:8001/v1/chat/completions
```

已支持stream=false/true；benchmarks/request.json默认为stream=false。SSE成功及截断已通过功能集成，慢客户端与细化超时仍在进行，尚无直连/网关性能对照。网关不记录原始prompt或API key。
