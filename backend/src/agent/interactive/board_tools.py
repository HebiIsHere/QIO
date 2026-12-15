# -*- coding: utf-8 -*-
"""阶段三 B：互动模式 12 个板面工具（契约 §13.4）。

规则：

* 板面身份、提交身份、等待与授权只从 runtime.require_board_turn() 的可信绑定取；
  模型传入的 board_id 一律不采信；普通模式没有绑定 → failed/interactive_unavailable；
* 参数模型来自冻结的 interactive/tool_models.py（arg_model），registry 生成 schema；
* 写工具先在权威操作账本登记（operation_key 幂等 / 请求 hash / 授权检查），再在
  同一事务里做板面 CAS 写入（board_store.write_board_cas）；冲突只暂停受影响步骤；
* 模型漏列 operation_key 不能掩盖未完成：账本由程序写，finish 由程序核对；
* 契约里「给模型看的固定文案」只在 prompts.py；本模块只引用 TOOL_DESCRIPTIONS。
"""

from __future__ import annotations

import copy
import json
import logging
from typing import Any, Callable, Mapping

from agent.interactive import (
    board,
    board_store,
    card_references,
    intent_service,
    materials as materials_module,
    message_facts,
    models,
    runtime,
    tool_models,
)
from agent.prompts import TOOL_DESCRIPTIONS, argument_description
from agent.storage.db import has_outer_transaction, transaction
from agent.tools.base import TOOL_RESULT_PROTOCOL_VERSION, Tool, ToolResult, ToolStatus
from agent.tools.contracts import validate_model

logger = logging.getLogger(__name__)

PROTOCOL_VERSION = TOOL_RESULT_PROTOCOL_VERSION

#: prompts.py 还没登记的工具的兜底说明（R29-B 的 reference_board_cards）。
#: 主 Agent 在 prompts.TOOL_DESCRIPTIONS 写入正式文案后自动优先使用那一份；
#: 这里只保证「注册不会因为少一条文案而抛 KeyError」。
_DEFAULT_TOOL_DESCRIPTIONS: dict[str, str] = {
    "reference_board_cards": (
        "把本轮**实际读到**的卡片版本引用到实际讨论它的用户消息上。"
        "references 给出 card_id 与本轮 board_read_cards 返回的 version；note 是卡片引用说明"
        "（结果里的 note_scope），只说明引用缘由，不写正文、不代替卡片内容；card_ids 是只给卡片 id 的"
        "兼容写法，同一张卡读到多个版本时明确失败。没读到的卡片或版本一律拒绝，不从编号或名称猜测，"
        "也不把引用改成当前保存的新版本。"
    ),
}


def _safe_error(exc: BaseException) -> str:
    from agent.trace.redact import redact_text

    return redact_text(f"{type(exc).__name__}: {exc}")


def _result(
    ok: bool,
    status: str,
    code: str,
    *,
    data: Mapping[str, Any] | None = None,
    error: str | None = None,
    recoverable: bool | None = None,
) -> ToolResult:
    payload = dict(data or {})
    # content 只放由程序数据生成的一句话（不是固定文案来源）；完整事实在 data 里。
    summary = code
    if payload.get("operation_key"):
        summary += " operation_key=" + str(payload["operation_key"])
    return ToolResult(
        ok=ok,
        content=summary,
        error=error,
        category=None if ok else code,
        recoverable=recoverable,
        protocol_version=PROTOCOL_VERSION,
        status=status,
        code=code,
        data=payload,
    )


def _ok(action: str, data: Mapping[str, Any], *, status: str = ToolStatus.COMPLETED.value, code: str = "ok") -> ToolResult:
    body = {"action": action, **dict(data)}
    return _result(True, status, code, data=body)


def _fail(
    action: str,
    code: str,
    message: str,
    *,
    status: str = ToolStatus.FAILED.value,
    data: Mapping[str, Any] | None = None,
    recoverable: bool | None = None,
) -> ToolResult:
    body = {"action": action, **dict(data or {})}
    return _result(False, status, code, data=body, error=message, recoverable=recoverable)


_SERVICE_STATUS = {
    "awaiting_approval": ToolStatus.AWAITING_APPROVAL.value,
    "awaiting_input": ToolStatus.AWAITING_INPUT.value,
    "conflict": ToolStatus.CONFLICT.value,
    "running": ToolStatus.RUNNING.value,
    "paused": ToolStatus.FAILED.value,
    "not_found": ToolStatus.FAILED.value,
}


def _from_service(action: str, payload: Mapping[str, Any], *, ok_status: str = ToolStatus.COMPLETED.value) -> ToolResult:
    if payload.get("ok"):
        data = dict(payload)
        data.pop("ok", None)
        return _ok(action, data, status=ok_status, code=str(payload.get("code") or "ok"))
    status = _SERVICE_STATUS.get(str(payload.get("status") or ""), ToolStatus.FAILED.value)
    return _fail(
        action,
        str(payload.get("code") or "failed"),
        str(payload.get("error") or "板面服务拒绝了本次操作"),
        status=status,
        data={key: value for key, value in payload.items() if key not in ("ok", "code", "status", "error")},
    )


def _redacted_failure(action: str, exc: BaseException) -> ToolResult:
    logger.warning("board tool %s failed", action, exc_info=True)
    return _fail(
        action,
        "internal_error",
        _safe_error(exc),
        status=ToolStatus.FAILED.value,
        recoverable=True,
    )


# -- 公共读取 / 绑定 ---------------------------------------------------------


def _conn(tool: "_BoardTool") -> Any:
    return tool.app.conn


def _latest_state(tool: "_BoardTool", turn: "Any") -> dict[str, Any]:
    return board_store.current_state(_conn(tool), turn.board_id)


def _submission_basis(tool: "_BoardTool", turn: "Any") -> tuple[dict[str, Any], dict[str, Any]]:
    """本轮读取依据：绑定提交时只读**提交当时**的冻结快照（A 版）。

    #28：正式提交的一轮只用提交当时的卡片 / 关系 / 材料版本；之后保存 B 版，
    查看板面与读卡仍返回 A 版。返回 (state, basis)：

    - 没有提交绑定（普通互动 / 未绑定提交）→ basis.source = "current"，读当前板面；
    - 有绑定且真的读到快照 → basis.source = "submission"，available=True；
    - 有绑定但快照不可用 → available=False + 空 state：**绝不回退到当前板面**
      （调用方必须整体失败并提示重新提交；当前板面既不是 A 版，也不是「零张卡」）。
    """
    sid = str(getattr(turn, "submission_id", "") or "")
    basis: dict[str, Any] = {
        "source": "current",
        "submission_id": sid,
        "available": True,
        "fallback": "",
        "reason": "",
        "created_at": "",
    }
    if not sid:
        return _latest_state(tool, turn), basis
    loaded = materials_module.load_submission_snapshot(
        _conn(tool),
        board_id=str(getattr(turn, "board_id", "") or ""),
        submission_id=sid,
    )
    if loaded.get("available"):
        basis["source"] = "submission"
        basis["created_at"] = str(loaded.get("createdAt") or "")
        return dict(loaded.get("snapshot") or {}), basis
    reason = str(loaded.get("reason") or "提交快照不可用")
    basis.update(
        {
            # 本轮**要求**读的是提交版本（只是读不到）：available=False 说明失败原因。
            "source": "submission",
            "available": False,
            "fallback": reason,
            "reason": reason,
            "created_at": str(loaded.get("createdAt") or ""),
        }
    )
    return {}, basis


def _submission_unavailable_failure(
    action: str,
    turn: "Any",
    basis: Mapping[str, Any],
    *,
    code: str = "submission_snapshot_unavailable",
    detail: Mapping[str, Any] | None = None,
) -> ToolResult:
    """#28：绑定提交却读不到提交当时的内容 → 可识别的失败（不是成功、也不是空结果）。

    给界面的正文只有一句短文案；数据库 / 存储等诊断细节放进 data.diagnostics，
    并且**不带任何当前板面的卡片、关系或正文**。
    """
    reason = str(basis.get("reason") or basis.get("fallback") or "提交快照不可用")
    diagnostics: dict[str, Any] = {"snapshot": reason}
    if detail:
        diagnostics.update(dict(detail))
    notice = str(
        getattr(materials_module, "SUBMISSION_READ_FAILED_NOTICE", "读不到这次提交的内容，请重新提交。")
    )
    return _fail(
        action,
        code,
        notice,
        status=ToolStatus.FAILED.value,
        recoverable=False,
        data={
            "board_id": str(getattr(turn, "board_id", "") or ""),
            "submission_id": str(basis.get("submission_id") or ""),
            "basis": dict(basis),
            "diagnostics": diagnostics,
            "next_step": "resubmit",
            "user_message": notice,
        },
    )


def _submission_row_exists(conn: Any, turn: Any) -> bool:
    """提交行是否存在且属于当前板面（显式 source=submission 的兼容判定）。"""
    sid = str(getattr(turn, "submission_id", "") or "")
    if not sid:
        return False
    try:
        row = conn.execute(
            "SELECT board_id FROM board_submissions WHERE id = ?", (sid,)
        ).fetchone()
    except Exception:  # noqa: BLE001 - 表不可用按不存在处理
        return False
    return row is not None and str(row["board_id"]) == str(getattr(turn, "board_id", "") or "")


async def _publish_intents_changed(conn: Any, **kwargs: Any) -> None:
    """事件旁路：intent_service 提供发布器才发（#26 页面免刷新同步）。

    发布器缺失 / 抛错都只记日志，绝不改变工具结果 —— 事件不是工具成功的条件。
    """
    publisher = getattr(intent_service, "publish_intents_changed", None)
    if not callable(publisher):
        return
    try:
        await publisher(conn, **kwargs)
    except Exception:  # noqa: BLE001 - 事件失败不影响工具结果
        logger.warning("publish interactive intents changed failed", exc_info=True)


async def _publish_message_card_refs(
    conn: Any,
    *,
    message_id: str,
    board_id: str,
    topic_id: str,
    turn: Any,
) -> None:
    """#4：把「这条消息多了哪些卡片引用」实时告诉前端（事件旁路，失败只告警）。

    `card_refs` **必须**用 `card_references.message_ref_summaries` 的同一份投影 ——
    与 GET 历史页里 `message.cardRefs` 逐字段相同；前端因此只有一条合并路径
    （stores/session.ts::applyMessageFacts），不新增第二套解析。
    """
    try:
        summaries = card_references.message_ref_summaries(conn, [str(message_id)]) or {}
    except Exception:  # noqa: BLE001 - 投影失败：引用已落库，历史页仍可读
        logger.warning("message card refs projection failed", exc_info=True)
        return
    refs = summaries.get(str(message_id)) or []
    if not refs:
        return
    await message_facts.publish_message_facts_changed(
        conn,
        message_id=str(message_id),
        topic_id=str(topic_id or ""),
        turn_id=str(getattr(turn, "turn_id", "") or ""),
        card_refs=refs,
    )


def _visible_ids(state: Mapping[str, Any]) -> set[str]:
    return {
        str(card["id"])
        for card in models.selectable_cards(state)
        if isinstance(card, dict) and card.get("id")
    }


def _visible_group_ids(state: Mapping[str, Any]) -> set[str]:
    """组对模型可见的条件：未删除且至少一名 included 成员（不暴露其余成员）。"""
    return models.visible_group_ids(dict(state))


def _card_by_id(state: Mapping[str, Any], card_id: str) -> dict | None:
    for card in state.get("cards") or []:
        if isinstance(card, dict) and str(card.get("id")) == str(card_id):
            return card
    return None


def _group_by_id(state: Mapping[str, Any], group_id: str) -> dict | None:
    for group in state.get("groups") or []:
        if isinstance(group, dict) and str(group.get("id")) == str(group_id) and not group.get("deleted"):
            return group
    return None


def _link_by_id(state: Mapping[str, Any], link_id: str) -> dict | None:
    for link in state.get("links") or []:
        if isinstance(link, dict) and str(link.get("id")) == str(link_id) and not link.get("deleted"):
            return link
    return None


def _attachments(tool: Any) -> Any | None:
    """板面工具绑定的附件服务（AppContext.attachments）；拿不到就 None。"""
    app = getattr(tool, "app", None)
    if app is None:
        return None
    service = getattr(app, "attachments", None)
    if service is None:
        getter = getattr(app, "_attachment_service", None)
        if callable(getter):
            try:
                service = getter()
            except Exception:  # noqa: BLE001 - 拿不到服务按不可用处理
                service = None
    return service


def _turn_user_message(tool: Any, turn: Any) -> str:
    """本轮的用户消息 id：唯一权威是台账（turn_journal.user_message_id）。

    拿不到就不要「猜一条消息」：引用宁可整体失败并可重试，也不挂到别的消息上。
    """
    turn_id = str(getattr(turn, "turn_id", "") or "")
    if not turn_id:
        return ""
    service = _attachments(tool)
    if service is not None:
        try:
            found = service.message_id_for_turn(turn_id)
        except Exception:  # noqa: BLE001 - 台账读不到时走下面的只读兜底
            found = None
        if found:
            return str(found)
    try:
        row = _conn(tool).execute(
            "SELECT id FROM messages WHERE turn_id = ? AND role = 'user' "
            "ORDER BY created_at, id LIMIT 1",
            (turn_id,),
        ).fetchone()
    except Exception:  # noqa: BLE001 - 表不可用按「没有消息」处理
        return ""
    return str(row["id"]) if row is not None else ""


def _card_file_ref(card: Mapping[str, Any], service: Any | None) -> dict[str, Any]:
    """卡片快照里的源引用事实（契约 §6.4）：no fabricated fields when absent。"""
    meta = card.get("meta") if isinstance(card.get("meta"), dict) else {}
    block = meta.get("file") if isinstance(meta.get("file"), dict) else {}
    raw_id = ""
    for key in ("attachmentId", "attachment_id"):
        value = block.get(key) or meta.get(key)
        if value:
            raw_id = str(value).strip()
            break
    base = {
        "attachment_id": raw_id or None,
        "filename": str(block.get("name") or meta.get("name") or ""),
        "media_kind": "",
        "origin": None,
        "source_kind": None,
        "availability": None,
        "size": 0,
        "user_note": "",
        # 用户说明属于哪个对象：文件卡的「材料详情 → 用户说明」（不是卡片正文、
        # 不是提交备注、也不是源文件正文）。
        "user_note_scope": materials_module.USER_NOTE_SCOPE_FILE_CARD,
        # 引用事实不可得时只能说「无法确认」：不能把「读不到附件」说成「用户没写说明」。
        "user_note_state": materials_module.USER_NOTE_STATE_UNAVAILABLE,
        "material_enabled": False,
        "missing_reason": None,
        "reference_id": raw_id or None,
    }
    if not raw_id:
        base["missing_reason"] = "这张卡片还没有关联已保存的附件"
        return base
    if service is None:
        base["missing_reason"] = "附件服务当前不可用，无法给出源文件引用事实"
        return base
    try:
        att = service.get(raw_id, check=False)
    except Exception:  # noqa: BLE001 - 附件查询失败按不可用处理
        att = None
    if att is None:
        base["missing_reason"] = f"找不到这个附件记录：{raw_id}"
        return base
    confirmed = True
    try:
        ref = service.file_ref(att, check=False)
    except Exception:  # noqa: BLE001 - 引用事实是旁路，不影响快照主体
        confirmed = False
        ref = dict(base)
        ref["missing_reason"] = "读取源文件引用事实失败"
    merged = dict(base)
    merged.update(ref)
    merged["attachment_id"] = str(getattr(att, "id", raw_id))
    merged["reference_id"] = str(getattr(att, "id", raw_id))
    merged["user_note_scope"] = materials_module.USER_NOTE_SCOPE_FILE_CARD
    # 用户说明是**附件记录上的字段**（原值不变，仍放在 user_note 里）；只有真的读到
    # 附件记录才能区分「写了说明」与「确实空着」，读不到引用事实时保持 unavailable
    # （两者是不同事实，不能把读失败说成用户没写）。
    merged["user_note"] = str(getattr(att, "user_note", "") or "")
    merged["user_note_state"] = (
        materials_module.user_note_state(merged["user_note"])
        if confirmed
        else materials_module.USER_NOTE_STATE_UNAVAILABLE
    )
    return merged


def _card_snapshot(
    card: Mapping[str, Any], *, attachment_service: Any | None = None
) -> dict[str, Any]:
    meta = card.get("meta") if isinstance(card.get("meta"), dict) else {}
    display = meta.get("display") if isinstance(meta.get("display"), dict) else None
    snapshot = {
        "id": str(card.get("id") or ""),
        "kind": str(card.get("kind") or ""),
        "version": int(card.get("version", 1) or 1),
        "content": str(card.get("content") or ""),
        # 这段文字属于哪个对象（文字卡正文 / 文件卡自身说明 / 成果卡正文）：
        # 文件卡自身的说明不是源文件正文，源文件正文只能从附件读取结果里取。
        "content_scope": materials_module.card_content_scope(card),
        "title": str(meta.get("title") or ""),
        "x": float(card.get("x") or 0.0),
        "y": float(card.get("y") or 0.0),
        "w": float(card.get("w") or 0.0),
        "h": float(card.get("h") or 0.0),
        # Phase 2：参与状态是唯一事实源；checked / hidden 只作为历史兼容事实返回。
        "participation": models.card_participation(dict(card)),
        "checked": bool(card.get("checked", False)),
        "hidden": bool(card.get("hidden", False)),
        "display": dict(display) if display else None,
    }
    snapshot["file_ref"] = _card_file_ref(card, attachment_service)
    return snapshot


def _group_snapshot(group: Mapping[str, Any], *, visible_ids: set[str] | None = None) -> dict[str, Any]:
    members = [str(item) for item in group.get("members") or []]
    if visible_ids is not None:
        members = [item for item in members if item in visible_ids]
    return {
        "id": str(group.get("id") or ""),
        "version": int(group.get("version", 1) or 1),
        "name": str(group.get("name") or ""),
        "ordered": bool(group.get("ordered", False)),
        "members": members,
    }


def _link_snapshot(link: Mapping[str, Any]) -> dict[str, Any]:
    src = str(link.get("src") or "")
    dst = str(link.get("dst") or "")
    return {
        "id": str(link.get("id") or ""),
        "version": int(link.get("version", 1) or 1),
        "src": src,
        "dst": dst,
        "src_kind": "group" if models.is_group_endpoint(src) else "card",
        "dst_kind": "group" if models.is_group_endpoint(dst) else "card",
        "direction": bool(link.get("direction", False)),
        "meaning": str(link.get("meaning") or ""),
    }


def _intent_or_error(
    tool: "_BoardTool", turn: "Any", intent_id: str
) -> tuple[dict | None, ToolResult | None]:
    view = intent_service.get_intent(_conn(tool), turn.board_id, intent_id)
    if view is None:
        return None, _fail("board", "intent_not_found", "意图不存在或不属于当前板面", status=ToolStatus.FAILED.value)
    return view, None



def _authorization_gate(action: str, view: Mapping[str, Any]) -> ToolResult | None:
    """写工具的统一前置门：状态 / 有效授权先生效，再做动作级范围检查。"""
    status = str(view.get("status") or "")
    if status in (intent_service.STATUS_AWAITING, intent_service.STATUS_PROPOSED):
        return _fail(
            action,
            "awaiting_approval",
            "意图尚未获得用户确认，不能执行板面写入",
            status=ToolStatus.AWAITING_APPROVAL.value,
        )
    if status == intent_service.STATUS_PAUSED:
        return _fail(action, "intent_paused", "意图已暂停，不能执行新的写入")
    if status in intent_service.TERMINAL_STATUSES:
        return _fail(action, "intent_finished", f"意图状态为 {status}，不能继续执行")
    if not view.get("authorization_valid"):
        return _fail(
            action,
            "authorization_stale",
            "旧授权已失效（意图范围已变化），需要用户重新确认",
            status=ToolStatus.AWAITING_APPROVAL.value,
        )
    return None


def _scope_of(view: Mapping[str, Any]) -> dict[str, Any]:
    authorization = view.get("authorization") if isinstance(view.get("authorization"), dict) else {}
    scope = authorization.get("scope") if isinstance(authorization.get("scope"), dict) else {}
    return scope


def _resolve_position(
    tool: "_BoardTool", turn: "Any", state: Mapping[str, Any], position: Any
) -> tuple[dict[str, float] | None, str | None]:
    """把 Position 解析成板面坐标；relative 只引用正式且获准读取的卡片。"""
    if position is None:
        return None, None
    if position.kind == "absolute":
        return {"x": float(position.x), "y": float(position.y)}, None
    target_id = str(position.relative_to or "").strip()
    if target_id not in _visible_ids(state):
        return None, f"relative 位置只能引用获准读取的卡片：{target_id}"
    target = _card_by_id(state, target_id)
    if target is None:
        return None, f"relative 位置引用的卡片不存在：{target_id}"
    x, y, w, h = board.card_rect(target)
    gap = float(position.gap if position.gap is not None else 24.0)
    side = position.side or "right"
    if side == "right":
        return {"x": x + w + gap, "y": y}, None
    if side == "left":
        return {"x": x - gap, "y": y}, None
    if side == "below":
        return {"x": x, "y": y + h + gap}, None
    return {"x": x, "y": y - gap}, None


def _required_card_versions(args: Any) -> tuple[dict[str, int], list[str]]:
    raw = dict(getattr(args, "expected_versions", None) or {})
    normalized: dict[str, int] = {}
    for card_id, version in raw.items():
        normalized[str(card_id)] = int(version)
    missing = [str(card_id) for card_id in getattr(args, "card_ids", None) or [] if str(card_id) not in normalized]
    return normalized, missing


def _versions_map(state: Mapping[str, Any], card_ids: list[str], group_ids: list[str] = (), link_ids: list[str] = ()) -> dict[str, dict[str, int]]:
    out: dict[str, dict[str, int]] = {"cards": {}, "groups": {}, "links": {}}
    for card_id in card_ids:
        card = _card_by_id(state, card_id)
        if card is not None:
            out["cards"][str(card_id)] = int(card.get("version", 1) or 1)
    for group_id in group_ids:
        group = _group_by_id(state, group_id)
        if group is not None:
            out["groups"][str(group_id)] = int(group.get("version", 1) or 1)
    for link_id in link_ids:
        link = _link_by_id(state, link_id)
        if link is not None:
            out["links"][str(link_id)] = int(link.get("version", 1) or 1)
    return out


def _endpoint_versions(state: Mapping[str, Any], endpoints: list[str]) -> dict[str, dict[str, int]]:
    """端点（卡片裸 id / group:<id>）的版本映射；组端点进 groups，不误当卡片。"""
    out: dict[str, dict[str, int]] = {"cards": {}, "groups": {}, "links": {}}
    for endpoint in endpoints:
        parsed = models.parse_link_endpoint(endpoint)
        if parsed is None:
            continue
        kind, endpoint_id = parsed
        if kind == "group":
            group = _group_by_id(state, endpoint_id)
            if group is not None:
                out["groups"][endpoint_id] = int(group.get("version", 1) or 1)
        else:
            card = _card_by_id(state, endpoint_id)
            if card is not None:
                out["cards"][endpoint_id] = int(card.get("version", 1) or 1)
    return out

# -- 本轮读取账本（R29 修复轮 B） -------------------------------------------


def _record_card_reads(
    tool: "_BoardTool",
    turn: Any,
    *,
    page: list[dict[str, Any]],
    source: str,
    basis: str = "",
) -> list[Any]:
    """把 board_read_cards **实际返回给模型**的这一页卡片记进 runtime 读取账本。

    - 只记 page（offset / limit 之后真正返回的卡片）：没返回给模型的卡不算「读到」；
    - 只记可见卡片：page 已经过可见范围过滤，这里不额外放宽；
    - 冻结快照：card dict 深拷贝 + 文件附件身份事实（不读文件字节）；
    - 记录失败只写日志，不影响读取结果本身（读取事实由下一次读取重建）。
    """
    entries: list[dict[str, Any]] = []
    service = _attachments(tool)
    for card in page:
        if not isinstance(card, dict) or not card.get("id"):
            continue
        snapshot = copy.deepcopy(card)
        try:
            identity = card_references.snapshot_content_identity(snapshot)
            file_facts = card_references.snapshot_file_facts(
                snapshot, attachments=service
            )
        except Exception:  # noqa: BLE001 - 身份事实失败不阻断读取结果
            logger.warning("card read snapshot facts failed", exc_info=True)
            identity = ""
            file_facts = {}
        entries.append(
            {
                "board_id": str(getattr(turn, "board_id", "") or ""),
                "card_id": str(snapshot.get("id")),
                "card_version": int(snapshot.get("version", 1) or 1),
                "version_source": runtime.CARD_READ_VERSION_OBJECT,
                "content_identity": identity,
                "source": str(source),
                "basis": str(basis),
                "submission_id": str(getattr(turn, "submission_id", "") or ""),
                "topic_id": str(getattr(turn, "topic_id", "") or ""),
                "card": snapshot,
                "file_facts": file_facts,
                "archive_id": "",
                "archive_version": None,
            }
        )
    if not entries:
        return []
    try:
        return runtime.record_card_reads(entries)
    except Exception:  # noqa: BLE001 - 账本失败不能让读取工具失败
        logger.warning("record card reads failed", exc_info=True)
        return []


async def _grant_board_material_reads(
    tool: "_BoardTool", turn: Any, page: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """把本轮**实际读到的文件卡附件**并入本轮 READ 授权（与既有网关同一口径）。

    为什么需要（#3）：普通互动轮开始时，本轮 READ 授权只含「这一条消息的附件」；
    板面文件卡的附件不在其中，于是 board_read_cards 能看到卡片、随后 read_attachment
    却被前置 read_allowed 拦掉（重启后 / 任何新轮次都成立）。这里在**读卡成功之后**
    用同一个 AuthorizationGateway 对这张卡的附件做一次 READ 判定，并把它并入本轮
    授权集合 —— 不新增平行的权限来源，绑定事实是「本轮 + 板面 + 卡片版本 + 附件身份」。

    返回逐卡事实（源可用性 / 本轮权限），写进工具结果的 file_reads；失败只记录事实，
    不影响读卡本身。
    """
    service = _attachments(tool)
    if service is None:
        return []
    try:
        from agent.services import attachment_access
    except Exception:  # noqa: BLE001 - 授权适配层不可用：如实记一条事实
        return []
    gateway = getattr(getattr(tool, "app", None), "authorization", None)
    board_id = str(getattr(turn, "board_id", "") or "")
    turn_id = str(getattr(turn, "turn_id", "") or "")
    submission_id = str(getattr(turn, "submission_id", "") or "")
    facts: list[dict[str, Any]] = []
    for card in page or []:
        if not isinstance(card, Mapping) or str(card.get("kind") or "") != "file":
            continue
        card_id = str(card.get("id") or "")
        card_version = _fact_int(card.get("version")) or 1
        meta = card.get("meta") if isinstance(card.get("meta"), dict) else {}
        block = meta.get("file") if isinstance(meta.get("file"), dict) else {}
        attachment_id = str(
            block.get("attachmentId")
            or block.get("attachment_id")
            or meta.get("attachmentId")
            or meta.get("attachment_id")
            or ""
        ).strip()
        fact: dict[str, Any] = {
            "card_id": card_id,
            "card_version": card_version,
            "attachment_id": attachment_id,
            # 三个事实分开：源文件当前能不能读 / 本轮是否获准读 / （历史副本状态在引用详情里）。
            "source_available": False,
            "source_reason": "",
            "turn_permission": "unavailable",
            "turn_permission_reason": "",
        }
        if not attachment_id:
            fact["source_reason"] = "这张文件卡没有登记已保存的附件身份"
            facts.append(fact)
            continue
        try:
            att = service.get(attachment_id, check=False)
        except Exception:  # noqa: BLE001 - 单条查询失败按不可读
            att = None
        if att is None:
            fact["source_reason"] = "找不到这个附件记录"
            facts.append(fact)
            continue
        try:
            resolved = service.resolve_source(att.id)
        except Exception:  # noqa: BLE001 - 解析失败按不可读
            resolved = None
        if resolved is None or getattr(resolved, "path", None) is None:
            fact["source_reason"] = str(
                getattr(resolved, "reason", "") or "源文件当前不可读"
            )
            facts.append(fact)
            continue
        fact["source_available"] = True
        try:
            if attachment_access.read_allowed(att.id):
                fact["turn_permission"] = "allowed"
                facts.append(fact)
                continue
        except Exception:  # noqa: BLE001 - 授权查表失败按未授权继续判
            pass
        identity = (
            resolved.identity.key
            if getattr(resolved, "identity", None) is not None
            else getattr(att, "file_id", None)
        )
        try:
            decision = await attachment_access.authorize_read(
                gateway,
                path=resolved.path,
                identity=identity,
                purpose="本轮互动板文件卡读取",
                tool="interactive.board_materials",
                detail={
                    "attachment_id": attachment_id,
                    "board_id": board_id,
                    "turn_id": turn_id,
                    "card_id": card_id,
                    "card_version": card_version,
                    "submission_id": submission_id,
                },
            )
        except Exception as exc:  # noqa: BLE001 - 授权失败按拒绝（失败关闭）
            fact["turn_permission"] = "denied"
            fact["turn_permission_reason"] = "读取授权检查失败：" + type(exc).__name__
            facts.append(fact)
            continue
        verdict = str(decision.get("verdict") or "deny")
        if verdict == "allow":
            try:
                current = attachment_access.current_read_grants.get()
                allowed = set(current or ())
                allowed.add(str(att.id))
                attachment_access.set_read_grants(allowed)
                fact["turn_permission"] = "allowed"
            except Exception:  # noqa: BLE001 - 并入失败如实说明
                fact["turn_permission"] = "denied"
                fact["turn_permission_reason"] = "本轮读取授权集合不可写"
        elif verdict == "approve":
            fact["turn_permission"] = "needs_approval"
            fact["turn_permission_reason"] = "读取这张文件卡需要用户批准"
        else:
            fact["turn_permission"] = "denied"
            fact["turn_permission_reason"] = str(
                decision.get("reason") or "本轮读取授权被拒绝"
            )
        facts.append(fact)
    return facts


# -- 写操作事务封装 ----------------------------------------------------------


async def _run_write(
    tool: "_BoardTool",
    turn: "Any",
    args: Any,
    *,
    action: str,
    before: Mapping[str, Any] | None,
    expected_versions: Mapping[str, Any],
    mutate: Callable[[dict], tuple[dict, dict]],
) -> ToolResult:
    """授权 + 幂等账本 + CAS 板面写入 + 操作落账；冲突只暂停本次受影响步骤。

    #2：**提交成功之后**发一条「板面内容变了」的事件（携带这次写入落库后的
    board_states.seq 作为板面版本）。事件是旁路：发不出去也已经写进库，工具结果不变。
    """
    conn = _conn(tool)
    # 调用方若已经开着一个外层事务，_run_write 自己的 transaction 只是复用、不会
    # 真正 COMMIT：这时也不能发布缓存（由最外层事务提交者或后续读取恢复基线）。
    deferred_outer = has_outer_transaction(conn)
    try:
        with transaction(conn):
            entered = intent_service.begin_operation(
                conn,
                board_id=turn.board_id,
                intent_id=str(args.intent_id),
                action=action,
                operation_key=str(args.operation_key),
                request_payload=args.model_dump(mode="json"),
                before=before or {},
            )
            if not entered.get("ok"):
                return _from_service(action, entered)
            if entered.get("replayed"):
                operation = entered.get("operation") or {}
                return _ok(
                    action,
                    {
                        "board_id": turn.board_id,
                        "intent_id": str(args.intent_id),
                        "intent_version": int((entered.get("intent") or {}).get("version") or 1),
                        "operation_key": str(args.operation_key),
                        "replayed": True,
                        "result": operation.get("result") or {},
                        "after": operation.get("after") or {},
                    },
                    code="replayed",
                )
            saved = board_store.write_board_cas(
                conn,
                turn.board_id,
                expected_versions=dict(expected_versions or {}),
                mutate=mutate,
                reason=f"board_tool:{action}",
            )
            if not saved.get("ok"):
                intent_service.fail_operation(
                    conn,
                    str(entered["operation_id"]),
                    status=intent_service.OP_CONFLICT,
                    error="version_conflict",
                    result={"conflicts": saved.get("conflicts") or []},
                )
                return _fail(
                    action,
                    "version_conflict",
                    "版本冲突：只暂停受影响步骤，其它独立操作可继续",
                    status=ToolStatus.CONFLICT.value,
                    data={
                        "board_id": turn.board_id,
                        "intent_id": str(args.intent_id),
                        "operation_key": str(args.operation_key),
                        "conflicts": saved.get("conflicts") or [],
                        "seq": saved.get("seq"),
                        "intent_still_approved": True,
                    },
                    recoverable=True,
                )
            payload = saved.get("result") or {}
            intent_service.complete_operation(
                conn,
                str(entered["operation_id"]),
                after=payload.get("after") or {},
                result=payload.get("result") or {},
            )
            intent_view = intent_service.get_intent(conn, turn.board_id, str(args.intent_id)) or {}
        # R2 / 方案三：板面写入**已确认提交**之后才发布对象版本缓存。内层 CAS 因为
        # 外层事务无法确认最终提交而延后发布（见 write_board_cas 的 deferred）；这里
        # 在 with transaction 正常退出（COMMIT 成功）后发布，失败 / 回滚不会走到。
        # 发布只是缓存：失败了也不影响已提交的写入，后续读取会由库恢复基线。
        if not deferred_outer:
            try:
                board_store.publish_committed_versions(saved)
            except Exception:  # noqa: BLE001 - 缓存发布失败不影响已提交的结果
                logger.warning("publish committed board versions failed", exc_info=True)
        # #2：成果卡等板面写入**已经提交**，立刻告诉前端这块板面的新版本；
        # 没有 SSE 总线时静默跳过（不影响写入结果）。
        await _publish_intents_changed(
            conn,
            board_id=str(turn.board_id or ""),
            submission_id=str(getattr(turn, "submission_id", "") or ""),
            intent_ids=[str(args.intent_id)],
            reason="board_changed",
            board_version=saved.get("seq"),
            cards_changed=True,
        )
        data = {
            "board_id": turn.board_id,
            "intent_id": str(args.intent_id),
            "intent_version": int(intent_view.get("version") or 1),
            "intent_status": intent_view.get("status"),
            "operation_key": str(args.operation_key),
            "operation_id": entered.get("operation_id"),
            "replayed": False,
            "seq": saved.get("seq"),
            "result": payload.get("result") or {},
            "after": payload.get("after") or {},
            "versions": payload.get("versions") or {},
        }
        return _ok(action, data, code=str(payload.get("code") or "applied"))
    except Exception as exc:  # noqa: BLE001 - 单次工具失败不破坏主循环
        return _redacted_failure(action, exc)


# -- 工具基类 ---------------------------------------------------------------


class _BoardTool(Tool):
    """只从 runtime 可信绑定取板面；参数模型 / 描述来自冻结来源。"""

    action: str = ""
    is_concurrency_safe = False

    def __init__(self, app: Any) -> None:
        self.app = app
        self.description = (
            TOOL_DESCRIPTIONS.get(self.name)
            or _DEFAULT_TOOL_DESCRIPTIONS.get(self.name)
            or "互动板面工具"
        )
        self.arg_model = tool_models.TOOL_ARG_MODELS[self.name]
        self.parameters = board_store and None  # 占位，run 前由注册表用 arg_model 生成
        from agent.tools.contracts import json_schema_for

        self.parameters = json_schema_for(self.arg_model)
        self._apply_argument_descriptions()
        self.is_concurrency_safe = self.name in tool_models.READ_ONLY_TOOLS

    def _apply_argument_descriptions(self) -> None:
        """把 prompts.py 的参数说明补进实际下发的 JSON Schema（唯一文案来源）。"""
        properties = self.parameters.get("properties")
        if not isinstance(properties, dict):
            return
        for name, spec in properties.items():
            if not isinstance(spec, dict) or spec.get("description"):
                continue
            text = argument_description(self.name, str(name))
            if text:
                spec["description"] = text

    async def run(self, **kwargs: Any) -> ToolResult:
        action = self.name
        args, errors = validate_model(self.arg_model, kwargs)
        if args is None:
            return _fail(
                action,
                "invalid_arguments",
                "参数不合法，请修正后重试：" + "；".join(errors[:5]),
                data={"field_errors": errors[:10]},
            )
        try:
            turn = runtime.require_board_turn()
        except runtime.BoardToolUnavailable as exc:
            return _fail(action, exc.code, str(exc), status=ToolStatus.FAILED.value)
        try:
            return await self._run(turn, args)
        except Exception as exc:  # noqa: BLE001
            return _redacted_failure(action, exc)

    async def _run(self, turn: Any, args: Any) -> ToolResult:  # pragma: no cover - 抽象
        raise NotImplementedError


# ---------------------------------------------------------------------------
# 只读工具
# ---------------------------------------------------------------------------


class BoardInspectTool(_BoardTool):
    name = "board_inspect"

    async def _run(self, turn: Any, args: Any) -> ToolResult:
        conn = _conn(self)
        # #28：绑定提交时只看提交当时的冻结快照（A 版），不是当前保存的 B 版；
        # 读不到快照就整体失败（不给当前板面数据，也不当成「零张卡」）。
        state, basis = _submission_basis(self, turn)
        if not basis.get("available", True):
            return _submission_unavailable_failure(self.name, turn, basis)
        visible = _visible_ids(state)
        cards = []
        for card in state.get("cards") or []:
            if not isinstance(card, dict) or str(card.get("id")) not in visible:
                continue
            meta = card.get("meta") if isinstance(card.get("meta"), dict) else {}
            display = meta.get("display") if isinstance(meta.get("display"), dict) else None
            cards.append(
                {
                    "id": str(card["id"]),
                    "kind": str(card.get("kind") or ""),
                    "version": int(card.get("version", 1) or 1),
                    "participation": models.card_participation(card),
                    "checked": bool(card.get("checked", False)),
                    "hidden": bool(card.get("hidden", False)),
                    "folded": bool(card.get("folded", False)),
                    "bookmarked": bool(card.get("bookmarked", False)),
                    "title": str(meta.get("title") or ""),
                    "display": dict(display) if display else None,
                    "content_preview": str(card.get("content") or "")[:120],
                    "file_ref": _card_file_ref(card, _attachments(self)),
                }
            )
        groups = []
        for group in state.get("groups") or []:
            if not isinstance(group, dict) or not models.group_is_visible(dict(state), group):
                continue
            snapshot = _group_snapshot(group, visible_ids=visible)
            # 组参与由成员派生；只列 included 成员，不泄露未参与成员。
            snapshot["participation"] = models.group_participation(dict(state), group)
            groups.append(snapshot)
        links = []
        for link in state.get("links") or []:
            if models.link_visible(dict(state), link):
                links.append(_link_snapshot(link))
        intent_view = intent_service.list_intents_view(conn, turn.board_id)
        waiting = intent_service.list_waiting_view(conn, turn.board_id)
        # 账本：board_finish_intent 必须引用**真实** operation_key 才能收口；只给计数时
        # 模型只能猜键（真实故障 2026-12-10：猜成 i_...:create_dinner_card:v1，而账本键是
        # sub_...:i_...:create-dinner-card-v1 -> unknown_operation_keys -> 意图永久停在
        # approved，结果卡与意图卡/详情同时存在）。账本是模型可见事实，不是内部隐私。
        intents_with_ledger = []
        for raw_intent in intent_view.get("intents") or []:
            if not isinstance(raw_intent, dict):
                intents_with_ledger.append(raw_intent)
                continue
            enriched = dict(raw_intent)
            enriched["ledger"] = intent_service.operation_ledger(
                conn, str(enriched.get("intent_id") or "")
            )
            intents_with_ledger.append(enriched)
        # 成果落地核对：绑定提交时 cards 是 A 版（提交当时），本次意图在提交之后写入的
        # 成果不在其中。真实故障（2026-12-10）：成果卡已在当前板面，模型却按 A 版认定
        # 「卡不见了」-> board_finish_intent(partially_completed) -> 意图永不完成、
        # 自动重试反复烧轮，界面一直显示意图卡与详情。
        # 这里只给**账本里已应用操作的结果**在当前板面的存在性（不展开无关卡片）。
        current_state = _latest_state(self, turn)
        current_cards = {
            str(card.get("id")): card
            for card in (current_state.get("cards") or [])
            if isinstance(card, dict) and card.get("id") and not card.get("deleted")
        }
        applied_results = []
        for raw_intent in intents_with_ledger:
            if not isinstance(raw_intent, dict):
                continue
            for entry in raw_intent.get("ledger") or []:
                if not isinstance(entry, dict):
                    continue
                if str(entry.get("status") or "") != "applied":
                    continue
                result_id = str(entry.get("result_id") or "")
                if not result_id:
                    continue
                card = current_cards.get(result_id)
                meta = (card.get("meta") if isinstance(card, dict) else None) or {}
                applied_results.append(
                    {
                        "intent_id": str(raw_intent.get("intent_id") or ""),
                        "operation_key": str(entry.get("operation_key") or ""),
                        "action": str(entry.get("action") or ""),
                        "result_id": result_id,
                        "present": card is not None,
                        "title": str(meta.get("title") or "") if isinstance(meta, dict) else "",
                        "version": int(card.get("version", 1) or 1) if isinstance(card, dict) else None,
                    }
                )
        return _ok(
            self.name,
            {
                "board_id": turn.board_id,
                "submission_id": turn.submission_id,
                "seq": intent_view.get("seq"),
                "board_identity_source": "runtime_board_turn_context",
                # 本轮读的到底是 A 版（提交快照）还是当前板面：调用方必须能看见。
                "basis": basis,
                "cards": cards,
                "groups": groups,
                "links": links,
                "intents": intents_with_ledger,
                # 当前保存板面里，账本已应用操作的成果是否还在（提交快照 A 版看不到提交后写入）。
                "current_board": {
                    "source": "current_saved",
                    "applied_results": applied_results,
                },
                "operations": intent_view.get("operations") or {},
                "waiting": waiting,
                "counts": {
                    "cards": len(cards),
                    "groups": len(groups),
                    "links": len(links),
                    "not_visible_cards": len(
                        [
                            card
                            for card in state.get("cards") or []
                            if isinstance(card, dict) and not card.get("deleted") and str(card.get("id")) not in visible
                        ]
                    ),
                },
            },
        )


class BoardReadCardsTool(_BoardTool):
    name = "board_read_cards"

    async def _run(self, turn: Any, args: Any) -> ToolResult:
        conn = _conn(self)
        source = str(args.source)
        if source == "submission":
            if not turn.submission_id:
                return _fail(self.name, "submission_unavailable", "当前轮没有提交身份，不能读取提交快照")
            loaded = materials_module.load_submission_snapshot(
                conn, board_id=str(turn.board_id or ""), submission_id=str(turn.submission_id)
            )
            if not loaded.get("available"):
                # #28：显式读提交的路径同样不许把「快照故障」显示成成功读取或空板面。
                if not _submission_row_exists(conn, turn):
                    return _fail(
                        self.name,
                        "submission_not_found",
                        str(
                            getattr(
                                materials_module,
                                "SUBMISSION_READ_FAILED_NOTICE",
                                "读不到这次提交的内容，请重新提交。",
                            )
                        ),
                        status=ToolStatus.FAILED.value,
                        recoverable=False,
                        data={
                            "board_id": str(turn.board_id or ""),
                            "submission_id": str(turn.submission_id or ""),
                            "diagnostics": {
                                "snapshot": str(loaded.get("reason") or "提交快照不存在或不属于当前板面")
                            },
                            "next_step": "resubmit",
                        },
                    )
                basis = {
                    "source": "submission",
                    "submission_id": str(turn.submission_id or ""),
                    "available": False,
                    "fallback": str(loaded.get("reason") or ""),
                    "reason": str(loaded.get("reason") or ""),
                    "created_at": str(loaded.get("createdAt") or ""),
                }
                return _submission_unavailable_failure(self.name, turn, basis)
            snapshot = dict(loaded.get("snapshot") or {})
            basis = {
                "source": "submission",
                "submission_id": str(turn.submission_id or ""),
                "available": True,
                "fallback": "",
                "reason": "",
                "created_at": str(loaded.get("createdAt") or ""),
            }
            raw_cards = snapshot.get("cards") or []
            allowed = {str(card["id"]) for card in raw_cards if isinstance(card, dict) and card.get("id")}
            cards = [dict(card) for card in raw_cards if isinstance(card, dict) and card.get("id")]
        else:
            # #28：绑定提交的轮次里，latest 也是「本轮依据的 A 版」；快照读不到就失败，
            # 绝不退回当前已保存板面（当前板面不是本轮依据，也不是「空结果」）。
            state, basis = _submission_basis(self, turn)
            if not basis.get("available", True):
                return _submission_unavailable_failure(self.name, turn, basis)
            allowed = _visible_ids(state)
            cards = [
                dict(card)
                for card in state.get("cards") or []
                if isinstance(card, dict) and str(card.get("id")) in allowed and not card.get("deleted")
            ]
        requested = [str(item) for item in args.card_ids or []]
        if requested:
            not_readable = [card_id for card_id in requested if card_id not in allowed]
            if not_readable:
                return _fail(
                    self.name,
                    "not_readable",
                    "这些卡片不在本轮获准读取的范围内："
                    + ", ".join(not_readable[:5])
                    + "（未勾选 / 已隐藏 / 不存在，不能通过编号绕过）",
                    status=ToolStatus.FAILED.value,
                    data={"not_readable": not_readable},
                )
            by_id = {str(card["id"]): card for card in cards}
            ordered = [by_id[card_id] for card_id in requested if card_id in by_id]
        else:
            ordered = cards
        offset = int(args.offset)
        limit = int(args.limit)
        page = ordered[offset : offset + limit]
        out = []
        for card in page:
            meta = card.get("meta") if isinstance(card.get("meta"), dict) else {}
            display = meta.get("display") if isinstance(meta.get("display"), dict) else None
            out.append(
                {
                    "id": str(card.get("id")),
                    "kind": str(card.get("kind") or ""),
                    "version": int(card.get("version", 1) or 1),
                    "participation": models.card_participation(card),
                    "content": str(card.get("content") or ""),
                    # 这段文字属于哪个对象（文件卡的 content 是它自身的说明，不是源文件正文）。
                    "content_scope": materials_module.card_content_scope(card),
                    "title": str(meta.get("title") or ""),
                    "checked": bool(card.get("checked", False)),
                    "hidden": bool(card.get("hidden", False)),
                    "display": dict(display) if display else None,
                    # 文件卡的源引用事实：模型据此决定要不要读附件正文（不是正文本身）。
                    "file_ref": _card_file_ref(card, _attachments(self)),
                }
            )
        # R29 修复轮 B：把**本轮实际返回给模型**的这一页卡片记进读取账本
        # （引用工具只从这里取候选，不再重新读当前板面）。只记账不判定：
        # 上面的可见范围过滤已经决定了哪些卡能出现在 out 里。
        _record_card_reads(
            self,
            turn,
            page=page,
            source=source,
            basis=str(basis.get("source") or ""),
        )
        # #3：本轮实际读到的文件卡附件并入本轮 READ 授权（同一网关）——否则随后
        # read_attachment 会被前置 read_allowed 拦掉（重启后 / 任何新轮次都成立）。
        file_reads = await _grant_board_material_reads(self, turn, page)
        return _ok(
            self.name,
            {
                "board_id": turn.board_id,
                # 本轮读的是哪一次提交（无绑定为空串）：调用方能据此核对身份。
                "submission_id": str(turn.submission_id or ""),
                "source": source,
                "basis": basis,
                "offset": offset,
                "limit": limit,
                "total": len(ordered),
                "cards": out,
                # 文件卡的三个事实分开：源可用性 / 本轮权限（历史副本状态在引用详情里）。
                "file_reads": file_reads,
            },
        )


# -- 引用解析（R29 修复轮 B：只引用本轮实际读到的版本） ----------------------


def _reference_requests(args: Any) -> list[dict[str, Any]]:
    """把 references / card_ids 两种写法归一成去重后的请求列表。

    - references：{card_id, version?, note?}，version 是本轮读取结果里看到的版本；
    - card_ids：兼容写法 = 只给 card_id、不指定版本，由读取账本判断是否唯一。
    """
    out: list[dict[str, Any]] = []
    seen: dict[tuple[str, int | None], int] = {}

    def _add(card_id: Any, version: Any, note: Any) -> None:
        text = str(card_id or "").strip()
        if not text:
            return
        try:
            number = int(version) if version is not None else None
        except (TypeError, ValueError):
            number = None
        key = (text, number)
        if key in seen:
            index = seen[key]
            if note and not out[index].get("note"):
                out[index]["note"] = str(note)
            return
        seen[key] = len(out)
        out.append({"card_id": text, "version": number, "note": str(note or "")})

    for item in getattr(args, "references", None) or []:
        _add(
            getattr(item, "card_id", ""),
            getattr(item, "version", None),
            getattr(item, "note", None),
        )
    for raw in getattr(args, "card_ids", None) or []:
        _add(raw, None, None)
    return out


def _fact_int(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _fact_version(fact: Any) -> int:
    return _fact_int(getattr(fact, "card_version", 0))


def _read_version_facts(facts: list[Any]) -> list[dict[str, Any]]:
    """读取账本里某张卡的轻量版本事实（给失败结果 / 诊断，不含正文）。"""
    return [
        {
            "card_version": _fact_version(fact),
            "version_source": str(getattr(fact, "version_source", "") or ""),
            "read_index": _fact_int(getattr(fact, "read_index", 0)),
            "source": str(getattr(fact, "source", "") or ""),
            "archive_version": getattr(fact, "archive_version", None),
        }
        for fact in facts
    ]


def _resolve_reference_candidate(
    reads: list[Any], request: Mapping[str, Any]
) -> dict[str, Any]:
    """用**本轮读取账本**核对一条引用请求（只读，不写库、不猜）。

    规则：

    - 本轮没读到这张卡 → reference_not_read；
    - 指定了 version 但本轮没读到该版本 → reference_version_not_read；
    - 没指定 version 且本轮读到了多个**真的不同**的版本 → reference_version_ambiguous；
    - 恰好一个可证实的候选 → 返回该冻结快照。
    """
    card_id = str(request.get("card_id") or "")
    requested = request.get("version")
    facts = [fact for fact in reads if str(getattr(fact, "card_id", "")) == card_id]
    read_versions = _read_version_facts(facts)
    if not facts:
        return {
            "ok": False,
            "code": "reference_not_read",
            "card_id": card_id,
            "version": requested,
            "read_cards": [],
        }
    if requested is not None:
        matching = [
            fact
            for fact in facts
            if _fact_version(fact) == int(requested)
            or (
                getattr(fact, "archive_version", None) is not None
                and _fact_int(getattr(fact, "archive_version", None)) == int(requested)
            )
        ]
        if not matching:
            return {
                "ok": False,
                "code": "reference_version_not_read",
                "card_id": card_id,
                "version": requested,
                "read_cards": read_versions,
            }
    else:
        matching = facts
    distinct: dict[tuple[Any, ...], Any] = {}
    for fact in matching:
        key = (
            str(getattr(fact, "board_id", "") or ""),
            _fact_version(fact),
            str(getattr(fact, "content_identity", "") or ""),
            str(getattr(fact, "archive_id", "") or ""),
        )
        distinct.setdefault(key, fact)
    if len(distinct) > 1:
        return {
            "ok": False,
            "code": "reference_version_ambiguous",
            "card_id": card_id,
            "version": requested,
            "candidates": _read_version_facts(list(distinct.values())),
            "read_cards": read_versions,
        }
    fact = next(iter(distinct.values()))
    snapshot = getattr(fact, "card", None)
    file_facts = getattr(fact, "file_facts", None)
    return {
        "ok": True,
        "candidate": {
            "card_id": card_id,
            "board_id": str(getattr(fact, "board_id", "") or ""),
            "topic_id": str(getattr(fact, "topic_id", "") or ""),
            "submission_id": str(getattr(fact, "submission_id", "") or ""),
            "card_version": _fact_version(fact),
            "version_source": str(getattr(fact, "version_source", "") or ""),
            "read_index": _fact_int(getattr(fact, "read_index", 0)),
            "read_at": str(getattr(fact, "read_at", "") or ""),
            "read_source": str(getattr(fact, "source", "") or ""),
            "read_basis": str(getattr(fact, "basis", "") or ""),
            "archive_id": str(getattr(fact, "archive_id", "") or ""),
            "archive_version": getattr(fact, "archive_version", None),
            "card": dict(snapshot) if isinstance(snapshot, Mapping) else {},
            "file_facts": dict(file_facts) if isinstance(file_facts, Mapping) else {},
            "note": str(request.get("note") or ""),
        },
    }


def _merge_reference_candidates(
    candidates: list[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """把指向**同一个读取事实**的请求并成一条（只按解析后的读取版本识别）。

    references 显式版本与 card_ids 省略版本会解析到同一份读取账本事实：那是同一次
    引用，不是两次。合并键 = 解析后的卡片 ID + 实际读取版本 + 版本来源；说明保留
    首个非空原文，重复项的空说明不得覆盖已有说明。
    """
    merged: list[dict[str, Any]] = []
    index_by_fact: dict[tuple[str, int, str], int] = {}
    for candidate in candidates:
        key = (
            str(candidate.get("card_id") or ""),
            _fact_int(candidate.get("card_version")),
            str(candidate.get("version_source") or ""),
        )
        position = index_by_fact.get(key)
        if position is None:
            index_by_fact[key] = len(merged)
            merged.append(dict(candidate))
            continue
        if not merged[position].get("note") and candidate.get("note"):
            merged[position]["note"] = str(candidate.get("note"))
    return merged


def _reference_failure_message(error: Mapping[str, Any]) -> str:
    """把解析失败翻译成一句可执行的中文（不暴露内部结构）。"""
    code = str(error.get("code") or "")
    card_id = str(error.get("card_id") or "")
    versions = [
        "v" + str(item.get("card_version"))
        for item in error.get("read_cards") or []
        if item.get("card_version")
    ]
    read_note = "（本轮实际读到：" + "、".join(versions) + "）" if versions else ""
    if code == "reference_version_ambiguous":
        candidates = [
            "v" + str(item.get("card_version"))
            for item in error.get("candidates") or []
            if item.get("card_version")
        ]
        return (
            "同一张卡本轮读到了多个版本（"
            + "、".join(candidates)
            + "），必须用 references 明确 version 才能引用；本次没有写入任何引用。"
        )
    if code == "reference_version_not_read":
        return (
            "本轮没有读到这张卡这个版本" + read_note + "：不能用没读到的版本创建引用，"
            "本次没有写入任何引用。"
        )
    if code == "reference_not_read":
        return (
            "本轮没有实际读到这张卡片"
            + ("（" + card_id + "）" if card_id else "")
            + "：先用 board_read_cards 读取，本次没有写入任何引用。"
        )
    return "这次引用没有通过程序核对，本次没有写入任何引用。"


class ReferenceBoardCardsTool(_BoardTool):
    """把**本轮实际读到**的卡片版本引用到讨论它的用户消息上（只引用，不改卡）。"""

    name = "reference_board_cards"

    async def _run(self, turn: Any, args: Any) -> ToolResult:
        conn = _conn(self)
        board_id = str(getattr(turn, "board_id", "") or "")
        topic_id = str(getattr(turn, "topic_id", "") or "")
        requests = _reference_requests(args)
        if not requests:
            return _fail(
                self.name,
                "invalid_reference",
                "没有可引用的卡片：references 与 card_ids 至少提供一项；本次没有写入任何引用。",
                data={"board_id": board_id, "zero_writes": True},
            )
        # 1. 只用**本轮读取账本**里的候选（由 board_read_cards 写入，模型不可伪造）；
        #    这里不重新读当前板面：用户后来保存的新版本不会被当成「读到过」。
        reads = runtime.current_card_reads()
        resolved: list[dict[str, Any]] = []
        errors: list[dict[str, Any]] = []
        for request in requests:
            outcome = _resolve_reference_candidate(reads, request)
            if outcome.get("ok"):
                resolved.append(outcome["candidate"])
            else:
                errors.append(outcome)
        if errors:
            code = str(errors[0].get("code") or "reference_not_read")
            return _fail(
                self.name,
                code,
                _reference_failure_message(errors[0]),
                status=ToolStatus.FAILED.value,
                recoverable=True,
                data={
                    "board_id": board_id,
                    "zero_writes": True,
                    "errors": errors,
                    "read_cards": [
                        {
                            "card_id": str(getattr(fact, "card_id", "") or ""),
                            **_read_version_facts([fact])[0],
                        }
                        for fact in reads
                    ][:64],
                },
            )
        # 2. 板面 / 话题 / 可见范围核对：读取事实必须属于本轮可信绑定，
        #    冻结快照必须仍是「读取当时可见」的那张卡。
        for candidate in resolved:
            if candidate.get("board_id") != board_id:
                return _fail(
                    self.name,
                    "reference_board_mismatch",
                    "读取事实不属于本轮板面，引用没有写入。",
                    data={"board_id": board_id, "zero_writes": True},
                )
            if candidate.get("topic_id") and topic_id and candidate.get("topic_id") != topic_id:
                return _fail(
                    self.name,
                    "reference_topic_mismatch",
                    "读取事实不属于本轮话题，引用没有写入。",
                    data={"board_id": board_id, "zero_writes": True},
                )
            snapshot = candidate.get("card")
            if (
                not isinstance(snapshot, Mapping)
                or snapshot.get("deleted")
                or snapshot.get("hidden")
                or models.card_participation(dict(snapshot)) != models.PARTICIPATION_INCLUDED
                or str(snapshot.get("id") or "") != candidate.get("card_id")
            ):
                return _fail(
                    self.name,
                    "reference_not_referenceable",
                    "读取快照不在可引用范围（已删除 / 隐藏 / 未参与），引用没有写入。",
                    data={"board_id": board_id, "zero_writes": True},
                )
        # 3. 引用必须挂在**本轮真实用户消息**上（台账身份，不猜）。
        message_id = _turn_user_message(self, turn)
        if not message_id:
            return _fail(
                self.name,
                "message_unavailable",
                "本轮还没有可挂载的用户消息：引用没有写入，原消息不受影响，可以重试。",
                recoverable=True,
                data={"board_id": board_id, "zero_writes": True},
            )
        # 4. 用**冻结的读取快照**归档 + 挂载（不读当前板面；同一张卡多个版本各自归档）。
        #    先合并指向同一个读取事实的请求：references 显式版本与 card_ids 省略版本
        #    解析到同一条读取账本记录时只引用一次（逐卡说明取首个非空原文）。
        resolved = _merge_reference_candidates(resolved)
        snapshots = [
            {
                "card": candidate["card"],
                "cardId": candidate["card_id"],
                "cardVersion": candidate["card_version"],
                "versionSource": candidate["version_source"],
                "readIndex": candidate["read_index"],
                "readAt": candidate["read_at"],
                "readSource": candidate["read_source"],
                "readBasis": candidate["read_basis"],
                "submissionId": candidate["submission_id"],
                "turnId": str(getattr(turn, "turn_id", "") or ""),
                "fileFacts": candidate["file_facts"],
                "archiveId": candidate["archive_id"],
                "note": candidate["note"],
            }
            for candidate in resolved
        ]
        try:
            attached = card_references.archive_and_attach_snapshots(
                conn,
                board_id=board_id,
                topic_id=topic_id,
                message_id=message_id,
                snapshots=snapshots,
                source="model",
                attachments=_attachments(self),
            )
        except card_references.CardReferenceError as exc:
            return _fail(
                self.name,
                exc.code,
                str(exc),
                recoverable=True,
                data={"board_id": board_id, "message_id": message_id, "zero_writes": True},
            )
        # #4：引用已经归档并挂到这条消息上 —— 立刻把**同一份投影**（与 GET 历史页
        # message.cardRefs 完全同形）发给前端，原消息无需刷新就出现引用入口。
        # 投影失败 / 没有总线都只降级：引用已经落库，历史页仍然读得到。
        await _publish_message_card_refs(
            conn,
            message_id=message_id,
            board_id=board_id,
            topic_id=topic_id,
            turn=turn,
        )
        items = []
        for raw_item in attached.get("items") or []:
            if not isinstance(raw_item, Mapping):
                continue
            item = dict(raw_item)
            # 逐卡说明跟着该条实际引用（cardId / cardVersion）返回，不是顶层 note
            # 的复制；items 里没有说明时保持空串，不拿别的卡的说明补位。
            item["note_scope"] = materials_module.CARD_REFERENCE_NOTE_SCOPE
            items.append(item)
        return _ok(
            self.name,
            {
                "board_id": board_id,
                "submission_id": str(turn.submission_id or ""),
                "message_id": message_id,
                "note": str(args.note or ""),
                # 顶层 note 说明的是**整次引用调用**的缘由，不是任何一张卡的正文；
                # 每张卡自己的说明在 items[].note（note_scope=卡片引用说明）。
                "note_scope": materials_module.CARD_REFERENCE_NOTE_SCOPE,
                "count": len(attached.get("refs") or []),
                "refs": attached.get("refs") or [],
                # 每条引用对应的读取版本事实：cardVersion = 本轮读到的版本，
                # version = 归档内容版本（实际打开的那一版）。
                "items": items,
                # 只引用了已经存在的真实归档（本次没有新建内容版本）
                "archived_only": attached.get("reused") or [],
            },
            code="card_references_attached",
        )


# ---------------------------------------------------------------------------
# 意图工具
# ---------------------------------------------------------------------------


class BoardProposeIntentsTool(_BoardTool):
    name = "board_propose_intents"

    async def _run(self, turn: Any, args: Any) -> ToolResult:
        if not turn.submission_id or str(args.submission_id) != turn.submission_id:
            return _fail(
                self.name,
                "submission_binding_mismatch",
                "只能为当前运行上下文绑定的那一次提交提出意图",
            )
        conn = _conn(self)
        payload = intent_service.propose_intents(
            conn,
            board_id=turn.board_id,
            submission_id=str(args.submission_id),
            intents=list(args.intents),
            resolved_question_ids=list(args.resolved_question_ids or []),
        )
        if not payload.get("ok"):
            return _from_service(self.name, payload)
        payload.pop("ok", None)
        payload["requires_confirmation"] = True
        payload["next"] = "awaiting_confirmation"
        # #26：待确认任务生成后发事件，页面无需刷新即可同步虚线卡与任务数。
        await _publish_intents_changed(
            conn,
            board_id=turn.board_id,
            submission_id=str(turn.submission_id or ""),
            intent_ids=[
                str(item.get("intent_id") or "")
                for item in (payload.get("intents") or [])
                if isinstance(item, dict) and item.get("intent_id")
            ],
            reason="proposed",
        )
        return _ok(self.name, payload, status=ToolStatus.AWAITING_APPROVAL.value, code="intents_proposed")


class BoardUpdateIntentTool(_BoardTool):
    name = "board_update_intent"

    async def _run(self, turn: Any, args: Any) -> ToolResult:
        conn = _conn(self)
        payload = intent_service.update_intent(
            conn,
            board_id=turn.board_id,
            intent_id=str(args.intent_id),
            expected_version=int(args.expected_version),
            changes=dict(args.changes or {}),
            resolved_question_ids=list(args.resolved_question_ids or []),
        )
        if not payload.get("ok"):
            return _from_service(self.name, payload)
        status = ToolStatus.AWAITING_APPROVAL.value if payload.get("requires_confirmation") else ToolStatus.COMPLETED.value
        payload.pop("ok", None)
        # #26：意图更新后发同一事件（helper 缺失 / 失败都不影响工具结果）。
        await _publish_intents_changed(
            conn,
            board_id=turn.board_id,
            submission_id=str(
                (payload.get("intent") or {}).get("submission_id")
                if isinstance(payload.get("intent"), dict)
                else ""
            ),
            intent_ids=[str(args.intent_id)],
            reason="updated",
        )
        return _ok(self.name, payload, status=status, code="awaiting_confirmation" if payload.get("requires_confirmation") else "intent_updated")


class BoardWaitForInputTool(_BoardTool):
    name = "board_wait_for_input"

    async def _run(self, turn: Any, args: Any) -> ToolResult:
        if not turn.submission_id or str(args.submission_id) != turn.submission_id:
            return _fail(
                self.name,
                "submission_binding_mismatch",
                "只能为当前运行上下文绑定的那一次提交记录等待",
            )
        conn = _conn(self)
        question = str(args.question)
        persisted = False
        waiting_id = None
        unavailable = False
        # 等待持久化（迁移 49，A 的 submission.get_waiting）；读取失败如实上抛。
        try:
            from agent.interactive import submission as submission_mod

            recorder = getattr(submission_mod, "record_waiting", None)
            if callable(recorder):
                recorded = recorder(
                    conn,
                    board_id=turn.board_id,
                    submission_id=turn.submission_id,
                    question=question,
                    missing_fields=list(args.missing_fields or []),
                    turn_id=turn.turn_id,
                )
                if isinstance(recorded, dict):
                    persisted = bool(recorded.get("id"))
                    waiting_id = recorded.get("id")
            else:
                unavailable = True
        except Exception:  # noqa: BLE001 - 等待未持久化不能阻塞对话呈现
            logger.warning("record_waiting 不可用，问题仍作为对话呈现一次", exc_info=True)
            unavailable = True
        runtime.record_delivered_question(question, missing_fields=list(args.missing_fields or []))
        return _ok(
            self.name,
            {
                "board_id": turn.board_id,
                "submission_id": turn.submission_id,
                "question": question,
                "missing_fields": list(args.missing_fields or []),
                "question_delivered": True,
                "persisted": persisted,
                "waiting_id": waiting_id,
                "waiting_unavailable": unavailable,
            },
            status=ToolStatus.AWAITING_INPUT.value,
            code="question_delivered",
        )


# ---------------------------------------------------------------------------
# 板面写入工具
# ---------------------------------------------------------------------------


class BoardCreateCardTool(_BoardTool):
    name = "board_create_card"

    async def _run(self, turn: Any, args: Any) -> ToolResult:
        conn = _conn(self)
        view, error = _intent_or_error(self, turn, str(args.intent_id))
        if error is not None:
            return error
        gate = _authorization_gate(self.name, view)
        if gate is not None:
            return gate
        scope = _scope_of(view)
        if "create_card" not in set(scope.get("allowed_actions") or []):
            return _fail(self.name, "scope_violation", "本次授权范围没有 create_card，不能在板面创建卡片", status=ToolStatus.FAILED.value)
        used = intent_service.new_objects_used(conn, str(args.intent_id))
        if int(used["cards"]) >= int(scope.get("max_new_cards") or 0):
            return _fail(
                self.name,
                "scope_limit",
                "本次意图允许新建的卡片数量已用完（按整个意图累计，重试不重置）",
                status=ToolStatus.FAILED.value,
                data={"used": used["cards"], "limit": int(scope.get("max_new_cards") or 0)},
            )
        state = _latest_state(self, turn)
        position, position_error = _resolve_position(self, turn, state, args.position)
        if position_error is not None:
            return _fail(self.name, "invalid_position", position_error, data={"position_error": position_error})
        fields: dict[str, Any] = {}
        if args.title:
            fields["meta"] = {"title": str(args.title)}
        if args.width is not None:
            fields["w"] = float(args.width)
        if args.height is not None:
            fields["h"] = float(args.height)
        if position is not None:
            fields["x"] = position["x"]
            fields["y"] = position["y"]
        content = str(args.content)

        def mutate(current: dict) -> tuple[dict, dict]:
            before_ids = {str(card.get("id")) for card in current.get("cards") or [] if isinstance(card, dict)}
            new_state = board.add_card(current, models.REPLY_KIND, content, **fields)
            created = next(
                (
                    card
                    for card in new_state.get("cards") or []
                    if isinstance(card, dict) and str(card.get("id")) not in before_ids
                ),
                None,
            )
            if created is None:
                raise ValueError("创建卡片失败：板面状态没有产生新卡片")
            snapshot = _card_snapshot(created, attachment_service=_attachments(self))
            return new_state, {
                "after": snapshot,
                "result": {
                    "card_id": snapshot["id"],
                    "card": snapshot,
                    "action": "create_card",
                },
                "versions": {"cards": {snapshot["id"]: snapshot["version"]}, "groups": {}, "links": {}},
            }

        return await _run_write(
            self,
            turn,
            args,
            action="create_card",
            before={},
            expected_versions={},
            mutate=mutate,
        )


class BoardUpdateCardTool(_BoardTool):
    name = "board_update_card"

    async def _run(self, turn: Any, args: Any) -> ToolResult:
        view, error = _intent_or_error(self, turn, str(args.intent_id))
        if error is not None:
            return error
        gate = _authorization_gate(self.name, view)
        if gate is not None:
            return gate
        scope = _scope_of(view)
        card_id = str(args.card_id)
        if card_id not in set(scope.get("write_card_ids") or []):
            return _fail(
                self.name,
                "scope_violation",
                "这张卡片不在已确认的写入范围内：查看许可不等于编辑许可",
                status=ToolStatus.FAILED.value,
                data={"card_id": card_id},
            )
        state = _latest_state(self, turn)
        current = _card_by_id(state, card_id)
        if current is None:
            return _fail(self.name, "card_not_found", "卡片不存在或已删除", status=ToolStatus.FAILED.value)
        patch = dict(args.patch or {})
        if "title" in patch:
            meta = dict(current.get("meta") or {}) if isinstance(current.get("meta"), dict) else {}
            meta["title"] = str(patch.pop("title"))
            patch["meta"] = meta
        before = _card_snapshot(current, attachment_service=_attachments(self))

        def mutate(state_in: dict) -> tuple[dict, dict]:
            new_state = board.update_card(state_in, card_id, patch)
            updated = _card_by_id(new_state, card_id)
            if updated is None:
                raise ValueError("更新卡片失败：目标卡片不存在")
            snapshot = _card_snapshot(updated, attachment_service=_attachments(self))
            return new_state, {
                "after": snapshot,
                "result": {
                    "card_id": card_id,
                    "card": snapshot,
                    "changed": int(snapshot["version"]) != int(before["version"]),
                },
                "versions": {"cards": {card_id: snapshot["version"]}, "groups": {}, "links": {}},
            }

        return await _run_write(
            self,
            turn,
            args,
            action="update_card",
            before=before,
            expected_versions={card_id: int(args.expected_version)},
            mutate=mutate,
        )


class BoardMoveCardTool(_BoardTool):
    name = "board_move_card"

    async def _run(self, turn: Any, args: Any) -> ToolResult:
        view, error = _intent_or_error(self, turn, str(args.intent_id))
        if error is not None:
            return error
        gate = _authorization_gate(self.name, view)
        if gate is not None:
            return gate
        scope = _scope_of(view)
        card_id = str(args.card_id)
        if card_id not in set(scope.get("write_card_ids") or []):
            return _fail(self.name, "scope_violation", "这张卡片不在已确认的写入范围内", status=ToolStatus.FAILED.value)
        state = _latest_state(self, turn)
        current = _card_by_id(state, card_id)
        if current is None:
            return _fail(self.name, "card_not_found", "卡片不存在或已删除")
        position, position_error = _resolve_position(self, turn, state, args.position)
        if position_error is not None:
            return _fail(self.name, "invalid_position", position_error)
        before = _card_snapshot(current, attachment_service=_attachments(self))

        def mutate(state_in: dict) -> tuple[dict, dict]:
            new_state = board.update_card(state_in, card_id, {"x": position["x"], "y": position["y"]})
            updated = _card_by_id(new_state, card_id)
            if updated is None:
                raise ValueError("移动卡片失败：目标卡片不存在")
            snapshot = _card_snapshot(updated, attachment_service=_attachments(self))
            return new_state, {
                "after": snapshot,
                "result": {"card_id": card_id, "card": snapshot, "position": position},
                "versions": {"cards": {card_id: snapshot["version"]}, "groups": {}, "links": {}},
            }

        return await _run_write(
            self,
            turn,
            args,
            action="move_card",
            before=before,
            expected_versions={card_id: int(args.expected_version)},
            mutate=mutate,
        )


class BoardGroupCardsTool(_BoardTool):
    name = "board_group_cards"

    async def _run(self, turn: Any, args: Any) -> ToolResult:
        view, error = _intent_or_error(self, turn, str(args.intent_id))
        if error is not None:
            return error
        gate = _authorization_gate(self.name, view)
        if gate is not None:
            return gate
        scope = _scope_of(view)
        card_ids = [str(item) for item in args.card_ids or []]
        state = _latest_state(self, turn)
        visible = _visible_ids(state)
        not_visible = [card_id for card_id in card_ids if card_id not in visible]
        if not_visible:
            return _fail(
                self.name,
                "scope_violation",
                "组操作涉及了不在本轮获准读取范围内的卡片：" + ", ".join(not_visible[:5]),
                status=ToolStatus.FAILED.value,
                data={"not_readable": not_visible},
            )
        allowed_groups = set(scope.get("group_ids") or [])
        target_group_id = str(args.group_id) if args.group_id else None
        if target_group_id is not None and target_group_id not in allowed_groups:
            return _fail(self.name, "scope_violation", "目标分组不在已确认的授权范围内", status=ToolStatus.FAILED.value)
        for card_id in card_ids:
            current_group = models.group_of(state, card_id)
            if current_group is not None and str(current_group["id"]) not in allowed_groups:
                return _fail(
                    self.name,
                    "scope_violation",
                    "受影响的原分组不在已确认的授权范围内：" + str(current_group["id"]),
                    status=ToolStatus.FAILED.value,
                )
        if target_group_id is None:
            used = intent_service.new_objects_used(_conn(self), str(args.intent_id))
            if int(used["groups"]) >= int(scope.get("max_new_groups") or 0):
                return _fail(
                    self.name,
                    "scope_limit",
                    "本次意图允许新建的分组数量已用完（按整个意图累计）",
                    status=ToolStatus.FAILED.value,
                    data={"used": used["groups"], "limit": int(scope.get("max_new_groups") or 0)},
                )
        if target_group_id is not None:
            target_group = _group_by_id(state, target_group_id)
            if target_group is None or not models.group_is_visible(dict(state), target_group):
                return _fail(
                    self.name,
                    "group_not_visible",
                    "目标分组不在当前允许查看的范围内（没有参与中的成员或已删除）",
                    status=ToolStatus.FAILED.value,
                )
        expected, missing = _required_card_versions(args)
        if missing:
            return _fail(
                self.name,
                "expected_versions_required",
                "组操作必须提供全部受影响卡片的 expected_versions",
                data={"missing": missing},
            )
        visible_now = _visible_ids(state)
        before_groups = {
            str(group.get("id")): _group_snapshot(group, visible_ids=visible_now)
            for group in state.get("groups") or []
            if isinstance(group, dict) and models.group_is_visible(dict(state), group)
        }

        def mutate(state_in: dict) -> tuple[dict, dict]:
            if target_group_id is None:
                new_state = board.create_group(state_in, card_ids, str(args.name or ""))
                group = models.group_of(new_state, card_ids[0])
                if group is None:
                    raise ValueError("建组失败：没有产生新分组")
                created = str(group["id"]) not in before_groups
                group_id = str(group["id"])
            else:
                new_state = state_in
                for card_id in card_ids:
                    new_state = board.join_group(new_state, card_id, target_group_id)
                group = _group_by_id(new_state, target_group_id)
                if group is None:
                    raise ValueError("加入分组失败：目标分组不存在")
                created = False
                group_id = target_group_id
            snapshot = _group_snapshot(group, visible_ids=_visible_ids(new_state))
            card_snapshots = [
                _card_snapshot(card, attachment_service=_attachments(self))
                for card in new_state.get("cards") or []
                if isinstance(card, dict) and str(card.get("id")) in card_ids
            ]
            versions = _versions_map(new_state, card_ids, [group_id])
            return new_state, {
                "after": {"group": snapshot, "cards": card_snapshots},
                "result": {
                    "group_id": group_id,
                    "created_group_id": group_id if created else None,
                    "cards": card_ids,
                    "action": "group_cards",
                },
                "versions": versions,
            }

        return await _run_write(
            self,
            turn,
            args,
            action="group_cards",
            before={"groups": list(before_groups.values())},
            expected_versions=expected,
            mutate=mutate,
        )


class BoardOrderGroupTool(_BoardTool):
    name = "board_order_group"

    async def _run(self, turn: Any, args: Any) -> ToolResult:
        view, error = _intent_or_error(self, turn, str(args.intent_id))
        if error is not None:
            return error
        gate = _authorization_gate(self.name, view)
        if gate is not None:
            return gate
        scope = _scope_of(view)
        group_id = str(args.group_id)
        if group_id not in set(scope.get("group_ids") or []):
            return _fail(self.name, "scope_violation", "分组不在已确认的授权范围内", status=ToolStatus.FAILED.value)
        state = _latest_state(self, turn)
        group = _group_by_id(state, group_id)
        if group is None:
            return _fail(self.name, "group_not_found", "分组不存在或已删除")
        if not models.group_is_visible(dict(state), group):
            return _fail(
                self.name,
                "group_not_visible",
                "分组不在当前允许查看的范围内（没有参与中的成员或已删除）",
                status=ToolStatus.FAILED.value,
            )
        visible = _visible_ids(state)
        all_members = [str(item) for item in group.get("members") or []]
        live_members = [item for item in all_members if item in visible]
        if len(live_members) != len(all_members):
            # 不列出未参与成员 id：模型不能靠排序接口反推它们。
            return _fail(
                self.name,
                "group_has_excluded_members",
                "这个分组里还有未参与的成员：不能只对部分成员排序（避免泄露或改动它们）",
                status=ToolStatus.FAILED.value,
            )
        member_order = [str(item) for item in args.member_order or []]
        if sorted(set(member_order)) != sorted(set(live_members)) or len(member_order) != len(set(member_order)):
            return _fail(
                self.name,
                "invalid_member_order",
                "member_order 必须完整且只包含该分组的当前成员",
                data={"members": live_members},
            )
        expected, missing = _required_card_versions(args)
        if missing:
            return _fail(
                self.name,
                "expected_versions_required",
                "顺序调整必须提供全部受影响卡片的 expected_versions",
                data={"missing": missing},
            )
        # 两边合起来：组快照按可见成员过滤（v2）+ 卡片快照带上经附件服务核验的源引用事实（R9）。
        before = {"group": _group_snapshot(group, visible_ids=visible), "cards": [_card_snapshot(_card_by_id(state, cid), attachment_service=_attachments(self)) for cid in live_members if _card_by_id(state, cid) is not None]}

        def mutate(state_in: dict) -> tuple[dict, dict]:
            new_state = state_in
            for index, card_id in enumerate(member_order):
                new_state = board.move_within_group(new_state, group_id, card_id, index)
            new_state = board.set_group_ordered(new_state, group_id, True)
            if args.arrange in ("row", "column"):
                current_group = _group_by_id(new_state, group_id)
                if current_group is not None:
                    gx, gy = float(current_group.get("x") or 0.0), float(current_group.get("y") or 0.0)
                    step_w = board.DEFAULT_CARD_W + board.DEFAULT_CARD_GAP
                    step_h = board.DEFAULT_CARD_H + board.DEFAULT_CARD_GAP
                    for index, card_id in enumerate(member_order):
                        card = _card_by_id(new_state, card_id)
                        if card is None:
                            continue
                        if args.arrange == "row":
                            pos = {"x": gx + board.GROUP_PAD_X + index * step_w, "y": gy + board.GROUP_PAD_TOP}
                        else:
                            pos = {"x": gx + board.GROUP_PAD_X, "y": gy + board.GROUP_PAD_TOP + index * step_h}
                        new_state = board.update_card(new_state, card_id, pos)
            final_group = _group_by_id(new_state, group_id)
            if final_group is None:
                raise ValueError("顺序调整失败：分组不存在")
            card_snapshots = [
                _card_snapshot(card, attachment_service=_attachments(self))
                for card in new_state.get("cards") or []
                if isinstance(card, dict) and str(card.get("id")) in member_order
            ]
            return new_state, {
                "after": {"group": _group_snapshot(final_group, visible_ids=_visible_ids(new_state)), "cards": card_snapshots},
                "result": {
                    "group_id": group_id,
                    "member_order": member_order,
                    "arrange": str(args.arrange),
                    "action": "order_group",
                },
                "versions": _versions_map(new_state, member_order, [group_id]),
            }

        return await _run_write(
            self,
            turn,
            args,
            action="order_group",
            before=before,
            expected_versions=expected,
            mutate=mutate,
        )


class BoardAddLinkTool(_BoardTool):
    name = "board_add_link"

    async def _run(self, turn: Any, args: Any) -> ToolResult:
        view, error = _intent_or_error(self, turn, str(args.intent_id))
        if error is not None:
            return error
        gate = _authorization_gate(self.name, view)
        if gate is not None:
            return gate
        scope = _scope_of(view)
        state = _latest_state(self, turn)
        visible = _visible_ids(state)
        visible_groups = _visible_group_ids(state)
        authorized_groups = {str(item) for item in scope.get("group_ids") or []}
        src = models.normalize_link_endpoint(args.src)
        dst = models.normalize_link_endpoint(args.dst)
        if not src or not dst or src == dst:
            return _fail(
                self.name,
                "invalid_endpoint",
                "关系端点不合法（不能连接同一个对象自身）",
                status=ToolStatus.FAILED.value,
                data={"src": src, "dst": dst},
            )
        for endpoint in (src, dst):
            parsed = models.parse_link_endpoint(endpoint)
            assert parsed is not None
            kind, endpoint_id = parsed
            if kind == "card":
                if endpoint_id not in visible:
                    return _fail(
                        self.name,
                        "scope_violation",
                        "关系端点不在本轮获准读取范围内：" + endpoint,
                        status=ToolStatus.FAILED.value,
                        data={"not_readable": [endpoint_id]},
                    )
                continue
            if endpoint_id not in visible_groups:
                return _fail(
                    self.name,
                    "scope_violation",
                    "关系端点分组不在当前允许查看的范围内（没有参与中的成员或已删除）",
                    status=ToolStatus.FAILED.value,
                )
            if endpoint_id not in authorized_groups:
                return _fail(
                    self.name,
                    "scope_violation",
                    "关系端点分组不在已确认的授权范围内",
                    status=ToolStatus.FAILED.value,
                )
        pair_exists = any(
            isinstance(link, dict)
            and not link.get("deleted")
            and {
                models.normalize_link_endpoint(link.get("src")),
                models.normalize_link_endpoint(link.get("dst")),
            } == {src, dst}
            for link in state.get("links") or []
        )
        if not pair_exists:
            used = intent_service.new_objects_used(_conn(self), str(args.intent_id))
            if int(used["links"]) >= int(scope.get("max_new_links") or 0):
                return _fail(
                    self.name,
                    "scope_limit",
                    "本次意图允许新建的关系数量已用完（按整个意图累计）",
                    status=ToolStatus.FAILED.value,
                    data={"used": used["links"], "limit": int(scope.get("max_new_links") or 0)},
                )
        expected = dict(args.expected_versions or {}) if hasattr(args, "expected_versions") else {}
        before_ids = {
            str(link.get("id"))
            for link in state.get("links") or []
            if isinstance(link, dict)
        }

        def mutate(state_in: dict) -> tuple[dict, dict]:
            new_state = board.add_link(
                state_in,
                src,
                dst,
                direction=bool(args.direction),
                meaning=str(args.meaning or ""),
            )
            links = [
                link
                for link in new_state.get("links") or []
                if isinstance(link, dict)
                and {
                    models.normalize_link_endpoint(link.get("src")),
                    models.normalize_link_endpoint(link.get("dst")),
                } == {src, dst}
            ]
            if not links:
                raise ValueError("建立关系失败：板面状态没有产生链接")
            link = links[0]
            created = str(link.get("id")) not in before_ids
            snapshot = _link_snapshot(link)
            return new_state, {
                "after": snapshot,
                "result": {
                    "link_id": snapshot["id"],
                    "created": created,
                    "src": src,
                    "dst": dst,
                    "action": "add_link",
                },
                "versions": {**_endpoint_versions(new_state, [src, dst]), "links": {snapshot["id"]: snapshot["version"]}},
            }

        before_cards: list[dict[str, Any]] = []
        before_groups: list[dict[str, Any]] = []
        for endpoint in (src, dst):
            parsed = models.parse_link_endpoint(endpoint)
            assert parsed is not None
            kind, endpoint_id = parsed
            if kind == "card":
                card = _card_by_id(state, endpoint_id)
                if card is not None:
                    before_cards.append(
                        _card_snapshot(card, attachment_service=_attachments(self))
                    )
            else:
                group = _group_by_id(state, endpoint_id)
                if group is not None:
                    before_groups.append(_group_snapshot(group, visible_ids=visible))
        return await _run_write(
            self,
            turn,
            args,
            action="add_link",
            before={"cards": before_cards, "groups": before_groups},
            expected_versions={str(key): int(value) for key, value in expected.items()},
            mutate=mutate,
        )


class BoardFinishIntentTool(_BoardTool):
    name = "board_finish_intent"

    async def _run(self, turn: Any, args: Any) -> ToolResult:
        conn = _conn(self)
        payload = intent_service.finish_intent(
            conn,
            board_id=turn.board_id,
            intent_id=str(args.intent_id),
            expected_version=int(args.expected_version),
            outcome=str(args.outcome),
            summary=str(args.summary),
            operation_keys=list(args.operation_keys or []),
        )
        action = self.name
        if not payload.get("ok"):
            return _from_service(action, payload)
        outcome = str(args.outcome)
        status = {
            "completed": ToolStatus.COMPLETED.value,
            "partially_completed": ToolStatus.PARTIALLY_COMPLETED.value,
            "failed": ToolStatus.FAILED.value,
        }.get(outcome, ToolStatus.FAILED.value)
        data = dict(payload)
        data.pop("ok", None)
        data["outcome"] = outcome
        # #2：意图终态（完成 / 部分完成 / 失败）也要实时同步，页面不用刷新才看到状态。
        await _publish_intents_changed(
            conn,
            board_id=str(turn.board_id or ""),
            submission_id=str(getattr(turn, "submission_id", "") or ""),
            intent_ids=[str(args.intent_id)],
            reason="finished",
        )
        return _ok(action, data, status=status, code="intent_" + outcome)


TOOL_CLASSES: tuple[type[_BoardTool], ...] = (
    BoardInspectTool,
    BoardReadCardsTool,
    ReferenceBoardCardsTool,
    BoardProposeIntentsTool,
    BoardUpdateIntentTool,
    BoardWaitForInputTool,
    BoardCreateCardTool,
    BoardUpdateCardTool,
    BoardMoveCardTool,
    BoardGroupCardsTool,
    BoardOrderGroupTool,
    BoardAddLinkTool,
    BoardFinishIntentTool,
)


def build_board_tools(app: Any) -> list[Tool]:
    """板面工具注册工厂（Lead 在 services/app.py 注册；不 import services.app）。"""
    return [tool_class(app) for tool_class in TOOL_CLASSES]
