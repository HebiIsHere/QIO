# -*- coding: utf-8 -*-
"""命令默认落在「本轮临时目录」：结果里必须告诉模型位置、生命周期和产物。

2026-12-12 决策：命令不再默认跑在工作区（工作区只放用户文件与成果），也不再每条
命令一个临时目录（多步命令需要在同目录里连续操作）。省略 cwd 时用本轮共享的临时
目录；显式给 cwd（例如项目目录）时照给的位置执行，不参与临时目录。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from agent.services import turn_scratch
from agent.services.computer import CommandRisk
from agent.tools.cmd_tools import RunProgramTool


class _BypassSandbox:
    """只给工具用：bypass 模式 + LOW 风险，让命令真的跑起来（不测权限）。"""

    def __init__(self, root: Path) -> None:
        self._root = Path(root)
        self.mode = "bypass"

    def classify_command(self, cmd: str) -> CommandRisk:
        return CommandRisk.LOW

    def classify_argv(self, program: str, args=None) -> CommandRisk:  # noqa: ANN001
        return CommandRisk.LOW

    def command_verdict(self, cmd: str):  # noqa: ANN201
        return "auto", CommandRisk.LOW

    def shell_verdict(self, cmd: str):  # noqa: ANN201
        return "auto", CommandRisk.LOW

    def command_verdict_for_program(self, program, args=None, **kwargs):  # noqa: ANN001,ANN201
        return "auto", CommandRisk.LOW

    def root(self) -> Path:
        return self._root


@pytest.mark.asyncio
async def test_run_program_without_cwd_uses_turn_scratch(tmp_path: Path):
    scratch, token = turn_scratch.begin()
    try:
        tool = RunProgramTool()
        tool.computer = _BypassSandbox(tmp_path / "workspace")
        result = await tool.run(
            program=sys.executable,
            args=["-c", "open('out.txt', 'w').write('written')"],
            timeout=30,
        )
        assert result.ok, result.error
        assert (scratch.root / "out.txt").is_file(), "命令必须真的跑在本轮临时目录里"
        assert "【临时目录】" in result.content
        assert str(scratch.root) in result.content
        assert "out.txt" in result.content
        assert "save_turn_outputs" in result.content
    finally:
        turn_scratch.end(scratch, token)


@pytest.mark.asyncio
async def test_run_program_with_explicit_cwd_stays_out_of_scratch(tmp_path: Path):
    project = tmp_path / "project"
    project.mkdir()
    scratch, token = turn_scratch.begin()
    try:
        tool = RunProgramTool()
        tool.computer = _BypassSandbox(tmp_path / "workspace")
        result = await tool.run(
            program=sys.executable,
            args=["-c", "open('out.txt', 'w').write('project')"],
            cwd=str(project),
            timeout=30,
        )
        assert result.ok, result.error
        assert (project / "out.txt").is_file(), "显式 cwd 必须照给的位置执行"
        assert "【临时目录】" not in result.content, "项目目录不属于本轮临时目录"
    finally:
        turn_scratch.end(scratch, token)
