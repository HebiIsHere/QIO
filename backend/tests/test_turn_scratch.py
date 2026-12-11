# -*- coding: utf-8 -*-
"""本轮命令的临时目录（services/turn_scratch.py）。

行为契约：
1. 同一轮内所有命令共用一个目录；本轮结束删除；
2. 快照能区分「本次命令新生成/修改」的文件；
3. 保存过的文件不再算未保存（save_turn_outputs 用）；
4. 结束清理只删自己的目录，不碰别人的。
"""

from __future__ import annotations

import time
from pathlib import Path

from agent.services import turn_scratch


def test_begin_current_end_deletes_directory():
    scratch, token = turn_scratch.begin()
    try:
        assert turn_scratch.current() is scratch
        target = scratch.root / "a.txt"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("hello", encoding="utf-8")
        assert [item["path"] for item in scratch.files()] == ["a.txt"]
        root = scratch.root
    finally:
        turn_scratch.end(scratch, token)
    assert not root.exists(), "本轮结束必须真的删掉临时目录"
    assert turn_scratch.current() is None


def test_snapshot_reports_only_new_or_changed_files():
    scratch, token = turn_scratch.begin()
    try:
        (scratch.root / "keep.txt").write_text("old", encoding="utf-8")
        snapshot = scratch.snapshot()
        assert scratch.changed_since(snapshot) == []
        (scratch.root / "new.txt").write_text("new", encoding="utf-8")
        changed = scratch.changed_since(snapshot)
        assert "new.txt" in changed and "keep.txt" not in changed
    finally:
        turn_scratch.end(scratch, token)


def test_mark_saved_removes_from_unsaved():
    scratch, token = turn_scratch.begin()
    try:
        (scratch.root / "out.bin").write_bytes(b"x")
        assert [item["path"] for item in scratch.unsaved()] == ["out.bin"]
        scratch.mark_saved("out.bin")
        assert scratch.unsaved() == []
        # 保存只记相对路径，不删文件（删除由本轮结束统一做）
        assert (scratch.root / "out.bin").is_file()
    finally:
        turn_scratch.end(scratch, token)


def test_cleanup_orphans_only_old_prefix_dirs(tmp_path, monkeypatch):
    monkeypatch.setattr(turn_scratch.tempfile, "gettempdir", lambda: str(tmp_path))
    old = tmp_path / (turn_scratch.PREFIX + "old")
    fresh = tmp_path / (turn_scratch.PREFIX + "fresh")
    other = tmp_path / "someone-else"
    for path in (old, fresh, other):
        path.mkdir()
    stale = time.time() - 10 * 24 * 3600
    import os
    os.utime(old, (stale, stale))
    removed = turn_scratch.cleanup_orphans(max_age_seconds=24 * 3600)
    assert removed == 1
    assert not old.exists()
    assert fresh.is_dir() and other.is_dir(), "只清自己的、过期的目录"
