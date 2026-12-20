# 第四阶段 B 开发建议（仅建议，不实施）

> 依据 4A3 正式实测与独立复核重定，不沿用旧候选清单；本轮零生产优化。B 是下一步候选项，需用户决定范围后才能开发。完整证据及任务/文件来源见 REPORT.md、scripts/、data/、independent-review.md。证据等级：CONFIRMED=有实际测量确认现象及主要原因；OBSERVED=观察到问题但主因未完整确认；HYPOTHESIS=仅有代码分析/间接证据；UNVERIFIED。

## 0. 结论
- **唯一建议进入 4B 并优先开发：QIO-A3-B1**（Lite/普通跨阈值长帧，P1）。现象 CONFIRMED，主因 OBSERVED（到阈值跨越/普通卡批量卸载重挂载、轻量 Canvas 重绘、图片重新显示组合，尚未精细拆份）。
- **可小范围作为第二项：QIO-A3-B2**（首开默认板前置读取）P2；请求时间线 OBSERVED，收益/具体因果 HYPOTHESIS，应小规模实验/开发前后同条件测。
- **QIO-A3-R1（B3）仅 RESEARCH**：高频输入帧降级/停止输入后懒加载长帧先做只读、受控输入频率复测 + 短时 trace 归因，不能直接排期。
- **QIO-A3-R2** 简化版前端解码/驻留：仅 RESEARCH/DEFER；当前不开发。
- REJECT：恢复完整 A2、新派生预览磁盘缓存/Pillow/调度器/多档状态机、为“反复完整读取”另造缓存层/后台服务、大架构重写；本轮无证据。
- DEFER：4C 更广的显示尺寸资源/驻留预算、复杂渲染架构；没有初始 P0 项目。

## 1. 每个建议项目完整字段

### QIO-A3-B1 — 缩小进入 Lite / 放大回正常显示时的一次性掉帧与等待
| 项 | 内容 |
|---|---|
| 问题编号 | QIO-A3-B1 |
| 用户现象 | 在普通显示用滚轮缩小到约29%时，画面短暂掉帧/卡一下，约0.18–0.28s后才完全成Lite；放大恢复到100%时又短暂掉帧，约0.41–0.58s后普通卡片/图才稳定回归；操作过程中能感知顿一下（不是长时间不可用）。 |
| 证据等级 | **现象 CONFIRMED（三轮复现）；主要原因 OBSERVED（需开发首批 trace 细分）** |
| 当前性能 | 正式 S2 三轮 Lite 进入：最大帧 62.5/90.3/97.3 ms、>50ms帧 2/6/3、>33.3帧9/17/10、LongTask 1/3/1个（59/71/94ms）、wait_lite 184.8/283.4/280.9 ms；恢复普通：最大帧 55.9/62.5/76.2 ms、>50ms 4/4/2帧、>33.3 3/6/5帧、LongTask 1/1/1个（65/71/85ms）、wait_normal 465.8/575.9/405.4 ms。正式分段全体无>100ms帧；补充 CDP高频诊断到Lite max124.9ms 1帧>100ms、恢复max76.3ms、LT最长87–100ms，且停止输入后仍有2×52ms与8张懒加载到达（诊断非正式）。纯文字等量S3：Lite最大帧48.6/48.5、>50帧0、LT1个53ms；恢复最大帧48.7/69.3、>50 1/1、LT1个59/77ms，S2在同样操作的帧峰和 LongTask 更重（推断与图片相关，不能全部归因）。 |
| 主要原因 | 跨过 renderPlan 的 full/lightweight 阈值时，BoardCanvas.vue renderedCardsForMount 把所有普通卡片同帧卸载/恢复重挂载；BoardLiteLayer.vue 绘制全部当前轻量卡（liCardCount46）与 attachmentScheduler 取源解码后 release；恢复时 8张 HTMLImageElement 封面重新显示、布局/样式重算。具体工作占比（挂载 vs Canvas drawImage vs decode/layout）未 trace，**核心已定位到阈值切换批量变更；比例/优化前根因细分 OBSERVED**。 |
| 建议优化（最小可行） | ① 先在独立诊断副本加一次短时（≤几秒）性能 trace / 性能标记，拆出主要耗时（不得长期；不修改生产 Benchmark）；② 只针对已证实的批量同帧卸载/挂载，做小范围改动：分批/错开非立即必要普通卡的卸载/重新挂载、保留离阈值很近的卡片 DOM 或复用已有结构/几何，避免无变化卡片重新测量；漫游图片调度确保解码与绘制帧预算分摊。保持权限/内容校验/可访问性/选中/命中/保存/取消/视口恢复语义；不引入新服务、不改数据结构/缓存预算/生产配置/依赖。 （本轮不写具体生产实现） |
| 预计修改范围 | frontend/src/components/interactive/BoardCanvas.vue（renderedCardsForMount、view/渲染计划更新、requestPlacement rAF）、frontend/src/components/interactive/BoardLiteLayer.vue、frontend/src/composables/useBoardRenderPlan.ts、frontend/src/interactive/render/renderPlan.ts（挂载缓冲/分批策略）、可能 attachmentScheduler.ts 调度时机。**不改后端/DB/依赖**。 |
| 技术风险 | 中高：卡片可见/边缘卡可点击、选中、激活保护、拖拽/缩放阈值迟滞、组件状态保存与撤销、隐藏/Lite 切换行为；分批/保留可能增大 DOM 内存或引入可见延迟。需定向回归现有相关suite仅，非全量，遵循用户授权；先做因果 trace 降低风险。 |
| 预期收益 | 本轮正式每轮有 59–94ms LongTask 和 62–97ms 最大帧、wait_lite 185–283ms/wait_normal 行序 465.8/575.9/405.4 ms；可消除其中部分可归因的同帧工作量，预计显著减轻/缩短一次性卡顿，潜在减少约50ms级长任务（上限以实测为据），不预填“优化后多少ms”。（用户主观感受未作问卷实测，推断为潜在可感知收益）。日常/中规模适用，高密度下也可减 LT；纯文字也有共享成本，优化范围可能兼顾但不为无图做额外。 |
| 验收方式 | 同一 A1 固定夹具/环境/后端、S2 同页同操作同脚本，开发前后/候选回滚对比三轮：Lite进入/恢复 P95、Max、>33.3/>50/>100ms 帧计数、LongTask 个数/最大/总时长、wait_lite/wait_normal；S3 纯文字不退化；可见卡集合/选择/平移/保存/撤销/函数性、权限版本等专测通过；无错误请求/附件额外；不得用错位视图/隐藏功能换性能。 |
| 开发优先级 | **P1 — 推荐进入 4B 首要项目** |

### QIO-A3-B2 — 首次打开先读默认板全套再读取当前话题目标板
| 项 | 内容 |
|---|---|
| 问题编号 | QIO-A3-B2 |
| 用户现象 | 点击互动模式后约 0.71–0.72s才看到首批卡片、约1.05–1.14s图片全部完成；先发生了一整套默认/旧板状态的读取，之后才真正发起当前话题目标板的数据请求。用户感受到的是等待（接入互动前0.4s左右请求/渲染安排）。 |
| 证据等级 | **请求时间线 OBSERVED；原因及可提前量 HYPOTHESIS（未实施原型）** |
| 当前性能 | S1/S2 三轮 T1 中位 315.2/337.3ms，T2 468.4/487.0ms，T3 711.5/718.9ms，T5 712.9/719.9ms，T8 1052.3/1136.8ms，T9 1343.8/1357.8ms。T1→T2约0.12–0.22s；T2→T3本地后端返回约0.24–0.30s（S1 248.2/243.1/218.9；S2 255.1/297.4/231.9）；默认板 /boards/board_default/state 先发（T1后约15–50ms）及默认板 visible-range/intents/intent-views/understanding/executions全套；约T1+110–170ms后才 /interactive/topics/{topic}/board→boards list→目标state。 |
| 主要原因 | InteractiveView.vue:844 onMounted 先 void store.load()，store/interactive load() 默认 board_default（ref boardId=board_default），串行 await refreshBoardFromServer/visible-range/intents/intent-views/understanding/executions；pending完成后再 subscribeTopicSession; session.currentTopicId来自Conversation历史加载异步，故首次话题绑定与目标板读被推迟。可见是调度顺序/当前话题未优先造成的等待，UI等w而不止后端快慢（安全/内容校验不是此排序唯一理由）。具体后端返回占比应可做开发前后对比。 |
| 建议优化 | P2 小范围：在首启时若当前话题已就绪（含 history settled 时）先 resolveTopicBoard/selectBoard/load 目标板，默认板占位加载及与目标首次屏幕无强依赖的子请求延后/取消；可并行 store 子请求但必须保持当前板代次/迟到响应丢弃/选择/保存版本语义；默认板只在无话题时作为fallback；不改API/后端/DB；只优化调用时机与去重，不重做状态机。 |
| 预计修改范围 | frontend/src/views/InteractiveView.vue、frontend/src/stores/interactive.ts（load/selectTopicBoard 排序或前置解析，可能复用/guard已有代次），可能 session.ts 就绪观察不修改协议；改动需最小。 |
| 技术风险 | 中：topic 尚未就绪/迟到响应竞态、target topic绑定失败、保存草稿/两套板状态相互写、用户切话题快速往返、URL直达互动页、无话题/旧客户端回退；必须有代次和错误保持原状保护，不能用延迟截图遮产品。 |
| 预期收益 | 从测试时间看理论最多省去/叠掩等待 0.12–0.33s 量级（T1→T2的排序部分+后端返回之一部分，不能直接相加承诺）；对普通日常首屏约0.71s可操作，潜在10–30%量级，实际受话题就绪/backend热态/缓存影响，未测。避免默认板整套不必要的初始读取。非 P1。 |
| 验收方式 | 同 A1夹具S0/S1/S2/S4（+空默认板/无话题失败/历史未就绪/快速切话题），请求时间线证实目标board GET早发且默认板不必要请求0次、无重复state GET；T1/T2/T3/T5/T8/T9同条件前后、无跨板附件、无原始校验丢失、保存/切板竞态用例通过；T3/T5不得退化、无闪错板；小型定向回归可，不跑全量。 |
| 开发优先级 | **P2 — 可小范围入4B但不先于B1；也可先原型验证再决定** |

### QIO-A3-B3（RESEARCH） — 高密度输入下帧间隔/停止输入后长帧先归因
| 项 | 内容 |
|---|---|
| 问题编号 | QIO-A3-R1 |
| 用户现象 | 实际指连续高密度拖动/平移或快速缩放（特别是按真实高频发指针）时部分帧超过体验阈值；输入停止后图片懒加载到达前仍可能停顿。正式一般输入没有确认此。 |
| 证据等级 | **OBSERVED 现象仅高频补充；主要原因 HYPOTHESIS；普通用户影响 UNVERIFIED** |
| 当前性能 | 高频CDP非正式：S2 平移 P50 27.8–34.7ms、P95 48.7ms、Max48.9–69.5、>33.3 54–74帧、无>50; 连续缩放P95 34.8–48.7、>33.3 26–28帧、Max41.8–48.6；同输入纯页P50 6.9/P95 7.1；恢复停止输入后2.6s P50 6.9/P95 7.2/Max55.6/>33.3 8帧/2个52ms LongTask，末尾8张content GET。正式低密Playwright同板 P50 6.9/P95 7.1/Max14–21（pan）、21（zoom）无问题。 |
| 主要原因 | 未定。可能：每pointermove view更新触发deep watch网格/requestPlacement rAF布局读写的较高工作量、稳定索引查询/culling plan updates、Vue渲染/组件更新、图片懒加载解码；也可能是CDP/自动化在高频下调度搅扰、headless合成。纯静态同CDP页好→不是CDP本身必然；但不能定产品某项。Vue响应式重渲染次数未测 UNVERIFIED。 |
| 建议优化 | 先不改产品。设计输入频率受控但真实事件齿合（如 20/40/60Hz 各10s内、单机一份运行），同环境同后端，正式脚本/观测；独立诊断轮才可短时 Chrome Trace/PerformanceObserver；读源码路径已定位 BoardCanvas watch(view deep):2061、requestPlacement:3115、renderedCardsForMount:1376、renderPlan/useBoardRenderPlan、图片懒加载。只有发现稳定、明显产品工作占主导才提出最小改动（如让 view 的深度watch浅层化/合帧、减少每帧几何更新、图片懒加载节流；不要改成本能保证卡）。 |
| 预计修改范围 | 目前仅 scripts/诊断工具；若未来立项可能 BoardCanvas.vue、useBoardRenderPlan.ts、renderPlan/调度等，不改后端；本轮不改任何生产。 |
| 技术风险 | 先测无风险；若开发高，涉及帧语义/选中/视口/保存/缓存；易过度优化。 |
| 预期收益 | 未知，需确认高密度代表真实用户且存在可优化产品工作；不先报收益。 |
| 验收方式 | 实现前先复测：同脚本不同输入率结果稳定；确定基线p95/长帧归因；未来若有优化，前后相同条件改善且普通输入无退化；功能回归。 |
| 开发优先级 | **RESEARCH（不直接入4B开发）** |

### QIO-A3-R2（RESEARCH/DEFER） — 简化版 A2：前端按显示尺寸解码、Lite复用显示尺寸、解码驻留预算
|项|内容|
|---|---|
|问题编号|QIO-A3-R2|
|用户现象|图片场景首屏8图全尺寸解码显示使中等板比纯文字板T8慢约0.48s，内存峰高约0.48GiB，Lite转换重；未来可能通过前端缩码减少等待/内存，但尚未实测。|
|证据等级|**图片解码/显示属于总成本的一部分 CONFIRMED（整体影响）；具体优化路径收益 HYPOTHESIS/UNVERIFIED**|
|当前性能|S2 T8 1.137 vs S3 0.661s、峰RSS1.633 vs1.135GiB、S2 Lite max90–97 vs S3 48–49、恢复S2大；首屏实际8完整GET22.27MB/理论RGBA234.4MiB（8张3200×2400）、Lite20 create/close ImageBitmap（理论RGBA29.3MiB Lite一个卡；S2 M6活动Blob2.66MB）；无优化版本对照。|
|主要原因|A1 普通卡HTMLImageElement对原生完整图解码并显示；A1 池仅共享完整原图；全尺寸解码在高分辨率图增加像素处理/占用；A1 详情必须保留完整原图。|
|建议优化|仅未来小规模RESEARCH：前端在不改服务端/不新增依赖/不降清晰度的前提下，用浏览器原生受控显示尺寸解码/缩码（如合适的HTMLImageElement显示矩阵/Canvas尺寸，不保证降峰值）、复用显示尺寸资源与驻留预算、详情原图；设门槛（实际内存/打开/帧改善显著，首次打开不退，视觉与权限/版本不丢）。**不恢复后端派生缓存/Pillow/调度器。本轮不开发不测试第三版。**|
|预计修改范围|未来候选 frontend/src/interactive/attachmentPreview.ts、CardAttachmentPreview.vue、boardImageResourcePool.ts、thumbnailCache.ts/BoardCanvas相关；本轮不改。|
|技术风险|高：图像质量/视觉、DPR/旋转布局、缓存键/版本/授权一致性、解码峰值不降反升（GPU共享/浏览器内部缓存）、维护成本。|
|预期收益|不确定；A2历史证派生传输收益未稳定转化，不能把22.27MB读写或234MiB理论直接当成可省内存。|
|验收方式|先仅小实验对照：实际进程RSS/Private/USS（非理论）、T5/T8/首显、gesture P95/LongTask、视觉与权限/版本/附件功能；达到预设门槛才立项。|
|开发优先级|**RESEARCH/DEFER**|

## 2. 取消/暂缓项（汇总）
| 项 | 决定 | 证据 |
|---|---|---|
| 完整 A2 恢复/派生缓存/调度器/Pillow | REJECT（停止，保留历史） | 4A决策+A3无推翻；R1–R3更正未改变停止依据，A3证A1够用；成本高无稳定用户收益 |
| 新增原图重复读取缓存层/后台清理服务 | REJECT（在34测中无问题） | 正式首屏每轮仅8个目标独立附件读取，无跨场景污染；S4退出activeURL0/Blob0/create=revoke；池/verify已做；不不编造重复问题 |
| 4C 更多显示尺寸/驻留预算细化/第三方图像依赖 | DEFER/RESEARCH | 只在图片已验证为主要瓶颈且当前方案不足才优先，当前无实证 |
| 大架构（新后台服务、长期缓存层、大状态机、多线程解码） | REJECT/DEFER | 没有证据证明B1/B2的最小干预不足；先最小改测 |
| 其他旧计划候选（重复读取/未知） | REJECT/DEFER | 必须有实际观察+根因+可控方案+同条件验收；本轮不凑数 |

## 3. 与 4C 原计划的关系
原方向（历史报告§5归纳）：前端显示尺寸受控解码/缩放、Lite复用显示尺寸资源、解码驻留预算、详情始终原图，作为未来小范围探索，不开发。A3 得出：有图片相关成本证据，但**无实现版本实测**，这些仍为 4C RESEARCH/DEFER；与 B1 的Lite转换工作有重叠（挂载/Lite/图源），但尚未确定 B1 一定会触及解码资源；可由 B1 结果决定是否联合验证，不能先扩到4C。原 A2 后端派生方案已 REJECT；所有其他无实证项目暂缓，不自动进入4B/4C。
