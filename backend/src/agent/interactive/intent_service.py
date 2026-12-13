# -*- coding: utf-8 -*-
"""阶段三 B：意图 / 授权 / 权威操作账本 / 完成核对服务（契约 §13.4）。

边界：

* 本模块不调用模型、不生成正文；只做程序可校验的意图、授权、账本与完成核对；
* 板面对象写入由 board_tools + board_store.write_board_cas 完成，本模块保证
  「意图状态 / 授权快照 / 操作账本」与板面写入在同一事务里；
* 视图字段为 C 的 API 读取面（snake_case，字段名按 Lead/C 备案冻结）；
* operation_key 幂等：同意图内相同 key + 相同请求 hash 返回原结果（replayed），
  不同请求返回 conflict；账本由程序写，模型漏列 key 不能掩盖未完成。

状态机（tool_models.INTENT_STATUSES）：proposed / awaiting_confirmation / approved /
running / paused / completed / partially_completed / failed / cancelled / rejected。
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import sqlite3
from typing import Any, Iterable, Mapping

from agent.interactive import board_store, models, tool_models
from agent.storage.db import transaction

logger = logging.getLogger(__name__)

# -- 状态 / 动作 ------------------------------------------------------------

STATUS_PROPOSED = "proposed"
STATUS_AWAITING = "awaiting_confirmation"
STATUS_APPROVED = "approved"
STATUS_RUNNING = "running"
STATUS_PAUSED = "paused"
STATUS_COMPLETED = "completed"
STATUS_PARTIALLY_COMPLETED = "partially_completed"
STATUS_FAILED = "failed"
STATUS_CANCELLED = "cancelled"
STATUS_REJECTED = "rejected"

CONFIRMABLE_STATUSES = (STATUS_PROPOSED, STATUS_AWAITING)
FINISHABLE_STATUSES = (
    STATUS_APPROVED,
    STATUS_RUNNING,
    STATUS_PARTIALLY_COMPLETED,
    STATUS_FAILED,
)
EXECUTABLE_STATUSES = (STATUS_APPROVED, STATUS_RUNNING)
CONFLICT_BLOCKING_STATUSES = (
    STATUS_APPROVED,
    STATUS_RUNNING,
    STATUS_PAUSED,
    STATUS_COMPLETED,
    STATUS_PARTIALLY_COMPLETED,
)
TERMINAL_STATUSES = (STATUS_COMPLETED, STATUS_CANCELLED, STATUS_REJECTED)

OP_PENDING = "pending"
OP_RUNNING = "running"
OP_APPLIED = "applied"
OP_FAILED = "failed"
OP_CONFLICT = "conflict"

#: 完成核对结果 → outcome 对应意图终态。
FINISH_OUTCOMES = {
    "completed": STATUS_COMPLETED,
    "partially_completed": STATUS_PARTIALLY_COMPLETED,
    "failed": STATUS_FAILED,
}

_JSON_COLUMNS = ("preview", "impact", "depends_on", "conflicts_with", "material_refs",
                 "progress", "applied", "revert", "operations", "basis", "scope",
                 "authorization")

AUTHORIZATION_SOURCE = "explicit_user_confirmation"

# -- 自动 / 手动重试（Phase 3 契约 §6.3） -----------------------------------

#: 自动重试上限（首次失败不算自动次数；最多三次自动尝试）。
RETRY_LIMIT = 3
#: 重试系列状态：pending（等待自动）/ running（已认领一次尝试）/ exhausted（自动用尽）
#: / stopped（不可恢复或用户停止）/ completed（意图已完成）。
RETRY_STATUSES = ("pending", "running", "exhausted", "stopped", "completed")

#: 不可恢复原因：这些不是「反复执行就能解决」的临时故障，不自动重试。
#: 判定只用于**是否自动重试**，不改变真实错误文本与意图状态。
NON_RETRYABLE_MARKERS = (
    "no_credential",
    "缺少凭据",
    "credential",
    "authorization",
    "授权",
    "approval",
    "审批",
    "等待",
    "waiting",
    "用户拒绝",
    "rejected",
    "材料撤回",
    "material",
    "conflict",
    "冲突",
    "budget",
    "预算",
    "cancelled",
    "取消",
    "user_stopped",
    "权限",
    "permission",
    "invalid_status",
    "late_completion",
)


# -- 基础工具 ---------------------------------------------------------------


def _now() -> str:
    return models.now_iso()


def _dumps(value: Any) -> str:
    return models.dumps(value)


def _loads(text: Any, default: Any) -> Any:
    return models.loads(text, default)


def _row_value(row: sqlite3.Row, key: str, default: Any = None) -> Any:
    try:
        value = row[key]
    except (IndexError, KeyError):
        return default
    return default if value is None else value


def _get_row(conn: sqlite3.Connection, intent_id: str) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM board_intents WHERE id = ?", (str(intent_id),)
    ).fetchone()


def _board_exists(conn: sqlite3.Connection, board_id: str) -> bool:
    row = conn.execute("SELECT 1 FROM boards WHERE id = ?", (str(board_id),)).fetchone()
    return row is not None


def _extend(conn: sqlite3.Connection, board_id: str) -> list[sqlite3.Row]:
    return list(
        conn.execute(
            "SELECT * FROM board_intents WHERE board_id = ? ORDER BY rowid",
            (str(board_id),),
        ).fetchall()
    )


def _fail(code: str, message: str, *, status: str = "failed", data: dict | None = None) -> dict:
    payload = {"ok": False, "code": code, "status": status, "error": str(message)}
    if data:
        payload.update(data)
    return payload


def _validate_model(model: type, payload: Any) -> tuple[Any, str | None]:
    try:
        return model.model_validate(payload), None
    except Exception as exc:  # noqa: BLE001 - pydantic 错误转成可读字段错误
        return None, str(exc)[:800]


def _spec_from_any(value: Any) -> Any:
    if isinstance(value, tool_models.IntentSpec):
        return value
    return tool_models.IntentSpec.model_validate(value)


def _scope_payload(spec: Any) -> dict[str, Any]:
    return spec.scope.model_dump(mode="json")


def _spec_payload(spec: Any) -> dict[str, Any]:
    return spec.model_dump(mode="json")


def _refs_payload(refs: Iterable[Any]) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    for ref in refs or []:
        if isinstance(ref, tool_models.DependencyRef):
            out.append({"kind": ref.kind, "value": ref.value})
        elif isinstance(ref, dict):
            out.append({"kind": str(ref.get("kind") or ""), "value": str(ref.get("value") or "")})
    return out


def _display_payload(spec: Any) -> dict[str, Any]:
    """意图落点（display 列）的持久化形状。

    * 未提供 position：`{}`（与旧行为相同，前端按既有规则摆放）；
    * relative：`{"kind": "relative", "relative_to": <卡 id>, "side": ..., "gap": ...}`；
    * absolute：`{"kind": "absolute", "x": ..., "y": ...}`。

    显示位置不属于材料/授权语义：只写 display 列，不推进 version 或授权快照。
    """
    position = getattr(spec, "position", None)
    if position is None:
        return {}
    if str(getattr(position, "kind", "")) == "relative":
        gap = getattr(position, "gap", None)
        return {
            "kind": "relative",
            "relative_to": str(getattr(position, "relative_to", "") or ""),
            "side": str(getattr(position, "side", "") or "right"),
            "gap": float(24.0 if gap is None else gap),
        }
    return {
        "kind": "absolute",
        "x": float(getattr(position, "x")),
        "y": float(getattr(position, "y")),
    }


# -- 意图视图 ---------------------------------------------------------------


def _operations(conn: sqlite3.Connection, intent_id: str) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM board_operations WHERE intent_id = ? ORDER BY created_at, id",
        (str(intent_id),),
    ).fetchall()
    return [_operation_row(row) for row in rows]


def _operation_row(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "operation_id": str(row["id"]),
        "board_id": str(row["board_id"]),
        "intent_id": str(row["intent_id"]),
        "operation_key": str(row["operation_key"]),
        "request_hash": str(row["request_hash"] or ""),
        "action": str(row["action"]),
        "status": str(row["status"]),
        "before": _loads(row["before"], {}),
        "after": _loads(row["after"], {}),
        "result": _loads(row["result"], {}),
        "created_at": str(row["created_at"]),
        "updated_at": str(row["updated_at"]),
    }


def _operation_summary(operations: list[dict[str, Any]]) -> dict[str, int]:
    summary = {OP_APPLIED: 0, OP_RUNNING: 0, OP_PENDING: 0, OP_FAILED: 0, OP_CONFLICT: 0}
    for operation in operations:
        status = operation["status"]
        if status in summary:
            summary[status] += 1
    return summary


#: 一条意图的账本最多给模型看多少条操作（最近的 N 条；账本本身仍全量保存在库里）。
LEDGER_VIEW_LIMIT = 30


def _operation_ledger_entry(operation: dict[str, Any]) -> dict[str, Any]:
    """账本里一条操作的模型可见形状（不含 after / result 全文，避免重复塞上下文）。"""
    result = operation.get("result") if isinstance(operation.get("result"), dict) else {}
    result_id = ""
    for name in ("card_id", "group_id", "link_id", "result_id", "id"):
        value = result.get(name) if isinstance(result, dict) else None
        if value:
            result_id = str(value)
            break
    return {
        "operation_key": str(operation["operation_key"]),
        "operation_id": str(operation["operation_id"]),
        "action": str(operation["action"]),
        "status": str(operation["status"]),
        "result_id": result_id,
        "updated_at": str(operation["updated_at"]),
    }


def operation_ledger(conn: sqlite3.Connection, intent_id: str) -> list[dict[str, Any]]:
    """意图的操作账本（键 / 动作 / 状态 / 结果 id），给 board_inspect 与完成核对用。

    真实故障（2026-12-10）：恢复后的续作轮看不到历史已应用操作的 operation_key，
    board_finish_intent 只能猜键 -> unknown_operation_keys；重新执行又被额度挡住，
    意图永久停在 approved（前端一直显示「已确认（等待执行）」，已生成的卡片与意图卡 /
    详情同时存在）。账本的真实键必须让模型读到，否则「写已应用、轮已结束」的意图无法收口。
    """
    operations = _operations(conn, str(intent_id))
    if not operations:
        return []
    return [_operation_ledger_entry(operation) for operation in operations[-LEDGER_VIEW_LIMIT:]]


def _authorization_valid(row: sqlite3.Row) -> bool:
    authorization = _loads(_row_value(row, "authorization", "{}"), {})
    if not isinstance(authorization, dict) or not authorization:
        return False
    if str(row["status"]) not in (
        STATUS_APPROVED,
        STATUS_RUNNING,
        STATUS_PAUSED,
        STATUS_PARTIALLY_COMPLETED,
        STATUS_FAILED,
    ):
        return False
    try:
        version = int(authorization.get("version") or 0)
    except (TypeError, ValueError):
        return False
    return version == int(_row_value(row, "version", 1) or 1)


# -- 授权失效事实（#27） ------------------------------------------------------
#
# 需求：#27 只有**原授权因范围变化确实失效**时才显示「需重新确认」，并给出真实变更；
# 首次未授权只能是「待确认」，不能用时间 / 版本变化冒充范围变化。
#
# 判定口径：当前无有效授权，且历史版本里确实写过非空授权快照 → 曾经被授权过、
# 之后被实质更新作废。历史快照与当前行逐字段比较，产出可直接展示的中文差异；
# 没有可核对差异时返回 []（宁可不显示，也不编造）。

#: 历史授权快照的扫描上限（只取「最近一条非空授权」；正常意图版本很少，足够用）。
_AUTHORIZATION_HISTORY_SCAN = 200


def _authorization_snapshot(conn: sqlite3.Connection, intent_id: str) -> tuple[dict[str, Any], dict[str, Any]] | None:
    """该意图最近一条**非空**授权快照 (authorization, payload)；从未授权 → None。

    为什么查历史：实质更新（目标 / 范围 / 依赖 / 冲突变化）会把当前行的
    row.authorization 清空，单看当前行无法区分「从未授权」与「原授权失效」。
    历史表里的旧授权快照是「原授权确实存在过」的唯一证据；读不到就返回 None
    （不拿版本号 / 时间 / 状态变化冒充授权事实）。
    """
    try:
        rows = conn.execute(
            "SELECT authorization, payload FROM board_intent_versions WHERE intent_id = ?"
            " ORDER BY version DESC, created_at DESC, rowid DESC LIMIT ?",
            (str(intent_id), _AUTHORIZATION_HISTORY_SCAN),
        ).fetchall()
    except sqlite3.Error:
        return None
    for row in rows:
        authorization = _loads(row["authorization"], {})
        if isinstance(authorization, dict) and authorization:
            payload = _loads(row["payload"], {})
            return authorization, payload if isinstance(payload, dict) else {}
    return None


def _ids_of(value: Any) -> list[str]:
    if not isinstance(value, (list, tuple)):
        return []
    return [str(item) for item in value if str(item).strip()]


def _count_change(line: str, unit: str, old: list[str], new: list[str]) -> str | None:
    if old == new:
        return None
    if len(old) != len(new):
        return f"{line}：{len(old)} {unit} → {len(new)} {unit}"
    return f"{line}：集合已变化（仍为 {len(new)} {unit}）"


def _list_change(line: str, old: list[str], new: list[str]) -> str | None:
    if set(old) == set(new):
        return None
    def show(values: list[str]) -> str:
        return "、".join(sorted(set(values))) if values else "（无）"
    return f"{line}：{show(old)} → {show(new)}"


def _number_change(line: str, old: int, new: int) -> str | None:
    if old == new:
        return None
    return f"{line}：{old} → {new}"


def _short(value: Any, limit: int = 60) -> str:
    text = " ".join(str(value or "").split())
    if not text:
        return "（空）"
    return text if len(text) <= limit else text[:limit] + "…"


def _int_of(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _authorization_changes(
    conn: sqlite3.Connection,
    row: sqlite3.Row,
    *,
    snapshot: tuple[dict[str, Any], dict[str, Any]] | None = None,
) -> list[str]:
    """原授权快照与当前意图之间的**真实**差异（可直接展示）；没有事实时返回 []。"""
    history = snapshot if snapshot is not None else _authorization_snapshot(conn, str(row["id"]))
    if history is None:
        return []
    authorization, payload = history
    changes: list[str] = []

    # 1) 目标 / 预期：历史快照的版本 payload 里有当时的目标语义。
    goal = _short(row["goal"])
    if payload and str(payload.get("goal") or "").strip() and _short(payload.get("goal")) != goal:
        changes.append(f"目标：{_short(payload.get('goal'))} → {goal}")
    expected = _short(row["expected"])
    if payload and str(payload.get("expected") or "").strip() and _short(payload.get("expected")) != expected:
        changes.append(f"预期：{_short(payload.get('expected'))} → {expected}")

    # 2) 结构化范围：读取 / 写入 / 分组 / 允许动作 / 新建上限。
    old_scope = authorization.get("scope") if isinstance(authorization.get("scope"), dict) else {}
    new_scope = _loads(_row_value(row, "scope", "{}"), {})
    if not isinstance(new_scope, dict):
        new_scope = {}
    for line, key, unit in (
        ("读取范围", "read_card_ids", "张卡"),
        ("写入范围", "write_card_ids", "张卡"),
        ("涉及分组", "group_ids", "个组"),
    ):
        text = _count_change(line, unit, _ids_of(old_scope.get(key)), _ids_of(new_scope.get(key)))
        if text:
            changes.append(text)
    text = _list_change("允许动作", _ids_of(old_scope.get("allowed_actions")), _ids_of(new_scope.get("allowed_actions")))
    if text:
        changes.append(text)
    for line, key in (
        ("新建卡片上限", "max_new_cards"),
        ("新建分组上限", "max_new_groups"),
        ("新建关系上限", "max_new_links"),
    ):
        text = _number_change(line, _int_of(old_scope.get(key)), _int_of(new_scope.get(key)))
        if text:
            changes.append(text)

    # 3) 依据（引用的正式卡片集合）。
    old_basis = _ids_of([item.get("card_id") for item in (payload.get("basis") or []) if isinstance(item, dict)])
    new_basis = _ids_of([item.get("card_id") for item in (_loads(_row_value(row, "basis", "[]"), []) or []) if isinstance(item, dict)])
    text = _count_change("依据卡片", "张", old_basis, new_basis)
    if text:
        changes.append(text)

    # 4) 依赖 / 冲突：数量或身份变化。
    for line, key in (("依赖项", "depends_on"), ("冲突项", "conflicts_with")):
        text = _count_change(
            line,
            "项",
            _ids_of(authorization.get(key)),
            _ids_of(_loads(_row_value(row, key, "[]"), [])),
        )
        if text:
            changes.append(text)

    if not changes:
        # 只有版本号不同、拿不出任何语义差异时不冒充「范围变化」。
        return []
    old_version = _int_of(authorization.get("version"))
    current_version = int(_row_value(row, "version", 1) or 1)
    if old_version and old_version != current_version:
        changes.append(f"授权版本 v{old_version} → 当前 v{current_version}")
    return changes


def _authorization_facts(conn: sqlite3.Connection, row: sqlite3.Row) -> tuple[bool, list[str]]:
    """(authorization_invalidated, authorization_changes)：当前行是否「原授权已失效」。"""
    if _authorization_valid(row):
        return False, []
    snapshot = _authorization_snapshot(conn, str(row["id"]))
    if snapshot is None:
        return False, []
    return True, _authorization_changes(conn, row, snapshot=snapshot)


#: relative 锚点允许的方向（与 tool_models.Position 的 side 枚举同源）。
_RELATIVE_SIDES: tuple[str, ...] = ("right", "left", "below", "above")
#: 前端拖拽写入 `{x, y}` 之外的 relative 锚点默认间距。
_DEFAULT_ANCHOR_GAP = 24.0


def _display_and_anchor(raw: Any) -> tuple[dict[str, float] | None, dict[str, Any] | None]:
    """解析 display 列 → (display, anchor)，两者互斥；损坏 / 未知形状一律 None。

    * 有限数 `{x, y}`（前端拖拽写入，以及 absolute 提案）：display = 点，anchor = None；
    * `kind == relative`：display = None，anchor = {card_id, side, gap}；
    * 其余（空 / 损坏 / 未知 kind）：两者都 None，不猜坐标。
    """
    if not isinstance(raw, dict) or not raw:
        return None, None
    try:
        x = float(raw.get("x"))
        y = float(raw.get("y"))
    except (TypeError, ValueError):
        x = y = None
    if x is not None and y is not None and math.isfinite(x) and math.isfinite(y):
        return {"x": x, "y": y}, None
    if str(raw.get("kind") or "") == "relative":
        relative_to = str(raw.get("relative_to") or "").strip()
        if not relative_to:
            return None, None
        side = str(raw.get("side") or "right")
        if side not in _RELATIVE_SIDES:
            side = "right"
        try:
            gap = float(24.0 if raw.get("gap") is None else raw.get("gap"))
        except (TypeError, ValueError):
            gap = _DEFAULT_ANCHOR_GAP
        if not math.isfinite(gap) or gap < 0:
            gap = _DEFAULT_ANCHOR_GAP
        return None, {"card_id": relative_to, "side": side, "gap": gap}
    return None, None


def _intent_view(conn: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
    intent_id = str(row["id"])
    operations = _operations(conn, intent_id)
    conflicts = []
    for raw in _loads(row["conflicts_with"], []) or []:
        other = _get_row(conn, str(raw))
        conflicts.append(
            {
                "intent_id": str(raw),
                "status": str(other["status"]) if other is not None else "missing",
            }
        )
    version = int(_row_value(row, "version", 1) or 1)
    authorization = _loads(_row_value(row, "authorization", "{}"), {})
    authorization_invalidated, authorization_changes = _authorization_facts(conn, row)
    raw_display = _loads(_row_value(row, "display", "{}"), {})
    display, anchor = _display_and_anchor(raw_display)
    return {
        "intent_id": intent_id,
        "board_id": str(row["board_id"]),
        "client_ref": str(_row_value(row, "client_ref", "") or ""),
        "submission_id": row["submission_id"],
        "version": version,
        "status": str(row["status"]),
        "title": str(row["title"] or ""),
        "goal": str(_row_value(row, "goal", "") or ""),
        "expected": str(_row_value(row, "expected", "") or ""),
        "basis": [
            dict(item)
            for item in _loads(_row_value(row, "basis", []), [])
            if isinstance(item, dict)
        ],
        "scope": _loads(_row_value(row, "scope", "{}"), {}),
        "depends_on": [str(item) for item in _loads(row["depends_on"], []) or []],
        "conflicts_with": [str(item) for item in _loads(row["conflicts_with"], []) or []],
        "conflicts": conflicts,
        "authorization": authorization,
        "authorization_valid": _authorization_valid(row),
        # #27：只在「曾有非空授权快照、现在失效」时为 true；从未授权保持 false。
        # authorization_changes 是原授权与当前意图的真实差异（没有事实时 []）。
        "authorization_invalidated": authorization_invalidated,
        "authorization_changes": authorization_changes,
        "outcome": str(_row_value(row, "outcome", "") or ""),
        "summary": str(row["summary"] or ""),
        "attempt": int(_row_value(row, "attempt", 0) or 0),
        "display": display,
        # 意图提案给出的相对锚点（前端把意图卡放在依据卡旁边）；拖拽覆盖后为 None。
        "anchor": anchor,
        "retry": retry_state(conn, intent_id),
        "operations_summary": _operation_summary(operations),
        "created_at": str(row["created_at"]),
        "updated_at": str(row["updated_at"]),
        "finished_at": _row_value(row, "finished_at", None),
    }


# -- 版本 / 授权快照记录 -----------------------------------------------------


def _record_version(
    conn: sqlite3.Connection, row: sqlite3.Row, *, authorization: dict | None = None
) -> None:
    version = int(_row_value(row, "version", 1) or 1)
    payload = _intent_view(conn, row)
    if authorization is None:
        authorization = _loads(_row_value(row, "authorization", "{}"), {})
    # 同一版本只保留第一份 payload（提案当时的快照），但**授权快照必须补写**：
    # 确认动作常常发生在提案的同一版本（v1），INSERT OR IGNORE 会把确认时写下的
    # 授权快照静默丢掉 —— 之后「实质更新使原授权失效」就再也拿不到证据，
    # 前端无法区分「从未授权」与「原授权被范围变化作废」（#27）。
    # 因此同 (intent_id, version) 冲突时只补非空 authorization，不改 payload / created_at。
    conn.execute(
        "INSERT INTO board_intent_versions"
        " (intent_id, version, payload, authorization, created_at)"
        " VALUES (?, ?, ?, ?, ?)"
        " ON CONFLICT(intent_id, version) DO UPDATE SET"
        " authorization = CASE"
        "   WHEN excluded.authorization <> '{}' THEN excluded.authorization"
        "   ELSE board_intent_versions.authorization END",
        (str(row["id"]), version, _dumps(payload), _dumps(authorization), _now()),
    )



# -- 重试系列（持久化；服务端调度；Phase 3 §6.3） ----------------------------


#: 重试表的 JSON / 数值列（读写都走同一份映射，便于单测核对）。

_RETRY_COLUMNS = (
    "id", "series_id", "board_id", "submission_id", "intent_id",
    "authorization_version", "attempts", "manual_attempts", "retry_limit", "status",
    "last_error", "next_action", "retryable", "turn_id",
    "final_notified_at", "exhausted_at", "created_at", "updated_at",
)


def retry_reason_is_recoverable(reason: Any) -> bool:
    """只有临时故障才允许自动重试；授权/审批/等待/冲突/预算/取消不重试。"""
    text = str(reason or "").strip().lower()
    if not text:
        return True
    return not any(marker.lower() in text for marker in NON_RETRYABLE_MARKERS)


def _retry_row(conn: sqlite3.Connection, series_id: str) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM board_intent_retries WHERE series_id = ?", (str(series_id),)
    ).fetchone()


def _latest_retry_row(conn: sqlite3.Connection, intent_id: str) -> sqlite3.Row | None:
    try:
        return conn.execute(
            "SELECT * FROM board_intent_retries WHERE intent_id = ?"
            " ORDER BY created_at DESC, rowid DESC LIMIT 1",
            (str(intent_id),),
        ).fetchone()
    except sqlite3.Error:
        return None


def _retry_view(row: sqlite3.Row | None) -> dict[str, Any] | None:
    if row is None:
        return None
    return {
        "series_id": str(row["series_id"]),
        "intent_id": str(row["intent_id"]),
        "board_id": str(row["board_id"]),
        "submission_id": str(row["submission_id"] or ""),
        "authorization_version": int(row["authorization_version"] or 0),
        "attempts": int(row["attempts"] or 0),
        "manual_attempts": int(row["manual_attempts"] or 0),
        "limit": int(row["retry_limit"] or RETRY_LIMIT),
        "status": str(row["status"]),
        "last_error": str(row["last_error"] or ""),
        "next_action": str(row["next_action"] or ""),
        "retryable": bool(row["retryable"]),
        "turn_id": str(row["turn_id"] or ""),
        "final_notified_at": row["final_notified_at"],
        "exhausted_at": row["exhausted_at"],
        "created_at": str(row["created_at"]),
        "updated_at": str(row["updated_at"]),
    }


def retry_state(conn: sqlite3.Connection, intent_id: str) -> dict[str, Any] | None:
    """只读：一条意图最近的重试系列（API / IntentView.retry 共用的稳定形状）。"""
    try:
        return _retry_view(_latest_retry_row(conn, intent_id))
    except sqlite3.Error:
        return None


def _authorization_version_of(row: sqlite3.Row) -> int:
    authorization = _loads(_row_value(row, "authorization", "{}"), {})
    try:
        return int((authorization or {}).get("version") or 0)
    except (TypeError, ValueError):
        return 0


def record_retry_failure(
    conn: sqlite3.Connection,
    *,
    board_id: str,
    intent_ids: Iterable[str],
    reason: Any,
    submission_id: str | None = None,
    authorization_version: int | None = None,
    turn_id: str | None = None,
    retryable: bool | None = None,
) -> list[dict[str, Any]]:
    """记录一次真实失败；首次失败不占自动次数，耗尽/不可恢复只记录一次最终说明。

    只写重试台账，不启动 Turn（由服务端调度器决定是否安排下一次自动尝试）。

    """
    board = str(board_id or "").strip()
    ids = [str(item) for item in intent_ids or [] if str(item).strip()]
    if not board or not ids:
        return []
    text = str(reason or "").strip()[:1000]
    recoverable = retry_reason_is_recoverable(text) if retryable is None else bool(retryable)
    stamp = _now()
    out: list[dict[str, Any]] = []
    with transaction(conn):
        for intent_id in dict.fromkeys(ids):
            row = _get_row(conn, intent_id)
            if row is None or str(row["board_id"]) != board:
                continue
            auth_version = int(
                authorization_version
                if authorization_version is not None
                else _authorization_version_of(row),
            )
            existing = conn.execute(
                "SELECT * FROM board_intent_retries WHERE intent_id = ?"
                " AND authorization_version = ?"
                " ORDER BY created_at DESC, rowid DESC LIMIT 1",
                (intent_id, auth_version),
            ).fetchone()
            if existing is None:
                series_id = models.new_id("rty")
                status = "pending" if recoverable else "stopped"
                conn.execute(
                    "INSERT INTO board_intent_retries"
                    " (id, series_id, board_id, submission_id, intent_id,"
                    "  authorization_version, attempts, manual_attempts, retry_limit, status,"
                    "  last_error, next_action, retryable, turn_id,"
                    "  final_notified_at, exhausted_at, created_at, updated_at)"
                    " VALUES (?, ?, ?, ?, ?, ?, 0, 0, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        models.new_id("rt"),
                        series_id,
                        board,
                        str(submission_id or row["submission_id"] or ""),
                        intent_id,
                        auth_version,
                        RETRY_LIMIT,
                        status,
                        text,
                        "auto" if recoverable else "manual",
                        1 if recoverable else 0,
                        str(turn_id or ""),
                        stamp if not recoverable else None,
                        stamp if not recoverable else None,
                        stamp,
                        stamp,
                    ),
                )
            else:
                attempts = int(existing["attempts"] or 0)
                exhausted = (not recoverable) or attempts >= int(existing["retry_limit"] or RETRY_LIMIT)
                status = (
                    "stopped"
                    if not recoverable
                    else ("exhausted" if exhausted else "pending")
                )
                conn.execute(
                    "UPDATE board_intent_retries SET status = ?, last_error = ?,"
                    " retryable = ?, next_action = ?, turn_id = ?,"
                    " final_notified_at = COALESCE(final_notified_at, ?),"
                    " exhausted_at = COALESCE(exhausted_at, ?), updated_at = ?"
                    " WHERE series_id = ?",
                    (
                        status,
                        text,
                        1 if recoverable else 0,
                        "auto" if recoverable and not exhausted else "manual",
                        str(turn_id or ""),
                        stamp if exhausted else None,
                        stamp if exhausted else None,
                        stamp,
                        str(existing["series_id"]),
                    ),
                )
            out.append(retry_state(conn, intent_id) or {})
    return out


def list_retry_series(
    conn: sqlite3.Connection, *, board_id: str = "", intent_id: str = ""
) -> list[dict[str, Any]]:
    """只读列出重试系列：板面视图 / 单意图视图共用同一稳定形状。"""
    try:
        if intent_id:
            row = _latest_retry_row(conn, str(intent_id))
            view = _retry_view(row)
            return [view] if view else []
        rows = conn.execute(
            "SELECT * FROM board_intent_retries WHERE board_id = ?"
            " ORDER BY updated_at DESC, created_at DESC LIMIT 100",
            (str(board_id),),
        ).fetchall()
        return [view for row in rows if (view := _retry_view(row)) is not None]
    except sqlite3.Error:
        return []


def set_intent_display(
    conn: sqlite3.Connection,
    *,
    board_id: str,
    intent_id: str,
    x: float,
    y: float,
) -> dict[str, Any]:
    """保存意图虚拟层的显示位置：按 intent_id 绑定，不改 goal / version / 授权。"""
    row = _get_row(conn, intent_id)
    if row is None or str(row["board_id"]) != str(board_id):
        return _fail("intent_not_found", "意图不存在", status="not_found")
    if not math.isfinite(x) or not math.isfinite(y):
        return _fail("invalid_display", "位置必须是有限数")
    payload = {"x": round(float(x), 3), "y": round(float(y), 3)}
    try:
        with transaction(conn):
            # 显示位置不属于材料语义：不推进 version / updated_at / 授权快照
            conn.execute(
                "UPDATE board_intents SET display = ? WHERE id = ?",
                (_dumps(payload), str(intent_id)),
            )
    except sqlite3.Error as exc:
        return _fail("display_save_failed", f"位置未保存：{exc}")
    return {"ok": True, "intent_id": str(intent_id), "display": payload}


def pending_auto_retries(
    conn: sqlite3.Connection,
    *,
    board_id: str,
    intent_ids: Iterable[str] | None = None,
) -> list[dict[str, Any]]:
    """等待自动重试、且没有活跃 Turn 的系列（新的在前；有界）。"""
    board = str(board_id or "").strip()
    if not board:
        return []
    # 只自动重试**仍可执行**的意图：paused / cancelled / rejected / completed 不再
    # 自动开轮（真实故障：意图已暂停后自动重试仍继续排队，每轮必然失败并烧掉模型调用，
    # 用户看到「连续 7 次续作全部失败」）。手动重试同样在 start_interactive_turn
    # 里被拒绝并给出真实原因。
    rows = conn.execute(
        "SELECT retries.* FROM board_intent_retries AS retries"
        " JOIN board_intents AS intents ON intents.id = retries.intent_id"
        " WHERE retries.board_id = ?"
        " AND retries.retryable = 1 AND retries.status = 'pending'"
        " AND retries.attempts < retries.retry_limit"
        " AND retries.next_action = 'auto'"
        " AND intents.status IN ('approved', 'running', 'partially_completed', 'failed')"
        " ORDER BY retries.updated_at, retries.created_at LIMIT 50",
        (board,),
    ).fetchall()
    wanted = {str(item) for item in (intent_ids or []) if str(item).strip()}
    out: list[dict[str, Any]] = []
    for row in rows:
        intent_id = str(row["intent_id"])
        if wanted and intent_id not in wanted:
            continue
        active = conn.execute(
            "SELECT turn_id, status FROM board_intent_turns"
            " WHERE intent_id = ? AND status = 'active' LIMIT 1",
            (intent_id,),
        ).fetchone()
        if active is not None:
            continue
        out.append(_retry_view(row) or {})
    return out


def claim_auto_retry(conn: sqlite3.Connection, series_id: str) -> dict[str, Any]:
    """服务端调度：原子认领一次自动重试；失败时如实返回原因，不伪造次数。"""
    with transaction(conn):
        row = _retry_row(conn, series_id)
        if row is None:
            return _fail("retry_not_found", "重试系列不存在", status="not_found")
        status = str(row["status"])
        attempts = int(row["attempts"] or 0)
        limit = int(row["retry_limit"] or RETRY_LIMIT)
        if not bool(row["retryable"]):
            return _fail("retry_not_recoverable", "该失败原因不可自动重试", status="stopped")
        if status in ("exhausted", "stopped", "completed"):
            return _fail("retry_closed", f"重试系列状态为 {status}，不再自动重试", status=status)
        if attempts >= limit:
            conn.execute(
                "UPDATE board_intent_retries SET status = 'exhausted',"
                " next_action = 'manual', exhausted_at = COALESCE(exhausted_at, ?),"
                " final_notified_at = COALESCE(final_notified_at, ?), updated_at = ?"
                " WHERE series_id = ?",
                (_now(), _now(), _now(), str(series_id)),
            )
            return _fail("retry_exhausted", "自动重试次数已用尽", status="exhausted")
        attempt = attempts + 1
        conn.execute(
            "UPDATE board_intent_retries SET attempts = ?, status = 'running',"
            " next_action = 'manual', updated_at = ? WHERE series_id = ?",
            (attempt, _now(), str(series_id)),
        )
    return {
        "ok": True,
        "series_id": str(series_id),
        "intent_id": str(row["intent_id"]),
        "board_id": str(row["board_id"]),
        "submission_id": str(row["submission_id"] or ""),
        "attempt": attempt,
        "limit": limit,
        "authorization_version": int(row["authorization_version"] or 0),
        "retry": retry_state(conn, str(row["intent_id"])),
    }


def claim_manual_retry(conn: sqlite3.Connection, intent_id: str) -> dict[str, Any]:
    """用户点击一次恢复 / 重试：只累计一次手动尝试，不重置自动次数。"""
    with transaction(conn):
        row = _latest_retry_row(conn, intent_id)
        stamp = _now()
        if row is None:
            intent = _get_row(conn, intent_id)
            if intent is None:
                return _fail("intent_not_found", "意图不存在", status="not_found")
            series_id = models.new_id("rty")
            conn.execute(
                "INSERT INTO board_intent_retries"
                " (id, series_id, board_id, submission_id, intent_id,"
                "  authorization_version, attempts, manual_attempts, retry_limit, status,"
                "  last_error, next_action, retryable, turn_id,"
                "  final_notified_at, exhausted_at, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?, 0, 1, ?, 'running', '', 'manual', 1, '', NULL, NULL, ?, ?)",
                (
                    models.new_id("rt"), series_id, str(intent["board_id"]),
                    str(intent["submission_id"] or ""), str(intent_id),
                    _authorization_version_of(intent), RETRY_LIMIT, stamp, stamp,
                ),
            )
        else:
            conn.execute(
                "UPDATE board_intent_retries SET manual_attempts = manual_attempts + 1,"
                " status = 'running', next_action = 'manual', updated_at = ?"
                " WHERE series_id = ?",
                (stamp, str(row["series_id"])),
            )
    return {"ok": True, "intent_id": str(intent_id), "retry": retry_state(conn, intent_id)}


def release_retry(conn: sqlite3.Connection, series_id: str, *, status: str, reason: str = "") -> dict[str, Any]:
    """Turn 结束 / 启动失败时结算重试系列（只写真实事实，不推测成功）。"""
    if status not in RETRY_STATUSES:
        status = "stopped"
    stamp = _now()
    with transaction(conn):
        row = _retry_row(conn, series_id)
        if row is None:
            return _fail("retry_not_found", "重试系列不存在", status="not_found")
        exhausted = status == "exhausted"
        conn.execute(
            "UPDATE board_intent_retries SET status = ?, last_error = CASE WHEN ? = '' THEN last_error ELSE ? END,"
            " next_action = ?, exhausted_at = COALESCE(exhausted_at, ?),"
            " final_notified_at = COALESCE(final_notified_at, ?), updated_at = ?"
            " WHERE series_id = ?",
            (
                status,
                str(reason or ""),
                str(reason or "")[:1000],
                "manual" if status in ("exhausted", "stopped", "completed") else "auto",
                stamp if exhausted else None,
                stamp if status in ("exhausted", "stopped") else None,
                stamp,
                str(series_id),
            ),
        )
    return {"ok": True, "series_id": str(series_id), "status": status, "retry": _retry_view(_retry_row(conn, series_id))}



def set_retry_turn(conn: sqlite3.Connection, series_id: str, turn_id: str) -> None:
    """把自动重试认领到的真实 Turn id 写回系列（供重启后对账 / 调试）。"""
    if not str(turn_id or "").strip():
        return
    with transaction(conn):
        conn.execute(
            "UPDATE board_intent_retries SET turn_id = ?, updated_at = ? WHERE series_id = ?",
            (str(turn_id), _now(), str(series_id)),
        )

def complete_retries_for_intents(conn: sqlite3.Connection, intent_ids: Iterable[str]) -> list[str]:
    """意图完成时关闭对应重试系列（只关未完成的；不伪造成功）。"""
    closed: list[str] = []
    with transaction(conn):
        for intent_id in dict.fromkeys(str(item) for item in intent_ids or [] if str(item).strip()):
            row = _latest_retry_row(conn, intent_id)
            if row is None or str(row["status"]) in ("completed",):
                continue
            conn.execute(
                "UPDATE board_intent_retries SET status = 'completed', next_action = 'manual',"
                " updated_at = ? WHERE series_id = ?",
                (_now(), str(row["series_id"])),
            )
            closed.append(str(intent_id))
    return closed


def _update_row(conn: sqlite3.Connection, intent_id: str, **fields: Any) -> None:
    fields.setdefault("updated_at", _now())
    assignments: list[str] = []
    values: list[Any] = []
    for key, value in fields.items():
        assignments.append(f"{key} = ?")
        values.append(_dumps(value) if key in _JSON_COLUMNS else value)
    values.append(str(intent_id))
    conn.execute(
        f"UPDATE board_intents SET {', '.join(assignments)} WHERE id = ?", values
    )


# -- 范围 / 依据 / 依赖 / 冲突校验 ------------------------------------------


def _board_state(conn: sqlite3.Connection, board_id: str) -> dict:
    return board_store.current_state(conn, board_id)


def _visible_card_ids(state: dict) -> set[str]:
    return {
        str(card["id"])
        for card in models.selectable_cards(state)
        if isinstance(card, dict) and card.get("id")
    }


def _live_group_ids(state: dict) -> set[str]:
    return {
        str(group["id"])
        for group in state.get("groups") or []
        if isinstance(group, dict) and group.get("id") and not group.get("deleted")
    }


def _card_version(state: dict, card_id: str) -> int | None:
    for card in state.get("cards") or []:
        if isinstance(card, dict) and str(card.get("id")) == str(card_id):
            try:
                return int(card.get("version", 1) or 1)
            except (TypeError, ValueError):
                return 1
    return None


def _validate_scope(conn: sqlite3.Connection, board_id: str, scope: dict[str, Any]) -> str | None:
    """授权范围必须引用真实、当前可见的对象；不把查看许可当编辑许可。"""
    state = _board_state(conn, board_id)
    visible = _visible_card_ids(state)
    groups = _live_group_ids(state)
    for key in ("read_card_ids", "write_card_ids"):
        for raw in scope.get(key) or []:
            card_id = str(raw)
            if card_id not in visible:
                return f"{key} 里的卡片不可见或不存在：{card_id}"
    for raw in scope.get("group_ids") or []:
        if str(raw) not in groups:
            return f"group_ids 里的分组不存在：{raw}"
    actions = [str(action) for action in scope.get("allowed_actions") or []]
    unknown = [action for action in actions if action not in tool_models.ALLOWED_BOARD_ACTIONS]
    if unknown:
        return "allowed_actions 不在契约枚举内：" + ", ".join(unknown[:5])
    return None


def _validate_basis(conn: sqlite3.Connection, board_id: str, spec: Any) -> str | None:
    state = _board_state(conn, board_id)
    visible = _visible_card_ids(state)
    for ref in spec.basis or []:
        card_id = str(ref.card_id)
        if card_id not in visible:
            return f"依据卡片不可见或不存在：{card_id}"
        actual = _card_version(state, card_id)
        if actual is not None and int(ref.version) != int(actual):
            return f"依据卡片版本已变化：{card_id} 期望 v{ref.version}，当前 v{actual}"
    return None


def _edge_targets(conn: sqlite3.Connection, board_id: str, refs: Iterable[Any], *, kind: str) -> tuple[list[str], str | None]:
    out: list[str] = []
    for ref in refs or []:
        if ref.kind == "intent_id":
            row = _get_row(conn, ref.value)
            if row is None:
                return [], f"{kind} 引用的意图不存在：{ref.value}"
            if str(row["board_id"]) != str(board_id):
                return [], f"{kind} 引用了其他板面的意图：{ref.value}"
            target = str(row["id"])
        else:
            return [], f"{kind} 的 client_ref 只能在同一提案内解析：{ref.value}"
        if target not in out:
            out.append(target)
    return out, None


def _detect_cycle(conn: sqlite3.Connection, board_id: str, new_edges: dict[str, list[str]]) -> str | None:
    """依赖图（含本次新增边）做环检测；返回环路径或 None。"""
    graph: dict[str, list[str]] = {}
    for row in _extend(conn, board_id):
        graph[str(row["id"])] = [str(x) for x in _loads(row["depends_on"], []) or []]
    for intent_id, deps in new_edges.items():
        graph[str(intent_id)] = list(deps)
    for node in graph:
        seen: set[str] = set()
        stack = [(node, [node])]
        while stack:
            current, path = stack.pop()
            if current in seen:
                continue
            seen.add(current)
            for dep in graph.get(current, []):
                if dep == node:
                    return " -> ".join(path + [dep])
                if dep not in graph:
                    continue
                stack.append((dep, path + [dep]))
    return None


def _normalize_conflicts(
    conn: sqlite3.Connection, board_id: str, intent_id: str, other_ids: Iterable[str]
) -> None:
    """冲突正规化：对称、去重、不自冲突（同一事务内写两侧）。"""
    targets = [str(item) for item in other_ids if str(item) != str(intent_id)]
    row = _get_row(conn, intent_id)
    if row is None:
        return
    current = [str(item) for item in _loads(row["conflicts_with"], []) or []]
    merged = list(dict.fromkeys([*current, *targets]))
    if merged != current:
        _update_row(conn, intent_id, conflicts_with=merged)
    for other_id in targets:
        other = _get_row(conn, other_id)
        if other is None or str(other["board_id"]) != str(board_id):
            continue
        theirs = [str(item) for item in _loads(other["conflicts_with"], []) or []]
        if str(intent_id) in theirs:
            continue
        theirs.append(str(intent_id))
        _update_row(conn, other_id, conflicts_with=theirs)


def _resolve_questions(
    conn: sqlite3.Connection, *, board_id: str, submission_id: str, question_ids: Iterable[str]
) -> list[str]:
    """把已经回答的问题从等待里解除；A 的持久化函数不可用时如实降级（不伪造）。"""
    ids = [str(item) for item in question_ids or [] if str(item).strip()]
    if not ids:
        return []
    try:
        from agent.interactive import submission as submission_mod

        resolver = getattr(submission_mod, "resolve_waiting", None)
        if callable(resolver):
            try:
                resolver(
                    conn,
                    board_id=board_id,
                    submission_id=submission_id,
                    question_ids=ids,
                )
            except TypeError:
                resolver(conn, submission_id=submission_id, question_ids=ids)
            return ids
    except Exception:  # noqa: BLE001 - A 的模块未就绪时只降级，不伪造已解除
        logger.debug("等待解除模块不可用：跳过 resolved_question_ids", exc_info=True)
        return []
    return []


def _waiting_items(conn: sqlite3.Connection, *, board_id: str, submission_id: str) -> list[dict[str, Any]] | None:
    """读取未解决等待；A 的 get_waiting 语义（None = 没有等待）。"""
    try:
        from agent.interactive import submission as submission_mod

        getter = getattr(submission_mod, "get_waiting", None)
        if not callable(getter):
            return None
        try:
            # 完成核对按整个板面判「无等待」（A 的 get_waiting 语义）。
            result = getter(conn, board_id=board_id)
        except TypeError:
            result = getter(conn, board_id, submission_id=submission_id)
        if isinstance(result, dict):
            items = result.get("items") or result.get("waiting") or []
        else:
            items = result or []
        return [dict(item) for item in items if isinstance(item, dict)]
    except Exception:  # noqa: BLE001
        return None


# -- 提案 / 更新 / 确认 ------------------------------------------------------


def _insert_intent(
    conn: sqlite3.Connection,
    *,
    board_id: str,
    submission_id: str,
    spec: Any,
    status: str,
    depends_on: list[str],
    conflicts_with: list[str],
) -> str:
    intent_id = models.new_id("i")
    stamp = _now()
    scope = _scope_payload(spec)
    display = _display_payload(spec)
    conn.execute(
        "INSERT INTO board_intents ("
        " id, board_id, submission_id, title, summary, status, preview, impact,"
        " depends_on, conflicts_with, conflict_key, material_refs, progress, applied,"
        " revert, reason, demo, created_at, updated_at, goal, expected, operations,"
        " basis, intent_key, understanding_id, client_ref, version, scope,"
        " authorization, outcome, attempt, finished_at, display"
        ") VALUES (?, ?, ?, ?, '', ?, '{}', '{}', ?, ?, '', '[]', '{}', '{}', '{}', '',"
        " 0, ?, ?, ?, ?, '[]', ?, '', '', ?, 1, ?, '{}', '', 0, NULL, ?)",
        (
            intent_id,
            board_id,
            submission_id,
            spec.title,
            status,
            _dumps(depends_on),
            _dumps(conflicts_with),
            stamp,
            stamp,
            spec.goal,
            spec.expected,
            _dumps([ref.model_dump(mode="json") for ref in spec.basis]),
            spec.client_ref,
            _dumps(scope),
            _dumps(display),
        ),
    )
    row = _get_row(conn, intent_id)
    assert row is not None
    _record_version(conn, row, authorization={})
    return intent_id


def _detect_cycle_graph(graph: Mapping[str, list[str]]) -> str | None:
    """纯依赖图环检测（节点：正式 id 或 client:xxx 占位）；返回环路径或 None。"""
    color: dict[str, int] = {}

    def visit(node: str, stack: list[str]) -> str | None:
        color[node] = 1
        stack.append(node)
        for dep in graph.get(node, []):
            if dep not in graph:
                continue
            state = color.get(dep, 0)
            if state == 1:
                index = stack.index(dep) if dep in stack else 0
                return " -> ".join(stack[index:] + [dep])
            if state == 0:
                found = visit(dep, stack)
                if found is not None:
                    return found
        stack.pop()
        color[node] = 2
        return None

    for node in list(graph.keys()):
        if color.get(node, 0) == 0:
            found = visit(node, [])
            if found is not None:
                return found
    return None


def propose_intents(
    conn: sqlite3.Connection,
    *,
    board_id: str,
    submission_id: str,
    intents: Iterable[Any],
    resolved_question_ids: Iterable[str] = (),
) -> dict[str, Any]:
    """为一次提交创建待确认意图（client_ref 只在本次提案内解析）。

    所有引用 / 范围 / 环校验都在**写库之前**完成：失败不会留下半截意图。
    """
    board_id = str(board_id or "").strip()
    submission_id = str(submission_id or "").strip()
    if not board_id or not _board_exists(conn, board_id):
        return _fail("board_not_found", "板面不存在")
    if not submission_id:
        return _fail("submission_required", "必须提供当前提交身份")
    submission = conn.execute(
        "SELECT board_id FROM board_submissions WHERE id = ?", (submission_id,)
    ).fetchone()
    if submission is None:
        return _fail("submission_not_found", "提交不存在")
    if str(submission["board_id"]) != board_id:
        return _fail("board_mismatch", "提交不属于这个板面")
    specs: list[Any] = []
    try:
        for value in intents:
            specs.append(_spec_from_any(value))
    except Exception as exc:  # noqa: BLE001
        return _fail("invalid_intent", f"意图参数不合法：{exc}")
    if not specs:
        return _fail("invalid_intent", "至少需要一个意图")
    client_refs = [spec.client_ref for spec in specs]
    if len(set(client_refs)) != len(client_refs):
        return _fail("duplicate_client_ref", "同一次提案里的 client_ref 必须唯一")
    board_rows = _extend(conn, board_id)
    existing_ids = {str(row["id"]) for row in board_rows}
    graph: dict[str, list[str]] = {
        str(row["id"]): [str(item) for item in _loads(row["depends_on"], []) or []]
        for row in board_rows
    }
    resolved_deps: dict[str, list[str]] = {}
    resolved_conflicts: dict[str, list[str]] = {}
    for spec in specs:
        scope_error = _validate_scope(conn, board_id, _scope_payload(spec))
        if scope_error is not None:
            return _fail("scope_invalid", scope_error)
        basis_error = _validate_basis(conn, board_id, spec)
        if basis_error is not None:
            return _fail("basis_invalid", basis_error)
        deps: list[str] = []
        for ref in spec.depends_on:
            if ref.kind == "client_ref":
                if ref.value not in client_refs or ref.value == spec.client_ref:
                    return _fail("dependency_invalid", f"依赖引用无效：{ref.value}")
                deps.append("client:" + ref.value)
            else:
                if ref.value not in existing_ids:
                    return _fail("dependency_invalid", f"依赖意图不存在：{ref.value}")
                deps.append(str(ref.value))
        conflicts: list[str] = []
        for ref in spec.conflicts_with:
            if ref.kind == "client_ref":
                if ref.value not in client_refs or ref.value == spec.client_ref:
                    return _fail("conflict_invalid", f"冲突引用无效：{ref.value}")
                conflicts.append("client:" + ref.value)
            else:
                if ref.value not in existing_ids:
                    return _fail("conflict_invalid", f"冲突意图不存在：{ref.value}")
                conflicts.append(str(ref.value))
        if any(dep == "client:" + spec.client_ref for dep in deps):
            return _fail("dependency_invalid", "意图不能依赖自己")
        resolved_deps[spec.client_ref] = list(dict.fromkeys(deps))
        resolved_conflicts[spec.client_ref] = list(dict.fromkeys(conflicts))
        graph["client:" + spec.client_ref] = resolved_deps[spec.client_ref]
    cycle = _detect_cycle_graph(graph)
    if cycle is not None:
        return _fail("dependency_cycle", f"依赖关系成环：{cycle}")
    try:
        with transaction(conn):
            created: dict[str, str] = {}
            for spec in specs:
                created[spec.client_ref] = _insert_intent(
                    conn,
                    board_id=board_id,
                    submission_id=submission_id,
                    spec=spec,
                    status=STATUS_AWAITING,
                    depends_on=[],
                    conflicts_with=[],
                )
            for spec in specs:
                intent_id = created[spec.client_ref]
                formal_deps = [
                    created[item.split(":", 1)[1]]
                    if item.startswith("client:")
                    else item
                    for item in resolved_deps[spec.client_ref]
                ]
                formal_conflicts = [
                    created[item.split(":", 1)[1]]
                    if item.startswith("client:")
                    else item
                    for item in resolved_conflicts[spec.client_ref]
                ]
                _update_row(
                    conn,
                    intent_id,
                    depends_on=formal_deps,
                    conflicts_with=formal_conflicts,
                )
            for spec in specs:
                intent_id = created[spec.client_ref]
                formal_conflicts = [
                    created[item.split(":", 1)[1]]
                    if item.startswith("client:")
                    else item
                    for item in resolved_conflicts[spec.client_ref]
                ]
                _normalize_conflicts(conn, board_id, intent_id, formal_conflicts)
            questions = _resolve_questions(
                conn,
                board_id=board_id,
                submission_id=submission_id,
                question_ids=resolved_question_ids,
            )
    except Exception as exc:  # noqa: BLE001
        logger.warning("propose_intents failed", exc_info=True)
        return _fail("proposal_failed", f"提案未保存：{exc}")
    views = []
    for spec in specs:
        row = _get_row(conn, created[spec.client_ref])
        if row is not None:
            views.append(_intent_view(conn, row))
    return {
        "ok": True,
        "board_id": board_id,
        "submission_id": submission_id,
        "intents": views,
        "resolved_question_ids": questions,
        "client_refs": dict(created),
    }


def _current_spec(row: sqlite3.Row) -> Any:
    """把数据库行还原成 IntentSpec（用于更新后的整体校验）。"""
    payload = {
        "client_ref": str(_row_value(row, "client_ref", "") or "i") or "i",
        "title": str(row["title"] or "意图"),
        "goal": str(_row_value(row, "goal", "") or "目标"),
        "expected": str(_row_value(row, "expected", "") or "预期"),
        "basis": [
            dict(item)
            for item in _loads(_row_value(row, "basis", []), [])
            if isinstance(item, dict)
        ],
        "scope": _loads(_row_value(row, "scope", "{}"), {}),
        "depends_on": [
            {"kind": "intent_id", "value": str(item)}
            for item in _loads(row["depends_on"], []) or []
        ],
        "conflicts_with": [
            {"kind": "intent_id", "value": str(item)}
            for item in _loads(row["conflicts_with"], []) or []
        ],
    }
    return tool_models.IntentSpec.model_validate(payload)


def update_intent(
    conn: sqlite3.Connection,
    *,
    board_id: str,
    intent_id: str,
    expected_version: int,
    changes: Mapping[str, Any],
    resolved_question_ids: Iterable[str] = (),
) -> dict[str, Any]:
    """按 expected_version 更新意图；实质变化使旧授权失效并回到待确认。"""
    board_id = str(board_id or "").strip()
    row = _get_row(conn, intent_id)
    if row is None:
        return _fail("intent_not_found", "意图不存在", status="not_found")
    if str(row["board_id"]) != board_id:
        return _fail("board_mismatch", "意图不属于这个板面")
    current_version = int(_row_value(row, "version", 1) or 1)
    if int(expected_version) != current_version:
        return _fail(
            "version_conflict",
            f"意图版本不符：期望 v{expected_version}，当前 v{current_version}",
            status="conflict",
            data={"current_version": current_version},
        )
    status = str(row["status"])
    if status in TERMINAL_STATUSES:
        return _fail("invalid_status", f"意图状态为 {status}，不能再修改")
    try:
        spec = _current_spec(row)
        spec_payload = spec.model_dump(mode="json")
        spec_payload.update({key: value for key, value in dict(changes or {}).items()})
        updated = tool_models.IntentSpec.model_validate(spec_payload)
    except Exception as exc:  # noqa: BLE001
        return _fail("invalid_changes", f"意图修改不合法：{exc}")
    scope_error = _validate_scope(conn, board_id, _scope_payload(updated))
    if scope_error is not None:
        return _fail("scope_invalid", scope_error)
    basis_error = _validate_basis(conn, board_id, updated)
    if basis_error is not None:
        return _fail("basis_invalid", basis_error)
    old_payload = _spec_payload(spec)
    new_payload = _spec_payload(updated)
    substantive_keys = ("goal", "expected", "basis", "scope", "depends_on", "conflicts_with")
    substantive = any(
        old_payload.get(key) != new_payload.get(key) for key in substantive_keys
    )
    dependency_error: str | None = None
    resolved_deps: list[str] = []
    for ref in updated.depends_on:
        if ref.kind == "client_ref":
            if ref.value != updated.client_ref:
                dependency_error = "更新时依赖只能使用已有 intent_id"
            continue
        target = _get_row(conn, ref.value)
        if target is None or str(target["board_id"]) != board_id:
            dependency_error = f"依赖意图不存在：{ref.value}"
            continue
        if str(target["id"]) == str(intent_id):
            dependency_error = "意图不能依赖自己"
            continue
        resolved_deps.append(str(target["id"]))
    if dependency_error is not None:
        return _fail("dependency_invalid", dependency_error)
    resolved_conflicts: list[str] = []
    for ref in updated.conflicts_with:
        if ref.kind == "client_ref":
            if ref.value != updated.client_ref:
                return _fail("conflict_invalid", "更新时冲突只能使用已有 intent_id")
            continue
        target = _get_row(conn, ref.value)
        if target is None or str(target["board_id"]) != board_id:
            return _fail("conflict_invalid", f"冲突意图不存在：{ref.value}")
        if str(target["id"]) != str(intent_id):
            resolved_conflicts.append(str(target["id"]))
    cycle = _detect_cycle(conn, board_id, {str(intent_id): resolved_deps})
    if cycle is not None:
        return _fail("dependency_cycle", f"依赖关系成环：{cycle}")
    try:
        with transaction(conn):
            new_version = current_version + 1
            if substantive:
                new_status = STATUS_AWAITING
                authorization: dict[str, Any] = {}
            else:
                # 非实质变化（例如只改标题）：保持原状态与授权有效性，仅推进版本。
                new_status = status
                authorization = _loads(_row_value(row, "authorization", "{}"), {})
                if isinstance(authorization, dict) and authorization:
                    authorization = dict(authorization)
                    authorization["version"] = new_version
            _update_row(
                conn,
                intent_id,
                title=updated.title,
                goal=updated.goal,
                expected=updated.expected,
                basis=[ref.model_dump(mode="json") for ref in updated.basis],
                scope=_scope_payload(updated),
                depends_on=resolved_deps,
                conflicts_with=resolved_conflicts,
                version=new_version,
                status=new_status,
                authorization=authorization,
            )
            _normalize_conflicts(conn, board_id, intent_id, resolved_conflicts)
            resolved_questions = _resolve_questions(
                conn,
                board_id=board_id,
                submission_id=str(row["submission_id"] or ""),
                question_ids=resolved_question_ids,
            )
            new_row = _get_row(conn, intent_id)
            if new_row is not None:
                _record_version(conn, new_row, authorization=authorization)
    except Exception as exc:  # noqa: BLE001
        logger.warning("update_intent failed", exc_info=True)
        return _fail("update_failed", f"意图更新未保存：{exc}")
    new_row = _get_row(conn, intent_id)
    return {
        "ok": True,
        "status": STATUS_AWAITING if substantive else str(new_row["status"]),
        "version": int(_row_value(new_row, "version", 1) or 1),
        "requires_confirmation": bool(substantive),
        "authorization_invalidated": bool(substantive),
        "resolved_question_ids": resolved_questions,
        "intent": _intent_view(conn, new_row),
    }


def confirm_intents(
    conn: sqlite3.Connection, *, board_id: str, intent_ids: Iterable[str]
) -> dict[str, Any]:
    """用户显式确认：写授权快照并进入 approved；门槛由 API / 前端负责。"""
    board_id = str(board_id or "").strip()
    ids = list(dict.fromkeys(str(item) for item in intent_ids or [] if str(item).strip()))
    if not ids:
        return _fail("intent_ids_required", "至少需要一个意图 id")
    if not _board_exists(conn, board_id):
        return _fail("board_not_found", "板面不存在")
    results: list[dict[str, Any]] = []
    approved: list[str] = []
    try:
        with transaction(conn):
            for intent_id in ids:
                row = _get_row(conn, intent_id)
                if row is None:
                    results.append({"intent_id": intent_id, "ok": False, "status": "missing", "reason": "意图不存在"})
                    continue
                if str(row["board_id"]) != board_id:
                    results.append({"intent_id": intent_id, "ok": False, "status": "board_mismatch", "reason": "意图不属于这个板面"})
                    continue
                status = str(row["status"])
                if status in (STATUS_APPROVED, STATUS_RUNNING):
                    results.append({"intent_id": intent_id, "ok": True, "status": status, "reason": "已确认"})
                    approved.append(intent_id)
                    continue
                if status not in CONFIRMABLE_STATUSES:
                    results.append(
                        {
                            "intent_id": intent_id,
                            "ok": False,
                            "status": status,
                            "reason": f"当前状态 {status} 不能确认",
                        }
                    )
                    continue
                conflicts = [
                    str(item)
                    for item in _loads(row["conflicts_with"], []) or []
                ]
                blocking = []
                for other_id in conflicts:
                    other = _get_row(conn, other_id)
                    if other is not None and str(other["status"]) in CONFLICT_BLOCKING_STATUSES:
                        blocking.append(other_id)
                if blocking:
                    results.append(
                        {
                            "intent_id": intent_id,
                            "ok": False,
                            "status": "conflict",
                            "reason": "与已确认的互不相容意图冲突：" + ", ".join(blocking[:3]),
                        }
                    )
                    continue
                authorization = {
                    "version": int(_row_value(row, "version", 1) or 1),
                    "scope": _loads(_row_value(row, "scope", "{}"), {}),
                    "depends_on": [str(item) for item in _loads(row["depends_on"], []) or []],
                    "conflicts_with": conflicts,
                    "confirmed_at": _now(),
                    "confirmed_by": "user",
                    "source": AUTHORIZATION_SOURCE,
                }
                _update_row(
                    conn,
                    intent_id,
                    status=STATUS_APPROVED,
                    authorization=authorization,
                )
                new_row = _get_row(conn, intent_id)
                if new_row is not None:
                    _record_version(conn, new_row, authorization=authorization)
                results.append(
                    {
                        "intent_id": intent_id,
                        "ok": True,
                        "status": STATUS_APPROVED,
                        "version": int(_row_value(new_row, "version", 1) or 1),
                        "requires_confirmation": False,
                    }
                )
                approved.append(intent_id)
    except Exception as exc:  # noqa: BLE001
        logger.warning("confirm_intents failed", exc_info=True)
        return _fail("confirm_failed", f"确认未保存：{exc}")
    return {
        "ok": all(item.get("ok") for item in results) if results else False,
        "board_id": board_id,
        "results": results,
        "confirmed": approved,
        "gate": "program_authorization_snapshot",
    }


# -- 读取视图 ---------------------------------------------------------------


def list_intents_view(conn: sqlite3.Connection, board_id: str) -> dict[str, Any]:
    board_id = str(board_id or "").strip()
    if not board_id or not _board_exists(conn, board_id):
        return {"board_id": board_id, "seq": None, "intents": [], "available": False}
    rows = _extend(conn, board_id)
    seq = board_store.saved_seq(conn, board_id)
    operations_summary: dict[str, int] = {
        OP_APPLIED: 0,
        OP_RUNNING: 0,
        OP_PENDING: 0,
        OP_FAILED: 0,
        OP_CONFLICT: 0,
    }
    for row in rows:
        summary = _operation_summary(_operations(conn, str(row["id"])))
        for key, value in summary.items():
            operations_summary[key] += value
    return {
        "board_id": board_id,
        "seq": seq,
        "intents": [_intent_view(conn, row) for row in rows],
        "operations": operations_summary,
        "available": True,
    }


def get_intent(conn: sqlite3.Connection, board_id: str, intent_id: str) -> dict[str, Any] | None:
    row = _get_row(conn, intent_id)
    if row is None or str(row["board_id"]) != str(board_id):
        return None
    return _intent_view(conn, row)


# -- #26：意图清单变化事件（虚线卡 / 任务数无需刷新即可同步） -------------------
#
# 只发「清单可能变了」这一条事实：涉及哪些 intent、每个 intent 的当前真实状态。
# 权威状态始终由 GET intent-views 读取；客户端按 intent_id 幂等应用，
# 重复投递 / 重连补发都不会生成重复卡（前端消费，本模块不改前端）。

async def publish_intents_changed(
    conn: sqlite3.Connection,
    *,
    board_id: str,
    submission_id: str = "",
    intent_ids: Iterable[str] = (),
    reason: str = "changed",
    board_version: int | None = None,
    cards_changed: bool = False,
) -> bool:
    """发布 EventType.INTERACTIVE_INTENTS_CHANGED；返回是否真的投递到总线。

    规则（与 lead / i-state 约定一致）：
    - 读不到 / 不属于本板面的 intent 不放进 statuses（不编造状态）；
    - 没有宿主应用或没有 SSE 总线（例如裸连接单测）时静默跳过、返回 False；
    - 通知失败只告警，绝不影响提案 / 确认 / 更新等主流程。

    #2（QIO 0.38）：板面内容写入提交成功后，同一个事件再带两个**可选**字段：
    - `board_version`：这次写入落库后的板面持久化版本（board_states.seq）；
      没有可靠版本时不填 —— 前端据此跳过旧事件，避免旧响应覆盖新板面；
    - `cards_changed`：这次写入是否可能改了板面卡片（成果卡等）。
    只增不改：旧客户端忽略这两个字段，行为不变。
    """
    ids = list(dict.fromkeys(str(item) for item in intent_ids or () if str(item).strip()))
    if not ids:
        return False
    try:
        from agent.api.events import EventType, make_event
        from agent.interactive import submission as submission_module

        owner = submission_module.background_owner_for(conn)
        bus = getattr(owner, "bus", None) if owner is not None else None
        if bus is None or not hasattr(bus, "publish"):
            return False
        board = str(board_id or "")
        statuses: dict[str, str] = {}
        for intent_id in ids:
            row = _get_row(conn, intent_id)
            if row is None or str(row["board_id"]) != board:
                continue
            statuses[intent_id] = str(row["status"])
        payload = {
            "board_id": board,
            "submission_id": str(submission_id or ""),
            "intent_ids": ids,
            "statuses": statuses,
            "reason": str(reason or "changed"),
        }
        if isinstance(board_version, int) and not isinstance(board_version, bool):
            payload["board_version"] = board_version
        if cards_changed:
            payload["cards_changed"] = True
        await bus.publish(make_event(EventType.INTERACTIVE_INTENTS_CHANGED, payload))
        return True
    except Exception:  # noqa: BLE001 - 通知是旁路，失败不影响主流程
        logger.warning("publish_intents_changed failed", exc_info=True)
        return False


# -- 操作账本 / 授权执行 -----------------------------------------------------


def _operation_for_key(conn: sqlite3.Connection, intent_id: str, operation_key: str) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM board_operations WHERE intent_id = ? AND operation_key = ?",
        (str(intent_id), str(operation_key)),
    ).fetchone()


def _scope_actions(scope: Mapping[str, Any]) -> set[str]:
    return {str(action) for action in scope.get("allowed_actions") or []}


def request_hash(payload: Any) -> str:
    """请求指纹：同一 operation_key 重试必须给出完全相同的请求。"""
    return hashlib.sha256(
        _dumps(payload if payload is not None else {}).encode("utf-8")
    ).hexdigest()


def authorize_operation(
    conn: sqlite3.Connection,
    *,
    board_id: str,
    intent_id: str,
    action: str,
    operation_key: str,
    request_payload: Any,
) -> dict[str, Any]:
    """工具写入前的授权 + 幂等检查（不写账本；账本由 begin_operation 写）。"""
    row = _get_row(conn, intent_id)
    if row is None:
        return _fail("intent_not_found", "意图不存在", status="not_found")
    if str(row["board_id"]) != str(board_id):
        return _fail("board_mismatch", "意图不属于这个板面")
    status = str(row["status"])
    if status == STATUS_AWAITING or status == STATUS_PROPOSED:
        return _fail(
            "awaiting_approval",
            "意图尚未获得用户确认，不能执行板面写入",
            status="awaiting_approval",
        )
    if status == STATUS_PAUSED:
        return _fail("intent_paused", "意图已暂停，不能执行新的写入", status="paused")
    if status in TERMINAL_STATUSES:
        return _fail("intent_finished", f"意图状态为 {status}，不能继续执行")
    if not _authorization_valid(row):
        return _fail(
            "authorization_stale",
            "旧授权已失效（意图范围已变化），需要用户重新确认",
            status="awaiting_approval",
        )
    authorization = _loads(_row_value(row, "authorization", "{}"), {})
    scope = authorization.get("scope") if isinstance(authorization, dict) else {}
    scope = scope if isinstance(scope, dict) else {}
    if str(action) not in _scope_actions(scope):
        return _fail(
            "scope_violation",
            f"动作 {action} 不在已确认的授权范围内",
            status="rejected",
        )
    existing = _operation_for_key(conn, intent_id, operation_key)
    fingerprint = request_hash(request_payload)
    if existing is not None:
        if str(existing["request_hash"] or "") != fingerprint:
            return _fail(
                "operation_key_conflict",
                "同一 operation_key 对应了不同请求：拒绝执行，未写板面",
                status="conflict",
                data={"operation_key": operation_key},
            )
        operation = _operation_row(existing)
        if operation["status"] == OP_APPLIED:
            return {
                "ok": True,
                "replayed": True,
                "operation": operation,
                "intent": _intent_view(conn, row),
                "authorization": authorization,
            }
        if operation["status"] in (OP_RUNNING, OP_PENDING):
            return _fail(
                "operation_in_progress",
                "同一操作仍在执行中，未重复写入",
                status="running",
                data={"operation_key": operation_key},
            )
    return {
        "ok": True,
        "replayed": False,
        "operation": None,
        "intent": _intent_view(conn, row),
        "authorization": authorization,
        "scope": scope,
        "request_hash": fingerprint,
    }


def begin_operation(
    conn: sqlite3.Connection,
    *,
    board_id: str,
    intent_id: str,
    action: str,
    operation_key: str,
    request_payload: Any,
    before: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """授权 + 幂等检查后写一条 running 账本（与后续板面写入同一事务）。"""
    authorized = authorize_operation(
        conn,
        board_id=board_id,
        intent_id=intent_id,
        action=action,
        operation_key=operation_key,
        request_payload=request_payload,
    )
    if not authorized.get("ok") or authorized.get("replayed"):
        return authorized
    row = _get_row(conn, intent_id)
    assert row is not None
    operation_id = models.new_id("bo")
    stamp = _now()
    conn.execute(
        "INSERT INTO board_operations"
        " (id, board_id, intent_id, operation_key, request_hash, action, status, before,"
        "  after, result, created_at, updated_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, '{}', '{}', ?, ?)",
        (
            operation_id,
            str(board_id),
            str(intent_id),
            str(operation_key),
            str(authorized.get("request_hash") or ""),
            str(action),
            OP_RUNNING,
            _dumps(dict(before or {})),
            stamp,
            stamp,
        ),
    )
    if str(row["status"]) != STATUS_RUNNING:
        _update_row(conn, intent_id, status=STATUS_RUNNING, attempt=int(_row_value(row, "attempt", 0) or 0) + 1)
    authorized["operation_id"] = operation_id
    authorized["replayed"] = False
    return authorized


def complete_operation(
    conn: sqlite3.Connection,
    operation_id: str,
    *,
    after: Mapping[str, Any] | None = None,
    result: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    row = conn.execute(
        "SELECT * FROM board_operations WHERE id = ?", (str(operation_id),)
    ).fetchone()
    if row is None:
        return _fail("operation_not_found", "操作记录不存在")
    conn.execute(
        "UPDATE board_operations SET status = ?, after = ?, result = ?, updated_at = ?"
        " WHERE id = ?",
        (
            OP_APPLIED,
            _dumps(dict(after or {})),
            _dumps(dict(result or {})),
            _now(),
            str(operation_id),
        ),
    )
    return {"ok": True, "operation": _operation_row(
        conn.execute("SELECT * FROM board_operations WHERE id = ?", (str(operation_id),)).fetchone()
    )}


def fail_operation(
    conn: sqlite3.Connection,
    operation_id: str,
    *,
    status: str = OP_FAILED,
    error: str = "",
    result: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    row = conn.execute(
        "SELECT * FROM board_operations WHERE id = ?", (str(operation_id),)
    ).fetchone()
    if row is None:
        return _fail("operation_not_found", "操作记录不存在")
    payload = dict(result or {})
    if error:
        payload.setdefault("error", str(error)[:2000])
    conn.execute(
        "UPDATE board_operations SET status = ?, result = ?, updated_at = ? WHERE id = ?",
        (str(status), _dumps(payload), _now(), str(operation_id)),
    )
    return {"ok": True}


def reconcile_applied_operations(
    conn: sqlite3.Connection,
    *,
    board_id: str,
    intent_id: str,
    reason: str = "",
    progress_text: str = "",
) -> dict[str, Any]:
    """轮次失败 / 被取消后，按 board_operations 已应用项对账意图（不重置额度）。

    真实故障：一轮已经真实写入（operation applied）之后才在收尾阶段失败，意图停在
    running / paused，finish_intent 没被调用 —— 授权额度按整个意图累计，已应用的写入
    把额度占住，之后每一轮都被 scope_limit 挡住，意图永久卡死。

    对账只记录**已经发生的事实**：

    - 只有真的存在 applied operation 才动（没有事实就不猜）；
    - 终态（completed / cancelled / rejected）不动：已结束的结论不能被对账覆盖；
    - paused 保持 paused（用户 / 系统有意暂停，不能被对账放行），只把已应用事实写进
      applied / progress / reason，等用户显式恢复后再 finish；
    - 其它可执行状态置 partially_completed（FINISHABLE）：下一轮可以按已应用账本
      调 finish_intent 收口；
    - **不改 version / authorization**：授权版本与 record_key 保持稳定（CAS 与防重复
      语义不变），额度仍按 applied 累计 —— 绝不重置。
    """
    row = _get_row(conn, str(intent_id))
    if row is None or str(row["board_id"]) != str(board_id or "").strip():
        return _fail("intent_not_found", "意图不存在或不属于这个板面", status="not_found")
    status = str(row["status"])
    if status in TERMINAL_STATUSES:
        return {"ok": False, "skipped": "terminal", "status": status}
    operations = _operations(conn, str(intent_id))
    applied = [operation for operation in operations if operation["status"] == OP_APPLIED]
    if not applied:
        return {"ok": False, "skipped": "no_applied_operations", "status": status}
    applied_payload = {
        "operations": [
            {
                "operation_key": operation["operation_key"],
                "action": operation["action"],
                "result_id": operation["operation_id"],
            }
            for operation in applied
        ],
        "reconciled_at": _now(),
    }
    target_status = STATUS_PAUSED if status == STATUS_PAUSED else STATUS_PARTIALLY_COMPLETED
    current_progress = _loads(_row_value(row, "progress", "{}"), {})
    private = {}
    if isinstance(current_progress, dict):
        private = {key: value for key, value in current_progress.items() if str(key).startswith("__")}
    # progress_text 允许调用方按真实语境说明（失败轮说「收尾时中断」，成功轮说
    # 「本轮已结束但还没收口」）；{applied} 由程序按真实条数替换，调用方不能编数。
    if progress_text:
        note = str(progress_text).replace("{applied}", str(len(applied)))
    else:
        note = (
            "已应用 %d 项写入；本轮执行在收尾时中断，未完成部分保留，恢复后可继续"
            % len(applied)
        )
    progress_payload: dict[str, Any] = {
        "done": len(applied),
        "total": max(len(operations), len(applied), 1),
        "text": note,
    }
    progress_payload.update(private)
    # _update_row 会按 _JSON_COLUMNS 统一序列化 JSON 列：这里给结构化对象，
    # 不能先 _dumps（否则双重编码，读出来是字符串而不是对象）。
    patch: dict[str, Any] = {
        "applied": applied_payload,
        "progress": progress_payload,
    }
    if target_status != status:
        patch["status"] = target_status
    # 新增输出路径：原因先过 redact（错误文本可能夹带凭据），再落库；paused 不覆盖
    # 用户 / 系统给出的暂停原因（那才是用户该看到的解释），只把已应用事实写进 progress。
    text = str(reason or "").strip()
    if text and target_status != STATUS_PAUSED:
        try:
            from agent.trace.redact import sanitize_error_text

            text = sanitize_error_text(text)
        except Exception:  # noqa: BLE001 - 打码失败宁可不写原因，也不写未打码原文
            text = ""
        if text:
            patch["reason"] = text[:1000]
    try:
        with transaction(conn):
            _update_row(conn, str(intent_id), **patch)
    except Exception as exc:  # noqa: BLE001 - 对账失败如实返回，不假装已对账
        return _fail("reconcile_failed", f"已应用写入对账未保存：{exc}")
    return {
        "ok": True,
        "intent_id": str(intent_id),
        "status": target_status,
        "applied": len(applied),
        "operations": _operation_summary(operations),
    }


def _intent_has_active_turn(conn: sqlite3.Connection, intent_id: str) -> bool:
    """意图当前是否被一个活跃 Turn 认领（自愈前必须确认没有正在跑的执行）。"""
    try:
        from agent.interactive import submission as submission_module
    except Exception:  # noqa: BLE001 - 拿不到执行接线时按「有活跃轮」处理（保守不动）
        return True
    try:
        return submission_module.active_intent_turn(conn, str(intent_id)) is not None
    except Exception:  # noqa: BLE001
        return True


def reconcile_stalled_applied_intents(
    conn: sqlite3.Connection, *, board_id: str
) -> list[dict[str, Any]]:
    """读取清单 / 视图前的自愈：轮已结束、意图还停在 approved/running、账本已有 applied。

    真实故障（2026-12-10 预览库）：成果卡早已写进板面（board_operations applied），但
    那一轮收尾崩了（dict 无 mode，已修）；恢复后的重试又被额度挡住、finish_intent 猜错键
    被拒，轮次 completed 而意图仍是 approved —— 前端如实显示「已确认（等待执行）」，
    已生成的成果卡与意图卡 / 详情同时存在，再点确认只会重复一轮。

    这里只把**已经发生的事实**记回意图（partially_completed + 「本轮已结束、尚未收口」的
    progress），不伪造完成、不重置额度；有活跃 Turn 的意图一律不动（避免打断真实执行）。
    返回真正被对账的意图结果（调用方只用于日志，不改变只读响应形状）。
    """
    board = str(board_id or "").strip()
    if not board:
        return []
    try:
        rows = conn.execute(
            "SELECT id FROM board_intents WHERE board_id = ? AND status IN (?, ?)",
            (board, STATUS_APPROVED, STATUS_RUNNING),
        ).fetchall()
    except sqlite3.Error:
        return []
    reconciled: list[dict[str, Any]] = []
    for row in rows:
        intent_id = str(row["id"])
        if _intent_has_active_turn(conn, intent_id):
            continue
        try:
            result = reconcile_applied_operations(
                conn,
                board_id=board,
                intent_id=intent_id,
                reason="turn_ended_without_completion",
                progress_text=(
                    "本轮已结束，已应用 {applied} 项写入但还没有收口"
                    "（结果在板面上，可按账本 finish_intent）"
                ),
            )
        except Exception:  # noqa: BLE001 - 单条自愈失败不影响其它意图 / 只读响应
            logger.warning(
                "reconcile stalled intent failed intent=%s", intent_id, exc_info=True
            )
            continue
        if result.get("ok"):
            reconciled.append(result)
    return reconciled


def new_objects_used(conn: sqlite3.Connection, intent_id: str) -> dict[str, int]:
    """创建数量按整个意图累计（跨续作 / 重试不重置，幂等重放不重复计数）。"""
    used = {"cards": 0, "groups": 0, "links": 0}
    for operation in _operations(conn, str(intent_id)):
        if operation["status"] != OP_APPLIED:
            continue
        action = operation["action"]
        result = operation["result"] if isinstance(operation["result"], dict) else {}
        if action == "create_card":
            used["cards"] += 1
        elif action == "group_cards" and result.get("created_group_id"):
            used["groups"] += 1
        elif action == "add_link" and result.get("created"):
            used["links"] += 1
    return used


# -- 完成核对 ---------------------------------------------------------------


def _dependency_states(conn: sqlite3.Connection, row: sqlite3.Row) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for raw in _loads(row["depends_on"], []) or []:
        other = _get_row(conn, str(raw))
        out.append(
            {
                "intent_id": str(raw),
                "status": str(other["status"]) if other is not None else "missing",
            }
        )
    return out


def finish_intent(
    conn: sqlite3.Connection,
    *,
    board_id: str,
    intent_id: str,
    expected_version: int,
    outcome: str,
    summary: str,
    operation_keys: Iterable[str],
) -> dict[str, Any]:
    """事务内核对授权 / 账本 / 依赖 / 等待 / 冲突后声明本次尝试结果。"""
    board_id = str(board_id or "").strip()
    row = _get_row(conn, intent_id)
    if row is None:
        return _fail("intent_not_found", "意图不存在", status="not_found")
    if str(row["board_id"]) != board_id:
        return _fail("board_mismatch", "意图不属于这个板面")
    version = int(_row_value(row, "version", 1) or 1)
    if int(expected_version) != version:
        return _fail(
            "version_conflict",
            f"意图版本不符：期望 v{expected_version}，当前 v{version}（可能有新尝试或用户修改）",
            status="conflict",
            data={"current_version": version},
        )
    status = str(row["status"])
    if status in (STATUS_CANCELLED, STATUS_PAUSED, STATUS_COMPLETED):
        return _fail(
            "late_completion",
            f"意图状态已是 {status}：迟到完成不能覆盖取消 / 暂停 / 已完成",
            status="conflict",
        )
    if status in (STATUS_PROPOSED, STATUS_AWAITING):
        return _fail("awaiting_approval", "意图尚未确认，不能声明完成", status="awaiting_approval")
    if status not in FINISHABLE_STATUSES:
        return _fail("invalid_status", f"意图状态 {status} 不能声明完成")
    if outcome not in FINISH_OUTCOMES:
        return _fail("invalid_outcome", f"outcome 不合法：{outcome}")
    if not _authorization_valid(row):
        return _fail(
            "authorization_stale",
            "当前授权无效（意图版本已变化），需要在确认后重新执行",
            status="awaiting_approval",
        )
    provided_keys = [str(item) for item in operation_keys or [] if str(item).strip()]
    if len(provided_keys) != len(set(provided_keys)):
        return _fail("invalid_operation_keys", "operation_keys 不得重复")
    operations = _operations(conn, intent_id)
    unfinished = [
        operation
        for operation in operations
        if operation["status"] in (OP_PENDING, OP_RUNNING)
    ]
    applied = {
        operation["operation_key"]: operation
        for operation in operations
        if operation["status"] == OP_APPLIED
    }
    missing_keys = [key for key in applied if key not in provided_keys]
    unknown_keys = [key for key in provided_keys if key not in applied]
    applied_keys = list(applied)
    if unknown_keys:
        # 真实故障（2026-12-10）：模型拿不到账本键，只能猜（猜成 i_...:create_dinner_card:v1，
        # 真实键是 sub_...:i_...:create-dinner-card-v1）-> 完成核对永远失败 -> 意图停在
        # approved、结果卡与意图卡同时存在。错误必须把真实键交还给模型，让它同一轮内改用。
        hint = (
            "；账本里已应用的操作键：" + ", ".join(applied_keys[:10])
            if applied_keys
            else "；这个意图还没有已应用的操作"
        )
        return _fail(
            "unknown_operation_keys",
            "operation_keys 引用了账本里不存在的操作："
            + ", ".join(unknown_keys[:5])
            + hint,
            status="conflict",
            data={
                "unknown_operation_keys": unknown_keys[:10],
                "applied_operation_keys": applied_keys[:20],
                "ledger": [_operation_ledger_entry(operation) for operation in operations[-10:]],
            },
        )
    waits = _waiting_items(conn, board_id=board_id, submission_id=str(row["submission_id"] or ""))
    waiting_unavailable = waits is None
    unresolved_waiting = [
        item for item in (waits or []) if str(item.get("status") or "") not in ("resolved", "answered")
    ]
    dependencies = _dependency_states(conn, row)
    unfinished_dependencies = [
        item for item in dependencies if item["status"] != STATUS_COMPLETED
    ]
    conflict_states = []
    for raw in _loads(row["conflicts_with"], []) or []:
        other = _get_row(conn, str(raw))
        conflict_states.append(
            {"intent_id": str(raw), "status": str(other["status"]) if other is not None else "missing"}
        )
    unresolved_conflicts = [
        item for item in conflict_states if item["status"] in CONFLICT_BLOCKING_STATUSES
    ]
    target_status = FINISH_OUTCOMES[outcome]
    if outcome == "completed":
        blockers: list[dict[str, Any]] = []
        if unfinished:
            blockers.append({"kind": "running_operations", "ids": [op["operation_id"] for op in unfinished]})
        if missing_keys:
            blockers.append({"kind": "unlisted_applied_operations", "keys": missing_keys})
        if unresolved_waiting:
            blockers.append({"kind": "waiting", "ids": [str(item.get("id") or item.get("question_id") or "") for item in unresolved_waiting]})
        if unfinished_dependencies:
            blockers.append({"kind": "dependencies", "ids": [item["intent_id"] for item in unfinished_dependencies]})
        if unresolved_conflicts:
            blockers.append({"kind": "conflicts", "ids": [item["intent_id"] for item in unresolved_conflicts]})
        if blockers:
            return _fail(
                "completion_blocked",
                "存在未结束项，不能声明 completed",
                status="conflict",
                data={
                    "blockers": blockers,
                    "waiting_unavailable": waiting_unavailable,
                    "operations": _operation_summary(operations),
                },
            )
    results = []
    for key in provided_keys:
        operation = applied.get(key)
        if operation is None:
            continue
        results.append(
            {
                "result_id": operation["operation_id"],
                "operation_key": key,
                "action": operation["action"],
                "result": operation["result"],
                "after": operation["after"],
                "created_at": operation["updated_at"],
            }
        )
    # 完成声明也要更新 progress 文案：否则界面还停在「已恢复…」「已暂停…」这类旧文案，
    # 出现「部分完成」但进度写着别的状态的自相矛盾。只写真实账本条数，不编完成度。
    current_progress = _loads(_row_value(row, "progress", "{}"), {})
    progress_payload = (
        {key: value for key, value in current_progress.items() if str(key).startswith("__")}
        if isinstance(current_progress, dict)
        else {}
    )
    progress_payload["done"] = len(applied)
    progress_payload["total"] = max(len(operations), len(applied), 1)
    progress_payload["text"] = {
        "completed": "已完成：账本里 %d 项写入已应用" % len(applied),
        "partially_completed": (
            "部分完成：账本里 %d 项写入已应用，未完成部分按说明保留" % len(applied)
        ),
        "failed": "失败：账本里 %d 项写入已应用，其余按说明保留" % len(applied),
    }.get(outcome, progress_payload.get("text") or "")
    try:
        with transaction(conn):
            _update_row(
                conn,
                intent_id,
                status=target_status,
                outcome=outcome,
                summary=str(summary or "")[: tool_models.MAX_SUMMARY_CHARS],
                finished_at=_now(),
                progress=progress_payload,
            )
            new_row = _get_row(conn, intent_id)
            if new_row is not None:
                _record_version(conn, new_row, authorization=_loads(_row_value(new_row, "authorization", "{}"), {}))
    except Exception as exc:  # noqa: BLE001
        logger.warning("finish_intent failed", exc_info=True)
        return _fail("finish_failed", f"完成结果未保存：{exc}")
    if outcome == "completed":
        complete_retries_for_intents(conn, [intent_id])
    elif outcome == "failed":
        record_retry_failure(
            conn,
            board_id=board_id,
            intent_ids=[intent_id],
            reason=str(summary or ""),
            submission_id=str(row["submission_id"] or ""),
            authorization_version=_authorization_version_of(row),
            retryable=retry_reason_is_recoverable(summary),
        )
    new_row = _get_row(conn, intent_id)
    return {
        "ok": True,
        "status": target_status,
        "outcome": outcome,
        "intent": _intent_view(conn, new_row),
        "results": results,
        "waiting_unavailable": waiting_unavailable,
        "operations": _operation_summary(operations),
    }


# -- 暂停 / 取消 / 恢复 ------------------------------------------------------


def pause_intent(conn: sqlite3.Connection, *, board_id: str, intent_id: str, expected_version: int) -> dict[str, Any]:
    return _change_status(
        conn, board_id=board_id, intent_id=intent_id, expected_version=expected_version,
        status=STATUS_PAUSED, extra={},
    )


def cancel_intent(conn: sqlite3.Connection, *, board_id: str, intent_id: str, expected_version: int) -> dict[str, Any]:
    return _change_status(
        conn, board_id=board_id, intent_id=intent_id, expected_version=expected_version,
        status=STATUS_CANCELLED, extra={"finished_at": _now()},
    )


def reject_intent(conn: sqlite3.Connection, *, board_id: str, intent_id: str, expected_version: int) -> dict[str, Any]:
    return _change_status(
        conn, board_id=board_id, intent_id=intent_id, expected_version=expected_version,
        status=STATUS_REJECTED, extra={"finished_at": _now()},
    )


def _change_status(
    conn: sqlite3.Connection,
    *,
    board_id: str,
    intent_id: str,
    expected_version: int,
    status: str,
    extra: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    row = _get_row(conn, intent_id)
    if row is None or str(row["board_id"]) != str(board_id):
        return _fail("intent_not_found", "意图不存在", status="not_found")
    version = int(_row_value(row, "version", 1) or 1)
    if int(expected_version) != version:
        return _fail(
            "version_conflict",
            f"意图版本不符：期望 v{expected_version}，当前 v{version}",
            status="conflict",
            data={"current_version": version},
        )
    current_status = str(row["status"])
    if current_status in TERMINAL_STATUSES and status != current_status:
        return _fail(
            "invalid_status",
            f"意图状态为 {current_status}，不能再切换到 {status}",
        )
    authorization = _loads(_row_value(row, "authorization", "{}"), {})
    if isinstance(authorization, dict) and authorization:
        authorization = dict(authorization)
        authorization["version"] = version + 1
    with transaction(conn):
        _update_row(
            conn,
            intent_id,
            status=status,
            version=version + 1,
            authorization=authorization,
            **(dict(extra or {})),
        )
        new_row = _get_row(conn, intent_id)
        if new_row is not None:
            _record_version(conn, new_row, authorization=_loads(_row_value(new_row, "authorization", "{}"), {}))
    return {"ok": True, "status": status, "version": version + 1, "intent": _intent_view(conn, _get_row(conn, intent_id))}


def recover_intent(
    conn: sqlite3.Connection, *, board_id: str, intent_id: str, expected_version: int
) -> dict[str, Any]:
    """把 paused / failed / partially_completed 且旧授权仍有效的意图放回 approved。"""
    row = _get_row(conn, intent_id)
    if row is None or str(row["board_id"]) != str(board_id):
        return _fail("intent_not_found", "意图不存在", status="not_found")
    version = int(_row_value(row, "version", 1) or 1)
    if int(expected_version) != version:
        return _fail(
            "version_conflict",
            f"意图版本不符：期望 v{expected_version}，当前 v{version}",
            status="conflict",
            data={"current_version": version},
        )
    status = str(row["status"])
    if status == STATUS_APPROVED:
        return {"ok": True, "status": STATUS_APPROVED, "version": version, "already": True, "intent": _intent_view(conn, row)}
    if status not in (STATUS_PAUSED, STATUS_FAILED, STATUS_PARTIALLY_COMPLETED):
        return _fail("invalid_status", f"当前状态 {status} 不能恢复")
    authorization = _loads(_row_value(row, "authorization", "{}"), {})
    if not _authorization_valid(row):
        return _fail(
            "authorization_stale",
            "旧授权已失效，需要用户重新确认后才能恢复",
            status="awaiting_approval",
        )
    if isinstance(authorization, dict) and authorization:
        authorization = dict(authorization)
        authorization["version"] = version + 1
    # 恢复时把暂停/失败期遗留的 progress 文案换成真实下一步（否则界面一直显示
    # 「已暂停：等待你确认继续」，而事实上已恢复、账本里可能已有已应用写入）。
    applied_count = len([op for op in _operations(conn, str(intent_id)) if op["status"] == OP_APPLIED])
    current_progress = _loads(_row_value(row, "progress", "{}"), {})
    progress_payload = (
        {key: value for key, value in current_progress.items() if str(key).startswith("__")}
        if isinstance(current_progress, dict)
        else {}
    )
    progress_payload.setdefault("done", applied_count)
    progress_payload.setdefault("total", max(applied_count, 1))
    progress_payload["text"] = (
        "已恢复：账本里已有 %d 项已应用写入，等待继续收口" % applied_count
        if applied_count
        else "已恢复，等待继续执行"
    )
    with transaction(conn):
        _update_row(
            conn,
            intent_id,
            status=STATUS_APPROVED,
            attempt=int(_row_value(row, "attempt", 0) or 0) + 1,
            version=version + 1,
            authorization=authorization,
            progress=progress_payload,
        )
        new_row = _get_row(conn, intent_id)
        if new_row is not None:
            _record_version(conn, new_row, authorization=authorization)
    return {"ok": True, "status": STATUS_APPROVED, "version": version + 1, "intent": _intent_view(conn, new_row)}


def preview_recovery(conn: sqlite3.Connection, intent_id: str) -> dict[str, Any]:
    """恢复预览（只读）：未结束操作 / 依赖 / 等待 / 授权有效性 / 可否恢复。"""
    row = _get_row(conn, intent_id)
    if row is None:
        return {"ok": False, "code": "intent_not_found", "intent_id": str(intent_id)}
    operations = _operations(conn, str(intent_id))
    unfinished_operations = [
        operation for operation in operations if operation["status"] in (OP_PENDING, OP_RUNNING)
    ]
    failed_operations = [operation for operation in operations if operation["status"] == OP_CONFLICT]
    dependencies = _dependency_states(conn, row)
    unfinished_dependencies = [item for item in dependencies if item["status"] != STATUS_COMPLETED]
    waits = _waiting_items(conn, board_id=str(row["board_id"]), submission_id=str(row["submission_id"] or ""))
    waiting_unavailable = waits is None
    unresolved_waiting = [
        item for item in (waits or []) if str(item.get("status") or "") not in ("resolved", "answered")
    ]
    status = str(row["status"])
    authorization_ok = _authorization_valid(row)
    can_resume = status in (STATUS_PAUSED, STATUS_FAILED, STATUS_PARTIALLY_COMPLETED) and authorization_ok
    reasons: list[str] = []
    if status == STATUS_AWAITING:
        reasons.append("意图尚未确认")
    if status in TERMINAL_STATUSES:
        reasons.append(f"意图已结束（{status}）")
    if not authorization_ok and status not in (STATUS_AWAITING,):
        reasons.append("旧授权已失效，需要用户重新确认")
    return {
        "ok": True,
        "intent_id": str(intent_id),
        "board_id": str(row["board_id"]),
        "status": status,
        "version": int(_row_value(row, "version", 1) or 1),
        "authorization_valid": authorization_ok,
        "can_resume": can_resume,
        "unfinished_operations": unfinished_operations,
        "failed_operations": failed_operations,
        "unfinished_dependencies": unfinished_dependencies,
        "unresolved_waiting": unresolved_waiting,
        "waiting_unavailable": waiting_unavailable,
        "reasons": reasons,
        "operations": _operation_summary(operations),
        "results": [
            operation["result"]
            for operation in operations
            if operation["status"] == OP_APPLIED
        ],
    }


# -- 只读账本 / 结果（C 的 API 读取） ---------------------------------------


def ledger_operations(
    conn: sqlite3.Connection, *, board_id: str, intent_id: str | None = None
) -> dict[str, Any]:
    board_id = str(board_id or "").strip()
    if not board_id or not _board_exists(conn, board_id):
        return {"available": False, "board_id": board_id, "operations": []}
    if intent_id is not None:
        rows = conn.execute(
            "SELECT * FROM board_operations WHERE board_id = ? AND intent_id = ?"
            " ORDER BY created_at, id",
            (board_id, str(intent_id)),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM board_operations WHERE board_id = ? ORDER BY created_at, id",
            (board_id,),
        ).fetchall()
    operations = [_operation_row(row) for row in rows]
    return {
        "available": True,
        "board_id": board_id,
        "intent_id": intent_id,
        "counts": _operation_summary(operations),
        "operations": operations,
    }


def ledger_summary(conn: sqlite3.Connection, board_id: str) -> dict[str, Any]:
    view = ledger_operations(conn, board_id=board_id)
    return {
        "available": view["available"],
        "board_id": board_id,
        "counts": view.get("counts", {}),
        "operations": view.get("operations", []),
    }


def list_results(conn: sqlite3.Connection, board_id: str) -> dict[str, Any]:
    """结果卡引用：只从权威账本里 applied 的创建操作派生，不读模型文本。"""
    ledger = ledger_operations(conn, board_id=board_id)
    results: list[dict[str, Any]] = []
    if ledger.get("available"):
        for operation in ledger["operations"]:
            if operation["status"] != OP_APPLIED:
                continue
            payload = operation["result"] if isinstance(operation["result"], dict) else {}
            card = payload.get("card") if isinstance(payload.get("card"), dict) else {}
            card_id = payload.get("card_id") or card.get("id")
            if operation["action"] != "create_card" or not card_id:
                continue
            content = str(card.get("content") or payload.get("content") or "")
            title = str(card.get("title") or "")
            results.append(
                {
                    "result_id": operation["operation_id"],
                    "operation_key": operation["operation_key"],
                    "card_id": str(card_id),
                    "kind": str(card.get("kind") or "reply"),
                    "title": title,
                    "content": content,
                    "intent_id": operation["intent_id"],
                    "source": "board_tool",
                    "created_at": operation["updated_at"],
                }
            )
    return {"available": ledger.get("available", False), "board_id": board_id, "results": results}


def list_waiting_view(conn: sqlite3.Connection, board_id: str) -> dict[str, Any]:
    """C 的 API 读取等待摘要（A 的持久化不可用时如实 available=false，不伪造）。"""
    board_id = str(board_id or "").strip()
    items = _waiting_items(conn, board_id=board_id, submission_id="")
    if items is None:
        return {"available": False, "board_id": board_id, "count": 0, "items": []}
    return {
        "available": True,
        "board_id": board_id,
        "count": len(items),
        "items": items,
    }
