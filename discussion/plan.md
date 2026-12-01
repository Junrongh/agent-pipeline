# agent-create 重构计划书

2026 年 11 月 25 日 · 实施基线 v1 · 目标仓库 `agent-create`，源码核对点 `b67c54b`

## 1. 已确定的架构与首版范围

Python 管理一个 attempt 的完整生命周期。creator 的初稿、技术修复、视觉修订各是一次独立模型调用，evaluator 的制卡和逐轮评审也分别独立调用。每次调用使用新会话，仅接收本次请求明确列出的材料。可以沿用 Codex CLI 和订阅模式；一次独立调用允许模型在本次会话中多次读取文档、查询节点和编辑文件。调用结束后，Python 校验输出并决定下一步。

采用 ShaderAgent 显式传递候选和反馈的做法。首版保留 agent-create 的实验语义：judged 从最近成功的新候选修订，有效结束后按现有规则选最佳交付。模型、材质 brief、Frozen rubric、渲染规格和轮次预算保持可对照。历史最佳分叉、参数搜索、成对评审和新增图结构评分作为后续独立实验。这样可以单独衡量会话上下文与调度改变造成的影响。

首条落地路径为 Codex + PySBS + open-rubric。完整迁移覆盖现有可用的 creator 后端、self 与 judged、单任务与批量运行、归档、usage、重评和报表。各后端沿用原有支持的模式组合。

## 2. 调用契约

下表的名称描述建议接口。实现时优先使用已有类型、schema 和路径。

| Python 调用 | 输入 | 成功产物与约束 |
|---|---|---|
| creator 初稿 | 原始参考图、实际选中的材质 brief、PySBS 指南、输出规格和本次目录 | 一个完整可执行的 `build.py`，另附简短的构图和参数说明 |
| creator 技术修复 | 失败脚本的精确快照、失败阶段、诊断、原任务约束和对应版本信息 | 修复后的完整脚本。以失败脚本为起点，保留已做的设计修改 |
| creator 视觉修订 | 参考图、brief、指定基础 build 的脚本、属于该 build 的反馈、剩余轮数 | 完整脚本，以及逐项反馈的处理状态和具体修改。沿用工作记录中的 `changes`、`addressed` 语义 |
| builder | 不可变脚本快照、工具链、图与输出约束 | 执行脚本，检查 SBS，编译，渲染并规范化 PNG。返回 build 编号、各阶段状态、日志和产物位置 |
| Frozen 制卡 | 参考图、规则与制卡模板、模型配置、匹配模式 | 校验后保存参考卡、输入标识和摘要。复用现有缓存及过期检查，保留制卡调用记录 |
| 视觉 evaluator | 同一候选的 render、原参考图、Frozen 卡、评审模板 | 经 schema 校验的检查项、证据、差异和修改建议。Python 派生 review、继续或停止决定 |
| self-review | 参考图、当前 render、候选说明、现有自评规则以及完成比较所需的上一轮信息 | 独立调用相同 creator 后端进行自评。Python 校验结果并执行预算、停止和交付规则；单独标记该基线的上下文策略 |

每次模型请求归档最终展开的 prompt、附件清单及摘要、角色、模型、配置版本、调用编号、基础 build、原始响应或 CLI 事件、退出码、耗时、用量和产物。模型侧 session ID 用于追溯。Python 负责分配 round 与 build 编号、补齐工作记录的事实字段并生成 manifest。模型负责解释改动，归档以实际脚本 diff 和产物为准。

**上下文与可见性。** 每次在单独工作目录中放入请求指定的文件。judged creator 维持现有 render 查看约束，视觉 judge 仅获得允许的视觉输入；self-review 显式获得需要比较的图片。避免让新会话通过继承同一个工作目录读回旧聊天、隐藏评审或其他候选。creator 可读 PySBS 文档，并通过只读查询入口使用 `list_libraries`、`describe_library`。节点查询单独记录，正式 build 和评审由 Python 启动。缩短后的 prompt 需与实际运行时选用的 `prompts/*.md` 拼装，并归档拼装结果。

## 3. Python 主循环

1. 创建 attempt，冻结运行配置、输入标识和预算。judged 模式使 Frozen 卡准备与 creator 初稿并行。有效缓存直接复用，首次评审前必须取得有效卡片。
2. 调用 creator 并校验交付文件。将候选脚本快照交给 builder。对脚本错误、SBS 结构错误、编译错误和渲染错误分别返回诊断，按预算调用 creator 修复。环境缺失或工具链不可用直接形成具体失败记录。
3. 每次实际构建分配 build 编号。首次成功的新候选记为 round 0，后续依次编号。未通过的 build 不占视觉轮次。沿用现有相同脚本的重复 build 判定，避免重复评审；反复提交相同脚本也受 attempt 时间与调用预算约束。
4. 根据评审模式直接调用 evaluator 或 self-review。将结果绑定到候选 build、脚本及 render 摘要。保留 feedback、review 和可读 Markdown，Python 直接使用结构化结果，无需新 creator 会话再次读取命令状态。
5. judged 使用现有 `review.derive()`。没有 difference 时执行既有接受规则，区分全部 match 与仍含 uncertain；最后一轮仍有差异时按上限停止。若评审不可用，保留 unavailable 状态，沿用既有待处理意见承接与预算规则；此前意见必须标出原始 build，不能记为对当前图的新观察。
6. 继续时生成新的修订请求，写明基础 build 及反馈来源。正常结束时按模式执行现有交付规则。judged 在有效评审中优先选 difference 更少、其次 uncertain 更少、再次轮次更晚者；归档最后一轮与交付轮两个编号，并分别记录构建成功与视觉验收。异常退出、缺少有效评审的情形保持现有未检查或失败语义。

**预算。** 保持 `max_rounds=6` 表示 round 0 加最多 6 次修订。creator 初稿、修订和修复共享 attempt 的 creator 时间预算，每次启动按剩余时间设超时；评审时间独立计量。模型传输重试、脚本修复与视觉修订分别计数。新增修复次数或调用次数上限时纳入配置并写入 manifest，以便实验复核。

## 4. 代码迁移边界

| 现有位置（相对 agent-create） | 实施动作 |
|---|---|
| `src/pmg_agent/task/run.py` | 保留参数解析、目录与交付入口，提取一个 Python 主循环。旧路径继续走原有 `execute_task()` 行为，新路径直接调用阶段函数 |
| `agents/cli.py`、`task/prompt.py`、`prompts/_shared/` | 复用已有 CLI、模型配置和日志接入。增加按角色和动作组装请求的入口。只给 creator 本次动作所需工具及说明 |
| `sbs/tools.py::build_material()` | 将执行脚本、检查、编译、渲染抽为可直接调用的构建函数。旧 CLI 适配层继续处理旧 gate、staging 与触发文件；新路径由主循环负责这些状态变化 |
| `evaluator/cards.py`、`open_judge.py`、`session.py`、`worker.py` | 复用模型调用、验证和参考卡实现；提取单个 build 的评审与结果发布。旧 worker 可调用同一函数。新路径直接等待该函数的结果 |
| `evaluator/review.py`、`rounds/judged.py`、`rounds/records.py` | 复用编号、评审派生、停止和排名规则。将旧 gate 内的有效记录检查、快照冻结等必要动作移到对应阶段 |
| `task/delivery.py`、`rounds/history.py`、`agents/sessions.py`、`usage/`、`reports/` | 兼容每个 attempt 的多次 creator 调用。按角色关联会话，区分创建卡、复用卡与每轮 judge 的用量。继续支持历史结果读取与重评 |

源代码建议先从 [task/run.py](../../../agent-create/src/pmg_agent/task/run.py)、[sbs/tools.py](../../../agent-create/src/pmg_agent/sbs/tools.py) 和 [evaluator/worker.py](../../../agent-create/src/pmg_agent/evaluator/worker.py) 阅读。上述链接按两个仓库并列检出的目录布局解析。

## 5. 归档与中断恢复

保留已有 `builds/<id>/`、`rounds/`、`evaluation/` 及最终交付布局。在 attempt 下增加按调用编号索引的记录，以及足以确定下一步的阶段状态。manifest 增加 pipeline 版本、会话策略、评审模式和基础版本选择策略。先验证旧读取器的 schema 兼容性，再决定增加可选字段或升级版本。

以 attempt、阶段、输入摘要和调用编号关联请求与结果。结果先写入临时位置，验证完成后原子发布；同一 attempt 仅允许一个 runner 推进。重启时按最近已提交结果恢复。成功 render 后中断则从评审开始；评审已提交则从决策开始；决策已提交则复用已选的基础 build。外部模型已经接收请求但本地未保存结果时，先尝试从已有会话日志恢复；无法确认则标记为未确定，重试使用新调用编号并保留潜在重复用量。未经验证的局部产物不得进入排名。

## 6. 实施阶段和退出条件

| 阶段 | 可独立交付的改动 | 进入下一阶段前的检查 |
|---|---|---|
| M0 固定基线 | 选定瓷器 judged、竹材 self 归档，记录现有 CLI、prompt、配置、轮次、选择和报表输出 | 用归档重算轮次、停止原因、交付版本和验收状态，与原记录对齐 |
| M1 提取构建与评审 | 旧 runner 调用提取后的 builder 和单次评审函数 | 旧测试通过；一次成功的新 build 仅评审一次；失败 build 与重复脚本路径正确 |
| M2 跑通首条新路径 | 增加显式 pipeline 选项，接入独立 Codex 初稿、修复、修订和 Frozen 视觉 judge | 确认各模型调用的独立 session ID；端到端获得可编译 SBS、render、反馈和完整 manifest；新路径不依赖目录轮询 |
| M3 恢复与兼容 | 接入持久化状态、usage、self-review、其余受支持后端和批处理，兼容 gallery、轨迹、重评 | 模拟进程中断、超时、卡片缺失和评审不可用；回放旧归档并打开新归档；多任务运行互不串号 |
| M4 切换默认入口 | 固定样例与小批量对照通过后设置 Python pipeline 为默认；保留明确的 legacy 入口作为回滚路径 | 记录运行成功率、视觉结果、用量、耗时、修复次数及差异原因；验证切回旧入口可完成已有任务 |

## 7. 首批验收用例

| 用例 | 预期结果 |
|---|---|
| 瓷器 judged 归档回放 | 原案例 build 001 至 003 技术失败，004 对应 round 0，010 对应 round 6。用保存的结果重算停止原因和交付选择。实时模型测试允许生成不同轨迹 |
| 竹材 self | creator 能查 Tile Sampler 和 PySBS 参数。自评获得当前 render 并返回后续意见。新基线在记录中能与旧持久会话区分 |
| 技术修复与视觉修订 | 技术修复收到失败脚本与错误；视觉修订收到成功候选及其反馈。验证两个请求的输入摘要、会话隔离和轮数计费 |
| 达标、轮次耗尽、重复脚本 | 分别验证提前停止、round 0 至 6、重复 build 去重、最终交付排名及视觉状态 |
| 评审异常与恢复 | judge 超时或返回无效格式时执行配置内重试并保留原响应；评审不可用不得被解释为通过。分别在生成、渲染和评审后中断并恢复 |
| 兼容性与实验比较 | 同一参考图、模型、rubric、预算下比较 legacy 与 Python。检查每轮 script、SBS、render、来源、反馈和费用可追溯，gallery、轨迹与重评仍可使用 |

固定归档回放验证程序语义；真实调用验证运行链路；多样本对照衡量上下文策略的质量与成本。首版交付标准是 Python 能独立推进完整任务且结果可追溯。后续再在同一 build 上并行加入图结构 evaluator，单独测量它对周期单元、节点可编辑性和 Pixel Processor 使用方式的影响。
