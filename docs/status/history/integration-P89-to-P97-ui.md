<!--
历史归档 A16 — integration-P89-to-P97-ui.md
本文件是历史开发记录，不是现行状态或指令。原文迁自基线 docs/status.md 第 6187–6290 行（LF 规范化）。
只新增本说明与显式 HTML 锚点；原始正文未改写、未重排、未删减。旧命令/旧分工/旧约束/旧状态只适用对应时期。
A01 唯一例外：原文以 docs/ 为基准的 performance/... 相对链接（9 个原始行、18 个链接、14 个不同目标），迁移后前缀改为 ../../performance/... 以恢复原目标；逐条记录见 README 链接修正表。
-->
> **历史资料，不是现行状态或指令。** 本文件是历史开发记录，原文迁自基线 `docs/status.md` 的连续行范围；旧命令、旧分工、旧约束、旧状态只适用对应时期，不代表当前实现、当前待办或现行规则。现行状态见 [当前实现](../features.md)、[当前限制](../limitations.md) 与 [历史索引](README.md)。

<a id="ev-p89"></a>

### P89 — 三分支整合：对话页 v2 + 互动页 v2 + R9-H13（2026-10-25）

- **Status：** partial（整合实现、冲突裁决、数据库升级验证、前后端定向与真实界面检查完成；完整 CI 与最终验收以收口记录为准）
- **来源**：origin/main 249a63443c72b3dad011b5446ee9920f4dadf0fd；feat/conversation-page-v2 13ec09357cd1477348635096a3999eb2e4ef8298；feat/interactive-page-v2 9b23634892fa7fac0a8ccd471626d07d2bdefd0e（仍是最终提交的祖先）；r9h13/main 6f56d815d6be3136c446ecdf9ad7591256a5350e；追加交付 fix/interactive-v2-frontend-flow 2881346365062ab6b36adfdd08c7433b83576514。
- **合并顺序**：cv（无冲突）→ i2（无冲突）→ r9h13（19 冲突全部解决）→ 互动页 F01–F10 交付（自动合并 + vue-tsc/定向用例复核）。全程 merge --no-ff，不 squash、不改写来源历史、不重复摘取已被包含的历史修复（R9/R9F/R9G/R9H..H12 已在 R9H13 历史内）。
- **统一审批**：统一展示层继续负责队列与呈现，提交出口经 approvals.respondById → _respondItem 按结构化标志分派到 R9 生命周期（isLifecycleApproval → decide / confirmNext），旧 /respond 只服务无 state 的旧记录；三次确认由后端阶段决定。
- **文件与授权**：board_tools._card_snapshot 同时给出 display/组可见范围与经附件服务核验的源引用事实，全部调用点传 attachment_service；R9 的文件源引用、对象身份与授权前置在互动页 v2 上仍生效（工作流 C 的接缝复核与新增集成断言）。
- **桌面外壳**：WindowChrome 外观取页面线 v2，关闭/ask/托盘/真正退出取 R9 壳协议（X 只发窗口关闭请求，壳按设置执行）。
- **数据库**：页面线迁移改号到 R9 链之后（67 = task_feed/task_ack，69 = P3-D，68/70 = 统一补偿），R9 的 52/53/55/57..66 语义不动；REQUIRED_OBJECTS 取两线并集；新增分支线前置兼容修复（50 < 版本 < 70 且对象缺失时只重放补偿的 CREATE/ALTER，不写版本号、不改数据）。
- **验证**：五类来源库升级（空/main 51/cv 55/i2 57/r9 66）全部 → 70，必需对象齐全、原行保留、二次启动幂等；后端定向（迁移/审批/安全/互动/设置）与前端定向（审批/互动/外壳/对话页）通过；真实界面截图检查。完整 CI 记录见整合说明 §6。
- **边界**：真机 Tauri 关闭/托盘/真正退出与安装形态 E2E 未在本机验证（无壳二进制），按未验证记录。子智能体预算在 v2 生命周期路径只读展示（/decide 不透传 overrides）。

<a id="ev-p90"></a>

### P90 — 合并后前后端漏接修复与旧代码清理（2026-10-26）

- **Status：** completed（实现/定向验证/真实界面/真机桌面/本地全量/完整 CI 记录见本节与交付文档；未合入 main、未打包、未发布、未改版本号）
- **基线**：origin/main 1b03541eedd2dcaa9b82d6102108d717c71c6fb4；修复分支 fix/post-merge-integration-cleanup-20261025（五个工作流各自独立分支/worktree，Lead 统一集成）。上一轮整合为 P89。
- **F01–F06 能力修复**：互动页权限模式徽标常驻（收起/展开可见、单一状态源、读取中/失败如实）；统一审批「待审批 / 结果与历史」两视图（按 approval_id 建键、approved/executing 明确等待执行、终态持久可回看、两个聊天路由与设置/调试等非聊天路由均可达、0 待办仍可查）；批量逐项结果（真实 item_id/对象身份/状态/原因 + 整批汇总）；待审批恢复失败与历史读取失败分别可见并可重试（不清空、不冒充空集合、不续期、不重复创建、不推进确认阶段）；480 窄窗队列换行、对象身份在前、键盘可切换、状态/期限只显示一处；子智能体预算旧 tool_create 路径可编辑且「真的改过才发 overrides」并由后端测试证明执行器采用，只读生命周期记录不再给可编辑控件或「可修改后批准」承诺。
- **C01–C05 清理**：删除 17 个已不挂载的旧前端文件（含旧审批展示层 3 个）与对应旧测试/mock；旧浮层样式 interactive-shell.css 重构为 styles/layers.css 唯一公共来源（层级变量、工具栏测量、板面选择约束按真实钩子）；batchOpen 死字段/导出/断言删除并统一 tasksOpen；对话几何桥生产者改为 v2 互动对话窗真实可见几何（收起/卸载发布空、不读持久化假框）；过时 MIGRATED_CAPABILITIES 与假断言删除；QSlider/QioScrollArea、零消费者包装、旧面板文案函数、闲置演示入口删除；保留 /respond、/demo/advance 真实撤回、历史迁移、archive.py、sdfRings 与通用缩放手势工具等保护清单能力。
- **D01–D02 记录更正**：上一轮 CI 台账改为「一次完整矩阵跑完 9/10 + 单条基线失败、定向复验；另一次重复完整矩阵启动部分 job 后取消」，保留运行号与取消事实，明确 dispatch 元数据 head_sha 不等于实际受测 SHA、产品/测试/文档树区别；回退说明删除 force-with-lease 强推 main，改为保留历史的回退提交/PR 与数据库独立说明（本轮未执行回退）。
- **F07 真机桌面**：真实编译并启动候选壳（内嵌候选前端 + 真实 Python 后端，不用 stand-in sidecar、不用真实密钥），7 场景通过：X/ask 三选、关闭到托盘、托盘恢复、托盘菜单退出、记住选择与重启后生效、系统 WM_CLOSE、挂起后端阻塞退出（taskkill /T 核验、进程树清空）、重复关闭不叠加不二次退出；WindowChrome 观感与 R9 壳协议同时保留。安装形态、冻结 sidecar、系统关机注销、ACK 兜底、物理鼠标托盘未验证（见交付文档）。
- **CI 防重复**：ci.yml 排除本轮子工作分支 push、concurrency 按实际受测提交（PR head 回退 sha）、新增 workflow_dispatch（ref + expected_sha + checkout 后 SHA 校验）；本轮唯一完整矩阵由集成分支一次 push 承担，失败修复用 targeted-verify 定向复验（[skip ci] 策略见交付文档）。
- **验证**：本地后端全量与前端全量各一次（见交付文档 §9.2）；类型检查、生产构建、文档一致性、第三方声明、离线评估与基线对比按仓库要求执行；完整 CI 运行号与逐 job 结果、定向复验记录见交付文档 §9.3；真实界面 1440x900 / 480x600 与真机桌面证据见 §9.4。
- **交付文档**：docs/post-merge-integration-cleanup-20261025.md（能力对应表、F/C/D 逐项状态、删除清单、测试迁移对照、验证台账、未验证边界、合并准备）。
- **边界**：真实模型链路与 POSIX 平台未本地验证；安装包形态与系统关机/注销未验证；480 收起态徽标位于既有悬浮对话状态条内，该行可能与一张卡下边缘重叠（非新增浮层）；旧 /respond 兼容路径的执行结果没有持久化历史，界面不伪造进「结果与历史」。

<a id="ev-p91"></a>

### P91 — 后续修复轮：续作话题归属、审批闭环与通知可靠投递（2026-10-26 后续轮）

- **Status：** completed（五项修复与清理均实现并验证；本地全量/完整 CI/失败项定向复验/独立验收记录见下；未合入 main、未打包、未发布、未改版本号）
- **基线**：`origin/fix/post-merge-integration-cleanup-20261025` = 373fda40（P90 分支 tip；origin/main 仍为 1b03541e，未前进）；Lead 集成分支 fix/post-merge-followups-20261026，工作流 A–F 各自独立 worktree/分支。
- **A 互动续作话题归属**：续作 Turn 优先使用原提交保存的 binding.resumeState.topicId；当前选中话题不得覆盖；binding 缺失/话题无法核对时明确失败（不静默回退、不启动、不写绑定、不重复执行）。
- **B 审批后端**：旧 request() 落库行在输出中标记 legacy=true（不伪造 state=waiting），恢复保留原 turn/session/digest/期限绑定事实，旧审批状态用 interrupted_legacy 等独立事实；/decide 对 legacy 明确拒绝、/respond 继续服务且单次消费与绑定校验不变；执行结束写 approval_history（PK approval_id，后写真实终态）并发 APPROVAL_RESULT（executed/failed），「已批准/执行中」不显示成成功；预算 overrides 真实生效，不支持时显式 400 拒绝，不静默丢弃。
- **C 审批前端**：按 approval_id 合并 pending/history/事件；legacy 或无 state 项只走 /respond，绝不调 /decide、不补 state；重连/回前台主动补读；读取失败可见可重试；已批准等待执行与执行成功/失败严格区分；预算仅端到端支持 overrides 的旧路径可编辑。
- **D 通知投递**：只追加迁移 71 建 subtask_notifications（task_id 主键、payload、origin、created_at、delivered_at、attempts、last_error、last_attempt_at）+ 待投递索引；72 为补偿入口（SCHEMA_VERSION=COMPENSATION_VERSION=72，REQUIRED_OBJECTS 同步表/列/索引）；enqueue 只做持久化去重、不算交付成功；只有 notify turn 被 TurnManager 接受后才写 delivered_at；失败保留 last_error 待重试、重启继续投递；同一 task_id 至多一次、FIFO（跨崩溃窗口为 at-least-once，已如实记录）。
- **E 文档与许可**：本文档区分 P90 已完成事实与 P91 进行中；`docs/post-merge-integration-cleanup-20261025.md` §12 记录本轮范围与收口占位；`docs/compliance.md` 按实际许可证组（含 MPL-2.0 文件级弱 copyleft、LGPL-2.1-or-later 仅作为并列可选项）更正概括；本轮未改依赖/锁文件，未重新生成第三方声明。
- **验证**：本地全量一次——后端 601 文件/6013 项 exit 0；前端 452 文件/4025 项全通过；`vue-tsc --noEmit` 0 error；`vite build` 成功；docs/license/release gate/workflow 契约检查通过；离线评估与基线逐字节相同。完整 CI run **40257319813**（SHA 48b01f0c，event=push，10 job：9 success + backend py3.12 1 failure；install e2e/frozen worker/rust×2/frontend/docs/backend py3.11/backend windows 均 success，无 skipped/cancelled）。失败定位为**测试**跨线程使用同一 sqlite 连接（py3.12 抛 sqlite3.InterfaceError；产品代码未改、py3.11 与 Windows 同代码全绿），修测试 helper 后以 `[skip ci]` 推送 0c47e11b，targeted-verify py3.12 run **40263546217** success、py3.11 run **40263563419** success（均指定完整 SHA 并在 workflow 内断言实际 checkout SHA）。独立验收 F：五项反例全绿、保真 6/6、回归 101+81、真实界面 480 4/4；LIMITED：通知 AppContext 端到端未构造、网络故障注入未做、跨崩溃 at-least-once 窗口保留。
- **收口后追加修复（定向验证，未触发全量/CI）**：普通互动聊天续作 `resolve_chat_binding` 与确认/恢复/重试同规则——原提交保存的 topicId 优先；原提交存在但话题无法核对时明确 400 拒绝，不回退当前话题、不静默改绑；无 submission 的新消息仍用当前话题。新增 `backend/tests/test_fu3_chat_topic_binding.py`（基线 2 红 → 修复后 5 绿；相邻 waiting 13 绿）。按用户要求未跑全量、未触发 CI，改动以 `[skip ci]` 推送。
- **边界**：真实模型/厂商链路一律 fake/mock；POSIX 平台无本地证据（本机仅 Windows）；安装包形态与系统关机/注销未验证；真机桌面壳默认未在本轮重新验证（除非收口时另有证据）；历史里程碑中「未合并 main/未发布」等表述是各历史阶段事实，不因本轮开始而改写。

<a id="ev-p92"></a>

### P92 — 第二轮定向修复：审批读取失败、CI 派发提交、过期相位、补读竞态、通知话题（2026-10-26 后续轮）

- **Status：** completed（定向验证；按用户要求**不做全量测试、不触发 CI**；未合入 main、未打包、未发布、未改版本号）
- **基线**：上一轮修复分支 tip `dae32828`（P91 收口后）；本轮继续同一修复分支，B/C/D/E 子工作流各自独立分支（fix/fu3-*），Lead 统一集成。
- **P1 审批读取失败显式化**：`ApprovalService.pending()/history()` 读取失败不再返回空/部分集合；`/api/approvals/pending`、`/api/approvals/history` 返回 503 + `approvals_unreadable`，前端保留已有待办并显示可重试错误。
- **P1 手动完整 CI 测试提交修正**：`ci.yml` 全部测试 job 显式 checkout `inputs.expected_sha || github.sha`（dispatch 检被 preflight 校验的提交；push/PR 不变）；契约检查器新增逐 job 断言与 4 个 selftest 反例。
- **P2 到期事件相位修正**：`_execute_approved` 到期路径事件 phase 由 invalidated 改为 expired（history 同步 expired），前端显示「已过期」而非「执行前核对不通过」。
- **P1 补读快照竞态**：前端按 arrivedSeq 区分「请求开始前已存在」与「补读期间新到达」，旧快照不再删除新审批；失败/404 保留全部待办。
- **P1 通知轮话题**：`_execute_notify_turn` 优先 `ctx.initial_topic`（origin 原话题），缺失才回退 current_topic；绑定/上下文/trace/结果保存同一话题，不再改绑界面当前话题。
- **验证**：各修复均有红→绿定向证据（`_fixpm2/evidence/`）；集成后定向回归通过；`vue-tsc --noEmit` 0 error、`vite build` 成功、docs/license/workflow 契约自检通过、离线评估与基线逐字节相同。按用户最新指令**不做全量测试、不触发 CI**（前端全量在指令前已完成，仅作参考；后端全量已中止）。
- **边界**：`/api/runtime/state` 的 approvals 快照同故障返回 500（不再伪装空，但非 503+code）；`interrupted()/audit_trail()` 仍保留读失败返回空旧行为；本轮无真实桌面/安装/真实模型验证。

<a id="ev-p93"></a>

### P93 — FU4：权限模式移到全局栏、互动搜索内联、权限模式切换 422 修复（2026-10-26）

- **Status：** completed（定向测试 + 真实浏览器截图复核；按用户要求**不做全量测试、不触发 CI**；未合入 main、未打包、未发布、未改版本号）
- **权限模式移到全局栏**：删除页面内胶囊徽标（ChatColumn 话题栏 / InteractiveView 对话窗状态条），改为 WindowChrome 全局栏里的纯文字 `PermissionModeText`（对话页 / 互动页同一处、同一个 store；读取中/失败如实显示；点击进设置 →「工具与权限」，不切模式）。
- **互动搜索内联**：去掉「按钮 + body 弹窗面板」，在全局栏挂载点直接渲染内联 input：点击/聚焦即展开加宽（一次点击即可输入）；除 input 自身 placeholder 外无任何标题/label/说明/scope/关闭按钮文字；结果是锚定输入框下方的小浮层列表（非 dialog，无标题/说明，可点选定位）；Esc/点击外部收起，支持键盘与 480 窄窗。
- **修复切换权限模式 422**：`setSecurityMode` 的 PUT 请求补 `Content-Type: application/json`。此前无 Content-Type，FastAPI 的 `body: dict` 把 JSON 文本当字符串校验，返回 422「Input should be a valid dictionary」；实测同一 body 带 JSON 头 200、不带 422，已在真实后端验证。
- **验证**：定向测试（权限模式 47、交互组件 73 文件/689 例、security 请求契约 2、相关 design-guards/窗口栏等）；`vue-tsc --noEmit` 0 error；`vite build` 成功；Playwright(Edge) 实机 1440/480 两个路由：全局栏文字可见且纯文字（无边框/透明底/0 圆角）、旧徽标 0、搜索只保留输入框（容器无额外交字）、点击后 94→226px 且聚焦、无 dialog、窄窗 scrollWidth=480 无横向溢出、consoleErrors=0（截图与 JSON：`_fixpm2/evidence/FU4/ui/`）。
- **边界**：本轮不做全量/CI；未做真机桌面壳复验；搜索结果未在真实有匹配卡片的板面上做视觉复核（无卡片数据时按设计不渲染说明）；脚本 `scripts/i2v2-verify/playwright_flows.mjs` 已同步改为操作内联输入框。

- **补充修复（用户反馈：全局栏消失，只剩 QIO）**：用户打开的是旧深链/手输深链 `#/conversation`，而对话页真实 path 是 `/` —— 无匹配路由导致页面不渲染、WindowChrome 走「非聊天页」分支只剩 QIO 字标（图标 / PERSONAL AGENT / 权限模式 / 设置入口全部没有）。已加 `/conversation` → `/` 别名与未知路径 catch-all 回对话页；Playwright 实测 `#/conversation`、任意未知哈希都回到完整全局栏（图标 + PERSONAL AGENT + 权限模式文字 + 设置），`#/interactive`、`#/settings` 不受影响（截图 `05-conversation-redirected.png`）。

<a id="ev-p94"></a>

### P94 — FU5：空态居中、模式切换直连、收起任务栏圆角对齐、互动输入列居中（2026-10-26）

- **Status：** completed（定向测试 + 真实浏览器截图/几何复核；按用户要求**不做全量测试、不触发 CI**；未合入 main、未打包、未发布、未改版本号）
- **空状态居中**：`MessageStream` 的 `.stream` 明确 `display:block; position:relative`，空状态 `.empty` 改为绝对铺满消息可视区并水平/垂直居中（`pointer-events:none`），不再被虚拟列表 spacer 的 `width:100%` 推到右侧；对话页与互动页复用同一组件一起修正；三种空态文案（读取中/读取失败/真空）不变。
- **模式切换直连**：`ConversationModeSwitch` 去掉弹出菜单，点击按钮直接 `router.push` 到另一模式；按钮显示当前模式、`aria-label/title` 说明「切换到…」；保留只导航语义（不碰草稿/审批/附件/任务），无菜单/Esc/外部点击旧逻辑。
- **收起任务栏圆角对齐**：`ConversationView` 的 `.collapsed-rail` 去掉内边距与内层小按钮，`.rail-btn` 铺满整栏、`border-radius: inherit`、无内层边框；悬停用整栏底色；未读徽标移到栏内侧右上角（`overflow:hidden` 下不再被裁）。
- **互动输入列居中**：`.ic-composer-row` 改三列 grid（`minmax(0,1fr) minmax(0,860px) minmax(0,1fr)`），输入列固定 860 并真正居中；模式切换在第一列 `justify-self:end`、紧贴输入列左侧（不占输入宽度）；`.ic-composer` 去 860 上限铺满面板；≤700 窄窗切到输入上方左对齐；消息列 `.ic-stream` 仍 860。
- **第 5 条（透明高斯模糊对话栏）本轮不实现**：可行性已确认（见交付文档 §10.5 的方案与风险），按用户要求先只给结论与做法。
- **验证**：新增 FU5 布局守卫测试 8 例（红 6 failed → 绿 8 passed）；模式切换测试改为直连语义；相关定向 9 文件 77 例 + pm-acceptance/design-guards/harness 33 例全部通过；`vue-tsc --noEmit` 0；`vite build` 成功；Playwright(Edge) 实机：空态相对消息区水平偏移 0px、点按钮直接 `#/interactive` 且无 menu、互动输入列相对面板中心偏移 0px、switch 在输入左侧 gap 12px、480 收起栏按钮与栏同圆角(14px)且无横向溢出、consoleErrors=0（截图/JSON：`_fixpm2/evidence/FU5/ui/`）。
- **边界**：jsdom 无布局引擎，布局用源码守卫 + 组件结构断言，像素效果以实机截图为准；第 5 条未实现；本轮无全量/CI。


<a id="ev-p95"></a>

### P95 — 记忆星球页改版：布局 / 三标签管理区 / 星球过渡 / 管理流程 / 全局搜索（2026-10-27）

- **Status：** completed（三条子分支独立 worktree 并行完成、Lead 集成；定向 + 全量前端 + 后端定向 + 文档一致性 + 完整 CI 见交付文档；未合并到基线分支、未打包、未发布）
- **页面结构**：`.planet-view` 内新增 `.planet-content`（`inset: var(--titlebar-height) 0 0 0`，位于全局栏下方）；星球层铺满内容区且尺寸不随管理区变化，管理展开只对画布做 `translateX(calc(var(--mp) * -50%))` → 球心从内容区中心连续移到左边缘、只露右半球；默认态不裁切（美术与基线一致）；顶部全局栏原样保留。
- **星球过渡**：新增 `composables/usePlanetManageTransition.ts`（唯一进度来源 `--mp` / `data-mp` / `.managing`，曲线取 CSS 令牌，中途反向按瞬时速度用三次 Hermite 衔接，减少动画一帧到位）；`usePlanetScene` 新增独立姿态组 `poseGroup` + `setManageYaw`（管理旋转不碰 planetGroup 的四元数/自转/聚焦 slerp/OrbitControls），并新增静帧停绘（无变化 12 帧后停 rAF，交互即恢复）。球体/融合环/相机参数未改。
- **管理区**：记忆 / 知识 / 实体三标签（同一块内容区域，首次激活挂载后 v-show 保活，切换保留浏览状态且不换景）+ 待处理（真实数量）/ 整理记录辅助入口（返回恢复原标签页）。记忆页：话题列表 → 概览 → 完整讨论记录，「对话当前话题」与「正在浏览」分开写，只有「继续讨论 / 从这里继续」走既有锚点切换。知识/实体：列表 → 详情 → 返回（恢复搜索/筛选/滚动）+ 草稿化编辑（保存才一次提交、取消丢弃、失败保留草稿、409 冲突保留输入并展示服务端当前值、未保存离开先确认）。待处理合并三类真实来源（知识建议 / 记忆整理问题 / 实体更新候选），「修改后确认」走既有原子接口；整理记录列表 → 单次详情（受影响条目默认折叠，撤回/恢复复用中央弹窗）。
- **全局搜索**：页面工具行入口，一次并行覆盖话题/知识/实体并按三类分组，独立于当前标签页；加载/空/失败三态自绘；请求序号丢弃旧响应；点结果切标签并打开详情，返回保留关键词与结果，关闭恢复此前管理上下文。
- **接口**：`POST /api/entities/{id}/revise` 增补 `relations{add,remove}`（与字段同一事务）与 `expected_revision` CAS（不符 409 且不写任何字段）；知识修订沿用既有 `expected_version` + 409。无 schema 变更、无依赖变更。前端新增 `stores/planetPending.ts`（真实待处理数）。
- **视觉证据**：DEV 钩子半径与基线逐位相同（452.66504294495525）；像素扫描直径差 -1px（基线自跑两次差 37px，作噪声地板）；轮廓环/球内/融合环三组结构色众数相同、环宽笔画峰相同；同姿态逐像素差 3.35%（未对齐 19.4%）。管理态实测球心 x=0、右缘 0.987R、管理区 left=800 不遮挡。停帧 208→208（2.5s）、减少动画 `intermediateFrames=0`。
- **规范核查**：页面内圆角一律 `var(--qio-ui-radius)`（源码 0 处其它取值）；页面 DOM 内原生外观控件 0、无 `alert/confirm/prompt`；颜色全走 `var(--*)`；1440×970 / 1024×768 / 900×700 三档窗口逐层无横向滚动。
- **追加（用户要求，2026-10-27）**：对话页 / 互动页共用的输入胶囊**恢复胶囊形**（`.input-pill` 用 `--r-pill`，`design-guards` 断言同步改为胶囊形）——它是「全应用表面统一 14px」的唯一例外；记忆星球页内的 14px 统一不受影响。`r`n- **追加（用户要求，2026-10-27）**：对话页「消息框」改版 —— 消息流与底部输入块（入口按钮行 / 模式切换 / 输入胶囊 / 记忆星球入口）收进**同一个圆角框**（`.chat-box`，边框/圆角/底色只在框上）；入口行移到输入行之外，出现/换行只在框内**向上生长**，输入胶囊不再被推动；`.composer-line` 的 `align-items: center` 让模式切换 / 输入胶囊 / 星球入口共用一条中心线；星球入口直径改为**与输入胶囊等高**（`--composer-pill-h: 54px`，入口画布 `--ball-size: 61px` ≈ 54/0.887，所以开合动画的入口尺度 scale ≈ 1.000、不失真）；消息流与输入区共用 `--chat-pad-inline` 一套左右留白，并去掉不再需要的 132px 星球通道与 `.bottom-cluster` 占位逻辑。实测（1440×970 / 1024×768 / 760×820）：有/无入口行时输入胶囊中心 y 不变、模式/胶囊/星球三者中心完全一致、球直径 = 胶囊高度 = 54px、无横向滚动。
- **边界**：星球美术「逐像素完全一致」不可证（基线每次打开朝向不同），已用同姿态差异 + 噪声地板 + 三条旋转无关结构证据替代；窄窗口 900×700 走上下排布时星球区随高度等比变小（排布结果，非 CSS 缩放），左右排布窗口（≥880 宽且放得下）直径保持不变；实体 `pending_relations` 无读写端点，未计入待处理数量。细节：`docs/memory-planet-redesign-20261027.md`。

<a id="ev-p96"></a>

### P96 — 设置页改版与模型/用途接入（2026-10-28）

- **Status：** partial（五类设置页、搜索、混合保存、Key→模型→用途数据模型与迁移、模型发现与按模型验证、用途解析接入真实调用链、搜索通道状态与真实检查均已实现并有自动化测试；完整 CI 在集成分支 `feat/mp-20261027-settings-integration` 的 `2fdf8a4dbb6bd793411fb4eb101491a185e45018` 上通过（run 40635523464，全部 job 成功）；未接通能力与边界见本节末尾，故不标 completed）
- **信息架构**：设置页从基线的 8 个 tab 并为**五类** —— 常规 / 模型与服务 / 记忆与整理 / 工具与权限 / 关于与更新。复杂参数回到所属分类的「高级选项」（诊断开关→常规；迭代上限与输出预算→记忆与整理；SearXNG 地址、搜索条数、正文预算→模型与服务），不再集中成一个「高级」分类。基线每个控件都在新页面有位置，逐条对照见交付文档的迁移清单。
- **响应式**：正常窗口是左侧分类导航 + 右侧内容；窄窗口把导航移到顶部变标签页。**只换导航容器的位置与形式**：内容用同一份 DOM（面板 `v-show` 常驻、不重建表单），分组 / 顺序 / 操作方式在两种宽度下完全一致；宽窄切换保留当前分类、滚动位置、展开状态与未保存草稿。
- **保存模型**：即时保存（主题 / 动画 / 滚动指示条 / 输出速度 / 窗口行为 / 后台整理 / 工具记录 / 搜索免密钥开关）失败回滚控件到真实值；按组保存（搜索配置、Key 表单、默认模型与用途分配、记忆分段、后台整理间隔、工具记录保留）各自「保存 / 取消」+ 未保存标记，失败保留草稿；分区反馈互不覆盖，每次写带递增序号，迟到的旧响应不落界面。**离开设置页直接丢弃未保存草稿**：不自动保存、不弹询问、返回后不恢复，也不额外发写请求。
- **搜索**：设置页内独立「搜索设置」入口（顶部全局栏行为不变），静态索引覆盖设置名称、说明、用途名称与高级参数；结果给名称 + 所属分类 + 简短说明；点击后进分类、必要时展开高级选项或后台用途分组、定位并短暂高亮，同时保留其它草稿；返回搜索结果保留关键词与结果位置；无结果与失败用自绘状态。索引里不含任何密钥。
- **数据模型**：`credentials` 仍是「一条连接（一把 Key）」；新增 `credential_models`（该连接下已知的模型）与 `model_usages`（用途 → 连接 + 模型，`mode` 区分 explicit / legacy / inherit）；默认模型落 `settings['model.default']`。追加迁移 73（建表 + 索引 + 回填）与 74（补偿入口，只含可重放 DDL），`SCHEMA_VERSION`/`COMPENSATION_VERSION` 随之推进；历史迁移一行未改。回填只处理 `default_model` 非空的旧凭据（不猜模型）；历史 tags 以 `mode='legacy'` 保留映射而**不**当成显式指定 —— 基线里 tags 只参与「选哪把 Key」的政策，写成显式会让老用户那把它已停用/欠费的 Key 把主对话打成硬失败。用量账本、预算、审计、系统凭据库引用与历史默认项全部保留，不按模型复制额度、不重置用量。
- **模型接入**：正常流程收敛为「选服务商或接受本地识别提示 → 填 API Key → 自动获取模型 → 分配用途」，正常流程不要求填地址 / 协议 / 模型名；自定义地址、连接协议、手动模型名、显示名称、累计用量上限与历史自定义用途标签都在默认收起的高级入口。本地 Key 前缀只作**提示**、不当作验证成功；有歧义时要求用户补选，必要时选地区或接入类型；只对用户提交的那一个地址发认证请求，不跨平台逐一试、不交给模型判断来源；改地址或协议必须重确认，且确认前不拿这把 Key 去新地址取模型或验证。发现支持分页、刷新、缓存，并把断网 / 超时 / 限流 / 无权限 / 无效 Key / 无列表分开归类；公共模型目录与服务商目录分别标注，不把公共目录说成「这把 Key 全部可用的模型」。
- **用途分配**：13 个用途（主对话 / 通用对话 / 写代码 / 子任务 / 看图视觉 / 视频 / 语音 / 研究 / 向量嵌入 / 记忆整理 / 知识提炼 / 实体提炼 / 历史自定义标签）。先默认模型，各用途按需单独指定；未指定跟随默认；换默认不覆盖显式指定；显示每个用途实际使用的模型与连接并提供「恢复跟随默认」；候选按服务商与连接分组，停用 / 撤销 / 过期 / 预算耗尽 / 验证未通过 / 能力不满足的候选照样列出但写原因且不可选。主对话与通用对话的调用路径已核实等价，日常入口合并展示、两个用途键都保留在数据里。视频 / 语音 / 嵌入明确「沿用现有处理方式」，不继承默认对话模型；嵌入显式换外部模型时说明维度与索引影响并复用中央确认。
- **调用接入**：新增用途解析（`backend/src/agent/services/usage_target.py`）：显式指定 → 默认模型 → 基线 policy 回退；显式指定不可用时如实失败并带原因码（不静默换 Key），默认模型不可用时按基线政策回退但标记降级并给出原因与实际使用的目标。主对话 / 通用对话、子任务、看图、记忆整理、知识提炼、实体提炼六条路径都已接到解析结果（派生任务开始时冻结三把 adapter，已开始的调用保留原配置归属）。**研究没有独立调用路径**，只有历史标签与 policy 回退，已如实标注「未接通」，不提供看起来生效的选择器。
- **联网搜索**：模型凭据与搜索凭据分开管理，博查 Key 不进模型列表或用途选择器。免密钥通道、博查、自建 SearXNG、必应/百度等备用通道与回退顺序全部保留；**免密钥通道不是总开关**，关闭它只移除免密钥那几条，不清除也不关闭其它配置，不改回退顺序。博查 Key 留空保存不等于清除，清除是显式操作。新增 `GET /api/settings/search/status`（各通道 configured / check_state / checked_at / 原因码，不含密钥）与 `POST /api/settings/search/check`（真实一次极小请求，区分断网 / 超时 / 限流 / 凭据无效），「已配置」与「检查通过」分开显示。另修正一处基线缺陷：搜索的默认返回条数与正文字符预算此前只存不读，现在工具每次调用真的读设置。
- **验证**：设置页有「当前生效参数」只读区，显示已保存且真实生效的值（含默认模型与各用途实际目标），不把草稿当生效值。
- **未接通 / 边界**：研究无独立调用路径；写代码与主对话同一路径、无独立调用；视频 / 语音按设计沿用现有处理方式（显式指定才生效）；搜索连接检查结论是进程内状态，重启后回到「未检查」；所有验证均为 fake/mock，**未做真实联网与真实 Key 联调**。
- **不改的东西**：首次引导的步骤与完成条件、三种权限模式与授权审批规则、后台整理算法与触发规则、软件更新与重启决定方式、许可证与第三方声明的离线内容来源。

<a id="ev-p97"></a>

### P97 — 设置页视觉修复：去灰底 / 去药丸描边 / 删多余解释 + 对话页话题卡间距（2026-10-28）
