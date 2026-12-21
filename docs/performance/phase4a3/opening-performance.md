# 互动板打开路径实测（4A3 方向一）

> **T6Pan 单独补测**　Linux S1 一次，进入后 1,517.8 ms 已观察到平移，比同轮 T8 早 705.8 ms。原 Windows 样本结论保留。见[补测记录](closeout-corrections.md#t6pan)。

**范围**：A1 固定 5996e4a4 生产源码；正式数据 data/S0–S4 与 evidence 诊断。测量为 Chrome 159 headless Playwright +隔离真实 A1 后端，非 Tauri 桌面。**证据等级以原始 time marks/requests 为准。**

> **收尾更正（先读）**：下文保留原观察结构；涉及 T2/T3、图片主动解码、T6 或 B2 收益的段以 [closeout-corrections.md](closeout-corrections.md) 为准。目标状态真实请求耗时是请求 `t0→tDone`（S0–S3 中位 7.05/7.7/12.2/17.25 ms），旧 T3 mark 只是之后 rAF 发现；新 R4 有一轮 S1 真实选择状态在665.5 ms生效（被动T7/T8 670.6/826.0 ms）、T6Pan UNVERIFIED。

## 1. 实际调用路径（源码静态，A1）

1. **入口**。对话/互动模式共用的真实按钮 `frontend/src/components/conversation/ConversationModeSwitch.vue:55`（`data-target-mode="interactive"`/`"conversation"`）；点击直接 `router.push(target.path)`，路由是整页切换（不是原地隐藏重显），退出 destroy 交互页，重新进入创建新页面/新池。
2. **互动页挂载**。`frontend/src/views/InteractiveView.vue:844` `onMounted → store.load()`；完成后再 `subscribeTopicSession()`（:483 起；watch session.currentTopicId immediate）→`bindTopicBoard(topicId)`（:488 附近）→`store.bindToTopic/selectTopicBoard`（`frontend/src/stores/interactive.ts:5613` 起）。
3. **首次数据加载**。`stores/interactive.ts load()`（:5403）从 `boardId.value` 默认 `board_default`（:131/:451）开始，依次 `refreshBoardFromServer → GET /api/interactive/boards/{id}/state`、`refreshVisibleRange`、`loadIntents`、`loadIntentViews`、`refreshUnderstanding`、`loadExecutions`，然后 `restorePendingSubmission` 等。真正绑定后的 `selectTopicBoard` 是：`GET /api/interactive/topics/{topic}/board` → `fetchBoards()`（列表）→`selectBoard(board)`→`load()` 重新目标板全套。`services/interactive.ts` 是 fetch 封装。
4. **后端**。`backend/src/agent/api/interactive_store.py`：`GET /api/interactive/topics/{topic}/board` 调 `board_store.ensure_topic_board`（:140-170）；`GET /api/interactive/boards/{id}/state`（:172）调 `board_store.load_board` 并序列化整卡数组（`cards/groups/links/selection/...`、baseline、pending、visibleRange）。目标板是 topic 确定性 id（`topic_board_id`）；未知板 `load_board` 会建空板；不在前置做图片读取。**R1更正：**同一轮目标 GET 原始 `t0→tDone` 逐轮 S0 7.5/6.6、S1 7.7/8.3/7.5、S2 12.2/17.0/12.1、S3 22.0/12.5 ms（中位7.05/7.7/12.2/17.25）。此时间段为同浏览器 performance.now 的请求发起→正文读取完成，包含后端读取/序列化/本机HTTP/浏览器解析，不单独拆分后端CPU；不再是旧 rAF 发现延迟的200–300ms。逐轮raw证据见 `data/closeout/r1-opening-recompute.json`。
5. **画布/卡片/图片**。`BoardCanvas.vue`：`view` 初始化 `IDENTITY_VIEWPORT {x:0,y:0,scale:1}`（viewport.ts:50）；`restoreViewForBoard` 读 localStorage qio-board-view:boardId 缓存或 `viewAll({quiet:true})`；正式通过只读初始视图 seed（getItem 返回 {0,0,1}）固定首屏；computed `renderedCardsForMount`（:1376）来自 `useBoardRenderPlan.plan.fullCardIds`（useRenderPlan.ts / renderPlan.ts，缓冲/轻量化阈值，未改）；`BoardCard.vue` 每卡 `CardAttachmentPreview.vue` → `attachmentPreview.ts` `acquire`（purpose 'cover'）→ `boardImageResourcePool.ts` 原图 Blob 完整读取（+fresh窗口/verify 校验逻辑）→`attachmentScheduler.ts` 为 Lite 或资源池来源；每卡自有 Object URL；`thumbnailCache.ts` 已有缩略缓存。**历史正式探针**卡片封面就绪曾由 `<img data-im="card-cover-img">` 的 complete/naturalWidth/height + `img.decode()` 判定（R2发现这是测量器主动解码并重复 pending 检查，能干扰计时）。修正后正式只被动检查 connected/complete/natural positive/正面积渲染与可见，不等于精确最终解码/光栅/合成；主动 `decode()` 仅放独立诊断，一元素一来源至多一个 pending promise。
6. **实际打开的首批请求**（三轮同序，每轮 opening.json 可核）：T1 后先 `GET /api/interactive/boards/board_default/state` → 默认板 visible-range/intents/intent-views/understanding/executions → `GET /api/interactive/topics/{真实topic}/board` → `GET /api/interactive/boards` 列表 → `GET /api/interactive/boards/{真实目标board}/state`（T2）→目标 visible-range/intents/...（大致与附件读取交叉）→8 个 `GET /api/attachments/{att}/content`（无 verify、完整 200，22,272,382B）。还有与板无关的 `/api/memory/pending`、`PUT /api/settings/ui` 由其他应用初始化触发，不属于目标板数据/图片。**没有先读另一块板的附件或图片；本轮的初始默认板不在当前话题链，只是默认空/旧板状态全套。**
7. **图片 vs 全部完成**。历史观测中 T4 画布挂载、T5 首批卡片可见时封面尚未完成，旧 T7/T8 为主动 `decode()` ready 的采样（有限制）；T9 为稳定后安静。**模式切换不等全部图片，也不要求全部图片完成才可操作**：R4 有效 S1 真实按压后32.1 ms确认选择（T0后665.5 ms），已经早于T7/T8被动条件（670.6/826.0 ms）。默认板在先的请求顺序真实但目标板读取实际6.6–22.0 ms；不再给旧0.12–0.33s、0.25–0.33s或10–30%可省收益。

## 2. T0–T9 定义、理论可省时间（方法，不虚构实测）

| 时间点 | 真实含义与本轮观测方式 | 可与 T0 相减 | 缺陷/限制 |
|---|---|---|---|
| T0 | 捕获阶段真实 click 模式按钮（Playwright mouse；CDP 诊断另验证 isTrusted） | 0 | 自动化点击派发+T1 前有浏览器帧调度、路由微任务延迟；不能全归 JS 产品 |
| T1 | Vue router pushState 进入 /interactive（history 包装，不存 query 值） | 实测 S0–S3 中位 283–337 ms | 含 T0→T1 的自动化/事件循环，不是纯产品处理 CPU |
| T2 | 目标 board state GET 发起（fetch wrapper 记录原始 rec.t0） | 旧 T2mark 433–493ms；R1 真实发起逐轮见下 | 先默认板/列表/解析才到目标 GET；预热默认板链历史约70–76ms不是可省量 |
| T3 | 目标 state 响应正文读取完成（同请求 tDone） | 修正 S0/S1/S2/S3 **440.0/476.6/499.1/510.45 ms**（旧 mark 并不正确） | 请求 tDone−t0 约 **7.05/7.7/12.2/17.25 ms**；更晚 rAF 发现延迟不得计入请求 |
| T4 | 首个 rAF 存在正面积 .board-viewport/.board-surface | S0/S1/S2/S3 490.15/711.5/719.0/660.45ms | 请求完成后至首次采样挂载为50.15/234.9/242.9/150.0ms，仅**待归因**；不能当可操作 |
| T5 | 首个 rAF 至少有 1 张可见卡 | 旧 S1 712.9/S2 719.9/S3 661.2ms；S0 N/A（T4） | 只是出现，图片可能还在加载；不能当用户实际可操作或理论最早时刻 |
| T6 | 真实输入到达与可操作的已确认观察 | 新 S1 T6Select=**665.5 ms**（T6Input=633.4，选择后32.1ms）；T6Pan **UNVERIFIED** | 旧正式无T6，旧诊断在T8后不能当最早；新证据为实际输入使选择生效的已确认时刻，不声称软件理论最早或所有操作均已可在此完成 |
| T7 | **旧记录**：active decode resolved+complete+正dimensions+visible；**新正式**：被动 loaded+渲染/可见条件 | 旧S1 858.1/S2 847.9ms；新S1/r3被动670.6ms用于同会话T6前后关系，不与旧混算 | 旧主动解码有R2干扰不可全归生产；被动加载/几何不等于精确最终解码/合成/屏幕显示。旧T7→T8为历史范围 |
| T8 | **旧主动解码**全部目标可见ready连续三帧→**新被动**全部目标满足loaded+可见条件连续三帧 | 旧S1 1052.3/S2 1136.8ms；新有效S1/r3 826.0ms | 旧/新阈值不可混算；新T8−T6Select=160.5ms、新T8−T4=156.9ms；无图空集（S0/S3）不是图片ready；浏览器最终光栅/合成不可拆 |
| T9 | pending fetch/XHR=0、正式被动加载/诊断不pending、观测状态安静≥300ms | 旧S1 1343.8/S2 1357.8ms；新S1/r3 1112.7ms | 是稳定后的观察，不是用户必须等待；不代表全部后台或所有帧都无工作 |

**可并行/应延迟的依赖（仅问题线索，不称已证明收益）**：`store.load()` 默认板读取与 `subscribeTopicSession` 等待历史是不同工作，但当前点击进入时当前话题绑定尚未由组件确认；是否已就绪、哪些初始化承担界面/保存上下文正确性、能否延后或并行要单独证实。A1 load 中 target state、visible-range、intents、intent-views、understanding、executions 顺序 await。图片读取与绘制在首批卡发起后异步继续，但读也可以参与显示前步骤；不能从 T5→T8 的时间差直接说全部是可省解码。新收尾：target state真实耗时为个位至十几毫秒，旧0.12–0.22s/0.25–0.33s作为可省上限的依据不成立，B2降RESEARCH；不采用旧 0.12–0.33s/10–30% 收益。T8→T9的安静判据不是用户等待。R4选择成功早于图片全部满足，不证明完全无需等待任何图片才能任何操作；更早是否可行、平移T6均未测。

## 3. 关键实测（raw in data/S0–S4 与 results-summary）

- **历史中位 T**：详见 REPORT §4.5 与其后R1复算行；旧 S1/S2 T5 712.9/719.9ms，旧主动解码 T8 1052.3/1136.8ms，T9 1343.8/1357.8ms；S0 T4 490.15ms、S3 T5 661.2ms，无图T8记录不能当图ready。逐轮见 results-summary.scenarios.*.rounds[].marksMs（旧口径受限）；新S1/r3被动T7/T8 670.6/826.0ms、T6Select 665.5ms单列，不混历史中位。
- **请求量**：S1/S2 首屏全部每轮 8 个不同/目标附件 content GET，字节22,272,382，与期望附件集合逐项相同；S3/S0 0；无额外附件/缺失；S2 初始只有 8 张 DOM 封面（其余 42 图在 far region，平移到 -1180 才加载；首屏密度/复杂度与 S1 一致）。S1 退出重进 8 次/22.27MB，T8 502.7ms 中位比首次快约一倍，但池重建重新完整读取，与首次不同（同文档 vs新文档每轮？正式 S1 同文档真实切回互动，重进资源重建）。
- **可操作性独立诊断**（evidence/diagnostic-cdp-input）：S2 T8后真实 CDP pointer drag 48×32→tx/ty 48/32；反拖回0/0；点s2-text-03 selected[]→['s2-text-03']；800ms后视图未被初始化覆盖。不能证明 T6 的毫秒值，但证明 T8 左右可真实交互。正式T0–T9无该操作、无工具影响正式时序。
- **重复调用与目标板读取**：目标 state 是真实 GET，请求 tDone−t0 约7–22ms；默认板整套请求在旧正式轮确实发生，但“属于现有架构固定成本/业务非必需/可省0.12–0.33s”均未得到证明。是否完全能省/延后与业务正确性、代次有关，B2 仅 RESEARCH 不开发/不实施原型。历史附件读取量仍为每轮8目标首屏（22,272,382B）；不将旧数据反复调用归因为生产开销。verify fresh 窗口/首次整图读取的原观察不作改写。

## 4. 未验证限制
- T0→T1 的 Playwright 自动化延迟/CDP 传输占比不可精确拆；本次不是用户真实键鼠硬件时延；真实后端也非桌面 sidecar。数据未记录 V8/合成具体每段。
- **历史正式轮**无T6；独立T8后诊断不能当精确最早。**收尾 R4** 新一次 S1 选择轮用真实可信指针到达与DOM变化记录 T6Select−T0=665.5ms、−T6Input=32.1ms，T8−T6Select=160.5ms；T6Pan没有有效轮 UNVERIFIED。主动 decode 只做冻结后置诊断，不放回T0–T9；不是理论最早时间，见closeout-corrections。
- 真>100ms帧/Chrome trace无（历史正式）；**不能称主动 decode 开销小**：R2已确认旧探针可能重复主动解码并影响被观测过程，修正为新正式不得调用（仅独立诊断同元素同来源单一在途），新被动T7/T8不拆最终解码/光栅/合成。
- S3 无图片故 T7 N/A、T8 空集合；S0 7 s timeout 设计行为不是挂起。
- 测试不覆盖 120Hz面板呈现、GPU/VRAM、真实 Tauri WebView2；T0前应用启动未计（实验只从互动模式点击开始）。
