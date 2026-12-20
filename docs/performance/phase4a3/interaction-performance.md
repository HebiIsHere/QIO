# 连续操作、渲染与卡顿排查（4A3 方向二）

**范围**：A1 固定 5996e4a4 生产源码 + 正式 data/S2（中等混合，90 卡）与 data/S3（纯文字等量对照，80文字+10文件）三轮/两轮分段实测；补充 evidence/diagnostic-cdp-input、diagnostic-input-control 为 CDP 高密度真实输入诊断（非正式，不并入正式统计）。Chrome 159 headless Playwright 1.60；1656×1026、DPR1、板面视口1600×900；headless 空闲 rAF 中位 6.9 ms（约144.9Hz），不是120Hz显示器测量。

## 1. 操作实测（同一 S2 页面，分段不汇总）

每段由 `scripts/interaction_probe.js` `startSegment/endSegment`；首个无效帧丢弃、仅可见页面采样、阈值严格 >16.7/>33.3/>50/>100/>250 ms，分别独立计数（没有 over32 冒充）。LongTask 由 boot 前 PerformanceObserver({buffered}) 只内存记录，按与分段重叠统计次数、总时长、最大。每段结束后保存 P50/P95/P99/Max、各 >阈值计数、原始 deltas 在 interaction-export.json，脚本可复跑。正式输入由 Playwright `page.mouse.move/down/up/wheel`（真实浏览器事件，但每个调用间有自动化/调度等待；报告实测 wall 与事件数）。

| 正式 S2 分段 | 分段实际时长 ms（三轮） | rAF样本（三轮） | P50 ms（三轮） | P95 ms（三轮） | Max ms（三轮） | >33.3 帧（三轮） | >50 帧（三轮） | >100 / >250 | LongTask（重叠）三轮 | 动作实际 wall ms（三轮） |
|---|---:|---:|---:|---:|---:|---:|---:|---|---|---:|
| pan（空白真实拖） | 5803/5719/5783 | 831/821/828 | 6.9/6.9/6.9 | 7.1/7.1/7.1 | 14.0/20.9/20.9 | 0/0/0 | 0/0/0 | 0/0 | 0/0/0 | 4429/4393/4313（7个move） |
| drag-text（s2-text-01） | 5349/5685/5368 | 754/804/755 | 6.9/6.9/6.9 | 7.1/7.1/7.1 | 34.8/34.8/34.8 | 1/2/1 | 0/0/0 | 0/0 | 0/0/0 | 3703/3905/3422（5–6 move） |
| drag-image（s2-img-01） | 5329/5205/5627 | 745/736/786 | 6.9/6.9/6.9 | 7.1/7.1/7.1 | 27.8/34.7/41.7 | 0/1/2 | 0/0/0 | 0/0 | 0/0/0 | 3482/3451/3764（5 move） |
| zoom-continuous（轮滚往返） | 6055/5929/5920 | 851/841/832 | 6.9/6.9/6.9 | 7.1/7.1/7.1 | 20.9/20.9/20.8 | 0/0/0 | 0/0/0 | 0/0 | 0/0/0 | 4287/4360/4421（9–10 wheel） |
| lite-out（100→29%，含等稳定） | 4495/4431/4372 | 557/515/539 | 6.9/6.9/7.0 | 7.98/7.76/9.14 | **90.3/97.3/62.5** | **9/17/10** | **2/6/3** | 0/0 | 1/3/1；94/71/59ms | 3694/3691/3705（`zoomMs`3400–3509 + `wait_lite`185/283/281） |
| restore-normal（29→100%，含等普通/图） | 4820/5142/4573 | 645/691/624 | 6.9/6.9/6.9 | 7.1/7.1/7.1 | **76.2/62.5/55.9** | **5/6/3** | **4/4/2** | 0/0 | 1/1/1；85/71/65ms | 4582/4889/4364（`toNormalMs` 3748/4138/3643 含 wheel，`waitNormal` 465.8/575.9/405.4） |
| post-stop-recovery（无输入） | 3067/3152/3008 | 440/453/432 | 6.9/6.9/6.9 | 7.1/7.0/7.1 | 10.4/8.8/9.9 | 0/0/0 | 0/0/0 | 0/0 | 0/0/0 | 2858/2867/2807（sleep实际） |
| 空闲基线（reset后无分段纯rAF） | 每轮约2.5s | — | 6.9/6.9/6.9 | — | — | — | — | — | — | pre-idle 每轮同，idle summary samples 402/...在S2 r1 等 |

完整分段数值见 `results-summary.json scenarios.S2.gestures / gestureMedians`；S3 纯文字同段对照如下（两轮）：

| S3 纯文字 分段 | 各轮 durationMs | P50 | P95 | Max（两轮） | >50 帧（两轮） | LongTask（两轮） |
|---|---:|---:|---:|---:|---:|---|
| pan | 6054/5680 | 6.9/6.9 | 7.1/7.1 | 13.9/13.9 | 0/0 | 0/0 |
| drag-text（s3-t01） | 5581/5162 | 6.9/6.9 | 7.1/7.1 | 48.7/48.6 | 0/0 | 0/0（>33.3 各1） |
| zoom-continuous | 5815/5804 | 6.9/6.9 | 7.1/7.1 | 27.8/34.7 | 0/0 | 0/0（>33.3 0/1） |
| lite-out（无图） | 4244/4383 | 6.9/6.9 | 7.1/7.1 | 48.6/48.5 | 0/0 | 1/1（53/53ms） |
| restore-normal（无图） | 4402/4686 | 6.9/6.9 | 7.1/7.1 | 48.7/69.3 | 1/1 | 1/1（59/77ms） |
| post-stop-recovery | 3100/3113 | 6.9/6.9 | 7.08/7.1 | 9.7/10.4 | 0/0 | 0/0 |

注：S2 的 `lite-out`/“restore-normal”分段含 zoom wheel 及等待条件的时间，因此总长 4.4–5.1 s，而真正的 Lite 等稳定 0.18–0.28s、恢复 DOM/scale 等普通 0.41–0.58s 和 wheel 驱动到达的目标时间分开记录（`action.zoomMs`≈3.4–3.5s、`action.zoom`、`waitNormal` 字段）；这段自动化 wheel 耗时不可当成 UI 迟滞。S2 `post-stop-recovery` 起点在 restore 分段的 save/图片动作后约 800 ms 后半；段内稳定。全部正式 S2 所有分段没有 >100 ms 帧、>250 ms 帧或 >100 ms LongTask；To verify: script `interaction_probe.js` `getSummary/getDeltas` 原始输出在 data/S2/r*/interaction-export.json（以及 interaction-export-after-idle 视版本）。阈值在 `thresholdsMs`=[16.7,33.3,50,100,250]，`thresholdComparison`=strictly-greater-than。

## 2. 源码路径（静态 HYPOTHESIS，以 A1 确认为准）

| 操作 | 入口/更新路径 | 事实与风险点 | 实测是否成问题 |
|---|---|---|---|
| 平移 | `BoardCanvas.vue:2383 onPointerMove`，pan 分支 `view.value = panBy(pan.startView,dx,dy)`（每事件更新新对象）；:2015 `surfaceStyle=translate(view.x,view.y) scale(scale)`；:1311 `visibleWorld` computed→`useRenderPlan`；:2061 `watch(view,publishBoardGridVars,{immediate:true,deep:true})`；:3459 watch view+expandedCardIds→`requestPlacement()` rAF 合并；:3115 placement 每帧最多一次 DOM 测/写 | 每 pointermove 新 view 对象、deep watch 网格 CSS 变量与布局，不是每帧 `new Map` 全卡重建（A1/第三阶段稳定索引、`renderedCardIndex` 缓存）；平移是否重复创建大量数据未见，DOM 只缓冲邻域；单次事件可能多 watcher/rAF 合并 | 正式 7 move/4.3s 下 P95 7.1ms；高密度 CDP 40–50Hz 下 P50 27.8–34.7/P95 48.7：输入密度下变慢是观察，不能归到单一 watch，需要短时 trace/控制变量 |
| 单张文字/图片卡拖动 | BoardCard.vue onPointerDown(:~pointer?)→emit select/drag-start；BoardCanvas :2394 drag 分支 `drag.x/y 预演` 不动板面直到松手；每 drag 仅 requestPlacement rAF；完成提交→`scheduleSave` 450ms（stores/interactive.ts:3032-3056），保存整板 state 到后端 PUT；拖图与文字相同路径（预览图槽不同） | A1 有按 id 索引，但拖放候选/落点预览`previewDrop(current,...)` 每次计算是局部候选，不应判全板重算；保存为整板 PUT（既有协议），实测 seq 1→3，无拖动中每 move PUT | 正式两动作均 P50 6.9/P95 7.1、max 28–42ms、无 LongTask/>50；约35ms 单帧可重复但不足明显卡顿，是否值得优化暂缓；自动保存延时约450ms后触发，没有在 post-stop 3.1s 内长帧；高频 CDP 仍 max28–35ms（图片/文字） |
| 连续缩放（普通区） | `BoardCanvas.vue:2922 onWheel`→`wheelZoomQueue.enqueue/flush`（`interactive/render/wheelZoomQueue.ts` 同帧合并，setView→watch 类同 pan）；`zoomAt` 保持指针点；`view` deep watch 同上 | 普通缩放仍在 full 区时计划 fullCardIds/缓冲可能逐帧变化，触发挂载/卸载;正式低密度下无持久降级，CDP 高频见 p95 34.8–48.7（OBSERVED） | 正式 0 >33.3 帧、Max21；高频可能问题，未归因；B3先测 |
| 100%→约29%（Lite） | 跨阈值由 `interactive/render/renderPlan.ts` fullEnterScale/fullExitScale 等（全文阈值在文件常量）使 `plan.lightweightCardIds` 取代普通满卡；`BoardCanvas.vue renderedCardsForMount`只取 fullCardIds；`BoardLiteLayer.vue` 单 canvas 画全轻量卡（`data-im="board-lite-canvas"`，`liCardCount` dataset）；Lite取源经 `attachmentScheduler.acquireSource` 共享池租约、解码后 release、原始 Blob 不放大缩略池 | 阈值跨越使多个普通 BoardCard 同帧 unmount；Lite层大批 Canvas 2D drawImage + createImageBitmap 20次（资源计数）；保留1张普通DOM卡 active；S2 vs S3 对照同阈值/同卡位，S2 max 90–97 vs S3 48–49，LongTask数1–3 vs1、94/71/59 vs53、LT时长说明图片是更大成本，但 S3 也有一次约53ms说明全卡层切换/Canvas绘制有固定成本。 | **实测 CONFIRMED 现象**：正式三轮稳定 max62.5–97.3、每轮2–6帧>50、LT有；A2?无完整trace不细拆原因（OBSERVED）。wait_lite 185–283ms。推荐 B1 P1。 |
| 约29%→100%（恢复普通） | 反之 fullCardIds 恢复，BoardCard 全卡重新挂载；8个可见图 `CardAttachmentPreview` acquire→共享池/短新鲜窗口（verify 可能发生）→新对象 URL；validate DOM img cover 0→8；zoom wheel 到1后 waitNormal 405–576ms | 恢复普通不是先创建所有 DOM 再解码：分帧布局，LongTask 85/71/65ms 与 8张图 ready 集中在恢复段后半；S3同样 59/77ms LT 且无图，说明至少相当部分挂载/布局与图无关；S2重因图到达/解码叠加 | 现象 CONFIRMED，主因 OBSERVED；B1 同项。恢复后图片 ready 首个 valid 3–7ms，说明恢复启动后首个有效图很快，但全部8张在分段内较晚（imagesReadyElapsedMs 4582/4889/4364 是含wheel整段，不是单独 decode）。不得把 waitNormal 400–576 当图片全部完成。 |
| Lite 与普通互切是否重复取图 | 从 full→Lite 保留同池；Lite取源为池的租约；普通恢复也从池/新URL获取，但新鲜窗口或verify。S2全程整图GET仅初始8（本轮 opening只测初始/重进，不是全量网络；资源 M6/M7 active URL1→8、Blob活跃2.66→21.24MB，没有新增资源池条目导致重复 fetch的证据；资源池已有verify复用，本轮未测各verify 响应）。 | 同池/资源生命周期设计正常；不是每次切换整图重新下载；对象 URL 每消费者自有创建/撤销（Active URL 减少到1再增加至8属重新获取池blob后新URL，不是完整网络读取）。 | 未观察到重复完整读取；不能仅凭对象URL数变化认定重复完整读取。 |
| 操作停止后恢复/保存 | `stores/interactive.ts scheduleSave` 450ms 防抖（:3047–3056）→saveNow PUT；保存用整板候选（面积/版本校验等既有）；拖动松手后只安排一次；正式 `gesture.savedBackendState` seq3，首次读seq1→pan/拖后保存seq3（可能中间选择卡/拖动选择也写一次） | 操作停止后3.1s正式窗无LongTask、Max8.8–10.4；补充高频诊断后2.6s内仍2×52ms LongTask且随后 8 张 /content GET到达（evidence resumed images），可能恢复时懒加载的图片解码/布局在输入结束后继续，**属 OBSERVED 待归因**；自动保存原始没有记录每 PUT 时长/触发，不能断言其导致长帧；正式未在保存瞬间抓 trace | 正式 post-stop 稳定；高频诊断观察需 B3 先测，不直接开发保存优化 |

### 补充高频 CDP 诊断（非正式）

- evidence/diagnostic-cdp-input/diagnostic.json：CDP Input.dispatchMouseEvent 为 isTrusted（公开 API、独立试验确认可信）。约 3s/段、约40–50Hz：`cdp-pan-4s` 144 rAF样本、p50 27.8、p95 48.685、p99 48.7、max48.7、>33.3 54、>50/100/250=0、LongTask0；`cdp-drag-text-3s` p50 7、p95 14、max27.9、>33.3 0、LT0；`cdp-drag-image-3s` p50 7、p95 14、max34.8、>33.3 1、LT0；`cdp-zoom-4s` p50 7.1、p95 34.8、max48.6、>33.3 28、LT0；`cdp-lite-out` p50 7、p95 43、p99 73.85、max124.9、>33.3 11、>50 6、>100 1、LT4（总267ms，最长87ms）、wall1.72s（快速到29%约1.54s）；`cdp-restore-normal` p50 7、p95 48.65、p99 59.84、max76.3、>33.3 24、>50 3、>100 0、LT3（205ms、最长94ms）；`cdp-post-stop-recovery` p50 6.9、p95 7.2、p99 48.57、max55.6、>33.3 8、>50 1、LT2（104ms、最长52ms），LongTask 出现在 26577.9→26629.9、26775.6→26827.6 ms；fetch 时间线显示该段前后的附件 GET 在 26469–26934 ms 到达（8 张 /content）。这些时间仅相邻，没有与 rAF 逐帧配时，不能直接断定因果。数值为最新 diagnostic.json/export，是本报告唯一引用的诊断证据；早期命令日志的 187.6 等未保留于交付 JSON，删除/不作为证据；早期诊断不并入正式。当前export/JSON 数值为 cdp-restore max76.3、LT 3个最长94ms、cdp-lite-out max124.9、LT 4个最长87ms。
- evidence/diagnostic-input-control/control.json：纯静态 HTML 仅一 `div` 与 pointermove 计数、同 CDP 3×4s 高频输入：rAF P50 6.9、P95 7.0–7.1、P99 7.1–7.3、Max 8.7/10/145.7（一次过性尖峰）、>33.3 1/0/0；真实 S2 板同输入 P50 34.6–34.7、P95 48.7、Max 48.9/69.5/55.6、>33.3 71–74。说明高密度输入下板面比同输入的静态页显著更慢（OBSERVED）。但正式低密度 Playwright 下 p95 7.1 全部顺滑；输入密度是关键混杂，不能将这两种口径混称“一般用户都卡/都不卡”。高密度下原因可能包括自动化/CDP调度/浏览器帧调度、产品每 pointermove 更新 view watch/布局、稳定索引查询/组件更新；本轮未做只读短 trace，不改生产无法精确测 Vue 响应式更新次数（UNVERIFIED）。
- 补充诊断操作的真实可操作性：CDP pointer 空白拖 48×32→tx/ty 0→48/32、反拖回0/0；点 s2-text-03 选中成功、800ms视图未覆盖；使T6可操作性独立验证。

## 3. 结论与判断

- **约500ms卡顿**：本轮正式口径（约5–10个真实鼠标move/3–6s）**未复现**（没有任何正式分段max达100ms，更无250/500ms；正式S2 full 200+轮? 每个正式分段 max ≤97.3 ms）。补充CDP高频下最大123–125ms 帧、LongTask ≤100ms 或峰值 125ms；这些不能等同正式口径或历史“约500ms”现象。历史500ms可能是真实产品在高密度/特定操作或硬件/后台争用造成，但本轮证据不足以确认；标记 **UNVERIFIED**。不能简单归因为浏览器调度异常或纯测量工具，因为纯静态同CDP页未出现 P95 48ms 的持续降级。
- **已确认的真实问题**：100%→约29% Lite一次缩放和恢复普通的一次性帧峰值/LongTask（S2正式三轮均>50ms帧、重；S3明显轻），这是用户实际操作中能看到的一次短卡/顿一下。评估为 P1 进入4B的 B1。其主因细分 OBSERVED（普通卡批量卸载/重挂载、Canvas轻量层重绘及图片到达/解码混合）；不建议无 trace 情况下直接大量改渲染架构，优先最小改动可测。
- **不应过度优化的**：普通平移/文字与图片单卡拖动/连续滚轮缩放正式P95 7.1ms、无>50ms；仅少量 ~35ms 单帧拖放，非明显卡顿，不值得优先改。保存/computed/DOM 更新次数无法实际测量，不当作瓶颈。不可见卡是否造成全板计算本轮没有实测增长；不要复用旧 Phase2/3 已解决项。
- **无数据不列**：Vue 组件重建确切次数、GC、单卡拖动非合成GPU、Canvas 内部绘制细分、Frame 呈现管线等 UNVERIFIED。不把这些作为立项理由。
