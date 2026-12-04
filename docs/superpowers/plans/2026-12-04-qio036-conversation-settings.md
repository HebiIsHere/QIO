# QIO 对话界面与设置页修复（01–07、09–12）Implementation Plan

> **For agentic workers:** 本轮按用户给定的 01–07、09–12 条目执行；使用本计划逐项核对，不需要再确认范围。

**Goal:** 修复任务定位、消息区遮挡、执行记录展示，并让设置页复用顶部全局栏。

**Architecture:** 任务定位由 ConversationView 的接线桥等待 conversationTasks 的权威快照查找；消息区把辅助入口移成锚定输入框上缘的浮层，并用 composerMetrics 的浮层高度补底部滚动余量；过程区在展示层去重阶段名/首条说明；设置搜索输入框 Teleport 到 WindowChrome 新增的栏中部挂载点，结果与定位逻辑仍归 SettingsView。

**Tech Stack:** Vue 3 + Pinia + vitest + Tauri WebView2；Edge CDP 做真实浏览器几何验收。

**Spec:** 用户本轮提示词（01–07、09–12）与仓库 `docs/status.md` 现有约束。

## Global Constraints
- 颜色只用 `var(--*)`；标题衬线 / 正文无衬线 / 数据等宽。
- 不改 schema；不引入新依赖。
- 任务定位身份只用 `tool_records.id`（`tool:<id>`），不拿 callId 冒充。
- 设置页不另画标题栏；顶部全局栏唯一来源是 WindowChrome。
- 未确认删除时文案只说「未找到对应任务」，不推断一定被清理。

---

### Task 1: 任务定位（01/02）

**Files:**
- Modify: `frontend/src/components/conversation/taskLocator.ts`
- Modify: `frontend/src/components/MessageItem.vue`
- Modify: `frontend/src/views/ConversationView.vue`
- Modify: `frontend/src/stores/conversationTasks.ts`
- Modify: `frontend/src/components/conversation/TaskRail.vue`
- Test: `frontend/src/components/conversation/__tests__/bridges.test.ts`, `frontend/src/stores/__tests__/uf2-tasks-focus-set.test.ts`, `frontend/src/views/__tests__/uf2-task-rail-focus.test.ts`

- [x] 写失败用例：memory_search 有记录也没有按钮；异步查找完成前不写成功；全未命中只有「未找到对应任务」；连续点击以最后一次为准。
- [x] 桥接增加同步可定位查询，ConversationView 用 `hasTask('tool:<recordId>')` 判断；定位函数 await `focusTask`。
- [x] store 增加请求序号；全未命中/部分命中文案收敛；消息路径不重复写 rail focusError。
- [x] 跑 `npx vitest run src/components/conversation/__tests__/bridges.test.ts src/stores/__tests__/uf2-tasks-focus-set.test.ts src/views/__tests__/uf2-task-rail-focus.test.ts`。

### Task 2: 消息区贴输入框顶边 + 按钮浮层（03/11）

**Files:**
- Modify: `frontend/src/components/conversation/ComposerDock.vue`
- Modify: `frontend/src/components/conversation/ComposerEntries.vue`
- Modify: `frontend/src/composables/composerMetrics.ts`
- Modify: `frontend/src/components/MessageStream.vue`
- Test: `frontend/src/components/conversation/__tests__/chat-box-layout.test.ts`, `frontend/src/composables/__tests__/composerMetrics.test.ts`

- [x] 结构守卫改为绝对定位浮层、不占 grid 行高；只有按钮/面板接收点击。
- [x] 以 `.input-pill` 上缘为锚点量浮层 bottom；输入框多行 / 窗口缩放重算。
- [x] composerMetrics 量浮层高度并观察它；MessageStream 用高度补 padding-bottom。
- [x] 浏览器核对 stream bottom = pill top，浮层与输入框 8px，滚到底最后一行在浮层上方。

### Task 3: 执行记录（04/05/06/10）

**Files:**
- Modify: `frontend/src/components/TurnProcess.vue`
- Modify: `frontend/src/components/MessageItem.vue`
- Test: `frontend/src/components/__tests__/TurnProcess.test.ts`, `frontend/src/components/__tests__/MessageItem.test.ts`

- [x] 阶段名与首条说明 exact 去重；截短版保留完整说明到展开历史。
- [x] 阶段状态 / 阶段数 / 调用数改用可读文字色；主状态仍有更高层级。
- [x] 工具卡收起按内容宽度；展开占满消息列；调用时间与耗时只在展开后出现；按钮/反馈 12px 对齐。
- [x] 跑两个组件测试文件。

### Task 4: 轮次时间（07）

**Files:**
- Modify: `frontend/src/components/MessageStream.vue`
- Modify: `frontend/src/utils/turnLabel.ts`
- Test: `frontend/src/utils/__tests__/turnLabel.test.ts`

- [x] 有用户消息可见时间时轮次标题不写时间；无用户消息的轮次保留。
- [x] 纯函数 `hasUserMessageTime` 覆盖空/非法时间，组件只做展示判断。

### Task 5: 滚动条预留区（09）

**Files:**
- Modify: `frontend/src/components/MessageStream.vue`
- Test: `frontend/src/components/conversation/__tests__/chat-box-layout.test.ts`, `frontend/src/design-guards.test.ts`

- [x] 右侧 padding = `--scroll-rail-inset + --scroll-indicator-hit`；正文与用户粉色竖线停在预留区左侧；显隐不改宽度。
- [x] 浏览器 1100px：user right 1046 = stream right 1063 - 17。

### Task 6: 设置页共用全局栏 + 栏中搜索（12）

**Files:**
- Modify: `frontend/src/components/WindowChrome.vue`
- Modify: `frontend/src/views/SettingsView.vue`
- Modify: `frontend/src/views/settings/shell/SettingsNav.vue`
- Modify: `frontend/src/views/settings/shell/SettingsSearchPanel.vue`
- Modify: `frontend/src/styles/settings.css`
- Test: `frontend/src/components/__tests__/WindowChrome.test.ts`, `frontend/src/components/__tests__/p1a-shared-global-bar.test.ts`, `frontend/src/views/settings/__tests__/settings-search.test.ts`, `frontend/src/views/settings/__tests__/settings-shell.test.ts`

- [x] settings 纳入 hasGlobalBar；隐藏设置入口，保留品牌/权限/窗口按钮；标题条 70px。
- [x] WindowChrome 中部新增 `#qio-settings-chrome-search`；只有搜索条上报为标题栏命中区，空白仍可拖窗。
- [x] SettingsSearchPanel 的输入条 Teleport 到挂载点（目标不存在时就地渲染）；复用索引、结果、定位与返回。
- [x] SettingsNav 增加「设置」标题、移除页内搜索图标。
- [x] 浏览器：1440/800 输入框在栏中；搜索「主题」→ 点击 → 常规 + is-revealed；对话/互动返回标签正确。

### Task 7: 验证与交付

- [x] `npx vue-tsc --noEmit`（exit 0）
- [x] 定向 16 文件 / 206 用例（含新增 chrome 命中区用例）；前端全量 5671/5672，唯一失败为无关联的既有交互草稿偶发用例（单跑 6/6 通过）
- [x] 后端 `tests/test_cv_task_feed.py`（8 passed）
- [x] Edge CDP 浏览器几何与交互证据（`_lead-logs/qio036-visual/`）
- [ ] 原生 Tauri 桌面壳验收（UNVERIFIED：本机本轮未启动安装版壳）
- [x] docs/status.md 本轮条目；与并行任务仅 status.md 重叠
