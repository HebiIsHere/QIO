"""互动模式：卡片归档 / 消息引用路由（R29-B）。

契约：docs/multi-board-20261207-contract.md §3.3（形状冻结）。

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | /api/interactive/boards/{board_id}/cards/{card_id}/references | 引用过这张卡的真实消息（SQL 分页） |
| GET | /api/interactive/boards/{board_id}/cards/{card_id}/archives | 这张卡可改绑的真实历史归档（只读；不泄路径） |
| GET | /api/interactive/card-references/{ref_id} | 一条引用的详情（正文 / 材料 / 可用性 / 文件事实） |
| POST | /api/interactive/card-references/{ref_id}/detach | 只解绑这一条（state='detached'） |
| POST | /api/interactive/card-references/{ref_id}/rebind | 只把这一条改绑到同一卡片的另一个历史版本 |

三条硬边界：

* **归属校验**：板面必须存在（未知板面 404，不顺手建板面）；卡片 / 引用 id 只接受
  安全字符集；跨板面的归档关联在服务层（attach_to_message）结构化拒绝。
* **分页在 SQL**：列表用 COUNT + LIMIT/OFFSET，不把「当前缓存页」当整份历史。
* **不泄路径**：响应只有文件名 / 大小 / 下载地址（复制制品的既有附件接口），
  不返回 stored_path / source_path / 绝对路径；详情里的 meta 也会去掉路径字段。

业务全部在 agent.interactive.card_references；路由只做参数校验、404/400 映射与转发。
"""

from __future__ import annotations

import logging
import re
import sqlite3

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from agent.interactive import card_references

router = APIRouter()

logger = logging.getLogger(__name__)

#: 板面 / 卡片 / 引用 id 的安全字符集（不拼接路径，只用于 SQL 参数与长度收敛）。
_ID_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,200}$")


def _conn(request: Request) -> sqlite3.Connection:
    return request.app.state.ctx.conn


def _attachments(request: Request) -> object | None:
    """附件服务（AppContext.attachments）：拿不到时服务层按连接位置尽力推导。"""
    ctx = getattr(request.app.state, "ctx", None)
    return getattr(ctx, "attachments", None)


def _identifier(raw: str, label: str) -> str:
    value = (raw or "").strip()
    if not _ID_RE.match(value):
        raise HTTPException(
            status_code=400, detail=label + " 只能包含字母、数字与 _. - : 且长度 1..200"
        )
    return value


def _require_board(conn: sqlite3.Connection, board_id: str) -> None:
    """板面必须真实存在：未知板面 404，读取路径不创建任何行（不猜默认板面）。"""
    row = conn.execute("SELECT id FROM boards WHERE id = ?", (board_id,)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="board_not_found")


class RebindBody(BaseModel):
    """改绑只接收目标归档 id（契约：body {archiveId}）。"""

    archiveId: str = Field(min_length=1, max_length=200)


@router.get("/api/interactive/boards/{board_id}/cards/{card_id}/references")
async def list_card_references(
    request: Request,
    board_id: str,
    card_id: str,
    offset: int = 0,
    limit: int = card_references.DEFAULT_PAGE,
) -> dict:
    """引用过这张卡的真实整话题消息；卡片被删除后历史仍然可读（card.exists=false）。"""
    board = _identifier(board_id, "board_id")
    card = _identifier(card_id, "card_id")
    conn = _conn(request)
    _require_board(conn, board)
    return card_references.card_messages(
        conn,
        board_id=board,
        card_id=card,
        offset=offset,
        limit=limit,
        attachments=_attachments(request),
    )


@router.get("/api/interactive/card-references/{ref_id}")
async def card_reference_detail(request: Request, ref_id: str) -> dict:
    """一条引用的详情：正文 / 材料 / availability / 文件事实 / 来源消息摘要。"""
    reference_id = _identifier(ref_id, "ref_id")
    conn = _conn(request)
    detail = card_references.reference_detail(
        conn, reference_id, attachments=_attachments(request)
    )
    if detail is None:
        raise HTTPException(status_code=404, detail="reference_not_found")
    return detail


@router.post("/api/interactive/card-references/{ref_id}/detach")
async def detach_card_reference(request: Request, ref_id: str) -> dict:
    """只解绑这一条关联；归档与别的消息引用都不动（重复调用幂等）。"""
    reference_id = _identifier(ref_id, "ref_id")
    conn = _conn(request)
    try:
        result = card_references.detach_reference(conn, reference_id)
    except card_references.ReferenceNotFound as exc:
        raise HTTPException(status_code=404, detail="reference_not_found") from exc
    return result


@router.get("/api/interactive/boards/{board_id}/cards/{card_id}/archives")
async def list_card_archives(
    request: Request,
    board_id: str,
    card_id: str,
    topic_id: str | None = None,
    limit: int = 100,
) -> dict:
    """这张卡可改绑的历史归档（只读；可按话题收敛，不返回任何存储路径）。

    列出 cleaned 条目但标 selectable=false：前端可以如实显示「已清理」并禁用，
    不把「归档存在」包装成「可以改绑」。
    """
    board = _identifier(board_id, "board_id")
    card = _identifier(card_id, "card_id")
    conn = _conn(request)
    _require_board(conn, board)
    return card_references.list_card_archives(
        conn,
        board_id=board,
        card_id=card,
        topic_id=topic_id,
        limit=limit,
        attachments=_attachments(request),
    )


@router.post("/api/interactive/card-references/{ref_id}/rebind")
async def rebind_card_reference(
    request: Request, ref_id: str, body: RebindBody
) -> dict:
    """只把这一条 active 引用改绑到同一卡片的另一个真实历史归档。

    失败口径：缺少 / 不合法的参数 400；引用或归档不存在 404；跨板面 / 跨话题 /
    跨卡片 / cleaned / 引用已移除 / 并发冲突 409；响应带稳定 code 与可读原因。
    失败时原引用保持不变，可重试。
    """
    reference_id = _identifier(ref_id, "ref_id")
    archive_id = _identifier(body.archiveId, "archiveId")
    conn = _conn(request)
    try:
        return card_references.rebind_reference(
            conn,
            reference_id,
            archive_id,
            attachments=_attachments(request),
        )
    except (
        card_references.ReferenceNotFound,
        card_references.ArchiveNotFound,
        card_references.MessageNotFound,
    ) as exc:
        raise HTTPException(
            status_code=404, detail=exc.code + ": " + str(exc)
        ) from exc
    except card_references.CardReferenceError as exc:
        # 跨板面 / 跨话题 / 跨卡片 / cleaned / 已移除 / 并发冲突 / 写入失败：
        # 都是「这次改绑不被接受」，原引用保留，带稳定 code 让前端给可读原因与重试。
        raise HTTPException(
            status_code=409, detail=exc.code + ": " + str(exc)
        ) from exc
