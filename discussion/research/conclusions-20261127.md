# 实验结论留存（2026-11-27）

本文件从当前本地报告与交付归档整理，防止结论仅留在被 Git 忽略的 output/outputs。源文件哈希记录在 [盘点快照](../workspace-audit-20261127.json)。这是证据摘要，不是一次新实验；未重新独立复算全部历史指标。所有相对路径以当前仓库布局为前提，大型证据仍需另外备份。

实验脚本现位于 [scripts/experiments](../historical-experiments.md)。原始报告保留当时的命令和路径；复现时将实验命令的 `scripts/<文件名>` 替换为 `scripts/experiments/<文件名>`。指标缓存和生成页面清理不影响下文原始报告与调用证据。

## 1. 持续会话和节点预览：执行能力成立，视觉提升未获证明

三个真实 Sol + evaluator 案例中，10 次 creator 调用共使用 3 个 session；18 次节点预览返回图像与归档 PNG 的 SHA-256 一致。包含一次技术修复，仍续接原 session。三个案例均构建、渲染并交付，但视觉验收全部 failed。

本次 brief 明确要求第一轮使用预览，因此只能证明可调用及返回图像有效，不能推断自主使用率。CLI、工具及会话方式同时变化，不能将结果归因于其中一项。

来源：[持续会话实测](../../output/reports/continuous-preview-20261127/analysis.zh-CN.md)、同目录 audit.json、brief.txt 和 rounds.png。

## 2. Sol 53 材质重跑：完整交付与质量边界

本次盘点直接读取 53 份 manifest：compile 53 passed、render 53 passed；visual 4 passed、49 failed。报告 summary 另记录执行验证 53/53、自主实际使用预览 51/53、核对的预览图像调用 365 次。后面三项引用既有审计，本轮未重新执行完整审计。

对历史 baseline 只有 52 对共同交付；对旧 evaluator 有 53 对。报告中多数感知/纹理指标改善，但配色仍有明显问题。费用完整覆盖仅 1 对，不支持批次总成本结论。CLI、pipeline、会话和工具均变化，不是 evaluator 单因素实验。

**当前版本又覆盖重跑六个颜色退步案例。** 报告明确保留了覆盖前快照，六例 EMD 均下降但仍差于各自 baseline，且全部视觉 failed。版本内存在不同 prompt 时点，任何均值必须绑定对应页面/summary 的快照，不能把报告前段和最新页面混为同一冻结结果。

来源：[53 材质报告](../../output/reports/compare-evaluator-continuous-20261127/analysis.zh-CN.md)、同目录 summary.json、audit.json、plan.json、selected-reruns/；当前来源路由为 output/compare/sources.json。

## 3. 颜色选优回放：可作为候选策略，尚未成为生成收益

52 对交付、348 个成功评审轮次的回顾性分析中，同分颜色优先改选 8 个材料，EMD 均值下降 3.46%，明度 W₁ 下降 6.48%，未减少评审匹配项。但 DISTS 改善/退步各 4 个，不能称逐项视觉无损。

放宽最多两个匹配项的策略损失过一个视觉通过案例；逐轮硬颜色约束有路径依赖，并出现明显匹配项损失及感知指标退步。结论是优先验证同分颜色策略，避免直接用颜色硬约束替代结构进展。

这是在已有候选上探索选择规则，没有新 creator/judge 调用，也未修改正式交付排序；不能当作反馈让模型生成更好的因果证据。

来源：[颜色选优报告](../../output/reports/color-selection-20261127/report.zh-CN.md)、analysis.json、analysis-perceptual.json。

## 4. 固定结构调色：可大幅降色差，但与可见纹理及几何覆盖耦合

纸张温和 RGB 偏移将 EMD 从 2.8801 降至 0.3541，但 DISTS/LPIPS 略退步。分位数拟合进一步降至 0.1689，却显著强化细纹理，不能以最低色差直接选优。

纸板仅修改现有渐变 RGB，将 EMD 从 10.2478 降至 3.2458，DISTS/LPIPS 改善，但 STSIM-2 退步。将同一拟合色板用于仅改变纸带宽度的结构后，EMD 变为 5.6751；按新宽度重新拟合后为 3.6871。这支持在结构变化后重新评估颜色，而不是永久冻结旧色板。

27 个构建快照完成真实 SAT 构建/渲染，包括原始重建、诊断图与重复候选。它们不是 27 个独立改善案例。没有新 judge 或独立设计师验收，仅为两材料可行性与取舍证据；未接入生产参数搜索。

来源：[固定结构调色报告](../../output/reports/color-calibration-20261127/report.zh-CN.md)、metrics.json、integrity.json 和逐材料 calibration.json、builds/。

## 5. 修订策略和多尺度纹理反馈：两例有指标改善，均未视觉通过

纸张最终 EMD 2.8801 → 0.9539，纸板 10.2478 → 7.8673，DISTS/LPIPS 均改善；纸板 STSIM-2 明显退步，两例仍视觉 failed。多尺度对比接近参考不能保证几何组织正确。

纸张 R5/R6 评审同分，R5 的颜色、感知及 STSIM-2 指标更好，现有规则仍选较晚 R6。这为验证同分选优提供具体反例；纸板则仍存在结构与颜色的取舍。

两例从头生成，初始图不同，不能把全部变化归因于新反馈，也不能泛化为 benchmark 提升。对应反馈实现部分已在 HEAD `0c7f10e`，未提交脚本主要是运行和报告复现部分。

来源：[两例纹理反馈报告](../../output/reports/color-texture-feedback-20261127/report.zh-CN.md)、results.json 和独立输出版本 color-texture-feedback-20261127。

## 6. 瓷纹构图指导：保留负结果，不能声称迁移了设计师思维

新旧运行都编译、渲染并交付，但都在轮次上限时视觉 failed。新交付 evaluator 匹配项更多，却在水平和垂直方向都偏密；最后一轮恢复了周期仍未被选为交付。

新模型说明了覆盖与内部图案，并进行了模块替换，但未采用设计师的坐标变换及 alpha 分层方法。节点数 37 → 90 不表示质量提升；匹配计数升高也不证明整体改善。反馈中的重复数量判断和选优仍有问题。

一个随机新初稿对历史 baseline 不支持 prompt 改善的因果或泛化结论。该负结果应保存，用来约束后续主张。

来源：[构图指导 findings](../../output/reports/construction-guidance-20261127/findings.txt)、同目录 comparison.json 和两个版本逐轮证据。

## 7. 设计师公开参数：描述统计与行为覆盖需要一起保存

原始 53 个主材质图共 277 个公开参数；17 个主图有参数、36 个没有。辅助隐藏图另有 20 个输入，不计主材质。该数字由既有独立 XML coverage audit 支持，本轮没有重新解析全部 SBS。

没有暴露参数不等于不可编辑；固定 seed、分辨率和取值下无可见变化，不证明全域无效。应连同工作簿、逐参数干预、通道变化、来源与覆盖审计保存，不能只留下总数。

来源：[总报告](../../output/reports/designer-parameters-batch/report.md)、[覆盖审计](../../output/reports/designer-parameters-batch/coverage-audit.md)、method-audit.md、materials/ 和 outputs/designer-parameters-20261127/。

## 8. 尚不能作为已验证实验结论的内容

- docs/graph-rubric*.md 是研究提案，尚待真实锚点、设计师校准及理解/编辑实验。
- creator-prompt-incremental-20261127 导出是当前模板与翻译，含动态占位符，不是真实调用转录；不能单独证明增量请求节省时间或 token。
- evaluator v2 的 evidence/severity 分离与 uncertain 停止有针对性测试，尚不能用历史 v1 的 4/53 当作 v2 效果。
- 旧四材质报告中的 token/费用汇总不在本轮重新核验范围内；保留原报告，不提升为已确认总体成本收益。

长期证据包至少保留：输入和哈希、brief 与 prompt 快照、冻结参考卡、配置及代码版本、原始调用记录、build.py/SBS/渲染、rounds/manifest、审计及指标 JSON。页面与指标缓存可由证据再生，原始随机模型轨迹不能由当前脚本精确重造。
