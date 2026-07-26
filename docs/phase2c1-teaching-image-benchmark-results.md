# Phase 2C.1 首轮运行结果

这份记录只报告可复现的运行和自动技术检查。它不把模型观察或自动规则称为教师教学结论。

## 固定身份

- Benchmark：`phase2c1-teaching-image-quality` `1.0.0`
- Model：`hcs.sd15-teaching-illustration-fp16` `1.5-fp16-emaonly`
- Model SHA-256：`e9476a13728cd75d8279f6ec8bad753a66a1957ca375a1464dc63b37db6e3916`
- Workflow：`hcs.teaching-illustration-sd15-core` `1.0.0`
- Workflow SHA-256：`e25c17976054ad0122c943a22631640afd50fa52af960e839ce29cd168c1751e`
- Runtime：ComfyUI `0.28.0`, source commit `700821e1364eaab0e8f21c538a2131719fec57bf`
- Prompt profile：`soft-flat-educational-v1`
- Platform：macOS arm64 opt-in Runtime lifecycle

## Pilot

`runtime/phase2c1-pilot-v2` 使用 3 个案例和固定 seed：`obj_apple_01`、`action_wave_01`、
`class_read_01`。3/3 真实生成，3/3 通过 PNG、尺寸、图片哈希、provenance、固定身份和 Asset Manifest
技术检查；3 条评审记录均为 `pending_review`。

早先的一次 pilot 启动方式把 Runtime 放在已退出的一次性父进程中，ComfyUI 历史返回
`execution_error` / `BrokenPipeError`。该结果 fail closed，没有创建可接受 artifact。改用持续 Runtime
所属会话后重新生成成功。运行时必须保持启动 Runtime 的父会话存活；这不是放宽 history 或 provenance
校验。

## 完整基准

Run state：`runtime/phase2c1-full/run-state.json`，run id
`phase2c1-1785095674-ee847dfe`。

| 类别 | 案例数 | 技术成功 | 技术失败 |
| --- | ---: | ---: | ---: |
| `single_object` | 3 | 3 | 0 |
| `person_action` | 3 | 3 | 0 |
| `person_count` | 3 | 3 | 0 |
| `spatial_relation` | 3 | 3 | 0 |
| `classroom_activity` | 3 | 3 | 0 |
| `daily_communication` | 3 | 3 | 0 |
| `emotion_expression` | 2 | 2 | 0 |
| `cultural_scene` | 2 | 2 | 0 |
| `event_sequence` | 1 | 1 | 0 |
| `hard_combination` | 2 | 2 | 0 |
| **合计** | **25** | **25** | **0** |

每个案例使用 1 个固定 seed；总尝试数为 25。没有 pending、invalidated 或静默跳过案例。
每张图片为 512×384 PNG，并在项目控制目录登记为 `pending_review` Asset Manifest 条目。

自动报告结论：`technical_success_rate = 1.0`、`technical_failure_frequency = {}`。
自动检查覆盖 PNG signature/CRC/尺寸/大小、图片 SHA-256、provenance SHA-256、request SHA、固定
negative prompt、Runtime/model/Workflow identity，以及 Asset Manifest 单一 pending 条目。

## 教师评审状态

完整评审包位于 Git 忽略目录 `runtime/phase2c1-full/review-package/`，包含 25 张图片、案例合同、
离线 `index.html` 和 25 条空白 `pending_review` 记录。当前导入记录为 0，`reviewed` 为 0，待真实教师
评审为 25。没有自动教师评分、失败标签或“可直接用于课件”结论。

因此本轮不能声称任何类别已经教学可用，也不能从技术成功率推导失败类型。当前发布策略是：

- 所有 25 张仅可作为教师评审候选；
- 在教师提交完整评分前，不把任何案例标记为可直接用于课件；
- 没有教师证据前，不开放任何类别的自动课件使用，尤其不开放 `hard_combination`、数量/空间关系、
  事件顺序和文化场景的无复核使用。

## 后续决策

本轮证明固定入口、批量恢复、Artifact/provenance 关联和自动技术门禁可运行，但尚未回答教学质量
问题。下一步应先让真实教师完成评审包，再依据结构化标签决定是否值得只评估 prompt profile；没有教师
数据之前，不作 prompt 调优或更强模型优劣判断。若教师评审显示组合关系持续失败，后续可单独设计模型
比较或少量固定 Workflow Pack 评估；这些不属于本 PR。

图片、模型、缓存、Runtime 和报告均留在 Git 忽略的项目控制目录，不提交到仓库。
