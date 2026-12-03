# Pipeline 提示词与调用说明

本目录统一保存项目维护的提示词、评审规则及提示词模板。Python 负责选择模板、填入运行数据、调用模型并校验结果。PySBS 指南和提取的 SDK 文档保留在 `docs/`。

## 入口和目录

常用启动参数为 `--prompt-file prompts/tasks/material-brief.md`。`--prompt` 和标准输入仍可提供自定义 brief；brief 是任务输入，不会自动叠加目录里的其他 brief。

| 目录 | 用途 | 调用入口 |
| --- | --- | --- |
| `creator/` | 三个动作入口：draft、repair、revise；子目录 common/、protocols/、tools/ 分别保存公共规则、编辑协议和工具说明 | `pipeline/calls.py` |
| `tasks/` | 可通过 --prompt-file 选用的材质 brief | CLI / 批处理入口 |
| `review/` | 独立 self-review 协议 | `pipeline/calls.py` |
| `shared/` | 图片访问方式、图片清单和 JSON 输出协议 | `pipeline/calls.py`、`evaluator/open_rubric.py`、`pipeline/stage_sessions.py` |
| `visual-evaluator/` | 主 pipeline 逐轮动态选卡与视觉评估；另保留历史冻结入口 | `evaluator/cards.py`、`evaluator/open_judge.py` |
| `category-evaluator/` | 独立分类、目标提取、按类别评分入口 | `evaluator/prepare.py`，不是主 pipeline 的 Dynamic evaluator |
| `graph-evaluator/` | 独立静态 SBS 图评审的 system 和 rubric | `sbs/static_evaluator.py`，不是主 pipeline 的视觉评估 |
| `diagnostics/` | CLI 连通性检查 | `agents/smoke.py` |

## Pipeline 如何运作

1. Python 读取参考图、brief、模型和预算配置，建立 attempt 及调用记录。
2. Creator 接收 `draft` 请求，提交 `build.py` 和工作记录。judged 模式此时不调用 evaluator，也不准备 reference card。
3. Python 执行脚本，检查 SBS 结构和参数，编译、渲染。任何技术步骤失败，进入 `repair`，传入准确的失败脚本和诊断，再次构建。
4. 构建成功后进入 review。`--evaluator 0` 使用独立 self-review，`--evaluator 1` 使用 open-rubric visual evaluator。review 产生观察、停止判断和下一轮建议，Python 另外计算颜色指标。
5. 需要继续时进入 `revise`，以当前构建、渲染图、待处理建议及颜色指标为输入，然后回到构建步骤。技术修复和视觉修改是不同动作。
6. 停止或达到轮次上限后，Python 选择交付构建并执行交付验证。技术修复预算耗尽时，如果已有成功评审的候选，会走已有候选的回退交付逻辑。没有可用候选则失败。交付选择和验证没有额外模型 prompt。

模型响应无效时的调用重试，与构建失败后的 `repair` 不同。状态、预算和恢复由 Python 控制。

## Creator 完整 prompt 的组合顺序

以下文件均相对于本目录。组合入口为 `pipeline/calls.py::_prompt()`。

| 顺序 | 模板或内容 | 使用条件 |
| --- | --- | --- |
| 1 | `shared/images-dsh.txt` 或 `shared/images-tool.txt` | DSH 使用前者，Claude/Gemini 使用后者；Codex 加载 shared/images-attached.txt，按角色顺序查看附件 |
| 2 | `creator/common/execution-rules.md` + `../docs/PYSBS-GUIDE.md` | 完整的 draft、repair、revise 请求；self-review 不加载 |
| 3 | `creator/tools/discover-tools.md` | 完整 Creator 请求使用 Codex 时 |
| 4 | `shared/visual-terminology.md` + `creator/common/construction-rules.md` | 完整 draft/revise |
| 5 | 当前动作模板，见下表 | 每次调用 |
| 6 | `creator/protocols/unified-diff.md` 或 `creator/protocols/workspace-edit.md` | repair/revise 按当前编辑协议二选一；空 diff 规则仅适用于 revise |
| 7 | `shared/output-schema.txt` | 每次调用，填入对应动作的 JSON schema |
| 8 | Python 的 `Material brief:` 输入段 | 完整 Creator 请求，填入入口读取的 brief；self-review 不加载 |
| 9 | Python 的 `Action inputs:` 输入段 + `shared/image-attachments.txt` | 每次调用，填入动作上下文和图片角色、文件名 |
| 10 | Python 的 `Exact base build.py:` 输入段 | repair/revise，填入本次准确的 base build.py |
| 11 | `creator/tools/node-preview.md` + 可预览节点信息 JSON | 启用节点预览的 Codex revise |
| 12 | `creator/common/revision-strategy.md` 或 `revision-refresh.md` | 完整及首次增量 revise 加载策略全文；同会话已有成功 revise 后使用简短提醒；均位于动态输入之后 |
| 13 | `creator/tools/trial-render.md` | 启用试渲染的 Codex workspace-edit revise，提供本轮已用额度和上限 |

`creator/common/execution-rules.md` 规定 Creator 只提交代码和工作记录，执行、构建、验证和渲染由 pipeline 完成。动作模板不是单独发送给模型的完整 prompt。

`material-brief.md` 定义单张 basecolor 图的视觉重建目标，分析和参数都围绕最终颜色图。内部灰度场或类似高度的场可以用于遮罩、混合及颜色变化，但不生成独立 PBR 通道或仅服务于这些通道的分支。平铺连续性属于构图设计；实际结果的观察使用 pipeline 返回的渲染图，依赖、编译和其他技术检查由 pipeline 执行。两份文件分别规定视觉目标与执行职责，不靠拼装顺序或覆盖条款消解矛盾。

brief 中的结构、细节和颜色维度是按需观察的线索，不是必须逐项输出的报告。construction rules 规定如何选择构建方式，只记录所选方案及关键依据。Draft 的输出形态由 `creator/draft.md` 规定：只返回 schema 要求的 JSON，`summary` 使用 1 至 3 个简短句子，每个 `changes[].description` 使用 1 至 2 个简短句子描述操作与可见效果，不输出独立分析报告，不逐项复述观察清单，也不新增字段。这些篇幅要求属于 prompt 指导，不是 schema 的硬性长度校验。

| 动作 | 动作模板 | 动态输入和图片 |
| --- | --- | --- |
| draft | `creator/draft.md` | brief、轮次与预算等上下文、reference |
| repair，diff 编辑 | `creator/repair.md` + `creator/protocols/unified-diff.md` | 失败 build.py、失败步骤与日志、工作记录、expected 处置清单、reference（不注入视觉 feedback） |
| repair，workspace 编辑 | `creator/repair.md` + `creator/protocols/workspace-edit.md` | 同上；通过 `edit_build` 修改当前工作副本，最终只交工作记录 |
| revise，diff 编辑 | `creator/revise.md` + `creator/protocols/unified-diff.md` | 当前 build.py、review、待处理建议、颜色指标、reference 与 current_render；存在修改来源轮次时另附 previous_render 与 previous_revision |
| revise，workspace 编辑 | `creator/revise.md` + `creator/protocols/workspace-edit.md` | 同上，含适用的前后图像与修改记录；通过 `edit_build` 修改当前工作副本，最终只交工作记录 |
| self-review | `review/self-review.md`（最小协议） | 当前工作记录、上一轮 review、reference、current_render；存在上一轮时另附 previous_render |

self-review 使用图片说明、最小动作模板、输出 schema、上下文和图片清单，不包含 Creator 执行规则、PySBS 指南、构建规则、修改策略和 base script。它总是独立会话，即使 Creator 使用连续会话。

## Repair 的保留与撤回边界

Repair 保留与故障无关的可用修改，并尽量维持原视觉意图。当故障根因就是不受支持的实现时，允许使用有文档依据的替代方案、简化或删除故障部分。修复仅覆盖故障及必要影响，不开展无关的视觉重设计。

共享 repair 动作模板要求两种编辑协议都更新工作记录：保留仍然成立的条目，修正被替换或撤回的描述；每个 expected ID 仍须出现一次，但状态不必沿用。仅部分实现时写 partial，撤回或暂缓时写 skipped 并说明原因。diff 或 edit_build 以失败脚本为基准，changes 则继续描述待完成视觉轮次的累计修改，不能只剩最后一次 API 修复。

例如 built-in filter 不支持 expose_parameter 时，可以换成合适的 library instance，或保留滤镜常量并明确该控制不再暴露。不能继续声称存在可编辑参数，也不能未经渲染就声称替代方案视觉等价。Python 校验 suggestion ID、状态枚举及结构，保存本次更新的工作记录，并不会强制保留旧状态；代码与描述的语义一致性仍需模型据实记录。归档中的 revision_intent 是原始计划，repair 后的 changes/addressed 是实际结果，两者允许存在已说明的差异。

## 连续会话与增量 prompt

当前新建 Codex attempt 默认使用 continuous Creator，并启用可选节点预览；`--no-node-preview` 可关闭预览。`--creator-experiment fresh-per-call` 和旧 `node-preview` 实验选项使用每次独立的 Creator 调用。其他后端不进入 Codex 的连续会话路径。

连续会话的初始 draft 使用与独立会话相同的完整 prompt，加载 construction，不加载 revision strategy。后续 repair/revise 在已有完整设置的同一 Codex session 中先提供图片角色说明，再使用以下组合：

1. `creator/common/continue-session.md`。
2. 当前 `creator/repair.md` 或 `creator/revise.md` 动作模板。
3. 当前编辑协议模板，默认使用 `creator/protocols/workspace-edit.md`；diff 路径使用 `creator/protocols/unified-diff.md`，其中空 diff 规则仅用于 revise。
4. `shared/output-schema.txt`。
5. Python 的 `Action inputs:` 输入段 + `shared/image-attachments.txt`。
6. Python 的 `Exact base build.py:` 输入段。
7. revise 启用节点预览时追加 `creator/tools/node-preview.md` 和节点信息。
8. 首次 revise 追加 `creator/common/revision-strategy.md` 全文；同会话已有成功 revise 后改用 `creator/common/revision-refresh.md` 简短提醒。repair 不加载修订策略。
9. 启用试渲染的 workspace-edit revise 追加 `creator/tools/trial-render.md` 和本轮预算。

增量请求不重复发送 brief、PySBS 指南和完整执行规则，但仍发送本轮准确的脚本、上下文及图片。恢复旧记录时，如果尚无 `prompt_mode=full` 标记，会先补发一次完整设置。`call.json` 中的 `prompt_mode` 为 `full` 或 `incremental`。

## 连续会话的规则刷新与输入去重

Draft 只接收初始构建需要的规则。Revise 的策略全文或简短提醒放在准确脚本、反馈和节点预览数据之后。后续增量 revise 沿用同会话已经接收的策略；continue-session 仅重申以本次准确输入为准。Repair 的当前动作模板每轮照常加载。

模型输入中的 expected 是建议处置清单。如果 feedback.pending 或 feedback.review.next 与其完全相同，组装时删去这些重复副本；内容不同则保留。完整归档和 Python 校验仍使用原始上下文，观察证据、颜色测量数值、来源 build 和前后修改记录保留；模型输入会另外移除审计字段和重复解释，详见下文模型输入视图。

每轮仍提供准确的 base script；节点拓扑改由 `list_preview_nodes()` 按需查询，避免依赖历史脚本或失去节点定位依据。这些调整减少重复并刷新当前约束，不会删除 Codex 连续会话已经累计的历史，也未增加自动压缩或会话重启机制。是否改善多轮生成质量仍需真实模型对照实验验证。

## Visual evaluator 的选卡模式

单任务 `run` 和 `scripts/pipeline_batch.py` 在 `--evaluator 1` 下均支持 `--card-selection {dynamic,frozen}`。省略时使用 `config/evaluator.yaml` 的 `open_rubric.card_selection`，默认 `dynamic`。单任务 `--resume` 继承已保存的模式。

动态模式在每轮正式渲染完成后，用独立会话输入 reference 和当前 render。
`evaluate-dynamic.md` 组合 `common.md`、通用 `rubric.md` 和图片访问说明；一次回答输出本轮 `reference_card`（对象、检查、九组选择理由）及每项评价。每轮重新选择，reference 要求不可为迁就 render 而放宽，三层均需覆盖。

每轮 `builds/<build>/evaluation/card.json` 保存选择及两张图片的哈希，`judge/result.json` 保存完整回答。draft 无 reference-only 调用，不读取共享卡片缓存。校验、重试及原子归档保留。

动态模式的 check_id 仅在本轮有效，`versus_previous` 为 null，交付最新有效评审轮。

冻结模式与 draft 并行通过 `reference-card.md` 准备参考卡，存入 attempt 的 `card.json`。每轮通过 `evaluate-candidate.md` 使用相同检查，按检查 ID 生成 `versus_previous`，并按 `fixed_card_rank` 选择交付轮。两个模式的指纹均覆盖 `common.md`、`rubric.md` 和各自使用的模板。

## Evaluator 到 Revise 的交接约定

这里的 basecolor 是 2D 外观匹配的输出通道名，目标是参考图中的可见结构、颜色和明暗变化，不是从照片反演去光照的固有反射率。颜色分布和高通对比度指标用于诊断外观差异，不证明材质的物理属性；它们也不是逐像素对齐误差。若要改做固有色恢复，需要另行统一输入、参考目标和评估方式。

Dynamic evaluator 独立检查当前候选，保留完整发现。Python 的 `open_rubric.improvements()` 将通过 `related_check_ids` 关联的差异合并，按 major、unknown、minor 排序，同级保持卡片顺序，最多形成 5 条建议。`uncertain` 单独作为证据请求，不转成修改任务。Creator 对每条 expected 建议记录一次处置，选择一个主要问题做一致的修改，关联建议可以共同处理；独立且暂缓的建议使用 `skipped` 并说明原因。schema 中不存在 `deferred`。尚未解决的问题在后续评估中再次出现，不代表必须在同一轮全部修改。

从第二次视觉修改开始，若当前结果有来源轮次，Revise 接收三张具名图：reference、current_render、previous_render。previous_render 根据当前轮次的 based_on_round 选择，不按文件时间猜测。`previous_revision` 标明 source_build、result_build、上轮 intent 以及实际 changes/addressed。Python 在提交 draft/revise 时保存 revision_intent，技术 repair 保留该记录，成功 review 后把它写入轮次归档。旧档案缺少 intent 时传 null，Creator 应明确无法验证原假设。

Creator 先比较修改前后图像，简述上轮预期是否得到支持及有无退化，再提出下一项修正。相关结论仍写在现有 summary 中，不增加模型响应字段。此上下文在完整和增量 revise 中都提供。首次 revise 只有初稿，不能虚构此前的视觉修改实验。

Dynamic evaluator 本身仍不接收历史或 Creator 假设，避免评估被修改意图引导。动态选卡模式的 review.versus_previous 为 null，因为检查集合不同，不能按 ID 或数量比较。前后图像的假设验证由下一次 Revise 承担；如果流程已停止，不会额外发起一次 Creator 调用。

## 独立评估和诊断入口

| 入口 | 组合 |
| --- | --- |
| category classify | `category-evaluator/classifier.txt` + `classify-input.txt` + reference hash 和图片 |
| category extract | `category-evaluator/targets.txt` + `extract-input.txt` + 类别、条件、输出 schema、reference 图片 |
| category evaluate | `category-evaluator/system.txt` + 对应类别的 `WOOD.txt` 等文件 + `evaluate-input.txt` + 冻结目标、契约、判定条件、图片；需要时生成平铺图 |
| category build-prompts | `category-evaluator/category-template.txt` + `categories.json` + result schema，重新生成各类别 `.txt`；这是开发命令，不调用模型 |
| 静态图评审 prepare | 复制 `graph-evaluator/system.txt`、`rubric.json`，连同静态证据、review schema 和 viewer 组成评审包；prepare 本身不调用模型 |
| smoke | `diagnostics/smoke.txt`，填入期望的回复词 |

类别表中的 criterion instruction 和静态图 rubric 也集中在本目录。JSON schema 作为代码校验协议继续保留在 `src/`，运行时需要的 schema 由 Python 序列化注入。工具注册的名称、参数 schema、描述和运行错误仍属于工具接口代码；第三方 CLI 自带的 system prompt 不由本项目维护。

## PySBS 文档和最终输入记录

- `docs/PYSBS-GUIDE.md` 是完整 Creator prompt 中直接加载的指南。
- `docs/pysbs-reference/` 是从本机 SAT `html-doc.zip` 提取的 API 文档和 `INDEX.tsv`，由 `python -m pmg_agent.sbs.docs` 生成，不提交 Git。
- `query_pysbs_docs` 查询符号并返回有限的文档片段，不把整个 SDK 文档目录塞入初始 prompt。它在增量 Creator 调用中仍然可用。
- 每次实际模型调用保存到 `evidence/attempt-N/calls/<call-id>/prompt.txt`，旁边记录调用元数据和附件。应以该文件核对当次实际发送的 prompt。
- `--preview-prompt` 可离线查看首次 draft 的组合结果，不启动模型或构建。

## 视觉评估与构造的语言约定

主流程 `visual-evaluator/` 的四份模板统一使用英文，并要求所有 JSON 自然语言值使用英文；协议字段、规则 ID、枚举和 API 标识保持原样。`common.md` 注入 `shared/visual-terminology.md`，完整 Creator draft/revise 也加载同一术语表。连续会话在首次 draft 加载，后续增量请求沿用会话中的定义。

| 中文含义 | 统一英文术语 | 必须区分的含义 |
| --- | --- | --- |
| 主组织 | primary organization | 图像单元及其空间关系，不是材质类别 |
| 宿主区域、空间作用范围 | host region、spatial support | 特征所在对象与特征实际覆盖区域可以不同 |
| 弥散轮廓 | diffuse silhouette transition | 描述轮廓渐变，不指定 blur 节点 |
| 局部反差 | local contrast | 与附近底色的差异，不是密度或物理高度 |
| 边界依附、跨界延续 | boundary attachment、cross-boundary continuity | 沿边分布与遇到边界后终止、穿过或延续是不同关系 |
| 驱动信号 | driving signal | 由 Creator 选择实现；Evaluator 不推断不可见的节点或控制信号 |

Evaluator 仍只描述可见证据，建议中明确对象、位置和关系；共享术语不把视觉判断变成节点配方。34 条规则及原有 JSON 结构保留。语言要求由 prompt 约束，运行时不使用字符检测判定模型是否合规；历史记录不自动翻译，辅助 category evaluator 不属于本次语言统一范围。

术语表参与 rubric 和模板指纹。旧 reference card 会被判为过期，不能与新英文规则混用。已有冻结卡片的实验应设置新的 `open_rubric.card_store`（`config/evaluator.yaml`）并使用新的 output version，重新生成卡片；仅更换 output version 不能保证避开显式配置的旧 card store。不要原地改写旧卡片或伪造其指纹。

## 修改与维护

`prompt_templates.py` 读取模板，并对其原始 `{{variable}}` 占位符做单次替换，不递归替换插入的脚本或 brief。模板的空白也是内容；迁移的公共规则与工具说明保留原有换行。三个纯输入包装改由 Python 拼接，保持原有标题和换行，不解释插入内容中的占位符。动作与协议合并保留指令语义，不保证 repair/revise 的提示词逐字一致。

新增固定行为指令时放入本目录，并更新上述组合说明。每轮脚本、图片清单、反馈、诊断和工具返回值由 Python 提供，不写成固定模板。attempt 的输入指纹覆盖 prompt 文件，README 不参与指纹。提示词修改会改变 attempt 输入指纹；后续实验使用新的输出版本，不绕过旧 attempt 的恢复检查。

## 同一 round 的编辑后试渲染

Codex workspace-edit 的 revise 在策略后加载 `creator/tools/trial-render.md`，给出本轮已用与最大次数。Creator 可交替 `edit_build` 与 `trial_render()`，每次返回当前脚本的新完整图、script_sha256 和预算；`preview_node` 仍只看不可变 base build，不反映当前编辑。试渲染返回的图适用于该脚本哈希，之后修改必须重新验证，不能把旧试图当成新结果。

`--max-trial-renders` 默认 3，0 禁用，每个视觉修订 round 独立；工具失败/中断消耗一次，同脚本缓存复用不消耗。预算存于 attempt/trials/round-K/budget.json，调用重试和恢复不能重置；与正式修订、技术 repair 次数分开，但耗时仍受 Creator 总预算约束。工具不会修改 rounds.json 或交付，也不调用 evaluator。最终提交仍走正式构建和评审。成功试渲染只说明可构建及输出可见，不代表视觉验收通过。

目前只开放完整图试渲染，未增加修改后节点选择预览；draft、repair、diff 编辑后端无该工具。未获得工具说明时不允许自行通过 shell 执行脚本或渲染。旧 attempt 没有预算字段时保持关闭。

## 模型输入视图

仅压缩发送给模型的副本，原始上下文和归档保留完整精度与字段。相同的 feedback.pending、review.next、previous.next 与 expected 合并；previous_revision.intent 的 changes/addressed 与实际结果相同时用 same_as_result 表示，repair 导致差异时保留两份。failed_build 与 base_build 相同时只保留后者。

Review 移除审计字段、severities 和 accept_minor_max；statuses 中已由 observations 覆盖的非 match 项及 match 项不再重复提供，未覆盖项保留。正常 review 的 status、judge_decision、continue 和空 stop_reason 可移除；不可用状态、原因及非空 evidence_requests 保留。仅当 build 与外层 source_build 一致时移除重复的 build/round；历史来源不能被当作当前构建。

颜色指标移除重复解释、版本、图片哈希和正常 status；当前 build 与 base_build 一致时移除顶层 build/round。测量浮点数显示四位有效数字，保持很小的非零 delta 及其方向；嵌套比较对象的 build/round、null 和不可用原因保留。这是显示精度调整，不改变归档、指标计算或选优结果。

## Self-review 与交付验收

Self-review 使用独立会话，不加载 material brief 或共享术语。它只评估所供图像与工作记录，可引用记录中的模块名和意图，不推测不可见节点或参数。schema 排除 graph，criterion 自由填写，action/module 可选。首轮 versus_previous 为 null，后续实际比较前后图。Python 仍将预算耗尽时的 continue 转为 stop/round_limit/next=[]。

Frozen review 的所有 stop 原因也统一返回 next=[]；未解决差异仍在 observations 和 feedback 中保留。 Frozen 交付和轮间比较使用同一保守排序：先比较 major+unknown+uncertain，再比较 uncertain、major、minor，均越少越优，完全相同取较晚轮次。uncertain 仍为无严重度的证据不足；它只作为尚未排除的验收阻碍参与排序，不改写评审结论。已知 difference 转为 uncertain 记录为证据退化，不能被当成修复成功。该策略仅用于同一冻结检查集，不用于跨卡片比较。Self-review 交付优先选择明确以 matches 或 only_minor_differences 通过的候选；相对更好不授予未经独立验收的历史候选通过资格。没有通过候选时，按相邻比较与严重度选择历史候选，并如实标记未通过。技术回退按通过候选优先的顺序逐个复验，后续未通过候选不会继承通过状态。

无改动 revise 直接进入交付，不生成新评审轮。空 diff 指令仅在 revise 的 diff 协议中加载 creator/protocols/unchanged-diff.md；repair 不接收它。脚本和 prompt 新归档使用 LF，空 diff 保留基准脚本原始字节。

## 周期纹理与修订约束

texture 模式允许有记录的整体平移或相位变化，但不放宽重复密度、单元相对尺寸、长宽比、方向和内部比例。Creator 应提供有效的周期控制，选用能保持无缝平铺的重复次数、尺度或 transform，联动相关 mask 和图层，并根据流水线返回渲染调参。无法安全暴露时说明限制并保留联动脚本控制，不能将固定常量称为暴露参数。

首次修订加载完整策略；后续短提醒重申验证上轮意图、末轮仅合并交互明确的修改，以及周期尺度校准。参数已暴露或编辑已提交都不等于视觉效果已验证。

## 冻结契约与证据维护

候选 judge 只接收 observation_scope、assumptions、evidence_limitations 和 reference_card 的 summaries、objects、checks，按冻结检查的 target、reference_evidence、required、allowed_variation、evidence_scope、depends_on 判断；rule_id 不授权新增检查。原冻结包及 frozen_sha256 不变。完整 rubric 仅用于建卡，本次未对 rubric 做大幅去重。

模板修改后应重新建立匹配指纹的 reference card；若配置了显式 card_store，使用新的存储目录及输出版本，不改写历史冻结卡或实际调用导出。attempt 指纹覆盖 creator、shared 及当前模式的 visual-evaluator 或 review，brief 文本独立参与输入指纹。文档与单元测试通过不证明模型视觉质量改善，仍需真实模型实验验证。

冻结卡片修订支持 `open_rubric.early_stop_minor_max`（当前配置 1，省略或 0 则关闭）。只有 major、unknown、uncertain 全为 0 且 minor 不超过该阈值才提前以 `only_minor_differences` 停止；阈值不得大于 `accept_minor_max`。上游 major 仍存在时，下游依赖建议标注并降低优先级，需修复结构后重新判断。

Creator 首次 revise 使用 `revision-strategy.md`；确认同一 continuous 会话已成功执行 revise 后，后续增量调用使用 `revision-refresh.md`。允许在已有 summary/changes 字段记录 exact-script 的 trial observation，后续未渲染编辑仍为预期效果。trial 是按需上限，不要求用满；正式验收仍由 pipeline 完成。节点拓扑通过只读 `list_preview_nodes()` 按需返回，`preview_node(output_id)` 仅渲染基础图；`trial_render()` 渲染当前编辑图并返回 color_metrics，正的颜色误差 delta 表示退化，纹理 ratio 接近 1 不证明几何匹配。

### Periodic phase and colour-role calibration

For clearly periodic references, texture mode now preserves global phase as well as repeat density, proportions and orientation. A shared wrap-around translation may align the crop without requiring random details or individual element identities to correspond. Ambiguous phase must be reported rather than inferred. Creator draft, full/incremental revision, self-review and independent evaluation share this contract.

Once hosts are observable, major palette, colour coverage and inter-object lightness differences should be addressed before optional weathering. Construction separates base colour families and coverage from within-element modulation and overlays when the reference supports those separate roles. Final composited colour relationships must be checked alongside global colour metrics.

`depends_on` remains an observability relation. The feedback adapter folds explicitly dependency-blocked checks into evidenced repair roots, but does not postpone observable differences until all ancestor properties match. It no longer labels an arbitrary major colour/detail ancestor as upstream structure. Related-check grouping remains available for supported shared causes; merely sharing a host is insufficient.
