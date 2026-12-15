"""板面操作语义：卡片、选择、拖动、分组、顺序、关系链接（子智能体 A 负责实现）。

契约：docs/interactive-mode-contract.md §1.2 / §1.3 / §3。

本文件里的函数都是**纯函数**：输入板面状态，返回新的板面状态，不碰数据库、不碰网络。
前端同名函数 frontend/src/interactive/board.ts 与这里语义一致（同一批规则、同一批默认值）。

三条容易搞错、这里写死的语义：

1. **位置只影响显示**：普通移动 / 缩放不构成意图依据；组框位置由成员自动推导，用户不直接改。
2. **方向不解释成因果**：链接的 direction 只是用户写明的方向，meaning 是用户写的原话，
   系统不补写、不推断「谁支持谁 / 谁先谁后」。
3. **拖动期间只预演**：preview_drop 不产生任何状态变化，drop_card 才完成操作；
   中断拖动时调用方只要丢掉预演结果即可（状态本来就没动过）。

预演字段含义（签名见契约 §3，字段语义在此固定）：

- groupId：放下后卡片将落入的**已存在**的组；将与未分组卡片成组时组还不存在，给 None。
- index：在 groupId 里的插入位置（0 起）；不落入已有组时给 None。
- mergesWith：将要合并进来的对象 id —— 两个已有组合并时是**被并入**的那一组 id；
  与未分组卡片重叠成组时是那张**卡片** id；否则 None。
"""

from __future__ import annotations

import copy
import json
import re
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, Iterable, Mapping

from agent.interactive import models

#: 组框相对成员的留白（顶部留两行：组名一行 + 序号 / 成员一行，序号条不压住卡片）。
#: 位置只影响显示，不是意图依据。
GROUP_PAD_X = 16.0
GROUP_PAD_TOP = 58.0
GROUP_PAD_BOTTOM = 16.0

DEFAULT_CARD_W = 260.0
DEFAULT_CARD_H = 170.0
#: 新卡片默认按网格摆放：不互相压住（压住会让「点这张卡片」点到上面那张）
DEFAULT_CARD_GAP = 24.0
DEFAULT_CARD_ORIGIN = 60.0
DEFAULT_CARD_COLUMNS = 4
#: 复制卡片的偏移（故意叠一点，表示这是副本）
DUPLICATE_OFFSET = 32.0

#: update_card 允许改的字段（id / createdAt 不允许被覆盖）
_CARD_PATCH_KEYS = (
    "kind",
    "content",
    "meta",
    "x",
    "y",
    "w",
    "h",
    "checked",
    "hidden",
    "folded",
    "bookmarked",
    "deleted",
    # Phase 2：参与状态的唯一事实源（显式写入；checked / hidden 只做历史兼容）
    "participation",
)
_LINK_PATCH_KEYS = ("src", "dst", "direction", "meaning", "curve", "deleted")

#: 默认名判定同时认两种形态：新的「默认组名」与历史数据里的「组 N」（契约 §9.1）。
_DEFAULT_NAME_RE = re.compile(
    rf"^(?:{re.escape(models.DEFAULT_GROUP_NAME)}|{re.escape(models.LEGACY_GROUP_NAME_PREFIX)}\s*\d+)$"
)


# --- 小工具 ---------------------------------------------------------------


def _now() -> str:
    return models.now_iso()


def _as_float(value: Any, fallback: float) -> float:
    try:
        result = float(value)
    except (TypeError, ValueError):
        return float(fallback)
    if result != result or result in (float("inf"), float("-inf")):
        return float(fallback)
    return result


def _as_text(value: Any) -> str:
    return value if isinstance(value, str) else ""


def _dedupe(values: Iterable[Any]) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for value in values:
        key = str(value)
        if key in seen:
            continue
        seen.add(key)
        result.append(key)
    return result


def _version_of(record: dict) -> int:
    """对象版本：历史 state 没有 version 时按 1 读取（不批量回写）。"""
    try:
        value = int(record.get("version", 1))
    except (TypeError, ValueError):
        return 1
    return value if value >= 1 else 1


def _bump_version(record: dict) -> None:
    """对象实际被修改时版本 +1（查看 / 纯位置展示不写库时不调用）。"""
    record["version"] = _version_of(record) + 1


def _is_default_name(name: str) -> bool:
    """这个名字是不是系统默认名：同时认「默认组名」与历史「组 N」（契约 §9.1）。"""
    return bool(_DEFAULT_NAME_RE.match(str(name or "").strip()))


def _next_default_name(_taken: Iterable[str] = ()) -> str:
    """系统默认组名：固定返回「默认组名」，不再编号（契约 §9.1）。

    组身份按 id 区分，不依赖名称唯一性，默认名可以重复；
    _taken 只保留参数位，避免调用方改动，且不影响任何行为。
    """
    return models.default_group_name()


def _clamp_index(index: Any, size: int) -> int:
    if index is None:
        return size
    try:
        value = int(index)
    except (TypeError, ValueError):
        return size
    return max(0, min(size, value))


def _rect_overlap(a: tuple[float, float, float, float], b: tuple[float, float, float, float]) -> bool:
    """两个矩形是否有面积重叠（只碰到边不算重叠）。"""
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    return min(ax + aw, bx + bw) - max(ax, bx) > 0 and min(ay + ah, by + bh) - max(ay, by) > 0


def _point_in_rect(x: float, y: float, rect: tuple[float, float, float, float]) -> bool:
    rx, ry, rw, rh = rect
    return rx <= x <= rx + rw and ry <= y <= ry + rh


def card_rect(card: dict) -> tuple[float, float, float, float]:
    return (
        _as_float(card.get("x"), 0.0),
        _as_float(card.get("y"), 0.0),
        max(1.0, _as_float(card.get("w"), DEFAULT_CARD_W)),
        max(1.0, _as_float(card.get("h"), DEFAULT_CARD_H)),
    )


def group_frame(group: dict) -> tuple[float, float, float, float]:
    return (
        _as_float(group.get("x"), 0.0),
        _as_float(group.get("y"), 0.0),
        max(1.0, _as_float(group.get("w"), 1.0)),
        max(1.0, _as_float(group.get("h"), 1.0)),
    )


def group_by_id(state: dict, group_id: str) -> dict | None:
    for group in state.get("groups", []) or []:
        if group.get("id") == group_id and not group.get("deleted"):
            return group
    return None


def group_of_card(state: dict, card_id: str) -> dict | None:
    """卡片所属的组（G1 保证最多一个）。"""
    return models.group_of(state, card_id)


# --- 归一化：契约 §1.2 的 G1..G8 -------------------------------------------


def _normalize_card(raw: dict, stamp: str) -> dict:
    card = dict(raw)
    kind = card.get("kind")
    if kind not in models.CARD_KINDS:
        kind = "text"
    card["kind"] = kind
    card["id"] = str(card.get("id") or models.new_id("c"))
    card["content"] = _as_text(card.get("content"))
    meta = card.get("meta")
    card["meta"] = dict(meta) if isinstance(meta, dict) else {}
    for key, fallback in (("x", 0.0), ("y", 0.0), ("w", DEFAULT_CARD_W), ("h", DEFAULT_CARD_H)):
        card[key] = _as_float(card.get(key), fallback)
    card["w"] = max(1.0, card["w"])
    card["h"] = max(1.0, card["h"])
    for key in ("checked", "hidden", "folded", "bookmarked", "deleted"):
        card[key] = bool(card.get(key, False))
    card["createdAt"] = _as_text(card.get("createdAt")) or stamp
    card["updatedAt"] = _as_text(card.get("updatedAt")) or card["createdAt"]
    card["version"] = _version_of(card)
    # Phase 2：participation 是唯一事实源；旧数据缺字段时按旧 checked / hidden 推导一次。
    card["participation"] = models.card_participation(card)
    # 图片比例：只收敛合法 display；非法 / 未知 / 非图片文件卡直接丢弃（不写 0/NaN/猜值）。
    models.apply_card_display(card)
    # G6 明确隐藏与勾选互斥（F4：结果卡的勾选与文字卡同一套语义，
    # 勾选=允许 QIO 查看、许可持续有效；hidden 仍然强制取消许可）。
    if card["hidden"]:
        card["checked"] = False
    return card


def _reflow_group(group: dict, cards: dict[str, dict]) -> None:
    """组框跟着成员走：位置 / 大小只影响显示，不是意图依据。"""
    members = [cards[cid] for cid in group["members"] if cid in cards]
    if not members:
        return
    left = min(card["x"] for card in members) - GROUP_PAD_X
    top = min(card["y"] for card in members) - GROUP_PAD_TOP
    right = max(card["x"] + card["w"] for card in members) + GROUP_PAD_X
    bottom = max(card["y"] + card["h"] for card in members) + GROUP_PAD_BOTTOM
    group["x"] = left
    group["y"] = top
    group["w"] = max(1.0, right - left)
    group["h"] = max(1.0, bottom - top)


def _normalize_group(
    raw: dict,
    *,
    claimed: set[str],
    cards: dict[str, dict],
    taken_names: set[str],
    stamp: str,
) -> dict | None:
    if raw.get("deleted"):
        return None
    members: list[str] = []
    for card_id in raw.get("members") or []:
        key = str(card_id)
        card = cards.get(key)
        # G1 一张卡只属于一个组；G5 已删除的卡片不进组
        if key in claimed or card is None or card["deleted"]:
            continue
        claimed.add(key)
        members.append(key)
    # G3 成员全被移除或删除的组自动消失（不存在空组）
    if not members:
        return None
    group = dict(raw)
    group["id"] = str(group.get("id") or models.new_id("g"))
    name = _as_text(group.get("name")).strip()
    if not name:
        name = _next_default_name(taken_names)
        group["defaultName"] = True
    group["name"] = name
    # 历史「组 N」不被批量覆盖：defaultName 按存储值保留，缺失时才按名字形态推断（契约 §9.1）
    if not isinstance(group.get("defaultName"), bool):
        group["defaultName"] = _is_default_name(name)
    group["ordered"] = bool(group.get("ordered", False))
    group["members"] = members
    group["deleted"] = False
    group["createdAt"] = _as_text(group.get("createdAt")) or stamp
    group["updatedAt"] = _as_text(group.get("updatedAt")) or group["createdAt"]
    group["version"] = _version_of(group)
    _reflow_group(group, cards)
    return group


def _normalize_link(
    raw: dict,
    live: set[str],
    live_groups: set[str],
    visible_groups: set[str],
    stamp: str,
) -> dict | None:
    """G4：端点必须存在且未删除；卡片端点为裸 id，组端点为 group:<id>。

    组端点是 Phase 2 新增：组必须存在、未删除（G3 保证有成员）。
    非法 / 不存在的端点整条丢弃，不留下"半条链接"。
    """
    if raw.get("deleted"):
        return None
    src = models.normalize_link_endpoint(raw.get("src"))
    dst = models.normalize_link_endpoint(raw.get("dst"))
    if not src or not dst or src == dst:
        return None
    if not _endpoint_exists(src, live, live_groups) or not _endpoint_exists(dst, live, live_groups):
        return None
    # 组端点还要求「至少一名 included 成员」：不可见组不能通过连线泄露存在与名称。
    for endpoint in (src, dst):
        parsed = models.parse_link_endpoint(endpoint)
        if parsed is not None and parsed[0] == "group" and parsed[1] not in visible_groups:
            return None
    link = dict(raw)
    link["id"] = str(link.get("id") or models.new_id("l"))
    link["src"] = src
    link["dst"] = dst
    link["direction"] = bool(link.get("direction", False))
    link["meaning"] = _as_text(link.get("meaning"))
    link["curve"] = models.normalize_curve(link.get("curve"))
    link["deleted"] = False
    link["createdAt"] = _as_text(link.get("createdAt")) or stamp
    link["updatedAt"] = _as_text(link.get("updatedAt")) or link["createdAt"]
    link["version"] = _version_of(link)
    return link


def _endpoint_exists(endpoint: str, live_cards: set[str], live_groups: set[str]) -> bool:
    parsed = models.parse_link_endpoint(endpoint)
    if parsed is None:
        return False
    kind, endpoint_id = parsed
    return endpoint_id in (live_groups if kind == "group" else live_cards)


def normalize_state(state: dict) -> dict:
    """落实契约 §1.2 的全部不变式（G1..G8），并按**进程内基线**推进对象版本。

    这是读取路径的公共入口，语义与 Phase 1 完全一致：

        result = _normalize_state_data(state)
        _apply_authoritative_versions(result)   # 用进程缓存推断基线
        _remember_state(result)                 # 更新进程缓存
        return result

    保存路径 / 工具条件写入**不走这里**：它们以数据库里上一份已保存板面为显式
    基线（_normalize_state_data + _apply_versions_from_snapshots），不再依赖进程
    缓存推断版本，也不会因为一次读取就顺带重算全量语义指纹。

    工具编辑（board_tools 的写工具）调用的是下面这些公开编辑函数（board.update_card
    等），它们内部仍然会进到这里。为了让「一次未提交 / 会回滚的编辑」不提前污染
    全局版本缓存，工具条件写入会把 mutate 包在 isolated_version_context 里：此时
    「推断基线」固定为数据库里已保存板面，且不再写全局缓存（R2）。
    """
    result = _normalize_state_data(state)
    # 服务端权威推进 card / group / link 版本（纯布局不改语义版本）。
    _apply_authoritative_versions(result)
    _remember_state(result)
    return result


def _normalize_state_data(state: dict) -> dict:
    """落实契约 §1.2 的全部不变式（G1..G8），返回**新**状态（不原地改）。

    Phase 2 追加：

    - 每张卡都带 participation（唯一事实源；旧数据按 checked / hidden 迁移一次）；
    - 组端点链接使用 group:<id>，归一化 / 校验与卡片端点同一套；
    - file 图片卡的 meta.display 只保留合法比例，并约束 w/h。

    **纯结构整理**：不推进对象版本、不读写进程缓存。版本由调用方按显式基线
    推进（保存路径见 board_store，读取路径见 normalize_state）。
    """
    source = state if isinstance(state, dict) else {}
    stamp = _now()

    # --- 卡片：补默认值 + G6 / G7，并按 id 去重（同 id 只保留第一张） ---
    cards: list[dict] = []
    by_id: dict[str, dict] = {}
    for raw in source.get("cards") or []:
        if not isinstance(raw, dict):
            continue
        card = _normalize_card(raw, stamp)
        if card["id"] in by_id:
            continue
        by_id[card["id"]] = card
        cards.append(card)
    live = {cid for cid, card in by_id.items() if not card["deleted"]}

    # --- 组：G1 / G2 / G3 / G5，组名与组框 ---
    groups: list[dict] = []
    claimed: set[str] = set()
    taken_names: set[str] = set()
    for raw in source.get("groups") or []:
        if not isinstance(raw, dict):
            continue
        group = _normalize_group(raw, claimed=claimed, cards=by_id, taken_names=taken_names, stamp=stamp)
        if group is None:
            continue
        taken_names.add(group["name"])
        groups.append(group)

    # --- 链接：G4 / G5，同一对端点只保留一条（端点已归一化） ---
    live_groups = {group["id"] for group in groups}
    visible_groups = models.visible_group_ids({"cards": cards, "groups": groups})
    links: list[dict] = []
    seen_pairs: set[frozenset[str]] = set()
    for raw in source.get("links") or []:
        if not isinstance(raw, dict):
            continue
        link = _normalize_link(raw, live, live_groups, visible_groups, stamp)
        if link is None:
            continue
        pair = frozenset((link["src"], link["dst"]))
        if pair in seen_pairs:
            continue
        seen_pairs.add(pair)
        links.append(link)

    # --- G8 选择只含存在且未删除的卡片 ---
    selection = [cid for cid in _dedupe(source.get("selection") or []) if cid in live]

    marker = source.get("participationVersion")
    if isinstance(marker, bool) or not isinstance(marker, int) or marker < 1:
        marker = models.PARTICIPATION_VERSION
    result = {
        "boardId": _as_text(source.get("boardId")) or models.DEFAULT_BOARD_ID,
        "seq": int(_as_float(source.get("seq"), 0)),
        "updatedAt": _as_text(source.get("updatedAt")) or stamp,
        "cards": cards,
        "groups": groups,
        "links": links,
        "selection": selection,
        "participationVersion": marker,
    }
    return result


# --- 服务端权威对象版本（Phase 2） -----------------------------------------

#: 记住最近读到的板面语义指纹（按 boardId 有界保存）。值形如：
#: {"cards": {id: (version, signature)}, "groups": ..., "links": ...}。
#: 它让「客户端没有带 version / 普通保存」也能由服务端权威推进版本。
_MAX_REMEMBERED_BOARDS = 32
_BOARD_VERSIONS: dict[str, dict[str, Any]] = {}


@dataclass
class _VersionContext:
    """一次工具条件写入期间的**局部**版本基线（R2）。

    工具编辑走公开编辑函数（board.update_card 等），它们内部会反复调用
    normalize_state()。读路径语义是「用进程缓存推断基线 + 更新进程缓存」，直接套用
    到工具写入里就会在 write_board_cas 提交之前（甚至外层事务回滚之后）提前推进
    全局 _BOARD_VERSIONS。这个上下文把基线固定成**数据库里已保存板面**的语义快照，
    并把写缓存的副作用限制在本次调用内：退出（含异常退出）即丢弃。
    """

    board_id: str
    baseline: dict[str, Any]
    seq: int
    released: bool = False


_version_contexts: ContextVar[tuple[_VersionContext, ...]] = ContextVar(
    "qio_board_version_contexts", default=()
)


def _copy_version_snapshot(snapshot: Mapping[str, Any] | None) -> dict[str, Any]:
    """复制一份语义版本快照：每层容器都新建（元组不可变，可以共享）。"""
    copied: dict[str, Any] = {"cards": {}, "groups": {}, "links": {}}
    if not isinstance(snapshot, Mapping):
        return copied
    for key in ("cards", "groups", "links"):
        known = snapshot.get(key)
        if isinstance(known, Mapping):
            copied[key] = dict(known)
    return copied


def _active_version_context(board_id: str) -> _VersionContext | None:
    """当前调用正处在「同一块板面」的隔离上下文里吗；不是则返回 None。"""
    if not board_id:
        return None
    for context in reversed(_version_contexts.get() or ()):
        if not context.released and context.board_id == board_id:
            return context
    return None


@contextmanager
def isolated_version_context(
    board_id: str, previous_snapshot: Mapping[str, Any] | None, *, seq: int = 0
):
    """在**本次工具条件写入**期间使用独立的版本计算上下文（R2 / 方案一）。

    - 初始基线是数据库里已保存板面的语义快照（write_board_cas 已算好）；
    - 上下文内多次内部 normalize_state 复用这份基线，不提前推进全局缓存；
    - 只对当前 board_id 生效：别的板面的缓存写入照旧；
    - 支持嵌套（内层退出后恢复外层），异常退出自动丢弃，退出后不泄漏局部状态。
    """
    context = _VersionContext(
        board_id=str(board_id or ""),
        baseline=_copy_version_snapshot(previous_snapshot),
        seq=int(seq or 0),
    )
    current = _version_contexts.get()
    token = _version_contexts.set(
        tuple(item for item in (current or ()) if not item.released) + (context,)
    )
    try:
        yield context
    finally:
        context.released = True
        _version_contexts.reset(token)


def _semantic_meta(meta: Any) -> Any:
    """材料语义只取 meta，但排除纯展示字段（图片比例不改变材料语义版本）。"""
    if not isinstance(meta, dict):
        return {}
    return {str(key): value for key, value in meta.items() if key != "display"}


def _card_signature(card: dict) -> str:
    payload = {
        "kind": card.get("kind"),
        "content": str(card.get("content") or ""),
        "meta": _semantic_meta(card.get("meta")),
        "participation": models.card_participation(card),
        "deleted": bool(card.get("deleted", False)),
    }
    return json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)


def _group_signature(group: dict) -> str:
    payload = {
        "name": str(group.get("name") or ""),
        "ordered": bool(group.get("ordered", False)),
        "members": [str(item) for item in group.get("members", []) or []],
        "deleted": bool(group.get("deleted", False)),
    }
    return json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def _link_signature(link: dict) -> str:
    payload = {
        "src": models.normalize_link_endpoint(link.get("src")),
        "dst": models.normalize_link_endpoint(link.get("dst")),
        "direction": bool(link.get("direction", False)),
        "meaning": str(link.get("meaning") or ""),
        "curve": models.normalize_curve(link.get("curve")),
        "deleted": bool(link.get("deleted", False)),
    }
    return json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def _state_version_snapshot(state: dict) -> dict[str, Any]:
    snapshot: dict[str, Any] = {"cards": {}, "groups": {}, "links": {}}
    for card in state.get("cards", []) or []:
        if isinstance(card, dict) and card.get("id"):
            snapshot["cards"][str(card["id"])] = (_version_of(card), _card_signature(card))
    for group in state.get("groups", []) or []:
        if isinstance(group, dict) and group.get("id"):
            snapshot["groups"][str(group["id"])] = (_version_of(group), _group_signature(group))
    for link in state.get("links", []) or []:
        if isinstance(link, dict) and link.get("id"):
            snapshot["links"][str(link["id"])] = (_version_of(link), _link_signature(link))
    return snapshot


#: 参与版本推进的三类对象及其语义签名函数（顺序与 _state_version_snapshot 一致）。
_VERSION_TRACKED: tuple[tuple[str, Any], ...] = (
    ("cards", _card_signature),
    ("groups", _group_signature),
    ("links", _link_signature),
)


def _is_stale_remember(board_id: str, seq: int) -> bool:
    """这份状态比已记住的版本更旧吗（读取历史快照 / 撤销时不许把基线拉回旧版）。"""
    existing = _BOARD_VERSIONS.get(board_id)
    return existing is not None and seq < int(existing.get("seq") or 0)


def _remember_snapshot(board_id: str, seq: int, snapshot: Mapping[str, Any]) -> None:
    """把**已经算好的**版本快照写进进程缓存（有界；不比已知版本更旧）。

    与 _remember_state 的区别只是「签名已经算过」：保存路径用它在提交成功后
    写入最终版本，避免为同一份状态再算一轮全量语义指纹。
    """
    if not board_id:
        return
    if _active_version_context(board_id) is not None:
        # 工具条件写入的隔离上下文里不发布：提交成功之后由调用方显式发布（R2）。
        return
    if _is_stale_remember(board_id, seq):
        return
    if board_id not in _BOARD_VERSIONS and len(_BOARD_VERSIONS) >= _MAX_REMEMBERED_BOARDS:
        # 有界：丢最早记住的板面（单机常用板面很少，不影响正确性；缺失时退化为源版本）。
        _BOARD_VERSIONS.pop(next(iter(_BOARD_VERSIONS)))
    stored = dict(snapshot)
    stored["seq"] = seq
    _BOARD_VERSIONS[board_id] = stored


def _remember_state(state: dict) -> None:
    """记录一份板面状态的语义版本指纹（读取与保存都调用；有界，不无限增长）。

    只接受**不比已知版本更旧**的状态：读取历史快照 / 撤销时不能把版本基线拉回旧版。
    """
    if not isinstance(state, dict):
        return
    board_id = _as_text(state.get("boardId"))
    if not board_id:
        return
    if _active_version_context(board_id) is not None:
        # 隔离上下文内不发布：提前返回，连语义指纹都不用算（不给工具编辑加签名成本）。
        return
    seq = int(_as_float(state.get("seq"), 0))
    if _is_stale_remember(board_id, seq):
        return
    _remember_snapshot(board_id, seq, _state_version_snapshot(state))


def remember_committed_state(
    state: dict, snapshot: Mapping[str, Any] | None = None, *, seq: int | None = None
) -> None:
    """**持久化真正提交成功之后**才调用：把这一版的语义指纹写进进程缓存。

    Phase 2 / A5 的唯一缓存写入口（保存路径）：

    - 写入失败、快照插入失败、外层事务回滚都不会走到这里，缓存不会被污染；
    - 数据库里的上一份已保存板面始终是权威基线，这里只是把**已落盘**的那一版
      记成下一次比较的起点；
    - 仍然遵守「不比已知版本更旧」的既有规则与有界缓存上限；
    - snapshot 传入事先算好的 `_state_version_snapshot(state)`，省掉一轮全量签名，
      且其中的版本是**推进后**的最终版本（不会出现「状态已是 5、缓存仍记 4」）。
    """
    if not isinstance(state, dict):
        return
    board_id = _as_text(state.get("boardId"))
    if not board_id:
        return
    target_seq = int(_as_float(state.get("seq"), 0)) if seq is None else int(seq)
    if snapshot is None:
        _remember_state(state)
        return
    _remember_snapshot(board_id, target_seq, snapshot)


def _apply_authoritative_versions(state: dict) -> None:
    """进程内基线：没有显式上一版时（纯函数 / 工具读路径）的版本推进。"""
    board_id = _as_text(state.get("boardId"))
    if not board_id:
        return
    context = _active_version_context(board_id)
    if context is not None:
        # 隔离上下文内固定用数据库里的已保存快照做基线，且不推进全局缓存。
        _apply_versions_from_snapshots(state, context.baseline)
        return
    previous = _BOARD_VERSIONS.get(board_id)
    if previous:
        _apply_versions(state, previous)


def apply_versions_from_previous(next_state: dict, previous_state: dict | None) -> None:
    """服务端权威版本推进（兼容入口；board_store 保存路径已改用显式快照）。

    previous_state 是数据库里**上一份已保存板面**（已做文字迁移与归一化）；
    这样即使客户端没带 version、或进程刚刚重启，也不会把版本退回 1。
    没有上一版（新板面）时按基线规则：沿用入参 version（缺失按 1）。
    """
    if not isinstance(next_state, dict):
        return
    previous_snapshot: Mapping[str, Any] = {}
    if isinstance(previous_state, dict) and previous_state:
        previous_snapshot = _state_version_snapshot(previous_state)
    next_snapshot = _apply_versions_from_snapshots(next_state, previous_snapshot)
    board_id = _as_text(next_state.get("boardId"))
    if board_id:
        _remember_snapshot(board_id, int(_as_float(next_state.get("seq"), 0)), next_snapshot)


def _remember_loaded_state(state: dict) -> None:
    """models.loads 的观察者：读取到的板面状态成为下一次保存的版本基线。"""
    _remember_state(state)


def _apply_versions(state: dict, known: dict[str, Any]) -> None:
    """按上一版语义指纹推进对象版本（纯布局不改版本）。"""
    if not known:
        return
    _apply_versions_from_snapshots(state, known)


def _apply_versions_from_snapshots(
    next_state: dict,
    previous_snapshot: Mapping[str, Any] | None,
    next_snapshot: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """按「上一版语义指纹快照」推进对象版本，一次保存里每个对象只算一次签名。

    语义与 _apply_versions 完全一致：

    - 旧对象签名相同 → 沿用旧 version；
    - 旧对象签名不同 → max(1, old + 1)；
    - 新对象（上一版没有这个 id）/ 缺失 id / 异常数据 → _version_of(item)
      （历史数据缺 version 按 1，与 _apply_versions 的 entry 缺失分支一致）；
    - previous_snapshot 为空（新板面 / 首次保存）→ 全部走 _version_of。

    next_snapshot 是事先算好的 `_state_version_snapshot(next_state)`：函数直接复用它
    给的签名，于是「每个新对象最多算一次内容签名」。算完把**新版本**写回
    next_snapshot，调用方随后用它更新进程缓存，缓存里记的就是最终版本。
    """
    if not isinstance(next_state, dict):
        return next_snapshot if isinstance(next_snapshot, dict) else {"cards": {}, "groups": {}, "links": {}}
    snapshot = next_snapshot if isinstance(next_snapshot, dict) else _state_version_snapshot(next_state)
    known: Mapping[str, Any] = previous_snapshot if isinstance(previous_snapshot, Mapping) else {}
    for key, signature in _VERSION_TRACKED:
        target = snapshot.get(key)
        if not isinstance(target, dict):
            target = {}
            snapshot[key] = target
        known_objects = known.get(key)
        if not isinstance(known_objects, Mapping):
            known_objects = {}
        for item in next_state.get(key, []) or []:
            if not isinstance(item, dict) or not item.get("id"):
                continue
            object_id = str(item["id"])
            entry = target.get(object_id)
            if isinstance(entry, (tuple, list)) and len(entry) == 2:
                # 复用 next_snapshot 里已经算好的语义签名
                current_signature = entry[1]
            else:
                current_signature = signature(item)
            base = known_objects.get(object_id)
            if isinstance(base, (tuple, list)) and len(base) == 2:
                base_version, previous_signature = base
                if current_signature == previous_signature:
                    version = base_version
                else:
                    version = max(1, int(base_version) + 1)
            else:
                version = _version_of(item)
            item["version"] = version
            target[object_id] = (version, current_signature)
    return snapshot


# --- 卡片：添加 / 编辑 / 删除 / 复制 ---------------------------------------


def empty_state(board_id: str) -> dict:
    return models.empty_state(board_id)


def add_card(state: dict, kind: str, content: str = "", **fields: Any) -> dict:
    """添加一张卡片。位置默认错开摆放（位置只影响显示，不构成意图依据）。"""
    if kind not in models.CARD_KINDS:
        return normalize_state(state)
    work = normalize_state(state)
    live_count = len([card for card in work["cards"] if not card["deleted"]])
    column = live_count % DEFAULT_CARD_COLUMNS
    row = (live_count // DEFAULT_CARD_COLUMNS) % 8
    default_x = DEFAULT_CARD_ORIGIN + column * (DEFAULT_CARD_W + DEFAULT_CARD_GAP)
    default_y = DEFAULT_CARD_ORIGIN + row * (DEFAULT_CARD_H + DEFAULT_CARD_GAP)
    card = models.new_card(kind, content)
    card["x"] = _as_float(fields.get("x"), default_x)
    card["y"] = _as_float(fields.get("y"), default_y)
    card["w"] = max(1.0, _as_float(fields.get("w"), DEFAULT_CARD_W))
    card["h"] = max(1.0, _as_float(fields.get("h"), DEFAULT_CARD_H))
    for key in _CARD_PATCH_KEYS:
        if key in fields and key not in ("x", "y", "w", "h"):
            card[key] = fields[key]
    work["cards"].append(card)
    work["updatedAt"] = _now()
    return normalize_state(work)


def update_card(state: dict, card_id: str, patch: dict) -> dict:
    work = normalize_state(state)
    card = models.card_by_id(work, card_id)
    if card is None:
        return work
    changed = False
    for key in _CARD_PATCH_KEYS:
        if key not in patch:
            continue
        value = patch[key]
        if key in ("x", "y", "w", "h"):
            value = _as_float(value, card[key])
            if key in ("w", "h"):
                value = max(1.0, value)
        elif key == "meta":
            value = dict(value) if isinstance(value, dict) else {}
        elif key in ("checked", "hidden", "folded", "bookmarked", "deleted"):
            value = bool(value)
        elif key == "participation":
            value = str(value)
            if value not in models.PARTICIPATION_VALUES:
                continue
        elif key == "content":
            value = _as_text(value)
        if card.get(key) == value and not (key == "participation" and card.get("participation") != value):
            continue
        card[key] = value
        changed = True
        # Phase 2：checked / hidden 只做历史兼容写入口；真正决定范围的是 participation。
        if key == "checked":
            card["participation"] = (
                models.PARTICIPATION_INCLUDED if value else models.PARTICIPATION_EXCLUDED
            )
            if value:
                card["hidden"] = False
        elif key == "hidden" and value:
            card["participation"] = models.PARTICIPATION_EXCLUDED
        elif key == "participation":
            if value == models.PARTICIPATION_INCLUDED:
                card["hidden"] = False
                if card.get("kind") in models.CHECKABLE_KINDS:
                    card["checked"] = True
            elif card.get("kind") in models.CHECKABLE_KINDS:
                card["checked"] = False
    if changed:
        # 比例约束在 meta / w / h 改变后统一收敛（纯布局，不改语义版本）。
        models.apply_card_display(card)
        _bump_version(card)
        card["updatedAt"] = _now()
        work["updatedAt"] = _now()
    return normalize_state(work)


def remove_card(state: dict, card_id: str) -> dict:
    """删除 = 撤回当前材料或关系（卡片保留 deleted 标记，可被撤销恢复）。"""
    return update_card(state, card_id, {"deleted": True})


def duplicate_card(state: dict, card_id: str) -> dict:
    """复制一张卡片：新 id、位置错开、勾选重置（副本是新材料，要重新确认）。"""
    work = normalize_state(state)
    source_card = models.card_by_id(work, card_id)
    if source_card is None or source_card["deleted"]:
        return work
    stamp = _now()
    copy_card = dict(source_card)
    copy_card["meta"] = copy.deepcopy(source_card["meta"])
    copy_card["id"] = models.new_id("c")
    copy_card["x"] = source_card["x"] + DUPLICATE_OFFSET
    copy_card["y"] = source_card["y"] + DUPLICATE_OFFSET
    copy_card["checked"] = False
    copy_card["hidden"] = False
    copy_card["deleted"] = False
    copy_card["createdAt"] = stamp
    copy_card["updatedAt"] = stamp
    copy_card["version"] = 1
    work["cards"].append(copy_card)
    # 副本留在原来的组里，紧跟原卡片
    group = models.group_of(work, card_id)
    if group is not None:
        group["members"].insert(group["members"].index(card_id) + 1, copy_card["id"])
        group["updatedAt"] = stamp
    work["updatedAt"] = stamp
    return normalize_state(work)


# --- 分组与顺序 -----------------------------------------------------------


def create_group(state: dict, card_ids: Iterable[str], name: str = "") -> dict:
    """把若干卡片组成一个新组（普通组，默认名或用户给的名字）。

    已在别的组里的卡片会先离开原来的组（G1）；组里没有活卡片时不建组（G3）。
    这是「显式分组」入口；拖动重叠自动成组走 drop_card。
    """
    work = normalize_state(state)
    members: list[str] = []
    for card_id in _dedupe(card_ids or []):
        card = models.card_by_id(work, card_id)
        if card is None or card["deleted"]:
            continue
        members.append(card_id)
    if not members:
        return work
    stamp = _now()
    member_set = set(members)
    for group in work["groups"]:
        if any(cid in member_set for cid in group["members"]):
            group["members"] = [cid for cid in group["members"] if cid not in member_set]
            _bump_version(group)
            group["updatedAt"] = stamp
    # 先让被搬空的组消失，再取默认名（避免新组拿到一个刚刚空掉的旧组名）
    work = normalize_state(work)
    cleaned = _as_text(name).strip()
    group = models.new_group(
        cleaned or _next_default_name(item["name"] for item in work["groups"]),
        default_name=(not cleaned) or _is_default_name(cleaned),
    )
    group["members"] = members
    group["createdAt"] = stamp
    group["updatedAt"] = stamp
    work["groups"].append(group)
    work["updatedAt"] = stamp
    return normalize_state(work)


def join_group(state: dict, card_id: str, group_id: str, index: int | None = None) -> dict:
    """把卡片加入组（会先离开原来的组）。有序组里 index 决定序号；组名不变。"""
    work = normalize_state(state)
    card = models.card_by_id(work, card_id)
    target = group_by_id(work, group_id)
    if card is None or card["deleted"] or target is None:
        return work
    stamp = _now()
    changed = False
    for group in work["groups"]:
        if group["id"] != group_id and card_id in group["members"]:
            group["members"].remove(card_id)
            _bump_version(group)
            group["updatedAt"] = stamp
            changed = True
    members = target["members"]
    original = list(members)
    if card_id in members:
        members.remove(card_id)
    members.insert(_clamp_index(index, len(members)), card_id)
    if members != original:
        _bump_version(target)
        changed = True
    if changed:
        target["updatedAt"] = stamp
        work["updatedAt"] = stamp
    return normalize_state(work)


def remove_from_group(state: dict, card_id: str) -> dict:
    """把卡片移出组（自由摆放，位置不变）。组空了会自动消失（G3）。"""
    work = normalize_state(state)
    stamp = _now()
    changed = False
    for group in work["groups"]:
        if card_id in group["members"]:
            group["members"].remove(card_id)
            _bump_version(group)
            group["updatedAt"] = stamp
            changed = True
    if changed:
        work["updatedAt"] = stamp
    return normalize_state(work)


def dissolve_group(state: dict, group_id: str) -> dict:
    """解除组：成员全部恢复自由摆放，卡片本身不动。

    以**组本身**为端点的连线随之删除（组已不存在）；成员卡片之间的连线保留。
    """
    work = normalize_state(state)
    group = group_by_id(work, group_id)
    if group is None:
        return work
    group["members"] = []
    group["deleted"] = True
    _bump_version(group)
    endpoint = models.GROUP_ENDPOINT_PREFIX + str(group_id)
    work["links"] = [
        link
        for link in work.get("links", []) or []
        if endpoint not in (models.normalize_link_endpoint(link.get("src")), models.normalize_link_endpoint(link.get("dst")))
    ]
    work["updatedAt"] = _now()
    return normalize_state(work)


def rename_group(state: dict, group_id: str, name: str) -> dict:
    """改组名。输入即用；留空 / 取消改名不改动任何东西 —— 组仍然成立并保留原来的名字

    （本来就是默认名的组继续保留「默认组名」，契约 §9.1 / §8.2）。
    名字是不是系统默认名由名字本身决定（保留默认名也能提交）。
    """
    work = normalize_state(state)
    group = group_by_id(work, group_id)
    if group is None:
        return work
    cleaned = _as_text(name).strip()
    if not cleaned or cleaned == group["name"]:
        return work
    group["name"] = cleaned
    group["defaultName"] = _is_default_name(cleaned)
    _bump_version(group)
    group["updatedAt"] = _now()
    work["updatedAt"] = _now()
    return normalize_state(work)


def set_group_ordered(state: dict, group_id: str, ordered: bool) -> dict:
    """有序 / 普通切换。普通组的自由摆放不表示先后；设为有往后列表顺序即序号。"""
    work = normalize_state(state)
    group = group_by_id(work, group_id)
    if group is None:
        return work
    if group["ordered"] == bool(ordered):
        return work
    group["ordered"] = bool(ordered)
    _bump_version(group)
    group["updatedAt"] = _now()
    work["updatedAt"] = _now()
    return normalize_state(work)


def move_within_group(state: dict, group_id: str, card_id: str, index: int) -> dict:
    """组内顺序调整：把成员移到 index（越界收敛到两端）。"""
    work = normalize_state(state)
    group = group_by_id(work, group_id)
    if group is None or card_id not in group["members"]:
        return work
    members = group["members"]
    original = list(members)
    members.remove(card_id)
    members.insert(_clamp_index(index, len(members)), card_id)
    if members != original:
        _bump_version(group)
        group["updatedAt"] = _now()
        work["updatedAt"] = _now()
    return normalize_state(work)


def merge_groups(state: dict, source_group_id: str, target_group_id: str, insert_index: int | None = None) -> dict:
    """合并两个组：目标组保留 id 但换成系统默认名「默认组名」（原组不再独立保留）。

    契约 §9.1：合并等所有系统命名路径统一用「默认组名」；组身份仍按 id。

    - 被拖入组的成员**连续插入**目标位置；
    - 两个有序组 → 仍是有序，各自内部顺序保留，统一编号；
    - 有序组与普通组合并 → 普通组（取消序号），用户可重新设为有序。
    """
    work = normalize_state(state)
    source = group_by_id(work, source_group_id)
    target = group_by_id(work, target_group_id)
    if source is None or target is None or source["id"] == target["id"]:
        return work
    moved = [cid for cid in source["members"]]
    if not moved:
        return work
    index = _clamp_index(insert_index, len(target["members"]))
    target["members"][index:index] = moved
    target["ordered"] = bool(source["ordered"]) and bool(target["ordered"])
    target["name"] = _next_default_name([group["name"] for group in work["groups"] if group["id"] != source["id"]])
    target["defaultName"] = True
    _bump_version(target)
    target["updatedAt"] = _now()
    source["deleted"] = True
    work["updatedAt"] = _now()
    return normalize_state(work)


# --- 关系链接 -------------------------------------------------------------


def add_link(state: dict, src: str, dst: str, direction: bool = False, meaning: str = "") -> dict:
    """建立关系：方向与含义都由用户写明，系统不解释成因果 / 支持 / 执行顺序。

    同一对端点只保留一条（G4）：重复建立时更新已有那条的方向与含义。
    """
    work = normalize_state(state)
    src_norm = models.normalize_link_endpoint(src)
    dst_norm = models.normalize_link_endpoint(dst)
    if not src_norm or not dst_norm or src_norm == dst_norm:
        return work
    live = models.live_card_ids(work)
    groups = models.live_group_ids(work)
    visible_groups = models.visible_group_ids(work)
    if not _endpoint_exists(src_norm, live, groups) or not _endpoint_exists(dst_norm, live, groups):
        return work
    for endpoint in (src_norm, dst_norm):
        parsed = models.parse_link_endpoint(endpoint)
        if parsed is not None and parsed[0] == "group" and parsed[1] not in visible_groups:
            return work
    src, dst = src_norm, dst_norm
    stamp = _now()
    pair = frozenset((src, dst))
    existing = next((link for link in work["links"] if frozenset((link["src"], link["dst"])) == pair), None)
    if existing is not None:
        changed = existing["direction"] != bool(direction) or existing["meaning"] != _as_text(meaning)
        existing["direction"] = bool(direction)
        existing["meaning"] = _as_text(meaning)
        if changed:
            _bump_version(existing)
        existing["updatedAt"] = stamp
    else:
        work["links"].append(models.new_link(src, dst, direction=bool(direction), meaning=_as_text(meaning)))
    work["updatedAt"] = stamp
    return normalize_state(work)


def update_link(state: dict, link_id: str, patch: dict) -> dict:
    work = normalize_state(state)
    link = next((item for item in work["links"] if item["id"] == link_id), None)
    if link is None:
        return work
    changed = False
    for key in _LINK_PATCH_KEYS:
        if key not in patch:
            continue
        value = patch[key]
        if key in ("direction", "deleted"):
            value = bool(value)
        elif key == "meaning":
            value = _as_text(value)
        elif key == "curve":
            value = models.normalize_curve(value)
        elif key in ("src", "dst"):
            value = models.normalize_link_endpoint(value)
            if not value:
                return work
            live = models.live_card_ids(work)
            groups = models.live_group_ids(work)
            visible_groups = models.visible_group_ids(work)
            if not _endpoint_exists(value, live, groups):
                return work
            parsed = models.parse_link_endpoint(value)
            if parsed is not None and parsed[0] == "group" and parsed[1] not in visible_groups:
                return work
        if link.get(key) == value:
            continue
        link[key] = value
        changed = True
    if changed:
        src_norm = models.normalize_link_endpoint(link.get("src"))
        dst_norm = models.normalize_link_endpoint(link.get("dst"))
        if not src_norm or not dst_norm or src_norm == dst_norm:
            return work
        link["src"] = src_norm
        link["dst"] = dst_norm
        _bump_version(link)
        link["updatedAt"] = _now()
        work["updatedAt"] = _now()
    return normalize_state(work)


def remove_link(state: dict, link_id: str) -> dict:
    """删除关系 = 撤回这条关联，不表示否定两端内容。"""
    return update_link(state, link_id, {"deleted": True})


# --- 选择 / 勾选 / 隐藏 / 折叠 / 书签 / 搜索 --------------------------------


def set_selection(state: dict, card_ids: Iterable[str]) -> dict:
    work = normalize_state(state)
    work["selection"] = _dedupe(card_ids or [])
    work["updatedAt"] = _now()
    return normalize_state(work)


def select_in_rect(state: dict, rect: dict, additive: bool = False) -> dict:
    """区域选择：与矩形有面积重叠的卡片。additive=true 时并入当前选择。"""
    work = normalize_state(state)
    x = _as_float((rect or {}).get("x"), 0.0)
    y = _as_float((rect or {}).get("y"), 0.0)
    w = _as_float((rect or {}).get("w"), 0.0)
    h = _as_float((rect or {}).get("h"), 0.0)
    area = (min(x, x + w), min(y, y + h), abs(w), abs(h))
    hit = [card["id"] for card in work["cards"] if not card["deleted"] and _rect_overlap(card_rect(card), area)]
    work["selection"] = _dedupe((work["selection"] if additive else []) + hit)
    work["updatedAt"] = _now()
    return normalize_state(work)


def set_checked(state: dict, card_id: str, checked: bool) -> dict:
    """勾选只对文字注释有意义（材料没有勾选框，reply 不参与）。

    勾选与明确隐藏互斥：勾上等于回到讨论范围，所以会取消隐藏。
    """
    work = normalize_state(state)
    card = models.card_by_id(work, card_id)
    if card is None or card["deleted"] or card["kind"] not in models.CHECKABLE_KINDS:
        return work
    value = bool(checked)
    wanted = models.PARTICIPATION_INCLUDED if value else models.PARTICIPATION_EXCLUDED
    if card.get("participation") == wanted and card["checked"] == value and not (value and card["hidden"]):
        return work
    card["checked"] = value
    # Phase 2：旧写入口同步参与状态，保证迁移后的数据不会出现「勾选与范围相反」。
    card["participation"] = wanted
    if value:
        card["hidden"] = False
    _bump_version(card)
    card["updatedAt"] = _now()
    work["updatedAt"] = _now()
    return normalize_state(work)


def set_hidden(state: dict, card_id: str, hidden: bool) -> dict:
    """明确隐藏 = 退出讨论范围；取消隐藏不等于重新参与。"""
    work = normalize_state(state)
    card = models.card_by_id(work, card_id)
    value = bool(hidden)
    if card is None or card["deleted"] or (card["hidden"] == value and not (value and models.card_is_included(card))):
        return work
    card["hidden"] = value
    if value:
        card["checked"] = False
        card["participation"] = models.PARTICIPATION_EXCLUDED
    _bump_version(card)
    card["updatedAt"] = _now()
    work["updatedAt"] = _now()
    return normalize_state(work)


def set_participation(state: dict, card_id: str, included: bool) -> dict:
    """显式设置参与状态（Phase 2 唯一事实源）。

    - included：进入讨论范围；文字卡 / 结果卡同时把历史兼容的 checked 置 true；
    - excluded：退出讨论范围（不是删除，也不隐藏卡片本身）。
    """
    work = normalize_state(state)
    card = models.card_by_id(work, card_id)
    if card is None or card["deleted"]:
        return work
    wanted = models.PARTICIPATION_INCLUDED if included else models.PARTICIPATION_EXCLUDED
    if card.get("participation") == wanted:
        return work
    card["participation"] = wanted
    if wanted == models.PARTICIPATION_INCLUDED:
        card["hidden"] = False
        if card.get("kind") in models.CHECKABLE_KINDS:
            card["checked"] = True
    elif card.get("kind") in models.CHECKABLE_KINDS:
        card["checked"] = False
    card["updatedAt"] = _now()
    work["updatedAt"] = _now()
    return normalize_state(work)


# --- 三态参与入口（#08 / #54：显示并参与 / 显示但不参与 / 隐藏且不参与）------

#: 三态的唯一取值（界面标签与后端授权共用一个映射，不各自解释 participation）。
ACCESS_INCLUDED = "included"              # 显示并参与
ACCESS_DISPLAYED = "displayed_excluded"   # 显示但不参与
ACCESS_HIDDEN = "hidden_excluded"         # 隐藏且不参与
ACCESS_STATES = (ACCESS_INCLUDED, ACCESS_DISPLAYED, ACCESS_HIDDEN)


def card_access_state(card: dict) -> str:
    """一张卡当前的三态（#08/#54）。

    唯一事实源仍是 models.card_participation（hidden 优先）：本函数只做三态映射，
    不复制可见性判定，供界面标签与后端授权检查共用同一口径。
    """
    if not isinstance(card, dict):
        return ACCESS_HIDDEN
    if card.get("hidden", False):
        return ACCESS_HIDDEN
    if models.card_participation(card) == models.PARTICIPATION_INCLUDED:
        return ACCESS_INCLUDED
    return ACCESS_DISPLAYED


def set_card_access_state(state: dict, card_id: str, access_state: str) -> dict:
    """按三态设置一张卡（预览 / 选择 / 框选 / 提交都不走这里，只有用户显式选择才改）。

    - included（显示并参与）：hidden=false、participation=included；
    - displayed_excluded（显示但不参与）：hidden=false、participation=excluded；
    - hidden_excluded（隐藏且不参与）：hidden=true（participation 必为 excluded）。

    「恢复隐藏」只能映射到 displayed_excluded 这一支：旧实现里恢复隐藏若沿用
    原 participation 会悄悄回到参与（扩大读取范围），本函数从入口上杜绝。
    非法取值不改状态（不猜）。
    """
    if access_state not in ACCESS_STATES:
        return normalize_state(state)
    work = normalize_state(state)
    card = models.card_by_id(work, card_id)
    if card is None or card.get("deleted", False):
        return work
    if access_state == ACCESS_INCLUDED:
        return set_participation(work, card_id, True)
    if access_state == ACCESS_DISPLAYED:
        if card.get("hidden", False):
            work = set_hidden(work, card_id, False)
        return set_participation(work, card_id, False)
    return set_hidden(work, card_id, True)


def set_folded(state: dict, card_id: str, folded: bool) -> dict:
    """折叠只改变显示，不影响任何含义。"""
    work = normalize_state(state)
    card = models.card_by_id(work, card_id)
    if card is None or card["deleted"] or card["folded"] == bool(folded):
        return work
    card["folded"] = bool(folded)
    _bump_version(card)
    card["updatedAt"] = _now()
    work["updatedAt"] = _now()
    return normalize_state(work)


def set_bookmark(state: dict, card_id: str, bookmarked: bool) -> dict:
    """书签只提高查找优先级，不产生意图。"""
    work = normalize_state(state)
    card = models.card_by_id(work, card_id)
    if card is None or card["deleted"] or card["bookmarked"] == bool(bookmarked):
        return work
    card["bookmarked"] = bool(bookmarked)
    _bump_version(card)
    card["updatedAt"] = _now()
    work["updatedAt"] = _now()
    return normalize_state(work)


def search_cards(state: dict, query: str) -> list[str]:
    """板内局部搜索：只查用户自己的板面（**不是交给 QIO，也不受勾选限制**）。

    命中的卡片 id 按「书签优先，其次板面顺序」返回。
    """
    work = normalize_state(state)
    text = _as_text(query).strip().lower()
    if not text:
        return []
    hits: list[tuple[int, int, str]] = []
    for index, card in enumerate(work["cards"]):
        if card["deleted"]:
            continue
        haystack: list[str] = [card["content"]]
        for value in (card.get("meta") or {}).values():
            if isinstance(value, str):
                haystack.append(value)
            elif isinstance(value, (int, float, bool)):
                haystack.append(str(value))
            elif isinstance(value, (list, tuple)):
                haystack.extend(str(item) for item in value)
        if any(text in part.lower() for part in haystack):
            hits.append((0 if card["bookmarked"] else 1, index, card["id"]))
    hits.sort()
    return [card_id for _, _, card_id in hits]


# --- 拖动：预演与放下 ------------------------------------------------------


def _group_at_point(state: dict, x: float, y: float) -> dict | None:
    """落点所在的组；多个组框重叠时取面积最小的那个（最具体）。"""
    candidates: list[tuple[float, int, dict]] = []
    for index, group in enumerate(state.get("groups", []) or []):
        if group.get("deleted") or not group.get("members"):
            continue
        if _point_in_rect(x, y, group_frame(group)):
            rect = group_frame(group)
            candidates.append((rect[2] * rect[3], index, group))
    if not candidates:
        return None
    candidates.sort(key=lambda item: (item[0], item[1]))
    return candidates[0][2]


def _insert_index(state: dict, group: dict, exclude_card_id: str | None, x: float, y: float) -> int:
    """按落点算插入位置：数一数有几个成员的**中心**排在落点之前（阅读顺序 y,x）。

    排除正在拖动的卡片自己，这样「未移动 → 同一位置」不会把自己算进去。
    """
    others = [cid for cid in group["members"] if cid != exclude_card_id]
    centers: list[tuple[float, float]] = []
    for card_id in others:
        card = models.card_by_id(state, card_id)
        if card is None:
            continue
        centers.append((card["y"] + card["h"] / 2.0, card["x"] + card["w"] / 2.0))
    centers.sort()
    point = (y, x)
    return sum(1 for center in centers if center <= point)


#: 自动成组要求的最小重叠比例（占较小矩形面积），与前端 board.ts 的 MERGE_MIN_AREA_RATIO 一致
MERGE_MIN_AREA_RATIO = 0.25
#: 是否要求中心覆盖（落点在目标里，或目标中心在被拖动矩形里），与前端 MERGE_REQUIRE_CENTER_COVER 一致
MERGE_REQUIRE_CENTER_COVER = True


def _rect_overlap_ratio(a: tuple[float, float, float, float], b: tuple[float, float, float, float]) -> float:
    """重叠面积占**较小矩形**面积的比例（0..1；无重叠为 0）。"""
    aw, ah = max(0.0, a[2]), max(0.0, a[3])
    bw, bh = max(0.0, b[2]), max(0.0, b[3])
    base = min(aw * ah, bw * bh)
    if base <= 0:
        return 0.0
    overlap_w = min(a[0] + aw, b[0] + bw) - max(a[0], b[0])
    overlap_h = min(a[1] + ah, b[1] + bh) - max(a[1], b[1])
    if overlap_w <= 0 or overlap_h <= 0:
        return 0.0
    return (overlap_w * overlap_h) / base


def _point_in_rect(px: float, py: float, rect: tuple[float, float, float, float]) -> bool:
    return rect[0] <= px <= rect[0] + rect[2] and rect[1] <= py <= rect[1] + rect[3]


def _rect_center_covered(
    dragged: tuple[float, float, float, float], target: tuple[float, float, float, float]
) -> bool:
    """落点在目标矩形里，或目标中心在被拖动矩形里 —— 任一成立即算「明确重叠」。"""
    if _point_in_rect(dragged[0], dragged[1], target):
        return True
    return _point_in_rect(target[0] + target[2] / 2, target[1] + target[3] / 2, dragged)


def _overlapping_free_cards(state: dict, card_id: str, x: float, y: float) -> list[dict]:
    """与**落点矩形**明确重叠的、未分组的活卡片（自动成组候选，按重叠比例降序）。

    矩形按**落点**算：拖动预演时卡片还没有真的移动过去。

    只认「明确重叠」：重叠面积达到 MERGE_MIN_AREA_RATIO，且中心覆盖。
    边框相碰、只有一条细缝、只是靠近 —— 都不算（与前端同一套判据，
    避免「前端提示不成组、服务端却建了组」这种前后端语义分叉）。
    """
    card = models.card_by_id(state, card_id)
    if card is None:
        return []
    rect = (x, y, max(1.0, _as_float(card.get("w"), DEFAULT_CARD_W)), max(1.0, _as_float(card.get("h"), DEFAULT_CARD_H)))
    scored: list[tuple[float, int, dict]] = []
    for index, other in enumerate(state.get("cards", []) or []):
        if other["id"] == card_id or other.get("deleted"):
            continue
        if models.group_of(state, other["id"]) is not None:
            continue
        other_rect = card_rect(other)
        ratio = _rect_overlap_ratio(rect, other_rect)
        if ratio < MERGE_MIN_AREA_RATIO:
            continue
        if MERGE_REQUIRE_CENTER_COVER and not _rect_center_covered(rect, other_rect):
            continue
        scored.append((ratio, index, other))
    # 重叠比例降序；比例相同按原始顺序，保证结果稳定（只认一张最明确的目标）
    scored.sort(key=lambda item: (-item[0], item[1]))
    return [item[2] for item in scored]


def _resolve_drop(state: dict, card_id: str, x: float, y: float) -> dict:
    target = _group_at_point(state, x, y)
    current = models.group_of(state, card_id)
    if target is not None:
        index = _insert_index(state, target, card_id, x, y)
        merges = current["id"] if current is not None and current["id"] != target["id"] else None
        return {"target": target, "index": index, "mergesWith": merges, "partners": []}
    partners = _overlapping_free_cards(state, card_id, x, y)
    return {
        "target": None,
        "index": None,
        "mergesWith": partners[0]["id"] if partners else None,
        "partners": partners,
    }


def preview_drop(state: dict, card_id: str, x: float, y: float) -> dict:
    """拖动期间显示将要加入的组或插入位置 —— **不改状态**。"""
    work = normalize_state(state)
    card = models.card_by_id(work, card_id)
    if card is None or card["deleted"]:
        return {"groupId": None, "index": None, "mergesWith": None}
    resolved = _resolve_drop(work, card_id, _as_float(x, 0.0), _as_float(y, 0.0))
    target = resolved["target"]
    return {
        "groupId": target["id"] if target is not None else None,
        "index": resolved["index"],
        "mergesWith": resolved["mergesWith"],
    }


def drop_card(state: dict, card_id: str, x: float, y: float) -> dict:
    """放下后才完成操作：重叠成组 / 加入已有组 / 合并两组 / 有序组按落点插入。"""
    px = _as_float(x, 0.0)
    py = _as_float(y, 0.0)
    work = normalize_state(state)
    card = models.card_by_id(work, card_id)
    if card is None or card["deleted"]:
        return {"state": work, "groupId": None, "merged": False, "index": None}

    resolved = _resolve_drop(work, card_id, px, py)
    stamp = _now()
    card["x"] = px
    card["y"] = py
    card["updatedAt"] = stamp
    work["updatedAt"] = stamp

    merged = False
    target = resolved["target"]
    if target is not None:
        current = models.group_of(work, card_id)
        if current is not None and current["id"] != target["id"]:
            # 两个已有组重叠 → 合并（新组用默认名，被拖入组的成员连续插入）
            work = merge_groups(work, current["id"], target["id"], resolved["index"])
            merged = True
        else:
            work = join_group(work, card_id, target["id"], resolved["index"])
    else:
        if models.group_of(work, card_id) is not None:
            # 拖出组：自由摆放，组空了会自动消失
            work = remove_from_group(work, card_id)
        partners = _overlapping_free_cards(work, card_id, px, py)
        if partners:
            # 未分组卡片拖到另一张未分组卡片上 → 自动成组，系统默认名「默认组名」。
            # 只认**一张**最明确的目标卡：一叠卡片不整堆合并（契约 §1.3 与前端一致）。
            partner = partners[0]
            group = models.new_group(_next_default_name(group["name"] for group in work["groups"]))
            group["members"] = [partner["id"], card_id]
            work["groups"].append(group)
            work["updatedAt"] = stamp

    # 纯布局（移动 / 落点）不改变卡片的语义版本；成组 / 合并改的是组版本。
    final = normalize_state(work)
    group = models.group_of(final, card_id)
    return {
        "state": final,
        "groupId": group["id"] if group is not None else None,
        "merged": merged,
        "index": group["members"].index(card_id) if group is not None else None,
    }


# 读取层（models.loads）把板面状态交给这里的观察者，作为下一次保存的版本基线。
models.set_board_state_observer(_remember_loaded_state)
