# 工作区整理盘点（2026-11-27）

> 本文件保留整理前的盘点状态。后续目录迁移、清理和主题提交结果见 [整理执行记录](workspace-organization-20261127.md)；下文原 scripts 路径按 [实验目录迁移说明](historical-experiments.md) 替换。

盘点起点：分支 `codex/color-texture-feedback`，HEAD `0c7f10e`。开始整理时有 22 个已跟踪文件修改、27 个未跟踪文件；`git status --short` 将 visualization 目录折叠为一行，因此显示 26 个未跟踪条目。没有暂存改动。

本次只保存盘点和结论，并忽略 HTML 生成目录；没有删除、移动现有文件，没有提交，也没有修改生产代码。文件清单和 SHA-256 见 [盘点快照](workspace-audit-20261127.json)。该快照记录整理开始时已有改动，不包含本次新建的文档。

## 1. 应作为正式实现保留的内容

### 持续 creator 会话、工具运行与增量请求

- `src/pmg_agent/pipeline/calls.py`：修复/修订/响应重试续接真实 creator 会话；检查配套 Code Mode host；拒绝工具运行时错误；归档预览元数据；首次完整初始化后发送增量 repair/revise 请求。
- `src/pmg_agent/pipeline/runner.py`：Codex 默认持续会话并允许节点预览；续跑继承历史配置；兼容对比输出路径；视觉状态调用新的判定逻辑。
- `src/pmg_agent/__main__.py`：增加 `fresh-per-call` 对照选项和 `--compare-group`。
- `tests/test_pipeline_calls.py`、`tests/test_pipeline_integration.py`、`tests/test_pipeline_judged_integration.py`、`tests/test_pipeline_stages.py`：上述行为及评审流程的回归断言。它们同时涉及多个主题，不能仅按文件拆提交。

### 评审协议与证据不足的处理

- `src/pmg_agent/evaluator/open_rubric.py`、`open_judge.py`、`rejudge.py`、`review.py`、`src/pmg_agent/rounds/judged.py`。
- `prompts/rubric-1113/evaluate.md`，新增 `tests/test_evaluator_assessment.py`。
- 新候选评审协议 v2 区分 difference、severity、evidence；只剩 uncertain 时停止并请求证据，不再作为视觉通过。差异建议按影响程度排序，历史缺失 severity 记 unknown。
- **这是行为和协议变更，必须独立记录版本。历史实验不能直接当作当前 v2 的验证结果。**

### Creator 构图和职责说明

- 新增 `prompts/_shared/construction.md`。
- `prompts/actions/draft.md`、`prompts/actions/revise.workspace.txt`、`docs/PYSBS-GUIDE.md`。
- 内容包括空间作用范围、信号依赖、模块替换，以及明确由 pipeline 执行技术验收；BLEND 黑图说明不再把局部观察写成普遍禁令。
- `README.md` 同时介绍持续会话、增量请求、评审协议和指标，需随对应实现一并保留。

### 输出路径与批处理

- `src/pmg_agent/task/run.py`、`src/pmg_agent/pipeline/cleanup.py`：支持直接写入 compare/evaluator 的 case 与对应工作区清理。
- `scripts/compare_four.py`、`scripts/compare_four.sh`：持续会话对照参数及批次标识。
- `--compare-group` 相关改动与常规版本化重跑是不同入口，不应在未检查调用方前删除。

### 可复用的报表与审计工具（新增）

- `scripts/material_image_metrics.py`：图像指标 CLI。
- `scripts/audit_continuous_creator.py`：真实 session 和预览图像证据审计。
- `scripts/compare_deliveries.py` + **`scripts/compare_deliveries.html`**：交付对比生成器与源模板。
- `scripts/visualize_versions.py` + **`scripts/versions_report.html`**：版本对比生成器与源模板。
- **这两个 scripts 下的 HTML 是被 Python 读取的必要输入，不是可删除的生成页面。** 指标完整模式的额外依赖目前主要由 README 说明，不能假设安装 requirements.txt 就有全部依赖。

## 2. 应保留但归类为实验复现脚本的内容

目前均位于 scripts，先保留原路径以免破坏报告中的复现命令。后续可在独立提交中迁移至 scripts/experiments，并同步调用方、测试和文档。

| 主题 | 文件 | 处理建议 |
|---|---|---|
| 53 材质重跑 | `rerun_compare_evaluator.py`、`rerun_compare_evaluator.ps1`、`analyze_compare_rerun.py` | 保存为版本化批次复现工具；含日期、来源目录及本机环境约定 |
| 较早的直接生成入口 | `generate_compare_evaluator.py` | 历史入口，已被本次 rerun 流程取代；先标为 legacy 候选，不直接删除 |
| 颜色选优回放 | `analyze_color_selection.py`、`color_selection_perceptual.py`、`tests/test_color_selection.py` | 一并保留，测试直接导入回放脚本；该策略尚未接入正式选优 |
| 固定结构调色 | `calibrate_fixed_palette.py`、`measure_color_calibration.py` | 保存实验方法与来源快照；不是生产参数搜索功能 |
| 纹理反馈重跑 | `rerun_texture_feedback.py`、`analyze_texture_feedback.py`、`report_texture_feedback.py` | 保存两案例复现链；生产反馈实现已有一部分在 HEAD 中 |
| 运行轨迹 | `trace_pipeline_run.py`、`trace_pipeline_processes.py`、`visualize_pipeline_trace.py` | 前两个是诊断工具；最后一个含 porcelain 固定输出名、本机 skill 路径及导出约定，保留为实验展示脚本 |

## 3. 应保存为研究提案的文档

`docs/graph-rubric.md` 和 `docs/graph-rubric-update.md` 都应保存。v0.2 明确写为 proposed，新增功能控制验证并细化静态检查、预期编辑难度、实际理解和编辑表现。

它们不是临时文本，也不是已完成的验证结果。v0.2 未修改当前静态评价器 schema/阈值，不能把文档档位和实现评分混用。原稿有跨仓库资料链接，迁移前需核对；更新稿已说明同级 pmg-benchmark 的依赖。

## 4. 临时产物、缓存与必须归档的证据

统计为本次盘点时的逻辑文件体积，非磁盘实际占用；目录可能随其他运行变化。

| 目录或文件 | 盘点体积 | 分类及处理 |
|---|---:|---|
| `visualization/html/.answer-me-with-html/state.json` | 132 B | 页面工具本地状态，可重建；本次加入忽略 |
| `visualization/html/pages/porcelain-prompt-trace-20261127.html` | 18,147,645 B | 含嵌入内容的生成页，可由脚本和轨迹证据重建；本次加入忽略，保留本地文件 |
| `.runtime/` | 848.5 MiB | 混合 CLI 工具、工作副本和缓存；不是整体可删目录。工作副本走现有 cleanup 规则，配套 host 与本机工具保留 |
| `agent-state/` | 3385.5 MiB | 混合原生运行状态和会话数据。持续 creator 可能依赖续接状态，未逐项核对，不能批量判为垃圾 |
| `output/` | 3364.0 MiB | 原始证据、交付 SBS、脚本、报告、页面和指标缓存混在一起。页面/指标缓存可重建；实验输入、calls、builds、card、rounds、manifest 和审计证据需归档 |
| `outputs/` | 261.6 MiB | 包含分析导出，不能因已忽略就全部删除；设计师参数工作簿及支撑数据有长期价值 |
| `data/` | 2075.4 MiB | 输入数据，不属于临时文件 |

`output/`、`outputs/`、`agent-state/`、`.runtime/` 原本已经被忽略。**忽略不等于备份，更不等于可以删除。** 原始模型调用和 SAT 重建有成本，不能把它们与可重建页面等同处理。

## 5. 值得长期保存的结论

已整理至 [实验结论摘要](research/conclusions-20261127.md)。摘要在 Git 可跟踪目录内，保留结论、实验范围、限制和来源路径；大型原始证据继续保存在 output，未来需独立备份或打包归档。

优先保存：持续会话/预览执行验证、53 材质重跑及六例覆盖来源、颜色选优回放、固定结构调色与结构耦合、两例纹理反馈、瓷纹构图指导失败案例、设计师公开参数统计。增量 prompt 导出是实现说明，单靠导出不能宣称真实运行提速。

## 6. 建议的提交顺序

1. 持续 creator 会话、host 修复、默认预览及对应测试。
2. 通用构图/修订指导和增量请求，连同提示词组装测试及 README 相应段落。
3. 评审协议 v2、证据不足处理及独立测试。
4. 对比输出入口、批处理、指标、页面源模板及审计工具。
5. 实验复现脚本、结论与 graph rubric 提案；研究提案可再单独提交。
6. 生成目录忽略规则和盘点文档。

这是建议的主题边界，**不是已经完成的可独立 cherry-pick 提交**。calls.py、runner.py、README 和测试存在交叠，实际拆分应按 patch 并检查依赖。最新 HEAD `0c7f10e` 已提交颜色/多尺度纹理反馈，不应把对应历史实现全部重复描述为未提交。

## 7. 本次验证范围

当前工作区运行 33 项针对性 unittest，全部通过：evaluator assessment 8 项、pipeline calls 24 项、color selection 1 项。没有重新运行全套 SAT 集成测试、没有启动付费/账号模型重跑、没有重新计算完整图像指标。因此这是代码与产物盘点，加有限回归验证，不是所有未提交功能的全面验收。
