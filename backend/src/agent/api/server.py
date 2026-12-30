"""FastAPI application: health, SSE, credentials, turns, graph, approvals.

安全边界（本机 API）：

* 所有 `/api/*`（health 除外）都要求 QIO 会话令牌（Bearer / X-QIO-Session）；
  令牌由桌面壳生成，只活在这个进程里，不持久化、不进日志。
* CORS 只信任 QIO 自己的 WebView origin（开发模式额外允许本机 dev server）。
* Host 必须是回环地址（防 DNS rebinding）。
* SSE 用一次性、短 TTL、scope=events 的 ticket 认证，主令牌不进 URL。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import secrets
import sqlite3
import threading
import time
import uuid
from collections import Counter, deque
import contextlib
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, AsyncIterator, Callable

# anyio 是 starlette（fastapi 的依赖）自带的取消原语：收尾等待要屏蔽外层取消时用它，
# 见 _settle_upload_worker。它必然随 fastapi 一起安装，不是新增依赖。
import anyio
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from urllib.parse import quote

from agent.api.auth import TICKET_SCOPE_EVENTS, SessionAuth
from agent.api.bus import EventBus
from agent.api.events import AgentEvent, EventType, make_event
from agent.config import Settings
from agent.core.turn import TurnAcceptError
from agent.storage.turn_journal import JournalWriteError
from agent.credentials.providers import (
    CUSTOM_PRESET,
    MODEL_SUGGESTION_NOTE,
    find_preset,
    list_presets,
    preset_for_endpoint,
)
from agent.credentials.store import USABLE_VERIFY_STATES
from agent.graph.layout import assign_positions
# 记忆封块设置的键名、范围与旧键迁移：设置读写与运行时（turn_orchestrator）
# 共用同一处解析，避免两套语义漂移。
from agent.memory.fragment import (
    FRAGMENT_MAX_TURNS,
    FRAGMENT_MIN_TURNS,
    FRAGMENT_TURNS_KEY,
    resolve_max_turns,
)
from agent.services.app import SESSION_PAGE_DEFAULT_LIMIT, AppContext
# 附件路由的错误类型与可绑状态：模块级导入（无循环依赖）
from agent.services.attachments import (
    MATERIAL_SOURCE_KINDS,
    USER_PATH_SOURCE_KINDS,
    REFERENCE_AMBIGUOUS,
    REFERENCE_MISSING,
    STATE_CANCELLED as DISK_CANCELLED,
    STATE_FAILED as DISK_FAILED,
    AttachmentConfirmationRequired,
    AttachmentContentError,
    AttachmentError,
    DiskOutcome,
    UploadAborted,
    UploadTooLarge,
    rejected_failure_message,
)
# 上传作业：接收端 / 工作线程 / 收尾共享同一份终态（round 4 问题三）
from agent.services.attachment_upload import (
    NORMAL_SETTLE_SECONDS as UPLOAD_NORMAL_SETTLE_SECONDS,
    SETTLE_SECONDS as UPLOAD_SETTLE_SECONDS,
    # 桥接队列深度搬进了作业模块；名字继续在这里可用（容量口径的唯一来源，验收用例读它）
    UPLOAD_QUEUE_DEPTH,
    UploadJob,
    UploadJobEnded,
    abort_jobs_for,
    active_jobs as upload_active_jobs,
    run_material_worker,
)
from agent.services.planet import VISIBLE_CAPACITY, PlanetBrowseService
from agent.trace.redact import redact_text
from agent.storage.db_identity import (
    accept_current,
    check_enabled,
    check_integrity,
    connection_db_path,
    disabled_report,
)
# 终态动作表的读时投影只有一份实现（冻结契约 K3 / R6）：这里与 TurnJournal.facts 共用它
from agent.storage.turn_journal import project_terminal_actions

# 开发模式的 CORS 兜底：本机 dev server 任意端口。
DEV_ORIGIN_REGEX = r"^https?://(localhost|127\.0\.0\.1|\[::1\])(:\d+)?$"

# 实例心跳间隔（契约 C1）：远小于 HEARTBEAT_TTL（90s），
# 正常运行时始终「心跳新鲜」；崩溃时停止，靠 TTL + pid 兜底判死。
HEARTBEAT_INTERVAL_SECONDS = 30.0

# 关闭行为跨壳一致性（R9 契约 §11；问题 2 缓存一致性）：
# PUT /api/settings/ui 成功后把规范化值写到数据目录的纯文本侧信道文件，壳侧（Rust）
# 同步读取即可即时生效，不依赖 HTTP 往返。值域与 API 校验一致。
UI_CLOSE_BEHAVIOR_FILE = "ui-close-behavior"
UI_CLOSE_BEHAVIORS = ("ask", "tray", "quit")
# 独立失效标记：原子替换失败（或旧文件删不掉）时，用它宣布旧 sidecar 不可再被信任。
# 与 sidecar 同目录，JSON：{"version":1,"sha256":"<旧 sidecar 原始字节 sha256 或 *>",
# "created_at":<unix 秒>,"reason":"..."}。必须与 frontend/src-tauri/src/main.rs 的
# CLOSE_BEHAVIOR_INVALID_FILE / close_behavior_sidecar_invalidated 解析逻辑保持一致。
UI_CLOSE_BEHAVIOR_INVALID_FILE = UI_CLOSE_BEHAVIOR_FILE + ".invalid"
# sidecar 新鲜度 TTL：7 天；必须与 Rust 的 CLOSE_BEHAVIOR_SIDECAR_TTL 保持一致。
# 过期 sidecar 不再被壳信任（回退后端确认）；成功写入 / GET 修复会刷新 mtime。
UI_CLOSE_BEHAVIOR_TTL_SECONDS = 7 * 24 * 60 * 60

# 后端是 sidecar 的唯一写者（壳只读、不写，避免壳用旧缓存覆盖后端新值）。
# 进程内把写入/修复串行化（RLock 允许 GET 修复内部复用写入）；QIO 只有一个后端进程，
# 不假设跨进程并发写；若未来多写者，需要额外的文件锁/代际号。
_UI_CLOSE_BEHAVIOR_LOCK = threading.RLock()


def _ui_close_behavior_path(data_dir: Any) -> Path:
    return Path(data_dir) / UI_CLOSE_BEHAVIOR_FILE


def _ui_close_behavior_invalidator_path(data_dir: Any) -> Path:
    return Path(data_dir) / UI_CLOSE_BEHAVIOR_INVALID_FILE


def _parse_ui_close_behavior_sidecar(raw: bytes) -> str | None:
    """把 sidecar 原始字节归一化为 ask/tray/quit；非法/非 UTF-8 返回 None。"""
    try:
        value = raw.decode("utf-8").strip().lower()
    except UnicodeDecodeError:
        return None
    return value if value in UI_CLOSE_BEHAVIORS else None


def _ui_close_behavior_sha256(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _write_ui_close_behavior_invalidator(
    target: Path, *, reason: str, log: logging.Logger
) -> bool:
    """写独立失效标记；**不经过 os.replace**（失败模拟会拦截 replace）。

    标记直接截断写入并 fsync：即使只写了一半，壳侧也会把「损坏标记」保守地当成通配
    失效（宁可不信任旧值，也不信任停更的缓存）。返回 True 即表示已立刻失效：旧 sidecar
    的原始字节 sha256 与标记一致（或标记为通配 *）时不得再被当作有效 sidecar。

    标记不依赖 wall clock、没有过期时间：残留的旧 sha 只可能命中相同旧内容，最多让壳
    多一次保守的后端回读，绝不会让旧值重新被信任；成功写入或 GET 修复会 best-effort
    清理它（见 _write_ui_close_behavior / _ensure_ui_close_behavior_sidecar）。
    """
    raw: bytes | None
    try:
        raw = target.read_bytes()
    except FileNotFoundError:
        raw = None
    except OSError:
        # 读不到旧字节就无法按内容精确失效：退化为通配失效（更保守）。
        log.warning(
            "读取旧 ui-close-behavior 原始字节失败，使用通配失效标记：%s",
            target,
            exc_info=True,
        )
        raw = None
    payload = {
        "version": 1,
        "sha256": _ui_close_behavior_sha256(raw) if raw is not None else "*",
        "created_at": int(time.time()),
        "reason": reason,
    }
    marker = _ui_close_behavior_invalidator_path(target.parent)
    try:
        marker.parent.mkdir(parents=True, exist_ok=True)
        with open(marker, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(payload, handle, ensure_ascii=False, sort_keys=True)
            handle.flush()
            os.fsync(handle.fileno())
        return True
    except Exception:  # noqa: BLE001
        log.error(
            "写入 ui-close-behavior 失效标记失败：%s（reason=%s）",
            marker,
            reason,
            exc_info=True,
        )
        return False


def _invalidate_ui_close_behavior_cache(
    target: Path, *, reason: str, log: logging.Logger
) -> None:
    """写失败后让旧 sidecar 不可信：失效标记 → 删除旧文件 → 覆盖为非法内容。

    顺序与原因：
    1. 先写独立失效标记（不依赖 os.replace；成功即立刻失效，即使旧文件删不掉）；
    2. 标记成功后仍尝试删除旧文件，减少残留与误读（删除失败也无妨，标记拦截旧内容）；
    3. 标记写失败才退而求其次直接删除旧文件；
    4. 删除也失败才尝试把旧文件直接写成非法内容（截断写，不经 replace）；
    5. 全部失败如实记 error（此时旧文件仍可能在，壳若也读不到后端就只剩 ask 兜底）。
    不写入任何新合法值：DB 已是新值，侧信道宁缺毋滥。
    """
    marker_written = _write_ui_close_behavior_invalidator(
        target, reason=reason, log=log
    )
    if marker_written:
        # 标记已成功写入：旧 sidecar 已立刻失效；仍尝试删除旧文件，减少残留和误读。
        try:
            target.unlink(missing_ok=True)
        except Exception:  # noqa: BLE001
            log.warning(
                "ui-close-behavior 已写入失效标记，但删除旧 sidecar 失败（旧值仍会被标记拦截）：%s",
                target,
                exc_info=True,
            )
        return
    # 标记没写成：退而求其次直接删旧文件（缺失的 sidecar 同样不会被信任）。
    try:
        target.unlink(missing_ok=True)
        log.error(
            "无法写入 ui-close-behavior 失效标记，已删除（或原本就不存在）旧 sidecar 使缓存失效：%s",
            target,
        )
        return
    except Exception:  # noqa: BLE001
        log.error("删除旧 ui-close-behavior 失败，尝试覆盖为非法内容：%s", target, exc_info=True)
    # 删除也失败：直接截断覆盖为非法内容（不经 os.replace，不能再依赖原子替换）。
    try:
        with open(target, "w", encoding="utf-8", newline="\n") as handle:
            handle.write("!invalidated\n")
            handle.flush()
            os.fsync(handle.fileno())
        log.error(
            "无法写入失效标记或删除旧 ui-close-behavior，已将旧 sidecar 覆盖为非法内容（壳侧不会信任）：%s",
            target,
        )
    except Exception:  # noqa: BLE001
        log.error(
            "ui-close-behavior 失效手段全部失败：旧 sidecar 仍可能被壳信任（reason=%s）：%s",
            reason,
            target,
            exc_info=True,
        )


def _write_ui_close_behavior(data_dir: Any, behavior: str) -> bool:
    """原子写入关闭行为侧信道（同目录 tmp + fsync + os.replace）；失败使旧缓存失效、不抛。

    只接受规范化值 ask / tray / quit：非法值直接返回 False，**不触碰 sidecar、临时文件
    或失效标记**（不覆盖、也不失效已有合法缓存）。

    写失败时 DB 已是新值，旧 sidecar 绝不能再被信任：走 _invalidate_ui_close_behavior_cache
    （失效标记 → 删除 → 覆盖非法内容），全部失败如实 error。成功写入后 best-effort 删除
    失效标记（删不掉只会导致一次保守的后端回读，不会信任旧值）。
    文件属于运行时数据目录，不涉及 DB / 迁移；重置清目录时自然清掉。
    """
    log = logging.getLogger(__name__)
    value = str(behavior or "").strip()
    if value not in UI_CLOSE_BEHAVIORS:
        log.warning(
            "非法的 ui.close_behavior=%r：未写入侧信道文件，也不触碰失效标记",
            behavior,
        )
        return False
    target = _ui_close_behavior_path(data_dir)
    marker = _ui_close_behavior_invalidator_path(data_dir)
    tmp_path = target.with_name(f"{target.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp")
    with _UI_CLOSE_BEHAVIOR_LOCK:
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            with open(tmp_path, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(value)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_path, target)
        except Exception:  # noqa: BLE001 - 侧信道写失败不能让设置保存失败
            log.error(
                "写入 ui-close-behavior 侧信道失败（设置仍已保存，正使旧缓存失效，壳侧会回退读取后端设置）：%s",
                target,
                exc_info=True,
            )
            try:
                tmp_path.unlink(missing_ok=True)
            except Exception:  # noqa: BLE001
                log.error(
                    "清理 ui-close-behavior 临时文件失败：%s", tmp_path, exc_info=True
                )
            _invalidate_ui_close_behavior_cache(target, reason="write_failed", log=log)
            return False
        # 成功：原子替换后旧内容已不存在，best-effort 清理失效标记。
        try:
            marker.unlink(missing_ok=True)
        except Exception:  # noqa: BLE001
            log.warning(
                "清理 ui-close-behavior 失效标记失败（残留标记只会导致下次读取保守回退后端，不会信任旧值）：%s",
                marker,
                exc_info=True,
            )
        return True


def _close_behavior_invalidation_marker_hit(data_dir: Any, raw: bytes | None) -> bool:
    """失效标记是否命中当前 sidecar 原始字节。

    标记缺失 = False；标记损坏/不可读/字段非法 = True（保守失效，与 Rust 同语义）。
    sidecar 已缺失时返回 False（缺失本身就无效，无需依赖标记内容）。
    """
    log = logging.getLogger(__name__)
    marker = _ui_close_behavior_invalidator_path(data_dir)
    try:
        marker_bytes = marker.read_bytes()
    except FileNotFoundError:
        return False
    except OSError:
        log.warning(
            "读取 ui-close-behavior 失效标记失败，保守视为已失效：%s",
            marker,
            exc_info=True,
        )
        return True
    if raw is None:
        return False
    try:
        parsed = json.loads(marker_bytes.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        log.warning("ui-close-behavior 失效标记损坏，保守视为已失效：%s", marker)
        return True
    if not isinstance(parsed, dict):
        log.warning("ui-close-behavior 失效标记格式非法，保守视为已失效：%s", marker)
        return True
    expected = parsed.get("sha256")
    if expected == "*":
        return True
    if (
        not isinstance(expected, str)
        or len(expected) != 64
        or any(ch not in "0123456789abcdefABCDEF" for ch in expected)
    ):
        log.warning(
            "ui-close-behavior 失效标记缺少合法 sha256，保守视为已失效：%s", marker
        )
        return True
    return _ui_close_behavior_sha256(raw) == expected.lower()


def _read_valid_close_behavior_sidecar(
    data_dir: Any, *, now: float | None = None
) -> str | None:
    """返回可被信任的 sidecar 值；缺失/损坏/过期/被失效标记命中一律 None。

    与 Rust `read_close_behavior_sidecar_at` 同语义：UTF-8 文本、归一化后值合法、
    未被失效标记命中、mtime 距 now 不超过 UI_CLOSE_BEHAVIOR_TTL_SECONDS。
    时钟策略：mtime 晚于 now（时钟回拨/未来时间戳）无法证明新鲜，同样视为无效，
    交给 GET 修复或壳回退后端；不把未来时间戳当“永久新鲜”。
    """
    log = logging.getLogger(__name__)
    target = _ui_close_behavior_path(data_dir)
    try:
        raw = target.read_bytes()
    except FileNotFoundError:
        return None
    except OSError:
        log.warning("读取 ui-close-behavior 侧信道失败：%s", target, exc_info=True)
        return None
    if _close_behavior_invalidation_marker_hit(data_dir, raw):
        log.warning("ui-close-behavior 被失效标记命中，忽略旧值：%s", target)
        return None
    value = _parse_ui_close_behavior_sidecar(raw)
    if value is None:
        log.warning("ui-close-behavior 内容损坏/非法，忽略旧值：%s", target)
        return None
    try:
        mtime = target.stat().st_mtime
    except OSError:
        log.warning("无法读取 ui-close-behavior 修改时间：%s", target, exc_info=True)
        return None
    current = time.time() if now is None else now
    age = current - mtime
    if age < 0 or age > UI_CLOSE_BEHAVIOR_TTL_SECONDS:
        log.warning(
            "ui-close-behavior 已过期或修改时间不可信（age=%.0fs，TTL=%ss），忽略旧值：%s",
            age,
            UI_CLOSE_BEHAVIOR_TTL_SECONDS,
            target,
        )
        return None
    return value


def _ensure_ui_close_behavior_sidecar(data_dir: Any, db_value: str) -> None:
    """GET /api/settings/ui 时按 DB 权威值修复/预热 sidecar（不改变 GET 响应形状）。

    只在 sidecar 缺失/损坏/过期/被失效标记命中/与 DB 值不一致时原子写回 DB 值并清理
    标记；有效且与 DB 一致时不重写（不每次 GET 都落盘）。失败时 _write_ui_close_behavior
    会重新写失效标记，因此不会误清标记；成功时它会 best-effort 删除标记。
    额外：有效且与 DB 一致但残留一个“不命中当前内容”的旧标记时，只 best-effort 清标记
    （不重写 sidecar），避免以后写回同一旧值时误命中。任何异常只记日志，不影响响应。
    """
    log = logging.getLogger(__name__)
    with _UI_CLOSE_BEHAVIOR_LOCK:
        try:
            current = _read_valid_close_behavior_sidecar(data_dir)
            marker = _ui_close_behavior_invalidator_path(data_dir)
            if current == db_value:
                if marker.exists():
                    try:
                        marker.unlink(missing_ok=True)
                    except OSError:
                        log.warning(
                            "清理残留的 ui-close-behavior 失效标记失败：%s",
                            marker,
                            exc_info=True,
                        )
                return
            if not _write_ui_close_behavior(data_dir, db_value):
                log.error(
                    "GET /api/settings/ui 未能修复 ui-close-behavior 侧信道"
                    "（DB 值 %r 仍为权威，壳侧将回退 HTTP 读取）：%s",
                    db_value,
                    _ui_close_behavior_path(data_dir),
                )
        except Exception:  # noqa: BLE001 - 缓存修复失败不能影响设置读取
            log.warning(
                "GET /api/settings/ui 修复 ui-close-behavior 侧信道时异常（不影响响应）",
                exc_info=True,
            )


def _read_db_close_behavior_and_ensure_sidecar(
    data_dir: Any, read_db: Callable[[], str]
) -> str:
    """在锁内读取 DB 权威值并 ensure sidecar（GET /api/settings/ui 使用）。

    锁覆盖「读 DB + 修复 sidecar」，与 PUT 的「写 DB + 写 sidecar」在同一把锁下串行：
    * GET 先持锁：PUT 的 DB 写入与 sidecar 写入都要等 GET 完成，之后仍以新值覆盖，
      不会出现“GET 读到旧 DB → PUT 写新 DB+新 sidecar → GET 把旧值写回 sidecar”的丢失更新；
    * PUT 先持锁：GET 读到的一定是提交后的新 DB 值（随后 ensure 也写成新值）。
    RLock 可重入，_ensure_ui_close_behavior_sidecar 内部再次加锁不会死锁。
    仅在单进程内有效（QIO 单后端进程；多 worker/多进程同时写同一 data_dir 不支持）。
    """
    with _UI_CLOSE_BEHAVIOR_LOCK:
        db_value = read_db()
        _ensure_ui_close_behavior_sidecar(data_dir, db_value)
        return db_value


#: GET /content 只把「确定安全、可内联查看」的类型如实告诉浏览器（并始终带 nosniff）。
#: HTML / SVG / XML 这类会执行脚本或带外链的类型**不内联**：一律 application/octet-stream。
#: Phase 4A1 可复用的内联图片类型（其余类型不做原始内容版本共享）。
DEFAULT_IMAGE_CONTENT_SUFFIXES = frozenset({".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"})

INLINE_SAFE_SUFFIXES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".bmp": "image/bmp",
    ".txt": "text/plain; charset=utf-8",
    ".md": "text/plain; charset=utf-8",
    ".log": "text/plain; charset=utf-8",
    ".csv": "text/plain; charset=utf-8",
    ".json": "application/json",
    ".pdf": "application/pdf",
    ".mp3": "audio/mpeg",
    ".wav": "audio/wav",
    ".mp4": "video/mp4",
    ".webm": "video/webm",
    ".ogg": "audio/ogg; codecs=opus",
    # 代码 / 文本文件（卡片内预览按行号只读渲染）。
    # 一律走 text/plain：即使内容是 HTML / XML，浏览器也不会按标记解析（叠加 nosniff），
    # 前端拿到的是字节 → 自己渲染成带行号的文本，不执行、不解析。
    ".py": "text/plain; charset=utf-8",
    ".pyi": "text/plain; charset=utf-8",
    ".ts": "text/plain; charset=utf-8",
    ".tsx": "text/plain; charset=utf-8",
    ".js": "text/plain; charset=utf-8",
    ".jsx": "text/plain; charset=utf-8",
    ".mjs": "text/plain; charset=utf-8",
    ".cjs": "text/plain; charset=utf-8",
    ".vue": "text/plain; charset=utf-8",
    ".java": "text/plain; charset=utf-8",
    ".kt": "text/plain; charset=utf-8",
    ".c": "text/plain; charset=utf-8",
    ".h": "text/plain; charset=utf-8",
    ".cpp": "text/plain; charset=utf-8",
    ".hpp": "text/plain; charset=utf-8",
    ".cs": "text/plain; charset=utf-8",
    ".go": "text/plain; charset=utf-8",
    ".rs": "text/plain; charset=utf-8",
    ".rb": "text/plain; charset=utf-8",
    ".php": "text/plain; charset=utf-8",
    ".sh": "text/plain; charset=utf-8",
    ".ps1": "text/plain; charset=utf-8",
    ".bat": "text/plain; charset=utf-8",
    ".sql": "text/plain; charset=utf-8",
    ".toml": "text/plain; charset=utf-8",
    ".ini": "text/plain; charset=utf-8",
    ".cfg": "text/plain; charset=utf-8",
    ".yaml": "text/plain; charset=utf-8",
    ".yml": "text/plain; charset=utf-8",
    ".css": "text/plain; charset=utf-8",
    ".scss": "text/plain; charset=utf-8",
    ".less": "text/plain; charset=utf-8",
}



# 摘要只给「一句」：详情层要的是看得懂，不是把整段摘要摊开
_SENTENCE_END = "。！？!?\n"


def _normalized_endpoint(value: str | None) -> str:
    """地址比较用的归一化形式：忽略大小写与结尾斜杠。"""
    return (value or "").strip().rstrip("/").lower()


def _same_endpoint(left: str | None, right: str | None) -> bool:
    """两个地址是不是同一个（空地址永不相等：不知道属于哪里就别乱发）。"""
    normalized = _normalized_endpoint(left)
    return bool(normalized) and normalized == _normalized_endpoint(right)


def _first_sentence(text: str | None) -> str | None:
    """取摘要首句；没有内容就不返回，绝不编造。"""
    cleaned = (text or "").strip()
    if not cleaned:
        return None
    for idx, char in enumerate(cleaned):
        if char in _SENTENCE_END:
            return cleaned[: idx + 1].strip()
    return cleaned


def _apply_settings_patch(ctx, section: str, body: dict) -> dict:
    """设置写入的统一入口：先全量校验 → 单事务提交 → 再应用运行时。

    M08：一个设置请求是**整体**。校验失败返回 400、写库失败返回 500，两种情况
    下数据库与运行时都保持整套旧值（`SettingsService` 负责事务与回滚语义）。
    """
    from agent.services.settings_service import (
        SettingsService,
        SettingsValidationError,
        SettingsWriteError,
    )

    try:
        result = SettingsService(ctx).apply({section: body})
    except SettingsValidationError as exc:
        raise HTTPException(status_code=400, detail=exc.detail) from None
    except SettingsWriteError as exc:
        raise HTTPException(status_code=500, detail=exc.detail) from None
    payload = dict(result.sections.get(section) or {})
    # 只有工具历史设置会在提交成功后真的清理，把清理条数一并回给界面
    for key in ("purged", "records_purged"):
        if key in result.applied:
            payload[key] = result.applied[key]
    return payload


def _knowledge_payload(ctx, item) -> dict:
    """知识条目的结构化载荷（列表与新建共用）。"""
    topic_name = None
    if item.topic_id:
        node = ctx.topics.nodes.get_topic(item.topic_id)
        topic_name = node.name if node is not None else None
    provenance = dict(item.provenance or {})
    node_ids = list(item.node_ids or [])
    return {
        "id": item.id,
        "category": item.category,
        "state": item.state.value,
        "content": item.content,
        "confidence": item.confidence,
        "topic_id": item.topic_id,
        "topic_name": topic_name,
        # 「看得懂」三件套：从哪来、管多大范围、什么时候结束的
        "source": _knowledge_source_label(provenance),
        "scope": _knowledge_scope(ctx, item),
        # M02：范围以**真实节点归属**为准，`topic_id` 只是兼容字段。
        # 界面据此显示「全局（你）/ 某个话题 / 未指定归属（需确认）」。
        "scope_nodes": node_ids,
        "scope_global": bool(getattr(item, "scope_global", False)),
        "scope_unresolved": bool(getattr(item, "scope_unresolved", False)),
        # R02：版本链身份，管理界面据此判断「这条还是不是当前版本」
        "chain_id": getattr(item, "chain_id", "") or "",
        "version": getattr(item, "version", 1),
        "supersedes_id": getattr(item, "supersedes_id", None),
        "ended": bool(provenance.get("ended_at")),
        "ended_at": provenance.get("ended_at"),
        # Phase 1 C：审批入口需要看见「这条是主对话提议 / 事实确定程度 / 依据」，
        # 不把内部 JSON 整个丢给前端。
        "epistemic_status": provenance.get("epistemic_status"),
        "evidence_ids": list(provenance.get("evidence_ids") or []),
        "turn_id": provenance.get("turn_id"),
        "provenance_source": provenance.get("source"),
        "created_at": item.created_at,
        "updated_at": item.updated_at,
    }


def _relation_change_list(raw: object) -> list[dict]:
    """关系增删入参清洗：只接受 `[{"type": str, "target": str}]`，空项丢弃。

    不猜类型、不按名称自动创建实体：目标按名称匹配**真实节点**（与既有
    add/remove relation 的语义一致），找不到目标时后端不会凭空造一个同名实体。
    非法形状整条丢弃而不是 500：界面已经按真实值提交，坏输入只可能来自老客户端。
    """
    if not isinstance(raw, list):
        return []
    out: list[dict] = []
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        rel_type = str(entry.get("type") or "").strip()
        target = str(entry.get("target") or "").strip()
        if rel_type and target:
            out.append({"type": rel_type, "target": target})
    return out


_KNOWLEDGE_SOURCE_LABELS = {
    "onboarding": "引导",
    "dream_correct": "后台整理",
    "main_chat": "主对话",
    # 阶段二 C（契约 §12.5）：后台写入只写 maintenance.models 的来源键，
    # 这里统一映射成「后台整理」；原始键仍由负载里的 provenance_source 返回。
    "background_extraction": "后台整理",
    "maintenance_merge": "后台整理",
    "maintenance_normalize": "后台整理",
    "maintenance_restore": "后台整理",
}


def _knowledge_source_label(provenance: dict) -> str:
    """把内部的来源标记翻译成人话（用户不需要看到 fragment_id 这类东西）。"""
    if provenance.get("corrected_from"):
        return "你的修正"
    label = _KNOWLEDGE_SOURCE_LABELS.get(str(provenance.get("source") or ""))
    if label:
        return label
    if provenance.get("fragment_id"):
        return "对话"
    return "未记录"


def _topic_ended(ctx, topic_id: str) -> bool:
    """话题是否已结束（标记存在 nodes.meta.ended_at）。"""
    node = ctx.topics.nodes.get_topic(topic_id)
    return bool(node is not None and node.meta.get("ended_at"))


def _knowledge_scope(ctx, item) -> str:
    """这条知识作用在哪里：全局（你）/ 某个话题 / 某张实体卡 / 未指定。"""
    if item.topic_id:
        node = ctx.topics.nodes.get_topic(item.topic_id)
        return f"话题：{node.name}" if node is not None else "话题"
    for node_id in item.node_ids or []:
        node = ctx.topics.nodes.get(node_id)
        if node is None:
            continue
        if node.type == "user":
            return "全局（你）"
        if node.type == "entity":
            return f"实体：{node.name}"
        if node.type == "topic":
            return f"话题：{node.name}"
    return "未指定"


def _dev_task_row(workspaces, task) -> dict:
    """开发任务列表的一行（列表接口与放弃接口**共用同一形状**）。

    状态一律来自工作区本身；已放弃的任务照样在列表里（`abandoned: true`），
    只是界面的「未完成」视图会把它过滤掉。
    """
    status = workspaces.status(task.id)
    return {
        "id": task.id,
        "request": task.request[:200],
        "phase": status.get("phase"),
        "submitted": bool(status.get("submitted")),
        "test_passed": status.get("last_test_passed"),
        # 证据是否对应当前内容：false 就是「改过，结论不算数了」
        "test_evidence_current": bool(status.get("test_evidence_current")),
        "updated_at": status.get("last_test_at") or status.get("created_at"),
        # 有没有「在某个环境里跑它的测试」的授权（范围另见 /api/dev/authorizations）
        "authorized": bool(status.get("test_authorized")),
        # 放弃开发（不可逆终态）：界面按 !submitted && !abandoned 过滤未完成列表
        "abandoned": bool(status.get("abandoned")),
        "abandoned_at": status.get("abandoned_at"),
    }


def _position_snapshot(ctx) -> dict:
    """完整位置状态 wire 对象（契约 §3.1/§14.7）：runtime 快照与 ANCHOR 事件唯一来源。"""
    service = getattr(ctx, "position_state", None)
    if service is None:
        # 迁移未就绪/旧测试替身：如实走 A 的同一读取函数，不在这里拼接第二份事实。
        from agent.services.position_state import PositionStateService

        service = PositionStateService(ctx.conn)
    return service.read()


def _authoritative_anchor_snapshot(ctx) -> dict:
    """当前权威位置快照（契约 §3.1/§14.7）：与 _publish_anchor_event 同一数据源。

    GET /api/runtime/state 是 RESYNC 之后的权威快照。R16 起停止在这里分别读
    Anchor + pending 再拼接：整份 position 对象由 PositionStateService.read()
    在单一读事务内产出（含两类版本与 db identity），与 ANCHOR 事件、HTTP 命令
    结果完全同源。
    """
    return _position_snapshot(ctx)


def _nav_request_error(ctx, status_code: int, code: str, **extra) -> JSONResponse:
    """导航入口的请求级拒绝（缺身份/缺依据）：结构化 code + 当前只读 position。"""
    try:
        position = _position_snapshot(ctx)
    except Exception:  # noqa: BLE001 - 位置读不到时如实 null（拒绝本身与位置无关）
        logging.getLogger(__name__).warning(
            "failed to read position for navigation rejection", exc_info=True
        )
        position = None
    content = {
        "ok": False,
        "code": code,
        "detail": code,
        "changed": False,
        "replay": False,
        "inactive": status_code == 409,
        "conflict": code == "navigation_command_conflict",
        "command_id": None,
        "nav_version": (position or {}).get("nav_version"),
        "position_version": (position or {}).get("position_version"),
        "position": position,
    }
    content.update(extra)
    return JSONResponse(status_code=status_code, content=content)


def _select_history_invalid_state(ctx, command) -> str | None:
    """已 applied 的 select_history 命令是否因后续选择/取消而失效（§5 明确拒绝）。"""
    stored = dict(getattr(command, "result", None) or {})
    intent_id = stored.get("intent_id")
    if not intent_id:
        return None
    try:
        intent = ctx.bindings.intent_by_id(str(intent_id))
    except Exception:  # noqa: BLE001 - 读不到意图时不猜测失效
        logging.getLogger(__name__).warning(
            "failed to read continuation intent for replay", exc_info=True
        )
        return None
    if intent is not None and intent.state in ("replaced", "cancelled"):
        return intent.state
    return None


def _manual_navigation_response(ctx, command) -> JSONResponse:
    """手动导航命令结果 → 既有响应字段 + §5 冻结新字段（同源完整 position）。"""
    stored = dict(getattr(command, "result", None) or {})
    position = dict(getattr(command, "position", None) or {})
    invalid_state = None
    status = str(getattr(command, "status", "") or "")
    if status == "applied" and getattr(command, "replay", False):
        invalid_state = _select_history_invalid_state(ctx, command)
    pending = False
    try:
        current = ctx.bindings.peek_intent()
    except Exception:  # noqa: BLE001
        current = None
    intent_id = stored.get("intent_id")
    if current is not None and intent_id and current.intent_id == intent_id:
        pending = current.state == "registered"
    body = {
        "ok": status == "applied" and invalid_state is None,
        "status": "superseded" if invalid_state else status,
        "changed": bool(getattr(command, "changed", False)),
        "replay": bool(getattr(command, "replay", False)),
        "inactive": bool(getattr(command, "inactive", False)) or invalid_state is not None,
        "conflict": bool(getattr(command, "conflict", False)),
        "code": (
            "continuation_request_inactive"
            if invalid_state
            else getattr(command, "code", None)
        ),
        "command_id": getattr(command, "command_id", None),
        "nav_version": getattr(command, "nav_version", None),
        "position_version": getattr(command, "position_version", None),
        "position": position,
        "topic_id": position.get("topic_id"),
        "topic_name": position.get("topic_name"),
        "fragment_id": position.get("fragment_id"),
        "fragment_title": position.get("fragment_title"),
        "historic": bool(position.get("historic")),
        "created_fragment_id": stored.get("created_fragment_id"),
        "source_fragment_id": stored.get("source_fragment_id"),
        "intent_id": stored.get("intent_id"),
        "intent_version": stored.get("intent_version"),
        "state": invalid_state or stored.get("state"),
        "opens_current": bool(stored.get("opens_current")),
        "pending": bool(pending and not invalid_state),
        "cancelled": stored.get("cancelled"),
        "cancelled_intent_id": stored.get("cancelled_intent_id"),
    }
    if invalid_state is not None:
        return JSONResponse(status_code=409, content=body)
    if status in ("rejected", "superseded", "conflict"):
        return JSONResponse(status_code=409, content=body)
    return JSONResponse(status_code=200, content=body)


async def _run_manual_navigation(ctx, transition) -> JSONResponse:
    """手动导航唯一执行路径：apply（内含身份重放/冲突/CAS）→ 真实成功才广播一次。"""
    from agent.services.position_state import PositionStateService

    service = getattr(ctx, "position_state", None)
    if service is None:
        service = PositionStateService(ctx.conn)
    command = service.apply(transition)
    status = str(getattr(command, "status", "") or "")
    if (
        status == "applied"
        and getattr(command, "changed", False)
        and not getattr(command, "replay", False)
    ):
        await ctx._publish_anchor_event(
            origin="manual",
            position=command.position,
            command_id=command.command_id,
        )
    return _manual_navigation_response(ctx, command)


def _submission_basis(ctx) -> dict:
    """R17 §2.1 轮次受理依据快照（只读、受理这一刻一次性读取）。

    R18 §2.1 起实现提取到共享的 `agent.services.turn_basis.submission_basis`：
    普通发送、重发与互动板提交共用同一份读取逻辑，避免复制两份快照事实。
    这里保留既有函数名/行为，作为 `/api/turns`、`/api/turns/{turn_id}/resend` 与
    既有测试的调用入口（返回值与键集完全不变）。
    """
    from agent.services.turn_basis import submission_basis

    return submission_basis(ctx)


async def _stream_events_until_shutdown(
    bus: EventBus,
    shutdown: Any,
    last_event_id: str | None,
    assistant_stream: str | None,
) -> AsyncIterator[str]:
    """SSE 字节流：关停信号一到就结束，不让 uvicorn 干等长连接超时。

    正常运行时与 `bus.stream()` 行为一致（只是把「读下一个事件」与「关停信号」
    一起等）；关停开始时：

    * 尚未连接 / 刚连上的订阅立即结束（关停期间不建立新的长连接）；
    * 已经连着的订阅被唤醒，生成器主动收尾（关闭内层 bus 流、释放订阅者），
      这样 uvicorn 的 graceful shutdown 不必等 SSE 连接自己断开；
    * 关停先到时不取消/不影响 bus 的其它订阅者：只结束这一条连接。

    客户端断开时同样走 finally 清理，不泄漏未完成的读任务或等待任务。
    """
    if shutdown.is_shutting_down():
        return
    inner = bus.stream(last_event_id, assistant_stream=assistant_stream)
    shutdown_waiter = asyncio.ensure_future(shutdown.wait_for_shutdown())
    pending_next: asyncio.Task | None = None
    try:
        while True:
            if shutdown.is_shutting_down():
                break
            pending_next = asyncio.ensure_future(inner.__anext__())
            done, _pending = await asyncio.wait(
                {pending_next, shutdown_waiter},
                return_when=asyncio.FIRST_COMPLETED,
            )
            if pending_next in done:
                try:
                    chunk = pending_next.result()
                except StopAsyncIteration:
                    pending_next = None
                    break
                pending_next = None
                yield chunk
                continue
            # 关停先到：主动结束这条事件流。
            break
    finally:
        if pending_next is not None and not pending_next.done():
            pending_next.cancel()
        if pending_next is not None:
            with contextlib.suppress(BaseException):
                await pending_next
        with contextlib.suppress(BaseException):
            await inner.aclose()
        if not shutdown_waiter.done():
            shutdown_waiter.cancel()
        with contextlib.suppress(BaseException):
            await shutdown_waiter


def create_app(
    settings: Settings,
    conn: sqlite3.Connection,
    *,
    close_db_on_shutdown: bool = False,
) -> FastAPI:
    bus = EventBus()
    ctx = AppContext(settings, conn, bus)
    # R9 契约 §11（W5）：退出闸门 + 一次性关闭。必须在 lifespan 之前建立：
    # 退出路由与 lifespan 共用**同一个** aclose 任务（退出收尾只执行一次），
    # middleware 也从收到请求那一刻起拒绝新工作（503）。
    from agent.api.lifecycle_routes import ShutdownCoordinator, build_lifecycle_router

    shutdown = ShutdownCoordinator()

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        """应用生命周期：启动后台维护，关闭时按顺序收尾。

        startup 必须有 running loop 才可能真正启动后台任务 —— 所以维护调度
        放在这里，而不是 `create_app()` 那种同步构造阶段（旧代码在那里
        `try: start() except RuntimeError: pass`，等于**从未启动**还不出声）。

        shutdown 顺序：停维护 → 停 Turn → 停 TaskManager → 关 adapter/HTTP
        → （真实入口才）关 DB。DB 放在最后，避免后台任务还在写时连接先断了。
        """
        ctx.maintenance.start()
        # 附件：重启收敛 —— 上次没完成准备的标成 failed（可重试）、副本丢了标 missing、
        # 清掉自己留下的 .part 临时文件。不猜状态，只写文件世界的事实。
        try:
            recovered = ctx.attachments.reconcile()
            if recovered.get("recovered_prepared") or recovered.get("temp_files_removed"):
                logging.getLogger(__name__).info("attachments reconciled: %s", recovered)
        except Exception:  # noqa: BLE001 - 收敛失败不该让应用起不来
            logging.getLogger(__name__).warning("attachment reconcile failed", exc_info=True)
        # 阶段 2：进程重启后把「卡在 running」的派生任务放回可重试状态，
        # 并把上次没做完的补齐（幂等，不重放任何外部副作用）。
        try:
            from agent.services import derived_tasks

            recovered = derived_tasks.recover_stale(ctx.conn)
            if recovered:
                logging.getLogger(__name__).info("recovered %s stale derived tasks", recovered)
        except Exception:  # noqa: BLE001 - 恢复失败不该让应用起不来
            logging.getLogger(__name__).warning("derived task recovery failed", exc_info=True)
        # 两条恢复链都要跑，顺序有依赖：
        # 1) R9 审批 v2 恢复（契约 §5.1）—— waiting 恢复待审批、过期收口、
        #    executing -> interrupted_unverified（不自动重放）、approved 重核对后执行。
        #    必须先跑：互动恢复可能立刻提交 Turn，而提交/执行会读审批与授权状态。
        try:
            approval_report = await ctx.approvals.recover()
            changed = [
                key
                for key in ("waiting", "taken_over", "expired", "approved", "interrupted", "legacy_interrupted")
                if approval_report.get(key)
            ]
            if changed:
                logging.getLogger(__name__).info(
                    "approvals recovered: %s",
                    {key: len(approval_report.get(key) or []) for key in changed},
                )
        except Exception:  # noqa: BLE001 - 恢复失败不该让应用起不来
            logging.getLogger(__name__).warning("approval recovery failed", exc_info=True)
        # 2) 互动执行重启恢复：释放上一进程的 claiming/active，重新受理 pending 自动重试。
        #    与审批恢复互不阻塞：任一条失败只记日志，不影响另一条与应用启动。
        try:
            from agent.interactive import startup_recovery

            turns = getattr(ctx, "turns", None)
            submit = getattr(turns, "submit", None) if turns is not None else None
            if callable(submit):
                recovered = startup_recovery.recover_startup(
                    ctx.conn, lambda message, topic: submit(message, topic)
                )
                if recovered.get("released") or recovered.get("started"):
                    logging.getLogger(__name__).info(
                        "interactive startup recovery: %s", recovered
                    )
        except Exception:  # noqa: BLE001 - 恢复失败不能让应用起不来
            logging.getLogger(__name__).warning(
                "interactive startup recovery failed", exc_info=True
            )
        # 2b) 统一提问（契约 §3）：接管其它实例遗留的 waiting 组（门禁与读取继续有效），
        #     把进程退出时卡在 starting 的续作改成 failed/interrupted（答案保留、可重试）。
        #     必须在应用可服务之前完成：门禁读的就是这些行，晚一步就可能放行一条新消息。
        try:
            from agent.questions import service as _questions_service

            report = _questions_service.recover(ctx.conn, instance_id=instance_id)
            if report.get("takenOver") or report.get("interrupted"):
                logging.getLogger(__name__).info(
                    "统一提问启动恢复：%s",
                    {
                        "takenOver": report.get("takenOver"),
                        "interrupted": report.get("interrupted"),
                    },
                )
        except Exception:  # noqa: BLE001 - 恢复失败不该让应用起不来
            logging.getLogger(__name__).warning(
                "统一提问启动恢复失败", exc_info=True
            )
        # 3) R9：清理上次进程留下的解析临时文件（有生命周期，不是永久副本）。
        try:
            removed = ctx.tempfiles.sweep()
            if removed:
                logging.getLogger(__name__).info("removed %s stale temp files", removed)
        except Exception:  # noqa: BLE001 - 清理失败不影响启动
            logging.getLogger(__name__).warning("temp file sweep failed", exc_info=True)
        # 实例心跳（契约 C1）：别的实例靠「心跳新鲜」确认本实例还活着，
        # 所以它必须**持续**刷新，而不是只在启动时写一次。崩溃时它自然停止，
        # TTL 到期 + pid 不存在 → 下一个实例才会恢复本实例的记录。
        # R9 §9：旧附件数据迁移 —— 启动后台执行一次（有未迁移旧记录才跑；幂等、断点续跑）。
        # 与附件服务共用同一个 sqlite 连接，所以迁移在本事件循环线程里执行（不在工作线程碰 DB）。
        async def _run_attachment_migration_once() -> None:
            try:
                from agent.storage import attachment_migration

                result = attachment_migration.run_if_pending(
                    ctx.conn, ctx.settings.data_dir
                )
                if result.get("ran"):
                    logging.getLogger(__name__).info(
                        "attachment migration: %s", result.get("report")
                    )
            except Exception:  # noqa: BLE001 - 迁移失败不能让应用起不来
                logging.getLogger(__name__).warning(
                    "attachment migration failed", exc_info=True
                )

        # 在 yield（应用可服务）之前完成：迁移与请求并发会改变「历史行/新行」的归类，
        # 造成同一行在请求处理中途被迁移改写。迁移本身幂等、行数有限，启动期执行一次。
        await _run_attachment_migration_once()
        hb_log = logging.getLogger(__name__)
        heartbeat_stop = asyncio.Event()

        async def _instance_heartbeat() -> None:
            # 心跳也是周期轮询：关停一开始（退出路由 / lifespan / 进程信号）就停，
            # 不能等到 30s 的间隔走完，更不能在干净退出标记写入后还去写库。
            shutdown_wait = asyncio.ensure_future(shutdown.wait_for_shutdown())
            heartbeat_wait = asyncio.ensure_future(heartbeat_stop.wait())
            try:
                while True:
                    if (
                        shutdown_wait.done()
                        or shutdown.is_shutting_down()
                        or heartbeat_stop.is_set()
                    ):
                        return
                    await asyncio.wait(
                        {shutdown_wait, heartbeat_wait},
                        timeout=HEARTBEAT_INTERVAL_SECONDS,
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                    if (
                        shutdown_wait.done()
                        or shutdown.is_shutting_down()
                        or heartbeat_stop.is_set()
                    ):
                        return
                    try:
                        ctx.instances.heartbeat()
                    except Exception:  # noqa: BLE001 - 心跳失败不能杀死后台任务
                        hb_log.warning("instance heartbeat failed", exc_info=True)
            finally:
                for waiter in (shutdown_wait, heartbeat_wait):
                    if not waiter.done():
                        waiter.cancel()
                await asyncio.gather(shutdown_wait, heartbeat_wait, return_exceptions=True)

        heartbeat_task = asyncio.create_task(_instance_heartbeat())
        report = None
        try:
            yield
        finally:
            # 关停信号先发（幂等）：还在跑的 SSE 长连接据此主动结束，不拖住 uvicorn。
            shutdown.signal_shutdown()
            heartbeat_stop.set()
            heartbeat_task.cancel()
            try:
                await heartbeat_task
            except asyncio.CancelledError:
                pass
            except Exception:  # noqa: BLE001
                hb_log.warning("instance heartbeat task ended with an error", exc_info=True)
            try:
                # 退出路由可能已经触发过收尾：这里等的是同一个任务（幂等、不重复收尾）。
                report = await shutdown.aclose_for_lifespan(ctx)
            except Exception:  # noqa: BLE001 - 关闭失败不能阻止退出
                logging.getLogger(__name__).warning("app context close failed", exc_info=True)
            # Phase 4A1 R3：内容摘要专用有界执行器随应用关闭收口（已排队任务撤出，
            # 已在线程里跑的纯文件摘要等其自然结束，绝不在 worker 持 DB/服务对象）。
            try:
                await attachments.close_digest_executor()
                await attachments_module.close_digest_executor()
            except Exception:  # noqa: BLE001 - 关闭失败不能阻止退出
                logging.getLogger(__name__).warning("attachment digest executor close failed", exc_info=True)
            from agent.services.lifecycle import (
                PHASE_DB_CLOSED,
                PHASE_DB_KEPT,
                close_decision,
                log_close_report,
            )

            _log = logging.getLogger(__name__)
            if report is None:
                # 关闭本身失败了：无法确认后台是否已结束 → 不关数据库（宁可留连接，
                # 也不要在残留协程还在写的时候把连接关掉）。
                _log.error(
                    "关闭过程未确认后台是否已结束：不关数据库（SQLite WAL 崩溃安全；"
                    "下次启动按归属恢复）"
                )
            elif close_db_on_shutdown and close_decision(report).close_database:
                try:
                    from agent.storage.db import close as close_conn

                    close_conn(conn)
                    report = report.with_phase(PHASE_DB_CLOSED)
                except Exception:  # noqa: BLE001
                    _log.warning("closing db failed", exc_info=True)
            else:
                report = report.with_phase(PHASE_DB_KEPT)
                if close_db_on_shutdown:
                    _log.error(
                        "关闭未确认完成：不关数据库（SQLite WAL 崩溃安全；下次启动按归属恢复）：%s",
                        list(report.unfinished),
                    )
            if report is not None:
                log_close_report(report)

    app = FastAPI(title="QIO", version="0.3.9", lifespan=lifespan)
    # R9 §11：桌面壳真正退出前的唯一收尾入口（POST /api/lifecycle/shutdown）。
    # 入口（agent/main.py）通过 app.state.shutdown_coordinator 注入「如何让 uvicorn 退出」。
    app.include_router(build_lifecycle_router(ctx, shutdown))
    app.state.shutdown_coordinator = shutdown
    from agent.knowledge.lifecycle import VersionConflict

    @app.exception_handler(VersionConflict)
    async def _knowledge_version_conflict(request: Request, exc: VersionConflict):  # noqa: ANN202
        """R02/R03：版本链冲突是 409，不是 400，更不是「悄悄再建一个当前版本」。

        `exc.to_dict()` 已经是约定的响应体形状（带 current_id / current_version），
        调用方拿去核对「当前版本到底是谁」。
        """
        return JSONResponse(status_code=409, content=exc.to_dict())

    # A02/A04：实体冲突候选的查看 / 采纳 / 丢弃。
    # **必须在 `GET /api/entities/{entity_id}` 之前注册**：starlette 取第一个匹配，
    # 否则 `/api/entities/candidates` 会被当成 `entity_id="candidates"` 吃掉。
    from agent.api.entity_pending_routes import build_router as build_entity_pending_router

    app.include_router(build_entity_pending_router(ctx))

    auth = SessionAuth.from_settings(settings)
    # 实例身份由 AppContext 生成并登记（契约 C1：台账归属要用同一个 id）。
    # 事件要能自证「来自哪个后端实例」：进程重启后 revision 从 0 重新计数，
    # 前端据此知道旧基准作废、要完整 resync（见 /api/runtime/state）。
    instance_id = ctx.instance_id
    ctx.turns.instance_id = instance_id
    # 附件服务：登记 / 副本 / 引用 / 可用性检查的唯一入口（见 services/attachments.py）。
    # 注册放在 create_app（而不是 AppContext.__init__）：附件相关的文件都归本模块所有，
    # 不改 A 名下的 services/app.py。
    from agent.trace.redact import redact_text
    from agent.services.attachments import AttachmentService
    import agent.services.attachments as attachments_module

    attachments = AttachmentService(conn, settings.data_dir)
    ctx.attachments = attachments
    ctx.services.register("attachments", attachments)
    # 2026-12-12：材料副本从用户工作区搬回应用数据目录（<data_dir>/materials/）。
    # 旧库升级时在这里搬家一次；已是新布局时是空操作。搬不动不拖垮启动。
    try:
        migrated = attachments.migrate_legacy_materials()
        if migrated.get("moved") or migrated.get("deduped") or migrated.get("failed"):
            logging.getLogger(__name__).info(
                "attachment materials migrated: %s", migrated
            )
    except Exception:  # noqa: BLE001 - 副本仍在旧位置可读，不能因为搬家失败打不开应用
        logging.getLogger(__name__).warning(
            "attachment materials migration failed", exc_info=True
        )
    # 命令的本轮临时目录（services/turn_scratch.py）：启动时清掉崩溃/强退留下的旧目录。
    try:
        from agent.services import turn_scratch as _turn_scratch

        _turn_scratch.cleanup_orphans()
    except Exception:  # noqa: BLE001 - 清理失败不影响启动
        logging.getLogger(__name__).warning("turn scratch cleanup failed", exc_info=True)
    # R9-F：文件来源 store 同时按名字注册给工具注入（fs_tools 的 inject=["origins"]）；
    # 未注册时工具会退回进程默认 store，但显式注册让接线可测、可诊断。
    origins_store = getattr(attachments, "file_origins", None)
    if origins_store is not None:
        ctx.services.register("origins", origins_store)
    from agent.tools.attachment_tools import ReadAttachmentTool

    ctx.registry.register(
        ReadAttachmentTool(
            attachments,
            # 工具执行时处于 single-flight 的 active turn：这就是本轮的真实 turn_id
            active_turn_id=lambda: (ctx.turns.active.turn_id if ctx.turns.active else None),
        )
    )
    app.add_middleware(
        CORSMiddleware,
        # 只信任 QIO 自己的 WebView origin；开发模式额外允许本机 dev server。
        # Phase 4A1：只**暴露**响应头 X-QIO-Content-Version 给受信任 origin 的前端读取
        # （JS 读自定义响应头必须先在这里 expose；不放宽任何请求头 / 方法 / 来源）。
        expose_headers=["X-QIO-Content-Version"],
        allow_origins=list(settings.allowed_origins),
        allow_origin_regex=DEV_ORIGIN_REGEX if settings.dev_insecure else None,
        allow_credentials=False,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        # 自定义请求头**必须逐个列在这里**：它们出现在正式请求头里 → 浏览器会为该组合发预检，
        # 漏在 allow_headers 外会被直接 400 Disallowed CORS headers，请求根本到不了后端。
        # 踩过两次，都是「后端手工测是好的、界面一直失败」（CORS 是浏览器侧强制的，
        # curl/httpx 不做预检）：
        #   * X-QIO-Prepare-Id —— 带附件发送（契约：中止要靠它定位一次准备）；
        #   * X-QIO-Name / X-QIO-Topic-Id —— 互动模式「添加图片 / 添加文件」上传
        #     （POST /api/attachments/upload，octet-stream 本身也要预检）。
        # 守护在 tests/test_attachment_upload_cors_preflight.py：第二个用例会把**前端源码里
        # 出现的每个 X-QIO-* 头**都拿来预检一遍，再加头却忘了改这里会直接红。
        allow_headers=[
            "Authorization",
            "Content-Type",
            "X-QIO-Session",
            "X-QIO-Prepare-Id",
            "X-QIO-Name",
            "X-QIO-Topic-Id",
            # R9：浏览器/剪贴板上传要标明材料来源（browser_upload / clipboard_image）
            # 与用户说明。漏了它们，浏览器上传会先发预检并被 400 拒掉 —— 界面表现为
            # 「一直失败」，后端看不到任何请求。守护测试会把前端源码里出现的每个
            # X-QIO-* 头都预检一遍。
            "X-QIO-Source-Kind",
            "X-QIO-User-Note",
        ],
    )
    from agent.tools.approval import ApprovalService

    approvals = ctx.approvals

    @app.middleware("http")
    async def session_guard(request: Request, call_next):
        """本机 API 的应用级身份认证（在 CORS 之前拦截）。"""
        path = request.url.path
        if not path.startswith("/api/"):
            return await call_next(request)
        headers = {k.lower(): v for k, v in request.headers.items()}
        # ticket 只对 SSE 入口有效，且是一次性的
        ticket = request.query_params.get("ticket") if path == "/api/events" else None
        allowed, reason = auth.check_request(
            path=path, method=request.method, headers=headers, ticket=ticket
        )
        if not allowed:
            status = 403 if reason in ("origin_rejected", "host_not_loopback") else 401
            return JSONResponse({"detail": "unauthorized", "reason": reason}, status_code=status)
        # R9 契约 §11：退出开始后**不再受理新工作**（503）。只读请求仍短暂放行：
        # 前端要能读到最后的事实；唯一允许的写是退出接口本身（重复调用必须幂等）。
        if (
            shutdown.is_shutting_down()
            and request.method not in ("GET", "HEAD", "OPTIONS")
            and path != "/api/lifecycle/shutdown"
        ):
            return JSONResponse(
                {
                    "detail": "QIO 正在退出，不再受理新的工作",
                    "code": "shutting_down",
                },
                status_code=503,
            )
        return await call_next(request)

    @app.get("/api/health")
    async def health() -> dict:
        return {"status": "ok", "db": conn.execute("SELECT 1").fetchone()[0] == 1}

    @app.get("/api/instance")
    async def instance_info() -> dict:
        """backend 身份确认：前端/壳用它验证连上的是本实例，而不是别的进程。

        顺带带上数据库身份自检结果（`db`）：数据目录被外部软件"影子替换"时，
        界面要能立刻告诉用户"你看到的不是原来那个数据库"，而不是让记录凭空消失。
        """
        return {
            "instance_id": instance_id,
            "pid": os.getpid(),
            "auth_required": auth.enabled,
            "version": app.version,
            "db": _db_integrity_payload(),
        }

    def _db_integrity_payload() -> dict:
        path = connection_db_path(ctx.conn) or str(settings.db_path)
        if not check_enabled():
            return disabled_report(path).as_payload()
        return check_integrity(ctx.conn, path).as_payload()

    @app.post("/api/db-integrity/accept")
    async def accept_db_integrity() -> dict:
        """用户确认"以当前数据库为准"：重新记基线，告警随之消失。"""
        path = connection_db_path(ctx.conn) or str(settings.db_path)
        report = accept_current(ctx.conn, path)
        return {"ok": True, "db": report.as_payload()}

    @app.post("/api/events/ticket")
    async def create_events_ticket() -> dict:
        """EventSource 无法带 header：换一张一次性、短生命周期、scope=events 的票。"""
        if not auth.enabled:
            return {"ticket": "", "expires_in": 0, "auth_required": False}
        return {
            "ticket": auth.issue_ticket(TICKET_SCOPE_EVENTS),
            "expires_in": auth.ticket_ttl,
            "auth_required": True,
        }

    @app.get("/api/events")
    async def events(request: Request) -> StreamingResponse:
        header_cursor = request.headers.get("last-event-id")
        cursor = header_cursor or request.query_params.get("last_event_id") or None
        # Phase 3C（契约 §4）：只有显式 `assistant_stream=v2` 才启用逐连接增量编码；
        # 缺省 / 任何其它值都保持旧载荷（老客户端与普通订阅者逐字节不变）。
        raw_stream = request.query_params.get("assistant_stream")
        assistant_stream = raw_stream if raw_stream == "v2" else None
        return StreamingResponse(
            _stream_events_until_shutdown(bus, shutdown, cursor, assistant_stream),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )

    # -- credentials -------------------------------------------------------

    @app.get("/api/credentials")
    async def list_credentials() -> dict:
        creds = ctx.credentials.list_credentials()
        for c in creds:
            c["key_id"] = c.pop("id")
        default = ctx.credentials.effective_default()
        return {
            "credentials": creds,
            # 「当前默认使用」由后端算：显式默认项优先，没有就按既有排序回落。
            # 界面据此显示「当前默认」标记，而不是自己猜一个。
            "default_key_id": default["id"] if default else None,
        }

    @app.get("/api/credentials/providers")
    async def list_providers() -> dict:
        """厂商预设：界面的唯一来源（名称 / 协议 / 地址 / 建议模型 / 类别）。

        这**不识别 Key**：识别属于本地前缀提示（返回 key_hint 字段），
        任何验证都只在用户选定地址上进行。
        """
        providers = [preset.to_dict() for preset in list_presets()]
        providers.append(CUSTOM_PRESET.to_dict())
        return {"providers": providers, "model_note": MODEL_SUGGESTION_NOTE}

    def _credential_payload(meta: dict) -> dict:
        payload = dict(meta)
        payload["key_id"] = payload.pop("id")
        preset = preset_for_endpoint(payload.get("endpoint"))
        payload["provider_id"] = preset.id if preset else None
        payload["provider_name"] = preset.name if preset else None
        return payload

    def _verify_failure_message(result) -> str:
        return result.message

    async def _run_verification(key_id: str) -> dict:
        """对一条**已存在**的凭据做一次真实调用验证，并按结果更新状态。

        - 通过 → verify_state=verified，并在没有可用默认项时把它设为默认；
        - 明确被拒（Key 无效 / 没有该模型权限 / 额度不足）→ verify_state=failed；
        - 只是网络/超时/限流这类临时故障 → **保持原状态**（不能因为一次断网
          就把一把本来可用的钥匙判死），但如实把这次失败告诉用户。

        F09：验证是带 await 的真实调用，期间用户可能已经改了密钥 / 地址 / 模型 /
        协议。所以开始前先冻结输入指纹（密钥版本 + endpoint + default_model + kind），
        落库时交给 store 做**条件写入**；指纹对不上就只记「历史结果」，不改动当前
        可用性、默认项或自动候选。响应与事件都要说清这次结论属于哪一份配置。
        """
        from agent.services.verify import TRANSIENT_REASONS, verify_model

        secret = ctx.credentials.get_secret(key_id)
        meta = ctx.credentials.get_metadata(key_id)
        if secret is None or meta is None:
            return {
                "ok": False,
                "state": "failed",
                "reason_code": "credential_unavailable",
                "message": "这条凭据当前不可用（已停用或密钥不在本机）",
                "detail": "",
                "mode": None,
                "state_kept": False,
                "result_state": "current",
                "applies_to_current_config": False,
            }
        # 冻结这次验证覆盖的输入事实（旧配置的迟到结果靠它被挡下）
        snapshot = ctx.credentials.verification_snapshot(key_id)
        result = await verify_model(
            secret=secret,
            endpoint=meta.get("endpoint"),
            model=meta.get("default_model"),
            kind=meta.get("kind"),
        )
        payload = result.to_dict()
        recorded = ctx.credentials.set_verified(
            key_id,
            result.ok,
            result.reason_code,
            input_fingerprint=snapshot["input_fingerprint"],
            transient=result.reason_code in TRANSIENT_REASONS,
        )
        outcome = recorded.get("verify_result") or {}
        applied = bool(outcome.get("applied"))
        payload["result_state"] = str(outcome.get("result_state") or "current")
        payload["applies_to_current_config"] = applied
        payload["state_kept"] = bool(outcome.get("state_kept"))
        payload["state"] = str(outcome.get("state") or payload.get("state"))
        if outcome.get("state_kept"):
            payload["message"] = f"{_verify_failure_message(result)}（这条凭据的状态保持不变）"
        elif not applied:
            # 这次结论属于改动前的配置：说成历史结果，状态用当前事实。
            payload["ok"] = False
            payload["message"] = (
                f"{result.message}（这是改动前配置的历史结果，当前配置的状态没有改变）"
            )
        if result.ok and applied:
            ctx.credentials.promote_default()
        updated = ctx.credentials.get_metadata(key_id)
        if updated is not None:
            payload["credential"] = _credential_payload(updated)
        await bus.publish(
            make_event(
                EventType.CREDENTIAL_STATUS,
                {
                    "key_id": key_id,
                    "status": payload["state"],
                    "verified": result.ok and applied,
                    "result_state": payload["result_state"],
                    "applies_to_current_config": applied,
                },
            )
        )
        return payload

    @app.post("/api/credentials")
    async def create_credential(body: dict) -> dict:
        """保存 = 校验 + 安全写入 + 一次自动可用性验证。

        「保存成功」与「验证通过」是两件事：写入失败什么都不留（报错），
        写入成功但验证没过则如实返回「已保存，尚未通过验证」。
        """
        secret = str(body.get("secret") or "").strip()
        if not secret:
            raise HTTPException(status_code=400, detail="请填写 API Key")

        # 用途：新建时**缺省** = 主对话；用户显式提交空用途时是他自己的选择，
        # 这里返回看得懂的错误，不静默覆盖成主对话。
        if "tags" not in body:
            tags = ["main-loop"]
        else:
            raw_tags = body.get("tags")
            tags = (
                [str(t).strip() for t in raw_tags if str(t).strip()]
                if isinstance(raw_tags, list)
                else []
            )
            if not tags:
                raise HTTPException(
                    status_code=400,
                    detail="请至少选择一种用途（例如「主对话」）；只有这样配置才能被任务选中",
                )

        preset = find_preset(str(body.get("provider") or "").strip()) or preset_for_endpoint(
            body.get("endpoint")
        )
        endpoint = body.get("endpoint")
        if endpoint is None:
            endpoint = preset.base_url if preset else None
        endpoint = str(endpoint or "").strip() or None
        if not endpoint:
            raise HTTPException(status_code=400, detail="请填写服务地址")
        kind = str(body.get("kind") or (preset.kind if preset else "")).strip() or None
        model = body.get("default_model")
        if model is None:
            model = preset.suggested_model if preset else ""
        model = str(model or "").strip()
        if not model:
            # 没有可靠默认模型的服务（聚合/自定义）：明确要求用户补一个，
            # 不替他从模型列表里挑第一条，也不回退到别家的模型。
            raise HTTPException(status_code=400, detail="请选择或填写模型名称")
        note = str(body.get("note") or "").strip() or (preset.name if preset else None)

        def _budget(value):
            if value is None or value == "":
                return None
            try:
                return float(value)
            except (TypeError, ValueError) as exc:
                raise HTTPException(status_code=400, detail="用量上限要填数字（token）") from exc

        # 内部标识不要求用户输入。带 client_request_id 时由它推导：
        # 「点了保存但结果没回来，用户又点了一次」不会留下两条凭据。
        request_id = str(body.get("client_request_id") or "").strip()
        key_id = str(body.get("key_id") or "").strip()
        if not key_id:
            key_id = (
                f"key_{uuid.uuid5(uuid.NAMESPACE_URL, request_id).hex[:12]}"
                if request_id
                else f"key_{uuid.uuid4().hex[:12]}"
            )
        existing = ctx.credentials.get_metadata(key_id)
        if existing is not None:
            # F13：同一个 client_request_id 必须是「同一次提交」的重试。
            # 内容变了还复用旧标识会静默把新内容丢掉（看起来保存成功、实际还是旧连接），
            # 所以这里比较内容指纹：一致才返回原记录，不一致明确 409 让调用方换标识。
            def _budget_key(value):
                return None if value is None else round(float(value), 6)

            same_content = (
                ctx.credentials.get_secret(key_id) == secret
                and str(existing.get("endpoint") or "").strip()
                == str(endpoint or "").strip()
                and str(existing.get("kind") or "").strip() == str(kind or "").strip()
                and str(existing.get("default_model") or "").strip() == model
                and sorted(str(tag) for tag in (existing.get("tags") or []))
                == sorted(str(tag) for tag in tags)
                and str(existing.get("note") or "").strip() == str(note or "").strip()
                and _budget_key(existing.get("budget")) == _budget_key(_budget(body.get("budget")))
            )
            if not same_content:
                return JSONResponse(
                    status_code=409,
                    content={
                        "ok": False,
                        "code": "client_request_id_conflict",
                        "detail": "这次提交的内容和之前用同一请求标识提交的内容不同；请重新打开表单再保存",
                    },
                )
            return {
                "ok": True,
                "saved": True,
                "idempotent": True,
                "key_id": key_id,
                "version": existing["version"],
                "credential": _credential_payload(existing),
                "verify": {
                    "ok": existing.get("verify_state") == "verified",
                    "state": existing.get("verify_state"),
                    "reason_code": None,
                    "message": "这次保存之前已经写入过了，没有重复创建",
                    "detail": "",
                    "mode": None,
                    "state_kept": True,
                },
            }
        try:
            version = ctx.credentials.create(
                key_id=key_id,
                secret=secret,
                tags=tags,
                endpoint=endpoint,
                default_model=model,
                budget=_budget(body.get("budget")),
                note=note,
                kind=kind,
            )
        except (ValueError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:  # noqa: BLE001 - 安全存储不可用等系统级失败
            raise HTTPException(
                status_code=500,
                detail="保存失败：系统的安全凭据库在写入时出错，密钥没有保存",
            ) from exc
        await bus.publish(
            make_event(
                EventType.CREDENTIAL_STATUS,
                {"key_id": key_id, "status": "active", "version": version},
            )
        )
        verify = await _run_verification(key_id)
        meta = ctx.credentials.get_metadata(key_id) or {}
        return {
            "ok": True,
            "saved": True,
            "idempotent": False,
            "key_id": key_id,
            "version": version,
            "credential": _credential_payload(meta),
            "verify": verify,
        }

    @app.post("/api/credentials/verify-draft")
    async def verify_draft(body: dict) -> dict:
        """保存前验证一份草稿（换钥、自定义服务用）。

        只请求 body 里给的 endpoint，绝不把 Key 发给别家。密钥不落库、不记日志。
        """
        from agent.services.verify import verify_model

        secret = str(body.get("secret") or "").strip()
        if not secret:
            raise HTTPException(status_code=400, detail="请填写 API Key")
        result = await verify_model(
            secret=secret,
            endpoint=str(body.get("endpoint") or "").strip() or None,
            model=str(body.get("default_model") or "").strip() or None,
            kind=str(body.get("kind") or "").strip() or None,
        )
        return {"ok": result.ok, "verify": result.to_dict()}

    @app.get("/api/credentials/models")
    async def list_credential_models(
        endpoint: str, secret: str | None = None, kind: str | None = None, key_id: str | None = None
    ) -> dict:
        """模型候选列表（只是便利，不是验证）。

        `key_id` 用于已保存的凭据（不把密钥交给前端）；`secret` 用于还没落库的草稿。
        已保存的 Key 只回答**它自己那个地址**：地址变了就等于换了发送目标，
        在用户重新填 Key 并确认之前不能把它发出去。
        """
        from agent.services.verify import list_models

        token = secret
        if token is None and key_id:
            meta = ctx.credentials.get_metadata(key_id) or {}
            if not _same_endpoint(meta.get("endpoint"), endpoint):
                return {
                    "models": [],
                    "note": "服务地址和这条凭据保存时不一致，不会用已保存的 Key 去取模型列表；"
                    "填好新的 Key 并保存后即可取回",
                }
            token = ctx.credentials.get_secret(key_id)
        if not token:
            return {"models": [], "note": "没有可用的密钥，无法获取模型列表；可以手动填写模型名称"}
        models = await list_models(secret=token, endpoint=endpoint, kind=kind)
        return {"models": models}

    @app.post("/api/credentials/{key_id}/verify")
    async def verify_credential(key_id: str) -> dict:
        """重试验证：操作的是同一条记录，不会重复创建凭据。"""
        if ctx.credentials.get_metadata(key_id) is None:
            raise HTTPException(status_code=404, detail="credential not found")
        result = await _run_verification(key_id)
        return {"ok": True, "key_id": key_id, "verify": result}

    @app.post("/api/credentials/{key_id}/default")
    async def set_default_credential(key_id: str) -> dict:
        """把某条主对话凭据设为默认。

        只改「用哪一条」，不是授权：停用、撤销、预算用尽、没有 main-loop 用途、
        还没通过验证的凭据都不能被设为默认。
        """
        meta = ctx.credentials.get_metadata(key_id)
        if meta is None:
            raise HTTPException(status_code=404, detail="credential not found")
        if "main-loop" not in (meta.get("tags") or []):
            raise HTTPException(status_code=400, detail="这条凭据没有「主对话」用途，不能设为默认")
        if meta.get("status") != "active" or not meta.get("enabled", True):
            raise HTTPException(status_code=400, detail="请先启用这条凭据，再设为默认")
        if (meta.get("verify_state") or "unverified") not in USABLE_VERIFY_STATES:
            raise HTTPException(status_code=400, detail="请先完成验证，再把这条凭据设为默认")
        budget_left = ctx.credentials.budget_left(key_id)
        if budget_left is not None and budget_left <= 0:
            raise HTTPException(status_code=400, detail="这条凭据的用量上限已经用完，不能设为默认")
        updated = ctx.credentials.set_default(key_id)
        await bus.publish(
            make_event(EventType.CREDENTIAL_STATUS, {"key_id": key_id, "status": "default"})
        )
        return {"ok": True, "credential": _credential_payload(updated)}

    @app.post("/api/credentials/{key_id}/test")
    async def test_credential(key_id: str) -> dict:
        """（保留的旧入口）测试连接 = 重试验证，走与正式对话一致的协议。"""
        if ctx.credentials.get_metadata(key_id) is None:
            raise HTTPException(status_code=404, detail="credential not found")
        result = await _run_verification(key_id)
        return {
            "key_id": key_id,
            "verify": result,
            "probe": {"mode": result.get("mode") or "", "detail": result.get("detail") or ""},
        }

    @app.post("/api/credentials/{key_id}/revoke")
    async def revoke_credential(key_id: str) -> dict:
        try:
            ctx.credentials.revoke(key_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        await bus.publish(
            make_event(EventType.CREDENTIAL_STATUS, {"key_id": key_id, "status": "revoked"})
        )
        return {"ok": True, "key_id": key_id}

    @app.patch("/api/credentials/{key_id}")
    async def update_credential_meta(key_id: str, body: dict) -> dict:
        """一次请求 = 一次完整的凭据重配置。

        endpoint 属于凭据的安全身份：改 endpoint 就等于换了服务提供方，
        必须重新输入 secret 并显式确认（规则在 store 里强制，服务端说了算）。

        这里刻意**只调用一次** `reconfigure`，而不是「先 update_secret 再 update_metadata」：
        后者在两步之间失败会留下「secret 已换、endpoint 还是旧的」这种混合状态。
        """
        kwargs: dict = {}
        if "tags" in body:
            kwargs["tags"] = body["tags"]
        if "default_model" in body:
            kwargs["default_model"] = body["default_model"]
        if "budget" in body:
            kwargs["budget"] = body["budget"]
        if "note" in body:
            kwargs["note"] = body["note"]
        if "endpoint" in body:
            kwargs["endpoint"] = body.get("endpoint")
        if "kind" in body:
            kwargs["kind"] = body.get("kind")
        secret = str(body.get("secret") or "").strip() or None
        try:
            meta = ctx.credentials.reconfigure(
                key_id,
                **kwargs,
                secret=secret,
                confirm_reconfigure=bool(body.get("confirm_reconfigure")),
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        # 影响「还能不能通」的字段变了（钥匙 / 地址 / 协议 / 模型），就重新验证一次：
        # 验证结果必须跟着配置走，不能沿用旧模型、旧地址的结论。
        verify = None
        if secret is not None or {"endpoint", "kind", "default_model"} & set(body):
            verify = await _run_verification(key_id)
            meta = ctx.credentials.get_metadata(key_id) or meta
        await bus.publish(
            make_event(
                EventType.CREDENTIAL_STATUS,
                {
                    "key_id": key_id,
                    "status": "active",
                    "version": meta.get("version"),
                },
            )
        )
        return {"ok": True, "credential": _credential_payload(meta), "verify": verify}

    @app.post("/api/credentials/{key_id}/enable")
    async def enable_credential(key_id: str) -> dict:
        try:
            meta = ctx.credentials.set_enabled(key_id, True)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        await bus.publish(
            make_event(EventType.CREDENTIAL_STATUS, {"key_id": key_id, "status": "active"})
        )
        return {"ok": True, "credential": _credential_payload(meta)}

    @app.post("/api/credentials/{key_id}/disable")
    async def disable_credential(key_id: str) -> dict:
        try:
            meta = ctx.credentials.set_enabled(key_id, False)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        await bus.publish(
            make_event(EventType.CREDENTIAL_STATUS, {"key_id": key_id, "status": "paused"})
        )
        return {"ok": True, "credential": _credential_payload(meta)}

    @app.get("/api/credentials/{key_id}/audit")
    async def credential_audit(key_id: str) -> dict:
        logs = ctx.credentials.audit_log(key_id)
        return {"ok": True, "audit": logs}

    @app.delete("/api/credentials/{key_id}")
    async def delete_credential(key_id: str) -> dict:
        # 仍被已保存用途引用的连接不能直接删：删掉它会让那些用途指向不存在的模型，
        # 而对用户来说「上次还能用的模型突然没了」比「删除被拦住」更糟。前端也会先
        # 自检（含未保存草稿里的引用），这里是服务端兜底。
        from agent.credentials.models import ModelCatalogStore

        try:
            refs = ModelCatalogStore(ctx.conn, ctx.credentials).references_to_credential(key_id)
        except Exception:  # noqa: BLE001 - 老库还没有用途表：退回基线行为（允许删除）
            refs = []
        if refs:
            labels = "、".join(str(item.get("label") or "") for item in refs)
            raise HTTPException(
                status_code=409,
                detail=f"这条连接还被这些用途引用：{labels}；请先改成别的模型再删除",
            )
        try:
            ctx.credentials.delete(key_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        await bus.publish(
            make_event(EventType.CREDENTIAL_STATUS, {"key_id": key_id, "status": "deleted"})
        )
        return {"ok": True, "key_id": key_id}


    # -- settings -----------------------------------------------------------

    @app.get("/api/settings/memory")
    async def get_memory_settings() -> dict:
        from agent.memory.fragment import resolve_max_tokens

        return {
            "fragment_max_turns": resolve_max_turns(ctx.settings_store),
            # 阶段 4：长度是兜底手段（到点分块，但不表示任务完成），
            # 设置页要能看见并调整它，界面文案见前端。
            "fragment_max_tokens": resolve_max_tokens(ctx.settings_store),
        }

    @app.put("/api/settings/memory")
    async def update_memory_settings(body: dict) -> dict:
        return _apply_settings_patch(ctx, "memory", body)

    # -- UI 偏好：打字机输出速度（三档：25 / 50 / 75 字符每秒）
    #    + 关闭主窗口时的行为（R9 契约 §11：每次询问 / 最小化到托盘 / 直接退出） ----

    TYPEWRITER_SPEEDS = (25, 50, 75)
    DEFAULT_TYPEWRITER_CPS = 50
    # 关闭行为：ask = 原生/前端确认框；tray = 隐藏窗口继续运行；quit = 真正退出。
    # 默认 ask 是契约规定：第一次遇到关闭按钮的人必须先被问一次，而不是被静默杀掉或藏起来。
    CLOSE_BEHAVIORS = UI_CLOSE_BEHAVIORS
    DEFAULT_CLOSE_BEHAVIOR = "ask"

    def _close_behavior() -> str:
        raw = ctx.settings_store.get("ui.close_behavior", DEFAULT_CLOSE_BEHAVIOR) or ""
        return raw if raw in CLOSE_BEHAVIORS else DEFAULT_CLOSE_BEHAVIOR

    #: 对话页布局偏好（窗口/栏宽/收起/标签位置）的上限：只存轻量偏好，
    #: 正文、原始输出、密钥一律不进这里；超过上限直接拒绝而不是静默截断。
    CONVERSATION_LAYOUT_MAX_CHARS = 65536

    def _read_conversation_layout() -> dict | None:
        raw = ctx.settings_store.get("ui.conversation_layout", "") or ""
        if not raw:
            return None
        try:
            parsed = json.loads(raw)
        except (TypeError, ValueError):
            # 损坏的偏好不应该让整页打不开：如实返回 None（使用默认布局）。
            logging.getLogger(__name__).warning("conversation_layout 无法解析，已忽略并使用默认布局")
            return None
        return parsed if isinstance(parsed, dict) else None

    @app.get("/api/settings/ui")
    async def get_ui_settings() -> dict:
        # 锁内完成「读 DB + ensure sidecar」：与 PUT 的 close_behavior 更新串行，避免
        # 并发/未来改为 sync def 或线程池时，GET 读到旧 DB 值后在 PUT 写入新 sidecar
        # 之后又把旧值覆盖回去（丢失更新）。只读与修复逻辑都不改变响应形状。
        close_behavior = _read_db_close_behavior_and_ensure_sidecar(
            ctx.settings.data_dir, _close_behavior
        )
        return {
            "typewriter_cps": ctx.settings_store.get_int(
                "ui.typewriter_cps", DEFAULT_TYPEWRITER_CPS
            ),
            # 对话页布局偏好：只读回轻量偏好；读坏了返回 null，由前端回落默认值。
            "conversation_layout": _read_conversation_layout(),
            # 旧客户端没有这个字段时按默认，不报错（契约 §11）。
            "close_behavior": close_behavior,
        }

    @app.put("/api/settings/ui")
    async def update_ui_settings(body: dict) -> dict:
        result: dict = {"ok": True}
        if "typewriter_cps" in body:
            raw = body.get("typewriter_cps")
            try:
                value = int(raw)
            except (TypeError, ValueError):
                raise HTTPException(status_code=400, detail="typewriter_cps must be an integer")
            if value not in TYPEWRITER_SPEEDS:
                raise HTTPException(
                    status_code=400,
                    detail=f"typewriter_cps must be one of {list(TYPEWRITER_SPEEDS)}",
                )
            ctx.settings_store.set("ui.typewriter_cps", str(value))
            result["typewriter_cps"] = value
        if "conversation_layout" in body:
            raw_layout = body.get("conversation_layout")
            if isinstance(raw_layout, str):
                try:
                    layout = json.loads(raw_layout)
                except (TypeError, ValueError):
                    raise HTTPException(
                        status_code=400, detail="conversation_layout must be JSON"
                    )
            elif isinstance(raw_layout, dict):
                layout = raw_layout
            elif raw_layout is None:
                layout = {}
            else:
                raise HTTPException(
                    status_code=400, detail="conversation_layout must be an object"
                )
            if not isinstance(layout, dict):
                raise HTTPException(
                    status_code=400, detail="conversation_layout must be an object"
                )
            for key in ("leftWidth", "rightWidth"):
                numeric = layout.get(key)
                if numeric is not None and (
                    isinstance(numeric, bool)
                    or not isinstance(numeric, (int, float))
                    or numeric < 0
                    or numeric > 10000
                ):
                    raise HTTPException(
                        status_code=400, detail=f"conversation_layout.{key} must be a width"
                    )
            text = json.dumps(layout, ensure_ascii=False)
            if len(text) > CONVERSATION_LAYOUT_MAX_CHARS:
                raise HTTPException(
                    status_code=400,
                    detail=(
                        "conversation_layout 太大了：布局偏好只应保存轻量位置，"
                        "不要放正文或原始输出"
                    ),
                )
            ctx.settings_store.set("ui.conversation_layout", text)
            result["conversation_layout"] = layout
        if "close_behavior" in body:
            behavior = body.get("close_behavior")
            if behavior not in CLOSE_BEHAVIORS:
                raise HTTPException(
                    status_code=400,
                    detail=f"close_behavior must be one of {list(CLOSE_BEHAVIORS)}",
                )
            log = logging.getLogger(__name__)
            # 与 GET 的「读 DB + ensure sidecar」共用同一把锁：DB 写入、sidecar 更新与
            # 失败兜底失效作为一组串行执行，避免并发 PUT/GET（含未来线程池化）互相覆盖。
            with _UI_CLOSE_BEHAVIOR_LOCK:
                ctx.settings_store.set("ui.close_behavior", str(behavior))
                # 跨壳一致性：DB 成功写入后原子更新数据目录侧信道，供壳同步读取即时生效。
                # DB 是权威：写失败不让设置保存失败（响应仍返回新值、状态码不变），但必须
                # 使旧 sidecar 失效并记明确错误，否则壳会继续执行旧行为（问题 2）。
                if not _write_ui_close_behavior(ctx.settings.data_dir, str(behavior)):
                    log.error(
                        "ui.close_behavior 已保存到 DB=%r，但 ui-close-behavior 侧信道更新失败；"
                        "旧缓存已按失效标记/删除/覆盖处理，壳侧将回退后端设置（后端可达）或 ask",
                        behavior,
                    )
                    # 双保险：即使写入函数在早期异常/被替换时没完成失效，更新入口也必须保证
                    # 旧缓存不可信。writer 已失效干净（旧文件不在且标记存在）时不重复覆盖精确标记。
                    # 该兜底仍在同一锁内，避免并发 GET 修复刚写好新 sidecar 后被这里误失效。
                    try:
                        target = _ui_close_behavior_path(ctx.settings.data_dir)
                        marker = _ui_close_behavior_invalidator_path(ctx.settings.data_dir)
                        if target.exists() or not marker.exists():
                            _invalidate_ui_close_behavior_cache(
                                target, reason="write_failed", log=log
                            )
                    except Exception:  # noqa: BLE001 - 缓存失效兜底不能让设置保存失败
                        log.error(
                            "更新入口兜底失效 ui-close-behavior 缓存失败：%s",
                            ctx.settings.data_dir,
                            exc_info=True,
                        )
            result["close_behavior"] = behavior
        if len(result) == 1:
            # 不接受「什么都不改」的 PUT：它会让调用方误以为某一项已经被保存。
            raise HTTPException(
                status_code=400,
                detail=(
                    "没有可更新的设置项"
                    "（typewriter_cps / conversation_layout / close_behavior）"
                ),
            )
        # 返回完整状态而不是「只回传改动的项」：调用方（设置页 / 壳）读同一份形状，
        # 旧字段仍按当前真实值返回，避免把"没改"误读成"被清空"。
        return {
            "ok": True,
            "typewriter_cps": result.get(
                "typewriter_cps",
                ctx.settings_store.get_int("ui.typewriter_cps", DEFAULT_TYPEWRITER_CPS),
            ),
            "conversation_layout": result.get(
                "conversation_layout", _read_conversation_layout()
            ),
            "close_behavior": _close_behavior(),
        }

    # -- 对话深度：迭代上限 / 输出 token 预算 -------------------------------

    LOOP_MAX_ITERATIONS_LIMIT = 1000
    LOOP_DEFAULT_ITERATIONS = 128
    LOOP_DEFAULT_OUTPUT_TOKENS = 51200

    @app.get("/api/settings/loop")
    async def get_loop_settings() -> dict:
        store = ctx.settings_store
        return {
            "max_iterations": store.get_int("loop.max_iterations", LOOP_DEFAULT_ITERATIONS),
            "output_token_budget": store.get_int(
                "loop.output_token_budget", LOOP_DEFAULT_OUTPUT_TOKENS
            ),
        }

    @app.put("/api/settings/loop")
    async def update_loop_settings(body: dict) -> dict:
        return _apply_settings_patch(ctx, "loop", body)

    @app.get("/api/settings/search")
    async def get_search_settings() -> dict:
        store = ctx.settings_store
        bocha_key = store.get("search.bocha_api_key", "") or ""
        return {
            "searxng_url": store.get("search.searxng_url", "") or "",
            "bocha_has_key": bool(bocha_key),
            # 免密钥通道（Exa / Parallel 免费 MCP + DuckDuckGo HTML）默认开启
            "keyless_fallback": store.get_bool("search.keyless_fallback", True),
            "top_k_default": store.get_int("search.top_k_default", 5),
            "max_fetch_chars": store.get_int("search.max_fetch_chars", 15000),
        }

    @app.put("/api/settings/search")
    async def update_search_settings(body: dict) -> dict:
        # 保存即生效由 SettingsService 在**提交成功之后**套用到运行中的 SearchService
        return _apply_settings_patch(ctx, "search", body)

    # -- 权限模式：唯一用户入口 + 旧设置接口兼容（契约 §1） ----------------

    from agent.security.modes import (
        DEFAULT_MODE as _DEFAULT_PERMISSION_MODE,
        is_new_mode_value as _is_new_mode_value,
        is_valid_mode_value as _is_valid_mode_value,
        label_for as _mode_label,
        legacy_value_for as _legacy_mode_value,
        normalize_mode as _normalize_mode,
    )

    def _security_mode_payload() -> dict:
        mode = ctx.authorization.mode()
        return {
            "mode": mode.value,
            "label": _mode_label(mode),
            "legacy_value": _legacy_mode_value(mode),
        }

    @app.get("/api/security/mode")
    async def get_security_mode() -> dict:
        """当前权限模式（顶部/输入区常驻显示用）。"""
        return _security_mode_payload()

    @app.put("/api/security/mode")
    async def update_security_mode(body: dict) -> dict:
        """**只有用户**能切换模式：必须 user_confirmed=true，且只接受新值。

        模型 / 工具 / 子智能体没有任何到达这里的路径；旧值只做读入兼容。
        """
        if body.get("user_confirmed") is not True:
            raise HTTPException(
                status_code=400,
                detail="提高或切换权限模式必须由用户确认（user_confirmed=true）",
            )
        mode_value = str(body.get("mode") or "").strip()
        if not _is_new_mode_value(mode_value):
            raise HTTPException(
                status_code=400,
                detail="invalid mode（只接受 read_only / restricted / unrestricted）",
            )
        try:
            ctx.authorization.set_mode(mode_value, user_initiated=True)
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return _security_mode_payload()

    @app.get("/api/settings/computer")
    async def get_computer_settings() -> dict:
        """旧接口保留兼容：permission_mode 返回 **normalize 后的新值**（契约 §1）。"""
        store = ctx.settings_store
        raw = store.get("computer.permission_mode", _DEFAULT_PERMISSION_MODE.value) or (
            _DEFAULT_PERMISSION_MODE.value
        )
        return {
            "root_dir": store.get("computer.root_dir", "") or "",
            "permission_mode": _normalize_mode(raw).value,
            "mode_label": _mode_label(raw),
        }

    @app.put("/api/settings/computer")
    async def update_computer_settings(body: dict) -> dict:
        from agent.storage.db import transaction

        store = ctx.settings_store
        # M08：同根因。先全量校验、再单事务提交——后面的字段非法时前面的字段
        # 不能已经落库（旧实现先写 root_dir 再校验 permission_mode）。
        writes: list[tuple[str, str]] = []
        if "root_dir" in body:
            writes.append(("computer.root_dir", str(body.get("root_dir") or "")))
        if "permission_mode" in body:
            mode = str(body["permission_mode"])
            # 旧客户端可能还在写旧值：接受，但**映射后落库**（新值）。
            if not _is_valid_mode_value(mode):
                raise HTTPException(status_code=400, detail="invalid permission_mode")
            writes.append(("computer.permission_mode", _normalize_mode(mode).value))
        if writes:
            try:
                with transaction(ctx.conn):
                    for key, value in writes:
                        store.set(key, value)
            except Exception as exc:  # noqa: BLE001 - 统一转成「整套回滚」的可读错误
                raise HTTPException(
                    status_code=500,
                    detail="设置写入失败，本次改动已整体回滚（设置保持原值）",
                ) from exc
        if "root_dir" in body:
            # 提交成功之后才让新根目录就位：否则用户填了一个还不存在的目录，
            # 之后每个相对路径的文件调用都会以「系统找不到指定的路径」结束。
            ctx.computer.ensure_root()
        return await get_computer_settings()

    @app.get("/api/settings/tools")
    async def get_tool_history_settings() -> dict:
        """工具调用历史的设置：是否保存输出全文、输出保留多少天、整条记录保留多少天。

        `record_retention_days = 0` 表示**永久保留整条记录** —— 这是默认值，
        与历史行为一致（以前只按天清输出全文，参数/错误等永久保留）。
        `record_count` 让界面能说清「清空会删掉多少条」，而不是让用户盲删。
        """
        from agent.storage.tool_records import (
            DEFAULT_RECORD_RETENTION_DAYS,
            DEFAULT_RETENTION_DAYS,
            count_records,
        )

        store = ctx.settings_store
        days = store.get_int("tools.output_retention_days", DEFAULT_RETENTION_DAYS)
        record_days = store.get_int(
            "tools.record_retention_days", DEFAULT_RECORD_RETENTION_DAYS
        )
        return {
            "record_outputs": store.get_bool("tools.record_outputs", True),
            "output_retention_days": max(0, days),
            "record_retention_days": max(0, record_days),
            "record_count": count_records(ctx.conn),
        }

    @app.put("/api/settings/tools")
    async def update_tool_history_settings(body: dict) -> dict:
        # 保存即生效：把天数调小要马上清掉过期内容；清理只在整套校验/提交成功后执行
        return _apply_settings_patch(ctx, "tools", body)

    # -- anchor -------------------------------------------------------------

    @app.post("/api/anchor")
    async def set_anchor(body: dict) -> dict:
        """手动导航唯一入口（契约 §5/§14.2）：必须携带 request_id + base_nav_version。"""
        from agent.services.position_state import NavCommandIdentity, PositionTransition

        topic_id = str(body.get("topic_id") or "").strip()
        if not topic_id:
            raise HTTPException(status_code=400, detail="topic_id required")
        request_id = str(body.get("request_id") or "").strip()
        if not request_id:
            return _nav_request_error(ctx, 400, "navigation_request_id_required")
        base_nav_version = body.get("base_nav_version")
        if isinstance(base_nav_version, bool) or not isinstance(base_nav_version, int):
            return _nav_request_error(ctx, 400, "navigation_basis_required")

        topic = ctx.topics.nodes.get_topic(topic_id)
        if topic is None:
            raise HTTPException(status_code=404, detail="topic not found")
        fragment = None
        raw_fragment = body.get("fragment_id")
        if raw_fragment:
            fragment = ctx.fragments.get(str(raw_fragment))
            if fragment is None or fragment.topic_id != topic_id:
                raise HTTPException(
                    status_code=400, detail="fragment not found in topic"
                )

        identity = NavCommandIdentity.request(request_id)
        result_extra = {"origin": "manual"}
        if body.get("continue_from_history"):
            if fragment is None:
                raise HTTPException(
                    status_code=400, detail="fragment_id required to continue"
                )
            if fragment.closed_at is None:
                # 点击当前开放片段 = 普通继续（结束不再适用的旧 registered）。
                transition = PositionTransition(
                    kind="open_fragment",
                    source="manual.open_fragment",
                    identity=identity,
                    initiator="user",
                    target_topic_id=topic_id,
                    target_fragment_id=fragment.id,
                    base_nav_version=base_nav_version,
                    nav_decision=True,
                    result_extra=result_extra,
                )
            else:
                # 点击历史只登记接续，Anchor 落到所选历史片段（§3.3/§14.5）。
                transition = PositionTransition(
                    kind="select_history",
                    source="manual.select_history",
                    identity=identity,
                    initiator="user",
                    target_topic_id=topic_id,
                    target_fragment_id=fragment.id,
                    base_nav_version=base_nav_version,
                    pending="register",
                    pending_topic_id=topic_id,
                    pending_fragment_id=fragment.id,
                    pending_request_id=request_id,
                    nav_decision=True,
                    result_extra=result_extra,
                )
        else:
            if fragment is not None and fragment.closed_at is not None:
                # 显式封存片段必须走 continue/select_history，不在进入话题路径留下半态。
                return _nav_request_error(
                    ctx, 400, "historic_fragment_requires_continuation"
                )
            transition = PositionTransition(
                kind=(
                    "open_fragment" if fragment is not None else "enter_topic"
                ),
                source=(
                    "manual.open_fragment"
                    if fragment is not None
                    else "manual.enter_topic"
                ),
                identity=identity,
                initiator="user",
                target_topic_id=topic_id,
                target_fragment_id=fragment.id if fragment is not None else None,
                base_nav_version=base_nav_version,
                nav_decision=True,
                result_extra=result_extra,
            )
        return await _run_manual_navigation(ctx, transition)

    # -- attachments -------------------------------------------------------

    async def _prepare_attachment_in_background(attachment_id: str, generation: int) -> None:
        """后台准备：**工作线程只做文件 I/O**，数据库动作全部回到事件循环线程。

        为什么必须这么绕（2026-10-06 CI py3.12/windows 真事故）：AttachmentService 与
        整个应用共用同一个 sqlite 连接（storage/db.py 用 check_same_thread=False）。
        以前这里把整个 run_prepare 丢进 asyncio.to_thread，工作线程于是既读又写那个
        共享连接，与事件循环线程并发使用同一个连接对象 —— 结果是
        sqlite3.InterfaceError，以及「刚 POST 成功、紧接着 GET 404」的幻影状态。
        本机（Windows + py3.11）反复全绿只是时序运气。
        """
        att = attachments.get(attachment_id, check=False)
        if att is None:
            return
        # F20：把调度那一刻的代际带下去；这次准备被更新的定位/重试取代时，
        # 复制在分块之间就会停、落库也会因代际过期被丢弃，不会覆盖更新的结果。
        outcome = await asyncio.to_thread(
            attachments.copy_to_disk, att, generation=generation
        )
        attachments.apply_outcome(attachment_id, outcome, generation=generation)

    def _note_background_failure(task: asyncio.Task) -> None:
        """后台任务的异常必须被取走：否则日志里只剩 'Task exception was never retrieved'。"""
        if task.cancelled():
            return
        exc = task.exception()
        if exc is not None:
            logging.getLogger(__name__).warning(
                "附件后台准备失败：%s", redact_text(str(exc)), exc_info=exc
            )

    def _schedule_prepare(attachment_id: str) -> None:
        # F20：调度时取当前代际（prepare/plan_relocate 刚通过 _mark_preparing 递增过），
        # 后台任务与落库都以此为准。
        generation = attachments.prepare_generation(attachment_id)
        task = asyncio.create_task(
            _prepare_attachment_in_background(attachment_id, generation)
        )
        task.add_done_callback(_note_background_failure)

    @app.post("/api/attachments")
    async def create_attachment(body: dict) -> dict:
        """登记一个附件（R9 契约 §6.3）。

        新语义（请求带 source_kind=desktop_path / dropped_path）：桌面端给出**真实路径**，
        这里只登记**源文件引用** —— 不复制、不移动、不改名，stored_path 恒为 NULL；
        读取/预览/获准写回都作用于这个源文件。
        不带 source_kind 的分支只保留给历史数据回放与迁移测试（新入口不再产生副本）。
        """
        source_path = str(body.get("source_path") or "").strip()
        raw_name = body.get("name")
        topic_id = body.get("topic_id")
        if not source_path:
            raise HTTPException(
                status_code=400,
                detail=(
                    "登记附件需要真实 source_path（桌面选择/拖放）；"
                    "只有字节的内容请走 POST /api/attachments/upload"
                ),
            )
        requested_kind = str(body.get("source_kind") or "").strip()
        # 新入口只产生源文件引用：没有显式来源时按桌面路径登记（不再有复制分支）。
        source_kind = (
            requested_kind if requested_kind in USER_PATH_SOURCE_KINDS else "desktop_path"
        )
        try:
            att = attachments.register_source(
                path=source_path,
                source_kind=source_kind,
                origin=str(body.get("origin") or "user_original"),
                topic_id=str(topic_id) if topic_id else None,
                name=str(raw_name) if raw_name else None,
                user_note=str(body.get("user_note") or ""),
            )
        except AttachmentError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"ok": True, "attachment": attachments.payload(att, check=False)}


    def _upload_limit_detail() -> str:
        """上传大小限制是**传输资源限制**（不是旧的「≤100MB 才复制」副本规则）。"""
        from agent.services.attachments import human_size

        limit = attachments.max_upload_bytes
        return (
            f"浏览器上传单次最多 {human_size(limit)}（传输限制，避免把超大内容读进内存）；"
            "更大的文件请用桌面端拖入或选择本地路径登记源文件引用（不复制内容）"
        )

    def _converge_upload(
        attachment_id: str,
        reason: str,
        *,
        state: str = DISK_FAILED,
        generation: int | None = None,
    ) -> None:
        """失败/取消的收尾（**事件循环线程**）：行还在就如实转 failed/cancelled，绝不提交 ready。

        工作线程只做文件 I/O、不再落库，所以这里是上传状态的唯一出口。行已经被用户删掉时
        什么都不做（apply_outcome 会自己处理「行不在」的情况并清掉可能已提交的副本）。

        generation：上传开始时记下的**本操作自己的代际**。上传路径没有 R1 票号在调用方手里
        （票号在 write_upload_stream 内部领），所以用它作准入：期间已经有更新的准备
        （重新定位 / 重试）完成时，这次收尾是过期的 —— apply_outcome 会整份丢弃，绝不把
        更新的 ready 行改写成 failed/cancelled。**没有更新的准备时仍然照写**（当前的
        失败/取消照旧如实收敛），所以它不是「一律不写」。
        """
        attachments.apply_material_outcome(
            attachment_id, DiskOutcome(state=state, error=reason), generation=generation
        )

    def _file_identity(path: Path) -> tuple[int, int] | None:
        """(st_dev, st_ino)：证明「这个目录项还是本操作提交的那一份」。"""
        try:
            stat = path.stat()
        except OSError:
            return None
        return (int(stat.st_dev), int(stat.st_ino))

    def _purge_uncommitted_material(att, *, generation: int | None = None) -> None:
        """取消竞态清理：工作线程可能已经把材料提交到位（os.replace 之后才被丢弃），

        按**可预测的材料路径**（<data_dir>/materials/...）清掉它，避免留下无人认领的文件。
        这不是用户原文件：它是本次上传刚写出的材料。目标已经被更新的操作接管时绝不删。
        """
        with contextlib.suppress(Exception):
            if generation is not None and attachments.prepare_generation(att.id) != generation:
                logger.debug(
                    "取消收尾跳过：附件 %s 已经被更新的操作接管（不删更新的成果）",
                    redact_text(str(att.id)),
                )
                return
            path = attachments.material_path(att)
            if attachments.is_material_path(path):
                Path(path).unlink(missing_ok=True)

    async def _settle_upload_worker(
        worker: asyncio.Task, job: UploadJob, *, attachment_id: str
    ) -> DiskOutcome | None:
        """请求被取消（服务关闭 / 客户端离开）：解除工作线程阻塞读、有界等它收尾，返回磁盘结果。

        收尾纪律：**不留临时文件、不留孤儿材料**。
        * 先置服务侧取消标志（工作线程提交前的最后一道闸会看到它，不再 os.replace）；
        * 再置作业终态（解除它在 queue.get 上的阻塞）；
        * 工作线程如果已经提交了材料（竞态），这里把它当作孤儿清掉 —— 行不会落成 ready。
        """
        attachments.cancel(attachment_id)
        job.abort("上传被取消（服务关闭或请求中断）；没有保存任何数据")
        outcome: DiskOutcome | None = None
        # 收尾等待必须在**屏蔽外层取消**的作用域里跑（anyio 是流式中间件的取消原语）：
        # 请求被取消后，BaseHTTPMiddleware 的取消作用域会在每个 await 点重复投递
        # CancelledError。屏蔽只去掉「被打断」，有界期限仍然是 UPLOAD_SETTLE_SECONDS。
        with anyio.CancelScope(shield=True):
            with contextlib.suppress(BaseException):
                outcome = await asyncio.wait_for(
                    asyncio.shield(worker), timeout=UPLOAD_SETTLE_SECONDS
                )
        if outcome is not None and outcome.stored_path:
            stored = Path(str(outcome.stored_path))
            # 只删**本操作自己提交的那一份** —— 路径 + 文件身份都对得上才动手。
            if attachments.is_material_path(stored) and (
                outcome.identity is None or _file_identity(stored) == outcome.identity
            ):
                try:
                    stored.unlink(missing_ok=True)
                except OSError as exc:  # noqa: BLE001 - 清理失败不能掩盖取消
                    logging.getLogger(__name__).warning(
                        "清理被取消上传的材料失败：%s", redact_text(str(exc))
                    )
        return outcome

    @app.post("/api/attachments/upload")
    async def upload_attachment(request: Request) -> dict:
        """只有字节、没有原位置的入口：**首次落盘**为 <data_dir>/materials/ 的用户材料。

        头：X-QIO-Name（URL 编码的 UTF-8 文件名）、X-QIO-Topic-Id（可选）、
        X-QIO-Source-Kind（browser_upload / clipboard_image，缺省 browser_upload）、
        X-QIO-User-Note（可选，URL 编码）。
        没有真实路径可登记，也不伪造路径：内容只是本机新落盘的材料，
        记 source_kind 与 origin=user_saved_material；max_upload_bytes 是**传输限制**，
        不是旧的副本策略（桌面路径登记任意大小都不复制）。

        有界接收（审计问题 6）：**不把整包读进内存**，没有 Content-Length 时照样强制上限
        （每收一块累加校验，超限立刻中止并清理）。写临时文件 + 算 sha256 在工作线程
        （纯文件 I/O），登记与落状态在事件循环线程 —— 同一个 sqlite 连接永不被两个线程碰。
        """
        from urllib.parse import unquote

        source_kind = (
            request.headers.get("x-qio-source-kind") or ""
        ).strip() or "browser_upload"
        if source_kind not in MATERIAL_SOURCE_KINDS:
            raise HTTPException(
                status_code=400,
                detail="X-QIO-Source-Kind 只接受 browser_upload / clipboard_image",
            )
        raw_note = request.headers.get("x-qio-user-note") or ""
        try:
            user_note = unquote(raw_note)
        except Exception:  # noqa: BLE001 - 解不出来就按原文记录
            user_note = raw_note
        limit = attachments.max_upload_bytes
        declared = request.headers.get("content-length")
        if declared and declared.isdigit() and int(declared) > limit:
            raise HTTPException(status_code=413, detail=_upload_limit_detail())
        raw_name = request.headers.get("x-qio-name") or "attachment"
        try:
            name = unquote(raw_name)
        except Exception:  # noqa: BLE001 - 头里的名字解不出来就退回原名
            name = raw_name
        topic_id = request.headers.get("x-qio-topic-id") or None
        # 先登记一行（prepared）：字节由工作线程首次落盘，状态由事件循环线程落库
        att = attachments.begin_material(
            name=name,
            source_kind=source_kind,
            topic_id=str(topic_id) if topic_id else None,
            user_note=user_note,
        )
        # 本操作自己的代际（begin_material 已经登记过一次准备）：之后任何更新的操作
        # 都会把它顶掉 —— 这次上传的收尾与结果因此可以被判为过期。
        upload_generation = attachments.prepare_generation(att.id)
        # 一次上传 = 一个作业：队列 + 终态 + 工作线程句柄，接收端/工作线程/取消清理共享它。
        # 这样「工作线程死了」不再表现为「队列永远等不到空位」，取消也能解除工作线程的阻塞读。
        job = UploadJob(
            label=att.id,
            loop=asyncio.get_running_loop(),
            depth=UPLOAD_QUEUE_DEPTH,
            cancel_requested=lambda: attachments.is_cancel_requested(att.id),
            # N5：把**登记时**的代际带进工作线程 —— 提交边界与下面所有 apply_outcome
            # 必须用同一个代际，否则 worker 启动晚一步就会以新代际身份覆盖新结果。
            generation=upload_generation,
        )
        worker = asyncio.create_task(
            asyncio.to_thread(run_material_worker, attachments, att, job, max_bytes=limit)
        )
        received = 0
        too_large = False
        read_error: BaseException | None = None
        ended: UploadJobEnded | None = None
        stream = request.stream()
        # 终态等待任务：**等下一块网络数据时也必须观察它**（契约 §1.2）——
        # 否则工作线程一死、客户端一暂停，接收端就永远挂在这里（附件停在 prepared、
        # 活动作业不注销，客户端恢复发送才 500）。
        end_wait = asyncio.ensure_future(job.wait_end())
        read_task: asyncio.Task | None = None
        try:
            while not job.terminal:
                read_task = asyncio.ensure_future(stream.__anext__())
                try:
                    await asyncio.wait(
                        {read_task, end_wait}, return_when=asyncio.FIRST_COMPLETED
                    )
                finally:
                    if not read_task.done():
                        read_task.cancel()  # 终态先到：待决读取立刻取消，不泄漏
                chunk_ready = read_task.done() and not read_task.cancelled()
                if not chunk_ready:
                    read_task = None
                    if end_wait.done():
                        break  # 作业已终态：**不需要客户端再发任何字节**
                    continue  # 竞态：下一轮重新竞争
                try:
                    chunk = read_task.result()
                except StopAsyncIteration:
                    read_task = None
                    break
                finally:
                    read_task = None
                if job.terminal:
                    break  # 终态优先：这一块不再入队（原因归属由作业终态说了算）
                if not chunk:
                    continue
                received += len(chunk)
                if received > limit:
                    too_large = True
                    break
                # 每次排队前先看终态；队列满时同时等空位与终态（谁先到谁解除等待）
                await job.put(chunk)
        except UploadJobEnded as exc:
            # 工作线程已经结束（写盘失败 / 被取消）：立即停止接收，按它的结果准确反馈
            ended = exc
        except asyncio.CancelledError:
            # 服务关闭 / 请求被取消：先让工作线程看到终态（解除阻塞读），再等它收尾
            await _settle_upload_worker(worker, job, attachment_id=att.id)
            _converge_upload(
                att.id,
                "上传被取消（服务关闭或请求中断）；没有保存任何数据",
                generation=upload_generation,
            )
            _purge_uncommitted_material(att, generation=upload_generation)
            job.close()
            raise
        except Exception as exc:  # noqa: BLE001 - 客户端断开/协议错误：按中止处理
            read_error = exc
        finally:
            # 收尾（§1.2）：取消并回收读取 / 等待任务，关闭请求体生成器 —— 一个都不留
            for pending in (read_task, end_wait):
                if pending is not None and not pending.done():
                    pending.cancel()
            for pending in (read_task, end_wait):
                if pending is not None:
                    with contextlib.suppress(BaseException):
                        await pending
            with contextlib.suppress(BaseException):
                await stream.aclose()
            if read_error is not None:
                job.abort(f"上传被中断：{redact_text(str(read_error))}；没有保存任何数据")
            with contextlib.suppress(UploadJobEnded):
                await job.close_input(abort=bool(too_large or read_error))
        try:
            try:
                # 有界等工作线程收尾：正常上传给与最大体积相称的预算（慢盘/杀软下
                # 100 MB 的拷贝+哈希可能超过 5 秒）；只有取消/关闭路径才用短的
                # UPLOAD_SETTLE_SECONDS。卡住时不谎报「已退出」，保留真实状态
                # （worker_done 不会被置位），如实收尾、清掉可能已落盘的副本，
                # 并让迟到的结果无法提交 ready。
                outcome = await asyncio.wait_for(
                    asyncio.shield(worker), timeout=UPLOAD_NORMAL_SETTLE_SECONDS
                )
            except asyncio.TimeoutError:
                # 真实来源写进服务端日志：CI 曾只看到 500，没有正文，无法判断是
                # 「收尾超时」还是「写盘失败」。这里带脱敏后的附件引用与上限值。
                logging.getLogger(__name__).warning(
                    "upload settle timeout: attachment=%s generation=%s timeout_s=%s",
                    redact_text(str(att.id)),
                    upload_generation,
                    UPLOAD_SETTLE_SECONDS,
                )
                attachments.cancel(att.id)  # 迟到结果的最后一道闸：不得提交 ready
                _converge_upload(
                    att.id,
                    "上传收尾超时（磁盘调用没有返回）；没有提交任何材料",
                    generation=upload_generation,
                )
                _purge_uncommitted_material(att, generation=upload_generation)
                # 安排可靠清理：工作线程真正退出时再清一次 —— 它可能刚好在 os.replace
                # 里（提交发生在我们的清理之后），那一份副本同样不能留成孤儿。
                worker.add_done_callback(
                    lambda _task: _purge_uncommitted_material(
                        att, generation=upload_generation
                    )
                )
                raise HTTPException(
                    status_code=500,
                    detail="上传收尾超时：工作线程的磁盘调用没有返回；没有保存任何数据",
                ) from None
            except (UploadTooLarge, UploadAborted) as exc:
                # 超限/中止都不留行、不留文件：这不是「失败的附件」，是被拒绝的上传
                if too_large or isinstance(exc, UploadTooLarge):
                    attachments.delete(att.id)
                    raise HTTPException(status_code=413, detail=_upload_limit_detail()) from exc
                if read_error is not None:
                    attachments.delete(att.id)
                    raise HTTPException(
                        status_code=400, detail=f"上传被中断：{redact_text(str(read_error))}"
                    ) from exc
                # 取消（用户 DELETE / 服务关闭）：行若还在，如实转 cancelled；不提交 ready
                _converge_upload(
                    att.id, str(exc), state=DISK_CANCELLED, generation=upload_generation
                )
                if attachments.get(att.id, check=False) is None or ended is not None:
                    raise HTTPException(status_code=404, detail="上传期间附件已被移除") from exc
                raise HTTPException(status_code=409, detail=str(exc)) from exc
            except AttachmentError as exc:
                attachments.delete(att.id)
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            except asyncio.CancelledError:
                # 等结果时被取消（服务关闭 / 客户端离开）：工作线程可能刚好把副本提交到位，
                # 而它的结果已经无法落库 —— 先解除阻塞、再把这份无人认领的副本清掉。
                await _settle_upload_worker(worker, job, attachment_id=att.id)
                _converge_upload(
                    att.id,
                    "上传被取消（服务关闭或请求中断）；没有保存任何数据",
                    generation=upload_generation,
                )
                _purge_uncommitted_material(att, generation=upload_generation)
                raise
            # 原因归属互不覆盖（契约 §1.2）：写盘失败 > 超限 > 客户端断开 > 用户取消 > 服务关闭。
            # 作业终态是「第一个到达的原因」（UploadJob._mark 幂等），这里按同一优先级映射 HTTP。
            if outcome.state == DISK_FAILED:
                # 真实写盘失败（建目录 / 打开 / 写入途中 / 权限）：不装作成功 ——
                # 行如实转 failed（带人话原因，可重试），HTTP 报服务端失败。
                logging.getLogger(__name__).warning(
                    "upload disk failure: attachment=%s detail=%s",
                    redact_text(str(att.id)),
                    redact_text(str(outcome.error or "disk_failed")),
                )
                applied = attachments.apply_material_outcome(
                    att.id, outcome, generation=upload_generation
                )
                if applied is None:
                    raise HTTPException(status_code=404, detail="上传期间附件已被移除")
                raise HTTPException(
                    status_code=500,
                    detail=outcome.error or "上传失败：没有保存任何数据",
                )
            if too_large:
                attachments.delete(att.id)
                raise HTTPException(status_code=413, detail=_upload_limit_detail())
            applied = attachments.apply_material_outcome(
                att.id, outcome, generation=upload_generation
            )
            if applied is None:
                raise HTTPException(status_code=404, detail="上传期间附件已被移除")
            if outcome.state == DISK_CANCELLED:
                raise HTTPException(status_code=409, detail=outcome.error or "上传已取消")
            return {"ok": True, "attachment": attachments.payload(applied, check=False)}
        finally:
            job.close()

    @app.get("/api/attachments")
    async def list_attachments(
        topic_id: str | None = None,
        turn_id: str | None = None,
        unbound: bool = False,
    ) -> dict:
        items = attachments.list(
            topic_id=topic_id, turn_id=turn_id, unbound=bool(unbound), limit=100
        )
        return {"ok": True, "attachments": [attachments.payload(a) for a in items]}

    @app.get("/api/attachments/{attachment_id}")
    async def get_attachment(attachment_id: str) -> dict:
        """元数据 + 可用性/变化检查：missing（不在原位）/ changed（内容与登记时不同）。

        新记录在这里触发一次**使用时的有限范围解析**（契约 §7）：源文件被同卷移动/改名时
        按 volume+file_id 自动修复位置并把事实写回；找不到就如实报 missing，不伪造恢复。
        """
        att = attachments.get(attachment_id, check=False)
        if att is None:
            raise HTTPException(status_code=404, detail="没有这个附件")
        if attachments.is_source_ref(att):
            # 元数据 GET 的准备/自动修复同样不在事件循环同步算内容摘要。
            attachments.resolve_source(attachment_id, hash_io=False)
            att = attachments.get(attachment_id, check=False) or att
        return {"ok": True, "attachment": attachments.payload(att)}

    @app.get("/api/attachments/{attachment_id}/content")
    async def attachment_content(request: Request, attachment_id: str, verify: str = "", expected: str = ""):
        """打开/下载一个附件：读取入口统一走 resolve_source（契约 §6.2）。

        Phase 4A1：?verify=1&expected=<不透明版本> 是**经过同一授权与来源核对之后**的
        内容版本确认：返回 JSON（不含图片字节、仍 no-store），供前端共享池在复用已读原始
        图片前确认内容与权限仍然有效。默认请求（不带 verify）的响应字节、状态码、安全头
        一字不变，只额外带 X-QIO-Content-Version（仅内联安全的位图类型）。

        * 新记录（source_kind 非 NULL）：读**登记的源文件**，不读任何副本；
          源文件缺失/待确认时如实 409，并给出可重新定位的原因；
        * 历史记录：沿用只读回放口径（旧副本优先，其次原文件），只服务历史数据；
        * 路径永远由 attachment id 从数据库/解析器取，**绝不接受调用方给的任意路径**；
        * 沿用 /api/* 的会话令牌认证，没有裸链接；文件名只用清洗过的 original_name，
          并带 X-Content-Type-Options: nosniff；HTML/SVG 这类会执行脚本的类型不内联。
        """
        att = attachments.get(attachment_id, check=False)
        if att is None:
            raise HTTPException(status_code=404, detail="没有这个附件")
        headers = {"X-Content-Type-Options": "nosniff", "Cache-Control": "no-store"}
        from agent.services import attachment_access

        auth_path: Path | None = None
        auth_identity = getattr(att, "file_id", None)
        if attachments.is_source_ref(att):
            # 仅做来源/路径/身份核对；真实摘要只能在后续受限 worker 内发生。
            resolved = attachments.resolve_source(attachment_id, hash_io=False)
            if resolved.path is None or resolved.state == REFERENCE_MISSING:
                raise HTTPException(
                    status_code=409,
                    detail=resolved.reason or "源文件当前不可用；可以重新指定位置",
                )
            path, name = resolved.path, att.original_name
            headers["X-QIO-Reference-State"] = str(resolved.state or "")
            if resolved.state == REFERENCE_AMBIGUOUS:
                headers["X-QIO-Identity-Warning"] = "1"
            auth_path = path
        else:
            try:
                path, name = attachments.content_target(attachment_id)
            except AttachmentContentError as exc:
                raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
            auth_path = path
        # 读取是一次 READ effect：必须经统一授权网关（契约 §3.1）。
        decision = await attachment_access.authorize_read(
            attachment_access.gateway_of(ctx),
            path=auth_path,
            identity=auth_identity,
            purpose=f"打开附件「{att.original_name}」",
            tool="attachment.content",
            detail={"attachment_id": attachment_id},
        )
        if decision["verdict"] == "deny":
            raise HTTPException(
                status_code=403,
                detail=decision["reason"] or "读取附件被授权拒绝",
            )
        if decision["verdict"] == "approve":
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "pending_approval",
                    "message": "打开附件需要用户批准；批准后会自动执行",
                    "approval_id": decision.get("approval_id"),
                    "reason": decision["reason"],
                },
            )
        suffix = Path(name).suffix.lower()
        # Phase 4A1 修复 R3/R5：可信图片内容版本只在全部授权/批准/来源核对通过后，
        # await 专用有界执行器里的纯文件摘要（同一打开句柄读取+hash+前后身份/路径核对）。
        # 事件循环只持有不可变事实（id/路径/模式）编排；不把 service/DB/att 传进线程。
        # 失败/取消/计算期间变化/超额都保守返回空版本；普通 GET 仍返回完整兼容字节。
        is_verify = str(verify or "") == "1"
        media_type = INLINE_SAFE_SUFFIXES.get(suffix, "application/octet-stream")
        # R7 最终：verify JSON 永远走版本确认，不受 Range 影响；普通请求只要携带 Range（含 If-Range
        # 不匹配后由框架回退完整 200），就在原有来源/权限/审批核对之后直接交给 FileResponse。
        # 这里跳过完整图片摘要计算与内存快照捕获，响应不附带 X-QIO-Content-Version，避免摘要完成
        # 后、FileResponse 实际读取前文件变化时把旧版本标到新字节上。
        range_header = "" if is_verify else str(request.headers.get("range") or "").strip()
        if range_header:
            return FileResponse(
                path,
                media_type=media_type,
                filename=name,
                headers=headers,
            )
        version = ""
        versioned_bytes: bytes | None = None
        if suffix in DEFAULT_IMAGE_CONTENT_SUFFIXES:
            # 源引用/历史副本统一：当下真实内容摘要 + 当前文件身份/生命周期事实。
            # 无 Range 的完整 GET 捕获同一句柄不可变快照；verify 只确认摘要、不捕获 bytes。
            try:
                outcome = await attachments.resolve_verified_image_snapshot(
                    attachment_id,
                    path=path,
                    capture_bytes=not is_verify,
                    verify=is_verify,
                )
                if outcome is not None:
                    version = str(outcome.version or "")
                    if not is_verify:
                        versioned_bytes = outcome.payload_bytes
            except asyncio.CancelledError:
                # 等待被取消：不把迟到结果当成版本（GET 字节仍按兼容路径返回）。
                # 取消由上层（请求断开/服务关闭）处理；这里不吞掉，直接向上传播。
                raise
            except Exception:  # noqa: BLE001 - 版本确认不可得时按「不可复用」处理（不阻断正常读取）
                version = ""
                versioned_bytes = None
        if is_verify:
            body_headers = {"X-Content-Type-Options": "nosniff", "Cache-Control": "no-store"}
            return JSONResponse(
                {
                    "ok": True,
                    "unchanged": bool(version) and bool(str(expected or "").strip()) and str(expected).strip() == version,
                    "content_version": version,
                },
                headers=body_headers,
            )
        if version and versioned_bytes is not None:
            # R5：digest 与返回字节严格来自同一句柄的同一份不可变快照，不再按路径重开。
            # R7：无 Range 完整 GET 保留同一内容快照与版本绑定，并显式保留原有 FileResponse 的 Accept-Ranges 兼容头。
            headers["X-QIO-Content-Version"] = version
            headers.setdefault("Accept-Ranges", "bytes")
            disposition_name = quote(str(name))
            headers["Content-Disposition"] = (
                f"attachment; filename*=utf-8''{disposition_name}"
                if disposition_name != str(name)
                else f'attachment; filename="{name}"'
            )
            return Response(
                content=versioned_bytes,
                status_code=200,
                media_type=media_type,
                headers=headers,
            )
        # 版本无法确认（失败/变化/取消/超额/非图片）：沿用原有 FileResponse 兼容读取，
        # 不附加版本头、不声称 unchanged；字节/状态码/安全头保持。
        return FileResponse(
            path,
            media_type=media_type,
            filename=name,
            headers=headers,
        )

    @app.post("/api/attachments/{attachment_id}/relocate")
    async def relocate_attachment(attachment_id: str, body: dict) -> dict:
        """文件被移动/改名之后重新指定源文件位置（契约 §6.2 / §7）。

        新记录：只有 volume+file_id 相同才自动修复；身份不同必须
        confirmed_identity=true（用户确认「这是同一文件吗」），否则 409 + 候选事实。
        历史记录：保留旧的重定位/重建副本路径，只服务历史数据。
        """
        current = attachments.get(attachment_id, check=False)
        if current is None:
            raise HTTPException(status_code=404, detail="没有这个附件")
        if attachments.is_source_ref(current):
            try:
                att = attachments.relocate_reference(
                    attachment_id,
                    str(body.get("source_path") or ""),
                    confirmed_identity=bool(body.get("confirmed_identity")),
                )
            except AttachmentConfirmationRequired as exc:
                raise HTTPException(
                    status_code=409,
                    detail={
                        "code": "identity_confirmation_required",
                        "message": str(exc),
                        "candidates": exc.candidates,
                    },
                ) from exc
            except AttachmentError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            return {"ok": True, "attachment": attachments.payload(att, check=False)}
        try:
            att = attachments.plan_relocate(attachment_id, str(body.get("source_path") or ""))
        except AttachmentError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if att.state == "prepared":
            _schedule_prepare(att.id)
        return {"ok": True, "attachment": attachments.payload(att, check=False)}

    @app.post("/api/attachments/{attachment_id}/retry")
    async def retry_attachment(attachment_id: str) -> dict:
        """失败/取消/变化之后重试：同一行重做副本，不新建附件。"""
        att = attachments.get(attachment_id, check=False)
        if att is None:
            raise HTTPException(status_code=404, detail="没有这个附件")
        if attachments.is_source_ref(att) and not att.source_path:
            raise HTTPException(
                status_code=409,
                detail=(
                    "这条附件来自浏览器上传：内容只在客户端，服务端没有可重放的字节；"
                    "请重新上传（retry 不适用）"
                ),
            )
        # F24：先登记「已受理且正在准备」，再调度 —— 否则响应里只有上次的 missing/failed，
        # 界面会把它当最终失败而停止等待（副本其实正在重新复制）。
        attachments.mark_preparing_for_retry(att.id)
        _schedule_prepare(att.id)
        return {"ok": True, "attachment": attachments.payload(att, check=False)}

    @app.delete("/api/attachments/{attachment_id}")
    async def delete_attachment(attachment_id: str) -> dict:
        """删除引用：**只删卡片/引用行，绝不删除源文件**（契约 §6.2 / §8）。

        新记录：删引用行；源文件、用户材料文件都保留（将来的清理走回收站审批清单）。
        历史记录：保留旧行为（清理 QIO 自己管理目录下的旧副本，用户原文件仍不动）。
        """
        # 先中止正在进行的上传作业：删除附件 = 取消这次上传。
        abort_jobs_for(
            attachment_id, "附件已被移除，上传取消；没有保存任何数据"
        )
        current = attachments.get(attachment_id, check=False)
        if current is not None and not attachments.is_source_ref(current):
            # 历史记录：旧行为（只清理 QIO 管理目录下的旧副本，用户原文件不动）
            legacy = attachments.delete(attachment_id)
            if not legacy["removed"]:
                raise HTTPException(status_code=404, detail="没有这个附件")
            return {"ok": True, **legacy}
        result = attachments.remove_reference(attachment_id)
        if not result["removed"]:
            raise HTTPException(status_code=404, detail="没有这个附件")
        body = {"ok": True, **result}
        # 兼容字段：新语义永远不删文件，deleted_copy 恒为 None
        body.setdefault("deleted_copy", result.get("deleted_legacy_copy"))
        return body

    @app.patch("/api/attachments/{attachment_id}/material")
    async def set_attachment_material(attachment_id: str, body: dict) -> dict:
        """「作为互动材料」开关（契约 §8）：只控制是否主动纳入互动上下文。

        这不是操作系统文件访问权限；关掉不等于 QIO 不能读（用户明确要求读取时仍走
        resolve_source 与统一授权）。
        """
        current = attachments.get(attachment_id, check=False)
        if current is None:
            raise HTTPException(status_code=404, detail="没有这个附件")
        try:
            att = attachments.set_material_enabled(
                attachment_id, bool(body.get("enabled"))
            )
        except AttachmentError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"ok": True, "attachment": attachments.payload(att, check=False)}

    @app.post("/api/attachments/{attachment_id}/material-enabled")
    async def set_attachment_material_enabled(attachment_id: str, body: dict) -> dict:
        """兼容入口：与 PATCH /material 等价（前端可任选其一）。"""
        return await set_attachment_material(attachment_id, body)

    # -- 轮次绑定：B 的冻结回执 + 受理前预检（round4 §1.2） -------------------

    def _rejection_code(outcome) -> str:
        """透传 B 的**具体**拒绝 code（例如 attachment_not_ready）。

        让「附件还没就绪（可重试）」与「绑定失败」在协议上可区分；B 的 outcome 还没有
        这个能力时保持既有通用 code（跨 worktree 集成期不会互相卡住）。
        """
        getter = getattr(outcome, "rejection_code_for", None)
        if callable(getter):
            for item, _reason in outcome.rejected or []:
                try:
                    specific = getter(str(item))
                except Exception:  # noqa: BLE001 - 取 code 失败不该改变拒绝语义
                    specific = None
                if specific:
                    return str(specific)
        return "attachment_binding_failed"

    def _receipt_of(outcome) -> dict:
        """B 的受理回执（rejected 行里带每个附件的具体 code）；拿不到就当没有。"""
        getter = getattr(outcome, "as_receipt", None)
        if not callable(getter):
            return {}
        try:
            receipt = getter()
        except Exception:  # noqa: BLE001 - 回执是旁路，取不到不影响拒绝本身
            return {}
        return receipt if isinstance(receipt, dict) else {}

    def _attachment_failure(
        rejected: list[tuple[str, str]],
        *,
        message: str | None = None,
        code: str = "attachment_binding_failed",
        receipt: dict | None = None,
    ) -> HTTPException:
        """结构化失败（409）：受理前拒绝、不入队、不消费 resend claim。

        detail 的形状是前端契约（stores/session.ts 读 detail.rejected；
        message 用 B 的 rejected_failure_message 生成一句话），不要改。
        每个被拒附件带上**具体 code**（B 的回执里有就透传）：前端据此把
        「还没就绪」与「绑定失败」区分开，可用操作仍是重试。
        """
        rows = [(str(item), str(reason)) for item, reason in (rejected or [])]
        by_id: dict[str, str] = {}
        for row in (receipt or {}).get("rejected") or []:
            if isinstance(row, dict) and row.get("id") and row.get("code"):
                by_id[str(row["id"])] = str(row["code"])
        detail_rows = []
        for item, reason in rows:
            entry: dict[str, str] = {"id": item, "reason": reason}
            if by_id.get(item):
                entry["code"] = by_id[item]
            detail_rows.append(entry)
        return HTTPException(
            status_code=409,
            detail={
                "code": code,
                "message": message or rejected_failure_message(rows),
                "rejected": detail_rows,
                "bound_attachment_ids": [],
            },
        )

    # -- 准备阶段的取消证据（plan §1.1）------------------------------------

    #: bind 完成后留给「取消证据」的调度窗口（任务切换次数，不是时间）。
    #: 取值的依据：断连消息已经排进请求接收队列时，1 次切换就够；
    #: 留 4 次是为了覆盖 `asyncio.wait` 与监听任务同一次迭代就绪的次序差异。
    _CANCEL_EVIDENCE_TICKS = 4

    def _prepare_id(request: Request) -> str | None:
        """准备标识（X-QIO-Prepare-Id）：旧客户端不带也能用（缺省 = 只靠断连取消）。"""
        raw = str(request.headers.get("x-qio-prepare-id") or "").strip()
        return raw[:128] or None

    async def _wait_for_disconnect(request: Request) -> None:
        """等这次请求**真实断开**（ASGI 的 http.disconnect）：事件驱动，不轮询、不猜。

        客户端 abort / 断网 / 关页面都会走到这里；收到就按取消契约处理（plan §1.1）。
        """
        while True:
            message = await request.receive()
            if message.get("type") == "http.disconnect":
                return

    async def _prepare_with_cancel(bind_coro, *, turn, prepare_id, request, evidence=None, created=None):
        """准备附件，同时把**显式取消**与**真实断连**都当成取消证据（plan §1.1）。

        返回 (outcome, cancelled)：

        * cancelled=True → 本轮已被取消（不入队、不调用模型），调用方返回「未发送」回执；
        * 否则 outcome 是 bind_for_turn 的结果；bind 抛出的异常原样上抛（调用方 abandon + raise）。

        线程纪律：取消 asyncio 等待**不等于**终止工作线程 —— 这里只取消等待，
        克隆与临时文件的清理交给 attachments 自己的取消路径（行状态复核 + 迟到结果丢弃）。
        """
        bind_task = asyncio.ensure_future(bind_coro)
        watchers = [asyncio.ensure_future(_wait_for_disconnect(request))]
        signal = ctx.turns.prepare_signal(prepare_id)
        if signal is not None:
            watchers.append(asyncio.ensure_future(signal))

        # 取消证据的同步判据（两个可见面）：断连/取消信号的任务已就绪，或这一轮已被取消。
        # 交给绑定方的 `should_abort` 用：绑定内部 await 文件 I/O 的那段时间里，
        # 只有同步判据拿得到结论（异步等待要等 bind 返回才有机会跑）。
        def _cancel_evidence_sync() -> bool:
            return any(w.done() for w in watchers) or bool(getattr(turn, "cancelled", False))

        if evidence is not None:
            evidence.clear()
            evidence.append(_cancel_evidence_sync)

        async def _settle_cancel_evidence() -> bool:
            """bind 完成之后，再给取消证据一个有界的**调度**窗口。

            为什么必须有这一段（2026-10-12 复现并修）：真 TCP 断连时客户端发的是 FIN，
            服务端由 socket 事件把 http.disconnect 投进请求的接收队列；而
            `asyncio.wait(FIRST_COMPLETED)` 在 bind（磁盘拷贝在线程池里完成）先就绪时
            **立刻返回**，监听任务虽然已经被唤醒、却还没被事件循环跑到 —— 于是
            `any(w.done())` 看到的是 False，本轮被当成「没被取消」放行并调用了模型
            （实测：改动前 6/6 都调用模型；改动后 6/6 都判为取消、0 次调用）。

            这里只让出**任务切换**（`sleep(0)`，不引入时间延迟、不轮询网络），
            检查的是「已经排到队列里的取消证据」：断连消息已到就必然置位、
            真的没断连则必然超窗返回 False，不会把正常请求误判成取消。
            """
            for _ in range(_CANCEL_EVIDENCE_TICKS):
                if _cancel_evidence_sync():
                    return True
                await asyncio.sleep(0)
            return _cancel_evidence_sync()

        try:
            await asyncio.wait({bind_task, *watchers}, return_when=asyncio.FIRST_COMPLETED)
            evidence_now = any(w.done() for w in watchers)
            if bind_task.done():
                # bind 先就绪时再让出几次任务切换：取消证据可能已经排在队列里，
                # 但还没被事件循环跑到（见 _settle_cancel_evidence 的说明）。
                evidence_now = evidence_now or await _settle_cancel_evidence()
            cancelled_now = evidence_now
            if cancelled_now:
                # 两条取消路径**合并处理**，因为收尾语义只有一种：
                # bind 必须真的被取消并等到它结束 —— attachments 的整轮补偿
                # （删克隆行 + 删刚写的副本）挂在 CancelledError 上（见
                # services/attachments.py::bind_for_turn 的 except BaseException）。
                # 只取消不等待就会留下无人认领的克隆副本（实测：test_r7 的
                # `无人认领的克隆副本` 断言当场红）。
                if not bind_task.done():
                    bind_task.cancel()
                with contextlib.suppress(BaseException):
                    await bind_task
                _reclaim_created_clones(created)
                return None, True
            return bind_task.result(), False
        finally:
            # 收尾分两类（2026-10-09 修正，实测死锁后改）：
            #
            # * bind 自己：**必须等** —— attachments 的取消清理（丢弃本次克隆行与
            #   临时文件）挂在它自己的 await 上，只取消不等就没人收尾
            #   （r6 的断连用例正是这样抓到漏掉的清理）。
            #
            # * 断连/取消信号的监听任务：**只取消、不等待** —— 它们挂在 Starlette
            #   BaseHTTPMiddleware 的 wrapped_receive 上，那个 receive 要等「本请求的
            #   响应完成」才会返回 http.disconnect（testclient.py:299-305、
            #   middleware/base.py:53-125），而响应完成要等本路由返回 → 在这里 await 它
            #   就是自己等自己（实测：resend_turn 挂在下面的 await 上、监听器挂在
            #   receive() 上、门户事件循环空转 —— test_turn_journal 的两条 resend 用例
            #   因此永不返回）。取消本身就是终态：CancelledError 会在监听器的下一个
            #   await 点送达，不需要（也不能）在这里等它结束。
            if not bind_task.done():
                bind_task.cancel()
            with contextlib.suppress(BaseException):
                await bind_task
            for task in watchers:
                if not task.done():
                    task.cancel()

    def _reclaim_created_clones(created: list[str] | None) -> None:
        """取消落在「克隆已提交、这一轮还没放行」的窗口里时，回收这次新建的副本。

        只删**这次绑定确实新建**的行（重试克隆），不碰既有附件、不碰别的轮次的绑定：
        - 删除同时清掉 QIO 自己保存的那份副本（purge_copy=True），所以不会留下
          「无人认领的副本」；
        - 服务端已经放行过的轮次不会走到这里（那条路上 `cancelled` 为假）。
        """
        if not created:
            return
        for attachment_id in list(created):
            try:
                attachments.delete(attachment_id, purge_copy=True)
            except Exception:  # noqa: BLE001 - 收尾不得影响取消回执
                logging.getLogger(__name__).warning(
                    "取消收尾：回收新建克隆失败 %s", attachment_id, exc_info=True
                )

    def _cancelled_receipt(*, turn, message: str, topic_id, prepare_id) -> dict:
        """取消回执：**如实**说明这一轮没有被受理执行（前端据此不显示「已发送」）。

        F04：除了 accepted=False / cancelled=True，还要给出**为什么**没被受理
        （`abandon()` 记下的 reason），以及结构化的受理事实 —— 前端据此区分
        「从未放行执行」与「曾受理后又取消」，而不是只看 status=cancelled。
        """
        facts = ctx.turns.acceptance_facts(turn)
        return {
            "ok": True,
            "accepted": False,
            "cancelled": True,
            "turn_id": turn.turn_id,
            "prepare_id": prepare_id,
            "status": turn.status,
            "message": message,
            "topic_id": topic_id,
            "bound": [],
            "bound_attachment_ids": [],
            "rejected": [],
            "attachments": [],
            "reason": facts.get("reason"),
            "receipt": facts,
        }

    # -- turns -------------------------------------------------------------

    @app.post("/api/anchor/continue/cancel")
    async def cancel_continuation(body: dict | None = None) -> dict:
        """取消待落实接续（契约 §5/§14.2 + R17 §2.2）：命令身份 + 依据 + 取消目标。

        取消必须明确关联目标选择（pending_intent_id 必填，+可选版本）：服务端绝不
        隐式取消「请求到达时刚好存在」的更新接续；目标不存在/已失效/版本不一致由
        统一入口在事务内先校验、零副作用拒绝（409）。
        """
        from agent.services.position_state import NavCommandIdentity, PositionTransition

        body = body if isinstance(body, dict) else {}
        request_id = str(body.get("request_id") or "").strip()
        if not request_id:
            return _nav_request_error(ctx, 400, "navigation_request_id_required")
        base_nav_version = body.get("base_nav_version")
        if isinstance(base_nav_version, bool) or not isinstance(base_nav_version, int):
            return _nav_request_error(ctx, 400, "navigation_basis_required")
        raw_target = body.get("pending_intent_id")
        if raw_target is None or (
            isinstance(raw_target, str) and not raw_target.strip()
        ):
            return _nav_request_error(ctx, 400, "continuation_cancel_target_required")
        if not isinstance(raw_target, str):
            return _nav_request_error(ctx, 400, "continuation_cancel_target_invalid")
        raw_target_version = body.get("pending_intent_version")
        target_intent_version: int | None = None
        if raw_target_version is not None:
            if isinstance(raw_target_version, bool) or not isinstance(
                raw_target_version, int
            ):
                return _nav_request_error(
                    ctx, 400, "continuation_cancel_target_invalid"
                )
            target_intent_version = int(raw_target_version)
        transition = PositionTransition(
            kind="cancel_continuation",
            source="manual.cancel_continuation",
            identity=NavCommandIdentity.request(request_id),
            initiator="user",
            base_nav_version=base_nav_version,
            pending="cancel",
            pending_intent_id=raw_target.strip(),
            pending_intent_version=target_intent_version,
            result_extra={"origin": "manual"},
        )
        return await _run_manual_navigation(ctx, transition)

    @app.post("/api/turns")
    async def start_turn(request: Request, body: dict) -> dict:
        message = str(body.get("message", "")).strip()
        if not message:
            raise HTTPException(status_code=400, detail="message required")
        # 阶段三契约 §13.3：聊天发送请求新增可验证的互动字段 mode/boardId/submissionId。
        # 普通模式不带这些字段 → 不设板面上下文、后续不会暴露板面工具；互动模式必须
        # 由服务端核对板面存在、提交属于该板面后才能写入 TurnContext（模型不能越界）。
        raw_mode = body.get("mode")
        wants_interactive = isinstance(raw_mode, str) and raw_mode.strip() == "interactive"
        interactive_binding: dict | None = None
        try:
            from agent.interactive import submission as interactive_submission
        except Exception:  # noqa: BLE001 - 互动模块异常不应挡住普通聊天
            interactive_submission = None  # type: ignore[assignment]
        if interactive_submission is not None:
            try:
                interactive_binding = interactive_submission.resolve_chat_binding(
                    ctx.conn,
                    mode=raw_mode,
                    board_id=body.get("boardId"),
                    submission_id=body.get("submissionId"),
                    current_topic=ctx.current_topic() if wants_interactive else None,
                )
            except ValueError as exc:
                # 伪造 / 越界 boardId、提交不属于该板面、mode 非法都在这里拒绝
                raise HTTPException(status_code=400, detail=str(exc)) from exc
        topic_id = body.get("topic_id")
        if (
            interactive_binding is not None
            and interactive_binding["mode"] == "interactive"
            and interactive_binding["topicId"]
        ):
            # 续作保持**原话题**（即使界面已切换话题）；普通对话完全不变。
            topic_id = interactive_binding["topicId"]
        if interactive_binding is not None and interactive_binding["mode"] == "interactive":
            # R29：新绑定板核对「板 ↔ 话题」归属；客户端误把 A 当成 B 时明确冲突，
            # 绝不把消息/工具写进错误的默认板。既有未绑定板保持原样放行。
            try:
                from agent.interactive import board_store as interactive_boards

                conflict = interactive_boards.board_topic_conflict(
                    ctx.conn,
                    interactive_binding["boardId"],
                    str(topic_id or ""),
                )
            except Exception as exc:  # noqa: BLE001 - 归属核对不可用时不阻挡普通互动
                logger.warning("互动板归属核对失败：%s", redact_text(str(exc)))
                conflict = None
            if conflict:
                raise HTTPException(
                    status_code=409,
                    detail={
                        "error": "board_topic_mismatch",
                        "reason": conflict,
                        "boardId": interactive_binding["boardId"],
                        "topicId": str(topic_id or ""),
                    },
                )
        # 受理时就已经有 turn_id：前端可以立刻用它做乐观消息关联与取消，
        # 不必等 SSE 的 TURN_START（SSE 是异步状态通道，不承担请求身份）。
        # 提交这一刻捕获待落实的接续选择：之后再选别的，只影响后续提交
        # （排队中的这条消息不被追溯改向）。
        # 发送请求身份（契约 5）：前端为每次发送生成一个 client_request_id，
        # 重试必须复用同一个 id —— 幂等受理命中时绝不提交第二条 turn。
        request_id = str(body.get("client_request_id") or "").strip() or None
        if request_id:
            existing = ctx.turns.lookup_request(request_id)
            if existing is not None:
                # F04：幂等命中必须**从原请求的真实记录**回答「这一轮有没有被受理执行」。
                # 以前这里无条件 accepted=True —— 一次准备期就被放弃、从未执行的发送，
                # 在同身份重试时会得到「已受理」，用户以为模型看过这条消息。
                # 同一次发送的所有重试复用同一身份，所以这里也返回**原请求**的话题与原文
                # （不随后来的输入框/话题重新计算），并带上原请求真实绑定的附件。
                facts = ctx.turns.acceptance_facts(existing, deduped=True)
                return {
                    "ok": True,
                    "accepted": facts["accepted"],
                    "cancelled": facts["cancelled"],
                    "turn_id": existing.turn_id,
                    "status": existing.status,
                    "deduplicated": True,
                    "message": existing.message,
                    "topic_id": existing.current_topic
                    if existing.current_topic is not None
                    else existing.initial_topic,
                    "bound_attachment_ids": list(facts["attachment_ids"]),
                    "receipt": facts,
                }
        # 统一提问（契约 §5）：待答门禁是**实例级全局**的，不是按话题/页码。
        # 检查点必须在「同一 client_request_id 去重命中之后」（重试已受理的请求要照常
        # 拿回执）、且在任何新 turn / 依据快照 / 附件准备之前 —— 否则被拦的请求已经
        # 创建了 turn 或复制了附件。收起弹窗、切页、切话题、重连都不能解除门禁。
        _question_gate = questions_service.active_gate(
            ctx.conn, instance_id=instance_id
        )
        if _question_gate is not None:
            raise _question_gate_error(_question_gate)
        # R17 §2.1（冻结接缝）：受理这一刻冻结完整依据快照并交给 TurnManager；A 的
        # reserve(basis=...) 记录后按受理依据链做 CAS，旧排队轮次不得用最新位置回填。
        basis = _submission_basis(ctx)
        # 附件（契约 §1.4）：attachment_ids 的**存在性**即语义 ——
        # 字段出现（含空列表）= 显式，只绑列出的这些，[] 表示这一轮没有附件；
        # 字段缺失才走旧客户端兜底（把本话题下还没绑定任何轮次的附件绑上来）。
        # 以前写成 body.get("attachment_ids") or []：显式空列表被压成 falsy 落进兜底分支，
        # 用户清空附件后发纯文字，遗留附件仍被绑进这一轮（审计问题 3）。
        explicit_ids: list[str] | None = None
        if "attachment_ids" in body:
            raw_ids = body.get("attachment_ids")
            if not isinstance(raw_ids, list):
                raise HTTPException(status_code=400, detail="attachment_ids must be a list")
            explicit_ids = [str(item) for item in raw_ids]
        # 重试复用（round4 §1.2）：重试时必须带上原轮 turn_id，B 据此克隆可复用的附件；
        # 严格语义「rejected 非空 → 不入队」：**submit 之前**用 B 的只读预检挡一次
        # （判据与 bind_for_turn 共用同一份 _reject_reason，两处规则不会漂移）。
        retry_raw = body.get("retry_of_turn_id")
        retry_of = (
            str(retry_raw).strip()
            if isinstance(retry_raw, str) and retry_raw.strip()
            else None
        )
        # 程序轮重试（板面提交轮 / 意图续作轮）：按原轮**已落库**的程序事实继承。
        # 通用发送接口不知道原轮是程序发起的：不继承就会把内部指令落成 text 用户消息
        # （界面上变成用户气泡），并丢掉 mode / board_* 绑定（模型拿不到板面材料与
        # 提交快照）。事实只读服务端记录，不采信客户端声明的类型或文本。
        inherited_facts = None
        if retry_of:
            from agent.interactive import program_turn_retry as _program_retry

            inherited_facts = _program_retry.load_inherited_facts(ctx.conn, retry_of)
            if inherited_facts is not None:
                if not inherited_facts.runtime_ok:
                    # 原提交 / 板面 / 意图已经不在了：不跑一条看起来正常、实际没有
                    # 绑定的轮次，如实拒绝并给出可执行的下一步。
                    raise HTTPException(status_code=409, detail=inherited_facts.reason)
                # 重放**原轮保存的正文**：程序轮的正文是服务端事实，不是客户端输入。
                if inherited_facts.content.strip():
                    message = inherited_facts.content.strip()
        precheck = attachments.precheck_for_turn(
            attachment_ids=explicit_ids, topic_id=topic_id, retry_of_turn_id=retry_of
        )
        if precheck:
            raise _attachment_failure(precheck)
        # R6 §1.1：**先预留（不入队、不发 TURN_START）→ 准备附件 → 真的就绪才放行**。
        # 以前先 submit 再 await bind_for_turn：等复制让出事件循环时，worker 已经可以把这一轮
        # 跑起来 —— 模型会在附件还没就绪（甚至没有可读副本）时就被调用。
        prepare_id = _prepare_id(request)
        try:
            turn = ctx.turns.reserve(
                message,
                topic_id,
                intent_id=basis["intent_id"],
                prepare_id=prepare_id,
                # 契约 5：预留也要绑定请求身份 —— 同一个 client_request_id 重试
                # 必须命中同一轮（幂等受理），绝不产生第二条 turn。
                request_id=request_id,
                # R17 §2.1：受理之前的依据快照（冻结签名；旧调用方不传）。
                basis=basis,
            )
        except TurnAcceptError:
            # 契约 C2：台账写不进去 = 这条消息**没有被接受**。绝不能返回 200：
            # 那会留下一个「内存里有、库里没有」的 turn，重启后消息没有任何痕迹。
            # 不入队、不发 TURN_START（TURN_START 只在 worker 真正开跑时发），
            # 也不消费任何附件预留。
            return JSONResponse(
                status_code=503,
                content={
                    "ok": False,
                    "accepted": False,
                    "error": "消息未被接受：持久化失败",
                },
            )
        if inherited_facts is not None:
            # 程序轮重试：写回程序事实（展示类型 + 运行时板面绑定）。
            # 仍处于预留阶段（worker 看不到这一轮），这里写字段不会与执行竞争。
            # 客户端显式带了互动绑定时只补展示类型，不用继承的绑定覆盖显式身份。
            from agent.interactive import program_turn_retry as _program_retry

            _program_retry.apply_inherited_facts(
                turn,
                inherited_facts,
                topic_id=topic_id,
                only_display=(
                    interactive_binding is not None
                    and interactive_binding.get("mode") == "interactive"
                ),
            )
        #: 取消证据的**同步**探针：绑定自己的第 1 段与第 3 段之间可能 await 文件 I/O，
        #: 取消完全可能落在那里 —— 那个窗口里只有同步判据看得见（见 _prepare_with_cancel）。
        cancel_evidence: list = []
        #: 这次绑定**新建**的克隆 id：万一取消落在「已经提交、还没放行」的窗口里，
        #: 由 _prepare_with_cancel 回收（只删这些新建行，不碰既有行与别人的绑定）。
        created_ids: list[str] = []
        try:
            outcome, cancelled = await _prepare_with_cancel(
                attachments.bind_for_turn(
                    turn_id=turn.turn_id,
                    message_id=None,
                    attachment_ids=explicit_ids,
                    topic_id=topic_id,
                    retry_of_turn_id=retry_of,
                    should_abort=lambda: bool(cancel_evidence) and cancel_evidence[0](),
                    created_ids=created_ids,
                ),
                turn=turn,
                prepare_id=prepare_id,
                request=request,
                evidence=cancel_evidence,
                created=created_ids,
            )
        except BaseException:
            # 准备期间出错 / 被取消（客户端断开、服务关闭）：丢弃预留，不留可执行队列项
            ctx.turns.abandon(turn, reason="attachment_prepare_error")
            raise
        if cancelled or ctx.turns.prepare_was_cancelled(prepare_id):
            # 取消证据成立（显式取消端点 / 真实断连 / 中止正好落在准备完成边界）：
            # **绝不放行** —— 迟到的复制成功不得重启本轮。
            ctx.turns.abandon(turn, reason="cancelled_during_prepare")
            return _cancelled_receipt(
                turn=turn, message=message, topic_id=topic_id, prepare_id=prepare_id
            )
        if outcome.rejected:
            # 预检之后的竞态（刚被删 / 被别的轮次抢走）：丢弃预留 + 结构化拒绝，绝不入队
            ctx.turns.abandon(turn, reason="attachment_not_ready")
            raise _attachment_failure(
                outcome.rejected,
                code=_rejection_code(outcome),
                receipt=_receipt_of(outcome),
            )
        # 附件真的就绪了才放行（按预留顺序入队；TURN_START 由 worker 真正开跑时发）
        # F04：把**真实绑定**的附件记在轮次上 —— 同身份重试（去重命中）时必须拿得到
        # 原请求的绑定结果，不能重新绑定、也不能凭空推断。
        turn.bound_attachment_ids = list(outcome.bound)
        ctx.turns.activate(turn)
        # 阶段三：把**程序验证过**的互动绑定写进 TurnContext（Lead 的接线读取它选择
        # 模式规则 / 板面上下文 / 工具可见性；板面工具只认 runtime 里的可信上下文）。
        # activate 之后到下一个 await 之间不会让 worker 跑起来，因此这里写入是安全的。
        if interactive_binding is not None and interactive_binding["mode"] == "interactive":
            from agent.interactive import submission as interactive_submission

            turn.mode = "interactive"
            turn.board_id = interactive_binding["boardId"]
            turn.board_submission_id = interactive_binding["submissionId"]
            turn.board_topic_id = interactive_binding["topicId"]
            turn.board_resume = bool(interactive_binding["resume"])
            turn.board_intent_ids = tuple(interactive_binding["intentIds"])
            turn.board_resolved_question_ids = tuple(
                interactive_binding["resolvedQuestionIds"]
            )
            turn.board_attempt = int(interactive_binding["attempt"])
            if interactive_binding["submissionId"]:
                try:
                    # 自动续作 / 显式续作的绑定：重启后仍能把这次对话接到原提交。
                    interactive_submission.bind_submission_turn(
                        ctx.conn,
                        submission_id=interactive_binding["submissionId"],
                        turn_id=turn.turn_id,
                        resume_state={
                            "topicId": interactive_binding["topicId"],
                            "kind": "resume",
                            "attempt": int(interactive_binding["attempt"]),
                        },
                    )
                except Exception:  # noqa: BLE001 - 绑定失败不推翻已受理的轮次
                    logger.warning("绑定聊天续作到提交失败", exc_info=True)
        response = {
            "ok": True,
            "accepted": True,
            "cancelled": False,
            "turn_id": turn.turn_id,
            "status": turn.status,
            "message": message,
            "topic_id": topic_id,
            "receipt": ctx.turns.acceptance_facts(turn),
            # 实际绑定回执（§1.2）：前端以它为准更新界面，未绑定不得显示为「已带上」
            **outcome.as_receipt(),
            "attachments": [attachments.payload(a, check=False) for a in outcome],
        }
        if interactive_binding is not None and interactive_binding["mode"] == "interactive":
            # 只增字段：前端据此显示这次消息属于哪个板面 / 是否续作；普通模式不出现。
            response.update(
                {
                    "mode": "interactive",
                    "board_id": interactive_binding["boardId"],
                    "submission_id": interactive_binding["submissionId"],
                    "resume": bool(interactive_binding["resume"]),
                    "attempt": int(interactive_binding["attempt"]),
                }
            )
        return response

    @app.get("/api/turns/by-request/{client_request_id}")
    async def turn_by_request(client_request_id: str) -> dict:
        """按发送请求身份查证（契约 5）。

        200：该请求在本进程中绑定过一轮（含终态 —— 这正是「回执丢了」之后
        查权威记录的入口）；404：本进程没有该请求的记录（包括进程重启），
        客户端必须呈现「无法确认」，而不是当成「未发送」。
        """
        ctx_found = ctx.turns.lookup_request(client_request_id)
        if ctx_found is None:
            return JSONResponse(status_code=404, content={"ok": False, "unknown": True})
        # F04：查证端点给出与 start_turn 去重分支**同一份**受理事实（前后端口径一致）。
        facts = ctx.turns.acceptance_facts(ctx_found, deduped=True)
        return {
            "ok": True,
            "accepted": facts["accepted"],
            "cancelled": facts["cancelled"],
            "turn_id": ctx_found.turn_id,
            "status": ctx_found.status,
            "request_id": ctx_found.request_id,
            "message": ctx_found.message,
            "topic_id": ctx_found.current_topic
            if ctx_found.current_topic is not None
            else ctx_found.initial_topic,
            "bound_attachment_ids": list(facts["attachment_ids"]),
            "receipt": facts,
        }

    @app.post("/api/turns/cancel")
    async def cancel_turn() -> dict:
        """取消当前 active 主 turn（single-flight：唯一目标）。"""
        cancelled = ctx.turns.cancel_active()
        active = ctx.turns.active
        return {
            "ok": cancelled,
            "cancelled": cancelled,
            "turn_id": active.turn_id if active is not None else None,
        }

    @app.get("/api/turns/queue")
    async def turn_queue() -> dict:
        """权威的队列快照（运行中 + 排队中 + revision）。

        SSE 事件流是「增量」；一旦客户端察觉到事件流可能不完整
        （收到 RESYNC），就用这个接口重新取一次权威状态，而不是猜。
        与 SSE 的 TURN_QUEUE 同源（同一个 snapshot()），所以两者可以互相校正。
        """
        return ctx.turns.snapshot()

    @app.get("/api/dev/tasks")
    async def dev_tasks() -> dict:
        """开发任务列表（状态来自工作区本身，不是界面的记忆）。

        「有未完成的任务」入口用它：刷新、重启、断线之后任务都还在，
        不会再出现「模型说要继续开发，界面上却找不到那个任务」。

        已放弃的任务**仍然出现在这里**（带 `abandoned: true`）：这是事实清单；
        「未完成」是界面按 `!submitted && !abandoned` 过滤出来的视图。
        """
        return {
            "tasks": [
                _dev_task_row(ctx.dev_workspaces, task)
                for task in ctx.dev_workspaces.list_tasks()
            ]
        }

    @app.post("/api/dev/tasks/{task_id}/abandon")
    async def abandon_dev_task(task_id: str) -> dict:
        """放弃一项没做完的开发任务（终态，幂等）。

        语义边界（见 _ABANDON-CONTRACT.md 第 1 章）：放弃**不**删记录、不删工作区
        文件、不删已注册工具；它只结束这项开发并收回该任务的执行授权。

        **顺序**（契约 v2 第 C 章，不许调换）：
        1. 先把放弃终态**可靠落盘**（`abandon()` 内部是事务式的：先严格收回长期授权，
           再严格写 `state.json` 并回读校验）；
        2. 只有落盘成功，才去作废这个任务的未决审批。

        为什么不是「先作废审批再标放弃」：作废是**不可逆**的（等待方立刻收到 cancelled），
        如果先作废、随后保存失败，就会出现「确认已经作废、任务却还在」的部分完成状态，
        用户看到的是「失败、请重试」，而他刚点掉的确认已经回不来了。反过来的失败代价小得多：
        任务仍是未完成、卡片还在、重试即可收敛。

        保存失败（`persist_failed`）时**一个审批都不作废**、任务行原样返回（仍是未放弃），
        界面保留条目、就地显示原因、允许重试；这保证不会出现「内存已放弃、磁盘未放弃」
        却报成功的状态。

        被拒绝（正在执行 / 已提交）时**零状态改动**：不标放弃、不收回授权、
        不作废审批、不停任何东西。这个接口**绝不**调用 turn 取消 —— 那会误停用户
        别的任务；没有「只停止这一个任务」的能力就如实说明（can_stop=false）。
        """
        readiness = ctx.dev_workspaces.abandon_readiness(task_id)
        if readiness["status"] == "not_found":
            raise HTTPException(status_code=404, detail=readiness["message"])
        if not readiness["allowed"]:
            # 拒绝路径：读一次当前状态行即可，一个字段都不改。
            task = ctx.dev_workspaces.task(task_id)
            return {
                "ok": False,
                "status": readiness["status"],
                "message": readiness["message"],
                "revoked": False,
                "invalidated_approvals": 0,
                "can_stop": bool(readiness["can_stop"]),
                "persisted": False,
                "task": _dev_task_row(ctx.dev_workspaces, task) if task else None,
            }

        # 1) 先把终态可靠落盘（失败则内存与磁盘一致地保持「未放弃」）
        result = ctx.dev_workspaces.abandon(task_id)
        task = ctx.dev_workspaces.task(task_id)
        if not result.get("ok"):
            return {
                "ok": False,
                "status": str(result.get("status") or "persist_failed"),
                "message": str(result.get("message") or "这次没能放弃：状态没能保存，请重试。"),
                # 如实反映**已经落盘**的那部分（例如长期授权已收回）
                "revoked": bool(result.get("revoked")),
                "invalidated_approvals": 0,
                "can_stop": bool(readiness["can_stop"]),
                "persisted": bool(result.get("persisted", False)),
                "task": _dev_task_row(ctx.dev_workspaces, task) if task else None,
            }

        # 2) 落盘成功之后才作废未决审批（test_execution / tool_create / credential_grant）。
        #    已经放弃过（幂等重复）也要走这一步：上次可能在作废之前就中断了，重试要能收敛。
        invalidated = ctx.approvals.invalidate_for_task(task_id)
        return {
            "ok": True,
            "status": str(result.get("status") or "abandoned"),
            "message": str(result.get("message") or "已放弃这个开发任务。"),
            "revoked": bool(result.get("revoked")),
            "invalidated_approvals": int(invalidated),
            "can_stop": bool(readiness["can_stop"]),
            "persisted": True,
            "task": _dev_task_row(ctx.dev_workspaces, task) if task else None,
        }

    @app.get("/api/dev/authorizations")
    async def dev_authorizations() -> dict:
        """当前的执行授权**范围**：用户要看得到自己同意过什么。

        授权不是一句「已允许」：它绑在（能力策略指纹 + 执行环境）上，范围包括
        能力、目录、网络与凭据引用。这里把它们如实列出来。
        """
        rows = ctx.dev_workspaces.authorizations()
        for row in rows:
            definition = ctx.dev_workspaces.read_definition(row["task_id"])
            row["tool_name"] = getattr(definition, "name", None)
        return {"authorizations": rows}

    @app.post("/api/dev/authorizations/{task_id}/revoke")
    async def revoke_dev_authorization(task_id: str) -> dict:
        """收回某个开发任务的执行授权：下一次测试会重新征求确认。"""
        return {"revoked": ctx.dev_workspaces.revoke_test_authorization(task_id)}

    @app.get("/api/runtime/state")
    async def runtime_state() -> dict:
        """RESYNC 之后要恢复的**全部**权威状态（Turn 队列之外还有别的）。

        事件流只能表达增量。任何「丢一次事件就会让界面永久停在错误状态」的东西，
        都必须能从服务端重新查出来：

        * `turn_queue`：运行中 / 排队的 Turn（含 revision，供前端做新旧比较）；
        * `approvals`：仍在等待用户决定的审批（断线错过的 APPROVAL_REQUIRED）；
        * `interrupted_turns`：上一个进程结束时**已经被接受、但没有执行完**的
          用户消息（排队中就退出、或执行到一半退出）。它们不会被自动重放，
          但也不能静默消失 —— 界面据此如实告诉用户，并提供「重发 / 知道了」。
        * `tasks`：仍在跑 / 仍在排队的独立任务（断线错过的 SUBAGENT_STATUS）。

        `instance_id` 与后端实例绑定：后端重启后 revision 会从头计数，
        前端据此判断「基准已经换了」，而不是把新实例的低 revision 当成旧状态。
        """
        return {
            "instance_id": instance_id,
            # R2 契约 §4.2(b)：权威位置快照（与 ANCHOR 事件同源）。前端 RESYNC /
            # 首次加载只允许从这里或 ANCHOR 事件建立位置事实。
            "anchor": _authoritative_anchor_snapshot(ctx),
            "revision": ctx.turns.snapshot()["revision"],
            "turn_queue": ctx.turns.snapshot(),
            "approvals": ctx.approvals.pending(),
            # 上一次进程结束时仍没人回答的审批：不恢复等待，只说清「那次操作没有执行」。
            "interrupted_approvals": ctx.approvals.interrupted(),
            # 上一次进程结束时没有被执行完的用户消息（见 storage/turn_journal.py）。
            "interrupted_turns": ctx.turn_journal.unfinished(),
            # 孤儿重发：被抢占过、但没有写成任何后继的记录。它们不在
            # interrupted_turns 里（已经算「处理过」），所以必须有这个出口 ——
            # 否则那条消息就永久消失了（契约 C3：孤立即记录不得永久隐藏）。
            "orphaned_turns": ctx.turn_journal.orphaned_claims(),
            "tasks": ctx.task_manager.snapshot(),
            # 工具执行的权威事实（活工具 + 最近结束的工具）：
            # TOOL_END 可能丢在失真区间里，但终态本身是服务器已经知道的事实，
            # 客户端据此把「运行中」的卡片恢复成真实的 success / failed / cancelled。
            # 只有服务器也确认不了（记录已回收 / 进程重启）时才轮到 unknown。
            "tools": ctx.tool_executions(),
            # 本轮已输出的执行叙事（模型文案 + 系统生成的调用摘要）：
            # 断线期间丢失的叙事在这里补齐，客户端按 narrative_id 去重。
            "narratives": ctx.active_turn_narratives(),
            # 结束事实（R4 S6）：RESYNC 时把「当前相关轮次」（运行 / 排队 / 刚取消 /
            # 上一个进程留下的未完成轮）的事实一并给前端，按 turn_id 合并。
            "turn_facts": _turn_facts_for(_current_turn_ids()),
            # R9-H4 §8：内部数据身份登记失败必须可见（不静默降级）。
            "internal_data_identity": _internal_data_identity_state(ctx),
        }

    @app.post("/api/turns/prepare/{prepare_id}/cancel")
    async def cancel_preparing(prepare_id: str) -> dict:
        """取消一个**准备中**的轮次（幂等；以服务端事实为准 —— plan §1.1）。

        三种事实，前端据此**如实**显示，不得在拿不到确认时提前宣称「已中止」：

        * `cancelled`：这一轮已被放弃 —— 不入队、不调用模型、不执行工具；
        * `already_started`：已经放行/开始 —— 前端必须走**既有停止流程**；
        * `unknown`：未知 / 已过期标识（幂等，不报错）。
        """
        # 返回形状是冻结契约（plan §1.1），只给这三种事实，不多塞字段
        state, turn_id = ctx.turns.cancel_prepare(prepare_id)
        if state == "cancelled":
            return {"ok": True, "cancelled": True, "turn_id": turn_id}
        if state == "already_started":
            return {"ok": True, "cancelled": False, "already_started": True, "turn_id": turn_id}
        return {"ok": True, "unknown": True}

    @app.post("/api/turns/{turn_id}/cancel")
    async def cancel_turn_by_id(turn_id: str) -> dict:
        """按 turn_id 取消 —— 运行中或仍在排队中的都可。"""
        ok = ctx.turns.cancel(turn_id)
        return {"ok": ok, "cancelled": ok, "turn_id": turn_id}

    # -- 未执行的用户消息（重启恢复）--------------------------------------
    # 语义：只留痕 + 用户决定，**不自动重放**。reason/time 都如实给，
    # 前端不需要也不可能「猜」出这条消息到底执行过没有。

    @app.post("/api/turns/{turn_id}/resend")
    async def resend_turn(request: Request, turn_id: str) -> dict:
        """把一条「被接受但没有执行」的消息按原话题重新提交。

        一次性 + **单事务**（契约 C3）：`claim_for_resend` 在同一个事务里完成
        「老记录 recovered_by/recovered_at + 新记录 + 关联」；抢不到（已经被处理过、
        或别的并发请求先抢到）就 409，任何一步失败整体回滚 —— 不会留下
        「老记录已处理、新记录没写成」的孤儿。

        新 turn_id 在事务之前就生成并传进去：关联（recovered_by）指向的必须是
        真正提交的那个 turn，而不是事后补写。
        """
        record = ctx.turn_journal.recoverable(turn_id)
        if record is None:
            raise HTTPException(
                status_code=409,
                detail="这一条不在「未执行」状态（可能已经执行完成或已经被处理过），不能重发",
            )
        # 统一提问（契约 §5）：重发会产生一条**新轮次**，待答期间同样必须被拦；
        # 检查放在这里（任何附件预检 / 预留 / claim 之前），被拦的重发不消费 claim。
        _question_gate = questions_service.active_gate(
            ctx.conn, instance_id=instance_id
        )
        if _question_gate is not None:
            raise _question_gate_error(_question_gate)
        # 附件（§1.2）：重发按**原来那一轮**的清单重新归属（retry_of_turn_id=原轮），
        # 所以原轮附件可以克隆复用。预检必须在 claim **之前**：被拒绝的重发不消费 claim。
        retry_ids = attachments.retry_attachment_ids(turn_id)
        # 程序轮（板面提交 / 意图续作）同样按原轮已落库的事实继承：重发也是重跑同一轮，
        # 不能把它降级成普通聊天（内部指令会变用户气泡、板面绑定全丢）。
        inherited_facts = None
        try:
            from agent.interactive import program_turn_retry as _program_retry

            inherited_facts = _program_retry.load_inherited_facts(ctx.conn, turn_id)
        except Exception:  # noqa: BLE001 - 继承失败不挡住普通重发
            inherited_facts = None
        if inherited_facts is not None and not inherited_facts.runtime_ok:
            raise HTTPException(status_code=409, detail=inherited_facts.reason)
        resend_message = (
            inherited_facts.content.strip()
            if inherited_facts is not None and inherited_facts.content.strip()
            else record["message"]
        )
        precheck = attachments.precheck_for_turn(
            attachment_ids=retry_ids,
            topic_id=record["topic_id"],
            retry_of_turn_id=turn_id,
        )
        if precheck:
            raise _attachment_failure(precheck)
        # R17 §2.1（P1-1 同路径）：重发也是一条真实受理 —— 它会跑 begin 的轮首补锚、
        # 内部片段落位与轮末推进。必须在受理这一刻冻结依据快照并交给 TurnManager；
        # 否则排队/准备期间用户手动导航后，重发轮 begin 会以实时 position_version
        # 做 CAS 把位置改回原轮话题并广播 ANCHOR（与 /api/turns 同一缺陷路径）。
        basis = _submission_basis(ctx)
        # R6 §1.1：先预留 + 准备，**claim 只在准备成功之后才消费** ——
        # 准备失败（附件没就绪 / 客户端断开）不能把这条「未执行」记录永久消耗掉。
        prepare_id = _prepare_id(request)
        turn = ctx.turns.reserve(
            resend_message,
            record["topic_id"],
            intent_id=basis["intent_id"],
            prepare_id=prepare_id,
            basis=basis,
        )
        if inherited_facts is not None:
            from agent.interactive import program_turn_retry as _program_retry

            _program_retry.apply_inherited_facts(
                turn, inherited_facts, topic_id=record["topic_id"]
            )
        #: 同 /api/turns：绑定内部 await 文件 I/O 期间的取消，只有同步判据看得见。
        cancel_evidence: list = []
        created_ids: list[str] = []
        try:
            outcome, cancelled = await _prepare_with_cancel(
                attachments.bind_for_turn(
                    turn_id=turn.turn_id,
                    message_id=None,
                    attachment_ids=retry_ids,
                    topic_id=record["topic_id"],
                    retry_of_turn_id=turn_id,
                    should_abort=lambda: bool(cancel_evidence) and cancel_evidence[0](),
                    created_ids=created_ids,
                ),
                turn=turn,
                prepare_id=prepare_id,
                request=request,
                evidence=cancel_evidence,
                created=created_ids,
            )
        except BaseException:
            ctx.turns.abandon(turn, reason="attachment_prepare_error")
            raise
        if cancelled or ctx.turns.prepare_was_cancelled(prepare_id):
            # 用户取消了这次重发：丢弃预留、**不消费 claim**（这条记录仍然可以再试），
            # 也绝不放行执行。
            ctx.turns.abandon(turn, reason="cancelled_during_prepare")
            return {
                "ok": True,
                "accepted": False,
                "cancelled": True,
                "turn_id": turn.turn_id,
                "prepare_id": prepare_id,
                "status": turn.status,
                "bound": [],
                "bound_attachment_ids": [],
                "rejected": [],
                "attachments": [],
                "reason": "cancelled_during_prepare",
                "receipt": ctx.turns.acceptance_facts(turn),
            }
        if outcome.rejected:
            # 预检之后的竞态：丢弃预留（从未入队）+ 结构化失败 —— claim 没被消费，用户还能再试。
            ctx.turns.abandon(turn, reason="attachment_not_ready")
            raise _attachment_failure(
                outcome.rejected,
                code=_rejection_code(outcome),
                receipt=_receipt_of(outcome),
            )
        # 主线的原子重发（契约 C3）：一个事务里完成「老记录 recovered_at + 后继行 +
        # recovered_by」。顺序与来源线一致：claim 只在准备成功之后才消费 —— 准备失败 /
        # 取消 / 被拒都不消费，这条「未执行」记录仍然可以再试。
        try:
            linked = ctx.turn_journal.claim_for_resend(turn_id, turn.turn_id, instance_id)
        except JournalWriteError as exc:
            # 事务整体回滚：老记录仍是可重发的，没有半截状态、没有孤儿。
            # 但这次重发**没有做成**，必须如实说，不能返回假 200。
            ctx.turns.abandon(turn, reason="resend_claim_failed")
            raise HTTPException(
                status_code=503,
                detail=f"重发未被执行：持久化失败（{exc}）",
            ) from exc
        if not linked:
            # 准备期间这条被别人抢走了：丢弃预留，如实 409（不入队、不消费）
            ctx.turns.abandon(turn, reason="resend_claim_lost")
            raise HTTPException(status_code=409, detail="这一条已经被处理过了")
        try:
            ctx.turns.activate(turn)
        except BaseException as exc:
            # F03：后继已经落库、但派发没有做成 —— 标成显式的可恢复失败（同一个
            # turn_id），恢复清单里能看到「重新执行」，绝不返回一个假的 200。
            from agent.trace.redact import redact_text

            reason = redact_text(f"重发未被执行：{exc}")[:500]
            ctx.turn_journal.mark_dispatch_failed(turn.turn_id, reason)
            raise HTTPException(
                status_code=503,
                detail=reason,
            ) from exc
        return {
            "ok": True,
            "recovered_turn_id": turn_id,
            "turn_id": turn.turn_id,
            "status": turn.status,
            # 重发同样要带回执：重试复用的克隆是**新 id**，前端以回执为准
            **outcome.as_receipt(),
            "attachments": [attachments.payload(a, check=False) for a in outcome],
        }

    @app.post("/api/turns/{turn_id}/dismiss")
    async def dismiss_turn(turn_id: str) -> dict:
        """用户选择「知道了」：不再提示，但记录与消息原文仍然保留（不删用户数据）。"""
        ok = ctx.turn_journal.dismiss(turn_id)
        if not ok:
            raise HTTPException(status_code=409, detail="这一条不在「未执行」状态")
        return {"ok": True, "dismissed": turn_id}

    # -- topic switch（待确认切换） ----------------------------------------
    #
    # Predictor 可以提建议，但不能自行移动用户：真正的切换由这两个动作决定。

    @app.post("/api/topic-switch/confirm")
    async def confirm_topic_switch() -> dict:
        # 已退役（契约 §2.4）：旧的「待确认切换」不再有第二条独立提交入口，
        # 话题变更统一走 /api/approvals/{id}/respond 的 topic_switch 申请。
        raise HTTPException(
            status_code=410,
            detail={
                "code": "topic_switch_legacy_retired",
                "message": (
                    "旧的待确认切换入口已退役：话题申请统一走 "
                    "/api/approvals/{id}/respond"
                ),
            },
        )

    @app.post("/api/topic-switch/reject")
    async def reject_topic_switch() -> dict:
        # 已退役（同上）：拒绝只属于统一审批弹窗里的 reject。
        raise HTTPException(
            status_code=410,
            detail={
                "code": "topic_switch_legacy_retired",
                "message": (
                    "旧的待确认切换入口已退役：话题申请统一走 "
                    "/api/approvals/{id}/respond"
                ),
            },
        )

    # -- agent trace (read-only debug) -------------------------------------

    @app.get("/api/traces")
    async def list_traces(limit: int = 50, offset: int = 0) -> dict:
        limit = max(1, min(int(limit), 200))
        offset = max(0, int(offset))
        return {
            "traces": ctx.trace_store.list(limit=limit, offset=offset),
            "total": ctx.trace_store.count(),
            "limit": limit,
            "offset": offset,
        }

    @app.get("/api/traces/{turn_id}")
    async def get_trace(turn_id: str) -> dict:
        trace = ctx.trace_store.get(turn_id)
        if trace is None:
            raise HTTPException(status_code=404, detail="trace not found")
        return trace

    @app.get("/api/settings/trace")
    async def get_trace_settings() -> dict:
        return {"enabled": ctx.trace_store.enabled}

    @app.put("/api/settings/trace")
    async def update_trace_settings(body: dict) -> dict:
        enabled = bool(body.get("enabled", True))
        ctx.settings_store.set("trace.enabled", "true" if enabled else "false")
        ctx.trace_store.enabled = enabled
        return {"enabled": enabled}

    # -- graph -------------------------------------------------------------

    def _current_turn_ids() -> list[str]:
        """「当前相关轮次」：运行中 + 排队中 + 刚取消 + 上个进程留下的未完成轮。

        只按权威来源取 id（queue 快照 / 台账），不扫全表。
        """
        snapshot = ctx.turns.snapshot()
        ids: list[str] = []
        running = snapshot.get("running") or {}
        if running.get("turn_id"):
            ids.append(str(running["turn_id"]))
        ids.extend(str(item.get("turn_id") or "") for item in snapshot.get("queued") or [])
        ids.extend(str(item.get("turn_id") or "") for item in snapshot.get("cancelled") or [])
        ids.extend(str(row.get("turn_id") or "") for row in ctx.turn_journal.unfinished())
        return ids

    def _internal_data_identity_state(ctx) -> dict:
        """内部数据身份登记诊断：失败可见，不把读取失败当“没有登记”。"""
        store = getattr(ctx, "internal_data_identity", None)
        health: dict = {}
        get_health = getattr(store, "health", None)
        if callable(get_health):
            try:
                health = dict(get_health() or {})
            except Exception as exc:  # noqa: BLE001 - 诊断失败也只如实返回
                health = {
                    "ready": False,
                    "last_error": type(exc).__name__ + ": " + str(exc),
                }
        return {
            "error": getattr(ctx, "internal_data_identity_error", None),
            "health": health,
        }

    def _turn_facts_for(turn_ids) -> list[dict]:
        """这一页 / 当前相关轮次的结束事实（R4 S6）：**一次批量查询**，绝不 N+1。

        * 只给台账里**确实有事实**的轮次：旧记录（迁移前三列全 NULL）不出现 ——
          不伪造成 none / 假原因；没有任何事实时就是空数组。
        * 顺序 = 调用方给的顺序（前端按 turn_id 合并，顺序只影响可读性）。
        * 台账读不出来只记日志：历史接口照常返回（不能因为旁路台账挂掉）。
        """
        wanted: list[str] = []
        seen: set[str] = set()
        for item in turn_ids:
            value = str(item or "").strip()
            if value and value not in seen:
                seen.add(value)
                wanted.append(value)
        if not wanted:
            return []
        try:
            rows = ctx.turn_journal.facts(wanted)
        except Exception as exc:  # noqa: BLE001 - 台账读不出来不能影响历史接口
            logger.warning("结束事实读台账失败（历史照常返回）：%s", redact_text(str(exc)))
            return []
        out: list[dict] = []
        for turn_id in wanted:
            row = (rows or {}).get(turn_id)
            if not row:
                continue
            # 冻结契约 K3 / R6（读路径归一）：与 TurnJournal.facts 调**同一份**投影，
            # 不再在这里另写一套 —— 两份口径分叉正是「重发成功后刷新仍透出 resend」
            # 的根因（这份镜像以前无条件给 interrupted 补 resend，连已领取 / 通知轮也补）。
            # 幂等：facts() 已经投影过一次，这里再投影一次结果不变；journal 行不改写。
            actions = project_terminal_actions(
                str(row.get("status") or ""),
                [str(a) for a in (row.get("actions") or [])],
                notify=bool(row.get("notify")),
                recovered_at=row.get("recovered_at"),
            )
            if not any(
                (row.get("reason_code"), row.get("reason"), row.get("stopped_by"), actions)
            ):
                continue  # 旧记录：没有事实就不带这一条（不给假原因）
            out.append(
                {
                    "turn_id": str(row.get("turn_id") or turn_id),
                    "status": row.get("status"),
                    "reason_code": row.get("reason_code"),
                    "reason": row.get("reason"),
                    "stopped_by": row.get("stopped_by"),
                    "actions": actions,
                }
            )
        return out

    def _attach_card_refs(messages: list[dict]) -> list[dict]:
        """给一页消息补上轻量卡片引用摘要（R29）。

        只带真实引用 ID 与显示所需字段（卡名 / 版本 / 可用性），不带文件本体或存储路径；
        读取失败只记日志，历史照常返回。来源：interactive/card_references.py 的同一份服务。
        """
        if not messages:
            return messages
        try:
            from agent.interactive import card_references

            by_message = card_references.message_ref_summaries(
                ctx.conn, [str(item.get("id") or "") for item in messages]
            )
        except Exception as exc:  # noqa: BLE001 - 引用摘要失败不能影响历史返回
            logger.warning("card ref decoration failed: %s", redact_text(str(exc)))
            return messages
        if not by_message:
            return messages
        enriched: list[dict] = []
        for message in messages:
            refs = by_message.get(str(message.get("id") or ""))
            if not refs:
                enriched.append(message)
                continue
            updated = dict(message)
            updated["cardRefs"] = refs
            enriched.append(updated)
        return enriched

    def _history_page_with_attachments(page: dict, *, topic_id: str | None = None) -> dict:
        """给一页历史消息补上附件（问题 5：刷新 / 重进历史后附件行必须还在）。

        * 形状与实时发送路径**完全一致**：就是 attachments.payload()，前端 session.ts
          用同一个 toAttachmentRef 收敛，不需要第二套解析；
        * 整页一次批量查询（services/attachments.payloads_for_messages），不做 N+1；
        * 状态是**现在的事实**（payload(check=True)）：missing / changed / failed 在重新
          打开历史时如实呈现，而不是发送时写死的旧状态（契约 §1.6）；
        * 没有附件的消息不带这个字段（与实时路径 ...(refs.length ? {attachments} : {}) 一致），
          分页字段与 before 游标原样不动。
        """
        messages = page.get("messages") or []
        enriched = messages
        by_message = attachments.payloads_for_messages(messages)
        if by_message:
            enriched = []
            for message in messages:
                items = by_message.get(str(message.get("id") or ""))
                if items:
                    updated = dict(message)
                    updated["attachments"] = items
                    enriched.append(updated)
                else:
                    enriched.append(message)
        # 互动意图执行记录（R2 契约 §三）：服务端按真实记录派生展示就绪对象，
        # 前端只按 content_type / intent_execution 渲染，不再按文本前缀猜。
        # 旧消息（没有元数据）原样返回；派生失败只降级成 unknown，不隐藏消息。
        try:
            from agent.interactive import records as intent_records

            enriched = intent_records.decorate_messages(
                ctx.conn, enriched, topic_id=topic_id
            )
        except Exception as exc:  # noqa: BLE001 - 展示派生失败不能影响历史返回
            logger.warning("intent execution decoration failed: %s", redact_text(str(exc)))
        # R29：卡片引用摘要（只加 cardRefs，不改既有字段）
        enriched = _attach_card_refs(enriched)
        # QIO 0.38 #15：媒体读取事实（与 MESSAGE_FACTS_CHANGED 事件**同一份**投影）——
        # 刷新 / 重进历史后附件行仍说得出「图片已送达 / 视频抽样了哪几帧 / 为什么没送出」。
        try:
            from agent.interactive import message_media_facts

            enriched = message_media_facts.decorate_messages(ctx.conn, enriched)
        except Exception as exc:  # noqa: BLE001 - 展示装饰失败不能影响历史返回
            logger.warning("media facts decoration failed: %s", redact_text(str(exc)))
        # 结束事实（R4 S6）：刷新 / 换设备后失败轮仍要说得出为什么、还有哪些操作。
        # 只查这一页涉及的轮次（一次批量），旧记录没有事实就不出现。
        return {
            **page,
            "messages": enriched,
            "turn_facts": _turn_facts_for(
                str(message.get("turn_id") or "") for message in messages
            ),
        }

    @app.get("/api/session/context")
    async def session_context(limit: int | None = None) -> dict:
        topic_id = ctx.current_topic()
        node = ctx.topics.nodes.get_topic(topic_id)
        # 首次只给最近一页（默认 200 条）：不再随历史长度线性增长
        page = _history_page_with_attachments(
            ctx.session_messages_page(topic_id, limit=limit or SESSION_PAGE_DEFAULT_LIMIT),
            topic_id=topic_id,
        )
        return {
            "topic_id": topic_id,
            "topic_name": node.name if node else topic_id,
            "anchor_fragment": ctx.anchor_fragment_info(),
            "messages": page["messages"],
            # 这一页涉及的轮次结束事实（R4 S6：失败轮的原因 / 可用操作，刷新后仍在）
            "turn_facts": page["turn_facts"],
            # 这一页涉及的工具调用（预览；全文走 /api/tool-records/{id}）
            "tool_records": page["tool_records"],
            "has_more": page["has_more"],
            "next_before": page["next_before"],
        }

    @app.get("/api/session/messages")
    async def session_messages_before(
        topic_id: str | None = None, before: str | None = None, limit: int | None = None
    ) -> dict:
        """更早的一页历史（用户向上读时按需加载）。

        每条消息同样带上 attachments（问题 5）：翻页翻到的历史附件也要能打开 / 重新定位。
        """
        target = topic_id or ctx.current_topic()
        page = _history_page_with_attachments(
            ctx.session_messages_page(
                target, limit=limit or SESSION_PAGE_DEFAULT_LIMIT, before=before
            ),
            topic_id=target,
        )
        return {"topic_id": target, **page}

    @app.get("/api/tool-records/{record_id}")
    async def tool_record(record_id: str) -> dict:
        """按 id 取一次工具调用的全文（参数 + 输出）。

        工具调用历史只服务用户复盘：不进上下文、不进摘要、不进检索索引。
        记录不存在返回 404；输出被保留期清掉时记录仍在（output_missing=1）。
        """
        from agent.storage.tool_records import get_record

        record = get_record(ctx.conn, record_id)
        if record is None:
            raise HTTPException(status_code=404, detail="tool record not found")
        return record

    @app.delete("/api/tool-records/{record_id}")
    async def delete_tool_record(record_id: str) -> dict:
        """删掉一条工具调用历史（用户主动，不可撤销）。

        只删 `tool_records`（用户能回看的完整历史）；`tool_calls` / `turn_traces`
        是审计记录，是否记录由 `trace.enabled` 决定 —— 见 storage/tool_records.py。
        """
        from agent.storage.tool_records import delete_record

        if not delete_record(ctx.conn, record_id):
            raise HTTPException(status_code=404, detail="tool record not found")
        return {"ok": True, "deleted": record_id}

    @app.delete("/api/tool-records")
    async def clear_tool_records(
        topic_id: str | None = None, older_than_days: int | None = None
    ) -> dict:
        """清空工具调用历史（默认全部；也可只清某个话题 / 只清 N 天前的）。

        审计表不在这个动作的范围里：用户删的是「自己能回看的完整记录」。
        """
        from agent.storage.tool_records import delete_records

        deleted = delete_records(
            ctx.conn, topic_id=topic_id, older_than_days=older_than_days
        )
        return {"ok": True, "deleted": deleted, "scope": "tool_records"}

    @app.get("/api/graph/topics")
    async def list_topics() -> dict:
        fingerprints = ctx.topics.list_with_fingerprints()
        return {
            "topics": [
                {
                    "topic_id": f.topic_id,
                    "title": f.title,
                    "keywords": f.keywords,
                    "fragment_count": f.fragment_count,
                    "last_activity": f.last_activity,
                    "summary_preview": f.summary_preview,
                    "ended": _topic_ended(ctx, f.topic_id),
                }
                for f in fingerprints
            ]
        }

    @app.post("/api/graph/topics/{topic_id}/end")
    async def end_topic(topic_id: str, body: dict | None = None) -> dict:
        """标记话题已结束：离开星球主视图，进「已结束」分组，记忆仍可搜到。"""
        reason = str((body or {}).get("reason") or "user_confirmed")
        try:
            node = ctx.topics.nodes.mark_topic_ended(topic_id, reason=reason)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="topic not found") from exc
        return {"ok": True, "topic_id": node.id, "ended": True}

    @app.post("/api/graph/topics/{topic_id}/resume")
    async def resume_topic(topic_id: str) -> dict:
        try:
            node = ctx.topics.nodes.resume_topic(topic_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="topic not found") from exc
        return {"ok": True, "topic_id": node.id, "ended": False}

    @app.get("/api/graph/topics/{topic_id}")
    async def topic_detail(topic_id: str) -> dict:
        node = ctx.topics.nodes.get_topic(topic_id)
        if node is None:
            raise HTTPException(status_code=404, detail="topic not found")
        # 第二层（Topic Detail）：只给目录与计数，不内联任何 Message 原文。
        # 原文属于第三层，由 /api/fragments/{id}/messages 按需分页读取。
        fragment_rows = ctx.conn.execute(
            "SELECT f.id AS fragment_id, f.summary, f.closed_at, f.created_at, "
            "       (SELECT COUNT(*) FROM messages m WHERE m.fragment_id = f.id) AS message_count "
            "FROM fragments f WHERE f.topic_id = ? ORDER BY f.created_at",
            (topic_id,),
        ).fetchall()
        fragment_payloads = [
            {
                "fragment_id": row["fragment_id"],
                "summary": row["summary"],
                "closed_at": row["closed_at"],
                "created_at": row["created_at"],
                "message_count": int(row["message_count"] or 0),
            }
            for row in fragment_rows
        ]
        entities = ctx.conn.execute(
            "SELECT n.id, n.name FROM edges e JOIN nodes n ON n.id = e.dst "
            "WHERE e.src = ? AND e.type = 'mention' ORDER BY e.weight DESC",
            (topic_id,),
        ).fetchall()
        knowledge = ctx.conn.execute(
            "SELECT id, category, state, content, confidence, updated_at FROM knowledge "
            "WHERE topic_id = ? ORDER BY updated_at DESC",
            (topic_id,),
        ).fetchall()
        # 目录层的补充信息：一句摘要 / 关键词 / 最近活动 / 真实消息数。
        # 全部来自已有数据，取不到就是 None 或空，不编造、不内联原文。
        latest = ctx.conn.execute(
            "SELECT summary FROM fragments WHERE topic_id = ? "
            "AND summary IS NOT NULL AND summary <> '' "
            "ORDER BY created_at DESC LIMIT 1",
            (topic_id,),
        ).fetchone()
        keyword_counter: Counter[str] = Counter()
        for row in ctx.conn.execute(
            "SELECT keywords FROM memory_index WHERE topic_id = ? ORDER BY created_at DESC",
            (topic_id,),
        ).fetchall():
            try:
                indexed = json.loads(row["keywords"] or "[]")
            except ValueError:
                continue
            if isinstance(indexed, list):
                keyword_counter.update(
                    str(item).strip() for item in indexed if str(item).strip()
                )
        activity = ctx.conn.execute(
            "SELECT MAX(m.created_at) AS last_activity, COUNT(*) AS message_count "
            "FROM messages m JOIN fragments f ON f.id = m.fragment_id "
            "WHERE f.topic_id = ?",
            (topic_id,),
        ).fetchone()
        return {
            "topic_id": topic_id,
            "name": node.name,
            "summary": _first_sentence(latest["summary"]) if latest else None,
            "keywords": [kw for kw, _ in keyword_counter.most_common(12)],
            "last_activity": activity["last_activity"] if activity else None,
            "message_count": int(activity["message_count"] or 0) if activity else 0,
            "fragments": fragment_payloads,
            "entities": [dict(e) for e in entities],
            "knowledge": [dict(k) for k in knowledge],
        }

    @app.get("/api/graph/positions")
    async def graph_positions() -> dict:
        return {"topics": assign_positions(ctx.conn)}

    # -- planet（长期话题的浏览景观） --------------------------------------
    #
    # 三层接口的第一层与第三层：
    #   GET  /api/planet/overview          有哪些话题可以展示（轻量，无原文）
    #   POST /api/planet/browse            接下来该展示哪一批（游标可前进可后退）
    #   GET  /api/fragments/{id}/messages  真正展开某段历史时才按页取原文
    # 星球不返回「所有话题 × 所有片段 × 所有消息」，也不在前端洗牌。

    @app.get("/api/planet/overview")
    async def planet_overview() -> dict:
        topics = ctx.planet.overview()
        return {
            "topics": [
                {
                    "topic_id": t.topic_id,
                    "title": t.title,
                    "fragment_count": t.fragment_count,
                    "last_activity": t.last_activity,
                    "summary_preview": t.summary_preview,
                    "visual_seed": t.visual_seed,
                }
                for t in topics
            ],
            # 已结束分组：主视图放不下的「旧话题」在这里，搜索与记忆检索仍然可达。
            "ended_topics": [
                {
                    "topic_id": t.topic_id,
                    "title": t.title,
                    "fragment_count": t.fragment_count,
                    "last_activity": t.last_activity,
                    "summary_preview": t.summary_preview,
                    "visual_seed": t.visual_seed,
                }
                for t in ctx.planet.ended_overview()
            ],
            "total": len(topics),
            "visible_capacity": VISIBLE_CAPACITY,
        }

    @app.post("/api/planet/browse")
    async def planet_browse(body: dict) -> dict:
        direction = str(body.get("direction") or "forward")
        if direction not in ("forward", "backward"):
            raise HTTPException(status_code=400, detail="invalid direction")
        raw_count = body.get("count", VISIBLE_CAPACITY)
        try:
            count = int(raw_count)
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="invalid count") from None
        exclude = body.get("exclude") or []
        if not isinstance(exclude, list):
            raise HTTPException(status_code=400, detail="invalid exclude")
        cursor = body.get("cursor")
        raw_seed = body.get("seed")
        try:
            seed = int(raw_seed) if raw_seed is not None else None
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="invalid seed") from None
        return PlanetBrowseService(ctx.conn).browse(
            cursor=str(cursor) if cursor else None,
            direction=direction,
            count=count,
            exclude=[str(item) for item in exclude],
            current_topic_id=body.get("current_topic_id") or None,
            seed=seed,
        )

    @app.get("/api/fragments/{fragment_id}/messages")
    async def fragment_messages(
        fragment_id: str, offset: int = 0, limit: int = 50, card_id: str | None = None
    ) -> dict:
        fragment = ctx.fragments.get(fragment_id)
        if fragment is None:
            raise HTTPException(status_code=404, detail="fragment not found")
        offset = max(0, int(offset))
        limit = max(1, min(int(limit), 200))
        wanted_card = str(card_id or "").strip()
        if wanted_card:
            # R29：按真实卡片筛整个片段的分页（SQL 过滤，不筛当前缓存页）。
            # 只认 active 关联；历史归档仍在，删卡后可读。
            rows = ctx.conn.execute(
                "SELECT m.id, m.role, m.content, m.content_type, m.created_at, m.raw, m.turn_id "
                "FROM messages m WHERE m.fragment_id = ? AND EXISTS ("
                "  SELECT 1 FROM interactive_message_card_refs r"
                "  JOIN interactive_card_archives a ON a.id = r.archive_id"
                "  WHERE r.message_id = m.id AND r.state = 'active' AND a.card_id = ?"
                ") ORDER BY m.created_at, m.id LIMIT ? OFFSET ?",
                (fragment_id, wanted_card, limit, offset),
            ).fetchall()
            total = int(
                ctx.conn.execute(
                    "SELECT COUNT(*) AS n FROM messages m WHERE m.fragment_id = ? AND EXISTS ("
                    "  SELECT 1 FROM interactive_message_card_refs r"
                    "  JOIN interactive_card_archives a ON a.id = r.archive_id"
                    "  WHERE r.message_id = m.id AND r.state = 'active' AND a.card_id = ?"
                    ")",
                    (fragment_id, wanted_card),
                ).fetchone()["n"]
            )
        else:
            rows = ctx.conn.execute(
                "SELECT id, role, content, content_type, created_at, raw, turn_id FROM messages "
                "WHERE fragment_id = ? ORDER BY created_at, id LIMIT ? OFFSET ?",
                (fragment_id, limit, offset),
            ).fetchall()
            total = ctx.fragments.message_count(fragment_id)
        messages = [dict(row) for row in rows]
        # 互动意图执行记录（R2 契约 §三）：这条通道同样给展示就绪对象；
        # raw 是派生输入，不新增到响应表面（保持既有字段集合，只加 intent_execution）。
        try:
            from agent.interactive import records as intent_records

            messages = intent_records.decorate_messages(
                ctx.conn, messages, topic_id=fragment.topic_id
            )
        except Exception as exc:  # noqa: BLE001 - 展示派生失败不能影响历史返回
            logger.warning("intent execution decoration failed: %s", redact_text(str(exc)))
        # R29：卡片引用摘要（真实引用 ID + 卡名 + 版本 + 可用性）
        messages = _attach_card_refs(messages)
        # QIO 0.38 #15：这条通道同样给媒体读取事实（与历史页 / 实时事件同一形状）。
        try:
            from agent.interactive import message_media_facts

            messages = message_media_facts.decorate_messages(ctx.conn, messages)
        except Exception as exc:  # noqa: BLE001 - 展示装饰失败不能影响历史返回
            logger.warning("media facts decoration failed: %s", redact_text(str(exc)))
        for message in messages:
            message.pop("raw", None)
        return {
            "fragment_id": fragment_id,
            "topic_id": fragment.topic_id,
            "messages": messages,
            "total": total,
            "offset": offset,
            "limit": limit,
            "filter": {"cardId": wanted_card or None},
        }

    # -- onboarding（首次引导 / 欢迎页）----------------------------------

    def _onboarding():
        from agent.services.onboarding import OnboardingService

        return OnboardingService(ctx.conn, app.version, main_credential=ctx.resolve_main_ref)

    @app.get("/api/onboarding/status")
    async def onboarding_status() -> dict:
        return _onboarding().status().to_dict()

    @app.post("/api/onboarding/seen")
    async def onboarding_seen() -> dict:
        """向导打开即记「本版本已展示过欢迎页」——保证每个版本只强制展开一次。"""
        return _onboarding().mark_seen().to_dict()

    @app.post("/api/onboarding/profile")
    async def onboarding_profile(body: dict) -> dict:
        """（v1 兼容入口）逐步落库；v2 的核对清单走 /api/onboarding/submit。"""
        try:
            return _onboarding().save_profile(
                name=str(body.get("name", "")),
                intro=str(body.get("intro", "")),
                tags=body.get("tags") or [],
                style=str(body.get("style", "")),
                goals=body.get("goals") or [],
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/onboarding/complete")
    async def onboarding_complete() -> dict:
        return _onboarding().complete().to_dict()

    @app.post("/api/onboarding/submit")
    async def onboarding_submit(body: dict) -> dict:
        """核对清单确认后的一次性写入：用户填的直接生效，模型推测的等确认。"""
        try:
            return _onboarding().submit(body)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/onboarding/followups")
    async def onboarding_followups(body: dict) -> dict:
        """按用户自己的描述现问一到两个追问；没有可用模型时返回空列表。"""
        from agent.services.followups import suggest_follow_ups

        description = str(body.get("description") or "").strip()
        if not description:
            return {"questions": []}
        adapter = await ctx.build_adapter()
        if adapter is None:
            return {"questions": []}
        questions, _error = await suggest_follow_ups(adapter, description)
        return {"questions": questions}

    @app.post("/api/onboarding/hint")
    async def onboarding_hint(body: dict) -> dict:
        return _onboarding().set_hint_dismissed(bool(body.get("dismissed", False))).to_dict()

    # -- knowledge management --------------------------------------------

    @app.get("/api/knowledge")
    async def list_knowledge(
        category: str | None = None,
        state: str | None = None,
        q: str | None = None,
        unresolved: bool | None = None,
    ) -> dict:
        from agent.knowledge.lifecycle import KnowledgeService

        ks = KnowledgeService(ctx.conn)
        items = ks.list_items(category=category, state=state, q=q)
        out = []
        for it in items:
            payload = _knowledge_payload(ctx, it)
            # M02：旧的无归属条目要保持 active 但「待处理」，管理界面要能单独筛出来
            if unresolved is not None and payload["scope_unresolved"] is not unresolved:
                continue
            out.append(payload)
        return {"knowledge": out}

    @app.post("/api/knowledge")
    async def create_knowledge(body: dict) -> dict:
        from agent.knowledge.lifecycle import CATEGORIES, KnowledgeService

        category = str(body.get("category") or "").strip()
        content = str(body.get("content") or "").strip()
        if category not in CATEGORIES:
            raise HTTPException(status_code=400, detail=f"unknown category: {category}")
        if not content:
            raise HTTPException(status_code=400, detail="content required")
        topic_id = body.get("topic_id") or None
        ks = KnowledgeService(ctx.conn)
        try:
            item = ks.create(category=category, content=content, topic_id=topic_id)
            ks.submit(item.id)
            ks.verify(item.id, verified_by="user")
            active = ks.activate(item.id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"ok": True, "knowledge": _knowledge_payload(ctx, active)}

    @app.post("/api/knowledge/{knowledge_id}/verify")
    async def verify_knowledge(knowledge_id: str) -> dict:
        from agent.knowledge.lifecycle import KnowledgeService

        ks = KnowledgeService(ctx.conn)
        item = ks.get(knowledge_id)
        if item is None:
            raise HTTPException(status_code=404, detail="knowledge not found")
        if item.state.value != "pending_review":
            raise HTTPException(status_code=400, detail="only pending_review can be verified")
        try:
            ks.verify(knowledge_id, verified_by="user")
            active = ks.activate(knowledge_id)
        except (ValueError, PermissionError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"ok": True, "knowledge": {"id": active.id, "state": active.state.value}}

    @app.post("/api/knowledge/{knowledge_id}/reject")
    async def reject_knowledge(knowledge_id: str) -> dict:
        from agent.knowledge.lifecycle import KnowledgeService

        ks = KnowledgeService(ctx.conn)
        item = ks.get(knowledge_id)
        if item is None:
            raise HTTPException(status_code=404, detail="knowledge not found")
        if item.state.value != "pending_review":
            raise HTTPException(status_code=400, detail="only pending_review can be rejected")
        draft = ks.reject(knowledge_id)
        # 明确拒绝的事实要保留：另一个入口（后台提炼 / 主对话 propose）不能
        # 无理由把同一 category+content 再次保存成待审批条目。
        from agent.knowledge.rejection import REASON_REJECTED, mark_rejected

        mark_rejected(ctx.conn, knowledge_id, reason=REASON_REJECTED)
        ctx.conn.commit()
        return {"ok": True, "knowledge": {"id": draft.id, "state": draft.state.value}}

    @app.post("/api/knowledge/{knowledge_id}/end")
    async def end_knowledge(knowledge_id: str, body: dict | None = None) -> dict:
        """标记「已结束」：不再是当前状态，但仍可被相关对话参考到（权重降低）。"""
        from agent.knowledge.lifecycle import KnowledgeService

        ks = KnowledgeService(ctx.conn)
        reason = str((body or {}).get("reason") or "user_confirmed")
        try:
            item = ks.mark_ended(knowledge_id, reason=reason)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="knowledge not found") from exc
        return {"ok": True, "knowledge": _knowledge_payload(ctx, item)}

    @app.post("/api/knowledge/{knowledge_id}/resume")
    async def resume_knowledge(knowledge_id: str) -> dict:
        """撤销「已结束」：重新当作当前状态。"""
        from agent.knowledge.lifecycle import KnowledgeService

        ks = KnowledgeService(ctx.conn)
        try:
            item = ks.resume(knowledge_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="knowledge not found") from exc
        return {"ok": True, "knowledge": _knowledge_payload(ctx, item)}

    @app.post("/api/knowledge/{knowledge_id}/scope")
    async def set_knowledge_scope(knowledge_id: str, body: dict) -> dict:
        """改适用范围：全局（你）/ 只在某个话题里生效。归属管理在知识页，不在引导里。"""
        from agent.knowledge.lifecycle import KnowledgeService

        scope_type = str(body.get("type") or "global")
        ks = KnowledgeService(ctx.conn)
        if scope_type == "global":
            user_node = ctx.topics.nodes.get_or_create_user_root()
            node_ids, topic_id = [user_node.id], None
        elif scope_type == "topic":
            topic_id = str(body.get("topic_id") or "")
            node = ctx.topics.nodes.get_topic(topic_id)
            if node is None:
                raise HTTPException(status_code=404, detail="topic not found")
            node_ids = [topic_id]
        else:
            raise HTTPException(status_code=400, detail="invalid scope type")
        try:
            item = ks.set_scope(knowledge_id, node_ids=node_ids, topic_id=topic_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="knowledge not found") from exc
        return {"ok": True, "knowledge": _knowledge_payload(ctx, item)}

    @app.post("/api/knowledge/{knowledge_id}/ignore")
    async def ignore_knowledge(knowledge_id: str) -> dict:
        """用户不要这条长期知识，别再问（对话内候选卡的「忽略」）。

        与 `reject` 不同：reject 是打回草稿、条目仍留在审核列表里等人处理；
        ignore 表示用户明确不要它 —— 状态转 `revoked`，并在 provenance 里记
        `ignored_at`，之后同一条内容不再作为知识候选出现在对话里。已经忽略过的
        条目重复调用是幂等的。
        """
        from agent.knowledge.lifecycle import KnowledgeService

        ks = KnowledgeService(ctx.conn)
        item = ks.get(knowledge_id)
        if item is None:
            raise HTTPException(status_code=404, detail="knowledge not found")
        if item.state.value == "revoked":
            return {"ok": True, "knowledge_id": item.id}
        ks.revoke(item.id)
        provenance = dict(item.provenance or {})
        now = datetime.now(timezone.utc).isoformat()
        provenance["ignored_at"] = now
        provenance["reason"] = "user_ignored"
        ctx.conn.execute(
            "UPDATE knowledge SET provenance = ?, updated_at = ? WHERE id = ?",
            (json.dumps(provenance, ensure_ascii=False), now, item.id),
        )
        ctx.conn.commit()
        # 记下「这一类刚被忽略」：同类候选在冷却期内不再弹到对话里。
        # 模型每次的措辞都不同，只按句子去重挡不住「刚说忽略又被问一遍」。
        from agent.services.app import KNOWLEDGE_IGNORE_KEY_PREFIX

        ctx.settings_store.set(f"{KNOWLEDGE_IGNORE_KEY_PREFIX}{item.category}", now)
        return {"ok": True, "knowledge_id": item.id}

    # -- knowledge correction ----------------------------------------------

    @app.post("/api/knowledge/{knowledge_id}/revise")
    async def revise_knowledge(knowledge_id: str, body: dict) -> dict:
        """纠正知识：**原子替换**当前版本（R02/R03）。

        版本不符（目标已不是当前版本）返回 409 并带上「当前版本是谁」，
        绝不悄悄再建一个 current；任何一步写入失败都整体回滚。
        """
        from agent.knowledge.lifecycle import KnowledgeNotFound, revise_atomic

        content = str(body.get("content") or "").strip()
        if not content:
            raise HTTPException(status_code=400, detail="content required")
        expected = body.get("expected_version")
        if expected is not None:
            try:
                expected = int(expected)
            except (TypeError, ValueError):
                raise HTTPException(
                    status_code=400, detail="expected_version must be an integer"
                ) from None
        try:
            new_item = revise_atomic(
                ctx.conn,
                knowledge_id,
                expected,
                {"content": content},
                source="user_correction",
                actor="user",
            )
        except KnowledgeNotFound as exc:
            raise HTTPException(status_code=404, detail="knowledge not found") from exc
        return {
            "ok": True,
            "knowledge_id": new_item.id,
            "supersedes": new_item.supersedes_id or knowledge_id,
            "chain_id": new_item.chain_id,
            "version": new_item.version,
        }

    # -- entity cards ---------------------------------------------------------

    @app.get("/api/entities")
    async def list_entities() -> dict:
        from agent.entities.cards import EntityCardService

        svc = EntityCardService(ctx.conn)
        return {"entities": [svc.to_dict(c) for c in svc.list_active()]}

    @app.get("/api/entities/{entity_id}")
    async def get_entity(entity_id: str) -> dict:
        from agent.entities.cards import EntityCardService

        svc = EntityCardService(ctx.conn)
        card = svc.get(entity_id)
        if card is None:
            raise HTTPException(status_code=404, detail="entity not found")
        return {"entity": svc.to_dict(card)}

    @app.post("/api/entities/{entity_id}/revise")
    async def revise_entity(entity_id: str, body: dict):
        """整体修订一张实体卡（用户明确动作）。

        一次提交可以同时带字段与关系增删（`relations.add` / `relations.remove`）：
        **同一个事务**里要么全部生效、要么全部不生效（不会留下「字段改了、关系没改」）。

        `expected_revision` 是界面上看到的版本（CAS）：不符返回 409，且一个字段都没写。
        用户编辑期间卡被自动提炼或另一个入口改过时，界面必须提示冲突、保留草稿，
        绝不静默覆盖 —— 这正是这个参数存在的理由。
        """
        from agent.entities.cards import EntityCardConflict, EntityCardService
        from agent.storage.db import transaction

        expected = body.get("expected_revision")
        if expected is not None:
            try:
                expected = int(expected)
            except (TypeError, ValueError):
                raise HTTPException(
                    status_code=400, detail="expected_revision must be an integer"
                ) from None

        relations = body.get("relations")
        relations = relations if isinstance(relations, dict) else {}
        add_relations = _relation_change_list(relations.get("add"))
        remove_relations = _relation_change_list(relations.get("remove"))

        svc = EntityCardService(ctx.conn)
        try:
            # 读与写放在同一个事务里：CAS 校验基于事务内的当前版本，
            # 关系增删跟着字段修订一起提交/回滚。
            with transaction(ctx.conn):
                card = svc.get(entity_id)
                if card is None:
                    raise HTTPException(status_code=404, detail="entity not found")
                updated = svc.revise(
                    entity_id,
                    attributes=body.get("attributes"),
                    aliases=body.get("aliases"),
                    summary=body.get("summary"),
                    kind=body.get("kind"),
                    relations_add=add_relations,
                    relations_remove=remove_relations,
                    expected_revision=expected,
                )
        except EntityCardConflict as exc:
            # 409：条件校验失败，什么都没改（形状与 A04 的候选冲突一致）。
            return JSONResponse(status_code=409, content=exc.to_dict())
        return {"ok": True, "entity": svc.to_dict(updated) if updated else None}

    @app.post("/api/entities/{entity_id}/revoke")
    async def revoke_entity(entity_id: str) -> dict:
        from agent.entities.cards import EntityCardService

        svc = EntityCardService(ctx.conn)
        if not svc.revoke(entity_id):
            raise HTTPException(status_code=404, detail="entity not found or already archived")
        return {"ok": True, "entity_id": entity_id}

    @app.post("/api/entities/{entity_id}/relations")
    async def add_entity_relation(entity_id: str, body: dict) -> dict:
        from agent.entities.cards import EntityCardService

        rel_type = str(body.get("type") or "").strip()
        target = str(body.get("target") or "").strip()
        if not rel_type or not target:
            raise HTTPException(status_code=400, detail="type and target required")
        svc = EntityCardService(ctx.conn)
        card = svc.get(entity_id)
        if card is None:
            raise HTTPException(status_code=404, detail="entity not found")
        updated = svc.add_relation(entity_id, target, rel_type)
        return {"ok": True, "entity": svc.to_dict(updated) if updated else None}

    @app.delete("/api/entities/{entity_id}/relations")
    async def remove_entity_relation(entity_id: str, body: dict) -> dict:
        from agent.entities.cards import EntityCardService

        rel_type = str(body.get("type") or "").strip()
        target = str(body.get("target") or "").strip()
        if not rel_type or not target:
            raise HTTPException(status_code=400, detail="type and target required")
        svc = EntityCardService(ctx.conn)
        card = svc.get(entity_id)
        if card is None:
            raise HTTPException(status_code=404, detail="entity not found")
        updated = svc.remove_relation(entity_id, target, rel_type)
        return {"ok": True, "entity": svc.to_dict(updated) if updated else None}

    @app.post("/api/knowledge/{knowledge_id}/revoke")
    async def revoke_knowledge(knowledge_id: str) -> dict:
        """删除/停用：核对当前版本后再撤销，并如实反馈「到底删了什么」（R02）。"""
        from agent.knowledge.lifecycle import KnowledgeNotFound, deactivate_atomic

        try:
            outcome = deactivate_atomic(ctx.conn, knowledge_id)
        except KnowledgeNotFound as exc:
            raise HTTPException(status_code=404, detail="knowledge not found") from exc
        return {
            "ok": True,
            "knowledge_id": knowledge_id,
            "deleted": outcome.deleted,
            "already_inactive": outcome.already_inactive,
            "current_id": outcome.current_id,
            "current_version": outcome.current_version,
        }

    # -- 附件旧数据迁移（R9 §9）--------------------------------------------

    @app.get("/api/maintenance/attachments/migration")
    async def attachment_migration_status() -> dict:
        """盘点 + 审计 + 清理清单（只读）。维护接口可反复查看，不触发迁移。"""
        from agent.storage import attachment_migration

        data_dir = ctx.settings.data_dir
        return {
            "ok": True,
            "inventory": attachment_migration.inventory(ctx.conn, data_dir),
            "pending": attachment_migration.pending_count(ctx.conn),
            "audit": attachment_migration.audit_rows(ctx.conn)[-500:],
            "cleanup_candidates": attachment_migration.cleanup_candidates(ctx.conn),
        }

    @app.post("/api/maintenance/attachments/migration")
    async def run_attachment_migration(body: dict | None = None) -> dict:
        """重新运行旧附件迁移（幂等、断点续跑）。

        body.apply=false 只做盘点/计划，不写任何附件行；默认 apply=true。
        """
        from agent.storage import attachment_migration

        apply = True
        if isinstance(body, dict) and "apply" in body:
            apply = bool(body.get("apply"))
        data_dir = ctx.settings.data_dir
        report = attachment_migration.migrate(ctx.conn, data_dir, apply=apply)
        return {
            "ok": True,
            "report": report,
            "inventory": (
                attachment_migration.inventory(ctx.conn, data_dir)
                if apply
                else None
            ),
            "cleanup_candidates": attachment_migration.cleanup_candidates(ctx.conn),
        }

    @app.post("/api/maintenance/attachments/cleanup")
    async def cleanup_attachment_materials(body: dict | None = None) -> dict:
        """清理迁移产生的冗余材料：DELETE effect → 授权 → **系统回收站**。

        body: {"attachment_ids": [id...]}（缺省 = 全部 cleanup candidate，但只处理
        明确指定的候选，绝不按通配清理）；approve 时提交待审批清单，allow 时才回收。
        回收失败保留文件并如实返回；绝不永久删除。
        """
        from agent.services import attachment_access
        from agent.storage import attachment_migration

        payload = body if isinstance(body, dict) else {}
        wanted = {str(item) for item in (payload.get("attachment_ids") or []) if str(item)}
        candidates = attachment_migration.cleanup_candidates(ctx.conn)
        if wanted:
            candidates = [row for row in candidates if str(row["attachment_id"]) in wanted]
        candidates = [row for row in candidates if str(row.get("state") or "") == "candidate"]
        targets = []
        for row in candidates:
            path = str(row.get("path") or "")
            if not path:
                continue
            identity = None
            try:
                from agent.services.file_identity import identity_of

                found = identity_of(Path(path))
                identity = found.key if found is not None else None
            except Exception:  # noqa: BLE001 - 身份拿不到不影响审批（写回前会重核对）
                identity = None
            targets.append(
                {
                    "attachment_id": str(row.get("attachment_id") or ""),
                    "path": path,
                    "identity": identity,
                    "reason": str(row.get("reason") or ""),
                }
            )
        if not targets:
            return {"ok": True, "results": [], "pending_approval": False}
        try:
            outcome = await ctx.attachments.recycle_material_files(
                targets,
                gateway=attachment_access.gateway_of(ctx),
                purpose="清理迁移后已被源文件引用取代的历史副本",
            )
        except Exception as exc:  # noqa: BLE001 - 统一授权拒绝要如实反馈
            from agent.services.attachments import AttachmentPermissionDenied

            if isinstance(exc, AttachmentPermissionDenied):
                raise HTTPException(status_code=403, detail=str(exc)) from exc
            raise
        if outcome.get("pending_approval"):
            return outcome
        # 回收成功/失败的候选状态如实落库（失败保持 candidate，可重试）
        by_id = {
            str(item.get("attachment_id") or ""): item
            for item in outcome.get("results") or []
        }
        for attachment_id, item in by_id.items():
            state = "recycled" if item.get("ok") else "failed"
            attachment_migration.mark_cleanup_candidate_state(
                ctx.conn, attachment_id, state
            )
        return outcome

    # -- maintenance -------------------------------------------------------

    @app.post("/api/maintenance/run")
    async def run_maintenance() -> dict:
        """手动维护入口（审计 F06 + QIO 0.3.8 #6「立即整理」）。

        两件事都在这一个入口里，但都走**已有的执行链**，不另写旁路：

        1. 知识整理（#6）：`ctx.maintenance.run_knowledge_now()` → 知识维护调度器的
           `maybe_run(manual=True)` → runner 的批次记录。它与定时任务共用同一道
           并发门禁与运行状态：已有一批在跑返回 already_running，没有待处理变化返回
           no_pending，执行成功/失败都带着真实 batch_id 与状态回来。
        2. 工具输出清理 + 自动化建议：仍走 `run_manual()`（F06 修好的登记入口）。

        以前这里是 `asyncio.create_task(ctx.maintenance.run_once())` 然后把句柄丢掉 ——
        一个**无人管理的后台任务**：关闭时既不取消也不等待，于是「手动维护还在跑」
        也会被报告成干净退出，而它依赖的数据库/适配器可能已经被释放。

        现在统一交给 MaintenanceScheduler 登记，由它负责：
        * 关闭中拒绝新维护（409 + reason=shutting_down），不再起新的执行单元；
        * 并发请求合并到既有运行（reason=already_running），不重复执行同一份工作；
        * 关闭时按既有有界等待/取消机制收尾，并如实回报是否确认终止。

        响应顶层保留既有契约（ok / started / accepted / running / reason），
        另加 `knowledge`（本次知识整理的真实结论）与 `housekeeping`（工具清理结果）。
        """
        knowledge = await ctx.maintenance.run_knowledge_now()
        result = await ctx.maintenance.run_manual()
        payload = {**result, "knowledge": knowledge, "housekeeping": result}
        if not result.get("started") and result.get("reason") == "shutting_down":
            return JSONResponse(status_code=409, content=payload)
        return payload

    @app.get("/api/settings/maintenance")
    async def get_maintenance_settings() -> dict:
        return {
            "enabled": ctx.settings_store.get("maintenance.enabled", "true") != "false",
            "interval_hours": ctx.settings_store.get_int("maintenance.interval_hours", 24),
        }

    @app.put("/api/settings/maintenance")
    async def update_maintenance_settings(body: dict) -> dict:
        return _apply_settings_patch(ctx, "maintenance", body)

    # -- approvals ---------------------------------------------------------

    from agent.storage.approvals import ApprovalError as _ApprovalError

    def _approval_http_error(exc: _ApprovalError) -> HTTPException:
        return HTTPException(
            status_code=getattr(exc, "status_code", 400),
            detail={"code": getattr(exc, "code", "approval_error"), "message": str(exc)},
        )

    @app.get("/api/approvals/pending")
    async def list_pending_approvals() -> dict:
        """等待用户决定的审批（含操作摘要、过期时间、确认阶段、来源）。

        读取持久化审批失败时显式 503（code=approvals_unreadable）：绝不能返回
        200+空/部分集合 —— 前端会因此把待办清掉（把失败的补读当成「没有待办」）。
        """
        try:
            items = approvals.pending()
        except _ApprovalError as exc:
            raise _approval_http_error(exc) from exc
        return {"approvals": items, "instance_id": instance_id}

    @app.get("/api/approvals/history")
    async def list_approval_history(limit: int = 50) -> dict:
        try:
            history = approvals.history(limit=max(1, min(int(limit), 200)))
        except _ApprovalError as exc:
            raise _approval_http_error(exc) from exc
        return {"history": history}

    @app.post("/api/approvals/{approval_id}/decide")
    async def decide_approval(approval_id: str, body: dict) -> dict:
        decision = str(body.get("decision") or "")
        # 契约 §4.2：/decide 端到端不接受 overrides（预算/授权覆盖只属于部分旧路径）。
        # 带着 overrides 调它必须显式拒绝，不能静默忽略让界面表现成「已接受修改」。
        if body.get("overrides"):
            raise HTTPException(
                status_code=400,
                detail={
                    "code": "overrides_unsupported",
                    "message": "这条审批不支持 overrides（预算/授权覆盖）：修改没有生效。",
                },
            )
        expected_revision = body.get("expected_revision")
        scope = body.get("scope")
        try:
            row = await approvals.decide(
                approval_id,
                decision,
                expected_revision=expected_revision,
                scope=scope,
            )
        except _ApprovalError as exc:
            raise _approval_http_error(exc) from exc
        return {"ok": True, "approval": row, "decision": decision}

    @app.post("/api/approvals/{approval_id}/confirm")
    async def confirm_approval(approval_id: str, body: dict) -> dict:
        """内部运行数据连续三次确认（后端 CAS；前端只呈现）。"""
        if "stage" not in body:
            raise HTTPException(status_code=400, detail="缺少 stage（1/2/3）")
        try:
            stage = int(body.get("stage"))
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=400, detail="stage 必须是 1/2/3") from exc
        expected_revision = body.get("expected_revision")
        try:
            row = await approvals.confirm(
                approval_id, stage, expected_revision=expected_revision
            )
        except _ApprovalError as exc:
            raise _approval_http_error(exc) from exc
        return {"ok": True, "approval": row, "confirmed_stage": row.get("confirmed_stage")}

    @app.post("/api/approvals/{approval_id}/respond")
    async def respond_approval(approval_id: str, body: dict) -> dict:
        """旧接口保留兼容：映射到 decide；新前端用 decide/confirm。"""
        decision = body.get("decision", "")
        scope = body.get("scope")
        overrides = body.get("overrides")
        # 审批是「有身份、只能消费一次」的授权对象：这里必须把身份字段真的传下去，
        # 让服务层校验「这次批准是不是就是为这次请求发的」。
        turn_id = body.get("turn_id")
        session_id = body.get("session_id")
        digest = body.get("request_digest")
        # 话题申请的就地修改（仅 topic_create；其它审批不读它，默认 None 行为不变）。
        # 只有真的带了 edits 才作为关键字传下去：既有审批调用方/测试桩的签名
        # 保持一字不变（不因本轮改动被迫接受新位置参数）。
        edits = body.get("edits")
        respond_kwargs: dict = {
            "turn_id": turn_id,
            "session_id": session_id,
            "digest": digest,
        }
        if edits is not None:
            respond_kwargs["edits"] = edits
        try:
            handled = await approvals.respond(
                approval_id,
                decision,
                scope,
                overrides,
                **respond_kwargs,
            )
        except _ApprovalError as exc:
            # 话题申请失效（P1-04）：409 + 结构化事实。失效不是拒绝，前端据此禁用
            # 原确认、保留恢复入口；这里不返回「已批准/已拒绝」的假成功。
            if getattr(exc, "code", "") == "topic_application_stale":
                extra = dict(getattr(exc, "extra", {}) or {})
                body = {
                    "ok": False,
                    "code": "topic_application_stale",
                    "message": str(exc),
                    **extra,
                }
                # 兼容既有客户端读取 FastAPI 的 detail 形状（同一份事实，不两套语义）。
                body["detail"] = {
                    "code": "topic_application_stale",
                    "message": str(exc),
                    **extra,
                }
                return JSONResponse(status_code=409, content=body)
            raise _approval_http_error(exc) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if not handled:
            raise HTTPException(status_code=404, detail="approval not found or already answered")
        response = {"ok": True, "approval_id": approval_id, "decision": decision}
        if isinstance(edits, dict):
            # 回显用户批准时改过的内容（前端据此确认「新建的是改过之后的名字」）。
            response["edits"] = edits
        return response

    # -- 统一提问（ask_user 契约 §5）----------------------------------------
    # 待答是**实例级全局**状态：只有「提交回答成功」或「明确不回答」能解除门禁。
    # 数据读写全部走 agent/questions/service.py（唯一 SQL 入口），这里只做 HTTP 形状、
    # 事件发布与错误码映射；续作轮由 ctx.start_question_continuation（B 实现）负责，
    # 本文件绝不自己创建 turn。
    from agent.questions import models as question_models
    from agent.questions import service as questions_service
    from agent.questions.models import QuestionValidationError as _QuestionValidationError
    from agent.questions.service import QuestionStateError as _QuestionStateError

    def _question_http_error(exc: _QuestionStateError) -> HTTPException:
        """状态冲突 / 未知组 → 404 或 409（契约 §5 的错误码，绝不改写成 500）。"""
        detail: dict = {"error": exc.code, "reason": exc.message}
        if exc.code == question_models.CODE_QUESTION_NOT_FOUND:
            return HTTPException(status_code=404, detail=detail)
        group = exc.group
        if group is not None:
            # 契约 §5：冲突带上 state / questionGroupId 就够 —— 题目不会变，前端
            # 需要的是「这一组现在是什么状态」，不需要再下发一遍 questions。
            detail["questionGroupId"] = group.group_id
            detail["state"] = group.state
        return HTTPException(status_code=409, detail=detail)

    def _question_gate_error(gate: dict) -> HTTPException:
        """待答门禁的 409（形状由 service 统一给出，三个入口共用一份）。"""
        return HTTPException(
            status_code=409, detail=questions_service.gate_payload(gate)
        )

    async def _publish_question_change(result: dict) -> None:
        """状态变了才发 QUESTIONS_CHANGED；事件只带四个事实，前端据此重新读取。"""
        change = result.pop("change", None)
        if isinstance(change, dict) and change:
            await bus.publish(make_event(EventType.QUESTIONS_CHANGED, change))

    @app.get("/api/questions/pending")
    async def questions_pending() -> dict:
        """待答视图（只读、不写库）。

        pending = 唯一 waiting 组（实例级门禁）；retryable = 最近一个已答但续作还没
        放行的组（刷新 / 换设备后仍能看到「重试」入口）。revision 是持久化的变更代次。
        """
        pending = questions_service.pending_group(ctx.conn, instance_id=instance_id)
        pending_public = None
        if pending is not None and pending.get("group", {}).get("state") == question_models.GROUP_WAITING:
            pending_public = pending["group"]
        return {
            "ok": True,
            "pending": pending_public,
            "retryable": questions_service.retryable_group(
                ctx.conn, instance_id=instance_id
            ),
            "revision": questions_service.revision(ctx.conn),
        }

    @app.post("/api/questions/{group_id}/answers")
    async def answer_questions(group_id: str, body: dict | None = None) -> dict:
        """提交整组答案（契约 §5）：答案先保存，续作失败也返回 200 + 可重试事实。"""
        payload = body if isinstance(body, dict) else {}
        starter = getattr(ctx, "start_question_continuation", None)
        try:
            result = questions_service.submit_answers(
                ctx.conn,
                group_id,
                answers=payload.get("answers"),
                request_id=str(payload.get("requestId") or ""),
                start_continuation=starter,
            )
        except _QuestionValidationError as exc:
            # 零写入：逐题原因原样带出，前端按 code 定位到具体那一道题。
            raise HTTPException(
                status_code=400,
                detail={
                    "error": exc.code,
                    "errors": exc.errors,
                    "reason": exc.message,
                },
            ) from exc
        except _QuestionStateError as exc:
            raise _question_http_error(exc) from exc
        await _publish_question_change(result)
        return result

    @app.post("/api/questions/{group_id}/decline")
    async def decline_questions(group_id: str, body: dict | None = None) -> dict:
        """明确不回答（契约 §5）：waiting → declined，幂等；已答后拒答 409。"""
        payload = body if isinstance(body, dict) else {}
        try:
            result = questions_service.decline_group(
                ctx.conn, group_id, request_id=str(payload.get("requestId") or "")
            )
        except _QuestionStateError as exc:
            raise _question_http_error(exc) from exc
        await _publish_question_change(result)
        return result

    @app.post("/api/questions/{group_id}/continuation")
    async def retry_question_continuation(group_id: str, body: dict | None = None) -> dict:
        """已保存答案后续作失败的重试入口（不重写答案，契约 §5）。

        响应同时给出续作段（ok/state/turnId/code/reason/retryable）与组事实：
        前者是契约说的「同 answers 的 continuation 段」，后者让前端不必再读一次。
        """
        payload = body if isinstance(body, dict) else {}
        starter = getattr(ctx, "start_question_continuation", None)
        try:
            result = questions_service.retry_continuation(
                ctx.conn,
                group_id,
                request_id=str(payload.get("requestId") or ""),
                start_continuation=starter,
            )
        except _QuestionStateError as exc:
            raise _question_http_error(exc) from exc
        await _publish_question_change(result)
        continuation = result["continuation"]
        return {
            **continuation,
            "questionGroupId": result["questionGroupId"],
            "replayed": result["replayed"],
            "continuation": continuation,
            "group": result["group"],
            "revision": result["revision"],
        }

    # -- test-only event publish ------------------------------------------
    # 只在开发模式注册（生产构建里这条路由根本不存在），且同样要求会话认证。
    if settings.dev_insecure or settings.test_events:

        @app.post("/api/events/test")
        async def publish_test(event_type: str, data: dict | None = None) -> dict:
            event = make_event(EventType(event_type), data or {})
            await bus.publish(event)
            return {"id": event.id, "type": event.type.value}

    # -- 互动模式（与对话模式并列）-----------------------------------------
    # 全部路由集中在 agent/api/interactive.py 聚合，server.py 只认这一个入口。
    from agent.api.interactive import router as interactive_router

    app.include_router(interactive_router)

    app.state.bus = bus
    app.state.auth = auth
    app.state.instance_id = instance_id
    app.state.approvals = approvals
    app.state.authorization = ctx.authorization
    app.state.ctx = ctx
    # A01/A03：可恢复记录收件箱（历史无归属消息 / 孤立重发 / 归属判不出来的记录）
    # 与它们的处理动作。路由工厂在本文件之外，避免把恢复规则塞进这个长文件。
    from agent.api.recovery_routes import build_router as build_recovery_router

    app.include_router(build_recovery_router(ctx))

    # 阶段二 C：「记忆待确认」入口 / 维护记录 / 安全恢复（契约 §12.5）。
    # 路由工厂在 api/memory_pending_routes.py；这里只挂一次（动作走 ctx.maintenance_runner，
    # 读取用只读 SQL + maintenance.models 的冻结读取模型）。
    from agent.api.memory_pending_routes import build_router as build_memory_pending_router

    app.include_router(build_memory_pending_router(ctx))

    # 卡片内预览（契约 §3.3）：附件转换数据与板面阅读位置。路由工厂在本文件之外，
    # 避免把预览规则塞进这个长文件；这里只挂一行。
    from agent.api.preview_routes import register_preview_routes

    register_preview_routes(app)

    # 对话页 v2：左侧任务栏的权威快照（当前 / 历史 / 详情 / 知道了 / 取消）。
    # 路由工厂在本文件之外，这里只挂一行；不改任何既有接口。
    from agent.api.task_feed_routes import register_task_feed_routes

    register_task_feed_routes(app, ctx)

    # 对话页 v2：知识保存申请的原子审批入口（修改后保存必须让用户确认的内容生效）。
    from agent.api.knowledge_approval_routes import register_knowledge_approval_routes

    register_knowledge_approval_routes(app, ctx)

    # 设置页改版：模型目录 / 用途分配 / 默认模型的读写入口。数据层与路由都长在
    # api/model_routes.py 里（这个文件已经够长），这里只挂一行，不改任何既有接口。
    from agent.api.model_routes import register_model_routes

    register_model_routes(app, ctx)

    from agent.api.local_model_routes import register_local_model_routes

    register_local_model_routes(app, ctx)

    # 设置页改版：联网搜索的通道状态与真实连接检查。搜索通道的配置仍在
    # /api/settings/search（SettingsService 统一落库），这里只补「状态/检查」这类
    # 会真的打到外部端点的只读/低频入口。
    from agent.api.search_routes import register_search_routes

    register_search_routes(app, ctx)
    return app
