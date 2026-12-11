# -*- coding: utf-8 -*-
"""本轮临时目录的「保存窗口」（AgentLoop 集成）。

契约（2026-12-12）：命令在本轮临时目录里产生的文件，在本轮结束前由主循环把
未保存清单交给模型；模型可以用 save_turn_outputs 保存到工作区。不保存的，
本轮结束直接删除（并在结果里留下「哪些文件被删」的记录）。
"""

from __future__ import annotations

from pathlib import Path

from agent.adapters.base import AdapterMode, ChatMessage, Completion, ToolCall
from agent.api.bus import EventBus
from agent.core.loop import AgentLoop
from agent.services import turn_scratch
from agent.tools.base import Tool, ToolResult
from agent.tools.registry import ToolRegistry
from agent.tools.temp_outputs import SaveTurnOutputsTool


class _ScratchWriterTool(Tool):
    name = "scratch_writer"
    description = "在本轮临时目录里生成 report.md"
    parameters = {"type": "object", "properties": {}}

    def __init__(self) -> None:
        self.scratch_root: Path | None = None

    async def run(self, **kwargs):  # noqa: ANN003
        scratch = turn_scratch.current()
        assert scratch is not None, "命令工具必须拿到本轮的临时目录"
        self.scratch_root = scratch.root
        (scratch.root / "report.md").write_text("hello", encoding="utf-8")
        return ToolResult(ok=True, content="已生成 report.md")


class _CaptureAdapter:
    mode = AdapterMode.NATIVE
    model = "test"

    def __init__(self, script):  # noqa: ANN001
        self.calls = 0
        self.messages: list[list[ChatMessage]] = []
        self._script = script

    async def complete(self, messages, tools, **kw):  # noqa: ANN001
        self.calls += 1
        self.messages.append(list(messages))
        step = self._script[min(self.calls - 1, len(self._script) - 1)]
        return step()


def _tool_call(name: str, arguments: dict | None = None) -> Completion:
    return Completion(
        message=ChatMessage(
            role="assistant",
            content=None,
            tool_calls=[ToolCall(id=f"call_{name}", name=name, arguments=arguments or {})],
        )
    )


def _answer(text: str = "完成") -> Completion:
    return Completion(message=ChatMessage(role="assistant", content=text))


async def test_unsaved_scratch_files_are_shown_then_deleted():
    writer = _ScratchWriterTool()
    registry = ToolRegistry()
    registry.register(writer)
    adapter = _CaptureAdapter([lambda: _tool_call("scratch_writer"), _answer])
    loop = AgentLoop(adapter, registry, EventBus(), turn_id="turn_scratch_unsaved")

    result = await loop.run("生成一份报告")

    assert result.final_content == "完成"
    # 第二次模型调用之前，系统消息里必须有清单（模型因此有机会保存）
    second = adapter.messages[1]
    joined = "\n".join(str(item.content or "") for item in second)
    assert "【本轮临时文件】" in joined
    assert "- report.md" in joined
    assert "save_turn_outputs" in joined
    # 没有保存：本轮结束真的删掉，并留下记录
    assert writer.scratch_root is not None
    assert not writer.scratch_root.exists(), "本轮结束必须删掉临时目录"
    warnings = "\n".join(result.warnings)
    assert "没有保存" in warnings and "report.md" in warnings


async def test_model_can_save_scratch_file_to_workspace(tmp_path: Path):
    writer = _ScratchWriterTool()
    registry = ToolRegistry()
    registry.register(writer)
    save_tool = SaveTurnOutputsTool(_FakeComputer(tmp_path / "workspace"))
    registry.register(save_tool)
    adapter = _CaptureAdapter(
        [
            lambda: _tool_call("scratch_writer"),
            lambda: _tool_call("save_turn_outputs", {"files": ["report.md"]}),
            _answer,
        ]
    )
    loop = AgentLoop(adapter, registry, EventBus(), turn_id="turn_scratch_saved")

    result = await loop.run("生成一份报告并保存")

    saved = tmp_path / "workspace" / "report.md"
    assert saved.is_file() and saved.read_text(encoding="utf-8") == "hello"
    assert writer.scratch_root is not None and not writer.scratch_root.exists()
    assert "没有保存" not in "\n".join(result.warnings)


class _FakeComputer:
    def __init__(self, root: Path) -> None:
        self._root = Path(root)

    def root(self) -> Path:
        return self._root
