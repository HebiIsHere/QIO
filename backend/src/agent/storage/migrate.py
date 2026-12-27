"""Lightweight ordered migrations with a schema_version table.

**每条迁移是一个真实事务**：它的全部语句 + 写 schema_version 要么一起生效、要么一起不生效。
这一点在本项目里极易被改坏，所以写清楚：

* `storage/db.py` 把连接设成 autocommit（`isolation_level = None`）；
* autocommit 下 `with conn:` **不会隐式开事务** —— 上下文管理器没有东西可提交/回滚，
  每条语句各自落盘。旧写法正是这样：一次中途失败（或两步之间进程死掉）会留下**半截 DDL**，
  而 schema_version 还停在旧版本。migration 24 是单条 `ALTER TABLE ... ADD COLUMN phases`，
  ALTER 生效、版本没写 → 下次启动重放它 → "duplicate column name: phases" → 应用再也起不来。

所以要显式 BEGIN/COMMIT（`agent.storage.db.transaction()` 就是它）。

另外对**存量库**的半截迁移做窄口径自愈：只有「对象已经存在」（duplicate column / already
exists）才当作「这条已经应用过」，其它任何错误照旧抛 —— 不能拿自愈掩盖真正的迁移错误。
`ALTER TABLE ... ADD COLUMN` 还会先查一次 `PRAGMA table_info`：列已存在就不发这条语句
（与「发出去、报 duplicate column、再跳过」等价，只是少一条误导性的告警）。
补偿迁移（`schema.COMPENSATION_VERSION`）里的列**本来就是允许冗余重放**的，
它的跳过按 debug 记，不算「半截迁移自愈」的告警。

**只看版本号是不够的**（B01）：schema_version 到 29 的存量库照样可能缺
`instances` / `record_owners` / 归属列 / 版本链列。所以本模块还负责：

* `REQUIRED_OBJECTS`：本轮必需的表 / 列 / 索引清单；
* `missing_objects(conn)`：**按对象校验**（不只看版本号），返回缺什么；
* `apply_migrations()` 结束前调用 `verify_required_objects()`：缺了就重放补偿迁移，
  仍缺就抛可读的 `SchemaIncompleteError` —— **不再静默放过**。

**分支线来源库的兼容修复**（三分支整合，2026-10-25）：`apply_migrations` 只按版本号
前进，而对话页 v2 / 互动页 v2 的来源库记录到 55 / 57、R9 来源库记录到 66，两条线的
版本号互相「越过」对方：页面库会整段跳过 R9 的 52/53/55，而 R9 的 57（要求绑定）会
**先于** 58（补偿）执行，在 cv 55 库上直接抛 `no such table: user_requirements`。
所以主循环之前有一次 `repair_branch_schema()`：版本 > 50 且按对象校验确有缺失时，
**只**重放统一补偿的 CREATE / ALTER 语句（不写 `schema_version`、不推进版本号、
不改任何数据），让后续迁移的前置对象就位。它不是迁移，日志按「兼容修复」记 warning；
非「对象已存在」的错误照旧抛，不吞。

集成后的同一条缺口（2026-10-11 收尾复核）：补偿迁移 34 已经会建 `attachments`
与轮次结束事实对象，但 `REQUIRED_OBJECTS` 没列它们 —— 版本号已到 34 的库把
`attachments` 整张删掉，迁移照样报「结构完整」、也不补建。清单现在覆盖两批对象
（实例归属 + 附件/结束事实），并与迁移 34 的补偿语句逐项对应。
"""

from __future__ import annotations

import logging
import re
import sqlite3
from datetime import datetime, timezone
from typing import Any

from agent.storage.db import transaction
from agent.storage.schema import COMPENSATION_VERSION, MIGRATIONS

logger = logging.getLogger(__name__)

# 只有「对象已经存在」这一类信号才当作「已经应用过」：
# 半截迁移的存量库靠它自愈；其它错误（no such table / 约束失败 / 语法错）一律照旧抛。
_ALREADY_APPLIED_PATTERNS = (
    re.compile(r"duplicate column name", re.IGNORECASE),
    re.compile(r"already exists", re.IGNORECASE),
)

# `ALTER TABLE <t> ADD COLUMN <c> ...`：用来在发语句之前先确认这一列在不在。
_ADD_COLUMN_RE = re.compile(
    r"^\s*ALTER\s+TABLE\s+([A-Za-z_][A-Za-z0-9_]*)\s+ADD\s+COLUMN\s+([A-Za-z_][A-Za-z0-9_]*)",
    re.IGNORECASE,
)

# 合法标识符（对象名只会来自本仓库的常量清单；仍然校验一次，杜绝拼接注入）。
_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

# **必需**的 schema 对象。校验按对象做，不看版本号：版本号已到 39 但对象缺失
# 正是这条检查要治的场景。清单覆盖六批对象：
#
# * A05/B01 补充修复轮（实例归属 / 知识版本链 / 人工纠正保护）；
# * 流式回复线并入 main 时新增的附件对象与轮次结束事实（来源线迁移 31/32/33）；
# * 互动模式并入 main 时新增的板面对象（来源线原编号 26，集成时改号 **35**）；
# * 稳定提交请求身份（迁移 39）：board_submissions.client_request_id 与其部分唯一索引；
# * 对话页 v2（整合后迁移 67）：task_feed / task_ack 与两个索引；
# * 互动页 v2 P3-D（整合后迁移 69）：board_intents.display / board_intent_turns /
#   board_intent_retries 与四个索引；
# * R9 线（迁移 52..65）：附件迁移审计 / 清理清单 / 审批 v2 审计 / 要求与授权 /
#   解析审计 / 结构化限制 / 内部数据身份登记 —— 表、追加列、索引逐项列入。
#
# 诚实边界（两条）：
#
# * 这是**按名字**的校验 —— 同名的对象存在但形状不同（例如某个兄弟分支用同一个
#   列名存了别的东西）它判不出来；
# * 清单里的每一项都必须在补偿迁移（当前 `COMPENSATION_VERSION`，整合后 70）里有一条对应的
#   建对象语句（`test_fu_w3_b01_schema.py::test_compensation_migration_is_additive_and_ordered`
#   逐项核对）。所以这里**不列**建表基础列（`attachments` / 互动各表）：它们只出现在
#   `CREATE TABLE IF NOT EXISTS` 里，表整体缺失时建表语句会把整张现代形状（含那些列）
#   建出来；而「表在、某根基础列丢了」补偿语句补不了它，列进来只会得到一份
#   永远补不齐的清单（真正的形状损坏该靠人判断，不该伪装成可补偿项）。
#   （`board_submissions.client_request_id` 是**追加列**，列丢了补偿语句补得回来，
#   所以它照旧列进来 —— 与上面说的是同一条判据，不矛盾。）
REQUIRED_OBJECTS: dict[str, tuple[str, ...]] = {
    "tables": (
        "instances",
        "record_owners",
        "attachments",
        # 互动模式（迁移 35）：板面 / 最新状态 / 快照 / 草稿 / 提交 / 待提交 / 意图。
        "boards",
        "board_states",
        "board_state_snapshots",
        "board_drafts",
        "board_submissions",
        "board_pending",
        "board_intents",
        # 真实模型理解与真实执行（迁移 37）：理解请求 / 执行记录。
        "board_understanding",
        "board_executions",
        # 卡片内预览（迁移 41/42）：预览缓存 / 板面阅读位置。
        # 缺了它们，预览每次都要重算（缓存失效），阅读位置也无处可存 ——
        # 两者都在补偿迁移 43 里有对应的建表语句。
        "attachment_previews",
        "board_preview_state",
        # 阶段二（迁移 46/47）：知识维护变化日志 / 调度状态 / 用户 turn 去重 +
        # 维护批次 / 事项 / 操作。缺了它们，计数、待确认事项与恢复记录都会丢；
        # 全部在补偿迁移 48 里有对应的建表语句。
        "knowledge_change_log",
        "knowledge_maintenance_state",
        "knowledge_maintenance_turn_log",
        "maintenance_batches",
        "maintenance_items",
        "maintenance_operations",
        # 阶段三（迁移 49/50）：提交—轮次绑定 / 持久等待 / 意图版本历史 / 权威操作账本。
        # 全部在补偿迁移 51 里有对应的建表语句。
        "board_submission_turns",
        "board_waiting",
        "board_intent_versions",
        "board_operations",
        # 对话页 v2（整合后新编号 67；原页面线 55）：左侧任务栏的持久化展示记录 /
        # 用户「知道了」状态。缺了它们，任务历史只能存在组件内存或浏览器存储，重启即丢。
        "task_feed",
        "task_ack",
        # 阶段三（P3-D，整合后新编号 69；原页面线 56）：意图有效 Turn / 持久化重试系列。
        # 缺了它们会并行执行同一意图、重启丢重试次数（补偿 70 里有对应建表语句）。
        "board_intent_turns",
        "board_intent_retries",
        # R9（迁移 52/53）：附件迁移审计 / 冗余材料清理清单 / 审批审计与结果历史。
        "attachment_migration_audit",
        "material_cleanup_candidates",
        "approval_audit",
        "approval_history",
        # R9-F（迁移 55）：用户要求 / 有界授权记录 / 审查审计 / 文件来源。
        "user_requirements",
        "authorization_records",
        "authorization_review_audit",
        "file_origins",
        # R9-G（迁移 57）：模型要求解析审计（补充/修正/撤回/新要求）。
        "requirement_resolutions",
        # R9-H2（迁移 61）：内部数据真实对象身份登记（硬链接/移动/改名保护）。
        "internal_data_identities",
        # FU2-D（迁移 71）：子任务完成通知的持久化队列。缺了它，通知退回纯内存：
        # 超过 200 条静默丢最早、入队即被当成已交付、重启即清空（本轮修的就是这三条）。
        "subtask_notifications",
        # 设置页改版（迁移 73）：一把 Key 下已知的模型 / 用途 → (连接, 模型|null)。
        # 缺了它们，模型目录只能每次重新发现（界面看不到缓存与验证结论），
        # 用途分配也退回 credentials.tags 的一把 Key 整体占用。
        "credential_models",
        "model_usages",
        # P1R-C（迁移 77）：单调导航版本（申请绑定真实导航位置）。缺了它，
        # 申请无法判断「等待期间位置是否已变」，旧申请可能覆盖用户的新选择；
        # 补偿迁移 78 里有对应的建表语句。
        "navigation_version",
        # R14-B（迁移 79）：话题回答恢复记录持久化（F03/F04）。缺表时恢复事项在
        # 进程重启后消失；补偿迁移 80 里有对应 CREATE TABLE。
        "topic_recovery_records",
        # R15-D / R4（迁移 81）：逻辑答案执行权。缺表时同一 answer_key 的多个恢复
        # 记录会各调一次模型、活任务租约到期会被重复接管；补偿迁移 82 里有对应
        # CREATE TABLE。
        "topic_answer_runs",
        # R16-A（迁移 83）：完整位置状态（position_version 单行表）与导航命令身份
        # （request/operation/internal 身份 + 结果行）。缺表时位置状态无法排序、命令
        # 重放/冲突/失效判断全部失效；补偿迁移 84 里有对应 CREATE TABLE / INDEX。
        "position_state",
        "navigation_commands",
        # R29（迁移 85/87）：话题—板绑定 / 卡片归档版本 / 消息引用关联。
        # 缺了它们，话题解析会落到默认板、历史引用只剩当前内容；补偿 86/88 有建表语句。
        "topic_boards",
        "interactive_card_archives",
        "interactive_message_card_refs",
        # 统一提问（迁移 89）：问题组持久化。缺表时待答门禁在重启 / 重连后静默失效
        # （「有一组问题在等回答」这件事没了），只有「回答」或「不回答」能解除门禁；
        # 补偿迁移 90 里有对应 CREATE TABLE / INDEX。
        "question_groups",
        # Phase 3C（迁移 95/96）：分段回答的轻量暂存 / 收口元数据（每个 answer_key 一行）。
        # 缺表时不假装有暂存：AnswerSegmentStore.stage 记日志并返回 False（正式回答仍由
        # save_normal_answer 在 messages 里保存）；补偿迁移 96 里有对应 CREATE TABLE / INDEX。
        "answer_segments",
    ),
    "columns": (
        "turn_journal.owner_instance_id",
        "derived_tasks.owner_instance_id",
        "derived_tasks.claim_generation",
        "pending_approvals.owner_instance_id",
        "knowledge.chain_id",
        "knowledge.version",
        "entity_cards.revision",
        "entity_cards.field_meta",
        # 附件复用来源（迁移 31/32）：重试复用原轮附件时新记录指回源行。
        "attachments.source_attachment_id",
        # 轮次结束事实（迁移 33）：漏了它，刷新 / 换设备后失败轮的重试入口就没了。
        "turn_journal.reason_code",
        "turn_journal.stopped_by",
        "turn_journal.actions",
        # 真实模型理解与真实执行（迁移 37）：意图的目标 / 预期 / 操作 / 依据 /
        # 稳定身份 / 理解来源。缺了它们，批准后的执行拿不到要执行什么。
        "board_intents.goal",
        "board_intents.expected",
        "board_intents.operations",
        "board_intents.basis",
        "board_intents.intent_key",
        "board_intents.understanding_id",
        # 稳定提交请求身份（迁移 39）：缺了它，同一次提交请求的重试就没有可持久的身份，
        # 服务端只能重复落行 / 重复调用模型，前端也无法按精确身份查证受理事实。
        "board_submissions.client_request_id",
        # 阶段三（P3-D，整合后迁移 69；原页面线 56）：意图显示位置；缺列时视图读不到 display。
        "board_intents.display",
        # 对话页 §一（迁移 75）：工具失败进入任务栏的结构化事实。缺了它们，
        # 只能按错误文本猜「值不值得展示」，旧失败还会在重连后重新冒出来；
        # 补偿迁移 76 里有对应的 ADD COLUMN。
        "tool_records.code",
        "tool_records.category",
        "tool_records.recoverable",
        "tool_records.result_status",
        # 阶段一（迁移 44）：滚动摘要覆盖位置 / 输入版本。缺了它们，主对话无法只处理
        # 未覆盖的新消息（会重复摘要或跳过原文）；补偿迁移 45 里有对应 ADD COLUMN。
        "fragments.rolling_covered_message_id",
        "fragments.rolling_covered_count",
        "fragments.rolling_input_version",
        "fragments.rolling_updated_at",
        # 阶段三：提交续作绑定（迁移 49）与意图版本 / 授权（迁移 50）。
        "board_submissions.turn_id",
        "board_submissions.resume_state",
        "board_intents.client_ref",
        "board_intents.version",
        "board_intents.scope",
        "board_intents.authorization",
        "board_intents.outcome",
        "board_intents.attempt",
        "board_intents.finished_at",
        # R9（迁移 52）：附件源文件引用。缺了它们，附件又退回复制副本模型，
        # 无法区分"同一文件被编辑"与"同内容的另一份文件"，也无法记录归属。
        "attachments.source_kind",
        "attachments.origin",
        "attachments.file_id",
        "attachments.content_sha256",
        "attachments.reference_state",
        "attachments.material_enabled",
        "attachments.user_note",
        "attachments.last_verified_at",
        "attachments.legacy_paths",
        # R9（迁移 53）：审批生命周期 v2。缺了它们，批准后无法在重启后续接，
        # 也无法原子领取/重核对，只能退回"弹窗内容 + 内存 Future"的旧模型。
        "pending_approvals.state",
        "pending_approvals.operation",
        "pending_approvals.instruction_id",
        "pending_approvals.instruction_text",
        "pending_approvals.purpose",
        "pending_approvals.fingerprint",
        "pending_approvals.mode_at_request",
        "pending_approvals.mode_at_approval",
        "pending_approvals.confirmed_stage",
        "pending_approvals.revisions",
        "pending_approvals.attempt",
        "pending_approvals.claimed_at",
        "pending_approvals.result",
        "pending_approvals.error",
        "pending_approvals.resumed_at",
        # R9-G（迁移 57）：操作绑定具体用户要求及版本，不能取"最近一条 active"。
        "user_requirements.version",
        "pending_approvals.requirement_id",
        "pending_approvals.requirement_version",
        "authorization_records.requirement_version",
        "authorization_review_audit.requirement_version",
        # R9-H（迁移 59）：结构化限制持久化。缺了它们，历史/重启/审批恢复只能看到
        # 展平文字，引擎无法可靠地拒绝"用户明确限制过"的操作（NULL/legacy 不等于无限制）。
        "user_requirements.structured_limits",
        "user_requirements.structured_limits_state",
        "user_requirements.structured_limits_source",
        # R9-H4（迁移 65）：内部数据身份生命周期依据（编号复用区分）。
        "internal_data_identities.birth_key",
        # FU2-D（迁移 71）：通知的投递状态列。它们都是**可修复**的追加列
        # （补偿 72 里有对应 ADD COLUMN）：表在但状态列丢了，delivered_at 永远读不到，
        # 交付就只能退回「内存里标记已通知」的假事实 —— 正是本轮要消灭的。
        # 注：task_id / payload / created_at 是建表基础列，按既有判据（只列可补偿项）
        # 不列入清单：整表缺失由 CREATE TABLE 建出完整形状，基础列丢失属形状损坏。
        "subtask_notifications.delivered_at",
        "subtask_notifications.attempts",
        "subtask_notifications.last_error",
        "subtask_notifications.last_attempt_at",
        # R14-B（迁移 79）：封存后迟到答案（F13）——普通 messages 行的专用标记；
        # answer_key 唯一保证同一逻辑答案只有一份权威正文。补偿 80 有 ADD COLUMN。
        "messages.answer_key",
        "messages.late_answer_of_message_id",
        # R15-D / R4（迁移 81）：恢复记录的执行权令牌与心跳时间。缺了它们，记录侧
        # 写操作无法与 answer_key 代次做 CAS（旧执行者可能覆盖新任务状态）；
        # 补偿迁移 82 里有对应 ADD COLUMN。
        "topic_recovery_records.execution_generation",
        "topic_recovery_records.execution_owner",
        "topic_recovery_records.last_heartbeat_at",
        # R16-A（迁移 83）：逻辑答案共享暂存 + phase 状态机列（契约 §6）。缺了它们，
        # 暂存正文只能退回按恢复记录各自复制（同一逻辑答案多份权威）；补偿迁移 84 有 ADD COLUMN。
        "topic_answer_runs.phase",
        "topic_answer_runs.staged_answer",
        "topic_answer_runs.staged_at",
        "topic_answer_runs.staged_model",
        # 统一提问（迁移 89）：板面提交的交付方式（plan / chat / execute）。它是**追加列**，
        # 列丢了补偿 90 的 ADD COLUMN 补得回来；历史行按默认值 plan 读取。
        # 注意：名字是 delivery_kind 而不是契约初稿里的 delivery —— 后者从迁移 35 起
        # 就是「提交交付内容」的 JSON 列，同名重用会覆盖历史数据（偏差已报主智能体）。
        "board_submissions.delivery_kind",
    ),
    "indexes": (
        "idx_instances_heartbeat",
        "idx_record_owners_instance",
        "idx_turn_journal_owner",
        "idx_knowledge_chain",
        "idx_attachments_turn",
        "idx_attachments_message",
        "idx_attachments_topic",
        # 互动模式（迁移 35）的三个索引。
        "idx_board_snapshots_board",
        "idx_board_submissions_board",
        "idx_board_intents_board",
        # 真实模型理解与真实执行（迁移 37）。
        "idx_board_understanding_board",
        "idx_board_understanding_request",
        "idx_board_understanding_submission",
        "idx_board_executions_intent",
        "idx_board_executions_board",
        # 稳定提交请求身份（迁移 39）：
        # (board_id, client_request_id) 的部分唯一索引（空串不参与）。
        "idx_board_submissions_client_request",
        # R9（迁移 52/53）：迁移审计 / 清理清单 / 审批状态与过期查询。
        "idx_attachment_migration_audit_step",
        "idx_material_cleanup_state",
        "idx_pending_approvals_state",
        "idx_pending_approvals_expiry",
        # R9-F（迁移 55）：要求状态 / 授权记录复用查询 / 审查审计 / 文件来源路径检索。
        "idx_user_requirements_status",
        "idx_authorization_records_req",
        "idx_authorization_review_audit_req",
        "idx_file_origins_path",
        # R9-G（迁移 57）：要求解析审计按目标要求检索。
        "idx_requirement_resolutions_target",
        # R9-H2（迁移 61）：内部数据身份登记按路径/active 检索。
        "idx_internal_data_identities_path",
        # 对话页 v2（新编号 67）：任务展示记录的排序 / 来源检索。
        "idx_task_feed_updated",
        "idx_task_feed_source",
        # 阶段三（P3-D，新编号 69）：有效 Turn 与重试系列的检索索引。
        "idx_board_intent_turns_turn",
        "idx_board_intent_turns_board",
        "idx_board_intent_retries_board",
        "idx_board_intent_retries_intent",
        "idx_internal_data_identities_active",
        # FU2-D（迁移 71）：按 (delivered_at, created_at) 取最早未送达通知（FIFO 投递）。
        "idx_subtask_notifications_pending",
        # 设置页改版（迁移 73）：按连接列出模型 / 按模型名检索 / 用途唯一性。
        "idx_credential_models_credential",
        "idx_credential_models_model",
        "idx_model_usages_usage_key",
        # R14-B（迁移 79）：恢复记录状态/租约/答案身份查询 + 迟到答案关联。
        # 补偿迁移 80 里有对应 CREATE INDEX。
        "idx_topic_recovery_status",
        "idx_topic_recovery_claim",
        "idx_topic_recovery_answer_key",
        "idx_messages_answer_key",
        "idx_messages_late_answer",
        # R15-D / R4（迁移 81）：执行权按状态/租约与按实例检索；补偿 82 有 CREATE INDEX。
        "idx_topic_answer_runs_status",
        "idx_topic_answer_runs_owner",
        # R16-A（迁移 83）：导航命令按身份唯一（重放/冲突依据）与按创建时间检索。
        # 补偿迁移 84 里有对应 CREATE INDEX。
        "idx_navigation_commands_identity",
        "idx_navigation_commands_created",
        # R29（迁移 85/87）：话题绑定反向查询 / 归档内容去重与版本排序 / 消息引用双向查询。
        "idx_topic_boards_board",
        "idx_card_archives_content",
        "idx_card_archives_card",
        "idx_message_card_refs_message",
        "idx_message_card_refs_archive",
        # 统一提问（迁移 89）：待答组的按状态取（含排序）/ 按轮次查 / 按实例归属查。
        # 补偿迁移 90 里有对应 CREATE INDEX。
        "idx_question_groups_state",
        "idx_question_groups_turn",
        "idx_question_groups_instance",
        # 话题指纹批量读取（迁移 91/92）：按 fragment_id 取一个片段的索引行，以及
        # 批量窗口查询按 fragment_id 的 LEFT JOIN。缺了它两个入口都退回全表扫描；
        # 补偿迁移 92 里有对应 CREATE INDEX。列进清单后，「版本已登记但索引被删」
        # 的存量库会在启动时被补偿迁移补回（不改数据）。
        "idx_memory_index_fragment",
        # 历史消息分页（迁移 93/94）：messages 的「片段过滤 + 页序」复合索引。
        # 缺了它，分页候选集退回 idx_messages_fragment + 临时 B 树重排，回表前要多读
        # 全部话题消息；补偿迁移 94 里有对应 CREATE INDEX。列进清单后，「版本已登记
        # 但索引被删」的存量库会在启动时被补偿迁移补回（不改数据）。
        "idx_messages_fragment_created_id",
        # Phase 3C（迁移 95/96）：answer_segments 的按轮次 / 按逻辑回答身份的检索索引。
        # 补偿迁移 96 里有对应 CREATE INDEX。
        "idx_answer_segments_turn",
        "idx_answer_segments_answer",
    ),
}


class SchemaIncompleteError(RuntimeError):
    """迁移跑完之后必需的 schema 对象仍然缺失（带上是缺什么，不再静默放过）。"""

    def __init__(self, missing: dict[str, list[str]]) -> None:
        self.missing = {kind: list(names) for kind, names in missing.items()}
        detail = "；".join(
            f"{_KIND_LABELS.get(kind, kind)}缺 {', '.join(names)}"
            for kind, names in self.missing.items()
            if names
        )
        super().__init__(
            f"schema 不完整：{detail}。补偿迁移 {COMPENSATION_VERSION} 已重放仍缺 —— "
            "请检查这个存量库的真实形状（对象也许被手改或半截迁移弄丢了）"
        )


_KIND_LABELS = {"tables": "表", "columns": "列", "indexes": "索引"}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _already_applied(exc: sqlite3.Error) -> bool:
    """这条语句要建的对象是不是已经存在（= 这条已经应用过）。"""
    return any(pattern.search(str(exc)) for pattern in _ALREADY_APPLIED_PATTERNS)


def _check_ident(name: str) -> str:
    if not _IDENT_RE.match(str(name)):
        raise ValueError(f"非法的 schema 对象名：{name!r}")
    return str(name)


def current_version(conn: sqlite3.Connection) -> int:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS schema_version ("
        " id INTEGER PRIMARY KEY, version INTEGER NOT NULL, applied_at TEXT NOT NULL)"
    )
    row = conn.execute("SELECT COALESCE(MAX(version), 0) AS v FROM schema_version").fetchone()
    return int(row["v"])


# ---------------------------------------------------------------------------
# 按对象校验（不只看版本号）
# ---------------------------------------------------------------------------


def _table_exists(conn: sqlite3.Connection, table: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (_check_ident(table),)
    ).fetchone()
    return row is not None


def _column_exists(conn: sqlite3.Connection, table: str, column: str) -> bool:
    """表不存在 → 列也不存在（不抛：校验路径要能把「整张表没了」如实报出来）。"""
    name = _check_ident(table)
    if not _table_exists(conn, name):
        return False
    wanted = _check_ident(column)
    return any(str(row[1]) == wanted for row in conn.execute(f"PRAGMA table_info({name})"))


def _index_exists(conn: sqlite3.Connection, index: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'index' AND name = ?", (_check_ident(index),)
    ).fetchone()
    return row is not None


def missing_objects(conn: sqlite3.Connection) -> dict[str, list[str]]:
    """按**对象**列出缺失的本轮必需对象（三个键总是存在，缺的就是空列表）。"""
    missing: dict[str, list[str]] = {"tables": [], "columns": [], "indexes": []}
    for table in REQUIRED_OBJECTS["tables"]:
        if not _table_exists(conn, table):
            missing["tables"].append(table)
    for spec in REQUIRED_OBJECTS["columns"]:
        table, _, column = str(spec).partition(".")
        if not table or not column:
            raise ValueError(f"REQUIRED_OBJECTS['columns'] 必须是 'table.column' 形式：{spec!r}")
        if not _column_exists(conn, table, column):
            missing["columns"].append(str(spec))
    for index in REQUIRED_OBJECTS["indexes"]:
        if not _index_exists(conn, index):
            missing["indexes"].append(index)
    return missing


def _compensation_statements() -> list[str]:
    for target, statements in MIGRATIONS:
        if target == COMPENSATION_VERSION:
            return list(statements)
    raise RuntimeError(
        f"补偿迁移 {COMPENSATION_VERSION} 不在 MIGRATIONS 里：REQUIRED_OBJECTS 缺失时无处补偿"
    )


def _is_compensation(version: int) -> bool:
    return int(version) == int(COMPENSATION_VERSION)


def _apply_statements(conn: sqlite3.Connection, version: int, statements: list[str]) -> None:
    """在**当前事务里**执行一条迁移的全部语句（宽口径：对象已存在就跳过）。

    调用方负责 BEGIN/COMMIT —— 迁移的原子性靠它，不靠这里。
    """
    for stmt in statements:
        add_column = _ADD_COLUMN_RE.match(str(stmt))
        if add_column is not None and _column_exists(conn, add_column.group(1), add_column.group(2)):
            # 列已经在：这条语句的**效果**已经达成了。补偿迁移的重放属于预期，
            # 按 debug 记；其余情形是「半截迁移自愈」，必须留下 warning（可观测）。
            reason = f"column {add_column.group(2)} already exists"
            if _is_compensation(version):
                logger.debug("迁移 %s：语句已应用过，跳过（%s）", version, reason)
            else:
                logger.warning("迁移 %s：语句已应用过，跳过（%s）", version, reason)
            continue
        try:
            conn.execute(stmt)
        except sqlite3.Error as exc:
            if not _already_applied(exc):
                raise
            # 上一次运行（旧版本代码）已经把这条语句生效过、只是版本号没来得及写：
            # 跳过它，剩下的语句与版本行在同一个事务里补齐 —— 库因此能自愈。
            logger.warning("迁移 %s：语句已应用过，跳过（%s）", version, exc)


def _run_compensation(conn: sqlite3.Connection) -> None:
    """重放统一补偿迁移（`COMPENSATION_VERSION`）：只建对象、不动数据。

    这里是**尽力而为**：单条语句失败只记日志，最后由按对象的复核决定是否抛
    `SchemaIncompleteError`。所以不能因为它抛异常就放弃复核。
    """
    with transaction(conn):
        for stmt in _compensation_statements():
            try:
                _apply_statements(conn, COMPENSATION_VERSION, [stmt])
            except sqlite3.Error as exc:  # noqa: BLE001 - 补偿失败由复核兜底
                logger.warning("补偿迁移 %s：语句失败（%s）", COMPENSATION_VERSION, exc)
    logger.info("补偿迁移 %s：已重放（缺少本轮必需对象）", COMPENSATION_VERSION)


def verify_required_objects(
    conn: sqlite3.Connection, *, compensate: bool = True
) -> dict[str, list[str]]:
    """迁移序列跑完之后按对象复核；缺了就重放补偿迁移，返回**最终**仍缺的对象。

    返回值就是 :func:`missing_objects` 的形状（三个键总是存在）。
    """
    missing = missing_objects(conn)
    if not any(missing.values()):
        return missing
    logger.warning(
        "schema 缺少本轮必需对象，尝试补偿（迁移 %s）：%s",
        COMPENSATION_VERSION,
        _describe(missing),
    )
    if compensate:
        _run_compensation(conn)
        missing = missing_objects(conn)
    return missing


def _describe(missing: dict[str, list[str]]) -> str:
    return "；".join(
        f"{_KIND_LABELS.get(kind, kind)} {', '.join(names)}"
        for kind, names in missing.items()
        if names
    ) or "（无）"


# ---------------------------------------------------------------------------
# 分支线来源库的兼容修复（三分支整合）
# ---------------------------------------------------------------------------

# 只对「上一代」存量库做前置修复：main 最后版本是 51，页面线记录到 55/57，R9 到 66。
# 下界取 50 而不是 51：main_51 库也可能缺 main 时代的必需对象（例如 attachments 整表
# 被删），而迁移 52 会先 ALTER 它 —— 只按版本号判断会直接失败。
_BRANCH_REPAIR_MIN_VERSION = 50


def _compensation_ddl_statements() -> list[str]:
    """统一补偿里的建对象语句（CREATE / ALTER）——兼容修复不碰任何数据。"""
    return [
        stmt
        for stmt in _compensation_statements()
        if " ".join(str(stmt).split())[:6].upper().startswith(("CREATE", "ALTER"))
    ]


def repair_branch_schema(conn: sqlite3.Connection, version: int | None = None) -> bool:
    """主循环前的兼容修复：分支线来源库 / 对象缺失库先补齐统一补偿的 DDL。

    触发条件（两条同时满足）：

    * 50 < current_version < COMPENSATION_VERSION（main 51、页面线 55/57、
      R9 66 等上一代存量库）；
    * missing_objects(conn) 非空（页面库缺 R9 对象 / R9 库缺页面对象 /
      版本号已登记但对象被删）。

    行为：**只**重放统一补偿里的 CREATE / ALTER 语句，不写 schema_version、
    不推进版本号、不改任何业务数据；整段在一个事务里，非「对象已存在」的错误
    照旧抛（事务回滚）。返回是否真的重放过（供测试与日志核对）。
    """
    current = current_version(conn) if version is None else int(version)
    if not (_BRANCH_REPAIR_MIN_VERSION < current < COMPENSATION_VERSION):
        return False
    missing = missing_objects(conn)
    if not any(missing.values()):
        return False
    statements = _compensation_ddl_statements()
    logger.warning(
        "兼容修复：版本 %s 的存量库缺少必需对象（%s），先重放补偿 %s 的 DDL"
        "（不写版本号、不改数据）",
        current,
        _describe(missing),
        COMPENSATION_VERSION,
    )
    with transaction(conn):
        for stmt in statements:
            _apply_statements(conn, COMPENSATION_VERSION, [stmt])
    logger.warning(
        "兼容修复：已重放 %s 条建对象语句；版本号保持 %s，继续正常迁移",
        len(statements),
        current,
    )
    return True


def apply_migrations(conn: sqlite3.Connection) -> int:
    """Apply pending migrations; returns the new schema version.

    每条迁移一个事务：语句 + 版本行原子落盘（见模块 docstring 里为什么不能只写 `with conn:`）。
    遇到「对象已存在」的语句时跳过并记一条 warning（存量库的半截迁移自愈），其它错误直接抛。

    主循环之前先做一次 :func:`repair_branch_schema`（分支线来源库的兼容修复：
    只补对象、不写版本号、不改数据），再按版本号顺序执行挂起迁移。

    最后**按对象**复核本轮必需对象（不只看版本号）：缺了就重放补偿迁移，
    仍缺就抛 :class:`SchemaIncompleteError`（带上缺什么）—— 不再静默放过。
    """
    version = current_version(conn)
    repair_branch_schema(conn, version)
    for target, statements in MIGRATIONS:
        if target <= version:
            continue
        with transaction(conn):
            _apply_statements(conn, target, statements)
            conn.execute(
                "INSERT INTO schema_version (version, applied_at) VALUES (?, ?)",
                (target, _now()),
            )
        version = target

    still_missing = verify_required_objects(conn)
    if any(still_missing.values()):
        raise SchemaIncompleteError(still_missing)
    return version


def schema_objects_report(conn: sqlite3.Connection) -> dict[str, Any]:
    """给日志 / 诊断用的只读快照（版本 + 缺什么）。**不改库**。"""
    missing = missing_objects(conn)
    return {
        "version": current_version(conn),
        "complete": not any(missing.values()),
        "missing": missing,
    }
