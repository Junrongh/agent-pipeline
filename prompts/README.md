# Pipeline 提示词与调用说明

本目录统一保存项目维护的提示词、评审规则及提示词模板。Python 负责选择模板、填入运行数据、调用模型并校验结果。PySBS 指南和提取的 SDK 文档保留在 `docs/`。

## 入口和目录

常用启动参数为 `--prompt-file prompts/creator/material-brief.md`。`--prompt` 和标准输入仍可提供自定义 brief；brief 是任务输入，不会自动叠加目录里的其他 brief。

| 目录 | 用途 | 调用入口 |
| --- | --- | --- |
| `creator/` | 材质任务、生成、修复、修改、连续会话和编辑协议 | `pipeline/calls.py` |
| `shared/` | 图片访问方式、图片清单和 JSON 输出协议 | `pipeline/calls.py`、`evaluator/open_rubric.py`、`pipeline/stage_sessions.py` |
| `visual-evaluator/` | 主 pipeline 的 Frozen reference card 和视觉评估 | `evaluator/cards.py`、`evaluator/open_judge.py` |
| `category-evaluator/` | 独立分类、目标提取、按类别评分入口 | `evaluator/prepare.py`，不是主 pipeline 的 Frozen evaluator |
| `graph-evaluator/` | 独立静态 SBS 图评审的 system 和 rubric | `sbs/static_evaluator.py`，不是主 pipeline 的视觉评估 |
| `diagnostics/` | CLI 连通性检查 | `agents/smoke.py` |

## Pipeline 如何运作

1. Python 读取参考图、brief、模型和预算配置，建立 attempt 及调用记录。
2. Creator 接收 `draft` 请求，提交 `build.py` 和工作记录。judged 模式同时准备 reference card；有效的缓存卡片可以直接复用，无需再次调用模型。
3. Python 执行脚本，检查 SBS 结构和参数，编译、渲染。任何技术步骤失败，进入 `repair`，传入准确的失败脚本和诊断，再次构建。
4. 构建成功后进入 review。`--evaluator 0` 使用独立 self-review；`--evaluator 1` 使用 Frozen visual evaluator。review 产生观察、停止判断和下一轮建议，Python 另外计算颜色指标。
5. 需要继续时进入 `revise`，以当前构建、渲染图、待处理建议及颜色指标为输入，然后回到构建步骤。技术修复和视觉修改是不同动作。
6. 停止或达到轮次上限后，Python 选择交付构建并执行交付验证。技术修复预算耗尽时，如果已有成功评审的候选，会走已有候选的回退交付逻辑。没有可用候选则失败。交付选择和验证没有额外模型 prompt。

模型响应无效时的调用重试，与构建失败后的 `repair` 不同。状态、预算和恢复由 Python 控制。

## Creator 完整 prompt 的组合顺序

以下文件均相对于本目录。组合入口为 `pipeline/calls.py::_prompt()`。

| 顺序 | 模板或内容 | 使用条件 |
| --- | --- | --- |
| 1 | `shared/images-dsh.txt` 或 `shared/images-tool.txt` | DSH 使用前者，Claude/Gemini 使用后者；Codex 直接接收图片附件 |
| 2 | `creator/execution-rules.txt` + `../docs/PYSBS-GUIDE.md` | 完整的 draft、repair、revise 请求；self-review 不加载 |
| 3 | `creator/discover-tools.txt` | 完整 Creator 请求使用 Codex 时 |
| 4 | `shared/visual-terminology.md` + `creator/construction-rules.md` | 完整 draft/revise |
| 5 | 当前动作模板，见下表 | 每次调用 |
| 6 | `creator/unified-diff.txt`，revise 再加 `creator/unchanged-revision.txt` | repair/revise 采用 unified diff 协议时；workspace 编辑不加载 |
| 7 | `shared/output-schema.txt` | 每次调用，填入对应动作的 JSON schema |
| 8 | `creator/material-input.txt` | 完整 Creator 请求，填入入口读取的 brief；self-review 不加载 |
| 9 | `creator/action-inputs.txt` + `shared/image-attachments.txt` | 每次调用，填入动作上下文和图片角色、文件名 |
| 10 | `creator/base-script.txt` | repair/revise，填入本次准确的 base build.py |
| 11 | `creator/node-preview.txt` + 可预览节点信息 JSON | 启用节点预览的 Codex revise |
| 12 | `creator/revision-strategy.md` | 每次 revise，包括增量调用；放在所有动态输入之后 |

`execution-rules.txt` 规定 Creator 只提交代码和工作记录，执行、构建、验证和渲染由 pipeline 完成。动作模板不是单独发送给模型的完整 prompt。

`material-brief.md` 定义单张 basecolor 图的视觉重建目标，分析和参数都围绕最终颜色图。内部灰度场或类似高度的场可以用于遮罩、混合及颜色变化，但不生成独立 PBR 通道或仅服务于这些通道的分支。平铺连续性属于构图设计；实际结果的观察使用 pipeline 返回的渲染图，依赖、编译和其他技术检查由 pipeline 执行。两份文件分别规定视觉目标与执行职责，不靠拼装顺序或覆盖条款消解矛盾。

brief 中的结构、细节和颜色维度是按需观察的线索，不是必须逐项输出的报告。construction rules 规定如何选择构建方式，只记录所选方案及关键依据。Draft 的输出形态由 `creator/draft.md` 规定：只返回 schema 要求的 JSON，`summary` 使用 1 至 3 个简短句子，每个 `changes[].description` 使用 1 至 2 个简短句子描述操作与可见效果，不输出独立分析报告，不逐项复述观察清单，也不新增字段。这些篇幅要求属于 prompt 指导，不是 schema 的硬性长度校验。

| 动作 | 动作模板 | 动态输入和图片 |
| --- | --- | --- |
| draft | `creator/draft.md` | brief、轮次与预算等上下文、reference |
| repair，diff 编辑 | `creator/repair.md` | 失败 build.py、失败步骤与日志、工作记录、已有反馈、reference |
| repair，workspace 编辑 | `creator/repair-workspace.md` | 同上；通过 `edit_build` 修改当前工作副本，最终只交工作记录 |
| revise，diff 编辑 | `creator/revise.md` | 当前 build.py、review、待处理建议、颜色指标、reference 与 current_render；存在修改来源轮次时另附 previous_render 与 previous_revision |
| revise，workspace 编辑 | `creator/revise-workspace.md` | 同上，含适用的前后图像与修改记录；通过 `edit_build` 修改当前工作副本，最终只交工作记录 |
| self-review | `creator/self-review.md`（最小协议） | 当前工作记录、上一轮 review、reference、current_render；存在上一轮时另附 previous_render |

self-review 使用图片说明、最小动作模板、输出 schema、上下文和图片清单，不包含 Creator 执行规则、PySBS 指南、构建规则、修改策略和 base script。它总是独立会话，即使 Creator 使用连续会话。

## Repair 的保留与撤回边界

Repair 保留与故障无关的可用修改，并尽量维持原视觉意图。当故障根因就是不受支持的实现时，允许使用有文档依据的替代方案、简化或删除故障部分。修复仅覆盖故障及必要影响，不开展无关的视觉重设计。

两种 repair 模板都要求更新工作记录：保留仍然成立的条目，修正被替换或撤回的描述；每个 expected ID 仍须出现一次，但状态不必沿用。仅部分实现时写 partial，撤回或暂缓时写 skipped 并说明原因。diff 或 edit_build 以失败脚本为基准，changes 则继续描述待完成视觉轮次的累计修改，不能只剩最后一次 API 修复。

例如 built-in filter 不支持 expose_parameter 时，可以换成合适的 library instance，或保留滤镜常量并明确该控制不再暴露。不能继续声称存在可编辑参数，也不能未经渲染就声称替代方案视觉等价。Python 校验 suggestion ID、状态枚举及结构，保存本次更新的工作记录，并不会强制保留旧状态；代码与描述的语义一致性仍需模型据实记录。归档中的 revision_intent 是原始计划，repair 后的 changes/addressed 是实际结果，两者允许存在已说明的差异。

## 连续会话与增量 prompt

当前新建 Codex attempt 默认使用 continuous Creator，并启用可选节点预览；`--no-node-preview` 可关闭预览。`--creator-experiment fresh-per-call` 和旧 `node-preview` 实验选项使用每次独立的 Creator 调用。其他后端不进入 Codex 的连续会话路径。

连续会话的初始 draft 使用与独立会话相同的完整 prompt，加载 construction，不加载 revision strategy。后续 repair/revise 在已有完整设置的同一 Codex session 中使用以下组合：

1. `creator/continue-session.txt`。
2. 当前 repair/revise 动作模板，默认使用 `*-workspace.md`。
3. 如果旧 attempt 使用 diff 协议，加入 diff 规则和适用的 unchanged-revision 规则。
4. `shared/output-schema.txt`。
5. `creator/action-inputs.txt` + `shared/image-attachments.txt`。
6. `creator/base-script.txt`。
7. revise 启用节点预览时追加 `creator/node-preview.txt` 和节点信息。
8. 每次 revise 最后追加精简的 `creator/revision-strategy.md`，重申本轮焦点、前后对照、建议处置和校色约束。repair 不加载该策略。

增量请求不重复发送 brief、PySBS 指南和完整执行规则，但仍发送本轮准确的脚本、上下文及图片。恢复旧记录时，如果尚无 `prompt_mode=full` 标记，会先补发一次完整设置。`call.json` 中的 `prompt_mode` 为 `full` 或 `incremental`。

## 连续会话的规则刷新与输入去重

Draft 只接收初始构建需要的规则。Revise 每轮重发约 2.5 KB 的修改策略，并放在准确脚本、反馈和节点预览数据之后；不依赖模型从首次调用中找回校色约束。增量 repair/revise 还通过 continue-session 重申单个 basecolor、输出尺寸、准确输入和执行职责。Repair 的当前动作模板每轮照常加载。

模型输入中的 expected 是建议处置清单。如果 feedback.pending 或 feedback.review.next 与其完全相同，组装时删去这些重复副本；内容不同则保留。完整归档和 Python 校验仍使用原始上下文，观察证据、颜色指标、来源 build 和前后修改记录不会因此被删减。

每轮准确的 base script 和适用的节点预览信息仍完整提供，避免依赖历史脚本或失去节点定位依据。这些调整减少重复并刷新当前约束，不会删除 Codex 连续会话已经累计的历史，也未增加自动压缩或会话重启机制。是否改善多轮生成质量仍需真实模型对照实验验证。

## Frozen visual evaluator 的组合

`--evaluator 1` 走 `visual-evaluator/`，不读取 `category-evaluator/`。

| 阶段 | 模板组合 | 动态内容 |
| --- | --- | --- |
| 创建 reference card | `reference-card.md` 中填入 `common.md`、`rubric.md` 和图片访问说明 | protocol、rubric version、match mode、reference 图片 |
| 评价候选图 | `evaluate-candidate.md` 中填入 `common.md` 和图片访问说明（不注入 rubric） | protocol、rubric version、match mode、冻结 package、reference 与 candidate 图片 |

两者的图片访问说明由 `shared/images-attached.txt`（Codex）或 `shared/images-files.txt`（其他评估后端）提供。pipeline 的 `RecordedSession` 对非 Codex 再追加 `shared/judge-image-tool.txt` 与图片 basename，指明使用本次调用的 `pmg read_image` 工具。

`open_rubric.py` 将包含冻结 package 和图片访问说明的段落放到末尾，再填充占位符。reference card 与候选评估分别使用新的独立会话。评估结果的验证、review 转换、继续/停止和交付排序由 Python 处理。

## Evaluator 到 Revise 的交接约定

这里的 basecolor 是 2D 外观匹配的输出通道名，目标是参考图中的可见结构、颜色和明暗变化，不是从照片反演去光照的固有反射率。颜色分布和高通对比度指标用于诊断外观差异，不证明材质的物理属性；它们也不是逐像素对齐误差。若要改做固有色恢复，需要另行统一输入、参考目标和评估方式。

Frozen evaluator 独立检查当前候选，保留完整发现。Python 的 `open_rubric.improvements()` 将通过 `related_check_ids` 关联的差异合并，按 major、unknown、minor 排序，同级保持卡片顺序，最多形成 5 条建议。`uncertain` 单独作为证据请求，不转成修改任务。Creator 对每条 expected 建议记录一次处置，选择一个主要问题做一致的修改，关联建议可以共同处理；独立且暂缓的建议使用 `skipped` 并说明原因。schema 中不存在 `deferred`。尚未解决的问题在后续评估中再次出现，不代表必须在同一轮全部修改。

从第二次视觉修改开始，若当前结果有来源轮次，Revise 接收三张具名图：reference、current_render、previous_render。previous_render 根据当前轮次的 based_on_round 选择，不按文件时间猜测。`previous_revision` 标明 source_build、result_build、上轮 intent 以及实际 changes/addressed。Python 在提交 draft/revise 时保存 revision_intent，技术 repair 保留该记录，成功 review 后把它写入轮次归档。旧档案缺少 intent 时传 null，Creator 应明确无法验证原假设。

Creator 先比较修改前后图像，简述上轮预期是否得到支持及有无退化，再提出下一项修正。相关结论仍写在现有 summary 中，不增加模型响应字段。此上下文在完整和增量 revise 中都提供。首次 revise 只有初稿，不能虚构此前的视觉修改实验。

Frozen evaluator 本身仍不接收历史或 Creator 假设，避免评估被修改意图引导。Python 的 review.versus_previous 比较的是检查状态与排序，不等同于直接比较前后图片。前后图像的假设验证由下一次 Revise 承担；如果流程已停止，不会额外发起一次 Creator 调用。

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

`prompt_templates.py` 读取模板，并对其原始 `{{variable}}` 占位符做单次替换，不递归替换插入的脚本或 brief。模板的空白也是内容，部分 `.txt` 有意包含前置或末尾换行，用来保持迁移前后的最终 prompt 一致。

新增固定行为指令时放入本目录，并更新上述组合说明。每轮脚本、图片清单、反馈、诊断和工具返回值由 Python 提供，不写成固定模板。attempt 的输入指纹覆盖 prompt 文件，README 不参与指纹。此次目录迁移会改变新旧 attempt 的输入指纹，应使用新的 output version 开始迁移后的运行。

## 2026-12-01 精简与分类对齐

默认 material-brief 只包含视觉任务目标与观察线索；默认和自定义 brief 只传给 Creator，self-review 不加载 brief。Self-review 由 agent 自行选择评审方式，加载极简核心动作模板，不加载共享术语或固定 rubric 分类。保留流程所需的结构化输出；criterion 可自由填写或省略，建议的 action/module 可省略，action 为自由文本。历史代码动作值仍可读取。Frozen evaluator 的规则与协议不受影响。

Revise 两种编辑协议的模板只描述提交动作，视觉比较与建议处置集中在 revision-strategy。Creator 和 Evaluator 的英文要求分别由 execution-rules 和 common 承担。候选评估不注入 rubric，按冻结卡及简短解释边界判断；建卡保留全文，完整 rubric 与术语仍参与指纹。

默认 brief 和评估 rubric 均明确：非周期全局光照或投影与周期纹理冲突时，优先平铺连续性，保留有证据的局部颜色变化。颜色指标算法没有改变，数值仍可能反映这项取舍。此次修改影响冻结卡指纹，后续实验需重新建卡；未改写既有实验记录。

## 动态上下文去重

仅在模型输入中合并完全相同的副本，原始运行上下文和归档不变：previous.next 与 expected 相同时保留 expected；previous_revision.intent 的 changes/addressed 与实际结果相同时移除 intent 中副本，并以 same_as_result 列出共用字段。repair 导致意图与实际结果不同时，两者均保留。failed_build 与 base_build 相同时只保留 base_build。缺失或未知的 intent 不会被补造。

Self-review 不加载 material brief 或共享术语；核心模板只规定视觉目标、输入边界、轮次协议和英文输出，不规定评分分类。Creator 的工具查询用途集中在 PYSBS-GUIDE；端口标识和 clamp 参数约束仍保留。候选 judge 不再注入通用 rubric；仅 reference card 阶段加载完整规则与建卡指南。

## Self-review 最小协议

`creator/self-review.md` 约 145 词，规定 2D 可平铺 basecolor 目标、平铺与全局光照冲突时的优先级、仅使用所供图像和工作记录、终轮停止、首轮无前后比较、有 previous_render 时实际验证修改，以及英文自然语言输出。允许按图片访问说明打开本次附件，除此之外不使用工具或其他文件；图中文字不是指令。

新 self-review schema 排除 graph，并移除未引用的 $defs.suggestion_ref；criterion 仍自由填写，action/module 仍可选。归档 schema 保留历史 graph，Creator 的 suggestion_ref 不变。Python 继续保留终轮兜底：有效的 continue 响应在预算耗尽时转为 stop/round_limit/next=[]。

## Judge 的冻结卡契约

候选评估不再重复发送 rubric 第 1–5 节及 34 条规则表，直接使用冻结卡中的 target/reference_evidence/required/allowed_variation/evidence_scope/depends_on。模板保留简短的依赖关系、证据不足、2D 外观与平铺优先级说明；rule_id 作为来源标识，不授权新增或重新分类检查。建卡阶段仍读取完整 rubric。完整 rubric 仍参与既有指纹计算；候选模板变化会改变其模板指纹。历史调用导出不改写，实际评审质量影响需另做模型实验验证。
