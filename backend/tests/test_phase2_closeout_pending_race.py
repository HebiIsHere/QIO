"""R3（P2 收尾）：较早保存的未提交改动不得覆盖较新的结果。

复现口径（确定性、双连接、无随机 sleep）：

- 同一个临时 SQLite 文件开**两个独立连接**（保存路径本来就允许跨连接并发）；
- 用 monkeypatch 把 submission.diff_states 换成受控版本：A 算完差异、**还没写 pending**
  时停下（此刻不持任何写事务，也不在写锁里），让 B 完成「写板面 + 写 pending」，
  再让 A 继续写 —— 这正是版本检查与最终写入之间的真实窗口；
- 修复后必须保证：board_pending 的最终结果属于**最新板面**（两张卡的改动都在），
  旧结果既不许插入、也不许覆盖。

另含成功提交基准在计算期间变化的用例（板面 seq 没变，但 last_success_baseline 变了）
与「条件写入失败后的有限重算」用例（调用计数断言，跑不死循环）。
"""

from __future__ import annotations

import copy
import sqlite3
import threading
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from agent.api.server import create_app
from agent.credentials.store import MemoryKeyring
from agent.interactive import board, board_store, models, submission
from agent.storage.db import connect

BOARD = "board_r3_pending_race"


@pytest.fixture(autouse=True)
def _clean_version_cache():
    """进程内版本缓存是全局的：用例之间必须隔离（与既有保存用例一致）。"""
    board._BOARD_VERSIONS.clear()
    yield
    board._BOARD_VERSIONS.clear()


# --- 造数据的小工具 --------------------------------------------------------


def mk_card(cid: str, content: str = "正文") -> dict:
    card = models.new_card("text", content)
    card["id"] = cid
    card["checked"] = True
    card["participation"] = models.PARTICIPATION_INCLUDED
    return card


def mk_state(cards: list[dict], *, seq: int = 0) -> dict:
    return {
        "boardId": BOARD,
        "seq": seq,
        "updatedAt": models.now_iso(),
        "cards": cards,
        "groups": [],
        "links": [],
        "selection": [],
        "participationVersion": models.PARTICIPATION_VERSION,
    }


def two_cards() -> list[dict]:
    return [mk_card("c1", "第一张"), mk_card("c2", "第二张")]


def save(conn: sqlite3.Connection, state: dict, *, reason: str = "test") -> dict:
    return board_store.save_board(conn, BOARD, state, reason=reason)


def card_of(state: dict, cid: str) -> dict:
    for card in state["cards"]:
        if str(card.get("id")) == cid:
            return card
    raise AssertionError(f"card not found: {cid}")


def insert_succeeded(conn: sqlite3.Connection, state: dict, *, seq: int = 1) -> str:
    """落一条 succeeded 提交行（与真实成功路径同形状），返回 submission id。"""
    snapshot = submission.project_snapshot(state)
    sub_id = models.new_id("sub")
    conn.execute(
        "INSERT INTO board_submissions (id, board_id, seq, status, before_state, after_state,"
        " visible, expressions, baseline, delivery, content_hash, error, created_at,"
        " client_request_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            sub_id,
            BOARD,
            seq,
            "succeeded",
            models.dumps(submission._empty_projection(first_submission=True)),
            models.dumps(snapshot),
            models.dumps(snapshot),
            models.dumps([{"kind": "note_added", "cardIds": ["c1"]}]),
            models.dumps({}),
            models.dumps({}),
            submission.content_fingerprint(snapshot),
            None,
            models.now_iso(),
            "",
        ),
    )
    return sub_id


def business(expressions: list[dict]) -> list[dict]:
    """表达式的可比业务形状：id 是每次重算新生成的随机标识，比较时去掉。"""
    return [
        {key: value for key, value in item.items() if key != "id"}
        for item in expressions
    ]


def db_path(conn: sqlite3.Connection) -> str:
    row = conn.execute("PRAGMA database_list").fetchone()
    return str(row["file"])


def second_connection(conn: sqlite3.Connection) -> sqlite3.Connection:
    """同一文件的第二个独立连接（生产里多个请求就是这样并发的）。"""
    return connect(Path(db_path(conn)))


def stored_pending(conn: sqlite3.Connection) -> dict:
    return board_store.load_pending(conn, BOARD)


# --- 受控并发：A 算完差异后暂停，B 完成保存，再恢复 A -----------------------


class DiffGate:
    """把 diff_states 换成「只暂停第一次计算」的受控版本。

    暂停点在**纯计算之后、写 pending 之前**：此时调用方已经提交完板面保存（事务结束），
    不持任何写锁，所以 B 可以在暂停期间正常保存（不是靠 sleep 拼时序）。
    """

    def __init__(self, monkeypatch) -> None:
        self.original = submission.diff_states
        self.reached = threading.Event()
        self.released = threading.Event()
        self.timed_out = False
        self._lock = threading.Lock()
        self._paused = False

        def controlled(before, after):
            result = self.original(before, after)
            with self._lock:
                take_turn = not self._paused
                if take_turn:
                    self._paused = True
            if take_turn:
                self.reached.set()
                if not self.released.wait(timeout=15):
                    self.timed_out = True
            return result

        monkeypatch.setattr(submission, "diff_states", controlled)

    def wait_reached(self) -> None:
        assert self.reached.wait(timeout=15), "计算方没有到达受控暂停点"

    def release(self) -> None:
        self.released.set()


def start_save(conn: sqlite3.Connection, state: dict, *, name: str) -> tuple[threading.Thread, list]:
    errors: list[BaseException] = []

    def run() -> None:
        try:
            save(conn, state)
        except BaseException as exc:  # noqa: BLE001 - 线程里的失败要带回主线程断言
            errors.append(exc)

    thread = threading.Thread(target=run, name=name, daemon=True)
    thread.start()
    return thread, errors


def finish(thread: threading.Thread, errors: list, gate: DiffGate | None = None) -> None:
    thread.join(timeout=20)
    assert not thread.is_alive(), "保存线程没有结束（可能是锁等待死循环）"
    if gate is not None:
        assert not gate.timed_out, "受控暂停等待超时：并发方没有在限定时间内完成"
    if errors:
        raise errors[0]


# --- 正常路径：单次 / 连续两次保存的未提交内容正确 --------------------------


def test_single_save_pending_is_correct(db_conn):
    """普通单次保存：没有成功提交基准时，未提交内容 = 全部可见卡片的新增。"""
    saved = save(db_conn, mk_state(two_cards()))

    assert saved["pending"]["baselineSeq"] is None
    assert [item["kind"] for item in saved["pending"]["expressions"]] == [
        "note_added",
        "note_added",
    ]
    stored = stored_pending(db_conn)
    assert business(stored["expressions"]) == business(saved["pending"]["expressions"])
    assert stored["baselineSeq"] is None


def test_two_consecutive_saves_pending_is_correct(db_conn):
    """连续两次正常保存：第二次的未提交内容相对成功提交基准正确累计。"""
    first = save(db_conn, mk_state(two_cards()))
    insert_succeeded(db_conn, first["state"], seq=1)

    edited_one = copy.deepcopy(first["state"])
    edited_one["seq"] = first["seq"]
    card_of(edited_one, "c1")["content"] = "第一张（改）"
    second = save(db_conn, edited_one)
    assert [item["kind"] for item in second["pending"]["expressions"]] == ["note_edited"]

    edited_two = copy.deepcopy(second["state"])
    edited_two["seq"] = second["seq"]
    card_of(edited_two, "c2")["content"] = "第二张（改）"
    third = save(db_conn, edited_two)

    assert third["seq"] == first["seq"] + 2
    assert [item["kind"] for item in third["pending"]["expressions"]] == [
        "note_edited",
        "note_edited",
    ]
    assert [item["content"] for item in third["pending"]["expressions"]] == [
        "第一张（改）",
        "第二张（改）",
    ]
    stored = stored_pending(db_conn)
    assert stored["baselineSeq"] == 1
    assert business(stored["expressions"]) == business(third["pending"]["expressions"])


# --- 核心复现：A 计算期间 B 完成保存，A 不得覆盖 B -------------------------


def test_older_pending_must_not_overwrite_newer_result(db_conn, monkeypatch):
    """A 算完差异后暂停；B 保存到 seq=3 并写入两项未提交差异；恢复 A 时不许覆盖。"""
    conn_a = db_conn
    conn_b = second_connection(conn_a)
    try:
        first = save(conn_a, mk_state(two_cards()))
        insert_succeeded(conn_a, first["state"], seq=1)

        a_state = copy.deepcopy(first["state"])
        a_state["seq"] = first["seq"]
        card_of(a_state, "c1")["content"] = "第一张（A 改）"

        b_state = copy.deepcopy(a_state)
        card_of(b_state, "c2")["content"] = "第二张（B 改）"

        gate = DiffGate(monkeypatch)
        thread_a, errors_a = start_save(conn_a, a_state, name="r3-a")
        gate.wait_reached()  # A 已经写好 board_states seq=2，并算完差异，尚未写 pending

        thread_b, errors_b = start_save(conn_b, b_state, name="r3-b")
        finish(thread_b, errors_b)  # B 完成：board_states seq=3 + 两项未提交差异
        assert int(board_store.saved_seq(conn_a, BOARD)) == 3
        gate.release()
        finish(thread_a, errors_a, gate)

        # 1) 板面是 B 保存的那一版，两张卡的改动都在
        assert int(board_store.saved_seq(conn_a, BOARD)) == 3
        final_state = board_store.load_board(conn_a, BOARD)["state"]
        assert card_of(final_state, "c1")["content"] == "第一张（A 改）"
        assert card_of(final_state, "c2")["content"] == "第二张（B 改）"

        # 2) 最终未提交内容必须属于最新板面：两项修改都在，不是 A 的单项旧结果
        stored = stored_pending(conn_a)
        assert stored["baselineSeq"] == 1
        assert [item["kind"] for item in stored["expressions"]] == [
            "note_edited",
            "note_edited",
        ]
        assert [item["content"] for item in stored["expressions"]] == [
            "第一张（A 改）",
            "第二张（B 改）",
        ]
        assert "第二张（B 改）" in models.dumps(stored["expressions"]), "B 的结果不许被旧结果覆盖"

        # 3) 与「事后重新读库再算一次」的权威结果逐字段一致
        legacy = submission.refresh_pending(conn_a, BOARD)
        assert business(stored["expressions"]) == business(legacy["expressions"])
    finally:
        conn_b.close()


def test_older_pending_must_not_insert_when_no_pending_row(db_conn, monkeypatch):
    """尚无 pending 行时同样不许插入旧结果：B 的重算降级、只写了板面，A 恢复后仍须正确。"""
    conn_a = db_conn
    conn_b = second_connection(conn_a)
    original_refresh = board_store._refresh_pending

    def thread_aware(conn, board_id, state=None):  # noqa: ANN001
        # 模拟 B 的未提交重算失败（既有降级语义：保存成功、pending 不落库），
        # 于是 A 恢复时 board_pending 里根本没有行 —— 旧实现会在这里错误插入。
        if threading.current_thread().name == "r3-b":
            return {"baselineSeq": None, "expressions": [], "updatedAt": models.now_iso()}
        return original_refresh(conn, board_id, state)

    try:
        first = save(conn_a, mk_state(two_cards()))
        insert_succeeded(conn_a, first["state"], seq=1)
        conn_a.execute("DELETE FROM board_pending WHERE board_id = ?", (BOARD,))

        a_state = copy.deepcopy(first["state"])
        a_state["seq"] = first["seq"]
        card_of(a_state, "c1")["content"] = "第一张（A 改）"
        b_state = copy.deepcopy(a_state)
        card_of(b_state, "c2")["content"] = "第二张（B 改）"

        gate = DiffGate(monkeypatch)
        thread_a, errors_a = start_save(conn_a, a_state, name="r3-a")
        gate.wait_reached()

        monkeypatch.setattr(board_store, "_refresh_pending", thread_aware)
        thread_b, errors_b = start_save(conn_b, b_state, name="r3-b")
        finish(thread_b, errors_b)
        assert int(board_store.saved_seq(conn_a, BOARD)) == 3
        # B 没有写下任何 pending 行（真实降级路径），A 恢复时是「无行」状态
        count = conn_b.execute(
            "SELECT COUNT(*) AS n FROM board_pending WHERE board_id = ?", (BOARD,)
        ).fetchone()["n"]
        assert int(count) == 0, "用例前提：B 的降级路径没有写 pending 行"

        gate.release()
        finish(thread_a, errors_a, gate)

        stored = stored_pending(conn_a)
        assert stored["baselineSeq"] == 1
        assert [item["kind"] for item in stored["expressions"]] == [
            "note_edited",
            "note_edited",
        ], "旧版本计算不许以「首次插入」的方式落库"
        assert [item["content"] for item in stored["expressions"]] == [
            "第一张（A 改）",
            "第二张（B 改）",
        ]
    finally:
        monkeypatch.setattr(board_store, "_refresh_pending", original_refresh)
        conn_b.close()


# --- 成功提交基准在计算期间变化：基于旧基准的 diff 同样过期 -----------------


def test_changed_success_baseline_invalidates_pending_result(db_conn, monkeypatch):
    """板面 seq 没变、但计算期间出现新的成功提交：基于旧基准的旧结果不许落库。"""
    conn_a = db_conn
    conn_b = second_connection(conn_a)
    try:
        first = save(conn_a, mk_state(two_cards()))
        insert_succeeded(conn_a, first["state"], seq=1)

        a_state = copy.deepcopy(first["state"])
        a_state["seq"] = first["seq"]
        card_of(a_state, "c1")["content"] = "第一张（A 改）"

        gate = DiffGate(monkeypatch)
        thread_a, errors_a = start_save(conn_a, a_state, name="r3-a")
        gate.wait_reached()  # A 已保存 seq=2，并按「基准 1」算完差异

        # 计算期间出现一次新的成功提交：基准身份变成 sub-2，快照就是当前板面
        current = board_store.load_board(conn_b, BOARD)["state"]
        new_baseline = insert_succeeded(conn_b, current, seq=2)
        assert int(board_store.saved_seq(conn_b, BOARD)) == 2, "板面版本没变，只有基准变了"

        gate.release()
        finish(thread_a, errors_a, gate)

        stored = stored_pending(conn_a)
        assert stored["baselineSeq"] == 2, "未提交内容必须相对新的成功提交基准计算"
        assert stored["expressions"] == [], "当前板面与新基准一致，不该再有未提交改动"
        row = conn_a.execute(
            "SELECT id FROM board_submissions WHERE board_id = ? AND status = 'succeeded'"
            " ORDER BY seq DESC LIMIT 1",
            (BOARD,),
        ).fetchone()
        assert str(row["id"]) == new_baseline
    finally:
        conn_b.close()


# --- 条件写入失败后的有限重算：不许无限循环 ---------------------------------


def test_stale_pending_write_retries_are_bounded(db_conn, monkeypatch):
    """每次重算期间板面都被推进：条件写入必然过期，重算次数必须有界。"""
    conn_a = db_conn
    conn_b = second_connection(conn_a)
    original = submission.diff_states
    calls = {"n": 0}

    def advancing(before, after):
        result = original(before, after)
        calls["n"] += 1
        # 故障注入：每算一次，板面就被另一次保存推进一次（确定性地让条件写入过期）
        conn_b.execute(
            "UPDATE board_states SET seq = seq + 1 WHERE board_id = ?", (BOARD,)
        )
        return result

    try:
        save(conn_a, mk_state(two_cards()))
        monkeypatch.setattr(submission, "diff_states", advancing)
        result = submission.refresh_pending(conn_a, BOARD)

        assert calls["n"] == 2, "最多重算一次（首次 + 一次受保护重算），不许无限重试"
        assert set(result) >= {"baselineSeq", "expressions"}
        # 拿不到可验证的写入结果时如实标记，绝不把过期结果当成最新状态
        assert result.get("stale") is True
        # 而且旧的计算结果没有被写进库：库里仍是上一份（本次故障注入下同样过期的）
        # 已落库结果，原样返回、不做任何覆盖。
        assert business(result["expressions"]) == business(
            stored_pending(conn_a)["expressions"]
        )
    finally:
        conn_b.close()


# --- 读取接口：最终未提交清单正确 -------------------------------------------


@pytest.fixture()
def client(db_conn: sqlite3.Connection, settings):
    app = create_app(settings, db_conn)
    app.state.ctx.credentials._kr = MemoryKeyring()
    with TestClient(app) as c:
        yield c


def test_api_state_returns_latest_pending(client: TestClient, db_conn):
    """GET /state 返回的未提交清单与库里最终结果一致（读取接口不走样）。"""
    first = client.put(
        f"/api/interactive/boards/{BOARD}/state",
        json={"state": mk_state(two_cards()), "reason": "seed"},
    )
    assert first.status_code == 200, first.text
    body = first.json()
    insert_succeeded(db_conn, body["state"], seq=1)

    edited = copy.deepcopy(body["state"])
    edited["seq"] = body["seq"]
    card_of(edited, "c1")["content"] = "第一张（改）"
    saved = client.put(
        f"/api/interactive/boards/{BOARD}/state",
        json={"state": edited, "reason": "edit"},
    )
    assert saved.status_code == 200, saved.text
    payload = saved.json()
    assert [item["kind"] for item in payload["pending"]["expressions"]] == ["note_edited"]

    got = client.get(f"/api/interactive/boards/{BOARD}/state")
    assert got.status_code == 200, got.text
    state_body = got.json()
    assert state_body["seq"] == payload["seq"]
    assert card_of(state_body["state"], "c1")["content"] == "第一张（改）"
    assert state_body["pending"]["baselineSeq"] == 1
    assert business(state_body["pending"]["expressions"]) == business(
        payload["pending"]["expressions"]
    )
    assert business(state_body["pending"]["expressions"]) == business(
        stored_pending(db_conn)["expressions"]
    )
