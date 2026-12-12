# -*- coding: utf-8 -*-
"""提交消息与改动摘要的措辞：面向模型的是「文字卡」，不是内部表达式类型名。

背景（真实实测）：提交一张正文为「想吃饭了」的文字卡，模型回复说
「有效改动是给这张卡加了一条备注，但备注内容没有随提交传过来」。
原因：提交消息把内部类型名 note_added 原样给了模型，模型把 note 理解成「卡片上的备注」；
而它其实已经拿到了这张卡的正文。

本案钉住：
1. submission_turn_message 只给可读改动清单，不出现内部类型名与「×N」；
2. note_added / note_edited 的摘要是「新增文字卡 / 修改文字卡」，并带上正文字段；
3. 改动很多时给出上限与「另有 N 项」；
4. 互动政策的版本口径写明「version 是保存次数（含首次创建）」。

运行：cd backend; & ./.venv/Scripts/python.exe -m pytest tests/test_submission_message_wording.py -q
"""

from __future__ import annotations

from agent import prompts
from agent.interactive import submission


def _card(card_id: str, content: str, *, kind: str = "text", version: int = 1) -> dict:
    return {
        "id": card_id,
        "kind": kind,
        "content": content,
        "meta": {},
        "version": version,
        "x": 0.0,
        "y": 0.0,
        "w": 260.0,
        "h": 136.0,
    }


def _state(cards: list[dict], *, seq: int = 1) -> dict:
    return {
        "boardId": "b1",
        "seq": seq,
        "cards": cards,
        "groups": [],
        "links": [],
        "selection": [],
    }


def _message(after: dict, expressions: list[dict], *, note: str = "") -> str:
    return submission.submission_turn_message(
        board_id="b1",
        submission_id="s1",
        after=after,
        expressions=expressions,
        note=note,
    )


def test_added_text_card_expression_uses_card_wording_and_carries_content() -> None:
    expressions = submission.diff_states(_state([]), _state([_card("c1", "想吃饭了")]))
    assert [item["kind"] for item in expressions] == ["note_added"]
    expr = expressions[0]
    assert expr["summary"] == "新增文字卡：想吃饭了"
    assert "注释" not in expr["summary"]
    # 正文随表达式一起给出，模型不必再从材料块二次映射（也不会再以为正文没传过来）
    assert expr["content"] == "想吃饭了"


def test_edited_text_card_expression_uses_card_wording_and_carries_content() -> None:
    before = _state([_card("c1", "旧正文")])
    after = _state([_card("c1", "想吃饭了", version=2)])
    expressions = submission.diff_states(before, after)
    assert [item["kind"] for item in expressions] == ["note_edited"]
    assert expressions[0]["summary"] == "修改文字卡：想吃饭了"
    assert expressions[0]["content"] == "想吃饭了"


def test_submission_message_lists_readable_changes_without_internal_kind_names() -> None:
    after = _state([_card("c1", "想吃饭了")])
    expressions = submission.diff_states(_state([]), after)
    message = _message(after, expressions)
    assert "【互动板面提交】" in message
    assert "本次提交范围：卡片 1 项" in message
    assert "有效改动 1 项" in message
    assert "本次改动：" in message
    assert "- 新增文字卡：想吃饭了" in message
    # 内部类型名与「×N」不再出现在模型消息里（正是它们让模型理解成「备注」）
    assert "note_added" not in message
    assert "note_edited" not in message
    assert "material_added" not in message
    assert "×1" not in message
    assert "注释" not in message


def test_submission_message_caps_long_change_lists() -> None:
    after = _state([_card(f"c{index}", f"内容{index}") for index in range(15)])
    expressions = submission.diff_states(_state([]), after)
    message = _message(after, expressions)
    assert "另有 3 项改动" in message
    assert message.count("\n- ") == submission.MAX_CHANGE_LINES + 1


def test_submission_message_keeps_submission_note_separate() -> None:
    """提交备注挂在**整次提交**上：标签写「提交备注」，不是卡片上的备注。

    术语口径（QIO 产品术语规范）：``delivery.note`` 是「提交备注」；文字卡的正文
    由「本次改动」里的「新增文字卡：…」表达。两者是不同的对象，模型不能混读。
    """
    after = _state([_card("c1", "想吃饭了")])
    expressions = submission.diff_states(_state([]), after)
    message = _message(after, expressions, note="这是用户写的备注")
    assert "提交备注：这是用户写的备注" in message
    # 旧文案不再出现在模型可见文本里（落库原值与旧记录解析不受影响）。
    assert "用户备注：" not in message
    # 对象区分：文字卡正文与提交备注各在各自的行上，互不冒充。
    change_line = [line for line in message.splitlines() if line.startswith("- ")][0]
    note_line = [line for line in message.splitlines() if line.startswith("提交备注：")][0]
    assert change_line == "- 新增文字卡：想吃饭了"
    assert "这是用户写的备注" not in change_line
    assert "想吃饭了" not in note_line


def test_interactive_policy_explains_version_and_card_wording() -> None:
    policy = prompts.PROMPTS["INTERACTIVE_POLICY"]
    assert "保存次数" in policy
    assert "第 2 版" in policy
    assert "不是卡片上的备注" in policy

