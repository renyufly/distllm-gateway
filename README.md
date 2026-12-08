# DistLLM Gateway

面向LLM Serving的网关与缓存感知调度教学项目。约一个月优先完成P0；当前只使用CPU mock，不宣称真实推理加速或生产级。

- 已有：Python mock普通/SSE、容量/故障、单请求测量、固定种子trace、顺序重放及[原始功能基线](benchmarks/results/m0-sequential-20261208/README.md)。M0的64项测试已通过。
- 正在做：M1.1单后端Go非流式代理。启动/校验脚手架可编译，forwardJSON待用户实现，当前返回501；SSE代理尚未实现。
- 后续：SSE与后端池、Prefix-Aware、SLO准入和公平实验。P1/P2不阻塞P0。

## 文档入口

[协作约束](AGENTS.md) · [完整架构](docs/Architecture.md) · [设计](docs/design.md) · [进度与交接](docs/progress.md) · [实验](docs/experiments.md)

当前实现任务：[M1.1单后端非流式代理](docs/m1-nonstream-task.md)。Go1.27.1、Python3.13.5在本机已检查；vLLM版本/GPU资源仍待确认。

## 测试

从仓库根目录执行：

```powershell
python -B -m unittest discover -s workers/mock -p 'test_*.py' -v
python -B -m unittest discover -s benchmarks -p 'test_*.py' -v
go test ./...
```

当前Go测试7个顶层测试中2项通过、5项待forwardJSON实现；不能把整个项目写成全部通过。go build ./...与go vet ./...通过；race构建因本机C编译器不支持64位失败，后续需补验，未安装系统依赖。

## 本地运行

mock可独立运行：

```powershell
python -B workers/mock/server.py --port 8001
python -B benchmarks/client.py --endpoint http://127.0.0.1:8001/v1/chat/completions --request benchmarks/request.json
```

另一个终端启动Go脚手架（当前未完成时返回501）：

```powershell
go run ./cmd/gateway --listen 127.0.0.1:8080 --upstream http://127.0.0.1:8001/v1/chat/completions
```

本步仅支持非流式请求，benchmarks/request.json默认为stream=false；共享SSE trace需等M1.2通过后再用于代理对照。网关不记录原始prompt或API key。
