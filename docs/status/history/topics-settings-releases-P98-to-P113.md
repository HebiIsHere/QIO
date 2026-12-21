<!--
历史归档 A17 — topics-settings-releases-P98-to-P113.md
本文件是历史开发记录，不是现行状态或指令。原文迁自基线 docs/status.md 第 6291–6556 行（LF 规范化）。
只新增本说明与显式 HTML 锚点；原始正文未改写、未重排、未删减。旧命令/旧分工/旧约束/旧状态只适用对应时期。
A01 唯一例外：原文以 docs/ 为基准的 performance/... 相对链接（9 个原始行、18 个链接、14 个不同目标），迁移后前缀改为 ../../performance/... 以恢复原目标；逐条记录见 README 链接修正表。
-->
> **历史资料，不是现行状态或指令。** 本文件是历史开发记录，原文迁自基线 `docs/status.md` 的连续行范围；旧命令、旧分工、旧约束、旧状态只适用对应时期，不代表当前实现、当前待办或现行规则。现行状态见 [当前实现](../features.md)、[当前限制](../limitations.md) 与 [历史索引](README.md)。

- **Status：** completed（实现、定向验证与完整 CI 通过：run `40664735538` → success，10/10 job 绿；首次运行时 Windows 后端 job 因附件上传 I/O 压测的既有不稳定项红过一次，已单独重跑通过。范围仅视觉与文案，未改接口、保存、草稿、权限、搜索定位、首次引导与模型调用）
- **基线**：`feat/mp-20261027-settings-integration` @ `af77d2e74d94eb05b5227d69376f57810086d84f`；修复分支 `fix/settings-visual-20261028`（独立 worktree）。
- **表面**：设置内容区改为**一层**承载面（轻玻璃 + 1px 中性边界 + `--shadow-1` + 14px 圆角），不再为每组/每行/每个状态套卡片。新增 `frontend/src/styles/settings-surface.css` 承载全部共享原语的设置页作用域覆盖（`.qio-settings` 前缀；不用 `!important`；不改 `--bg-inset` 等令牌、不改 base.css 默认样式，其它页面不受影响）。
- **去灰底**：分类导航返回键、分段轨道、下拉、数字步进、输入、次级按钮、筛选、高级选项、未保存条、搜索通道、许可折叠组、搜索面板状态与命中项、更新卡与权限卡片的灰底/盒面全部去掉；改成「标题 + 留白 + 对齐 + 中性细线」。实测（五分类 × 净白/暗紫晶）：`--bg-inset` 填充 **0 处**。
- **去描边**：分段选中态不再有灰轨道、闭合外框与 `inset 0 -2px` 底边内阴影；导航选中态去掉玫红左竖条与顶部底线；权限选项去掉灰卡片与玫红选中边框；提示信息去掉左竖条。选中统一为**品牌色文字 + 4px 圆点**。实测强调色边框/内阴影/单侧竖条 **0 处**。
- **开关**：保留可见拨动结构（1px 线性轨道 + 14px 滑块，开=滑块右移 + 品牌色 + 柔光），命中区仍是 38×22；不用纯文字勾选，不加外框。
- **浮层**：下拉菜单、候选面板、确认层为轻玻璃 + 一层浅中性边界 + 层级阴影；菜单宽度随触发框（触发框设最小宽度保证选项单行，不横向溢出）。
- **焦点与状态**：`focus-visible` 保留（实测 2px `--focus-ring`，Tab 可达）；错误/警告/危险语义色不变。
- **删除多余解释**：按「解释为什么/怎么实现/与控件重复/同句重复」的规则删除设置页说明文字；**保留**安全与危险提示、错误与失败原因、限额/范围/单位/默认值语义、状态词、许可与第三方/BYOK 合规说明。模型用途列表里同一句重复 8 次的状态说明改为列表顶部说一次（行内不再重复）。搜索索引里的 description 保留（它是搜索结果元数据，不是页面正文）。
- **对话页**：话题详情卡的纵向节奏统一为一套固定值（标题→描述 4 / 描述→元信息 10 / 元信息→分隔线 12 / 分隔线上下对称 12 / 分隔线→小标签 12 / 小标签→段落 4），段落行高与正文一致（`--lh-base`）；480 与 320 宽无横向溢出。
- **验证**：`npx vue-tsc --noEmit`、设置页/模型面板/对话页定向 vitest、整页计算样式审计（五分类 × 双主题：灰底 0、强调色描边 0、单侧竖条 0）、1440/480 截图与键盘焦点截图见交付说明。

<a id="ev-p98"></a>

### P98 — 实体提炼证据目录修复（2026-11-09）

- **Status：** completed（实现 + 定向回归；未合入 main、未打包、未发布、未改版本号）
- **问题（复现）**：实体提炼派生任务失败，任务栏显示「实体卡输出：字段 entities 无法安全恢复（4 项全部无效：evidence_ids 不在输入证据目录里：msg_…）」。模型引用的正是片段内真实存在的消息 id，仍被逐条判为「不在输入证据目录里」；列表非空但一条都没保住，按可修正层语义整批判失败并进入自动重试。
- **根因**：`MemoryLifecycle.run_entities_task` 调 `extract_entity_cards_outcome` 时没有传 `evidence_catalog`；抽取侧把缺省值当成空目录，既写进提示词的 `evidence_catalog: []`，也用于逐条证据校验 —— 任何真实 evidence_ids 都会被拒。知识提炼路径在同一文件里先构造 `_evidence_catalog(fragment)` 再传入，实体路径漏了这一步；v0.3.0 发布提交同形。
- **修法**：实体任务复用 `_evidence_catalog(fragment)`（片段 / 片段消息 / 摘要索引 / 既有实体 / 已有知识）作为输入证据目录，同时传给抽取与提交前校验；知识提炼路径不变。
- **验证**：新增 `backend/tests/test_derived_entities_evidence.py`：修前复现同一条失败原因（任务 failed、无实体卡），修后任务 completed、实体卡落库、模型输入证据目录包含片段消息 id。受影响域定向回归（实体 / 知识 / 证据 / 派生任务 / 记忆生命周期 / 用途分配）全部通过。后端全量 pytest 已启动，但本机按既往记录约 1%/分钟推进，启动阶段全部通过后仍未在合理时间完成即中止；该环境限制不是本轮引入。
- **边界**：只修自动实体提炼的证据目录接线；真实厂商模型链路未验证（测试用假适配器）。已安装的 v0.3.0 安装包仍是旧代码，需要重新打包 / 替换后端后才会生效（或使用本分支构建）。

<a id="ev-p99"></a>

### P99 — 输入区入口按钮在消息区与输入胶囊之间垂直居中（2026-11-09）

- **Status：** completed（实现 + 定向验证 + 真实浏览器几何/截图核对；未合入 main、未打包、未发布、未改版本号）
- **问题（用户反馈）**：对话页输入区上方「继续 / 回到最新」两个圆形入口按钮贴在消息区底边上（上间距 0、下间距 18px），看起来像挂在消息区而不是停在消息区与输入胶囊之间；用户要求它们位于输入框与上方界限的中间。
- **修法**：`frontend/src/components/conversation/ComposerEntries.vue` 的 `.entry-row` 上下内边距改为对称 9px；`frontend/src/components/conversation/ComposerDock.vue` 去掉 `.composer-entries:has(.entry-row)` 的 8px 底部外边距（此前组件根与外壳各带一份，共 16px）。入口行总高保持 52px，输入胶囊位置与消息区边界不动；34px 按钮上下各 9px（(52−34)/2）。
- **验证**：真实浏览器（headless Chrome + CDP 取真实 rect）在 379×760 与 1440×900 两个窗口实测：按钮顶部 = 消息区底边 + 9、底部 = 输入胶囊顶边 − 9；截图核对无重叠/挤压；`npx vue-tsc --noEmit` 通过；对话页定向 vitest 通过；前端全量 vitest 记录见提交说明（含与本改动无关的既有路由用例超时，已单独复跑确认）。
- **边界**：只改入口按钮行的上下留白；无事项时入口行仍完全收起（不占位）。展开事项面板时按钮与面板的间距同步多 9px。

<a id="ev-p100"></a>

### P100 — 0.3.0 UI 与状态一致性修复（2026-11-09）

- **Status：** completed（17 项确认问题实现修复 + 定向回归 + 部分真实浏览器核对；未合入 main、未打包、未发布、未改版本号）
- **基线**：`fix/conv-page-030-20261109` @ `64105946`（P99 入口居中提交）；本轮在该分支继续开发，未回退既有改动。
- **逐项结果**：

| # | 问题 | 结果 | 验收依据（定向检查） |
| --- | --- | --- | --- |
| 1 | 不同命令被当作同一项工作的重试 | 已修复 | 操作身份 = 同一轮 + 同一工具 + 同一操作对象（cmd+cwd / query / url，参数精确匹配）；仅同一操作链后续 success/failed 才收起旧失败，不同命令/查询/cwd/轮次互不覆盖；身份不可追踪按独立记录；低价值过滤与执行记录保留。`backend/tests/test_conv030_task_feed_ownership.py` |
| 2 | 用户滚动后旧阅读恢复流程未停止 | 已修复 | 恢复任务票据：用户接管/切话题/卸载/新恢复使旧任务整次失效；每次异步等待后与写位置前核对票据+话题归属；延迟历史返回不补页、不跳转、不弹提示。`frontend/src/components/__tests__/MessageStream.readingRestore.test.ts` |
| 3 | 独立知识提交结果互相覆盖 | 已修复（含读取兼容边界） | 每项提交按程序身份（fingerprint / knowledge_id）保留；无身份不合并、不默认重试；A 失败 + B 等待审批同时可见；同一身份重试成功更新该项；后端事实台账与前端状态行同口径。`backend/tests/test_knowledge_proposal_identity.py`、`frontend/src/components/__tests__/turnProcessKnowledgeSubmissions.test.ts` |
| 4 | 已知晓历史失败仍计入“需要处理” | 已修复 | counts 与请求 view 同口径：current 不计已确认历史失败，history 如实统计；前端以服务端 counts 为权威。实测快照数据 current failed=0 / history failed=1。 |
| 5 | 无结束时间的终态整理任务确认后仍在当前 | 已修复 | 终态 + 已知晓直接进历史，不依赖 finishedAt、不伪造时间；自动重试/排队/等待决策保持当前；缺失结束时间如实显示“结束时间未记录”。 |
| 6 | 下拉框内 Esc 连外层 Key 表单一起关 | 已修复 | 新增共用 `frontend/src/composables/useEscapeLayer.ts` 层级栈；QModal/QCombo/QSelect 接入，一次 Esc 只交最内层，QModal 在 busy/不可关闭时消费而不关闭。 |
| 7 | Key 保存中仍能关闭外层弹窗 | 已修复 | KeyForm busy 通过事件传给 KeyAccessSection → QModal；关闭图标/遮罩/Esc 在保存期间统一无效；失败保留内容、可读错误、不泄露 Key；成功后关闭。 |
| 8 | 执行记录切换后短暂显示旧结果 | 已修复 | 切换/关闭先清空详情与结果并作废代次；响应按“代次 + 当前 intent_id + open”校验，迟到结果丢弃；读取失败不伪装空结果。 |
| 9 | PDF 搜索失败显示成“无匹配” | 已修复 | 搜索状态机 idle/searching/ready/error；文字读取失败显示“搜索未完成”+重试；只接受当前查询词的事件，切换文件/版本清旧命中。 |
| 10 | 方向键一次跳两项、回车后重新展开 | 已修复 | QCombo keydown 只在根节点处理一次；一次方向键移动一项；回车只选择一次并保持关闭。 |
| 11 | 中文输入法确认候选字误选下拉项 | 已修复（真实候选窗未验证） | composition 阶段与 isComposing/keyCode 229 保护，回车/导航不提交；组合结束后恢复正常。自动化用 composition 事件与 Chromium CDP IME 模拟；真实 OS 中文输入法候选窗未执行，列为未验证边界。 |
| 12 | 无结果时 Tab 不收起空列表 | 已修复 | Tab/Shift+Tab 先于空结果与 blocked 处理，正常移动焦点并收起菜单；有结果/无结果/清空查询三态一致。 |
| 13 | QSelect 进入 busy/disabled 后仍能改值 | 已修复 | 状态变 blocked 立即收菜单清高亮；鼠标/键盘/迟到事件提交入口自校验；恢复后正常选择。 |
| 14 | 关前方弹窗同时退出后方全窗口预览 | 已修复 | PreviewPanel 改走共用 Esc 层级栈；未迁移的旧阻挡弹层用 `[role=dialog][aria-modal=true]` 让位；真实 QModal 集成用例覆盖层序。 |
| 15 | 预览切换文件后键盘焦点停在旧标签 | 已修复 | roving tabindex + 切换后真实焦点移到新标签并滚动可见；首尾/Home/End；Tab 不劫持；回车不回落。 |
| 16 | 执行记录打开后键盘仍在后面页面 | 已修复 | 按阻挡弹层补齐：打开焦点入层、Tab 层内循环、Esc 层级关闭、背景键鼠拦截、关闭回原入口；登记 modalArbiter，被高层盖住时让位。 |
| 17 | 未开放画笔/橡皮仍以可执行工具呈现 | 已修复 | 入口改 disabled +“未开放”徽标/可访问名，点击不再执行/不再 emit；其余工具与可用标注不动。 |

- **保留的既有布局**：入口按钮垂直居中布局未被退回——真实浏览器（headless Chrome + CDP 取真实 rect）在 379×760 与 1440×900 实测：34px 按钮顶部 = 消息区底边 + 9、底部 = 输入胶囊顶边 − 9，入口行高 52px，输入胶囊位置不变；多入口/窄窗/面板展开未出现重叠或推移。未为纯间距新增 CSS 字符串断言。
- **检查结果**：`npx vue-tsc --noEmit` 通过；后端定向 pytest（task feed / 派生事实 / 知识提交 / 工具事件 / 循环）与前端定向 vitest（消息流恢复、任务栏、知识提交、弹窗与下拉、Key 表单、预览与执行记录、棋盘工具栏）均通过。全量后端 pytest 按预算触发一次（本机约 1%/分钟，未等待完成，无全量结论）；全量前端 vitest 执行一次：路由别名 2 项在高负载下 5s 超时、单独复跑通过，其余通过；完整 CI 由本轮推送触发一次（不等待结果）。
- **真实窗口检查边界**：本机只有 headless Chromium 可用（无 Tauri 壳、无 Rust 工具链），三项“真实窗口”现象（下拉框贴窗底、悬浮对话区上的执行记录、长列表键盘高亮可见性）本轮**未验证**，不以组件测试或源码推断冒充；桌面圆角（正常/最大化/还原、浅/深色、额外边缘）**未验证**（无法编译/启动桌面壳），本轮未改窗口结构，圆角设置仍不得当作外观一致的证据。
- **其他边界**：历史 tool_records 未持久化知识提交身份，重新打开历史时不做“同一知识重试”归并（失败保持可见，不伪造已解决）；旧全局 Esc 监听组件（恢复区/任务抽屉/确认层等）未全部迁入层级栈，当前用让位守卫避免双触发；执行记录登记 modalArbiter 后会按中央弹窗契约短暂推迟审批自动弹出；真实模型链路与真实 OS 输入法未验证。




<a id="ev-p101"></a>

### P101 — 话题判断与申请流程重构 + 全量后端测试提速（2026-11-10）

- **Status：** partial
- 目标：消除重复话题决策入口（相似度只作证据、主模型唯一判断）；把 switch_topic/create_topic 变成「先申请、确认后执行原工具并把本轮归属/上下文提前到正式回答之前」；在不降低覆盖、不隐藏慢测试的前提下缩短完整后端测试实际耗时并减少证明重复成本。
- 已实现：统一判断证据模块与集中提示词；旧可执行切换建议与旧确认入口退役；工具执行前申请/确认恢复/上下文重装配；统一弹窗内话题申请（可编辑新名称、两动作、收起保留、执行中防重、结构化错误）；等待状态、发送限制与草稿跟随；模板数据库 + 受控并行 + serial 串行分组 + 唯一全量入口；CI 消除同一 job 内的重复执行并保留分阶段诊断证据。
- 验证（同日第二轮回填）：定向回归（后端话题/申请/审批/编排相关套件与前端审批/会话套件）通过；真实前后端窄窗交互检查见开发记录。**上一轮唯一完整本地批次实际有 2 条失败**（`test_r9g_acceptance_e2e.py::test_duplicate_decide_does_not_execute_twice`、`test_rm_c_r05_derived_claims.py::test_claim_mirrors_record_owners_and_clears_it`），**唯一 CI run 42760316832 失败**（windows backend 的附件上传 500 与分区脚本编码、frontend 的时间时区断言）；根因定位与修复见 P102。
- 未验证边界：真实模型自然语言判断准确率、Windows runner 行为、完整全量耗时对比。
- 证据：`docs/topic-application-20261110.md`、`docs/topic-application-contract-20261110.md`、`docs/test-duplication-audit-20261110.md`、`_lead-logs/test-perf-baseline-20261110.md`。

<a id="ev-p102"></a>

### P102 — 话题重构审查五项 P1 修复（2026-11-10 同日第二轮）

- **Status：** partial
- 目标：修复话题重构审查中的五项 P1 —— 程序授权识别与轮前直切、正式回答发布边界、上下文准备失败回落、申请起点版本、改名/查重/重试的操作身份；保留上一轮的测试提速与前端交互，不重开全量优化、不接入新的授权判断模型。
- 已实现：
  - P1-01：删除 `detect_explicit_navigation` / `detect_explicit_topic_creation` 与 `begin()` 轮前 `enter_topic` / `explicit_*` 生产依赖；语义判断唯一在主循环模型（原 `switch_topic` / `create_topic` 的 `intent` 参数）；提示词规则单源集中维护并覆盖否定/引用/解释/条件/改口/指代反例；手动 UI 导航入口不变。
  - P1-02：`TopicPhase` 阶段门（decision_open / awaiting_confirmation / executing / context_preparing / answerable / recoverable_failure）；非 answerable 阶段零正式正文（不发明细、不 one-shot、不写正式消息），事件顺序先 `TOPIC_PHASE(answerable)` 再正式正文；answerable 后迟到导航请求不执行且可观察；删除全部「先发布再改判」路径。
  - P1-03：`TopicStages` 分步事实；上下文装配异常/超时/空 → `recoverable_failure`、不清空待重建记录、不用旧上下文回答；`POST /api/recovery/records/{id}/retry-answer` 只重做未完成步骤（不重跑话题工具、不新增用户消息、已成功幂等返回）；回答失败单独恢复；恢复前按导航版本复核、不覆盖用户后来的选择。
  - P1-04：追加迁移引入单行表 `navigation_version`（只存单调版本，不存位置/授权）；申请 payload 保存 operation/轮次/用户消息/来源话题与片段/导航版本快照；确认前复核 + 写入前 `compare_and_advance` 条件更新（不一致整体回滚）；例行补锚点与轮末落位不推进版本；失效 ≠ 拒绝。
  - P1-05：稳定 `operation_id` + 带版本参数；查重冲突状态独立；同 operation+同参数版本的合法重试可再次进入既有冲突确认流程；双击/重复确认/回调/超时/刷新幂等；操作 ID 稳定不延长有效期。
  - 前端：话题申请的阶段/失效/恢复重试/改名与冲突呈现，复用既有中央弹窗与事件体系；等待期草稿与发送限制、确认后草稿跟随、拒绝留原话题、目标已有草稿保留不变。
  - 已知失败处理：`AppContext.aclose()` 解绑派生任务实例身份（生产生命周期修复）、r9g 用例读线程纪律、Windows 分区脚本 cp1252 输出、前端时间断言按本地时区构造；附件上传 Windows 500 增加真实响应正文与服务端脱敏诊断（历史 CI 归档日志无正文，不声称已 100% 定位）。
- 验证：五项定向回归（实现者 + 独立验证者）通过；前端定向交互测试 + `vue-tsc`；真实后端 + Vite + 本地假厂商的五状态界面检查（等待/收起恢复/重建失败/申请失效/改名后冲突）。
  **完整验收尝试与修复（如实记录）**：首次冻结提交 `b8438167` 的本地完整批次与 CI run 42793348539 暴露 11 项后端失败
  （CI 三个 backend job 同款失败，frontend / docs / rust / frozen worker / install e2e 通过），已分类修复：
  ① 集成约定/清单 2 项（工具参数 schema 只留类型与枚举、说明单源到 `prompts.py`；新增 `services/topic_recovery.py` 模型调用入口登记）；
  ② P1-02 阶段门导致的既有测试真实行为变化 8 项（按新语义更新装置与展示断言：工具轮过程说明改为缓冲后一次性进过程区并带 `stage_id/call_ids`；
    取消/队列/唯一性/归属断言强度不变）；
  ③ `test_streaming_contract_verify` 的 delta 合并断言在同机空闲重复 3 次为 2 通过 1 失败，判定为既有机器调度抖动，不改断言。
  本地批次中的前端 4 项失败（路由别名 3 + PDF 搜索 1）在同机空闲复跑全部通过，判定为并行负载抖动（同一提交的 CI frontend job 成功）。
  修复提交后重新冻结并重跑完整批次与唯一 CI workflow run（运行中，结果以交付报告为准）。
- 未验证边界：真实模型自然语言判断准确率（fake/mock 只证明接线）、Windows runner 复验、有桥轮首个回答调用整段缓冲后一次性交付的时延取舍。
- 证据：`docs/topic-application-20261110.md` §7、`docs/topic-application-p1r-contract-20261110.md`、`docs/architecture.md` §21、`_lead-logs/p1r-20261110/`、`_lead-logs/p1r-ui/`、`_lead-logs/p1r-verify/report.md`。

<a id="ev-p103"></a>

### P103 — 话题重构审查十四项修复（2026-11-10 同日第三轮）

- **Status：** partial
- 目标：在保留上一轮五项 P1 修复与测试提速成果的基线上，修复持续审查保留的四项问题与 N01—N10（统一编号 F01—F14）：普通工具提前关闭话题决策、主动要求被误当执行成功、恢复并发重复答案/入口随轮次消失、位置快照过晚、归属失败仍用旧上下文回答、查重归一化污染批准身份、重复接续误推进导航版本、拒绝证据容量分段丢失、冲突拒绝未进统一终态、候选前五限制空话题不可达、草稿通配跟随被无关事件消费、封存后恢复答案无法保存、组合接续入口自我版本冲突。不新增程序意图识别、不新增授权分类器/第二模型层、不为每轮固定增加判题 LLM 请求；不重开全面测试框架重构。
- 已实现（按 F 编号）：
  - F01：`core/loop.py` 阶段门收口改为「普通工具调用/过程说明保持 decision_open，准备发布正式答案时才检查发布前提（无未完成话题操作、无未消费待重建、navigation_applied/turn_ownership/context_ready 齐备）→ ANSWERABLE」；含话题工具调用的缓冲正文整段丢弃；answerable 后迟到导航不执行且可观察。
  - F02/F07/F10：`services/topic_operation.py` 增加决定层 `decided=none/pending/approved/refused/stale` 与执行层 `attempt=none/executing/retryable_failure/conflict_pending/succeeded/terminal_failure`（`status` 为只读投影）；执行参数（create 仅外层 strip 的真实名称）决定 param_version 与批准身份，宽松归一化只作查重/相似证据；同操作同精确参数版本在冲突待确认/可重试失败后可再次进入原工具与既有冲突确认；查重冲突拒绝进入 `refused + conflict_declined` 统一终态并回到原话题回答。
  - F03/F04/F13：恢复记录持久化到 `topic_recovery_records`（追加迁移 79 + 补偿 80；`migrate.REQUIRED_OBJECTS` 覆盖表/列/索引），原子领取+租约（模型调用期间不持写事务）、并发请求共享结果或明确处理中、`answer_key=sha256(turn:user_message)` 唯一逻辑答案、答案写入与 answered 状态同事务、生成成功保存失败暂存正文只补存；封存后迟到答案写入原片段归属的 messages 行（`answer_key` 唯一 + `late_answer_of_message_id`），不重开片段、不写当前片段；前端待恢复事项来自持久查询/详情/重试入口，TURN_END/关闭/断连/刷新/重启不丢，成功后关闭记录并移除旧失败提示。
  - F05/F06：`core/turn.py` 增加决策快照字段（原问题/来源话题与片段/待接续选择/导航版本），`turn_orchestrator` 在建立判断上下文时写入、同轮自己成功导航后因果更新，操作继承快照而不是工具返回时补当前版本；工具/导航成功但归属迁移失败或话题后置异常 → `failed_stage=ownership` + 可恢复失败 + 持久恢复记录 + ERROR(`topic_ownership_failed`) + 零正式答案，恢复先修归属再装配上下文再回答。
  - F08/F14：`register_continuation` 在同一事务内得出新建/替换/幂等复用事实，只有真实选择改变才推进导航版本；删除无生产调用的 `continue_from_history`，登记+落实两阶段成为唯一路径。
  - F09：拒绝证据沿用 `same_stage/source_fragment_id` 来源链（有界 64、防环、去重），容量分段继承范围，跨轮作为证据交给主模型判断。
  - F11：新增只读工具 `lookup_topic`（CORE_TOOLS 始终可见）：按名称/ID 解析真实话题，同名全列不挑选、不存在不编 ID 不自动新建、空话题/已结束话题如实标注、零导航副作用；`prompts.py` 单源说明；查询后仍可调用 `switch_topic`（F01）。
  - F12：ANCHOR 事件新增 `origin=manual|topic_operation / operation_id / param_version / turn_id / nav_version / seq`；删除 `targetTopicId=null` 通配跟随，草稿跟随绑定本次操作与草稿版本，只消费权威成功结果一次，兼容旧/重复/乱序事件与失效收口，目标已有草稿沿用既有保护。
- 验证（冻结前状态）：各角色定向检查通过（A 144、B 103、C 271 合并批、D 前端新增/既有全绿且 `vue-tsc` exit 0、E 41+65+123、Lead ANCHOR/路由回归通过）；F 独立回归 23 后端 + 14 前端全绿，同一批用例在基线快照上 20 failed/2 passed（旧问题可复现 → 修复有行为证据）；交叉评审推动修复 F07/F10 keep 标志、F08 路由双推进、F05 与 P1-02 口径、F12 改名后 confirmation 四类真实接缝。最终受测 SHA、本地唯一完整批次与唯一完整 CI run 在最终交付报告中如实列出（**未完成前不声称全量通过**）。首次冻结 SHA `1abe82d7` 的唯一本地完整批次：后端 1 项因 F01 语义更新的旧断言失败（已在本轮修复提交更新并定向复跑）、前端 2 项历史负载抖动（单独复跑通过），其余步骤 exit 0；唯一 CI run 42825357813 在该 SHA 上运行。
- 未验证边界：真实模型自然语言语义判断准确率（fake/mock 只证明接线与分支衔接）；外部模型调用不保证 exactly-once（崩溃在模型调用与正文暂存之间时可能再次调用模型）；Windows runner 复验；界面核对以实际页面为准。
- 证据：`docs/topic-review-20261110-contract.md`、`docs/topic-review-20261110.md`、`docs/architecture.md` §21。

<a id="ev-p104"></a>

### P104 — 话题系统复核补修 R1—R4（2026-11-11 第四轮）

- **Status：** partial
- 目标：在保留此前十四项（F01—F14）与五项 P1 成果的基线上，补齐复核发现的四项补修：R1 位置快照必须早于异步上下文装配；R2 旧位置事件必须整条拒绝、位置事实与草稿跟随分离；R3 历史旧请求不能绕过服务层失效结果；R4 逻辑答案执行权、租约续期与写入权收口。不重做话题系统、不新增关键词/正则授权识别或第二模型层、不合并 main/不打标签/不发布，产品决定全部保留。
- 已实现：
  - R1：`turn_orchestrator` 在 `begin()` 后、`build_context` 前一次性冻结位置依据（原问题/来源话题与片段/待接续选择及版本/导航版本），装配后 `_verify_decision_basis` 只读复核并写 fresh/superseded/unknown（不把新版本回填旧绑定）；superseded 后操作由写入前 CAS 判 stale、suggestion 不弹旧依据申请；用户浏览/改选不取消原问题，回答仍按原绑定归属完成；同轮工具导航只经 `note_decision_navigation` 权威结果因果更新；采用新依据必须显式重建（新一轮）。顺带修复 `advance_anchor` 既有 trace 调用 TypeError。
  - R2：ANCHOR 事件增加 `instance_id`、`/api/runtime/state` 增加同源 `anchor` 快照；前端 session 新增 `_positionFacts`/`_invalidTopicOperationIds` 与 `acceptTopicPositionEvent`/`applyAuthoritativePositionSnapshot`；ANCHOR 先判接受（操作/轮次关联拒绝 + nav_version 主序 + instance/seq 兜底；同版本只允许合法细化）再统一更新位置/待接续/草稿，rejected 三者都不动；位置接受不依赖草稿跟随对象。实施期按交叉评审收窄：`recoverable_failure` 不登记为失效操作（其迟到事件交给版本顺序规则）。
  - R3：`register_and_position_continuation` 在同一 SQLite 事务内完成登记/有效性/Anchor 落位/版本推进；路由消费结果并区分幂等复用（200 replay 零写入零版本零 ANCHOR）、失效旧请求（409 `continuation_request_inactive`）、真实新选择（200 changed、一次版本推进、一次 ANCHOR）、同 request_id 参数冲突（409 `continuation_request_conflict`）；两阶段接续与点击不建片段保持不变。
  - R4：追加迁移 81（`topic_answer_runs` + 记录执行权列）+ 补偿 82 + `REQUIRED_OBJECTS`；按 `answer_key` 协调执行权、心跳续租、generation/owner CAS、接管复用 `InstanceRegistry.owner_alive`（True/None 不接管、False 可接管）；保存事务内再校验执行权并原子收口所有同 answer_key 记录；旧执行者迟到写入零写入返回 `recovery_execution_superseded`；保留唯一答案、只补存、并行、封存后归属、恢复不覆盖导航；不声称外部模型 exactly-once。
- 验证：实现者定向（R1 先红 7 failed→绿、契约 6 文件 70 项；R2 模拟基线 10/13 失败→13/13、必跑 5 文件 66 项；R3 先红 7 failed→9 项、既有目标套件 100 项；R4 先红 2 failed→12 项、既有恢复 93 项、迁移对象 76 项）；E 真实集成（后端 10 项、前端 7 项）+ 受影响子集全绿；F 独立复现（后端 22 项/前端 12 项，基线副本红→主工作树绿）与交叉评审；Lead 最终定向批（后端 18 文件 196 项、前端 14 文件 173 项、全仓 `npx vue-tsc --noEmit`）exit 0。本轮**未运行全量 pytest / 全量 vitest / 生产构建**，不声称全量通过。
- CI：受测代码提交 `183039587de65e368f126d67ced7e94313251008`（父 `44d92fb3`）。按本轮纪律不默认启动完整矩阵；交付提交以 `[skip ci]` 推送（未自动触发完整 CI）后，仅用 dispatch-only 的 `targeted-verify.yml` 按完整 SHA 定向验证：docs/workflow contract run 42860553215 = success、frontend（typecheck + 5 文件定向 specs + build）run 42860575284 = success、backend py311（9 个筛选文件，本地 collect 83 项）run 42861051910 = success；链接 https://github.com/HebiIsHere/QIO/actions/runs/42860553215 、https://github.com/HebiIsHere/QIO/actions/runs/42860575284 、https://github.com/HebiIsHere/QIO/actions/runs/42861051910 。首次 backend 派发 42860563987 因同 ref 并发排队冲突被取消（非测试失败，已按同一 SHA 重新派发成功）；不把取消记作通过。完整矩阵、windows runner、安装包 E2E 未覆盖；`44d92fb3` 本身无 CI run，旧 run `42825357813` 属于 `1abe82d7`，不记作本轮验证。
- 未验证边界：真实模型自然语言语义判断准确率（fake/scripted 只证明接线与分支衔接）；外部模型调用不保证 exactly-once（崩溃在模型返回与持久化之间仍可能再次调用）；R2 重连/实例变化以事件与快照字段模拟（未起真实 SSE/uvicorn 端到端）；R3 覆盖真实 HTTP 顺序重放、未做真实并发 HTTP 重放；R4 以单进程多任务 + InstanceRegistry 模拟实例失效；R4 旧版本残留 record.claim_owner 无 run 行按「无执行/可接管」处理（单一进程升级假设）；前端为 store/事件层验证，未做浏览器 E2E。
- 证据：`docs/topic-review-r1r4-contract-20261111.md`、`docs/topic-review-r1r4-20261111.md`、`docs/architecture.md` §21；原始日志/截图目录 `D:\qio-dev\r15-evidence\`。

<a id="ev-p105"></a>

### P105 — 话题系统结构整理：统一位置状态、导航命令身份与逻辑答案生命周期（2026-11-11 第五轮）

- **Status：** partial
- 目标：在保留此前 F01—F14、P1-01…05、R1—R4 全部成果的基线上，对三个核心做一次范围明确的结构整理，解决连续补修仍反复出现的边界遗漏：后端完整位置状态与统一变更入口；所有导航请求的身份、幂等与失效；同一逻辑答案的执行权、共享暂存与最终保存。必要的前端消费、存储迁移、测试与文档属于本轮；不扩展记忆算法、模型选择、页面重设计或全面测试框架重构，不合并 main、不打标签、不发布，产品决定全部保留。
- 已实现：
  - 完整位置状态：新增 `backend/src/agent/services/position_state.py`（完整状态唯一读取与统一变更入口）与 `backend/src/agent/storage/migration_r16_position_state.py`（迁移 83）+ 补偿 84；`position_state` 单行表只存版本/数据库身份/因果事实，位置本身仍读既有权威存储，不建第二份 Anchor/pending 权威。wire 形状在 ANCHOR 事件、`/api/runtime/state` anchor、导航 HTTP 响应三处同源。
  - 两类版本：nav_version 只由真实导航决定推进（重放/渲染/草稿/弹窗/取消接续/自动分段/内部落位不推进）；position_version 在任何真实位置状态变化时推进（含自动容量分段、内部落位、接续状态），持久化且跨重启可比较；数据库换库只允许启动期权威重建切换身份。
  - 统一变更入口：`PositionStateService.apply()` 单事务完成身份/参数摘要校验、CAS/前提、Anchor、pending、两类版本、命令结果；`TopicNavigationService` 全部写入口与 `turn_orchestrator` 的轮首接续/补锚点、轮末落位、边界分段、容量分段收口；删除无生产调用的旧待确认切换入口（`request_switch/confirm_switch/reject_switch`），`/api/topic-switch/*` 保留 410 占位；低层 Anchor/pending/fragments 辅助保留但业务不得绕过。
  - 导航命令身份：持久 `navigation_commands`（`command_id == identity_key`；request/operation/internal 三类）；手动导航必填 request_id+base_nav_version，工具复用 operation_id+param_version，内部动作确定性 scope+expected_position_version；同身份同参重放零写入，同身份异参 409 `navigation_command_conflict` 零副作用，依据过期 409 `navigation_command_stale`，失效旧选择 409 `continuation_request_inactive`；request/operation 身份行不清理，跨重启重放返回既有结局。
  - 前端：`session.acceptPositionState` 成为 ANCHOR、runtime 快照与导航响应（含 APPROVAL_RESULT position）唯一接受入口；整份新旧判断（旧拒绝/同版本幂等/内容冲突不合并+single-flight 权威恢复/新整份采用/身份变化规则）；草稿跟随独立幂等消费身份，重连快照先到不清等待草稿、不覆盖等待期新编辑、重复/旧/被替代结果不搬、目标草稿保护、不自动发送；`manualNavigation` 单飞串行。
  - 逻辑答案：`topic_answer_runs` 追加 phase 与共享暂存列；暂存正文唯一权威按 answer_key 共享（任意同 key 恢复记录命中即只补存不生成，旧记录列只读兜底转写）；保存事务校验执行权 → 唯一答案 → 全部同 key 记录 answered → phase=answered 清暂存；旧执行者迟到暂存/保存/成功/失败/释放全部被拒零写入；恢复只读导航、不改 pending、不抢新轮次。
- 验证：A/B/C/D 六条隔离分支由 Lead 集成；E 独立参考模型（固定种子 20261111/20261112/20261113，每步断言规则）+真实 FastAPI/临时 SQLite+双独立连接竞争+有界真实进程退出/接管+fake 模型真实事件流；C/E/F 前端 store 与事件消费；F 独立复现（只读基线副本红→集成绿）与实现评审（发现并修复 select_history nav 推进漏洞、identity 前缀校验）。Lead 集成后定向批与仓库检查（文档一致性、第三方声明、发布闸门自检、workflow 契约）在最终受测 SHA 前复核；具体命令、通过数与证据路径见 `docs/topic-unify-20261111.md` 与本地台账 `D:\qio-dev\r16-evidence\`。
- 全量与 CI：按本轮硬约束只允许一次完整本地批次与一次完整 CI workflow run；两者将在冻结受测 SHA 上启动并只核验启动事实，不等待完成（本地批次在固定 SHA 的独立工作目录后台执行并保留命令/日志/JUnit/退出码位置；CI run 身份、链接、事件与当前状态见最终交付记录）。**不把「测试暂未发现更多问题」写成「永远不会再出问题」。**
- 未验证边界：真实模型中文语义准确率（fake/scripted 只证明接线）；浏览器端到端实际界面核对（本轮能力内如实记录，不做无法完成的宣称）；外部模型调用不保证严格 exactly-once（崩溃在模型返回与结果持久化之间仍可能再次调用，保证的是同一逻辑答案唯一持久化、共享暂存只补存与执行权收口）；Windows runner、安装包 E2E 与真实厂商链路不在本轮。
- 证据：`docs/topic-unify-20261111-contract.md`、`docs/topic-unify-20261111.md`、`docs/architecture.md` §22；原始日志/JUnit/截图目录 `D:\qio-dev\r16-evidence\`。

<a id="ev-p106"></a>

### P106 — 话题系统复核补修 R17：轮次受理依据 / 取消目标身份 / 原子导航 / 普通回答统一答案身份（2026-11-11 第六轮）

- **Status：** completed
- 目标：承接 929e8d7c 复核发现的四项问题（旧排队轮次覆盖新导航；迟到取消响应清空较新接续；返回开放片段需一次原子导航；普通回答接入统一答案身份）与双连接测试等待顺序；沿用 R16 完整位置状态、两类版本、统一入口、导航命令身份、共享暂存与写入权规则，不新增第二套权威。
- 已实现：
  - 轮次受理依据：`TurnManager.submit/reserve` 新增 keyword-only `basis`，受理时冻结轮次归属/接续选择/两类版本；`TurnContext` 新增 `submit_basis_*` 与 CAS 链 `position_basis_version/position_basis_nav_version/position_basis_superseded`；`turn_orchestrator` 的轮首补锚、`apply_continuation`、边界/容量分段、轮末 `advance_anchor` 全部以依据链作 `expected_position_version`，被拒只 trace + superseded（位置零副作用零广播），不再临时读最新版本；本回合自己的工具导航/已获批准操作按 `navigation_commands` 中本回合 applied operation 结果因果更新链；无导航干扰时既有行为不变。
  - 取消接续目标身份：`PositionTransition.pending_intent_version`（仅在非 None 时计入 `param_digest`，旧库摘要不漂移）；`/api/anchor/continue/cancel` 必填 `pending_intent_id`、可选版本；统一入口在事务内、任何位置写入之前校验目标，目标不存在/版本不一致 409 `continuation_cancel_target_mismatch`、已失效 409 `continuation_request_inactive`，均零位置写入零广播；旧调用方（无目标）保持兼容行为。
  - 前端取消响应：`cancelPendingContinuation()` 返回 `{ok, commandSucceeded, stateAdopted, code, error}`；请求携带目标 intent id/version；所有带 position 的取消响应先经 `acceptPositionState(position, "command")` 整份接受，只有接受才更新位置/历史/pending，拒绝零部分修改并触发既有权威恢复；删除校验前直接清空 `pendingContinuation` 的写入；正常取消仍清理提示。
  - 一次点击一次导航：前端删除 `ManualNavigationInput.cancelPending` 与 `_runManualNavigation` 独立取消步骤，星球页一次点击只发一个 `/api/anchor`；后端同一 apply 事务内完成身份/依据校验、落位与不再适用接续清理，失败整份回滚，成功一次状态变化一次广播，重放零落位零广播。
  - 普通正式回答：`topic_recovery.save_normal_answer` 与恢复入口共用 `answer_key_for(turn_id, user_message_id)`；正式保存事务内先复用既有唯一答案（原 answer_id），否则按普通语义写一条带 answer_key 的 assistant 消息并同事务收口同 answer_key 的 pending 恢复记录与执行行；保存失败先写共享暂存（run 行 staged_*）再抛原异常，任意同 key 恢复记录只补存不调模型；旧库空 answer_key 仅在可靠归属时关联并同事务补写，歧义不猜；未新增迁移。
  - 重发入口（F 独立评审发现）：`POST /api/turns/{turn_id}/resend` 的 reserve 同样冻结受理依据（与 /api/turns 同一份 `_submission_basis`，intent_id 同源快照），排队/准备期间用户导航后重发轮不再把位置改回原轮话题；新增真实 HTTP 回归。`interactive_store.submit` / `app.run_turn` / 启动恢复仍按契约 §2.1 的 internal/旧路径保持 basis=None（F 评审允许，已记入未验证边界）。
  - 双连接测试：`test_two_connections_same_answer_key_single_executor` 改用共享「任一执行者进入」事件、try/finally 释放执行者，并分别确定性地控制 A/B 获胜顺序，保留原验收断言。
- 验证：A/B/C/D/E 五条隔离分支由 Lead 集成（`73aa5169`/`860625a6`/`fbfaf847`/`2c536248`/`fb013094`，以及 F 评审后的 resend 修复 `4be2028e`/`6fac3197`），集成代码受测 SHA `6fac319707fdd64fc7a4a0471d4b17c135a96645`；Lead 最终定向后端 364 passed / 38 文件（三段 exit 0）+ resend 修复定向 31 passed / 5 文件、前端 171 passed / 16 文件 exit 0、全仓 `npx vue-tsc --noEmit` exit 0、第三方声明检查通过、保留修复 p7 定向 3 passed；F 独立后端 14 passed（基线红 8 failed/5 passed；新增 resend 独立回归基线红 1 failed→集成绿）+ 前端 7 passed（基线红 5 failed/2 passed）并评审四项边界：边界 1（旧轮次写入，含 /api/turns 与 resend 两条生产受理入口）在 6fac3197 上封闭，边界 2/3/4 封闭；其发现的 resend 入口残留已由 B 修复并在新集成 SHA 上独立复验；E 双连接组合 5 轮每轮 21 passed、无 20s 空等。承接的 r16 全量失败项已有后续修复复现确认后保留（`test_r15_a_r1_snapshot` 7、`test_turn_short_term` 4、`test_p7_topic_and_knowledge_flow` 3，均 passed）；前端 router-aliases 两项为原批次负载敏感 flake（单独复跑 3 passed），不归因补修。
- 全量与 CI：本轮**只做定向验证**，不启动全量、不触发 CI；原 r16 全量批次 attempt2 与 CI run `42948420148` 只归属 `929e8d7c`，不等待完成、不记到补修提交；推送前核对 `ci.yml` push 触发规则（本分支在范围内），按既有 `[skip ci]` 策略推送 head 提交，不产生第二次完整矩阵。
- 未验证边界：真实模型中文语义判断/取消目标选择（fake/scripted 只证明接线）；本轮未跑全量/CI/生产构建；边界分段「封存先于 CAS」与多进程 auto_segment 窗口沿用 R16 已知边界；外部模型 exactly-once 仍不保证；真实厂商、Windows runner、安装包 E2E、浏览器端到端不在本轮。
- 证据：`docs/topic-unify-r17-contract-20261111.md`、`docs/topic-unify-r17-20261111.md`、`docs/architecture.md` §22.9；原始日志目录 `D:\qio-dev\r17-evidence\`。

<a id="ev-p107"></a>

### P107 — 话题系统复核补修 R18：互动板提交受理依据 / 普通回答保存失败可重试（2026-11-11 第七轮）

- **Status：** completed
- 目标：承接 `2384a0af` 复核确认的两个剩余缺口（R17 交付记录 §7 已知边界）——互动板提交仍以无依据方式受理，旧排队轮次会覆盖用户后来的新导航；普通回答生成成功但保存失败后没有待恢复记录，现有「重试回答」入口不可用。沿用 R16 完整位置状态、两类版本、统一入口、导航命令身份、共享暂存与写入权规则，不新增第二套权威。
- 已实现：
  - 互动板提交的受理依据：`interactive_store.submit` 的 `accept_turn` 在受理这一刻只读一次与 `/api/turns`、`/api/turns/{id}/resend` 完全相同的受理快照（新增 `backend/src/agent/services/turn_basis.py::submission_basis`，`api/server.py::_submission_basis` 改为同一来源委托），轮次原话题与 `turn.board_topic_id` 取同一快照 topic，`ctx.turns.submit(..., basis=basis)`（`intent_id` 仍不传，互动板提交不是落实接续）；依据读取失败如实告警并按旧路径降级。
  - 旧轮次位置写入：沿用 R17 依据链 CAS，排队期间用户手动导航后轮首补锚/轮末推进被拒（trace 记录、零位置副作用零广播），用户消息与正式回答仍按受理归属写入原话题/片段；当前权威位置与 `position_version` 保持用户新导航后的值。
  - 普通回答保存失败恢复：失败路径在**同一事务**内写共享暂存（`topic_answer_runs.staged_*`、`phase=staged`、`status=pending`、释放 owner/租约）并 upsert 一条 `topic_recovery_records` pending 记录（`failed_stage="answer"`、turn/topic/user_message/fragment 如实、`answer_key` 与暂存同源、`recovery_nav_version` 取失败时刻真实导航版本、可读脱敏说明）；同 answer_key 复用既有 pending 记录、已 answered 不复活、另一活跃执行者持有时不覆盖不建记录、任一步失败整体回滚且不掩盖原异常；未改 schema/迁移/路由/清单协议/冻结签名。
  - 既有入口复用：`POST /api/recovery/records/{id}/retry-answer` 命中共享暂存后只补存、不调模型、不重新装配上下文、不重复写原问题；成功后记录与执行行同事务收口 answered 并清空暂存；重复/并发重试返回同一 answer_id。
- 验证：A/B 两条隔离分支（`r18-a`/`r18-b`）实现后由 Lead 合并（`6cfb15f1`/`e3e38739`），集成代码受测 SHA `e3e38739`；Lead 真实 HTTP + fake provider 集成验收 15 passed（P1 排队互动提交→切 B→放行：归属 A、位置 B、position_version 不推进、无 A 迟到 ANCHOR；P2 注入一次保存失败→既有入口补存：一条正式回答、模型调用不增、原问题不重复、记录 answered、重复重试同 id），A/B 直接相邻回归 56 + 28 passed、互动受理/续作相邻 45 passed，全部 exit 0；基线 `2384a0af` 上同一集成用例 2 failed（P1 位置被改回 A；P2 无待恢复记录）。原始日志目录 `D:\qio-dev\r18-evidence\`。
- 全量与 CI：本轮**只做定向验证**，不启动全量、不触发 CI；按既有 `[skip ci]` 策略推送 head 提交，不产生完整矩阵。
- 未验证边界：真实模型中文语义与浏览器端到端未验证（fake/scripted 只证明接线、事务与归属）；`start_interactive_turn`（意图确认/续作/启动恢复）、`app.run_turn`、notify 轮仍 `basis=None`（R17 §7 已知边界保留）；外部模型 exactly-once 仍不保证；独立验证子代理中途失败，本轮验收由 Lead 集成用例完成，不宣称独立第三方评审。
- 证据：`docs/topic-unify-r18-contract-20261111.md`、`docs/topic-unify-r18-20261111.md`、`docs/architecture.md` §22.10；原始日志目录 `D:\qio-dev\r18-evidence\`。

<a id="ev-p108"></a>

### P108 — 话题系统复核补修 R19：首次互动板默认话题 / 保存失败恢复清单可见性（2026-11-11 第八轮）

- **Status：** completed
- 目标：承接 `9de91bb` 复核确认的两个剩余缺口——① 首次互动板提交在无当前位置时归错话题（受理快照无 topic，执行时才用实时当前位置兜底，准备期间切到 B 后提问/回答写进 B）；② 普通回答保存失败后已有 pending 恢复记录，但已打开页面没有刷新/重连时看不到「重试回答」。沿用 R16/R17/R18 既有位置状态、依据链、共享暂存与写入权规则，不新增第二套权威。
- 已实现：
  - 首次互动板默认话题：`interactive_store.submit` 的 `accept_turn` 在受理快照无 `topic_id` 时，按既有兜底语义 `AppContext.current_topic()` 只读解析默认话题（必要时创建默认话题节点；不 enter_topic、不写 Anchor/cursor、不推进任何版本），写回同一份 `basis["topic_id"]` 并作为 `ctx.turns.submit(message, topic, basis=basis)` 的 topic 与 `turn.board_topic_id`；解析失败如实告警并按旧路径降级。位置版本沿用同一份受理快照，后续轮首补锚/轮末推进仍按依据链 CAS。
  - 保存失败通知：`EventType.RECOVERY_INBOX_CHANGED`（`api/bus.py` 归入 `CRITICAL_EVENTS`）；`turn_orchestrator.persist` 在 `save_normal_answer` 抛错路径用 `answer_key_for` + `topic_recovery.find_pending_by_answer_key` 查**已提交** pending 记录，查到才发布事件（payload record_id/turn_id/topic_id/kind/failed_stage/action），随后原异常照抛；查不到不发、通知异常不掩盖原异常。未改 `save_normal_answer` 冻结签名/返回键集、schema/迁移、恢复接口与清单协议。
  - 前端刷新：`services/events.ts` 事件枚举 + `stores/events.ts` dispatch case → `session.requestRecoveryInboxRefresh()`；同实例已有清单请求在途时只登记「完成后补拉一轮」，由 `loadRecoveryInbox` finally 解锁后补拉，保证新记录最终可见；普通并发调用的既有单飞语义与既有测试保持不变；点击「重试回答」仍走既有 `retryTopicAnswer`/补存接口。
- 验证：A/B 两条隔离分支由 Lead 合并（`dda64fb0`/`2059e5aa`），集成代码受测 SHA `2059e5aa`；Lead 真实 HTTP + fake provider 集成验收 11 passed（P1：无位置→暂停 build_adapter→切 B→放行，提问/回答归属默认话题、位置保持 B、position_version 不推进、无切回默认话题的 ANCHOR；无导航正常路径；P2：注入一次保存失败→事件带真实 pending record_id→解除故障既有入口补存一条正式回答、模型调用不增、原问题不重复、记录 answered、重复重试同 id），A 相邻回归 69 passed、B/事件相邻回归 45 passed、前端定向 72 passed / 8 files，均 exit 0；`npx vue-tsc --noEmit` exit 0；基线 `9de91bb` 上同一集成用例 2 failed / 1 passed（P1 归属 B、P2 新事件不存在；P1 无导航路径基线即通过）。原始日志目录 `D:\qio-dev\r19-evidence\`。
- 全量与 CI：本轮**只做定向验证**，不启动全量、不触发 CI；按既有 `[skip ci]` 策略推送 head 提交，不产生完整矩阵。
- 未验证边界：真实模型语义与真实浏览器界面未验证（fake provider + store 单测只证明接线、事件顺序、事务与刷新合并）；P1 只修互动板提交入口（`/api/turns`、重发、`start_interactive_turn` 等保持现行为）；P2 通知只覆盖 persist 普通正式回答保存失败路径，`retry-answer` 自身失败不新增通知；事件不是清单权威（权威仍为 GET /api/recovery/records）；外部模型 exactly-once 仍不保证。
- 证据：`docs/topic-unify-r19-contract-20261111.md`、`docs/topic-unify-r19-20261111.md`、`docs/architecture.md` §22.11；原始日志目录 `D:\qio-dev\r19-evidence\`。

<a id="ev-p109"></a>

### P109 — v0.3.1 发布（2026-11-11 第八轮之后的正式发布）

- **Status：** completed
- 基线/分支：`origin/main` @ `a20f5e1f`（v0.3.0）→ 快进合并 `fix/topic-review-20261110` @ `878a0475` → main 上 `release: v0.3.1（版本号 7 处 + 发布说明）` 提交 `fc658ebd`。tag `v0.3.1`（annotated `2f4aa2cd`）指向 `fc658ebd`；GitHub Release v0.3.1 已发布。
- CI：push main 触发 run `42996466316`；首跑仅 `backend (py3.12)` 因一项负载敏感计时用例（458ms vs 300ms 预算；py3.11 同用例通过）失败，对失败 job 重跑后通过，最终全矩阵 success。
- 构建：`scripts/build_installer.ps1`（模型 + 自带 Python 运行时 33.9MB + sidecar 60.4MB + 卸载助手 + tauri build + NSIS 补丁 + minisign 签名 + latest.json）产出 `QIO_0.3.1_x64-setup.exe` 129,224,634 字节 / SHA256 `3be47c81…a9882`。
- 发布闸门：18 PASS / 0 FAIL（结构、哈希、模型、sidecar 新鲜度、签名 key id、NSIS 载荷、卸载契约、构建 manifest 身份）。
- 发布：`gh release create v0.3.1` 上传 exe / exe.sig / latest.json；更新源 latest.json 实测 HTTP 200 + version=0.3.1。
- 未验证边界：真机安装/覆盖升级/应用内更新/卸载人工 E2E 未执行；未做 Windows Authenticode 代码签名；真实厂商模型成功路径与浏览器端到端未验证。
- 证据：`docs/releases/v0.3.1.md`、`docs/releases/release-history.jsonl`（受测 SHA/安装包哈希/闸门逐项结果）、`D:\qio-dev\r19-evidence\lead\`（CI 失败与重跑日志、闸门输出）、`D:\qio-dev\publish-031.log`。

<a id="ev-p110"></a>

### P110 — v0.3.1 应用内更新 522 故障修复（2026-11-11）

- **Status：** completed
- 现象：已安装 QIO 检查 0.3.1 更新时报 HTTP 522。
- 根因：第三方 GitHub 加速节点 `gh.llkk.cc` 返回 522（Cloudflare 回源超时）；它同时是 v0.3.1 `latest.json` 的安装包下载 URL 主机。更新检查会按端点继续尝试，522 实际发生在安装包下载阶段。
- 修复：重新上传 `latest.json`（下载 URL → `ghfast.top`，安装包与签名不变）；`tauri.conf.json` 更新端点顺序改为 GitHub 直连优先 + 可用加速节点（只影响未来构建）。
- 验证：公开 latest.json HTTP 200 / version 0.3.1 / 新 URL；资产 HEAD 200 且长度 129,224,634；签名 key id 未变。
- 边界：加速节点为第三方、可能再次失效；再遇 522 可从 GitHub Release 手动下载安装包。
- 证据：`docs/releases/v0.3.1.md` §六；`D:\qio-dev\dist-0.3.1-release\latest.json`（修正后清单）。
<a id="ev-p111"></a>

### P111 — Windows 20px 自绘圆角窗口（0.3.2）

- **Status：** partial
- **目标：** 用「透明窗口 + 网页层留白/圆角/阴影」实现 20 CSS px 圆角窗（替代 0.3.1 的 DWM 系统圆角），同时保留贴靠/最大化/缩放/关闭等原生行为与可回退路径；安装版真机验收因用户决定本轮不执行，按本文件口径记 partial。
- **实现（壳侧，`frontend/src-tauri/`）：** 新增 `src/window_frame/` 模块（`config` 三模式与 `QIO_WINDOW_FRAME`/`QIO_PASSTHROUGH`；`outline` DWM 分流（css=DONOTROUND/native=跳过/dwm=ROUND）；`overlay` 原生透明子窗命中（类名 `QioWindowOverlay`：maxButton→HTMAXBUTTON、titlebar 段→HTCAPTION、可见内容边内侧八方向 resize 环，interactive 洞从 titlebar 挖掉；press 期间 defer 重排、每次 sync 重压 HWND_TOP）；`passthrough` poll 穿透（8ms、`WS_EX_LAYERED|WS_EX_TRANSPARENT` 加/撤、WebView2 子窗递归 2 级、拖动/最小化/隐藏强制交互、退出与主窗销毁清理）；`state` 几何/状态事件；`wndproc` 主窗非命中职责；`mod` 建窗与页面加载后 show 握手）；`src/main.rs` 改为程序化建窗（`tauri.conf.json` `app.windows: []`）；`capabilities/default.json` 现有窗口权限保持不变。
- **实现（前端，`frontend/src/`）：** `.window-frame`/`.window-frame__surface` 根结构、`styles/tokens.css` 窗口令牌（留白/圆角/亮暗阴影/三态归零）、`styles/base.css` 透明根背景与全窗 fixed 层内缩、`services/desktop.ts` 与 `composables/useWindowFrame.ts`/`utils/windowFrame.ts`（内容视口、hit-regions 上报、`qio://window-state`/`caption-hover` 对接）、`WindowChrome.vue` 状态与 hover；全窗 fixed 层按 `--window-frame-inset` 内缩，`innerWidth/innerHeight` 与 `100vh/100dvh` 使用者改按内容区；两份冲突契约测试改写为双模式守卫并新增全窗层/视口守卫。
- **验证：** ① 本机集成门禁全部通过（`cargo check` 0 warning、`cargo test --bin qio`、前端全量 `npm test`、`vue-tsc`；具体数字不写入本文件，见 `docs/releases/v0.3.2.md`）；② 带签名安装包已构建并通过发布闸门：`QIO_0.3.2_x64-setup.exe` 129,277,488 字节 / SHA256 `2a09e5f999669fb612607486969c4f23fa61e74743c7ea36a538e62f41925776`，构建 12 分 14 秒，gate 18 PASS / 0 FAIL / 0 WARN（`D:\qio-dev\dist-0.3.2-release\gate-result.json`）；更新签名用内嵌公钥做 Ed25519 真实验签 PASS；③ 0.3.1→0.3.2 静默覆盖升级文件级校验 PASS：`/S /D=D:\QIO`、exit=0、14.3 秒、安装器未自动启动 QIO；U1–U8/U10 PASS（qio.exe/uninstall.exe 0.3.2、sidecar 与 release 构建逐字节一致、安装目录用户文件保留、注册表与 DbBaseline、`D:\QIO-data\app.db` sha256 与 instance_id 不变、数据表计数与关键 settings/凭据不变、开始菜单指向正确）；U9 启动/退出与 U11 更新检查 SKIP（待安静桌面）。
- **未验证边界（按用户决定，本轮不做安装版真机验收）：** A 外观/DPI（四角/阴影/启动白闪/白边；100%/125%/200% 仅本机 200% 可试）、B 交互（八方向真实拖拽缩放、阴影带/圆角外 poll 穿透、快速跨越、标题栏拖动/双击、最大化 + Snap 悬停/点选、拖边贴靠/Win+方向、贴靠/还原缝隙）、C QIO 回归（锚点菜单、审批遮罩/引导层三态、最小窗、托盘、关闭行为 ask/tray/quit、首屏）、D 三模式与回退（css/dwm/native 真机外观、css 初始化失败回退）、E 安装升级的 GUI 部分（干净安装、卸载、应用内更新检查）；Win10（build<22000 自动 native）/RDP/混合 DPI 无环境 → UNVERIFIED；overlay 左上 resize strip 的 1px 命中迟滞待真实光标逐点复核；poll 在透明窗 + WebView2 下的合成/性能仅以真机为准。补测指针：`D:\qio-dev\qio-032-evidence\REPORT-032.md`（报告，待回填）、`D:\qio-dev\qio-032-evidence\acceptance\runbook-quiet-desktop.md`（安静桌面按序执行）、`D:\qio-dev\qio-032-evidence\install\upgrade-acceptance-plan.md`。
- **回退：** `QIO_WINDOW_FRAME=native`（完整系统窗框，功能等价 0.3.1）/ `QIO_WINDOW_FRAME=dwm`（0.3.1 等价外观）/ `QIO_PASSTHROUGH=none`（关闭 poll）；css 初始化任一步失败 → 记录结构化原因并以 native 重建；`QIO_WINDOW_TEST_FAIL_CSS=1` 仅测试用。
- **证据：** `docs/qio-window-frame-integration-032.md`（集成规格唯一源）、`docs/releases/v0.3.2.md`（发布说明）、`D:\qio-dev\dist-0.3.2-release\`（安装包/签名/latest.json/SHA256SUMS/gate-result.json）、`D:\qio-dev\qio-032-evidence\REPORT-032.md`、`D:\qio-dev\qio-032-evidence\install\upgrade-result.json`、`D:\qio-dev\qio-032-evidence\release\sig-verify-0.3.2-installer.json`、`D:\qio-dev\qio-032-evidence\acceptance\`。

<a id="ev-p112-pm-records"></a>

### P112 — 0.3.2 PM 记录/反馈组：#12 / #57 / #68 / #69 / #91（2026-11-13）






<a id="ev-p112-settings-review"></a>

### P112 — 设置页逐项复核修复（2026-11-12 第十轮）

- **Status：** partial（Windows 实装安装/更新时序、真实 Tauri 桌面窗口层待核对）
- **目标：** 按用户逐项复核条目修设置页：#21 权限三模式同一结构 + 全局栏当前模式 + 旧值进诊断；#22 模型首屏显示当前对话实际在用模型、默认模型提示、按需展开、空清单不显示 0/0；#23 搜索改配置后「已配置，尚未检查」、检查由用户主动触发、失败保留配置可重试；#24 记忆首屏三项 + 高级选项；#25 更新保持「下载并安装」单一路径并统一关闭/重开说明；#63–#65 数字输入非法/清空/显式 0 与保存失败语义；#70 行内标签与控件同区、窄窗上下排列；#82 设置内窗口级确认框统一窗口层/遮罩/居中；#87 危险「清除」按钮样式与度量；#89 添加 Key 标题与底部按钮组同轴；#90 五分区内容面板共用外边界。基线 `SettingsView` 与导航接口保持不变，不新增路由。同时直接落实 20 处文案。
- **分支：** 父分支 `fix/pm-qio032-settings`（基线 `7445170d`，0.3.2 发布提交）；子分支 `fix/pm-qio032-settings-options`（#21/#22/#23/#24/#63/#64/#65，文案 3/5/6/7/8/9/10/11/12/16/18）、`-dialogs`（#82/#87/#89，文案 4/14/15/17/18/20）、`-surface`（#25/#70/#90，文案 1/2/13/19）。三条子分支各自独立 worktree；子分支负责人中途中断，**冲突解决、收尾与全量/真实界面验证由 Lead 完成**（合并均为 `--no-ff`，唯一冲突 `settings-content.test.ts` 保留了双方的文案断言）。
- **实现概要：**
  - **权限（#21）：** 三档用同一结构（可读什么 / 可改什么 / 何时需要审批）；全局栏继续只显示当前模式；旧配置值与兼容旧接口收进诊断；系统权限边界只写一次并明确「受限子进程不是安全沙箱」；扩大工具能力仍要重新审批，未放宽任何规则。
  - **模型（#22）：** 面板首屏先给「当前对话实际在用」（后端 resolved），默认模型项单独提示；用途分配 / 单模型验证 / 历史配置默认收起；空清单不出现「0/0 已验证」。嵌入模型行改「嵌入模型 · 使用当前配置」，限制说明只在用途分配里写一次；「当前生效参数」列表同一句不再重复两遍。
  - **搜索（#23）：** 配置状态（未配置 / 已配置 / 已填写地址）与检查状态（尚未检查 / 检查通过 / 检查失败）分开；改配置保存后回到「尚未检查」；只有用户点「检查连接」才请求；失败保留配置、提示可重试、技术原因放详情；只有本次真实成功才显示「检查通过」。免密钥通道状态只写「已开启 / 已关闭」，检查状态是另一段，开关保留。
  - **记忆与工具（#24、#10–#12、#16）：** 记忆首屏保留后台整理开关 / 整理间隔 / 立即整理，分段与模型用量进高级选项；立即整理确认用「整理将在后台运行，会占用本机资源。开始后无法取消。」；记忆分段保存条无改动时收起、有改动才出现、保存成功短反馈一次；工具记录两个期限共享「填 0 永久保留」，关闭保存输出全文后写「仍保留基本记录」。
  - **数字输入与保存失败（#63–#65）：** `QNumber` 新增 `required` 语义（保留旧调用契约）：非法文本 / 低于下限不提交、显示可读提示并回显最近保存值；清空只是编辑过程，离开提示必填且不写库；显式 0 作为合法值保存；失败回到实际生效值，提示可关闭、技术详情按需展开、原操作保留在「重试」里；迟到响应不覆盖新状态（写入序号 + 最新结果判定）。
  - **窗口级确认框（#82）：** 根因是设置内容区 `.set-main` 的 `backdrop-filter` 形成了 fixed 包含块，遮罩跟着滚动内容走。QConfirm 的 layer 档改为 Teleport 到 body 的窗口层（`data-qio-confirm-layer="window"`），高度上限相对遮罩内容盒；`QModal` 同步去掉自己那套 `100vh - 2*inset` 计算，全站只用一处读窗口令牌。800×600 下标题 / 关闭 / 确认按钮不再被顶部全局栏盖住。
  - **危险按钮与 KeyForm（#87、#89）：** `.qio-btn.danger-solid` 用 `--danger` 显式实心，选择器权重压过设置页普通按钮规则（无 `!important`）；「清除」与「取消」等宽同高、整体居中，二次确认保留。KeyForm 底部改用共享 `.qio-modal-actions`（等宽/同高/居中，≤480 纵排撑满），标题与按钮组同轴，主次颜色不变。
  - **布局（#70、#90）：** 设置行标签与控件落在同一可读区域（去掉靠固定空白撑开的写法），窄窗上下排列；五分区内容面板共用外边界，切分区不再出现外框宽度跳变；间距与对齐统一到设置作用域样式，未改全局原语默认外观。
  - **更新（#25）：** 保持「下载并安装」单一路径；统一按钮 / 失败说明 / 结果页的关闭与重开措辞（结果页说明会关闭并重新打开当前 QIO）；签名校验仍由 updater 在安装前强制，安装确认保持有效。**没有 Windows 实装环境，安装时序按下载→验签→安装→重启→结果页列成待实机核对清单。**
- **20 处文案：** 全部落地（嵌入模型、开源声明入口、密钥页头、撤销/吊销只在确认框说明、连接概览实际地址、仅验证当前默认模型、免密钥状态、博查常态与留空说明、生效模型列表共同条件、工具记录、整理间隔、手动整理确认、许可证、追问跳过、核对完成、记忆分段保存条、服务商占位、累计用量上限、自动更新开关、欢迎页资料时机与关闭前草稿提示）。
- **验证：** ① `npx vue-tsc --noEmit` exit 0；② 全量 `npm test`：572 文件 / 5008 用例，570 文件通过、2 文件失败——`windowFramePlacement` 为基线既有失败（改前同样失败），`final-lead-m1` 两条在高负载批次内超时、单独重跑 10/10 通过（时序敏感，不归因本轮）；③ 隔离真实后端（uvicorn + 独立数据目录）+ 无头 Chrome 的端到端验收（`scripts/settings-verify/pm032-lead.mjs`）：布局/弹窗/键盘/数字输入/搜索状态 61 项，最后一次完整批次 60 项通过（唯一失败为 480 窄窗 KeyForm 打开的加载时序抖动，专项重跑 8/8 通过），其中数字输入 13/13、搜索状态 4/4；④ 浅色主题 35 项全通过（布局 / 确认层 / KeyForm 度量）；⑤ 基线负对照记录到修复前缺陷：800 宽记忆分区外框 420.9 vs 其余 666（#90）、确认层遮罩 y=-1266 / height=3060.9 且弹窗中心 264 vs 视口中心 300（#82）、危险按钮与取消同色同形（#87）、KeyForm 无共享按钮组（#89）。
- **未验证边界：** Windows 实装安装/更新（#25 的下载→验签→安装→重启→结果页按安装时序待实机核对；本机无 Windows 安装环境）；真实 Tauri 桌面（20px 圆角窗口）下窗口层与顶部导航遮挡——本轮在浏览器内容视口（`--window-frame-inset=28px`）内按矩形与 `elementFromPoint` 命中测量；真实模型与联网未涉及（fixture + 真实隔离后端，模型 fake/mock，全程无真实 Key 与外网）；未推送远端、未触发 CI、未建 PR、未发布。
- **证据：** `D:\qio-dev\_lead-logs\pm032-settings\lead\shots\final3-pm032-lead.{json,md}`（61 项逐条结果）与同目录截图（1440×900 / 800×600 / 480×600，深色与浅色）；`...\lead\final3.log`、`final-retention3*.md`、`final-keyform*.md`、`light*.md`、`final-full-vitest.log`、`final-tsc.log`、基线 `baseline*.log`；子分支证据 `...\options\pm032-options-report.{json,md}`、`...\dialogs\after2\`、`...\surface\measure-after.log`。
<a id="ev-p112-pm-records-status"></a>

- **Status：** completed
- **基线/分支：** `7445170d`（0.3.2 文档提交）→ 父分支 `fix/pm-qio032-records`；三个独立子分支/worktree：`fix/pm-qio032-records-facts`（合并 `6a886d17`）、`fix/pm-qio032-records-feedback`（合并 `f82fd175`）、`fix/pm-qio032-records-panel`（合并 `35b2be8f`）。本组独立修复，未接收其他顶层对话的提交；未 push、未触发 CI、未打标签、未发布。
- **#12（文件读取失败只提示一次）**：只在 `read_attachment` 真实文件读取失败（路径不可用 / 损坏 ZIP / OSError）时增量给出 `code=file_read_failed` 与用户安全 `facts.file_read`（name / reason / next_step / 脱敏 diagnostic），模型可见错误正文保持原样；TOOL_END 增补 `file_read` 供界面渲染；答案注记跳过文件读取失败（轮内已就地显示一次，事实仍可按附件从台账读取），任务栏不把单次文件读取失败再列一条，执行记录/tool-records 原样保留；界面按结构化字段在过程区状态行与工具卡显示「这次没读到文件内容」，原因/下一步与诊断按需展开，不显示「可以让用户…」等面向模型的内部指令，其他工具错误不被归成文件读取。
- **#57（预览反馈）**：消息区成功提示「已在右侧打开…」移除，预览成功反馈由右侧预览面板的读屏状态（随激活标签派生）承担；收起/切换/关闭后不残留旧成功文案，真正打开失败仍在附件行就地提示；同名不同文件按附件 identity 双标签验证。
- **#68（执行记录读取）**：操作（账本）与成果（结果卡）分别加载/失败/不可用/重试，单边 503 不影响另一侧；按 `intentId + boardId + open + 代次 + 单侧尝试号` 丢弃迟到响应，快速切换、关闭重开不串内容。
- **#69（可读呈现）**：实际操作/状态/授权范围/确认材料/结果类型使用可读名称，未知值给可读回退；原始 ID、内部枚举与 authorization/记录结构只进「诊断」折叠区；界面不出现 [object Object]。
- **#91（执行记录滚动与键盘）**：浮层本身不滚动，标题栏与关闭按钮固定顶部，正文独立滚动；800×600 从基线任务入口实际打开、正文滚到底后关闭按钮仍在视口内且命中，点击/Esc 关闭后焦点回触发入口，Tab 留在层内。
- **验证（本地、fake/mock 模型，非真实厂商）：** 相关后端定向 pytest、前端定向 vitest、`npx vue-tsc --noEmit` 与 `python scripts/check_docs.py` 通过（具体数字不写入本文件，日志在证据目录）；真实 fake 模型触发一次 read_attachment 真实读取失败，界面默认只有一句「这次没读到文件内容（1 个文件）」（展开工具卡后才出现第二处详情），工具卡显示原因/下一步与诊断、无模型内部指令；后端工具记录保留 `code=file_read_failed` 与原始错误；答案注记无重复，任务栏无该单次失败条目；浏览器实际完成同名不同文件预览打开/切换/收起且无陈旧成功文案；800×600 执行记录滚动/关闭/Esc/焦点回归通过（探针输出与截图在证据目录）。
- **未验证边界：** 安装版/Tauri 壳内真实窗口与不同 DPI/系统缩放；真实厂商模型与真实附件读取（本轮只证明 QIO 自身链路与界面事实，不代表厂商行为）；完整全量后端/前端测试与远端 CI 未执行（本轮按要求未发起）；刷新后的历史工具卡没有持久化的 file_read 对象，文件名/具体原因回退到 code/category 级可读文案（后端 tool-records 完整错误仍可诊断）。
- **证据：** `D:\qio-dev\pm032-records-evidence\integration\`：`backend-tool-record-full.json`（code=file_read_failed 与原始错误）、`backend-assistant-message.json`（raw 无 annotation）、`backend-task-feed.json`、`fault-turn.json`、`backend-pytest.log`、`frontend-vitest.log`、`frontend-vue-tsc.log`、`check-docs-before.log`、`steps-*.json` 与 `shots/`（预览、文件读取失败、800×600 执行记录截图）。

<a id="ev-p113"></a>

### P113 — v0.3.3 发布（2026-11-16）

- **Status：** completed
- 基线/分支：`origin/main` @ `082f881f`（v0.3.1）→ 快进合并 `fix/qio032-46-r9`（含 `v0.3.2` 全量与 #46 第七至十轮，216 个提交）→ release commit `58d325bc`。tag `v0.3.3`（annotated `c979652c`）指向 `58d325bc`；GitHub Release v0.3.3 已发布（exe / .sig / latest.json）。
- 构建：`scripts/build_installer.ps1 -DistDir D:\qio-dev\dist-0.3.3-release`（带更新签名私钥 + 口令，模型 + 自带 Python 运行时 + sidecar + 卸载助手 + tauri build + NSIS 补丁 + minisign 签名 + latest.json），产出 `QIO_0.3.3_x64-setup.exe` 129,203,424 字节 / SHA256 `a9d521c633fe1537788ea60a197837fe7391133cc649bc9a0530205160b2a2a1`。
- 发布闸门：18 PASS / 0 FAIL / 0 SKIP（tauri.conf 版本、受测 commit=58d325bc、安装包哈希与 SHA256SUMS、latest.json 版本/无 BOM/签名结构、bundle 配置、卸载契约、NSIS 载荷版本、sidecar 与 release 构建逐字节一致、内置模型、构建 manifest `signing=signed`、实际更新签名产物），结果已写入 `docs/releases/release-history.jsonl`（受测 SHA + 安装包哈希 + 逐项结果）。
- CI：push main 触发 run `43828778826`，10 个 job 中 8 成功，失败 2 个。`rust (ubuntu-24.04)`：Linux 编译 Windows-only 的 `window_frame` / `single_instance`，39 个错误（`windows_sys` 未解析、`WebviewWindow::hwnd()` 不存在、`WM_*` 匹配臂未绑定），与 v0.3.2 发布 run 的同一 job 失败相同，属既有问题（Linux 壳非支持目标）。`frontend`：多个测试文件/断言失败（具体计数与逐文件明细见 `docs/releases/v0.3.3.md`）；其中大部分集中在页面级验收文件（`acceptance-i2v2-page-intents` 7、`acceptance-i2v2-page-recovery` 2、`acceptance-i2v2-page-tasks` 1、`pm-acceptance/e2-interactive-wiring` 1），根因是 #46 第六轮提交 `f9e08133` 在 `load()` 引入的上下文守卫：首次加载从 `board_default` 开始、服务端把板面规范化为 `board_t` 后 `contextIsValid()` 判成切板提前返回，`loadIntents(board_default)` 也因 `boardId` 已变丢弃回执（`intentsLoadState` 停在 loading、`fetchIntentViews` 0 次），虚拟意图 / 恢复入口 / 批量入口 / 任务面板因此不出现；这些文件在 v0.3.2 CI 中通过，属本版合入 #46 的**回归**。另 1 条 `windowFramePlacement` 是陈旧断言（fixture 传 `bottom:224` 却按未传 `top/bottom` 期望 `top=30`），v0.3.2 CI 唯一失败即它，属既有测试错误。按用户要求发布，如实记录并列为后续修复项。
- 发布验证：公开 latest.json（`https://github.com/HebiIsHere/QIO/releases/latest/download/latest.json`）HTTP 200、`version=0.3.3`，下载内容与本地 latest.json SHA256 一致；Release 资产 `QIO_0.3.3_x64-setup.exe` 129,203,424 字节、`.sig` 412 字节、`latest.json` 880 字节均已上传。更新下载 URL 使用 `ghfast.top` 加速（沿用 v0.3.1 故障后的口径）。
- 未验证边界：真实签名更新链路端到端（latest.json 下载 → minisign 校验 → 自动安装）未完整跑；跨 Windows 账号 / 登录会话未实测（UNVERIFIED）；安装版 GUI 真机矩阵（窗口框架三模式、DPI、穿透、升级/卸载 GUI）沿用 0.3.2 口径未在本轮补测；Windows Authenticode 代码签名未做。
- 证据：`docs/releases/v0.3.3.md`、`docs/releases/release-history.jsonl`、`D:\qio-dev\dist-0.3.3-release\`（安装包、签名、latest.json、build manifest、gate-result.json）、`_lead-logs/qio032-46/r10/logs/build-0.3.3.log` 与 `publish-0.3.3.log`。
