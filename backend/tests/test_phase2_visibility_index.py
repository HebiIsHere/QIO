"""Phase 2：可见范围索引的等价性用例（读取侧去重，不改任何判定规则）。

做法：把**改动前的实现原样复制**到本文件里（_old_* 系列，只调用未被改动的
parse_link_endpoint / selectable_ids / group_by_id / card_is_included），再用固定种子
生成随机板面逐例比较：

- visible_links 的**顺序与内容**（同一个对象、同一个位置）；
- visible_group_ids 的内容；
- link_visible / link_endpoint_visible / group_is_visible 的真假值。

随机板面覆盖：已删除卡片 / 组、excluded 卡、缺 participation 的旧卡、file 卡、
legacy code/url 卡、hidden 卡、缺 id 的卡、组端点、悬空端点、非法端点、重复端点、
非字符串成员、空板与缺字段的板面。
"""

from __future__ import annotations

import random
import string

import pytest

from agent.interactive import models

# --- 改动前的实现（逐字复制，仅改名 + 打上 models. 前缀） -------------------


def _old_group_is_visible(state: dict, group: dict) -> bool:
    if not isinstance(group, dict) or group.get("deleted"):
        return False
    cards = {str(card.get("id")): card for card in state.get("cards", []) or [] if isinstance(card, dict)}
    return any(card_is_included_(cards.get(card_id, {})) for card_id in group.get("members", []) or [] if str(card_id) in cards)


def _old_visible_group_ids(state: dict) -> set[str]:
    return {
        str(group["id"])
        for group in state.get("groups", []) or []
        if isinstance(group, dict) and group.get("id") and _old_group_is_visible(state, group)
    }


def _old_link_endpoint_visible(state: dict, value: object) -> bool:
    parsed = models.parse_link_endpoint(value)
    if parsed is None:
        return False
    kind, endpoint_id = parsed
    if kind == "card":
        return endpoint_id in models.selectable_ids(state)
    group = models.group_by_id(state, endpoint_id)
    return group is not None and _old_group_is_visible(state, group)


def _old_link_visible(state: dict, link: dict) -> bool:
    if not isinstance(link, dict) or link.get("deleted"):
        return False
    return _old_link_endpoint_visible(state, link.get("src")) and _old_link_endpoint_visible(
        state, link.get("dst")
    )


def _old_visible_links(state: dict) -> list[dict]:
    return [link for link in state.get("links", []) or [] if _old_link_visible(state, link)]


def card_is_included_(card: dict) -> bool:
    """改动前的 card_is_included（模型里这个函数本轮没有动，复制一份保持自足）。"""
    return models.card_participation(card) == models.PARTICIPATION_INCLUDED


# --- 随机板面 --------------------------------------------------------------

KINDS = ("text", "file", "reply", "code", "url")
PARTICIPATIONS = ("included", "excluded", None, "bogus", "included")
SPICY = ("", " ", "has space", "x" * 300, "group:", "card:", "group:missing", "None", 0, None, 5)


def _random_state(rng: random.Random) -> dict:
    """随机板面。一半用例偏「正常板面」（可见链接足够多），一半故意塞脏数据。"""
    healthy = rng.random() < 0.5
    n_cards = rng.choice((0, 1, 3, 8, 20))
    n_groups = rng.choice((0, 1, 3, 8, 15))
    n_links = rng.choice((0, 1, 5, 12, 30))

    cards: list[dict] = []
    for index in range(n_cards):
        card: dict = {"id": f"c{index}" if rng.random() > 0.06 else None}
        card["kind"] = rng.choice(("text", "file", "reply") if healthy else KINDS)
        card["checked"] = True if healthy else rng.random() < 0.55
        if rng.random() < (0.04 if healthy else 0.20):
            card["deleted"] = True
        if rng.random() < (0.02 if healthy else 0.12):
            card["hidden"] = True
        if healthy:
            participation = "included" if rng.random() < 0.85 else rng.choice(PARTICIPATIONS)
        else:
            participation = rng.choice(PARTICIPATIONS)
        if participation is not None:
            card["participation"] = participation
        if card["kind"] == "file":
            card["meta"] = {"display": {"ratio": 1.5}}
        elif card["kind"] == "code":
            card["meta"] = {"language": "python"}
        if rng.random() < 0.06:
            card["meta"] = {"url": {"href": "https://example.test/x"}}
        if rng.random() < 0.04:
            card = "not-a-card"  # 非 dict 的脏数据
        cards.append(card)
    if rng.random() < (0.02 if healthy else 0.10):
        cards.append({"kind": "text", "participation": "included"})  # 缺 id 的卡（"None" 键）

    card_ids = [str(card.get("id")) if isinstance(card, dict) else "x" for card in cards]
    card_pool = card_ids or ["c_missing"]  # 空板面也要能生成悬空成员
    group_ids: list[str] = []
    groups: list[dict] = []
    for index in range(n_groups):
        group_id = f"g{index}" if rng.random() > (0.04 if healthy else 0.12) else rng.choice(
            group_ids or [f"g{index}"]
        )
        group_ids.append(group_id)
        members: list[object] = []
        for _ in range(rng.randint(0, 5)):
            roll = rng.random()
            if roll < (0.85 if healthy else 0.60):
                members.append(rng.choice(card_pool))
            elif roll < (0.92 if healthy else 0.78):
                members.append(rng.choice(card_pool) + "_dangling")
            elif roll < 0.90:
                members.append(rng.randint(0, 6))  # 非字符串成员：原实现按原样取值
            else:
                members.append(rng.choice(("None", None, "c0")))
        group: dict = {"id": group_id, "name": f"组{index}", "members": members}
        if rng.random() < (0.05 if healthy else 0.18):
            group["deleted"] = True
        if rng.random() < 0.05:
            group = "not-a-group"  # 非 dict 的脏数据
        groups.append(group)

    # 正常模式下用「真正可见的端点」当池子，保证可见链接 / 组端点判定被充分覆盖
    visible_cards: set[str] = set()
    visible_groups: set[str] = set()
    if healthy:
        provisional = {"cards": cards, "groups": groups, "links": []}
        try:
            visible_cards = models.selectable_ids(provisional)
            visible_groups = models.visible_group_ids(provisional)
        except Exception:  # noqa: BLE001 - 脏数据下可见集合可能抛错；退回纯随机
            healthy = False

    endpoints: list[object] = [
        *(f"c{i}" for i in range(max(n_cards, 4))),
        *(f"card:c{i}" for i in range(2)),
        *(f"group:{gid}" for gid in group_ids),
        "group:missing",
        "missing-card",
        *SPICY,
    ]
    healthy_endpoints: list[object] = [
        *sorted(str(cid) for cid in visible_cards if isinstance(cid, str)),
        *(f"group:{gid}" for gid in sorted(visible_groups)),
        "group:missing",
        "missing-card",
    ]

    links: list[object] = []
    for index in range(n_links):
        if healthy and rng.random() < 0.8:
            src = rng.choice(healthy_endpoints)
            dst = rng.choice(healthy_endpoints)
        else:
            src = rng.choice(endpoints)
            dst = rng.choice(endpoints)
        link: object = {"id": f"l{index}", "src": src, "dst": dst}
        roll = rng.random()
        if roll < 0.10:
            link["deleted"] = True
        elif roll < 0.16:
            link["src"] = ""
        elif roll < 0.21:
            link["dst"] = "has space"
        elif roll < 0.25:
            link["src"] = "x" * 300
        elif roll < 0.29:
            del link["dst"]
        elif roll < 0.33:
            link["src"] = "card:g0"
        elif roll < 0.36:
            link = rng.choice((None, 5, "junk"))  # 非 dict 的脏数据
        links.append(link)

    state: dict = {
        "cards": cards,
        "groups": groups,
        "links": links,
        "selection": [],
    }
    if rng.random() < 0.04:
        state["cards"] = None
    if rng.random() < 0.04:
        state["groups"] = None
    if rng.random() < 0.04:
        state["links"] = {"weird": True}  # 迭代出的是键而不是链接
    if rng.random() < 0.04:
        state.pop("links")
    return state


def _endpoint_probes(state: dict) -> list[object]:
    probes: list[object] = list(SPICY)
    for link in state.get("links", []) or []:
        if isinstance(link, dict):
            probes.append(link.get("src"))
            probes.append(link.get("dst"))
    for group in state.get("groups", []) or []:
        if isinstance(group, dict) and group.get("id"):
            probes.append(f"group:{group['id']}")
    probes.extend(f"c{i}" for i in range(6))
    probes.append("".join(string.ascii_letters[:5]))
    return probes


# --- 等价性 ----------------------------------------------------------------


def _outcome(function, *args) -> tuple:
    """调用结果（值或异常类型）：脏数据下两条实现可能都抛同一种错，也算等价。"""
    try:
        return ("value", function(*args))
    except Exception as exc:  # noqa: BLE001 - 这里就是要比较异常类型
        return ("raise", type(exc).__name__)


def _compare_state(state: dict, label: str) -> None:
    old_links = _outcome(_old_visible_links, state)
    new_links = _outcome(models.visible_links, state)
    assert new_links == old_links, label
    if old_links[0] == "value":
        # 顺序与对象都要一致（不是「内容相同的另一份」）
        assert [id(link) for link in new_links[1]] == [id(link) for link in old_links[1]], label

    assert _outcome(models.visible_group_ids, state) == _outcome(
        _old_visible_group_ids, state
    ), label

    for group in state.get("groups", []) or []:
        assert _outcome(models.group_is_visible, state, group) == _outcome(
            _old_group_is_visible, state, group
        ), (label, group)

    for link in state.get("links", []) or []:
        assert _outcome(models.link_visible, state, link) == _outcome(
            _old_link_visible, state, link
        ), (label, link)

    for value in _endpoint_probes(state):
        assert _outcome(models.link_endpoint_visible, state, value) == _outcome(
            _old_link_endpoint_visible, state, value
        ), (label, value)


def test_random_states_are_equivalent_to_previous_implementation():
    rng = random.Random(20261214)
    for case in range(200):
        _compare_state(_random_state(rng), f"case {case}")


@pytest.mark.parametrize(
    "state",
    [
        {},
        {"cards": [], "groups": [], "links": []},
        {"cards": None, "groups": None, "links": None},
        {"cards": [{"id": "c1", "kind": "text", "participation": "included", "deleted": True}]},
        {
            "cards": [{"id": "c1", "kind": "file"}],
            "groups": [{"id": "g1", "members": ["c1"]}],
            "links": [{"id": "l1", "src": "c1", "dst": "group:g1"}],
        },
        {
            "cards": [{"id": "c1", "kind": "text", "participation": "excluded"}],
            "groups": [{"id": "g1", "members": ["c1"]}],
            "links": [{"id": "l1", "src": "group:g1", "dst": "c1"}],
        },
    ],
)
def test_edge_states_are_equivalent(state):
    _compare_state(state, repr(state))


def test_duplicate_group_id_uses_first_live_group_for_endpoint_but_set_keeps_any():
    """同 id 的组：端点判定用**第一个未删除**的组；visible_group_ids 只要有一个可见就含它。"""
    state = {
        "cards": [
            {"id": "c_hidden", "kind": "text", "participation": "excluded"},
            {"id": "c_ok", "kind": "file"},
        ],
        # 第一个未删除的 g1：成员不可见 → 端点判定必须为 False
        "groups": [
            {"id": "g1", "members": ["c_hidden"]},
            {"id": "g1", "members": ["c_ok"]},
        ],
        "links": [{"id": "l1", "src": "group:g1", "dst": "c_ok"}],
    }
    assert models.link_endpoint_visible(state, "group:g1") is False
    assert _old_link_endpoint_visible(state, "group:g1") is False
    # 集合里仍然有 g1（第二个同名组可见）——与改动前一致
    assert "g1" in models.visible_group_ids(state)
    assert models.visible_group_ids(state) == _old_visible_group_ids(state)
    assert models.visible_links(state) == _old_visible_links(state)


def test_deleted_but_included_member_still_keeps_group_visible():
    """既有口径：组可见只看成员 included，**不看成员是否已删除**（本轮不许改）。"""
    state = {
        "cards": [{"id": "c1", "kind": "file", "deleted": True}],
        "groups": [{"id": "g1", "members": ["c1"]}],
        "links": [{"id": "l1", "src": "group:g1", "dst": "group:g1"}],
    }
    assert models.group_is_visible(state, state["groups"][0]) is True
    assert models.visible_group_ids(state) == {"g1"}
    # 但卡片端点不可见（卡片已删除）——两者本就不是同一条规则
    assert models.link_endpoint_visible(state, "c1") is False
    assert models.visible_links(state) == _old_visible_links(state)


def test_missing_card_id_stays_lazy():
    """缺 id 的旧卡：只有真正求卡片端点集合时才抛 KeyError（与逐条实现同一点）。"""
    broken = {
        "cards": [{"kind": "text", "participation": "included"}],  # 没有 id
        "groups": [{"id": "g1", "members": ["c1"]}],
        "links": [{"id": "l1", "src": "group:g1", "dst": "group:g1"}],
    }
    # 全是组端点：两条实现都不该去建 selectable_ids
    assert _old_link_endpoint_visible(broken, "group:g1") is False
    assert models.link_endpoint_visible(broken, "group:g1") is False
    assert models.visible_links(broken) == []

    # 一旦出现卡片端点，两条实现都在同一处抛 KeyError
    with pytest.raises(KeyError):
        _old_link_endpoint_visible(broken, "c1")
    with pytest.raises(KeyError):
        models.link_endpoint_visible(broken, "c1")


# --- 去重本身：一次调用只建一次索引 ----------------------------------------


def _heavy_state(n_cards: int = 1000, n_groups: int = 200, n_links: int = 520) -> dict:
    cards = [
        {
            "id": f"c{i}",
            "kind": "file" if i % 9 == 0 else "text",
            "participation": "included" if i % 3 else "excluded",
            "deleted": i % 17 == 0,
        }
        for i in range(n_cards)
    ]
    groups = [
        {"id": f"g{i}", "members": [f"c{(i * 3) % n_cards}", f"c{(i * 3 + 1) % n_cards}"]}
        for i in range(n_groups)
    ]
    links: list[dict] = []
    for i in range(n_links):
        if i % 5 == 0:
            links.append({"id": f"l{i}", "src": f"group:g{i % n_groups}", "dst": f"c{i % n_cards}"})
        else:
            links.append(
                {"id": f"l{i}", "src": f"c{i % n_cards}", "dst": f"c{(i * 7 + 1) % n_cards}"}
            )
    return {"cards": cards, "groups": groups, "links": links}


def _count_selectable(monkeypatch) -> dict:
    calls = {"n": 0}
    original = models.selectable_cards

    def counted(state):
        calls["n"] += 1
        return original(state)

    monkeypatch.setattr(models, "selectable_cards", counted)
    return calls


def test_visible_links_builds_the_card_set_once(monkeypatch):
    state = _heavy_state()
    calls = _count_selectable(monkeypatch)
    links = models.visible_links(state)
    assert calls["n"] == 1, "一次 visible_links 只该建一次可查看卡片集合（原实现是每条链接一次）"
    assert links == _old_visible_links(state)


def test_visible_group_ids_does_not_build_the_card_set(monkeypatch):
    state = _heavy_state()
    calls = _count_selectable(monkeypatch)
    ids = models.visible_group_ids(state)
    assert calls["n"] == 0, "组可见性只看成员的 included，不需要 selectable_ids"
    assert ids == _old_visible_group_ids(state)


def test_single_object_entry_points_build_at_most_one_index(monkeypatch):
    state = _heavy_state()
    calls = _count_selectable(monkeypatch)
    assert models.link_visible(state, state["links"][1]) is True
    assert calls["n"] == 1
    calls["n"] = 0
    assert models.link_endpoint_visible(state, "c1") is True
    assert calls["n"] == 1

