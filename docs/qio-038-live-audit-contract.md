# QIO 0.3.8 实测问题修复 · 协作契约（17 项）

**基线**：`integration/terminology-20261212 @ 6c8da6ca0092010fa7edd44e09b96c9a81b4ea86`
（开工前已 `git fetch --all`：远端该分支没有更新的提交，17 项均需本分支修复）
**集成分支**：`fix/qio-038-live-audit`
**产品术语**：一律按 `docs/QIO-Terminology.md`（互动板 / 卡片 / 成果卡 / 意图 / 意图卡 / 卡片引用 / 消息区 / 审批弹窗 / 记忆与整理 / 模型与服务 …）

本文件是**共享文件写入权**与**跨修复事件/数据合同**的唯一来源。改共享文件前先看这里；需要改合同，
先在交付里说明，由主智能体统一改本文件，不允许各修复自己另加一套状态同步。

---

## 一、共享事件与数据合同（主智能体已实现，任何人不得另写一套）

### 1.1 `MESSAGE_FACTS_CHANGED` —— 消息事实实时同步（#4 引用实时更新、#15 媒体读取回执）

**为什么是一个事件**：卡片引用与媒体读取回执都是「某条**已存在**的消息上多了一条真实发生的事实」，
历史页里它们的形状（`message.cardRefs` / `message.media_facts`）就是唯一权威。
两个事件只会让去重、补读、重连重放各写一遍。

| 位置 | 实现（已就位） |
| --- | --- |
| 事件类型 | `backend/src/agent/api/events.py::EventType.MESSAGE_FACTS_CHANGED` |
| 总线分类 | `backend/src/agent/api/bus.py::CRITICAL_EVENTS`（丢帧会让页面停在旧事实） |
| 发布器 | `backend/src/agent/interactive/message_facts.py::publish_message_facts_changed` |
| 前端收件 | `frontend/src/services/events.ts::EVENT_TYPES` → `frontend/src/stores/events.ts` |
| 前端合并 | `frontend/src/stores/session.ts::applyMessageFacts`（唯一合并入口） |

载荷（**逐字段固定**）：

```jsonc
{
  "message_id": "库里的消息 id（权威定位）",
  "topic_id": "话题 id",
  "turn_id": "轮次 id（乐观消息只有它相同）",
  "reason": "changed",
  "card_refs": [ /* 与 GET 历史页 message.cardRefs 逐字段同形（见 1.2） */ ],
  "media_facts": [ /* 与 GET 历史页 message.media_facts 逐字段同形（见 1.3） */ ]
}
```

* 只带**这次真的变了**的那一类事实；两类都没有 = 不发事件；
* 客户端定位顺序：本地 `id === message_id` → 该轮用户消息（`turnId === turn_id && role === "user"`）
  → 都找不到就暂存，历史落地时由 `_historyMessage` 合并（不新建假消息、不丢事实）；
* 幂等：按 `refId` / 附件 `id` 覆盖合并，重复投递与重连重放都只留一份；
* 本机已移除的引用（R29 `removedCardRefIds`）仍然优先：重放事件不会把它加回来。

**#4 要做的**：在 `board_tools.py` 的引用归档/关联**提交成功之后**调用发布器，
`card_refs` 用 `card_references.message_ref_summaries(conn, [message_id])[message_id]`
（与历史页同一份投影，不允许自己拼字段）；失败只告警、不影响工具结果。

**#15 要做的**：在媒体材料真正**放进最终模型请求之后**，用同一个发布器发 `media_facts`（形状见 1.3），
`message_id` 为该轮用户消息、`turn_id` 为该轮；同时把同一份事实写进消息历史
（`server.py` 历史页 `message.media_facts`），保证「实时收到」与「刷新后」是同一份事实。

### 1.2 `cardRefs` 摘要形状（`card_references.message_ref_summaries` 投影，勿另写）

```jsonc
{ "refId": "…", "archiveId": "…", "cardId": "…", "version": 3,
  "title": "显示名称", "kind": "text|file", "availability": "readable|retryable|cleaned" }
```

前端 `historyCardRefs()` 逐字段读、缺字段整条跳过；版本必须是有限数字（不许编造「第 1 版」）。

### 1.3 `media_facts` 形状（`interactive/materials._media_entry`，勿另写）

```jsonc
{ "id": "原附件 id（视频抽样帧必须映射回原视频附件）", "label": "原文件名",
  "source": "image_delivered|image_unsupported|audio_delivered|audio_unsupported|
             audio_transcribed|video_delivered|video_sampled|video_unsupported",
  "read": true, "reason": "失败原因（可选）", "frames": [{"at": 0}], "bytes": 12345,
  "range": {"start": 0, "end": 12}, "engine": {"provider": "…", "model": "…"}, "at": "…" }
```

* **没有 `source` 的行不成事实**（前端只会说「这次没有交付事实」，不编造已交付）；
* 前端 `components/mediaFacts.ts` + `MessageItem.vue` 已经是渲染层，**不要**再写第二份映射。

### 1.4 `INTERACTIVE_INTENTS_CHANGED` 扩展 —— 板面同步（#2 成果卡生成后要刷新才出现）

现有事件（`intent_service.publish_intents_changed`）只讲意图清单。**扩展，不新建事件** ——
用户说得很清楚「`INTERACTIVE_INTENTS_CHANGED` 和 `TURN_END` 只更新了执行记录」：

* 载荷**只增不改**：`{board_id, submission_id, intent_ids, statuses, reason, board_version?: int, cards_changed?: bool}`；
* `board_version` 必须是**已提交写入之后**的板面持久化版本（读库，不是内存计数）；没有可靠版本时**不填**，
  并把 `cards_changed` 置 true（前端按「可能变了」处理）；
* 前端在 `stores/interactive.ts` 增加 `applyInteractiveBoardChanged({board_id, board_version, cards_changed})`：
  **复用既有 `refreshBoardFromServer(board_id)`** 与版本核对 / 草稿合并逻辑，按 `board_id` 更新**正确板面**；
  非当前板忽略（不写别人的板），`board_version <= 已应用版本` 直接跳过（旧响应不得覆盖新状态）；
* `TURN_END` 作为**事件丢失时的补读**：本轮结束后对当前板面做一次合并刷新的兜底（有界、去抖、幂等；
  不得改动用户正在编辑的草稿、不得跳视野）。事件先行时不重复刷新。

---

## 二、共享文件写入权（谁可以改哪个文件）

> 每个修复在自己的工作树 + 自己的分支（`fix/qio-038-live-audit-a…f`）里干活。标「主」的文件由主智能体在集成时统一合并；
> 其它修复**不许**改。任何跨范围需要改的文件，先在最终报告里写清「文件 + 为什么 + 具体 hunk」，由主智能体合。

| 文件 | 写入权 | 说明 |
| --- | --- | --- |
| `backend/src/agent/api/events.py` | 主（已改） | 事件类型表；只允许主追加 |
| `backend/src/agent/api/bus.py` | 主（已改） | 事件分类；只允许主追加 |
| `backend/src/agent/interactive/message_facts.py` | 主（已建） | 共享发布器；只允许主改 |
| `frontend/src/services/events.ts` | 主（已改） | `EVENT_TYPES`；只允许主追加 |
| `frontend/src/stores/events.ts` | 主 + A | 事件分发：A 只加**板面同步**分支；引用/媒体已接好 |
| `frontend/src/stores/session.ts` | 主 + A（引用） + D（媒体） | 已实现 `applyMessageFacts`；A/D 只加自己那部分 action，冲突点写进报告 |
| `frontend/src/stores/interactive.ts` | A | #2 板面同步唯一入口 |
| `backend/src/agent/interactive/card_references.py` | A（#4 发布）+ B（#5 标题 / #3 归档） | 分区不重叠：A 只加发布调用/导出；B 只改 `card_title`、归档投影与读取路径 |
| `backend/src/agent/interactive/board_tools.py` | A（#4 调用点）+ B（#3 读卡） | 不同函数；合并时按语义处理 |
| `frontend/src/components/interactive/BoardCard.vue` / `BoardCanvas.vue` / `SelectionMenu.vue` / `v2/IntentLayer.vue` | C | #9/#10/#11/#12 全在这里；B 不许改 |
| `frontend/src/components/interactive/v2/intentDisplay.ts` / `interactive/intentWorkbench.ts` | C | #8 |
| `frontend/src/components/MessageItem.vue` / `components/mediaFacts.ts` | D | #15 渲染事实（优先复用，不新增映射） |
| `frontend/src/components/approval/UnifiedApprovalModal.vue` / `stores/approvals.ts` | F | #14 |
| `frontend/src/components/models/ConnectionCard.vue` / `components/TurnProcess.vue` | F | #17 / #16 |
| `frontend/src/views/settings/sections/MemorySection.vue`（#6）/ `SearchConfigGroup.vue`（#7） | E | 各有归属，互不交叉 |
| `frontend/src/services/questions.ts` / `stores/questions.ts` | B | #13 |
| `docs/status.md` | 主 | 收口时统一改（`python scripts/check_docs.py` 会查） |

---

## 三、验收与验证纪律

1. **先复现，再修复，再验收**：每条在报告里写「受测 SHA / 复现结果（改前）/ 修改位置 / 定向命令 / 改后实际结果」。
2. **只跑定向回归**：后端 `uv run --frozen pytest <文件或 -k>`；前端 `npx vitest run <文件>`、必要时 `npx vue-tsc --noEmit`。
   **禁止**跑全量 `pytest` / `npm test` / 触发或重跑 CI。
3. **新增用例只补现有覆盖锁不住的具体回归**（不要为了凑数重写已有覆盖）。
4. 前端改动的复测必须**从产品入口**跑（真实页面、真实交互），不接受只看组件单测。
5. 截图：每条前端可展示的修复留**改前 / 改后**两张，放在 `docs/qio038-shots/<项号>-<before|after>.png`
   （用 `scripts/visual_probe.mjs` 或 `scripts/settings-verify/lib/browser.mjs` 驱动本机 Chrome）。
   纯后端不可展示的项不截图，在报告里写明「不可展示」。
6. 提交：每个工作树自己 `git add -A; git commit`，提交信息带 `[skip ci]`
   （本仓库 CI 对所有分支 push 跑完整矩阵，`[skip ci]` 是仓库已用的跳过方式）。**不要 push**、**不要合并**，主智能体统一收口。

---

## 四、17 项清单与归属

| # | 问题 | 归属 | 分支 |
| --- | --- | --- | --- |
| 1 | Markdown 把 `15:00` 显示成 `15` | D | d |
| 2 | 成果卡生成后要刷新才出现 | A | a |
| 3 | 重启后已有文件卡正文和历史副本不可读 | B | b |
| 4 | 消息引用写入后要刷新才出现 | A | a |
| 5 | 文字卡/文件卡引用都显示「未命名卡片」 | B | b |
| 6 | 「立即整理」显示启动，整理记录为空 | E | e |
| 7 | 联网检查把全部不可用显示成「全部通道通过」 | E | e |
| 8 | 首次生成的意图卡写「待再次确认」 | C | c |
| 9 | 意图确认按钮被邻卡遮挡 | C | c |
| 10 | 多选后的「整理」被「纳入提交」挡住 | C | c |
| 11 | 右侧连线锚点误命中尺寸热区 | C | c |
| 12 | 从板面卡片找不到「相关对话」 | C | c |
| 13 | 空答提交把接口错误原文显示给用户 | B | b |
| 14 | 工具审批的标题/按钮/授权范围互相矛盾 | F | f |
| 15 | 模型收到媒体抽样帧，附件显示未读取 | D | d |
| 16 | 累计额度耗尽提示成没有配置 Key | F | f |
| 17 | 已撤销连接仍显示「Key 已验证可用」 | F | f |

**分工调整说明**：#12 从 B 调整到 C —— #9/#10 的修复必然要改 `BoardCard.vue`（邻卡的「复制」「纳入提交」），
#12 的入口也在同一张卡的 `card-more` 菜单里；把 `BoardCard.vue` 的写入权给一个人，
才不会出现两个分支各改一套卡片操作菜单。B 接手 #13（提问表单）—— 它与 #3/#5 的文件完全不重叠。
