"""save_turn_outputs：把本轮临时目录里的命令产物保存到工作区（成果目录）。

命令默认在「本轮临时目录」里运行（见 services/turn_scratch.py）：同一轮内共享、
本轮结束时删除。删除前主循环会把未保存的文件清单交给模型；这个工具是模型把要
保留的文件复制到工作区的唯一入口（不经过 shell，也不需要审批：源是 QIO 自己的
临时目录，目标是受限模式下的工作区自由区）。
"""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

from agent import prompts
from agent.services import turn_scratch
from agent.tools.base import Tool, ToolResult


def _clean_relative(value: str) -> str | None:
    """把用户/模型给的路径整理成「相对路径」；绝对路径、盘符、.. 一律拒绝。"""
    text = str(value or "").strip().replace("\\", "/")
    if not text:
        return None
    head = text.split("/", 1)[0]
    if text.startswith("/") or text.startswith("~") or ":" in head:
        return None
    parts = [part for part in text.split("/") if part not in ("", ".")]
    if not parts or any(part == ".." for part in parts):
        return None
    return "/".join(parts)


def _inside(root: Path, path: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except (ValueError, OSError):
        return False


def _unique_target(target: Path) -> Path:
    if not target.exists():
        return target
    for index in range(1, 1000):
        candidate = target.with_name(target.stem + f" ({index})" + target.suffix)
        if not candidate.exists():
            return candidate
    return target


class SaveTurnOutputsTool(Tool):
    name = "save_turn_outputs"
    description = prompts.TOOL_DESCRIPTIONS["save_turn_outputs"]
    parameters = {
        "type": "object",
        "properties": {
            "files": {
                "type": "array",
                "items": {"type": "string"},
                "description": (
                    "要保存的文件：本轮临时目录里的相对路径（命令结果里给出的那些）。"
                ),
            },
            "destination": {
                "type": "string",
                "description": (
                    "可选：工作区内的相对子目录（省略 = 工作区根目录）。"
                ),
            },
        },
        "required": ["files"],
    }
    inject = ["computer"]

    def __init__(self, computer: Any = None) -> None:
        self.computer = computer

    async def run(self, **kwargs: Any) -> ToolResult:
        scratch = turn_scratch.current()
        if scratch is None:
            return ToolResult(
                ok=False,
                error="当前没有本轮临时目录：没有可保存的命令产物。",
                code="no_scratch",
                category="validation",
                recoverable=False,
            )
        files = kwargs.get("files") or []
        if isinstance(files, str):
            files = [files]
        if not isinstance(files, (list, tuple)) or not files:
            return ToolResult(
                ok=False,
                error="files 必填：给出临时目录里的文件相对路径（可多个）。",
                code="missing_argument",
                category="validation",
                recoverable=True,
            )
        if self.computer is None:
            return ToolResult(
                ok=False,
                error="工作区服务不可用：本次没有保存任何文件。",
                category="unavailable",
                recoverable=False,
            )
        workspace = Path(self.computer.root())
        destination = _clean_relative(str(kwargs.get("destination") or "")) or ""
        target_dir = workspace / destination if destination else workspace
        if not _inside(workspace, target_dir):
            return ToolResult(
                ok=False,
                error="destination 必须是工作区内的相对子目录（不能是绝对路径或 ..）。",
                code="invalid_destination",
                category="validation",
                recoverable=True,
            )
        saved: list[dict] = []
        errors: list[str] = []
        for raw in list(files)[:50]:
            relative = _clean_relative(str(raw))
            if relative is None:
                errors.append(f"{raw}：不是临时目录里的相对路径")
                continue
            source = scratch.root / relative
            try:
                if not source.is_file():
                    errors.append(f"{relative}：临时目录里没有这个文件")
                    continue
            except OSError:
                errors.append(f"{relative}：读不到这个文件")
                continue
            try:
                target_dir.mkdir(parents=True, exist_ok=True)
                target = _unique_target(target_dir / source.name)
                shutil.copy2(source, target)
            except OSError as exc:
                errors.append(f"{relative}：保存失败（{type(exc).__name__}）")
                continue
            scratch.mark_saved(relative)
            try:
                shown = target.relative_to(workspace).as_posix()
            except ValueError:
                shown = str(target)
            saved.append({"source": relative, "saved": shown, "bytes": _size(target)})
        if not saved:
            return ToolResult(
                ok=False,
                error="没有保存任何文件：" + "；".join(errors[:5]),
                code="save_failed",
                category="validation",
                recoverable=True,
            )
        lines = [f"已保存 {len(saved)} 个文件到工作区："]
        lines.extend(f"- {item['saved']}（来自 {item['source']}）" for item in saved)
        if errors:
            lines.append("没有保存的：" + "；".join(errors[:5]))
        return ToolResult(
            ok=not errors,
            content="\n".join(lines),
            error=("部分文件没有保存：" + "；".join(errors[:5])) if errors else None,
            code="saved" if not errors else "partial",
            data={"saved": saved, "errors": errors},
        )


def _size(path: Path) -> int:
    try:
        return int(path.stat().st_size)
    except OSError:
        return 0
