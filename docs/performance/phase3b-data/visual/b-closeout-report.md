# Phase 3B 收尾修复 Agent B 报告（R2 阅读位置 + R3 标题分区与视觉连续性）

> 分支：`perf/qio-038-phase3b-closeout-b`（worktree `D:\qio-dev\worktrees\p3b-closeout-b`）；基线 S=`50278e5b`。
> 大体积原始证据（截图、原始 JSON、日志）在 `D:\qio-dev\QIO_Phase3B_Closeout\raw\b-*`，未提交进仓库；仓库只保留脚本与本摘要。

## 1. 提交

| commit | 内容 |
| --- | --- |
| `b1f5e631` | R2：boardViewState 阅读宿主分桶 + `useReadingScrollPosition` + BoardCard `.card-body` 稳定 ref/保存恢复 + CardInlinePreview 内层滚动宿主 + BoardCanvas deleteSelected 清理 + 定向测试 |
| `be845ee2` | R3：`textTexture`/`cardVisualModel` 显式 header/body/footer 区域与语义来源 + `cardPainter` 分层成对 save/restore + 定向测试 |
| `60ac9fff` | R2 真浏览器发现修复：切板不串用阅读位置（resetHost / 无保存位置清零复用宿主 / 写身份守卫）+ 两个浏览器证据脚本 |
| `cb7c2d1c` | R2 身份守卫实时读取 `boardViewState.boardId()`（同一 store 对象先重置再切 props 的时序） |

## 2. R2 设计（阅读位置临时状态）

- `boardViewState.ts`：保留 `readingScrollTop`（主 `.card-body` 宿主，兼容 Lead 既有契约/测试）；新增 `readingHosts` 分桶与 `readReadingScrollTop(Optional)` / `writeReadingScrollTop` / `previewReadingHost`；`READING_HOST_BODY` / `READING_HOST_BODY_READING`；仅内存、按 board+card 隔离，`setBoard` 清空、`forgetCard` 清理，不写服务器、不触碰 `savePreviewPosition` 管理的附件正式位置。
- `useReadingScrollPosition.ts`（新）：真实宿主控制器。真实 scroll 记录；`scrollHeight<=0` 或 `clientHeight<=0` 时 0 不覆盖有效位置；恢复在 nextTick 后按 rAF 重试（预算 2000ms），遇到 `scrollHeight=0` 不写 0；`load` 图片事件/ResizeObserver 触发重试；真实 wheel/pointer/key/touch 或 scrollTop 偏离程序值即判定用户接管并永久停止本轮恢复；`beforeHostChange` 先按旧 host key 记录再取消；`dispose` 记录并移除全部监听/观察器与 DOM 引用。
- `BoardCard.vue`：`.card-body` 加 `ref="cardBodyEl"` 与 `data-reading-host`（normal=`body`，reading=`body-reading`）；`readingMemory` 身份守卫（live `boardViewState.boardId()` + Pinia `store.boardId` + 当前板 cards 存在且未删除）；`onMounted`/`displayState` pre-watch/`onBeforeUnmount` 保存与恢复；编辑态 `active=false` 不读不写，进入编辑前 pre-watch 先保存；切板 `resetHost` 不把旧 DOM 写进新板；同板换卡 `beforeHostChange` 保存旧卡再恢复新卡；无保存位置时把被复用旧宿主 scrollTop 归零。
- `CardInlinePreview.vue`：可选 `readingSink`/`readingScope` props；按真实滚动宿主分桶：markdown/docx/pptx/external 用 `.cip-body[data-qio-viewport=self]`，code 用 `.cip-pre`，xlsx 用 `.cip-grid-box`，pdf 用 `.cip-canvas-box`；切 renderer/附件/卡/active/卸载前保存旧宿主再恢复新宿主；chat 上下文不建内层滚动记忆。
- `BoardCanvas.vue`：仅 `deleteSelected()` 循环补 `forgetCardRenderState(cardId)`（与 `onCardRemove` 对齐，2 行）。

### 2.1 定向测试（实际运行）

- `vue-tsc --noEmit`：0 错。
- `src/composables/__tests__/phase3b-closeout-reading-position.test.ts`：13/13（宿主分桶、板隔离/清理、0/100/350/mid/bottom 往返、scrollHeight=0 不覆盖、缩高限高、用户接管、延迟布局/图片 load、normal↔reading 分桶、编辑态不读写、dispose 释放监听）。
- `src/components/interactive/__tests__/phase3b-closeout-reading-card.test.ts`：6/6（真实 BoardCard 挂载：真实 scroll 事件→entry→卸载→重挂载延迟布局恢复；reading host 分桶；编辑态不覆盖；删除/跨板不写；切板同 ID 不泄漏；同板换卡各恢复）。
- 既有相邻：`phase3b-lead-view-state.test.ts` 2/2、`phase3b-e-card-remount.test.ts` 3/3、`CardInlinePreview.test.ts`、`scroll-board-viewport.test.ts` 13/13 全过。

### 2.2 真实浏览器（Edge/Chromium headless，真实生产构建，真实 wheel，隔离内存 fixture；非 Tauri WebView2）

脚本：`docs/performance/phase3b-data/scripts/phase3b_b_closeout_browser.py`（动态本地端口，同源 fixture；未硬编码 8734/8746/8738）。

**T（worktree dist = R2+R3 最新，`b-result-T3.json`）**：
- 15/15 行 pass；有效非零目标全部误差 0 CSS px：
  - b02 Markdown 成果卡（reading host=`body-reading`）：真实 wheel 到 0 / 100 / 350 / 375(mid) / 750(bottom)；每次真实 wheel 缩到 0.36–0.43（`domHasCard=false`，lite painted=13）再放大到 0.58–0.68 重挂载，恢复 0/100/350/375/750，误差 0。
  - b00 长正文卡（normal host=`body`）：0 / 100 / 460 / 1902(mid) 恢复误差 0（350 行 wheel 实际到 460，按实测值验证）。
  - b01 含标题文字卡（reading host）：0 / 100 / 350 误差 0。
  - b03 代码卡：0 / 350 误差 0（100 行 wheel 未推进，不计有效）。
- 查看全部→重新定位：真实点击 `[data-im="view-all"]`（clicked=true，scale 1.016→0.663，13 卡在 DOM），locate-card 后 b02 scrollTop 600→600，误差 0。
- 跨板隔离（真实 `store.selectBoard` 切到 board2 再切回）：board2 起始 0（未继承 board1 的 600）；board2 滚到 160 后切回 board1 得 0（未继承 160）；isolation pass=true。注：Lead 的 `boardViewState.setBoard` 设计为切板清空临时状态，因此切回原板从顶部开始，不保留跨板会话位置。
- 页面错误 0；fixture 保存写 0。

**S 基线（`build/S`，`b-result-S.json`）红证据**：
- b02：100→0（err 100）、460→0（err 460）、375→0（err 375）、750→0（err 750）；b00：100→0、350→0、1902→0；b01：100→0、350→0；仅 0 值 trivially pass。即 S 在 lite→full 重挂载后阅读位置全部丢失为 0。

## 3. R3 设计（标题分区与轻量视觉）

- `textTexture.ts`：新增 `CardVisualRegion='header'|'body'|'footer'`、`TextTextureSource`（card-title/file-name/heading/paragraph/list/quote/code/code-language/link/table/empty-hint/footer-status）、`TextTextureLine.region/source/headingLevel`（region 可选仅为兼容既有手写 fixture；builder 必填，painter 缺失时按几何回退，绝不只看 role）。
- `cardVisualModel.ts`：显式 headerRaw/bodyRaw/footer；头部标题固定 y=CARD_PAD 标 region=header/source=card-title 或 file-name；Markdown h1/h2/h3 标 role=title 但 region=body/source=heading/headingLevel；删除 S 的 dead `rawLine(metaText)`（未 push 且虚构 kind+日期），footer 只在真实 hidden/folded/bookmarked 事实存在时生成（与完整 Vue `.card-meta` statusText 一致）；文件卡无正文时不编造说明/状态；快照新增 `regions{card,header,body,footer,padding}` 与 `footer`，保留 `bodyTop` 兼容。
- `cardPainter.ts`：`resolveVisualRegions`/`regionOfLine`；`drawCard` 分层：外 save → roundRect 裁切 → 背景 → 图片(contain, save/clip/drawImage/restore+finally) → header(save+rect clip/draw/restore) → body(save+clipBody/draw/restore) → footer(独立 clip/draw/restore) → frame(evenodd, hover/selected accent, reply link, hidden alpha .55 后恢复 1) → restore；每层 try/finally 保证 save/restore 成对；标题不再被 bodyTop 裁掉，正文不盖页脚，图片先于文字绘制且文字始终后绘；`drawLine` 保留 textDetail 方向（title 3.4–6.6 / body 3.6–7.6 / meta 4.0–7.8），header 标题始终 title voice，overview 仅 role=title 或 header 标题保留真实文字与 ≥0.42 floor；未改 `textDetail`/`resolveCardTier`/`smoothstep` 公式与阈值。

### 3.1 定向测试（实际运行）

- `phase3b-closeout-painter-regions.test.ts`：9/9（文件卡 360x220 标题 header 区域/无虚构正文/无虚构 footer；header title vs Markdown h1/h2 vs 文件名 vs footer 状态；折叠只保留标题；footer 真实事实；header 标题在 header clip 内、不在 body clip；绘制顺序 background→image→header→body(clip)→footer→frame；save/restore 平衡；body 不画进 footer；legacy 手写快照几何回退；14px 圆角/reply link/选中 accent/hidden alpha .55）。
- `phase3b-closeout-title-visibility.test.ts`：7/7（textDetail 阈值方向；resolveCardTier 55↔45/40↔25/20↔15 滞回与 30 次往返；文件标题在 150…10% 每档真实绘制/overview floor；长正文标题/正文/footer clip；图片 contain 且标题在图片之后；frame 几何连续；轻量不虚构文件正文）。
- 既有相邻：`phase3b-b2-painter`、`phase3b-b2-visual-cache`、`phase3b-e-lod-painter`、`phase3b-b2-lod-geometry`、`phase3b-e-lite-layer` 共 6 文件 66 测试全过。

### 3.2 真实浏览器视觉证据

脚本：`docs/performance/phase3b-data/scripts/phase3b_b_r3_visual.py`（真实生产构建 + 隔离 fixture + 真实截图；每档记录 DOM 卡状态、Canvas fillText/drawImage 调用、真实像素采样）。

**T worktree dist（`raw/b-r3-T/b-visual-T.json`，63 张 PNG）**：
- 40 个精确视图：board 15 档（150/100/75/60/55/50/45/44/40/35/30/25/20/15/10）+ headed 12 档（≥25）+ image 12 档（≥25）+ 查看全部（真实点击 `[data-im=view-all]`，scale 0.6425，13 卡全在 DOM，lite 0）。
- ≥45%：完整 Vue 卡（lite painted 0）；≤44%：轻量 Canvas（painted 13，fillText 20–120 条，drawImage 1 张真实图片）；0 页面错误（仅 fixture 附件字段不全的 console 提示）。
- 16 张阈值交接：55/50/45 full；44/40/35/30/25/20/15/10 lite；60→44→60、40→25→40、20→15→20 成对；每张 lite 截图 13 卡均有绘制，无空白帧。
- 真实像素采样（board 视图，真实截图内卡片区域）：PDF 文件卡 b05 顶部标题带非背景像素在 44% 643、40% 702、35% 623、30% 437、25% 327、20% 205、15% 137、10% 78（S 缺陷为标题被裁空）；图片卡 b06 彩色像素 44% 14773、40% 11964、25% 4577、15% 1612、10% 788（图片持续）；b01/b02 顶部标题带每档均有非背景像素。
- 已实际 `read_image` 读图：T-board-100（真实应用：文字卡/含标题卡/成果卡/代码块/列表引用/PDF 文件卡/图片卡/未关联文件卡/折叠/选中/分组连线）、T-board-055（full Vue）、T-board-044（lite：标题“讨论标题/关键标题/Projects-2026-QIO.pdf/diagram.png/未关联的会议记录.docx/missing-archive.zip/混合结构/短结果/折叠标题”均可见，图片卡蓝橙图持续、选中玫红框、组框/连线在）、T-headed-040（40% lite 标题可辨、图片持续）、T-board-025 及放大 crop（25%：标题为较粗 text-strong 纹理条，正文较细条，图片持续，选中/组框正常）、T-board-015 crop（15% overview：各卡顶部真实标题文字可辨 + 正文纹理条，图片完整）、T-viewall（全部 13 卡含折叠/隐藏/选中/分组/连线/图片/缺失文件均可见）。

**最终集成 T（`build/T`，`raw/b-r3-T-key` + `raw/b-r3-T-cont`）**：
- 关键帧：board-044、board-025、image-025、board-015、headed-040、viewall（scale 0.6590，lite 0）+ 6 张阈值交接（45↔44、40↔25、20↔15）+ 4 帧连续真实 wheel 缩放（0.874→0.583→0.389→0.259；0.389 起 lite 12 + 选中卡 pinned full 1）。
- 已读 `Tkey-board-044.png`：与 worktree T 一致，标题/图片/选中/组框/连线正常；选中卡因 pinned 保持完整 Vue，其余 12 卡轻量绘制。

**S 基线（`build/S`，`raw/b-r3-S`，quick 模式 9 档 + 6 交接 + 4 连续帧）**：
- 与 T 同一 fixture/视图：S 在 40% 时 b05（PDF 文件卡）顶部标题带非背景像素仅 350（T 702）、25% 207（T 327）、15% 92（T 137）、10% 21（T 78）；S 的 b05 顶部只剩被 bodyTop 裁剩的细线/底边，文件名标题不可见；T 同位置为完整标题条/文字。
- 已读 `S-board-040.png` 与 `S-board-025-crop.png`：S 的 PDF/未关联/缺失文件卡顶部空白或仅细线，T 对应位置可见“Projects-2026-QIO.pdf / 未关联的会议记录.docx / missing-archive.zip”标题；S 的 b01 顶部标题带像素 1862@40% 与 T 1858 接近（因 S 把 body 内 Markdown 标题当 title 绘制），但 S 文件卡标题被裁是明确红证据。
- S 连续帧 0.874→0.583→0.389→0.259（0.389 起 lite 13）；T 连续帧 0.874→0.583→0.389→0.259（0.389 起 lite 12 + 选中卡 pinned full 1，因 Lead 集成 R1/R5 后 pinned 行为）。

## 4. 复现/修复后证据索引（共享输出目录，未提交大文件）

- `D:\qio-dev\QIO_Phase3B_Closeout\raw\b-r2-T\b-result-T3.json`（T R2 15 行）、`b-result-T.json`（首轮）、`b-result-S.json`（S 红证据）。
- `D:\qio-dev\QIO_Phase3B_Closeout\raw\b-r3-T\b-visual-T.json` + `shots\`（63 PNG）+ `sheet-*.png`；`raw\b-r3-T-cont\`（4 连续帧）；`raw\b-r3-T-key\`（最终集成 T 关键帧 15 PNG + JSON）；`raw\b-r3-S\`（S quick 21 PNG + JSON + sheet）。
- `D:\qio-dev\QIO_Phase3B_Closeout\raw\b-evidence\crops\`（由真实截图裁剪放大的读图辅助，不替代原图）。
- 日志：`raw\b-evidence\r2-T3.log`、`r2-S.log`、`r3-T.log`、`r3-T-key.log`、`r3-T-cont.log`、`r3-S.log`。
- 脚本（已提交仓库）：`docs/performance/phase3b-data/scripts/phase3b_b_closeout_browser.py`、`phase3b_b_r3_visual.py`。


## 5. 已知边界 / 未验证

- 浏览器证据为 Edge/Chromium headless（真实生产构建 + 真实 wheel/点击/截图），**不是** Windows Tauri WebView2 桌面；桌面实测由 Agent F/Lead 负责。
- 25%/20% 时标题按原 `textDetail` 方向退为强纹理条（非可读字形），15%/10% overview 恢复真实标题文字（floor 0.42）；这是保留原方向的结果，验收若要求 25% 可读字形需另行调整 titleDetail min/max。
- 连续缩放帧为 4 帧（每 3 个 wheel 采样一次，87%→26%），不是逐帧录屏；精确 15 档截图已覆盖全部比例。
- 跨板返回原板从顶部开始（Lead `boardViewState.setBoard` 清空临时状态的设计）；已验证不向另一板泄漏。
- 未做真实 Tauri Release 构建/桌面 WebView2/正式性能采集/60 分钟耐久（由 Lead/F 负责）；未运行全量 Vitest/pytest/CI。
- fixture 的附件状态字段不全导致截图右上角“问题 N”徽标与 PDF 卡红字提示，属夹具噪声，不影响标题/图片/边框观察。
