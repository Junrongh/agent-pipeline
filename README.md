# PMG Agent Pipeline

提示词目录、pipeline 各阶段的组合方式与连续会话行为见 [prompts/README.md](prompts/README.md)。材质 brief 入口为 `prompts/tasks/material-brief.md`，PySBS 文档保留在 `docs/`。

Python 负责一个材质任务从参考图到可编辑 SBS 的全过程。Codex creator 默认在同一个真实会话中完成初稿、修复、修订和响应重试，每次调用通过原 session ID 续接；self-review 和 evaluator 使用独立会话。其他后端仍使用逐次独立会话。项目直接读取本目录的 `data/`，所有运行证据和页面写入本目录的 `output/`。

Creator 交付的是使用 PySBS 构建并保存 SBS 的 `build.py`；执行脚本、SBS 校验、编译、渲染和交付复验均由 pipeline 完成。Creator 不重复执行或撰写技术验收检查，只在 pipeline 返回失败诊断时修复脚本。构图时说明主要视觉特征的空间作用范围与驱动来源；修订时围绕一个主要视觉问题记录原因假设、预期效果与需要保持的特征，收到对应脚本的试渲染或下一轮正式渲染后再判断效果。

持续 Codex 会话首次 draft 发送完整执行与构建说明（不含修订策略）；确认续接同一会话后，repair/revise 使用增量请求，不重复 PySBS 指南、材质 brief 和公共构图规则；首次 revise 在动态输入之后加载完整修订策略，同会话已有成功 revise 后加载 revision-refresh.md 短提醒，仍发送完整当前脚本、对应图片、反馈或失败诊断、输出协议及可用节点预览信息。独立会话保持完整 prompt，self-review 仍为独立调用；draft 响应重试保留完整说明。历史持续会话若缺少完整初始化标记，先补发一次完整说明。实际请求保存在各调用的 prompt.txt，call.json 的 prompt_mode 标明 full 或 incremental。

动态 evaluator 使用 `pmg-open-reference-rubric-1113-dynamic-v1`，每轮选卡并评价；动态模式仍交付最新有效评审轮，不按不同卡片的计数跨轮排序。动态 v1 兼容缺少 uncertain_cause 的回复，由 Python 分类；冻结候选评审 v3 强制要求该字段。

Frozen evaluator 的参考卡协议与 frozen_sha256 保持不变，候选评审升级为 `pmg-open-reference-rubric-1113-evaluation-v3`。uncertain 必须提供 `uncertain_cause=dependency_blocked|evidence_insufficient`。Python 合并模型归因、严重差异祖先、关联严重差异与 S1/C2.a 相同非空 target_ids 兜底。`uncertain = blocked + evidence_uncertain`，两类互斥；只有外部证据不足进入 evidence_requests。blocked 要求修复宿主或图案，在剩余轮次内继续修订，不能视觉通过。

冻结卡模式的最佳轮次最小化 `(major + unknown + blocked + evidence_uncertain, blocked, major + unknown, major, minor)`，完全相同选择较晚轮次。match/minor/major 转为 blocked 严格变差；同等未过关数下，外部证据不足优于明确严重差异，因此漏标的 major → evidence_uncertain 仍可能改善排名，不能保证所有漏边情形都安全。旧反馈在提供参考卡的 review 派生时重新归因；只有汇总的旧行把未拆分 uncertain 视为外部证据不足。历史缺少严重度的差异仍为 unknown。全部 match 或仅有不超过 open_rubric.accept_minor_max（默认 3）的 minor 可以视觉通过；仅剩外部证据不足时以 evidence_insufficient 停止且视觉状态为 not_checked。当前没有自动补证据阶段。新旧候选评审协议结果应分开比较。

在 self 和 judged 两种模式下，creator 每次视觉修订都会收到参考图、当前基础 build 的完整 `build.py` 和该脚本实际生成的渲染图。请求中标明两张图的角色；如果沿用更早一轮的评审建议，反馈会标明其来源 build。

初稿返回完整的 `build.py`。独立 creator 的视觉修订和技术修复在响应的 `diff` 字段中返回单文件 unified diff。新建的 continuous attempt 使用 `workspace_edit`：每次 revise 从选中的成功 build 复制脚本，每次 repair 从实际失败的 build 复制脚本。Creator 通过 PMG 的 `edit_build(old_text, new_text)` 修改本次调用的副本，每次替换需要唯一匹配。最终 JSON 只含 `summary`、`changes` 和 `addressed`。Runner 验证回复并归档原始 `base.py`、自动生成的 `build.diff` 和最终 `build.py`。合法的无改动修订产生空补丁，记录 `unchanged_revision` 后直接进入交付，不重复构建或消耗下一轮模型调用；是否视觉通过仍取决于已有评审。重试重新复制基线。历史 unified diff attempt 续跑沿用原协议。Self-review 始终使用独立会话。

Codex creator 默认可在视觉修订时自行查看中间节点。修订提示只说明按需查询：先调用 `list_preview_nodes()` 获取基础图的输出 ID、节点类型及各输入的直接上游。Creator 可以直接改图，也可以用 `preview_node(output_id)` 在 SBS 副本上渲染指定节点。预览不占修订轮次；同一 attempt 的同一 build 和输出共用一张预览。调用保存在该次模型调用的 `tools.jsonl`，其中的 `image` 路径相对于 attempt 目录。

Codex 的 workspace-edit revise 额外支持 `trial_render()`：读取当前已编辑的 build.py，执行参数/结构检查、编译和完整图渲染，向 Creator 返回图片、脚本哈希、剩余额度，以及颜色/纹理指标（相对本次 base_build 的差值，3 位小数；不可计算时明确标记 unavailable），允许同一调用继续编辑。默认每个视觉修订 round 最多 3 次，单任务 CLI 用 `--max-trial-renders 0-20` 配置（0 关闭）。它不受 `--no-node-preview` 控制；该开关仅关闭旧基础图节点预览。draft、repair、独立 diff 会话及其他后端暂不开放此工具。

试渲染使用独立的 `evidence/attempt-N/trials/round-K/` 预算和构建记录，不增加正式 build、round 或 judge 调用。失败及中断占额度，重试/恢复共享该 round 的持久额度；相同脚本复用结果不再次收费。试渲染耗时仍计入 Creator 的总时间预算。原始脚本、结果图和诊断持久归档；`call.json.trial_render.matching_trial` 仅在最终提交脚本与成功试渲染哈希一致时指向该 trial，提交后的正式构建和验收仍执行。旧 attempt 未配置该功能时续跑保持关闭，不自动增加预算。

单任务和批处理默认同时启用持续 creator 会话和节点预览，可用 `--no-node-preview` 关闭预览。`--creator-experiment continuous` 可显式选择默认模式；`--creator-experiment fresh-per-call` 或历史选项 `node-preview` 用于独立会话对照。历史 attempt 续跑保留原会话和预览配置，不自动升级。不同实验请使用独立的 `--output-version`。

Windows 原生 Codex 运行包必须同时包含同版本的 `codex.exe` 和 `codex-code-mode-host.exe`。仅复制主程序会使 MCP 工具无法执行；关闭 host 也不能恢复工具。Pipeline 在调用前检查配套 host，并拒绝把包含 `Code Mode is unavailable` 的响应归档成成功结果。通过 `config/local.yaml` 的 `llm.openai.cli` 指向本机完整工具包。

实跑后可使用 `python scripts/audit_continuous_creator.py output/versions/<version> --output output/reports/<version>/audit.json` 检查实际 thread ID、续接 ID，以及 preview 返回图像的字节哈希是否与归档 PNG 一致。此检查验证执行证据，不代表材质通过视觉验收。

## 运行单个任务

在项目根目录打开 PowerShell，激活已安装依赖和 SAT PySBS wheel 的 Python 3.12 环境。将参考图放入 `data/mini-test/0011.jpg` 后运行：

```powershell
$py = (Get-Command python).Source
$env:PYTHONPATH = (Resolve-Path src).Path
& $py -m pmg_agent run codex --reference data/mini-test/0011.jpg --prompt-file prompts/tasks/material-brief.md --evaluator 1 --output-version trial-01
```

`--evaluator 1` 使用 open-rubric 评审，支持 Codex、Claude 和 Gemini。用 `--card-selection {dynamic,frozen}` 覆盖 `config/evaluator.yaml` 的 `open_rubric.card_selection`（默认 `dynamic`）。`--evaluator 0` 使用 creator 后端的独立自评会话，也支持 DSH，且不可同时指定选卡模式。默认包括初稿 round 0 和最多 6 次视觉修订；`--max-rounds 0` 只评初稿。默认 creator 时间预算 1800 秒，技术修复上限 6 次，creator 与自评合计上限 30 次。逐轮 judge 和自评分别计时。

- 在命令末尾加 `--preview-prompt` 可离线查看初稿的实际 prompt。
- 加 `--resume` 并使用相同的运行参数继续当前 attempt。省略 `--card-selection` 时继承该 attempt 的模式，早期未记录模式的 judged attempt 视为 `frozen`。`--attempt 2` 为同一材质显式开始第二次实验。实际使用的配置、输入、模板或预算发生变化时使用新 attempt 或新输出版本。
- 技术修复预算耗尽后，按模式筛选并逐个复验先前通过构建的候选，交付首个复验通过的 build。self 根据相邻轮比较排序，无法直接比较时优先选重大问题少、总问题少的轮次。`dynamic` 优先复验最近的有效评审轮，`frozen` 按固定卡的严重度排名，平局优先较晚轮次。缺少有效 judge 结果的候选只在预算回退且已无可交付的已评候选时考虑，视觉状态记为 `not_checked`。回退原因和触发失败的 build 保存在 manifest 与 rounds.json。
- 构建、视觉评审和交付状态分别保存在 manifest。返回码 0 表示该 attempt 成功且通过该模式的视觉验收；返回码 1 可以表示技术错误，也可以表示程序正常完成、视觉验收失败。两者可由 manifest 的 `validation`、`errors` 和 `delivered_build` 区分。

## 安装、模型与凭据

使用 Python 3.12，运行 `python -m pip install -r requirements.txt` 安装 [依赖](requirements.txt)，在同一环境安装 Adobe Substance Automation Toolkit 随附的 PySBS wheel。工具路径配置在 [designer.yaml](config/designer.yaml)，本机覆盖可将 [local.example.yaml](config/local.example.yaml) 复制为 `config/local.yaml`。可用 `python -m pmg_agent.sbs.docs` 从本机 SAT 生成查询文档。Codex、Claude 和 Gemini 需要对应原生 CLI。DSH 使用专用 Node 环境，可通过 `npm install --prefix agent-state/dsh/runtime --save-exact @deepseek-ai/dsh@0.2.0-rc.2` 安装。

[llm.yaml](config/llm.yaml) 配置后端、路由和模型；[evaluator.yaml](config/evaluator.yaml) 配置匹配模式、评审超时和重试次数。Codex 默认用 ChatGPT 订阅；项目专用登录入口为：

```powershell
& $py -m pmg_agent cli codex login
```

API 模式使用配置指定的环境变量名，真实值放进忽略的 `config/.env` 或本机环境变量。样例见 [.env.example](config/.env.example)。Gemini 的 OpenRouter 配置经本地 LiteLLM，网关使用 `config/litellm.env`，详见 [网关入口](src/pmg_agent/gateway/litellm.py)。订阅登录与后端状态位于忽略的 `agent-state/<backend>/`。Git Bash 启动脚本支持通过 `PMG_CONDA_ENV` 选择现有 Python 环境；使用 `PMG_CONDA_SH` 指定本机 `conda.sh` 的路径。

## 批量、报表与评审

`scripts/` 保留正式批处理、会话审计和图像指标工具。当前功能文档在 `docs/`，研究提案、实验结论与重构记录在 [discussion/](discussion/README.md)。固定案例和历史批次脚本已删除。

```powershell
& $py scripts/pipeline_batch.py codex --reference-dir data/mini-test --evaluator 1 --output-version trial-01 --jobs 2 --dry-run
& $py -m pmg_agent.reports.pipeline_gallery --version trial-01
& $py -m pmg_agent evaluator rejudge --help
& $py -m pmg_agent usage --task-output output/versions/trial-01/codex/gpt-6.1-sol/0011
```

批量命令去掉 `--dry-run` 即执行。`pipeline_batch.py --evaluator 1` 也接受 `--card-selection {dynamic,frozen}`，省略时每个任务使用 `open_rubric.card_selection`。Gallery 入口为 `output/visualization/<version>/index.html`，可在本机浏览器直接打开。点击材质可看每一轮的参考对比、脚本变化、反馈、耗时和用量。页面用相对路径引用同一 `output` 下的证据。移动实验时一并保留 `versions` 与 `visualization` 的相对位置，也可从归档重新生成页面。

## 比较参考图与渲染图

[材质图像指标脚本](scripts/material_image_metrics.py) 沿用 pmg-benchmark 的 `pmg-image-pair-v1` 协议。给定覆盖同一 UV 区域的参考图与渲染图，可在生成结束后单独运行。以下示例使用已安装指标依赖的 Python 环境。

```powershell
$caseDir = 'output/versions/trial-01/codex/gpt-6.1-sol/0011'
& $py scripts/material_image_metrics.py "$caseDir/reference.jpg" "$caseDir/render.png" -o "$caseDir/metrics.json"
```

- `--basic` 计算 7 项基础指标，包括 RGB SSIM、明度 Wasserstein 距离、Lab 色板 EMD、自相关 RMSE、主周期误差、主轴角误差和重复纹理检出。依赖 numpy、scipy、Pillow、scikit-image 和 opencv-python。
- 默认完整模式增加 DISTS、LPIPS-Alex、VGG19 特征切片 Wasserstein 平方距离和全图 STSIM-2。另需匹配的 torch、torchvision，以及 torchmetrics 和 pyrtools。首次运行如缺少模型权重，需要联网下载。
- 输入为不透明的 8 位图像。基础模式最短边为 7 px，完整模式为 64 px。默认要求两张图同尺寸，同宽高比时可显式加 `--resize-render` 将渲染图缩放到参考图尺寸。
- JSON 记录两张输入图的哈希、原始尺寸、缩放状态、依赖版本，以及各项指标的数值和优劣方向。不适用的指标返回 `null` 并注明原因。省略 `-o` 时只向终端输出 JSON。

## 数据、归档和 Git

| 目录 | 内容与维护 |
| --- | --- |
| `docs/`、`prompts/`、`scripts/`、`src/` | 当前维护的正式文档、模板、工具和实现 |
| `discussion/` | 历史讨论、研究提案和重构记录，不作为运行规范 |
| `src/pmg_agent/pipeline/` | 主循环、调用隔离、阶段函数、状态持久化、归档和清理 |
| `prompts/`、`config/`、`tests/` | Git 跟踪的材质 brief、动作模板、rubric、无密钥配置和回归测试 |
| `data/` | 工程内的实际输入数据，Git 忽略；case 会保存参考图副本和 SHA-256 |
| `output/versions/<version>/<agent>/<model>/<stem>/` | 当前交付的 manifest、参考图、SBS、render、对比图和用量 |
| `evidence/attempt-<n>/`（case 内） | 每次尝试的配置、脚本、模型输入与响应、轮次、各次 build、逐轮规则卡、判定、费用和最终复验 |
| `output/evaluator/`、`output/visualization/` | 参考卡库、重评和可重建的静态页面 |
| `.runtime/work/` | 每次调用独立工作区。正常结束后清理已归档的成功调用，错误或中断调用可用于诊断 |

清理时先用 `python -m pmg_agent clean-work <case目录> --older-than-days 7` 预览，追加 `--apply` 执行。命令持有 case 锁并跳过待恢复调用。需要长期保留的实验以整个 case 和对应冻结卡备份。代码使用本工程的本地 Git 仓库，模型状态、实验结果、SDK 生成索引和数据独立备份。

## 验证

每次构建和交付复验都会在 cook 前，用实际运行 cooker 的 Designer 节点库核对已保存的 SBS。库节点的静态参数覆盖值会检查参数名、常量类型、分量、下拉选项的实际整数值，以及明确启用 clamp 的滑块范围。错误会写入构建记录的 `steps.parameters.errors`，并通过现有技术修复流程返回给 creator。动态表达式和原子节点单独计数，此工具不求值。

可以在已设置 `PYTHONPATH=src` 的项目环境中单独检查任意已保存的 SBS：

```powershell
& $py -m pmg_agent.sbs.parameters '路径\材质.sbs'
& $py -m pmg_agent.sbs.parameters '路径\材质.sbs' --build-record '路径\build.json'
```

第二条命令还会核对 `expose_parameter` 声明的默认值和 SBS 中实际保存的值。检查结果以 JSON 输出，`unchecked` 列出无法静态判定的项。退出码 0 表示覆盖范围内未发现错误，1 表示发现非法参数，2 表示无法读取或解析输入文件。

```powershell
& $py -X utf8 -m unittest discover -s tests -v
```

在具备 SAT、Designer 和 PySBS 的机器上，集成测试使用真实脚本执行、编译、渲染和交付复验，模型响应使用固定测试数据。它们覆盖 self/judged、中断恢复、修复、重复脚本，以及最后一轮与交付轮不同的情形。测试页面中的模拟模型标记用于区分这类样例与真实模型实验。

### 逐轮动态规则卡

`dynamic` 在每轮渲染后从通用 rubric 选择检查并评价，将本轮卡和评价保存在 `builds/<build>/evaluation/`，并交付最新有效评审轮。`frozen` 与初稿并行准备参考卡，按 `open_rubric.card_store` 查找或生成卡片，并将实际使用的卡存入 attempt 的 `card.json`。后续各轮使用同一组检查，记录 `versus_previous`，最终按 `fixed_card_rank` 选择交付轮。

动态与冻结卡片评审均支持 `open_rubric.early_stop_minor_max`（当前配置 1，省略或 0 则关闭）。只有 major、unknown、uncertain 全为 0 且 minor 不超过该阈值才提前以 `only_minor_differences` 停止；阈值不得大于 `accept_minor_max`。上游 major 仍存在时，下游依赖建议标注并降低优先级，需修复结构后重新判断。

Creator 首次 revise 使用 `revision-strategy.md`；确认同一 continuous 会话已成功执行 revise 后，后续增量调用使用 `revision-refresh.md`。允许在已有 summary/changes 字段记录 exact-script 的 trial observation，后续未渲染编辑仍为预期效果。trial 是按需上限，不要求用满；正式验收仍由 pipeline 完成。节点拓扑通过只读 `list_preview_nodes()` 按需返回，`preview_node(output_id)` 仅渲染基础图；`trial_render()` 渲染当前编辑图并返回 color_metrics，正的颜色误差 delta 表示退化，纹理 ratio 接近 1 不证明几何匹配。
