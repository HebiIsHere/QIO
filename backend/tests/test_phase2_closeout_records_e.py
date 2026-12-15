# -*- coding: utf-8 -*-
"""E 独立收尾回归：R1 执行历史完整性（缺关联时不得漏掉重试尝试）。

独立于既有 test_phase2_* 用例：本文件只借用 _build_scenario 造 D 组三次执行
（D1 失败 / D2 取消 / D3 成功）的真实数据，断言与计数包装都是本文件自己写的。

钉住的事：
1. board_submission_turns 缺任意一条关联（首 / 中 / 尾）时，从 D1 / D2 / D3
   任一页面进入都必须看到完整的 3 次尝试、顺序与轮次正确；
2. 无关任务不进入本页记录；多授权版本不合并；
3. 无执行记录页面零历史查询；正常路径不整话题扫描、不每消息查询；
4. 与 B 基线（只读 worktree）的记录内容逐字段等价（需设置 QIO_BASELINE_REPO）；
5. 1 万条无关历史下正常路径仍为毫秒级（宽松阈值 + 记录耗时，不写 flaky 断言）。

运行（在 backend 目录）：
  $env:PYTHONIOENCODING='utf-8'
  & .venv/Scripts/python.exe -m pytest tests/test_phase2_closeout_records_e.py -q
"""

from __future__ import annotations

import json
import os
import statistics
import subprocess
import sys
import time
from pathlib import Path

import pytest

from agent.interactive import records

from test_phase2_execution_records import _build_scenario

BOARD = "board_p2c"
D_TURNS = ["turn_p2c_D1", "turn_p2c_D2", "turn_p2c_D3"]
D_STATUSES = ["failed", "failed", "completed"]


# ---------------------------------------------------------------------------
# 本文件自己的计数连接（独立实现，不复用别处）
# ---------------------------------------------------------------------------


class _Counters:
    def __init__(self) -> None:
        self.calls = 0
        self.rows = 0
        self.sql: list[str] = []
        self.message_rows = 0

    def topic_scans(self) -> int:
        return sum(
            1
            for sql in self.sql
            if "fragment_id IN" in sql and "FROM fragments" in sql
        )


class _Cursor:
    def __init__(self, cursor, counters: _Counters, is_message_query: bool) -> None:
        self._cursor = cursor
        self._counters = counters
        self._is_message = is_message_query

    def fetchall(self):
        rows = self._cursor.fetchall()
        self._counters.rows += len(rows)
        if self._is_message:
            self._counters.message_rows += len(rows)
        return rows

    def fetchone(self):
        return self._cursor.fetchone()

    def __iter__(self):
        return iter(self.fetchall())

    def __getattr__(self, name):  # pragma: no cover - 透传
        return getattr(self._cursor, name)


class _CountingConnection:
    def __init__(self, conn) -> None:
        self._conn = conn
        self.counters = _Counters()

    def execute(self, sql, parameters=()):
        text = str(sql)
        self.counters.calls += 1
        self.counters.sql.append(text)
        return _Cursor(
            self._conn.execute(sql, parameters),
            self.counters,
            "FROM messages" in text,
        )

    def __getattr__(self, name):  # pragma: no cover - 透传
        return getattr(self._conn, name)


# ---------------------------------------------------------------------------
# 造数据 / 取页面
# ---------------------------------------------------------------------------


def _scenario(db_conn, tmp_path, history_count=50):
    return _build_scenario(db_conn, tmp_path, history_count)


def _drop_binding(db_conn, scenario, turn_key):
    db_conn.execute(
        "DELETE FROM board_submission_turns WHERE submission_id = ? AND turn_id = ?",
        (scenario["submissions"]["D"], scenario["turns"][turn_key]),
    )
    db_conn.commit()


def _page(db_conn, scenario, keys):
    by_id = {message["id"]: dict(message) for message in scenario["all_messages"]}
    return [by_id[scenario["message_ids"][key]] for key in keys]


def _view(out, index=0):
    return out[index]["intent_execution"]


def _attempts(view):
    return [int(item["attempt"]) for item in view["attempts"]]


def _attempt_turns(view):
    return [str(item.get("turn_id") or "") for item in view["attempts"]]


# ---------------------------------------------------------------------------
# 1. 任务书 R1 的 6 项独立复现矩阵
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "missing,page_keys",
    [
        ("D2", ["D1"]),
        ("D2", ["D3"]),
        ("D3", ["D1"]),
        ("D3", ["D2"]),
        ("D1", ["D3"]),
        (None, ["D1"]),
    ],
)
def test_r1_six_case_matrix_never_drops_attempts(
    db_conn, settings, tmp_path, missing, page_keys
):
    scenario = _scenario(db_conn, tmp_path)
    if missing:
        _drop_binding(db_conn, scenario, missing)
    out = records.decorate_messages(
        db_conn, _page(db_conn, scenario, page_keys), topic_id=scenario["topic"]
    )
    view = _view(out)
    assert _attempts(view) == [1, 2, 3], (
        f"缺 {missing} 关联、从 {page_keys} 进入时尝试不完整：{_attempts(view)}"
    )
    assert _attempt_turns(view) == D_TURNS
    assert [item["status"] for item in view["attempts"]] == D_STATUSES
    assert view["status"] == "completed"
    assert view["intents"][0]["attempts"] == 3


@pytest.mark.parametrize("missing", ["D1", "D2", "D3"])
@pytest.mark.parametrize("page_keys", [["D1"], ["D2"], ["D3"]])
def test_r1_missing_head_middle_tail_from_each_page(
    db_conn, settings, tmp_path, missing, page_keys
):
    """缺失首 / 中 / 尾关联时，从任意一条 D 页面进入都要拿到完整时间线。"""
    scenario = _scenario(db_conn, tmp_path, 20)
    _drop_binding(db_conn, scenario, missing)
    out = records.decorate_messages(
        db_conn, _page(db_conn, scenario, page_keys), topic_id=scenario["topic"]
    )
    view = _view(out)
    assert _attempts(view) == [1, 2, 3], (missing, page_keys, _attempts(view))
    assert _attempt_turns(view) == D_TURNS, (missing, page_keys, _attempt_turns(view))
    # 页内那一条仍然是 head（页内只有这一条）。
    assert view["record_head"] is True


def test_r1_missing_binding_does_not_leak_unrelated_records(
    db_conn, settings, tmp_path
):
    """缺关联补读只能补本页记录，无关任务（B/C/E）不得混进来。"""
    scenario = _scenario(db_conn, tmp_path, 100)
    _drop_binding(db_conn, scenario, "D2")
    out = records.decorate_messages(
        db_conn, _page(db_conn, scenario, ["D1"]), topic_id=scenario["topic"]
    )
    view = _view(out)
    assert view["record_key"] == scenario["keys"]["D"]
    assert view["diagnostics"]["submission_id"] == scenario["submissions"]["D"]
    assert all(turn.startswith("turn_p2c_D") for turn in _attempt_turns(view)), _attempt_turns(view)
    assert set(view["diagnostics"]["intent_ids"]) == {scenario["intents"]["D"]}


def test_r1_missing_binding_backfill_is_complete_and_ordered(db_conn, settings, tmp_path):
    """补读后 attempts 完整且严格按 created_at / 轮次顺序。"""
    scenario = _scenario(db_conn, tmp_path, 30)
    _drop_binding(db_conn, scenario, "D3")
    out = records.decorate_messages(
        db_conn, _page(db_conn, scenario, ["D1", "D2"]), topic_id=scenario["topic"]
    )
    views = [message["intent_execution"] for message in out]
    assert [item["record_head"] for item in views] == [True, False]
    view = views[0]
    assert _attempts(view) == [1, 2, 3]
    assert _attempt_turns(view) == D_TURNS
    started = [str(item.get("started_at") or "") for item in view["attempts"]]
    assert started == sorted(started), started
    assert [item["status"] for item in view["attempts"]] == D_STATUSES


# ---------------------------------------------------------------------------
# 2. 语义回归：多授权版本 / 无关任务 / 无记录页面
# ---------------------------------------------------------------------------


def test_multiple_authorization_versions_are_not_merged(db_conn, settings, tmp_path):
    scenario = _scenario(db_conn, tmp_path, 20)
    page = _page(db_conn, scenario, ["E1", "E3"])
    out = records.decorate_messages(db_conn, page, topic_id=scenario["topic"])
    by_id = {message["id"]: message["intent_execution"] for message in out}
    e1 = by_id[scenario["message_ids"]["E1"]]
    e3 = by_id[scenario["message_ids"]["E3"]]
    assert e1["record_key"] != e3["record_key"]
    assert e1["authorization_versions"] == {scenario["intents"]["E"]: 1}
    assert e3["authorization_versions"] == {scenario["intents"]["E"]: 2}
    assert _attempts(e1) == [1, 2]
    assert _attempts(e3) == [3]


def test_page_without_execution_records_runs_no_history_query(db_conn):
    page = [
        {
            "id": "m_plain_closeout",
            "role": "user",
            "content": "普通消息",
            "content_type": "text",
            "raw": "{}",
            "created_at": "2026-11-01T00:00:00+00:00",
            "turn_id": "",
        }
    ]
    counting = _CountingConnection(db_conn)
    out = records.decorate_messages(counting, page, topic_id="topic_absent")
    assert out == page
    assert counting.counters.calls == 0, counting.counters.sql


def test_normal_path_has_no_topic_scan_and_no_per_message_query(
    db_conn, settings, tmp_path
):
    """正常（绑定完整）路径：不整话题扫描、不每消息查询、取回行数有常数上界。"""
    scenario = _scenario(db_conn, tmp_path, 2000)
    page = _page(
        db_conn, scenario, ["A1", "B2", "C2", "D3", "E3"]
    )
    counting = _CountingConnection(db_conn)
    out = records.decorate_messages(counting, page, topic_id=scenario["topic"])
    counters = counting.counters
    assert len(out) == 5
    assert counters.topic_scans() == 0, counters.sql
    assert counters.message_rows <= 80, counters.message_rows
    assert counters.calls <= 20, counters.calls
    # 每消息一次查询会至少是 5+ 条 messages 查询；这里不应随页内消息数线性增长。
    assert counters.message_rows < 2000, counters.message_rows


# ---------------------------------------------------------------------------
# 3. 性能预算：1 万条无关历史下正常路径不能掉到秒级
# ---------------------------------------------------------------------------


def test_normal_path_with_10k_unrelated_history_is_fast(db_conn, settings, tmp_path):
    scenario = _scenario(db_conn, tmp_path, 10000)
    page = _page(db_conn, scenario, ["A1", "B2", "C2", "D3", "E3"])
    samples: list[float] = []
    for _ in range(5):
        started = time.perf_counter()
        records.decorate_messages(db_conn, page, topic_id=scenario["topic"])
        samples.append(time.perf_counter() - started)
    median_ms = statistics.median(samples) * 1000.0
    print(
        f"\nP2C-CLOSEOUT-RECORDS n=10000 median_ms={median_ms:.2f} "
        f"samples={[round(value * 1000, 2) for value in samples]}"
    )
    # 宽松上限：正常路径只应与本页记录量相关（S 上实测为毫秒级）；
    # 旧实现整话题扫描 1 万条时是几十毫秒到上百毫秒，不会因机器抖动越过 1.5s。
    assert median_ms < 1500.0, median_ms


# ---------------------------------------------------------------------------
# 4. 与 B 基线的记录内容等价（需要只读 B worktree；未设置时跳过）
# ---------------------------------------------------------------------------

_BASELINE_SCRIPT = r'''
import json, sys
repo, db_path, payload = sys.argv[1], sys.argv[2], json.loads(sys.argv[3])
sys.path.insert(0, repo + r"\backend\src")
from agent.storage.db import connect
from agent.interactive import records
conn = connect(__import__("pathlib").Path(db_path))
page = payload["page"]
out = records.decorate_messages(conn, page, topic_id=payload["topic"])
print(json.dumps(out, ensure_ascii=False, sort_keys=True, default=str))
conn.close()
'''


def _baseline_repo() -> Path | None:
    raw = os.environ.get("QIO_BASELINE_REPO", "").strip()
    if not raw:
        return None
    repo = Path(raw)
    python = repo / "backend" / ".venv" / "Scripts" / "python.exe"
    if not python.exists():
        return None
    return repo


def _baseline_views(repo: Path, db_path: str, page, topic_id):
    script = Path(db_path).parent / "baseline_decorate.py"
    script.write_text(_BASELINE_SCRIPT, encoding="utf-8")
    python = repo / "backend" / ".venv" / "Scripts" / "python.exe"
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    payload = json.dumps({"page": page, "topic": topic_id}, ensure_ascii=False)
    completed = subprocess.run(
        [str(python), str(script), str(repo), db_path, payload],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        timeout=180,
    )
    assert completed.returncode == 0, completed.stderr[-2000:]
    return json.loads(completed.stdout.strip().splitlines()[-1])


def test_record_content_matches_baseline(db_conn, settings, tmp_path):
    repo = _baseline_repo()
    if repo is None:
        pytest.skip("未设置 QIO_BASELINE_REPO（只读 B worktree）或缺少其 venv")
    scenario = _scenario(db_conn, tmp_path, 100)
    page = _page(db_conn, scenario, ["A1", "B2", "C2", "D3", "E3"])
    db_path = str(db_conn.execute("PRAGMA database_list").fetchone()[2])
    base_out = _baseline_views(repo, db_path, page, scenario["topic"])
    new_out = records.decorate_messages(db_conn, page, topic_id=scenario["topic"])
    assert new_out == base_out

    # 缺中段关联时：基线（整话题扫描）拿到 3 次；集成版必须一致。
    _drop_binding(db_conn, scenario, "D2")
    page = _page(db_conn, scenario, ["D1"])
    base_out = _baseline_views(repo, db_path, page, scenario["topic"])
    new_out = records.decorate_messages(db_conn, page, topic_id=scenario["topic"])
    assert new_out == base_out, (
        _view(new_out)["attempts"],
        _view(base_out)["attempts"],
    )



