# Phase 2C.1 教师图片质量基准

Phase 2C.1 是评测切片，不改变 Phase 2C 的固定模型、Workflow Pack 或生产 prompt profile。
它把真实生成结果与教师教学判断分开记录：技术成功只表示受控入口生成并登记了一个可验证 PNG，
不表示图片教学可用。

## 固定基准合同

案例定义位于 [`benchmarks/phase2c1/cases.v1.json`](../benchmarks/phase2c1/cases.v1.json)，schema 为
`hanclassstudio.teaching_image_benchmark.v1`，版本 `1.0.0`，首轮包含 25 个案例，覆盖：

- single object、person action、person count、spatial relation；
- classroom activity、daily communication、emotion/expression、cultural scene；
- event sequence、hard combination。

每个案例固定记录教学目标、受控 request intent、canonical prompt、固定 negative prompt、seed、尺寸、
预期人物/物体/动作/关系/场景、必须满足条件和严重失败条件。`prompt` 是可审计的 request intent；
执行器不会把案例 JSON 当作任意 ComfyUI graph 或 raw prompt API。

模型、Workflow Pack 和 Runtime identity 必须与仓库中的固定 package 合同一致：

- Model `hcs.sd15-teaching-illustration-fp16`, version `1.5-fp16-emaonly`；
- Workflow `hcs.teaching-illustration-sd15-core`, version `1.0.0`，digest `e25c17976054…1751e`；
- ComfyUI Runtime `0.28.0`, source commit `700821e1364eaab0e8f21c538a2131719fec57bf`；
- prompt profile `soft-flat-educational-v1`。

运行开始时会做 deep `generation_ready` 检查并记录 Runtime installation/process、model installation、
port 和 package identities。恢复时这些 identity 必须完全一致（只忽略检查时间）；Runtime 重启、模型
替换或 Workflow/package identity 变化会将未完成任务置为 `blocked`，要求新 run，不沿用旧 readiness。

## 执行器与恢复

实现位于 [`apps/api/src/hcs_api/teaching_image_benchmark.py`](../apps/api/src/hcs_api/teaching_image_benchmark.py)。
它只调用 Phase 2C 的 `generate_teaching_image()` 受控入口，逐 case/seed 保存
`runtime/.../run-state.json`：

```bash
PYTHONPATH=apps/api/src uv run --project apps/api \
  python -m hcs_api.teaching_image_benchmark run \
  --spec benchmarks/phase2c1/cases.v1.json \
  --output-dir runtime/phase2c1-pilot \
  --case-id obj_apple_01 \
  --case-id action_wave_01 \
  --case-id class_read_01
```

再次运行相同命令会读取已有 state：已经通过技术检查的 artifact 幂等跳过，缺失或不一致的 artifact
会重新生成；单个 case 的失败会记录 code/message/attempt 并继续后续 case。`Ctrl-C` 会保存
`paused` 状态，并定向取消当前受控 ComfyUI job；再次运行即可恢复。生成结果永远保持
`pending_review`。

完整基准只需去掉 `--case-id` 参数并使用新的 output directory。pilot 与完整基准使用不同目录，避免
把 pilot 结果误当作完整结果。

在 macOS arm64 的 opt-in 真实运行中，启动 Runtime 的所属进程必须在批量执行期间保持存活；建议由
长期运行的 API/Provider Hub 进程启动 Runtime，或在同一个持续 Python 会话中先调用
`start_runtime()` 再调用 `run_benchmark()`。一次性启动命令退出会关闭 ComfyUI 继承的 stdout 管道，
导致 ComfyUI 返回 `execution_error` / `BrokenPipeError`；这类结果会被保留为失败，不会被当作成功。

## 技术检查与报告

每个成功结果必须同时通过：PNG signature/CRC/尺寸/大小检查、图片 SHA-256、provenance SHA-256、
request SHA、固定 negative prompt、Asset Manifest 单一条目和 `pending_review` 状态检查。

```bash
PYTHONPATH=apps/api/src uv run --project apps/api \
  python -m hcs_api.teaching_image_benchmark report \
  --spec benchmarks/phase2c1/cases.v1.json \
  --output-dir runtime/phase2c1-pilot
```

报告中的 `technical_success_rate` 不是教学成功率；没有教师文件时
`teacher_review.conclusion` 必须为 `null`，失败标签频率也保持为空。技术错误 code 与教师 failure
labels 不混用。

## 教师评审包

```bash
PYTHONPATH=apps/api/src uv run --project apps/api \
  python -m hcs_api.teaching_image_benchmark review-package \
  --spec benchmarks/phase2c1/cases.v1.json \
  --output-dir runtime/phase2c1-pilot
```

命令生成 Git 忽略的 `runtime/phase2c1-pilot/review-package/`，包含本地图片、案例说明、空白
`pending_review` JSON 和离线 `index.html`。界面要求教师填写：教学目标相关性、指令遵循、数量、动作、
空间关系、课堂可用性、视觉完整性、文化与年龄适切性、是否需要重新生成、是否可直接用于课件，
并可选择结构化失败标签。界面不会预填评分；只有教师明确标记已评审后才会导出 `reviewed` 记录。

## 范围边界

该基准不做 prompt 调优、不改模型、不改 Workflow Pack、不加入 LoRA/ControlNet/custom nodes，
不自动推断教师结论，也不把图片或 Runtime/cache/report 复制进 Git。真实运行若受 macOS arm64、
磁盘、下载或 Runtime 状态阻断，state 会保留精确 blocker 和恢复命令，不通过 mock 宣称真实基准完成。
