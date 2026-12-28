# 统一提问工具与待回答流程 · 接口冻结契约（历史阶段稿，2026-12-12）

> **现行效力（2026-12-21）：** 这是统一提问实现阶段冻结的接口与验收契约，保留原文以追溯。文中的主智能体/A/B/C/D 分工、写域、当时阶段的分支/骨架/禁改/冻结口令只属历史，不是当前任务或协作要求。当前实际结构、旧等待读取的兼容边界见 [架构](architecture.md) §24，标准名与行为语义见 [QIO 术语规范](QIO-Terminology.md)。本文有用的统一提问、整组答案、门禁、草稿与失败续作保护仍按现行实现和专项契约维护，不因加历史标识而删除；不要把历史接口冻结列表或旧验收数字视为当前命令。
>
> 与后续产品的衔接：用户对材料的使用与修改控制、隐藏后的读取边界及主动提出问题的未来设计，由 [设计原则](product/design-principles.md)、[授权规范](product/board-access-and-authorization.md) 与 [历史材料规范](product/historical-materials-and-memory.md) 说明。当前统一提问已有工具和弹窗，真实模型能否主动提出有效问题仍须授权专项实测；旧等待工具/记录并未被删除。
>
> **第三阶段 C 修订说明（2026-12-27，R1–R5 收口）：** 原文中“本轮不发布正文、不落正式回答”的绝对表述只适用于**该次 ask_user 调用及尚未正式交付的正文**；若本轮此前已有合法正式交付的分段正文，提问暂停只丢弃本次调用缓冲，已交付正文必须保留并按逻辑回答保存，续作继承既有任务与答案，不重复模型或工具执行。当前分段正式回答、增量 SSE、保存恢复与话题续作契约见[架构 §25](architecture.md#25-第三阶段-c-分段正式回答增量-sse-与长回复渲染2026-12-27r1r5--最终精简修订)、[phase3c](performance/phase3c.md) 与 [phase3c-contract](performance/phase3c-contract.md)。真实模型行为仍须独立授权验证。

基线：`origin/main` = `integration/2026-12-12` = `8cd1dd7f067bd41b3bf91274c840f9060327d851`
集成分支：`integration/ask-user-20261212`
本文件由主智能体在并行开工前冻结；A/B/C/D 只按本文件实现，不得各自另立字段、状态或接口。
实现需要偏离时先告知主智能体，由主智能体更新本文件与冻结骨架后再改代码。

## 1. 用户行为（唯一口径）

一个弹窗承载一组问题（1..5 道），题型 `text`（填空）与 `choice`（单选，首版不支持多选），
可按任意顺序混排；整组一次提交。额外说明可以作为同组的 `text` 题。

| 操作 | 必须结果 |
| --- | --- |
| 提交回答 | 服务端校验并保存整组答案，接续原请求。信息仍不足时新问题只问剩下关键项（新的一组，旧组 answered）。普通对话继续原任务；互动板提交只交付待确认意图卡。 |
| 稍后回答 | 前端收起弹窗，草稿保留；服务端仍 `waiting`。发送与板面提交保持禁用，保留「回答问题」入口。 |
| × / Esc | 与「稍后回答」完全同一个收起动作（`collapse()`），不写服务端。 |
| 不回答 | 服务端 `declined`，结束本组及等待中的续作，恢复发送与板面提交；已完成的操作保留原记录。 |

待答是**实例级全局门禁**（不是按话题、不是按页码）：收起、切页、切话题、重连都不能解除；
只有「不回答」或「提交回答成功」能解除。板面查看 / 编辑 / 保存草稿不受影响。

## 2. 状态机

问题组（`question_groups.state`）：

```
waiting --submit(answers)--> answered --start continuation--> continuation_state=started
   |                             |
   |                             +-- start 失败 --> continuation_state=failed（答案保留，可重试）
   +--decline--> declined
```

* `waiting`：唯一会让门禁生效的状态；重复提交 / 拒答 / 过期答按库中真实状态处理。
* `answered`：答案已保存（权威），不再阻塞新消息；续作由 `continuation_state` 单独表达。
* `declined`：终态；迟到的答案返回 409 `question_declined`，不改状态、不启动续作。

续作状态 `continuation_state`：`none | starting | started | failed`。
只有 `starting -> started` 或 `starting -> failed` 的 CAS 成功者可以真正 reserve/activate 一轮；
同一组最多放行一次续作轮（`continuation_turn_id` 非空即视为已放行）。
进程在 `starting` 中间退出：启动恢复把它改成 `failed`（reason `interrupted`），答案保留，可重试。

## 3. 数据模型（迁移 89 + 补偿 90）

`backend/src/agent/storage/schema.py` 末尾追加（禁止改历史迁移）：

```sql
CREATE TABLE IF NOT EXISTS question_groups (
    id                      TEXT PRIMARY KEY,
    instance_id             TEXT NOT NULL,
    turn_id                 TEXT NOT NULL,
    topic_id                TEXT NOT NULL DEFAULT '',
    mode                    TEXT NOT NULL CHECK (mode IN ('normal','interactive')),
    delivery                TEXT NOT NULL CHECK (delivery IN ('chat','plan')),
    -- 执行轮（execute）的提问按 plan 落库（CHECK 不含 execute），续作启动时
    -- 按 board_intent_turns 里仍在 active 的认领还原成 execute。
    board_id                TEXT NOT NULL DEFAULT '',
    submission_id           TEXT NOT NULL DEFAULT '',
    origin_message          TEXT NOT NULL DEFAULT '',
    intro                   TEXT NOT NULL DEFAULT '',
    questions               TEXT NOT NULL DEFAULT '[]',
    answers                 TEXT NOT NULL DEFAULT '[]',
    state                   TEXT NOT NULL DEFAULT 'waiting'
                            CHECK (state IN ('waiting','answered','declined')),
    answer_request_id       TEXT NOT NULL DEFAULT '',
    decline_request_id      TEXT NOT NULL DEFAULT '',
    continuation_turn_id    TEXT NOT NULL DEFAULT '',
    continuation_state      TEXT NOT NULL DEFAULT 'none',
    continuation_error      TEXT NOT NULL DEFAULT '',
    continuation_claimed_at TEXT NOT NULL DEFAULT '',
    created_at              TEXT NOT NULL,
    updated_at              TEXT NOT NULL,
    answered_at             TEXT NOT NULL DEFAULT '',
    declined_at             TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_question_groups_state ON question_groups(state, created_at);
CREATE INDEX IF NOT EXISTS idx_question_groups_turn ON question_groups(turn_id);
CREATE INDEX IF NOT EXISTS idx_question_groups_instance ON question_groups(instance_id, state);
-- 注意：board_submissions.delivery 在迁移 35 建表时**已经存在**，存的是本次提交
-- 交付内容（before/after/expressions/baseline）的 JSON，不能复用/覆盖。规划交付标记
-- 必须用新列名，否则会破坏历史提交：
ALTER TABLE board_submissions ADD COLUMN delivery_kind TEXT NOT NULL DEFAULT 'plan';
```

* 新增对象必须同时进 `REQUIRED_OBJECTS`（表 / 列 / 索引），补偿迁移 90 里逐项有对应语句，
  `COMPENSATION_VERSION = 90`。
* `board_submissions.delivery_kind` 取值 `plan`（板面提交规划，历史行默认值）｜`chat`（板上普通聊天，
  不落在 submission 上）｜`execute`（已确认意图执行）。规划交付在提交受理时写入，续作/重试继承。
  `delivery` 旧列保持原 JSON 语义，**任何新代码不得读写它当作交付方式**。
  问题组的 `delivery` 只有 `chat|plan`：执行轮提问按 `plan` 落库，续作启动时按
  `board_intent_turns` 中仍 active 的认领还原为 `execute`（并把认领改绑到续作轮，
  保证续作轮收尾能释放/对账）。
* `instance_id` 用 `AppContext.instance_id`（服务端运行信息归属）。启动时 `recover()`：
  其它实例遗留的 `waiting` 组归属到本实例（门禁与读取继续有效）；其它实例遗留的
  「answered 且可重试续作」组也一并接管（否则重启后「重试」入口消失）；`starting` 的
  续作改为 `failed/interrupted`，可重试。
* 事件分类：`QUESTIONS_CHANGED` 归入 `api/bus.py` 的 `CRITICAL_EVENTS`（既有守卫要求
  每个事件类型必须归类；关键事件丢失后仍有 RESYNC → `GET /api/questions/pending` 兜底）。

## 4. 共享 Python 契约

冻结骨架（主智能体写，A 实现 store/service，B 直接 import）：

* `agent/questions/models.py`：题型、状态、`Question` / `QuestionOption` / `AnswerItem` /
  `QuestionGroup`、`parse_questions()`、`validate_answers()`、`QuestionValidationError`、
  `QuestionGroup.public()`（API camelCase 形状）。**不得改动字段名与错误码**。
* `agent/questions/service.py`：A 实现下列公开函数（签名冻结）：

```python
create_group(conn, *, instance_id, turn_id, topic_id, mode, delivery,
             board_id="", submission_id="", origin_message="", intro="",
             questions) -> dict            # QuestionGroup.public()
get_group(conn, group_id) -> QuestionGroup | None
pending_group(conn, *, instance_id) -> dict | None      # waiting 优先；否则可重试续作的 answered
active_gate(conn, *, instance_id) -> dict | None        # 只有 waiting 才返回门禁
submit_answers(conn, group_id, *, answers, request_id,
               start_continuation) -> dict              # 见 §5
decline_group(conn, group_id, *, request_id) -> dict
retry_continuation(conn, group_id, *, request_id, start_continuation) -> dict
recover(conn, *, instance_id) -> dict
# A 另提供（B 可复用，最小集合）：
change_fact(group) -> dict                     # QUESTIONS_CHANGED 载荷
gate_payload(group) -> dict                    # 409 detail 唯一形状
mark_continuation_turn(conn, group_id, turn_id) -> bool  # activate 前落续作轮 id
revision(conn) -> int                          # 持久化变更代次
```

续作回调的宿主方法冻结为 `AppContext.start_question_continuation(group: QuestionGroup) -> dict`
（B 在 `services/app.py` 实现；A 的答复路由只通过 `getattr(ctx, "start_question_continuation", None)`
调用，不 import B 的模块）。返回形状同上。

`start_continuation(group: QuestionGroup) -> dict` 是 B 提供的**同步**回调（service 是同步 SQLite 层；
异步实现按 `turn_unavailable` 落 failed）：
`{"ok": bool, "turnId": str, "state": "started"|"failed", "code": str, "reason": str, "retryable": bool}`。
A 只负责 CAS 占用 `starting`、调用回调、按回调结果落 `started/failed`；**不自己创建 turn**。

## 5. HTTP 接口

所有响应都是 JSON；错误统一 `{"detail": {"error": "<code>", ...}}`（FastAPI HTTPException）。

### GET `/api/questions/pending`
```json
{"ok": true, "pending": <QuestionGroup.public() 或 null>, "retryable": <public 或 null>, "revision": 3}
```
`pending` = 唯一 `waiting` 组（实例级）。`retryable` = 最近一个 `answered` 且
`continuation_state in ("none","failed")` 的组（刷新后仍能给「重试」入口）。只读，不写库。

### POST `/api/questions/{group_id}/answers`
```json
{"requestId": "uuid", "answers": [
  {"questionId": "q1", "text": "..."},
  {"questionId": "q2", "optionIds": ["o1"]}
]}
```
成功（HTTP 200，答案已保存；续作可能失败）：
```json
{"ok": true, "questionGroupId": "qgrp_...", "state": "answered", "replayed": false,
 "continuation": {"ok": true, "state": "started", "turnId": "turn_...", "code": "", "reason": "", "retryable": false},
 "group": {<public>}}
```
* 同 `requestId` 重复到达：返回首次保存的结果（`replayed: true`），不再校验、不再启动续作。
* `answered` + 不同 requestId：409 `question_already_answered`（带 `state` / `questionGroupId`）。
* `declined`：409 `question_declined`。未知组：404 `question_not_found`。
* 校验失败：400 `answer_invalid` + `errors: [{questionId, code, message}]`，零写入。

### POST `/api/questions/{group_id}/decline`
```json
{"requestId": "uuid"}
```
`waiting -> declined`（幂等：同 requestId 重放返回原结果）；`answered` 后拒答 409
`question_already_answered`；`declined` 重放 200。返回 `{"ok":true,"state":"declined","replayed":false,"group":{...}}`。

### POST `/api/questions/{group_id}/continuation`
已保存答案后续作失败的重试入口（不重写答案）：
`{"requestId": "uuid"}`。只在 `answered` 且 `continuation_state in ("none","failed")` 时真正启动；
其它状态 409 / 原样返回；同 requestId 幂等。响应同 answers 的 `continuation` 段。

### 门禁
`/api/turns`（新轮次受理前）、`/api/turns/{turn_id}/resend`（新轮次前）、
`POST /api/interactive/boards/{board_id}/submissions`（新提交受理前）返回 HTTP 409：
```json
{"detail": {"error": "question_pending", "questionGroupId": "qgrp_...",
            "pending": true, "questions": [<public questions>],
            "reason": "有一组问题等待回答：提交回答或明确不回答后才能继续。"}}
```
以下入口**不拦**：已受理请求的回执查询、`GET /api/turns/by-request/*`、问题答复/拒答/重试、
板面草稿保存（GET/PUT drafts）、板面状态读取、事件流。

## 6. 工具与主循环（B）

工具名 `ask_user`，参数（pydantic `AskUserArgs`，JSON Schema 由 `json_schema_for` 生成）：

```json
{"intro": "可选一句总说明",
 "questions": [
   {"kind": "text", "prompt": "题干", "placeholder": "可选"},
   {"kind": "choice", "prompt": "题干", "options": [{"label": "选项"}]}
 ]}
```

* 1..5 题；choice 2..8 个选项；题干/选项非空；首版单选（不接受 multiple）。
* 执行时从 `agent/questions/runtime.py` 的当前轮上下文取 turn_id / topic / mode / delivery /
  board_id / submission_id / origin_message，**不接受模型自报**；写入 `question_groups`。
* 成功结果：`ToolResult(ok=True, status="awaiting_input", protocol_version=1,
  code="question_pending", data={"questionGroupId", "state", "questions"}, content=简短人话)`。
* 暂停信号只认：工具名 `ask_user` 且结果成功且 `status == awaiting_input`。其它工具的
  `awaiting_input` 语义保持不变。
* 一个批次里既有 `ask_user` 又有其它工具：先识别提问 → 只执行 `ask_user`，同批其它调用不执行，
  本轮模型循环结束，释放队列位置。`TurnResult` 增加 `paused_for_questions: bool = False`、
  `question_group_id: str = ""`；本轮不发布正文、不落正式回答、不触发兜底回答。
* `TurnContext` 增加：`board_delivery: str = "chat"`（chat|plan|execute）、
  `question_group_id: str = ""`、`question_answers: list[dict] = []`。
* 续作轮：`TurnManager.reserve()` 拿 turn_id → 写 `continuation_turn_id` + 续作绑定 →
  `activate()`。续作消息含原请求、问题与答案、以及「已保存结果在话题历史里」的明确指引；
  `message_kind="question_resume"`（`records.py` 新 KIND，展示「问答续作」）。普通轮继承原话题；
  互动轮继承板面/提交/话题/交付方式。reserve/activate 失败 → `continuation_state=failed`，
  答案保留、可重试；进程中断由启动恢复兜底。

## 7. 互动规划交付（B）

* `board_submissions.delivery_kind` 在提交受理时写 `plan`（列名不能用 `delivery`，那是旧 JSON 列）；`resolve_chat_binding()` 不再把板上普通
  聊天自动续作到 waiting 提交（旧 `board_waiting` 只保留兼容读取/恢复）；新问题只走答复接口，
  且只接续本题对应的提交。
* 规划轮（`board_delivery == "plan"`）：正式正文发布 + 消息持久化两处同时应用交付限制。
  成功提问 → 只呈现弹窗；成功 `board_propose_intents` → 只呈现卡片；两者都没有 → 正常收尾。
  模型先输出一段文字、随后才调用工具的流式场景：正文在工具结果确定前不得对外发布，
  也不得落进历史后被刷新读回。实现方式：规划轮整段缓冲正文，批次出现提问/提案成功即丢弃。
* 卡片仍走 `board_propose_intents` / `intent_service.propose_intents()` /
  `INTERACTIVE_INTENTS_CHANGED` / `IntentLayer.vue`；以原提交规划交付身份去重，
  重试/超时查证/事件重放回读已生成卡片，不产生第二批。

## 8. 前端（C）

* 共享状态：`frontend/src/stores/questions.ts`（pinia）。字段：
  `pending`（服务端 public 组）、`retryable`、`expanded`、`drafts`（按 groupId + questionId）、
  `submitState: "idle"|"submitting"|"failed"|"saved"|"retrying"`、`errors`、
  `dismissedGroupId`、`collapsed`。动作：`refresh()`、`open()`、`collapse()`、`submit()`、
  `retryContinuation()`、`decline()`、`setDraft()`。计算：`sendBlockedReason`、`canSend`。
  `collapse()` 只改前端；`dismissedGroupId` 保证事件重放 / 页面重读不反复自动弹开。
* 弹窗：`frontend/src/components/questions/AskUserModal.vue`，挂在 `App.vue`，复用
  `QModal.vue` + `stores/modalArbiter.ts`（`modalId="ask-user"`，`modalKind="confirm"`，
  审批 `approval` 优先级更高）。标题居中、14px 圆角、主题变量、焦点恢复；正文溢出滚动、
  底部三个动作始终可见：`不回答` / `稍后回答` / `提交回答`（主按钮）。`×` 与 Esc 走
  `collapse()`。
* 自动打开：仅当当前页面与组来源一致（normal → 对话页；interactive → 互动板页）且没有被
  `dismissedGroupId` 抑制；审批弹窗优先。关闭后事件重放不得自动重开。
* 发送门禁：`Composer.vue` 的按钮、Enter、发送确认、重试统一读 `sendBlockedReason`；
  互动板 `SubmitCluster.vue` 与 `stores/interactive.ts` 的 `submitBlockedReason` / `submit()`
  读同一状态；待答时在原发送/提交区提供唯一一个「回答问题」入口，窄布局也能打开。
* 失败处理：答复请求失败（未保存）→ 保留弹窗与输入、显示错误、可重试；答案已保存但续作失败
  → 保留已保存答案并给「重试」（走 continuation 接口）。题型校验由服务端错误码驱动。
* 事件：后端发布 `QUESTIONS_CHANGED` `{questionGroupId, state, mode, delivery}`，前端只据此
  重新 `refresh()`；刷新 / 重连 / 重启从 `GET /api/questions/pending` 恢复。

## 9. 文件归属（并行期独占；冲突由主智能体裁决）

| 角色 | 独占文件 |
| --- | --- |
| A | `backend/src/agent/questions/models.py`（骨架已冻结，只补实现）、`service.py`、`store.py`、`backend/src/agent/storage/schema.py`、`backend/src/agent/storage/migrate.py`、`backend/src/agent/api/server.py`、`backend/src/agent/api/interactive_store.py`、`backend/src/agent/api/events.py`（新增 `QUESTIONS_CHANGED`）、`backend/tests/test_questions_*.py` |
| B | `backend/src/agent/questions/tool.py`、`runtime.py`、`backend/src/agent/core/loop.py`、`core/turn.py`、`backend/src/agent/services/turn_orchestrator.py`、`services/app.py`、`backend/src/agent/interactive/submission.py`、`program_turn_retry.py`、`records.py`、`backend/src/agent/prompts.py`、`backend/tests/test_ask_user_*.py` |
| C | `frontend/src/stores/questions.ts`、`frontend/src/components/questions/**`、`frontend/src/App.vue`、`frontend/src/components/Composer.vue`、`frontend/src/components/interactive/SubmitCluster.vue`、`frontend/src/stores/interactive.ts`、`frontend/src/services/*`、`frontend/src/__tests__/**`、必要的 `frontend/src/styles/*`（只加变量/类，不改设计规范） |
| D | 只写测试：`backend/tests/test_ask_user_integration_*.py`、`frontend/src/__tests__/questions-*.spec.ts`；不改生产代码 |

冲突点裁决：`service.py` 由 A 实现、B 只调用；`submitBlockedReason` 由 C 改，A 不碰前端；
D 发现生产代码缺陷只报给主智能体，不直接改。

## 10. 验收（D 主写，A/B/C 各跑定向）

1. 单题填空、单题选择、多题混排：按题精确保存并接续；错误题型/空答案/非法选项可纠正。
2. 稍后回答 / × / Esc 行为一致；重开草稿仍在；跨页面与重连后按钮、Enter、直接请求均被拦；
   「不回答」后恢复；板面草稿仍可保存。
3. 普通对话执行中提问，答复后继续原请求；互动板明确提交直接出卡，歧义答完只出卡；
   流式正文不闪现、历史重读无正文、确认前无板面写入。
4. 双击提交、响应丢失、应用重启、续作失败重试、卡片已写入但响应丢失：答案不丢，
   不重复执行 / 不重复生成卡片。
5. 真实界面普通宽度与窄窗口：键盘、输入法、触底操作、焦点恢复、与审批弹窗先后顺序。

## 11. 兼容与边界

* 旧 `board_waiting` 记录继续可读、可走原恢复方式；新问题**不再**写旧表，也不走
  `turn_orchestrator` 把 `board_wait_for_input` 拼进 `final_content` 的旧展示路径。
* 普通模式不暴露 `board_*` 工具；`ask_user` 两种模式都可见（互动板聊天也可用）。
* 日志 / 事件 / Trace 不含密钥；新增输出走 `agent/trace/redact.py`。
* 模型调用测试一律 fake/mock provider；不新增真实 Key / 联网依赖。
