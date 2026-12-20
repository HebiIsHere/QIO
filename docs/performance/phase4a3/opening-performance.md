# 互动板打开路径实测（4A3 方向一）

**范围**：A1 固定 5996e4a4 生产源码；正式数据 data/S0–S4 与 evidence 诊断。测量为 Chrome 159 headless Playwright +隔离真实 A1 后端，非 Tauri 桌面。**证据等级以原始 time marks/requests 为准。**

## 1. 实际调用路径（源码静态，A1）

1. **入口**。对话/互动模式共用的真实按钮 `frontend/src/components/conversation/ConversationModeSwitch.vue:55`（`data-target-mode="interactive"`/`"conversation"`）；点击直接 `router.push(target.path)`，路由是整页切换（不是原地隐藏重显），退出 destroy 交互页，重新进入创建新页面/新池。
2. **互动页挂载**。`frontend/src/views/InteractiveView.vue:844` `onMounted → store.load()`；完成后再 `subscribeTopicSession()`（:483 起；watch session.currentTopicId immediate）→`bindTopicBoard(topicId)`（:488 附近）→`store.bindToTopic/selectTopicBoard`（`frontend/src/stores/interactive.ts:5613` 起）。
3. **首次数据加载**。`stores/interactive.ts load()`（:5403）从 `boardId.value` 默认 `board_default`（:131/:451）开始，依次 `refreshBoardFromServer → GET /api/interactive/boards/{id}/state`、`refreshVisibleRange`、`loadIntents`、`loadIntentViews`、`refreshUnderstanding`、`loadExecutions`，然后 `restorePendingSubmission` 等。真正绑定后的 `selectTopicBoard` 是：`GET /api/interactive/topics/{topic}/board` → `fetchBoards()`（列表）→`selectBoard(board)`→`load()` 重新目标板全套。`services/interactive.ts` 是 fetch 封装。
4. **后端**。`backend/src/agent/api/interactive_store.py`：`GET /api/interactive/topics/{topic}/board` 调 `board_store.ensure_topic_board`（:140-170）；`GET /api/interactive/boards/{id}/state`（:172）调 `board_store.load_board` 并序列化整卡数组（`cards/groups/links/selection/...`、baseline、pending、visibleRange）。目标板是 topic 确定性 id（`topic_board_id`）；未知板 `load_board` 会建空板；不在前置做图片读取。后端状态读取在本地 uvicorn 每轮新进程，原始 T2→T3 中位 S1 231/243/219 ms（按各轮；official中位239 ms? 见result-summary）、S2 255/297/232 ms、S3 163/190 ms、S0 48/66 ms（具体见data逐轮：T3−T2 = 679.3−431.1=248.2、711.5−468.4=243.1、783.5−564.6=218.9；S2=255.1、297.4、231.9；S3=190.1、144.2；S0=48.3、66.0）。此段为后端读取/序列化/本机 HTTP 与浏览器解析合计，不单独拆分后端 CPU。
5. **画布/卡片/图片**。`BoardCanvas.vue`：`view` 初始化 `IDENTITY_VIEWPORT {x:0,y:0,scale:1}`（viewport.ts:50）；`restoreViewForBoard` 读 localStorage qio-board-view:boardId 缓存或 `viewAll({quiet:true})`；正式通过只读初始视图 seed（getItem 返回 {0,0,1}）固定首屏；computed `renderedCardsForMount`（:1376）来自 `useBoardRenderPlan.plan.fullCardIds`（useRenderPlan.ts / renderPlan.ts，缓冲/轻量化阈值，未改）；`BoardCard.vue` 每卡 `CardAttachmentPreview.vue` → `attachmentPreview.ts` `acquire`（purpose 'cover'）→ `boardImageResourcePool.ts` 原图 Blob 完整读取（+fresh窗口/verify 校验逻辑）→`attachmentScheduler.ts` 为 Lite 或资源池来源；每卡自有 Object URL；`thumbnailCache.ts` 已有缩略缓存。卡片封面就绪由 `<img data-im="card-cover-img">` 的 complete/naturalWidth/height + `img.decode()` 判断（opening_probe）。
6. **实际打开的首批请求**（三轮同序，每轮 opening.json 可核）：T1 后先 `GET /api/interactive/boards/board_default/state` → 默认板 visible-range/intents/intent-views/understanding/executions → `GET /api/interactive/topics/{真实topic}/board` → `GET /api/interactive/boards` 列表 → `GET /api/interactive/boards/{真实目标board}/state`（T2）→目标 visible-range/intents/...（大致与附件读取交叉）→8 个 `GET /api/attachments/{att}/content`（无 verify、完整 200，22,272,382B）。还有与板无关的 `/api/memory/pending`、`PUT /api/settings/ui` 由其他应用初始化触发，不属于目标板数据/图片。**没有先读另一块板的附件或图片；本轮的初始默认板不在当前话题链，只是默认空/旧板状态全套。**
7. **图片 vs 全部完成**。T2 发目标 state，T3 正文读完；T4 画布挂载、T5 首批卡片可见（骨架）时 8 张封面 img 尚未 decode 完；T7 首张 img decode ready，T8 全 8 ready 并要求连续稳定；T9 fetch/XHR 空、decode 无 pending、状态 300 ms 安静。**模式切换不等全部图片**，但 T2 之前的调用排序把目标板请求推后。

## 2. T0–T9 定义、理论可省时间（方法，不虚构实测）

| 时间点 | 真实含义与本轮观测方式 | 可与 T0 相减 | 缺陷/限制 |
|---|---|---|---|
| T0 | 捕获阶段真实 click 模式按钮（Playwright mouse；CDP 诊断另验证 isTrusted） | 0 | 自动化点击派发+T1 前有浏览器帧调度、路由微任务延迟；不能全归 JS 产品 |
| T1 | Vue router pushState 进入 /interactive（history 包装，不存 query 值） | 实测 S0–S3 中位 283–337 ms | 含 T0→T1 的自动化/事件循环，不是纯产品处理 CPU |
| T2 | 目标 board state GET 发起（fetch wrapper 记录 t0，按 configured boardId 归类） | 433–493 ms | 先默认板/列表/解析才到目标 GET（可优化顺序，实测单调） |
| T3 | 目标 state 响应正文读取完成（tDone） | 490–719 ms | 本地真实后端 T2→T3 约 49–297 ms；不含浏览器布局/图片 |
| T4 | 首个 rAF 存在 .board-surface（挂载完成） | 490–719 ms | 与 T3近同帧；**不能当可操作** |
| T5 | 首个 rAF 至少有 1 张可见卡（探测卡 DOM rect intersect） | S1 712.9/S2 719.9/S3 661.2 ms；S0 N/A（T4 490 ms） | 是骨架和文字可见，图片仍可能 decoding；“首次有效反馈”下界 |
| T6 | 用户可正常操作（真实轻平移/点卡；独立诊断） | 正式未自动标记，UNVERIFIED 精确；独立验证在 T8 后成功 | 不以 DOM 存在判可操作；不把诊断操作塞进首开计时 |
| T7 | 首个采样中存在至少一张目标可见 native img complete+dimension>0+decode resolved+visible（不是单张图片首次呈现的精确时刻） | S1 858.1/S2 847.9 ms | 首张并非全部；T7→T8 各轮 136.9–310.2ms（S1 137.7/194.2/140.7，S2 310.2/136.9/237.1）；目标图是8个可见附件集合 |
| T8 | 所有目标可见 img ready 且连续三帧稳定 | S1 1052.3/S2 1136.8 ms | 无图 S3 空集合不适用；decode 后 raster/合成不可拆 |
| T9 | pending fetch/XHR=0、decode pending=0、观测状态安静 ≥300 ms | S1 1343.8/S2 1357.8 ms | 是稳定后的起点不是用户必须等待；文档中 idle 后台可能仍 rAF/UI，不代表全部后台 |

**可并行/应延迟的依赖**：`store.load()` 默认板全套读与 `subscribeTopicSession` 等待 session history（/api/session/context）互不依赖，若有已就绪 topic 即可并行/优先；目标板 state 与 target visible-range/intents/intent-views/understanding/executions 串行在 load 代码中（load() 顺序 await），其中 intents/understanding/executions 对首批可见卡非必需，可延迟；8 张图片读取/解码在首批卡挂载后并发发起并有资源池单键合并/预算，不必阻塞 T4/T5；T9 的 300 ms 静默是稳定判据，不应被误当图片加载值。**理论最大可省**（仅以实测时间和依赖估算，非实现结果）：默认板前置可能省 T1→T2 的 0.12–0.22 s 左右（不可与后端返回串行时间相加成承诺）；如把非关键 load 子请求延后或用相关数据并行，其耗时上限约已测后端非关键请求 T2 后的 ms 量级但受真实浏览器/网络影响，未逐请求精确拆；图片 T5→T8 中实际解码就绪/到达约 0.25–0.44 s，前端缩码等最多可能改善一部分而不是全部，需实破示证；后台 T8→T9 约 200–340 ms 是稳定/惰性工作，不直接等于用户等待。无实测支持不得把旧 2.6/4/5.5 s 直接除以旧时间当作 4B 预期收益。

## 3. 关键实测（raw in data/S0–S4 与 results-summary）

- **中位 T**：详见 REPORT §4.5；S1/S2 T5 712.9/719.9ms，T8 1052.3/1136.8ms，T9 1343.8/1357.8ms；S0 T4 490.15ms；S3 T5 661.2ms、无图 T8 记录不能当图 ready。逐轮见 results-summary.scenarios.*.rounds[].marksMs。
- **请求量**：S1/S2 首屏全部每轮 8 个不同/目标附件 content GET，字节22,272,382，与期望附件集合逐项相同；S3/S0 0；无额外附件/缺失；S2 初始只有 8 张 DOM 封面（其余 42 图在 far region，平移到 -1180 才加载；首屏密度/复杂度与 S1 一致）。S1 退出重进 8 次/22.27MB，T8 502.7ms 中位比首次快约一倍，但池重建重新完整读取，与首次不同（同文档 vs新文档每轮？正式 S1 同文档真实切回互动，重进资源重建）。
- **可操作性独立诊断**（evidence/diagnostic-cdp-input）：S2 T8后真实 CDP pointer drag 48×32→tx/ty 48/32；反拖回0/0；点s2-text-03 selected[]→['s2-text-03']；800ms后视图未被初始化覆盖。不能证明 T6 的毫秒值，但证明 T8 左右可真实交互。正式T0–T9无该操作、无工具影响正式时序。
- **重复调用实益**：真正的 target state 是 GET，全量 state 数据在内存/前端序列化一次；默认板 full load+全部子 GET 在正式轮请求时间线中确实发生，是当前逻辑正确性/现有加载架构造成的固定成本，不是安全/权限必需；是否完全可省由4B B2开发验证。权限/内容版本校验（verify）在开屏 fresh 窗口不造成重复完整GET；8张均首次内容读取，非不必要的二次整图。

## 4. 未验证限制
- T0→T1 的 Playwright 自动化延迟/CDP 传输占比不可精确拆；本次不是用户真实键鼠硬件时延；真实后端也非桌面 sidecar。数据未记录 V8/合成具体每段。
- 无 T6 自动毫秒；未以同一正式轮做平移/点卡（避免干扰首屏测量，独立诊断另轮）。
- 真>100ms帧/Chrome trace无（正式）；图片 decode时间由探针包装近似，decode() 是浏览器内部异步完成、测量开销小。
- S3 无图片故 T7 N/A、T8 空集合；S0 7 s timeout 设计行为不是挂起。
- 测试不覆盖 120Hz面板呈现、GPU/VRAM、真实 Tauri WebView2；T0前应用启动未计（实验只从互动模式点击开始）。
