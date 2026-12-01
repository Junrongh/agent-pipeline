# 工作区整理执行记录（2026-11-27）

本次按 [整理前盘点](workspace-audit-20261127.md) 实施目录分离、结论留存、可再生产物清理和本地主题提交。起点为 `codex/color-texture-feedback` 的 `0c7f10e`；未改写原有历史，未推送远端或创建 PR。

## 目录边界

- `src/pmg_agent/`：生产 pipeline、评审、交付与工作区清理逻辑。
- `scripts/`：通用批处理、会话证据审计、图像指标、离线报表生成器及 HTML 源模板。
- `scripts/experiments/`：21 个实验入口，含历史四材质对比、53 材质重跑、颜色回放、调色、纹理反馈和轨迹诊断。见 [入口对照与依赖说明](historical-experiments.md)。
- `docs/research/conclusions-20261127.md`：重要结论、负结果、实验边界和证据来源。
- `docs/graph-rubric*.md`：研究协议提案，保留 proposed 状态。

迁移修正了仓库根目录定位、兄弟模块导入、Python/PowerShell/Bash 启动路径、脚本间调用和测试导入。共享报表费用读取函数提取到 `scripts/comparison_support.py`，保持函数 AST 与迁移前一致；正式报表不再导入实验 runner。

历史 output 报告不批量改写；原脚本路径通过迁移说明对应到新路径，保持原始证据和来源哈希不变。

## 本地主题提交

| 提交 | 内容 |
|---|---|
| `12a6781` | evaluator v2：状态、影响和证据分离，证据不足不作为视觉通过 |
| `ac1c4fc` | 持续 creator、host 检查、节点预览、构图职责和增量请求 |
| `c7c4efc` | compare case 的交付路径与工作副本路径支持 |
| `42600c7` | 通用图像指标、共享费用读取、对比页面生成器和模板 |
| `1cb88fa` | 实验目录分离、21 个入口迁移、启动器和复现说明 |
| `bf46578` | graph rubric 原稿及待校准更新提案 |
| 本记录所在提交 | 结论、整理前快照、清理记录、生成目录忽略规则 |

这些提交按依赖顺序排列。早期主题中涉及共享文件的改动按内容切分，未将全部 runner/README/测试改动塞入首个提交。

## 保留内容与恢复快照

整理前 51 个未提交文件均已确认仍存在或映射到新路径，11 份结论来源文件 SHA-256 与盘点记录一致。没有删除原始报告、交付 SBS、build.py、调用事件、冻结参考卡、rounds/manifest 或原生会话状态。

本地恢复包：`output/reports/workspace-organization-20261127/before/`。其中 `files/` 保存当时未提交文件副本，snapshot.json 保存路径/哈希/起点提交；tracked.patch 和 index.patch 保存差异。此目录被 Git 忽略，不是远端备份。迁移映射、切片暂存快照、独立测试副本及清理明细在同级目录。

长期结论保存在 [研究摘要](research/conclusions-20261127.md)，来源路径和 SHA-256 在 [盘点 JSON](workspace-audit-20261127.json)。大型证据继续由本地 output/outputs 和 agent-state 保留，需要独立备份时应连同其输入与版本记录归档。

## 清理范围

清理了两张 HTML 生成页面、页面工具状态、output/versions 与 output/compare 的 image-metrics 缓存，以及源代码、测试和脚本下的 Python 字节码缓存。逐路径数量和体积见 [清理明细](workspace-organization-20261127.cleanup.json)。页面工具状态与生成页目录已加入 .gitignore。

没有可清理的已完成成功调用工作副本：调用现有 clean_calls 规则预检返回零个目标。`.runtime` 工具安装、原生会话及未确认的工作副本保留。当前对比交付页面作为本地交付展示保留；清理的是临时展示页及可重算缓存。

清理前验证所有目标都位于本仓库内，拒绝链接及含链接目录。没有使用 git clean、递归清空 output 或批量删除 agent-state。

## 重新生成

以下命令只重建页面/指标，需相应本机依赖和保留的实验归档；完整指标运行会重新填充缓存。

```powershell
# 重建交付对比及指标缓存。
& 'D:/engine/conda/envs/pcda/python.exe' -X utf8 scripts/compare_deliveries.py

# 重建四材质版本对比及指标缓存。
python -X utf8 scripts/visualize_versions.py --metrics-python D:/engine/conda/envs/pcda/python.exe

# 重建瓷纹追踪展示页，需要本机 answer-me-with-html skill。
python -X utf8 scripts/experiments/visualize_pipeline_trace.py output/reports/porcelain-prompt-trace-20261127-run --bootstrap output/reports/porcelain-prompt-trace-20261127

# 重建整理前的分类概览，不是最新状态展示。
$env:AM_HOME = Join-Path (Get-Location) 'visualization/html/.answer-me-with-html'
node C:/Users/Junrong/.agents/skills/answer-me-with-html/scripts/am.mjs render docs/workspace-audit-20261127.visual.md -o visualization/html/pages/workspace-audit-20261127.html --no-open
```

## 验证

- 迁移后的全部 unittest：61 项通过，包含本机 SAT 构建、渲染和交付复验；模型响应使用测试 fixture，没有启动真实生成模型。
- 从暂存内容独立导出验证：evaluator 主题 13 项；creator 主题 31 项；compare 路径主题 2 项；实验迁移选优规则 1 项，均通过。
- PMG 环境 19 个工具/实验模块、PCDA 环境 3 个指标实验模块导入成功，仓库 ROOT 均指向当前仓库；全部脚本及测试源码编译检查通过。
- 新 Python CLI 的 --help、PowerShell 重跑入口 -DryRun 通过；DryRun 显示 53 个案例中 0 个待运行，没有重启模型。Bash wrapper 已修正目录层级；本机未找到 Git Bash，未执行 Bash 语法解析或实跑。
- 两套 Python 环境职责保留：PMG 含 SAT 和 pipeline 依赖；PCDA 含完整感知指标依赖。没有为了整理而安装或变更环境。

本轮没有重新评价历史材质、重新执行完整模型实验或重新计算所有感知指标；旧结论仍适用各自报告中的实验范围和限制。
