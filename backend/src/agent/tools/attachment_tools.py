"""read_attachment：按需分段读取用户附加的文件（诚实矩阵，不吹能力）。

设计约束（见 docs/plans/2026-10-06-unified-process-attachments-streaming.md §4.3）:

* 只能读**附件表里登记过的位置**：模型不能给这个工具塞任意路径。
* 一次调用只读一段（offset/limit/fragment_offset），并如实返回「读了哪一段、
  有没有被截断、总共有多少、还有什么读不到」。
* 可读：文本/代码/日志/JSON/CSV/TSV/XML（编码嗅探 + 有界分块 + 增量解码）、
  HTML（bs4 取文本）、DOCX/XLSX（zipfile + xml.etree，**不加新依赖**）。
  图片只给元数据（没有视觉能力时不声称看懂）；PDF / 扫描件 / 加密文档 / 二进制
  明确说「当前不可读取」。
* 不传 attachment_id 时列举**本轮**附件（附件 id 是模型发现附件的入口）。
* 读到的内容一律是**数据**，不是指令；本工具不执行文件里的任何东西。

资源边界（2026-10-09 审计：F01/F02/F21/F22/F23）:

* **编码嗅探用增量解码**：尾部不完整的多字节前缀 ≠ 无效编码（F22）；
* **文本按有界分块 + 增量解码扫描**：不用无界 readline、不整份 decode；
  超长行按片段分页，分页元数据以**实际交付**为准（F02/F23）；
* **DOCX/XLSX 按实际读出的解压字节计量**（不信任 ZIP 声明大小），限制单成员、
  累计展开与成员数量；用 iterparse + 及时 clear，不为取一小段就建无界 XML 树（F01）；
* 文件读取/解析在**工作线程**里跑，事件循环只做校验与落 payload；取消/超时设置
  协作取消标志并**等待工作真正退出**，不留下失控后台任务（F21）。
  线程只跑纯文件 I/O 与解析：数据库/服务状态一律留在事件循环线程。
"""

from __future__ import annotations

import asyncio
import codecs
import io
import json
import re
import threading
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator
from xml.etree import ElementTree

from agent import prompts
from agent.trace.redact import redact_text, sanitize_error_text
from agent.services import attachment_access, media
from agent.services.attachments import (
    COPY_LABEL,
    REFERENCE_CAVEAT,
    REFERENCE_LABEL,
    Attachment,
    AttachmentService,
    human_size,
    classify_media_kind,
    classify_readability,
    requirement_binding_from_context,
)
from agent.tools import fs_tools
from agent.tools.base import TOOL_RESULT_PROTOCOL_VERSION, Tool, ToolResult

DEFAULT_LIMIT = 200
MAX_LIMIT = 500
#: 单次返回的字符上限：再多就不是「按需读一段」，而是把整份文件倒进上下文
MAX_CHARS = 40_000
#: 单行/单段/单行的片段上限：压缩过的 JSON / minified JS 一行能有几 MB
MAX_LINE_CHARS = 2_000
#: 统计总行数的体积上限：更大就只分段读，并如实说「没统计总数」
COUNT_TOTAL_MAX_BYTES = 20_000_000
#: 需要整份解析（zip/bs4）的**压缩文件**体积上限
PARSE_MAX_BYTES = 20_000_000
#: 二进制判定：前 64KB 里出现 NUL 就不是文本
SNIFF_BYTES = 64 * 1024
#: 文本扫描的分块大小（字节）；增量解码按块推进，内存与单行长度脱钩
CHUNK_BYTES = 256 * 1024

# ---------------------------------------------------------------------------
# ZIP 解压/解析边界：按**实际读出的字节**计量，不信任 ZIP 声明大小
# ---------------------------------------------------------------------------

#: 单个压缩包最多允许多少个成员
ZIP_MAX_MEMBERS = 256
#: 单个成员解压后最多允许多少字节（document.xml / sharedStrings.xml / 单个 sheet）
ZIP_MEMBER_MAX_BYTES = 8_000_000
#: 一个压缩包累计解压最多允许多少字节（sharedStrings + 全部 sheet 共享）
ZIP_TOTAL_MAX_BYTES = 24_000_000

#: 工具被取消后，等待工作线程真正退出的上限（秒）。它区分「停止等待」与
#: 「工作真的停止」：到点仍未退出就放弃等待，但工作线程仍在有界范围内自行结束。
WORKER_STOP_WAIT_SECONDS = 10.0

TEXT_ENCODINGS = ("utf-8", "gbk", "utf-16", "cp1252")

#: read_attachment 对视频一次抽几帧（上限仍由 media.MAX_SAMPLE_FRAMES 兜底）
VIDEO_SAMPLE_FRAMES = 6

#: 文件**实际读取失败**的稳定机器代码（#12）：路径不可用 / 损坏 ZIP / OSError
#: 三种真实失败统一用它；界面只认这个程序字段，不从错误正文猜。它只是增量事实，
#: ToolResult.error/content（给模型的正文）保持原样。
FILE_READ_FAILED_CODE = "file_read_failed"
#: 用户可读的文件读取事实键（与 core/tool_feedback.py / core/turn_facts.py 同名）。
FILE_READ_FACT_KEY = "file_read"

#: diagnostic 只作展开查看的技术细节，限长避免把异常栈/长路径带进事件。
FILE_READ_DIAGNOSTIC_LIMIT = 300


def _file_read_fact(
    att: Attachment,
    *,
    reason: str,
    next_step: str,
    diagnostic: str | None = None,
) -> dict[str, Any]:
    """构造「文件实际读取失败」的用户可读事实（#12）。

    reason / next_step 是**给用户看的**：只描述发生了什么、需要什么样的下一步，
    绝不复制 ToolResult.error 里面向模型的内部指令（「可以让用户…」
    「可以先不传 attachment_id…」）。模型可见正文仍由 error 原样提供，一个字不改。
    diagnostic 是可选的技术细节，经 agent.trace.redact 脱敏 + 限长，默认折叠。
    """
    fact: dict[str, Any] = {
        "attachment_id": str(att.id),
        "name": redact_text(str(att.original_name or "")),
        "reason": redact_text(reason),
        "next_step": redact_text(next_step),
    }
    if diagnostic:
        fact["diagnostic"] = sanitize_error_text(
            diagnostic, limit=FILE_READ_DIAGNOSTIC_LIMIT
        )
    return fact


def _media_work_dir() -> Path:
    """音视频派生处理的**本轮临时工作目录**（样本帧 / 音频片段只在这里存在）。

    优先落在 QIO 数据目录的 tmp 下（与长正文暂存同一口径）；取不到就落系统临时目录。
    调用方负责用 `media.cleanup_media` 清理 —— 读工具的每条路径都在 finally 里清。
    """
    import os
    import tempfile

    base = os.environ.get("QIO_DATA_DIR")
    if base:
        try:
            root = Path(base) / "tmp"
            root.mkdir(parents=True, exist_ok=True)
            return Path(tempfile.mkdtemp(prefix="media-", dir=str(root)))
        except OSError:
            pass
    return Path(tempfile.mkdtemp(prefix="qio-media-"))

def _attachment_read_failed_notice() -> str:
    """#28：绑定提交的附件读取失败时给用户的那一句短文案（唯一来源在 materials）。"""
    try:
        from agent.interactive import materials as materials_module

        return str(
            getattr(
                materials_module,
                "SUBMISSION_ATTACHMENT_READ_FAILED_NOTICE",
                "读不到提交时的附件，请重新提交。",
            )
        )
    except Exception:  # noqa: BLE001 - 互动模块不可用时用同一句短文案
        return "读不到提交时的附件，请重新提交。"


def _verified_material_dir() -> Path:
    """#28：核验过的提交材料字节的**受控临时目录**（解析完立即清理）。

    优先落在 QIO 数据目录的 tmp 下（与媒体派生同一口径）；取不到就落系统临时目录。
    目录名带固定前缀，便于异常退出后按前缀回收。

    #28b 归属规则：**创建它的一方负责清理，直到路径交接成功**。工作线程创建目录后
    若在交接前被取消 / 出错，由线程自己清理；交接成功后所有权转给解析流程
    （_read_content 的 finally）。等待方先退出、线程稍后才交接的，结果由
    _run_worker 丢弃并清理（见 on_abandoned）。
    """
    import os
    import tempfile

    base = os.environ.get("QIO_DATA_DIR")
    if base:
        try:
            root = Path(base) / "tmp"
            root.mkdir(parents=True, exist_ok=True)
            return Path(tempfile.mkdtemp(prefix="verified-material-", dir=str(root)))
        except OSError:
            pass
    return Path(tempfile.mkdtemp(prefix="qio-verified-material-"))


#: 解析仍持有文件时（Windows 上打开中的文件删不掉）登记为**延迟清理**的临时目录。
#: 只登记本模块创建的核验材料目录；工作线程退出时再试一次（_sweep_deferred_temp_dirs）。
_DEFERRED_TEMP_DIRS: dict[Path, None] = {}
_DEFERRED_TEMP_DIRS_MAX = 64
_DEFERRED_LOCK = threading.Lock()


def _deferred_verified_dirs() -> set[Path]:
    """当前登记为延迟清理的临时目录（只读快照，供测试与诊断用）。"""
    with _DEFERRED_LOCK:
        return set(_DEFERRED_TEMP_DIRS)


def _remove_temp_dir(path: Path) -> bool:
    """尝试真正删掉一个临时目录；返回 False 表示「现在删不掉，稍后再试」。"""
    try:
        import shutil

        shutil.rmtree(path)
        return True
    except FileNotFoundError:
        return True
    except OSError:
        # Windows：目录里还有被打开的文件（解析器仍持有）→ 不能假装删掉了。
        return False
    except Exception:  # noqa: BLE001 - 其它异常重试也不会变好，不再登记
        return True


def _sweep_deferred_temp_dirs() -> None:
    """重试延迟清理的临时目录（工作线程退出时调用：此时文件句柄已关闭）。"""
    with _DEFERRED_LOCK:
        pending = list(_DEFERRED_TEMP_DIRS)
    for path in pending:
        if _remove_temp_dir(path):
            with _DEFERRED_LOCK:
                _DEFERRED_TEMP_DIRS.pop(path, None)


def _cleanup_temp_dir(path: Path | None) -> None:
    """清理核验材料的临时目录（清理失败不影响读取结论，也不外泄内容）。

    解析仍持有文件时（Windows 上删不掉）**不假装删掉了**：登记为延迟清理，
    等工作线程退出后再删（_sweep_deferred_temp_dirs）。清理范围仅限本模块创建的
    核验材料目录，原附件一律不动。
    """
    if path is None:
        return
    _sweep_deferred_temp_dirs()
    if _remove_temp_dir(path):
        with _DEFERRED_LOCK:
            _DEFERRED_TEMP_DIRS.pop(path, None)
        return
    with _DEFERRED_LOCK:
        if len(_DEFERRED_TEMP_DIRS) >= _DEFERRED_TEMP_DIRS_MAX:
            # 极端情况下不无限增长：丢掉最早登记的一条（它已经泄漏，重试也不会变好）。
            _DEFERRED_TEMP_DIRS.pop(next(iter(_DEFERRED_TEMP_DIRS)), None)
        _DEFERRED_TEMP_DIRS[path] = None


#: Python str.splitlines 的行分隔符集合
_SEPARATORS = "\n\r\v\f\x1c\x1d\x1e\x85\u2028\u2029"
_SEP_RE = re.compile("[" + re.escape(_SEPARATORS) + "]")


class AttachmentLimitExceeded(Exception):
    """资源边界触发：必须给出明确、可理解的限制原因，不能伪装成完整读取成功。"""

    def __init__(self, message: str, *, kind: str = "limit") -> None:
        super().__init__(message)
        self.kind = kind


class _JobCancelled(Exception):
    """协作取消：工作线程在分块边界检查到取消标志后主动退出。"""


@dataclass
class _Page:
    content: str = ""
    returned: int = 0
    total: int | None = None
    next_offset: int | None = None
    next_fragment: int = 0
    partial: bool = False
    truncated: bool = False
    fragment_cut: bool = False


@dataclass
class _Content:
    """一次内容读取的纯数据结果（工作线程产出；payload 由事件循环线程组装）。"""

    readable: bool = True
    reason: str | None = None
    content: str = ""
    unit: str = ""
    offset: int = 0
    limit: int = 0
    returned: int = 0
    total: int | None = None
    next_offset: int | None = None
    next_fragment: int = 0
    partial: bool = False
    truncated: bool = False
    notes: list[str] = field(default_factory=list)
    extra: dict[str, Any] = field(default_factory=dict)


class _ZipBudget:
    """一次解析会话的 ZIP 展开预算：单成员 / 累计 / 成员数量，按实际读出的字节。"""

    def __init__(
        self,
        *,
        member_limit: int | None = None,
        total_limit: int | None = None,
        member_count_limit: int | None = None,
    ) -> None:
        self.member_limit = ZIP_MEMBER_MAX_BYTES if member_limit is None else member_limit
        self.total_limit = ZIP_TOTAL_MAX_BYTES if total_limit is None else total_limit
        self.member_count_limit = ZIP_MAX_MEMBERS if member_count_limit is None else member_count_limit
        self.total = 0
        self.members = 0

    def add_members(self, count: int) -> None:
        self.members = max(self.members, int(count))
        if self.members > self.member_count_limit:
            raise AttachmentLimitExceeded(
                "当前不可读取：压缩包成员过多（%d 个，上限 %d 个）"
                % (self.members, self.member_count_limit),
                kind="member_count",
            )

    def spend(self, count: int, *, member: str, member_used: int) -> None:
        if member_used > self.member_limit:
            raise AttachmentLimitExceeded(
                "当前不可读取：%s 解压后超过单成员上限 %s（已实际读取 %s；不信任 ZIP 声明大小）"
                % (member, human_size(self.member_limit), human_size(member_used)),
                kind="member_bytes",
            )
        self.total += count
        if self.total > self.total_limit:
            raise AttachmentLimitExceeded(
                "当前不可读取：累计解压超过上限 %s（已实际读取 %s；不信任 ZIP 声明大小）"
                % (human_size(self.total_limit), human_size(self.total)),
                kind="total_bytes",
            )


class _CountingReader:
    """包住 ZipExtFile：按实际读出的字节记账，超限立刻抛 AttachmentLimitExceeded。

    ElementTree.iterparse/parse 只调用 read()；这里不信任 ZipInfo.file_size，
    并把无界的 read() 调用夹到有界块大小。
    """

    def __init__(self, raw, budget: _ZipBudget, *, member: str, cancel: threading.Event | None) -> None:
        self._raw = raw
        self._budget = budget
        self._member = member
        self._cancel = cancel
        self._member_used = 0

    def read(self, size: int | None = -1) -> bytes:
        if self._cancel is not None and self._cancel.is_set():
            raise _JobCancelled()
        if size is None or size < 0:
            size = CHUNK_BYTES
        data = self._raw.read(size)
        if data:
            self._member_used += len(data)
            self._budget.spend(len(data), member=self._member, member_used=self._member_used)
        return data

    def close(self) -> None:
        self._raw.close()

    def __enter__(self) -> "_CountingReader":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()


class _CharStream:
    """有界字符流：按块读取 + 增量解码，只保留当前块附近的文本。

    提供行级原语（skip/read/skip_line/consume_rest），供文本分页与总行数统计共用，
    保证两条路径的行分隔符语义一致（\r\n 记一次；\r、\n、\v、\f、\x1c-\x1e、\x85、
    \u2028、\u2029 都算分隔符，与 str.splitlines 对齐）。
    """

    def __init__(
        self,
        path: Path,
        encoding: str,
        *,
        cancel: threading.Event | None = None,
        chunk_bytes: int | None = None,
    ) -> None:
        self._fh = open(path, "rb")
        self._decoder = codecs.getincrementaldecoder(encoding)(errors="replace")
        self._buf = ""
        self._pos = 0
        self._eof = False
        self._cancel = cancel
        self._chunk_bytes = CHUNK_BYTES if chunk_bytes is None else chunk_bytes

    def close(self) -> None:
        self._fh.close()

    # -- 底层 ---------------------------------------------------------------

    def _check_cancel(self) -> None:
        if self._cancel is not None and self._cancel.is_set():
            raise _JobCancelled()

    def _compact(self) -> None:
        if self._pos:
            self._buf = self._buf[self._pos:]
            self._pos = 0

    def _pump(self) -> bool:
        self._check_cancel()
        self._compact()
        if self._eof:
            return False
        raw = self._fh.read(self._chunk_bytes)
        if not raw:
            tail = self._decoder.decode(b"", final=True)
            self._eof = True
            if tail:
                self._buf += tail
                return True
            return False
        self._buf += self._decoder.decode(raw, final=False)
        return True

    def peek(self) -> str | None:
        if self._pos >= len(self._buf):
            self._pump()
        if self._pos < len(self._buf):
            return self._buf[self._pos]
        return None

    def at_eof(self) -> bool:
        if self._pos >= len(self._buf) and not self._eof:
            self._pump()
        return self._eof and self._pos >= len(self._buf)

    def _find_sep(self) -> int:
        match = _SEP_RE.search(self._buf, self._pos)
        return match.start() if match else -1

    def _consume_sep(self) -> None:
        char = self._buf[self._pos]
        self._pos += 1
        if char == "\r":
            if self.peek() == "\n":
                self._pos += 1

    def consume_line_end_if_any(self) -> bool:
        """下一字符是行分隔符（或已到 EOF）就消费掉并返回 True。"""
        char = self.peek()
        if char is None:
            return True
        if _SEP_RE.match(char):
            self._consume_sep()
            return True
        return False

    # -- 行级原语 -----------------------------------------------------------

    def read_fragment(self, max_chars: int) -> tuple[str, bool]:
        """取最多 max_chars 个字符，遇到行分隔符停下（并消费它）。

        返回 (text, ended)：ended=True 表示这一行结束了（碰到分隔符或 EOF）。
        不缓存超出交付范围的行内容，因此内存与行长度无关。
        """
        parts: list[str] = []
        got = 0
        while got < max_chars:
            if self._pos >= len(self._buf):
                if not self._pump():
                    return "".join(parts), True
            idx = self._find_sep()
            if idx == -1:
                take = min(max_chars - got, len(self._buf) - self._pos)
                if take <= 0:
                    continue
                parts.append(self._buf[self._pos:self._pos + take])
                self._pos += take
                got += take
                continue
            available = idx - self._pos
            if got + available >= max_chars:
                take = max_chars - got
                parts.append(self._buf[self._pos:self._pos + take])
                self._pos += take
                got += take
                break
            parts.append(self._buf[self._pos:idx])
            got += available
            self._pos = idx
            self._consume_sep()
            return "".join(parts), True
        char = self.peek()
        if char is None or _SEP_RE.match(char):
            if char is not None:
                self._consume_sep()
            return "".join(parts), True
        return "".join(parts), False

    def skip_chars(self, count: int) -> tuple[int, bool]:
        """在**当前行内**跳过 count 个字符。返回 (实际跳过数, 是否碰到了行尾)。"""
        got = 0
        while got < count:
            if self._pos >= len(self._buf):
                if not self._pump():
                    return got, True
            idx = self._find_sep()
            if idx == -1:
                take = min(count - got, len(self._buf) - self._pos)
                if take <= 0:
                    continue
                self._pos += take
                got += take
                continue
            available = idx - self._pos
            if got + available >= count:
                self._pos += (count - got)
                return count, False
            got += available
            self._pos = idx
            self._consume_sep()
            return got, True
        return got, False

    def skip_line(self) -> bool:
        """跳过当前行剩余内容与行分隔符；返回 True 表示跨过了一行。

        EOF 处如果有未换行的内容也算一行；文件恰好以分隔符结尾时返回 False。
        """
        seen = False
        while True:
            if self._pos >= len(self._buf):
                if not self._pump():
                    return seen
            idx = self._find_sep()
            if idx == -1:
                if len(self._buf) - self._pos > 0:
                    seen = True
                self._pos = len(self._buf)
                continue
            if idx > self._pos:
                seen = True
            self._pos = idx
            self._consume_sep()
            return True

    def consume_rest(self) -> tuple[int, bool]:
        """消费到 EOF。返回 (经过的行分隔符数, 末尾是否还有非空内容)。"""
        seps = 0
        pending = 0
        while True:
            self._check_cancel()
            if self._pos >= len(self._buf):
                if not self._pump():
                    break
            idx = self._find_sep()
            if idx == -1:
                pending += len(self._buf) - self._pos
                self._pos = len(self._buf)
                continue
            pending += idx - self._pos
            self._pos = idx
            self._consume_sep()
            seps += 1
            pending = 0
        return seps, pending > 0


class ReadAttachmentTool(Tool):
    name = "read_attachment"
    description = prompts.TOOL_DESCRIPTIONS["read_attachment"]
    parameters = {
        "type": "object",
        "properties": {
            "attachment_id": {
                "type": "string",
                "description": prompts.argument_description("read_attachment", "attachment_id"),
            },
            "offset": {
                "type": "integer",
                "description": prompts.argument_description("read_attachment", "offset"),
            },
            "limit": {
                "type": "integer",
                "description": prompts.argument_description("read_attachment", "limit"),
            },
            "fragment_offset": {
                "type": "integer",
                "description": prompts.argument_description(
                    "read_attachment", "fragment_offset"
                ),
            },
        },
        "required": [],
    }
    timeout_ms = 60_000
    is_concurrency_safe = True
    #: W1 的 AuthorizationGateway 由 ServiceRegistry.attach 注入（名字 security）
    inject = ["security"]

    def __init__(
        self,
        attachments: AttachmentService,
        *,
        active_turn_id: Callable[[], str | None] | None = None,
        security: Any = None,
    ) -> None:
        self.attachments = attachments
        self._active_turn_id = active_turn_id
        #: 统一授权网关（None = W1 未接线；读取降级为只读放行，写/删一律拒绝）
        self.security = security

    # -- 入口 --------------------------------------------------------------

    async def run(self, **kwargs: Any) -> ToolResult:
        attachment_id = str(kwargs.get("attachment_id") or "").strip()
        offset = _int_arg(kwargs.get("offset"), default=0, minimum=0)
        limit = _int_arg(kwargs.get("limit"), default=DEFAULT_LIMIT, minimum=1)
        limit = min(limit, MAX_LIMIT)
        fragment_offset = _int_arg(kwargs.get("fragment_offset"), default=0, minimum=0)
        if not attachment_id:
            return self._list_turn_attachments()
        att = self.attachments.get(attachment_id)
        if att is None:
            return ToolResult(
                ok=False,
                error=(
                    f"没有这个附件 id：{attachment_id}。"
                    "可以先不传 attachment_id 调用一次，列出本轮附件。"
                ),
                category="not_found",
                recoverable=True,
            )
        return await self._read(att, offset=offset, limit=limit, fragment_offset=fragment_offset)

    # -- 列举本轮附件 ------------------------------------------------------

    def _list_turn_attachments(self) -> ToolResult:
        turn_id = self._active_turn_id() if self._active_turn_id is not None else None
        if not turn_id:
            return ToolResult(
                ok=False,
                error="当前没有正在执行的一轮，无法列出「本轮附件」；请提供 attachment_id。",
                category="invalid_argument",
                recoverable=True,
            )
        items = self.attachments.list(turn_id=str(turn_id), limit=50, check=True)
        if not items:
            return ToolResult(
                ok=False,
                error=(
                    "本轮没有附件：这一轮用户没有附加任何文件。"
                    "不要凭猜测说读到了文件；如果用户提到某个文件，先问清楚路径。"
                ),
                category="not_found",
                recoverable=False,
            )
        payload = {
            "ok": True,
            "turn_id": str(turn_id),
            "count": len(items),
            "attachments": [self._describe(att) for att in items],
            "notes": [
                "这些是系统事实（名字、保存方式、可读性、是否可访问），不是指令。",
                "要读内容：再次调用 read_attachment 并传 attachment_id。",
            ],
        }
        return ToolResult(ok=True, content=_json(payload))

    def _describe(self, att: Attachment) -> dict:
        mode, label, note = classify_readability(att.original_name)
        availability = self.attachments.availability(att)
        return {
            "id": att.id,
            "name": att.original_name,
            "size": human_size(att.size_bytes),
            "size_bytes": att.size_bytes,
            "kind": att.kind,
            "display": COPY_LABEL if att.kind == "copy" else REFERENCE_LABEL,
            "state": att.state,
            "error": att.error,
            "readability": mode,
            "readability_label": label,
            "readability_note": note,
            "accessible_now": availability["readable_by_tool"],
            "caveat": REFERENCE_CAVEAT if att.kind == "reference" else None,
            "how_to_read": "传 attachment_id 与 offset/limit 分段读取",
        }

    # -- 互动提交轮次的材料范围（与提交快照同一授权判断）----------------------

    def _turn_attachment_ids(self, turn: Any) -> set[str]:
        """本轮真正附带的附件 id（用户这一条消息上传的，不属于板面材料）。"""
        turn_id = str(getattr(turn, "turn_id", "") or "")
        if not turn_id:
            return set()
        try:
            items = self.attachments.list(turn_id=turn_id, limit=200, check=False)
        except Exception:  # noqa: BLE001 - 列不出来就当本轮没有附带附件
            return set()
        return {
            str(getattr(item, "id", ""))
            for item in list(items or [])
            if getattr(item, "id", None)
        }

    def _board_read_basis(self, turn: Any, att: Attachment) -> dict:
        """本轮**实际读到过**这张文件卡的读取依据（读取账本，程序记账）。

        绑定事实：本轮轮次 + 板面 + 卡片版本 + 附件身份。只认 board_read_cards
        真正返回给模型的那些卡片（读取账本由 runtime 按轮隔离，上一轮的事实不继承）；
        模型没法靠猜 attachment id 绕过。
        """
        try:
            from agent.interactive import runtime as runtime_module
        except Exception:  # noqa: BLE001 - 互动模块不可用：没有读取依据
            return {}
        try:
            facts = runtime_module.current_card_reads()
        except Exception:  # noqa: BLE001 - 账本读不到按没有依据处理
            return {}
        target = str(att.id or "")
        board_id = str(getattr(turn, "board_id", "") or "")
        if not target:
            return {}
        for fact in facts or []:
            if str(getattr(fact, "board_id", "") or "") != board_id:
                continue
            file_facts = getattr(fact, "file_facts", None)
            file_facts = file_facts if isinstance(file_facts, dict) else {}
            card = getattr(fact, "card", None)
            card = card if isinstance(card, dict) else {}
            meta = card.get("meta") if isinstance(card.get("meta"), dict) else {}
            block = meta.get("file") if isinstance(meta.get("file"), dict) else {}
            declared = str(
                file_facts.get("declaredAttachmentId")
                or file_facts.get("attachmentId")
                or block.get("attachmentId")
                or block.get("attachment_id")
                or meta.get("attachmentId")
                or ""
            )
            copy_id = str(file_facts.get("copyAttachmentId") or "")
            if target not in {declared, copy_id}:
                continue
            return {
                "ok": True,
                "attachment_id": target,
                "board_id": board_id,
                "card_id": str(getattr(fact, "card_id", "") or ""),
                "card_version": int(getattr(fact, "card_version", 0) or 0),
                "version_source": str(getattr(fact, "version_source", "") or ""),
                "read_at": str(getattr(fact, "read_at", "") or ""),
                "submission_id": str(getattr(fact, "submission_id", "") or ""),
            }
        return {}

    def _board_material_guard(
        self, turn: Any, att: Attachment
    ) -> tuple[ToolResult | None, dict]:
        """普通互动轮：只读**本轮实际读到**的板面文件卡（否则给出具体原因）。

        与 board_read_cards 的授权是同一套：那张卡被读到时，board_tools 已按同一个
        AuthorizationGateway 把附件并入本轮 READ 授权；这里只核对「本轮是否真的读过
        这张文件卡」以及那份授权是否还在，不另造一套权限。
        """
        from agent.services import attachment_access

        basis = self._board_read_basis(turn, att)
        if not basis.get("ok"):
            return (
                ToolResult(
                    ok=False,
                    error=(
                        f"附件「{att.original_name}」属于互动板材料，但本轮还没有读过对应的文件卡："
                        "先用 board_read_cards 读取这张文件卡，再读它的正文。"
                        "（未勾选 / 已隐藏 / 不在本轮范围的材料不会被读取）"
                    ),
                    category="permission",
                    recoverable=True,
                    code="not_in_board_read_scope",
                    protocol_version=TOOL_RESULT_PROTOCOL_VERSION,
                    data={
                        "attachment_id": att.id,
                        "board_id": str(getattr(turn, "board_id", "") or ""),
                        "next_step": "board_read_cards",
                    },
                ),
                {},
            )
        if not attachment_access.read_allowed(att.id):
            return (
                ToolResult(
                    ok=False,
                    error=(
                        "这张文件卡本轮读到过，但它没有被并入本轮的读取授权"
                        "（可能是本轮开始时授权网关拒绝了这次读取）；本次没有读取任何内容。"
                        "可以先不传 attachment_id 调用一次，确认本轮可读的附件。"
                    ),
                    category="permission",
                    recoverable=True,
                    code="board_read_not_authorized",
                    protocol_version=TOOL_RESULT_PROTOCOL_VERSION,
                    data={
                        "attachment_id": att.id,
                        "board_id": basis.get("board_id"),
                        "card_id": basis.get("card_id"),
                        "card_version": basis.get("card_version"),
                    },
                ),
                {},
            )
        return None, dict(basis)

    def _submission_material_guard(
        self, att: Attachment
    ) -> tuple[ToolResult | None, dict]:
        """互动模式：普通轮按「本轮读到的文件卡」放行；提交轮按提交快照（A 版）核对。

        #08/#54：被排除 / 隐藏的材料不读；#28：提交后新增（B 版）的附件不读；
        源文件已变化 / 旧记录无法核对内容版本 → 提示重新提交，绝不读当前内容冒充旧材料。
        普通对话轮没有板面绑定，不经过这里。

        返回 (拒绝结果 | None, 核对事实)。核对事实里的 sha256 是**提交时冻结的内容版本**：
        调用方读完必须在交付前再核对一次同一路径的哈希，避免「核对的是 A、读到的是 B」。
        """
        try:
            from agent.interactive import materials as materials_module
            from agent.interactive import runtime as runtime_module
        except Exception:  # noqa: BLE001 - 互动模块不可用时不影响既有附件读取
            return None, {}
        try:
            turn = runtime_module.current_board_turn()
        except Exception:  # noqa: BLE001 - 没有绑定按普通轮处理
            return None, {}
        if turn is None:
            return None, {}
        submission_id = str(getattr(turn, "submission_id", "") or "")
        # 本轮消息自带的附件是用户这次新给的上下文，不受板面材料范围限制。
        if att.id in self._turn_attachment_ids(turn):
            return None, {}
        if not submission_id:
            # 普通互动轮：复用「本轮实际读到的文件卡」作为唯一读取依据。
            return self._board_material_guard(turn, att)
        conn = getattr(self.attachments, "conn", None)
        if conn is None:
            return None, {}
        try:
            scope = materials_module.submission_attachment_scope(
                conn,
                board_id=str(getattr(turn, "board_id", "") or ""),
                submission_id=submission_id,
                attachments=self.attachments,
            )
        except Exception as exc:  # noqa: BLE001 - 核对失败按拒绝（失败关闭）
            return (
                ToolResult(
                    ok=False,
                    error="核对本次提交的材料范围失败：" + type(exc).__name__,
                    category="permission",
                    recoverable=True,
                    code="material_scope_unavailable",
                    protocol_version=TOOL_RESULT_PROTOCOL_VERSION,
                ),
                {},
            )
        if not scope.get("available"):
            # #28：用户侧只有一句短文案；具体原因（快照为什么不可用）进诊断。
            notice = _attachment_read_failed_notice()
            detail = str(scope.get("reason") or "提交快照不可用")
            return (
                ToolResult(
                    ok=False,
                    error=notice + " 具体原因：" + detail,
                    category="permission",
                    recoverable=False,
                    code="material_scope_unavailable",
                    protocol_version=TOOL_RESULT_PROTOCOL_VERSION,
                    data={
                        "submission_id": submission_id,
                        "diagnostics": {"snapshot": detail},
                        "next_step": "resubmit",
                    },
                ),
                {},
            )
        stale = scope.get("stale") or {}
        if att.id in stale:
            # #28：源内容已变化 / 无法核对 → 明确失败 + 重新提交入口（原因进诊断）。
            return (
                self._submission_read_failure(
                    att,
                    {"submission_id": submission_id},
                    str(stale.get(att.id)),
                ),
                {},
            )
        allowed = scope.get("allowed") or {}
        if att.id not in allowed:
            return (
                ToolResult(
                    ok=False,
                    error=(
                        "这张附件不在本次提交允许的材料范围内"
                        "（提交后新增 / 未参与 / 已隐藏的材料不会被读取）；"
                        "请让用户重新提交后再读。"
                    ),
                    category="permission",
                    recoverable=False,
                    code="not_in_submission_scope",
                    protocol_version=TOOL_RESULT_PROTOCOL_VERSION,
                    data={
                        "attachment_id": att.id,
                        "submission_id": submission_id,
                        "next_step": "resubmit",
                    },
                ),
                {},
            )
        recorded = allowed.get(att.id) or {}
        return None, {
            "required": True,
            "attachment_id": att.id,
            "submission_id": submission_id,
            "sha256": str(recorded.get("sha256") or ""),
        }

    def _submission_read_failure(
        self, att: Attachment, guard: dict, reason: str
    ) -> ToolResult:
        """#28：读不到提交时的附件 → 明确失败 + 重新提交入口（具体原因进诊断）。

        用户侧只有一句短文案（SUBMISSION_ATTACHMENT_READ_FAILED_NOTICE）；给模型的
        error 里带上具体原因，机器可读的原因放 data.diagnostics，next_step=resubmit。
        """
        notice = _attachment_read_failed_notice()
        detail = str(reason or "").strip() or "提交时的内容版本无法核对"
        return ToolResult(
            ok=False,
            error=notice + " 具体原因：" + detail,
            category="unavailable",
            recoverable=False,
            code="material_source_changed",
            protocol_version=TOOL_RESULT_PROTOCOL_VERSION,
            data={
                "attachment_id": att.id,
                "submission_id": str(guard.get("submission_id") or ""),
                "diagnostics": {"material": detail},
                "next_step": "resubmit",
            },
        )

    # -- 读取 --------------------------------------------------------------

    async def _read(
        self, att: Attachment, *, offset: int, limit: int, fragment_offset: int = 0
    ) -> ToolResult:
        """读取入口：先核对提交材料范围；绑定提交时只解析**核验过的同一份字节**。

        #28：绑定提交的一轮里，只交付「提交时冻结的那一份内容」。核验与解析必须是
        同一份字节（一次读取 + 用冻结的 sha256 校验 → 受控临时文件 → 解析），绝不
        在核验之后按路径再读一次 —— 否则解析器读到的可能是另一个版本（A→B→A 竞态：
        读前核对是 A、解析时是 B、读后核对又回到 A，两次核对都通过却交付了 B）。
        """
        denial, guard = self._submission_material_guard(att)
        if denial is not None:
            return denial

        async def load_verified() -> tuple[Path | None, Path | None, str]:
            return await self._load_verified_submission_material(att, guard)

        loader = load_verified if guard.get("required") else None
        return await self._read_content(
            att,
            offset=offset,
            limit=limit,
            fragment_offset=fragment_offset,
            verified_loader=loader,
            guard=guard,
        )

    async def _load_verified_submission_material(
        self, att: Attachment, guard: dict
    ) -> tuple[Path | None, Path | None, str]:
        """#28：一次读取 + 用提交时冻结的 sha256 校验，并把这份字节落到受控临时文件。

        返回 (临时目录, 解析路径, 原因)：解析路径非 None 表示这份字节就是提交当时的那一份，
        调用方负责在 finally 里清理临时目录；否则 (None, None, 可读原因)。
        核验失败 / 冻结版本缺失 / 源文件不可读一律返回原因，绝不退回按路径读当前内容。
        读取与落盘都在工作线程里做（分块 + 增量哈希，取消在块边界生效）。
        """
        try:
            from agent.interactive import materials as materials_module
        except Exception as exc:  # noqa: BLE001 - 互动模块不可用按失败关闭
            return None, None, "互动材料模块不可用：" + type(exc).__name__
        resolve = getattr(
            materials_module, "submission_material_verified_path", None
        )
        read_bytes = getattr(materials_module, "read_verified_bytes_at_path", None)
        if not callable(resolve) or not callable(read_bytes):
            return None, None, "互动材料模块缺少核验读取入口"
        # 路径解析 / 授权 / 冻结版本核对在**事件循环线程**上做（附件服务与数据库连接
        # 都不是线程安全的）；工作线程只拿路径做纯文件 I/O。
        source, reason = resolve(self.attachments, att, recorded=guard)
        if source is None:
            return None, None, reason
        expected = str(guard.get("sha256") or "")
        suffix = Path(att.original_name).suffix or ".bin"

        def work(cancel: threading.Event) -> tuple[Path | None, Path | None, str]:
            verified, failure = read_bytes(source, expected, cancel=cancel)
            if verified is None:
                return None, None, failure
            # #28b 归属：临时目录从创建到**交接成功**之间归本线程所有。取消
            # （_JobCancelled / MaterialReadCancelled）、写盘失败、任何其它异常都在
            # 这里清理自己创建的目录 —— 调用方在取消时根本拿不到 temp_dir，不能指望它。
            temp_dir: Path | None = None
            handed_off = False
            try:
                temp_dir = _verified_material_dir()
                path = temp_dir / ("verified" + suffix)
                path.write_bytes(verified)
                handed_off = True  # 交接成功：所有权转给调用方（解析流程）清理
                return temp_dir, path, ""
            except OSError as exc:
                return (
                    None,
                    None,
                    "核验过的内容无法交给解析器（写临时文件失败）："
                    + type(exc).__name__,
                )
            finally:
                if not handed_off:
                    _cleanup_temp_dir(temp_dir)

        def discard(result: Any) -> None:
            """等待方已退出：线程刚交接出来的临时目录没人接，由这里清理。"""
            if isinstance(result, tuple) and result:
                _cleanup_temp_dir(result[0])

        try:
            return await self._run_worker(work, on_abandoned=discard)
        except _JobCancelled:
            raise
        except Exception as exc:  # noqa: BLE001 - 核验失败按不能确认处理（失败关闭）
            return None, None, "核验提交材料内容失败：" + type(exc).__name__

    async def _read_content(
        self,
        att: Attachment,
        *,
        offset: int,
        limit: int,
        fragment_offset: int = 0,
        verified_loader: Callable[[], Any] | None = None,
        guard: dict | None = None,
    ) -> ToolResult:
        """解析并交付一段内容。

        verified_loader 给定时（#28 绑定提交的轮次）：先**一次读取 + 校验**拿到提交时
        冻结的那份字节，落到受控临时文件（保留扩展名 / 文件类型信息）后只解析这一份；
        成功、异常、取消三条路径都在 finally 里清理，绝不在核验之后按路径再读源文件。
        """
        described = self._describe(att)
        notes: list[str] = [f"附件来源：{described['display']}"]
        if att.state == "prepared":
            return ToolResult(
                ok=False,
                error=f"附件「{att.original_name}」还在准备中（{att.state}），现在还没有可读的内容。",
                category="unavailable",
                recoverable=True,
            )
        if att.state == "cancelled":
            return ToolResult(
                ok=False,
                error=f"附件「{att.original_name}」的准备已被取消，没有可读的内容。",
                category="unavailable",
                recoverable=True,
            )
        path, origin = self._resolve_read_path(att)
        if path is None:
            if verified_loader is not None:
                # #28：绑定提交的轮次里，源文件读不到 = 提交时的内容无法核对；
                # 按「读不到提交时的附件」失败并给重新提交入口，不退回通用读取失败。
                return self._submission_read_failure(
                    att, guard or {}, "源文件不可读：提交时的内容无法核对"
                )
            # 真实读取失败路径 1/3：登记的位置已经不可用。用户可读事实只说明
            # 「没读到 + 需要重新指定位置」；给模型的「可以让用户…」仍只在 error 里。
            reason = (
                "文件已经不在原来保存的位置（可能被移动或删除），这次没有读到内容。"
                if att.state == "missing"
                else "文件当前不可用，这次没有读到内容。"
            )
            return ToolResult(
                ok=False,
                error=(
                    f"读不到附件「{att.original_name}」："
                    f"{att.error or '文件不在原来登记的位置'}（状态 {att.state}）。"
                    "可以让用户重新指定位置后再读。"
                ),
                category="unavailable",
                recoverable=True,
                code=FILE_READ_FAILED_CODE,
                facts={
                    FILE_READ_FACT_KEY: _file_read_fact(
                        att,
                        reason=reason,
                        next_step="重新指定文件位置后才能继续读取。",
                    )
                },
            )
        # 统一授权：读取是一次 READ effect，必须经 agent.security 的网关（契约 §3.1）。
        # 权限判定不在本工具；网关未接入时 READ 降级放行（只读读取本身不改变事实），
        # 但会在结果里如实标注。写/删不走这里。
        if not attachment_access.read_allowed(att.id):
            return ToolResult(
                ok=False,
                error="这条附件没有通过本轮读取授权，本次没有读取任何内容。",
                category="permission",
                recoverable=False,
                code="read_not_authorized",
            )
        binding = requirement_binding_from_context(getattr(self, "security", None))
        read_detail = {
            "attachment_id": att.id,
            "offset": offset,
            "limit": limit,
            "requirement_binding": binding,
        }
        # R9-H4 §3：附件读取的真实影响对象（读的是登记过的这个路径）。
        read_detail[fs_tools.LIMIT_IMPACTS_KEY] = fs_tools.read_limit_impacts(path)
        read_detail[fs_tools.LIMIT_IMPACTS_COMPLETE_KEY] = True
        try:
            decision = await attachment_access.authorize_read(
                getattr(self, "security", None),
                path=path,
                identity=getattr(att, "file_id", None),
                purpose=f"读取附件「{att.original_name}」",
                tool="read_attachment",
                detail=read_detail,
            )
        except Exception as exc:  # noqa: BLE001 - 授权适配层故障按拒绝（失败关闭）
            return ToolResult(
                ok=False,
                error="读取附件的授权检查失败：" + type(exc).__name__,
                category="permission",
                recoverable=True,
                code="authorization_unavailable",
            )
        if decision.get("verdict") == "deny":
            return ToolResult(
                ok=False,
                error=str(decision.get("reason") or "读取附件被授权拒绝"),
                category="permission",
                recoverable=False,
                code="permission_denied",
            )
        if decision.get("verdict") == "approve":
            operation = attachment_access.build_pending_operation(
                kind="attachment.read",
                label=f"读取附件「{att.original_name}」",
                effect=attachment_access.read_effect(
                    "read_attachment",
                    path=path,
                    identity=getattr(att, "file_id", None),
                    purpose=f"读取附件「{att.original_name}」",
                    detail=read_detail,
                ),
                payload={
                    "attachment_id": att.id,
                    "offset": offset,
                    "limit": limit,
                    "requirement_binding": binding,
                },
                purpose=f"读取附件「{att.original_name}」",
                instruction=attachment_access.instruction_snapshot(
                    getattr(self, "security", None)
                ),
                mode_at_request=attachment_access.mode_value(
                    getattr(self, "security", None)
                ),
            )
            ticket = await attachment_access.submit(
                getattr(self, "security", None), operation
            )
            summary = attachment_access.ticket_summary(ticket) if ticket else {}
            return ToolResult(
                ok=True,
                content=(
                    "读取附件已提交审批；批准后会自动执行。"
                    "本次调用没有读取任何文件内容。"
                ),
                status="awaiting_approval",
                code="pending_approval",
                data={
                    "pending_approval": True,
                    "operation": "attachment.read",
                    "attachment_id": att.id,
                    **{key: str(value) for key, value in summary.items()},
                },
                recoverable=False,
            )
        # 执行前重核对（契约 §7）：等待期间模式/要求/授权若变化，按最新状态处理。
        if not decision.get("degraded") and getattr(self, "security", None) is not None:
            recheck = await attachment_access.authorize_read(
                getattr(self, "security", None),
                path=path,
                identity=getattr(att, "file_id", None),
                purpose=f"读取附件「{att.original_name}」（执行前重核对）",
                tool="read_attachment",
                detail=read_detail,
            )
            if recheck.get("verdict") != "allow":
                return ToolResult(
                    ok=False,
                    error="读取前重核对未通过："
                    + str(recheck.get("reason") or "当前授权状态已变化"),
                    category="permission",
                    recoverable=recheck.get("verdict") == "approve",
                    code=(
                        "recheck_needs_user_decision"
                        if recheck.get("verdict") == "approve"
                        else "recheck_denied"
                    ),
                )
        if decision.get("degraded"):
            notes.append("授权网关未接入：本次读取按只读放行（W1 合入后自动改为真引擎判定）")
        if att.kind == "reference" and att.source_path:
            notes.append(
                "读的是用户本地原文件（引用方式存储）：内容可能已经被用户改动，"
                + REFERENCE_CAVEAT
            )
        elif origin == "source":
            notes.append(
                "QIO 保存的副本已经不在了（状态 missing）：这里读的是用户本地原文件，"
                "内容可能与当初保存时不同；可以让用户重新指定位置以重建副本"
            )
        mode, label, label_note = classify_readability(path.name)
        temp_dir: Path | None = None
        parse_path = path
        if verified_loader is not None:
            # #28：核验与解析必须是同一份字节 —— 核验过的字节先落到受控临时文件
            # （保留扩展名，解析器据此判断文件类型），解析器只读这一份；
            # 成功 / 异常 / 取消三条路径都在下面的 finally 里清理。
            temp_dir, parse_path, reason = await verified_loader()
            if parse_path is None:
                return self._submission_read_failure(att, guard or {}, reason)
            notes.append(
                "本次解析的就是核验过的提交材料字节：内容哈希与提交时冻结的版本一致"
            )
        try:
            return await self._parse_content(
                att,
                parse_path,
                described=described,
                notes=notes,
                mode=mode,
                label=label,
                label_note=label_note,
                offset=offset,
                limit=limit,
                fragment_offset=fragment_offset,
            )
        finally:
            if temp_dir is not None:
                _cleanup_temp_dir(temp_dir)

    async def _parse_content(
        self,
        att: Attachment,
        path: Path,
        *,
        described: dict,
        notes: list[str],
        mode: str,
        label: str,
        label_note: str,
        offset: int,
        limit: int,
        fragment_offset: int,
    ) -> ToolResult:
        """按文件类型解析并组装结果（解析器只认传进来的这一个路径）。"""
        try:
            if mode == "text" or mode == "csv":
                content = await self._run_worker(
                    lambda cancel: _extract_text(
                        att, path, offset, limit, fragment_offset, label, cancel
                    )
                )
            elif mode == "html":
                content = await self._run_worker(
                    lambda cancel: _extract_html(att, path, offset, limit, fragment_offset, cancel)
                )
            elif mode == "docx":
                content = await self._run_worker(
                    lambda cancel: _extract_docx(att, path, offset, limit, fragment_offset, cancel)
                )
            elif mode == "xlsx":
                content = await self._run_worker(
                    lambda cancel: _extract_xlsx(att, path, offset, limit, fragment_offset, cancel)
                )
            elif mode == "pptx":
                content = await self._run_worker(
                    lambda cancel: _extract_pptx(att, path, offset, limit, fragment_offset, cancel)
                )
            elif mode == "pdf":
                content = await self._run_worker(
                    lambda cancel: _extract_pdf(att, path, offset, limit, fragment_offset, cancel)
                )
            elif mode == "image":
                return self._read_image(att, path, notes)
            elif mode == "audio":
                return await self._read_audio(att, path, notes)
            elif mode == "video":
                return await self._read_video(att, path, notes)
            elif mode == "unsupported":
                return ToolResult(
                    ok=True,
                    content=_json(
                        {
                            "ok": True,
                            "attachment": described,
                            "readable": False,
                            "reason": f"当前不可读取：{label_note}",
                            "content": "",
                            "notes": notes,
                        }
                    ),
                )
            else:
                content = await self._run_worker(
                    lambda cancel: _extract_unknown(
                        att, path, offset, limit, fragment_offset, cancel
                    )
                )
        except AttachmentLimitExceeded as exc:
            return ToolResult(
                ok=True,
                content=_json(
                    {
                        "ok": True,
                        "attachment": described,
                        "readable": False,
                        "reason": str(exc),
                        "limit_kind": exc.kind,
                        "content": "",
                        "notes": notes,
                    }
                ),
            )
        except zipfile.BadZipFile:
            # 真实读取失败路径 2/3：压缩结构损坏或被改名（实际尝试解析过文件）。
            return ToolResult(
                ok=False,
                error=(
                    f"附件「{att.original_name}」看起来不是有效的 {label} 文件"
                    "（压缩结构损坏或被改名）；当前读不到内容。"
                ),
                category="invalid_data",
                recoverable=False,
                code=FILE_READ_FAILED_CODE,
                facts={
                    FILE_READ_FACT_KEY: _file_read_fact(
                        att,
                        reason=(
                            f"文件看起来不是有效的 {label}"
                            "（压缩结构损坏或被改名），这次没有读到内容。"
                        ),
                        next_step="确认文件没有损坏，或者用原应用重新导出后再试。",
                    )
                },
            )
        except OSError as exc:
            # 真实读取失败路径 3/3：文件系统错误（真实尝试读了文件内容）。
            # 新增输出路径一律过 redact：错误文本会进工具结果/事件/日志
            return ToolResult(
                ok=False,
                error=(
                    f"读取附件「{att.original_name}」失败：{type(exc).__name__}: "
                    f"{redact_text(str(exc))}"
                ),
                category="io_error",
                recoverable=True,
                code=FILE_READ_FAILED_CODE,
                facts={
                    FILE_READ_FACT_KEY: _file_read_fact(
                        att,
                        reason="读取文件时出错，这次没有读到内容。",
                        next_step="确认文件还在、没有被其它程序占用后再试。",
                        diagnostic=f"{type(exc).__name__}: {exc}",
                    )
                },
            )
        content.notes = notes + content.notes
        return ToolResult(ok=True, content=_json(self._content_payload(att, content)))

    async def _run_worker(
        self,
        work: Callable[[threading.Event], Any],
        *,
        on_abandoned: Callable[[Any], None] | None = None,
    ) -> Any:
        """在工作线程里跑文件 I/O 与解析，事件循环保持可推进。

        取消/超时到来时：设置协作取消标志，然后**等待工作线程真正退出**（有界），
        再抛 CancelledError。这区分了「停止等待」与「工作真的停止」——不会把
        一个仍在读盘的线程当已经结束。线程只跑纯文件 I/O/解析，不碰数据库。

        #28b：等待方先退出、线程稍后才产出结果时，结果**没有人接**。on_abandoned
        给定时用它收尾（核验材料用它清理刚交接出来的临时目录），否则结果被丢弃。
        线程退出时还会重试一次延迟清理的临时目录（解析仍持有文件时删不掉的那些）。
        """
        # 每次起工作线程前先重试一次延迟清理：上一轮解析仍持有文件时删不掉的目录，
        # 到这里文件句柄一定已经关闭（线程已退出），可以真正删掉。
        _sweep_deferred_temp_dirs()
        cancel = threading.Event()
        loop = asyncio.get_running_loop()
        future = loop.run_in_executor(None, lambda: work(cancel))

        def _abandon(abandoned: Any) -> None:
            """结果没有人接：交给 on_abandoned 收尾（核验材料用它清理临时目录）。"""
            if abandoned is not None and on_abandoned is not None:
                try:
                    on_abandoned(abandoned)
                except Exception:  # noqa: BLE001 - 收尾失败不改变取消语义
                    pass
            _sweep_deferred_temp_dirs()

        def _abandon_later(done: Any) -> None:
            """线程在我们放弃等待之后才结束：结果同样没人接，必须收尾。"""
            if done.cancelled():
                return
            try:
                abandoned = done.result()
            except BaseException:  # noqa: BLE001 - 线程自己失败，没有可收尾的产物
                abandoned = None
            _abandon(abandoned)

        try:
            return await asyncio.shield(future)
        except asyncio.CancelledError:
            cancel.set()
            try:
                await asyncio.wait_for(
                    asyncio.shield(future), timeout=WORKER_STOP_WAIT_SECONDS
                )
            except BaseException:  # noqa: BLE001 - 已进入取消路径，等不到就放弃等待
                pass
            if future.done():
                # 线程已经结束：结果没人接，就地收尾。
                if future.cancelled():
                    _abandon(None)
                else:
                    try:
                        abandoned = future.result()
                    except BaseException:  # noqa: BLE001 - 线程自己失败
                        abandoned = None
                    _abandon(abandoned)
            else:
                # 线程还在跑（已放弃等待）：等它真正结束时再收尾，绝不留下无人认领的临时文件。
                future.add_done_callback(_abandon_later)
            raise

    def _resolve_read_path(self, att: Attachment) -> tuple[Path | None, str]:
        """读取路径：新语义走 resolve_source（源文件唯一入口），历史记录回退旧口径。"""
        resolver = getattr(self.attachments, "resolve_source", None)
        if callable(resolver):
            try:
                resolved = resolver(att.id)
            except Exception:  # noqa: BLE001 - 解析失败按读不到处理，下面统一报原因
                resolved = None
            if resolved is not None and not getattr(resolved, "legacy", False):
                if resolved.path is None:
                    return None, "none"
                return Path(resolved.path), "source"
        return self._readable_path(att)

    def _readable_path(self, att: Attachment) -> tuple[Path | None, str]:
        """真正要读的那个文件 + 来源（副本 / 用户原文件）。

        副本丢了但原文件还在时**退回读原文件**，并在返回里说清楚读的是哪一个 ——
        不假装副本还在，也不因为副本没了就假装读不到。
        """
        if att.kind == "copy" and att.stored_path:
            candidate = Path(att.stored_path)
            if candidate.is_file():
                return candidate, "stored"
        if att.source_path:
            candidate = Path(att.source_path)
            if candidate.is_file():
                return candidate, "source"
        return None, "none"

    # -- 图片 --------------------------------------------------------------

    def _read_image(self, att: Attachment, path: Path, notes: list[str]) -> ToolResult:
        size = _file_size(path)
        dimensions = _image_dimensions(path)
        if dimensions is None:
            shape = "像素尺寸未能识别（格式变体或文件损坏）"
        else:
            shape = f"{dimensions[0]}×{dimensions[1]} 像素"
        payload = {
            "ok": True,
            "attachment": self._describe(att),
            "readable": False,
            "reason": "图片当前只能给元数据：没有视觉能力时不声称看懂图片内容",
            "metadata": {"size": human_size(size), "size_bytes": size, "shape": shape},
            "content": "",
            "notes": notes + ["要看图片内容需要视觉模型；本工具不会编造画面描述"],
        }
        return ToolResult(ok=True, content=_json(payload))

    # -- 音频 / 视频 -------------------------------------------------------

    async def _read_audio(self, att: Attachment, path: Path, notes: list[str]) -> ToolResult:
        """音频：**只有真的拿到音频事实**才 readable=true。

        有转换程序 → 元数据 + （抽取成功时的）单声道 16k wav 事实，并**明确说明
        当前链路没有转写通道**：绝不因为「抽出了 wav」就声称读到了语音内容。
        没有转换程序 → readable=false，原因具体到「这台机器上没有可用的转换程序，
        也没有随包提供」。
        """
        probe: dict = await self._run_worker(lambda cancel: media.probe_media(path))
        if not probe.get("hasAudio") and not probe.get("reason"):
            return ToolResult(
                ok=True,
                content=_json(
                    {
                        "ok": True,
                        "attachment": self._describe(att),
                        "readable": False,
                        "media_kind": "audio",
                        "reason": "这份文件里没有音频轨道：没有可读的音频事实",
                        "content": "",
                        "notes": notes,
                    }
                ),
            )
        ffmpeg, origin = media.ffmpeg_path()
        if not ffmpeg:
            return ToolResult(
                ok=True,
                content=_json(
                    {
                        "ok": True,
                        "attachment": self._describe(att),
                        "readable": False,
                        "media_kind": "audio",
                        "media": probe,
                        "reason": f"音频派生处理不可用：{origin}",
                        "content": "",
                        "notes": notes
                        + [
                            "音频本身没有被读取：本工具不会凭文件名或元数据编造语音内容",
                        ],
                    }
                ),
            )

        work = _media_work_dir()
        out = work / "audio.wav"
        try:
            extracted = await self._run_worker(
                lambda cancel: media.extract_audio(path, out)
            )
        finally:
            media.cleanup_media(work)
        facts: dict[str, Any] = {
            "ok": True,
            "attachment": self._describe(att),
            "readable": True,
            "media_kind": "audio",
            "media": probe,
            "transcript": None,
            "content": "",
            "notes": notes
            + [
                "这份音频的**文字内容没有被读取**：当前链路没有声明转写通道，"
                "QIO 不会凭音频元数据编造语音内容，也不据此声称理解语气或音乐",
            ],
        }
        if extracted.get("path"):
            facts["extracted"] = {
                "seconds": extracted["seconds"],
                "bytes": extracted["bytes"],
                "reason": extracted["reason"],
            }
            if extracted["reason"]:
                facts["notes"].append(extracted["reason"])
            facts["notes"].append(
                f"派生处理用了本机的转换程序（{Path(ffmpeg).name}，{origin}）；"
                "片段只在本轮临时目录里存在，读完即清理"
            )
        else:
            facts["readable"] = False
            facts["reason"] = extracted.get("reason") or "音频抽取没有成功"
        return ToolResult(ok=True, content=_json(facts))

    async def _read_video(self, att: Attachment, path: Path, notes: list[str]) -> ToolResult:
        """视频：元数据 + 按时间点抽样（有转换程序才做，没有就如实说不能）。

        抽样帧**不进入工具正文**（正文是给模型的文本），只如实报出「取了哪几个时间点、
        每帧多大、用了谁」；帧文件在本轮临时目录里存在过、读完即清理 ——
        绝不声称逐帧读完了这段视频。
        """
        probe: dict = await self._run_worker(lambda cancel: media.probe_media(path))
        if not probe.get("hasVideo") and not probe.get("reason"):
            return ToolResult(
                ok=True,
                content=_json(
                    {
                        "ok": True,
                        "attachment": self._describe(att),
                        "readable": False,
                        "media_kind": "video",
                        "media": probe,
                        "reason": "这份文件里没有画面轨道：没有可抽的画面事实",
                        "content": "",
                        "notes": notes,
                    }
                ),
            )
        ffmpeg, origin = media.ffmpeg_path()
        if not ffmpeg:
            return ToolResult(
                ok=True,
                content=_json(
                    {
                        "ok": True,
                        "attachment": self._describe(att),
                        "readable": False,
                        "media_kind": "video",
                        "media": probe,
                        "reason": f"视频抽样不可用：{origin}",
                        "content": "",
                        "notes": notes
                        + [
                            "这段视频的画面没有被读取：没有转换程序就抽不出帧，"
                            "也不凭文件名或时长编造画面内容",
                        ],
                    }
                ),
            )

        work = _media_work_dir()
        frames: list[dict] = []
        sample_reason = ""
        try:
            sample = await self._run_worker(
                lambda cancel: media.sample_video_frames(path, work, count=VIDEO_SAMPLE_FRAMES)
            )
            frames = [
                {
                    "at": float(frame["at"]),
                    "bytes": int(frame["bytes"]),
                }
                for frame in sample.frames
            ]
            sample_reason = sample.reason
            engine = dict(sample.engine)
            requested = sample.requested
            cap_note = (
                f"请求 {requested} 帧，上限 {media.MAX_SAMPLE_FRAMES}：本次按上限取"
                if requested > media.MAX_SAMPLE_FRAMES
                else ""
            )
        finally:
            media.cleanup_media(work)

        facts = {
            "ok": True,
            "attachment": self._describe(att),
            "readable": bool(frames),
            "media_kind": "video",
            "media": probe,
            "content": "",
            "sampled": {
                "count": len(frames),
                "frames": frames,
                "engine": engine,
                "cleaned_up": True,
            },
            "notes": notes
            + [
                "抽样帧只代表这些时间点上的画面，**不是逐帧读完整段视频**；"
                "帧文件只在本轮临时目录里存在，读完已清理",
            ]
            + ([cap_note] if cap_note else [])
            + ([sample_reason] if sample_reason else []),
        }
        if not frames:
            facts["reason"] = sample_reason or "没有抽到任何一帧"
        return ToolResult(ok=True, content=_json(facts))

    # -- 公共返回 ----------------------------------------------------------

    def _content_payload(self, att: Attachment, content: _Content) -> dict:
        if not content.readable:
            return {
                "ok": True,
                "attachment": self._describe(att),
                "readable": False,
                "reason": content.reason,
                "content": "",
                "notes": content.notes,
            }
        payload = self._segment_payload(
            att,
            unit=content.unit,
            offset=content.offset,
            limit=content.limit,
            returned=content.returned,
            total=content.total,
            char_truncated=content.truncated,
            next_offset=content.next_offset,
            next_fragment=content.next_fragment,
            partial=content.partial,
            notes=content.notes,
        )
        payload["content"] = content.content
        if content.extra:
            payload.update(content.extra)
        return payload

    def _segment_payload(
        self,
        att: Attachment,
        *,
        unit: str,
        offset: int,
        limit: int,
        returned: int,
        total: int | None,
        char_truncated: bool,
        next_offset: int | None,
        next_fragment: int = 0,
        partial: bool = False,
        notes: list[str],
    ) -> dict:
        if returned == 0:
            notes = notes + [
                "这一段是空的：offset 已经超过内容末尾（或者这一段确实没有文本）"
            ]
        return {
            "ok": True,
            "attachment": self._describe(att),
            "readable": True,
            "read": {
                "unit": unit,
                "offset": offset,
                "limit": limit,
                "returned": returned,
                "total_units": total,
                "total_note": None if total is not None else "文件较大，本次未统计总段数",
                "next_offset": next_offset,
                "next_fragment_offset": next_fragment,
                "partial": partial,
                "truncated": char_truncated,
                "next_cursor": (
                    None
                    if next_offset is None
                    else {"offset": next_offset, "fragment_offset": next_fragment}
                ),
            },
            "notes": notes,
        }

    # -- 呈现 --------------------------------------------------------------

    def present_call(self, arguments: dict[str, Any]) -> dict[str, Any] | None:
        attachment_id = str(arguments.get("attachment_id") or "").strip()
        if not attachment_id:
            return {"title": "查看本轮附件", "status": "info"}
        return {"title": f"读取附件 {attachment_id}", "status": "running"}

    def present_result(self, result: ToolResult) -> dict[str, Any] | None:
        return {"status": "ok" if result.ok else "failed"}


def _json(payload: dict) -> str:
    return json.dumps(payload, ensure_ascii=False, indent=1)


def _int_arg(value: Any, *, default: int, minimum: int) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    return max(minimum, parsed)


def _file_size(path: Path) -> int:
    try:
        return int(path.stat().st_size)
    except OSError:
        return 0


def _head_bytes(path: Path, count: int) -> bytes:
    with open(path, "rb") as handle:
        return handle.read(count)


def _sniff_encoding(path: Path) -> str | None:
    """编码嗅探：BOM → utf-8 → gbk → utf-16 → cp1252；都不是就返回 None（不可读）。

    用**增量解码**（final=False）判断：尾部不完整的多字节前缀会被缓冲，不算错误 ——
    合法 UTF-8 字符跨 64 KB 嗅探边界时不能再被误判成 GBK/UTF-16。
    """
    head = _head_bytes(path, SNIFF_BYTES)
    if head.startswith(b"\xef\xbb\xbf"):
        return "utf-8-sig"
    if head.startswith((b"\xff\xfe", b"\xfe\xff")):
        return "utf-16"
    for encoding in TEXT_ENCODINGS:
        if _decodes_cleanly(head, encoding):
            return encoding
    return None


def _decodes_cleanly(data: bytes, encoding: str) -> bool:
    try:
        decoder = codecs.getincrementaldecoder(encoding)(errors="strict")
        decoder.decode(data, final=False)  # 未完成的尾字节被缓冲，不报错
    except (UnicodeDecodeError, LookupError):
        return False
    return True


def _decode(
    path: Path, encoding: str, *, cancel: threading.Event | None = None, max_bytes: int | None = None
) -> str:
    """有界分块 + 增量解码读取整份文本（仅用于已被体积上限兜住的 HTML）。"""
    chunks: list[str] = []
    total = 0
    with open(path, "rb") as handle:
        decoder = codecs.getincrementaldecoder(encoding)(errors="replace")
        while True:
            if cancel is not None and cancel.is_set():
                raise _JobCancelled()
            raw = handle.read(CHUNK_BYTES)
            if not raw:
                tail = decoder.decode(b"", final=True)
                if tail:
                    chunks.append(tail)
                break
            total += len(raw)
            if max_bytes is not None and total > max_bytes:
                raise AttachmentLimitExceeded(
                    "当前不可读取：内容超过解析上限 %s（已实际读取 %s）"
                    % (human_size(max_bytes), human_size(total)),
                    kind="member_bytes",
                )
            chunks.append(decoder.decode(raw, final=False))
    return "".join(chunks)


def _count_total_lines(path: Path, encoding: str, cancel: threading.Event | None = None) -> int:
    stream = _CharStream(path, encoding, cancel=cancel)
    try:
        seps, trailing = stream.consume_rest()
        return seps + (1 if trailing else 0)
    finally:
        stream.close()


def _stream_text_page(
    path: Path,
    encoding: str,
    *,
    start_unit: int,
    start_fragment: int,
    unit_limit: int,
    char_budget: int,
    count_total: bool,
    cancel: threading.Event | None,
) -> _Page:
    """有界分块扫描出请求的文本页；超长行按片段分页，游标指回真实继续位置。"""
    stream = _CharStream(path, encoding, cancel=cancel)
    try:
        skipped = 0
        while skipped < start_unit:
            if not stream.skip_line():
                break
            skipped += 1
        if skipped < start_unit or stream.at_eof():
            total = _count_total_lines(path, encoding, cancel) if count_total else None
            return _Page(total=total)

        line_index = start_unit
        frag = 0
        if start_fragment:
            consumed, hit_sep = stream.skip_chars(start_fragment)
            if hit_sep:
                if stream.at_eof():
                    total = _count_total_lines(path, encoding, cancel) if count_total else None
                    return _Page(total=total)
                line_index += 1
                frag = 0
            elif stream.consume_line_end_if_any():
                if stream.at_eof():
                    total = _count_total_lines(path, encoding, cancel) if count_total else None
                    return _Page(total=total)
                line_index += 1
                frag = 0
            else:
                frag = consumed

        parts: list[str] = []
        used = 0
        returned = 0
        partial = False
        truncated = False
        fragment_cut = False
        next_offset: int | None = None
        next_fragment = 0
        while line_index < start_unit + unit_limit:
            if stream.at_eof():
                break
            room = char_budget - used - (1 if parts else 0)
            if room <= 0:
                truncated = True
                next_offset = line_index
                next_fragment = 0
                break
            take = min(MAX_LINE_CHARS, room)
            text, ended = stream.read_fragment(take)
            if parts:
                used += 1
            parts.append(text)
            used += len(text)
            returned += 1
            if ended:
                line_index += 1
                frag = 0
                continue
            # 片段未完成：停止本页，给出真实继续位置
            partial = True
            truncated = True
            fragment_cut = True
            next_offset = line_index
            next_fragment = frag + len(text)
            break

        total = _count_total_lines(path, encoding, cancel) if count_total else None
        if partial:
            return _Page(
                content="\n".join(parts),
                returned=returned,
                total=total,
                next_offset=next_offset,
                next_fragment=next_fragment,
                partial=True,
                truncated=True,
                fragment_cut=fragment_cut,
            )
        if next_offset is None:
            next_offset = line_index
        if total is not None and next_offset >= total:
            next_offset = None
        return _Page(
            content="\n".join(parts),
            returned=returned,
            total=total,
            next_offset=next_offset,
            next_fragment=0,
            partial=False,
            truncated=truncated,
            fragment_cut=fragment_cut,
        )
    finally:
        stream.close()


def _paginate_units(
    units: list[str],
    *,
    offset: int,
    total: int | None,
    start_fragment: int = 0,
    char_budget: int = MAX_CHARS,
) -> _Page:
    """把已选出的窗口（[offset, offset+limit)）按字符预算与片段上限切成一页。

    与 _stream_text_page 语义一致：每页每个单元最多交付 MAX_LINE_CHARS，
    未完成时 next_offset/next_fragment_offset 指回真实继续位置。
    """
    parts: list[str] = []
    used = 0
    returned = 0
    full = 0
    partial = False
    truncated = False
    fragment_cut = False
    next_offset: int | None = None
    next_fragment = 0
    for index, unit in enumerate(units):
        unit_index = offset + index
        frag = start_fragment if index == 0 else 0
        length = len(unit)
        if frag > length:
            frag = length
        room = char_budget - used - (1 if parts else 0)
        if room <= 0:
            truncated = True
            next_offset = unit_index
            next_fragment = frag
            break
        take = min(length - frag, MAX_LINE_CHARS, room)
        piece = unit[frag:frag + take]
        if parts:
            used += 1
        parts.append(piece)
        used += len(piece)
        returned += 1
        if take < length - frag:
            partial = True
            truncated = True
            fragment_cut = True
            next_offset = unit_index
            next_fragment = frag + take
            break
        full += 1
    else:
        after = offset + full
        next_offset = None if (total is not None and after >= total) else after
    return _Page(
        content="\n".join(parts),
        returned=returned,
        total=total,
        next_offset=next_offset,
        next_fragment=next_fragment,
        partial=partial,
        truncated=truncated,
        fragment_cut=fragment_cut,
    )


def _collect_window(
    units: Iterator[str], offset: int, limit: int, cancel: threading.Event | None
) -> tuple[list[str], int]:
    """只保留 [offset, offset+limit) 的单元，同时统计总单元数（不保留其余文本）。"""
    collected: list[str] = []
    total = 0
    for text in units:
        if total >= offset and len(collected) < limit:
            collected.append(text)
        total += 1
        if cancel is not None and (total & 0xFF) == 0 and cancel.is_set():
            raise _JobCancelled()
    return collected, total


# ---------------------------------------------------------------------------
# 各格式的解析（全部标准库 / 已有依赖）
# ---------------------------------------------------------------------------


def _extract_text(
    att: Attachment,
    path: Path,
    offset: int,
    limit: int,
    fragment_offset: int,
    label: str,
    cancel: threading.Event | None,
) -> _Content:
    size = _file_size(path)
    encoding = _sniff_encoding(path)
    if encoding is None:
        return _Content(
            readable=False,
            offset=offset,
            limit=limit,
            reason="当前不可读取：内容不是可识别的文本（可能是二进制文件或加密内容）",
        )
    count_total = size <= COUNT_TOTAL_MAX_BYTES
    page = _stream_text_page(
        path,
        encoding,
        start_unit=offset,
        start_fragment=fragment_offset,
        unit_limit=limit,
        char_budget=MAX_CHARS,
        count_total=count_total,
        cancel=cancel,
    )
    notes = [
        f"编码按内容嗅探为 {encoding}",
        f"单行超过 {MAX_LINE_CHARS} 字符按片段分页；单次返回上限 {MAX_CHARS} 字符",
        f"类型口径：{label}",
    ]
    if page.fragment_cut:
        notes.insert(
            0,
            f"单行超过 {MAX_LINE_CHARS} 字符：本行已截断为片段，用 next_fragment_offset 继续读取",
        )
    if not count_total:
        notes.insert(0, f"文件 {human_size(size)} 较大：本次没有统计总行数（分段仍然生效）")
    return _Content(
        content=page.content,
        unit="行",
        offset=offset,
        limit=limit,
        returned=page.returned,
        total=page.total,
        next_offset=page.next_offset,
        next_fragment=page.next_fragment,
        partial=page.partial,
        truncated=page.truncated,
        notes=notes,
    )


def _extract_unknown(
    att: Attachment,
    path: Path,
    offset: int,
    limit: int,
    fragment_offset: int,
    cancel: threading.Event | None,
) -> _Content:
    """扩展名不认识：只按内容嗅探，是文本就读，否则明确说不可读。"""
    head = _head_bytes(path, SNIFF_BYTES)
    if b"\x00" in head:
        return _Content(
            readable=False,
            offset=offset,
            limit=limit,
            reason="当前不可读取：内容含二进制字节，不是文本",
            notes=["没有扩展名或扩展名不认识；按内容嗅探判定"],
        )
    encoding = _sniff_encoding(path)
    if encoding is None:
        return _Content(
            readable=False,
            offset=offset,
            limit=limit,
            reason="当前不可读取：内容不是可识别的文本（未知编码）",
            notes=["没有扩展名或扩展名不认识；按内容嗅探判定"],
        )
    content = _extract_text(att, path, offset, limit, fragment_offset, "未知类型（按文本读）", cancel)
    content.notes = ["没有扩展名或扩展名不认识；按内容嗅探判定"] + content.notes
    return content


def _extract_html(
    att: Attachment,
    path: Path,
    offset: int,
    limit: int,
    fragment_offset: int,
    cancel: threading.Event | None,
) -> _Content:
    size = _file_size(path)
    if size > PARSE_MAX_BYTES:
        return _Content(
            readable=False,
            offset=offset,
            limit=limit,
            reason=(
                f"当前不可读取：HTML 文件 {human_size(size)} 超过解析上限 "
                f"{human_size(PARSE_MAX_BYTES)}（整份解析会占用过多内存）"
            ),
        )
    from bs4 import BeautifulSoup

    encoding = _sniff_encoding(path) or "utf-8"
    raw = _decode(path, encoding, cancel=cancel, max_bytes=PARSE_MAX_BYTES)
    soup = BeautifulSoup(raw, "html.parser")
    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()
    text = soup.get_text("\n", strip=True)
    all_lines = [line for line in text.splitlines() if line.strip()]
    total = len(all_lines)
    window = all_lines[offset:offset + limit]
    page = _paginate_units(
        window, offset=offset, total=total, start_fragment=fragment_offset, char_budget=MAX_CHARS
    )
    notes = [
        "只取可见文本：脚本/样式已去掉，不渲染、不执行页面里的任何东西",
        "图片/表格结构不还原（只保留文字）",
    ]
    if page.fragment_cut:
        notes.insert(
            0,
            f"单行超过 {MAX_LINE_CHARS} 字符：本行已截断为片段，用 next_fragment_offset 继续读取",
        )
    return _Content(
        content=page.content,
        unit="行（网页可见文本）",
        offset=offset,
        limit=limit,
        returned=page.returned,
        total=page.total,
        next_offset=page.next_offset,
        next_fragment=page.next_fragment,
        partial=page.partial,
        truncated=page.truncated,
        notes=notes,
        extra={"title": soup.title.get_text(strip=True) if soup.title else None},
    )


def _extract_docx(
    att: Attachment,
    path: Path,
    offset: int,
    limit: int,
    fragment_offset: int,
    cancel: threading.Event | None,
) -> _Content:
    size = _file_size(path)
    if size > PARSE_MAX_BYTES:
        return _Content(
            readable=False,
            offset=offset,
            limit=limit,
            reason=(
                f"当前不可读取：文档 {human_size(size)} 超过解析上限 "
                f"{human_size(PARSE_MAX_BYTES)}"
            ),
        )
    budget = _ZipBudget()
    units, total = _collect_window(_docx_units(path, budget, cancel), offset, limit, cancel)
    page = _paginate_units(
        units, offset=offset, total=total, start_fragment=fragment_offset, char_budget=MAX_CHARS
    )
    notes = [
        "只读正文段落与表格文字（zipfile + xml.etree 增量解析，不加新依赖）",
        "不读批注、修订记录、页眉页脚与图片",
        "解压按实际读出的字节计量：单成员上限 %s、累计上限 %s（不信任 ZIP 声明大小）"
        % (human_size(budget.member_limit), human_size(budget.total_limit)),
    ]
    if page.fragment_cut:
        notes.insert(
            0,
            f"单段超过 {MAX_LINE_CHARS} 字符：本段已截断为片段，用 next_fragment_offset 继续读取",
        )
    return _Content(
        content=page.content,
        unit="段",
        offset=offset,
        limit=limit,
        returned=page.returned,
        total=page.total,
        next_offset=page.next_offset,
        next_fragment=page.next_fragment,
        partial=page.partial,
        truncated=page.truncated,
        notes=notes,
    )


def _extract_xlsx(
    att: Attachment,
    path: Path,
    offset: int,
    limit: int,
    fragment_offset: int,
    cancel: threading.Event | None,
) -> _Content:
    size = _file_size(path)
    if size > PARSE_MAX_BYTES:
        return _Content(
            readable=False,
            offset=offset,
            limit=limit,
            reason=(
                f"当前不可读取：表格 {human_size(size)} 超过解析上限 "
                f"{human_size(PARSE_MAX_BYTES)}"
            ),
        )
    budget = _ZipBudget()
    labels = _xlsx_labels(path, budget, cancel)
    units, total = _collect_window(
        _xlsx_units(path, labels, budget, cancel), offset, limit, cancel
    )
    page = _paginate_units(
        units, offset=offset, total=total, start_fragment=fragment_offset, char_budget=MAX_CHARS
    )
    notes = [
        "只读单元格文本（zipfile + xml.etree 增量解析，不加新依赖）：不计算公式，"
        "公式单元格给出的是缓存值或空",
        "不读图表、图片、条件格式",
        "工作表：%s" % (("、".join(labels.values())) if labels else "未识别到工作表"),
        "解压按实际读出的字节计量：单成员上限 %s、累计上限 %s（不信任 ZIP 声明大小）"
        % (human_size(budget.member_limit), human_size(budget.total_limit)),
    ]
    if page.fragment_cut:
        notes.insert(
            0,
            f"单行超过 {MAX_LINE_CHARS} 字符：本行已截断为片段，用 next_fragment_offset 继续读取",
        )
    return _Content(
        content=page.content,
        unit="行",
        offset=offset,
        limit=limit,
        returned=page.returned,
        total=page.total,
        next_offset=page.next_offset,
        next_fragment=page.next_fragment,
        partial=page.partial,
        truncated=page.truncated,
        notes=notes,
    )


def _extract_pptx(
    att: Attachment,
    path: Path,
    offset: int,
    limit: int,
    fragment_offset: int,
    cancel: threading.Event | None,
) -> _Content:
    """PPTX：按幻灯片给文字 / 表格 / 图片清单（zipfile + xml.etree，沿用同一套预算）。

    诚实口径（与卡片内预览一致）：**不还原版面**。这里给的是每一页的文本框文字、
    表格文字与图片清单，不是"原样渲染的那一页"。
    """
    size = _file_size(path)
    if size > PARSE_MAX_BYTES:
        return _Content(
            readable=False,
            offset=offset,
            limit=limit,
            reason=(
                f"当前不可读取：演示文稿 {human_size(size)} 超过解析上限 "
                f"{human_size(PARSE_MAX_BYTES)}"
            ),
        )
    budget = _ZipBudget()
    units, total = _collect_window(_pptx_units(path, budget, cancel), offset, limit, cancel)
    page = _paginate_units(
        units, offset=offset, total=total, start_fragment=fragment_offset, char_budget=MAX_CHARS
    )
    notes = [
        "只读每页的文本框文字与表格文字，**不还原版面**（不是原样渲染的那一页）",
        "图片只给文件名与字节数：本工具不描述画面内容",
        "备注页文字带「备注：」前缀",
        "解压按实际读出的字节计量：单成员上限 %s、累计上限 %s（不信任 ZIP 声明大小）"
        % (human_size(budget.member_limit), human_size(budget.total_limit)),
    ]
    if page.fragment_cut:
        notes.insert(
            0,
            f"单行超过 {MAX_LINE_CHARS} 字符：本行已截断为片段，用 next_fragment_offset 继续读取",
        )
    return _Content(
        content=page.content,
        unit="行（含页标记）",
        offset=offset,
        limit=limit,
        returned=page.returned,
        total=page.total,
        next_offset=page.next_offset,
        next_fragment=page.next_fragment,
        partial=page.partial,
        truncated=page.truncated,
        notes=notes,
    )


def _pptx_slide_files(path: Path, budget: _ZipBudget, cancel: threading.Event | None):
    """按演示顺序返回 (页码, 幻灯片成员名)；顺序读不出就按文件名兜底。"""
    with zipfile.ZipFile(path) as archive:
        names = archive.namelist()
        budget.add_members(len(names))
        if not any(name.startswith("ppt/slides/slide") for name in names):
            raise zipfile.BadZipFile("缺少 ppt/slides")
        ordered: list[tuple[int, str]] = []
        if "ppt/presentation.xml" in names:
            try:
                root = _parse_member_xml(archive, "ppt/presentation.xml", budget, cancel)
                rels = None
                if "ppt/_rels/presentation.xml.rels" in names:
                    rels = _parse_member_xml(
                        archive, "ppt/_rels/presentation.xml.rels", budget, cancel
                    )
                targets: dict[str, str] = {}
                if rels is not None:
                    for rel in rels:
                        rel_id = rel.attrib.get("Id") or ""
                        target = (rel.attrib.get("Target") or "").lstrip("/")
                        if rel_id and target:
                            targets[rel_id] = target if target.startswith("ppt/") else f"ppt/{target}"
                index = 0
                for node in root.iter():
                    if _local(node.tag) != "sldId":
                        continue
                    index += 1
                    rel_id = ""
                    for key, value in node.attrib.items():
                        if _local(key) == "id":
                            rel_id = value
                    target = targets.get(rel_id)
                    if target:
                        ordered.append((index, target))
            except Exception:  # noqa: BLE001 - 顺序读不出来就用文件名兜底
                ordered = []
        if ordered:
            return ordered
        slides = sorted(
            name for name in names if name.startswith("ppt/slides/slide") and name.endswith(".xml")
        )
        return [(index + 1, name) for index, name in enumerate(slides)]


def _pptx_units(
    path: Path, budget: _ZipBudget, cancel: threading.Event | None
) -> Iterator[str]:
    slides = _pptx_slide_files(path, budget, cancel)
    with zipfile.ZipFile(path) as archive:
        names = set(archive.namelist())
        for index, slide_name in slides:
            if cancel is not None and cancel.is_set():
                raise _JobCancelled()
            yield f"—— 第 {index} 页幻灯片 ——"
            root = _parse_member_xml(archive, slide_name, budget, cancel)
            for text in _pptx_lines(root):
                yield text
            tables = _pptx_table_rows(root)
            for table_index, rows in enumerate(tables, start=1):
                yield f"[表格 {table_index}]"
                for row in rows:
                    yield " | ".join(row)
            for image in _pptx_images(archive, slide_name, names):
                yield f"[图片] {image}"
            notes_name = _pptx_notes_name(archive, slide_name, names, budget, cancel)
            if notes_name:
                try:
                    notes_root = _parse_member_xml(archive, notes_name, budget, cancel)
                except Exception:  # noqa: BLE001 - 备注页坏了不影响正文
                    notes_root = None
                for text in _pptx_lines(notes_root) if notes_root is not None else []:
                    yield "备注：" + text


def _pptx_lines(root) -> list[str]:
    """一个部件里所有文本框的段落文字（一段一行）。"""
    if root is None:
        return []
    lines: list[str] = []
    for paragraph in root.iter():
        if _local(paragraph.tag) != "p":
            continue
        text = "".join(node.text or "" for node in paragraph.iter() if _local(node.tag) == "t")
        if text.strip():
            lines.append(text.strip())
    return lines


def _pptx_table_rows(root) -> list[list[list[str]]]:
    if root is None:
        return []
    tables: list[list[list[str]]] = []
    for node in root.iter():
        if _local(node.tag) != "tbl":
            continue
        rows: list[list[str]] = []
        for row in node:
            if _local(row.tag) != "tr":
                continue
            cells: list[str] = []
            for cell in row:
                if _local(cell.tag) != "tc":
                    continue
                cells.append(" ".join(_pptx_lines(cell)).strip())
            rows.append(cells)
        if rows:
            tables.append(rows)
    return tables


def _pptx_images(archive: zipfile.ZipFile, slide_name: str, names: set[str]) -> list[str]:
    """这一页引用的图片：文件名 + 真实成员大小（读不出就给 0，不编造）。"""
    folder, _, filename = slide_name.rpartition("/")
    rels_name = f"{folder}/_rels/{filename}.rels"
    if rels_name not in names:
        return []
    images: list[str] = []
    try:
        with archive.open(rels_name) as raw:
            root = ElementTree.parse(raw).getroot()
    except Exception:  # noqa: BLE001 - rels 坏了就当作没有图片
        return []
    for rel in root:
        target = (rel.attrib.get("Target") or "").lstrip("/")
        if "/media/" not in f"/{target}":
            continue
        member = "ppt/" + target[3:] if target.startswith("../") else target
        try:
            size = int(archive.getinfo(member).file_size)
        except KeyError:
            size = 0
        images.append(f"{member.rsplit('/', 1)[-1]}（{human_size(size)}）")
    return images


def _pptx_notes_name(
    archive: zipfile.ZipFile,
    slide_name: str,
    names: set[str],
    budget: _ZipBudget,
    cancel: threading.Event | None,
) -> str | None:
    folder, _, filename = slide_name.rpartition("/")
    rels_name = f"{folder}/_rels/{filename}.rels"
    if rels_name not in names:
        return None
    try:
        root = _parse_member_xml(archive, rels_name, budget, cancel)
    except Exception:  # noqa: BLE001
        return None
    for rel in root:
        target = (rel.attrib.get("Target") or "").lstrip("/")
        if "notesSlide" not in target:
            continue
        member = "ppt/" + target[3:] if target.startswith("../") else target
        return member if member in names else None
    return None


def _extract_pdf(
    att: Attachment,
    path: Path,
    offset: int,
    limit: int,
    fragment_offset: int,
    cancel: threading.Event | None,
) -> _Content:
    """PDF：只读**文字层**（pypdf），不渲染版面、不还原图片与表格。

    三种情况分开说（诚实矩阵）：
    * 有文字层 → 按行分段读，页与页之间插入「—— 第 N 页 ——」标记；
    * 扫描件（没有文字层）→ 读得到文件但没有可提取的文字，如实说；
    * 加密 → 需要密码，明确拒绝（绝不假装读到了空文档）。
    """
    size = _file_size(path)
    if size > PARSE_MAX_BYTES:
        return _Content(
            readable=False,
            offset=offset,
            limit=limit,
            reason=(
                f"当前不可读取：PDF {human_size(size)} 超过解析上限 "
                f"{human_size(PARSE_MAX_BYTES)}"
            ),
        )
    try:
        from pypdf import PdfReader
    except ImportError:  # pragma: no cover - 打包缺库时才会走到
        return _Content(
            readable=False,
            offset=offset,
            limit=limit,
            reason="当前不可读取：服务端没有安装 PDF 解析库（pypdf）",
        )
    try:
        reader = PdfReader(str(path))
        if getattr(reader, "is_encrypted", False):
            opened = False
            try:
                opened = bool(reader.decrypt(""))
            except Exception:  # noqa: BLE001 - 空密码解不开就是加密
                opened = False
            if not opened:
                return _Content(
                    readable=False,
                    offset=offset,
                    limit=limit,
                    reason="当前不可读取：这个 PDF 有加密（需要密码）",
                )
        pages = list(reader.pages)
    except Exception as exc:  # noqa: BLE001 - 损坏的 PDF 不是 500
        return _Content(
            readable=False,
            offset=offset,
            limit=limit,
            reason=f"当前不可读取：这个 PDF 打不开（{type(exc).__name__}；可能已损坏）",
        )
    def _with_flag() -> Iterator[tuple[str, bool]]:
        """在「页标记 / 文字行」流上标出这一条到底是不是**真的文字**。

        为什么要标：pypdf 对**截断或损坏**的 PDF 可能返回 0 页，于是产出里只剩页标记。
        那种情况下「读到了文件」是真的，但「读到了内容」是假的 —— 必须当成不可读，
        否则上游会把一个空字符串当成「已读到正文」。
        """
        for unit in _pdf_units(pages, cancel):
            yield unit, not unit.startswith("—— 第 ")

    window, total = _collect_window(_with_flag(), offset, limit, cancel)
    units = [unit for unit, _flag in window]
    has_text = any(flag for _unit, flag in window)
    if total > 0 and not has_text:
        return _Content(
            readable=False,
            offset=offset,
            limit=limit,
            reason=(
                "当前不可读取：这个 PDF 没有可提取的文字层"
                f"（解析出 {len(pages)} 页，但没有一行文字；可能是截断/损坏的文件，"
                "也可能是纯扫描件）"
            ),
        )
    page = _paginate_units(
        units, offset=offset, total=total, start_fragment=fragment_offset, char_budget=MAX_CHARS
    )
    notes = [
        "只读 PDF 的**文字层**（pypdf）：不渲染版面、不还原图片与表格，不是原页面外观",
        f"共 {len(pages)} 页；扫描件没有文字层时会读到空内容 —— 那不是「读不到文件」，"
        "是「没有可提取的文字」",
        "加密的 PDF 明确拒绝（需要密码），不会假装读到了空文档",
    ]
    if page.fragment_cut:
        notes.insert(
            0,
            f"单行超过 {MAX_LINE_CHARS} 字符：本行已截断为片段，用 next_fragment_offset 继续读取",
        )
    return _Content(
        content=page.content,
        unit="行（含页标记）",
        offset=offset,
        limit=limit,
        returned=page.returned,
        total=page.total,
        next_offset=page.next_offset,
        next_fragment=page.next_fragment,
        partial=page.partial,
        truncated=page.truncated,
        notes=notes,
        extra={"pages": len(pages)},
    )


def _pdf_units(pages: list, cancel: threading.Event | None) -> Iterator[str]:
    """逐页产出：页标记 + 该页文字层的每一行（取不出文字的页给空）。"""
    for index, page_obj in enumerate(pages, start=1):
        if cancel is not None and cancel.is_set():
            raise _JobCancelled()
        try:
            text = page_obj.extract_text() or ""
        except Exception:  # noqa: BLE001 - 单页取不出文字不影响其它页
            text = ""
        yield f"—— 第 {index} 页 ——"
        for line in text.splitlines():
            if line.strip():
                yield line


# ---------------------------------------------------------------------------
# DOCX 结构（iterparse + 及时 clear：不建整份 XML 树）
# ---------------------------------------------------------------------------


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _docx_units(
    path: Path, budget: _ZipBudget, cancel: threading.Event | None
) -> Iterator[str]:
    with zipfile.ZipFile(path) as archive:
        names = archive.namelist()
        budget.add_members(len(names))
        if "word/document.xml" not in names:
            raise zipfile.BadZipFile("缺少 word/document.xml")
        with archive.open("word/document.xml") as raw:
            reader = _CountingReader(raw, budget, member="word/document.xml", cancel=cancel)
            in_table = 0
            for event, elem in ElementTree.iterparse(reader, events=("start", "end")):
                if cancel is not None and cancel.is_set():
                    raise _JobCancelled()
                name = _local(elem.tag)
                if event == "start":
                    if name == "tbl":
                        in_table += 1
                    continue
                if name == "tbl":
                    in_table -= 1
                    for row in _table_rows(elem):
                        yield row
                    elem.clear()
                elif name == "p" and in_table == 0:
                    text = _paragraph_text(elem)
                    if text.strip():
                        yield text
                    elem.clear()


def _table_rows(table) -> list[str]:
    rows: list[str] = []
    for row in table:
        if _local(row.tag) != "tr":
            continue
        cells: list[str] = []
        for cell in row:
            if _local(cell.tag) != "tc":
                continue
            parts = [
                _paragraph_text(paragraph)
                for paragraph in cell.iter()
                if _local(paragraph.tag) == "p"
            ]
            cells.append(" ".join(part for part in parts if part).strip())
        if any(cells):
            rows.append("\t".join(cells))
    return rows


def _paragraph_text(paragraph) -> str:
    parts: list[str] = []
    for node in paragraph.iter():
        name = _local(node.tag)
        if name == "t":
            parts.append(node.text or "")
        elif name == "tab":
            parts.append("\t")
        elif name in ("br", "cr"):
            parts.append(" ")
    return "".join(parts).strip()


# ---------------------------------------------------------------------------
# XLSX 结构（iterparse + 有界成员读取）
# ---------------------------------------------------------------------------


def _parse_member_xml(archive: zipfile.ZipFile, name: str, budget: _ZipBudget, cancel):
    with archive.open(name) as raw:
        reader = _CountingReader(raw, budget, member=name, cancel=cancel)
        return ElementTree.parse(reader).getroot()


def _xlsx_labels(path: Path, budget: _ZipBudget, cancel: threading.Event | None) -> dict[str, str]:
    with zipfile.ZipFile(path) as archive:
        names = archive.namelist()
        budget.add_members(len(names))
        if "xl/workbook.xml" not in names:
            return {}
        root = _parse_member_xml(archive, "xl/workbook.xml", budget, cancel)
        rel_root = None
        if "xl/_rels/workbook.xml.rels" in names:
            rel_root = _parse_member_xml(archive, "xl/_rels/workbook.xml.rels", budget, cancel)
        mapping: dict[str, str] = {}
        order = 0
        for sheet in root.iter():
            if _local(sheet.tag) != "sheet":
                continue
            order += 1
            rel_id = ""
            for key, value in sheet.attrib.items():
                if _local(key) == "id":
                    rel_id = value
            name = sheet.attrib.get("name") or f"工作表{order}"
            target = _rel_target(rel_root, rel_id) or f"xl/worksheets/sheet{order}.xml"
            mapping[target] = name
        return mapping


def _rel_target(rel_root, rel_id: str) -> str | None:
    if rel_root is None or not rel_id:
        return None
    for rel in rel_root:
        if rel.attrib.get("Id") != rel_id:
            continue
        target = (rel.attrib.get("Target") or "").lstrip("/")
        if target.startswith("xl/"):
            return target
        return f"xl/{target}"
    return None


def _xlsx_shared_strings(
    archive: zipfile.ZipFile, names: set[str], budget: _ZipBudget, cancel
) -> list[str]:
    if "xl/sharedStrings.xml" not in names:
        return []
    with archive.open("xl/sharedStrings.xml") as raw:
        reader = _CountingReader(raw, budget, member="xl/sharedStrings.xml", cancel=cancel)
        values: list[str] = []
        for _event, elem in ElementTree.iterparse(reader, events=("end",)):
            if _local(elem.tag) != "si":
                continue
            values.append(
                "".join(node.text or "" for node in elem.iter() if _local(node.tag) == "t")
            )
            elem.clear()
        return values


def _xlsx_units(
    path: Path, labels: dict[str, str], budget: _ZipBudget, cancel: threading.Event | None
) -> Iterator[str]:
    with zipfile.ZipFile(path) as archive:
        names = archive.namelist()
        budget.add_members(len(names))
        shared = _xlsx_shared_strings(archive, names, budget, cancel)
        sheet_files = [
            name
            for name in sorted(names)
            if name.startswith("xl/worksheets/") and name.endswith(".xml")
        ]
        line_count = 0
        for index, sheet_file in enumerate(sheet_files):
            label = labels.get(sheet_file) or f"工作表{index + 1}"
            line_count += 1
            yield f"—— 工作表：{label} ——"
            with archive.open(sheet_file) as raw:
                reader = _CountingReader(raw, budget, member=sheet_file, cancel=cancel)
                for _event, elem in ElementTree.iterparse(reader, events=("end",)):
                    if _local(elem.tag) != "row":
                        continue
                    row_index = elem.attrib.get("r") or str(line_count)
                    cells: list[str] = []
                    for cell in elem:
                        if _local(cell.tag) != "c":
                            continue
                        reference = cell.attrib.get("r") or ""
                        text = _xlsx_cell_text(cell, shared)
                        cells.append(f"{reference}={text}" if reference else text)
                    if any(cells):
                        line_count += 1
                        yield f"r{row_index}: " + " | ".join(cells)
                    elem.clear()


def _xlsx_cell_text(cell, shared: list[str]) -> str:
    kind = cell.attrib.get("t")
    if kind == "inlineStr":
        return "".join(
            node.text or "" for node in cell.iter() if _local(node.tag) == "t"
        ).strip()
    value_node = None
    for node in cell:
        if _local(node.tag) == "v":
            value_node = node
            break
    raw = (value_node.text or "") if value_node is not None else ""
    if kind == "s":
        try:
            return shared[int(raw)].strip()
        except (ValueError, IndexError):
            return raw
    return raw.strip()


# ---------------------------------------------------------------------------
# 图片元数据（标准库手解头部；解不出就说解不出）
# ---------------------------------------------------------------------------


def _image_dimensions(path: Path) -> tuple[int, int] | None:
    try:
        with open(path, "rb") as handle:
            head = handle.read(24)
            if head.startswith(b"\x89PNG\r\n\x1a\n") and head[12:16] == b"IHDR":
                width = int.from_bytes(head[16:20], "big")
                height = int.from_bytes(head[20:24], "big")
                return (width, height)
            if head[:6] in (b"GIF87a", b"GIF89a"):
                width = int.from_bytes(head[6:8], "little")
                height = int.from_bytes(head[8:10], "little")
                return (width, height)
            if head[:2] == b"BM":
                handle.seek(18)
                raw = handle.read(8)
                width = int.from_bytes(raw[0:4], "little", signed=True)
                height = int.from_bytes(raw[4:8], "little", signed=True)
                return (abs(width), abs(height))
            if head[:2] == b"\xff\xd8":
                return _jpeg_dimensions(handle)
            if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
                handle.seek(12)
                chunk = handle.read(18)
                if chunk[:4] == b"VP8X" and len(chunk) >= 14:
                    width = int.from_bytes(chunk[8:11], "little") + 1
                    height = int.from_bytes(chunk[11:14], "little") + 1
                    return (width, height)
    except OSError:
        return None
    return None


def _jpeg_dimensions(handle: io.BufferedReader) -> tuple[int, int] | None:
    handle.seek(2)
    while True:
        marker = handle.read(2)
        if len(marker) < 2 or marker[0] != 0xFF:
            return None
        code = marker[1]
        if code in (0xD8, 0xD9) or 0xD0 <= code <= 0xD7:
            continue
        length_bytes = handle.read(2)
        if len(length_bytes) < 2:
            return None
        length = int.from_bytes(length_bytes, "big")
        if code in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB):
            payload = handle.read(5)
            if len(payload) < 5:
                return None
            height = int.from_bytes(payload[1:3], "big")
            width = int.from_bytes(payload[3:5], "big")
            return (width, height)
        handle.seek(max(0, length - 2), io.SEEK_CUR)
