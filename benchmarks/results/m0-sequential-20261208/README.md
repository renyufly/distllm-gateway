# M0 直连 mock 顺序实验

日期：2026-12-08。性质：CPU mock 功能基线，非真实模型/GPU性能结果。完整参数、环境、源码哈希、命令与每轮汇总见 [manifest.json](manifest.json)。输入为同一份 [trace-demo.jsonl](../../trace-demo.jsonl)。

## 实验条件

- Python 3.13.5 / Windows，本机回环；每轮新建独立 mock 进程，启动完成后重放。
- 固定8请求、seed=42、构造共享文本请求比例50%，计划偏移100ms；实际为顺序闭环并发1，不使用计划偏移，不施加固定到达率。
- 正常配置：ttft_ms=200、token_interval_ms=50、output_tokens=4、capacity=2、failure_mode=none、fail_after_tokens=1。
- warmup=0；正常模式重复3次，其他场景各1次。输入/输出均合成，不包含真实用户prompt；不把共享文本分组称作KV命中。
- 每个结果文件含运行metadata、8条result和最终summary；worker-config.json为实际传给本轮worker CLI的参数。结果头仍保留通用runner的 caller_supplied_unverified 标记，本实验脚本通过同一配置构造CLI并记录了命令，不是远程发现配置。

## 实际结果

| 场景 | 原始结果 | 本轮终态 | 循环时长 |
|---|---|---|---|
| 正常1 | [normal-1.jsonl](normal-1.jsonl) | 8 success | 2931.3 ms |
| 正常2 | [normal-2.jsonl](normal-2.jsonl) | 8 success | 2986.2 ms |
| 正常3 | [normal-3.jsonl](normal-3.jsonl) | 8 success | 2894.8 ms |
| 生成前503 | [http-error.jsonl](http-error.jsonl) | 8 http_error，HTTP503 | 88.3 ms |
| 发送2段后截断 | [truncated.jsonl](truncated.jsonl) | 8 truncated，HTTP200且无DONE | 2122.8 ms |
| 首内容读取超时 | [timeout.jsonl](timeout.jsonl) | 2 timeout + 6 http_error，后者均HTTP429/worker_overloaded | 197.5 ms |
| 两段后主动取消 | [cancelled.jsonl](cancelled.jsonl) | 8 cancelled | 2112.5 ms |

正常模式24条样本的首内容时间观测范围201.8–236.1ms，TPOT范围50.4–51.1ms，单位为当前mock一内容事件一模拟token。它们是本轮小样本观测，不是稳定延迟分布、引擎吞吐或调度收益；不报告稳定P99。

超时轮将首段等待改为300ms，客户端socket读上限50ms。前两个客户端超时后，worker仍占用两个生成名额，因此之后六个请求被立即429拒绝。读上限不是整个运行的总deadline；客户端退出和worker清理不是同一时刻。每轮结束会停止本脚本启动的worker，不以进程终止证明请求已优雅清理。

## 复现

在仓库根目录使用一个尚不存在的输出目录：

```powershell
python -B benchmarks/run_m0_baseline.py --output-dir benchmarks/results/my-m0-reproduction
```

[脚本](../../run_m0_baseline.py) 仅启动本机临时worker和重放进程，自动关闭自己启动的worker；拒绝复用已有目录，不覆盖此次结果。CLI返回1表示重放完成但包含失败请求，实验脚本按完整summary识别完成，不把故障场景的退出1当脚本崩溃。

trace SHA256：8f018a17ab7cd0f4f7ade017b85ee7e22a381c00c5fd03b941b325bd366b47ae。git_commit为实验开始时HEAD，新增脚本/局部说明可能尚未提交，实际执行文件以manifest的source_sha256为准。复现数值允许调度噪声，不能要求与此表逐毫秒一致。

## 验收边界与下一步

已验证完整输入→发送→分类→原始JSONL→summary闭环，7轮共56请求，每轮8条关联ID齐全，实际开始/结束时刻符合顺序执行。64项功能测试另行通过。

尚未覆盖固定并发>1、开放环、热点/长短混合矩阵、真实模型、实际缓存、稳态吞吐/尾延迟或Go代理开销。先让用户解释超时轮的结果，再进入M1最小单后端Go代理；后续直连/网关对照继续复用trace和后端配置。
