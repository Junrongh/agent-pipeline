# 独立工程的实现与维护

Python 直接推进每个 attempt。参考素材保存在项目自己的 `data/`，新结果写入 `output/`。主入口、测试命令与账户配置见 [README](README.md)。[plan.md](plan.md) 保留最初的实验设计。

## 函数与调用顺序

| 位置与接口 | 职责 |
| --- | --- |
| [runner.py](src/pmg_agent/pipeline/runner.py) · `run_pipeline()` | 核对输入与预算，获取 case 锁，创建或恢复 attempt，并行启动初稿和 Frozen 制卡，按持久化阶段推进 |
| [runner.py](src/pmg_agent/pipeline/runner.py) · `Attempt.creator()` | 根据 draft、repair、revise 准备上下文。技术修复取得刚失败的脚本和诊断；视觉修订取得最近成功候选、反馈及其原始 build |
| [calls.py](src/pmg_agent/pipeline/calls.py) · `run_agent_call()` | 每个动作启动独立 CLI 会话，记录 prompt、附件摘要、原始事件、退出码、耗时、用量与候选脚本。恢复时可从已结束的原生事件重建结果 |
| [stages.py](src/pmg_agent/pipeline/stages.py) · `build_candidate()` | 冻结脚本并执行、检查图结构、编译 SBS、渲染和规范化 RGB PNG。相邻成功脚本相同则引用原轮次 |
| [stages.py](src/pmg_agent/pipeline/stages.py) · `prepare_card()`、`evaluate_build()` | 制作或复用匹配的 Frozen 卡，记录制卡成本。对单个成功候选启动 judge，校验反馈并从中派生继续或停止的决定 |
| [runner.py](src/pmg_agent/pipeline/runner.py) · `Attempt.review()` | judged 收取独立评审；self 另启自评会话。保存意见来源、每项修改的回应、脚本差异，以及停止原因 |
| [runner.py](src/pmg_agent/pipeline/runner.py) · `Attempt.deliver()` | judged 按 difference 少、uncertain 少、轮次晚选择；self 交付合法停止轮。分别记录最后轮与交付轮 |
| [stages.py](src/pmg_agent/pipeline/stages.py) · `publish_delivery()` | 再编译、再渲染选中的 SBS，校验候选摘要，发布最终材质、图和复验证据 |
| [archive.py](src/pmg_agent/pipeline/archive.py) · `summarize_calls()` | 汇总 creator、制卡、逐轮 judge、自评的会话和用量。计价不完整时保存已知部分和未知状态 |
| [pipeline_gallery.py](src/pmg_agent/reports/pipeline_gallery.py) · `build()` | 从已归档文件重建静态 Gallery 和逐案例详情；轨迹工具另导出 Markdown 和 JSON |

## 工程边界

| 位置 | 所有者与生命周期 |
| --- | --- |
| `src/pmg_agent/pipeline/` | Python 调度、状态、模型调用与产物归档，由本地 Git 维护 |
| `src/pmg_agent/agents/`、`gateway/` | Codex、Claude、Gemini、DSH 原生适配器和 Gemini 本地网关 |
| `src/pmg_agent/sbs/`、`evaluator/`、`rounds/` | 构建验证、参考卡、视觉评审与轮次规则 |
| `src/pmg_agent/usage/`、`reports/` | 原生用量解析、费用和读取归档的报表工具 |
| `prompts/`、`config/`、`docs/`、`tests/`、`scripts/` | brief、动作模板与 rubric，公开运行配置与样例，用户文档、验证及启动入口 |
| `data/` | 逐文件复制并校验的真实输入素材，仅本地维护。与代码分开备份 |
| `config/.env`、`config/litellm.env`、`config/local.yaml` | 真实密钥、网关密钥、本机覆盖，均被 Git 忽略 |
| `agent-state/<backend>/` | 专用 CLI home、登录状态及后端运行包 |
| `.runtime/work/` | 每个模型请求的暂存目录。持久记录提交并正常结束后清理成功调用目录 |
| `output/versions/<version>/<agent>/<model>/<stem>/` | 一个 case 的交付入口；每次尝试单独存放在 `evidence/attempt-N/` |
| `output/evaluator/`、`output/visualization/`、`output/reports/` | 共享卡库与重评、静态页面、轨迹和批量记录。均在本项目内 |

## 持久化与恢复

一条运行记录由 attempt、call ID、build ID、round 和输入摘要串联。build 可以失败，多次构建可以映射到同一视觉轮次。每个阶段发布结构化结果后推进状态；同一 case 同时只允许一个 runner。重新执行带 `--resume` 的命令会核对配置、输入和预算。已生成的 render 可直接用于评审，已提交的评审可用于决策。模型结果无法从已有事件确认时，保留原调用记录并标记可能重复用量。

本地 `main` 保存完整可运行源码与小型测试。为实验选择独立的 `--output-version`，运行记录保存代码版本、配置摘要、工具信息和真实用量。长期备份时分别保存代码、参考数据和实验输出；模型账户状态按本机凭据策略维护。
