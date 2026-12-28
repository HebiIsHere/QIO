"""文档一致性检查（stdlib only，不需要安装依赖）。

当前状态：`docs/status.md` 是当前概览入口；维护中的
`docs/status/features.md`、`docs/status/limitations.md` 与它一起接受检查。
历史开发记录在 `docs/status/history/`，由 `history/README.md` 的显式索引提供
可追溯的原 M/P 编号、原状态和事件锚点；归档原文是历史材料，不当作当前承诺。

检查的现实文档漂移：

1. 历史事件索引：每条真实事件保留自己的原状态；同编号多事件不得用后写字典覆盖，
   不得把历史某事件的 completed 自动当成当前功能完成的证明。其他维护文档引用的
   M/P 编号与显式事件标识（ev-…）必须在历史索引里存在；明确归属的历史完成事件不得被说成未实现。
   归档内的原标题、明确归属的标准 Status 行（含声明的 `<event-id>-status` 续属锚点）
   必须与索引逐事件一致；归档里显式锚点后的 M/P 原标题也反向核对是否保留在索引且原编号一致。
   无归属、重复声明、丢失索引行、冲突或非法 Status 会被检出，语义歧义仍人工核对。
   同一归档在一次检查中只读取一次，原文分行、显式锚点集与标题复用，不跨进程缓存。
2. 当前状态来源（status.md、features.md、limitations.md）必须存在；入口最后核对日期
   不能落后于适用当前文档里已记录的最新日期；当前文档实际写出的标准 Status 字段
   只允许 completed / partial / active / planned，不强制出现 Status。
3. 硬编码数字：测试数 / 事件数 / 表数这类会迅速过期的数字不允许写进当前维护文档。
4. 被引用的路径必须真实存在（当前维护文档里的 `docs/...`、`backend/...` 等）。
5. 被引用的命令必须真实存在（`scripts/*.py`、`python -m agent.x.y` 等）。
6. CI 里执行的安装/测试命令，必须在 `docs/SETUP.md` 里能找到。
7. 当前维护文档（含术语规范与 `docs/product/`）中的相对文件链接必须存在，显式锚点或
   GitHub 风格标题锚点必须能在目标中找到；当前状态里同一显式事件的标准 Status 不得冲突。
   自然语言状态、设计目标与实现/发布状态、历史事实与当前新限制的业务含义不自动判定。

历史归档中的旧路径、旧命令、旧统计属于当时证据，不按当前承诺检查；历史索引
本身由显式事件表解析并验证锚点、归属与归档。语义正确性、设计目标是否已落地、
发布内容与当前基线差异仍须人工核对（见 docs/status.md 的验证口径）。

用法：python scripts/check_docs.py
退出码：0 = 通过；1 = 存在漂移。

需要豁免某一行时，在该行加注释 `docs-check: ignore` 并写清理由。
"""

from __future__ import annotations

import re
import sys
from datetime import date
from pathlib import Path
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parents[1]

HISTORY_DIR = ROOT / "docs" / "status" / "history"
HISTORY_INDEX = HISTORY_DIR / "README.md"
STATUS_FILE = ROOT / "docs" / "status.md"
# 当前维护中的状态来源（历史归档不在此列）
CURRENT_STATUS_DOCS = [
    STATUS_FILE,
    ROOT / "docs" / "status" / "features.md",
    ROOT / "docs" / "status" / "limitations.md",
]
# 除当前状态来源外需要参与一致性检查的维护中文档
OTHER_DOCS = [
    ROOT / "README.md",
    ROOT / "AGENTS.md",
    ROOT / "docs" / "architecture.md",
    ROOT / "docs" / "SETUP.md",
    ROOT / "docs" / "frontend-requirements.md",
    ROOT / "docs" / "frontend-design.md",
    ROOT / "docs" / "frontend-components.md",
    ROOT / "docs" / "release-qualification.md",
    # 长期测试体系的护栏清单：它引用的路径/命令必须真实存在，所以也纳入一致性检查
    ROOT / "docs" / "longterm-testing.md",
    # 后端进程生命周期的实测记录（同样引用脚本与路径）
    ROOT / "docs" / "process-lifecycle-verification.md",
    # 产品术语规范与 docs/product/ 下的现行产品规范也只指向可核对的当前位置。
    ROOT / "docs" / "QIO-Terminology.md",
]

PRODUCT_DIR = ROOT / "docs" / "product"
PRODUCT_DOCS = sorted(PRODUCT_DIR.glob("*.md"))
TERMINOLOGY_FILE = ROOT / "docs" / "QIO-Terminology.md"

VALID_STATUS = {"completed", "partial", "active", "planned"}

# 「最后核对：2026-10-03（main 分支）」——日期后可以带别的说明
LAST_CHECKED = re.compile(r"最后核对：\s*(\d{4}-\d{2}-\d{2})")
# 正文里的日期字面量（用来判断「这份文件已经记到哪天」）
DATE_LITERAL = re.compile(r"(?<!\d)(\d{4}-\d{2}-\d{2})(?!\d)")

# 历史索引 README 的显式事件行（§三）与原编号复用表（§四）
EVENT_ROW = re.compile(
    r"^\|\s*([MP]\d+)\s*/\s*`([a-z0-9-]+)`\s*\|\s*(.*?)\s*\|\s*(.*?)\s*"
    r"\|\s*\[([^\]]+)\]\(([^)]+)\)\s*\|\s*(.*?)\s*\|\s*$"
)
EVENT_STATUS = re.compile(r"^`(\w+)`（原行 \d+）(?:；.*)?$")
EVENT_NO_STATUS = "原题下无 Status"
DUPLICATE_ROW = re.compile(r"^\|\s*\*\*([MP]\d+)\*\*\s*\|(.*)\|(.*)\|(.*)\|\s*$")
DUPLICATE_TOKEN = re.compile(
    r"`([a-z][a-z0-9-]+)`\s*·.*?`([A-Za-z_]+)`（原行 (\d+)）.*?\[定位\]\(([^)]+)\)"
)

# 当前文档里显式写出的标准 Status 字段（行首列表项或独立一行；冒号可在粗体内外）。
CURRENT_STATUS_FIELD = re.compile(
    r"^\s*(?:[-*+]\s+)?(?:\*\*|__)?Status(?:\*\*|__)?\s*[：:]\s*(?:\*\*|__)?\s*(.*?)\s*$"
)

CONTRADICTION_WORDS = ("未实现", "实现中", "待实现", "尚未实现", "规划中")
HARDCODED = re.compile(r"\d+\s*(?:个|类|种|张|条)?\s*(?:测试|事件类型|事件|表)")
# 注意扩展名的**顺序**：`json` 放在 `jsonl` 前面会把 `x.jsonl` 截成 `x.json`，
# 于是 `.jsonl` 路径永远被报成「不存在」（2026-10-02 由 docs/longterm-testing.md 暴露）。
# 前缀相同的扩展名一律长者在前。
PATH_LIKE = re.compile(
    r"`((?:docs|backend|frontend|scripts)/[A-Za-z0-9_./\-*]+?"
    r"\.(?:md|py|ts|vue|jsonl|json|toml|ps1|yaml|yml|css))`"
)
SCRIPT_LIKE = re.compile(r"`(scripts/[A-Za-z0-9_./\-]+\.(?:py|ps1))`")
MODULE_LIKE = re.compile(r"python\s+-m\s+(agent(?:\.[a-z_]+)+)")

CI_FILE = ROOT / ".github" / "workflows" / "ci.yml"
SETUP_FILE = ROOT / "docs" / "SETUP.md"
# CI 里这些前缀的 run 命令属于「安装/测试」，必须与 SETUP 对齐
CI_COMMAND_PREFIXES = ("uv ", "npm ", "npx ", "cargo ", "python scripts/")


def _configure_output() -> None:
    """报告层必须能在任何控制台编码下工作（英文 Windows 的 cp1252 也不能崩）。"""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            is_tty = bool(getattr(stream, "isatty", lambda: False)())
        except (OSError, ValueError):
            is_tty = False
        try:
            if is_tty:
                reconfigure(errors="backslashreplace")
            else:
                reconfigure(encoding="utf-8", errors="backslashreplace")
        except (AttributeError, OSError, ValueError):
            continue


def read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _doc_label(doc: Path) -> str:
    try:
        return str(doc.relative_to(ROOT))
    except ValueError:
        return str(doc)


def _current_and_other_docs() -> list[Path]:
    docs: list[Path] = []
    for doc in [*CURRENT_STATUS_DOCS, *OTHER_DOCS, *PRODUCT_DOCS]:
        if doc not in docs:
            docs.append(doc)
    return docs


def parse_history_events(errors: list[str] | None = None) -> dict[str, dict[str, object]]:
    """解析 history/README.md 的显式事件表，按 event_id 保存每个真实事件。

    不用原编号做唯一键：同号多事件各有自己的状态、原文行、链接与锚点。
    只在「§三 有编号的里程碑」解析事件行，在「§四 重复编号表」核对每个重号事件
    都被单独列出且与事件行一致。索引缺失/结构不符会报错，不把空结果当成功。
    """
    if errors is None:
        errors = []
    if not HISTORY_INDEX.exists():
        errors.append(f"缺少历史索引：{_doc_label(HISTORY_INDEX)}")
        return {}
    events: dict[str, dict[str, object]] = {}
    section = ""
    duplicate_seen: dict[str, set[str]] = {}
    for lineno, line in enumerate(read(HISTORY_INDEX).splitlines(), start=1):
        if line.startswith("## "):
            if "有 M/P 编号" in line:
                section = "events"
            elif "九组重复编号" in line:
                section = "duplicates"
            else:
                section = ""
            continue
        if section == "events" and line.startswith("|"):
            if "/ `" not in line:
                continue
            match = EVENT_ROW.match(line)
            if not match:
                errors.append(f"{_doc_label(HISTORY_INDEX)}:{lineno}：历史事件行格式无法识别")
                continue
            original, event_id, title, raw_status, _label, target, _note = match.groups()
            status: str | None
            raw_status = raw_status.strip()
            if raw_status.startswith(EVENT_NO_STATUS):
                status = None
            else:
                status_match = EVENT_STATUS.match(raw_status)
                if not status_match:
                    errors.append(
                        f"{_doc_label(HISTORY_INDEX)}:{lineno}：{event_id} 的原状态格式无法识别：{raw_status[:60]}"
                    )
                    continue
                status = status_match.group(1)
            if event_id in events:
                errors.append(
                    f"{_doc_label(HISTORY_INDEX)}:{lineno}：历史事件标识 `{event_id}` 重复；"
                    "不能让后写事件覆盖先写事件"
                )
                continue
            events[event_id] = {
                "original_id": original,
                "event_id": event_id,
                "title": title,
                "status": status,
                "target": target,
                "line": lineno,
            }
        elif section == "duplicates" and line.startswith("| **"):
            match = DUPLICATE_ROW.match(line)
            if not match:
                errors.append(f"{_doc_label(HISTORY_INDEX)}:{lineno}：重复编号事件表行格式无法识别")
                continue
            original, first, second, _note = match.groups()
            for cell in (first, second):
                token = DUPLICATE_TOKEN.search(cell)
                if not token:
                    errors.append(
                        f"{_doc_label(HISTORY_INDEX)}:{lineno}：编号 {original} 的事件单元格缺少显式标识/状态/定位"
                    )
                    continue
                event_id, status, _raw_line, target = token.groups()
                duplicate_seen.setdefault(original, set()).add(event_id)
                event = events.get(event_id)
                if event is None:
                    errors.append(
                        f"{_doc_label(HISTORY_INDEX)}:{lineno}：重复编号表引用 `{event_id}`，但 §三没有这个事件"
                    )
                    continue
                if event["original_id"] != original:
                    errors.append(
                        f"{_doc_label(HISTORY_INDEX)}:{lineno}：`{event_id}` 在重复编号表归属 {original}，"
                        f"但事件行原编号是 {event['original_id']}"
                    )
                if event["status"] != status:
                    errors.append(
                        f"{_doc_label(HISTORY_INDEX)}:{lineno}：`{event_id}` 在重复编号表状态 `{status}`，"
                        f"但事件行原状态是 `{event['status']}`；不能让表覆盖原状态"
                    )
                if event["target"] != target:
                    errors.append(
                        f"{_doc_label(HISTORY_INDEX)}:{lineno}：`{event_id}` 的重复编号表定位与事件行不一致"
                    )
    if not events:
        errors.append(f"{_doc_label(HISTORY_INDEX)}：没有解析到任何历史事件条目")
    # 同一原编号确有多个事件时，§四必须把每个事件分别列出（P36 二级/三级两个真实事件除外，
    # 它没有进入九组重复表；保留为可追溯事件但不要求重复表出现）。
    by_original: dict[str, list[str]] = {}
    for event_id, event in events.items():
        by_original.setdefault(str(event["original_id"]), []).append(event_id)
    for original, ids in sorted(by_original.items()):
        if len(ids) > 1 and original != "P36":
            listed = duplicate_seen.get(original, set())
            missing = sorted(set(ids) - listed)
            if missing or len(listed) != len(ids):
                errors.append(
                    f"{_doc_label(HISTORY_INDEX)}：{original} 有 {len(ids)} 个历史事件（{', '.join(ids)}），"
                    f"§四重复编号表须逐个列出；缺失/不一致：{', '.join(missing) or '多列或重复'}"
                )
    for original, listed in duplicate_seen.items():
        ids = set(by_original.get(original, []))
        if len(listed) != len(ids) or not listed.issubset(ids):
            errors.append(
                f"{_doc_label(HISTORY_INDEX)}：§四 {original} 的事件集合 {sorted(listed)} "
                f"与 §三 该编号事件 {sorted(ids)} 不一致"
            )
    return events


def parse_status_milestones() -> dict[str, str]:
    """兼容辅助：返回原编号唯一时的事件状态 `{原编号: 状态}`。

    这不是历史唯一来源；同号多事件在历史索引中各自保留，不能调用本函数推断另一事件
    的完成情况。检查器内部一律使用 parse_history_events() 的 event_id 键。
    """
    events = parse_history_events()
    grouped: dict[str, list[str | None]] = {}
    for event in events.values():
        grouped.setdefault(str(event["original_id"]), []).append(event["status"])
    return {
        original: statuses[0]
        for original, statuses in grouped.items()
        if len(statuses) == 1 and statuses[0] is not None
    }


def check_current_sources(errors: list[str]) -> None:
    """当前状态入口及维护中的功能/限制文档必须存在（拆分后防止来源丢失被当成通过）。"""
    for doc in CURRENT_STATUS_DOCS:
        if not doc.exists():
            errors.append(f"缺少当前状态文档：{_doc_label(doc)}")


HTML_ANCHOR = re.compile(r'<a\s+id="([^"]+)"\s*>\s*</a>')
FENCE = re.compile(r"^\s*(```|~~~)")


def _unfenced_lines(lines: list[str]):
    """逐行给出 1-based 行号与是否在围栏代码块内；代码示例不是实际链接或状态。"""
    in_fence = False
    for lineno, line in enumerate(lines, start=1):
        if FENCE.match(line):
            in_fence = not in_fence
            yield lineno, line, True
            continue
        yield lineno, line, in_fence


def _archive_entry(filename: str, archive: Path, archives: dict[str, dict[str, object]]) -> dict[str, object]:
    """一次检查内按文件名复用同一归档的原文与显式锚点集；只缓存当前调用，不跨进程。"""
    if filename not in archives:
        content = read(archive)
        lines = content.splitlines()
        anchors: dict[str, list[int]] = {}
        fenced_lines: set[int] = set()
        for lineno, line, fenced in _unfenced_lines(lines):
            if fenced:
                fenced_lines.add(lineno)
                continue
            for anchor in HTML_ANCHOR.findall(line):
                anchors.setdefault(anchor, []).append(lineno)
        archives[filename] = {"lines": lines, "anchors": anchors, "fenced": fenced_lines}
    return archives[filename]


def check_history_index_links(
    events: dict[str, dict[str, object]],
    errors: list[str],
    archives: dict[str, dict[str, object]] | None = None,
) -> None:
    """索引里的每个历史事件定位必须是归档内唯一声明真实存在的显式锚点。"""
    if archives is None:
        archives = {}
    for event_id, event in events.items():
        target = str(event["target"])
        if "#" not in target:
            errors.append(f"{_doc_label(HISTORY_INDEX)}:{event['line']}：{event_id} 缺少归档显式锚点定位")
            continue
        filename, anchor = target.rsplit("#", 1)
        archive = HISTORY_INDEX.parent / filename
        if not archive.exists():
            errors.append(f"{_doc_label(HISTORY_INDEX)}:{event['line']}：{event_id} 指向不存在的归档 `{filename}`")
            continue
        anchors = _archive_entry(filename, archive, archives)["anchors"]
        hits = anchors.get(anchor, [])
        if not hits:
            errors.append(
                f"{_doc_label(HISTORY_INDEX)}:{event['line']}：{event_id} 指向的归档 `{filename}` 没有锚点 `{anchor}`"
            )
        elif len(hits) > 1:
            errors.append(
                f"{_doc_label(HISTORY_INDEX)}:{event['line']}：{event_id} 指向的归档 `{filename}` 锚点 `{anchor}` 重复声明，无法确定归属"
            )


ARCHIVE_HEADING = re.compile(r"^(#{2,3})\s+(.+?)\s*#*\s*$")
ARCHIVE_MILESTONE_HEADING = re.compile(r"^([MP]\d+)\s+—\s+")


def check_history_archive_records(
    events: dict[str, dict[str, object]],
    errors: list[str],
    archives: dict[str, dict[str, object]],
) -> None:
    """归档原标题、显式 Status 与索引逐事件核对归属；不推断语义。

    事件块从显式锚点与随后原标题开始，到下一个事件/续属锚点或同级/更高级标题结束。
    `<event-id>-status` 是明确声明的续属锚点，只归属对应事件；交错原文中的不同
    Status 因此各自归属，不合并。只在结构确定的块内读取标准 Status 行。
    """
    by_file: dict[str, list[dict[str, object]]] = {}
    for event in events.values():
        target = str(event["target"])
        if "#" not in target:
            continue
        by_file.setdefault(target.rsplit("#", 1)[0], []).append(event)
    # 反向核对全部归档，不能只看索引仍引用到的文件：P68 等单事件归档的索引行被删后，
    # 文件会从 by_file 消失；仍须从它自身的显式声明发现漏行。
    filenames = set(by_file)
    filenames.update(
        path.name for path in HISTORY_INDEX.parent.glob("*.md") if path.name != HISTORY_INDEX.name
    )
    for filename in sorted(filenames):
        file_events = by_file.get(filename, [])
        archive = HISTORY_INDEX.parent / filename
        if not archive.exists():
            continue  # check_history_index_links 报缺失归档
        entry = _archive_entry(filename, archive, archives)
        lines = entry["lines"]
        anchors = entry["anchors"]
        fenced_lines = entry["fenced"]
        # 行号 → [(归属事件, 是否 `<event>-status` 续属记录)]。按索引定位的显式锚点
        # 与明确声明的 `<event>-status` 续属锚点判定归属，不凭锚点名字猜事件。
        anchor_owner: dict[int, list[tuple[dict[str, object], bool]]] = {}
        for event in file_events:
            event_id = str(event["event_id"])
            own_anchor = str(event["target"]).rsplit("#", 1)[1]
            for anchor, continuation in ((own_anchor, False), (f"{event_id}-status", True)):
                for lineno in anchors.get(anchor, []):
                    owners = anchor_owner.setdefault(lineno, [])
                    if all(owner is not event for owner, _cont in owners):
                        owners.append((event, continuation or anchor == f"{event_id}-status"))
        boundary_lines = set(anchor_owner)
        for lineno, owners in sorted(anchor_owner.items()):
            if len(owners) > 1:
                ids = "、".join(str(owner["event_id"]) for owner, _cont in owners)
                errors.append(
                    f"{_doc_label(archive)}:{lineno}：同一显式锚点同时被 {ids} 声明，无法确定标题/Status 归属"
                )
        headings: dict[int, tuple[int, str]] = {}
        for lineno, line, fenced in _unfenced_lines(lines):
            if fenced:
                continue
            match = ARCHIVE_HEADING.match(line)
            if match:
                headings[lineno] = (len(match.group(1)), match.group(2).strip())
        # 归档里的明确声明 = 未被围栏包住的单行显式锚点，后接（可隔空行）M/P 原标题。
        # 按锚点而非原编号找回索引事件，保留同号不同事件与 P36 的 h2/h3 两种层级。
        line_anchors: dict[int, list[str]] = {}
        for anchor, anchor_lines in anchors.items():
            for anchor_line in anchor_lines:
                line_anchors.setdefault(anchor_line, []).append(anchor)
        indexed_by_anchor: dict[str, dict[str, object]] = {}
        for event in file_events:
            target = str(event["target"])
            if "#" not in target:
                continue
            target_file, target_anchor = target.rsplit("#", 1)
            if target_file == filename:
                indexed_by_anchor.setdefault(target_anchor, event)
        for heading_line in sorted(headings):
            _level, title = headings[heading_line]
            heading_match = ARCHIVE_MILESTONE_HEADING.match(title)
            if heading_match is None:
                continue
            anchor_line = heading_line - 1
            while anchor_line >= 1 and not lines[anchor_line - 1].strip():
                anchor_line -= 1
            heading_anchors = line_anchors.get(anchor_line, []) if anchor_line >= 1 else []
            if len(heading_anchors) != 1:
                continue  # 没有唯一前置显式锚点的原标题不凭编号猜归属
            anchor = heading_anchors[0]
            original = heading_match.group(1)
            event = indexed_by_anchor.get(anchor)
            if event is None:
                errors.append(
                    f"{_doc_label(archive)}:{heading_line}：归档明确声明的历史事件 {original}「{title}」"
                    f"没有保留在 {_doc_label(HISTORY_INDEX)} 的历史事件索引中（定位锚点 `{anchor}`）"
                )
            elif str(event["original_id"]) != original:
                errors.append(
                    f"{_doc_label(archive)}:{heading_line}：归档标题的原编号 {original} 与索引事件 "
                    f"{event['event_id']} 的原编号 {event['original_id']} 不一致"
                )
        if not file_events:
            continue  # 未被索引引用的归档只参与反向核对，不扩张对其正文的 Status 治理
        owned_lines: set[int] = set()
        records: dict[str, list[tuple[int, str]]] = {str(e["event_id"]): [] for e in file_events}
        for start_line in sorted(anchor_owner):
            event, continuation = anchor_owner[start_line][0]
            event_id = str(event["event_id"])
            level = 7
            scan_from = start_line + 1
            if not continuation:
                probe = start_line + 1
                while probe <= len(lines) and not lines[probe - 1].strip():
                    probe += 1
                heading = headings.get(probe)
                if heading is None:
                    errors.append(
                        f"{_doc_label(archive)}:{start_line}：{event_id} 的显式锚点后找不到原标题（索引标题：{event['title']}）"
                    )
                else:
                    level, title = heading
                    scan_from = probe + 1
                    if title != str(event["title"]).strip():
                        errors.append(
                            f"{_doc_label(archive)}:{probe}：{event_id} 的归档原标题「{title}」与索引标题「{event['title']}」不一致"
                        )
            for lineno in range(scan_from, len(lines) + 1):
                if lineno in boundary_lines:
                    break
                heading = headings.get(lineno)
                if heading is not None and heading[0] <= level:
                    break
                if lineno in owned_lines:
                    errors.append(f"{_doc_label(archive)}:{lineno}：事件块归属重叠，无法确定 Status/标题归属")
                    break
                owned_lines.add(lineno)
                if lineno in fenced_lines:
                    continue  # 围栏代码中的 Status 只是示例，不归入事件的实际状态记录
                line = lines[lineno - 1]
                token = current_status_token(line)
                if token is not None:
                    records[event_id].append((lineno, token))
                    if token not in VALID_STATUS:
                        errors.append(
                            f"{_doc_label(archive)}:{lineno}：{event_id} 明确归属的 Status `{token}` 不在 {sorted(VALID_STATUS)} 里"
                        )
        # 没有任何事件块认领的结构化 Status 不能被默认为同号某事件的原状态。
        for lineno, line in enumerate(lines, start=1):
            if lineno in fenced_lines or lineno in owned_lines:
                continue
            if current_status_token(line) is not None:
                errors.append(f"{_doc_label(archive)}:{lineno}：结构化 Status 找不到明确归属的事件，需人工核对归属")
        for event in file_events:
            event_id = str(event["event_id"])
            statuses = records[event_id]
            values = sorted({token for _lineno, token in statuses})
            if len(values) > 1:
                errors.append(
                    f"{_doc_label(archive)}：{event_id} 明确归属块内出现冲突的结构化 Status {values}；不能让一条记录覆盖另一条"
                )
            declared = event["status"]
            if declared is None:
                if values:
                    errors.append(
                        f"{_doc_label(archive)}：{event_id} 索引记为原题下无 Status，但归档该事件明确归属块出现 Status {values}"
                    )
            elif not statuses:
                errors.append(
                    f"{_doc_label(archive)}：{event_id} 索引原状态为 `{declared}`，但归档找不到该事件明确归属的结构化 Status"
                )
            else:
                for lineno, token in statuses:
                    if token != declared:
                        errors.append(
                            f"{_doc_label(archive)}:{lineno}：{event_id} 归档明确归属的 Status `{token}` 与索引原状态 `{declared}` 不一致"
                        )


def check_status_values(events: dict[str, dict[str, object]], errors: list[str]) -> None:
    if not events:
        errors.append(f"{_doc_label(HISTORY_INDEX)}：没有解析到任何历史事件条目")
        return
    for event in events.values():
        status = event["status"]
        if status is not None and status not in VALID_STATUS:
            errors.append(
                f"{_doc_label(HISTORY_INDEX)}:{event['line']}：历史事件 {event['event_id']} 的原状态 `{status}` 不在 "
                f"{sorted(VALID_STATUS)} 里"
            )


def current_status_token(line: str) -> str | None:
    """返回当前文档或归档某行标准 Status 字段的值（普通行与列表项同一规则）；不是字段时返回 None。"""
    match = CURRENT_STATUS_FIELD.match(line)
    if not match:
        return None
    value = match.group(1).strip().strip("`*_'\"“”")
    token = re.match(r"[A-Za-z][A-Za-z0-9_-]*", value)
    return token.group(0) if token else value


def check_current_status_values(errors: list[str]) -> None:
    """当前三份状态文档可省略 Status；若实际出现标准 Status 字段，值必须合法。"""
    for doc in CURRENT_STATUS_DOCS:
        if not doc.exists():
            continue
        for lineno, line, fenced in _unfenced_lines(read(doc).splitlines()):
            if fenced:
                continue  # 围栏代码块中的 Status 只是示例
            value = current_status_token(line)
            if value is not None and value not in VALID_STATUS:
                errors.append(
                    f"{_doc_label(doc)}:{lineno}：当前状态文档的 Status `{value}` 不在 "
                    f"{sorted(VALID_STATUS)} 里"
                )


def check_milestone_refs(events: dict[str, dict[str, object]], errors: list[str]) -> None:
    """其他维护文档引用的 M/P 编号必须在历史索引里存在（仅存在性，不借历史断言当前状态）。"""
    existing = {str(event["original_id"]) for event in events.values()}
    for doc in _current_and_other_docs():
        if not doc.exists():
            errors.append(f"缺少文档：{_doc_label(doc)}")
            continue
        for lineno, line in enumerate(read(doc).splitlines(), start=1):
            if "docs-check: ignore" in line:
                continue
            for ref in re.findall(r"\b([MP]\d+)\b", line):
                if ref not in existing:
                    errors.append(
                        f"{_doc_label(doc)}:{lineno}：引用 {ref}，"
                        f"但 {_doc_label(HISTORY_INDEX)} 的历史事件索引里没有这个编号"
                    )


def check_event_id_refs(
    events: dict[str, dict[str, object]],
    errors: list[str],
    *,
    docs: list[Path] | None = None,
) -> None:
    """当前维护文档显式引用的事件标识（ev-…）必须存在于历史索引；不借 ev 别名猜当前状态。"""
    for doc in docs if docs is not None else _current_and_other_docs():
        if not doc.exists():
            continue
        for lineno, line, fenced in _unfenced_lines(read(doc).splitlines()):
            if fenced or "docs-check: ignore" in line:
                continue
            # 行内代码里的显式事件标识同样是引用；只跳过围栏代码示例。
            for event_id in re.findall(r"(?<![A-Za-z0-9_-])(ev-[a-z0-9-]+)(?![A-Za-z0-9_-])", line):
                if event_id not in events:
                    errors.append(
                        f"{_doc_label(doc)}:{lineno}：引用事件标识 `{event_id}`，"
                        f"但 {_doc_label(HISTORY_INDEX)} 的历史事件索引里没有这个事件"
                    )


MD_LINK = re.compile(r"!?\[[^\]]*\]\(([^)\s]+)(?:\s+[\"'][^)]*)?\)")
HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")


def _heading_slug(title: str) -> str:
    """GitHub 风格标题锚点的静态近似：小写，去内联标记，空格转 -，去标点。"""
    title = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", title.strip().lower())
    title = re.sub(r"[`*_~]", "", title)
    kept = "".join(ch for ch in title if ch.isalnum() or ch in "_ -")
    return kept.replace(" ", "-")


def _doc_anchor_report(text: str) -> tuple[set[str], dict[str, int]]:
    anchors: set[str] = set()
    seen: dict[str, int] = {}
    for _lineno, line, fenced in _unfenced_lines(text.splitlines()):
        if fenced:
            continue
        for anchor in HTML_ANCHOR.findall(line):
            anchors.add(anchor)
        match = HEADING.match(line)
        if match:
            base = _heading_slug(match.group(2))
            count = seen.get(base, 0)
            anchors.add(base if count == 0 else f"{base}-{count}")
            seen[base] = count + 1
    return anchors, seen


def _resolve_doc_link(source: Path, target: str) -> Path:
    return (source.parent / target).resolve()


def check_maintained_links(errors: list[str], *, docs: list[Path] | None = None) -> None:
    """维护中文档（当前状态、根入口、架构/SETUP/术语与 docs/product）的相对链接真实且显式锚点/标题锚点存在。

    外部 URL、图片、围栏代码和内联代码不是这里核对的链接；同文档 # 锚点也按当前文档
    的标题/显式锚点核验；归档正文与全仓链接不在范围。
    """
    scanned = [p.resolve() for p in (docs if docs is not None else _current_and_other_docs()) if p.exists()]
    for doc in scanned:
        text = read(doc)
        in_fence = False
        for lineno, line in enumerate(text.splitlines(), start=1):
            if FENCE.match(line):
                in_fence = not in_fence
                continue
            if in_fence:
                continue
            clean = re.sub(r"`[^`]*`", "", line)
            for raw in MD_LINK.findall(clean):
                href = raw.strip("<>")
                if not href or href.startswith(("/", "//")) or re.match(r"^[A-Za-z][A-Za-z0-9+.-]*:", href):
                    continue
                file_part, sep, fragment = href.partition("#")
                file_part = unquote(file_part)
                if not file_part:
                    destination = doc
                    fragment = unquote(fragment)
                else:
                    destination = _resolve_doc_link(doc, file_part)
                    if not destination.exists():
                        errors.append(f"{_doc_label(doc)}:{lineno}：相对链接指向不存在的文件 `{href}`")
                        continue
                    if destination.is_dir():
                        if sep:
                            errors.append(f"{_doc_label(doc)}:{lineno}：目录链接带无法核验的锚点 `{href}`")
                        continue
                    if destination.suffix.lower() != ".md":
                        if sep:
                            errors.append(f"{_doc_label(doc)}:{lineno}：非 Markdown 目标带无法核验的锚点 `{href}`")
                        continue
                    fragment = unquote(fragment)
                if not sep or not fragment:
                    continue
                if destination.suffix.lower() != ".md":
                    errors.append(f"{_doc_label(doc)}:{lineno}：非 Markdown 目标带无法核验的锚点 `{href}`")
                    continue
                if not destination.exists():
                    if destination == doc:
                        errors.append(f"{_doc_label(doc)}:{lineno}：锚点 `{href}` 指向的当前文档不存在")
                    continue
                # 被链接的目标可能不在本次检查集合中（如历史索引导航或专题文档）；只读链接目标本身，不扫全仓。
                target_text = text if destination == doc else read(destination)
                anchors, _seen = _doc_anchor_report(target_text)
                if fragment not in anchors:
                    errors.append(
                        f"{_doc_label(doc)}:{lineno}：相对链接 `{href}` 的目标文档 `{_doc_label(destination)}` 没有该显式锚点或标题锚点"
                    )


def check_current_state_refs(errors: list[str]) -> None:
    """当前状态文档中，同一显式事件标识被标准 Status 字段写成互相冲突的值时报错。

    只检查当前状态来源里实际写出的标准 Status 字段及同一行的 ev-… 事件标识；
    不把自然语言状态词当字段，不拿历史原状态推导当前功能是否完成（那是人工核对）。
    """
    seen: dict[str, tuple[str, str, int]] = {}
    for doc in CURRENT_STATUS_DOCS:
        if not doc.exists():
            continue
        for lineno, line, fenced in _unfenced_lines(read(doc).splitlines()):
            if fenced or "docs-check: ignore" in line:
                continue
            token = current_status_token(line)
            if token is None or token not in VALID_STATUS:
                continue  # 非法值由 check_current_status_values 报
            for event_id in set(re.findall(r"(?<![A-Za-z0-9_-])(ev-[a-z0-9-]+)(?![A-Za-z0-9_-])", line)):
                if event_id not in seen:
                    seen[event_id] = (token, _doc_label(doc), lineno)
                    continue
                first, first_doc, first_line = seen[event_id]
                if first != token:
                    errors.append(
                        f"{_doc_label(doc)}:{lineno}：当前状态记录把事件 `{event_id}` 写为 `{token}`，"
                        f"但 {first_doc}:{first_line} 写的是 `{first}`；同一显式事件的当前结构化状态冲突"
                    )


def check_contradictions(events: dict[str, dict[str, object]], errors: list[str]) -> None:
    """明确归属的历史完成事件，不应被维护文档说成未实现/实现中。

    同编号多事件仅在行内显式写 event_id 时按该事件归属；裸编号无法确定是哪一事件时，
    不把其中某个 completed 当成另一事件或当前功能的完成证明（不强制合并阶段结论）。
    这条检查只保护历史事实陈述，不表示历史 completed 证明当前产品功能全部完成。
    """
    by_original: dict[str, list[dict[str, object]]] = {}
    for event in events.values():
        by_original.setdefault(str(event["original_id"]), []).append(event)
    for doc in _current_and_other_docs():
        if not doc.exists():
            continue
        for lineno, line in enumerate(read(doc).splitlines(), start=1):
            if "docs-check: ignore" in line:
                continue
            hits = [word for word in CONTRADICTION_WORDS if word in line]
            if not hits:
                continue
            attributed: list[dict[str, object]] = []
            explicit = set(re.findall(r"\b(ev-[a-z0-9-]+)\b", line))
            for event_id, event in events.items():
                if event_id in explicit:
                    attributed.append(event)
            for ref in sorted(set(re.findall(r"\b([MP]\d+)\b", line))):
                matching = by_original.get(ref, [])
                # 裸编号只有在它指代的事件唯一、或其全部同号历史事件均为 completed 时，
                # 「未实现/待实现」才明确与历史事实矛盾。同号混有 partial 时不把 completed
                # 强推给 partial 的另一事件（也避免把历史 completed 当当前目标已完成）。
                if matching and all(e["status"] == "completed" for e in matching):
                    for event in matching:
                        if event not in attributed:
                            attributed.append(event)
            for event in attributed:
                if event["status"] == "completed":
                    errors.append(
                        f"{_doc_label(doc)}:{lineno}：历史事件 {event['event_id']} 在 "
                        f"{_doc_label(HISTORY_INDEX)} 中的原状态是 completed，这里却说「{hits[0]}」"
                    )


def check_hardcoded_numbers(errors: list[str]) -> None:
    for doc in _current_and_other_docs():
        if not doc.exists():
            continue
        for lineno, line in enumerate(read(doc).splitlines(), start=1):
            if "docs-check: ignore" in line:
                continue
            match = HARDCODED.search(line)
            if match:
                errors.append(
                    f"{_doc_label(doc)}:{lineno}：出现会过期的硬编码数字 "
                    f"「{match.group(0)}」；改成指向代码或命令"
                )


def check_referenced_paths(errors: list[str]) -> None:
    checked: set[tuple[str, str]] = set()
    for doc in _current_and_other_docs():
        if not doc.exists():
            continue
        for lineno, line in enumerate(read(doc).splitlines(), start=1):
            for rel in PATH_LIKE.findall(line) + SCRIPT_LIKE.findall(line):
                if "*" in rel or "..." in rel:
                    continue
                key = (_doc_label(doc), rel)
                if key in checked:
                    continue
                checked.add(key)
                if not (ROOT / rel).exists():
                    errors.append(f"{_doc_label(doc)}:{lineno}：引用不存在的路径 `{rel}`")


def check_referenced_commands(errors: list[str]) -> None:
    for doc in _current_and_other_docs():
        if not doc.exists():
            continue
        for lineno, line in enumerate(read(doc).splitlines(), start=1):
            for module in MODULE_LIKE.findall(line):
                rel = Path("backend/src") / (module.replace(".", "/") + ".py")
                if not (ROOT / rel).exists():
                    errors.append(
                        f"{_doc_label(doc)}:{lineno}：命令引用的模块 `{module}` 不存在（应为 {rel.as_posix()}）"
                    )


def check_ci_commands_documented(errors: list[str]) -> None:
    """CI 的安装/测试命令必须在 SETUP.md 中可查。"""
    if not CI_FILE.exists() or not SETUP_FILE.exists():
        errors.append("缺少 .github/workflows/ci.yml 或 docs/SETUP.md")
        return
    setup = read(SETUP_FILE)
    for lineno, line in enumerate(read(CI_FILE).splitlines(), start=1):
        stripped = line.strip()
        if not stripped.startswith("run:"):
            continue
        command = stripped[len("run:") :].strip()
        if not command.startswith(CI_COMMAND_PREFIXES):
            continue
        # SETUP 里可以省略 -q 这类静音参数
        core = command.replace(" -q", "")
        if core not in setup:
            errors.append(
                f"{_doc_label(CI_FILE)}:{lineno}：CI 执行 `{command}`，"
                f"但 {_doc_label(SETUP_FILE)} 里找不到 `{core}`"
            )


def last_checked_problem(text: str, *, today: date | None = None) -> str | None:
    """「最后核对」是不是落后于同一文本里的日期：有问题返回可行动的描述，没问题返回 None。

    纯函数（只看传入的文本）—— `--selftest` 用合成文本验证它真的能红、也能绿。
    只用**不晚于今天**的日期算「已记到」：未来日期（路线图/迁移通知）不算。
    """
    declared = LAST_CHECKED.search(text)
    if declared is None:
        return "找不到「最后核对：YYYY-MM-DD」字段（读者靠它判断状态有多新）"
    try:
        declared_date = date.fromisoformat(declared.group(1))
    except ValueError:
        return f"「最后核对」不是合法日期：{declared.group(1)}"

    limit = today or date.today()
    latest: tuple[date, str, int] | None = None
    for match in DATE_LITERAL.finditer(text):
        raw = match.group(1)
        try:
            parsed = date.fromisoformat(raw)
        except ValueError:
            continue
        if parsed > limit:
            continue  # 未来日期（路线图/迁移通知）：不算「已经记到」
        if latest is None or parsed > latest[0]:
            latest = (parsed, raw, text.count("\n", 0, match.start()) + 1)
    if latest is None:  # 防御：头顶那个合法日期一定命中过，正常到不了这里
        return "正文里找不到任何日期，无法判断「最后核对」是否过期"
    if declared_date < latest[0]:
        return (
            f"顶部「最后核对」= {declared.group(1)}，但正文已记到 {latest[1]}"
            f"（第 {latest[2]} 行）——请把「最后核对」更新到 >= {latest[1]}"
        )
    return None


def current_entry_date_problem(
    entry_text: str,
    related: list[tuple[str, str]],
    *,
    today: date | None = None,
) -> str | None:
    """当前入口的「最后核对」不得落后于适用当前记录（features/limitations）已记到的日期。

    与 last_checked_problem 同样只用不晚于今天的日期。只供当前状态文档使用；
    历史归档的旧日期不参与当前口径。related 是 (文档标识, 文本) 的序列。
    """
    declared = LAST_CHECKED.search(entry_text)
    if declared is None:
        return "找不到「最后核对：YYYY-MM-DD」字段"
    try:
        declared_date = date.fromisoformat(declared.group(1))
    except ValueError:
        return f"「最后核对」不是合法日期：{declared.group(1)}"
    limit = today or date.today()
    latest: tuple[date, str, str] | None = None
    for label, text in related:
        for match in DATE_LITERAL.finditer(text):
            raw = match.group(1)
            try:
                parsed = date.fromisoformat(raw)
            except ValueError:
                continue
            if parsed > limit:
                continue  # 未来日期不是「已记到」
            if latest is None or parsed > latest[0]:
                latest = (parsed, raw, label)
    if latest is None:
        return None
    if declared_date < latest[0]:
        return (
            f"顶部「最后核对」= {declared.group(1)}，但适用当前记录 {latest[2]} 已记到 {latest[1]}"
            f"——请把入口「最后核对」更新到 >= {latest[1]}"
        )
    return None


def check_last_checked(errors: list[str]) -> None:
    """当前三份状态文档各自的最后核对检查，加当前入口对适用当前记录的日期检查。"""
    texts: dict[Path, str] = {}
    for doc in CURRENT_STATUS_DOCS:
        if not doc.exists():
            continue
        text = read(doc)
        texts[doc] = text
        problem = last_checked_problem(text)
        if problem:
            errors.append(f"{_doc_label(doc)}：{problem}")
    if STATUS_FILE in texts and len(texts) > 1:
        related: list[tuple[str, str]] = [
            (_doc_label(doc), text) for doc, text in texts.items() if doc != STATUS_FILE
        ]
        # 只用同一组当前状态来源；OTHER_DOCS 的旧历史日期不属于当前状态口径。
        problem = current_entry_date_problem(texts[STATUS_FILE], related)
        if problem:
            errors.append(f"{_doc_label(STATUS_FILE)}：{problem}")
        # 同时比较各当前来源自己声明的「最后核对」记录，而不只比较正文里的提及日期。
        dated_records: list[tuple[str, str]] = []
        for doc, text in texts.items():
            if doc == STATUS_FILE:
                continue
            match = LAST_CHECKED.search(text)
            if match:
                dated_records.append((_doc_label(doc), f"最后核对：{match.group(1)}\n"))
        problem = current_entry_date_problem(texts[STATUS_FILE], dated_records)
        if problem and not any(_doc_label(STATUS_FILE) in err and problem in err for err in errors):
            errors.append(f"{_doc_label(STATUS_FILE)}：{problem}")


def selftest() -> int:
    """离线自检：这条检查必须能正确变红、也能变绿（CI 的 docs 任务每次都会跑）。

    用合成文本把「过期 / 新鲜 / 只有未来日期 / 缺字段 / 非法日期 / 正文无日期」六种情况都钉住。
    """
    today = date(2026, 10, 3)
    cases: list[tuple[str, str, bool]] = [
        (
            "过期：顶部 2026-09-12 < 正文 2026-10-03",
            "最后核对：2026-09-12（`main` 分支）。\n\n- 2026-10-03 做完 X。\n",
            True,
        ),
        (
            "新鲜：顶部与正文同为 2026-10-03",
            "最后核对：2026-10-03。\n\n- 2026-10-03 做完 X。\n",
            False,
        ),
        (
            "正文只有未来日期（路线图/迁移通知）→ 不算「已记到」",
            "最后核对：2026-10-03。\n\n- ubuntu-latest 2026-10-19 起迁移到 Ubuntu 26。\n",
            False,
        ),
        ("缺「最后核对」字段", "没有这个字段。\n\n- 2026-10-03 做完 X。\n", True),
        ("「最后核对」不是合法日期", "最后核对：2026-13-99。\n\n- 2026-10-03 做完 X。\n", True),
        (
            "正文只有更早的日期 → 不该误报",
            "最后核对：2026-10-03。\n\n- 2026-09-30 做完 X。\n",
            False,
        ),
    ]
    failures = 0
    for label, text, expect_problem in cases:
        problem = last_checked_problem(text, today=today)
        ok = (problem is not None) == expect_problem
        if not ok:
            failures += 1
        state = "ok" if ok else "FAIL"
        detail = f"（{problem}）" if problem else ""
        print(
            f"  [{state}] {label} → 期望{'红' if expect_problem else '绿'}，"
            f"实际{'红' if problem else '绿'}{detail}"
        )
    summary = "全部符合预期" if not failures else f"{failures} 个不符合预期"
    print(f"check_docs --selftest：{len(cases)} 个场景，{summary}")
    return 0 if not failures else 1


def main(argv: list[str] | None = None) -> int:
    _configure_output()
    if argv and "--selftest" in argv:
        return selftest()
    errors: list[str] = []
    events = parse_history_events(errors)
    check_current_sources(errors)
    check_current_status_values(errors)
    archives: dict[str, dict[str, object]] = {}
    check_history_index_links(events, errors, archives)
    check_history_archive_records(events, errors, archives)
    check_status_values(events, errors)
    check_milestone_refs(events, errors)
    check_event_id_refs(events, errors)
    check_contradictions(events, errors)
    check_maintained_links(errors)
    check_current_state_refs(errors)
    check_hardcoded_numbers(errors)
    check_referenced_paths(errors)
    check_referenced_commands(errors)
    check_ci_commands_documented(errors)
    check_last_checked(errors)

    if errors:
        print("文档一致性检查未通过：")
        for err in errors:
            print(f"  - {err}")
        return 1

    originals = {str(event["original_id"]) for event in events.values()}
    print(
        f"文档一致性检查通过（历史索引 {len(events)} 个事件、{len(originals)} 个原编号；"
        f"当前状态来源 {len(CURRENT_STATUS_DOCS)} 份）"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
