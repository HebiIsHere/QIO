# R29-E 独立验收报告（多板 / 话题转场 / 卡片引用）

- 工作目录：D:\qio-dev\r29-e（独立 worktree，只在本 worktree 内工作）
- 分支 / 集成候选：r29/e-verify @ 0bac87cad4f9b22482943ccce66f016b330c2752（0d 基线 + A/B/C1/C2/D + 主 Agent 接线）
- 实现前基线：6d2a9863789fe94d0f720896877625e806e80929
- 依据：docs/multi-board-20261207-contract.md、docs/interactive-mode-contract.md、用户六项验收口径
- 本轮不改任何产品代码；新增仅：本目录证据/脚本、backend/tests/test_r29_acceptance_context.py、frontend/src/__tests__/r29-acceptance/r29-acceptance-entries.test.ts
- 模型声明：浏览器验收里唯一的模型是本地假厂商（scripts/e2e_fake_provider.py，不联网、无真实 Key），只用来产出一次真实 switch_topic 工具调用；审批、权威事件、导航、转场全部走真实后端 + 真实前端链路。用到假厂商的结论只证明「QIO 自己的链路对」。

## 0. 环境与数据

- 隔离服务：后端 127.0.0.1:8755、前端 Vite 127.0.0.1:5321、假厂商 127.0.0.1:8796
- 隔离数据：D:\qio-dev\r29-e\_evidence-data（QIO_DATA_DIR，QIO_DEV_INSECURE=1、QIO_ENABLE_TEST_EVENTS=1）
- 造数（真实表 / 真实服务，不是假 UI 数据）：docs/r29-evidence/seed_data.py
  - 2 个真实话题（R29 验收话题甲 / R29 验收话题乙），每话题一块真实板面；
  - 甲板 5 张卡：文字卡 3 张 + 文件卡 2 张（一张 readable/后变 retryable、一张真实删除后 cleaned）；
  - 文字卡 c_history 有 8 个真实内容版本：第 7 版挂到 2 条真实消息上，第 8 版是当前卡（不参与）；
  - 同名不同副本 c_copy_a / c_copy_b 各自归档 + 引用；
  - 输出事实 docs/r29-evidence/seed-facts.json。
- 启动/停止脚本：serve.py、stop_servers.py；审批造数：make_approval.py；浏览器脚本：browser_transition.py

## 1. 命令与真实输出摘要

### 1.1 既有 A/B/C1/C2/D 定向用例（E 只读复跑，不全量）

- cd backend; .venv\Scripts\python.exe -m pytest tests/test_r29_card_references.py tests/test_r29_message_card_refs.py tests/test_r29_topic_board.py -q
  → 33 个点（33 passed，0 failed，0 error）
- cd frontend; npx vitest run（9 个 r29-*.test.ts）
  → Test Files 9 passed (9) / Tests 91 passed (91)

覆盖确认（读源码 + 读用例后）：A（话题—板绑定、A→B→A 内容/topicId、保存/提交带 topicId）、B（版本规则、删卡历史、readable/retryable/cleaned、分页、写失败重试、引用工具可信轮次）、C1/C2（登记在 POST respond 之前、权威事件精确匹配且只消费一次、双击/旧事件/过期/跨实例 seq、拒绝不登记、互动页转场接线、三处引用入口）、D（switchFrame 三段纯函数、800/920/800、非线性中间值、减少动态/无 WebGL/投影失败降级、组件编排）。

### 1.2 E 新增最小回归（只补既有用例没覆盖的条目）

- backend/tests/test_r29_acceptance_context.py：服务端上下文装配 card_references 块——第 7 版被真实引用后块中可读且版本=7；第 8 版不参与时正文不进任何上下文块；删当前卡后历史仍可读；同名不同副本各带自己的内容。
  命令：pytest tests/test_r29_acceptance_context.py -q → 1 passed
- frontend/src/__tests__/r29-acceptance/r29-acceptance-entries.test.ts：引用胶囊 / 引用侧栏没有切题类按钮或话题选择入口（契约 §0），既有「关闭引用预览」入口仍在。
  命令：npx vitest run src/__tests__/r29-acceptance/r29-acceptance-entries.test.ts → 2 passed

### 1.3 入口/审批基线对照（源码级）

git diff --stat 6d2a9863..HEAD -- frontend/src/components/approval/TopicApprovalContent.vue frontend/src/components/approval/UnifiedApprovalModal.vue frontend/src/components/conversation/UnifiedApprovalLayer.vue frontend/src/components/conversation/ComposerEntries.vue
→ 输出为空：这 4 个承载「话题审批界面 / 审批入口」的文件与基线逐字节相同。
baseline_topic_buttons=5  now_topic_buttons=5（TopicApprovalContent 的既有 5 个 data-test 决策/收口按钮数量一致）

R29 只改 stores/unifiedApprovals.ts（批准前登记、拒绝/失败时 cancel）与 stores/events.ts（accepted 且 origin=topic_operation 时才消费），审批按钮/入口原位置原数量。

### 1.4 真实浏览器（Playwright + 系统 Chrome，1440x900）

真实链路：假厂商返回 switch_topic(topic_id=甲, intent=suggestion) → 后端生成真实 topic_switch 待审批（operation_id / param_version=1 / base_nav_version=2 / from/to 全为真实字段）→ 浏览器点「转到并回答」→ 重连后的权威位置事件 → 转场覆盖层逐帧采样（真实 getComputedStyle）。

审批弹窗（真实申请存在时）实测 DOM：只有既有 5 个可聚焦控件，Tab 循环恰好 5 站：
待审批 1 → 结果与历史 → 关闭（稍后处理）→ 在当前话题回答 → 转到并回答 → 回到第一站。
普通态与真实申请态都没有新增切题按钮/下拉/确认条。

转场采样（browser-transition-evidence.json，293 帧含覆盖层）：
- 阶段时间线：t=200ms compressing → t=1006ms rotating → t=1939ms expanding → t=2769ms 结束（≈806 / 933 / 830 ms，与契约 800 / 920 / 800 一致）
- 收束段真实中间值（.btt-board-crop 的 computed transform/opacity，不是 class 断言）：
  t=253: opacity .994, scale(.998,.998), translate(1.6,1.1)
  t=505: opacity .361, scale(.754,.757), translate(190.7,125.9)
  t=755: opacity 1.2e-5, scale(.114,.126), translate(686.6,453.3)
- 星球层 opacity 0→1（t=381 起可见），收束末帧与旋转首帧连续。
- 切换结果按真实状态回读：A→B 后板面 ["c_b1"] / 1 张卡片；B→A 后板面 ["c_history","c_copy_a","c_copy_b","c_file_ok","c_file_clean"] / 5 张卡片（= 目标话题真实板面，不是旧板）。
- 刷新重放：overlayCount=0（同一权威事件不再播一次）。
- 假厂商从甲切甲（目标=当前话题）时：overlay=0 / 无动画，不误播。

## 2. 六项逐条结论

### 1) 既有入口与审批回归 —— PASS（结构/入口层面）；审批「只受理一次」有组件级证据、浏览器只实测批准一次

- 两种模式 + 星球页：审批入口仍在原位置（对话页输入区第⑤项「N 审批」、互动页同一事项行第⑤项、非聊天页顶部既有入口）；浏览器对话页实测「1审批」按钮、互动页实测同一 aria 入口；星球页截图见 screenshots/r29-12-planet-topics.png（2 个真实话题）。
- 正常态与真实申请态都没有新增切题按钮：审批层 4 个文件与基线 diff 为空；真实申请弹窗可聚焦控件 5 个且全部是基线 topic-stay / topic-approve / topic-approval-close + 队列/历史 tab；Tab 循环实测 5 站。
- 批准 / 拒绝各一次只受理一次：组件级用例（r29-board-switch 23 项、r29-interactive-switch 13 项）覆盖双击只登记一次、拒绝 cancel、失败/过期清等待；浏览器本次实测真实批准一次（后端审批被消费、转场只播一次）。浏览器内的「双击/拒绝」未单独实测（见未验证项）。

证据：screenshots/r29-01-conversation-normal.png、r29-01b-conversation-with-real-request.png、r29-02-conversation-topic-approval.png、r29-04-interactive-topic-approval.png、r29-12-planet-topics.png

### 2) 动画和批准身份 —— PARTIAL：身份/一次性/几何中间值 PASS；「新板展开」视觉层 FAIL

- PASS：只有真实权威事件匹配后才播（组件用例 + 真实链路只播一次；假厂商同题不播）。
- PASS：旧板收束 → 球体转向 → 新板展开三阶段真实发生，三段时间与契约一致；收束段尺寸/位置/透明度出现真实非线性中间值（数值见 §1.4），旋转段星球 opacity 0→1。
- FAIL（真实浏览器观察）：展开段的「目标板容器」.btt-target 的 computed opacity 全程恒为 0（采样 min=max=0），.btt-marker/.btt-label 在转向段 opacity 也恒为 0；展开段出现约 0.5s 的整屏空白（screenshots/r29-05-transition-1900ms.png），目标板是被遮罩淡出「露出」而不是「从话题点展开」。组件/几何单测断言了 switchFrame 的中间值，但真实 DOM 这一层没有出现对应中间值。
- 最小复现：真实审批批准后，在 expanding 阶段每帧读 document.querySelector('.btt > .btt-target') 的 computed opacity → 恒 0；1900ms 截图整屏空白，2500ms 才看到真实板。脚本见 browser_transition.py。

### 3) 状态隔离和降级 —— PARTIAL（有覆盖的 PASS；若干降级路径 UNVERIFIED，另有一个契约缺口 FAIL）

- PASS（浏览器真实链路）：A→B→A 两次真实审批切换后，目标板面/卡片分别是 B 的 ["c_b1"] 与 A 的 5 张卡；刷新后不再重播转场。
- PASS（组件/单元）：A 保存/迟到的旧读取不覆盖 B、保存/提交各带自己的 topicId（r29-topic-board 7 项）；减少动态 / 无 WebGL / 投影失败降级（r29-board-transition 17 项、r29-transition-component 10 项）；缩窗/断线/离开清覆盖层（r29-interactive-switch）。
- UNVERIFIED（浏览器）：A 保存或任务在途时切 B 的草稿/视角/任务归属（r29 定向用例只测到内容/topicId，未测草稿/视角/在途任务，浏览器也未注入在途保存）；快速连续切换；目标板加载失败后的真实重试（组件级有）；转场中离开；窄窗键盘；暗色（有截图 r29-08-narrow-900x620.png、r29-09-dark-interactive.png、r29-10-dark-conversation.png，但键盘/交互未逐项验证）。
- FAIL/契约缺口（浏览器）：从对话页（话题甲）进入 #/interactive，互动页板面是未绑定的默认空板（「尚未保存过」，0 张卡），没有按当前真实 topic_id 解析板面；切换后刷新也会回到空板。只有「话题发生变化（真实审批切换）」时 watcher 才触发 bindToTopic。最小复现：对话页停在甲 → 打开 #/interactive → 板面空（screenshots/r29-03-interactive-entry.png、r29-13-interactive-default-board-gap.png、r29-07-interactive-after-reload.png）。契约 §2.4/§4.3 要求板面按真实 topic_id 解析。

### 4) 历史引用和参与规则 —— PARTIAL：第 7 版可读 / 第 8 版不可见 PASS（服务端）；三处同版与「参与后可比较」UNVERIFIED

- PASS（新增后端用例）：第 7 版被引用后进入上下文 card_references 块（version=7、正文一致）；当前卡第 8 版不参与时正文不出现在任何上下文块；删当前卡后历史仍可读；同名不同副本按真实内容各自区分。
- PASS（既有后端用例）：版本只在内容变化时 +1、同名同大小不同字节是新版本、删卡保留归档、readable/retryable/cleaned、清理后仅标题、临时失败可重试且不谎报清理、SQL 分页。
- PASS（浏览器，普通对话）：消息胶囊「历史说明卡 · 第 7 版」×2、两张同名卡各「同名观测卡 · 第 1 版」、文件卡「待重试」、清理卡「已清理」；点胶囊打开引用侧栏可读第 7 版正文；文件卡清理态只显示历史标题（r29-11-reference-sidebar-text.png）。
- UNVERIFIED：普通对话 / 互动 / 星球三处浏览器实读「同一历史版」（组件用例覆盖互动「相关对话」与星球筛选，本次浏览器只实测普通对话）；「第 8 版按原规则参与后才可比较」本轮没有任何用例或浏览器证据覆盖最后一步（服务端只证明未参与时读不到），如实记为缺口。

### 5) 三处引用入口 —— PARTIAL PASS

- 消息胶囊：浏览器实测（6 枚，文案「卡名 · 第 N 版」，含 cleaned/retryable 状态）。
- 互动板卡片「相关对话」：组件用例 5 项通过（真实 board_id+card_id 分页、点行上报来源消息、删卡后历史可读且隐藏定位入口）；浏览器未逐项实测（互动页初始板未绑定，卡片状态难以在真实页面展开）。
- 星球讨论记录按卡片筛选：组件用例 3 项通过（真实 cardId 筛选、返回恢复滚动/筛选、既有导航不受影响）；浏览器未实测（未完成真实星球→讨论记录→点胶囊的实拍）。
- 引用侧栏无切题按钮：新增前端用例 2 项通过（胶囊/侧栏无切题动作或话题选择入口，关闭动作仍在）。

### 6) 异常恢复 —— PARTIAL PASS

- PASS（组件/单元）：权威事件只消费一次；旧事件/过期/跨实例 seq/双击不误播；转场取消/卸载清理 RAF 与场景；更高代次导航、离开页面、缩窗、断线清覆盖层（r29-board-switch、r29-interactive-switch、r29-board-transition）。
- PASS（浏览器）：真实事件刷新重放不重播（overlay=0）；同题批准不误播；目标板加载成功才收口（组件用例）。
- UNVERIFIED（浏览器）：断线/离开/缩窗/更高代次清理、目标板加载失败的真实重试、双击批准的浏览器级只受理一次（组件级有，浏览器未注入）。

## 3. 截图清单（docs/r29-evidence/screenshots/）

- r29-01-conversation-normal.png：对话页正常态（话题甲、6 条真实消息、引用胶囊）
- r29-01b-conversation-with-real-request.png：对话页存在真实话题申请（入口计数 1）
- r29-02-conversation-topic-approval.png：对话页现有话题审批界面（真实申请，基线控件 5 个）
- r29-03-interactive-entry.png：互动页首次进入（未绑定默认空板；契约缺口）
- r29-04-interactive-topic-approval.png：互动页打开统一审批层（真实申请，输入区第⑤项入口）
- r29-05-transition-150ms / 600ms / 1200ms / 1900ms / 2500ms / 3200ms.png：真实批准后的转场关键帧（收束/转向/展开）
- r29-06-interactive-after-switch.png：转场完成后的目标板面（真实结果）
- r29-07-interactive-after-reload.png：刷新后不重播、但回到空板（同 §3 缺口）
- r29-08-narrow-900x620.png：窄窗（900×620）
- r29-09-dark-interactive.png / r29-10-dark-conversation.png：暗色（data-theme=dark）
- r29-11-reference-sidebar-text.png：引用侧栏（文字卡第 7 版可读）
- r29-12-planet-topics.png：星球页（2 个真实话题）
- r29-13-interactive-default-board-gap.png：互动页默认空板（首次进入缺口，复现用）

## 4. 未验证项（不美化）

1. 浏览器实拍「拒绝 / 双击 / 过期 / 断线 / 重连重放」——只有组件级证据；本次浏览器只实测批准一次 + 刷新重放 + 同题不播。
2. 星球讨论记录「按卡片筛选」与互动板「相关对话」的浏览器实拍（组件用例通过，未实拍）。
3. 三处（普通对话/互动/星球）浏览器实读同一历史版。
4. 「第 8 版按原规则参与后才可比较」：本轮没有用例/浏览器证据覆盖参与后的可比较步骤（服务端只验证未参与时读不到）。
5. A 在途保存/任务时的草稿、视角、任务归属；快速连续切换；目标板加载失败后的真实重试（浏览器）。
6. 减少动态 / 无 WebGL / 投影失败 / 转场中离开 / 窄窗键盘的浏览器级验证（组件级通过）。
7. 真实模型（本轮按项目铁律用假厂商）；暗色/窄窗仅截图，未做键盘交互验证。

## 5. 复现方式

1) backend\.venv\Scripts\python.exe docs\r29-evidence\seed_data.py
2) backend\.venv\Scripts\python.exe docs\r29-evidence\serve.py
3) backend\.venv\Scripts\python.exe docs\r29-evidence\make_approval.py
4) "C:\Users\zxy\AppData\Local\Programs\Python\Python312\python.exe" docs\r29-evidence\browser_transition.py
5) backend\.venv\Scripts\python.exe docs\r29-evidence\stop_servers.py

证据文件：docs/r29-evidence/browser-transition-evidence.json（751 帧采样 + DOM/阶段/结果回读）、seed-facts.json（造数事实）。


---

## 集成后复测与修复（主 Agent，2026-12-07 21:30-21:45）

本报告的浏览器逐帧证据拍摄于候选 `0bac87ca`。其后主 Agent 在 `bdf5cc14` 修复了本报告指出的两项问题，并完成唯一全量批次的失败修复：

1. **默认空板缺口（第 3 项 FAIL）已修**：`InteractiveView` 在页面事实读取完成后订阅会话话题，并对当前真实 `topic_id` 立即解析/绑定自己的板面；本报告 `r29-03/r29-07/r29-13` 的「默认空板」不再复现（主 Agent 真实浏览器截图 `05-interactive-topic-board-dark.png` 显示 3 张真实卡片，非空板）。
2. **展开段目标板恒空（第 2 项 FAIL）已修**：`BoardTopicTransition` 现在在展开阶段克隆**真实目标板**（点阵/卡片/连线）作为目标舞台内容，而不是只有底纹的空占位；克隆时剔除源舞台里包含的转场覆盖层自身（这是目标层 opacity 恒 0 的根因）。组件/几何测试 27 passed + `vue-tsc` exit 0；真实浏览器复拍为目标修复后的 **UNVERIFIED**（隔离验收服务的真实审批链路需要假厂商凭据，复拍环境未重新拉起）。
3. **全量批次失败修复**：后端 4 条冻结面守卫（上下文 key 17→18、工具 12→13、补偿版本 84→88、新工具中文标签）与前端 13 条（会话上下文测试改桩、星球筛选圆角走 token）已修；只复跑失败用例与直接相邻回归：后端 116 passed、前端 15 files / 137 passed、`vue-tsc` exit 0、`check_docs` 通过。

证据路径：`docs/r29-evidence/`（E 的原始 14 张截图与逐帧 JSON）与 `docs/r29-evidence/A0-成果总览.png`（主 Agent 当前代码的带标注真实界面）。
