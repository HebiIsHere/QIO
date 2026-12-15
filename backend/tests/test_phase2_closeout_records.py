# -*- coding: utf-8 -*-
"""R1（第二阶段收尾 P1）定向回归：历史页缺失后续执行记录。

根因（已由独立验收确认）：旧完整性判断只从**本页条目**算 max_attempt，并与本页
记录条数比较；当同一任务的 D1（失败）/ D2（取消）/ D3（成功）三条真实执行消息都在
库里、而 board_submission_turns 缺一条关联时，从较早的 D1 页面进入只会暴露
attempt=1，于是误判「完整」而跳过补读。

本文件与 test_phase2_execution_records.py 里的 6 项参数化复现互补，钉住：

1. 缺一条绑定（中间 / 末尾）时，多授权版本记录仍各自完整且**不混合**；
2. 无关任务绝不进入本页执行历史（读取范围不随话题历史增长）；
3. 只有认领、没有真实执行消息时如实呈现已有尝试（不编造）；
4. 无效 JSON / 旧格式 record_key / 无 topic_id 的既有兼容行为不破坏；
5. 与优化前实现（B 等价的按话题读取）逐条一致。
"""

from __future__ import annotations

import json

import pytest

from agent.interactive import records

from test_phase2_execution_records import (
    _Counter,
    _CountingConnection,
    _build_scenario,
    _decorate_once_strict,
    _stamp,
)


def _page_of(scenario, *names: str) -> list[dict]:
    wanted = {scenario["message_ids"][name] for name in names}
    return [
        message for message in scenario["all_messages"] if message["id"] in wanted
    ]


def _views(out) -> dict[str, dict]:
    return {message["id"]: message["intent_execution"] for message in out}


# ---------------------------------------------------------------------------
# 多授权版本：绑定不全时也不得跨版本混合
# ---------------------------------------------------------------------------


def test_missing_middle_binding_keeps_versions_separate(db_conn, settings, tmp_path):
    """删掉 E2（v1 第二次尝试）的提交绑定：v1 记录仍有 2 次、v2 记录仍只有 1 次。"""
    scenario = _build_scenario(db_conn, tmp_path, 80)
    db_conn.execute(
        "DELETE FROM board_submission_turns WHERE submission_id = ? AND turn_id = ?",
        (scenario["submissions"]["E"], scenario["turns"]["E2"]),
    )
    db_conn.commit()

    page = _page_of(scenario, "E1", "E3")
    out = records.decorate_messages(db_conn, page, topic_id=scenario["topic"])
    by_id = _views(out)
    old = by_id[scenario["message_ids"]["E1"]]
    new = by_id[scenario["message_ids"]["E3"]]

    assert old["record_key"] == scenario["keys"]["E1"]
    assert new["record_key"] == scenario["keys"]["E2"]
    assert old["record_key"] != new["record_key"]
    # v1 的两次尝试都补回来，且只含 v1 自己的轮次。
    assert [item["turn_id"] for item in old["attempts"]] == [
        scenario["turns"]["E1"],
        scenario["turns"]["E2"],
    ]
    assert old["authorization_versions"] == {scenario["intents"]["E"]: 1}
    # v2 记录只有它自己的一次尝试，绝不与 v1 合并；标题仍是重新确认时的快照。
    assert [item["turn_id"] for item in new["attempts"]] == [
        scenario["turns"]["E3"]
    ]
    assert new["authorization_versions"] == {scenario["intents"]["E"]: 2}
    assert new["title"] == "E 确认时标题"

    legacy_out, _counter = _decorate_once_strict(db_conn, page, scenario, "legacy")
    assert out == legacy_out


def test_missing_tail_binding_keeps_versions_separate(db_conn, settings, tmp_path):
    """删掉 E3（v2）的提交绑定：v2 页面仍显示它自己的尝试，v1 历史不被误并。"""
    scenario = _build_scenario(db_conn, tmp_path, 80)
    db_conn.execute(
        "DELETE FROM board_submission_turns WHERE submission_id = ? AND turn_id = ?",
        (scenario["submissions"]["E"], scenario["turns"]["E3"]),
    )
    db_conn.commit()

    page = _page_of(scenario, "E1", "E3")
    out = records.decorate_messages(db_conn, page, topic_id=scenario["topic"])
    by_id = _views(out)
    old = by_id[scenario["message_ids"]["E1"]]
    new = by_id[scenario["message_ids"]["E3"]]
    assert [item["turn_id"] for item in old["attempts"]] == [
        scenario["turns"]["E1"],
        scenario["turns"]["E2"],
    ]
    assert [item["turn_id"] for item in new["attempts"]] == [
        scenario["turns"]["E3"]
    ]
    assert new["authorization_versions"] == {scenario["intents"]["E"]: 2}

    legacy_out, _counter = _decorate_once_strict(db_conn, page, scenario, "legacy")
    assert out == legacy_out


# ---------------------------------------------------------------------------
# 无关任务不进入本页执行历史
# ---------------------------------------------------------------------------


def test_unrelated_history_never_enters_page_record(db_conn, settings, tmp_path):
    scenario = _build_scenario(db_conn, tmp_path, 300)
    db_conn.execute(
        "DELETE FROM board_submission_turns WHERE submission_id = ? AND turn_id = ?",
        (scenario["submissions"]["D"], scenario["turns"]["D2"]),
    )
    db_conn.commit()

    page = _page_of(scenario, "D1")
    counter = _Counter()
    out = records.decorate_messages(
        _CountingConnection(db_conn, counter), page, topic_id=scenario["topic"]
    )
    view = out[0]["intent_execution"]
    assert [item["turn_id"] for item in view["attempts"]] == [
        scenario["turns"]["D1"],
        scenario["turns"]["D2"],
        scenario["turns"]["D3"],
    ]
    # 话题里还有 300 条无关执行消息，但一条都没读进来（行数有常数上界）。
    assert not any(
        str(item["turn_id"]).startswith("turn_hist_") for item in view["attempts"]
    )
    assert counter.rows <= 25, counter.rows
    assert counter.kinds("messages") <= 6, counter.kinds("messages")


# ---------------------------------------------------------------------------
# 只有认领、没有真实执行消息：不编造尝试
# ---------------------------------------------------------------------------


def test_claim_without_execution_message_does_not_fabricate_attempt(
    db_conn, settings, tmp_path
):
    """认领指向的轮次没有执行消息（例如写消息前就结束）：只呈现真实存在的尝试。"""
    scenario = _build_scenario(db_conn, tmp_path, 60)
    # D3 的「提交—轮次」绑定与执行消息都不存在，只剩 board_intent_turns 的认领轮次。
    db_conn.execute(
        "DELETE FROM board_submission_turns WHERE submission_id = ? AND turn_id = ?",
        (scenario["submissions"]["D"], scenario["turns"]["D3"]),
    )
    db_conn.execute(
        "DELETE FROM messages WHERE id = ?", (scenario["message_ids"]["D3"],)
    )
    db_conn.commit()

    page = [dict(message) for message in _page_of(scenario, "D2")]
    out = records.decorate_messages(db_conn, page, topic_id=scenario["topic"])
    view = out[0]["intent_execution"]
    assert [item["turn_id"] for item in view["attempts"]] == [
        scenario["turns"]["D1"],
        scenario["turns"]["D2"],
    ]
    assert [item["attempt"] for item in view["attempts"]] == [1, 2]
    assert scenario["turns"]["D3"] not in [
        item["turn_id"] for item in view["attempts"]
    ]

    legacy_out, _counter = _decorate_once_strict(db_conn, page, scenario, "legacy")
    assert out == legacy_out


# ---------------------------------------------------------------------------
# 已取到的尝试编号连续 [1,2]，仍可能有第三次执行：认领 / 重试台账证据
# ---------------------------------------------------------------------------


def test_claim_attempt_evidence_reveals_unbound_later_execution(
    db_conn, settings, tmp_path
):
    """已取到的消息编号连续 [1,2]，但 board_intent_turns.attempt=3 证明第 3 次开始过。

    同时把认领轮次清空（turn_id=''）：无法靠认领轮次直接定位，只能靠 attempt 证据
    露出缺口 → 按 record_key + attempt 精确补读，取回真实存在的 D3 消息。
    """
    scenario = _build_scenario(db_conn, tmp_path, 60)
    db_conn.execute(
        "UPDATE board_intent_turns SET turn_id = '', attempt = 3 WHERE intent_id = ?",
        (scenario["intents"]["D"],),
    )
    db_conn.execute(
        "DELETE FROM board_submission_turns WHERE submission_id = ? AND turn_id = ?",
        (scenario["submissions"]["D"], scenario["turns"]["D3"]),
    )
    db_conn.commit()

    page = _page_of(scenario, "D2")
    out = records.decorate_messages(db_conn, page, topic_id=scenario["topic"])
    view = out[0]["intent_execution"]
    assert [item["turn_id"] for item in view["attempts"]] == [
        scenario["turns"]["D1"],
        scenario["turns"]["D2"],
        scenario["turns"]["D3"],
    ]
    assert [item["attempt"] for item in view["attempts"]] == [1, 2, 3]
    assert [item["status"] for item in view["attempts"]] == [
        "failed",
        "failed",
        "completed",
    ]

    legacy_out, _counter = _decorate_once_strict(db_conn, page, scenario, "legacy")
    assert out == legacy_out


def test_claim_attempt_evidence_without_message_never_fabricates_attempt(
    db_conn, settings, tmp_path
):
    """认领证据说过第 3 次开始过，但真实消息不存在：只呈现 1/2，不编造第 3 条。"""
    scenario = _build_scenario(db_conn, tmp_path, 60)
    db_conn.execute(
        "UPDATE board_intent_turns SET turn_id = '', attempt = 3 WHERE intent_id = ?",
        (scenario["intents"]["D"],),
    )
    db_conn.execute(
        "DELETE FROM board_submission_turns WHERE submission_id = ? AND turn_id = ?",
        (scenario["submissions"]["D"], scenario["turns"]["D3"]),
    )
    db_conn.execute(
        "DELETE FROM messages WHERE id = ?", (scenario["message_ids"]["D3"],)
    )
    db_conn.commit()

    page = _page_of(scenario, "D2")
    out = records.decorate_messages(db_conn, page, topic_id=scenario["topic"])
    view = out[0]["intent_execution"]
    assert [item["turn_id"] for item in view["attempts"]] == [
        scenario["turns"]["D1"],
        scenario["turns"]["D2"],
    ]
    assert [item["attempt"] for item in view["attempts"]] == [1, 2]

    legacy_out, _counter = _decorate_once_strict(db_conn, page, scenario, "legacy")
    assert out == legacy_out


def test_retry_ledger_without_turn_identity_is_not_proven_complete(
    db_conn, settings, tmp_path
):
    """重试台账已有次数但 turn_id 为空：不能证明完整，触发一次受限补读且不编造。"""
    scenario = _build_scenario(db_conn, tmp_path, 60)
    stamp = "2026-11-01T00:00:00+00:00"
    db_conn.execute(
        "INSERT INTO board_intent_retries"
        " (id, series_id, board_id, submission_id, intent_id, authorization_version,"
        "  attempts, manual_attempts, retry_limit, status, last_error, next_action,"
        "  retryable, turn_id, created_at, updated_at)"
        " VALUES (?, ?, ?, ?, ?, 1, 1, 0, 3, 'pending', 'temporary timeout', 'auto', 1, '', ?, ?)",
        (
            "rt_closeout_d",
            "rty_closeout_d",
            "board_p2c",
            scenario["submissions"]["D"],
            scenario["intents"]["D"],
            stamp,
            stamp,
        ),
    )
    db_conn.execute(
        "DELETE FROM board_submission_turns WHERE submission_id = ? AND turn_id = ?",
        (scenario["submissions"]["D"], scenario["turns"]["D3"]),
    )
    db_conn.execute(
        "DELETE FROM messages WHERE id = ?", (scenario["message_ids"]["D3"],)
    )
    db_conn.commit()

    page = _page_of(scenario, "D2")
    counter = _Counter()
    context = records._RecordContext(
        _CountingConnection(db_conn, counter),
        page,
        [records._metadata_of(message) for message in page],
        topic_id=scenario["topic"],
    )
    assert context.backfill_used is True
    view = context.view(page[0], records._metadata_of(page[0]))
    assert [item["turn_id"] for item in view["attempts"]] == [
        scenario["turns"]["D1"],
        scenario["turns"]["D2"],
    ]
    assert [item["attempt"] for item in view["attempts"]] == [1, 2]

    legacy_out, _legacy_counter = _decorate_once_strict(db_conn, page, scenario, "legacy")
    out = records.decorate_messages(db_conn, page, topic_id=scenario["topic"])
    assert out == legacy_out


# ---------------------------------------------------------------------------
# 兼容：无效 JSON / 旧格式 record_key / 无 topic_id
# ---------------------------------------------------------------------------


def test_invalid_json_message_degrades_without_breaking_other_records(
    db_conn, settings, tmp_path
):
    scenario = _build_scenario(db_conn, tmp_path, 40)
    # 与别的执行消息同一片段（才能在同一个话题页里被一起返回）。
    fragment_id = db_conn.execute(
        "SELECT fragment_id FROM messages WHERE id = ?",
        (scenario["message_ids"]["A1"],),
    ).fetchone()["fragment_id"]
    db_conn.execute(
        "INSERT INTO messages (id, fragment_id, role, content, content_type, model,"
        " raw, created_at, storage_tier, turn_id)"
        " VALUES (?, ?, 'user', ?, ?, NULL, ?, ?, 'hot', ?)",
        (
            "m_broken_closeout",
            fragment_id,
            "损坏的执行记录",
            records.CONTENT_TYPE,
            "not-json",
            _stamp(0),
            "",
        ),
    )
    db_conn.commit()

    broken = dict(
        db_conn.execute(
            "SELECT id, role, content, content_type, created_at, raw, turn_id"
            " FROM messages WHERE id = ?",
            ("m_broken_closeout",),
        ).fetchone()
    )
    page = _page_of(scenario, "A1") + [broken]
    out = records.decorate_messages(db_conn, page, topic_id=scenario["topic"])
    by_id = _views(out)
    broken_view = by_id["m_broken_closeout"]
    assert broken_view["status"] == "unknown"
    assert broken_view["verified"] is False
    # 旧格式 record_key（升级前写入）仍按原 key 归组、尝试完整。
    healthy = by_id[scenario["message_ids"]["A1"]]
    assert healthy["record_key"] == scenario["keys"]["A"]
    assert healthy["record_key"] == (
        "ie:" + scenario["submissions"]["A"] + ":" + scenario["intents"]["A"]
    )
    assert [item["attempt"] for item in healthy["attempts"]] == [1]


def test_legacy_key_without_binding_is_recovered_by_submission(
    db_conn, settings, tmp_path
):
    """旧格式 record_key + 提交绑定整体缺失：仍按提交身份补回真实执行消息。"""
    scenario = _build_scenario(db_conn, tmp_path, 40)
    db_conn.execute(
        "DELETE FROM board_submission_turns WHERE submission_id = ?",
        (scenario["submissions"]["A"],),
    )
    db_conn.commit()

    page = _page_of(scenario, "A1")
    out = records.decorate_messages(db_conn, page, topic_id=scenario["topic"])
    view = out[0]["intent_execution"]
    assert view["record_key"] == scenario["keys"]["A"]
    assert [item["turn_id"] for item in view["attempts"]] == [
        scenario["turns"]["A1"]
    ]
    assert view["status"] == "queued"

    legacy_out, _counter = _decorate_once_strict(db_conn, page, scenario, "legacy")
    assert out == legacy_out


def test_without_topic_still_reads_only_bound_or_claimed_turns(
    db_conn, settings, tmp_path
):
    """没有 topic_id：不从 raw 反查未绑定消息（既有语义），与优化前实现一致。"""
    scenario = _build_scenario(db_conn, tmp_path, 40)
    db_conn.execute(
        "DELETE FROM board_submission_turns WHERE submission_id = ? AND turn_id = ?",
        (scenario["submissions"]["D"], scenario["turns"]["D2"]),
    )
    db_conn.commit()

    page = _page_of(scenario, "D1")
    out, _counter = _decorate_once_strict(
        db_conn, page, scenario, "new", topic_id=None
    )
    legacy_out, _legacy_counter = _decorate_once_strict(
        db_conn, page, scenario, "legacy", topic_id=None
    )
    assert out == legacy_out
    # D2 的绑定丢失时，没有话题就无法用 raw 反查：如实只显示能核对的轮次。
    view = out[0]["intent_execution"]
    assert scenario["turns"]["D2"] not in [
        item["turn_id"] for item in view["attempts"]
    ]
