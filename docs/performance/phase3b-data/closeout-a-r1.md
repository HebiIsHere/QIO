# Phase 3B 收尾 R1（Agent A）：轻量卡片命中、拖动、选择、编辑与保护状态

## 结论（截至本报告）

- **S 红（真实生产构建 + Edge headless 真实鼠标键盘）**：25% / 40% 单击不选中、Ctrl 不选、拖动只平移画布、双击文字卡变成新增空卡并产生 state+draft 两次 PUT；100% 正常。
- **T 绿（Lead 集成 T dist `build/T`，source a092bc65，含 8f5f3a47）**：核心 12 场景全部通过（25% / 40% / 100% × click / ctrlclick / drag / dblclick / blankclick / blankdblclick）。25% 单击选中并显示真实工具栏；25% 拖动只移动卡片并仅 1 次 `移动卡片` PUT；25% 双击原卡进入 editing、`card-editor` 获焦、卡片数保持 2、仅 1 次 drafts PUT；空白双击仍新增 1 张并进入编辑。
- **最新分支提交**：`9074efa5`（分支 `perf/qio-038-phase3b-closeout-a`；代码最新 `157b67c3`，报告 `15450513` 后新增 folded 扩展脚本场景）。`2ebc5640` / `157b67c3` 只移除了合成 viewport 目标上的 mounted-card fallback（真实浏览器完整卡事件目标是 article，由 BoardCard 处理；行为不变），并修正测试目标。Lead 最终 T 候选为 `584a4f87`（含 `157b67c3`/`04e635b7` + Lead 折叠卡 hitRect 60px 修复 + 测试点修正，build/T 已重建）；Agent A 的 T-lead 12/12 证据对应旧 `a092bc65`，最终 `584a4f87` 的浏览器复测因 E 持锁未执行。
- **未完成/边界**：B 基线由 Lead/Agent E 负责，本报告未跑 B；扩展真实浏览器矩阵首轮有脚本问题（link 查了 display:none 旧层、cards500 底部被输入栏遮挡），已修脚本并排队等锁重跑，结果未出前不写 PASS；Tauri/WebView2、全量 Vitest/pytest、完整 CI 未运行。

## 改动文件

- `frontend/src/interactive/render/liteHitTest.ts`（新增）：`LiteCardHit` / `LiteHitTestInput` / `hitTestLiteCard`；只向 `cardSpatialIndex` 查询指针附近小世界矩形候选，复用 `pickLiteCard`（选中优先 + 后绘制在上）、`displayRect` 解析、`toBoardPoint` 换算；region = body/title/image/control；不遍历整板。
- `frontend/src/interactive/render/interactionPins.ts`：新增 `activation` 短期保护 pin（10 类）；同步更新既有 pin 契约测试。
- `frontend/src/components/interactive/BoardCanvas.vue`：
  - 删除绑定在 BoardCard 上的 `maybePromoteLiteCard`（不再永久 pin editing/pendingFocus）。
  - `onSurfacePointerDown`：左键（非空格、非连线草稿）先走 `liteHitAtEvent`；命中后立即用本次真实 PointerEvent 完成 `pinActivation → onSelect → onDragStart`（不等待 nextTick、不构造第二次事件）；中键 / 空格框选 / 空白平移 / 连线优先级保留。
  - `onSurfaceDoubleClick`：空白新增前先判轻量卡命中与 `RecentCardActivation`（同板、同卡、同指针、未拖动、800ms / 6px 窗口）；文字/成果卡走 `cardHandles.openEditor` 或既有 `requestCardFocus` 握手；文件/图片/折叠/遗留卡不编辑、不新增；空白双击仍新增。
  - `onBoardHoverMove` / `hitCardAt` / `hoveredCardAt`：改为 `cardSpatialIndex` 候选查询（不再每次 pointermove 全表扫描），悬停仍覆盖轻量卡。
  - `onPointerMove` / `onPointerUp` / `onDragCancel` / `resetTransientGesture` / `onKeyDown(Escape)` / `onWindowBlur` / `onVisibilityChange` / 切板 / 卸载：统一释放 activation、连续激活资格、待交接焦点；拖动超过阈值即取消双击资格。
  - 工具栏当前所有者（选中列表最后一项）通过 `toolbarMountIds` 保持完整组件以显示真实工具栏；随所有者变化 / 取消选择 / 删除 / 切板 / 卸载释放，最多 1 张，不会把点击过的 500 张全部恢复挂载。
  - `deleteSelected` 释放 `forgetCardRenderState`（与 B 的 R2 清理同义，集成冲突由 Lead 解决）。
- `frontend/src/components/interactive/BoardCard.vue`（最小改动）：折叠卡双击不进入隐藏编辑态；`onCardDoubleClick` 记录时间戳；`openEditor` 500ms 同会话去重，避免画布与卡片双入口重复进入编辑。
- 测试：`frontend/src/interactive/render/__tests__/phase3b-closeout-liteHitTest.test.ts`、`frontend/src/components/interactive/__tests__/phase3b-closeout-lite-pointer.test.ts`、`phase3b-closeout-lite-double-click.test.ts`、`phase3b-closeout-pin-release.test.ts`；更新 `phase3b-d2-interactionPins.test.ts`、`phase3b-e-links-pins-wheel.test.ts` 的 9→10 类 pin 契约。
- 浏览器脚本：`docs/performance/phase3b-data/scripts/phase3ba_r1_pointer.py`（核心矩阵）、`phase3ba_r1_extended.py`（扩展矩阵）。

## 定向测试（最终一次运行，日志 `raw/agent-a-r1/final-targeted.log`）

- `vue-tsc --noEmit`：exit 0（`raw/agent-a-r1/final-vue-tsc.log`）。
- 16 个定向测试文件 **191/191 通过**：新增 liteHitTest 5、lite-pointer 11、lite-double-click 8、pin-release 7；既有 pin 契约、lite layer、LOD painter、r27-a-newcard-focus、c-r20-viewall-board、c-r20-board-newcard-placement、fix025-connect-resize、i2v2-c-link-gesture、acceptance-i2v2-board-relations、cardToolbarAnchor、irl-b-card-states。
- 已知基线失败（干净 S worktree 同样失败，非本次引入）：`infinite-canvas.test.ts` 负坐标卡片挂载 1 项；`irl-verify-panzoom-draft.test.ts` 平移缩放展开位置 1 项。
- 未运行全量 Vitest / pytest / 完整 CI。

## 真实浏览器证据（Edge headless 159 + Playwright 真实 mouse/keyboard；隔离 fixture，无真实后端/用户数据/模型调用）

共享根目录 `D:\qio-dev\QIO_Phase3B_Closeout\raw\agent-a-r1\`：

- `T-lead/T-r1-browser.json` + `T-lead/screenshots/*.png`（36 张）+ `T-lead-r1-browser.log`：T 核心 12 场景 PASS。
- `S2/S2-r1-browser.json` + `S2/screenshots/*.png` + `S2-r1-browser.log`：S 基线 12 场景红（25%/40% 单击/ctrl 无选中、拖动只平移、双击新增卡 3 张 + 2 PUT；100% 正常）。
- `T-extended/T-r1-extended.json` + `T-extended/screenshots/*.png` + `T-extended.log`：扩展首轮（旧脚本）：resize 成功（364×264，1 PUT）、groups 成员拖动成功（移出组）、space 框选成功（800×270）、middle 平移成功（+32,+16）、escape 取消成功（无提交）、scroll 缩放成功；link 因脚本查 display:none 旧 connect-point 层未触发、cards500 因网格底部被输入栏遮挡最后 50 张未点到（脚本问题，已修，重跑待锁）。
- `T-extended2/` / `T-final*/`：修正脚本后的扩展重跑与最终 T `584a4f87` 复测未在锁窗口内执行（Agent E 自 11:50 持锁至 12:50；为避免干扰 T 冻结/性能采集，Agent A 已取消排队任务）。脚本已修正并提交（含 folded 60px 行内点击/双击场景），可在锁空闲时重跑：`py -3.12 docs/performance/phase3b-data/scripts/phase3ba_r1_extended.py --dist <T dist> --out <dir> --tag T --scenarios groups,resize,link,space,middle,escape,scroll,cards500`。

## 保护状态释放覆盖（实现 + 定向测试）

- 单击结束：pointerup 释放 activation；仅当前工具栏所有者保留完整挂载（真实工具栏）。
- 拖动结束 / 取消：pointerup / onDragCancel 释放 activation、dragging、pendingFocus；Escape / pointercancel / blur / visibilitychange 统一出口。
- 真实编辑开始/结束、取消编辑：editing pin 由 BoardCard interaction 事件驱动；editing true 释放 activation 与连续激活记录；editing false 清 pendingFocus。
- 点击空白：清空选择 → toolbarMountIds 释放 → 全部回轻量层；同时清 activation / recent。
- 删除卡片：onCardRemove / deleteSelected 调 forgetCardRenderState，释放所有 pin / activation / recent / toolbar 挂载。
- 切板 / 卸载：resetBoardScopedRenderResources / onBeforeUnmount 清 pins、activation 计时器、recent、toolbarMountIds、焦点请求。
- 500 卡：`phase3b-closeout-pin-release.test.ts` 真实 500 次 pointerdown/up 循环，每次仅当前卡 1 张完整挂载，点空白后 0 张；真实浏览器 `cards500` 首轮采样同样显示每次仅当前卡 1 张（脚本修正后重跑待锁）。

## 未验证 / 限制

- 最新提交 `157b67c3` / Lead 最终 T `584a4f87` 尚未由 Agent A 重新做真实浏览器复测；T-lead 证据对应 `a092bc65`（差异含合成目标 fallback、测试与 Lead 折叠卡 hitRect 60px 修复）。
- 扩展真实浏览器矩阵修正版（link 用 `data-im=card-anchor`、cards500 网格在可用区、scroll 0.4↔0.25、组内小位移）因 E 持锁未重跑；首轮部分结果与 jsdom 定向覆盖已记录，未出结果前不标 PASS。
- B 基线、Tauri WebView2/Windows 桌面、正式性能采集、60 分钟耐久不在 Agent A 本轮执行范围。