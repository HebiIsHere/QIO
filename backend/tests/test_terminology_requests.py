# -*- coding: utf-8 -*-
"""术语接入 · 真实请求证据：普通对话与互动提交轮的系统提示词。

契约：C:\\Users\\zxy\\Downloads\\QIO-Terminology.md §七 / QIO-Model-Terminology.md。
用 fake provider（tests/test_release_step2_d.py::_RecordingAdapter）捕获两条真实入口
**实际发给模型的 system 消息**，把「术语接在哪里」从提示词源码推断变成请求事实：

* 两条请求都含 QIO_CORE 通用规则（同一个 QIO，不是两套模型）；
* 普通对话 /api/turns 不含互动政策（INTERACTIVE_POLICY）的任何一行，
  也不含「消息区把手」这个互动对话面板专属定义；
* 互动板面提交轮含互动政策，政策正文只出现一次；「消息区把手」至多一次；
* 两者都含「对话模式 / 互动模式 / 消息区」通用定义，且「消息区把手」只在互动侧
  出现一次（术语存在性由 A 在 prompts.py 接入；本 worktree 基线 c7ff865a 还没有，
  该用例在通用术语进入 QIO_CORE 前 skip，集成后自动生效，届时必须去掉 skip 通过）。

不联网、不用真实 Key；本文件只使用 fake provider 与真实 SQLite。

运行：cd backend; ./.venv/Scripts/python.exe -m pytest tests/test_terminology_requests.py -q
"""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

from agent import prompts

from test_release_step2_d import _RecordingAdapter, _make_app, _wait_turn_end
from test_release_step5_submission_message import _seed_board

# 固定规则段的首行 = 该段真的进了本轮 system（不是「源码里有」）。
CORE_HEAD = prompts.PROMPTS["QIO_CORE"].splitlines()[0].strip()
POLICY_HEAD = prompts.PROMPTS["INTERACTIVE_POLICY"].splitlines()[0].strip()

# 术语规范里「每轮通用」的三个概念 + 互动对话面板专属的把手定义。
GENERAL_TERMS = ("对话模式", "互动模式", "消息区")
HANDLE_TERM = "消息区把手"

# A 的 prompts.py 集成是否已进入本 worktree（基线 c7ff865a 还没有）。
TERMS_IN_CORE = all(term in prompts.PROMPTS["QIO_CORE"] for term in GENERAL_TERMS)


def _fake_app(db_conn, settings):
    app = _make_app(db_conn, settings)
    app.state.ctx.build_adapter = AsyncMock(return_value=_RecordingAdapter())
    return app


def _request_systems(adapter: _RecordingAdapter) -> list[str]:
    """所有真正带 QIO_CORE 的模型请求的 system 正文（按发生顺序）。

    互动提交轮可能先有一次「理解」调用（另一份 system），那不是主对话请求；
    只挑含 QIO_CORE 首行的那几条，避免把两种调用混在一起数次数。
    """
    systems: list[str] = []
    for messages in adapter.calls:
        for message in messages:
            if getattr(message, "role", "") != "system":
                continue
            body = str(getattr(message, "content", "") or "")
            if CORE_HEAD in body:
                systems.append(body)
                break
    return systems


def _normal_chat_system(db_conn, settings) -> str:
    app = _fake_app(db_conn, settings)
    adapter = app.state.ctx.build_adapter.return_value
    with TestClient(app) as client:
        started = client.post("/api/turns", json={"message": "这是一条普通对话消息"})
        assert started.status_code == 200, started.text[:400]
        turn_id = str(started.json()["turn_id"])
        _wait_turn_end(app, turn_id)
    systems = _request_systems(adapter)
    assert systems, "普通对话必须真的发起过带 QIO_CORE 的模型请求"
    return systems[0]


SUBMISSION_NOTE = "提交备注：先看文字卡正文"


def _interactive_submission_messages(
    db_conn, settings, *, note: str = SUBMISSION_NOTE
) -> tuple[str, list[str]]:
    app = _fake_app(db_conn, settings)
    adapter = app.state.ctx.build_adapter.return_value
    with TestClient(app) as client:
        _seed_board(client)
        response = client.post(
            "/api/interactive/boards/board_r5_sub/submissions",
            json={"note": note},
        )
        assert response.status_code == 200, response.text[:400]
        body = response.json()
        assert body["status"] == "succeeded", body
        turn_id = str(body.get("turnId") or "")
        assert turn_id, "互动提交轮必须有真实 turn"
        _wait_turn_end(app, turn_id)
    systems = _request_systems(adapter)
    assert systems, "互动提交轮必须真的发起过带 QIO_CORE 的模型请求"
    return systems[0], _request_user_texts(adapter)


def _request_user_texts(adapter: _RecordingAdapter) -> list[str]:
    """所有真正带 QIO_CORE 的模型请求里的 user 正文。"""
    texts: list[str] = []
    for messages in adapter.calls:
        if not any(
            getattr(m, "role", "") == "system"
            and CORE_HEAD in str(getattr(m, "content", "") or "")
            for m in messages
        ):
            continue
        for message in messages:
            if getattr(message, "role", "") == "user":
                texts.append(str(getattr(message, "content", "") or ""))
                break
    return texts


def _evidence(label: str, system: str) -> str:
    """一条可复制的证据行（不含任何密钥；只报片段与计数）。"""
    return (
        f"[terminology-evidence] {label}:"
        f" system_chars={len(system)}"
        f" core={'yes' if CORE_HEAD in system else 'no'}"
        f" interactive_policy={system.count(POLICY_HEAD)}"
        f" handle_term={system.count(HANDLE_TERM)}"
        f" general_terms={ {term: system.count(term) for term in GENERAL_TERMS} }"
        f" head={system.splitlines()[0][:24]!r}"
    )


def test_normal_chat_system_has_core_and_no_interactive_definitions(db_conn, settings):
    """普通对话：同一个 QIO 的通用规则，但没有互动模式专属定义。"""
    system = _normal_chat_system(db_conn, settings)
    print(_evidence("normal", system))

    assert CORE_HEAD in system, "普通对话的 system 必须含 QIO_CORE（唯一通用规则入口）"
    assert POLICY_HEAD not in system, "普通对话不得注入 INTERACTIVE_POLICY"
    # 互动政策里的板面身份口径同样不能漏进普通对话。
    assert "板面身份、提交身份、意图身份" not in system
    # 消息区把手是互动对话面板顶边控件；普通对话没有这个面板，不得定义它。
    assert HANDLE_TERM not in system
    # 结构上唯一一份：通用规则 + 固定政策，模式规则位为空。
    assert system.count(CORE_HEAD) == 1


def test_interactive_submission_system_has_core_and_policy_once(db_conn, settings):
    """互动提交轮：通用规则之后注入一次互动政策，不重复堆叠。"""
    system, user_texts = _interactive_submission_messages(db_conn, settings)
    print(_evidence("interactive", system))

    assert CORE_HEAD in system, "互动提交轮同样是同一个 QIO：必须有 QIO_CORE"
    assert system.count(CORE_HEAD) == 1
    assert system.count(POLICY_HEAD) == 1, "互动政策只能出现一次（同段重复=两份口径）"
    assert system.index(CORE_HEAD) < system.index(POLICY_HEAD), "QIO_CORE 在模式规则之前"
    # 术语重复定义只允许一处：重复出现说明两段政策各定义了一遍。
    assert system.count(HANDLE_TERM) <= 1, "「消息区把手」不得重复定义"
    # 首包材料带对象标签：文字卡正文不是「备注」，模型能据此直接使用。
    assert "文字卡正文" in system, "互动提交轮的材料条目应标出文字卡正文"
    # 提交备注随程序消息到达模型，标签明确挂在整次提交上。
    assert any("提交备注：" in text for text in user_texts), (
        "互动提交轮的模型 user 消息应带「提交备注：」标签"
    )
    assert any("新增文字卡：" in text for text in user_texts), (
        "互动提交轮的模型 user 消息应把文字卡正文说成新增文字卡"
    )
    # 正式提交中的提问入口统一指向 ask_user（系统规则与提交消息各一处）。
    assert "使用 ask_user" in system
    assert any("ask_user" in text for text in user_texts), (
        "互动提交轮的模型 user 消息应明确提问经由 ask_user 发出"
    )


@pytest.mark.skipif(
    not TERMS_IN_CORE,
    reason=(
        "等待 A 在 prompts.py 集成 QIO_CORE 术语（对话模式 / 互动模式 / 消息区）；"
        "本 worktree 基线 c7ff865a 还没有这些词。集成后本用例自动生效。"
    ),
)
def test_general_terminology_reaches_both_modes_handle_term_is_interactive_only(
    db_conn, settings
):
    """术语验收：通用定义两模式都有，把手定义只在互动侧且只一次。"""
    normal = _normal_chat_system(db_conn, settings)
    interactive, _user_texts = _interactive_submission_messages(db_conn, settings)
    print(_evidence("normal", normal))
    print(_evidence("interactive", interactive))

    for term in GENERAL_TERMS:
        assert term in normal, f"普通对话缺通用术语定义：{term}"
        assert term in interactive, f"互动提交轮缺通用术语定义：{term}"

    # 普通对话：没有互动对话面板，不得出现把手定义。
    assert normal.count(HANDLE_TERM) == 0, "普通对话不得定义「消息区把手」"
    # 互动提交轮：把手定义恰好一处（用户说「展开对话」时指的就是它）。
    assert interactive.count(HANDLE_TERM) == 1, "互动提交轮「消息区把手」必须恰好一次"
    assert interactive.count(POLICY_HEAD) == 1
    assert POLICY_HEAD not in normal


def test_formal_submission_points_missing_info_to_ask_user(db_conn, settings):
    """信息不足的正式提交：系统规则与提交消息都指向 ask_user，不再让人格模型自行追问。"""
    system, user_texts = _interactive_submission_messages(
        db_conn,
        settings,
        note="提交备注：缺少材料范围，需要确认",
    )
    assert "使用 ask_user" in system
    assert "信息不足时在对话中自然询问" not in system
    assert "只有缺失内容会改变目标、材料范围或成果时才问" in system
    assert "提问成功时只呈现弹窗" in system
    assert "board_propose_intents 成功时只出意图卡" in system
    assert any("ask_user" in text for text in user_texts), (
        "正式提交消息必须把缺失关键信息的提问指向 ask_user"
    )
    assert any("一次收集必要问题" in text for text in user_texts)
