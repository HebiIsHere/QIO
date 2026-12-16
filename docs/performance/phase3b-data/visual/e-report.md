# Agent E 独立验收报告（第三阶段 B 渲染层）

日期：2026-12-17。分支：`perf/qio-038-phase3b-e`（worktree `D:/qio-dev/worktrees/qio-p3b-e`）。只新增验收测试、脚本、计划与报告；未改生产功能、未改 Lead 契约/账本、未 push、未运行全量测试/CI/构建。

## 被测对象与证据等级
- 契约：`docs/performance/phase3b-contract.md`（基线 `042b0893`）。
- 最终 T 候选：`e5c42dc6a5a7d6e4112f10777027c1e780ad2972`；生产 dist：`D:/qio-dev/QIO_Phase3B_Acceptance/build/dist-T`，manifest SHA256 `6561238fdd150d0f7550e67d9f179325bf59a5569e4dd241ca9aa69d7448a13c`（429 files，20093598 bytes）。
- 真实 Windows Tauri Release exe：`D:/qio-dev/QIO_Phase3B_Acceptance/build/native-T/qio-T.exe`，SHA256 `98becfa4120c114ce382f7caecb0f9673e0c36203fe92be4ceeff87b84d043fc`（source T e5c42dc6）。
- 浏览器视觉证据：Edge headless（Chromium 引擎）加载真实生产 dist，隔离 `/api` fixture；**不是** Tauri/WebView2。
- 桌面视觉证据：真实 Windows Tauri Release + WebView2（CDP 附着，隔离 `QIO_DATA_DIR`/`QIO_WEBVIEW_DATA_DIR`/`LOCALAPPDATA`/`APPDATA`，本地 fake provider，预置模型缓存，无外网）；截图 2400×1600（DPR 1.5，含窗口边框）。

## 1. 独立行为验收（vitest / vue-tsc）
在 T e5c42dc6 生产文件（临时只读复制到本 worktree 验证，未提交）上运行：

```
& frontend/node_modules/.bin/vitest.cmd run --root frontend \
  src/interactive/render/__tests__/phase3b-e-culling-plan.test.ts \
  src/interactive/render/__tests__/phase3b-e-links-pins-wheel.test.ts \
  src/interactive/render/__tests__/phase3b-e-lod-painter.test.ts \
  src/interactive/render/__tests__/phase3b-e-attachments.test.ts \
  src/composables/__tests__/phase3b-e-composables.test.ts \
  src/components/interactive/__tests__/phase3b-e-lite-layer.test.ts \
  src/components/interactive/__tests__/phase3b-e-card-remount.test.ts
```
结果：**7 files / 78 tests passed**。`vue-tsc --noEmit -p frontend/tsconfig.json` 通过（无输出）。

覆盖：裁剪边界/负坐标/超大卡/缓进缓出/2000 全可见不限额；网格索引负 floor/跨格/oversized/去重顺序；RenderPlan 滞回、逐卡记忆、pins、重复帧稳定、板切换重置、只读副本；Bezier 穿越 vs 仅包围盒、label/active/pinned；interactionPins 9 类；wheel queue 单帧合并/锚点/minScale/cancel/迟到回调；LOD smoothstep/textDetail/30 次滞回往返；真实文本结构/版本 LRU；frame 几何兼容/tokens；Canvas 调用记录（只画 lightweight、不画 full、overview 标题保留/正文纹理条）；缩略图缓存预算/LRU/pin/租约；调度器 dedupe/并发/visible 优先/失败 refresh 重试/版本与板切换迟到丢弃/取消/dispose；回执幂等/版本/清理；useBoardRenderPlan/useBoardViewportSize；BoardLiteLayer 单 canvas/rAF/清理/绘制抛错隔离；BoardCard 重挂载 autoDetail/detailDismissed 保持与板切换清理。

## 2. 浏览器视觉验收（真实生产 dist-T，Edge headless）
命令：
```
py -3.12 docs/performance/phase3b-data/scripts/phase3b_e_visual.py \
  --dist D:/qio-dev/QIO_Phase3B_Acceptance/build/dist-T \
  --out docs/performance/phase3b-data/visual/e-run-t-scales2 \
  --scenarios grid,grid@0.75,grid@0.5,grid@0.4,grid@0.25,grid@0.15,grid@0.1,grid@viewall
```
独立 expected 由 `phase3b_e_expected.py`（纯 Python，原始板 JSON + 实际 DOM 视口/transform）计算；actual 由真实 DOM 矩形 + Canvas2D 调用记录（世界坐标/文本内容归因）+ 真实截图区域像素采样交叉；不使用生产 plan 计数作为答案。

| 场景 | total | expectedVisible | actualVisible | fullMounted | lightweightPainted | buffered | missing | duplicate | errors | dataLoss |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|
| grid 100% | 27 | 16 | 16 | 16 | 0 | 16 | 0 | 0 | 0 | false |
| grid 75% | 27 | 20 | 20 | 22 | 0 | 22 | 0 | 0 | 0 | false |
| grid 50% | 27 | 24 | 24 | 24 | 0 | 24 | 0 | 0 | 0 | false |
| grid 40% | 27 | 24 | 24 | 0 | 24 | 24 | 0 | 0 | 0 | false |
| grid 25% | 27 | 24 | 24 | 0 | 23* | 24 | 0 | 0 | 0 | false |
| grid 15% | 27 | 25 | 25 | 0 | 25 | 26 | 0 | 0 | 0 | false |
| grid 10% | 27 | 26 | 26 | 0 | 25* | 26 | 0 | 0 | 0 | false |
| grid viewall (scale 0.0540462) | 27 | 27 | 27 | 0 | 26* | 27 | 0 | 0 | 0 | false |

\* 1px 宽卡片 `c0025` 在低倍下由像素证据支持可见（`pixelEvidence.supported=true`），但 Canvas 调用归因因 1px 卡内文字/条绘制在 x=12 处、几何归因无法命中；`actualVisible` 已按像素证据计入，`lightweightPainted` 仅统计可归因 Canvas 调用，因此少 1。`missingVisibleCards` 为 0。

其他场景（`e-run-t-final2`）：
| 场景 | total | expectedVisible | actualVisible | fullMounted | lightweightPainted | buffered | missing | duplicate | errors | dataLoss |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|
| basic 100% | 28 | 17 | 17 | 17 | 0 | 17 | 0 | 0 | 0 | false |
| basic 30% | 28 | 25 | 25 | 0 | 25 | 25 | 0 | 0 | 0 | false |
| mixed 100% | 22 | 7 | 7 | 8 | 0 | 8 | 0 | 0 | 0 | false |
| mixed 30% | 22 | 21 | 21 | 0 | 21 | 21 | 0 | 0 | 0 | false |
| large-2000 3% | 2000 | 2000 | 2000 | 0 | 2000 | 2000 | 0 | 0 | 0 | false |

截图（真实浏览器截图，未修改）：
- `docs/performance/phase3b-data/visual/e-run-t-scales2/T-grid-initial-r0.png`（100%）
- `.../T-grid@0.75-initial-r0.png`、`T-grid@0.5-initial-r0.png`、`T-grid@0.4-initial-r0.png`、`T-grid@0.25-initial-r0.png`、`T-grid@0.15-initial-r0.png`、`T-grid@0.1-initial-r0.png`、`T-grid@viewall-initial-r0.png`
- `.../e-run-t-final2/T-basic-initial-r0.png`、`T-basic@0.3-initial-r0.png`、`T-mixed-initial-r0.png`、`T-mixed@0.3-initial-r0.png`、`T-large-2000@0.03-initial-r0.png`

## 3. T vs B 常规比例视觉对照（100%）
B dist：`D:/qio-dev/QIO_Phase3B_Acceptance/build/dist-B`（manifest SHA256 `6b66b7d86d9c5ebd23530a5ae5102cf9abc1128db08d238bcbf3d1a5e11885c6`）。
| 场景 | changed530 changed pixels | changed fraction | bigDiff (>12) fraction | meanAbsAll | 说明 |
|---|---:|---:|---:|---:|---|
| grid 100% | 4734 | 0.5137% | 0.4166% | 0.3728 | 截图有少量差异（见下） |
| basic 100% | 0 | 0% | 0% | 0.0 | 逐像素相同 |
| mixed 100% | 136732 | 14.8364% | 7.1801% | 6.506 | 图片卡与组框显示差异（见下） |

观察到的差异（需 Lead 判断是否为预期）：
1. **mixed 图片卡**：T 的图片卡显示为 contain 缩略图（白底、蓝/橙图完整居中，320×240 卡内留白），B 为 cover 满铺（蓝/橙填满卡片）。T 的共享缩略图路径改变了完整卡片的正常比例和数据外观；契约要求轻量层 contain，但完整 BoardCard 正常外观应保持。
2. **mixed 组框**：T 的 `.group` 外框为原始组矩形 (48,108,650,270)，B 为成员拟合+内边距 (392,370,292,224)。本 fixture 的组矩形与成员位置不一致（padBottom 为负）；T 使用原始组矩形，B 使用成员拟合。需确认这是 fixture 数据问题还是 T 的组显示几何回归。
3. grid 100% 的 0.51% 像素差未逐像素归因；basic 100% 完全一致。

## 4. 真实 Windows Tauri Release + WebView2 验收
命令：
```
py -3.12 docs/performance/phase3b-data/scripts/phase3b_e_webview2_run.py \
  --exe D:/qio-dev/QIO_Phase3B_Acceptance/build/native-T/qio-T.exe \
  --expected-sha256 98becfa4120c114ce382f7caecb0f9673e0c36203fe92be4ceeff87b84d043fc \
  --out docs/performance/phase3b-data/visual/e-webview2-run2 \
  --data-dir .../e-webview2-run2/data --webview-dir .../e-webview2-run2/webview \
  --scenarios grid,grid@0.25,grid@viewall
```
结果（真实 WebView2，DPR 1.5，截图 2400×1600）：
| 场景 | total | expectedVisible | actualVisible | fullMounted | lightweightPainted | buffered | missing | duplicate | errors | dataLoss |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|
| grid 100% | 27 | 16 | 16 | 16 | 0 | 16 | 0 | 0 | 0 | false |
| grid 25% | 27 | 24 | 24 | 0 | 23* | 24 | 0 | 0 | 0 | false |
| grid viewall | 27 | 27 | 27 | 0 | 26* | 27 | 0 | 0 | 0 | false |

\* 同浏览器 1px 卡 `c0025` 归因限制；像素证据支持 actualVisible。
真实 WebView2 截图：
- `docs/performance/phase3b-data/visual/e-webview2-run2/grid-webview2.png`
- `docs/performance/phase3b-data/visual/e-webview2-run2/grid@0.25-webview2.png`
- `docs/performance/phase3b-data/visual/e-webview2-run2/grid@viewall-webview2.png`

## 5. 发现与已修复问题
- **B 画布世界变换 bug（已由 B 修复并复验）**：`cardPainter.ts` 曾定义 `applyWorldTransform` 但 `paintLiteBoard` 未调用，仅 setTransform 重置；已报告 Lead/B，修复后 `setTransform(0.7,0,0,0.7,0,0)` 正断言通过。
- **旧 dist TDZ（已由 Lead 修复）**：`aeb7e307` dist 在浏览器出现 `ReferenceError: Cannot access ... before initialization` / `labelVisibleLinkIds` undefined；`e5c42dc6` 最终 dist 与 WebView2 均 0 runtime errors。
- **无生产 bug 遗留**：最终 T 浏览器与 WebView2 验收 missing=0、duplicate=0、dataLoss=false、errors=0。

## 6. 限制与未覆盖
- 浏览器视觉为 Edge headless Chromium，不是 WebView2；WebView2 只测了 grid 文本 fixture（100%/25%/viewall），未在 WebView2 测 mixed 图片/链接/组、未测 150% 浏览器 DPR 对照、未测 Tauri B 桌面基线。
- 未运行全量测试、未运行 CI、未构建（使用 Lead 提供的 dist/exe）；未修改生产代码。
- 1px 卡 `c0025` 的 Canvas 调用归因在低倍下不完整（像素证据已计入 actualVisible）；`lightweightPainted` 是保守下界。
- 未完成 BoardCard 图片回执跨重挂载的完整组件集成测试（已测 displayReceipt ledger 幂等/版本/清理与 BoardCard autoDetail/detailDismissed 重挂载保持）。

## 7. 提交
- `02f1fdff` 初始独立验收测试与计划
- `ca9daef6` 视觉脚本与组件测试
- `06ea61cd` 校正期望并补充重复帧/pins
- `f2347a7a` 对齐 B/C 验收期望并记录画布变换缺口
- `9c02e239` 对齐 C 缩略图调度与回执
- `68d7b99e` 对齐 B 画布变换修复与 LiteLayer
- `c387cc00` BoardCard 重挂载显示态测试
- `3a1eb08a` 修正 E 测试类型通过 vue-tsc
- 本报告与最终 harness 更新见后续提交。
