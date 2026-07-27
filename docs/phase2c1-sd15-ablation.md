# Phase 2C.1 SD 1.5 教学图片参数消融

这是一个评测与决策切片，不修改生产 Model Package、Workflow Pack、Provider Hub 默认配置或生产
prompt profile。实现位于
[`apps/api/src/hcs_api/teaching_image_ablation.py`](../apps/api/src/hcs_api/teaching_image_ablation.py)，
实验合同位于 [`benchmarks/phase2c1/sd15-ablation.v1.json`](../benchmarks/phase2c1/sd15-ablation.v1.json)。

## 固定设计

实验固定同一个 SD 1.5 模型、Runtime、Workflow、4:3 尺寸和 6 个案例，每个案例 3 个 seed：

- `obj_apple_01`：单个词汇物体；`260101`, `260201`, `260301`
- `space_between_01`：室内/桌面空间关系；`260112`, `260212`, `260312`
- `daily_greet_01`：两个人静态交际；`260116`, `260216`, `260316`
- `action_wave_01`：明确人物动作；`260104`, `260204`, `260304`
- `count_three_01`：精确人数；`260109`, `260209`, `260309`
- `class_pair_01`：多人课堂活动；`260115`, `260215`, `260315`

三组配置只在评测 runner 内绑定到受控 `TeachingImageRequest` 编译计划：

| 配置 | sampler | scheduler | steps | CFG | prompt |
| --- | --- | --- | ---: | ---: | --- |
| A | Euler | normal | 20 | 7 | 固定 `soft-flat-educational-v1` |
| B | DPM++ 2M | Karras | 30 | 6 | 固定 `soft-flat-educational-v1` |
| C | DPM++ 2M | Karras | 30 | 6 | 评测专用 `ablation-clean-modern-v1` |

C 的正向描述固定包含 clean modern educational illustration、clear visual hierarchy、simple natural
shapes、balanced composition、soft controlled colors、clear separation between people and objects、
plain background、no text；负面提示固定包含 text/letters/caption、watermark/logo、extra limbs、
fused/malformed hands、duplicate/merged people、cropped subjects、distorted furniture、blurry、
low resolution、oversaturated。

每张图片的 request、case、configuration、prompt profile、seed、artifact 和 provenance 通过 source trace、
request SHA、execution plan SHA 和 Asset Manifest 绑定。实验 runner 不接受任意 ComfyUI graph。

## 执行与评审

```bash
PYTHONPATH=apps/api/src uv run --project apps/api \
  python -m hcs_api.teaching_image_ablation run \
  --spec benchmarks/phase2c1/sd15-ablation.v1.json \
  --output-dir runtime/phase2c1-sd15-ablation-full
```

runner 支持每次尝试保存 state、Ctrl-C 后 `paused` 恢复、幂等 artifact 技术复核、失败重试和 Runtime/model/
Workflow identity 变化后的 fail-closed。真实 macOS Runtime 启动所属进程必须保持存活；本轮复用了已验证
的 Phase 2C Runtime/model 安装，输出项目仍在本 worktree 的 ignored `runtime/` 目录。

评审包由 `review-package` 命令生成，包含 `comparison.html`、原图、`experiment-manifest.json`、空白
`teacher-reviews.pending.json` 和 `teacher-reviews.csv`。人工字段为 visual_quality、prompt_adherence、
object_count_accuracy、action_accuracy、spatial_relation_accuracy、teaching_usability、anatomy_quality、
needs_regeneration、failure_tags、reviewer_notes。任何自动预检都不填教师字段。

## 自动检查边界

自动检查 PNG signature/CRC/尺寸/大小、图片 SHA-256、非空/近纯色预检、provenance SHA-256、固定 Runtime/
model/Workflow identity、采样参数、prompt profile、request/plan identity、生成耗时和 Asset Manifest 单一
`pending_review` 条目。自动检查结果不是教师教学质量结论。

## 决策门槛

只有在真实教师评审导入后，才比较三组的教学评分和 failure tags。若 B/C 只改善清晰度而关系/人数/动作
仍失败，应限制 SD 1.5 为低复杂度图并另开更强模型评估；若 C 在简单案例上稳定提升且无回归，另开
生产 prompt/sampler 变更 PR；若三组差异小，停止继续榨取 SD 1.5 并评估新的固定 Model Package。

本 PR 不执行上述生产变更。
