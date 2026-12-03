# Evaluator 比例／尺度 prompt 固定图对复评（2026-12-02）

本次在 dynamic-card worktree（起点 97b1a71）落实两项修改，但实验未显示尺度判断改善。未重跑 Creator。

## 实现

- `prompts/visual-evaluator/evaluate-dynamic.md`：区分 S1.c 单元内部宽高比例与 S2.a 相对画框尺度；分开横纵轴；以相同单元和地标比较重复周期；要求参考观察先于候选比较；核对“周期大／重复少”及修改方向；证据不足时使用 uncertain。保留既有 JSON 协议、动态选卡和验收标准。
- `src/pmg_agent/agents/cli.py`：stdin prompt marker 改为 `-- -`，终止可变长 `--image` 参数，防止 `-` 被识别为额外图片。
- `tests/test_codex_stdin.py`：覆盖全新／resume 调用，有／无图片四种组合。

## 固定实验

每个 prompt 在 round 4、5、6 的固定图对上各复评 5 次，合计 30 个全新会话。模型 gpt-6.1-sol，medium reasoning，fast/priority，三路并发，固定随机顺序。两组均采用修复后的图片传参；因此这是 prompt 对照，不用于估计移除警告的独立效果。

原 prompt 与历史 round 4–6 归档文本一致（规范化换行）；新版只增加辨析段落。图像采用上一轮 input-audit 已提取的原生图片字节。没有提供往轮反馈、Creator 代码、离线周期或正确答案。所有有效回答均首次通过 JSON 验证，无内容重试。首轮受限网络失败归档在 transport-failed，未计入 30 次。

重新计算灰度二维自相关的横向截面，在 35–200 px 范围内选择强峰（最大峰值 90% 以内）中最短周期：reference 约 51 px，round 4/5 约 64 px，round 6 约 73 px。结合图像和既有构建记录，三组正确的横向建议均为减小周期、增加重复。该测量不衡量整体质量，也不用于验证比例或纵向尺度建议。

## 结果

以下方向按 S2.a 横向判断及相应建议逐条非盲语义核对；match 记为相近／漏检，不强行编码为增大或缩小。每组分母 5。

| Prompt | Round | 缩小（正确） | 增大（错误） | 相近（漏检） | 方向众数一致率 |
|---|---:|---:|---:|---:|---:|
| 原版 | 4 | 0 | 5 | 0 | 5/5 |
| 原版 | 5 | 0 | 5 | 0 | 5/5 |
| 原版 | 6 | 3 | 1 | 1 | 3/5 |
| 改版 | 4 | 1 | 4 | 0 | 4/5 |
| 改版 | 5 | 0 | 4 | 1 | 4/5 |
| 改版 | 6 | 1 | 3 | 1 | 3/5 |

原版正确 3/15（20%），改版 2/15（13.3%）；反向建议均为 11/15，误判相近分别为 1/15、2/15。没有横向 uncertain。众数一致不等于正确：原版 round 4/5 稳定地判断错误。改版三组众数都为错误的增大，但每组仍出现不同方向或 match。

改版确实更经常明确区分比例与尺度，并将纵向单列为 match，但仍可能在错误视觉观察上执行正确的逻辑推导。例如 revised-r4-n2 正确描述 reference 约 10 个、candidate 约 8 个横向周期；同一 reference 在 revised-r4-n1 被写成约 5 个，在 revised-r4-n3/n5 被写成约 6–7 个。revised-r6-n2/n4 正确数出 candidate 约 7 个，却把 reference 数成约 5 个，导致反向建议。增加计数要求并未使计数可靠。

这组小样本不支持声称 prompt 改版改善准确性或稳定性，也不足以证明总体变差。不要据此启动 Creator 重跑或将该 prompt 标为已验证修复。下一步应单独验证可定位的同类地标和对应区域，或为周期性材质提供经过验证的外部尺度证据；单纯增加文字规则不足以消除本次视觉计数错误。

## 验证与归档

- 30/30 有效会话独立，30/30 原生会话含正确双图，图片哈希与原始图对一致，prompt 与归档一致；无多余 `-` 图片警告。
- 新增传参与 prompt 测试 21/21 通过。
- 完整测试 119 项，117 通过、2 失败；两项失败均为 `test_pipeline_integration` 的 Creator preview 文案断言，并用改动前 HEAD 的 CLI 和动态 prompt 在内存中复现。未修改这两项既有失败。
- `git diff --check` 通过。

实验目录（相对本 worktree）：`output/reports/scale-prompt-ab-20261202/`。`comparison.html` 提供固定图像和逐次展开证据；`summary.json`、`annotations.json`、`scale-evidence.json`、`measurements.json`、`input-audit.json` 保存分析数据；各调用目录保存 prompt、完整 JSON、events、stderr、session ID 与 usage。`run.py`、`audit.py`、`extract.py`、`report.py` 保存运行和分析脚本。测试证据为 `tests.log` 与 `baseline-tests.log`。
