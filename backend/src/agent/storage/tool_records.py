"""工具调用历史：写入 / 读取 / 清理。

与轨迹表的分工：`tool_calls`、`turn_traces` 是审计用途（截断摘要、可被用户关掉）；
这里存的是**用户能回看的完整记录**（打码后的参数与输出全文，可设置是否保存、
按天数清理输出）。它只服务界面复盘 —— 不进上下文、不进片段摘要、不进检索索引，
模型读不到这些内容（2026-09-24 与用户确认的产品边界）。
"""

from __future__ import annotations

import json
import logging
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Any

from agent.trace.redact import redact_any, redact_text

logger = logging.getLogger(__name__)

# 单条正文上限：与 web_fetch 的输出上限（4 万字）对齐 —— 工具自己产出不了更长的输出。
MAX_TEXT_CHARS = 40_000
# 历史接口随消息带回来的预览长度；全文走按 id 取全文的接口。
PREVIEW_CHARS = 400
STATUSES = ("success", "failed", "cancelled")

DEFAULT_RETENTION_DAYS = 90
MAX_RETENTION_DAYS = 3650

# 新增设置：整条记录（参数 / 错误 / 状态）保留多少天。
# **默认 0 = 永久保留** —— 与既有行为一致：以前只按天清输出全文，记录行不删。
DEFAULT_RECORD_RETENTION_DAYS = 0


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _new_id() -> str:
    from agent.memory.fragment import new_id

    return new_id("tr")


def _clip(text: str) -> tuple[str, bool]:
    """超长文本截断；截断标记写进正文，前端据此显示「已截断」徽标。"""
    if len(text) <= MAX_TEXT_CHARS:
        return text, False
    return f"{text[:MAX_TEXT_CHARS]}\n…（已截断，原文 {len(text)} 字）", True


def _short(value: Any, limit: int = 100) -> str | None:
    """机器标识类小字段（code / category / result_status）：脱敏 + 限长后入库。

    这些值由程序产生（枚举值 / 稳定代码），但仍与其他输出一样先过
    `trace/redact.py` —— 新增输出路径不得成为密钥原文的旁路。
    None 保持 None：「没有结构化事实」和「未知」是两种事实，不互相冒充。
    """
    if value is None:
        return None
    text = redact_text(str(value)).strip()
    return text[:limit] if text else None


def record_tool_call(
    conn: sqlite3.Connection,
    *,
    turn_id: str,
    topic_id: str | None = None,
    call_id: str = "",
    seq: int = 0,
    tool_name: str,
    arguments: Any = None,
    output: str = "",
    status: str = "success",
    error: str = "",
    duration_ms: int | None = None,
    save_output: bool = True,
    code: str | None = None,
    category: str | None = None,
    recoverable: bool | None = None,
    result_status: str | None = None,
) -> str | None:
    """写一行工具记录。

    返回记录 id：重复的 `(turn_id, call_id)` 返回已有行的 id（幂等），写库失败返回 None。
    参数、输出**与错误原因**都先过 `trace/redact.py` 打码；**写历史失败绝不影响工具结果**。

    结构化事实（迁移 75 新增的列，均可为 None = 旧记录/未知）：

    * `code`：工具给的稳定机器代码（`exit_code` / `permission_denied` …），
      任务栏据此判断「值不值得展示」，不做错误文本关键词匹配；
    * `category`：统一的失败类别（见 `core/tool_feedback.py` 的 ErrorCategory）；
    * `recoverable`：换参数/补条件后重试是否有意义（None = 未表态）；
    * `result_status`：真实 ToolResult.status（例如 `awaiting_approval`）。
      `status` 列仍是既有三态（success / failed / cancelled），语义不变。

    错误原因曾经是唯一的例外（只做 str()）：工具把凭据写进异常消息再抛出时，
    参数与输出都是打码的，只有 error 是密钥原文 —— 与本模块的承诺和 AGENTS.md
    的硬性约束直接冲突（2026-10-02 用渗透实验复现并修）。
    """
    if status not in STATUSES:
        status = "failed"
    args_text, args_truncated = _clip(
        json.dumps(redact_any(arguments or {}), ensure_ascii=False)
    )
    error_text, error_truncated = _clip(redact_text(error or ""))
    if save_output:
        output_text, truncated = _clip(redact_text(output or ""))
        output_missing, missing_reason = 0, ""
    else:
        # 用户关掉「保存输出全文」：参数、状态、失败原因、耗时照旧保留
        output_text, truncated, output_missing, missing_reason = "", False, 1, "setting"
    record_id = _new_id()
    try:
        conn.execute(
            "INSERT OR IGNORE INTO tool_records "
            "(id, turn_id, topic_id, call_id, seq, tool_name, arguments, output, status, "
            " error, duration_ms, truncated, output_missing, missing_reason, created_at, "
            " code, category, recoverable, result_status) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                record_id,
                str(turn_id or ""),
                topic_id,
                str(call_id or ""),
                int(seq or 0),
                str(tool_name or "?"),
                args_text,
                output_text,
                status,
                error_text,
                int(duration_ms) if duration_ms is not None else None,
                1 if (truncated or args_truncated or error_truncated) else 0,
                output_missing,
                missing_reason,
                _now(),
                _short(code),
                _short(category),
                None if recoverable is None else (1 if recoverable else 0),
                _short(result_status),
            ),
        )
        conn.commit()
    except sqlite3.Error as exc:  # noqa: BLE001 - 历史写不进去不是工具失败
        logger.warning("tool record insert failed: %s", exc)
        return None
    if call_id:
        row = conn.execute(
            "SELECT id FROM tool_records WHERE turn_id = ? AND call_id = ?",
            (str(turn_id or ""), str(call_id)),
        ).fetchone()
        if row is not None:
            return row["id"]
    return record_id


def _tool_title(name: str) -> str:
    """工具的中文展示名。

    惰性导入 + 兜底：存储层不该在 import 期就把整棵 `agent.tools` 拉起来
    （展示名只是显示细节，依赖方向是「工具/服务依赖存储」，不是反过来）。
    历史上这里还写着「必须先 import agent.core 才安全」的导入顺序约束 —— 那条
    约束已经不成立（tests/test_import_smoke.py 会守住「每个模块都能作为第一个
    import」）；保留惰性导入是为了依赖方向本身，而不是为了绕开循环。
    拿不到展示名时回落原始工具名 —— 诚实优先，也绝不让历史读取本身失败。
    """
    try:
        from agent.tools.display import tool_label
    except ImportError:  # pragma: no cover - 真实运行路径不会走到
        return name
    return tool_label(name)


def _preview_fields(row: dict, preview: Any, output_chars: int) -> dict:
    """预览对象（字段与顺序是历史接口的稳定契约，两种读取路径共用）。"""
    return {
        "id": row["id"],
        "turn_id": row["turn_id"],
        "call_id": row["call_id"],
        "seq": row["seq"],
        "tool_name": row["tool_name"],
        "title": _tool_title(row["tool_name"]),
        "status": row["status"],
        "error": row["error"],
        "duration_ms": row["duration_ms"],
        "truncated": bool(row["truncated"]),
        "output_missing": bool(row["output_missing"]),
        "missing_reason": row["missing_reason"],
        "output_chars": output_chars,
        "preview": preview,
        "created_at": row["created_at"],
        # 结构化事实（迁移 75）：旧行 / 未表态时如实为 None，不猜。
        "code": row.get("code"),
        "category": row.get("category"),
        "recoverable": (
            None if row.get("recoverable") is None else bool(row["recoverable"])
        ),
        "result_status": row.get("result_status"),
    }


#: 预览行里「全文没有取到」的哨兵：与 NULL / 空串区分开（U+0000 回退用）。
_MISSING_FULL_OUTPUT = object()


def _preview(row: dict) -> dict:
    """完整行（get_record）的预览字段：全文已经在 Python 手里，按原语义切片。"""
    output = row.get("output") or ""
    return _preview_fields(row, output[:PREVIEW_CHARS], len(output))


def _preview_from_row(row: dict, full_output: Any = _MISSING_FULL_OUTPUT) -> dict:
    """预览行：preview / output_chars 由 SQL 算好，不再把 4 万字输出搬进 Python。

    SQLite 的 length()/substr() 遇到文本中间的 U+0000 会提前截断，与 Python 的
    len()/切片语义不同；这类记录由 _full_outputs_for_embedded_nul() 批量取回全文，
    走 full_output 参数按原实现逐字节派生（不改变预览长度、不碰原始输出）。
    """
    if full_output is not _MISSING_FULL_OUTPUT:
        output = full_output or ""
        return _preview_fields(row, output[:PREVIEW_CHARS], len(output))
    preview = row.get("preview")
    output_chars = int(row.get("output_chars") or 0)
    return _preview_fields(row, "" if preview is None else preview, output_chars)


def _full_outputs_for_embedded_nul(
    conn: sqlite3.Connection, rows: list[sqlite3.Row]
) -> dict[str, Any]:
    """含 U+0000 的记录：一次批量取回全文（不为每条记录单独查一次）。

    这类记录极少见；正常预览路径一条都不会走到这里。
    """
    ids = [str(row["id"]) for row in rows if row["has_nul"]]
    if not ids:
        return {}
    placeholders = ",".join("?" for _ in ids)
    full = conn.execute(
        "SELECT id, output FROM tool_records "
        f"WHERE id IN ({placeholders})",
        ids,
    ).fetchall()
    return {str(row["id"]): row["output"] for row in full}


def previews_for_turns(conn: sqlite3.Connection, turn_ids: list[str]) -> list[dict]:
    """按轮次取预览（历史接口随消息带上；不含输出全文）。

    只让数据库返回前 PREVIEW_CHARS 字的预览和总字数，避免把每条 4 万字的输出
    整体传到 Python（100 条 × 4 万字 = 400 万字符的传输被省掉）。字段与排序
    保持原样：ORDER BY created_at ASC, seq ASC，按 turn_id 归属。
    """
    ids = [str(t) for t in turn_ids if str(t or "")]
    if not ids:
        return []
    placeholders = ",".join("?" for _ in ids)
    rows = conn.execute(
        "SELECT id, turn_id, call_id, seq, tool_name, "
        "substr(COALESCE(output, ''), 1, ?) AS preview, "
        "length(COALESCE(output, '')) AS output_chars, "
        "instr(CAST(output AS BLOB), X'00') > 0 AS has_nul, "
        "status, error, duration_ms, truncated, output_missing, missing_reason, "
        "created_at, code, category, recoverable, result_status FROM tool_records "
        f"WHERE turn_id IN ({placeholders}) ORDER BY created_at ASC, seq ASC",
        (PREVIEW_CHARS, *ids),
    ).fetchall()
    full_outputs = _full_outputs_for_embedded_nul(conn, rows)
    return [
        _preview_from_row(
            dict(row), full_outputs.get(str(row["id"]), _MISSING_FULL_OUTPUT)
        )
        for row in rows
    ]


def get_record(conn: sqlite3.Connection, record_id: str) -> dict | None:
    """按 id 取一条记录（含解析后的参数与输出全文）；不存在返回 None。"""
    row = conn.execute("SELECT * FROM tool_records WHERE id = ?", (record_id,)).fetchone()
    if row is None:
        return None
    data = _preview(dict(row))
    raw_args = row["arguments"] or "{}"
    try:
        data["arguments"] = json.loads(raw_args)
    except (TypeError, ValueError):
        data["arguments"] = raw_args
    data["output"] = row["output"] or ""
    return data


def prune_outputs(
    conn: sqlite3.Connection, retention_days: int, *, now: datetime | None = None
) -> int:
    """清掉过期记录的输出全文（记录本身保留）。

    `retention_days <= 0` 表示永久保留，直接不动任何行。返回被清理的记录条数。
    """
    if not retention_days or int(retention_days) <= 0:
        return 0
    cutoff = (
        (now or datetime.now(timezone.utc)) - timedelta(days=int(retention_days))
    ).isoformat()
    cur = conn.execute(
        "UPDATE tool_records SET output = '', output_missing = 1, missing_reason = 'retention' "
        "WHERE output_missing = 0 AND created_at < ?",
        (cutoff,),
    )
    conn.commit()
    return int(cur.rowcount or 0)


def delete_record(conn: sqlite3.Connection, record_id: str) -> bool:
    """删掉一条工具历史（用户主动「删除这一条」）。返回是否真的删到了。"""
    try:
        cur = conn.execute("DELETE FROM tool_records WHERE id = ?", (str(record_id),))
    except sqlite3.Error as exc:  # noqa: BLE001 - 删除失败如实返回 False
        logger.warning("tool record delete failed: %s", exc)
        return False
    return int(cur.rowcount or 0) > 0


def count_records(conn: sqlite3.Connection, *, topic_id: str | None = None) -> int:
    """工具历史条数（设置页用来说清「清空会删掉多少」）。"""
    try:
        if topic_id:
            row = conn.execute(
                "SELECT COUNT(*) AS n FROM tool_records WHERE topic_id = ?", (topic_id,)
            ).fetchone()
        else:
            row = conn.execute("SELECT COUNT(*) AS n FROM tool_records").fetchone()
    except sqlite3.Error as exc:  # noqa: BLE001 - 读不到就当 0
        logger.warning("tool record count failed: %s", exc)
        return 0
    return int(row["n"] if row is not None else 0)


def delete_records(
    conn: sqlite3.Connection,
    *,
    topic_id: str | None = None,
    older_than_days: int | None = None,
    now: datetime | None = None,
) -> int:
    """删掉工具历史记录（可限定话题 / 只删 N 天前的）。返回删除条数。

    这是用户主动动作（「清空工具历史」），不做隐式清理：隐式删除用户数据需要
    用户先打开 `tools.record_retention_days`（默认 0 = 永久保留）。
    """
    where: list[str] = []
    params: list[Any] = []
    if topic_id:
        where.append("topic_id = ?")
        params.append(str(topic_id))
    if older_than_days is not None and int(older_than_days) > 0:
        cutoff = (
            (now or datetime.now(timezone.utc)) - timedelta(days=int(older_than_days))
        ).isoformat()
        where.append("created_at < ?")
        params.append(cutoff)
    sql = "DELETE FROM tool_records"
    if where:
        sql += " WHERE " + " AND ".join(where)
    try:
        cur = conn.execute(sql, params)
    except sqlite3.Error as exc:  # noqa: BLE001 - 删除失败不抛给调用方
        logger.warning("tool records delete failed: %s", exc)
        return 0
    return int(cur.rowcount or 0)


def prune_records(
    conn: sqlite3.Connection, retention_days: int, *, now: datetime | None = None
) -> int:
    """按保留期删掉整条工具历史（参数、错误、状态一并删）。

    `retention_days <= 0` 表示永久保留 —— 这是**默认值**，与既有行为完全一致：
    以前只按天清输出全文，记录行本身永久保留。只有用户显式把「记录保留天数」
    设成正数，这里才会删整行。
    """
    if not retention_days or int(retention_days) <= 0:
        return 0
    cutoff = (
        (now or datetime.now(timezone.utc)) - timedelta(days=int(retention_days))
    ).isoformat()
    try:
        cur = conn.execute("DELETE FROM tool_records WHERE created_at < ?", (cutoff,))
    except sqlite3.Error as exc:  # noqa: BLE001 - 清理是维护动作
        logger.warning("tool record prune failed: %s", exc)
        return 0
    conn.commit()
    return int(cur.rowcount or 0)
