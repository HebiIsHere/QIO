# -*- coding: utf-8 -*-
"""卡片归档与消息引用（R29-B；契约 docs/multi-board-20261207-contract.md §3）。

职责
----
* 把卡片在某一版**内容**上归档（interactive_card_archives）：同一 board + card +
  内容哈希复用同一归档与同一 content_version；内容变化才 +1。
* 把归档挂到**实际讨论该卡**的消息上（interactive_message_card_refs）：同消息同归档
  唯一，重复引用幂等；detach 只改本条关联 state='detached'，不删归档、不动别的消息。
* rebind 只把**一条** active 关联的 archive_id 换成同一板面 / 同一话题 / 同一张卡的
  另一个真实历史归档（cleaned 不可改绑）；同消息已有目标版本时去重返回既有结果，
  原引用与别的关联都不动。改绑失败（含事务失败）原引用保持不变。
* 给消息 / 卡片历史 / 详情提供轻量摘要与可用性（readable | retryable | cleaned）。

内容哈希（唯一口径）
--------------------
只覆盖**内容**：kind、content、文字卡 meta.doc（块类型 / 文本 / 标题级别 / 列表有序 /
链接地址 / 代码语言）、文件身份（name / size / attachmentId / 真实字节 sha256）、
遗留链接（href / title）与代码语言。**不覆盖** x/y/w/h、checked/hidden/folded/
bookmarked/participation、selection、display、对象 version、归档时间。
所以移动 / 缩放 / 参与开关 / 重复引用不会产生新版本；同名同大小但字节变化会产生新版。

可用性（诚实口径）
------------------
* 文字卡：readable（正文就在归档里）。
* 文件卡：归档时用现有附件服务确保托管副本（同内容可复用）；
  - 托管副本文件真实存在且可读 -> readable；
  - 附件行已被既有删除 / 清理流程移除（行不存在）-> cleaned（只保留历史标题，
    不提供预览 / 下载）；
  - 行仍在但副本文件暂时读不到 / 没有读取授权 / 副本丢失 -> retryable（可重试，
    绝不谎报已清理）；
  - 归档时就没有登记任何附件身份 -> retryable（不声称清理过）。
* 接口只返回文件名 / 大小 / 下载地址，**不返回任何存储路径**。

事务与重试
----------
archive_card 先在事务外准备文件事实（哈希 / 复用副本 / 必要时复制），再在事务里插入归档；
archive_and_attach 把「归档 + 关联」放进同一事务：任一步失败整体回滚（不留下只有归档没有
引用的半截状态），原消息不受影响，可用同一参数重试。重试幂等由
UNIQUE(board_id, card_id, content_hash) 与 UNIQUE(message_id, archive_id) 保证，不重复归档、
不重复挂载。

边界
----
* 本模块不调用模型、不发事件。
* 可见范围判定仍由 models.selectable_cards / 调用方（board 工具只从
  runtime.require_board_turn 取可信板面）负责；本模块只做「给定卡片内容 -> 归档 +
  引用」与归属核对，不替调用方放宽范围。
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

from agent.interactive import models, text_card
from agent.services import attachment_access
from agent.services.attachments import (
    COPY_MAX_BYTES,
    STATE_CANCELLED,
    STATE_CHANGED,
    STATE_FAILED,
    STATE_MISSING,
    STATE_PREPARED,
    STATE_READY,
)
from agent.services.file_identity import content_sha256
from agent.storage.db import transaction

# --- 常量 ---------------------------------------------------------------

AVAILABILITY_READABLE = "readable"
AVAILABILITY_RETRYABLE = "retryable"
AVAILABILITY_CLEANED = "cleaned"
AVAILABILITY_VALUES = (
    AVAILABILITY_READABLE,
    AVAILABILITY_RETRYABLE,
    AVAILABILITY_CLEANED,
)

REF_STATE_ACTIVE = "active"
REF_STATE_DETACHED = "detached"
REF_STATES = (REF_STATE_ACTIVE, REF_STATE_DETACHED)

DEFAULT_PAGE = 20
MAX_PAGE = 100
MAX_MESSAGE_IDS = 500

#: 计算真实字节哈希的大小上限：超过它只能用附件行里记录的哈希（不猜）。
MAX_HASH_BYTES = 64 * 1024 * 1024

#: 不允许出现在接口 meta / source 快照里的路径字段（接口不泄路径）。
_PATH_KEYS = frozenset(
    {
        "path",
        "storedPath",
        "stored_path",
        "sourcePath",
        "source_path",
        "absolutePath",
        "absolute_path",
        "legacyPaths",
        "legacy_paths",
        "workspacePath",
        "workspace_path",
    }
)

_ARCHIVE_COLUMNS = (
    "id, board_id, topic_id, card_id, content_version, title, kind, content, "
    "meta_json, material_json, content_hash, attachment_id, source_json, archived_at"
)

_REF_SELECT = (
    "SELECT r.id AS ref_id, r.message_id AS message_id, r.archive_id AS archive_id, "
    "r.board_id AS ref_board_id, r.topic_id AS ref_topic_id, r.source AS ref_source, "
    "r.state AS ref_state, r.created_at AS ref_created_at, "
    "a.id AS a_id, a.board_id AS a_board_id, a.topic_id AS a_topic_id, "
    "a.card_id AS a_card_id, a.content_version AS a_content_version, "
    "a.title AS a_title, a.kind AS a_kind, a.content AS a_content, "
    "a.meta_json AS a_meta_json, a.material_json AS a_material_json, "
    "a.content_hash AS a_content_hash, a.attachment_id AS a_attachment_id, "
    "a.source_json AS a_source_json, a.archived_at AS a_archived_at, "
    "m.role AS message_role, m.content AS message_content, "
    "m.created_at AS message_created_at "
    "FROM interactive_message_card_refs r "
    "JOIN interactive_card_archives a ON a.id = r.archive_id "
    "LEFT JOIN messages m ON m.id = r.message_id "
)


# --- 异常 ---------------------------------------------------------------


class CardReferenceError(ValueError):
    """归档 / 引用的可读失败（调用方按 code 映射成 404 / 409 / 重试）。"""

    code = "card_reference_error"

    def __init__(self, message: str, *, code: str | None = None) -> None:
        super().__init__(message)
        self.code = str(code or type(self).code)


class CardNotFound(CardReferenceError):
    code = "card_not_found"


class ArchiveNotFound(CardReferenceError):
    code = "archive_not_found"


class MessageNotFound(CardReferenceError):
    code = "message_not_found"


class ReferenceNotFound(CardReferenceError):
    code = "reference_not_found"


class ReferenceInactive(CardReferenceError):
    """已移除（detached）的引用不能再改绑；原关联保持不变。"""

    code = "reference_inactive"


class BoardMismatch(CardReferenceError):
    code = "board_mismatch"


class TopicMismatch(CardReferenceError):
    """改绑目标必须与原引用属于同一话题（不跨话题搬引用）。"""

    code = "topic_mismatch"


class CardMismatch(CardReferenceError):
    """改绑目标必须是同一张卡的另一版归档（不把引用换成别的卡）。"""

    code = "card_mismatch"


class ArchiveCleaned(CardReferenceError):
    """已按清理规则清除的历史副本不可改绑（只剩历史标题）。"""

    code = "archive_cleaned"


class ReferenceConflict(CardReferenceError):
    """关联在本次读取之后被别的操作改过；不覆盖，原引用保留，可重试。"""

    code = "reference_conflict"


class ReferenceFailed(CardReferenceError):
    code = "reference_failed"


# --- 小工具 -------------------------------------------------------------


def _now() -> str:
    return models.now_iso()


def _new_id(prefix: str) -> str:
    return models.new_id(prefix)


def _text(value: Any) -> str:
    return str(value or "")


def _int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _dumps(value: Any) -> str:
    return models.dumps(value)


def _json_loads(text: Any, fallback: Any) -> Any:
    if not text:
        return fallback
    try:
        return json.loads(str(text))
    except (TypeError, ValueError):
        return fallback


def _field(obj: Any, name: str, default: Any = None) -> Any:
    """同时读 sqlite3.Row / dict / Attachment 数据类，读不到给默认值。"""
    if obj is None:
        return default
    if isinstance(obj, Mapping):
        return obj.get(name, default)
    try:
        return obj[name]
    except (KeyError, IndexError, TypeError):
        return getattr(obj, name, default)


def _path_is_file(raw: Any) -> bool:
    text = _text(raw)
    if not text:
        return False
    try:
        return Path(text).is_file()
    except OSError:
        return False


def _clamp(value: Any, *, default: int, low: int, high: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return max(low, min(number, high))


def _public_value(value: Any) -> Any:
    if isinstance(value, Mapping):
        out: dict[str, Any] = {}
        for key, item in value.items():
            name = _text(key)
            if name in _PATH_KEYS:
                continue
            out[name] = _public_value(item)
        return out
    if isinstance(value, list):
        return [_public_value(item) for item in value]
    return value


def _public_meta(meta: Any) -> dict[str, Any]:
    if not isinstance(meta, Mapping):
        return {}
    cleaned = _public_value(meta)
    return cleaned if isinstance(cleaned, dict) else {}


# --- 附件服务 -----------------------------------------------------------


def _service_for(conn: sqlite3.Connection, attachments: Any = None) -> Any:
    """优先用调用方给的 AttachmentService；否则按连接真实位置尽力推导（生产一致）。"""
    if attachments is not None:
        return attachments
    try:
        from agent.interactive import materials as materials_module

        return materials_module._derive_service(conn)
    except Exception:  # noqa: BLE001 - 推导失败是「没有服务」，不是致命错误
        return None


def _attachment_record(conn: sqlite3.Connection, service: Any, attachment_id: str) -> Any:
    if not attachment_id:
        return None
    if service is not None:
        try:
            att = service.get(attachment_id, check=False)
            if att is not None:
                return att
        except Exception:  # noqa: BLE001 - 行读不到按不存在处理
            pass
    try:
        return conn.execute(
            "SELECT * FROM attachments WHERE id = ?", (str(attachment_id),)
        ).fetchone()
    except sqlite3.Error:
        return None


def _managed_copy_path(service: Any, att: Any) -> Path | None:
    """这条附件记录当前真实的托管副本路径（不存在 / 不是 copy / 不在管理目录 -> None）。"""
    if att is None:
        return None
    if _text(_field(att, "kind")) != "copy":
        return None
    stored = _text(_field(att, "stored_path"))
    if not stored:
        return None
    try:
        path = Path(stored)
        if not path.is_file():
            return None
        if service is not None:
            try:
                if not service.is_managed_path(path):
                    return None
            except Exception:  # noqa: BLE001 - 判定失败按「不是托管副本」
                return None
        return path
    except OSError:
        return None


def _source_file_path(att: Any) -> Path | None:
    raw = _text(_field(att, "source_path"))
    if not raw:
        return None
    try:
        path = Path(raw)
        return path if path.is_file() else None
    except OSError:
        return None


def _hash_file(path: Path) -> str:
    try:
        if int(path.stat().st_size) > MAX_HASH_BYTES:
            return ""
    except OSError:
        return ""
    try:
        return _text(content_sha256(path))
    except Exception:  # noqa: BLE001 - 读不到就不给哈希（不猜）
        return ""


def _attachment_sha(service: Any, att: Any) -> str:
    """附件**内容**的 sha256：优先真实字节，读不到才用记录值。"""
    if att is None:
        return ""
    recorded = _text(_field(att, "content_sha256")) or _text(_field(att, "sha256"))
    copy_path = _managed_copy_path(service, att)
    if copy_path is not None:
        live = _hash_file(copy_path)
        if live:
            return live
        return recorded
    source = _source_file_path(att)
    if source is not None:
        live = _hash_file(source)
        if live:
            return live
    return recorded


# --- 内容规范化 / 哈希 --------------------------------------------------


def _canonical_doc(doc: Any) -> dict[str, Any]:
    """文字卡内容模型的可比较形式：只保留内容，块 id / issues 不进哈希。"""
    blocks: list[dict[str, Any]] = []
    if isinstance(doc, Mapping):
        for raw in doc.get("blocks") or []:
            if not isinstance(raw, Mapping):
                continue
            kind = _text(raw.get("kind"))
            entry: dict[str, Any] = {"kind": kind, "text": _text(raw.get("text"))}
            if kind == "heading":
                entry["level"] = _int(raw.get("level")) or 1
            elif kind == "list":
                entry["ordered"] = bool(raw.get("ordered"))
            elif kind == "code":
                attrs = raw.get("attrs") if isinstance(raw.get("attrs"), Mapping) else {}
                entry["language"] = _text(attrs.get("language"))
            elif kind == "link":
                attrs = raw.get("attrs") if isinstance(raw.get("attrs"), Mapping) else {}
                entry["href"] = _text(attrs.get("href"))
            blocks.append(entry)
        schema = _text(doc.get("schema")) or text_card.TEXT_DOC_SCHEMA
    else:
        schema = text_card.TEXT_DOC_SCHEMA
    return {"schema": schema, "blocks": blocks}


def _meta(card: Mapping[str, Any]) -> dict[str, Any]:
    meta = card.get("meta")
    return dict(meta) if isinstance(meta, Mapping) else {}


def _file_block(meta: Mapping[str, Any]) -> dict[str, Any]:
    block = meta.get("file")
    return dict(block) if isinstance(block, Mapping) else {}


def _declared_attachment_id(meta: Mapping[str, Any]) -> str:
    block = _file_block(meta)
    return (
        _text(block.get("attachmentId"))
        or _text(block.get("attachment_id"))
        or _text(meta.get("attachmentId"))
        or _text(meta.get("attachment_id"))
    )


def _file_identity(card: Mapping[str, Any], att: Any, *, service: Any) -> dict[str, Any] | None:
    """卡片声明的文件身份 + 真实字节哈希（没有文件块 / 不是文件卡 -> None）。"""
    if _text(card.get("kind")) != "file":
        return None
    meta = _meta(card)
    block = _file_block(meta)
    declared = _declared_attachment_id(meta)
    name = _text(block.get("name")) or _text(meta.get("name"))
    if not name and att is not None:
        name = _text(_field(att, "original_name"))
    size = block.get("size") if block.get("size") is not None else meta.get("size")
    size_int = _int(size)
    if size_int <= 0 and att is not None:
        size_int = _int(_field(att, "size_bytes"))
    return {
        "name": name,
        "size": size_int,
        "attachmentId": declared,
        "sha256": _attachment_sha(service, att) if att is not None else "",
    }


def _content_payload(card: Mapping[str, Any], *, file_identity: dict[str, Any] | None) -> dict[str, Any]:
    """内容哈希的规范化输入（只包含契约 §3.1 列出的内容事实）。"""
    kind = _text(card.get("kind"))
    meta = _meta(card)
    payload: dict[str, Any] = {
        "kind": kind,
        "content": _text(card.get("content")),
        "doc": None,
        "file": None,
        "legacy": {},
    }
    if kind == "text":
        payload["doc"] = _canonical_doc(text_card.doc_from_card(dict(card)))
    url_meta = meta.get("url") if isinstance(meta.get("url"), Mapping) else {}
    if kind == "url" or url_meta:
        href = (
            url_meta.get("href")
            or url_meta.get("address")
            or url_meta.get("url")
            or (_text(card.get("content")) if kind == "url" else "")
        )
        payload["legacy"]["url"] = {"href": _text(href), "title": _text(url_meta.get("title"))}
    language = _text(meta.get("language"))
    code_meta = meta.get("code") if isinstance(meta.get("code"), Mapping) else {}
    if not language:
        language = _text(code_meta.get("language"))
    if language:
        payload["legacy"]["codeLanguage"] = language
    if kind == "file":
        payload["file"] = dict(file_identity or {})
    return payload


def _content_hash(payload: Mapping[str, Any]) -> str:
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _payload_without_sha(payload: Mapping[str, Any]) -> dict[str, Any]:
    """去掉字节哈希的内容指纹：只用于「读不到字节时不能证明内容变了」的兼容复用。"""
    copy = dict(payload)
    file_facts = copy.get("file")
    if isinstance(file_facts, Mapping):
        item = dict(file_facts)
        item["sha256"] = ""
        copy["file"] = item
    return copy


# --- 读取快照（R29 修复轮 B：引用锁定实际读到的版本）-------------------------
#
# board_read_cards 把**实际返回给模型**的卡片交给 snapshot_card_facts()；
# 这里只基于「已经读到的那份卡片 dict」做机器可比较的冻结事实：
#
# * snapshot_content_identity：内容身份（不读文件字节、不查附件行），用于同轮
#   重复读取去重与「同卡多版本是否真的不同内容」判定；
# * snapshot_file_facts：卡片里登记的**已校验附件身份**（attachmentId / 托管副本 /
#   已记录字节哈希 / 当时可用性），之后归档复用它，不重新读当前卡片路径。
#
# 真正写归档仍走 _prepare_archive：它只从冻结卡片 dict 取内容，附件按 dict 里的
# attachmentId 解析（不是当前板面的卡），因此不会把用户后来保存的新版本当成读取版。


def _declared_file_identity(card: Mapping[str, Any]) -> dict[str, Any] | None:
    """卡片里**已登记**的文件身份（没有真实字节哈希；不是文件卡 -> None）。"""
    if _text(card.get("kind")) != "file":
        return None
    meta = _meta(card)
    block = _file_block(meta)
    size = block.get("size") if block.get("size") is not None else meta.get("size")
    return {
        "name": _text(block.get("name")) or _text(meta.get("name")),
        "size": _int(size),
        "attachmentId": _declared_attachment_id(meta),
        "sha256": "",
    }


def snapshot_content_identity(card: Mapping[str, Any]) -> str:
    """冻结卡片快照的内容身份（不读文件字节、不查附件行）。

    与归档 content_hash 的口径区别：文件卡用卡片里登记的 attachmentId / 名称 /
    大小代替真实字节哈希。它只用于读取账本内部去重与歧义判定，**不会被当成归档
    内容哈希**（归档仍由 _prepare_archive 用附件的真实事实计算）。
    """
    if not isinstance(card, Mapping):
        return ""
    try:
        return _content_hash(
            _content_payload(card, file_identity=_declared_file_identity(card))
        )
    except Exception:  # noqa: BLE001 - 身份算不出来就退回空串（调用方按「无法证实」处理）
        return ""


def snapshot_file_facts(card: Mapping[str, Any], *, attachments: Any = None) -> dict[str, Any]:
    """文件卡在**读取当时**已校验的附件身份事实（不读文件字节）。

    只记录当时真实拿得到的身份：attachmentId、附件行 kind/state/origin、托管副本
    是否存在、附件行记录的字节哈希、当时的可用性判定。引用归档时复用这些事实，
    不重新读当前卡片路径；读不到就是空事实（不猜、不伪造）。
    """
    if _text(card.get("kind")) != "file":
        return {}
    meta = _meta(card)
    block = _file_block(meta)
    declared = _declared_attachment_id(meta)
    facts: dict[str, Any] = {
        "attachmentId": declared,
        "name": _text(block.get("name")) or _text(meta.get("name")),
        "size": _int(block.get("size") if block.get("size") is not None else meta.get("size")),
        "attachmentKind": "",
        "attachmentState": "",
        "origin": "",
        "copyAttachmentId": "",
        "managedCopy": False,
        "recordedSha256": "",
    }
    if not declared or attachments is None:
        return facts
    att = None
    try:
        att = attachments.get(declared, check=False)
    except Exception:  # noqa: BLE001 - 附件读取失败按「没有这份身份事实」处理
        att = None
    if att is None:
        return facts
    facts["attachmentKind"] = _text(_field(att, "kind"))
    facts["attachmentState"] = _text(_field(att, "state"))
    facts["origin"] = _text(_field(att, "origin"))
    recorded = _text(_field(att, "content_sha256")) or _text(_field(att, "sha256"))
    if recorded:
        facts["recordedSha256"] = recorded
    copy_id = _text(_field(att, "id"))
    if _managed_copy_path(attachments, att) is not None:
        facts["managedCopy"] = True
        facts["copyAttachmentId"] = copy_id
    return facts


def _file_identity_from_archive(archive: Mapping[str, Any]) -> dict[str, Any] | None:
    source = _archive_source(archive)
    facts = source.get("file") if isinstance(source.get("file"), Mapping) else None
    if not isinstance(facts, Mapping):
        return None
    return {
        "name": _text(facts.get("name")),
        "size": _int(facts.get("size")),
        "attachmentId": _text(facts.get("declaredAttachmentId"))
        or _text(facts.get("attachmentId")),
        "sha256": _text(facts.get("sha256")),
    }


def _payload_for_archive(archive: Mapping[str, Any]) -> dict[str, Any]:
    """把一条归档还原成内容哈希输入（只使用归档里保存的内容事实）。"""
    card = {
        "kind": _text(archive.get("kind")),
        "content": _text(archive.get("content")),
        "meta": _json_loads(archive.get("meta_json"), {}),
    }
    return _content_payload(card, file_identity=_file_identity_from_archive(archive))


def _find_compatible_archive(
    conn: sqlite3.Connection,
    board_id: str,
    card_id: str,
    payload: Mapping[str, Any],
) -> sqlite3.Row | None:
    """内容只有「字节哈希读不到」这一处差异时，复用已有归档（临时读不到重试不增版）。

    只在文件卡的字节哈希缺失 / 归档时也缺失时生效；两边哈希都已知且不同 -> 不复用
    （那正是「同名同大小但字节变化」要产生新版本的情形）。
    """
    file_facts = payload.get("file")
    if not isinstance(file_facts, Mapping):
        return None
    current_sha = _text(file_facts.get("sha256"))
    target = _content_hash(_payload_without_sha(payload))
    rows = conn.execute(
        "SELECT " + _ARCHIVE_COLUMNS + " FROM interactive_card_archives "
        "WHERE board_id = ? AND card_id = ? ORDER BY content_version DESC LIMIT 50",
        (board_id, card_id),
    ).fetchall()
    for row in rows:
        archive = _archive_facts(row)
        archive_payload = _payload_for_archive(archive)
        archive_file = archive_payload.get("file")
        if not isinstance(archive_file, Mapping):
            continue
        stored_sha = _text(archive_file.get("sha256"))
        if stored_sha and current_sha and stored_sha != current_sha:
            continue
        if _content_hash(_payload_without_sha(archive_payload)) == target:
            return row
    return None


# --- 显示标题（#5：文字卡 / 文件卡引用都显示「未命名卡片」）-----------------
#
# 用户能看到的标题只来自**被引用的那一版**：旧归档里没有标题时，从归档自己的
# content / meta / material 快照推导，绝不读当前卡片（后来改名不会改写旧引用）。
# 显式标题永远优先；推导只填空，不覆盖已有标题。

#: 推导标题的最大长度（UI 胶囊一行放得下；更长的部分截断并加省略号）。
_TITLE_MAX_CHARS = 40

_MD_IMAGE_RE = re.compile(r"!\[([^\]]*)\]\([^)]*\)")
_MD_LINK_RE = re.compile(r"\[([^\]]*)\]\([^)]*\)")
_MD_BLOCK_PREFIX_RE = re.compile(
    r"^\s{0,3}(?:#{1,6}\s+|>\s*|[-*+]\s+|\d+[.)]\s+)"
)
_MD_INLINE_MARK_RE = re.compile(r"[*_`~]+")


def _clip_title(text: str) -> str:
    """把一行文字压成可当标题的一行；过长截断并加省略号（不写会永久的硬编码）。"""
    cleaned = " ".join(str(text or "").split())
    if len(cleaned) > _TITLE_MAX_CHARS:
        cleaned = cleaned[: _TITLE_MAX_CHARS - 1].rstrip() + "…"
    return cleaned


def _content_first_line(content: Any) -> str:
    """卡片正文里第一个有内容的行，去掉 markdown 记号（标题 / 列表 / 引用 / 强调 / 链接）。"""
    for raw in str(content or "").splitlines():
        line = raw.strip()
        if not line or line.startswith("```"):
            continue
        line = _MD_IMAGE_RE.sub(r"\1", line)
        line = _MD_LINK_RE.sub(r"\1", line)
        line = _MD_BLOCK_PREFIX_RE.sub("", line).strip()
        # 表格行只取第一格；行内强调 / 行内代码记号去掉。
        if line.startswith("|"):
            line = line.strip("|").split("|")[0].strip()
        line = _MD_INLINE_MARK_RE.sub("", line).strip()
        if line:
            return line
    return ""


def _file_card_name(meta: Mapping[str, Any]) -> str:
    """文件卡的显示名称：卡片标题之外的「当时文件名」。"""
    block = _file_block(meta)
    return _text(block.get("name")) or _text(meta.get("name"))


def card_title(card: Mapping[str, Any]) -> str:
    """卡片的显示标题（写归档时冻结进 title 列的唯一口径）。

    优先顺序：
    * 显式标题（meta.title）；
    * 文字卡 / 成果卡：正文首行（去 markdown 记号、截断）；
    * 文件卡：卡片显示名称 → 当时文件名；
    * 都没有：空串（由界面用兜底文案，后端不编造名称）。
    """
    meta = _meta(card)
    explicit = _text(meta.get("title")).strip()
    if explicit:
        return explicit[:500]
    kind = _text(card.get("kind"))
    if kind == "file":
        name = _file_card_name(meta)
        if name:
            return name[:500]
        return ""
    if kind in ("text", "reply", ""):
        clipped = _clip_title(_content_first_line(card.get("content")))
        if clipped:
            return clipped
    return ""


def archive_title(archive: Mapping[str, Any]) -> str:
    """一条归档的显示标题：归档时的标题优先，旧空标题按**归档快照**兼容推导。

    只读归档行自己的 content / meta_json / material_json —— 不使用当前板面或源文件，
    因此旧引用的名称不会随卡片后来改名 / 改内容而改变。
    """
    stored = _text(archive.get("title")).strip()
    if stored:
        return stored[:500]
    kind = _text(archive.get("kind"))
    meta = _json_loads(archive.get("meta_json"), {})
    meta = dict(meta) if isinstance(meta, Mapping) else {}
    derived = card_title(
        {"kind": kind, "content": _text(archive.get("content")), "meta": meta}
    )
    if derived:
        return derived
    if kind == "file":
        material = _json_loads(archive.get("material_json"), {})
        facts = material.get("file") if isinstance(material, Mapping) else None
        name = _text(facts.get("name")) if isinstance(facts, Mapping) else ""
        if name:
            return name[:500]
    return ""


def _material_snapshot(
    card: Mapping[str, Any], *, file_identity: dict[str, Any] | None
) -> dict[str, Any]:
    """归档时的材料快照（文件身份 / 链接 / 代码块），供详情与历史阅读。"""
    payload: dict[str, Any] = {"file": None, "links": [], "codeBlocks": []}
    if file_identity:
        payload["file"] = dict(file_identity)
    kind = _text(card.get("kind"))
    meta = _meta(card)
    if kind == "text":
        doc = _canonical_doc(text_card.doc_from_card(dict(card)))
        for block in doc.get("blocks") or []:
            if block.get("kind") == "link":
                payload["links"].append(
                    {"title": _text(block.get("text")), "href": _text(block.get("href"))}
                )
            elif block.get("kind") == "code":
                payload["codeBlocks"].append(
                    {"language": _text(block.get("language")), "text": _text(block.get("text"))}
                )
        return payload
    url_meta = meta.get("url") if isinstance(meta.get("url"), Mapping) else {}
    if url_meta:
        payload["links"].append(
            {"title": _text(url_meta.get("title")), "href": _text(url_meta.get("href"))}
        )
    language = _text(meta.get("language"))
    code_meta = meta.get("code") if isinstance(meta.get("code"), Mapping) else {}
    if not language:
        language = _text(code_meta.get("language"))
    if language:
        payload["codeBlocks"].append({"language": language, "text": _text(card.get("content"))})
    return payload


# --- 归档行读取 ---------------------------------------------------------


def _select_archive(conn: sqlite3.Connection, archive_id: str) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT " + _ARCHIVE_COLUMNS + " FROM interactive_card_archives WHERE id = ?",
        (str(archive_id),),
    ).fetchone()


def _find_archive(
    conn: sqlite3.Connection, board_id: str, card_id: str, content_hash: str
) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT " + _ARCHIVE_COLUMNS + " FROM interactive_card_archives "
        "WHERE board_id = ? AND card_id = ? AND content_hash = ?",
        (board_id, card_id, content_hash),
    ).fetchone()


def _max_version(conn: sqlite3.Connection, board_id: str, card_id: str) -> int:
    row = conn.execute(
        "SELECT COALESCE(MAX(content_version), 0) AS version FROM interactive_card_archives "
        "WHERE board_id = ? AND card_id = ?",
        (board_id, card_id),
    ).fetchone()
    return _int(row["version"]) if row is not None else 0


def latest_archive(
    conn: sqlite3.Connection, *, board_id: str, card_id: str
) -> dict[str, Any] | None:
    """这张卡最近一次归档的可读摘要（没有归档 -> None）。"""
    row = conn.execute(
        "SELECT " + _ARCHIVE_COLUMNS + " FROM interactive_card_archives "
        "WHERE board_id = ? AND card_id = ? ORDER BY content_version DESC LIMIT 1",
        (_text(board_id), _text(card_id)),
    ).fetchone()
    if row is None:
        return None
    return _archive_facts(row)


def topic_archive(
    conn: sqlite3.Connection, *, board_id: str, card_id: str, topic_id: str = ""
) -> dict[str, Any] | None:
    """这张卡在**本话题里真实被引用过**的最近归档（模型可引用的「已读归档」依据）。

    只认同一板面 + 同一话题里已经挂到消息上的归档：没被真实引用过的归档
    （别的板面 / 别的话题）不在这里放行，避免「归档存在」被当成「模型读过」。
    没绑定话题（topic_id 为空）时只按板面收敛。
    """
    board = _text(board_id).strip()
    card = _text(card_id).strip()
    topic = _text(topic_id).strip()
    if not board or not card:
        return None
    sql = (
        _REF_SELECT
        + "WHERE r.board_id = ? AND a.board_id = ? AND a.card_id = ? AND r.state = ?"
    )
    params: list[Any] = [board, board, card, REF_STATE_ACTIVE]
    if topic:
        sql += " AND r.topic_id = ?"
        params.append(topic)
    sql += " ORDER BY a.content_version DESC, r.created_at DESC LIMIT 1"
    row = conn.execute(sql, tuple(params)).fetchone()
    if row is None:
        return None
    facts = _archive_facts(_row_archive(row))
    facts["refId"] = _text(_field(row, "ref_id"))
    facts["refState"] = _text(_field(row, "ref_state"))
    return facts


def _archive_facts(row: Any) -> dict[str, Any]:
    if row is None:
        return {}
    return {
        "id": _text(_field(row, "id")),
        "board_id": _text(_field(row, "board_id")),
        "topic_id": _text(_field(row, "topic_id")),
        "card_id": _text(_field(row, "card_id")),
        "content_version": _int(_field(row, "content_version")),
        "title": _text(_field(row, "title")),
        "kind": _text(_field(row, "kind")),
        "content": _text(_field(row, "content")),
        "meta_json": _text(_field(row, "meta_json")) or "{}",
        "material_json": _text(_field(row, "material_json")) or "{}",
        "content_hash": _text(_field(row, "content_hash")),
        "attachment_id": _text(_field(row, "attachment_id")),
        "source_json": _text(_field(row, "source_json")) or "{}",
        "archived_at": _text(_field(row, "archived_at")),
    }


def _row_archive(row: Any) -> dict[str, Any]:
    """把联表行（r.* + a.* 别名）还原成归档事实。"""
    return {
        "id": _text(_field(row, "a_id")),
        "board_id": _text(_field(row, "a_board_id")),
        "topic_id": _text(_field(row, "a_topic_id")),
        "card_id": _text(_field(row, "a_card_id")),
        "content_version": _int(_field(row, "a_content_version")),
        "title": _text(_field(row, "a_title")),
        "kind": _text(_field(row, "a_kind")),
        "content": _text(_field(row, "a_content")),
        "meta_json": _text(_field(row, "a_meta_json")) or "{}",
        "material_json": _text(_field(row, "a_material_json")) or "{}",
        "content_hash": _text(_field(row, "a_content_hash")),
        "attachment_id": _text(_field(row, "a_attachment_id")),
        "source_json": _text(_field(row, "a_source_json")) or "{}",
        "archived_at": _text(_field(row, "a_archived_at")),
    }


def _archive_source(archive: Mapping[str, Any]) -> dict[str, Any]:
    value = _json_loads(archive.get("source_json"), {})
    return dict(value) if isinstance(value, Mapping) else {}


# --- 可用性 -------------------------------------------------------------


#: 归档副本的核对状态（file payload.copyState）——历史副本**自身**的事实。
COPY_STATE_READY = "ready"
COPY_STATE_MISSING = "missing"
COPY_STATE_CLEANED = "cleaned"
COPY_STATE_HASH_MISMATCH = "hash_mismatch"
COPY_STATE_UNREADABLE = "unreadable"

#: 归档时没有取得托管副本时的固定原因（旧归档也按这句解释）。
_NO_COPY_REASON = (
    "这张文件卡归档时没有取得 QIO 托管副本（只登记了原位置）："
    "历史版本不能用当前源文件冒充，本次不打开；重新提交或重新引用后会保存副本"
)


def _turn_read_permission(attachment_id: str) -> tuple[bool | None, str]:
    """这份附件**本轮**是否获准读取（只作为独立事实返回，不参与历史副本判定）。"""
    if not attachment_id:
        return None, ""
    try:
        allowed = attachment_access.read_allowed(attachment_id)
    except Exception:  # noqa: BLE001 - 授权查表失败按未知处理
        return None, "读取授权当前无法核对"
    if allowed:
        return True, ""
    return False, "当前轮次没有读取这份附件的授权（只影响本轮读取，不影响历史副本是否还在）"


def _source_availability(conn: sqlite3.Connection, service: Any, attachment_id: str) -> tuple[bool, str]:
    """源文件当前是否还能读（与历史副本状态是两件事）。"""
    att = _attachment_record(conn, service, attachment_id) if attachment_id else None
    if att is None:
        return False, "找不到这个附件记录" if attachment_id else "没有登记附件身份"
    if _managed_copy_path(service, att) is not None:
        return True, ""
    if _source_file_path(att) is not None:
        return True, ""
    return False, _text(_field(att, "error")) or "登记的文件当前不可读"


def _availability(
    conn: sqlite3.Connection, archive: Mapping[str, Any], service: Any
) -> tuple[str, str | None, dict[str, Any] | None]:
    """历史副本状态（readable / retryable / cleaned）+ 可读原因 + 文件事实。

    纪律（#3）：

    * availability 只回答「**归档时的副本**还在不在、内容对不对」；
    * **不把当前轮次的读取授权算进历史副本状态**（轮内事件 / 历史页会因此把还好的
      副本标成 retryable）；本轮权限作为独立事实放在 file.turnPermitted；
    * **禁止用当前源文件冒充旧版副本**：没有托管副本就是 retryable + 具体原因，
      即使原文件现在可读也不把它当成「历史版本」返回下载地址。
    """
    kind = _text(archive.get("kind"))
    if kind != "file":
        return AVAILABILITY_READABLE, None, None
    source = _archive_source(archive)
    facts = source.get("file") if isinstance(source.get("file"), Mapping) else {}
    copy_id = _text(archive.get("attachment_id")) or _text(
        facts.get("copyAttachmentId")
    )
    declared_id = (
        _text(facts.get("declaredAttachmentId")) or _text(facts.get("attachmentId"))
    )
    name = _text(facts.get("name")) or archive_title(archive)
    size = _int(facts.get("size"))
    recorded_sha = _text(facts.get("sha256"))
    file_payload: dict[str, Any] = {
        "available": False,
        "name": name,
        "size": size,
        # --- 三个事实分开（#3）：历史副本状态 / 源可用性 / 本轮权限 -------------
        "copyState": COPY_STATE_MISSING,
        "copyAttachmentId": copy_id,
        "contentSha256": recorded_sha,
        "hashVerified": None,
        "sourceAvailable": False,
        "sourceReason": "",
        "turnPermitted": None,
        "turnPermissionReason": "",
    }
    source_ok, source_reason = _source_availability(conn, service, declared_id or copy_id)
    file_payload["sourceAvailable"] = source_ok
    file_payload["sourceReason"] = source_reason
    permitted, permission_reason = _turn_read_permission(copy_id or declared_id)
    file_payload["turnPermitted"] = permitted
    file_payload["turnPermissionReason"] = permission_reason
    att_id = copy_id or declared_id
    if not att_id:
        return (
            AVAILABILITY_RETRYABLE,
            "这张文件卡归档时没有登记已保存的附件（没有可读的托管副本）",
            file_payload,
        )
    # 先按附件身份核对「归档时的那份材料还在不在」：行都不在 = 已按既有清理规则移除，
    # 这才是 cleaned（不能因为「没有托管副本」就一律报 retryable —— 那会把已清理的历史
    # 版本说成「可以重试」，也会让改绑把 cleaned 目标当成可选项）。
    att = _attachment_record(conn, service, att_id)
    if att is None:
        file_payload["copyState"] = COPY_STATE_CLEANED
        return (
            AVAILABILITY_CLEANED,
            "这份附件的托管副本已按既有清理规则移除，只保留历史标题",
            file_payload,
        )
    if not copy_id:
        # 只有归档时声明的源附件、没有托管副本：旧版正文不可得，绝不用当前源文件顶替。
        file_payload["copyState"] = COPY_STATE_MISSING
        return AVAILABILITY_RETRYABLE, _NO_COPY_REASON, file_payload
    state = _text(_field(att, "state"))
    copy_path = _managed_copy_path(service, att)
    if state in (STATE_READY, STATE_CHANGED) and copy_path is not None:
        copy_sha = _hash_file(copy_path)
        verified: bool | None = None
        if copy_sha and recorded_sha:
            verified = copy_sha == recorded_sha
        file_payload["hashVerified"] = verified
        file_payload["copySha256"] = copy_sha
        if verified is False:
            file_payload["copyState"] = COPY_STATE_HASH_MISMATCH
            return (
                AVAILABILITY_RETRYABLE,
                "归档副本的内容与归档时登记的内容哈希不一致（副本被改动或替换）："
                "不会用它冒充归档版本，历史副本暂不可读",
                file_payload,
            )
        file_payload["copyState"] = COPY_STATE_READY
        file_payload["available"] = True
        # 前端预览器按附件身份打开历史副本；这条身份只在真实可读时给出。
        file_payload["attachmentId"] = copy_id
        file_payload["downloadUrl"] = "/api/attachments/" + copy_id + "/content"
        return AVAILABILITY_READABLE, None, file_payload
    if state == STATE_CHANGED:
        file_payload["copyState"] = COPY_STATE_UNREADABLE
        return (
            AVAILABILITY_RETRYABLE,
            "归档时登记的文件内容已经变化，归档版本当前不可读（可重试或重新定位）",
            file_payload,
        )
    if state in (STATE_MISSING, STATE_FAILED, STATE_CANCELLED, STATE_PREPARED):
        file_payload["copyState"] = COPY_STATE_UNREADABLE
        reason = _text(_field(att, "error")) or "副本暂时读不到（可以重试）"
        return AVAILABILITY_RETRYABLE, reason, file_payload
    file_payload["copyState"] = COPY_STATE_UNREADABLE
    return AVAILABILITY_RETRYABLE, "附件当前不可读（可以重试）", file_payload


def _availability_facts(
    archive: Mapping[str, Any],
    availability: str,
    reason: str | None,
    file_payload: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """把三个事实拆成结构化字段：历史副本状态 / 源可用性 / 本轮权限。"""
    kind = _text(archive.get("kind"))
    if kind != "file":
        return {
            "archive": {"state": availability, "reason": reason or ""},
            "source": {"applicable": False, "available": None, "reason": ""},
            "permission": {"applicable": False, "readableNow": None, "reason": ""},
        }
    payload = dict(file_payload or {})
    return {
        "archive": {
            "state": availability,
            "reason": reason or "",
            "copyState": _text(payload.get("copyState")),
            "copyAttachmentId": _text(payload.get("copyAttachmentId")),
            "contentSha256": _text(payload.get("contentSha256")),
            "hashVerified": payload.get("hashVerified"),
        },
        "source": {
            "applicable": True,
            "available": bool(payload.get("sourceAvailable")),
            "reason": _text(payload.get("sourceReason")),
        },
        "permission": {
            "applicable": True,
            "readableNow": payload.get("turnPermitted"),
            "reason": _text(payload.get("turnPermissionReason")),
        },
    }


def _archive_summary(
    conn: sqlite3.Connection, archive: Mapping[str, Any], service: Any
) -> dict[str, Any]:
    availability, _reason, _file_payload = _availability(conn, archive, service)
    return {
        "archiveId": _text(archive.get("id")),
        "cardId": _text(archive.get("card_id")),
        "version": _int(archive.get("content_version")),
        # 标题取自**这一版归档**；旧空标题从归档快照兼容推导，不读当前卡片。
        "title": archive_title(archive),
        "kind": _text(archive.get("kind")),
        "availability": availability,
    }


def _ref_summary(
    conn: sqlite3.Connection, row: Any, service: Any
) -> dict[str, Any]:
    summary = _archive_summary(conn, _row_archive(row), service)
    summary["refId"] = _text(_field(row, "ref_id"))
    return summary


# --- 归档准备 / 写入 ----------------------------------------------------


def _reuse_archived_copy(conn: sqlite3.Connection, service: Any, content_hash: str) -> str:
    if not content_hash:
        return ""
    rows = conn.execute(
        "SELECT attachment_id FROM interactive_card_archives "
        "WHERE content_hash = ? AND attachment_id IS NOT NULL AND attachment_id <> '' "
        "ORDER BY archived_at DESC LIMIT 20",
        (content_hash,),
    ).fetchall()
    for row in rows:
        att_id = _text(row["attachment_id"])
        att = _attachment_record(conn, service, att_id)
        if att is not None and _managed_copy_path(service, att) is not None:
            return att_id
    return ""


def _reuse_ready_copy(conn: sqlite3.Connection, service: Any, sha256: str) -> str:
    if not sha256:
        return ""
    try:
        rows = conn.execute(
            "SELECT id FROM attachments WHERE kind = 'copy' AND state = ? "
            "AND (sha256 = ? OR content_sha256 = ?) ORDER BY created_at LIMIT 20",
            (STATE_READY, sha256, sha256),
        ).fetchall()
    except sqlite3.Error:
        try:
            rows = conn.execute(
                "SELECT id FROM attachments WHERE kind = 'copy' AND state = ? AND sha256 = ? "
                "ORDER BY created_at LIMIT 20",
                (STATE_READY, sha256),
            ).fetchall()
        except sqlite3.Error:
            return ""
    for row in rows:
        att_id = _text(row["id"])
        att = _attachment_record(conn, service, att_id)
        if att is not None and _managed_copy_path(service, att) is not None:
            return att_id
    return ""


def _create_managed_copy(service: Any, att: Any) -> str:
    """用现有附件服务确保 QIO 真实托管副本；失败返回空串（不谎报成功）。

    * reference（只登记了原位置）：prepare + run_prepare 复制成一份新的托管副本；
    * copy 但还没有落盘（prepared / 副本丢失）：对**同一行**跑 run_prepare，
      复用它的身份，不另建一条附件；
    * 同内容别的附件已经有托管副本：由调用方先走 _reuse_ready_copy，不在这里重复复制。
    """
    if service is None or att is None:
        return ""
    kind = _text(_field(att, "kind"))
    source = _source_file_path(att)
    if source is None:
        return ""
    size = _int(_field(att, "size_bytes"))
    if size <= 0 or size > COPY_MAX_BYTES:
        return ""
    if kind == "copy":
        try:
            ready = service.run_prepare(_text(_field(att, "id")))
        except Exception:  # noqa: BLE001 - 复制失败：保留来源事实，归档照常（可用性 retryable）
            return ""
        if _text(getattr(ready, "state", "")) != STATE_READY:
            return ""
        return _text(_field(att, "id")) if _managed_copy_path(service, ready) is not None else ""
    if kind != "reference":
        return ""
    created_id = ""
    try:
        prepared = service.prepare(str(source), name=_text(_field(att, "original_name")) or None)
        created_id = _text(getattr(prepared, "id", ""))
        ready = service.run_prepare(created_id)
    except Exception:  # noqa: BLE001 - 复制失败：保留来源事实，归档照常（可用性 retryable）
        if created_id:
            try:
                service.delete(created_id)
            except Exception:  # noqa: BLE001
                pass
        return ""
    if _text(getattr(ready, "state", "")) != STATE_READY:
        try:
            service.delete(created_id)
        except Exception:  # noqa: BLE001
            pass
        return ""
    if _managed_copy_path(service, ready) is None:
        return ""
    return created_id


def _copy_facts(
    conn: sqlite3.Connection,
    service: Any,
    copy_id: str,
    *,
    expected_sha: str = "",
) -> dict[str, Any]:
    """核对一份**真实托管副本**：附件行在不在、文件真在托管目录、内容哈希、保存结果。

    只返回核对出来的事实（copyState / copySha256 / copyReason）；调用方据此决定
    要不要把这份副本写成归档身份 —— 核对不过就不写「可读副本」，也不拿源文件顶替。
    """
    result: dict[str, Any] = {
        "copyState": COPY_STATE_MISSING,
        "copySha256": "",
        "copyReason": "",
    }
    if not copy_id:
        result["copyReason"] = "没有取得托管副本"
        return result
    att = _attachment_record(conn, service, copy_id)
    if att is None:
        result["copyState"] = COPY_STATE_CLEANED
        result["copyReason"] = "托管副本的附件记录不存在"
        return result
    path = _managed_copy_path(service, att)
    if path is None:
        result["copyState"] = COPY_STATE_UNREADABLE
        result["copyReason"] = "托管副本文件不存在或不在托管目录"
        return result
    actual = _hash_file(path)
    result["copySha256"] = actual
    wanted = _text(expected_sha)
    if actual and wanted and actual != wanted:
        result["copyState"] = COPY_STATE_HASH_MISMATCH
        result["copyReason"] = "托管副本内容与归档时登记的内容哈希不一致"
        return result
    result["copyState"] = COPY_STATE_READY
    return result


def _card_from_state(
    conn: sqlite3.Connection, board_id: str, card_id: str, state: Any
) -> dict[str, Any]:
    board_state: Any = state
    if not isinstance(board_state, Mapping):
        try:
            row = conn.execute(
                "SELECT state FROM board_states WHERE board_id = ?", (board_id,)
            ).fetchone()
        except sqlite3.Error:
            row = None
        board_state = _json_loads(row["state"], None) if row is not None else None
    if not isinstance(board_state, Mapping):
        raise CardNotFound("板面还没有已保存的状态，找不到这张卡片")
    for raw in board_state.get("cards") or []:
        if isinstance(raw, Mapping) and _text(raw.get("id")) == card_id:
            card = dict(raw)
            if card.get("deleted"):
                raise CardNotFound("这张卡片已被删除：历史归档仍可读，但不能新建归档")
            return card
    raise CardNotFound("找不到这张卡片（可能已删除或不属于这个板面）")


def _prepare_archive(
    conn: sqlite3.Connection,
    *,
    board_id: str,
    card_id: str,
    card: Mapping[str, Any],
    topic_id: str,
    source: str,
    copy_attachment: bool,
    service: Any,
    source_facts: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    kind = _text(card.get("kind"))
    meta = _meta(card)
    declared = _declared_attachment_id(meta)
    att = _attachment_record(conn, service, declared) if kind == "file" else None
    identity = _file_identity(card, att, service=service)
    payload = _content_payload(card, file_identity=identity)
    content_hash = _content_hash(payload)
    existing = _find_archive(conn, board_id, card_id, content_hash)
    if existing is None:
        # 字节哈希读不到（临时不可读 / 副本已清理）时，只按其余内容事实复用已有版本；
        # 两边哈希都已知且不同不会走到这里（那是真正的字节变化，要新版本）。
        existing = _find_compatible_archive(conn, board_id, card_id, payload)
    if existing is not None:
        upgraded = _upgrade_archive_attachment(
            conn,
            existing=existing,
            card=card,
            att=att,
            content_hash=content_hash,
            copy_attachment=copy_attachment,
            service=service,
        )
        return {"existing": upgraded, "board_id": board_id, "card_id": card_id}
    copy_id = ""
    if kind == "file" and att is not None:
        if _managed_copy_path(service, att) is not None:
            copy_id = _text(_field(att, "id"))
        else:
            copy_id = _reuse_archived_copy(conn, service, content_hash)
            if not copy_id and identity is not None:
                copy_id = _reuse_ready_copy(conn, service, _text(identity.get("sha256")))
            if not copy_id and copy_attachment:
                copy_id = _create_managed_copy(service, att)
    # #3：归档端核对**实际副本存在 + 内容哈希 + 保存结果**。核对不过就不把这份
    # 副本写成「可读的归档版本」（旧版正文宁可 retryable，也不用当前源文件顶替）。
    copy_facts = _copy_facts(
        conn,
        service,
        copy_id,
        expected_sha=_text((identity or {}).get("sha256")),
    )
    if copy_facts.get("copyState") in (COPY_STATE_UNREADABLE, COPY_STATE_CLEANED):
        copy_id = ""
    file_facts = dict(identity or {})
    if kind == "file":
        file_facts.update(
            {
                "declaredAttachmentId": declared,
                "copyAttachmentId": copy_id,
                "kind": _text(_field(att, "kind")) if att is not None else "",
                "state": _text(_field(att, "state")) if att is not None else "missing",
                "origin": _text(_field(att, "origin")) if att is not None else "",
                "sourceKind": _text(_field(att, "source_kind")) if att is not None else "",
                "referenceState": _text(_field(att, "reference_state")) if att is not None else "",
                # 归档时核对出来的副本事实（copyState=ready 才可能有下载地址）。
                "copyState": _text(copy_facts.get("copyState")),
                "copySha256": _text(copy_facts.get("copySha256")),
                "copyReason": _text(copy_facts.get("copyReason")),
            }
        )
    source_json = {
        "source": _text(source) or "model",
        "boardId": board_id,
        "cardId": card_id,
        "topicId": _text(topic_id),
        # 卡片对象 version：对读取快照来说就是「引用时模型看到的那一版」。
        "cardVersion": _int(card.get("version")),
        "participation": models.card_participation(dict(card)),
        "file": file_facts if kind == "file" else None,
    }
    if source_facts:
        # 读取来源事实（哪一轮、读取顺序 / 时间、版本来源、冻结的附件身份）；
        # 只做来源记录，不参与内容哈希。
        source_json["read"] = dict(source_facts.get("read") or {})
        if source_facts.get("fileFacts"):
            source_json["read"]["fileFacts"] = dict(source_facts.get("fileFacts") or {})
        if _text(source_facts.get("note")):
            source_json["read"]["note"] = _text(source_facts.get("note"))
    return {
        "existing": None,
        "board_id": board_id,
        "card_id": card_id,
        "topic_id": _text(topic_id),
        "title": card_title(card),
        "kind": kind,
        "content": _text(card.get("content")),
        "meta_json": _dumps(meta),
        "material_json": _dumps(_material_snapshot(card, file_identity=identity)),
        "content_hash": content_hash,
        "attachment_id": copy_id,
        "source_json": _dumps(source_json),
    }


def _upgrade_archive_attachment(
    conn: sqlite3.Connection,
    *,
    existing: Any,
    card: Mapping[str, Any],
    att: Any,
    content_hash: str,
    copy_attachment: bool,
    service: Any,
) -> Any:
    """同一内容版本里补「真实托管副本 / 真实字节哈希」事实（临时读不到 -> 现在可读）。

    **不创建新版本、不改 content_hash**；只补文件事实（副本 id / 字节哈希 / 附件状态）。
    """
    archive = _archive_facts(existing)
    if _text(archive.get("kind")) != "file":
        return existing
    source = _archive_source(archive)
    facts = source.get("file") if isinstance(source.get("file"), Mapping) else {}
    facts = dict(facts)
    changed = False
    current_sha = _attachment_sha(service, att) if att is not None else ""
    if current_sha and not _text(facts.get("sha256")):
        facts["sha256"] = current_sha
        changed = True
    if not _text(facts.get("declaredAttachmentId")):
        declared = _declared_attachment_id(_meta(card))
        if declared:
            facts["declaredAttachmentId"] = declared
            changed = True
    if att is not None:
        for key, value in (
            ("kind", _text(_field(att, "kind"))),
            ("state", _text(_field(att, "state"))),
            ("origin", _text(_field(att, "origin"))),
            ("sourceKind", _text(_field(att, "source_kind"))),
            ("referenceState", _text(_field(att, "reference_state"))),
        ):
            if value and _text(facts.get(key)) != value:
                facts[key] = value
                changed = True
    copy_id = _text(archive.get("attachment_id"))
    attempted_copy = False
    if not copy_id and att is not None and copy_attachment:
        attempted_copy = True
        if _managed_copy_path(service, att) is not None:
            copy_id = _text(_field(att, "id"))
        if not copy_id:
            copy_id = _reuse_archived_copy(conn, service, content_hash)
        if not copy_id:
            copy_id = _reuse_ready_copy(conn, service, current_sha)
        if not copy_id:
            copy_id = _create_managed_copy(service, att)
    # #3：补副本时同样核对「真实存在 + 内容哈希 + 保存结果」；核对不过不写可读副本。
    if copy_id or attempted_copy:
        copy_facts = _copy_facts(
            conn,
            service,
            copy_id,
            expected_sha=_text(facts.get("sha256")),
        )
        if copy_facts.get("copyState") in (COPY_STATE_UNREADABLE, COPY_STATE_CLEANED):
            copy_id = ""
        for key in ("copyState", "copySha256", "copyReason"):
            value = _text(copy_facts.get(key))
            if _text(facts.get(key)) != value:
                facts[key] = value
                changed = True
        if copy_id:
            if _text(facts.get("copyAttachmentId")) != copy_id:
                facts["copyAttachmentId"] = copy_id
                changed = True
        elif _text(facts.get("copyAttachmentId")):
            facts["copyAttachmentId"] = ""
            changed = True
    if not changed:
        return existing
    source["file"] = facts
    with transaction(conn):
        conn.execute(
            "UPDATE interactive_card_archives SET attachment_id = ?, source_json = ? WHERE id = ?",
            (copy_id or None, _dumps(source), archive["id"]),
        )
    return _select_archive(conn, archive["id"]) or existing


def _insert_prepared(conn: sqlite3.Connection, prepared: Mapping[str, Any]) -> tuple[str, bool]:
    existing = prepared.get("existing")
    if existing is not None:
        return _text(_field(existing, "id")), True
    board_id = _text(prepared.get("board_id"))
    card_id = _text(prepared.get("card_id"))
    content_hash = _text(prepared.get("content_hash"))
    with transaction(conn):
        found = _find_archive(conn, board_id, card_id, content_hash)
        if found is not None:
            return _text(found["id"]), True
        archive_id = _new_id("arch")
        version = _max_version(conn, board_id, card_id) + 1
        try:
            conn.execute(
                "INSERT INTO interactive_card_archives "
                "(id, board_id, topic_id, card_id, content_version, title, kind, content, "
                " meta_json, material_json, content_hash, attachment_id, source_json, archived_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    archive_id,
                    board_id,
                    _text(prepared.get("topic_id")) or None,
                    card_id,
                    version,
                    _text(prepared.get("title")),
                    _text(prepared.get("kind")),
                    _text(prepared.get("content")),
                    _text(prepared.get("meta_json")) or "{}",
                    _text(prepared.get("material_json")) or "{}",
                    content_hash,
                    _text(prepared.get("attachment_id")) or None,
                    _text(prepared.get("source_json")) or "{}",
                    _now(),
                ),
            )
        except sqlite3.IntegrityError:
            found = _find_archive(conn, board_id, card_id, content_hash)
            if found is not None:
                return _text(found["id"]), True
            raise
    return archive_id, False


# --- 公开接口 -----------------------------------------------------------


def archive_card(
    conn: sqlite3.Connection,
    *,
    board_id: str,
    topic_id: str = "",
    card_id: str,
    state: Mapping[str, Any] | None = None,
    source: str = "model",
    copy_attachment: bool = True,
    attachments: Any = None,
) -> dict[str, Any]:
    """归档一张卡片在**当前内容**上的版本；同内容复用（不增版）。

    - state：板面状态（提交轮次传提交快照；None 时读当前已保存板面）；
    - copy_attachment：是否允许为文件卡创建真实托管副本（False 只复用已有副本）；
    - attachments：AttachmentService；None 时按连接位置尽力推导。
    """
    board = _text(board_id).strip()
    card = _text(card_id).strip()
    if not board or not card:
        raise CardNotFound("board_id 与 card_id 必须提供")
    resolved = _card_from_state(conn, board, card, state)
    service = _service_for(conn, attachments)
    prepared = _prepare_archive(
        conn,
        board_id=board,
        card_id=card,
        card=resolved,
        topic_id=_text(topic_id),
        source=_text(source) or "model",
        copy_attachment=bool(copy_attachment),
        service=service,
    )
    archive_id, reused = _insert_prepared(conn, prepared)
    row = _select_archive(conn, archive_id)
    if row is None:  # pragma: no cover - 插入后必然存在
        raise ArchiveNotFound("归档写入后读不到这一行")
    result = _archive_summary(conn, _archive_facts(row), service)
    result.update(
        {
            "boardId": board,
            "contentHash": _text(_field(row, "content_hash")),
            "reused": reused,
            "createdAt": _text(_field(row, "archived_at")),
        }
    )
    archive_facts = _archive_facts(row)
    availability, reason, file_payload = _availability(conn, archive_facts, service)
    result["availability"] = availability
    if reason:
        result["availabilityReason"] = reason
    result["facts"] = _availability_facts(archive_facts, availability, reason, file_payload)
    if _text(result.get("kind")) == "file":
        result["file"] = file_payload
    return result


def archive_and_attach(
    conn: sqlite3.Connection,
    *,
    board_id: str,
    topic_id: str,
    message_id: str,
    cards: Sequence[Mapping[str, Any]],
    archived: Iterable[Any] = (),
    source: str = "model",
    copy_attachment: bool = True,
    attachments: Any = None,
) -> list[dict[str, Any]]:
    """把多张卡片归档并挂到同一条消息上（归档 + 关联同一事务；失败整体回滚）。

    cards 是调用方**当场读到**的卡片 dict（版本固定在调用时：归档后卡片变化不回写）。
    archived 是调用方已按「已读归档」校验过的既有归档（archive id / 归档 dict）；
    它们与本次新建的归档**一起**在同一个事务里挂载，不新建版本。
    """
    board = _text(board_id).strip()
    message = _text(message_id).strip()
    if not board or not message:
        raise ReferenceFailed("board_id 与 message_id 必须提供")
    _require_message(conn, message)
    service = _service_for(conn, attachments)
    prepared_items: list[dict[str, Any]] = []
    seen_cards: set[str] = set()
    for raw in cards or []:
        if not isinstance(raw, Mapping):
            raise ReferenceFailed("cards 只接受卡片对象")
        card_id = _text(raw.get("id")).strip()
        if not card_id:
            raise ReferenceFailed("卡片缺少 id")
        if card_id in seen_cards:
            continue
        seen_cards.add(card_id)
        prepared_items.append(
            _prepare_archive(
                conn,
                board_id=board,
                card_id=card_id,
                card=dict(raw),
                topic_id=_text(topic_id),
                source=_text(source) or "model",
                copy_attachment=bool(copy_attachment),
                service=service,
            )
        )
    archived_ids = [
        _resolve_archive(conn, item, board) for item in archived or []
    ]
    if not prepared_items and not archived_ids:
        raise ReferenceFailed("没有可归档或可关联的卡片")
    with transaction(conn):
        archive_ids = [_insert_prepared(conn, item)[0] for item in prepared_items]
        archive_ids.extend(archived_ids)
        return attach_to_message(
            conn,
            message_id=message,
            board_id=board,
            topic_id=_text(topic_id),
            archives=archive_ids,
            source=_text(source) or "model",
            attachments=service,
        )


def archive_and_attach_snapshots(
    conn: sqlite3.Connection,
    *,
    board_id: str,
    topic_id: str,
    message_id: str,
    snapshots: Sequence[Mapping[str, Any]],
    source: str = "model",
    copy_attachment: bool = True,
    attachments: Any = None,
) -> dict[str, Any]:
    """把本轮**冻结的读取快照**归档并挂到同一条消息（允许同卡多个内容版本）。

    snapshots 每项：

    - card：冻结卡片 dict（board_read_cards 实际返回给模型的那一份，唯一内容来源）；
    - cardVersion / versionSource / readIndex / readAt / readSource / submissionId：
      读取来源事实，写进归档 source_json.read（不参与内容哈希）；
    - archiveId：可选；非空表示本次读取来自**真实归档记录**，直接复用该归档；
    - note：人读备注（不写库）。

    与 archive_and_attach 的区别：这里**不按 card_id 去重**（同一张卡的第 7、8 版
    可以分别引用），只按「真实归档 / 内容哈希」去重；归档 + 关联同一事务，失败整体
    回滚；重复调用幂等（同内容复用归档、同消息同归档唯一）。

    返回 {"refs", "items", "created", "reused"}：refs 是 attach_to_message 的摘要；
    items 按请求顺序给出每一条的 cardVersion / archiveId / version / reused 等事实。
    """
    board = _text(board_id).strip()
    message = _text(message_id).strip()
    if not board or not message:
        raise ReferenceFailed("board_id 与 message_id 必须提供")
    _require_message(conn, message)
    service = _service_for(conn, attachments)

    # 先整体校验（只读）：任何一条不合法都整体失败，不产生归档 / 关联写入。
    normalized: list[dict[str, Any]] = []
    for raw in snapshots or []:
        if not isinstance(raw, Mapping):
            raise ReferenceFailed("snapshots 只接受读取快照对象")
        card = raw.get("card")
        if not isinstance(card, Mapping):
            raise ReferenceFailed("读取快照缺少卡片内容")
        card_id = _text(card.get("id")).strip()
        if not card_id:
            raise ReferenceFailed("读取快照里的卡片缺少 id")
        archive_id = _text(raw.get("archiveId")).strip()
        if archive_id:
            archive_id = _resolve_archive(conn, {"archiveId": archive_id}, board)
        normalized.append(
            {
                "card": dict(card),
                "cardId": card_id,
                "archiveId": archive_id,
                "cardVersion": _int(raw.get("cardVersion")),
                "readIndex": _int(raw.get("readIndex")),
                "readAt": _text(raw.get("readAt")),
                "versionSource": _text(raw.get("versionSource")),
                "readSource": _text(raw.get("readSource")),
                "readBasis": _text(raw.get("readBasis")),
                "submissionId": _text(raw.get("submissionId")),
                "turnId": _text(raw.get("turnId")),
                "fileFacts": dict(raw.get("fileFacts") or {})
                if isinstance(raw.get("fileFacts"), Mapping)
                else {},
                "note": _text(raw.get("note")),
            }
        )
    if not normalized:
        raise ReferenceFailed("没有可归档或可关联的读取快照")

    prepared_items: list[dict[str, Any]] = []
    # plan 只负责「真实归档」去重（同一内容复用一份归档）；entry_keys / items
    # 则按**每条通过校验的读取版本**保留回执，两者不能混成一张列表。
    plan: list[dict[str, Any]] = []
    plan_by_key: dict[str, dict[str, Any]] = {}
    entry_keys: list[str] = []

    for entry in normalized:
        archive_id = _text(entry.get("archiveId"))
        if archive_id:
            key = "archive:" + archive_id
            entry_keys.append(key)
            if key in plan_by_key:
                continue
            planned = {**entry, "preparedIndex": None}
            plan_by_key[key] = planned
            plan.append(planned)
            continue
        prepared = _prepare_archive(
            conn,
            board_id=board,
            card_id=_text(entry.get("cardId")),
            card=entry["card"],
            topic_id=_text(topic_id),
            source=_text(source) or "model",
            copy_attachment=bool(copy_attachment),
            service=service,
            source_facts={
                "read": {
                    "turnId": _text(entry.get("turnId")),
                    "cardVersion": _int(entry.get("cardVersion")),
                    "versionSource": _text(entry.get("versionSource")),
                    "readIndex": _int(entry.get("readIndex")),
                    "readAt": _text(entry.get("readAt")),
                    "readSource": _text(entry.get("readSource")),
                    "readBasis": _text(entry.get("readBasis")),
                    "submissionId": _text(entry.get("submissionId")),
                },
                "fileFacts": dict(entry.get("fileFacts") or {}),
                "note": _text(entry.get("note")),
            },
        )
        existing = prepared.get("existing")
        key = (
            "archive:" + _text(_field(existing, "id"))
            if existing is not None
            else "content:" + _text(entry.get("cardId")) + ":" + _text(prepared.get("content_hash"))
        )
        entry_keys.append(key)
        if key in plan_by_key:
            continue
        prepared_items.append(prepared)
        planned = {**entry, "preparedIndex": len(prepared_items) - 1}
        plan_by_key[key] = planned
        plan.append(planned)

    if not plan:
        raise ReferenceFailed("没有可归档或可关联的读取快照")

    with transaction(conn):
        archive_ids: list[str] = []
        created: list[str] = []
        reused: list[str] = []
        for prepared in prepared_items:
            archive_id, was_reused = _insert_prepared(conn, prepared)
            archive_ids.append(archive_id)
            (reused if was_reused else created).append(archive_id)
        archive_ids.extend(_text(entry.get("archiveId")) for entry in plan if entry.get("preparedIndex") is None)
        refs = attach_to_message(
            conn,
            message_id=message,
            board_id=board,
            topic_id=_text(topic_id),
            archives=archive_ids,
            source=_text(source) or "model",
            attachments=service,
        )

    archive_by_key: dict[str, str] = {}
    for key, entry in plan_by_key.items():
        prepared_index = entry.get("preparedIndex")
        archive_by_key[key] = (
            archive_ids[prepared_index]
            if prepared_index is not None
            else _text(entry.get("archiveId"))
        )
    reused_set = set(reused) | {
        _text(entry.get("archiveId"))
        for entry in plan
        if entry.get("preparedIndex") is None
    }
    ref_by_archive = {_text(item.get("archiveId")): item for item in refs}
    items: list[dict[str, Any]] = []
    # 每条读取版本各一条回执；两个版本可以共用同一个 archiveId / refId。
    for entry, key in zip(normalized, entry_keys):
        archive_id = archive_by_key[key]
        summary = dict(ref_by_archive.get(archive_id) or {})
        items.append(
            {
                "cardId": _text(entry.get("cardId")),
                "cardVersion": _int(entry.get("cardVersion")),
                "versionSource": _text(entry.get("versionSource")),
                "readIndex": _int(entry.get("readIndex")),
                "readAt": _text(entry.get("readAt")),
                "readSource": _text(entry.get("readSource")),
                "readBasis": _text(entry.get("readBasis")),
                # 逐卡引用说明只属于这一条读取版本，不与其他版本合并。
                "note": _text(entry.get("note")),
                "archiveId": archive_id,
                "version": _int(summary.get("version")),
                "availability": _text(summary.get("availability")),
                "refId": _text(summary.get("refId")),
                "created": bool(summary.get("created")),
                # 归档是否是本次之前就存在的（只复用已有真实归档 / 已归档内容）。
                "reused": archive_id in reused_set,
            }
        )
    return {
        "refs": refs,
        "items": items,
        "created": created,
        "reused": [
            *reused,
            *[
                _text(entry.get("archiveId"))
                for entry in plan
                if entry.get("preparedIndex") is None
            ],
        ],
    }


def _require_message(conn: sqlite3.Connection, message_id: str) -> sqlite3.Row:
    row = conn.execute(
        "SELECT id, role, created_at FROM messages WHERE id = ?", (str(message_id),)
    ).fetchone()
    if row is None:
        raise MessageNotFound("找不到这条消息：引用必须挂在实际讨论该卡的消息上")
    return row


def _archive_id_of(conn: sqlite3.Connection, item: Any) -> str:
    if isinstance(item, Mapping):
        direct = _text(item.get("archiveId")) or _text(item.get("archive_id")) or _text(item.get("id"))
        if direct:
            return direct
        card_id = _text(item.get("cardId")) or _text(item.get("card_id"))
        version = item.get("version")
        if card_id and version is not None:
            return ""
        raise ArchiveNotFound("归档参数缺少 archiveId")
    if isinstance(item, (tuple, list)) and len(item) == 2:
        card_id = _text(item[0])
        version = _int(item[1])
        row = _find_archive_by_version(conn, card_id, version)
        return _text(_field(row, "id")) if row is not None else ""
    text = _text(item).strip()
    if text:
        return text
    raise ArchiveNotFound("归档参数无法识别")


def _find_archive_by_version(
    conn: sqlite3.Connection, card_id: str, version: int
) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT " + _ARCHIVE_COLUMNS + " FROM interactive_card_archives "
        "WHERE card_id = ? AND content_version = ? ORDER BY archived_at DESC LIMIT 1",
        (str(card_id), int(version)),
    ).fetchone()


def _resolve_archive(conn: sqlite3.Connection, item: Any, board_id: str) -> str:
    archive_id = _archive_id_of(conn, item)
    if not archive_id and isinstance(item, Mapping):
        card_id = _text(item.get("cardId")) or _text(item.get("card_id"))
        version = _int(item.get("version"))
        row = conn.execute(
            "SELECT " + _ARCHIVE_COLUMNS + " FROM interactive_card_archives "
            "WHERE board_id = ? AND card_id = ? AND content_version = ?",
            (board_id, card_id, version),
        ).fetchone()
        archive_id = _text(_field(row, "id")) if row is not None else ""
    if not archive_id:
        raise ArchiveNotFound("找不到指定的归档")
    row = _select_archive(conn, archive_id)
    if row is None:
        raise ArchiveNotFound("找不到指定的归档")
    if _text(row["board_id"]) != board_id:
        raise BoardMismatch("这份归档不属于当前板面（跨板面引用被拒绝）")
    return archive_id


def attach_to_message(
    conn: sqlite3.Connection,
    *,
    message_id: str,
    board_id: str,
    topic_id: str,
    archives: Iterable[Any],
    source: str = "model",
    attachments: Any = None,
) -> list[dict[str, Any]]:
    """把归档挂到消息上：同消息同归档唯一（重复引用幂等），只写 active 关联。"""
    board = _text(board_id).strip()
    message = _text(message_id).strip()
    if not board or not message:
        raise ReferenceFailed("board_id 与 message_id 必须提供")
    _require_message(conn, message)
    archive_ids: list[str] = []
    for item in archives or []:
        archive_id = _resolve_archive(conn, item, board)
        if archive_id not in archive_ids:
            archive_ids.append(archive_id)
    if not archive_ids:
        raise ReferenceFailed("没有可关联的归档")
    service = _service_for(conn, attachments)
    results: list[dict[str, Any]] = []
    with transaction(conn):
        for archive_id in archive_ids:
            row = conn.execute(
                "SELECT id, state FROM interactive_message_card_refs "
                "WHERE message_id = ? AND archive_id = ?",
                (message, archive_id),
            ).fetchone()
            created = row is None
            if created:
                ref_id = _new_id("cref")
                try:
                    conn.execute(
                        "INSERT INTO interactive_message_card_refs "
                        "(id, message_id, archive_id, board_id, topic_id, source, state, created_at) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                        (
                            ref_id,
                            message,
                            archive_id,
                            board,
                            _text(topic_id) or None,
                            _text(source) or "model",
                            REF_STATE_ACTIVE,
                            _now(),
                        ),
                    )
                except sqlite3.IntegrityError:
                    row = conn.execute(
                        "SELECT id, state FROM interactive_message_card_refs "
                        "WHERE message_id = ? AND archive_id = ?",
                        (message, archive_id),
                    ).fetchone()
                    created = False
                    ref_id = _text(_field(row, "id")) if row is not None else ""
            else:
                ref_id = _text(row["id"])
            archive_row = _select_archive(conn, archive_id)
            if archive_row is None:  # pragma: no cover - FK 已保证
                raise ArchiveNotFound("关联时读不到归档")
            summary = _archive_summary(conn, _archive_facts(archive_row), service)
            summary.update(
                {
                    "refId": ref_id,
                    "created": created,
                    "state": REF_STATE_ACTIVE if created else _text(_field(row, "state")) or REF_STATE_ACTIVE,
                }
            )
            results.append(summary)
    return results


def message_ref_summaries(
    conn: sqlite3.Connection,
    message_ids: Sequence[str],
    *,
    attachments: Any = None,
) -> dict[str, list[dict[str, Any]]]:
    """按消息批量取活动引用摘要；请求里没有引用的消息给空列表（一次 SQL，不做 N+1）。"""
    ids: list[str] = []
    for raw in message_ids or []:
        text = _text(raw).strip()
        if text and text not in ids:
            ids.append(text)
    ids = ids[:MAX_MESSAGE_IDS]
    if not ids:
        return {}
    service = _service_for(conn, attachments)
    placeholders = ",".join("?" for _ in ids)
    rows = conn.execute(
        _REF_SELECT + "WHERE r.message_id IN (" + placeholders + ") AND r.state = ? "
        "ORDER BY r.created_at, r.id",
        tuple(ids) + (REF_STATE_ACTIVE,),
    ).fetchall()
    out: dict[str, list[dict[str, Any]]] = {message_id: [] for message_id in ids}
    for row in rows:
        message_id = _text(_field(row, "message_id"))
        if message_id not in out:
            out[message_id] = []
        out[message_id].append(_ref_summary(conn, row, service))
    return out


def _board_state_readonly(conn: sqlite3.Connection, board_id: str) -> dict[str, Any]:
    try:
        row = conn.execute(
            "SELECT state FROM board_states WHERE board_id = ?", (board_id,)
        ).fetchone()
    except sqlite3.Error:
        return {}
    state = _json_loads(row["state"], None) if row is not None else None
    return dict(state) if isinstance(state, Mapping) else {}


def _card_ref_info(
    conn: sqlite3.Connection, board_id: str, card_id: str
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    state = _board_state_readonly(conn, board_id)
    card: dict[str, Any] | None = None
    for raw in state.get("cards") or []:
        if isinstance(raw, Mapping) and _text(raw.get("id")) == card_id:
            card = dict(raw)
            break
    latest = conn.execute(
        "SELECT " + _ARCHIVE_COLUMNS + " FROM interactive_card_archives "
        "WHERE board_id = ? AND card_id = ? ORDER BY content_version DESC LIMIT 1",
        (board_id, card_id),
    ).fetchone()
    exists = card is not None and not bool(card.get("deleted"))
    title = card_title(card) if card is not None else ""
    if not title and latest is not None:
        # 卡片已删除 / 旧卡没有可用名称：用最新归档自己的标题（含兼容推导）。
        title = archive_title(_archive_facts(latest))
    info = {
        "exists": exists,
        "title": title,
        "currentVersion": _int(latest["content_version"]) if latest is not None else 0,
    }
    return info, card


def card_messages(
    conn: sqlite3.Connection,
    *,
    board_id: str,
    card_id: str,
    offset: int = 0,
    limit: int = DEFAULT_PAGE,
    attachments: Any = None,
) -> dict[str, Any]:
    """引用过这张卡的真实整话题消息（SQL 分页，不筛当前缓存页）。"""
    board = _text(board_id).strip()
    card = _text(card_id).strip()
    if not board or not card:
        raise CardNotFound("board_id 与 card_id 必须提供")
    page_offset = _clamp(offset, default=0, low=0, high=10_000_000)
    page_limit = _clamp(limit, default=DEFAULT_PAGE, low=1, high=MAX_PAGE)
    service = _service_for(conn, attachments)
    info, _card = _card_ref_info(conn, board, card)
    total_row = conn.execute(
        "SELECT COUNT(*) AS n FROM interactive_message_card_refs "
        "WHERE board_id = ? AND archive_id IN ("
        "SELECT id FROM interactive_card_archives WHERE board_id = ? AND card_id = ?"
        ") AND state = ?",
        (board, board, card, REF_STATE_ACTIVE),
    ).fetchone()
    total = _int(total_row["n"]) if total_row is not None else 0
    rows = conn.execute(
        _REF_SELECT + "WHERE r.board_id = ? AND a.card_id = ? AND r.state = ? "
        "ORDER BY r.created_at DESC, r.id DESC LIMIT ? OFFSET ?",
        (board, card, REF_STATE_ACTIVE, page_limit, page_offset),
    ).fetchall()
    references: list[dict[str, Any]] = []
    for row in rows:
        item = _ref_summary(conn, row, service)
        message_id = _text(_field(row, "message_id"))
        item.update(
            {
                "state": _text(_field(row, "ref_state")),
                "source": _text(_field(row, "ref_source")),
                "createdAt": _text(_field(row, "ref_created_at")),
                "messageId": message_id,
                "message": {
                    "id": message_id,
                    "role": _text(_field(row, "message_role")),
                    "createdAt": _text(_field(row, "message_created_at")),
                    "contentPreview": _text(_field(row, "message_content"))[:200],
                },
            }
        )
        references.append(item)
    return {
        "cardId": card,
        "card": info,
        "references": references,
        "total": total,
        "offset": page_offset,
        "limit": page_limit,
    }


def _ref_row(conn: sqlite3.Connection, ref_id: str) -> sqlite3.Row | None:
    return conn.execute(
        _REF_SELECT + "WHERE r.id = ?", (str(ref_id),)
    ).fetchone()


def reference_detail(
    conn: sqlite3.Connection, ref_id: str, *, attachments: Any = None
) -> dict[str, Any] | None:
    """一条引用的详情：正文 / 材料 / 可用性 / 文件事实 / 来源消息摘要（不含路径）。"""
    row = _ref_row(conn, _text(ref_id).strip())
    if row is None:
        return None
    service = _service_for(conn, attachments)
    archive = _row_archive(row)
    availability, reason, file_payload = _availability(conn, archive, service)
    meta = _public_meta(_json_loads(archive.get("meta_json"), {}))
    material = _public_value(_json_loads(archive.get("material_json"), {}))
    message_id = _text(_field(row, "message_id"))
    detail: dict[str, Any] = {
        "refId": _text(_field(row, "ref_id")),
        "archiveId": _text(archive.get("id")),
        "cardId": _text(archive.get("card_id")),
        "boardId": _text(_field(row, "ref_board_id")),
        "topicId": _text(_field(row, "ref_topic_id")),
        "state": _text(_field(row, "ref_state")),
        "source": _text(_field(row, "ref_source")),
        "createdAt": _text(_field(row, "ref_created_at")),
        "version": _int(archive.get("content_version")),
        # 引用预览打开的是**当时那一版**：标题也来自归档，不随当前卡片改名。
        "title": archive_title(archive),
        "kind": _text(archive.get("kind")),
        "content": _text(archive.get("content")),
        "contentHash": _text(archive.get("content_hash")),
        "archivedAt": _text(archive.get("archived_at")),
        "meta": meta,
        "material": material if isinstance(material, dict) else {},
        "availability": availability,
        "file": file_payload,
        # #3：历史副本状态 / 源可用性 / 本轮权限分开返回（前端与模型各自读自己需要的）。
        "facts": _availability_facts(archive, availability, reason, file_payload),
        "message": {
            "id": message_id,
            "role": _text(_field(row, "message_role")),
            "createdAt": _text(_field(row, "message_created_at")),
            "contentPreview": _text(_field(row, "message_content"))[:200],
        },
    }
    if reason:
        detail["availabilityReason"] = reason
    return detail


def archive_detail(
    conn: sqlite3.Connection, archive_id: str, *, attachments: Any = None
) -> dict[str, Any] | None:
    """一份归档的详情（历史版本阅读用；只读，不写库）。"""
    row = _select_archive(conn, _text(archive_id).strip())
    if row is None:
        return None
    service = _service_for(conn, attachments)
    archive = _archive_facts(row)
    availability, reason, file_payload = _availability(conn, archive, service)
    source = _archive_source(archive)
    meta = _public_meta(_json_loads(archive.get("meta_json"), {}))
    material = _public_value(_json_loads(archive.get("material_json"), {}))
    detail: dict[str, Any] = {
        "archiveId": _text(archive.get("id")),
        "boardId": _text(archive.get("board_id")),
        "topicId": _text(archive.get("topic_id")),
        "cardId": _text(archive.get("card_id")),
        "version": _int(archive.get("content_version")),
        # 历史版本阅读：标题同样取自归档快照（旧空标题兼容推导）。
        "title": archive_title(archive),
        "kind": _text(archive.get("kind")),
        "content": _text(archive.get("content")),
        "contentHash": _text(archive.get("content_hash")),
        "archivedAt": _text(archive.get("archived_at")),
        "meta": meta,
        "material": material if isinstance(material, dict) else {},
        "availability": availability,
        "file": file_payload,
        # #3：历史副本状态 / 源可用性 / 本轮权限分开返回。
        "facts": _availability_facts(archive, availability, reason, file_payload),
        "source": {
            "source": _text(source.get("source")),
            "cardVersion": _int(source.get("cardVersion")),
            "participation": _text(source.get("participation")),
        },
    }
    if reason:
        detail["availabilityReason"] = reason
    return detail


def detach_reference(conn: sqlite3.Connection, ref_id: str) -> dict[str, Any]:
    """只解绑这一条关联：state='detached'；归档与别的消息引用都不动。"""
    row = conn.execute(
        "SELECT id, state FROM interactive_message_card_refs WHERE id = ?",
        (str(ref_id),),
    ).fetchone()
    if row is None:
        raise ReferenceNotFound("找不到这条卡片引用")
    changed = _text(row["state"]) != REF_STATE_DETACHED
    if changed:
        with transaction(conn):
            conn.execute(
                "UPDATE interactive_message_card_refs SET state = ? "
                "WHERE id = ? AND state <> ?",
                (REF_STATE_DETACHED, str(ref_id), REF_STATE_DETACHED),
            )
    return {
        "ok": True,
        "detached": True,
        "changed": changed,
        "refId": str(ref_id),
        "state": REF_STATE_DETACHED,
    }


# --- 改绑（引用另一个历史版本） -----------------------------------------


def _archive_option(
    conn: sqlite3.Connection,
    row: Any,
    service: Any,
) -> dict[str, Any]:
    """一条可改绑归档的只读事实：版本 / 标题 / 可用性 / 是否可选（不泄路径）。"""
    archive = _archive_facts(row)
    availability, reason, _file_payload = _availability(conn, archive, service)
    option: dict[str, Any] = {
        "archiveId": _text(archive.get("id")),
        "cardId": _text(archive.get("card_id")),
        "version": _int(archive.get("content_version")),
        "title": archive_title(archive),
        "kind": _text(archive.get("kind")),
        "availability": availability,
        "archivedAt": _text(archive.get("archived_at")),
        # cleaned 只剩历史标题：可以看见（诚实标注），但不能作为改绑目标。
        "selectable": availability != AVAILABILITY_CLEANED,
    }
    if reason:
        option["availabilityReason"] = reason
    return option


def list_card_archives(
    conn: sqlite3.Connection,
    *,
    board_id: str,
    card_id: str,
    topic_id: str | None = None,
    limit: int = 100,
    attachments: Any = None,
) -> dict[str, Any]:
    """列出这张卡可改绑的历史归档（只读；同一板面 / 可选话题过滤）。

    只返回版本 / 标题 / 可用性等事实，不返回任何存储路径；cleaned 条目仍会列出，
    但 selectable=false（前端据此禁用，不伪造「可改绑」）。
    """
    board = _text(board_id).strip()
    card = _text(card_id).strip()
    if not board or not card:
        raise CardNotFound("board_id 与 card_id 必须提供")
    page_limit = _clamp(limit, default=100, low=1, high=100)
    service = _service_for(conn, attachments)
    info, _card = _card_ref_info(conn, board, card)
    filters = ["board_id = ?", "card_id = ?"]
    params: list[Any] = [board, card]
    if topic_id is not None:
        # 改绑目标必须同话题：空话题按「空」精确匹配（不把空当通配）。
        filters.append("COALESCE(topic_id, '') = ?")
        params.append(_text(topic_id))
    where = " AND ".join(filters)
    total_row = conn.execute(
        "SELECT COUNT(*) AS n FROM interactive_card_archives WHERE " + where,
        tuple(params),
    ).fetchone()
    total = _int(total_row["n"]) if total_row is not None else 0
    rows = conn.execute(
        "SELECT " + _ARCHIVE_COLUMNS + " FROM interactive_card_archives WHERE " + where
        + " ORDER BY content_version DESC, archived_at DESC LIMIT ?",
        tuple(params) + (page_limit,),
    ).fetchall()
    return {
        "boardId": board,
        "cardId": card,
        "topicId": (_text(topic_id) if topic_id is not None else None),
        "card": info,
        "archives": [_archive_option(conn, row, service) for row in rows],
        "total": total,
        "limit": page_limit,
    }


def _rebind_payload(
    conn: sqlite3.Connection,
    row: Any,
    *,
    requested_ref_id: str,
    previous_archive_id: str,
    target_archive_id: str,
    changed: bool,
    deduped: bool,
    service: Any,
) -> dict[str, Any]:
    """改绑回执：摘要 + 关联 / 消息身份；detail 由调用方在事务外补齐。"""
    summary = _ref_summary(conn, row, service)
    return {
        "ok": True,
        "changed": bool(changed),
        "deduped": bool(deduped),
        "requestedRefId": requested_ref_id,
        "refId": _text(_field(row, "ref_id")),
        "messageId": _text(_field(row, "message_id")),
        "previousArchiveId": previous_archive_id,
        "archiveId": target_archive_id,
        "reference": summary,
        "detail": None,
    }


def rebind_reference(
    conn: sqlite3.Connection,
    ref_id: str,
    archive_id: str,
    *,
    attachments: Any = None,
) -> dict[str, Any]:
    """把一条 active 引用改绑到同一张卡片的另一个真实历史归档。

    硬边界（按顺序校验，失败保留原引用并给稳定 code）：

    * 引用必须存在且 state='active'（已移除 -> reference_inactive）；
    * 目标归档必须真实存在（archive_not_found）；
    * 目标必须同板面（board_mismatch）/ 同话题（topic_mismatch）/
      同卡片（card_mismatch）；
    * 目标可用性不能是 cleaned（archive_cleaned；readable / retryable 允许）；
    * 同一条消息已经引用目标版本时去重（deduped=true，不重复写入、不改原关联）；
    * 真正写入时只在一个事务里 UPDATE 这一条关联的 archive_id；事务失败整体回滚，
      原引用保持不变（reference_failed），可重试。

    返回更新后的引用摘要 + 同一条引用的完整 detail（正文 / 材料 / 可用性 / 文件事实）。
    """
    requested = _text(ref_id).strip()
    target = _text(archive_id).strip()
    if not requested:
        raise ReferenceNotFound("缺少引用 id")
    if not target:
        raise ArchiveNotFound("缺少要改绑的归档 id")
    service = _service_for(conn, attachments)
    row = _ref_row(conn, requested)
    if row is None:
        raise ReferenceNotFound("找不到这条卡片引用")
    if _text(_field(row, "ref_state")) != REF_STATE_ACTIVE:
        raise ReferenceInactive("这条引用已经移除，不能再改绑（原关联保持不变）")
    ref_board = _text(_field(row, "ref_board_id"))
    ref_topic = _text(_field(row, "ref_topic_id"))
    current_archive = _row_archive(row)
    ref_card = _text(current_archive.get("card_id"))
    previous_archive_id = _text(current_archive.get("id"))
    target_row = _select_archive(conn, target)
    if target_row is None:
        raise ArchiveNotFound("找不到要改绑的历史归档")
    target_archive = _archive_facts(target_row)
    if _text(target_archive.get("board_id")) != ref_board:
        raise BoardMismatch("这份归档不属于当前板面（跨板面改绑被拒绝）")
    if _text(target_archive.get("topic_id")) != ref_topic:
        raise TopicMismatch("这份归档不属于当前话题（跨话题改绑被拒绝）")
    if _text(target_archive.get("card_id")) != ref_card:
        raise CardMismatch("这份归档不是同一张卡片（不能把引用换成别的卡）")
    availability, _reason, _file_payload = _availability(conn, target_archive, service)
    if availability == AVAILABILITY_CLEANED:
        raise ArchiveCleaned("目标版本的历史副本已按清理规则移除，不能改绑（原引用保持不变）")
    changed = False
    deduped = False
    final_ref_id = requested
    with transaction(conn):
        current = conn.execute(
            "SELECT id, state, archive_id FROM interactive_message_card_refs WHERE id = ?",
            (requested,),
        ).fetchone()
        if current is None:
            raise ReferenceNotFound("找不到这条卡片引用")
        if _text(current["state"]) != REF_STATE_ACTIVE:
            raise ReferenceInactive("这条引用已经移除，不能再改绑（原关联保持不变）")
        final_row: Any
        if _text(current["archive_id"]) == target:
            # 幂等重试：这条关联已经指向目标版本，不重复写入。
            deduped = True
            final_row = _ref_row(conn, requested)
        else:
            message_id = _text(_field(row, "message_id"))
            duplicate = conn.execute(
                "SELECT id FROM interactive_message_card_refs "
                "WHERE message_id = ? AND archive_id = ? AND state = ? AND id <> ?",
                (message_id, target, REF_STATE_ACTIVE, requested),
            ).fetchone()
            if duplicate is not None:
                # 同一条消息已经引用了目标版本：去重返回既有那条，不改原关联。
                deduped = True
                final_ref_id = _text(duplicate["id"])
                final_row = _ref_row(conn, final_ref_id)
            else:
                try:
                    cursor = conn.execute(
                        "UPDATE interactive_message_card_refs SET archive_id = ? "
                        "WHERE id = ? AND state = ? AND archive_id = ?",
                        (target, requested, REF_STATE_ACTIVE, previous_archive_id),
                    )
                except sqlite3.Error as exc:  # 事务内失败：整体回滚，原引用保留
                    raise ReferenceFailed(
                        "改绑没有保存，原引用保持不变，可以重试"
                    ) from exc
                if cursor.rowcount != 1:
                    raise ReferenceConflict("这条引用刚被改过，原引用保持不变，请重试")
                changed = True
                final_row = _ref_row(conn, requested)
        if final_row is None:  # pragma: no cover - 更新后必然存在
            raise ReferenceFailed("改绑后读不到这条引用，原引用保持不变")
        payload = _rebind_payload(
            conn,
            final_row,
            requested_ref_id=requested,
            previous_archive_id=previous_archive_id,
            target_archive_id=target,
            changed=changed,
            deduped=deduped,
            service=service,
        )
    payload["detail"] = reference_detail(conn, final_ref_id, attachments=service)
    return payload
