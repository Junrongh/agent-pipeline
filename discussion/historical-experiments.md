# 历史实验与复现脚本

> 归档说明（2026-12-02）：下列实验代码及固定批次展示工具已删除。本文仅保留旧入口与依赖背景，命令不再适用于当前版本。

此目录保存固定材料、历史批次与回顾性分析。生产 pipeline 在 `src/pmg_agent/`；通用批处理、审计、图像指标与页面工具在上级 `scripts/`。实验不改变正式交付选择规则，除非对应实现和协议另行明确说明。

2026-11-27：下表入口由 `scripts/<文件名>` 迁至 `scripts/experiments/<文件名>`。没有保留旧入口包装器；历史报告里的旧命令请按此前缀替换。脚本以文件路径直接运行，`_bootstrap.py` 统一定位仓库及共享工具，无需手动调整当前目录或 PYTHONPATH。

| 主题 | 入口 | 依赖与范围 |
|---|---|---|
| 四材质对比 | `compare_four.py`、`compare_astra_four.py`、`compare_sol_four.py`、`compare_four.sh` | 历史 batch 标签、固定四材料；wrapper 的 `--run` 会启动真实模型任务 |
| 53 材质重跑 | `rerun_compare_evaluator.py`、`rerun_compare_evaluator.ps1`、`analyze_compare_rerun.py` | 冻结旧预算和参考卡，保留旧来源；先用 `--dry-run` 检查 |
| 旧生成入口 | `generate_compare_evaluator.py` | legacy：早期直接 compare/evaluator 路径入口；新重跑使用 rerun 脚本 |
| 颜色回放 | `analyze_color_selection.py`、`color_selection_perceptual.py` | 读取现有页面和候选，不是新生成实验；感知计算需 pcda 或等价环境 |
| 固定结构调色 | `calibrate_fixed_palette.py`、`measure_color_calibration.py` | 前者需 SAT 环境，后者需完整指标依赖；未接入生产参数搜索 |
| 纹理反馈两例 | `rerun_texture_feedback.py`、`analyze_texture_feedback.py`、`report_texture_feedback.py` | rerun 会启动真实模型；分析与报告读取冻结归档 |
| 轨迹诊断 | `trace_pipeline_run.py`、`trace_pipeline_processes.py`、`visualize_pipeline_trace.py` | 原生日志与 Windows 进程观测；展示脚本保留瓷纹案例和本机 HTML skill 约定 |
| 旧案例审计 | `compare_bamboo_workspace.py`、`compare_sol_concrete_cache.py`、`porcelain_creator_results.py` | 读取已有历史归档，保留时间标签与案例边界 |

示例（从仓库根目录执行）：

```powershell
& 'D:/engine/conda/envs/pmg-agent-create/python.exe' -X utf8 scripts/experiments/rerun_compare_evaluator.py --dry-run
& 'D:/engine/conda/envs/pmg-agent-create/python.exe' -X utf8 scripts/experiments/compare_sol_four.py --help
& 'D:/engine/conda/envs/pcda/python.exe' -X utf8 scripts/experiments/measure_color_calibration.py --help
```

复现仍需要 `data/`、`output/` 中对应历史证据、配置、SAT 和模型权重。路径迁移不等于将实验改造为任意材料通用工具。已整理的结论见 [结论摘要](research/conclusions-20261127.md)。

`scripts/visualize_versions.py` 和 `scripts/compare_deliveries.py` 继续作为通用离线展示工具保留，HTML 源模板与其同目录。共享的归档费用读取函数在 `scripts/comparison_support.py`，不再从实验 runner 导入。
