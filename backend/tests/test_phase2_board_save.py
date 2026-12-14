"""Phase 2 Agent A：互动板保存路径 + 对象版本计算的定向用例（需求 A2–A8）。

覆盖的是「一次保存里每个对象最多算一次语义签名、版本由数据库上一份已保存板面
权威推进、进程缓存只在提交成功后更新、未提交重算复用刚保存的 payload」这一整套
行为，以及它必须保持不变的既有语义（纯布局不推进版本、冲突门、影响确认门）。

这里不碰网络、不碰模型：需要 HTTP 的只有最后两条「门仍然生效」的用例。
"""

from __future__ import annotations

import copy
import sqlite3

import pytest
from fastapi.testclient import TestClient

from agent.api.server import create_app
from agent.config import Settings
from agent.credentials.store import MemoryKeyring
from agent.interactive import board, board_store, models, submission

BOARD = "board_phase2_a"
OTHER = "board_phase2_a_other"


# --- 造数据的小工具 --------------------------------------------------------


def mk_card(cid: str, kind: str = "text", content: str = "正文", **extra) -> dict:
    card = models.new_card(kind, content)
    card["id"] = cid
    card["checked"] = True
    card["participation"] = models.PARTICIPATION_INCLUDED
    card.update(extra)
    return card


def mk_state(cards: list[dict], *, groups=None, links=None, selection=None) -> dict:
    return {
        "boardId": BOARD,
        "seq": 0,
        "updatedAt": models.now_iso(),
        "cards": cards,
        "groups": list(groups or []),
        "links": list(links or []),
        "selection": list(selection or []),
        "participationVersion": models.PARTICIPATION_VERSION,
    }


def save(conn, state: dict, *, board_id: str = BOARD, reason: str = "test") -> dict:
    return board_store.save_board(conn, board_id, state, reason=reason)


def card_of(state: dict, cid: str) -> dict:
    for card in state["cards"]:
        if str(card.get("id")) == cid:
            return card
    raise AssertionError(f"card not found: {cid}")


def group_of(state: dict, gid: str) -> dict:
    for group in state["groups"]:
        if str(group.get("id")) == gid:
            return group
    raise AssertionError(f"group not found: {gid}")


def link_of(state: dict, lid: str) -> dict:
    for link in state["links"]:
        if str(link.get("id")) == lid:
            return link
    raise AssertionError(f"link not found: {lid}")


def two_cards(**extra) -> list[dict]:
    return [mk_card("c1", content="第一张"), mk_card("c2", content="第二张", **extra)]


@pytest.fixture(autouse=True)
def _clean_version_cache():
    """每条用例前后都清空进程内版本缓存：用例之间不互相污染版本基线。"""
    board._BOARD_VERSIONS.clear()
    yield
    board._BOARD_VERSIONS.clear()


# --- A3：单次保存内复用新旧签名（版本推进语义） ----------------------------


def test_move_only_saves_position_but_keeps_content_version(db_conn):
    """单纯移动卡片：位置落库、内容版本不变（纯布局不进入语义签名）。"""
    first = save(db_conn, mk_state(two_cards()))
    _seed_baseline(db_conn, first["state"])
    v1 = int(card_of(first["state"], "c1")["version"])

    moved = copy.deepcopy(first["state"])
    moved["seq"] = first["seq"]
    card_of(moved, "c1")["x"] += 120.0
    card_of(moved, "c1")["y"] += 40.0

    second = save(db_conn, moved)
    assert second["seq"] == first["seq"] + 1
    assert card_of(second["state"], "c1")["x"] == card_of(moved, "c1")["x"]
    assert int(card_of(second["state"], "c1")["version"]) == v1, "纯移动不得推进内容版本"
    assert int(card_of(second["state"], "c2")["version"]) == v1
    # 未提交改动如实报告为「只影响显示」
    kinds = [item["kind"] for item in second["pending"]["expressions"]]
    assert kinds == ["layout_only"]


def test_content_edit_bumps_version_by_one(db_conn):
    first = save(db_conn, mk_state(two_cards()))
    _seed_baseline(db_conn, first["state"])
    v1 = int(card_of(first["state"], "c1")["version"])

    edited = copy.deepcopy(first["state"])
    edited["seq"] = first["seq"]
    card_of(edited, "c1")["content"] = "第一张（改）"
    second = save(db_conn, edited)

    assert int(card_of(second["state"], "c1")["version"]) == v1 + 1
    assert int(card_of(second["state"], "c2")["version"]) == v1, "没改的卡片版本不变"
    kinds = [item["kind"] for item in second["pending"]["expressions"]]
    assert kinds == ["note_edited"]


def test_participation_change_is_a_semantic_change(db_conn):
    """participation 是语义字段：改它必须推进版本（不是纯布局）。"""
    first = save(db_conn, mk_state(two_cards()))
    v1 = int(card_of(first["state"], "c1")["version"])

    changed = copy.deepcopy(first["state"])
    changed["seq"] = first["seq"]
    card_of(changed, "c1")["participation"] = models.PARTICIPATION_EXCLUDED
    second = save(db_conn, changed)

    assert int(card_of(second["state"], "c1")["version"]) == v1 + 1
    assert card_of(second["state"], "c1")["participation"] == models.PARTICIPATION_EXCLUDED


def test_meta_display_change_keeps_version(db_conn):
    """meta.display 只影响展示比例，不是材料语义：不推进版本。"""
    cards = [mk_card("f1", kind="file", content="", meta={"display": {"ratio": 1.0}})]
    first = save(db_conn, mk_state(cards))
    v1 = int(card_of(first["state"], "f1")["version"])

    resized = copy.deepcopy(first["state"])
    resized["seq"] = first["seq"]
    card_of(resized, "f1")["meta"]["display"] = {"ratio": 2.0}
    second = save(db_conn, resized)

    assert int(card_of(second["state"], "f1")["version"]) == v1, "比例变化不推进材料版本"
    # 但显示约束照旧生效（保存层仍做归一化）
    card = card_of(second["state"], "f1")
    assert round(card["w"] / card["h"], 3) == 2.0


def test_new_card_initial_version_and_client_version(db_conn):
    """新卡片：缺 version 按 1；客户端明确给了更大 version 时照它落地。"""
    first = save(db_conn, mk_state([mk_card("c1")]))
    assert int(card_of(first["state"], "c1")["version"]) == 1

    grown = copy.deepcopy(first["state"])
    grown["seq"] = first["seq"]
    grown["cards"].append(mk_card("c2", content="新卡"))
    with_version = mk_card("c3", content="带版本的新卡")
    with_version["version"] = 7
    grown["cards"].append(with_version)
    second = save(db_conn, grown)

    assert int(card_of(second["state"], "c2")["version"]) == 1
    assert int(card_of(second["state"], "c3")["version"]) == 7


def test_deleted_card_bumps_version(db_conn):
    first = save(db_conn, mk_state(two_cards()))
    _seed_baseline(db_conn, first["state"])
    v1 = int(card_of(first["state"], "c1")["version"])

    removed = copy.deepcopy(first["state"])
    removed["seq"] = first["seq"]
    card_of(removed, "c1")["deleted"] = True
    second = save(db_conn, removed)

    assert int(card_of(second["state"], "c1")["version"]) == v1 + 1
    kinds = [item["kind"] for item in second["pending"]["expressions"]]
    assert kinds == ["note_deleted"]


def test_group_members_change_bumps_group_version(db_conn):
    groups = [
        {"id": "g1", "name": "甲组", "members": ["c1", "c2"], "ordered": False},
        {"id": "g2", "name": "乙组", "members": ["c3"], "ordered": False},
    ]
    cards = two_cards() + [mk_card("c3", content="第三张")]
    first = save(db_conn, mk_state(cards, groups=groups))
    g1 = int(group_of(first["state"], "g1")["version"])
    g2 = int(group_of(first["state"], "g2")["version"])

    moved = copy.deepcopy(first["state"])
    moved["seq"] = first["seq"]
    group_of(moved, "g1")["members"] = ["c1", "c2", "c3"]
    group_of(moved, "g2")["members"] = []
    second = save(db_conn, moved)

    assert int(group_of(second["state"], "g1")["version"]) == g1 + 1
    # 成员被搬空的组按 G3 自动消失（既有语义不变）
    assert [group["id"] for group in second["state"]["groups"]] == ["g1"]


def test_link_change_bumps_link_version(db_conn):
    links = [{"id": "l1", "src": "c1", "dst": "c2", "meaning": "支撑"}]
    first = save(db_conn, mk_state(two_cards(), links=links))
    l1 = int(link_of(first["state"], "l1")["version"])

    changed = copy.deepcopy(first["state"])
    changed["seq"] = first["seq"]
    link_of(changed, "l1")["meaning"] = "反对"
    second = save(db_conn, changed)

    assert int(link_of(second["state"], "l1")["version"]) == l1 + 1
    # 纯曲线变化不是语义变化
    bent = copy.deepcopy(second["state"])
    bent["seq"] = second["seq"]
    link_of(bent, "l1")["curve"] = {"type": "bezier", "points": [{"x": 1, "y": 2}]}
    third = save(db_conn, bent)
    assert int(link_of(third["state"], "l1")["version"]) == l1 + 1


def test_client_without_version_uses_saved_baseline(db_conn):
    """客户端不带 version：以数据库里上一份已保存板面为准，不退回 1。"""
    first = save(db_conn, mk_state(two_cards()))
    edited = copy.deepcopy(first["state"])
    edited["seq"] = first["seq"]
    card_of(edited, "c1")["content"] = "第一次改"
    second = save(db_conn, edited)
    v2 = int(card_of(second["state"], "c1")["version"])
    assert v2 == 2

    stripped = copy.deepcopy(second["state"])
    stripped["seq"] = second["seq"]
    for card in stripped["cards"]:
        card.pop("version", None)
    card_of(stripped, "c1")["content"] = "第二次改"
    third = save(db_conn, stripped)

    assert int(card_of(third["state"], "c1")["version"]) == v2 + 1


def test_cleared_process_cache_does_not_regress_versions(db_conn):
    """清空进程缓存（模拟进程重启 / 缓存淘汰）：版本由库恢复，不回退。"""
    first = save(db_conn, mk_state(two_cards()))
    edited = copy.deepcopy(first["state"])
    edited["seq"] = first["seq"]
    card_of(edited, "c1")["content"] = "改过"
    second = save(db_conn, edited)
    assert int(card_of(second["state"], "c1")["version"]) == 2

    board._BOARD_VERSIONS.clear()

    unchanged = copy.deepcopy(second["state"])
    unchanged["seq"] = second["seq"]
    third = save(db_conn, unchanged)
    assert int(card_of(third["state"], "c1")["version"]) == 2, "缓存清空后不得把版本退回 1"
    # 缓存应当由库恢复出同一份基线
    remembered = board._BOARD_VERSIONS[BOARD]
    assert remembered["cards"]["c1"][0] == 2

    board._BOARD_VERSIONS.clear()
    again = copy.deepcopy(third["state"])
    again["seq"] = third["seq"]
    card_of(again, "c1")["content"] = "再改一次"
    fourth = save(db_conn, again)
    assert int(card_of(fourth["state"], "c1")["version"]) == 3


def test_undo_restoring_history_snapshot_does_not_lower_versions(db_conn):
    """撤销 / 重做：恢复历史快照同样按「与上一份已保存板面比较」推进，不回退。"""
    first = save(db_conn, mk_state(two_cards()))
    original = copy.deepcopy(first["state"])

    edited = copy.deepcopy(first["state"])
    edited["seq"] = first["seq"]
    card_of(edited, "c1")["content"] = "改后的正文"
    second = save(db_conn, edited)
    v2 = int(card_of(second["state"], "c1")["version"])
    assert v2 == 2

    # 撤销 = 把历史快照（正文回到原样、version 仍是 1）再存一次
    undo = copy.deepcopy(original)
    undo["seq"] = second["seq"]
    third = save(db_conn, undo)
    v3 = int(card_of(third["state"], "c1")["version"])
    assert v3 == v2 + 1, "内容变了就推进，绝不因为快照里写着 1 就退回 1"

    # 重做 = 再存改后的正文：与上一份（已撤销）不同 → 再推进一次
    redo = copy.deepcopy(second["state"])
    redo["seq"] = third["seq"]
    fourth = save(db_conn, redo)
    assert int(card_of(fourth["state"], "c1")["version"]) == v3 + 1


def test_history_snapshot_read_never_pulls_baseline_back(db_conn):
    """读取更旧的历史快照不得把进程内版本基线拉回旧版。"""
    first = save(db_conn, mk_state(two_cards()))
    edited = copy.deepcopy(first["state"])
    edited["seq"] = first["seq"]
    card_of(edited, "c1")["content"] = "新版"
    second = save(db_conn, edited)
    newest = copy.deepcopy(board._BOARD_VERSIONS[BOARD])

    snapshots = board_store.list_board_states(db_conn, BOARD, limit=10)
    assert [snap["seq"] for snap in snapshots] == [second["seq"], first["seq"]]
    # list_board_states 走 models.loads 的观察者，这里只能确认基线没被拉旧
    assert board._BOARD_VERSIONS[BOARD]["seq"] == newest["seq"]
    assert board._BOARD_VERSIONS[BOARD]["cards"]["c1"][0] == newest["cards"]["c1"][0]


def test_legacy_card_migration_saves_once_and_keeps_versions(db_conn):
    """历史 code 卡：加载时迁移保存一次，第二次加载不再写，也不产生错误版本。"""
    board_store.ensure_board(db_conn, board_id=BOARD)
    legacy = {
        "boardId": BOARD,
        "seq": 0,
        "updatedAt": models.now_iso(),
        "cards": [
            {"id": "c1", "kind": "code", "content": "print(1)", "meta": {"language": "python"},
             "x": 0.0, "y": 0.0, "w": 240.0, "h": 120.0, "checked": True},
        ],
        "groups": [],
        "links": [],
        "selection": [],
    }
    db_conn.execute(
        "UPDATE board_states SET state = ? WHERE board_id = ?",
        (models.dumps(legacy), BOARD),
    )

    first = board_store.load_board(db_conn, BOARD)
    assert first["migratedFromSeq"] == 0
    assert first["seq"] == 1, "迁移只保存一次"
    assert int(board_store.saved_seq(db_conn, BOARD)) == 1
    migrated = card_of(first["state"], "c1")
    assert migrated["kind"] == "text"
    assert migrated["meta"]["doc"]
    assert int(migrated["version"]) >= 1

    second = board_store.load_board(db_conn, BOARD)
    assert second["migratedFromSeq"] is None, "迁移幂等：第二次加载不再写"
    assert int(second["seq"]) == 1

    # 迁移之后再保存一次（内容不变）不会误推进版本
    again = copy.deepcopy(second["state"])
    again["seq"] = second["seq"]
    third = save(db_conn, again)
    assert int(card_of(third["state"], "c1")["version"]) == int(migrated["version"])

    rows = db_conn.execute(
        "SELECT reason FROM board_state_snapshots WHERE board_id = ? ORDER BY seq", (BOARD,)
    ).fetchall()
    reasons = [row["reason"] for row in rows]
    assert reasons.count("text_card_migration") == 1, reasons


# --- A4：observe_board 开关不能跳过清洗 ------------------------------------


def test_loads_without_observer_still_sanitizes():
    """observe_board=False 只跳过观察者，**不跳过** sanitize_board_state。"""
    seen: list[dict] = []
    original = board._BOARD_VERSIONS.copy()
    board.models.set_board_state_observer(seen.append)
    try:
        raw = {
            "boardId": BOARD,
            "seq": 1,
            "cards": [{"id": "c1", "kind": "text", "content": "旧数据"}],  # 无 participation
            "groups": [],
            "links": [],
        }
        text = models.dumps(raw)
        default_loaded = models.loads(text, None)
        assert seen, "默认行为必须通知观察者"
        assert default_loaded["cards"][0]["participation"] == models.PARTICIPATION_EXCLUDED

        seen.clear()
        quiet = models.loads(text, None, observe_board=False)
        assert seen == [], "observe_board=False 不得通知观察者"
        assert quiet["cards"][0]["participation"] == models.PARTICIPATION_EXCLUDED, (
            "清洗必须照旧执行，不能变成裸 json.loads"
        )
        assert quiet["participationVersion"] == models.PARTICIPATION_VERSION
    finally:
        board.models.set_board_state_observer(board._remember_loaded_state)
        board._BOARD_VERSIONS.clear()
        board._BOARD_VERSIONS.update(original)


def test_previous_baseline_read_skips_observer_but_still_sanitizes(db_conn):
    """保存路径读上一份板面：不通知观察者（省掉全量签名），但清洗照旧执行。"""
    board_store.ensure_board(db_conn, board_id=BOARD)
    legacy_previous = {
        "boardId": BOARD,
        "seq": 0,
        "updatedAt": models.now_iso(),
        "cards": [
            {"id": "c1", "kind": "text", "content": "旧数据没有 participation",
             "x": 0.0, "y": 0.0, "w": 240.0, "h": 120.0, "checked": True},
            {"id": "f1", "kind": "file", "content": "", "meta": {"display": {"ratio": 0}},
             "x": 0.0, "y": 0.0, "w": 240.0, "h": 120.0},
        ],
        "groups": [],
        "links": [],
        "selection": [],
    }
    db_conn.execute(
        "UPDATE board_states SET state = ? WHERE board_id = ?",
        (models.dumps(legacy_previous), BOARD),
    )
    row = db_conn.execute(
        "SELECT seq, state FROM board_states WHERE board_id = ?", (BOARD,)
    ).fetchone()

    seen: list[dict] = []
    board.models.set_board_state_observer(seen.append)
    try:
        state, snapshot = board_store._previous_version_snapshot(db_conn, BOARD, row)
    finally:
        board.models.set_board_state_observer(board._remember_loaded_state)

    assert seen == [], "保存路径读上一份板面不得触发观察者"
    card = card_of(state, "c1")
    assert card["participation"] == models.PARTICIPATION_INCLUDED, "清洗必须照旧执行"
    assert state["participationVersion"] == models.PARTICIPATION_VERSION
    assert int(card["version"]) == 1
    assert snapshot["cards"]["c1"][0] == 1
    assert snapshot["groups"] == {} and snapshot["links"] == {}


def test_save_over_legacy_previous_does_not_fake_a_content_change(db_conn):
    """上一份是缺 meta.doc 的旧文字卡：迁移只改表示，不得假报一次内容变化。"""
    board_store.ensure_board(db_conn, board_id=BOARD)
    legacy_card = {
        "id": "c1", "kind": "text", "content": "旧注释正文",
        "x": 0.0, "y": 0.0, "w": 240.0, "h": 120.0, "checked": True,
    }
    legacy = {
        "boardId": BOARD, "seq": 0, "updatedAt": models.now_iso(),
        "cards": [legacy_card], "groups": [], "links": [], "selection": [],
    }
    db_conn.execute(
        "UPDATE board_states SET state = ? WHERE board_id = ?",
        (models.dumps(legacy), BOARD),
    )

    saved = save(db_conn, copy.deepcopy(legacy))
    card = card_of(saved["state"], "c1")
    assert card["kind"] == "text"
    assert card["meta"]["doc"], "保存层照旧补齐内容模型"
    assert int(card["version"]) == 1, "迁移不改变语义，不得推进版本"
    assert card["content"] == "旧注释正文", "迁移不改变正文"


def test_tool_cas_uses_database_baseline_not_process_cache(db_conn):
    """工具条件写入的版本基线是数据库，不是进程缓存。"""
    first = save(db_conn, mk_state(two_cards()))
    db_version = int(card_of(first["state"], "c1")["version"])
    # 往进程缓存里塞一个更高的版本（模拟缓存领先 / 被污染）
    board._BOARD_VERSIONS[BOARD] = {
        "cards": {"c1": (db_version + 5, "被污染的指纹")},
        "groups": {},
        "links": {},
        "seq": first["seq"],
    }

    saved = board_store.write_board_cas(
        db_conn,
        BOARD,
        expected_versions={"c1": db_version},
        mutate=lambda state: (state, {"after": {}}),
    )
    assert saved["ok"] is True, saved.get("conflicts")
    assert int(card_of(saved["state"], "c1")["version"]) == db_version


# --- A3 性能性质：每个对象每侧最多一次签名 --------------------------------


def test_one_signature_per_object_per_save(db_conn, monkeypatch):
    """一次保存里每个旧对象、每个新对象各最多算一次内容签名。"""
    counts = {"card": 0, "group": 0, "link": 0}
    originals = {
        name: getattr(board, name)
        for name in ("_card_signature", "_group_signature", "_link_signature")
    }

    def wrap(name, key):
        def counted(*args, **kwargs):
            counts[key] += 1
            return originals[name](*args, **kwargs)

        monkeypatch.setattr(board, name, counted)

    wrap("_card_signature", "card")
    wrap("_group_signature", "group")
    wrap("_link_signature", "link")

    cards = [mk_card(f"c{i}", content=f"正文{i}") for i in range(12)]
    groups = [{"id": "g1", "name": "甲", "members": ["c0", "c1", "c2"]}]
    links = [{"id": "l1", "src": "c0", "dst": "c1"}]
    first = save(db_conn, mk_state(cards, groups=groups, links=links))

    counts["card"] = counts["group"] = counts["link"] = 0
    moved = copy.deepcopy(first["state"])
    moved["seq"] = first["seq"]
    card_of(moved, "c0")["x"] += 10.0
    save(db_conn, moved)

    assert counts["card"] == 2 * 12, counts
    assert counts["group"] == 2 * 1, counts
    assert counts["link"] == 2 * 1, counts

    # 工具条件写入（CAS）同样只算两轮
    board._BOARD_VERSIONS.clear()
    card_id = "c0"
    # 读路径本身会经 models.loads 的观察者更新缓存（那是读取的成本，不算保存路径）；
    # 先读完版本再清零计数，只统计 write_board_cas 自己。
    version = int(card_of(board_store.current_state(db_conn, BOARD), card_id)["version"])
    counts["card"] = counts["group"] = counts["link"] = 0
    def mutate(state: dict):
        # 直接原地改：board.update_card 自己会走公开的 normalize_state（读路径），
        # 那部分签名不属于「保存路径」的成本。
        for card in state["cards"]:
            if card["id"] == card_id:
                card["content"] = "工具改"
                break
        return state, {"after": {}}

    saved = board_store.write_board_cas(
        db_conn,
        BOARD,
        expected_versions={card_id: version},
        mutate=mutate,
    )
    assert saved["ok"] is True
    assert counts["card"] == 2 * 12, counts
    assert counts["group"] == 2 * 1, counts
    assert counts["link"] == 2 * 1, counts


def test_version_cache_records_the_saved_versions(db_conn):
    """算完版本必须把**新版本**写回缓存快照（状态已是 5、缓存不能仍记 4）。"""
    first = save(db_conn, mk_state(two_cards()))
    edited = copy.deepcopy(first["state"])
    edited["seq"] = first["seq"]
    card_of(edited, "c1")["content"] = "改过"
    second = save(db_conn, edited)

    saved_versions = {card["id"]: int(card["version"]) for card in second["state"]["cards"]}
    cached = board._BOARD_VERSIONS[BOARD]
    assert cached["seq"] == second["seq"]
    for cid, version in saved_versions.items():
        assert cached["cards"][cid][0] == version, (cid, cached["cards"][cid], version)


# --- A5：缓存只在提交成功后更新 -------------------------------------------


def test_failed_snapshot_insert_does_not_pollute_cache(db_conn, monkeypatch):
    """写入失败（快照插入抛错）→ 库回滚、版本缓存不变。"""
    first = save(db_conn, mk_state(two_cards()))
    baseline = copy.deepcopy(board._BOARD_VERSIONS[BOARD])

    original_new_id = models.new_id

    def flaky(prefix):
        # board_store 先给快照要 id：这一次直接失败
        if prefix == "snap":
            raise RuntimeError("快照插入失败（测试注入）")
        return original_new_id(prefix)

    monkeypatch.setattr(models, "new_id", flaky)
    broken = copy.deepcopy(first["state"])
    broken["seq"] = first["seq"]
    card_of(broken, "c1")["content"] = "不该落库"
    with pytest.raises(RuntimeError):
        save(db_conn, broken)

    assert board._BOARD_VERSIONS[BOARD] == baseline, "写入失败不得污染版本缓存"
    assert int(board_store.saved_seq(db_conn, BOARD)) == first["seq"]
    current = board_store.current_state(db_conn, BOARD)
    assert card_of(current, "c1")["content"] == "第一张", "库里的内容必须没变"

    # 恢复正常后重来一次：版本按库里的基线推进，不跳号
    monkeypatch.setattr(models, "new_id", original_new_id)
    retry = copy.deepcopy(first["state"])
    retry["seq"] = first["seq"]
    card_of(retry, "c1")["content"] = "重试的正文"
    again = save(db_conn, retry)
    assert int(card_of(again["state"], "c1")["version"]) == 2


def test_outer_transaction_rollback_does_not_pollute_cache(db_conn):
    """外层事务回滚：save_board 的写入一起回滚，缓存也不能提前更新。"""
    from agent.storage.db import transaction

    first = save(db_conn, mk_state(two_cards()))
    baseline = copy.deepcopy(board._BOARD_VERSIONS[BOARD])

    attempt = copy.deepcopy(first["state"])
    attempt["seq"] = first["seq"]
    card_of(attempt, "c1")["content"] = "外层会回滚"
    with pytest.raises(RuntimeError):
        with transaction(db_conn):
            save(db_conn, attempt)
            raise RuntimeError("外层回滚（测试注入）")

    assert board._BOARD_VERSIONS[BOARD] == baseline, "外层回滚后缓存不得领先于库"
    assert int(board_store.saved_seq(db_conn, BOARD)) == first["seq"]
    assert card_of(board_store.current_state(db_conn, BOARD), "c1")["content"] == "第一张"


def test_outer_transaction_commit_keeps_state_and_recovers_cache(db_conn):
    """外层事务提交后再保存一次：版本仍由库恢复，不回退、不跳号。"""
    from agent.storage.db import transaction

    first = save(db_conn, mk_state(two_cards()))
    inside = copy.deepcopy(first["state"])
    inside["seq"] = first["seq"]
    card_of(inside, "c1")["content"] = "外层提交"
    with transaction(db_conn):
        second = save(db_conn, inside)
    assert int(board_store.saved_seq(db_conn, BOARD)) == second["seq"]
    board._BOARD_VERSIONS.clear()  # 内层没有确认提交，缓存可能没有这一版：由库恢复

    next_state = copy.deepcopy(second["state"])
    next_state["seq"] = second["seq"]
    card_of(next_state, "c1")["content"] = "再一次"
    third = save(db_conn, next_state)
    assert int(card_of(third["state"], "c1")["version"]) == 3


def test_tool_write_inside_outer_transaction_does_not_advance_cache(db_conn):
    """工具写入落在外层事务里：回滚后缓存与库都回到原样（内层无法确认提交不写缓存）。"""
    from agent.storage.db import transaction

    first = save(db_conn, mk_state(two_cards()))
    baseline = copy.deepcopy(board._BOARD_VERSIONS[BOARD])
    version = int(card_of(first["state"], "c1")["version"])

    def mutate(state: dict):
        card_of(state, "c1")["content"] = "外层会回滚的工具写入"
        return state, {"after": {}}

    with pytest.raises(RuntimeError):
        with transaction(db_conn):
            saved = board_store.write_board_cas(
                db_conn,
                BOARD,
                expected_versions={"c1": version},
                mutate=mutate,
            )
            assert saved["ok"] is True
            raise RuntimeError("外层回滚（测试注入）")

    assert board._BOARD_VERSIONS[BOARD] == baseline, "外层回滚后缓存不得领先于库"
    assert int(board_store.saved_seq(db_conn, BOARD)) == first["seq"]
    assert card_of(board_store.current_state(db_conn, BOARD), "c1")["content"] == "第一张"


def test_newer_historical_snapshot_never_overwrites_newer_baseline(db_conn):
    """缓存不接受更旧的 seq：把旧快照的指纹写进来不能覆盖较新的基线。"""
    first = save(db_conn, mk_state(two_cards()))
    board.remember_committed_state(
        first["state"], board._state_version_snapshot(first["state"]), seq=first["seq"]
    )
    newest = copy.deepcopy(board._BOARD_VERSIONS[BOARD])
    # 一个 seq 更小的状态（更旧）不得把基线拉回去
    board.remember_committed_state(
        {**first["state"], "seq": 0},
        board._state_version_snapshot({**first["state"], "seq": 0}),
        seq=0,
    )
    assert board._BOARD_VERSIONS[BOARD] == newest


# --- A7：工具条件写入 ------------------------------------------------------


def test_stale_tool_edit_is_rejected_and_writes_nothing(db_conn):
    first = save(db_conn, mk_state(two_cards()))
    before = copy.deepcopy(board._BOARD_VERSIONS[BOARD])
    seq_before = int(board_store.saved_seq(db_conn, BOARD))

    saved = board_store.write_board_cas(
        db_conn,
        BOARD,
        expected_versions={"c1": 999},
        mutate=lambda state: (board.update_card(state, "c1", {"content": "不该落地"}), {"after": {}}),
    )
    assert saved["ok"] is False and saved["conflict"] is True
    assert saved["code"] == "version_conflict"
    assert saved["conflicts"][0]["reason"] == "version_mismatch"
    assert int(board_store.saved_seq(db_conn, BOARD)) == seq_before
    assert board._BOARD_VERSIONS[BOARD] == before
    assert card_of(board_store.current_state(db_conn, BOARD), "c1")["content"] == "第一张"


def test_tool_mutation_compared_against_pre_mutation_baseline(db_conn):
    """mutate 原地改 state 也不能骗过版本比较（基线快照先算）。"""
    first = save(db_conn, mk_state(two_cards()))
    seq_before = int(board_store.saved_seq(db_conn, BOARD))
    version_before = int(card_of(first["state"], "c1")["version"])

    def mutate(state: dict):
        # 原地改再改回原值：最终内容与旧基线一致 → 版本不推进
        card = card_of(state, "c1")
        card["content"] = "中间态"
        card["content"] = "第一张"
        return state, {"after": {}}

    saved = board_store.write_board_cas(
        db_conn,
        BOARD,
        expected_versions={"c1": version_before},
        mutate=mutate,
    )
    assert saved["ok"] is True
    assert saved["seq"] == seq_before + 1
    assert int(card_of(saved["state"], "c1")["version"]) == version_before


def test_tool_mutation_that_changes_content_bumps_version(db_conn):
    first = save(db_conn, mk_state(two_cards()))
    version_before = int(card_of(first["state"], "c1")["version"])
    saved = board_store.write_board_cas(
        db_conn,
        BOARD,
        expected_versions={"c1": version_before},
        mutate=lambda state: (
            board.update_card(state, "c1", {"content": "工具改"}),
            {"after": {"card": "c1"}},
        ),
    )
    assert saved["ok"] is True
    assert int(card_of(saved["state"], "c1")["version"]) == version_before + 1
    assert card_of(saved["state"], "c1")["content"] == "工具改"
    assert saved["pending"]["expressions"], "工具写入后同样重算未提交改动"


# --- A6：未提交改动重算 ----------------------------------------------------


def _seed_baseline(conn, state: dict, *, board_id: str = BOARD) -> None:
    """写一条 status=succeeded 的提交行，作为 last_success_baseline 的真实基准。"""
    snapshot = submission.project_snapshot(state)
    conn.execute(
        "INSERT INTO board_submissions (id, board_id, seq, status, before_state, after_state,"
        " visible, expressions, baseline, delivery, content_hash, error, created_at,"
        " client_request_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            models.new_id("sub"),
            board_id,
            1,
            "succeeded",
            models.dumps(submission._empty_projection(first_submission=True)),
            models.dumps(snapshot),
            models.dumps(snapshot),
            models.dumps([{"kind": "note_added", "cardIds": ["c1"]}]),
            models.dumps({}),
            models.dumps({}),
            "",
            None,
            models.now_iso(),
            "",
        ),
    )


def _pending_shape(result: dict) -> dict:
    """pending 的可比形状：表达式 id 是每次重算新生成的随机 id，比较时去掉。"""
    return {
        "baselineSeq": result["baselineSeq"],
        "expressions": [
            {key: value for key, value in item.items() if key != "id"}
            for item in result["expressions"]
        ],
    }


def test_pending_without_baseline_matches_legacy_path(db_conn):
    """没有成功提交基准时：复用 payload 的重算与重新读库的重算完全一致。"""
    save(db_conn, mk_state(two_cards()))
    state = copy.deepcopy(board_store.current_state(db_conn, BOARD))
    state["seq"] = int(board_store.saved_seq(db_conn, BOARD))
    card_of(state, "c1")["x"] += 30.0

    saved = save(db_conn, state)
    legacy = submission.refresh_pending(db_conn, BOARD)

    assert saved["pending"]["baselineSeq"] is None
    assert _pending_shape(saved["pending"]) == _pending_shape(legacy)
    # 没有成功提交基准时 before 是空投影（既有语义）：两张卡都按「新增」表达
    assert [item["kind"] for item in saved["pending"]["expressions"]] == [
        "note_added",
        "note_added",
    ]


def test_pending_with_baseline_matches_legacy_path(db_conn):
    """有成功提交基准时：两条路径的 baselineSeq 与表达式顺序完全一致。"""
    first = save(db_conn, mk_state(two_cards()))
    _seed_baseline(db_conn, first["state"])

    state = copy.deepcopy(first["state"])
    state["seq"] = first["seq"]
    card_of(state, "c1")["content"] = "改过"
    card_of(state, "c2")["x"] += 20.0
    state["cards"].append(mk_card("c3", content="新增"))

    saved = save(db_conn, state)
    legacy = submission.refresh_pending(db_conn, BOARD)

    assert saved["pending"]["baselineSeq"] == 1
    assert _pending_shape(saved["pending"]) == _pending_shape(legacy)
    assert [item["kind"] for item in saved["pending"]["expressions"]] == [
        "note_added",
        "note_edited",
        "layout_only",
    ]
    stored = board_store.load_pending(db_conn, BOARD)
    assert _pending_shape(stored) == _pending_shape(saved["pending"])


def test_pending_reuses_payload_without_reloading_board(db_conn, monkeypatch):
    """保存路径不再为了重算 pending 重新 load_board（同一份 payload 直接用）。"""
    calls = {"n": 0}
    original = board_store.load_board

    def counted(*args, **kwargs):
        calls["n"] += 1
        return original(*args, **kwargs)

    monkeypatch.setattr(board_store, "load_board", counted)
    first = save(db_conn, mk_state(two_cards()))
    assert calls["n"] == 0
    edited = copy.deepcopy(first["state"])
    edited["seq"] = first["seq"]
    card_of(edited, "c1")["content"] = "改过"
    save(db_conn, edited)
    assert calls["n"] == 0

    # 兼容入口仍然「重新读库」
    submission.refresh_pending(db_conn, BOARD)
    assert calls["n"] == 1


def test_pending_falls_back_when_payload_is_stale(db_conn, monkeypatch):
    """已保存板面被更高 seq 改写后，旧 payload 不得覆盖更新的未提交状态。"""
    first = save(db_conn, mk_state(two_cards()))
    stale = copy.deepcopy(first["state"])
    stale["seq"] = first["seq"]
    card_of(stale, "c1")["content"] = "陈旧 payload"

    # 另一次写入把库推到更高的 seq
    newer = copy.deepcopy(first["state"])
    newer["seq"] = first["seq"]
    card_of(newer, "c2")["content"] = "更新的版本"
    second = save(db_conn, newer)
    assert second["seq"] == first["seq"] + 1

    calls = {"n": 0}
    original = board_store.load_board

    def counted(*args, **kwargs):
        calls["n"] += 1
        return original(*args, **kwargs)

    monkeypatch.setattr(board_store, "load_board", counted)
    result = submission.refresh_pending_from_state(db_conn, BOARD, stale)
    assert calls["n"] == 1, "陈旧 payload 必须回退到重新读库"
    assert _pending_shape(result) == _pending_shape(submission.refresh_pending(db_conn, BOARD))


def test_pending_failure_does_not_lose_the_save(db_conn, monkeypatch):
    """未提交重算失败：保存仍然成功，pending 降级为空列表 + error。"""
    first = save(db_conn, mk_state(two_cards()))

    def boom(*args, **kwargs):
        raise RuntimeError("重算炸了（测试注入）")

    monkeypatch.setattr(submission, "refresh_pending_from_state", boom)
    edited = copy.deepcopy(first["state"])
    edited["seq"] = first["seq"]
    card_of(edited, "c1")["content"] = "保存要成功"
    saved = save(db_conn, edited)

    assert saved["seq"] == first["seq"] + 1
    assert saved["pending"]["expressions"] == []
    assert saved["pending"]["baselineSeq"] is None
    assert "重算炸了" in saved["pending"]["error"]
    assert card_of(board_store.current_state(db_conn, BOARD), "c1")["content"] == "保存要成功"


# --- 两条安全门：过期工具编辑 / 未确认任务影响 ------------------------------


@pytest.fixture()
def client(db_conn: sqlite3.Connection, settings: Settings):
    app = create_app(settings, db_conn)
    app.state.ctx.credentials._kr = MemoryKeyring()
    with TestClient(app) as c:
        yield c


def _api_state(client: TestClient) -> dict:
    resp = client.get(f"/api/interactive/boards/{BOARD}/state")
    assert resp.status_code == 200, resp.text
    return resp.json()


def _api_save(client: TestClient, state: dict, **extra):
    return client.put(
        f"/api/interactive/boards/{BOARD}/state",
        json={"state": state, "reason": "test", **extra},
    )


def test_api_rejects_stale_state_version(client: TestClient):
    """普通保存的版本门仍然生效：旧 seq 一律不落库。"""
    cards = two_cards()
    first = _api_save(client, mk_state(cards))
    assert first.status_code == 200, first.text
    body = first.json()
    stale = copy.deepcopy(body["state"])
    stale["seq"] = body["seq"] - 1
    rejected = _api_save(client, stale)
    assert rejected.status_code == 409, rejected.text
    assert rejected.json()["detail"]["error"] == "stale_state"
    assert _api_state(client)["seq"] == body["seq"]


def test_api_save_returns_pending_from_payload(client: TestClient, db_conn):
    """HTTP 保存返回的 pending 与库里的未提交状态一致（A6 的重算没有走样）。"""
    cards = two_cards()
    first = _api_save(client, mk_state(cards))
    assert first.status_code == 200, first.text
    body = first.json()
    _seed_baseline(db_conn, body["state"])
    saved = copy.deepcopy(body["state"])
    saved["seq"] = body["seq"]
    card_of(saved, "c1")["content"] = "改过"
    second = _api_save(client, saved)
    assert second.status_code == 200, second.text
    payload = second.json()
    assert [item["kind"] for item in payload["pending"]["expressions"]] == ["note_edited"]
    assert payload["state"]["seq"] == payload["seq"]
    stored = _api_state(client)
    assert stored["seq"] == payload["seq"]
    assert card_of(stored["state"], "c1")["content"] == "改过"


def test_api_unconfirmed_task_impact_is_still_protected(client: TestClient, db_conn):
    """会改动执行中任务依赖材料、却没有影响确认的保存：仍然 409，且不落库。"""
    cards = [
        mk_card("m1", kind="file", content="材料一", meta={"name": "a.pdf"}),
        mk_card("m2", kind="file", content="材料二", meta={"name": "b.pdf"}),
        mk_card("n1", content="整理说明"),
    ]
    first = _api_save(client, mk_state(cards))
    assert first.status_code == 200, first.text
    seq_before = first.json()["seq"]

    created = client.post(f"/api/interactive/boards/{BOARD}/intents", json={"demo": True})
    assert created.status_code == 200, created.text
    listed = client.get(f"/api/interactive/boards/{BOARD}/intents").json()["intents"]
    combine = next(item for item in listed if item["title"].startswith("［演示］"))
    approved = client.post(f"/api/interactive/intents/{combine['id']}/approve", json={})
    assert approved.json()["ok"] is True

    state = copy.deepcopy(first.json()["state"])
    state["seq"] = seq_before
    card_of(state, "m1")["content"] = "材料一（替换版）"
    rejected = _api_save(client, state)
    assert rejected.status_code == 409, rejected.text
    assert rejected.json()["detail"]["error"] == "impact_confirmation_required"

    assert _api_state(client)["seq"] == seq_before, "被拒绝的保存不得写库"
    assert card_of(_api_state(client)["state"], "m1")["content"] == "材料一"
    assert int(board_store.saved_seq(db_conn, BOARD)) == seq_before
