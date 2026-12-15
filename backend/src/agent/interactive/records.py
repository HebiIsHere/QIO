# -*- coding: utf-8 -*-
"""互动意图执行记录（R2 契约）：写入程序事实 → 读取派生展示对象。

契约：D:/qio-dev/r2-contract-intent-execution.md（Lead 固定）。要点：

* **写**：互动续作 Turn 的 user 消息新增 content_type="intent_execution"，
  raw={"intent_execution": {...}} 只放程序事实（板面 / 提交 / 意图集 / 来源 /
  尝试 / 授权版本 / record_key）。content 原样保留 —— 模型上下文、授权版本、
  已完成部分保护、恢复信息一个字都不动。事实只能来自真实绑定
  （start_interactive_turn 的 ctx 事实），禁止从消息文本 / 用户输入推断。
* **读**：所有返回消息的接口调用 decorate_messages()，按真实记录
  （board_intents / board_intent_turns / board_intent_retries / board_executions /
  board_submissions / turn_journal）派生展示就绪对象：7 档真实状态 + 中文标签、
  title 复用确认时的意图名、record_head 合并、attempts 时间线、diagnostics。
  旧消息（没有元数据）原样返回，不猜、不隐藏、不批量改写。
* record_key = "ie:" + submission_id + ":" + version_sig + ":" +
  ",".join(sorted(intent_ids))，其中 version_sig = "i1=v2,i2=v3"（按 intent_id 排序的
  授权版本签名）。同一提交 + 同一授权版本 + 同一意图集共用一条记录；重新确认
  （授权版本变化）/ 不同 submission / 不同意图集绝不合并。旧的
  "ie:<submission_id>:<ids>"（没有版本段）原样兼容：按它们自己的 key 归组，
  不重写、不猜测、不迁移。
* record_head = **本次返回的这一页里**属于该 record 的最早消息（前端同一 key 只渲染
  一次）；状态 / attempts / 逐项状态仍按该 record 在整个话题里的全部消息派生，
  不受分页限制。
* 写 side 在 raw 的 intent_titles 里放 Turn 开始时 board_intents.title 的真实快照
  （用户确认时看到的名称）；读 side 优先用该条消息 raw 里的快照，快照缺失时退回
  当前 board_intents.title（旧记录兼容）。

本模块不写任何政策判断（确认 / 审批 / 执行范围 / 恢复 / 自动重试都不在这里），
只为「这条内部工作文字如何被记录与展示」提供事实与派生。
"""

from __future__ import annotations

import bisect
import json
import logging
import re
import sqlite3
from typing import Any, Iterable, Mapping, Sequence

from agent.interactive import models

logger = logging.getLogger(__name__)

#: 互动续作 user 消息的 content_type（唯一常量来源，禁止散落魔法串）。
CONTENT_TYPE = "intent_execution"
#: messages.raw 里的元数据键。
RAW_KEY = "intent_execution"

#: 程序轮次的展示类型（唯一常量来源）：轮次上下文（TurnContext）与队列快照共用。
#: 续作轮正文是 interactive_turn_message() 拼的内部指令（板面 / 提交 / 意图 / 授权版本），
#: 互动提交轮正文同样带 board_id / submission_id —— 这些都不能当用户消息原文展示。
KIND_INTENT_EXECUTION = "intent_execution"
KIND_BOARD_SUBMISSION = "board_submission"
#: 统一提问的问答续作轮（契约 docs/ask-user-contract-20261212.md §6）：
#: 续作消息是程序生成的（原请求 + 逐题问答），不是用户新消息 —— 队列快照用
#: 「问答续作」展示，messages.content_type 也用它，重试时按同一条程序事实重放。
KIND_QUESTION_RESUME = "question_resume"
#: 问答续作程序事实在 messages.raw 里的键（与 content_type 同名，唯一来源）。
QUESTION_RESUME_RAW_KEY = "question_resume"

#: 程序轮次的固定展示标签与可读文案（像用户消息一样可读，但不含任何内部 id）。
TURN_MESSAGE_LABELS: dict[str, str] = {
    KIND_INTENT_EXECUTION: "提交成果 · 程序续作",
    KIND_BOARD_SUBMISSION: "互动提交 · 程序发起",
    KIND_QUESTION_RESUME: "问答续作",
}
TURN_MESSAGE_DISPLAYS: dict[str, str] = {
    KIND_INTENT_EXECUTION: "按已确认范围继续执行",
    KIND_BOARD_SUBMISSION: "按本次提交范围处理板面",
    KIND_QUESTION_RESUME: "按回答继续原请求",
}


def turn_message_facts(kind: Any) -> dict[str, str]:
    """程序轮次的展示事实（写进 TurnContext 的属性；未知类型返回空 = 普通用户轮）。

    只描述「怎么展示」，不改 message 原文：模型侧上下文一个字都不动，journal 里的
    内部记录也不受影响（见 core/turn.py 的队列快照脱敏）。
    """
    name = str(kind or "").strip()
    label = TURN_MESSAGE_LABELS.get(name)
    if not label:
        return {}
    return {
        "message_kind": name,
        "message_label": label,
        "message_display": TURN_MESSAGE_DISPLAYS.get(name, ""),
    }

#: 7 档展示状态（契约 §三）。
STATUS_CONFIRMED = "confirmed"
STATUS_QUEUED = "queued"
STATUS_RUNNING = "running"
STATUS_PARTIAL = "partial"
STATUS_FAILED = "failed"
STATUS_COMPLETED = "completed"
STATUS_UNKNOWN = "unknown"

STATUS_LABELS: dict[str, str] = {
    STATUS_CONFIRMED: "已确认，等待处理",
    STATUS_QUEUED: "等待处理",
    STATUS_RUNNING: "正在处理",
    STATUS_PARTIAL: "部分完成",
    STATUS_FAILED: "处理失败",
    STATUS_COMPLETED: "已完成",
    STATUS_UNKNOWN: "状态无法核对",
}

#: 真实程序来源（submission.TURN_SOURCES + 手动重试）→ 契约展示词汇
#: （confirm / resume / retry）。raw 里保留真实来源，展示层用这一份归一。
DISPLAY_SOURCES: dict[str, str] = {
    "confirm": "confirm",
    "batch_confirm": "confirm",
    "recover": "resume",
    "resume": "resume",
    "manual_retry": "retry",
    "retry": "retry",
}

#: attempts[] 的展示标签（Lead 集成反馈：前端优先用 status_label，不自己猜）。
#: 除了记录级 7 档，还覆盖 Turn 台账里可能出现的 done / cancelled / interrupted /
#: incomplete；其它状态如实给原文，不编标签。
ATTEMPT_STATUS_LABELS: dict[str, str] = {
    STATUS_COMPLETED: "已完成",
    "done": "已完成",
    STATUS_FAILED: "处理失败",
    "cancelled": "已停止",
    "interrupted": "已中断",
    "incomplete": "未完整结束",
    STATUS_RUNNING: "正在处理",
    STATUS_QUEUED: "等待处理",
    STATUS_CONFIRMED: "已确认，等待处理",
    STATUS_PARTIAL: "部分完成",
    STATUS_UNKNOWN: "状态无法核对",
}

#: 内部错误码 → 人话（内部码不上界面；未知 code 直接不显示）。
_REASON_LABELS: dict[str, str] = {
    "turn_ended_without_completion": "本轮结束但意图没有完成",
    "turn_failed": "本轮执行失败",
    "turn_cancelled": "本轮被停止",
    "user_stopped": "你停止了这次执行",
    "turn_unavailable": "主循环暂时不可用",
    "startup_retry_unavailable": "重启后主循环暂不可用",
    "turn_submit_failed": "主循环没有受理这次执行",
    "turn_id_missing": "主循环没有返回可核对的轮次身份",
}

_INTERNAL_CODE = re.compile(r"^[a-z0-9_]+$")

#: 一次运行最多承认的尝试条数（防脏数据把历史撑爆）。
_MAX_ATTEMPTS = 200

#: 本页记录补读时按 raw 元数据做**精确**匹配的 JSON 路径（不用 LIKE 模糊匹配）。
_RAW_SUBMISSION_PATH = "$." + RAW_KEY + ".submission_id"
_RAW_RECORD_KEY_PATH = "$." + RAW_KEY + ".record_key"
#: 续作第几次（整个提交内单调递增）：只用来发现「编号缺口 = 有执行轮次没被
#: 提交绑定覆盖」，不单独作为完整性证明。
_RAW_ATTEMPT_PATH = "$." + RAW_KEY + ".attempt"

#: 批量 IN 查询的分片大小：一页最多 200 条消息，每条记录又可能有多轮，
#: 分片避免 SQLite 的变量上限（旧实现按提交批查也有同样的风险，这里顺手收紧）。
_IN_CHUNK = 400


# ---------------------------------------------------------------------------
# 写入侧：程序事实
# ---------------------------------------------------------------------------


def build_version_sig(
    authorization_versions: Mapping[Any, Any] | None,
    intent_ids: Iterable[Any] | None = None,
) -> str:
    """契约 §一：授权版本签名 "i1=v2,i2=v3"（按 intent_id 排序）。

    * 只包含传入意图集里**确实有版本记录**的意图；
    * 一个都没有时返回空串 —— 调用方据此退回旧 key 格式（旧记录兼容）。
    """
    versions = _versions(authorization_versions)
    if intent_ids is None:
        wanted = sorted(versions)
    else:
        wanted = sorted(
            {str(item).strip() for item in intent_ids or [] if str(item).strip()}
        )
    return ",".join(
        f"{intent_id}=v{versions[intent_id]}"
        for intent_id in wanted
        if intent_id in versions
    )


def build_record_key(
    submission_id: Any,
    intent_ids: Iterable[Any],
    authorization_versions: Mapping[Any, Any] | None = None,
) -> str:
    """契约 §一：同一提交 + 同一授权版本 + 同一意图集（排序后）→ 同一个 record_key。

    新格式：`ie:<submission_id>:<version_sig>:<ids>`；
    没有版本签名（旧调用方 / 旧记录）时保持旧格式 `ie:<submission_id>:<ids>`。
    缺 submission_id 或意图集为空时返回空串（调用方按「无法核对」处理）。
    """
    sid = str(submission_id or "").strip()
    ids = sorted({str(item).strip() for item in intent_ids or [] if str(item).strip()})
    if not sid or not ids:
        return ""
    sig = build_version_sig(authorization_versions, ids)
    if sig:
        return "ie:" + sid + ":" + sig + ":" + ",".join(ids)
    return "ie:" + sid + ":" + ",".join(ids)


def turn_record_facts(
    *,
    board_id: Any,
    submission_id: Any,
    topic_id: Any,
    intent_ids: Sequence[Any],
    source: Any,
    turn_id: Any,
    attempt: Any,
    retry_attempt: Any = None,
    retry_limit: Any = None,
    authorization_versions: Mapping[Any, Any] | None = None,
    intent_titles: Sequence[Mapping[Any, Any]] | Mapping[Any, Any] | None = None,
) -> dict[str, Any]:
    """一次真实续作 Turn 的程序事实（写进 TurnContext → messages.raw）。

    所有值都来自调用方**已经核过的真实记录**（board_submissions / board_intents /
    board_intent_turns / TurnContext）；这里不做任何推断。

    * `authorization_versions` 是本次真实认领的授权版本集合，同时决定 record_key
      的版本段（重新确认 → 新 key）；
    * `intent_titles` 是 Turn 开始时 board_intents.title 的真实快照
      （[{"id": ..., "title": ...}]），读 side 优先用它，改名后旧记录仍保留旧名。
    """
    ids = [str(item) for item in intent_ids or [] if str(item).strip()]
    versions: dict[str, int] = {}
    for key, value in dict(authorization_versions or {}).items():
        try:
            versions[str(key)] = int(value)
        except (TypeError, ValueError):
            versions[str(key)] = 0
    title_by_id = {
        entry["id"]: entry["title"]
        for entry in _title_snapshot_entries(intent_titles)
    }
    record_titles = [
        {"id": intent_id, "title": title_by_id[intent_id]}
        for intent_id in ids
        if intent_id in title_by_id
    ]
    return {
        "record_key": build_record_key(submission_id, ids, versions),
        "board_id": str(board_id or ""),
        "submission_id": str(submission_id or ""),
        "topic_id": str(topic_id or ""),
        "intent_ids": ids,
        "source": str(source or ""),
        "turn_id": str(turn_id or ""),
        "attempt": _as_int(attempt),
        "retry_attempt": _as_int_or_none(retry_attempt),
        "retry_limit": _as_int_or_none(retry_limit),
        "authorization_versions": versions,
        "intent_titles": record_titles,
    }


# ---------------------------------------------------------------------------
# 读取侧：装饰消息
# ---------------------------------------------------------------------------


def decorate_messages(
    conn: sqlite3.Connection,
    messages: Sequence[dict],
    *,
    topic_id: str | None = None,
) -> list[dict]:
    """给一页消息补上展示就绪的 intent_execution 对象（其余消息原样保留）。

    * 只处理 content_type == "intent_execution"（或 raw 里带 intent_execution 元数据）
      的消息；旧消息（普通 text）一个键都不加；
    * 整页一次批量查询（不 N+1）：同页消息共享一份记录上下文；
    * 任何读取失败都不影响消息本身返回：如实降级成 unknown + verified=false。
    """
    items = [dict(message) for message in messages or []]
    metas = [_metadata_of(message) for message in items]
    if not any(meta is not None for meta in metas):
        return items
    context: _RecordContext | None
    try:
        context = _RecordContext(conn, items, metas, topic_id=topic_id)
    except Exception as exc:  # noqa: BLE001 - 派生失败只降级，不能吞掉消息
        logger.warning("intent execution derivation unavailable: %s", exc)
        context = None
    decorated: list[dict] = []
    for message, meta in zip(items, metas):
        if meta is None:
            decorated.append(message)
            continue
        updated = dict(message)
        if context is not None:
            try:
                updated["intent_execution"] = context.view(message, meta)
            except Exception as exc:  # noqa: BLE001 - 单条失败同样如实降级
                logger.warning("intent execution view failed: %s", exc)
                updated["intent_execution"] = _unknown_view(meta)
        else:
            updated["intent_execution"] = _unknown_view(meta)
        decorated.append(updated)
    return decorated


def _metadata_of(message: Mapping[str, Any]) -> dict[str, Any] | None:
    """读一条消息的 intent_execution 元数据；None = 旧消息（原样返回）。"""
    raw = message.get("raw")
    if isinstance(raw, str):
        try:
            raw = json.loads(raw) if raw.strip() else {}
        except (TypeError, ValueError):
            raw = {}
    if not isinstance(raw, dict):
        raw = {}
    meta = raw.get(RAW_KEY)
    if isinstance(meta, dict):
        return meta
    if str(message.get("content_type") or "") == CONTENT_TYPE:
        return {}
    return None


def _key_for(meta: Mapping[str, Any], message_id: str) -> str:
    """这条消息自己的 record_key：raw 里写了什么就用什么（旧 key 原样保留）。"""
    key = str(meta.get("record_key") or "").strip()
    if key:
        return key
    built = build_record_key(
        meta.get("submission_id") or "",
        meta.get("intent_ids") or [],
        meta.get("authorization_versions"),
    )
    return built or ("?" + str(message_id))


def _submission_from_key(record_key: Any) -> str:
    """从 record_key 里取 submission_id（新旧两种格式都兼容）。

    新格式 `ie:<sub>:<sig>:<ids>`、旧格式 `ie:<sub>:<ids>` 的前缀相同；
    不是 `ie:` 开头的 key 没有可核对的提交身份，返回空串。
    """
    key = str(record_key or "").strip()
    if not key.startswith("ie:"):
        return ""
    return key[3:].split(":", 1)[0].strip()


def _submission_of(meta: Mapping[str, Any], record_key: Any) -> str:
    """一条记录的提交身份：raw 里的真实字段优先，缺了才从 record_key 推导。"""
    value = str(meta.get("submission_id") or "").strip()
    if value:
        return value
    return _submission_from_key(record_key)


def _key_needs_history(record_key: Any) -> bool:
    """这个 key 是否需要跨页历史（没有记录身份的旧消息只代表它自己）。"""
    key = str(record_key or "").strip()
    return bool(key) and not key.startswith("?")


class _RecordContext:
    """一次请求内的记录派生上下文：整页批量查真实记录，按 record_key 缓存派生结果。"""

    def __init__(
        self,
        conn: sqlite3.Connection,
        messages: Sequence[dict],
        metas: Sequence[dict | None],
        *,
        topic_id: str | None = None,
    ) -> None:
        self.conn = conn
        self.topic_id = str(topic_id or "").strip()
        # 契约 §三：先整理**本页**真正需要的身份集合；读取范围由它们和它们的
        # 完整关联历史决定，不再随话题里无关历史执行消息的量增长。
        self.page_record_keys: list[str] = []
        self.page_submission_ids: list[str] = []
        self.page_turn_ids: list[str] = []
        self.page_message_ids: list[str] = []
        self.page_intent_ids: list[str] = []
        self.page_intent_submissions: dict[str, str] = {}
        self._page_entries: list[dict[str, Any]] = []
        self._collect_page_scope(messages, metas)
        #: 本页意图的认领 / 重试系列（真实执行关系）：用于发现「消息确实存在、
        #: 但提交绑定缺失」的执行轮次。只按**本页意图**批量查（走已有索引），
        #: 不随话题里的历史执行量增长；同一批行下面派生时复用（不重复查库）。
        self._candidate_claims: dict[str, sqlite3.Row] = {}
        self._candidate_retries: dict[str, list[sqlite3.Row]] = {}
        self._candidate_executions: dict[str, list[sqlite3.Row]] = {}
        self._ledger_intent_ids: list[str] = []
        self._load_page_ledger_hints()
        #: 兼容补读（提交绑定不完整 / 旧数据）是否真的用到；成本核对用。
        self.backfill_used = False
        self.groups = self._load_groups(messages, metas)
        intent_ids: list[str] = []
        submission_ids: list[str] = []
        turn_ids: list[str] = []
        board_ids: list[str] = []
        for entries in self.groups.values():
            for entry in entries:
                meta = entry["meta"] or {}
                for intent_id in meta.get("intent_ids") or []:
                    value = str(intent_id).strip()
                    if value and value not in intent_ids:
                        intent_ids.append(value)
                for key, bucket in (
                    ("submission_id", submission_ids),
                    ("board_id", board_ids),
                ):
                    value = str(meta.get(key) or "").strip()
                    if value and value not in bucket:
                        bucket.append(value)
                for turn_id in (meta.get("turn_id"), entry.get("turn_id")):
                    value = str(turn_id or "").strip()
                    if value and value not in turn_ids:
                        turn_ids.append(value)
        # 没有对应身份就整段跳过查询（旧实现总是拼 IN (NULL) 跑一遍空查询）。
        self.intent_rows = (
            _by_id(
                _query(
                    conn,
                    "SELECT * FROM board_intents WHERE id IN ({})".format(
                        _placeholders(intent_ids)
                    ),
                    intent_ids,
                )
            )
            if intent_ids
            else {}
        )
        # 本页意图的认领 / 重试系列已经在 _load_page_ledger_hints() 里批量取过
        # （同一批行直接复用，不再按消息 / 机构重复查库）；补读带进来的其它记录
        # 才补一次定向查询。
        self.claims: dict[str, sqlite3.Row] = dict(self._candidate_claims)
        self.retries: dict[str, list[sqlite3.Row]] = {
            str(intent_id): list(rows)
            for intent_id, rows in self._candidate_retries.items()
        }
        extra_intents = [item for item in intent_ids if item not in self._ledger_intent_ids]
        if extra_intents:
            for chunk in _chunks(extra_intents, _IN_CHUNK):
                for row in _query(
                    conn,
                    "SELECT * FROM board_intent_turns WHERE intent_id IN ({})".format(
                        _placeholders(chunk)
                    ),
                    chunk,
                ):
                    self.claims[str(row["intent_id"])] = row
                for row in _query(
                    conn,
                    "SELECT * FROM board_intent_retries WHERE intent_id IN ({})"
                    " ORDER BY created_at, rowid".format(_placeholders(chunk)),
                    chunk,
                ):
                    self.retries.setdefault(str(row["intent_id"]), []).append(row)
        self.executions: dict[str, list[sqlite3.Row]] = {
            str(intent_id): list(rows)
            for intent_id, rows in self._candidate_executions.items()
        }
        if extra_intents:
            for row in _query(
                conn,
                "SELECT * FROM board_executions WHERE intent_id IN ({})"
                " ORDER BY created_at, rowid".format(_placeholders(extra_intents)),
                extra_intents,
            ):
                self.executions.setdefault(str(row["intent_id"]), []).append(row)
        self.submissions = (
            _by_id(
                _query(
                    conn,
                    "SELECT id, board_id, status, error FROM board_submissions"
                    " WHERE id IN ({})".format(_placeholders(submission_ids)),
                    submission_ids,
                )
            )
            if submission_ids
            else {}
        )
        self.boards = (
            _by_id(
                _query(
                    conn,
                    "SELECT id, title FROM boards WHERE id IN ({})".format(
                        _placeholders(board_ids)
                    ),
                    board_ids,
                )
            )
            if board_ids
            else {}
        )
        self.journal: dict[str, sqlite3.Row] = (
            {
                str(row["turn_id"]): row
                for row in _query(
                    conn,
                    "SELECT turn_id, status, reason FROM turn_journal"
                    " WHERE turn_id IN ({})".format(_placeholders(turn_ids)),
                    turn_ids,
                )
            }
            if turn_ids
            else {}
        )
        # 契约 §三：record_head 只看「本次返回的这一页」。页内消息顺序就是返回顺序
        # （历史通道按 created_at, id 升序）；这里再按同一口径排序，避免调用方乱序时
        # 把后面的消息误判成页内最早。
        self.page_ids: dict[str, list[str]] = {}
        page_entries: dict[str, list[tuple[str, str]]] = {}
        # 复用 _collect_page_scope() 的那一次整理结果（同 key / 同 created_at 口径）。
        for entry in self._page_entries:
            page_entries.setdefault(entry["record_key"], []).append(
                (entry["created_at"], entry["id"])
            )
        for record_key, items in page_entries.items():
            items.sort()
            self.page_ids[record_key] = [message_id for _created_at, message_id in items]
        self._intent_cache: dict[str, dict[str, Any]] = {}
        self._view_cache: dict[str, dict[str, Any]] = {}

    # -- 本页范围 ---------------------------------------------------------

    def _collect_page_scope(
        self, messages: Sequence[dict], metas: Sequence[dict | None]
    ) -> None:
        """一次整理本页真正需要的记录 / 提交 / 轮次 / 消息身份。

        后续所有执行历史查询都从这里出发：没有记录身份的消息（旧文本 / 无效 raw）
        只代表它自己，不触发任何历史查询。
        """
        keys: list[str] = []
        submissions: list[str] = []
        turn_ids: list[str] = []
        message_ids: list[str] = []
        intent_ids: list[str] = []
        intent_submissions: dict[str, str] = {}
        entries: list[dict[str, Any]] = []
        for message, meta in zip(messages, metas):
            if meta is None:
                continue
            message_id = str(message.get("id") or "")
            if not message_id:
                continue
            record_key = _key_for(meta, message_id)
            if record_key not in keys:
                keys.append(record_key)
            if message_id not in message_ids:
                message_ids.append(message_id)
            submission_id = _submission_of(meta, record_key)
            if submission_id and submission_id not in submissions:
                submissions.append(submission_id)
            for candidate in (meta.get("turn_id"), message.get("turn_id")):
                value = str(candidate or "").strip()
                if value and value not in turn_ids:
                    turn_ids.append(value)
            for intent_id in meta.get("intent_ids") or []:
                value = str(intent_id).strip()
                if value and value not in intent_ids:
                    intent_ids.append(value)
                if value and submission_id:
                    intent_submissions.setdefault(value, submission_id)
            entries.append(
                {
                    "id": message_id,
                    "created_at": str(message.get("created_at") or ""),
                    "turn_id": str(message.get("turn_id") or ""),
                    "meta": dict(meta),
                    "record_key": record_key,
                }
            )
        self.page_record_keys = keys
        self.page_submission_ids = submissions
        self.page_turn_ids = turn_ids
        self.page_message_ids = message_ids
        self.page_intent_ids = intent_ids
        self.page_intent_submissions = intent_submissions
        self._page_entries = entries

    # -- 记录分组 ---------------------------------------------------------

    def _load_groups(
        self, messages: Sequence[dict], metas: Sequence[dict | None]
    ) -> dict[str, list[dict]]:
        """把同 record_key 的消息归组（含该记录不在本页 / 不在本话题的完整历史）。

        读取范围只由**本页记录的真实执行关系**决定（与话题里无关执行消息量脱钩）：

        * 本页消息及其自己的轮次；
        * 本页提交在 board_submission_turns 里登记的历次轮次；
        * 本页意图在 board_intent_turns（认领）与 board_intent_retries（自动 /
          手动重试）上真实指向的轮次 —— 即使某次执行的「提交—轮次」绑定缺失，
          这两条真实执行关系仍能指向它，用于发现「消息存在但没被绑定覆盖」。

        绑定齐全时这就是完整历史；只有完整性核查（_find_incomplete_record_keys）
        无法证明「取全」时，才做一次按本页记录 / 尝试编号的受限补读
        （_backfill_missing_records）。最后统一按 created_at, id 排序。
        """
        groups: dict[str, list[dict]] = {}
        seen: set[str] = set()
        history_needed = any(_key_needs_history(key) for key in self.page_record_keys)
        submission_turns: dict[str, set[str]] = {}
        if history_needed:
            submission_turns = self._submission_turn_index(self.page_submission_ids)
            turn_ids = self._candidate_execution_turn_ids(submission_turns)
            if turn_ids:
                self._add_rows(groups, seen, self._message_rows_by_turns(turn_ids))
        # 本页消息本身就是事实：无论上面查没查到，都先归组（record_head / 页内顺序用）。
        self._add_page_entries(groups, seen)
        if history_needed:
            self._backfill_missing_records(groups, seen, submission_turns)
        self._sort_groups(groups)
        return groups

    def _load_page_ledger_hints(self) -> None:
        """按**本页意图**批量取认领 / 重试系列（发现未绑定执行轮次的真实关系）。

        三次批量查询（都走已有索引：board_intent_turns 主键 intent_id、
        idx_board_intent_retries_intent、idx_board_executions_intent），行数只随本页
        意图数增长；取到的行在派生阶段直接复用，不重复查库。
        """
        intent_ids = list(self.page_intent_ids)
        if not intent_ids:
            return
        self._ledger_intent_ids = list(intent_ids)
        for chunk in _chunks(intent_ids, _IN_CHUNK):
            for row in _query(
                self.conn,
                "SELECT * FROM board_intent_turns WHERE intent_id IN ({})".format(
                    _placeholders(chunk)
                ),
                chunk,
            ):
                self._candidate_claims[str(row["intent_id"])] = row
            for row in _query(
                self.conn,
                "SELECT * FROM board_intent_retries WHERE intent_id IN ({})"
                " ORDER BY created_at, rowid".format(_placeholders(chunk)),
                chunk,
            ):
                self._candidate_retries.setdefault(str(row["intent_id"]), []).append(row)
            for row in _query(
                self.conn,
                "SELECT * FROM board_executions WHERE intent_id IN ({})"
                " ORDER BY created_at, rowid".format(_placeholders(chunk)),
                chunk,
            ):
                self._candidate_executions.setdefault(
                    str(row["intent_id"]), []
                ).append(row)

    @staticmethod
    def _sort_groups(groups: dict[str, list[dict]]) -> None:
        for entries in groups.values():
            entries.sort(key=lambda entry: (entry["created_at"], entry["id"]))

    def _submission_turn_index(
        self, submission_ids: Sequence[str]
    ) -> dict[str, set[str]]:
        """本页提交在 board_submission_turns 里登记的历次轮次（跨话题也覆盖）。"""
        index: dict[str, set[str]] = {}
        for chunk in _chunks(list(submission_ids), _IN_CHUNK):
            for row in _query(
                self.conn,
                "SELECT submission_id, turn_id FROM board_submission_turns"
                " WHERE submission_id IN ({})".format(_placeholders(chunk)),
                chunk,
            ):
                index.setdefault(str(row["submission_id"]), set()).add(
                    str(row["turn_id"])
                )
        return index

    def _candidate_execution_turn_ids(
        self, submission_turns: Mapping[str, Iterable[str]]
    ) -> list[str]:
        """本页记录可能涉及的**真实执行轮次**（全部来自已登记关系，不做猜测）。

        * 本页消息自己的 turn_id；
        * 本页提交在 board_submission_turns 里登记的历次轮次；
        * 本页意图在 board_intent_turns 上保存的认领轮次（每个意图一行，保存最近一次
          真实认领；即使提交绑定缺失，它仍指向真实执行轮次）；
        * 本页意图在 board_intent_retries 上保存的重试轮次（真实自动 / 手动重试尝试）。

        只按本页意图 / 提交取，因此与话题里无关的历史执行量无关；按 turn_id 一次
        批量读消息（messages.turn_id 索引），不做逐条查询。
        """
        values: list[str] = list(self.page_turn_ids)
        for turns in submission_turns.values():
            values.extend(turn for turn in turns if turn)
        allowed_submissions = set(self.page_submission_ids)
        for row in self._candidate_claims.values():
            self._append_candidate_turn(values, row, allowed_submissions)
        for rows in self._candidate_retries.values():
            for row in rows:
                self._append_candidate_turn(values, row, allowed_submissions)
        return sorted({value for value in values if value})

    @staticmethod
    def _append_candidate_turn(
        values: list[str],
        row: Mapping[str, Any],
        allowed_submissions: set[str],
    ) -> None:
        """收下一条候选轮次；属于**其它提交**的认领 / 重试不得拉进本页历史。"""
        turn_id = str(row["turn_id"] or "").strip()
        if not turn_id:
            return
        submission_id = str(row["submission_id"] or "").strip()
        if (
            allowed_submissions
            and submission_id
            and submission_id not in allowed_submissions
        ):
            return
        values.append(turn_id)

    def _message_rows_by_turns(self, turn_ids: Sequence[str]) -> list[sqlite3.Row]:
        """按轮次读执行消息（走 messages.turn_id 索引；与话题里其它历史无关）。"""
        rows: list[sqlite3.Row] = []
        for chunk in _chunks(list(turn_ids), _IN_CHUNK):
            rows.extend(
                _query(
                    self.conn,
                    "SELECT id, created_at, content_type, raw, turn_id FROM messages"
                    " WHERE content_type = ? AND turn_id IN ({})"
                    " ORDER BY created_at, id".format(_placeholders(chunk)),
                    (CONTENT_TYPE, *chunk),
                )
            )
        return rows

    def _add_rows(
        self,
        groups: dict[str, list[dict]],
        seen: set[str],
        rows: Iterable[sqlite3.Row],
    ) -> None:
        for row in rows:
            record = dict(row)
            message_id = str(record.get("id") or "")
            if not message_id or message_id in seen:
                continue
            meta = _metadata_of(record) or {}
            groups.setdefault(_key_for(meta, message_id), []).append(
                {
                    "id": message_id,
                    "created_at": str(record.get("created_at") or ""),
                    "turn_id": str(record.get("turn_id") or ""),
                    "meta": meta,
                }
            )
            seen.add(message_id)

    def _add_page_entries(
        self, groups: dict[str, list[dict]], seen: set[str]
    ) -> None:
        for entry in self._page_entries:
            if entry["id"] in seen:
                continue
            groups.setdefault(entry["record_key"], []).append(
                {
                    "id": entry["id"],
                    "created_at": entry["created_at"],
                    "turn_id": entry["turn_id"],
                    "meta": dict(entry["meta"]),
                }
            )
            seen.add(entry["id"])

    # -- 补读：提交绑定不可信时才走 ---------------------------------------

    def _collect_known_execution_facts(
        self, groups: Mapping[str, Sequence[dict]]
    ) -> dict[str, Any]:
        """整理当前已取到的**真实执行事实**（只陈述事实，不做完整性推断）。

        * attempts：每个提交已出现的「第几次续作」（来自消息 raw 的真实编号）；
        * turn_ids：已取到的执行轮次；
        * key_submissions：每个 record_key 的真实提交身份。
        """
        attempts: dict[str, set[int]] = {}
        turn_ids: set[str] = set()
        key_submissions: dict[str, str] = {}
        for record_key, entries in groups.items():
            submission_id = ""
            for entry in entries:
                meta = entry.get("meta") or {}
                if not submission_id:
                    submission_id = _submission_of(meta, record_key)
                for candidate in (meta.get("turn_id"), entry.get("turn_id")):
                    value = str(candidate or "").strip()
                    if value:
                        turn_ids.add(value)
                attempt = _as_int(meta.get("attempt"))
                if attempt > 0 and submission_id:
                    attempts.setdefault(submission_id, set()).add(attempt)
            if submission_id:
                key_submissions[record_key] = submission_id
        return {
            "attempts": attempts,
            "turn_ids": turn_ids,
            "key_submissions": key_submissions,
            "evidenced_attempts": {},
            "unlocated_retries": set(),
        }

    def _apply_ledger_evidence(
        self, facts: dict[str, Any], submission_turns: Mapping[str, set[str]]
    ) -> None:
        """把认领 / 重试台账里能证明「某次执行发生过」的真实事实并进完整性核查。

        只用语义正确的字段，绝不把别的提交 / 别的任务拉进来：

        * board_intent_turns.attempt 是**该意图最近一次真实认领的第几次续作**（与消息
          raw 的 attempt 同一口径）—— 即使这次认领的轮次绑定和消息都缺失（例如
          认领落定后消息还没写、或绑定丢了），它的编号仍能证明「第 N 次执行开始过」，
          于是已取到的 [1,2] 连续编号也能露出 attempt=3 的缺口（见 _attempt_gaps）；
        * board_intent_retries.attempts / manual_attempts 是**重试次数**（不是续作
          编号），不能并进编号集合；但重试台账已有次数、turn_id 却为空，说明确实
          开过重试轮而轮次身份没落库 —— 这属于「无法证明完整」，标记后做一次受限
          补读（不编造尝试）；
        * board_executions.attempt 是**单条意图自己的**执行尝试序号（与提交级续作
          编号不同口径，且没有 turn_id），不并进编号集合；它不参与候选轮次定位。
        """
        allowed = set(self.page_submission_ids)
        evidenced = facts.setdefault("evidenced_attempts", {})
        unlocated: set[str] = facts.setdefault("unlocated_retries", set())

        def _get(row: Mapping[str, Any], key: str, default: Any = "") -> Any:
            try:
                return row[key]
            except (KeyError, IndexError):
                return default

        def _submission_for(intent_id: str, row: Mapping[str, Any]) -> str:
            value = str(_get(row, "submission_id", "") or "").strip()
            if value and allowed and value not in allowed:
                return ""  # 属于别的提交：不属于本页记录
            if value:
                return value
            return self.page_intent_submissions.get(intent_id, "")

        for intent_id, row in self._candidate_claims.items():
            submission_id = _submission_for(intent_id, row)
            if not submission_id:
                continue
            attempt = _as_int(_get(row, "attempt", 0))
            if attempt > 0:
                evidenced.setdefault(submission_id, set()).add(attempt)
        for rows in self._candidate_retries.values():
            for row in rows:
                intent_id = str(row["intent_id"] or "")
                submission_id = _submission_for(intent_id, row)
                if not submission_id:
                    continue
                turn_id = str(_get(row, "turn_id", "") or "").strip()
                started = _as_int(_get(row, "attempts", 0)) + _as_int(
                    _get(row, "manual_attempts", 0)
                )
                if started > 0 and not turn_id:
                    # 重试台账证明开过重试轮，但没有轮次身份可定位：无法证明完整。
                    unlocated.add(submission_id)

    def _attempt_gaps(
        self, facts: Mapping[str, Any], submission_id: str
    ) -> list[int]:
        """同一提交已证明「开始过」但还没取到消息的尝试编号（缺口）。

        编号集合 = 已取到消息里的 attempt（covered）∪ 认领台账证明开始过的 attempt
        （evidenced）；缺口 = min..max 之间不在 covered 里的编号。只从「已知编号的
        最小值」开始算：提交的第一轮可能是普通聊天续作（没有执行记录消息），它本来
        就该缺席，不能当成缺口反复补读。

        这样即使已取到的消息编号是连续的 [1,2]，只要认领台账证明第 3 次续作开始过
        （board_intent_turns.attempt=3 而对应绑定/消息没取到），仍会露出 3 这个缺口。
        """
        covered = set((facts.get("attempts") or {}).get(submission_id) or ())
        evidenced = set(
            (facts.get("evidenced_attempts") or {}).get(submission_id) or ()
        )
        known = covered | evidenced
        if len(known) < 2:
            return []
        low, high = min(known), max(known)
        gaps = [number for number in range(low, high + 1) if number not in covered]
        return gaps[:_MAX_ATTEMPTS]

    def _find_incomplete_record_keys(
        self,
        groups: Mapping[str, Sequence[dict]],
        facts: Mapping[str, Any],
        submission_turns: Mapping[str, set[str]],
    ) -> list[str]:
        """本页哪些记录的历史**还没有被已取得的事实证明完整**。

        证明完整要同时满足（缺任何一条都算不完整，转入受限补读）：

        1. 记录有可核对的提交身份；
        2. 该提交在 board_submission_turns 里登记过轮次，且本页条目的轮次都在
           这些登记轮次里（消息被搬走又没重绑 = 绑定丢了）；
        3. 同一提交已出现的尝试编号从最小值到最大值连续（中间没有真实执行轮次
           缺失）；
        4. 记录自身的尝试编号与已取到的消息条数对得上。

        **不能**把「本页条目的最大 attempt」当完整性证明：从 D1 页面进入时本页只
        暴露 attempt=1，而 D2 / D3 的真实执行消息仍然存在（本轮修复的根因）。
        """
        covers_by_key: dict[str, list[dict]] = {}
        for entry in self._page_entries:
            covers_by_key.setdefault(entry["record_key"], []).append(entry)
        positions = self._submission_positions(groups)
        incomplete: list[str] = []
        for record_key, covers in covers_by_key.items():
            if not _key_needs_history(record_key):
                continue
            submission_id = str(facts["key_submissions"].get(record_key) or "")
            if not submission_id:
                for entry in covers:
                    submission_id = _submission_of(entry.get("meta") or {}, record_key)
                    if submission_id:
                        break
            if not submission_id:
                incomplete.append(record_key)
                continue
            bound = submission_turns.get(submission_id) or set()
            if not bound:
                # 旧数据 / 绑定整体丢失：只能靠 raw 的提交身份补读。
                incomplete.append(record_key)
                continue
            entries = groups.get(record_key) or []
            record_attempts = [
                _as_int((entry.get("meta") or {}).get("attempt")) for entry in entries
            ]
            record_attempts = [number for number in record_attempts if number > 0]
            page_turn_missing = False
            for entry in covers:
                turn_id = str(
                    (entry.get("meta") or {}).get("turn_id")
                    or entry.get("turn_id")
                    or ""
                ).strip()
                if not turn_id or turn_id not in bound:
                    page_turn_missing = True
            if page_turn_missing:
                incomplete.append(record_key)
                continue
            if self._attempt_gaps(facts, submission_id):
                incomplete.append(record_key)
                continue
            if submission_id in (facts.get("unlocated_retries") or ()):
                incomplete.append(record_key)
                continue
            if not entries or not record_attempts:
                continue
            # 认领台账证明更晚的一次尝试「开始过」，但已取到的消息里没有它：
            # 即使消息编号看起来连续，也不能证明完整（不能编造，也不能静默缺）。
            evidenced = (facts.get("evidenced_attempts") or {}).get(
                submission_id
            ) or set()
            record_max = max(record_attempts)
            if evidenced and max(evidenced) > record_max:
                incomplete.append(record_key)
                continue
            # attempt 是**整个提交**的第几次续作；重新确认会产生新的授权版本记录，
            # 所以要用同提交更早的消息条数抵消，不能直接拿 attempt 与记录条数比。
            first = min((item["created_at"], item["id"]) for item in entries)
            prior = bisect.bisect_left(positions.get(submission_id) or [], first)
            if record_max - prior > len(entries):
                incomplete.append(record_key)
        return incomplete

    def _submission_positions(
        self, groups: Mapping[str, Sequence[dict]]
    ) -> dict[str, list[tuple[str, str]]]:
        """同一提交每条消息的 (created_at, id)，用于按 attempt 编号核对历史条数。"""
        positions: dict[str, list[tuple[str, str]]] = {}
        for record_key, items in groups.items():
            for item in items:
                submission_id = _submission_of(item.get("meta") or {}, record_key)
                if not submission_id:
                    continue
                positions.setdefault(submission_id, []).append(
                    (item["created_at"], item["id"])
                )
        for values in positions.values():
            values.sort()
        return positions

    def _backfill_missing_records(
        self,
        groups: dict[str, list[dict]],
        seen: set[str],
        submission_turns: Mapping[str, set[str]],
    ) -> None:
        """只在完整性核查无法证明「取全」时，做一次按本页记录的受限补读。

        两步，都是批量精确匹配（不是 LIKE、不是把话题执行消息读回 Python 过滤）：

        1. **尝试编号缺口**：按 (record_key 或 submission_id) + 缺口编号补读 ——
           中间某次真实执行的「提交—轮次」绑定丢失时，后面的 attempt 编号会露出
           缺口，据此精确取回那一条；
        2. 仍不完整：按提交 / record_key 的 raw 精确匹配补读（旧数据 / 绑定整体
           丢失的既有兼容路径）。
        """
        facts = self._collect_known_execution_facts(groups)
        self._apply_ledger_evidence(facts, submission_turns)
        incomplete = self._find_incomplete_record_keys(groups, facts, submission_turns)
        if not incomplete or not self.topic_id:
            return
        gap_rows = self._attempt_gap_rows(incomplete, facts)
        if gap_rows:
            self._add_rows(groups, seen, gap_rows)
            self._sort_groups(groups)
            facts = self._collect_known_execution_facts(groups)
            self._apply_ledger_evidence(facts, submission_turns)
            incomplete = self._find_incomplete_record_keys(
                groups, facts, submission_turns
            )
        if not incomplete:
            return
        self.backfill_used = True
        submission_ids = [
            submission
            for submission in (
                str(facts["key_submissions"].get(key) or "") for key in incomplete
            )
            if submission
        ]
        rows = self._compat_rows(incomplete, submission_ids)
        if rows:
            self._add_rows(groups, seen, rows)

    def _attempt_gap_rows(
        self, record_keys: Sequence[str], facts: Mapping[str, Any]
    ) -> list[sqlite3.Row]:
        """按「本页记录 + 缺口编号」补读缺掉的真实执行消息（一次一条精确查询）。

        「缺口编号」= 认领台账证明开始过、但已取到消息里没有的尝试编号（含被认领
        台账证明的连续编号之后的更晚编号，如已取到 [1,2] 而认领台账证明显式开始过
        attempt=3）。先按 record_key 精确匹配（同一提交可能有多条不同授权版本的记录，
        不能跨版本抓错）；raw 里没有 record_key 的老消息才退回按 submission_id + 编号
        匹配。仍是批量精确查询（不是 LIKE，也不是把话题执行消息读回 Python 过滤）。
        """
        rows: list[sqlite3.Row] = []
        for record_key in record_keys:
            submission_id = str(facts["key_submissions"].get(record_key) or "")
            gaps = (
                self._attempt_gaps(facts, submission_id) if submission_id else []
            )
            if not gaps:
                continue
            found = self._attempt_rows(record_key, submission_id, gaps)
            if found:
                rows.extend(found)
        return rows

    def _attempt_rows(
        self, record_key: str, submission_id: str, attempts: Sequence[int]
    ) -> list[sqlite3.Row]:
        placeholders = _placeholders(list(attempts))
        rows = self._raw_execution_rows(
            "(json_valid(raw) AND json_extract(raw, ?) = ?"
            " AND json_extract(raw, ?) IN (" + placeholders + "))",
            [_RAW_RECORD_KEY_PATH, record_key, _RAW_ATTEMPT_PATH, *attempts],
        )
        if rows or not submission_id:
            return rows
        # 老消息可能没有 record_key（读侧按提交 + 意图 + 授权版本推导）：退回按
        # 提交身份 + 编号精确匹配，仍然只取回这一条真实执行消息。
        return self._raw_execution_rows(
            "(json_valid(raw) AND json_extract(raw, ?) = ?"
            " AND json_extract(raw, ?) IN (" + placeholders + "))",
            [_RAW_SUBMISSION_PATH, submission_id, _RAW_ATTEMPT_PATH, *attempts],
        )

    def _raw_execution_rows(
        self, where_sql: str, params: Sequence[Any]
    ) -> list[sqlite3.Row]:
        """按 raw JSON 精确条件补读本话题的执行消息（JSON1 不可用时如实降级为空）。"""
        if not self.topic_id:
            return []
        sql = (
            "SELECT id, created_at, content_type, raw, turn_id FROM messages"
            " WHERE content_type = ? AND fragment_id IN"
            " (SELECT id FROM fragments WHERE topic_id = ?)"
            " AND " + where_sql +
            " ORDER BY created_at, id"
        )
        self.backfill_used = True
        try:
            return list(
                self.conn.execute(
                    sql, (CONTENT_TYPE, self.topic_id, *params)
                ).fetchall()
            )
        except sqlite3.Error as exc:  # noqa: BLE001 - 老库没有 JSON1 时如实降级
            logger.warning("intent execution raw lookup degraded: %s", exc)
            return []

    def _compat_rows(
        self, record_keys: Sequence[str], submission_ids: Sequence[str]
    ) -> list[sqlite3.Row]:
        """本页记录的受限补读：raw 里可精确匹配的提交 / record_key（不是 LIKE）。

        JSON1 不可用的老库才退回一次话题级扫描（与优化前一致的兜底，不作主路径）。
        """
        if not self.topic_id:
            return []
        terms = len(record_keys) + len(submission_ids)
        if terms <= 600:
            return self._compat_query(
                [
                    (_RAW_SUBMISSION_PATH, list(submission_ids)),
                    (_RAW_RECORD_KEY_PATH, list(record_keys)),
                ]
            )
        rows: list[sqlite3.Row] = []
        for path, values in (
            (_RAW_SUBMISSION_PATH, list(submission_ids)),
            (_RAW_RECORD_KEY_PATH, list(record_keys)),
        ):
            for chunk in _chunks(values, _IN_CHUNK):
                rows.extend(self._compat_query([(path, chunk)]))
        return rows

    def _compat_query(
        self, terms: Sequence[tuple[str, Sequence[str]]]
    ) -> list[sqlite3.Row]:
        clauses: list[str] = []
        params: list[Any] = [CONTENT_TYPE, self.topic_id]
        for path, values in terms:
            if not values:
                continue
            clauses.append(
                "(json_valid(raw) AND json_extract(raw, ?) IN ({}))".format(
                    _placeholders(values)
                )
            )
            params.append(path)
            params.extend(values)
        if not clauses:
            return []
        sql = (
            "SELECT id, created_at, content_type, raw, turn_id FROM messages"
            " WHERE content_type = ? AND fragment_id IN"
            " (SELECT id FROM fragments WHERE topic_id = ?)"
            " AND (" + " OR ".join(clauses) + ")"
            " ORDER BY created_at, id"
        )
        try:
            return list(self.conn.execute(sql, tuple(params)).fetchall())
        except sqlite3.Error as exc:  # noqa: BLE001 - 老库没有 JSON1 时如实兜底
            logger.warning(
                "intent execution compat lookup degraded to topic scan: %s", exc
            )
            return _query(
                self.conn,
                "SELECT id, created_at, content_type, raw, turn_id FROM messages"
                " WHERE content_type = ? AND fragment_id IN"
                " (SELECT id FROM fragments WHERE topic_id = ?)"
                " ORDER BY created_at, id",
                (CONTENT_TYPE, self.topic_id),
            )

    # -- 对外：一条消息的展示对象 -----------------------------------------

    def view(self, message: Mapping[str, Any], meta: Mapping[str, Any]) -> dict[str, Any]:
        message_id = str(message.get("id") or "")
        key = _key_for(meta, message_id)
        base = self._view_cache.get(key)
        if base is None:
            entries = self.groups.get(key) or [
                {
                    "id": message_id,
                    "created_at": str(message.get("created_at") or ""),
                    "turn_id": str(message.get("turn_id") or ""),
                    "meta": dict(meta),
                }
            ]
            base = self._derive(key, entries)
            self._view_cache[key] = base
        result = dict(base)
        # 契约 §二：名称快照优先用**这条消息自己** raw 里的快照；同一 record 的
        # 早期消息在改名后仍保留它确认时的名称。
        snapshot = _title_snapshot(meta)
        if snapshot:
            result = self._with_title_snapshot(base, snapshot)
        # 契约 §三：record_head = 本次返回页内该 record 的最早消息（不按全话题）。
        page_ids = self.page_ids.get(key) or []
        head_id = page_ids[0] if page_ids else message_id
        result["record_head"] = head_id == message_id
        return result

    def _with_title_snapshot(
        self, base: Mapping[str, Any], snapshot: Mapping[str, str]
    ) -> dict[str, Any]:
        """把该条消息 raw 的名称快照盖在派生结果上（只改名称，状态口径不动）。"""
        result = dict(base)
        items: list[dict[str, Any]] = []
        changed = False
        for item in base.get("intents") or []:
            updated = dict(item)
            title = snapshot.get(str(updated.get("id") or ""))
            if title and title != updated.get("title"):
                updated["title"] = title
                changed = True
            items.append(updated)
        if not changed:
            return result
        result["intents"] = items
        result["title"] = _record_title(
            items, [str(item.get("id") or "") for item in items]
        )
        scope = dict(base.get("scope") or {})
        scope["intent_titles"] = [str(item.get("title") or "") for item in items]
        result["scope"] = scope
        return result

    # -- 派生 ---------------------------------------------------------------

    def _derive(self, record_key: str, entries: Sequence[dict]) -> dict[str, Any]:
        first_meta = dict(entries[0].get("meta") or {}) if entries else {}
        intent_ids = [str(item) for item in first_meta.get("intent_ids") or [] if str(item).strip()]
        submission_id = str(first_meta.get("submission_id") or "")
        board_id = str(first_meta.get("board_id") or "")
        board_name = ""
        board_row = self.boards.get(board_id)
        if board_row is not None:
            board_name = str(board_row["title"] or "")
        turn_ids: list[str] = []
        for entry in entries:
            for candidate in ((entry.get("meta") or {}).get("turn_id"), entry.get("turn_id")):
                value = str(candidate or "").strip()
                if value and value not in turn_ids:
                    turn_ids.append(value)
        display_source = _display_source(first_meta.get("source"))
        # 契约 §二：标题优先取这条记录 raw 里的名称快照（首条消息的快照即记录标题），
        # 快照缺失（旧记录）才退回当前 board_intents.title。
        snapshot = _title_snapshot(first_meta)
        intent_items = [
            self._intent_item(intent_id, entries, snapshot) for intent_id in intent_ids
        ]
        status = self._record_status(record_key, intent_ids)
        verified = status != STATUS_UNKNOWN
        title = _record_title(intent_items, intent_ids)
        result_entry = self._result_entry(board_id, intent_items)
        return {
            "record_key": record_key,
            "record_head": True,
            "title": title,
            "status": status,
            "status_label": STATUS_LABELS[status],
            "scope": {
                "board_name": board_name,
                "intent_titles": [item["title"] for item in intent_items],
                "source": display_source,
            },
            "intents": intent_items,
            "attempts": [
                self._attempt_item(entries, index, status)
                for index in range(min(len(entries), _MAX_ATTEMPTS))
            ],
            "result_entry": result_entry,
            "authorization_versions": _versions(first_meta.get("authorization_versions")),
            "diagnostics": {
                "board_id": board_id,
                "submission_id": submission_id,
                "intent_ids": intent_ids,
                "turn_ids": turn_ids,
                "record_key": record_key,
            },
            "verified": verified,
            "verified_note": "" if verified else self._unknown_note(record_key, intent_ids),
        }

    def _unknown_note(self, record_key: str, intent_ids: Sequence[str]) -> str:
        if not record_key or not record_key.startswith("ie:"):
            return "这条记录没有可核对的提交身份（submission_id），无法确认真实状态。"
        if not intent_ids:
            return "这条记录没有可核对的意图身份，无法确认真实状态。"
        missing = [intent_id for intent_id in intent_ids if intent_id not in self.intent_rows]
        if missing:
            return f"{len(missing)} 项意图的记录已不存在，无法核对真实状态。"
        return "没有可核对的意图状态记录，无法确认真实状态。"

    def _intent_item(
        self,
        intent_id: str,
        entries: Sequence[dict],
        snapshot: Mapping[str, str] | None = None,
    ) -> dict[str, Any]:
        state = self._intent_state(intent_id)
        # 契约 §二：名称优先用消息 raw 的快照（用户确认时看到的名称）；缺失才退回当前名称。
        snapshot_title = str((snapshot or {}).get(intent_id) or "").strip()
        attempts = sum(
            1
            for entry in entries
            if intent_id in [str(item) for item in (entry.get("meta") or {}).get("intent_ids") or []]
        )
        if state is None:
            return {
                "id": intent_id,
                "title": snapshot_title or "（意图记录已不存在）",
                "status": STATUS_UNKNOWN,
                "status_label": STATUS_LABELS[STATUS_UNKNOWN],
                "attempts": attempts,
                "failure_reason": "",
                "result_ref": None,
            }
        return {
            "id": intent_id,
            "title": snapshot_title or state["title"],
            "status": state["status"],
            "status_label": STATUS_LABELS[state["status"]],
            "attempts": attempts,
            "failure_reason": state["failure_reason"],
            "result_ref": state["result_ref"],
        }

    def _intent_state(self, intent_id: str) -> dict[str, Any] | None:
        if intent_id in self._intent_cache:
            return self._intent_cache[intent_id]
        row = self.intent_rows.get(intent_id)
        if row is None:
            return None
        status = _intent_status(row, self.claims.get(intent_id))
        state = {
            "title": str(row["title"] or ""),
            "status": status,
            "failure_reason": self._intent_failure_reason(intent_id, status),
            "result_ref": self._intent_result_ref(intent_id, status),
        }
        self._intent_cache[intent_id] = state
        return state

    def _intent_failure_reason(self, intent_id: str, status: str) -> str:
        if status == STATUS_COMPLETED:
            return ""
        row = self.intent_rows.get(intent_id)
        if row is not None:
            reason = _human_reason(row["reason"])
            if reason:
                return reason
        for series in reversed(self.retries.get(intent_id, [])):
            reason = _human_reason(series["last_error"])
            if reason:
                return reason
        for execution in reversed(self.executions.get(intent_id, [])):
            reason = _human_reason(execution["error"])
            if reason:
                return reason
        claim = self.claims.get(intent_id)
        if claim is not None:
            reason = _human_reason(claim["reason"])
            if reason:
                return reason
        return ""

    def _intent_result_ref(self, intent_id: str, status: str) -> dict[str, Any] | None:
        if status != STATUS_COMPLETED:
            return None
        row = self.intent_rows.get(intent_id)
        counts = _counts(models.loads(row["applied"] if row is not None else "{}", {}))
        if not any(counts.values()):
            # R5 只读回退：确认→board 工具路径不写 applied，但权威账本里有真实创建操作。
            ledger = _ledger_applied(self.conn, intent_id)
            if ledger is not None:
                counts = _merge_counts(counts, _counts(ledger))
        if not any(counts.values()):
            for execution in self.executions.get(intent_id, []):
                counts = _merge_counts(
                    counts, _counts(models.loads(execution["result"], {}))
                )
        if not any(counts.values()):
            # 没有真实结果对象 → 不给结果入口（Lead 集成反馈：没有真实结果就 null）
            return None
        board_id = str(row["board_id"]) if row is not None else ""
        return {
            "kind": "board",
            "label": _result_label(counts),
            "target": board_id,
        }

    def _result_entry(
        self, board_id: str, intent_items: Sequence[dict[str, Any]]
    ) -> dict[str, Any] | None:
        completed = [item for item in intent_items if item["status"] == STATUS_COMPLETED]
        if not completed:
            return None
        counts = {"cards": 0, "groups": 0, "links": 0}
        for item in completed:
            row = self.intent_rows.get(str(item["id"]))
            item_counts = (
                _counts(models.loads(row["applied"], {})) if row is not None else {}
            )
            if not any(item_counts.values()):
                # R5 只读回退：board_intents.applied 为空时用真实账本派生计数。
                ledger = _ledger_applied(self.conn, str(item["id"]))
                if ledger is not None:
                    item_counts = _counts(ledger)
            counts = _merge_counts(counts, item_counts)
        if not any(counts.values()):
            # 「已完成」但没有任何真实结果对象：不给结果入口（不编造可点入口）
            return None
        return {
            "kind": "board",
            "label": _result_label(counts),
            "target": board_id,
        }

    def _record_status(self, record_key: str, intent_ids: Sequence[str]) -> str:
        if not record_key or not record_key.startswith("ie:") or not intent_ids:
            return STATUS_UNKNOWN
        states = [self._intent_state(intent_id) for intent_id in intent_ids]
        if any(state is None for state in states):
            return STATUS_UNKNOWN
        values = [state["status"] for state in states if state is not None]
        if not values:
            return STATUS_UNKNOWN
        if all(value == STATUS_COMPLETED for value in values):
            return STATUS_COMPLETED
        if any(value == STATUS_RUNNING for value in values):
            return STATUS_RUNNING
        if any(value == STATUS_QUEUED for value in values):
            return STATUS_QUEUED
        if any(value == STATUS_COMPLETED for value in values):
            return STATUS_PARTIAL
        if any(value == STATUS_FAILED for value in values):
            return STATUS_FAILED
        if self._last_attempt_failed(intent_ids):
            return STATUS_FAILED
        if any(value == STATUS_CONFIRMED for value in values):
            return STATUS_CONFIRMED
        return STATUS_UNKNOWN

    def _last_attempt_failed(self, intent_ids: Sequence[str]) -> bool:
        """重试台账里出现过真实失败 / 停止，才说明最后一次尝试失败。

        注意：manual_attempts > 0 不算失败 —— 用户点一次「重试」本身就会建系列，
        那时还没有任何失败事实（不能因此把状态说成处理失败）。
        """
        for intent_id in intent_ids:
            for row in self.retries.get(intent_id, []):
                if str(row["status"] or "") in ("exhausted", "stopped"):
                    return True
                if _as_int(row["attempts"]) > 0:
                    return True
                if _human_reason(row["last_error"]):
                    return True
        return False

    def _attempt_item(self, entries: Sequence[dict], index: int, record_status: str) -> dict[str, Any]:
        entry = entries[index]
        meta = dict(entry.get("meta") or {})
        intent_ids = [str(item) for item in meta.get("intent_ids") or [] if str(item).strip()]
        turn_id = str(meta.get("turn_id") or entry.get("turn_id") or "")
        is_last = index == len(entries) - 1
        status, reason = self._attempt_status(entry, intent_ids, turn_id, is_last, record_status)
        return {
            "attempt": _as_int(meta.get("attempt")),
            "source": _display_source(meta.get("source")),
            "turn_id": turn_id,
            "status": status,
            # Lead 集成反馈：每条 attempt 直接给中文标签，前端优先用它显示。
            "status_label": ATTEMPT_STATUS_LABELS.get(status, status),
            "reason": reason,
            "started_at": entry.get("created_at") or "",
        }

    def _attempt_status(
        self,
        entry: Mapping[str, Any],
        intent_ids: Sequence[str],
        turn_id: str,
        is_last: bool,
        record_status: str,
    ) -> tuple[str, str]:
        if is_last:
            # 最近一次尝试按这一轮自己的台账定性：Turn 还在跑 → running/queued；
            # 台账已终态 → 只有真完成才算 completed；台账说失败/停止 → failed。
            # 台账缺失时才退回记录级状态（那是「真实记录能给的最好答案」）。
            journal = self.journal.get(turn_id)
            journal_status = str(journal["status"] or "") if journal is not None else ""
            journal_reason = _human_reason(journal["reason"]) if journal is not None else ""
            if journal_status == "queued":
                return STATUS_QUEUED, ""
            if journal_status == "running":
                return STATUS_RUNNING, ""
            if journal_status in ("failed", "unavailable"):
                return STATUS_FAILED, journal_reason or self._record_failure_reason(intent_ids)
            if journal_status in ("cancelled", "interrupted"):
                return STATUS_FAILED, journal_reason or "这一轮被停止"
            if journal_status == "incomplete":
                return STATUS_FAILED, journal_reason or "这一轮没有合法结束标记"
            if journal_status == "completed":
                if all(
                    state is not None and state["status"] == STATUS_COMPLETED
                    for state in (self._intent_state(intent_id) for intent_id in intent_ids)
                ):
                    return STATUS_COMPLETED, ""
                failure_reason = journal_reason or self._record_failure_reason(intent_ids)
                if record_status in (STATUS_FAILED, STATUS_PARTIAL) and failure_reason:
                    return STATUS_FAILED, failure_reason
                if failure_reason:
                    # 这一轮结束但意图没完成，且台账里有真实失败依据（例如正在重试）
                    return STATUS_FAILED, failure_reason
                return STATUS_UNKNOWN, "本轮结束但还没有完成这些意图"
            reason = (
                self._record_failure_reason(intent_ids)
                if record_status in (STATUS_FAILED, STATUS_PARTIAL)
                else ""
            )
            if record_status in STATUS_LABELS:
                return record_status, reason
            return STATUS_UNKNOWN, ""
        journal = self.journal.get(turn_id)
        journal_status = str(journal["status"] or "") if journal is not None else ""
        journal_reason = _human_reason(journal["reason"]) if journal is not None else ""
        if journal_status in ("failed", "unavailable"):
            return STATUS_FAILED, journal_reason
        if journal_status in ("cancelled", "interrupted"):
            return STATUS_FAILED, journal_reason or "这一轮被停止"
        if journal_status == "incomplete":
            return STATUS_FAILED, journal_reason or "这一轮没有合法结束标记"
        if journal_status == "queued":
            return STATUS_QUEUED, ""
        if journal_status == "running":
            return STATUS_RUNNING, ""
        # 后面还有尝试 → 这个更早的尝试没有完成本次记录要做的事（契约示例即 failed）。
        reason = journal_reason or self._record_failure_reason(intent_ids)
        return STATUS_FAILED, reason or "本轮没有完成全部意图"

    def _record_failure_reason(self, intent_ids: Sequence[str]) -> str:
        for intent_id in intent_ids:
            state = self._intent_state(intent_id)
            if state is not None and state["status"] in (STATUS_FAILED, STATUS_PARTIAL):
                if state["failure_reason"]:
                    return state["failure_reason"]
        for intent_id in intent_ids:
            for row in reversed(self.retries.get(intent_id, [])):
                reason = _human_reason(row["last_error"])
                if reason:
                    return reason
        for intent_id in intent_ids:
            for row in reversed(self.executions.get(intent_id, [])):
                reason = _human_reason(row["error"])
                if reason:
                    return reason
        return ""


# ---------------------------------------------------------------------------
# 小工具
# ---------------------------------------------------------------------------


def _placeholders(values: Sequence[Any]) -> str:
    return ", ".join("?" for _ in values) if values else "NULL"


def _chunks(values: Sequence[Any], size: int) -> Iterable[Sequence[Any]]:
    """把 IN 查询的参数分片，避免撞上 SQLite 的变量上限。"""
    for start in range(0, len(values), max(1, int(size))):
        yield values[start : start + size]


def _query(
    conn: sqlite3.Connection, sql: str, params: Sequence[Any] = ()
) -> list[sqlite3.Row]:
    """只读批量查询；表缺列 / 旧库缺表时如实降级为空（不阻断消息返回）。"""
    try:
        return list(conn.execute(sql, tuple(params)).fetchall())
    except sqlite3.Error as exc:
        logger.warning("intent execution query degraded: %s", exc)
        return []


def _by_id(rows: Iterable[sqlite3.Row]) -> dict[str, sqlite3.Row]:
    out: dict[str, sqlite3.Row] = {}
    for row in rows:
        try:
            out[str(row["id"])] = row
        except (KeyError, IndexError):  # pragma: no cover - 防御性
            continue
    return out


def _as_int(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _as_int_or_none(value: Any) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _display_source(source: Any) -> str:
    text = str(source or "").strip()
    if not text:
        return ""
    return DISPLAY_SOURCES.get(text, "")


def _versions(value: Any) -> dict[str, int]:
    if not isinstance(value, Mapping):
        return {}
    out: dict[str, int] = {}
    for key, item in value.items():
        try:
            out[str(key)] = int(item)
        except (TypeError, ValueError):
            out[str(key)] = 0
    return out


def _title_snapshot_entries(
    value: Sequence[Mapping[Any, Any]] | Mapping[Any, Any] | None,
) -> list[dict[str, str]]:
    """名称快照归一成 [{"id": ..., "title": ...}]（空名称 / 重复 id 直接丢弃）。"""
    if isinstance(value, Mapping):
        candidates: list[Any] = [
            {"id": key, "title": title} for key, title in value.items()
        ]
    else:
        candidates = list(value or [])
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    for item in candidates:
        if not isinstance(item, Mapping):
            continue
        intent_id = str(item.get("id") or "").strip()
        title = str(item.get("title") or "").strip()
        if not intent_id or not title or intent_id in seen:
            continue
        seen.add(intent_id)
        out.append({"id": intent_id, "title": title})
    return out


def _title_snapshot(meta: Mapping[str, Any]) -> dict[str, str]:
    """一条消息 raw 里的名称快照（id → title）；旧记录没有这个键时返回空 dict。"""
    return {
        entry["id"]: entry["title"]
        for entry in _title_snapshot_entries(meta.get("intent_titles"))
    }


def _record_title(
    intents: Sequence[Mapping[str, Any]], intent_ids: Sequence[str]
) -> str:
    """记录级标题：沿用上一轮口径（首个真实名称 / 另有 N 项），但名称取自快照优先项。"""
    titles = [
        str(item.get("title") or "") for item in intents if str(item.get("title") or "")
    ]
    if titles:
        return titles[0] if len(titles) == 1 else (
            f"{titles[0]}（另有 {len(titles) - 1} 项）"
        )
    return "意图记录缺失" if intent_ids else "互动意图执行记录"


def _human_reason(value: Any) -> str:
    """内部错误码翻成人话；未知内部码不上界面（不伪造原因）。"""
    text = str(value or "").strip()
    if not text:
        return ""
    label = _REASON_LABELS.get(text)
    if label:
        return label
    if _INTERNAL_CODE.match(text):
        return ""
    return text


def _intent_status(row: sqlite3.Row, claim: sqlite3.Row | None) -> str:
    """单条意图的 7 档展示状态（只依据真实状态 / 认领记录）。

    顺序有讲究：completed 是终态、真实完成不会被「还在收尾的认领」盖掉；
    其余状态下，活跃认领（active）才是「正在处理 / 正在重试」的最新事实 ——
    重试一轮跑起来时意图行仍停在 failed / paused，不能因此显示成处理失败。
    """
    status = str(row["status"] or "")
    if status == "completed":
        return STATUS_COMPLETED
    claim_status = str(claim["status"] or "") if claim is not None else ""
    if claim_status == "active":
        return STATUS_RUNNING
    if status == "running":
        return STATUS_RUNNING
    if claim_status == "claiming":
        return STATUS_QUEUED
    if status == "partially_completed":
        return STATUS_PARTIAL
    if status in ("failed", "cancelled", "rejected", "paused"):
        return STATUS_FAILED
    if status == "approved":
        return STATUS_CONFIRMED
    return STATUS_UNKNOWN


def _ledger_applied(
    conn: sqlite3.Connection, intent_id: Any
) -> dict[str, list[str]] | None:
    """只读回退（R5）：权威账本 board_operations 里该意图已 applied 的创建操作。

    为什么需要：确认→board 工具路径只写 board_operations、不写
    board_intents.applied；结果入口按「真实结果对象」派生，不能因此丢失。
    只统计真实创建出来的对象（result 载荷由 board_tools 的写工具生成）：
    create_card → result.card_id / result.card.id；group_cards →
    result.created_group_id（加入已有分组不算新对象）；add_link →
    result.link_id 且 result.created 为真（已存在的关系不算新对象）。
    旧库没有 board_operations 表 / 读取失败 → _query 已降级为空，按「没有结果」处理。
    返回 None 表示账本里没有真实创建操作（调用方保持原有的 none 语义）。
    """
    text = str(intent_id or "").strip()
    if not text:
        return None
    rows = _query(
        conn,
        "SELECT action, result FROM board_operations"
        " WHERE intent_id = ? AND status = 'applied'",
        (text,),
    )
    cards: list[str] = []
    groups: list[str] = []
    links: list[str] = []
    for row in rows:
        action = str(row["action"] or "")
        payload = models.loads(row["result"], {})
        if not isinstance(payload, Mapping):
            payload = {}
        if action == "create_card":
            card = payload.get("card") if isinstance(payload.get("card"), Mapping) else {}
            card_id = str(payload.get("card_id") or card.get("id") or "").strip()
            if card_id:
                cards.append(card_id)
        elif action == "group_cards":
            group_id = str(payload.get("created_group_id") or "").strip()
            if group_id:
                groups.append(group_id)
        elif action == "add_link":
            link_id = str(payload.get("link_id") or "").strip()
            if link_id and payload.get("created"):
                links.append(link_id)
    if not (cards or groups or links):
        return None
    return {
        "cardIds": sorted(set(cards)),
        "groupIds": sorted(set(groups)),
        "linkIds": sorted(set(links)),
    }


def _counts(value: Any) -> dict[str, int]:
    data = value if isinstance(value, Mapping) else {}
    return {
        "cards": len([item for item in data.get("cardIds") or [] if str(item)]),
        "groups": len([item for item in data.get("groupIds") or [] if str(item)]),
        "links": len([item for item in data.get("linkIds") or [] if str(item)]),
    }


def _merge_counts(base: Mapping[str, int], extra: Mapping[str, int]) -> dict[str, int]:
    return {
        key: max(int(base.get(key) or 0), int(extra.get(key) or 0))
        for key in ("cards", "groups", "links")
    }


def _result_label(counts: Mapping[str, int]) -> str:
    parts: list[str] = []
    if counts.get("cards"):
        parts.append(f"{counts['cards']} 张卡片")
    if counts.get("groups"):
        parts.append(f"{counts['groups']} 个分组")
    if counts.get("links"):
        parts.append(f"{counts['links']} 条关系")
    return "板面结果：" + "、".join(parts) if parts else "板面结果"


def _unknown_view(meta: Mapping[str, Any]) -> dict[str, Any]:
    """降级对象：读取派生失败时如实给 unknown（不猜状态、不隐藏消息）。"""
    key = str(meta.get("record_key") or "")
    ids = [str(item) for item in meta.get("intent_ids") or [] if str(item).strip()]
    snapshot = _title_snapshot(meta)
    return {
        "record_key": key,
        "record_head": True,
        "title": "意图执行记录（暂时无法核对）",
        "status": STATUS_UNKNOWN,
        "status_label": STATUS_LABELS[STATUS_UNKNOWN],
        "scope": {
            "board_name": "",
            "intent_titles": [snapshot[intent_id] for intent_id in ids if intent_id in snapshot],
            "source": _display_source(meta.get("source")),
        },
        "intents": [
            {
                "id": intent_id,
                "title": snapshot.get(intent_id) or "（意图记录已不存在）",
                "status": STATUS_UNKNOWN,
                "status_label": STATUS_LABELS[STATUS_UNKNOWN],
                "attempts": 0,
                "failure_reason": "",
                "result_ref": None,
            }
            for intent_id in ids
        ],
        "attempts": [],
        "result_entry": None,
        "authorization_versions": _versions(meta.get("authorization_versions")),
        "diagnostics": {
            "board_id": str(meta.get("board_id") or ""),
            "submission_id": str(meta.get("submission_id") or ""),
            "intent_ids": ids,
            "turn_ids": [str(meta.get("turn_id") or "")] if meta.get("turn_id") else [],
            "record_key": key,
        },
        "verified": False,
        "verified_note": "读取意图执行记录失败，无法核对真实状态。",
    }
