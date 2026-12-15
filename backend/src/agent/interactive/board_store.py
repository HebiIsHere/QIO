"""板面与草稿的持久化（子智能体 B 负责实现）。

契约：docs/interactive-mode-contract.md §1.5 / §3。

职责边界（三条不许绕过的规则）：

1. 每完成一次操作保存一次：最新状态写 board_states，**同时追加一条快照**到
   board_state_snapshots（撤销 / 重做与「撤回任务改动」的依据）。
2. 保存路径**绝不调用 QIO**：本模块（以及它调用的 submission.refresh_pending）
   只做本地计算与落库，没有任何模型 / 网络调用，也不允许后来加。
3. 草稿（board_drafts）是**未提交的文字输入**，与提交内容分开：草稿不进提交载荷，
   也不代表用户已经确认了这段文字（契约 §6.4：意外退出只保证已保存内容）。

save_board 返回 {"seq", "savedAt", "state", "pending"}：
- seq 是本次保存序号（每次保存 +1，快照与之对应）；
- pending 是「相对上次成功提交基准、但尚未提交」的有效改动，供界面显示；它**不进 QIO**。
"""

from __future__ import annotations

import hashlib
import sqlite3
from typing import Any, Mapping

from agent.interactive import board, models, text_migration

#: 单块板面保留的快照条数上限（防止长期使用后表无限增长；历史接口最多取 200 条）
SNAPSHOT_KEEP = 200
#: 草稿限制：键数量与单个值长度（草稿只是未提交的文字输入，不该被当成存储用）
DRAFT_MAX_KEYS = 200
DRAFT_MAX_CHARS = 20000


class DraftTooLong(ValueError):
    """草稿正文超过上限：必须明确拒绝，**不允许截短后返回成功**（契约 M6）。

    attributes：keys（超限的键）、limit（上限字符数）。
    """

    def __init__(self, keys: list[str], limit: int) -> None:
        self.keys = keys
        self.limit = limit
        shown = "、".join(keys[:3]) + ("等" if len(keys) > 3 else "")
        super().__init__(f"草稿过长（最多 {limit} 字）：{shown}。已拒绝保存，未截短、未写入。")


def _now() -> str:
    return models.now_iso()


def _clip(value: Any, *, limit: int = 200) -> str:
    return str(value)[:limit]


def ensure_board(
    conn: sqlite3.Connection, *, board_id: str | None = None, title: str | None = None
) -> dict:
    """确保板面与其最新状态行存在；已存在时**不改动**已有内容（含用户改过的标题）。"""
    resolved = _clip(board_id or models.DEFAULT_BOARD_ID).strip() or models.DEFAULT_BOARD_ID
    stamp = _now()
    conn.execute(
        "INSERT OR IGNORE INTO boards (id, title, created_at, updated_at) VALUES (?, ?, ?, ?)",
        (
            resolved,
            _clip(title or models.DEFAULT_BOARD_TITLE, limit=120) or models.DEFAULT_BOARD_TITLE,
            stamp,
            stamp,
        ),
    )
    conn.execute(
        "INSERT OR IGNORE INTO board_states (board_id, seq, state, reason, updated_at)"
        " VALUES (?, 0, ?, 'created', ?)",
        (resolved, models.dumps(models.empty_state(resolved)), stamp),
    )
    row = conn.execute(
        "SELECT id, title, created_at, updated_at FROM boards WHERE id = ?", (resolved,)
    ).fetchone()
    return {
        "id": row["id"],
        "title": row["title"],
        "createdAt": row["created_at"],
        "updatedAt": row["updated_at"],
    }


def load_board(conn: sqlite3.Connection, board_id: str) -> dict:
    """读取最新板面状态。未知 id 会建一块空板面（保证界面不白屏；新建请用 POST /boards）。

    载入后做一次**逐卡历史迁移**（契约 §2.2）：旧 code / url 卡 → 文字卡，缺 meta.doc 的
    文字卡补齐内容模型。迁移只发生在这里（板面状态加载层），**不改历史快照表、不改草稿**；
    确实发生了迁移才用 reason="text_card_migration" 保存一次（seq+1），第二次加载不再写。
    """
    info = ensure_board(conn, board_id=board_id)
    row = conn.execute(
        "SELECT seq, state, reason, updated_at FROM board_states WHERE board_id = ?",
        (info["id"],),
    ).fetchone()
    loaded = models.loads(row["state"] if row else None, None)
    state = loaded if isinstance(loaded, dict) else models.empty_state(info["id"])
    state["boardId"] = info["id"]
    for key in ("cards", "groups", "links", "selection"):
        if not isinstance(state.get(key), list):
            state[key] = []
    if not isinstance(state.get("seq"), int):
        state["seq"] = int(row["seq"]) if row else 0

    before_seq = int(row["seq"]) if row else 0
    migrated_state, migrated = _migrate_legacy_cards(state)
    if not migrated:
        return {
            "board": info,
            "state": state,
            "seq": before_seq,
            "savedAt": row["updated_at"] if row else None,
            "migratedFromSeq": None,
        }
    # 幂等：迁移保存一次；下次加载已经全是文字卡，不会再写。
    saved = save_board(
        conn, info["id"], migrated_state, reason=text_migration.MIGRATION_REASON
    )
    return {
        "board": info,
        "state": saved["state"],
        "seq": int(saved["seq"]),
        "savedAt": saved["savedAt"],
        # 迁移只改内容的**表示**、不改用户语义：调用方据此知道「本次操作实际基于的版本」
        # 是迁移前那一个，避免把刚保存完就发起的提交判成过期。
        "migratedFromSeq": before_seq,
    }


def _migrate_legacy_cards(state: dict) -> tuple[dict, bool]:
    """逐卡迁移（契约 §2.2）。纯函数，只改内存里的这一份状态。"""
    return text_migration.migrate_state(state)


def saved_seq(conn: sqlite3.Connection, board_id: str) -> int | None:
    """当前**已保存**的板面版本（契约 §1.4 的唯一版本事实）。

    板面还不存在时返回 None：读版本**不建行、不改任何内容**——被拒绝的写入
    不应该因为一次版本检查就在数据库里留下痕迹。
    """
    row = conn.execute("SELECT seq FROM board_states WHERE board_id = ?", (board_id,)).fetchone()
    if row is None:
        return None
    try:
        return int(row["seq"])
    except (TypeError, ValueError):
        return None


def parse_state_seq(state: Any) -> int | None:
    """从候选板面里取出「这次写入所依据的已保存版本」。

    能证明是版本的只有整数（含整数值的浮点与数字字符串）；缺失 / 非数字 / 布尔
    一律按**未知版本**返回 None，不猜成某个已保存版本。
    """
    data = state if isinstance(state, dict) else {}
    raw = data.get("seq")
    if isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return raw
    if isinstance(raw, float):
        return int(raw) if raw.is_integer() else None
    if isinstance(raw, str):
        try:
            return int(raw.strip())
        except ValueError:
            return None
    return None


def state_version_error(*, claimed: int | None, current: int) -> str | None:
    """普通整板写入的版本门（契约 §1.4）：通过返回 None，否则返回可读中文原因。

    - 声明版本与当前已保存版本一致 → 放行；
    - 新板（还没有任何已保存版本，current == 0）：缺失版本也放行——没有旧版本可被覆盖，
      这是「新板第一次保存必须允许」的兼容口径；
    - 一旦有已保存版本：旧版 / 未知版本（缺失、非数字、比服务端更新）都必须被拒绝——
      错误前端或跨页面旧请求不得静默回退新版。
    """
    if claimed == current:
        return None
    if claimed is None and current <= 0:
        return None
    if claimed is None:
        return (
            f"这次保存没有带上它所依据的板面版本（seq）：服务器已有已保存版本 {current}，"
            "无法证明这次写入基于它，已拒绝（没有写入任何内容）。"
            "请先读取最新板面，再用最新版本重新保存。"
        )
    if claimed > current:
        return (
            f"这次保存声明的板面版本 {claimed} 比服务器已保存版本 {current} 更新（未知版本）："
            "已拒绝（没有写入任何内容）。请先读取最新板面，再用最新版本重新保存。"
        )
    return (
        f"这次保存基于旧版本 {claimed}，服务器已经保存到版本 {current}："
        "为避免这次写入覆盖更新的内容，已拒绝（没有写入任何内容）。"
        "请先读取最新板面，再用最新版本重新保存。"
    )


def _refresh_pending(
    conn: sqlite3.Connection, board_id: str, state: dict | None = None
) -> dict:
    """重算「未提交的有效改动」（纯本地求差，不调用 QIO）。

    state 是**刚保存**的那份板面（已带新 seq）：给了就复用它，不再重复 load_board /
    二次解析；并发下如果它已经不是数据库里的最新已保存版本，submission 会自己
    回退到重新读库的路径。

    保存不允许因为这个重算失败而失败：出错时退化成空列表 + error 说明，
    界面显示文字而不是白屏。
    """
    try:
        from agent.interactive import submission  # 延迟 import：避免模块级循环依赖

        if isinstance(state, dict):
            return submission.refresh_pending_from_state(conn, board_id, state)
        return submission.refresh_pending(conn, board_id)
    except Exception as exc:  # noqa: BLE001 - 保存必须成功，重算失败只降级
        return {
            "baselineSeq": None,
            "expressions": [],
            "updatedAt": _now(),
            "error": f"未提交改动重算失败：{exc}",
        }


def _write_state(
    conn: sqlite3.Connection,
    board_id: str,
    payload: dict,
    *,
    seq: int,
    stamp: str,
    label: str,
) -> None:
    """把一条新板面状态写进 board_states 并追加同 seq 的快照（须在调用方事务内）。"""
    dumped = models.dumps(payload)
    conn.execute(
        "UPDATE board_states SET seq = ?, state = ?, reason = ?, updated_at = ?"
        " WHERE board_id = ?",
        (seq, dumped, label, stamp, board_id),
    )
    conn.execute(
        "INSERT INTO board_state_snapshots (id, board_id, seq, state, reason, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        (models.new_id("snap"), board_id, seq, dumped, label, stamp),
    )
    conn.execute(
        "DELETE FROM board_state_snapshots WHERE board_id = ? AND seq <= ?",
        (board_id, seq - SNAPSHOT_KEEP),
    )


def _previous_version_snapshot(
    conn: sqlite3.Connection, board_id: str, row: sqlite3.Row | None
) -> tuple[dict, dict[str, Any]]:
    """读数据库里的**上一份已保存板面**，返回 (归一化状态, 语义版本快照)。

    Phase 2 / A5：这份状态是对象版本的**权威基线** —— 即使客户端没带 version、
    或进程刚刚重启，也不会把已有版本退回 1。

    A4：调用方自己管理版本快照，所以读取时显式 observe_board=False，跳过
    models.loads 的观察者（否则这里会为了维护进程缓存再算一轮全量语义指纹）；
    但 sanitize_board_state 清洗照旧执行，不是裸 json.loads。
    """
    if row is None:
        return {}, {}
    raw_previous = models.loads(row["state"], None, observe_board=False)
    if not isinstance(raw_previous, dict):
        return {}, {}
    raw_previous["boardId"] = board_id
    raw_previous["seq"] = int(row["seq"])
    previous_migrated, _changed = text_migration.migrate_state(raw_previous)
    # 保存路径不依赖进程缓存推断版本：只做结构整理，版本原样取自库里的上一份。
    previous_state = board._normalize_state_data(previous_migrated)
    return previous_state, board._state_version_snapshot(previous_state)


def _prepare_payload(
    state: dict,
    *,
    board_id: str,
    seq: int,
    stamp: str,
    previous_snapshot: Mapping[str, Any] | None,
) -> tuple[dict, dict[str, Any]]:
    """迁移 + 归一化 + 版本推进，返回 (将要落库的 payload, 推进后的版本快照)。

    写入即规范化（契约 §2.2：「迁移只发生在板面状态加载 / 保存这一层」）：历史
    code / url 卡与缺 meta.doc 的文字卡在这里补齐，于是**保存返回的 seq 就是数据库
    里的 seq** —— 不然保存内部的重算会顺手触发一次加载迁移，让调用方手里的版本号
    悄悄变旧。

    签名只算两轮：上一份一次（_previous_version_snapshot）、这一份一次
    （_state_version_snapshot），推进版本时直接复用，不再整份重算。
    """
    migrated_state, _migrated = text_migration.migrate_state({**state, "boardId": board_id})
    payload = board._normalize_state_data(migrated_state)
    payload["seq"] = seq
    payload["updatedAt"] = stamp
    next_snapshot = board._state_version_snapshot(payload)
    board._apply_versions_from_snapshots(payload, previous_snapshot, next_snapshot)
    return payload, next_snapshot


def _snapshot_versions(snapshot: Mapping[str, Any] | None) -> dict[str, dict[str, int]]:
    """语义版本快照 → {cards: {id: version}, groups: ..., links: ...}（只取版本）。"""
    out: dict[str, dict[str, int]] = {"cards": {}, "groups": {}, "links": {}}
    if not isinstance(snapshot, Mapping):
        return out
    for key in ("cards", "groups", "links"):
        known = snapshot.get(key)
        if not isinstance(known, Mapping):
            continue
        for object_id, entry in known.items():
            if not isinstance(entry, (tuple, list)) or not entry:
                continue
            try:
                out[key][str(object_id)] = int(entry[0])
            except (TypeError, ValueError):
                continue
    return out


def _final_version_map(state: Mapping[str, Any]) -> dict[str, dict[str, int]]:
    """一份**将要落库**的 payload 里每个对象的最终版本。"""
    out: dict[str, dict[str, int]] = {"cards": {}, "groups": {}, "links": {}}
    for key in ("cards", "groups", "links"):
        for item in state.get(key) or []:
            if not isinstance(item, Mapping) or item.get("id") is None:
                continue
            try:
                out[key][str(item["id"])] = int(item.get("version", 1) or 1)
            except (TypeError, ValueError):
                continue
    return out


def _snapshot_category(node: Mapping[str, Any]) -> str:
    """工具结果里的对象快照属于哪一类（按快照自身字段判断，不按 id 猜）。"""
    if "members" in node or ("name" in node and "ordered" in node):
        return "groups"
    if "src" in node and "dst" in node:
        return "links"
    if "kind" in node or "content" in node:
        return "cards"
    return ""


def _calibrate_snapshot_versions(
    node: Any, final: Mapping[str, Mapping[str, int]]
) -> None:
    """把工具结果里嵌套对象快照的 version 校准成最终落库版本（原地改，不删字段）。"""
    if isinstance(node, dict):
        object_id = node.get("id")
        if isinstance(object_id, str) and "version" in node:
            category = _snapshot_category(node)
            version = final.get(category, {}).get(object_id) if category else None
            if version is not None:
                node["version"] = int(version)
        for value in node.values():
            _calibrate_snapshot_versions(value, final)
    elif isinstance(node, list):
        for value in node:
            _calibrate_snapshot_versions(value, final)


def _calibrate_mutation_result(
    result: Mapping[str, Any] | None,
    state: Mapping[str, Any] | None,
    previous_snapshot: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """用**真正写进数据库的** payload 校准工具结果里的版本（R2 / 方案二）。

    mutate() 阶段的结果是在提交之前生成的（还可能经过文本迁移、G 系列归一化）。
    最终版本由 _prepare_payload 基于数据库上一份已保存板面确定，所以这里统一以
    payload 的权威版本覆盖 result / after / versions 里的版本，保证工具响应、DB、
    缓存与操作账本说的是同一组版本；changed 也按同一口径重算（版本有没有变）。
    """
    payload = dict(result or {})
    if not isinstance(state, Mapping):
        return payload
    final = _final_version_map(state)
    versions = payload.get("versions")
    if isinstance(versions, dict):
        for key in ("cards", "groups", "links"):
            entries = versions.get(key)
            if not isinstance(entries, dict):
                continue
            for object_id in list(entries.keys()):
                version = final.get(key, {}).get(str(object_id))
                if version is not None:
                    entries[object_id] = int(version)
    for key in ("after", "result"):
        _calibrate_snapshot_versions(payload.get(key), final)
    previous = _snapshot_versions(previous_snapshot)
    inner = payload.get("result")
    if isinstance(inner, dict) and "changed" in inner:
        card_id = str(inner.get("card_id") or "")
        final_version = final.get("cards", {}).get(card_id)
        previous_version = previous.get("cards", {}).get(card_id)
        if final_version is not None and previous_version is not None:
            inner["changed"] = int(final_version) != int(previous_version)
    return payload


def publish_committed_versions(saved: Mapping[str, Any]) -> None:
    """把一次**已确认提交**的条件写入的最终版本发布到进程缓存（R2 / 方案三）。

    write_board_cas 在外层事务里无法确认最终提交（deferred），只能把发布延后；
    调用方（board_tools._run_write）在自己的事务真正提交之后调用这里。仍然遵守
    「不比已知版本更旧」的既有规则，不会用旧状态覆盖别的更新。
    """
    if not isinstance(saved, Mapping) or not saved.get("ok"):
        return
    state = saved.get("state")
    if not isinstance(state, dict):
        return
    snapshot = saved.get("versionSnapshot")
    try:
        seq = int(saved.get("seq") or 0)
    except (TypeError, ValueError):
        seq = 0
    board.remember_committed_state(
        state,
        snapshot if isinstance(snapshot, Mapping) else None,
        seq=seq,
    )


def save_board(
    conn: sqlite3.Connection, board_id: str, state: dict, *, reason: str = "op"
) -> dict:
    """保存最新状态并追加快照。**这里不调用 QIO，也不做任何模型 / 网络调用。**"""
    if not isinstance(state, dict):
        raise ValueError("state 必须是 JSON 对象")
    from agent.storage.db import has_outer_transaction, transaction

    info = ensure_board(conn, board_id=board_id)
    # Phase 2：保存前先取数据库里的**上一份已保存板面**，作为对象版本的权威基线。
    row = conn.execute(
        "SELECT seq, state FROM board_states WHERE board_id = ?", (info["id"],)
    ).fetchone()
    _previous_state, previous_snapshot = _previous_version_snapshot(conn, info["id"], row)
    seq = (int(row["seq"]) if row else 0) + 1
    stamp = _now()
    payload, next_snapshot = _prepare_payload(
        state,
        board_id=info["id"],
        seq=seq,
        stamp=stamp,
        previous_snapshot=previous_snapshot,
    )
    label = _clip(reason or "op", limit=64)
    # 外层事务里内层无法确认最终提交：此时不写缓存（A5），由已提交的库恢复基线。
    deferred = has_outer_transaction(conn)
    with transaction(conn):
        _write_state(conn, info["id"], payload, seq=seq, stamp=stamp, label=label)
    if not deferred:
        board.remember_committed_state(payload, next_snapshot, seq=seq)
    pending = _refresh_pending(conn, info["id"], payload)
    return {"seq": seq, "savedAt": stamp, "state": payload, "pending": pending}


def list_board_states(
    conn: sqlite3.Connection, board_id: str, *, limit: int = 50
) -> list[dict]:
    """最近的状态快照（新的在前），撤销 / 重做与撤回保护的依据。"""
    info = ensure_board(conn, board_id=board_id)
    count = max(1, min(int(limit or 50), 200))
    rows = conn.execute(
        "SELECT seq, state, reason, created_at FROM board_state_snapshots"
        " WHERE board_id = ? ORDER BY seq DESC LIMIT ?",
        (info["id"], count),
    ).fetchall()
    return [
        {
            "seq": int(row["seq"]),
            "state": models.loads(row["state"], {}),
            "reason": row["reason"],
            "createdAt": row["created_at"],
        }
        for row in rows
    ]


def load_pending(conn: sqlite3.Connection, board_id: str) -> dict:
    """读取「未提交的有效改动」（界面显示用；没有记录时返回空列表）。"""
    info = ensure_board(conn, board_id=board_id)
    row = conn.execute(
        "SELECT baseline_seq, expressions, updated_at FROM board_pending WHERE board_id = ?",
        (info["id"],),
    ).fetchone()
    if row is None:
        return {"baselineSeq": None, "expressions": [], "updatedAt": None}
    return {
        "baselineSeq": int(row["baseline_seq"]) if row["baseline_seq"] is not None else None,
        "expressions": models.loads(row["expressions"], []),
        "updatedAt": row["updated_at"],
    }


def _read_stored_drafts(
    conn: sqlite3.Connection, board_id: str
) -> tuple[dict[str, str], int, dict[str, dict]]:
    """读取真实存储的草稿、存簿版本与逐键版本索引（契约 C1）。

    存储格式沿革（**只追加，不重写历史数据**）：

    - v2（本契约）：`{"rev": int, "drafts": {key: text}, "keys": {key: {...}}}`，
      其中 `keys[key] = {"version": int, "deleted": bool, "text": str}`；
      `deleted=True` 的条目是**删除墓碑**：它证明「这个键被显式删过一次」，
      于是不带身份（版本）的迟到更新不许把它复活（F01 的删除身份保护）。
    - v1：`{"rev": int, "drafts": {key: text}}`（缺 keys）：正文照读，逐键版本如实记 0。
    - v0：直接的 `{key: text}`：正文照读、rev 记 0，绝不自动覆盖或删除。

    返回 `(drafts, rev, index)`，index[key] = {"version": int, "deleted": bool, "text": str}。
    旧格式没有版本信息时**如实返回 0**，不编造「已保存过一次」的版本。
    """
    row = conn.execute(
        "SELECT drafts FROM board_drafts WHERE board_id = ?", (board_id,)
    ).fetchone()
    stored = models.loads(row["drafts"] if row else None, None)
    if not isinstance(stored, dict):
        return {}, 0, {}
    inner = stored.get("drafts")
    if isinstance(inner, dict) and "rev" in stored:
        texts = {str(k): str(v) for k, v in inner.items()}
        rev = max(0, int(stored.get("rev") or 0))
        raw_keys = stored.get("keys") if isinstance(stored.get("keys"), dict) else {}
        index: dict[str, dict] = {}
        for key, text in texts.items():
            meta = raw_keys.get(key)
            version = meta.get("version") if isinstance(meta, dict) else None
            index[key] = {
                "version": int(version) if isinstance(version, int) and not isinstance(version, bool) else 0,
                "deleted": False,
                "text": text,
            }
        # 墓碑（已删除、正文不在 drafts 里）也要读回来：删除身份保护的唯一依据
        for raw_key, meta in raw_keys.items():
            key = str(raw_key)
            if key in index or not isinstance(meta, dict) or not meta.get("deleted"):
                continue
            version = meta.get("version")
            index[key] = {
                "version": int(version) if isinstance(version, int) and not isinstance(version, bool) else 0,
                "deleted": True,
                "text": str(meta.get("text") or ""),
            }
        return texts, rev, index
    # 旧格式（v1 缺 keys / v0 plain dict）：按原样兼容，绝不自动覆盖或删除
    return {str(k): str(v) for k, v in stored.items()}, 0, {
        str(k): {"version": 0, "deleted": False, "text": str(v)} for k, v in stored.items()
    }


def _stored_payload(rev: int, drafts: dict[str, str], index: dict[str, dict]) -> str:
    """把内存里的草稿集合与逐键索引写回 v2 存储形状（只追加字段，兼容旧读法）。"""
    keys: dict[str, dict] = {}
    for key, entry in index.items():
        item: dict[str, Any] = {
            "version": int(entry.get("version") or 0),
            "deleted": bool(entry.get("deleted")),
        }
        if entry.get("deleted"):
            # 墓碑保留最后一份正文：迟到的更新相撞时要能「保留双方文字」
            item["text"] = str(entry.get("text") or "")
        keys[key] = item
    return models.dumps({"rev": int(rev), "drafts": dict(drafts), "keys": keys})


def get_draft(conn: sqlite3.Connection, board_id: str) -> dict:
    """读取草稿。草稿不是提交内容，也不会交给 QIO。

    除草稿本体与更新时间外，返回：

    - 单调存簿版本号 rev（区分「客户端计划清除的版本」与「服务端里真正存下的版本」）；
    - 逐键版本 keyVersions（C1）：客户端据此在保存时证明「这次更新/删除基于哪一版」。
    """
    info = ensure_board(conn, board_id=board_id)
    row = conn.execute(
        "SELECT updated_at FROM board_drafts WHERE board_id = ?", (info["id"],)
    ).fetchone()
    drafts, rev, index = _read_stored_drafts(conn, info["id"])
    return {
        "drafts": drafts,
        "updatedAt": row["updated_at"] if row else None,
        "rev": rev,
        "keyVersions": {
            key: int(entry["version"]) for key, entry in index.items() if not entry["deleted"]
        },
    }


def _clean_draft_entries(drafts: Any) -> dict[str, str]:
    """校验并规范化逐键正文（超限整体拒绝，绝不截短、绝不部分写入）。"""
    if drafts is None:
        drafts = {}
    if not isinstance(drafts, dict):
        raise ValueError("drafts 必须是 JSON 对象")
    if len(drafts) > DRAFT_MAX_KEYS:
        raise ValueError(f"草稿条目过多（最多 {DRAFT_MAX_KEYS} 条）")
    clean: dict[str, str] = {}
    for key, value in drafts.items():
        label = str(key)
        if len(label) > 120:
            # 键名静默截短会让两个话题共用一个键：宁可明确拒绝
            raise ValueError(f"草稿键名过长（最多 120 字符）：{label[:24]}…")
        text = "" if value is None else str(value)
        if len(text) > DRAFT_MAX_CHARS:
            raise DraftTooLong([label], DRAFT_MAX_CHARS)
        clean[label] = text
    return clean


def _clean_removed_keys(removed: Any, *, updates: dict[str, str]) -> list[str]:
    if removed is None:
        return []
    if not isinstance(removed, list):
        raise ValueError("removed 必须是草稿键数组")
    keys: list[str] = []
    for item in removed:
        if not isinstance(item, str) or not item:
            raise ValueError("removed 里的每一项都必须是非空字符串键")
        if item in updates:
            raise ValueError(f"同一个键不能既更新又删除：{item}")
        if item not in keys:
            keys.append(item)
    return keys


def _clean_key_versions(raw: Any) -> dict[str, int]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ValueError("keyVersions 必须是 {键: 版本号} 对象")
    versions: dict[str, int] = {}
    for key, value in raw.items():
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError("keyVersions 里的版本号必须是整数")
        versions[str(key)] = int(value)
    return versions


def save_draft(
    conn: sqlite3.Connection,
    board_id: str,
    drafts: dict,
    *,
    removed: Any = None,
    base_rev: Any = None,
    key_versions: Any = None,
    mode: Any = None,
) -> dict:
    """保存草稿（未提交的文字输入）。**不调用 QIO**，也不写入板面状态。

    契约 C1 的三态语义（`mode="patch"` 或带了 removed / keyVersions 时）：

    - `drafts` = 本次**确实上传**的逐键更新；
    - `removed` = 本次**明确删除**的键；
    - 两者都没出现的键 = **未修改**：服务端绝不因此删除它（F01 的根治点）。

    安全规则：

    - `baseRev` 是客户端读到的服务端 rev；与当前 rev 一致即为「无并发改写」的安全基线；
    - 没有安全基线时，单个键只有带上与服务端一致的**正版本号**（keyVersions）才允许覆盖/删除；
    - 无法证明身份的同键改写 → 冲突：服务端保留自己那份文字，响应里同时给出双方文字；
    - 无法证明身份的删除 → 保留服务器上的文字并列入 blockedRemovals（绝不隐式删除）；
    - 旧请求体（无 mode/baseRev/removed）走旧「整集合替换」语义，但同样不允许在没有安全基线时
      删除未列出的键：响应里显式标记 `legacyReplace=True`。
    """
    clean = _clean_draft_entries(drafts)
    remove_keys = _clean_removed_keys(removed, updates=clean)
    versions = _clean_key_versions(key_versions)
    if base_rev is not None and (isinstance(base_rev, bool) or not isinstance(base_rev, int)):
        raise ValueError("baseRev 必须是整数版本号")
    if mode is not None and mode not in ("patch", "replace"):
        raise ValueError("mode 只能是 patch 或 replace")

    info = ensure_board(conn, board_id=board_id)
    prev, prev_rev, index = _read_stored_drafts(conn, info["id"])
    # patch = 逐键三态；否则是旧「整集合替换」（未出现的键是删除候选，但要过版本门）
    explicit_patch = mode == "patch" or removed is not None or key_versions is not None
    delete_keys = remove_keys if explicit_patch else [key for key in prev if key not in clean]
    safe_base = base_rev is not None and base_rev == prev_rev

    def identity_ok(key: str, entry: dict) -> bool:
        """没有安全基线时，只有明确写上来的**正版本号**与服务端一致才算证明身份。"""
        version = int(entry.get("version") or 0)
        return version > 0 and versions.get(key) == version

    conflicts: list[dict] = []
    blocked: list[str] = []
    applied: dict[str, str] = {}

    for key, text in clean.items():
        entry = index.get(key)
        if entry is None:
            applied[key] = text
            continue
        if entry["deleted"]:
            # 删除与更新相撞：服务器上这个键是被显式删掉的（墓碑）
            if safe_base or identity_ok(key, entry):
                applied[key] = text
            else:
                conflicts.append({"key": key, "local": text, "server": entry["text"]})
            continue
        server_text = prev.get(key, entry["text"])
        if server_text == text:
            # 同内容更新：不是冲突，也不推进版本（客户端手里那一版仍然有效）
            continue
        if not explicit_patch and base_rev is None:
            # 真·旧客户端的整集合断言：逐键覆盖是旧语义，删除另有版本门保护
            applied[key] = text
        elif safe_base or identity_ok(key, entry):
            applied[key] = text
        else:
            conflicts.append({"key": key, "local": text, "server": server_text})

    cleared: list[str] = []
    for key in delete_keys:
        entry = index.get(key)
        if key not in prev or entry is None or entry["deleted"]:
            continue  # 本来就没有：无事可做
        if safe_base or identity_ok(key, entry):
            cleared.append(key)
            continue
        blocked.append(key)
        conflicts.append({"key": key, "local": "", "server": prev.get(key, "")})

    changed = bool(applied) or bool(cleared)
    stamp = _now()
    new_drafts = dict(prev)
    new_index = {
        key: {"version": int(entry["version"]), "deleted": bool(entry["deleted"]), "text": entry["text"]}
        for key, entry in index.items()
    }
    for key, text in applied.items():
        entry = new_index.get(key) or {"version": 0, "deleted": False, "text": ""}
        new_index[key] = {
            "version": int(entry["version"]) + 1,
            "deleted": False,
            "text": text,
        }
        new_drafts[key] = text
    for key in cleared:
        entry = new_index[key]
        new_index[key] = {
            "version": int(entry["version"]) + 1,
            "deleted": True,
            "text": new_drafts.get(key, entry["text"]),
        }
        new_drafts.pop(key, None)

    new_rev = prev_rev + 1 if changed else prev_rev
    row = conn.execute(
        "SELECT updated_at FROM board_drafts WHERE board_id = ?", (info["id"],)
    ).fetchone()
    updated_at = row["updated_at"] if row else None
    if changed:
        conn.execute(
            "INSERT INTO board_drafts (board_id, drafts, updated_at) VALUES (?, ?, ?)"
            " ON CONFLICT(board_id) DO UPDATE SET drafts = excluded.drafts,"
            " updated_at = excluded.updated_at",
            (info["id"], _stored_payload(new_rev, new_drafts, new_index), stamp),
        )
        updated_at = stamp

    return {
        "drafts": new_drafts,
        "updatedAt": updated_at,
        "rev": new_rev,
        "keyVersions": {
            key: int(entry["version"]) for key, entry in new_index.items() if not entry["deleted"]
        },
        "cleared": sorted(cleared),
        "conflicts": conflicts,
        "blockedRemovals": sorted(blocked),
        "mode": "patch" if explicit_patch else "replace",
        "legacyReplace": not explicit_patch,
    }

# ---------------------------------------------------------------------------
# 阶段三：对象版本 + 事务型 CAS 保存（板面工具专用；不改既有 save_board 语义）
# ---------------------------------------------------------------------------


def object_versions(state: dict) -> dict[str, int]:
    """板面内全部对象的真实版本（卡片 / 组 / 链接；历史数据缺 version 按 1）。"""
    versions: dict[str, int] = {}
    for key in ("cards", "groups", "links"):
        for item in state.get(key) or []:
            if not isinstance(item, dict) or not item.get("id"):
                continue
            try:
                value = int(item.get("version", 1))
            except (TypeError, ValueError):
                value = 1
            versions[str(item["id"])] = value if value >= 1 else 1
    return versions


def find_object_version(state: dict, object_id: str) -> int | None:
    return object_versions(state).get(str(object_id))


def check_expected_versions(
    state: dict, expected_versions: Mapping[str, Any] | None
) -> list[dict]:
    """CAS 预检：返回冲突列表（空 = 全部匹配）；不写库。"""
    conflicts: list[dict] = []
    versions = object_versions(state)
    for raw_id, raw_version in (expected_versions or {}).items():
        object_id = str(raw_id)
        try:
            expected = int(raw_version)
        except (TypeError, ValueError):
            conflicts.append(
                {"id": object_id, "expected": raw_version, "actual": None, "reason": "invalid_expected_version"}
            )
            continue
        actual = versions.get(object_id)
        if actual is None:
            conflicts.append(
                {"id": object_id, "expected": expected, "actual": None, "reason": "not_found"}
            )
            continue
        if int(actual) != expected:
            conflicts.append(
                {
                    "id": object_id,
                    "expected": expected,
                    "actual": int(actual),
                    "reason": "version_mismatch",
                }
            )
    return conflicts


def current_state(conn: sqlite3.Connection, board_id: str) -> dict:
    """读取最新已保存板面（含迁移）并规范化；返回带真实 seq 与对象 version 的状态。

    读的是**数据库里的已保存版本**，所以只做结构整理（_normalize_state_data）：
    对象 version 直接取自库里那一份（权威基线），不再按进程缓存二次推断。
    """
    loaded = load_board(conn, board_id)
    return board._normalize_state_data(loaded["state"])


def write_board_cas(
    conn: sqlite3.Connection,
    board_id: str,
    *,
    expected_versions: Mapping[str, Any] | None,
    mutate: Any,
    reason: str = "board_tool",
) -> dict:
    """事务型板面写入：读当前 state（含 seq）→ CAS 校验 expected_versions →
    应用 mutate → 递增 seq / 保存快照 → 提交。冲突返回结构化结果，**不写库**。

    mutate(state) -> (new_state, result)；它在事务内执行，异常会整体回滚。
    板面工具用它保证「查看 / 读取不是编辑许可」：只有显式 expected_versions
    与真实版本一致时才落地。

    R2：mutate 走的是公开编辑函数（board.update_card 等），它们内部会进 normalize_state；
    这里把 mutate 包在 board.isolated_version_context 里，把版本基线固定为数据库里
    这一份已保存板面，并禁止在提交前（或回滚后）把未提交版本写进全局缓存。
    返回的结果用**真正落库的 payload** 校准版本（result / after / versions / changed），
    并带上 versionSnapshot 供确认提交后发布缓存（见 publish_committed_versions）。
    """
    from agent.storage.db import has_outer_transaction, transaction

    info = ensure_board(conn, board_id=board_id)
    # 外层事务里内层无法确认最终提交：此时不写缓存（A5），由已提交的库恢复基线。
    deferred = has_outer_transaction(conn)
    with transaction(conn):
        row = conn.execute(
            "SELECT seq, state FROM board_states WHERE board_id = ?", (info["id"],)
        ).fetchone()
        # A4：自己管理版本快照，读取时跳过观察者；清洗照旧（不是裸 json.loads）。
        loaded = models.loads(row["state"] if row else None, None, observe_board=False)
        raw_state = loaded if isinstance(loaded, dict) else models.empty_state(info["id"])
        raw_state["boardId"] = info["id"]
        # 版本基线就是库里这一份已保存状态（权威），不按进程缓存二次推断。
        state = board._normalize_state_data(raw_state)
        current_seq = int(row["seq"]) if row else 0
        conflicts = check_expected_versions(state, expected_versions)
        if conflicts:
            return {
                "ok": False,
                "conflict": True,
                "code": "version_conflict",
                "conflicts": conflicts,
                "seq": current_seq,
                "state": state,
            }
        # A7：mutate 可能原地改 state，**先**把旧基线的语义指纹算出来（快照不可变），
        # 否则「改了才发现和旧的一样」这种变化会被漏判。
        previous_snapshot = board._state_version_snapshot(state)
        # R2：编辑期间的版本推断用局部上下文（基线=库里的上一份），不碰全局缓存。
        with board.isolated_version_context(
            info["id"], previous_snapshot, seq=current_seq
        ):
            new_state, result = mutate(state)
            seq = current_seq + 1
            stamp = _now()
            payload, next_snapshot = _prepare_payload(
                new_state,
                board_id=info["id"],
                seq=seq,
                stamp=stamp,
                previous_snapshot=previous_snapshot,
            )
            label = _clip(reason or "board_tool", limit=64)
            _write_state(conn, info["id"], payload, seq=seq, stamp=stamp, label=label)
    if not deferred:
        board.remember_committed_state(payload, next_snapshot, seq=seq)
    if deferred:
        # 外层事务还没确认提交：重算的兜底路径可能重新读库（load_board 的观察者会
        # 写缓存），这里用空基线的隔离上下文挡住「未提交期间发布缓存」。
        with board.isolated_version_context(info["id"], {}, seq=seq):
            pending = _refresh_pending(conn, info["id"], payload)
    else:
        pending = _refresh_pending(conn, info["id"], payload)
    return {
        "ok": True,
        "conflict": False,
        "seq": seq,
        "savedAt": stamp,
        "state": payload,
        "result": _calibrate_mutation_result(result, payload, previous_snapshot),
        "versionSnapshot": next_snapshot,
        "pending": pending,
    }


# ---------------------------------------------------------------------------
# R29 §2.2：一话题一板（话题—板绑定）
#
# 契约：docs/multi-board-20261207-contract.md §2。三条不许绕过的规则：
#
# 1. 板面按**真实 topic_id** 解析：一个话题只有一块板，同一话题的普通对话与
#    互动对话共用这一块板的讨论记录；
# 2. 既有未绑定板**原样保留**：这里不回填、不推断归属、不拆分、不清空，也绝不
#    把话题落到默认板（`board_default`）上；
# 3. 并发解析必须收敛到同一个 board_id：板面 id 用确定性 id
#    `tb_<sha1(topic_id)[:16]>`，`INSERT OR IGNORE` 之后重新 SELECT 绑定行。
# ---------------------------------------------------------------------------

#: 话题板面 id 前缀（只用于可读命名，不参与任何判断）。
TOPIC_BOARD_PREFIX = "tb_"


class TopicNotFound(ValueError):
    """真实话题节点不存在（未知 id）：不创建节点、不建板、绝不落到默认板。"""


class NotATopic(ValueError):
    """节点存在但不是 topic（user / entity）：不绑定、不建板。"""


def topic_board_id(topic_id: str) -> str:
    """话题的**确定性**板面 id：同一话题在任何进程、任何时刻都算出同一个 id。

    并发收敛的唯一依据：两个请求同时解析同一个话题时都只可能建这一块板，
    `INSERT OR IGNORE` 后再重新 SELECT 绑定行，双方拿到同一个 board_id。
    """
    digest = hashlib.sha1(str(topic_id or "").strip().encode("utf-8")).hexdigest()
    return f"{TOPIC_BOARD_PREFIX}{digest[:16]}"


def _topic_node(conn: sqlite3.Connection, topic_id: str) -> sqlite3.Row:
    """真实话题节点；不存在 → TopicNotFound，存在但不是话题 → NotATopic（不混用）。"""
    key = str(topic_id or "").strip()
    row = conn.execute("SELECT id, type, name FROM nodes WHERE id = ?", (key,)).fetchone()
    if row is None:
        raise TopicNotFound(f"没有这个话题：{key or '（空 id）'}")
    node_type = str(row["type"] or "")
    if node_type != "topic":
        raise NotATopic(f"节点 {key} 不是话题（{node_type}）：只有真实话题才能绑定板面")
    return row


def _board_summary(conn: sqlite3.Connection, board_id: str | None) -> dict | None:
    if not board_id:
        return None
    row = conn.execute(
        "SELECT id, title, created_at, updated_at FROM boards WHERE id = ?", (board_id,)
    ).fetchone()
    if row is None:
        return None
    return {
        "id": row["id"],
        "title": row["title"],
        "createdAt": row["created_at"],
        "updatedAt": row["updated_at"],
    }


def board_of_topic(conn: sqlite3.Connection, topic_id: str) -> str | None:
    """话题已绑定的板面 id；未绑定 / 未知话题返回 None（不创建任何行）。"""
    row = conn.execute(
        "SELECT board_id FROM topic_boards WHERE topic_id = ?",
        (str(topic_id or "").strip(),),
    ).fetchone()
    return str(row["board_id"]) if row is not None else None


def topic_of_board(conn: sqlite3.Connection, board_id: str) -> str | None:
    """板面已绑定的话题 id；未绑定板返回 None（既有未绑定板原样保留）。"""
    row = conn.execute(
        "SELECT topic_id FROM topic_boards WHERE board_id = ?",
        (str(board_id or "").strip(),),
    ).fetchone()
    return str(row["topic_id"]) if row is not None else None


def board_topic_conflict(
    conn: sqlite3.Connection, board_id: str, topic_id: str | None
) -> str | None:
    """写入 / 执行入口的归属核对（只读）：通过返回 None，否则返回可读冲突原因。

    口径（契约 §2.2）：

    - 板已绑定、这次带了非空 topic_id 且与绑定的不同 → 冲突（调用方据此**零写入**）；
    - 板已绑定而这次没带 topic_id → 放行（兼容旧客户端；**不推断**出某个话题）；
    - 板未绑定 → 放行（既有未绑定板原样保留，不因为一次写入就推断归属）。
    """
    wanted = str(topic_id or "").strip()
    if not wanted:
        return None
    bound = topic_of_board(conn, board_id)
    if bound is None or bound == wanted:
        return None
    return (
        f"这块板面属于话题 {bound}，这次请求带的是话题 {wanted}："
        "为避免把不同话题的内容写进同一块板面，已拒绝（没有写入任何内容）。"
    )


def resolve_topic_board(conn: sqlite3.Connection, topic_id: str) -> dict:
    """只读解析：真实话题节点 + 绑定 + 板面；**不创建任何行**。

    返回 `{topicId, topicName, boardId, created: False}`；另外附带两个只增字段
    `bound` / `board`（方便调用方区分「未绑定」与「绑定行指向的板面已不存在」，
    按契约的四个键照样能读）。话题存在但还没绑定 → `boardId: ""`（如实说明没有
    板面，**不伪造**一个 id）。

    未知话题抛 TopicNotFound；节点不是 topic 抛 NotATopic。
    """
    node = _topic_node(conn, topic_id)
    tid = str(node["id"])
    bound = board_of_topic(conn, tid)
    board = _board_summary(conn, bound)
    if board is None:
        # 绑定行指向的板面不存在：只读解析不补建，也不换一块板面冒充。
        bound = None
    return {
        "topicId": tid,
        "topicName": str(node["name"]),
        "boardId": bound or "",
        "created": False,
        "bound": board is not None,
        "board": board,
    }


def ensure_topic_board(
    conn: sqlite3.Connection, topic_id: str, *, title: str | None = None
) -> dict:
    """按真实 topic_id 解析板面；没有绑定则在**同一事务**里 ensure_board + 插绑定。

    - 板面 id 是确定性的（`topic_board_id`），并发请求只会收敛到同一块板；
    - 插入绑定用 `INSERT OR IGNORE`，之后**重新 SELECT** 绑定行作为唯一事实，
      所以即使另一个进程先插入，这里返回的 boardId 也一定是库里那一个；
    - 话题不存在 → TopicNotFound；不是话题 → NotATopic；**绝不落到默认板**。

    返回 `{topicId, topicName, boardId, created, board}`；created 只在本次真的
    新建了绑定时为 True（同一话题第二次解析为 False）。
    """
    from agent.storage.db import transaction

    node = _topic_node(conn, topic_id)
    tid = str(node["id"])
    existing = board_of_topic(conn, tid)
    created = False
    if existing is not None:
        bound = existing
        board = _board_summary(conn, bound)
        if board is None:
            # 绑定行在、板面行丢失（数据损坏 / 被手工删除）：按同一个确定性 id 补建
            # 空板面，**不换板**、不落到默认板 —— 绑定关系一个字都不改。
            with transaction(conn):
                board = ensure_board(
                    conn, board_id=bound, title=(title or str(node["name"])) or None
                )
    else:
        board_id = topic_board_id(tid)
        stamp = _now()
        with transaction(conn):
            ensure_board(conn, board_id=board_id, title=(title or str(node["name"])) or None)
            cursor = conn.execute(
                "INSERT OR IGNORE INTO topic_boards"
                " (topic_id, board_id, created_at, updated_at) VALUES (?, ?, ?, ?)",
                (tid, board_id, stamp, stamp),
            )
            created = int(cursor.rowcount or 0) > 0
            # 以库里的绑定行为唯一事实：并发下另一个请求可能先插入。
            bound = board_of_topic(conn, tid) or board_id
        board = _board_summary(conn, bound)
        if board is None:  # 理论上不可达（同一事务里刚 ensure 过）；这里绝不编造
            raise RuntimeError(f"话题 {tid} 的板面 {bound} 在事务内没有建立")
    return {
        "topicId": tid,
        "topicName": str(node["name"]),
        "boardId": bound,
        "created": created,
        "board": board,
    }
