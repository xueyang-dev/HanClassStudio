# Phase 2C.1 SD 1.5 消融首轮结果

本报告区分自动技术结果和人工教学评审。教师评审尚未导入时，不把工程抽样观察称为教师结论。

## 固定身份

- Model：`hcs.sd15-teaching-illustration-fp16` `1.5-fp16-emaonly`
- Model SHA-256：`e9476a13728cd75d8279f6ec8bad753a66a1957ca375a1464dc63b37db6e3916`
- Workflow：`hcs.teaching-illustration-sd15-core` `1.0.0`
- Workflow SHA-256：`e25c17976054ad0122c943a22631640afd50fa52af960e839ce29cd168c1751e`
- Runtime：ComfyUI `0.28.0`, source commit `700821e1364eaab0e8f21c538a2131719fec57bf`
- Platform：macOS arm64 opt-in lifecycle

## Pilot

Pilot `obj_apple_01 × A/B/C × 3 seeds` 生成 9/9 成功，A/B/C 的 provenance 参数与 prompt trace 均通过。
技术失败和近纯色预警均为 0。Pilot review package 有 9 条空白评审记录。

## 完整运行

Run id：`phase2c1-ablation-1785135763-338802ab`。

| 配置 | 总数 | 技术成功 | 技术失败 | 成功率 | 平均生成秒数 | 近纯色预警 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| A 当前基线 | 18 | 18 | 0 | 1.0 | 35.011 | 0 |
| B 仅采样参数 | 18 | 18 | 0 | 1.0 | 49.012 | 0 |
| C 参数 + prompt | 18 | 18 | 0 | 1.0 | 45.585 | 0 |
| **合计** | **54** | **54** | **0** | **1.0** | — | **0** |

六个案例类别均为 9/9 技术成功：单物体、空间关系、两人交际、人物动作、精确人数、课堂活动。
没有缺失输出、重试、pending/invalidated 结果或技术 failure code。

## 评审包

完整评审包位于 Git 忽略目录：
`runtime/phase2c1-sd15-ablation-full/review-package/`。

- `comparison.html`：按 case/seed 并排显示 A/B/C；
- `experiment-manifest.json`：案例、配置、身份、结果和 provenance 索引；
- `teacher-reviews.pending.json`：54 条 `pending_review`；
- `teacher-reviews.csv`：54 条空白人工评审表；
- `images/`：54 张评审副本。

当前人工评审为 54 pending、0 reviewed、0 imported；failure tag frequency 为空，不能据此声称教师
认为任何配置更好或更差。

## 工程抽样观察（待教师确认）

以下是对少量对照图的工程检查，不是自动评分，也不是教师结论：

- `action_wave_01` 的抽样中，A/B 出现多人场景，C 出现手部特写；这提示 `wrong_count` / `wrong_action`
  需要教师确认；
- `space_between_01` 的抽样中，三组都出现了植物、书本/盆栽关系偏离目标的迹象；这提示
  `missing_object` / `wrong_spatial_relation` 需要教师确认；
- `daily_greet_01` 的抽样中，C 有明显疑似文字伪影；这提示 `text_artifact` 和交际动作准确性需要教师
  确认；
- `class_pair_01` 的抽样中，配置间构图和人物朝向差异较大，不能仅凭技术通过判定课堂可用性。

这些观察没有写入评审记录，必须由真实教师逐图评分后才能聚合。

## 当前决策

当前证据证明三组配置都能稳定通过受控生成和技术合同，但尚不足以判断“参数改善是否显著”或“瓶颈
更偏参数还是模型”。因此本轮不更新固定 prompt/sampler，不修改生产配置，也不宣称 SD 1.5 已达到教学
质量门槛。

下一步门槛：完成 54 张的真实教师评审；若 B/C 在视觉完整性上提升但人数/动作/空间关系仍失败，限制
SD 1.5 使用范围并另开更强模型评估；若 C 在多数简单案例的教师评分稳定提升且无回归，另开小型生产
prompt/sampler PR；若三组评分差异小，停止继续调参并评估新的固定 Model Package。

图片、模型、缓存、Runtime、state、report 和评审包均未提交 Git。
