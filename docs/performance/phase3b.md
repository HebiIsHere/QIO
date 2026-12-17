# QIO 0.3.8 第三阶段 B：互动板视口裁剪、动态细节与大规模板面性能

> 状态：第三阶段 B 首轮报告保留为历史记录（其中 T 指首轮候选 d5cc6d19，不是本轮最终 T）。本轮收尾修复与最终 T=584a4f87 的结论见 [phase3b-closeout.md](phase3b-closeout.md)；2026-12-17 最终轻量化收尾（T=89f66129）见 [phase3b-final.md](phase3b-final.md)。R7 Windows D0–D5 正式矩阵、R8 最终 T 60 分钟耐久与最终 T 正式性能矩阵未完成，未完成项如实标注；这些完整矩阵/长时耐久已由最终轻量化范围主动取消，不再阻塞结束。

## 1. 范围与基线

- 基线 B：`940f95fd2779a7eab06fac6c712c61b68ed4c18a`（`origin/perf/qio-038-phase3a`，第三阶段 A 最终 HEAD；产品源码与 A 受测 `c9cd5f84` 无差异）。
- 目标分支：`perf/qio-038-phase3b`。
- 最终 T 源码：`d5cc6d190e27d30683f9b7a8c01caa1b9aef605b`（在 `6c017024` 基础上新增空间索引接入与 render plan 只读 Set 修复；F 的正式数据测于 `6c017024`，作为最终 T 的候选参考）。
- 只改前端渲染层；未改后端业务代码、数据库结构、保存协议、模型提示词、意图识别、板面提交、话题切换、记忆规则、全局设计令牌、依赖锁文件或 CI。
- 未运行全量测试、未运行完整 CI、未手动触发 workflow、未合并 main、未发布版本。

## 2. 实现结构

### 2.1 视口裁剪与空间索引

- 完整业务集合 `liveCards / renderedCards / displayCards / displayGroups / linkGeometry / selection / includedCardIds` 保持原语义与顺序；`BoardRenderPlan` 只决定挂载与绘制。
- `viewportCulling.ts`：进入预留 160 CSS px、离开预留 260 CSS px，按 `safeScale` 转世界单位，不限制最小缩放；支持负坐标、部分进入、超大对象、pins。
- `spatialIndex.ts`：二维网格（512 单元、最多 64 格/对象，超出进 oversized 集合），负坐标 floor、跨格、去重、插入顺序、update/remove/clear。
- `renderPlan.ts` 与 `useBoardRenderPlan.ts`：按 boardId 隔离的滞回 tracker；full/lite 阈值 0.45/0.55，pins 始终 full；输出 visible/buffered/full/lightweight/pinned 卡片集合、visibleGroupIds、visibleLinkIds。
- `BoardCanvas.vue` 只挂载 `fullCardIds` 对应的 BoardCard；组框按缓冲组集合挂载；连线按曲线/标签裁剪结果过滤；锚点/尺寸把手只对缓冲/固定卡挂载。
- `BoardCanvas.vue` 维护增量网格索引：仅几何变化时 update 受影响对象，平移/缩放只查询 exit 区域；render plan 候选卡片来自索引查询结果加 pins，不再每次扫描全量卡片。

### 2.2 动态细节（LOD）与文字纹理

- `cardLod.ts`：`smoothstep`、`textDetail`（title/meta/body 屏幕字号连续过渡）、`resolveCardTier`（full/compact/texture/overview；overview 进入 ≤0.15、保留到 0.20、严格 >0.20 才离开）。
- `cardVisualModel.ts` + `textTexture.ts` + `visualCache.ts`：真实文字卡 `docFromCard/parseDocText`（meta.doc → meta.docText → content）；成果卡复用 remark/GFM AST 提取标题/段落/列表/表格/引用/代码/链接，不构建 HTML；文件/旧 code/url 保留真实标题与元信息；快照版本覆盖内容/尺寸/kind/附件 id/version 等，有界 LRU。
- `cardPainter.ts` + `BoardLiteLayer.vue`：每板唯一共享 Canvas2D（`data-im=board-lite-canvas`），透明、`pointer-events:none`、aria-hidden；世界变换 `dpr*scale` + view 平移；真实文字透明度与同位置纹理条交叉淡出；标题在 overview 仍保留可辨层级；真实图片 provider source 以 contain 绘制；选中/悬停/高亮用 accent 等令牌；不画假按钮。
- `cardFrameGeometry.ts`：从 BoardCard 抽取既有 evenodd 环带路径（右下角 1→3px 渐粗），BoardCard 原导出兼容；painter 缓存 Path2D/路径字符串。

### 2.3 图片与附件资源

- `thumbnailCache.ts`：有界字节预算（默认 32 MiB）、引用计数租约、LRU 非 pinned 淘汰、仍被引用不 close、重复 put/失效/板隔离。
- `attachmentScheduler.ts`：`createThumbnailProvider` 按 boardId+attachmentId+attachmentVersion+resolutionTier 缓存；inflight 合并、visible 优先、并发解码上限、切板 generation/abort/丢弃迟到结果、失败可重试；优先 createImageBitmap/OffscreenCanvas/drawImage，WebView2 不支持时 HTMLImageElement+objectURL+canvas fallback；close/revoke 清理。
- 图片身份只用 `kind==='file'` + 既有 `attachmentPreviewPlan/attachmentIsImage/cardAttachmentId`，不用 `kind==='image'`。
- 首次访问仍需下载原始附件字节并首次解码；本轮前端缩略图不降低首次原始传输量，只降低后续重复解码/分配与显示分辨率成本。
- `displayReceipt.ts`：板级图片显示回执（boardId+cardId+attachmentId+attachmentVersion），跨 BoardCard 重挂载不重复写 `meta.display`；缩略图尺寸不写回原图尺寸；删除/切板清理。
- `CardAttachmentPreview.vue` 新增 opt-in `boardId/imageProvider/displayWidthCss/dpr/attachmentVersion`；无 boardId 的旧路径保持原行为。最终 T 撤销了完整 BoardCard 的 opt-in，保持正常比例 cover 外观；轻量层仍使用共享缩略图。

### 2.4 连线、分组、缩放路径

- `linkCulling.ts`：控制点保守包围盒 + de Casteljau 精确曲线相交；端点在视口、曲线穿过视口、标签入视口、active/pinned 均保留；`BoardLinkLayer` 可选 `visibleLabelIds` 标签裁剪（线仍保留）。
- 分组按缓冲组集合挂载；组框/标题/边缘进入视口时即使成员全在屏外也显示；收起组继续显示概览；组拖动不强制挂载全部成员。
- `useBoardViewportSize.ts`：集中缓存 clientWidth/clientHeight 与 rect.left/top；ResizeObserver、window resize、visualViewport resize、DPR matchMedia、visibilitychange、元素变化走 rAF 合并；dispose 清理。
- `wheelZoomQueue.ts`：同帧队列累积、每事件锚点、minScale、累计量；Lead 为保持既有同步可观察行为，在 `onWheel` enqueue 后立即 flush（队列原语与 rAF 合并测试保留，生产当前每事件 flush）。

### 2.5 交互保护与生命周期

- `interactionPins.ts`：editing/dragging/resizing/composing/menuOwners/pendingFocus/activePreview/connecting/conflict 九类集合；普通多选不 pin。
- BoardCanvas 维护 pin 集合：编辑/菜单/预览/冲突由 BoardCard 真实状态 watch 发出；拖拽/尺寸/建链/新卡焦点由 Canvas 手势状态发出；选中工具栏 owner 与悬停不强制全部完整组件。
- 轻量卡 pointerdown 命中：`pickLiteCard` 按轻量集合命中，提升为真实组件并沿用既有选择/拖动逻辑；双击编辑保持原行为，不复制 Demo 自动放大。
- `boardViewState.ts`：按 boardId+cardId 保存临时 `autoDetail/detailDismissed/imageDetailOpen/readingScrollTop`，不写正式板面、不排保存；切板/卸载清理。
- BoardCard 的 `autoDetailed/detailDismissed/imageDetailOpen` 已接板级临时状态；`writtenDisplayKeys` 接板级回执；`editing` 等 pin 防止编辑/输入法/菜单/预览/冲突时被裁剪卸载。
- 生命周期：BoardCanvas 卸载/切板释放 provider、回执、pins、viewState、wheel queue、viewport listeners/observer/rAF；BoardLiteLayer 卸载取消 rAF、取消 provider 订阅、清 cache/context。

## 3. 验收方法与数据来源

- 独立验收 Agent E：自有 worktree/分支，不写生产代码；行为测试与视觉 harness 独立计算预期可见集合（不复用生产裁剪结果）；真实浏览器 Edge headless 与真实 Tauri Release WebView2 分开标注。
- 独立性能 Agent F：自有 worktree/分支，不写生产代码；本轮 B 与 T 同机同口径；正式计时与截图/堆/日志/几何分开；B→T→T→B 交替；污染样本按时间戳审计排除。
- 原始大文件（堆快照、录屏、Release 二进制、SQLite、完整 raw）保留在本地 `D:/qio-dev/QIO_Phase3B_Acceptance` 与 F 自有 `.evidence`，不提交 Git；仓库保留脚本、精简摘要与代表性截图。

## 4. 实测结果

### 4.1 Lead 定向回归（最终 T 源码）

- `vue-tsc --noEmit`：exit 0。
- BoardCanvas 30/30；boardPerCardGroupLookup 5/5（窄窗断言按任务书改为验证视口内必需集合与业务数据完整）；其余 15 个旧定向文件 210/210；18 个新增模块/预览套件 228/228。
- E 独立行为验收：E 报告 78/78（在 T e5c42dc6 临时副本上）；Lead 合入后修正与冻结契约/D2/B2 不一致的测试期望，并修复 render plan 返回 Set 的运行时只读性；最终 Lead 重跑 E 套件 7 文件 77/77 通过，D2 套件 22/22 通过。
- 未运行全量测试、未运行 CI。

### 4.2 独立性能 F：B 基线（本轮实测）

- 固定可见 20、总卡 100/250/500/1000/2000：55 样本（1 预热+10 有效），0 无效；B 全量挂载 fullMounted=100/250/500/1000/2000，DOM 4,854/11,454/22,454/44,454/88,454，JS 堆 12.26/20.30/33.69/60.18/113.01 MiB，拖 591.9/768.9/1256.0/2224.5/4289.7 ms，平移 539.0/958.3/1455.1/2367.1/4113.5 ms，缩放 wall 659.4/778.8/1243.1/1707.2/2785.6 ms。
- 密度 B（1000 卡，可见 12/20/56/90/255/1000）：66 样本，污染审计后 d12 补采 10 有效；B 全量挂载 fullMounted=1000，missing/duplicate=0。
- 桌面 B smoke：真实 Tauri Release B exe `7479be5c…f12b`，100 卡、expectedVisible 20、actualVisible 20、fullMounted 100、missing/duplicate 0、pageErrors 0；隔离事故与修复见 F 报告。

### 4.3 独立性能 F：T 候选 e5c42dc6（最终 T 仅撤销完整卡缩略图 opt-in）

- 固定可见 20、总卡 100/250/500/1000/2000：55 样本 0 无效；fullMounted 恒 20、lite 0、buffered 0、missing/duplicate 0；DOM 节点恒 719（B 4,854–88,454）；JS 监听器恒 384（B 1,977–34,277）；JS 堆 8.0/8.9/10.3/13.2/19.1 MiB（B 12.3/20.3/33.7/60.2/113.0）；拖 536/564/607/1080/1375 ms（B 592/769/1256/2224/4290）；平移 522/683/570/704/563 ms（B 539/958/1455/2367/4114）；缩放 wall 673/696/667/610/695 ms（B 659/779/1243/1707/2786）。
- 密度 T（1000 卡，可见 12/20/56/90/255/1000）：66 样本，64 干净、2 个因观察时序标为无效；fullMounted 16/25/81/121/0/0；lite 0/0/0/0/255/1000；buffered 4/5/25/31/0/0；missing/duplicate 0。
- T 6c017024（最终 T d5cc6d19 新增空间索引接线与只读 Set 修复）mixed 100/250/500：33 样本 0 无效，10 有效 each，expectedVisible20、fullMounted20、lite0、missing/duplicate 0，7 个本地附件上传 0 失败；堆 9.44/10.84/13.25 MiB，DOM 948，监听器 449。桌面 clean smoke：B exe `7479be5c…` fullMounted100 expected20；T 6c017024 exe `e16217b3…` fullMounted20 expected20；both own WebView2 user-data-dir verified，default profile mtime unchanged，model status ok/no download，pageErrors0。 最终 T d5cc6d19 的 Tauri exe 为 `f8928ddf…27eed`（新增空间索引接线与只读 Set 修复），未重新做桌面 smoke。

### 4.3b 最终 T d5cc6d19 fixed-visible 正式复测（Lead 补跑）

- 55 样本（5 场景 × 1 预热+10 有效），0 errors；全部 valid、expectedVisible 20、fullMounted 20、lite 0、buffered 0、missing/duplicate 0。
- 中位数：drag 534.35/625.15/818.55/760.2/1340.15 ms；pan 635.2/573.0/569.55/784.25/574.9 ms；zoom 697.104/695.499/683.3745/635.1365/878.497 ms（顺序 fv100/250/500/1000/2000）。
- 堆 8.49/9.45/11.00/14.14/20.64 MB；DOM 716/716/719/717.5/717.5；JS 监听器恒 384。
- 摘要：`docs/performance/phase3b-data/optimized/f-fixedvisible-T-final/summary.json`；raw 在本地 `D:/qio-dev/QIO_Phase3B_Acceptance/evidence/final-T-fixedvisible/raw.json`。

### 4.3c 最终 T d5cc6d19 density 正式复测（Lead 补跑）

- 66 样本（6 场景 × 1 预热+10 有效），0 errors；全部 valid、missing/duplicate 0。
- expectedVisible 12/20/56/90/255/1000；fullMounted 16/25/81/121/0/0；lite 0/0/0/0/255/1000；buffered 4/5/25/31/0/0。
- 堆 13.87/13.94/14.26/14.52/14.31/11.88 MB；DOM 849.5/848/848/980/1935/356；监听器 435/435/435/486/814/203。
- 中位数：drag 936.65/1123.2/1267.8/1568.3 ms（d12/d20/d56/d90）；pan 605.35/727.5/872.85/874.4/1204.25 ms（d12..d255）；zoom 667.936/823.692/750.282/883.6915/846.491/845.2915 ms。
- 摘要：`docs/performance/phase3b-data/optimized/f-density-T-final/summary.json`；raw 在本地 `D:/qio-dev/QIO_Phase3B_Acceptance/evidence/final-T-density/raw.json`。

### 4.3d 最终 T d5cc6d19 desktop clean smoke（Lead 补跑）

- 真实 Windows Tauri Release + WebView2，exe `f8928ddf…27eed`，独立 data/webview 目录，预置本地模型缓存，无外网。
- 结果 ok=true：20 卡、expectedVisible 20、fullMounted 20、pageErrors 0；截图 SHA-256 `ed9251ac58be3ad251bb2b93652d77348c04ef04e34160561f017ae75df491de`（与 B/T 之前一致）。
- 摘要：`docs/performance/phase3b-data/desktop/f-T-final-smoke/summary.json`；本地证据 `D:/qio-dev/QIO_Phase3B_Acceptance/evidence/final-T-desktop/out2/`。

### 4.3e B mixed baseline（Lead 补跑）与 T mixed 对照

- B mixed 100/250/500：33 样本 0 errors，全部 valid、expectedVisible 20、fullMounted 100/250/500、missing/duplicate 0。
- B 中位数：drag 1752.15/5140.15/13581.85 ms；pan 1057.6/2059.35/2718.05 ms；zoom 1270.4275/1554.0585/1786.433 ms；堆 16.81/36.07/83.82 MB；DOM 8001/19275/38188；监听器 2964/7028/13797。
- T 6c017024 mixed 100/250/500：drag 986.3/670.8/949.0 ms；pan 648.6/635.0/627.8 ms；zoom 773.5/753.6/885.4 ms；堆 9.44/10.84/13.25 MB；DOM 948；监听器 449；fullMounted 20。
- 摘要：`docs/performance/phase3b-data/baseline/f-mixed-B/summary.json`；raw 在本地 `D:/qio-dev/QIO_Phase3B_Acceptance/evidence/B-mixed/raw.json`。

### 4.3f 严格 B→T→T→B 交替 fixed-visible（部分完成）

- fv100：B/T 各 10 有效（1 预热+10 有效），全部 valid、missing/duplicate 0；B fullMounted 100、T fullMounted 20。
- fv100 中位数：B drag 768.15/pan 881.4/zoom 739.189 ms，堆 12.25 MB、DOM 4851、监听器 1977；T drag 572.7/pan 720.8/zoom 716.711 ms，堆 8.09 MB、DOM 716、监听器 384。
- fv250 仅 B/T 各 2 有效（任务因 worker 退出被 killed）；fv500/fv1000/fv2000 未测。
- 摘要：`docs/performance/phase3b-data/optimized/f-alternate-fixedvisible-partial/summary.json`；raw 在本地 `D:/qio-dev/QIO_Phase3B_Acceptance/evidence/alternate-fixedvisible/raw.json`。

### 4.4 独立视觉 E

- 浏览器 T e5c42dc6（Edge headless，非 WebView2）：grid 100/75/50/40/25/15/10/viewall 的 expectedVisible 16/20/24/24/24/25/26/27，actualVisible 全部相等，missing/duplicate 0、dataLoss false、errors 0；fullMounted 16/22/24/0/0/0/0/0；lightweightPainted 0/0/0/24/23*/25/25*/26*（* 1px 卡 c0025 由像素证据支持可见，Canvas 调用归因保守少 1）。
- 其他浏览器场景：basic 100% 17/17、basic 30% 25/25、mixed 100% 7/7、mixed 30% 21/21、large-2000 3% 2000/2000，missing/duplicate 0、dataLoss false、errors 0。
- 真实 Windows Tauri Release + WebView2（T e5c42dc6 exe `98becfa4…`，DPR 1.5）：grid 100% 16/16 full、25% 24/24（lite 23*）、viewall 27/27（lite 26*），missing/duplicate 0、dataLoss false、errors 0。
- 视觉差异：E 发现 mixed 100% 图片卡 T 为 contain 留白、B 为 cover 满铺；Lead 已在最终 T 6c017024 撤销完整 BoardCard 缩略图 opt-in，恢复 legacy cover 路径。当前 T 复跑 mixed 截图确认图片卡恢复 cover 满铺；E 的 WebView2 仅覆盖 grid 文本 fixture，未覆盖 mixed 图片/链接/组与 150% DPR。
- mixed 组框差异：E 报告 T 组框为原始矩形、B 为成员拟合矩形；fixture 的 g1 原始矩形与成员位置不一致。当前 T 复跑 mixed 截图确认组框已拟合到成员（与 B 一致），该差异已解决。复跑截图：`docs/performance/phase3b-data/visual/e-mixed-recheck.png`。


### 4.5 Lead 60 分钟耐久（最终 T d5cc6d19）

- 命令：`phase3b_f_endurance.py --version T --dist build/dist-T --backend-src backend/src --out evidence/endurance-60min-final --duration 3600 --ops 30000 --clear-runtime`。
- 实际持续 3600.12s，20650 操作；15488 成功（pan/zoom/viewAll），5162 失败全部为 dragCard 的 `no visible DOM card`（harness 每 4 步先 viewAll 降低缩放，随后找不到完整 DOM 卡）。
- 快照：H0→E JS 堆 9,797,812→10,250,784 bytes（约 +4.6%；M→E +128,328 bytes）；DOM 节点 1234→354（M/E 稳定）；JS 监听器 529→189（M/E 稳定）；observers 创建 71/断开 60；pageErrors 0、external 0。
- `complete=false` 是 harness 逻辑：循环在 ops 或 duration 任一满足时退出，complete 却要求两者同时满足；实际 elapsed≥3600 且 ops≥1500。
- 摘要：`docs/performance/phase3b-data/memory/endurance-60min-summary.json`；原始 raw 在本地 `D:/qio-dev/QIO_Phase3B_Acceptance/evidence/endurance-60min-final/raw.json`。

## 5. 已知限制与未完成项

- F 最终报告明确未测：缩放阈值往返、桌面 D0–D5 正式矩阵、严格 B→T→T→B 交替；B mixed baseline 已由 Lead 补跑（§4.3e）；最终 T fixed-visible/density 已由 Lead 在 d5cc6d19 补跑（§4.3b/§4.3c）；严格交替仅 fv100 完成、fv250 部分（§4.3f）；专用 memory/visual 摘要 partial。
- 60 分钟连续耐久：Lead 已执行 3600.12s/20650 操作（15488 成功、5162 dragCard 失败）；pan/zoom/viewAll 全部成功，dragCard 因 harness 在 viewAll 低倍后找不到完整 DOM 卡而未覆盖；harness complete 标志因同时要求 ops=30000 与 duration=3600 而为 false。详见 §4.5。
- 完整 BoardCard 图片卡最终 T 恢复 legacy 路径，轻量层使用缩略图；首次原始附件传输未降低。
- 生产当前每事件 flush wheel 队列，队列原语与 rAF 合并测试保留。

## 6. 复现命令与证据路径

- 定向回归：`cd frontend && npx vitest run <files>`（本轮未跑全量）；类型检查 `npx vue-tsc --noEmit`；生产构建 `node node_modules/vite/bin/vite.js build`。
- 独立脚本：`docs/performance/phase3b-data/scripts/`（E/F 脚本）；原始数据：`docs/performance/phase3b-data/{baseline,optimized,desktop,memory,visual}/`。
- 本地验收目录：`D:/qio-dev/QIO_Phase3B_Acceptance/`（build、raw、evidence、screenshots）。
