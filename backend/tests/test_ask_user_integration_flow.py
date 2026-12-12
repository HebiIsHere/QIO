# -*- coding: utf-8 -*-
"""D · 统一提问跨层集成验收：HTTP 答复接口 + service + 临时 SQLite。

契约：docs/ask-user-contract-20261212.md（§3 数据模型、§4 共享契约、§5 HTTP 接口、
§10 验收 1/2/4）。本文件只写测试，不碰生产代码；只按契约冻结的字段名、状态值与
错误码断言，不依赖 A/B 的内部实现细节。

覆盖：
1. 单题填空 / 单题选择 / 多题混排：整组按题保存、只接续一次；空答案 / 缺题 /
   非法选项 / 重复题返回可纠正错误且零写入。
2. 稍后回答 / × / Esc 在服务端无写入（waiting 保持），「不回答」后恢复。
3. 幂等：同 requestId 重放返回首次结果、不再校验、不再续作；不同 requestId
   在 answered/declined 后按真实状态拒绝。
4. 续作失败保留答案、可重试，且续作只放行一次。
5. 进程重启：waiting 组归属接管；starting 续作改为 failed/interrupted，可重试。
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from fastapi.testclient import TestClient

from agent.api.server import create_app
from agent.config import Settings
from agent.questions import service
from agent.questions.models import (
    CONTINUATION_FAILED,
    CONTINUATION_STARTED,
    GROUP_ANSWERED,
    GROUP_DECLINED,
    GROUP_WAITING,
    QuestionGroup,
)

ORIGIN = "帮我规划一个周末的两日行程"

STARTED_FACT: dict[str, Any] = {
    "ok": True,
    "state": "started",
    "turnId": "turn_continuation_1",
    "code": "",
    "reason": "",
    "retryable": False,
}
FAILED_FACT: dict[str, Any] = {
    "ok": False,
    "state": "failed",
    "turnId": "",
    "code": "continuation_failed",
    "reason": "测试注入：续作启动失败",
    "retryable": True,
}

#: 契约 §5 冻结的组公开形状（服务端内部字段不得出现）。
PUBLIC_KEYS = {
    "questionGroupId",
    "turnId",
    "topicId",
    "mode",
    "delivery",
    "boardId",
    "submissionId",
    "intro",
    "questions",
    "answers",
    "state",
    "continuation",
    "canRetryContinuation",
    "createdAt",
    "updatedAt",
    "answeredAt",
    "declinedAt",
}


def _rid() -> str:
    return "req_" + uuid.uuid4().hex[:12]


class _AwaitableDict(dict):
    """兼容两种宿主调用方式：同步取返回 dict，或 await 返回（契约未规定 async）。"""

    def __await__(self):  # noqa: ANN001 - 只用于测试替身
        async def _done() -> dict[str, Any]:
            return dict(self)

        return _done().__await__()


class ContinuationSpy:
    """替身：记录每次真正启动续作的 QuestionGroup，按脚本返回冻结形状。"""

    def __init__(self, results: list[dict[str, Any]] | None = None) -> None:
        self.results = list(results or [STARTED_FACT])
        self.groups: list[QuestionGroup] = []

    def __call__(self, group: QuestionGroup) -> _AwaitableDict:
        self.groups.append(group)
        index = min(len(self.groups) - 1, len(self.results) - 1)
        return _AwaitableDict(self.results[index])


@pytest.fixture()
def client(db_conn, settings: Settings):
    from agent.credentials.store import MemoryKeyring

    app = create_app(settings, db_conn)
    app.state.ctx.credentials._kr = MemoryKeyring()
    with TestClient(app) as c:
        yield c


def _ctx(client: TestClient):  # noqa: ANN001, ANN201 - 测试辅助
    return client.app.state.ctx


def _install_continuation(client: TestClient, results: list[dict[str, Any]] | None = None) -> ContinuationSpy:
    spy = ContinuationSpy(results)
    _ctx(client).start_question_continuation = spy
    return spy


def _make_group(
    client: TestClient,
    questions: list[dict[str, Any]],
    *,
    mode: str = "normal",
    delivery: str = "chat",
    board_id: str = "",
    submission_id: str = "",
    instance_id: str | None = None,
) -> dict[str, Any]:
    ctx = _ctx(client)
    return service.create_group(
        ctx.conn,
        instance_id=instance_id or ctx.instance_id,
        turn_id="turn_" + uuid.uuid4().hex[:10],
        topic_id="topic_ask_user_d",
        mode=mode,
        delivery=delivery,
        board_id=board_id,
        submission_id=submission_id,
        origin_message=ORIGIN,
        intro="选好之后我继续写",
        questions=questions,
    )


def _text_questions(count: int = 1) -> list[dict[str, Any]]:
    return [{"kind": "text", "prompt": f"第 {index + 1} 个问题？"} for index in range(count)]


def _choice_question() -> dict[str, Any]:
    return {
        "kind": "choice",
        "prompt": "想去哪里？",
        "options": [{"label": "山里"}, {"label": "海边"}, {"label": "城市"}],
    }


def _pending(client: TestClient) -> dict[str, Any]:
    response = client.get("/api/questions/pending")
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload.get("ok") is True
    assert "pending" in payload
    assert "retryable" in payload
    assert isinstance(payload.get("revision"), int)
    return payload


def _assert_public(group: dict[str, Any]) -> None:
    assert PUBLIC_KEYS <= set(group), PUBLIC_KEYS - set(group)
    assert "originMessage" not in group
    assert "instanceId" not in group


def _answer(client: TestClient, group_id: str, answers: list[dict[str, Any]], *, request_id: str | None = None):
    return client.post(
        f"/api/questions/{group_id}/answers",
        json={"requestId": request_id or _rid(), "answers": answers},
    )


def _questions_by_id(group: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {item["questionId"]: item for item in group["questions"]}


def _error_codes(response) -> set[str]:  # noqa: ANN001
    detail = response.json().get("detail") or {}
    errors = detail.get("errors") if isinstance(detail, dict) else None
    return {str(item.get("code")) for item in (errors or []) if isinstance(item, dict)}


def _error_questions(response) -> set[str]:  # noqa: ANN001
    detail = response.json().get("detail") or {}
    errors = detail.get("errors") if isinstance(detail, dict) else None
    return {str(item.get("questionId")) for item in (errors or []) if isinstance(item, dict)}


# ---------------------------------------------------------------------------
# 1. 单题填空 / 单题选择 / 多题混排
# ---------------------------------------------------------------------------


def test_pending_then_single_text_answer_saves_and_continues_once(client: TestClient) -> None:
    spy = _install_continuation(client)
    created = _make_group(client, _text_questions(1))
    _assert_public(created)
    group_id = created["questionGroupId"]
    question_id = created["questions"][0]["questionId"]

    pending = _pending(client)
    assert pending["pending"]["questionGroupId"] == group_id
    assert pending["pending"]["state"] == GROUP_WAITING
    assert pending["retryable"] is None

    response = _answer(client, group_id, [{"questionId": question_id, "text": "  周六去爬山，周日休息  "}])
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["ok"] is True
    assert payload["questionGroupId"] == group_id
    assert payload["state"] == GROUP_ANSWERED
    assert payload["replayed"] is False
    assert payload["continuation"]["state"] == CONTINUATION_STARTED
    assert payload["continuation"]["turnId"] == "turn_continuation_1"
    _assert_public(payload["group"])
    assert payload["group"]["state"] == GROUP_ANSWERED
    assert payload["group"]["answers"] == [{"questionId": question_id, "text": "周六去爬山，周日休息"}]
    assert payload["group"]["canRetryContinuation"] is False

    # 只接续一次，且回调拿到的是已经保存答案的 QuestionGroup。
    assert len(spy.groups) == 1
    handoff = spy.groups[0]
    assert isinstance(handoff, QuestionGroup)
    assert handoff.group_id == group_id
    assert handoff.state == GROUP_ANSWERED
    assert [item.text for item in handoff.answers] == ["周六去爬山，周日休息"]

    # 已答复：不再阻塞，且没有可重试续作。
    after = _pending(client)
    assert after["pending"] is None
    assert after["retryable"] is None


def test_single_choice_answer_saves_option_id_and_rejects_invalid_options(client: TestClient) -> None:
    spy = _install_continuation(client)
    created = _make_group(client, [_choice_question()])
    group_id = created["questionGroupId"]
    question = created["questions"][0]
    assert question["kind"] == "choice"
    assert [option["label"] for option in question["options"]] == ["山里", "海边", "城市"]
    option_id = question["options"][1]["optionId"]

    # 空选择 / 多个选项 / 不属于该题的选项：400 answer_invalid，逐题错误，零写入。
    for bad_answers, expected_code in (
        ([{"questionId": question["questionId"], "optionIds": []}], "option_required"),
        (
            [
                {
                    "questionId": question["questionId"],
                    "optionIds": [option_id, question["options"][0]["optionId"]],
                }
            ],
            "option_multiple",
        ),
        ([{"questionId": question["questionId"], "optionIds": ["o404"]}], "option_unknown"),
    ):
        response = _answer(client, group_id, bad_answers)
        assert response.status_code == 400, response.text
        assert response.json()["detail"]["error"] == "answer_invalid"
        assert expected_code in _error_codes(response), response.text
        assert spy.groups == []
        assert _pending(client)["pending"]["questionGroupId"] == group_id
        assert _pending(client)["pending"]["state"] == GROUP_WAITING

    response = _answer(
        client,
        group_id,
        [{"questionId": question["questionId"], "optionIds": [option_id]}],
    )
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["group"]["answers"] == [
        {"questionId": question["questionId"], "optionIds": [option_id]}
    ]
    assert len(spy.groups) == 1
    handoff = spy.groups[0]
    assert handoff.answers[0].option_ids == [option_id]


def test_mixed_group_requires_every_question_and_saves_in_original_order(client: TestClient) -> None:
    spy = _install_continuation(client)
    questions = [
        {"kind": "text", "prompt": "同行几人？"},
        _choice_question(),
        {"kind": "text", "prompt": "预算多少？"},
        {
            "kind": "choice",
            "prompt": "怎么去？",
            "options": [{"label": "开车"}, {"label": "坐车"}],
        },
        {"kind": "text", "prompt": "还有什么要补充的？"},
    ]
    created = _make_group(client, questions)
    _assert_public(created)
    group_id = created["questionGroupId"]
    by_id = _questions_by_id(created)
    ids = [item["questionId"] for item in created["questions"]]
    assert len(ids) == 5
    assert [by_id[qid]["kind"] for qid in ids] == ["text", "choice", "text", "choice", "text"]

    valid = [
        {"questionId": ids[0], "text": "两个人"},
        {"questionId": ids[1], "optionIds": [by_id[ids[1]]["options"][0]["optionId"]]},
        {"questionId": ids[2], "text": "三千以内"},
        {"questionId": ids[3], "optionIds": [by_id[ids[3]]["options"][1]["optionId"]]},
        {"questionId": ids[4], "text": "把车次也列出来"},
    ]

    # 缺一题：answer_missing 指向缺的那道题，零写入。
    missing = [item for item in valid if item["questionId"] != ids[2]]
    response = _answer(client, group_id, missing)
    assert response.status_code == 400, response.text
    assert response.json()["detail"]["error"] == "answer_invalid"
    assert _error_questions(response) == {ids[2]}
    assert "answer_missing" in _error_codes(response)
    assert spy.groups == []

    # 重复题：answer_duplicate。
    duplicated = valid + [{"questionId": ids[0], "text": "三个人"}]
    response = _answer(client, group_id, duplicated)
    assert response.status_code == 400, response.text
    assert "answer_duplicate" in _error_codes(response)
    assert _error_questions(response) == {ids[0]}
    assert spy.groups == []

    # 答案对应不到原题：question_unknown。
    response = _answer(client, group_id, valid + [{"questionId": "q404", "text": "多出来的"}])
    assert response.status_code == 400, response.text
    assert "question_unknown" in _error_codes(response)
    assert spy.groups == []

    # 填空只给空白：answer_empty。
    blank = [dict(item) for item in valid]
    blank[0] = {"questionId": ids[0], "text": "   "}
    response = _answer(client, group_id, blank)
    assert response.status_code == 400, response.text
    assert "answer_empty" in _error_codes(response)
    assert _error_questions(response) == {ids[0]}
    assert spy.groups == []

    # answers 不是数组：仍然是可纠正的 400，不是 500。
    response = client.post(
        f"/api/questions/{group_id}/answers",
        json={"requestId": _rid(), "answers": "not-a-list"},
    )
    assert response.status_code == 400, response.text
    assert response.json()["detail"]["error"] == "answer_invalid"
    assert "answers_required" in _error_codes(response)
    assert spy.groups == []

    # 打乱顺序给整组答案：仍按原题顺序保存，接续恰好一次。
    response = _answer(client, group_id, list(reversed(valid)))
    assert response.status_code == 200, response.text
    payload = response.json()
    saved = payload["group"]["answers"]
    assert [item["questionId"] for item in saved] == ids
    assert saved[0]["text"] == "两个人"
    assert saved[2]["text"] == "三千以内"
    assert saved[4]["text"] == "把车次也列出来"
    assert len(spy.groups) == 1
    assert [item.question_id for item in spy.groups[0].answers] == ids



# ---------------------------------------------------------------------------
# 2. 稍后回答 / × / Esc 不动服务端；「不回答」恢复
# ---------------------------------------------------------------------------


def test_deferred_ui_actions_write_nothing_but_decline_ends_the_group(client: TestClient) -> None:
    spy = _install_continuation(client)
    created = _make_group(client, _text_questions(2))
    group_id = created["questionGroupId"]

    # 「稍后回答」/ × / Esc 都是前端收起：服务端必须仍是 waiting，且不接续。
    for _ in range(3):
        pending = _pending(client)
        assert pending["pending"]["questionGroupId"] == group_id
        assert pending["pending"]["state"] == GROUP_WAITING
        assert pending["pending"]["answers"] == []
        assert pending["retryable"] is None
    assert spy.groups == []

    response = client.post(f"/api/questions/{group_id}/decline", json={"requestId": _rid()})
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["ok"] is True
    assert payload["state"] == GROUP_DECLINED
    assert payload["replayed"] is False
    _assert_public(payload["group"])
    assert payload["group"]["state"] == GROUP_DECLINED

    after = _pending(client)
    assert after["pending"] is None
    assert after["retryable"] is None
    assert spy.groups == []

    # 迟到的答案：409 question_declined，不改状态、不续作。
    qid = created["questions"][0]["questionId"]
    response = _answer(client, group_id, [{"questionId": qid, "text": "迟到"}])
    assert response.status_code == 409, response.text
    detail = response.json()["detail"]
    assert detail["error"] == "question_declined"
    assert service.get_group(_ctx(client).conn, group_id).state == GROUP_DECLINED
    assert spy.groups == []

    # 同 requestId 重放：200 + replayed=true。
    request_id = _rid()
    first = client.post(f"/api/questions/{group_id}/decline", json={"requestId": request_id})
    assert first.status_code == 200
    replay = client.post(f"/api/questions/{group_id}/decline", json={"requestId": request_id})
    assert replay.status_code == 200, replay.text
    assert replay.json()["replayed"] is True
    assert replay.json()["state"] == GROUP_DECLINED


# ---------------------------------------------------------------------------
# 3. 幂等与冲突
# ---------------------------------------------------------------------------


def test_same_request_id_replays_without_revalidation_or_second_continuation(client: TestClient) -> None:
    spy = _install_continuation(client)
    created = _make_group(client, _text_questions(1))
    group_id = created["questionGroupId"]
    qid = created["questions"][0]["questionId"]
    request_id = _rid()

    first = _answer(
        client,
        group_id,
        [{"questionId": qid, "text": "第一份答案"}],
        request_id=request_id,
    )
    assert first.status_code == 200, first.text
    assert first.json()["replayed"] is False
    assert len(spy.groups) == 1

    # 同 requestId 但内容变了：返回首次保存的结果，不再校验、不再续作。
    replay = _answer(
        client,
        group_id,
        [{"questionId": qid, "text": "被改写的内容"}],
        request_id=request_id,
    )
    assert replay.status_code == 200, replay.text
    body = replay.json()
    assert body["replayed"] is True
    assert body["group"]["answers"] == [{"questionId": qid, "text": "第一份答案"}]
    assert len(spy.groups) == 1

    # 同 requestId 但答案非法：也不重新校验（重放优先于校验）。
    garbage = _answer(
        client,
        group_id,
        [{"questionId": "q404", "text": ""}],
        request_id=request_id,
    )
    assert garbage.status_code == 200, garbage.text
    assert garbage.json()["replayed"] is True
    assert len(spy.groups) == 1


def test_answered_and_declined_groups_conflict_by_real_state(client: TestClient) -> None:
    _install_continuation(client)
    created = _make_group(client, _text_questions(1))
    group_id = created["questionGroupId"]
    qid = created["questions"][0]["questionId"]
    assert _answer(client, group_id, [{"questionId": qid, "text": "已答"}]).status_code == 200

    # answered + 不同 requestId：409 question_already_answered（带 state / group id）。
    response = _answer(client, group_id, [{"questionId": qid, "text": "再答一次"}])
    assert response.status_code == 409, response.text
    detail = response.json()["detail"]
    assert detail["error"] == "question_already_answered"
    assert detail.get("state") == GROUP_ANSWERED
    assert detail.get("questionGroupId") == group_id

    # answered 之后拒答：同样的冲突，不改状态、不启动任何东西。
    decline = client.post(f"/api/questions/{group_id}/decline", json={"requestId": _rid()})
    assert decline.status_code == 409, decline.text
    assert decline.json()["detail"]["error"] == "question_already_answered"
    assert service.get_group(_ctx(client).conn, group_id).state == GROUP_ANSWERED

    # 未知组：404 question_not_found（答复 / 拒答 / 续作一致）。
    unknown_answer = _answer(client, "qgrp_missing", [{"questionId": "q1", "text": "x"}])
    assert unknown_answer.status_code == 404
    assert unknown_answer.json()["detail"]["error"] == "question_not_found"
    unknown_decline = client.post("/api/questions/qgrp_missing/decline", json={"requestId": _rid()})
    assert unknown_decline.status_code == 404
    assert unknown_decline.json()["detail"]["error"] == "question_not_found"


# ---------------------------------------------------------------------------
# 4. 续作失败 / 重试只放行一次
# ---------------------------------------------------------------------------


def test_failed_continuation_keeps_answers_and_retry_starts_exactly_once(client: TestClient) -> None:
    spy = _install_continuation(client, [FAILED_FACT, STARTED_FACT])
    created = _make_group(client, _text_questions(1))
    group_id = created["questionGroupId"]
    qid = created["questions"][0]["questionId"]

    response = _answer(client, group_id, [{"questionId": qid, "text": "保留我"}])
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["state"] == GROUP_ANSWERED
    assert payload["continuation"]["state"] == CONTINUATION_FAILED
    assert payload["continuation"]["retryable"] is True
    assert payload["group"]["answers"] == [{"questionId": qid, "text": "保留我"}]
    assert payload["group"]["canRetryContinuation"] is True

    # 刷新 / 重连后仍能看到「重试」入口：pending 为空，retryable 指向这组。
    after = _pending(client)
    assert after["pending"] is None
    assert after["retryable"] is not None
    assert after["retryable"]["questionGroupId"] == group_id
    assert after["retryable"]["canRetryContinuation"] is True

    retry_request_id = _rid()
    retry = client.post(
        f"/api/questions/{group_id}/continuation",
        json={"requestId": retry_request_id},
    )
    assert retry.status_code == 200, retry.text
    retried = retry.json()
    assert retried["continuation"]["state"] == CONTINUATION_STARTED
    assert retried["continuation"]["turnId"] == "turn_continuation_1"
    assert len(spy.groups) == 2
    # 重试不重写答案：第二次回调拿到的仍是第一次保存的答案。
    assert [item.text for item in spy.groups[1].answers] == ["保留我"]

    # 同 requestId 重放：返回原结果，不再启动第二次续作。
    replay = client.post(
        f"/api/questions/{group_id}/continuation",
        json={"requestId": retry_request_id},
    )
    assert replay.status_code == 200, replay.text
    assert replay.json()["continuation"]["state"] == CONTINUATION_STARTED
    assert len(spy.groups) == 2

    # 已放行过的续作，新的 requestId 也不得再放行第二轮。
    again = client.post(
        f"/api/questions/{group_id}/continuation",
        json={"requestId": _rid()},
    )
    assert len(spy.groups) == 2, again.text
    assert again.status_code in (200, 409), again.text

    group = service.get_group(_ctx(client).conn, group_id)
    assert group.state == GROUP_ANSWERED
    assert group.continuation_turn_id == "turn_continuation_1"
    assert [item.text for item in group.answers] == ["保留我"]


# ---------------------------------------------------------------------------
# 5. 进程重启恢复
# ---------------------------------------------------------------------------


def test_restart_reclaims_waiting_group_from_another_instance(client: TestClient) -> None:
    old_instance = "qio_previous_process"
    created = _make_group(client, _text_questions(1), instance_id=old_instance)
    group_id = created["questionGroupId"]
    ctx = _ctx(client)

    # 新进程启动前：当前实例看不到它（它属于旧实例）。
    assert service.active_gate(ctx.conn, instance_id=ctx.instance_id) is None

    recovered = service.recover(ctx.conn, instance_id=ctx.instance_id)
    assert isinstance(recovered, dict)
    assert service.active_gate(ctx.conn, instance_id=ctx.instance_id) is not None

    pending = _pending(client)
    assert pending["pending"]["questionGroupId"] == group_id
    assert pending["pending"]["state"] == GROUP_WAITING

    # 门禁与答复都按接管后的归属继续有效。
    qid = created["questions"][0]["questionId"]
    _install_continuation(client)
    response = _answer(client, group_id, [{"questionId": qid, "text": "重启后回答"}])
    assert response.status_code == 200, response.text
    assert _pending(client)["pending"] is None


def test_restart_marks_interrupted_starting_continuation_failed_and_retryable(client: TestClient) -> None:
    spy = _install_continuation(client, [FAILED_FACT, STARTED_FACT])
    created = _make_group(client, _text_questions(1))
    group_id = created["questionGroupId"]
    qid = created["questions"][0]["questionId"]
    conn = _ctx(client).conn

    # 先正常答一次（拿到 A 自己写的 answers 行），再把续作状态改回 starting：
    # 等价于「CAS 成功占用 starting 之后、事实落盘之前进程退出」。
    assert _answer(client, group_id, [{"questionId": qid, "text": "重启前保存的答案"}]).status_code == 200
    conn.execute(
        "UPDATE question_groups SET continuation_state = 'starting', continuation_error = '',"
        " continuation_turn_id = '', continuation_claimed_at = '2026-12-12T00:00:00+00:00'"
        " WHERE id = ?",
        (group_id,),
    )
    conn.commit()

    recovered = service.recover(conn, instance_id=_ctx(client).instance_id)
    assert isinstance(recovered, dict)
    group = service.get_group(conn, group_id)
    assert group is not None
    assert group.continuation_state == CONTINUATION_FAILED
    assert group.continuation_error == "interrupted"
    assert group.state == GROUP_ANSWERED
    assert [item.text for item in group.answers] == ["重启前保存的答案"]

    pending = _pending(client)
    assert pending["pending"] is None
    assert pending["retryable"] is not None
    assert pending["retryable"]["questionGroupId"] == group_id

    retry = client.post(f"/api/questions/{group_id}/continuation", json={"requestId": _rid()})
    assert retry.status_code == 200, retry.text
    assert retry.json()["continuation"]["state"] == CONTINUATION_STARTED
    assert len(spy.groups) == 2
    assert [item.text for item in spy.groups[-1].answers] == ["重启前保存的答案"]


def test_retryable_answered_group_survives_a_new_instance(client: TestClient) -> None:
    """进程重启后刷新、重连仍要给「重试」入口（契约 §5：retryable 刷新后仍可见）。"""

    _install_continuation(client, [FAILED_FACT])
    created = _make_group(client, _text_questions(1))
    group_id = created["questionGroupId"]
    qid = created["questions"][0]["questionId"]
    assert _answer(client, group_id, [{"questionId": qid, "text": "答案保留"}]).status_code == 200

    conn = _ctx(client).conn
    restarted_instance = "qio_restarted_process"
    service.recover(conn, instance_id=restarted_instance)
    pending = service.pending_group(conn, instance_id=restarted_instance)
    assert pending is not None
    assert pending["group"]["questionGroupId"] == group_id
    assert pending["retryable"] is True

def test_app_context_exposes_frozen_continuation_callback(client: TestClient) -> None:
    """契约 §4：宿主必须提供 start_question_continuation(group) -> dict。

    A 的答复路由只通过 getattr(ctx, "start_question_continuation") 调用；方法缺失时
    答案能保存却永远不会接续，属于跨角色接缝缺陷，必须在集成验收里暴露。
    """

    starter = getattr(_ctx(client), "start_question_continuation", None)
    assert callable(starter), "AppContext 缺少冻结的 start_question_continuation 回调"
