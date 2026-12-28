# R29 多板与话题转场：公共契约（历史阶段稿）

> **现行效力（2026-12-21）：** 本文是 2026-12-07 R29 实施阶段的冻结协作契约，原文与当时的唯一来源声明、分工、子 Agent 必读、文件所有权、禁止项及验收次数仅作历史依据，不是当前任务要求。日常开发以 [产品规范](product/README.md)、[设计原则](product/design-principles.md)、[术语](QIO-Terminology.md) 和 [架构](architecture.md) §21–§24 为准。
>
> 仍可作实现与兼容依据的是现有话题—板解析、共享讨论归属、历史归档/引用及转场的结构和保护；[正式产品目标](product/decisions.md) 的一话题一板/上下文同步等由现行规范说明，不能把本文旧冻结约定当作禁止后续演进的理由。文中的旧视觉三段规格与“唯一视觉/动效事实来源”只是当时参照，不约束独立设计系统；具体转场参数若保留属于当前实现维护，不是新的通用视觉标准。
>
> 历史 `checked` 只供旧数据推导的适用范围见 [术语](QIO-Terminology.md) 与架构 §23–§24；历史完整原件与独立副本不能绕过对 QIO 当前的隐藏限制，不能把当时的“历史可读”当读最新或恢复旧写权的依据。授权撤回、重新纳入、多卡依赖及反馈以 [授权规范](product/board-access-and-authorization.md) 为准，可见与遗忘见 [历史材料规范](product/historical-materials-and-memory.md)。

基线：`6d2a9863789fe94d0f720896877625e806e80929`（= origin/main，2026-12-05）。
集成分支：`r29/integrate`。子分支一律本地、不推送，除最终唯一候选分支外。
视觉参照 `QIO_Multi_Board_Demo.html` 在本地工作区未找到（已全盘搜索）；本轮以用户提示词中的
三段规格为唯一视觉/动效事实源，不臆造其它独立确认条。

## 0. 硬边界（所有子 Agent 必读）

- 不新增切题按钮 / 下拉 / 确认条。切换只走现有话题审批（`UnifiedApprovalLayer` +
  `TopicApprovalContent` + `stores/unifiedApprovals.decideTopic`）。星球页选择话题沿用
  `/api/anchor` 手动导航与现有 `continueFrom`。
- 一个话题一块板：同话题的普通对话与互动对话共享同一讨论记录；板面按真实 `topic_id` 解析。
- 既有未绑定板原样保留，不推断归属、不拆分、不清空。
- 只追加迁移；不改历史迁移；主 Agent 统一编号/写入 `schema.py`。
- 颜色只用 `var(--*)`；动效走既有 token 与减少动态规则；模型调用一律 fake provider。
- 每个子 Agent 只跑自己的定向测试；全量批次与 CI 只有主 Agent 各启动一次。

## 1. 迁移编号（主 Agent 分配）

| 版本 | 内容 | 作者 |
| --- | --- | --- |
| 85 | `topic_boards` 话题—板绑定 | A 出草案，主 Agent 写入 |
| 86 | 补偿 85 | 主 Agent |
| 87 | `interactive_card_archives` + `interactive_message_card_refs` | B 出草案，主 Agent 写入 |
| 88 | 补偿 87 | 主 Agent |

迁移模块命名：`agent/storage/migration_r29_topic_boards.py`、
`agent/storage/migration_r29_card_refs.py`，各含 `MIGRATION: tuple[int, list[str]]` 与
`COMPENSATION_DDL: list[str]`。A/B 只交模块文件与 `REQUIRED_OBJECTS` 条目建议，不直接改
`schema.py`/`migrate.py`。

## 2. 一话题一板（A）

### 2.1 表

```sql
CREATE TABLE IF NOT EXISTS topic_boards (
  topic_id   TEXT PRIMARY KEY REFERENCES nodes(id),
  board_id   TEXT NOT NULL UNIQUE REFERENCES boards(id),
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_topic_boards_board ON topic_boards(board_id);
```

### 2.2 `interactive/board_store.py`

```python
class TopicNotFound(ValueError): ...
class NotATopic(ValueError): ...

def resolve_topic_board(conn, topic_id: str) -> dict:
    """只读解析：真实话题节点 + 绑定 + 板面，不创建任何行。
    -> {"topicId","topicName","boardId","created":False}
    未知话题抛 TopicNotFound；节点不是 topic 抛 NotATopic。
    """

def ensure_topic_board(conn, topic_id: str, *, title: str | None = None) -> dict:
    """按真实 topic_id 解析板面；没有则在同一事务里 ensure_board + 插入绑定。
    并发解析必须收敛到同一个 board_id：board_id 用确定性 id
    f"tb_{sha1(topic_id)[:16]}"，INSERT OR IGNORE 后重新 SELECT 绑定。
    -> {"topicId","topicName","boardId","created":bool,"board":{...}}
    话题不存在 / 不是话题 → 对应异常；绝不落到默认板。
    """

def board_of_topic(conn, topic_id: str) -> str | None: ...
def topic_of_board(conn, board_id: str) -> str | None: ...
def board_topic_conflict(conn, board_id: str, topic_id: str | None) -> str | None:
    """写入/执行入口的归属核对。
    - 板已绑定且 topic_id 非空且不等于绑定 → 返回可读冲突原因；
    - 板已绑定而 topic_id 为空：兼容旧客户端，放行（不推断）；
    - 板未绑定：放行（既有未绑定板原样保留）。
    """
```

### 2.3 HTTP（`api/interactive_store.py`，A 负责）

`GET /api/interactive/topics/{topic_id}/board`
→ `{topicId, topicName, boardId, created, stateVersion}`；404 `{error:"topic_not_found"}`，
409 `{error:"not_a_topic"}`。**只解析/按需创建绑定，不返回整板内容**（整板仍走原 `/state`）。

写入入口核对：`PUT /boards/{board_id}/state`、`POST /boards/{board_id}/submissions`、
`POST /boards/{board_id}/intents`、`POST /intents/{id}/...` 请求体可带 `topicId`；
与绑定不符 → 409 `{error:"board_topic_mismatch", boardId, boundTopicId, topicId}`，零写入。
保存/提交带 `topicId` 时，新绑定板的 `topic_boards` 与板面/提交同事务核对（只读核对即可）。

### 2.4 前端

`services/interactive.ts`：
```ts
export interface TopicBoard { topicId: string; topicName: string; boardId: string; created: boolean; stateVersion?: number }
export function resolveTopicBoard(topicId: string): Promise<TopicBoard>;
```
`stores/interactive.ts`：新增 `topicId`（当前板真实话题）、`bindToTopic(topicId)`、
`selectTopicBoard(topicId)`。`bindToTopic` = `resolveTopicBoard` → `selectBoard(boardId)`；
失败只改自己的状态，不覆盖当前板。保存/提交把 `topicId` 一并带上。A→B→A 仍用既有
`stashCurrentBoardSession` / `boardLoadSeq` / `boardSelectSeq`，不得用旧读取覆盖新视图。
普通对话与互动对话共用一个话题讨论记录：互动消息仍按原 `boardId` 归属，服务端以
`turn.board_topic_id` 关联话题（既有字段），不新建第二份消息。

## 3. 卡片归档与引用（B）

### 3.1 表

```sql
CREATE TABLE IF NOT EXISTS interactive_card_archives (
  id               TEXT PRIMARY KEY,
  board_id         TEXT NOT NULL,
  topic_id         TEXT,
  card_id          TEXT NOT NULL,
  content_version  INTEGER NOT NULL,
  title            TEXT NOT NULL,
  kind             TEXT NOT NULL,
  content          TEXT NOT NULL DEFAULT '',
  meta_json        TEXT NOT NULL DEFAULT '{}',
  material_json    TEXT NOT NULL DEFAULT '{}',
  content_hash     TEXT NOT NULL,
  attachment_id    TEXT,
  source_json      TEXT NOT NULL DEFAULT '{}',
  archived_at      TEXT NOT NULL,
  UNIQUE (board_id, card_id, content_version)
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_card_archives_content
  ON interactive_card_archives(board_id, card_id, content_hash);
CREATE INDEX IF NOT EXISTS idx_card_archives_card
  ON interactive_card_archives(board_id, card_id, content_version DESC);

CREATE TABLE IF NOT EXISTS interactive_message_card_refs (
  id         TEXT PRIMARY KEY,
  message_id TEXT NOT NULL REFERENCES messages(id),
  archive_id TEXT NOT NULL REFERENCES interactive_card_archives(id),
  board_id   TEXT NOT NULL,
  topic_id   TEXT,
  source     TEXT NOT NULL DEFAULT 'model',
  state      TEXT NOT NULL DEFAULT 'active',
  created_at TEXT NOT NULL,
  UNIQUE (message_id, archive_id)
);
CREATE INDEX IF NOT EXISTS idx_message_card_refs_message
  ON interactive_message_card_refs(message_id);
CREATE INDEX IF NOT EXISTS idx_message_card_refs_archive
  ON interactive_message_card_refs(archive_id);
```

`content_hash` 只覆盖**内容**：`kind`、`content`、`meta.doc` / 文件身份（name/size/attachment id/字节哈希）、
链接地址与标题、代码语言。**不覆盖** x/y/w/h、checked/hidden/folded/bookmarked/selection/display/version。
文字或附件内容变化 → 新 content_version；移动、缩放、参与开关、重复引用 → 复用同一归档。
同名同大小但字节变化 → 扫描/哈希不同即新版本。附件哈希优先复用
`services/file_identity.py` / `interactive/materials.py` 的真实事实。

### 3.2 `interactive/card_references.py`

```python
def archive_card(conn, *, board_id, topic_id="", card_id, state=None, source="model",
                 copy_attachment=True) -> dict: ...
def attach_to_message(conn, *, message_id, board_id, topic_id, archives, source="model") -> list[dict]: ...
def message_ref_summaries(conn, message_ids: Sequence[str]) -> dict[str, list[dict]]: ...
def card_messages(conn, *, board_id, card_id, offset=0, limit=20) -> dict: ...
def reference_detail(conn, ref_id) -> dict | None: ...
def detach_reference(conn, ref_id) -> dict: ...
def archive_detail(conn, archive_id) -> dict | None: ...
```

- 归档与关联**同一事务**；重复调用幂等（同消息同归档唯一）。
- `availability`：`readable | retryable | cleaned`。
  - 文字卡：`readable`（正文在归档里）。
  - 文件卡：归档时用现有附件服务确保托管副本（同内容可复用）；副本存在 → `readable`；
    已按既有清理规则清除 → `cleaned`（只显示历史标题，禁用预览/下载）；
    临时读不到（权限/忙碌/路径暂不可用）→ `retryable`（可重试，不谎报已清理）。
- 写引用失败：原消息保留，关联可重试；重试复用请求身份（`clientRequestId`），不重复归档。
- 删除当前卡不删归档；移除引用只改本条关联 `state='detached'`。

### 3.3 消息携带与接口

- `GET /api/fragments/{fragment_id}/messages?offset&limit&card_id=`（主 Agent 改 `server.py`）：
  每条消息附 `cardRefs: [{refId, archiveId, cardId, version, title, kind, availability}]`；
  `card_id` 过滤返回**真实整话题**中引用过该卡的记录（分页在 SQL，不筛当前缓存页）。
- `GET /api/interactive/boards/{board_id}/cards/{card_id}/references?offset&limit`
  → `{cardId, card:{exists,title,currentVersion}, references:[...], total, offset, limit}`。
- `GET /api/interactive/card-references/{ref_id}` → 详情（正文/材料、`availability`、
  `file:{available,name,size,downloadUrl?}`、来源消息摘要）。
- `POST /api/interactive/card-references/{ref_id}/detach` → `{ok, detached:true}`（只解绑本条）。
- 不在每条消息里带文件本体或存储路径；摘要只带轻量字段。

### 3.4 模型引用

- 新增工具（`interactive/tool_models.py` + `interactive/board_tools.py` 或临近模块）：
  `reference_board_cards(cardIds: string[], note?: string)`。只允许本轮可信绑定
  （`runtime.require_board_turn()`）且卡片在本轮真实可见范围 / 已真实读取的归档内；
  版本固定为调用时服务端读到的内容版本；执行期间卡片变动不回写。
- 主 Agent 在 `prompts.py` 写统一说明（native/text 共用），在 `turn_orchestrator.py`
  接线：解析候选 → 服务端校验 → 归档 → 挂到**实际讨论该卡**的用户消息；关系不明确不猜。
- 历史材料：`services/context.py` 允许读取引用到的归档版本（只读、带来源）；
  第 7 版在记忆中可用；第 8 版须参与本轮且经原授权/提交路径才可读；当前版不可见时提示
  开启参与并按原流程提供。保存板面不调用模型。

## 4. 申请、权威事件与前端身份（C，主 Agent 改 session/events）

### 4.1 类型（`frontend/src/boardSwitch/types.ts`，C 实现，D 只读）

```ts
export interface ApprovedBoardSwitch {
  operationId: string;
  paramVersion: number;
  turnId: string;
  fromTopicId: string;
  fromBoardId: string;
  toTopicId: string;       // 新建话题时先为空串，权威结果到达后由真实 topic 补全
  navVersion: number;      // 申请时的 base_nav_version；权威事件到达后记录真实 nav_version
}
export type BoardSwitchPhase = "idle" | "awaiting-authority" | "compressing" | "rotating" | "expanding";
```

### 4.2 登记与消费

- 只有现有审批的**批准**点击：在 `stores/unifiedApprovals.decideTopic` 发出
  `POST /api/approvals/{id}/respond` **之前**调用
  `stores/boardSwitch.registerApproval({approvalId, operationId, paramVersion, turnId, fromTopicId, fromBoardId, targetTopicId})`。
  拒绝不登记、不启动转场。
- `stores/events.ts` 在既有位置事件接受逻辑之后（只有 accepted 且
  `origin === "topic_operation"`）调用 `boardSwitch.consumeAuthority(event)`：
  精确匹配 `operation_id + param_version + turn_id + topic_id`，且
  `nav_version` 不低于登记时的 base；匹配后**只消费一次**。HTTP 200、受理、普通通知、
  名称相等都不启动。
- 失败/过期/拒绝/重复/旧 nav/跨实例 seq 回退：清除等待并留在原板，不播放。

### 4.3 交互

- `InteractiveView` 在 `store.topicId` 变化时：若来自已匹配转场 → 等转场；否则正常
  `bindToTopic`。转场期间板面与输入不可交互；结束恢复焦点到目标输入框/折叠把手。
- 切换前保存来源板草稿与视角（既有 `viewState` / `armDraftFollow` 路径），不覆盖目标草稿。
- 权威结果先由既有导航状态推进；动效只展示，成败从状态回读。

## 5. 转场（D）

`frontend/src/composables/useBoardTopicTransition.ts` 导出：

```ts
export const BOARD_SWITCH_DURATIONS = { compressing: 800, rotating: 920, expanding: 800 } as const;
export type Phase = "idle" | "awaiting-authority" | "compressing" | "rotating" | "expanding";
export interface RectLike { left: number; top: number; width: number; height: number }
export interface Point { x: number; y: number }
export interface SwitchGeometry {
  rect: RectLike;            // 当前板面视觉矩形（视口坐标）
  origin: Point;             // 当前缩放原点（源点 → 目标点）
  boardOpacity: number;
  planetOpacity: number;
  planetScale: number;
  radius: number;
}
/** 纯函数：给定阶段、归一进度与两端几何，返回可断言的中间帧。 */
export function switchFrame(phase: Exclude<Phase,"idle"|"awaiting-authority">, t: number,
  sourceRect: RectLike, targetRect: RectLike, sourcePoint: Point, targetPoint: Point): SwitchGeometry;
export function easeInOutCubic(t: number): number;
```

`useBoardTopicTransition(options)` 负责：阶段推进、RAF、取消令牌（operationId + navVersion）、
减少动态/无 WebGL/投影失败的降级（同位置短淡入淡出或即时切换）、清理监听与 RAF。
组件 `components/interactive/v2/BoardTopicTransition.vue`：
props `{ run: ApprovedBoardSwitch | null; sourceEl: HTMLElement | null; targetTitle?: string }`，
emits `complete`, `cancel`, `phase`。只渲染非交互覆盖层；内部临时挂载**同一个**
`usePlanetScene`（不新增常驻第二场景），用真实话题点投影完成收束/旋转/展开三段。
源/目标舞台坐标统一用视口坐标；目标板预加载完成后再展开；结束移交同一真实板面。

## 6. 文件所有权

| 范围 | 所有者 |
| --- | --- |
| `storage/schema.py`、`storage/migrate.py`、`api/server.py`、`agent/prompts.py`、`services/turn_orchestrator.py`、`services/context.py`、`frontend/src/stores/session.ts`、`frontend/src/stores/events.ts` | 主 Agent |
| A：`interactive/board_store.py`、`api/interactive_store.py`、`frontend/src/services/interactive.ts`、`frontend/src/stores/interactive.ts`、迁移草案 | A |
| B：`interactive/card_references.py`、`interactive/tool_models.py`、`interactive/board_tools.py`（引用工具）、`api/interactive_refs.py`、迁移草案、`services/context.py` 只交 patch 建议 | B |
| C：`views/InteractiveView.vue`、`UnifiedApprovalLayer.vue`、`stores/unifiedApprovals.ts`、`TopicApprovalContent.vue`、`MessageItem.vue`、`MessageStream.vue`、`CardReferenceChip.vue`、`BoardCard.vue`、`BoardCanvas.vue`、`PreviewPanel.vue`、`preview/PreviewReader.vue`、`PlanetView.vue`、`ManagementArea.vue`、`MemoryTab.vue`、`stores/boardSwitch.ts` | C |
| D：`composables/useBoardTopicTransition.ts`、`components/interactive/v2/BoardTopicTransition.vue`、`composables/usePlanetScene.ts` 的**只增**投影/旋转接口 | D |
| E：独立验收用例与脚本（不改产品代码） | E |

冲突裁决：同一文件同一时间只有一个写者；跨文件接口以本契约为准。

## 7. 验收（E 与主 Agent）

1. 入口回归：两种模式 + 星球页的入口数量/位置/可见条件/Tab/点击结果，实现前后对照；
   正常态与存在真实申请时都无新增切题按钮。
2. 批准/拒绝各一次；双击、旧事件、重放、过期不触发第二次；动画只在权威匹配事件后发生。
3. 几何断言：收束/旋转/展开三段的尺寸、中心、透明度出现非线性中间值（不只断言 class）。
4. A 在途切 B 再回 A：草稿、视角、任务归属正确；目标加载失败可重试；减少动态/无 WebGL/
   窄窗键盘/暗色均有路径。
5. 三处引用可读同一历史版；同名不同副本按编号与内容区分；删卡后历史可读；清理后仅标题；
   临时失败可重试；第 7 版可读、第 8 版未参与不可读、参与后可比较。
