"""A01 + A03 的恢复端点（W1 交付）。

一行接线（`api/server.py` 由 Lead 改）：

    from agent.api.recovery_routes import build_router
    app.include_router(build_router(ctx))

工厂签名固定 `build_router(ctx) -> APIRouter`，模块级、**不 import
`api/server.py`**（避免循环）。只依赖 ctx 上的：

* `ctx.conn`：库连接（必需）；
* `ctx.instances`（或 `ctx.instance_registry`）：实例归属判定，没有就按 `ctx.conn`
  自己造一个 `InstanceRegistry`（只读用途，不 start）；
* `ctx.turns`：turn 队列（「继续」要真的派发新 turn，必需；缺了就 503）；
* `ctx.turn_journal` / `ctx.instance_id`（可选：复用既有台账与实例身份）；
* `ctx.bindings`（可选：把排队中的接续意图带给新 turn）。

端点（契约 §2.2）：

```
GET  /api/recovery/records?limit=200[&kinds=user_turn,derived_task][&classes=...]
POST /api/recovery/records/{record_id}/continue   {"expected_class","expected_status"}
POST /api/recovery/records/{record_id}/repair     {"expected_class":"orphaned_claim"}
POST /api/recovery/records/{record_id}/ignore     {"expected_class"}
POST /api/recovery/records/{record_id}/requeue    {"expected_state","expected_generation"}
```
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict

from agent.services.recovery import (
    ALL_KINDS,
    ALL_STATES,
    DEFAULT_LIMIT,
    MAX_LIMIT,
    RecoveryConflict,
    RecoveryDispatchError,
    RecoveryInbox,
    RecoveryReadError,
)
from agent.services.topic_recovery import (
    RECOVERY_KIND as TOPIC_RECOVERY_KIND,
    answer_segment_inbox_record,
    inbox_record,
    list_answer_segment_inbox_records,
    list_pending_inbox_records,
)

__all__ = ["build_router"]


class _ContinueBody(BaseModel):
    """客户端把它看到的状态一起回传：状态变了就 409，而不是抢一条别的状态。"""

    model_config = ConfigDict(extra="ignore")

    expected_class: str | None = None
    expected_status: str | None = None
    topic_id: str | None = None


class _ExpectedClassBody(BaseModel):
    model_config = ConfigDict(extra="ignore")

    expected_class: str | None = None


class _ConfirmStoppedBody(BaseModel):
    """F01：用户显式确认「写下这条无归属记录的旧执行者已经停止」。"""

    model_config = ConfigDict(extra="ignore")

    expected_class: str | None = None
    note: str | None = None


class _RequeueBody(BaseModel):
    model_config = ConfigDict(extra="ignore")

    expected_state: str | None = None
    expected_generation: int | None = None


class _RetryAnswerBody(BaseModel):
    """P1-03：话题回答恢复（只重做未完成步骤）。"""

    model_config = ConfigDict(extra="ignore")

    expected_class: str | None = None
    expected_status: str | None = None


def build_router(ctx: Any) -> APIRouter:
    """按 ctx 造出恢复端点（由 Lead 在 `api/server.py` include 一行）。"""
    router = APIRouter(prefix="/api/recovery", tags=["recovery"])

    def _registry() -> Any:
        registry = getattr(ctx, "instance_registry", None)
        if registry is None:
            registry = getattr(ctx, "instances", None)
        if registry is None:
            # 没有归属表时按 ctx.conn 造一个只读判定器（不 start、不写实例行）。
            from agent.storage.instance_registry import InstanceRegistry

            registry = InstanceRegistry(ctx.conn)
        return registry

    def _submitter() -> Any:
        turns = getattr(ctx, "turns", None)
        if turns is None or not hasattr(turns, "submit"):
            return None
        bindings = getattr(ctx, "bindings", None)

        def _submit(message: str, topic_id: str | None, turn_id: str) -> Any:
            intent_id = None
            if bindings is not None:
                try:
                    pending = bindings.peek_intent()
                except Exception:  # noqa: BLE001 - 意图读取失败不影响重发
                    pending = None
                if pending is not None:
                    intent_id = getattr(pending, "intent_id", None)
            return turns.submit(message, topic_id, intent_id=intent_id, turn_id=turn_id)

        return _submit

    def _inbox() -> RecoveryInbox:
        # 每次请求现造：它只是「表 + 归属判定 + 派发通道」的组合，没有缓存状态。
        return RecoveryInbox(
            ctx.conn,
            _registry(),
            turns=getattr(ctx, "turns", None),
            instance_id=getattr(ctx, "instance_id", None),
            submitter=_submitter(),
            journal=getattr(ctx, "turn_journal", None),
        )

    @router.get("/records")
    async def list_records(
        limit: int = 200,
        kinds: str | None = None,
        classes: str | None = None,
    ) -> Any:
        """只读清单：历史恢复事项分类表达，unknown 绝不被当成「死」。

        F05：**读失败绝不伪装成空清单**。任一来源读不动 → 503 + 可读原因；
        前端保留上一次可见的内容、显示可重试原因，而不是把「读失败」显示成
        「没有记录」。

        R14-B / F04-backend：持久化的 `topic_answer_recovery` 记录并入同一清单
        （kind 独立、动作 id=`retry_answer`；只列未完成 pending，answered 不进清单）。
        它和活动轮次（user_turn）/ 派生任务（derived_task）是**不同种类**，互不覆盖。
        """
        raw_kinds = _split(kinds)
        raw_classes = _split(classes)
        include_topic = raw_kinds is None or TOPIC_RECOVERY_KIND in raw_kinds
        inbox_kinds = (
            None
            if raw_kinds is None
            else [kind for kind in raw_kinds if kind in ALL_KINDS]
        )
        # 只保留已知 class：否则 RecoveryInbox._normalise 会把「未知 class」当成
        # 不过滤，调用方以为筛掉了、实际拿到全量。
        inbox_classes = (
            None
            if raw_classes is None
            else [state for state in raw_classes if state in ALL_STATES]
        )
        try:
            listing = None
            if inbox_kinds is None or inbox_kinds:
                if inbox_classes is None or inbox_classes:
                    listing = _inbox().list_records(
                        limit=limit,
                        kinds=inbox_kinds,
                        classes=inbox_classes,
                    )
        except RecoveryReadError as exc:
            return JSONResponse(
                status_code=503,
                content={
                    "ok": False,
                    "incomplete": True,
                    "reason": str(exc),
                    "records": [],
                    "total": None,
                    "shown": 0,
                    "truncated": False,
                },
            )
        payload = (
            listing.to_dict()
            if listing is not None
            else {"records": [], "total": 0, "shown": 0, "truncated": False}
        )
        if include_topic:
            try:
                topic_items = list_pending_inbox_records(ctx.conn)
                # Phase 3C R3：已交付但未最终保存的分段暂存（无 topic_recovery 记录）
                # 也进入既有清单，复用 retry_answer 动作；恢复只读补存、不调模型 / 工具。
                topic_items = topic_items + list_answer_segment_inbox_records(ctx.conn, ctx)
            except Exception as exc:  # noqa: BLE001 - 读失败绝不伪装成空清单
                from agent.trace.redact import sanitize_error_text

                return JSONResponse(
                    status_code=503,
                    content={
                        "ok": False,
                        "incomplete": True,
                        "reason": sanitize_error_text(str(exc))
                        or "话题回答恢复记录读取失败",
                        "records": [],
                        "total": None,
                        "shown": 0,
                        "truncated": False,
                    },
                )
            if raw_classes is not None:
                allowed_classes = set(raw_classes)
                topic_items = [
                    item
                    for item in topic_items
                    if item.get("state_class") in allowed_classes
                ]
            if topic_items:
                merged = list(payload.get("records") or []) + list(topic_items)
                merged.sort(
                    key=lambda item: (
                        str(item.get("created_at") or ""),
                        str(item.get("record_id") or ""),
                    ),
                    reverse=True,
                )
                try:
                    limit_value = int(limit)
                except (TypeError, ValueError):
                    limit_value = DEFAULT_LIMIT
                limit_value = max(1, min(limit_value, MAX_LIMIT))
                total = int(payload.get("total") or 0) + len(topic_items)
                shown = merged[:limit_value]
                payload = {
                    "records": shown,
                    "total": total,
                    "shown": len(shown),
                    "truncated": total > len(shown)
                    or bool(payload.get("truncated")),
                }
        return payload

    @router.get("/records/{record_id}")
    async def get_record_detail(record_id: str) -> Any:
        """单条恢复事项详情（F04）：与清单同形状，刷新后按身份收口用。

        * 话题回答恢复（pending / answered）从持久记录读（answered 也回真实状态，
          便于前端按身份过滤本地已 resolved 的记录）；
        * 既有种类从同一份只读清单按身份取（记录总数有界）；
        * 读失败明确 503，不伪装成「没有这条记录」。
        """
        try:
            item = inbox_record(ctx.conn, record_id)
            if item is None:
                item = answer_segment_inbox_record(ctx.conn, record_id, ctx)
        except Exception as exc:  # noqa: BLE001 - 读失败绝不伪装成 404
            from agent.trace.redact import sanitize_error_text

            return JSONResponse(
                status_code=503,
                content={
                    "ok": False,
                    "incomplete": True,
                    "reason": sanitize_error_text(str(exc))
                    or "话题回答恢复记录读取失败",
                },
            )
        if item is not None:
            return {"ok": True, **item}
        try:
            listing = _inbox().list_records(limit=MAX_LIMIT)
        except RecoveryReadError as exc:
            return JSONResponse(
                status_code=503,
                content={
                    "ok": False,
                    "incomplete": True,
                    "reason": str(exc),
                },
            )
        for record in listing.to_dict()["records"]:
            if str(record.get("record_id") or "") == str(record_id):
                return {"ok": True, **record}
        return JSONResponse(
            status_code=404,
            content={
                "ok": False,
                "code": "recovery_not_found",
                "message": "没有这条恢复记录",
                "record_id": record_id,
            },
        )

    @router.post("/records/{record_id}/confirm-stopped")
    async def confirm_stopped(
        record_id: str, body: _ConfirmStoppedBody | None = Body(default=None)
    ) -> Any:
        """确认「旧执行者已停止」——无归属记录唯一的解锁入口（F01）。"""
        payload = body or _ConfirmStoppedBody()
        result = _inbox().confirm_stopped(
            record_id,
            note=payload.note or "",
            expected_class=payload.expected_class,
        )
        if not result.get("ok"):
            return JSONResponse(status_code=409, content=result)
        return result

    @router.post("/records/{record_id}/continue")
    async def continue_record(record_id: str, body: _ContinueBody | None = Body(default=None)) -> Any:
        """接手一条「被接受但没有执行」的消息，并按原话题重新提交一个 turn。"""
        payload = body or _ContinueBody()
        try:
            result = _inbox().take_over_and_continue(
                record_id,
                expected_class=payload.expected_class,
                expected_status=payload.expected_status,
                topic_id=payload.topic_id,
            )
        except RecoveryConflict as exc:
            return _conflict(str(exc))
        except RecoveryDispatchError as exc:
            # 明确的失败（没有假 200）：关联已经写好，记录不会消失，可稍后重试。
            return JSONResponse(
                status_code=503,
                content={"ok": False, "accepted": False, "conflict": False, "reason": str(exc)},
            )
        return result

    @router.post("/records/{record_id}/repair")
    async def repair_record(record_id: str, body: _ExpectedClassBody | None = Body(default=None)) -> Any:
        """修复「抢占过但没有后继」的记录，让它重新可继续 / 可忽略。"""
        payload = body or _ExpectedClassBody()
        result = _inbox().repair_orphan(record_id, expected_class=payload.expected_class)
        if not result.get("ok"):
            return JSONResponse(status_code=409, content=result)
        return result

    @router.post("/records/{record_id}/ignore")
    async def ignore_record(record_id: str, body: _ExpectedClassBody | None = Body(default=None)) -> Any:
        """用户已知晓：不再提示，原文保留，不产生后继。"""
        payload = body or _ExpectedClassBody()
        result = _inbox().ignore(record_id, expected_class=payload.expected_class)
        if not result.get("ok"):
            return JSONResponse(status_code=409, content=result)
        return result

    @router.post("/records/{record_id}/retry-answer")
    async def retry_answer(
        record_id: str, body: _RetryAnswerBody | None = Body(default=None)
    ) -> Any:
        """重做话题回答（P1-03）：只重装配上下文 / 重做回答，不重跑话题工具。

        幂等：已经成功返回既有结果（不重复生成、不复制消息）；恢复前复核导航
        版本，用户后来的手动选择不会被覆盖（如实 409 topic_application_stale）。
        Phase 3C R3：`answer_seg:<answer_key>` 的已交付分段暂存由同一入口显式
        只读补存为正式回答（非完成状态，不调用模型 / 工具、不重复正式消息）。
        """
        from agent.services.topic_recovery import retry_topic_answer

        payload = body or _RetryAnswerBody()
        result = await retry_topic_answer(
            ctx,
            record_id,
            expected_class=payload.expected_class,
            expected_status=payload.expected_status,
        )
        status_code = int(result.pop("status_code", 200) or 200)
        if not result.get("ok") or status_code != 200:
            # 失败如实给非 2xx；并发「处理中」是 202（结构化 recovery_in_progress）。
            return JSONResponse(status_code=status_code, content=result)
        return result

    @router.post("/records/{record_id}/requeue")
    async def requeue_record(record_id: str, body: _RequeueBody | None = Body(default=None)) -> Any:
        """把一条卡住的 running 派生任务交回队列（条件更新 + 代次递增）。"""
        payload = body or _RequeueBody()
        result = _inbox().requeue_derived(
            record_id,
            expected_state=payload.expected_state,
            expected_generation=payload.expected_generation,
        )
        if not result.get("ok"):
            return JSONResponse(status_code=409, content=result)
        return result

    return router


def _split(value: str | None) -> list[str] | None:
    """`kinds=user_turn,derived_task` → ["user_turn", "derived_task"]。"""
    if not value:
        return None
    parts = [part.strip() for part in str(value).split(",") if part.strip()]
    return parts or None


def _conflict(reason: str) -> JSONResponse:
    return JSONResponse(
        status_code=409,
        content={"ok": False, "conflict": True, "reason": reason},
    )
