"""卡片内预览：HTTP 接口（契约 §3.3）。

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | /api/attachments/{id}/preview | render_for 的结果；?refresh=1 绕过缓存重算 |
| GET | /api/interactive/boards/{boardId}/preview | {"state": {"positions": {cardId: {...}}}} |
| PUT | /api/interactive/boards/{boardId}/preview/{cardId} | 写入单项；attachmentId 与当前卡不一致 → 409 |
| DELETE | /api/interactive/boards/{boardId}/preview/{cardId} | {"ok":true,"deleted":bool} |

三条硬规则：

1. **异步 + 工作线程**：转换成数据是纯计算，走 services/preview.render_for_async（内部
   asyncio.to_thread）；缓存读写留在事件循环线程（共享 sqlite 连接只有一条线程）。
2. **位置按 attachmentId + version 归属**：版本变了（文件被改 / 重新关联）→ 位置回默认，
   并**如实返回当前 version** 供前端比较；旧版本的位置绝不写到新版本上。
3. **位置只允许契约里的键**：未知键一律丢弃，不做"差不多就行"的宽容解析。

不新增事件、不改板面状态：读位置只碰 board_preview_state 这一张表。
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import sqlite3
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, Response

from agent.interactive import board_store
from agent.services import attachment_access
from agent.services import preview as preview_service
from agent.storage.db import transaction

logger = logging.getLogger(__name__)

router = APIRouter()

_BOARD_ID_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,64}$")
_CARD_ID_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")

#: 契约 §3.3 冻结的 position 形状：**只允许这些键**，未知键丢弃
POSITION_KEYS = ("mode", "page", "slide", "sheet", "row", "line", "zoom", "scrollTop")
#: mode 的取值就是渲染器名（和契约 §3.5 的 renderer 一致）
POSITION_MODES = ("image", "pdf", "docx", "xlsx", "pptx", "code")
_MAX_INDEX = 1_000_000
_MAX_SHEET_NAME = 200
_MIN_ZOOM = 0.1
_MAX_ZOOM = 20.0


def register_preview_routes(app) -> None:
    """把预览路由挂到 app 上 —— server.py 里只需要这一行。

    调用位置：与其它 include_router 放在一起（server.py 路由定义区末尾、return app 之前），
    例如紧跟 app.include_router(interactive_router) 之后。
    """
    app.include_router(router)


# ---------------------------------------------------------------------------
# 参数与位置
# ---------------------------------------------------------------------------


def _body(value: Any) -> dict:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise HTTPException(status_code=400, detail="请求体必须是 JSON 对象")
    return value


def _board_id(raw: str) -> str:
    value = str(raw or "").strip()
    if not _BOARD_ID_RE.match(value):
        raise HTTPException(status_code=400, detail="boardId 只能包含字母、数字与 _.-: 且长度 1..64")
    return value


def _card_id(raw: str) -> str:
    value = str(raw or "").strip()
    if not _CARD_ID_RE.match(value):
        raise HTTPException(status_code=400, detail="cardId 只能包含字母、数字与 _.-: 且长度 1..128")
    return value


def _int_or_none(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    if value < 0 or value > _MAX_INDEX:
        return None
    return int(value)


def _float_or_none(value: Any, *, low: float, high: float) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    if number < low or number > high:
        return None
    return number


def normalize_position(raw: Any) -> dict:
    """把请求里的 position 收敛成契约允许的形状（未知键丢弃，非法值丢弃）。"""
    if not isinstance(raw, dict):
        return {}
    out: dict[str, Any] = {}
    mode = raw.get("mode")
    if isinstance(mode, str) and mode in POSITION_MODES:
        out["mode"] = mode
    for key in ("page", "slide", "row", "line"):
        number = _int_or_none(raw.get(key))
        if number is not None:
            out[key] = number
    sheet = raw.get("sheet")
    if isinstance(sheet, str) and sheet.strip():
        out["sheet"] = sheet.strip()[:_MAX_SHEET_NAME]
    zoom = _float_or_none(raw.get("zoom"), low=_MIN_ZOOM, high=_MAX_ZOOM)
    if zoom is not None:
        out["zoom"] = zoom
    scroll = _float_or_none(raw.get("scrollTop"), low=0.0, high=float(_MAX_INDEX))
    if scroll is not None:
        out["scrollTop"] = scroll
    return out


def _load_position(raw: Any) -> dict:
    """库里存的是我们自己写的 JSON；坏数据当"没有位置"，不猜。"""
    if isinstance(raw, dict):
        return raw
    try:
        parsed = json.loads(raw or "{}")
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _current_version(store, attachment_id: str) -> str | None:
    """附件**当前**的版本（附件行不存在时 None：位置也就没有归属可言）。"""
    if not attachment_id:
        return None
    try:
        att = store.get(attachment_id, check=False)
    except Exception:  # noqa: BLE001 - 读附件出问题时不让预览状态接口 500
        return None
    if att is None:
        return None
    return preview_service.attachment_version(att)


def _position_item(
    store, *, attachment_id: str, version: str, position: Any, updated_at: str
) -> dict:
    """单项位置：版本对不上就**回默认**，并把当前版本如实报给前端。"""
    current = _current_version(store, attachment_id)
    stored = _load_position(position)
    if current is None or not version or current == version:
        return {
            "attachmentId": str(attachment_id or ""),
            "version": str(current or version or ""),
            "position": stored,
            "updatedAt": str(updated_at or ""),
        }
    return {
        "attachmentId": str(attachment_id or ""),
        "version": str(current),
        "position": {},
        "updatedAt": str(updated_at or ""),
    }


def _card_attachment_id(card: dict) -> str:
    """卡片当前关联的已保存附件 id（只读 meta.file，与 materials 同一口径）。

    旧卡片把附件登记在 meta.image：那条回退已删除 —— 只认卡片真正在用的那份附件，
    否则「残留的旧字段」会被当成关联，把阅读位置写到不是它现在用的附件上。
    """
    meta = card.get("meta") if isinstance(card.get("meta"), dict) else {}
    block = meta.get("file")
    if isinstance(block, dict):
        for name in ("attachmentId", "attachment_id"):
            value = block.get(name)
            if value:
                return str(value).strip()
    for name in ("attachmentId", "attachment_id"):
        value = meta.get(name)
        if value:
            return str(value).strip()
    return ""


def _find_card(conn: sqlite3.Connection, board_id: str, card_id: str) -> dict:
    loaded = board_store.load_board(conn, board_id)
    for card in loaded["state"].get("cards") or []:
        if isinstance(card, dict) and str(card.get("id")) == card_id:
            return card
    raise HTTPException(status_code=404, detail="这块板面上没有这个卡片")


def _ctx(request: Request):
    return request.app.state.ctx


# ---------------------------------------------------------------------------
# 附件预览
# ---------------------------------------------------------------------------


@router.get("/api/attachments/{attachment_id}/preview")
async def attachment_preview(
    request: Request, attachment_id: str, refresh: int = 0
) -> dict:
    """一个附件的预览数据（契约 §3.2 的 render_for 结果，逐字段原样返回）。

    * **永不 500**：损坏 / 加密 / 旧版 Office / 未支持都是 200 + 真实 status 与 reason；
    * 附件不存在 → 404（与 /content、/relocate 一致）；
    * ?refresh=1 绕过缓存重算（仍然走工作线程）。
    """
    store = _ctx(request).attachments
    att = store.get(attachment_id)
    if att is None:
        raise HTTPException(status_code=404, detail="没有这个附件")
    # 预览同样是读取：先按统一授权网关产生 READ effect（契约 §3.1），再进工作线程解析。
    auth_path = None
    auth_identity = getattr(att, "file_id", None)
    try:
        if getattr(store, "is_source_ref", lambda _a: False)(att):
            resolved = store.resolve_source(attachment_id)
            if resolved.path is None:
                raise HTTPException(
                    status_code=409,
                    detail=resolved.reason or "源文件当前不可用；可以重新指定位置",
                )
            auth_path = resolved.path
        else:
            auth_path, _name = store.content_target(attachment_id)
    except HTTPException:
        raise
    except Exception:  # noqa: BLE001 - 历史记录取不到路径时交给 render_for 如实报错
        auth_path = None
    if auth_path is not None:
        decision = await attachment_access.authorize_read(
            attachment_access.gateway_from_request(request),
            path=auth_path,
            identity=auth_identity,
            purpose=f"预览附件「{att.original_name}」",
            tool="attachment.preview",
            detail={"attachment_id": attachment_id},
        )
        if decision["verdict"] == "deny":
            raise HTTPException(
                status_code=403,
                detail=decision["reason"] or "预览附件被授权拒绝",
            )
        if decision["verdict"] == "approve":
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "pending_approval",
                    "message": "预览附件需要用户批准；批准后会自动执行",
                    "approval_id": decision.get("approval_id"),
                },
            )
    try:
        return await preview_service.render_for_async(
            store, attachment_id, refresh=bool(refresh)
        )
    finally:
        # 客户端提前离开时别让工作线程白跑：下次同附件的请求也会取消上一代
        if await _client_gone(request):
            preview_service.cancel_preview(attachment_id)


async def _client_gone(request: Request) -> bool:
    try:
        return await request.is_disconnected()
    except Exception:  # noqa: BLE001 - 判定不了就当作还在
        return False


# ---------------------------------------------------------------------------
# 板面阅读位置
# ---------------------------------------------------------------------------


@router.get("/api/interactive/boards/{board_id}/preview")
async def get_board_preview(request: Request, board_id: str) -> dict:
    conn = _ctx(request).conn
    store = _ctx(request).attachments
    bid = _board_id(board_id)
    rows = conn.execute(
        "SELECT card_id, attachment_id, version, position, updated_at"
        " FROM board_preview_state WHERE board_id = ?",
        (bid,),
    ).fetchall()
    positions: dict[str, dict] = {}
    for row in rows:
        positions[str(row["card_id"])] = _position_item(
            store,
            attachment_id=str(row["attachment_id"] or ""),
            version=str(row["version"] or ""),
            position=row["position"],
            updated_at=str(row["updated_at"] or ""),
        )
    return {"state": {"positions": positions}}


@router.put("/api/interactive/boards/{board_id}/preview/{card_id}")
async def put_board_preview(
    request: Request, board_id: str, card_id: str, body: dict | None = None
) -> dict:
    """写入一张卡片的阅读位置（**只影响显示**：不写板面状态、不产生表达/意图）。"""
    conn = _ctx(request).conn
    store = _ctx(request).attachments
    bid = _board_id(board_id)
    cid = _card_id(card_id)
    payload = _body(body)
    attachment_id = str(payload.get("attachmentId") or "").strip()
    version = str(payload.get("version") or "").strip()
    position = normalize_position(payload.get("position"))
    if not attachment_id:
        raise HTTPException(status_code=400, detail="attachmentId 不能为空")

    card = _find_card(conn, bid, cid)
    on_card = _card_attachment_id(card)
    if on_card != attachment_id:
        raise HTTPException(
            status_code=409,
            detail=(
                "这张卡片当前关联的附件与请求里的 attachmentId 不一致"
                "（不把阅读位置写到别的附件上）"
            ),
        )

    existing = conn.execute(
        "SELECT attachment_id, version, position, updated_at FROM board_preview_state"
        " WHERE board_id = ? AND card_id = ?",
        (bid, cid),
    ).fetchone()
    current = _current_version(store, attachment_id)
    if version and current and version != current:
        # 旧版本的位置绝不写到新版本上：不写库，回默认并如实报当前版本
        return _position_item(
            store,
            attachment_id=attachment_id,
            version=current,
            position={},
            updated_at=str(existing["updated_at"]) if existing is not None else "",
        )

    updated_at = _now_iso()
    with transaction(conn):
        conn.execute(
            "INSERT OR REPLACE INTO board_preview_state"
            " (board_id, card_id, attachment_id, version, position, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (
                bid,
                cid,
                attachment_id,
                version or (current or ""),
                json.dumps(position, ensure_ascii=False, separators=(",", ":")),
                updated_at,
            ),
        )
    return {
        "attachmentId": attachment_id,
        "version": version or (current or ""),
        "position": position,
        "updatedAt": updated_at,
    }


@router.delete("/api/interactive/boards/{board_id}/preview/{card_id}")
async def delete_board_preview(request: Request, board_id: str, card_id: str) -> dict:
    """删除一张卡片的阅读位置（收起卡片 / 换附件时前端调用）。"""
    conn = _ctx(request).conn
    bid = _board_id(board_id)
    cid = _card_id(card_id)
    with transaction(conn):
        cursor = conn.execute(
            "DELETE FROM board_preview_state WHERE board_id = ? AND card_id = ?",
            (bid, cid),
        )
    return {"ok": True, "deleted": bool(cursor.rowcount)}


def _now_iso() -> str:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).isoformat()


# ---------------------------------------------------------------------------
# Phase 4A2：按需多清晰度图片预览（契约 §3.1/§3.3/§3.4）
# ---------------------------------------------------------------------------
#
# 与上方 /preview JSON 接口完全独立（不改它的行为、缓存或工作线程）：
#   GET /api/attachments/{attachment_id}/image-preview?tier=512
#     * tier 缺省 512，仅固定六档，否则 400；
#     * 附件不存在 404 → 源状态/路径核对（源引用 is_source_ref 走 resolve_source(hash_io=False)，
#       路径不可用/缺失 409；否则 content_target）→ 与 /content 相同 authorize_read
#       （工具 attachment.preview；deny 403 / approve 409 pending_approval；不新增审批触发）；
#     * 授权通过后才查派生缓存索引：
#         - 命中候选：用 A1 resolve_verified_image_snapshot(verify=True, capture_bytes=False) 核对
#           当前内容版本；一致 → 读 payload（校验大小/损坏）→ 200 预览字节 + 8 个 X-QIO 头；
#           版本不同 → invalidate 旧条目并后台入队 → 202；版本空/核对失败 → 不返回旧预览 → 202；
#         - 未命中：绝不为证明不存在而做完整摘要；直接入队 → 202 JSON {"status", "tier"}。
#     * 401（会话中间件）/403/404/409 是终态：不自动回退原图、不重复审批。


def _preview_recipe_version(scheduler: Any, cache: Any) -> str:
    for owner in (scheduler, cache):
        value = getattr(owner, "recipe_version", None) or getattr(owner, "_recipe_version", None)
        if value:
            return str(value)
    try:
        from agent.services.image_preview import IMAGE_PREVIEW_RECIPE_VERSION

        return str(IMAGE_PREVIEW_RECIPE_VERSION)
    except Exception:  # noqa: BLE001
        return ""


def _parse_image_preview_tier(raw: Any) -> int:
    """缺省 512；仅 64/128/256/512/1024/2048。非法（含重复参数?tier=a&tier=b 以外）→ 400。"""
    try:
        from agent.services.image_preview import (
            IMAGE_PREVIEW_DEFAULT_TIER,
            validate_image_preview_tier,
        )
    except Exception:  # noqa: BLE001 - 生成模块缺席时仍按冻结常量校验
        IMAGE_PREVIEW_DEFAULT_TIER = 512
        valid = (64, 128, 256, 512, 1024, 2048)

        def validate_image_preview_tier(value: Any) -> int:
            number = None
            if isinstance(value, int) and not isinstance(value, bool):
                number = value
            elif isinstance(value, str) and re.fullmatch(r"[0-9]{1,6}", value.strip()):
                number = int(value.strip())
            if number not in valid:
                raise ValueError("invalid_tier")
            return int(number)

    if raw is None or (isinstance(raw, str) and raw.strip() == ""):
        raw = IMAGE_PREVIEW_DEFAULT_TIER
    try:
        return int(validate_image_preview_tier(raw))
    except Exception:  # noqa: BLE001 - 所有非法 tier 统一 400，不泄露内部细节
        raise HTTPException(
            status_code=400,
            detail="tier 只接受固定档位 64 / 128 / 256 / 512 / 1024 / 2048（缺省 512）",
        ) from None


def _image_preview_media_hint(name: str) -> str:
    try:
        from agent.services.image_preview import probe_image_source  # noqa: F401
    except Exception:  # noqa: BLE001
        pass
    mapping = {
        ".png": "image/png",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".gif": "image/gif",
        ".webp": "image/webp",
        ".bmp": "image/bmp",
    }
    from pathlib import Path as _Path

    return mapping.get(_Path(str(name or "")).suffix.lower(), "")


def _image_preview_pending_response(status: str, tier: int, reason: str = "") -> JSONResponse:
    """202 JSON：{"status": pending|deferred|unavailable, "tier": T, 可选 reason（安全短码）}。"""
    if status not in ("pending", "deferred", "unavailable"):
        status = "deferred"
    body: dict[str, Any] = {"status": status, "tier": int(tier)}
    if reason and re.fullmatch(r"[a-z][a-z0-9_]{0,47}", str(reason)):
        body["reason"] = str(reason)
    return JSONResponse(
        status_code=202,
        content=body,
        headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
    )


async def _enqueue_image_preview(
    scheduler: Any, attachment_id: str, tier: int, *, path: Any, media_hint: str
) -> JSONResponse:
    """把生成请求交给后台调度器（合并/容量/摘要紧张都在调度器里收敛为 pending/deferred/unavailable）。"""
    if scheduler is None:
        return _image_preview_pending_response("deferred", tier)
    try:
        result = await scheduler.request_generation(
            attachment_id,
            tier,
            path=path,
            media_type_hint=media_hint,
            prefetch=False,
        )
    except asyncio.CancelledError:
        raise
    except Exception:  # noqa: BLE001 - 入队失败不能变成 500：保守回 202 deferred 让前端回退原图
        logger.warning("image preview enqueue failed", exc_info=True)
        return _image_preview_pending_response("deferred", tier, "enqueue_failed")
    if not isinstance(result, dict):
        return _image_preview_pending_response("pending", tier)
    status = str(result.get("status") or "deferred")
    reason = str(result.get("reason") or "")
    return _image_preview_pending_response(status, tier, reason)


def _image_preview_200_headers(entry: Any) -> dict[str, str]:
    return {
        "Cache-Control": "no-store",
        "X-Content-Type-Options": "nosniff",
        "X-QIO-Content-Version": str(entry.content_version),
        "X-QIO-Preview-Recipe": str(entry.recipe_version),
        "X-QIO-Preview-Tier": str(int(entry.tier)),
        "X-QIO-Original-Width": str(int(entry.original_width)),
        "X-QIO-Original-Height": str(int(entry.original_height)),
        "X-QIO-Original-Bytes": str(int(entry.original_bytes)),
        "X-QIO-Preview-Width": str(int(entry.preview_width)),
        "X-QIO-Preview-Height": str(int(entry.preview_height)),
    }


@router.get("/api/attachments/{attachment_id}/image-preview")
async def attachment_image_preview(request: Request, attachment_id: str, tier: str | None = None):
    """按需图片预览（契约 §3.1）：派生预览字节或 202 生成/回退指令；不改 /content、/preview。"""
    tier_value = _parse_image_preview_tier(tier)
    ctx = _ctx(request)
    store = ctx.attachments
    att = store.get(attachment_id, check=False)
    if att is None:
        raise HTTPException(status_code=404, detail="没有这个附件")

    # 1) 来源/路径核对：与 /content 同口径（不合法源不读；不在事件循环做内容摘要）
    from agent.services.attachments import AttachmentContentError, AttachmentError, REFERENCE_MISSING

    auth_identity = getattr(att, "file_id", None)
    auth_path: Any = None
    try:
        if store.is_source_ref(att):
            resolved = store.resolve_source(attachment_id, hash_io=False)
            if resolved.path is None or resolved.state == REFERENCE_MISSING:
                raise HTTPException(
                    status_code=409,
                    detail=resolved.reason or "源文件当前不可用；可以重新指定位置",
                )
            auth_path = resolved.path
        else:
            try:
                auth_path, _name = store.content_target(attachment_id)
            except AttachmentContentError as exc:
                raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    except HTTPException:
        raise
    except AttachmentError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    # 2) 读取授权：与 /content 相同的统一网关 READ effect（tool=attachment.preview）；
    #    deny → 403；approve → 409 {code: pending_approval, ...}（不在这里创建审批）。
    decision = await attachment_access.authorize_read(
        attachment_access.gateway_of(ctx),
        path=auth_path,
        identity=auth_identity,
        purpose=f"预览附件「{att.original_name}」",
        tool="attachment.preview",
        detail={"attachment_id": attachment_id},
    )
    if decision.get("verdict") == "deny":
        raise HTTPException(
            status_code=403,
            detail=decision.get("reason") or "预览附件被授权拒绝",
        )
    if decision.get("verdict") == "approve":
        raise HTTPException(
            status_code=409,
            detail={
                "code": "pending_approval",
                "message": "预览附件需要用户批准；批准后会自动执行",
                "approval_id": decision.get("approval_id"),
                "reason": decision.get("reason"),
            },
        )

    # 3) 授权通过后才取缓存/调度器（懒初始化兜底；测试可注入 app.state.*）
    try:
        from agent.services.image_preview_scheduler import ensure_image_preview_services

        cache, scheduler = ensure_image_preview_services(request.app)
    except Exception:  # noqa: BLE001 - 服务不可用：保守 202 deferred，让前端回退原图
        logger.warning("image preview services unavailable", exc_info=True)
        return _image_preview_pending_response("deferred", tier_value, "service_unavailable")

    recipe = _preview_recipe_version(scheduler, cache)
    media_hint = _image_preview_media_hint(str(getattr(att, "original_name", "") or ""))

    # 4) 只查内存索引（不读盘、不做完整摘要）
    entry = None
    try:
        entry = cache.get(attachment_id, tier_value, recipe_version=recipe or None)
    except TypeError:  # 注入的测试缓存可能不接受 recipe_version 关键字
        try:
            entry = cache.get(attachment_id, tier_value)
        except Exception:  # noqa: BLE001
            entry = None
    except Exception:  # noqa: BLE001 - 索引损坏按未命中（保守重建）
        logger.warning("image preview cache index read failed", exc_info=True)
        entry = None

    if entry is not None:
        # 候选存在：必须先确认当前内容版本仍等于条目绑定的版本，绝不把旧预览当新内容返回。
        current_version = ""
        try:
            outcome = await store.resolve_verified_image_snapshot(
                attachment_id,
                path=auth_path,
                capture_bytes=False,
                verify=True,
            )
            if outcome is not None:
                current_version = str(getattr(outcome, "version", "") or "")
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - 核对失败按不可确认（保守，不返回旧预览）
            current_version = ""

        if current_version and current_version == str(getattr(entry, "content_version", "")):
            # 版本一致：读盘并校验大小（损坏则缓存内部删除条目 → 下面按未命中入队重建）
            try:
                payload = await asyncio.to_thread(cache.read_payload, entry)
            except TypeError:  # 注入的测试缓存 read_payload(entry)
                try:
                    payload = await asyncio.to_thread(cache.read_payload, entry)
                except Exception:  # noqa: BLE001
                    payload = None
            except Exception:  # noqa: BLE001
                logger.warning("image preview cache payload read failed", exc_info=True)
                payload = None
            if isinstance(payload, (bytes, bytearray, memoryview)) and len(payload) > 0 and len(payload) == int(getattr(entry, "size", len(payload))):
                body = bytes(payload)
                try:
                    cache.touch(attachment_id, tier_value, recipe_version=recipe or None)
                except TypeError:
                    try:
                        cache.touch(attachment_id, tier_value)
                    except Exception:  # noqa: BLE001 - LRU 记录失败不影响已校验的响应
                        pass
                except Exception:  # noqa: BLE001
                    pass
                return Response(
                    content=body,
                    status_code=200,
                    media_type=str(getattr(entry, "media_type", "application/octet-stream") or "application/octet-stream"),
                    headers=_image_preview_200_headers(entry),
                )
            # 损坏/大小不符/空 payload：条目已被缓存删除或丢弃 → 下面入队重建（202）
        elif current_version and current_version != str(getattr(entry, "content_version", "")):
            # 版本变化：旧条目（该附件全部档位）全部失效，入队按新版本重新生成
            try:
                await asyncio.to_thread(cache.invalidate_attachment, attachment_id)
            except Exception:  # noqa: BLE001
                try:
                    cache.invalidate_attachment(attachment_id)
                except Exception:  # noqa: BLE001
                    logger.warning("image preview cache invalidate failed", exc_info=True)
        # else: 版本为空/核对失败 → 不返回旧预览、不删条目（可能只是暂时无法确认）；直接入队/202。

    # 5) 未命中 / 已失效 / 无法确认：直接入队（绝不为证明不存在而做完整摘要）
    return await _enqueue_image_preview(
        scheduler, attachment_id, tier_value, path=auth_path, media_hint=media_hint
    )
