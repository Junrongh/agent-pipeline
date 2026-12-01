# GitHub 初始版本整理（2026-12-02）

## 当前目录边界

- `docs/`：当前 PySBS 使用指南与颜色/纹理反馈说明。
- `prompts/`：按 creator、visual/category/graph evaluator、shared 和 diagnostics 分组的当前模板。
- `scripts/`：批处理、任务工具、会话审计、图像指标和环境/网关启动脚本。
- `src/`：当前 pipeline、后端适配、评审、构建、用量与通用报告实现。
- `discussion/`：重构计划、图评判提案、旧审计清单和实验结论。历史记录不作为当前运行规范。

## 清理范围

保留工作区已有的提示词集中管理及 pipeline 更新。删除 `scripts/experiments/`、固定旧批次的 `visualize_versions`、`compare_deliveries`、`comparison_support`、`export_prompt_example` 和 `reports/creator_matrix`，以及对应模板和仅覆盖已删实验逻辑的 `test_color_selection.py`。通用 `reports/compare_agents.py`、pipeline gallery、轨迹导出和图查看器继续维护。

根目录重构计划、docs 中研究提案和整理记录移入本目录；颜色反馈文档中的历史实验结果移入 `research/`。删除空的拼错目录 `disscussion/` 和根目录 `.DS_Store`。

`.runtime` 清除 50 个过期目录：旧 API 验证、临时源码副本、Codex 0.167.0 工具包和 12 月之前的旧工作目录。普通权限下清理了 423,473,442 字节，另清理两个受限测试目录（共 4 个文件）。保留本机配置使用的 Codex 0.170.0 完整工具包及 2026-12-01/02 新工作目录。原始输入、输出归档和账号状态仍在忽略目录中。

## 验证与发布边界

- 工作区与仅含 187 个待发布文件的干净临时目录均通过全部 75 项 unittest，包含真实 SAT 构建、渲染、交付和恢复检查；模型响应为测试数据。
- 正式文档的本地 Markdown 链接与已删除入口引用检查通过。
- 待发布文件常见凭据模式扫描无命中，无超过 10 MiB 的文件。该检查不等于完整安全审计。
- `.env`、本机配置、工具包、数据、输出及账号状态均由 Git 忽略。
- 发布基线按用户要求重建为唯一的 `Initial commit`，目标仓库为 `junrongh/agent-pipeline`，分支为 `main`。旧本地开发历史不纳入发布历史。
