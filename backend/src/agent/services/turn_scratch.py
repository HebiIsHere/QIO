"""本轮命令的临时目录（任务临时目录）。

命令的默认工作目录是「本轮临时目录」：同一轮内所有命令共用一个目录，本轮结束时
删除；删除前主循环把还没保存的文件清单交给模型，模型可以用 save_turn_outputs
把要保留的文件复制到工作区（成果目录）。

为什么不是每条命令一个目录：多步流程（先安装/编译、再运行/打包）需要中间产物在
两条命令之间还存在；每条命令一个新目录会让第二步找不到第一步的产物。

为什么不是工作区：工作区是用户文件与成果的存放处；命令的草稿属于可丢弃的中间物，
放临时目录既避免污染用户文件，也不把「命令默认位置」当成权限边界（受限模式的
自由区仍然是工作区本身，由权限判定决定，不由 cwd 决定）。
"""

from __future__ import annotations

import logging
import shutil
import tempfile
import time
from contextvars import ContextVar, Token
from dataclasses import dataclass, field
from pathlib import Path

logger = logging.getLogger(__name__)

#: 临时目录前缀；启动清理只认这个前缀（不碰系统临时目录里别人的东西）。
PREFIX = "qio-turn-"


@dataclass
class TurnScratch:
    root: Path
    saved: set[str] = field(default_factory=set)

    def _files(self) -> list[dict]:
        items: list[dict] = []
        if not self.root.is_dir():
            return items
        for path in sorted(self.root.rglob("*")):
            if not path.is_file():
                continue
            try:
                stat = path.stat()
            except OSError:
                continue
            items.append(
                {
                    "path": path.relative_to(self.root).as_posix(),
                    "size": int(stat.st_size),
                }
            )
        return items

    def files(self) -> list[dict]:
        """当前目录里的全部文件（相对路径 + 字节数）。"""
        return self._files()

    def unsaved(self) -> list[dict]:
        """还没有通过 save_turn_outputs 保存到工作区的文件。"""
        return [item for item in self._files() if item["path"] not in self.saved]

    def mark_saved(self, relative: str) -> None:
        self.saved.add(str(relative).replace("\\", "/"))

    def snapshot(self) -> dict[str, tuple[int, int]]:
        snapshot: dict[str, tuple[int, int]] = {}
        for item in self._files():
            try:
                stat = (self.root / item["path"]).stat()
            except OSError:
                continue
            snapshot[item["path"]] = (int(stat.st_size), int(stat.st_mtime_ns))
        return snapshot

    def changed_since(self, snapshot: dict[str, tuple[int, int]] | None) -> list[str]:
        """快照之后新出现或被改过的文件（相对路径）。"""
        changed: list[str] = []
        for item in self._files():
            try:
                stat = (self.root / item["path"]).stat()
            except OSError:
                continue
            current = (int(stat.st_size), int(stat.st_mtime_ns))
            if snapshot is None or snapshot.get(item["path"]) != current:
                changed.append(item["path"])
        return changed

    def display_path(self) -> str:
        return str(self.root)


_CURRENT: ContextVar[TurnScratch | None] = ContextVar("qio_turn_scratch", default=None)


def begin() -> tuple[TurnScratch, Token]:
    root = Path(tempfile.mkdtemp(prefix=PREFIX))
    scratch = TurnScratch(root=root)
    return scratch, _CURRENT.set(scratch)


def current() -> TurnScratch | None:
    return _CURRENT.get()


def end(scratch: TurnScratch, token: Token) -> None:
    """本轮结束：恢复上下文并删除目录（调用方负责在删除前把清单交给模型）。"""
    try:
        _CURRENT.reset(token)
    except ValueError:
        _CURRENT.set(None)
    shutil.rmtree(scratch.root, ignore_errors=True)


def cleanup_orphans(max_age_seconds: float = 24 * 3600) -> int:
    """启动时清理崩溃/强退留下的旧临时目录（只认自己的前缀）。"""
    removed = 0
    cutoff = time.time() - max(60.0, float(max_age_seconds))
    try:
        entries = list(Path(tempfile.gettempdir()).glob(PREFIX + "*"))
    except OSError:
        return 0
    for path in entries:
        if not path.is_dir():
            continue
        try:
            if path.stat().st_mtime > cutoff:
                continue
        except OSError:
            continue
        shutil.rmtree(path, ignore_errors=True)
        removed += 1
    if removed:
        logger.info("removed %s stale turn scratch dirs", removed)
    return removed
