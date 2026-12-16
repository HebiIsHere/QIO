# Agent E 独立验收计划（第三阶段 B render plan / Lite 图层）

职责：只新增验收测试、独立视觉/行为 harness、证据与报告；不改生产功能、不修生产 bug、不改 Lead 的契约/账本。分支 `perf/qio-038-phase3b-e`，基线 `042b0893`（契约冻结提交）。

## 依据与独立性
- 依据：冻结契约 `docs/performance/phase3b-contract.md`（Agent E / 公共类型 / A–D 接口）。
- 透明性：测试与 harness 不导入生产裁剪/索引/计划模块来计算期望值。期望可见集合由原始板数据 + 独立视口/缩放/缓冲常数计算（几何正面积交集；enter 160 / exit 260 屏幕像素；full 阈值 .45/.55）。
- 行为测试在 `frontend/src/interactive/render/__tests__/phase3b-e-*.test.ts` 与 `frontend/src/composables/__tests__/phase3b-e-*.test.ts`。它们导入冻结契约声明的目标模块；T 集成前因模块不存在而红（预期），不是绕过契约的 skip。

## 已交付的独立行为验收（先于生产集成编写）
| 文件 | 覆盖 |
|---|---|
| `phase3b-e-culling-plan.test.ts` | 裁剪常量与缓冲数学；负坐标/贴边/退化几何/部分进入/超大覆盖；pins；scale<1 与查看全部 0.02 不 clamp；全 2000 可见不限额；网格负 floor/跨格/宽松 maxCells 走 oversized/去重/插入顺序/remove/update/clear/rectsEqual；RenderPlan 滞回、逐卡记忆、pin full、板切换重置、只读集合、groups/links 输出 |
| `phase3b-e-links-pins-wheel.test.ts` | 三次曲线保守包围、独立控制点采样参照的穿越/纯包围盒误报；label 入视口/pad；active/pinned；去重与输入顺序；interactionPins 9 类/非法 id/清理/并集；wheel queue 同帧累积单 setView、每输入锚点、minScale、flush、cancel、幂等 dispose、迟到回调 |
| `phase3b-e-lod-painter.test.ts` | smoothstep/textDetail/titleDetail/textureHeight；全阈值与 30 次滞回往返；真实 Markdown/text doc 结构的多 role 行；不同长度与空卡；版本（文本/尺寸/kind/meta/附件/折叠）与 LRU；frame 几何兼容；tokens 由 CSS 读；真实 BoardCard 文字渲染的 Canvas 调用、accent 选中差、纹理/alpha、不画 full；pickLiteCard；measurer |
| `phase3b-e-attachments.test.ts` | 缩略图档位/预算/LRU/pin/字节上限/重复 put/隔离/清理；回执幂等/版本/forget/clear；调度器仅 file+PNG、懒请求、dedupe、并发上限、visible 优先、失败重试、版本/板切换/取消/dispose 的迟到结果丢弃 |

计划中另含（待 T 接口确认/追加）：useBoardRenderPlan 的 board switch/dispose、useBoardViewportSize 的 rAF 合并与不测量约束、BoardLiteLayer 的单一 canvas/rAF 合并清理、BoardCard 重挂载状态保持（focus/board switch/destroy late result）。行为测试使用生产冻结的导出表面；实现内部的 counter 不作为期望或证据。

## 独立视觉验收 harness（`docs/performance/phase3b-data/scripts/phase3b_e_*`）
1. **`phase3b_e_expected.py`**：从原始板 JSON 与 viewport 几何独立计算 expectedVisible / expectedBuffered / expectedFull / expectedLite / groups / links；不导入生产 TS 裁剪。
2. **`phase3b_e_visual.py`**：静态生产 `frontend/dist` 起本地服务，Chromium（Edge，Windows）打开真实生产页面，使用隔离 API 数据（仅测试用本地数据，不接用户库）；读取真实截图 PNG、真实 Canvas 像素、DOM 卡片框，并把记录拆成：
   - totalCards（业务原始总卡）
   - expectedVisibleCards（独立几何）
   - actualVisibleCards（原始数据 ∩ viewport 几何 + DOM/Screenshot 交叉）
   - fullMountedCards（`article[data-im=card]` 与 Canvas Lite 互斥；仅 DOM 计数不被当作全部证据）
   - lightweightPaintedCards（Canvas 像素非空白 + Canvas drawImage/fillText 调用记录，以及 `data-im=board-lite-canvas` 存在）
   - bufferedCards（按独立滞回状态机建模；同时对照 DOM+Canvas 实际挂载/绘制集合）
   - missingVisibleCards / duplicateVisibleCards（按 id 集合差；重复 DOM、重复 Canvas 层）
   - data-loss（原始业务集合/顺序/字段与提交载荷/前后快照比对）
3. **截图/像素/Canvas 交叉**：每场景保存未修改的原始截图，采样独立比较（非内部计数器）：卡片区域与纯背景像素差、颜色/文字存在、整屏像素 diff。B=940f95fd 与 T 的 100% 常规比例对照；50/40/25 及查看全部（例如 15/10/5%/更小）与阈值往返：100→25→100、100→viewAll→100、60→40→60、30→20→30。
4. **100/150% 视觉对照**：100% DPR 与 Windows 150% 缩放（DPR 或浏览器 zoom 等效须明确记录；优先 Windows 真实 DPR 设置，不能冒充时记录实际 DPR）。
5. **文字/标题/图片/选中/连线**：低倍标题可辨、正文纹理来自真实快照；已就绪图片用真实本地合成附件；选中卡 accent 在 Canvas 可辨；可见连线 SVG 与 active/pinned。
6. **标明证据等级**：浏览器（Edge headless，同一 Chromium 内核新引擎）产物与 Windows Tauri Release+WebView2 截图严格分开。所有截图路径在 `visual/e-report.md` 标注能否真实 WebView2；仅浏览器时不得称为桌面 WebView2。

## 报告纪律
- 不凭生产 plan 的可见/缓冲计数当唯一证据；所有验收数字同时给独立几何和真实 DOM/Canvas/截图交叉。
- 不改生产 bug：发现差异只写最小复现与失败项到 `visual/e-report.md`，回报 Lead。
- 不运行全量测试、不运行 CI、不构建/不 push；本分支只做使能脚本与已合入后的定向 vitest / `vue-tsc --noEmit`。
- 临时结果在本地 gitignored 或自有 worktree 内，不入生产源码；提交带 `[skip ci]`。

## 状态
- 2026-12-17：已写行为验收 tests 和本计划；等待 Lead 集成 T，再按其可用 SHA/制品运行并填报告。
## 追加交付（2026-12-17）
- `frontend/src/composables/__tests__/phase3b-e-composables.test.ts`：useBoardRenderPlan 同步响应/切板清 tier/bufferedGroupIds/清理；useBoardViewportSize 初次量、rAF 合并、visibility/DPR/element ref、滚轮不测量、dispose 清理。
- `frontend/src/components/interactive/__tests__/phase3b-e-lite-layer.test.ts`：BoardLiteLayer 单 canvas/aria-hidden/pointer-events、只画 lightweight 不画 full、真实文字 Canvas 记录、rAF 合并、卸载退订与取消、绘制抛错不崩。
- `scripts/phase3b_e_visual.py`：真实生产 dist 的 Edge/Chromium 浏览器验收（隔离 /api fixture、真实截图、PIL 像素统计、Canvas2D 调用记录、DOM 矩形、独立 expected、data-loss、B/T 像素 diff）；证据等级明确为 browser-edge-headless，不是 WebView2。
- `scripts/phase3b_e_webview2.py`：真实 Tauri Release+WebView2 CDP 附着验收（需 Lead 提供运行中的 exe/CDP 端口；用 Tauri IPC backend_info 的临时 token 在内存中 seed 隔离板，截图/Canvas/DOM/后端回读数据丢失检查）。
- 基线 B 冒烟（`visual/e-smoke-b`，仅校准 harness）：B 无 LiteLayer，legacyFullMode=true，28/28 全量挂载，Canvas 0；expectedVisible=16，DOM 可见 17（含部分进入/边界差异），missing=0，dataLoss=false。B 结果不作为 T 失败。
