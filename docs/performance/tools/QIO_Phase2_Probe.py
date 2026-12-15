# -*- coding: utf-8 -*-
"""QIO Phase 2 独立性能基准（单一入口）。

用途：在任意 QIO worktree 上，用真实后端模块、真实 SQLite 文件（WAL）和固定合成
数据，测量互动板保存、历史分页、执行记录派生、工具预览四组路径。本脚本**只读**
目标仓库代码：只把 <repo-root>/backend/src 放进 sys.path，所有数据库都在临时目录，
不写用户数据目录，不调用模型 / 网络。

示例（PowerShell，在目标 worktree 的 backend 目录下用其 .venv 运行）：

  $env:PYTHONIOENCODING='utf-8'
  & .venv\Scripts\python.exe D:\qio-dev\worktrees\qio-p2-d\docs\performance\tools\QIO_Phase2_Probe.py \
      --repo-root D:\qio-dev\worktrees\qio-p2-d --scenario all \
      --json-out D:\qio-dev\_scratch\p2-d\phase2-B.json --label B

  # 之后对验收提交 T 用完全相同的参数再跑一次，并加 --compare 生成对比：
  ... --repo-root <T-worktree> --json-out ...-T.json --label T --compare ...-B.json

统计口径：time.perf_counter_ns()；每场景先 warmups 轮预热，再 repeats 轮正式采样；
中位数 / P95（nearest-rank，n<20 时 P95 实际接近最大值，报告中注明）/ 最小 / 最大；
保留逐轮原始样本。tracemalloc 峰值在独立轮次采样，不混入计时轮。SQL 计数来自
sqlite3 set_trace_callback（只统计操作执行期间）；签名调用次数来自对 board / models /
submission 模块函数的计数包装（计时轮只包低频函数，热函数在单独一次计数轮统计）。

工具预览（`previews` 场景）自 2026-12-15 收尾复测起采用**正式计时与统计完全分离**：
正式计时轮只调用生产 `tool_records.previews_for_turns()`，计时区间内不包装
`_preview` / `_preview_from_row`、不做 UTF-8 编码统计、不重新序列化或遍历结果、
不挂 `set_trace_callback`、不开 tracemalloc、不算摘要、不做结果校验；传输量（连接级
行/列数据）、SQL 次数、峰值内存、摘要与正确性校验全部在独立轮次完成。旧口径的偏差
与修正原因见 docs/performance/phase2.md「收尾复测」。

数据生成全部固定随机种子 / 固定 id / 固定时间戳；不需要模型、不联网。
"""

from __future__ import annotations

import argparse
import asyncio
import ctypes
import gc
import hashlib
import importlib.metadata
import json
import logging
import math
import os
import platform
import shutil
import sqlite3
import statistics
import subprocess
import sys
import tempfile
import time
import tracemalloc
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence

sys.dont_write_bytecode = True

# ---------------------------------------------------------------------------
# 参数（必须在 import agent.* 之前解析：--repo-root 决定测哪份代码）
# ---------------------------------------------------------------------------


def _int_list(text: str) -> list[int]:
    values: list[int] = []
    for piece in str(text or "").replace(";", ",").split(","):
        piece = piece.strip()
        if not piece:
            continue
        value = int(piece)
        if value <= 0:
            raise argparse.ArgumentTypeError(f"必须是正整数：{piece}")
        values.append(value)
    if not values:
        raise argparse.ArgumentTypeError("至少给一个正整数")
    return values


def _preview_list(text: str) -> list[tuple[int, int]]:
    values: list[tuple[int, int]] = []
    for piece in str(text or "").replace(";", ",").split(","):
        piece = piece.strip().lower()
        if not piece:
            continue
        if "x" in piece:
            left, right = piece.split("x", 1)
        elif "*" in piece:
            left, right = piece.split("*", 1)
        else:
            raise argparse.ArgumentTypeError(f"预览规模要写成 20x400：{piece}")
        values.append((int(left), int(right)))
    if not values:
        raise argparse.ArgumentTypeError("至少给一个预览规模")
    return values


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="QIO Phase 2 independent performance probe",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--repo-root", type=Path, required=True,
                        help="要测的 QIO worktree 根（脚本把 <root>/backend/src 放到 sys.path 最前）")
    parser.add_argument("--scenario", default="all",
                        choices=["all", "board", "history", "records", "previews"],
                        help="测哪一组；all 跑全部")
    parser.add_argument("--sizes", default="50,250,500,1000",
                        help="互动板卡数，逗号分隔（默认 50,250,500,1000）")
    parser.add_argument("--history-sizes", default="1000,10000,50000",
                        help="历史消息条数（默认 1000,10000,50000）")
    parser.add_argument("--records-sizes", default="100,1000,5000,10000",
                        help="话题累计执行消息条数（默认 100,1000,5000,10000）")
    parser.add_argument("--preview-sizes", default="20x400,20x4000,20x40000,100x4000,100x40000",
                        help="工具预览：轮次数x输出字符数（默认五档）")
    parser.add_argument("--repeats", type=int, default=10, help="正式采样轮数（默认 10）")
    parser.add_argument("--key-repeats", type=int, default=20,
                        help="关键场景正式轮数（默认 20；至少取 max(--repeats, 20)）")
    parser.add_argument("--warmups", type=int, default=2, help="预热轮数（默认 2）")
    parser.add_argument("--memory-repeats", type=int, default=2,
                        help="tracemalloc 峰值独立采样轮数（默认 2）")
    parser.add_argument("--preview-warmups", type=int, default=3,
                        help="工具预览热身轮数（默认 3；与 --warmups 取大）")
    parser.add_argument("--preview-repeats-small", type=int, default=40,
                        help="工具预览小规模（总字符 ≤ 50 万）正式轮数（默认 40）")
    parser.add_argument("--preview-repeats-large", type=int, default=20,
                        help="工具预览大规模正式轮数（默认 20）")
    parser.add_argument("--preview-transfer-rounds", type=int, default=3,
                        help="工具预览传输统计独立轮数（默认 3）")
    parser.add_argument("--json-out", type=Path, default=None,
                        help="把完整 JSON 写到该路径；省略则打印到 stdout")
    parser.add_argument("--compare", type=Path, default=None,
                        help="与另一份 probe JSON（通常是 B）比较，生成 comparison 段")
    parser.add_argument("--label", default="B", help="本次被测提交的记号（B / T / 任意）")
    parser.add_argument("--workdir", type=Path, default=None,
                        help="临时数据库根目录（默认系统临时目录；结束后删除）")
    parser.add_argument("--keep-temp", action="store_true", help="保留临时数据库目录")
    parser.add_argument("--no-api", action="store_true",
                        help="跳过互动板 API 路由级测量（默认测）")
    parser.add_argument("--skip-extra", action="store_true",
                        help="跳过历史/预览的额外边界场景（默认跑）")
    args = parser.parse_args(argv)
    if args.repeats < 1 or args.warmups < 0 or args.memory_repeats < 1:
        parser.error("--repeats 至少 1，--warmups 不能为负，--memory-repeats 至少 1")
    if (args.preview_warmups < 0 or args.preview_repeats_small < 1
            or args.preview_repeats_large < 1 or args.preview_transfer_rounds < 1):
        parser.error("预览轮数参数非法：preview-warmups ≥ 0，其余至少 1")
    return args


ARGS = parse_args()
ROOT = ARGS.repo_root.resolve()
SRC = ROOT / "backend" / "src"
if not (SRC / "agent").is_dir():
    raise SystemExit(f"不是 QIO worktree（缺 backend/src/agent）：{ROOT}")
sys.path.insert(0, str(SRC))

# 临时数据落点：绝不使用用户数据目录。QIO_DATA_DIR 在 import 前设好。
_TEMP_BASE = Path(ARGS.workdir) if ARGS.workdir else None
TMP_ROOT = Path(tempfile.mkdtemp(prefix="qio-phase2-probe-", dir=str(_TEMP_BASE) if _TEMP_BASE else None))
(TMP_ROOT / "data").mkdir(parents=True, exist_ok=True)
os.environ["QIO_DATA_DIR"] = str(TMP_ROOT / "data")
os.environ.setdefault("QIO_DEV_INSECURE", "1")
os.environ.setdefault("QIO_DISABLE_DB_CHECK", "1")
for _thread_env in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS",
                    "NUMEXPR_NUM_THREADS", "VECLIB_MAXIMUM_THREADS"):
    os.environ.setdefault(_thread_env, "1")

logging.getLogger("agent").setLevel(logging.CRITICAL)
logging.getLogger("uvicorn").setLevel(logging.CRITICAL)
logging.getLogger("httpx").setLevel(logging.CRITICAL)

# 真实生产模块（顺序：存储 → 互动 → 服务层）
from agent.storage.db import connect  # noqa: E402
from agent.storage.migrate import apply_migrations  # noqa: E402
from agent.interactive import board, board_store, models, submission  # noqa: E402
from agent.interactive import records as intent_records  # noqa: E402
from agent.interactive import message_media_facts  # noqa: E402
from agent.storage import tool_records  # noqa: E402
from agent.services.app import AppContext  # noqa: E402
from agent.services.attachments import AttachmentService  # noqa: E402
from agent.storage.turn_journal import TurnJournal  # noqa: E402
from agent.memory.fragment import FragmentManager  # noqa: E402
from agent.memory.ingest import MemoryWriter  # noqa: E402

SCHEMA_VERSION = -1

# ---------------------------------------------------------------------------
# 通用工具
# ---------------------------------------------------------------------------

BOARD_ID = "board_perf"
HISTORY_TOPIC = "t_perf"
RECORDS_TOPIC = "t_exec"
PREVIEW_TOPIC = "t_preview"


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def digest(value: Any) -> str:
    payload = json.dumps(value, ensure_ascii=False, sort_keys=True,
                         separators=(",", ":"), default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _git(*parts: str) -> str | None:
    try:
        return subprocess.check_output(
            ["git", "-C", str(ROOT), *parts], text=True, stderr=subprocess.DEVNULL
        ).strip()
    except (OSError, subprocess.CalledProcessError):
        return None


def _stamp(seconds: int) -> str:
    """固定 UTC 时间戳（秒粒度），让同一秒的多条消息真的相同。"""
    return datetime.fromtimestamp(seconds, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+00:00")


def p95_nearest_rank(sorted_values: Sequence[float]) -> float:
    n = len(sorted_values)
    if n == 0:
        return 0.0
    rank = max(1, math.ceil(0.95 * n))
    return float(sorted_values[min(n - 1, rank - 1)])


def summarize(samples: Sequence[float]) -> dict:
    values = [round(float(item), 3) for item in samples]
    if not values:
        return {"n": 0, "median_ms": None, "p95_ms": None, "min_ms": None,
                "max_ms": None, "mean_ms": None, "samples_ms": [],
                "p95_method": "nearest-rank"}
    ordered = sorted(values)
    return {
        "n": len(values),
        "median_ms": round(statistics.median(ordered), 3),
        "p95_ms": round(p95_nearest_rank(ordered), 3),
        "min_ms": round(ordered[0], 3),
        "max_ms": round(ordered[-1], 3),
        "mean_ms": round(statistics.fmean(ordered), 3),
        "samples_ms": values,
        "p95_method": "nearest-rank (ceil(0.95*n)-1); n<20 时接近最大值",
    }


def summarize_bytes(samples: Sequence[int]) -> dict:
    values = [int(item) for item in samples]
    if not values:
        return {"n": 0, "median_bytes": None, "min_bytes": None, "max_bytes": None,
                "samples_bytes": []}
    ordered = sorted(values)
    return {
        "n": len(values),
        "median_bytes": int(statistics.median(ordered)),
        "min_bytes": int(ordered[0]),
        "max_bytes": int(ordered[-1]),
        "samples_bytes": values,
    }


def merge_counts(count_sets: Sequence[Mapping[str, int]]) -> dict:
    """多轮计数合并：稳定时只给数值，不稳定时给样本。"""
    keys: set[str] = set()
    for item in count_sets:
        keys.update(str(key) for key in item)
    merged: dict[str, Any] = {}
    for key in sorted(keys):
        values = [int(item.get(key, 0)) for item in count_sets]
        if not values:
            continue
        if len(set(values)) == 1:
            merged[key] = values[0]
        else:
            merged[key] = {
                "median": int(statistics.median(values)),
                "min": min(values),
                "max": max(values),
                "samples": values,
            }
    return merged


def checkpoint(conn: sqlite3.Connection) -> None:
    try:
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    except sqlite3.Error:
        pass


def db_size_bytes(conn: sqlite3.Connection) -> int:
    page_count = int(conn.execute("PRAGMA page_count").fetchone()[0])
    page_size = int(conn.execute("PRAGMA page_size").fetchone()[0])
    return page_count * page_size


def table_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {str(row[1]) for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}


def insert_rows(conn: sqlite3.Connection, table: str, rows: Sequence[Mapping[str, Any]]) -> None:
    """按真实表结构插入（缺列用默认值；旧库缺的列自动忽略）。"""
    if not rows:
        return
    available = table_columns(conn, table)
    keys = [key for key in rows[0].keys() if key in available]
    if not keys:
        raise RuntimeError(f"表 {table} 没有可用列")
    sql = "INSERT INTO {} ({}) VALUES ({})".format(
        table, ", ".join(keys), ", ".join("?" for _ in keys)
    )
    conn.executemany(sql, [tuple(row.get(key) for key in keys) for row in rows])


def seed_transaction(conn: sqlite3.Connection, work: Callable[[sqlite3.Connection], None]) -> None:
    """建库数据的唯一写法：关同步、单事务、完事 checkpoint（不计入测量）。"""
    conn.execute("PRAGMA synchronous=OFF")
    try:
        conn.execute("BEGIN")
        result = work(conn)
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    finally:
        conn.execute("PRAGMA synchronous=FULL")
    checkpoint(conn)
    return result


def clone_db(source: Path, destination: Path) -> sqlite3.Connection:
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, destination)
    return connect(destination)


def index_size_bytes(conn: sqlite3.Connection, index_name: str) -> int | None:
    try:
        row = conn.execute("SELECT SUM(pgsize) FROM dbstat WHERE name = ?", (index_name,)).fetchone()
        return int(row[0] or 0)
    except sqlite3.Error:
        return None


def count_rows(conn: sqlite3.Connection, table: str) -> int:
    try:
        return int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
    except sqlite3.Error:
        return 0


def _sql_classify(queries: Sequence[str]) -> dict[str, int]:
    counts: Counter[str] = Counter()
    for raw in queries:
        text = str(raw or "").strip()
        if not text:
            continue
        head = text.split(None, 1)[0].lower()
        if head in ("select", "insert", "update", "delete", "begin", "commit",
                    "rollback", "pragma", "create", "drop", "alter", "with"):
            counts[head] += 1
        else:
            counts["other"] += 1
        low = text.lower()
        if " from board_states " in f" {low} " and "state" in low:
            counts["board_state_reads"] += 1
        if " update board_states " in f" {low} ":
            counts["board_state_writes"] += 1
        if " board_state_snapshots " in f" {low} " and head == "insert":
            counts["snapshot_writes"] += 1
        if " board_pending " in f" {low} " and head in ("insert", "update"):
            counts["pending_writes"] += 1
    return dict(counts)


class Patcher:
    """对模块函数做计数包装；退出时原样恢复。"""

    def __init__(self, specs: Sequence[tuple[Any, str, str]]):
        self.specs = list(specs)
        self.counts: Counter[str] = Counter()
        self._saved: list[tuple[Any, str, Any]] = []

    def __enter__(self) -> "Patcher":
        for module, name, key in self.specs:
            original = getattr(module, name, None)
            if original is None or not callable(original):
                continue
            counter = self.counts
            key_name = key

            def wrapper(*args, _original=original, _counter=counter, _key=key_name, **kwargs):
                _counter[_key] += 1
                return _original(*args, **kwargs)

            setattr(module, name, wrapper)
            self._saved.append((module, name, original))
        return self

    def __exit__(self, *exc_info) -> None:
        for module, name, original in reversed(self._saved):
            setattr(module, name, original)
        self._saved.clear()


TIMED_SPECS: list[tuple[Any, str, str]] = [
    (board, "_card_signature", "board._card_signature"),
    (board, "_group_signature", "board._group_signature"),
    (board, "_link_signature", "board._link_signature"),
    (board, "_state_version_snapshot", "board._state_version_snapshot"),
    (board, "_apply_versions", "board._apply_versions"),
    (board, "_remember_state", "board._remember_state"),
    (board, "normalize_state", "board.normalize_state"),
    (board, "apply_versions_from_previous", "board.apply_versions_from_previous"),
    (board_store, "load_board", "board_store.load_board"),
    (submission, "diff_states", "submission.diff_states"),
    (submission, "project_snapshot", "submission.project_snapshot"),
    (submission, "project_baseline", "submission.project_baseline"),
    (submission, "content_fingerprint", "submission.content_fingerprint"),
    (submission, "last_success_baseline", "submission.last_success_baseline"),
    (models, "visible_links", "models.visible_links"),
    (models, "visible_group_ids", "models.visible_group_ids"),
    (models, "selectable_ids", "models.selectable_ids"),
    (models, "selectable_cards", "models.selectable_cards"),
    (models, "link_visible", "models.link_visible"),
    (models, "link_endpoint_visible", "models.link_endpoint_visible"),
    (models, "group_is_visible", "models.group_is_visible"),
    (models, "loads", "models.loads"),
    (models, "sanitize_board_state", "models.sanitize_board_state"),
]

# 热函数（每张卡 / 每条链接都会调用）：只在单独一次“计数轮”统计，不进计时轮。
HOT_SPECS: list[tuple[Any, str, str]] = TIMED_SPECS + [
    (models, "card_participation", "models.card_participation"),
    (models, "is_live", "models.is_live"),
    (models, "visible_except_deleted", "models.visible_except_deleted"),
    (models, "card_is_included", "models.card_is_included"),
]


def instrumented_call(conn: sqlite3.Connection, fn: Callable[[], Any], *,
                      trace: bool = True) -> tuple[float, Any, dict, dict, list[float]]:
    """计时一次调用，同时收集 SQL 分类、函数调用计数、_refresh_pending 分项耗时。"""
    patcher = Patcher(TIMED_SPECS)
    queries: list[str] = []
    pending_times: list[float] = []
    original_refresh = board_store._refresh_pending

    def timed_refresh(*args, **kwargs):
        started = time.perf_counter_ns()
        result = original_refresh(*args, **kwargs)
        pending_times.append(round((time.perf_counter_ns() - started) / 1e6, 3))
        return result

    with patcher:
        board_store._refresh_pending = timed_refresh
        if trace:
            conn.set_trace_callback(queries.append)
        try:
            started = time.perf_counter_ns()
            value = fn()
            elapsed = (time.perf_counter_ns() - started) / 1e6
        finally:
            if trace:
                conn.set_trace_callback(None)
            board_store._refresh_pending = original_refresh
    return round(elapsed, 3), value, _sql_classify(queries), dict(patcher.counts), pending_times


def hot_count_call(conn: sqlite3.Connection, fn: Callable[[], Any]) -> dict:
    """单独一次计数轮（会包住热函数，因此耗时不可用于计时）。"""
    del conn
    with Patcher(HOT_SPECS) as patcher:
        fn()
    return dict(patcher.counts)


def peak_bytes(fn: Callable[[], Any]) -> int:
    gc.collect()
    tracemalloc.start()
    try:
        tracemalloc.reset_peak()
        fn()
        _current, peak = tracemalloc.get_traced_memory()
        return int(peak)
    finally:
        tracemalloc.stop()


def clone_and_seed(template: Path, destination: Path,
                   work: Callable[[sqlite3.Connection], None]) -> sqlite3.Connection:
    conn = clone_db(template, destination)
    seed_transaction(conn, work)
    return conn


# ---------------------------------------------------------------------------
# 环境采集（实测，不写死）
# ---------------------------------------------------------------------------


def _windows_cpu_name() -> str | None:
    if os.name != "nt":
        return None
    try:
        import winreg  # type: ignore

        with winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE,
            r"HARDWARE\DESCRIPTION\System\CentralProcessor\0",
        ) as key:
            return str(winreg.QueryValueEx(key, "ProcessorNameString")[0]).strip()
    except Exception:  # noqa: BLE001
        return None


def _windows_memory_bytes() -> int | None:
    if os.name != "nt":
        return None

    class MEMORYSTATUSEX(ctypes.Structure):
        _fields_ = [
            ("dwLength", ctypes.c_ulong),
            ("dwMemoryLoad", ctypes.c_ulong),
            ("ullTotalPhys", ctypes.c_ulonglong),
            ("ullAvailPhys", ctypes.c_ulonglong),
            ("ullTotalPageFile", ctypes.c_ulonglong),
            ("ullAvailPageFile", ctypes.c_ulonglong),
            ("ullTotalVirtual", ctypes.c_ulonglong),
            ("ullAvailVirtual", ctypes.c_ulonglong),
            ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
        ]

    try:
        status = MEMORYSTATUSEX()
        status.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status))
        return int(status.ullTotalPhys)
    except Exception:  # noqa: BLE001
        return None


def _package_versions() -> dict[str, str | None]:
    names = [
        "qio", "fastapi", "starlette", "pydantic", "httpx", "uvicorn",
        "anyio", "numpy", "onnxruntime", "tokenizers", "pytest",
    ]
    out: dict[str, str | None] = {}
    for name in names:
        try:
            out[name] = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            out[name] = None
        except Exception:  # noqa: BLE001
            out[name] = None
    return out


def _sqlite_info() -> dict:
    memory = sqlite3.connect(":memory:")
    try:
        compile_options = [str(row[0]) for row in memory.execute("PRAGMA compile_options").fetchall()]
        try:
            memory.execute("SELECT COUNT(*) FROM dbstat").fetchone()
            dbstat = True
        except sqlite3.Error:
            dbstat = False
        try:
            memory.execute("PRAGMA journal_mode=WAL")
            wal = True
        except sqlite3.Error:
            wal = False
    finally:
        memory.close()
    return {
        "sqlite_version": sqlite3.sqlite_version,
        "sqlite_module": getattr(sqlite3, "version", None),
        "compile_options": compile_options,
        "dbstat": dbstat,
        "wal": wal,
    }


def collect_environment() -> dict:
    cpu_count = os.cpu_count()
    affinity = None
    try:
        affinity = len(os.sched_getaffinity(0))  # type: ignore[attr-defined]
    except (AttributeError, OSError):
        affinity = None
    return {
        "os": platform.platform(aliased=True),
        "os_version": platform.version(),
        "machine": platform.machine(),
        "processor": platform.processor(),
        "cpu_name": _windows_cpu_name(),
        "cpu_count": cpu_count,
        "cpu_affinity": affinity,
        "memory_total_bytes": _windows_memory_bytes(),
        "python": sys.version,
        "python_implementation": platform.python_implementation(),
        "python_compiler": platform.python_compiler(),
        "python_executable": sys.executable,
        "sqlite": _sqlite_info(),
        "packages": _package_versions(),
        "process": {"pid": os.getpid()},
        "timezone": time.tzname,
    }


def collect_repo() -> dict:
    return {
        "root": str(ROOT),
        "sha": _git("rev-parse", "HEAD"),
        "branch": _git("rev-parse", "--abbrev-ref", "HEAD"),
        "status_porcelain": _git("status", "--porcelain"),
        "worktree_list": _git("worktree", "list", "--porcelain"),
    }


# ---------------------------------------------------------------------------
# 建库模板
# ---------------------------------------------------------------------------


def make_template(path: Path) -> int:
    logging.disable(logging.CRITICAL)
    try:
        conn = connect(path)
        try:
            version = int(apply_migrations(conn))
            checkpoint(conn)
        finally:
            conn.close()
    finally:
        logging.disable(logging.NOTSET)
    return version


def new_workdir(name: str) -> Path:
    path = TMP_ROOT / name
    path.mkdir(parents=True, exist_ok=True)
    return path


# ---------------------------------------------------------------------------
# 互动板
# ---------------------------------------------------------------------------


def _board_content(index: int, chars: int = 200) -> str:
    prefix = f"卡片 {index:04d} · "
    body = ("材料正文与讨论内容。用户写下的注释、要求、事实与判断。" * 40)
    text = prefix + body
    return text[:chars]


def build_board_payload(cards: int, *, mixed: bool = False) -> dict:
    stamp = _stamp(1767225600)  # 2026-01-01T00:00:00Z
    kinds = ("text", "text", "reply", "text", "file") if mixed else ("text",)
    card_rows: list[dict] = []
    for index in range(cards):
        kind = kinds[index % len(kinds)]
        card_rows.append({
            "id": f"c{index:05d}",
            "kind": kind,
            "content": _board_content(index),
            "meta": {"note": f"m{index}"} if mixed and kind == "text" else {},
            "x": float((index % 20) * 300),
            "y": float((index // 20) * 200),
            "w": 260.0,
            "h": 170.0,
            "checked": False,
            "hidden": False,
            "folded": False,
            "bookmarked": False,
            "deleted": False,
            "participation": "excluded" if index % 7 == 0 else "included",
            "createdAt": stamp,
            "updatedAt": stamp,
        })
    groups: list[dict] = []
    links: list[dict] = []
    selection: list[str] = []
    if mixed:
        for group_index in range(cards // 5):
            members = [f"c{group_index * 5 + offset:05d}" for offset in range(5)]
            groups.append({
                "id": f"g{group_index:04d}",
                "name": f"组 {group_index:03d}",
                "defaultName": False,
                "ordered": group_index % 2 == 0,
                "x": 0.0,
                "y": 0.0,
                "w": 320.0,
                "h": 240.0,
                "members": members,
                "deleted": False,
                "createdAt": stamp,
                "updatedAt": stamp,
            })
        for link_index in range(min(500, max(0, cards - 1))):
            links.append({
                "id": f"l{link_index:05d}",
                "src": f"c{link_index:05d}",
                "dst": f"c{link_index + 1:05d}",
                "direction": False,
                "meaning": "相关材料",
                "curve": {"x": 0.0, "y": 0.0},
                "deleted": False,
                "createdAt": stamp,
                "updatedAt": stamp,
            })
        for group_index in range(min(20, len(groups))):
            links.append({
                "id": f"lg{group_index:04d}",
                "src": f"group:g{group_index:04d}",
                "dst": f"c{(group_index + 1) * 5:05d}",
                "direction": True,
                "meaning": "组与卡片的关系",
                "curve": {"x": 0.0, "y": 0.0},
                "deleted": False,
                "createdAt": stamp,
                "updatedAt": stamp,
            })
        selection = [f"c{index:05d}" for index in range(3)]
    return {
        "boardId": BOARD_ID,
        "seq": 0,
        "updatedAt": stamp,
        "cards": card_rows,
        "groups": groups,
        "links": links,
        "selection": selection,
        "participationVersion": models.PARTICIPATION_VERSION,
    }


def make_board_base(template: Path, destination: Path, cards: int, *,
                    mixed: bool = False, baseline: bool = False) -> dict:
    conn = clone_db(template, destination)
    try:
        payload = build_board_payload(cards, mixed=mixed)
        state = board.normalize_state(payload)
        result = board_store.save_board(conn, BOARD_ID, state, reason="seed")
        baseline_seq = None
        if baseline:
            saved_state = result["state"]
            submission_id = f"sub_seed_{cards}"
            conn.execute(
                "INSERT OR REPLACE INTO board_submissions"
                " (id, board_id, seq, status, before_state, after_state, visible,"
                "  expressions, baseline, delivery, content_hash, created_at)"
                " VALUES (?, ?, ?, 'succeeded', '{}', ?, '{}', '[]', '{}', '{}', ?, ?)",
                (submission_id, BOARD_ID, int(result["seq"]), models.dumps(saved_state),
                 submission.content_fingerprint(saved_state), _stamp(1767225600)),
            )
            submission.refresh_pending(conn, BOARD_ID)
            baseline_seq = int(result["seq"])
        checkpoint(conn)
        info = {
            "path": destination,
            "cards": cards,
            "groups": len(result["state"]["groups"]),
            "links": len(result["state"]["links"]),
            "baseline_seq": baseline_seq,
            "state_seq": int(result["seq"]),
            "state_chars": len(models.dumps(result["state"])),
            "state_bytes": len(models.dumps(result["state"]).encode("utf-8")),
            "db_bytes": db_size_bytes(conn),
            "pending_expressions": len(result.get("pending", {}).get("expressions") or []),
        }
        return info
    finally:
        conn.close()


def prepare_board_operation(state: dict, operation: str, cards: int) -> dict:
    """在内存里准备一次操作（不写库）；返回可能需要的 CAS 参数。"""
    work = state
    target_index = max(0, min(cards - 1, cards // 2))
    target_id = f"c{target_index:05d}"
    prepared: dict[str, Any] = {"target_id": target_id}
    if operation in ("move", "mixed"):
        card = models.card_by_id(work, target_id)
        if card is None:
            card = work["cards"][0]
            prepared["target_id"] = target_id = str(card["id"])
        prepared["before_x"] = float(card["x"])
        prepared["state"] = board.update_card(work, target_id, {"x": float(card["x"]) + 3.0})
    elif operation == "edit":
        card = models.card_by_id(work, target_id)
        prepared["before_content"] = str(card["content"])
        prepared["state"] = board.update_card(work, target_id, {"content": str(card["content"]) + "·改"})
    elif operation == "participation":
        card = models.card_by_id(work, target_id)
        prepared["before_participation"] = models.card_participation(card)
        new_value = ("excluded" if prepared["before_participation"] == "included" else "included")
        prepared["state"] = board.update_card(work, target_id, {"participation": new_value})
    elif operation == "add":
        raw = models.new_card("text", _board_content(cards + 1))
        raw["id"] = f"c{cards + 1:05d}"
        raw["x"] = 60.0
        raw["y"] = 60.0
        # 不原地改传入状态：新增走一份新的 cards 列表，否则调用方手里的 before 也会多一张。
        copied = dict(work)
        copied["cards"] = list(work.get("cards") or []) + [raw]
        prepared["state"] = board.normalize_state(copied)
    elif operation == "delete":
        prepared["deleted_id"] = f"c{cards - 1:05d}"
        prepared["state"] = board.remove_card(work, prepared["deleted_id"])
    elif operation == "after_submit":
        card = models.card_by_id(work, target_id)
        prepared["before_content"] = str(card["content"])
        prepared["state"] = board.update_card(work, target_id, {"content": str(card["content"]) + "·提交后"})
    elif operation == "cas":
        card = models.card_by_id(work, target_id)
        prepared["before_x"] = float(card["x"])
        prepared["expected_versions"] = {target_id: int(board._version_of(card))}

        def mutate(current: dict) -> tuple[dict, dict]:
            card_now = models.card_by_id(current, target_id)
            changed = board.update_card(current, target_id, {"x": float(card_now["x"]) + 7.0})
            return changed, {"moved": target_id}

        prepared["mutate"] = mutate
    else:
        raise ValueError(f"unknown board operation: {operation}")
    return prepared


def validate_board_result(conn: sqlite3.Connection, result: dict, *,
                          operation: str, before_seq: int, prepared: dict,
                          baseline_seq: int | None) -> dict:
    checks: dict[str, Any] = {}
    checks["ok"] = bool(result.get("ok", True))
    checks["seq_delta_ok"] = int(result.get("seq") or 0) == before_seq + 1
    row = conn.execute(
        "SELECT seq, state FROM board_states WHERE board_id = ?", (BOARD_ID,)
    ).fetchone()
    checks["db_seq_ok"] = row is not None and int(row["seq"]) == int(result.get("seq") or -1)
    state = result.get("state") or {}
    checks["state_seq_ok"] = int(state.get("seq") or -1) == int(result.get("seq") or -2)
    db_state = models.loads(row["state"] if row else None, {})
    checks["db_state_seq_ok"] = int(db_state.get("seq") or -1) == int(result.get("seq") or -2)
    pending = result.get("pending") or {}
    stored_pending = board_store.load_pending(conn, BOARD_ID)
    checks["pending_written_ok"] = (
        int(pending.get("baselineSeq") or 0) == int(stored_pending.get("baselineSeq") or 0)
        and list(pending.get("expressions") or []) == list(stored_pending.get("expressions") or [])
    )
    checks["pending_baseline"] = pending.get("baselineSeq")
    checks["pending_baseline_ok"] = (
        pending.get("baselineSeq") == baseline_seq
    )
    live = [card for card in state.get("cards", []) if not card.get("deleted")]
    checks["live_cards"] = len(live)
    checks["cards"] = len(state.get("cards", []))
    checks["groups"] = len(state.get("groups", []))
    checks["links"] = len(state.get("links", []))
    if operation in ("move", "mixed", "cas"):
        card = models.card_by_id(state, prepared["target_id"])
        checks["effect_ok"] = card is not None and float(card["x"]) > float(prepared["before_x"])
    elif operation in ("edit", "after_submit"):
        card = models.card_by_id(state, prepared["target_id"])
        checks["effect_ok"] = card is not None and str(card["content"]) != prepared["before_content"]
    elif operation == "participation":
        card = models.card_by_id(state, prepared["target_id"])
        checks["effect_ok"] = (
            card is not None
            and models.card_participation(card) != prepared["before_participation"]
        )
    elif operation == "add":
        checks["effect_ok"] = len(state.get("cards", [])) == int(prepared.get("expected_cards") or -1)
    elif operation == "delete":
        card = models.card_by_id(state, prepared["deleted_id"])
        checks["effect_ok"] = card is not None and bool(card.get("deleted"))
    else:
        checks["effect_ok"] = True
    checks["all_ok"] = all(
        bool(value) for key, value in checks.items()
        if key.endswith("_ok") and key != "pending_baseline_ok"
    )
    return checks


def _board_metric_from_samples(
    samples: Sequence[float],
    pending_samples: Sequence[float],
    sql_sets: Sequence[Mapping[str, int]],
    count_sets: Sequence[Mapping[str, int]],
    hot_counts: Mapping[str, int] | None,
    validations: Sequence[Mapping[str, Any]],
    digests: Sequence[Mapping[str, str]],
    result_shapes: Sequence[Mapping[str, Any]],
) -> dict:
    first_validation = dict(validations[0]) if validations else {}
    return {
        **summarize(samples),
        "pending_refresh_ms": summarize(pending_samples),
        "sql": merge_counts(sql_sets),
        "counters": merge_counts(count_sets),
        "consistency": first_validation,
        "consistency_all_ok": all(bool(item.get("all_ok")) for item in validations),
        "digest": dict(digests[0]) if digests else {},
        "digest_stable": all(item == digests[0] for item in digests),
        "result": dict(result_shapes[0]) if result_shapes else {},
    }


def run_board_case(base: Mapping[str, Any], operation: str, *, repeats: int,
                   warmups: int, key: bool = False) -> dict:
    samples: list[float] = []
    pending_samples: list[float] = []
    sql_sets: list[dict] = []
    count_sets: list[dict] = []
    validations: list[dict] = []
    digests: list[dict] = []
    result_shapes: list[dict] = []
    memory_samples: list[int] = []
    baseline_seq = base.get("baseline_seq")
    for index in range(warmups + repeats):
        board._BOARD_VERSIONS.clear()
        destination = TMP_ROOT / "board-case" / f"{operation}-{index}.db"
        conn = clone_db(Path(base["path"]), destination)
        try:
            before = board_store.load_board(conn, BOARD_ID)["state"]
            before_seq = int(before.get("seq") or 0)
            expected_cards = len(before.get("cards", [])) + 1
            prepared = prepare_board_operation(before, operation, int(base["cards"]))
            if operation == "add":
                prepared["expected_cards"] = expected_cards
            if operation == "cas":
                call = lambda: board_store.write_board_cas(
                    conn, BOARD_ID,
                    expected_versions=prepared["expected_versions"],
                    mutate=prepared["mutate"],
                    reason="perf",
                )
            else:
                call = lambda: board_store.save_board(
                    conn, BOARD_ID, prepared["state"], reason="perf"
                )
            elapsed, result, sql, counts, pending_times = instrumented_call(conn, call)
            validation = validate_board_result(
                conn, result, operation=operation, before_seq=before_seq,
                prepared=prepared, baseline_seq=baseline_seq,
            )
            state = result.get("state") or {}
            digest_values = {
                "content": submission.content_fingerprint(state),
                "versions": digest(board_store.object_versions(state)),
                "pending": digest(result.get("pending", {}).get("expressions") or []),
            }
            shape = {
                "seq_delta": int(result.get("seq") or 0) - before_seq,
                "pending_expressions": len(result.get("pending", {}).get("expressions") or []),
                "pending_baseline": result.get("pending", {}).get("baselineSeq"),
                "cards": len(state.get("cards", [])),
                "groups": len(state.get("groups", [])),
                "links": len(state.get("links", [])),
            }
            if index >= warmups:
                samples.append(elapsed)
                pending_samples.extend(pending_times)
                sql_sets.append(sql)
                count_sets.append(counts)
                validations.append(validation)
                digests.append(digest_values)
                result_shapes.append(shape)
        finally:
            conn.close()
            try:
                destination.unlink(missing_ok=True)
            except OSError:
                pass
    # 独立的内存轮（不计时）
    for index in range(ARGS.memory_repeats):
        board._BOARD_VERSIONS.clear()
        destination = TMP_ROOT / "board-mem" / f"{operation}-{index}.db"
        conn = clone_db(Path(base["path"]), destination)
        try:
            before = board_store.load_board(conn, BOARD_ID)["state"]
            prepared = prepare_board_operation(before, operation, int(base["cards"]))
            if operation == "cas":
                call = lambda: board_store.write_board_cas(
                    conn, BOARD_ID,
                    expected_versions=prepared["expected_versions"],
                    mutate=prepared["mutate"],
                    reason="perf",
                )
            else:
                call = lambda: board_store.save_board(conn, BOARD_ID, prepared["state"], reason="perf")
            memory_samples.append(peak_bytes(call))
        finally:
            conn.close()
            try:
                destination.unlink(missing_ok=True)
            except OSError:
                pass
    metric = _board_metric_from_samples(
        samples, pending_samples, sql_sets, count_sets, None,
        validations, digests, result_shapes,
    )
    metric["peak_memory"] = summarize_bytes(memory_samples)
    metric["key_scenario"] = bool(key)
    return metric


async def _call_put_board_state(conn: sqlite3.Connection, state: dict) -> Any:
    from agent.api import interactive_store

    class _Ctx:
        pass

    class _State:
        pass

    class _App:
        pass

    class _Request:
        pass

    ctx = _Ctx()
    ctx.conn = conn  # type: ignore[attr-defined]
    state_holder = _State()
    state_holder.ctx = ctx  # type: ignore[attr-defined]
    app_holder = _App()
    app_holder.state = state_holder  # type: ignore[attr-defined]
    request = _Request()
    request.app = app_holder  # type: ignore[attr-defined]
    return await interactive_store.put_board_state(
        request, BOARD_ID, {"state": state, "reason": "perf"}
    )


def run_board_api_case(base: Mapping[str, Any], operation: str, *, repeats: int,
                       warmups: int, key: bool = False) -> dict:
    samples: list[float] = []
    pending_samples: list[float] = []
    sql_sets: list[dict] = []
    count_sets: list[dict] = []
    validations: list[dict] = []
    digests: list[dict] = []
    result_shapes: list[dict] = []
    memory_samples: list[int] = []
    baseline_seq = base.get("baseline_seq")
    loop = asyncio.new_event_loop()
    try:
        for index in range(warmups + repeats):
            board._BOARD_VERSIONS.clear()
            destination = TMP_ROOT / "board-api" / f"{operation}-{index}.db"
            conn = clone_db(Path(base["path"]), destination)
            try:
                before = board_store.load_board(conn, BOARD_ID)["state"]
                before_seq = int(before.get("seq") or 0)
                expected_cards = len(before.get("cards", [])) + 1
                prepared = prepare_board_operation(before, operation, int(base["cards"]))
                if operation == "add":
                    prepared["expected_cards"] = expected_cards
                state = prepared["state"]
                call = lambda: loop.run_until_complete(_call_put_board_state(conn, state))
                elapsed, result, sql, counts, pending_times = instrumented_call(conn, call)
                validation = validate_board_result(
                    conn, result, operation=operation, before_seq=before_seq,
                    prepared=prepared, baseline_seq=baseline_seq,
                )
                result_state = result.get("state") or {}
                digest_values = {
                    "content": submission.content_fingerprint(result_state),
                    "versions": digest(board_store.object_versions(result_state)),
                    "pending": digest(result.get("pending", {}).get("expressions") or []),
                }
                shape = {
                    "seq_delta": int(result.get("seq") or 0) - before_seq,
                    "pending_expressions": len(result.get("pending", {}).get("expressions") or []),
                    "pending_baseline": result.get("pending", {}).get("baselineSeq"),
                    "material_impact": bool(result.get("materialImpact")),
                }
                if index >= warmups:
                    samples.append(elapsed)
                    pending_samples.extend(pending_times)
                    sql_sets.append(sql)
                    count_sets.append(counts)
                    validations.append(validation)
                    digests.append(digest_values)
                    result_shapes.append(shape)
            finally:
                conn.close()
                try:
                    destination.unlink(missing_ok=True)
                except OSError:
                    pass
        for index in range(ARGS.memory_repeats):
            board._BOARD_VERSIONS.clear()
            destination = TMP_ROOT / "board-api-mem" / f"{operation}-{index}.db"
            conn = clone_db(Path(base["path"]), destination)
            try:
                before = board_store.load_board(conn, BOARD_ID)["state"]
                prepared = prepare_board_operation(before, operation, int(base["cards"]))
                state = prepared["state"]
                memory_samples.append(peak_bytes(
                    lambda: loop.run_until_complete(_call_put_board_state(conn, state))
                ))
            finally:
                conn.close()
                try:
                    destination.unlink(missing_ok=True)
                except OSError:
                    pass
    finally:
        loop.close()
    metric = _board_metric_from_samples(
        samples, pending_samples, sql_sets, count_sets, None,
        validations, digests, result_shapes,
    )
    metric["peak_memory"] = summarize_bytes(memory_samples)
    metric["key_scenario"] = bool(key)
    metric["level"] = "api_handler (FastAPI route function, in-process; no HTTP/JSON encoding)"
    return metric


BOARD_OPERATIONS = ("move", "edit", "participation", "add", "delete",
                    "after_submit", "cas")
BOARD_KEY_OPERATIONS = ("move", "edit", "mixed", "cas")


def board_repeats(cards: int, operation: str) -> int:
    if cards >= 1000 and operation in BOARD_KEY_OPERATIONS:
        return max(ARGS.repeats, ARGS.key_repeats)
    return ARGS.repeats


def run_board_scenario(template: Path) -> dict:
    sizes = _int_list(ARGS.sizes)
    out: dict[str, Any] = {
        "parameters": {
            "sizes": sizes,
            "operations": BOARD_OPERATIONS,
            "mixed_extra": "groups=cards/5, links=min(500,cards-1), group links<=20, mixed kinds",
            "warmups": ARGS.warmups,
            "repeats": ARGS.repeats,
            "key_repeats": ARGS.key_repeats,
            "persistence": "sqlite file + WAL, save_board includes snapshot and pending refresh",
            "baseline_policy": "operations 1-5,7 without a succeeded submission; after_submit has one",
            "fresh_clone_per_sample": True,
        },
        "sizes": {},
    }
    for cards in sizes:
        size_out: dict[str, Any] = {"cards": cards, "cases": {}, "api_cases": {}}
        base = make_board_base(template, new_workdir("board-base") / f"plain-{cards}.db", cards)
        size_out["plain"] = {key: base[key] for key in
                             ("state_chars", "state_bytes", "db_bytes", "pending_expressions")}
        for operation in BOARD_OPERATIONS:
            if operation == "after_submit":
                continue
            key = cards >= 1000 and operation in BOARD_KEY_OPERATIONS
            size_out["cases"][operation] = run_board_case(
                base, operation,
                repeats=board_repeats(cards, operation),
                warmups=ARGS.warmups, key=key,
            )
        if not ARGS.no_api:
            for operation in BOARD_OPERATIONS:
                if operation == "cas":
                    continue
                key = cards >= 1000 and operation in ("move", "edit", "after_submit")
                size_out["api_cases"][operation] = run_board_api_case(
                    base, operation,
                    repeats=board_repeats(cards, operation),
                    warmups=ARGS.warmups, key=key,
                )
        baseline = make_board_base(
            template, new_workdir("board-base") / f"baseline-{cards}.db", cards, baseline=True
        )
        size_out["after_submit"] = {
            "base": {
                "baseline_seq": baseline["baseline_seq"],
                "db_bytes": baseline["db_bytes"],
            },
            "case": run_board_case(
                baseline, "after_submit",
                repeats=board_repeats(cards, "after_submit"),
                warmups=ARGS.warmups, key=cards >= 1000,
            ),
        }
        mixed = make_board_base(
            template, new_workdir("board-base") / f"mixed-{cards}.db", cards, mixed=True
        )
        size_out["mixed"] = {
            "cards": cards,
            "groups": mixed["groups"],
            "links": mixed["links"],
            "state_chars": mixed["state_chars"],
            "state_bytes": mixed["state_bytes"],
            "db_bytes": mixed["db_bytes"],
            "cases": {},
        }
        size_out["mixed"]["cases"]["move"] = run_board_case(
            mixed, "mixed",
            repeats=board_repeats(cards, "mixed"), warmups=ARGS.warmups,
            key=cards >= 1000,
        )
        if not ARGS.no_api:
            size_out["mixed"]["api_move"] = run_board_api_case(
                mixed, "mixed",
                repeats=board_repeats(cards, "mixed"), warmups=ARGS.warmups,
                key=cards >= 1000,
            )
        out["sizes"][str(cards)] = size_out
    return out


# ---------------------------------------------------------------------------
# 历史消息
# ---------------------------------------------------------------------------


def history_content(index: int, chars: int = 200) -> str:
    prefix = f"第 {index:06d} 条消息："
    body = "这是用于历史分页基准的固定正文，包含讨论、事实与结论。" * 80
    text = prefix + body
    if len(text) < chars:
        text = (text + "补充内容。" * 80)
    return text[:chars]


def seed_history(conn: sqlite3.Connection, *, target_msgs: int, frag_size: int = 10,
                 content_chars: int = 200, raw_chars: int = 0,
                 extra_topics: int = 0, extra_msgs: int = 0) -> dict:
    """固定 id / 固定时间戳的合成历史；目标话题 + 可选多个小话题。"""
    base_sec = 1767225600  # 2026-01-01T00:00:00Z
    nodes: list[dict] = []
    fragments: list[dict] = []
    messages: list[dict] = []
    target_rows: list[tuple[str, str]] = []

    def add_topic(topic_id: str, topic_name: str, count: int, *,
                  id_prefix: str, stamp_offset: int, collect: bool) -> None:
        nodes.append({
            "id": topic_id, "type": "topic", "name": topic_name,
            "meta": "{}", "created_at": _stamp(base_sec + stamp_offset),
            "updated_at": _stamp(base_sec + stamp_offset),
        })
        frag_count = max(1, math.ceil(count / frag_size))
        for frag_index in range(frag_count):
            first = frag_index * frag_size
            last = min(count - 1, first + frag_size - 1)
            if last < first:
                continue
            fragment_id = f"{id_prefix}f{frag_index:07d}"
            first_stamp = base_sec + stamp_offset + first // 5
            last_stamp = base_sec + stamp_offset + last // 5
            fragments.append({
                "id": fragment_id,
                "topic_id": topic_id,
                "start_message_id": f"{id_prefix}m{first:09d}",
                "end_message_id": f"{id_prefix}m{last:09d}",
                "summary": "" if frag_index % 3 else f"片段摘要 {frag_index:06d}",
                "summary_model": None,
                "summary_version": 0,
                "created_at": _stamp(first_stamp),
                "closed_at": None if frag_index == frag_count - 1 else _stamp(last_stamp),
                "meta": "{}",
            })
            for index in range(first, last + 1):
                stamp = base_sec + stamp_offset + index // 5
                raw = "{}"
                if raw_chars > 0:
                    raw = json.dumps({"pad": "x" * raw_chars, "i": index},
                                     ensure_ascii=False, separators=(",", ":"))
                messages.append({
                    "id": f"{id_prefix}m{index:09d}",
                    "fragment_id": fragment_id,
                    "role": "user" if index % 2 == 0 else "assistant",
                    "content": history_content(index, content_chars),
                    "content_type": "text",
                    "model": None,
                    "raw": raw,
                    "created_at": _stamp(stamp),
                    "storage_tier": "hot",
                    "turn_id": f"turn{index // 10:09d}",
                })
                if collect:
                    target_rows.append((_stamp(stamp), f"{id_prefix}m{index:09d}"))

    add_topic(HISTORY_TOPIC, "历史基准话题", target_msgs,
              id_prefix="m", stamp_offset=0, collect=True)
    for topic_index in range(extra_topics):
        add_topic(f"x{topic_index:04d}", f"小话题 {topic_index:04d}", extra_msgs,
                  id_prefix=f"x{topic_index:04d}m",
                  stamp_offset=10_000_000 + topic_index * (extra_msgs + 5),
                  collect=False)
    insert_rows(conn, "nodes", nodes)
    insert_rows(conn, "fragments", fragments)
    insert_rows(conn, "messages", messages)
    return {
        "target_msgs": target_msgs,
        "extra_topics": extra_topics,
        "extra_msgs": extra_msgs,
        "frag_size": frag_size,
        "content_chars": content_chars,
        "raw_chars": raw_chars,
        "fragments": len(fragments),
        "messages": len(messages),
        "target_rows": target_rows,
    }


def history_positions(target_rows: Sequence[tuple[str, str]]) -> dict[str, tuple[str, str] | None]:
    n = len(target_rows)
    if n < 3:
        raise ValueError("历史消息太少")
    def at(index: int) -> tuple[str, str]:
        safe = max(0, min(n - 1, index))
        return target_rows[safe]
    return {
        "latest": None,
        "second": at(n - 201),
        "middle": at(n // 2),
        "earliest": at(200),
    }


def _history_cursor_row(row: Mapping[str, Any]) -> tuple[str, str]:
    return str(row["created_at"]), str(row["id"])


def raw_original_rows(conn: sqlite3.Connection, topic: str,
                      cursor: tuple[str, str] | None, limit: int = 200) -> list:
    where = "fragment_id IN (SELECT id FROM fragments WHERE topic_id = ?)"
    params: list[Any] = [topic]
    if cursor is not None:
        where += " AND (created_at < ? OR (created_at = ? AND id < ?))"
        params.extend([cursor[0], cursor[0], cursor[1]])
    params.append(limit + 1)
    return conn.execute(
        "SELECT id, role, content, content_type, created_at, raw, turn_id"
        " FROM messages WHERE " + where +
        " ORDER BY created_at DESC, id DESC LIMIT ?",
        params,
    ).fetchall()


def _format_cursor(created_at: Any, message_id: Any) -> str:
    return f"{created_at or ''}|{message_id}"


def page_from_rows(rows: Sequence[Any], limit: int = 200) -> dict:
    items = [dict(row) for row in rows]
    has_more = len(items) > limit
    items = items[:limit]
    items.reverse()
    next_before = (
        _format_cursor(items[0]["created_at"], items[0]["id"])
        if has_more and items else None
    )
    return {"messages": items, "has_more": has_more, "next_before": next_before}


def history_method_page(conn: sqlite3.Connection, topic: str,
                        cursor: tuple[str, str] | None, limit: int = 200) -> dict:
    """直接调用生产 AppContext.session_messages_page（真实函数级，不构造整个 AppContext）。"""
    import types

    shim = types.SimpleNamespace(conn=conn)
    before = _format_cursor(cursor[0], cursor[1]) if cursor is not None else None
    return AppContext.session_messages_page(shim, topic, limit=limit, before=before)


def page_signature(page: Mapping[str, Any]) -> str:
    messages = page.get("messages") or []
    payload = [
        {
            "id": str(item.get("id") or ""),
            "created_at": str(item.get("created_at") or ""),
            "role": str(item.get("role") or ""),
            "content_type": str(item.get("content_type") or ""),
            "turn_id": str(item.get("turn_id") or ""),
            "content_len": len(str(item.get("content") or "")),
            "content_sha": hashlib.sha256(str(item.get("content") or "").encode("utf-8")).hexdigest(),
            "raw_sha": hashlib.sha256(str(item.get("raw") or "").encode("utf-8")).hexdigest(),
        }
        for item in messages
    ]
    return digest(payload)


def page_ids(page: Mapping[str, Any]) -> list[str]:
    return [str(item.get("id") or "") for item in page.get("messages") or []]


def window_rows(conn: sqlite3.Connection, topic: str,
                cursor: tuple[str, str] | None, limit: int = 200,
                window: int = 64) -> list:
    """探针定义的“只调整查询方式”方案：先取游标附近的片段窗口，再在窗口内分页。

    只使用既有索引；窗口不够 200 条时倍增。它是**探针对照臂**，不是生产实现；
    对同一 fixture 与原查询逐页比对 ID/顺序，等价性一并记录。
    """
    total_fragments = int(conn.execute(
        "SELECT COUNT(*) FROM fragments WHERE topic_id = ?", (topic,)
    ).fetchone()[0])
    if cursor is None:
        current_window = max(8, window)
        while True:
            fids = [row[0] for row in conn.execute(
                "SELECT id FROM fragments WHERE topic_id = ?"
                " ORDER BY created_at DESC, id DESC LIMIT ?",
                (topic, current_window),
            ).fetchall()]
            if not fids:
                return []
            placeholders = ",".join("?" for _ in fids)
            rows = conn.execute(
                "SELECT id, role, content, content_type, created_at, raw, turn_id"
                " FROM messages WHERE fragment_id IN (" + placeholders + ")"
                " ORDER BY created_at DESC, id DESC LIMIT ?",
                [*fids, limit + 1],
            ).fetchall()
            if len(rows) > limit or current_window >= total_fragments:
                return rows
            current_window = min(total_fragments, current_window * 2)
    fragment = conn.execute(
        "SELECT f.created_at, f.id FROM messages m JOIN fragments f ON f.id = m.fragment_id"
        " WHERE m.id = ?", (cursor[1],)
    ).fetchone()
    if fragment is None:
        return raw_original_rows(conn, topic, cursor, limit)
    current_window = max(8, window)
    while True:
        fids = [row[0] for row in conn.execute(
            "SELECT id FROM fragments WHERE topic_id = ?"
            " AND (created_at < ? OR (created_at = ? AND id <= ?))"
            " ORDER BY created_at DESC, id DESC LIMIT ?",
            (topic, fragment[0], fragment[0], fragment[1], current_window),
        ).fetchall()]
        if not fids:
            return []
        placeholders = ",".join("?" for _ in fids)
        rows = conn.execute(
            "SELECT id, role, content, content_type, created_at, raw, turn_id"
            " FROM messages WHERE fragment_id IN (" + placeholders + ")"
            " AND (created_at < ? OR (created_at = ? AND id < ?))"
            " ORDER BY created_at DESC, id DESC LIMIT ?",
            [*fids, cursor[0], cursor[0], cursor[1], limit + 1],
        ).fetchall()
        if len(rows) > limit or current_window >= total_fragments:
            return rows
        current_window = min(total_fragments, current_window * 2)


def make_history_base(template: Path, destination: Path, *, target_msgs: int,
                      frag_size: int = 10, content_chars: int = 200,
                      raw_chars: int = 0, extra_topics: int = 0,
                      extra_msgs: int = 0) -> dict:
    conn = clone_db(template, destination)
    try:
        meta = seed_transaction(conn, lambda c: seed_history(
            c, target_msgs=target_msgs, frag_size=frag_size,
            content_chars=content_chars, raw_chars=raw_chars,
            extra_topics=extra_topics, extra_msgs=extra_msgs,
        ))
        checkpoint(conn)
        info = {
            "path": destination,
            "db_bytes": db_size_bytes(conn),
            "schema_version": int(conn.execute("SELECT MAX(version) FROM schema_version").fetchone()[0]),
            "params": {
                "target_msgs": target_msgs, "frag_size": frag_size,
                "content_chars": content_chars, "raw_chars": raw_chars,
                "extra_topics": extra_topics, "extra_msgs": extra_msgs,
            },
            "counts": {key: value for key, value in meta.items() if key != "target_rows"},
            "positions": history_positions(meta["target_rows"]),
        }
        target_rows = meta["target_rows"]
        positions = info["positions"]
        # 期望页（原查询）在任何计时之前算好，作为等价性 golden。
        expected: dict[str, Any] = {}
        for name, cursor in positions.items():
            rows = raw_original_rows(conn, HISTORY_TOPIC, cursor, 200)
            page = page_from_rows(rows, 200)
            expected[name] = {
                "ids": page_ids(page),
                "signature": page_signature(page),
                "has_more": page["has_more"],
            }
        info["expected"] = expected
        # 供后续克隆的定位信息（不要放进最终 JSON）
        info["_positions"] = positions
        return info
    finally:
        conn.close()


def _execution_plan(conn: sqlite3.Connection, sql: str, params: Sequence[Any]) -> list[str]:
    try:
        return [str(row[3]) for row in conn.execute("EXPLAIN QUERY PLAN " + sql, params).fetchall()]
    except sqlite3.Error as exc:
        return [f"ERROR: {exc}"]


def _plan_original(conn: sqlite3.Connection, topic: str,
                   cursor: tuple[str, str] | None) -> list[str]:
    where = "fragment_id IN (SELECT id FROM fragments WHERE topic_id = ?)"
    params: list[Any] = [topic]
    if cursor is not None:
        where += " AND (created_at < ? OR (created_at = ? AND id < ?))"
        params.extend([cursor[0], cursor[0], cursor[1]])
    params.append(201)
    return _execution_plan(
        conn,
        "SELECT id, role, content, content_type, created_at, raw, turn_id"
        " FROM messages WHERE " + where +
        " ORDER BY created_at DESC, id DESC LIMIT ?",
        params,
    )


def _timed_sql(conn: sqlite3.Connection, fn: Callable[[], Any]) -> tuple[float, Any, dict]:
    queries: list[str] = []
    conn.set_trace_callback(queries.append)
    try:
        started = time.perf_counter_ns()
        value = fn()
        elapsed = (time.perf_counter_ns() - started) / 1e6
    finally:
        conn.set_trace_callback(None)
    return round(elapsed, 3), value, _sql_classify(queries)


def measure_production_call(fn: Callable[[], Any]) -> tuple[float, Any]:
    """正式计时：只包住被测生产函数本身，不做任何统计、包装、追踪或校验。

    与 `_timed_sql` 的区别：不设 `set_trace_callback`、不遍历/编码返回值；返回
    `(elapsed_ms, result)`，`result` 只在计时结束之后供摘要/正确性校验使用。
    """
    started = time.perf_counter_ns()
    result = fn()
    elapsed = (time.perf_counter_ns() - started) / 1e6
    return round(elapsed, 3), result


def _history_arm_call(arm: str, conn: sqlite3.Connection, topic: str,
                      cursor: tuple[str, str] | None) -> tuple[Callable[[], Any], Callable[[Any], dict]]:
    if arm == "implementation":
        return (
            lambda: history_method_page(conn, topic, cursor),
            lambda value: value,
        )
    if arm == "original":
        return (
            lambda: page_from_rows(raw_original_rows(conn, topic, cursor, 200), 200),
            lambda value: value,
        )
    if arm == "index_only":
        return (
            lambda: page_from_rows(raw_original_rows(conn, topic, cursor, 200), 200),
            lambda value: value,
        )
    if arm == "query_adjust":
        return (
            lambda: page_from_rows(window_rows(conn, topic, cursor, 200), 200),
            lambda value: value,
        )
    if arm == "final":
        return (
            lambda: history_method_page(conn, topic, cursor),
            lambda value: value,
        )
    raise ValueError(arm)


def _measure_history_size(template: Path, target_msgs: int) -> dict:
    base = make_history_base(
        template, new_workdir("history-base") / f"h{target_msgs}.db",
        target_msgs=target_msgs,
    )
    positions: dict[str, tuple[str, str] | None] = base["positions"]
    expected = base["expected"]
    final_available = ARGS.label.upper() not in ("B", "BASE")
    arms = ["implementation", "original", "index_only", "query_adjust"]
    if final_available:
        arms.append("final")
    stock_conn = clone_db(Path(base["path"]), new_workdir("history-arm") / f"stock-{target_msgs}.db")
    query_conn = clone_db(Path(base["path"]), new_workdir("history-arm") / f"query-{target_msgs}.db")
    index_conn = clone_db(Path(base["path"]), new_workdir("history-arm") / f"index-{target_msgs}.db")
    index_name = "idx_messages_fragment_created"
    index_build_ms = None
    index_bytes = None
    upgrade_ms = None
    try:
        started = time.perf_counter_ns()
        index_conn.execute(
            "CREATE INDEX IF NOT EXISTS " + index_name +
            " ON messages(fragment_id, created_at, id)"
        )
        index_conn.commit()
        index_build_ms = round((time.perf_counter_ns() - started) / 1e6, 3)
        index_bytes = index_size_bytes(index_conn, index_name)
        checkpoint(index_conn)
        # 已是最新版本时的启动迁移检查成本（真实 apply_migrations；T 若加迁移会体现在这里）
        started = time.perf_counter_ns()
        logging.disable(logging.CRITICAL)
        try:
            apply_migrations(index_conn)
        finally:
            logging.disable(logging.NOTSET)
        upgrade_ms = round((time.perf_counter_ns() - started) / 1e6, 3)
    finally:
        pass

    connections = {
        "implementation": stock_conn,
        "original": query_conn,
        "index_only": index_conn,
        "query_adjust": query_conn,
        "final": stock_conn,
    }
    db_bytes = {
        "stock": db_size_bytes(stock_conn),
        "index": db_size_bytes(index_conn),
        "query": db_size_bytes(query_conn),
    }
    # 每个 (arm, position) 的样本与计数
    samples: dict[tuple[str, str], list[float]] = {}
    preview_samples: dict[str, list[float]] = {}
    sql_sets: dict[tuple[str, str], list[dict]] = {}
    ids_hashes: dict[tuple[str, str], list[str]] = {}
    signatures: dict[tuple[str, str], str] = {}
    equivalent: dict[tuple[str, str], bool] = {}
    rows_returned: dict[tuple[str, str], int] = {}
    errors: list[str] = []
    warmups = ARGS.warmups
    repeats = max(ARGS.repeats, ARGS.key_repeats) if target_msgs >= 50000 else ARGS.repeats
    arm_order = list(arms)
    for round_index in range(warmups + repeats):
        rotation = round_index % len(arm_order)
        order = arm_order[rotation:] + arm_order[:rotation]
        for position_name, cursor in positions.items():
            for arm in order:
                key = (arm, position_name)
                call, _normalise = _history_arm_call(arm, connections[arm], HISTORY_TOPIC, cursor)
                try:
                    elapsed, value, sql = _timed_sql(connections[arm], call)
                except Exception as exc:  # noqa: BLE001 - 记录失败臂，不吞掉整轮
                    errors.append(f"{arm}/{position_name}/{round_index}: {type(exc).__name__}: {exc}")
                    continue
                ids = page_ids(value)
                if arm == "implementation":
                    turn_ids = sorted({str(item.get("turn_id") or "") for item in value.get("messages") or []} - {""})
                    if turn_ids:
                        # 预览子指标只计时生产调用：计时区间内不挂 trace callback、不做统计。
                        preview_elapsed, _previews = measure_production_call(
                            lambda: tool_records.previews_for_turns(connections[arm], turn_ids)
                        )
                    else:
                        preview_elapsed = 0.0
                    if round_index >= warmups:
                        preview_samples.setdefault(position_name, []).append(preview_elapsed)
                if arm in ("implementation", "final"):
                    ids_hashes.setdefault(key, []).append(page_signature(value))
                else:
                    ids_hashes.setdefault(key, []).append(page_signature(value))
                if round_index >= warmups:
                    samples.setdefault(key, []).append(elapsed)
                    sql_sets.setdefault(key, []).append(sql)
                    rows_returned[key] = len(value.get("messages") or [])
                    expected_ids = expected[position_name]["ids"]
                    equivalent[key] = ids == expected_ids
                    signatures[key] = page_signature(value)
    # 预览 SQL 次数：独立统计轮（trace callback 不进入任何计时区间）。
    preview_sql_counts: dict[str, dict] = {}
    for position_name, cursor in positions.items():
        page = history_method_page(stock_conn, HISTORY_TOPIC, cursor, 200)
        turn_ids = sorted({str(item.get("turn_id") or "") for item in page.get("messages") or []} - {""})
        if turn_ids:
            preview_sql_counts[position_name] = measure_sql_count(
                stock_conn,
                lambda ids=turn_ids: tool_records.previews_for_turns(stock_conn, ids),
            )["classified"]
    # 内存轮：implementation 每个位置
    memory: dict[str, list[int]] = {}
    for position_name, cursor in positions.items():
        for _ in range(ARGS.memory_repeats):
            try:
                memory.setdefault(position_name, []).append(peak_bytes(
                    lambda: history_method_page(stock_conn, HISTORY_TOPIC, cursor, 200)
                ))
            except Exception as exc:  # noqa: BLE001
                errors.append(f"memory/{position_name}: {type(exc).__name__}: {exc}")
    # 写入耗时：真实 MemoryWriter，各写 100 条（分别在不带 / 带候选索引的库上）
    write_metrics: dict[str, Any] = {}
    for label, conn in (("stock", stock_conn), ("index", index_conn)):
        try:
            write_metrics[label] = _measure_message_writes(conn, HISTORY_TOPIC, count=100)
        except Exception as exc:  # noqa: BLE001
            write_metrics[label] = {"error": f"{type(exc).__name__}: {exc}"}
    # 查询计划（每位置）
    plans = {
        "original": {name: _plan_original(query_conn, HISTORY_TOPIC, cursor)
                     for name, cursor in positions.items()},
    }
    # 组装 arm 表
    arm_out: dict[str, Any] = {}
    for arm in arms:
        positions_out: dict[str, Any] = {}
        for position_name, cursor in positions.items():
            key = (arm, position_name)
            entry = summarize(samples.get(key, []))
            entry["rows_returned"] = rows_returned.get(key)
            entry["sql"] = merge_counts(sql_sets.get(key, []))
            entry["equivalent_to_golden"] = bool(equivalent.get(key, False))
            entry["signature"] = signatures.get(key)
            entry["signature_stable"] = len(set(ids_hashes.get(key, []))) <= 1
            positions_out[position_name] = entry
        arm_out[arm] = positions_out
    implementation = arm_out.get("implementation", {})
    for position_name in positions:
        if position_name in preview_samples:
            implementation[position_name]["previews_ms"] = summarize(preview_samples[position_name])
            implementation[position_name]["previews_sql"] = preview_sql_counts.get(position_name)
    out = {
        "target_msgs": target_msgs,
        "db_bytes": db_bytes,
        "base": {
            "counts": base["counts"],
            "positions": {
                name: (None if cursor is None else {"created_at": cursor[0], "id": cursor[1]})
                for name, cursor in positions.items()
            },
        },
        "sampling": {
            "warmups": warmups,
            "repeats": repeats,
            "key_scenario": target_msgs >= 50000,
            "memory_repeats": ARGS.memory_repeats,
            "arm_order_rotated": True,
            "previews_timing": "measure_production_call (no trace/statistics inside the timed span)",
            "previews_sql": "separate untimed SQL-count round",
        },
        "arms": arm_out,
        "final_available": final_available,
        "execution_plans": plans,
        "index": {
            "name": index_name,
            "definition": "messages(fragment_id, created_at, id)",
            "build_ms": index_build_ms,
            "size_bytes": index_bytes,
            "db_bytes_with_index": db_bytes.get("index"),
            "stock_db_bytes": db_bytes.get("stock"),
            "apply_migrations_noop_ms": upgrade_ms,
        },
        "message_write": write_metrics,
        "peak_memory": {
            position: summarize_bytes(values) for position, values in memory.items()
        },
        "errors": errors,
    }
    stock_conn.close()
    query_conn.close()
    index_conn.close()
    return out


def _measure_message_writes(conn: sqlite3.Connection, topic: str, *, count: int = 100) -> dict:
    """真实写入路径（MemoryWriter.append_message，逐条 autocommit），只写 200 字正文。"""
    fragments = FragmentManager(conn)
    writer = MemoryWriter(conn, fragments)
    fragments.get_or_create_open(topic)
    samples: list[float] = []
    for index in range(count):
        started = time.perf_counter_ns()
        writer.append_message(
            topic_id=topic,
            role="user" if index % 2 == 0 else "assistant",
            content=history_content(index, 200),
            content_type="text",
            turn_id=f"write{index:09d}",
        )
        samples.append(round((time.perf_counter_ns() - started) / 1e6, 3))
    return {
        **summarize(samples),
        "count": count,
        "total_ms": round(sum(samples), 3),
        "sql_per_message": None,
    }


def run_history_scenario(template: Path) -> dict:
    sizes = _int_list(ARGS.history_sizes)
    out: dict[str, Any] = {
        "parameters": {
            "sizes": sizes,
            "frag_size": 10,
            "content_chars": 200,
            "same_timestamp_every": 5,
            "page_limit": 200,
            "positions": ["latest", "second", "middle", "earliest"],
            "arms": {
                "implementation": "生产 session_messages_page()（B 为原始实现，T 为最终实现）",
                "original": "B 原始 SQL（IN 子查询 + ORDER BY created_at,id）",
                "index_only": "原始 SQL + messages(fragment_id, created_at, id) 候选索引",
                "query_adjust": "探针的片段窗口查询（只用既有索引；逐页与原始结果比 ID/顺序）",
                "final": "T 的生产实现；B 上不可用",
            },
            "repeats": ARGS.repeats,
            "key_repeats": ARGS.key_repeats,
            "warmups": ARGS.warmups,
            "fresh_connections": "原 / 索引 / 查询臂各用独立克隆库",
        },
        "sizes": {},
    }
    for size in sizes:
        out["sizes"][str(size)] = _measure_history_size(template, size)
    if not ARGS.skip_extra:
        out["extra"] = run_history_extra(template)
    return out


def _history_special(template: Path, name: str, *, target_msgs: int,
                     content_chars: int = 200, raw_chars: int = 0,
                     extra_topics: int = 0, extra_msgs: int = 0,
                     positions_wanted: Sequence[str] = ("latest", "middle", "earliest")) -> dict:
    base = make_history_base(
        template, new_workdir("history-special") / f"{name}.db",
        target_msgs=target_msgs, content_chars=content_chars, raw_chars=raw_chars,
        extra_topics=extra_topics, extra_msgs=extra_msgs,
    )
    conn = clone_db(Path(base["path"]), new_workdir("history-special") / f"{name}-run.db")
    try:
        positions = {key: base["positions"][key] for key in positions_wanted}
        cases: dict[str, Any] = {}
        for position_name, cursor in positions.items():
            method_times: list[float] = []
            query_times: list[float] = []
            window_times: list[float] = []
            method_sigs: list[str] = []
            equivalent = True
            for round_index in range(ARGS.warmups + ARGS.repeats):
                method_elapsed, method_page, method_sql = _timed_sql(
                    conn, lambda: history_method_page(conn, HISTORY_TOPIC, cursor, 200)
                )
                query_elapsed, query_page, query_sql = _timed_sql(
                    conn, lambda: page_from_rows(raw_original_rows(conn, HISTORY_TOPIC, cursor, 200), 200)
                )
                window_elapsed, window_page, window_sql = _timed_sql(
                    conn, lambda: page_from_rows(window_rows(conn, HISTORY_TOPIC, cursor, 200), 200)
                )
                if round_index >= ARGS.warmups:
                    method_times.append(method_elapsed)
                    query_times.append(query_elapsed)
                    window_times.append(window_elapsed)
                    method_sigs.append(page_signature(method_page))
                    equivalent = equivalent and page_ids(window_page) == page_ids(query_page)
            cases[position_name] = {
                "method": summarize(method_times),
                "query_original": summarize(query_times),
                "query_window": summarize(window_times),
                "query_original_sql": method_sql,
                "window_equivalent": equivalent,
                "signature_stable": len(set(method_sigs)) <= 1,
            }
        return {
            "name": name,
            "params": base["params"],
            "db_bytes": base["db_bytes"],
            "cases": cases,
        }
    finally:
        conn.close()


def run_history_extra(template: Path) -> dict:
    out: dict[str, Any] = {}
    out["long_content"] = _history_special(
        template, "long-content", target_msgs=5000, content_chars=8000,
        positions_wanted=("latest", "middle", "earliest"),
    )
    out["large_raw"] = _history_special(
        template, "large-raw", target_msgs=5000, raw_chars=8192,
        positions_wanted=("latest", "middle", "earliest"),
    )
    out["many_topics"] = _history_special(
        template, "many-topics", target_msgs=1000, extra_topics=200, extra_msgs=250,
        positions_wanted=("latest", "middle", "earliest"),
    )
    out["composite"] = run_history_composite(template)
    return out


# ---------------------------------------------------------------------------
# 互动执行记录（decorate_messages / _load_groups）
# ---------------------------------------------------------------------------

EXEC_BOARD_ID = "board_exec"


def _execution_patterns() -> list[dict]:
    return [
        {"attempts": 1, "final": "completed", "retry": None, "source": "confirm"},
        {"attempts": 2, "final": "completed", "source": "resume",
         "retry": {"status": "completed", "attempts": 1, "manual": 0, "last_error": ""}},
        {"attempts": 3, "final": "completed", "source": "manual_retry",
         "retry": {"status": "completed", "attempts": 2, "manual": 1, "last_error": "turn_failed"}},
        {"attempts": 4, "final": "completed", "source": "resume",
         "retry": {"status": "completed", "attempts": 3, "manual": 0, "last_error": "turn_failed"}},
        {"attempts": 3, "final": "failed", "source": "resume",
         "retry": {"status": "exhausted", "attempts": 3, "manual": 0, "last_error": "turn_failed"}},
        {"attempts": 2, "final": "running", "source": "resume", "retry": None,
         "auth_versions": (1, 2)},
        {"attempts": 1, "final": "completed", "source": "confirm", "retry": None,
         "old_format": True},
    ]


def seed_execution_records(conn: sqlite3.Connection, *, exec_count: int,
                           page_exec: int = 5, page_text: int = 195,
                           cross_topic_every: int = 20) -> dict:
    """话题累计 exec_count 条执行消息；当前页恰好 page_exec 条 + page_text 条普通消息。"""
    base_sec = 1767225600
    board_stamp = _stamp(base_sec)
    target_topic = RECORDS_TOPIC
    moved_topic = "t_exec_moved"
    insert_rows(conn, "boards", [{
        "id": EXEC_BOARD_ID, "title": "执行记录基准", "created_at": board_stamp,
        "updated_at": board_stamp, "meta": "{}",
    }])
    insert_rows(conn, "nodes", [
        {"id": target_topic, "type": "topic", "name": "执行记录话题", "meta": "{}",
         "created_at": board_stamp, "updated_at": board_stamp},
        {"id": moved_topic, "type": "topic", "name": "跨话题移动", "meta": "{}",
         "created_at": board_stamp, "updated_at": board_stamp},
    ])
    patterns = _execution_patterns()
    records: list[dict] = []
    message_specs: list[dict] = []
    remaining = max(0, exec_count - page_exec)
    pattern_index = 0
    record_index = 0
    while remaining > 0:
        pattern = patterns[pattern_index % len(patterns)]
        pattern_index += 1
        attempts = min(int(pattern["attempts"]), remaining)
        if attempts <= 0:
            break
        records.append({
            "index": record_index,
            "pattern": pattern,
            "attempts": attempts,
            "submission_id": f"s{record_index:06d}",
            "intent_id": f"i{record_index:06d}",
            "source": pattern.get("source") or "confirm",
            "old_format": bool(pattern.get("old_format")),
            "auth_versions": pattern.get("auth_versions"),
            "final": pattern.get("final") or "completed",
            "retry": pattern.get("retry"),
        })
        remaining -= attempts
        record_index += 1
    for _ in range(page_exec):
        records.append({
            "index": record_index,
            "pattern": {"attempts": 1, "final": "completed", "retry": None, "source": "confirm"},
            "attempts": 1,
            "submission_id": f"s{record_index:06d}",
            "intent_id": f"i{record_index:06d}",
            "source": "confirm",
            "old_format": False,
            "auth_versions": None,
            "final": "completed",
            "retry": None,
            "page_record": True,
        })
        record_index += 1
    # 先生成消息规格，再按目标 / 跨话题分片
    message_index = 0
    for record in records:
        attempts = int(record["attempts"])
        for attempt in range(1, attempts + 1):
            versions: dict[str, int] | None = None
            if record["auth_versions"]:
                versions = {record["intent_id"]: int(record["auth_versions"][min(attempt - 1, 1)])}
            elif not record["old_format"]:
                versions = {record["intent_id"]: 1}
            record_key = intent_records.build_record_key(
                record["submission_id"], [record["intent_id"]], versions
            )
            turn_id = f"turn{message_index:09d}"
            source = record["source"] if attempt == 1 else (
                "manual_retry" if record["source"] == "manual_retry" else "resume"
            )
            intent_title = [{"id": record["intent_id"], "title": f"意图 {record['intent_id']}"}]
            meta = {
                "record_key": record_key,
                "board_id": EXEC_BOARD_ID,
                "submission_id": record["submission_id"],
                "topic_id": target_topic,
                "intent_ids": [record["intent_id"]],
                "source": source,
                "turn_id": turn_id,
                "attempt": attempt,
                "retry_attempt": attempt - 1 if attempt > 1 else None,
                "retry_limit": 3,
                "authorization_versions": versions or {},
                "intent_titles": intent_title,
            }
            message_specs.append({
                "index": message_index,
                "record": record,
                "attempt": attempt,
                "turn_id": turn_id,
                "meta": meta,
                "moved": bool(
                    message_index < exec_count - page_exec
                    and cross_topic_every > 0
                    and message_index % cross_topic_every == 0
                ),
            })
            message_index += 1
    # 分片：目标话题 / 跨话题
    target_fragments: list[dict] = []
    moved_fragments: list[dict] = []
    target_counter = 0
    moved_counter = 0
    messages: list[dict] = []
    for spec in message_specs:
        stamp = base_sec + spec["index"] // 5
        if spec["moved"]:
            frag_index = moved_counter // 10
            moved_counter += 1
            fragment_id = f"mf{frag_index:07d}"
            if frag_index >= len(moved_fragments):
                moved_fragments.append({
                    "id": fragment_id, "topic_id": moved_topic,
                    "start_message_id": None, "end_message_id": None,
                    "summary": None, "summary_model": None, "summary_version": 0,
                    "created_at": _stamp(stamp), "closed_at": None, "meta": "{}",
                })
        else:
            frag_index = target_counter // 10
            target_counter += 1
            fragment_id = f"ef{frag_index:07d}"
            if frag_index >= len(target_fragments):
                target_fragments.append({
                    "id": fragment_id, "topic_id": target_topic,
                    "start_message_id": None, "end_message_id": None,
                    "summary": None, "summary_model": None, "summary_version": 0,
                    "created_at": _stamp(stamp), "closed_at": None, "meta": "{}",
                })
        message_id = f"em{spec['index']:09d}"
        messages.append({
            "id": message_id,
            "fragment_id": fragment_id,
            "role": "user",
            "content": f"执行记录 {spec['index']:06d}：按已确认范围继续执行。",
            "content_type": intent_records.CONTENT_TYPE,
            "model": None,
            "raw": json.dumps({intent_records.RAW_KEY: spec["meta"]},
                              ensure_ascii=False, separators=(",", ":")),
            "created_at": _stamp(stamp),
            "storage_tier": "hot",
            "turn_id": spec["turn_id"],
        })
    # 普通文本页消息（最后 195 条，保证当前页只有 page_exec 条执行消息）
    text_fragments: list[dict] = []
    text_start = base_sec + exec_count // 5 + 10
    for index in range(page_text):
        stamp = text_start + index
        frag_index = index // 10
        fragment_id = f"tf{frag_index:07d}"
        if frag_index >= len(text_fragments):
            text_fragments.append({
                "id": fragment_id, "topic_id": target_topic,
                "start_message_id": None, "end_message_id": None,
                "summary": None, "summary_model": None, "summary_version": 0,
                "created_at": _stamp(stamp), "closed_at": None, "meta": "{}",
            })
        messages.append({
            "id": f"tm{index:09d}",
            "fragment_id": fragment_id,
            "role": "user" if index % 2 == 0 else "assistant",
            "content": history_content(index, 200),
            "content_type": "text",
            "model": None,
            "raw": "{}",
            "created_at": _stamp(stamp),
            "storage_tier": "hot",
            "turn_id": f"textturn{index:09d}",
        })
    for fragment in target_fragments + moved_fragments + text_fragments:
        frag_messages = [item for item in messages if item["fragment_id"] == fragment["id"]]
        if frag_messages:
            fragment["start_message_id"] = frag_messages[0]["id"]
            fragment["end_message_id"] = frag_messages[-1]["id"]
            fragment["closed_at"] = _stamp(base_sec + exec_count // 5 + page_text + 10)
    if text_fragments:
        text_fragments[-1]["closed_at"] = None
    if moved_fragments:
        moved_fragments[-1]["closed_at"] = None
    if target_fragments and not text_fragments:
        target_fragments[-1]["closed_at"] = None

    turn_by_record_attempt = {
        (int(spec["record"]["index"]), int(spec["attempt"])): spec["turn_id"]
        for spec in message_specs
    }
    submissions: list[dict] = []
    intents: list[dict] = []
    intent_turns: list[dict] = []
    retries: list[dict] = []
    executions: list[dict] = []
    journals: list[dict] = []
    submission_turns: list[dict] = []
    for record in records:
        record_index = int(record["index"])
        stamp = _stamp(base_sec + record_index)
        final_status = str(record["final"])
        intent_status = "completed" if final_status == "completed" else (
            "running" if final_status == "running" else "failed"
        )
        applied = json.dumps({"cardIds": [f"result-{record_index:06d}"]},
                             ensure_ascii=False) if intent_status == "completed" else "{}"
        intents.append({
            "id": record["intent_id"], "board_id": EXEC_BOARD_ID,
            "submission_id": record["submission_id"],
            "title": f"执行意图 {record_index:06d}",
            "summary": "基准合成意图", "status": intent_status,
            "applied": applied,
            "reason": "" if intent_status == "completed" else "turn_failed",
            "created_at": stamp, "updated_at": stamp,
        })
        submission_status = "succeeded" if final_status == "completed" else (
            "running" if final_status == "running" else "failed"
        )
        submissions.append({
            "id": record["submission_id"], "board_id": EXEC_BOARD_ID,
            "seq": record_index + 1, "status": submission_status,
            "before_state": "{}", "after_state": "{}", "visible": "{}",
            "expressions": "[]", "baseline": "{}", "delivery": "{}",
            "content_hash": "", "created_at": stamp,
        })
        latest_turn = turn_by_record_attempt.get(
            (record_index, int(record["attempts"])), f"turn{record_index:09d}"
        )
        intent_turns.append({
            "intent_id": record["intent_id"], "board_id": EXEC_BOARD_ID,
            "submission_id": record["submission_id"], "turn_id": latest_turn,
            "attempt": int(record["attempts"]),
            "source": "manual_retry" if record["source"] == "manual_retry" else "confirm",
            "status": "active" if final_status == "running" else "failed",
            "reason": "" if final_status == "completed" else "turn_failed",
            "created_at": stamp, "updated_at": stamp,
        })
        if record.get("retry"):
            retry = record["retry"]
            retries.append({
                "id": f"r{record_index:06d}",
                "series_id": f"series{record_index:06d}",
                "board_id": EXEC_BOARD_ID,
                "submission_id": record["submission_id"],
                "intent_id": record["intent_id"],
                "authorization_version": (record.get("auth_versions") or [1])[0]
                if record.get("auth_versions") else 1,
                "attempts": int(retry.get("attempts") or 0),
                "manual_attempts": int(retry.get("manual") or 0),
                "retry_limit": 3,
                "status": str(retry.get("status") or "pending"),
                "last_error": str(retry.get("last_error") or ""),
                "next_action": "auto",
                "retryable": 1,
                "turn_id": latest_turn,
                "created_at": stamp, "updated_at": stamp,
            })
        for attempt in range(1, int(record["attempts"]) + 1):
            execution_status = "completed" if (
                attempt == int(record["attempts"]) and final_status == "completed"
            ) else ("running" if attempt == int(record["attempts"]) and final_status == "running"
                    else "failed")
            executions.append({
                "id": f"e{record_index:06d}_{attempt}",
                "intent_id": record["intent_id"], "board_id": EXEC_BOARD_ID,
                "attempt": attempt, "status": execution_status,
                "plan": "{}", "steps": "[]", "checkpoints": "[]",
                "result": applied if execution_status == "completed" else "{}",
                "error": "" if execution_status == "completed" else "turn_failed",
                "created_at": stamp, "updated_at": stamp,
            })
            journal_turn = turn_by_record_attempt.get(
                (record_index, attempt),
                f"turn{record_index * int(record['attempts']) + attempt - 1:09d}",
            )
            journal_status = "completed" if (
                attempt == int(record["attempts"]) and final_status == "completed"
            ) else ("running" if attempt == int(record["attempts"]) and final_status == "running"
                    else "failed")
            journals.append({
                "turn_id": journal_turn, "message": "基准轮次",
                "topic_id": target_topic, "notify": 0, "status": journal_status,
                "created_at": stamp, "updated_at": stamp,
                "ended_at": stamp if journal_status != "running" else None,
                "reason": "" if journal_status == "completed" else "turn_failed",
            })
            submission_turns.append({
                "submission_id": record["submission_id"], "turn_id": journal_turn,
                "resume_state": "{}", "created_at": stamp,
            })
    insert_rows(conn, "fragments", target_fragments + moved_fragments + text_fragments)
    insert_rows(conn, "messages", messages)
    insert_rows(conn, "board_submissions", submissions)
    insert_rows(conn, "board_intents", intents)
    insert_rows(conn, "board_intent_turns", intent_turns)
    insert_rows(conn, "board_intent_retries", retries)
    insert_rows(conn, "board_executions", executions)
    insert_rows(conn, "turn_journal", journals)
    insert_rows(conn, "board_submission_turns", submission_turns)
    return {
        "exec_count": exec_count,
        "records": len(records),
        "messages": len(messages),
        "page_exec": page_exec,
        "page_text": page_text,
        "intents": len(intents),
        "submissions": len(submissions),
        "retries": len(retries),
        "executions": len(executions),
        "cross_topic_messages": sum(1 for spec in message_specs if spec["moved"]),
        "old_format_records": sum(1 for record in records if record.get("old_format")),
        "page_record_ids": [record["submission_id"] for record in records if record.get("page_record")],
        "pattern_counts": dict(Counter(str(record["pattern"].get("final")) for record in records)),
    }


def make_records_base(template: Path, destination: Path, exec_count: int) -> dict:
    conn = clone_db(template, destination)
    try:
        meta = seed_transaction(conn, lambda c: seed_execution_records(c, exec_count=exec_count))
        checkpoint(conn)
        page = history_method_page(conn, RECORDS_TOPIC, None, 200)
        info = {
            "path": destination,
            "db_bytes": db_size_bytes(conn),
            "meta": {key: value for key, value in meta.items() if key != "page_record_ids"},
            "page": page,
            "page_digest": digest({
                "ids": page_ids(page),
                "signature": page_signature(page),
            }),
            "table_counts": {
                table: count_rows(conn, table) for table in (
                    "messages", "fragments", "board_intents", "board_intent_turns",
                    "board_intent_retries", "board_executions", "board_submissions",
                    "turn_journal", "board_submission_turns",
                )
            },
        }
        return info
    finally:
        conn.close()


def _table_from_sql(sql: str) -> str:
    low = str(sql or "").lower()
    index = low.find(" from ")
    if index < 0:
        return "?"
    rest = low[index + 6:].lstrip()
    name = rest.split(None, 1)[0] if rest else "?"
    return name.strip('"[]') or "?"


def run_records_case(base: Mapping[str, Any], *, repeats: int, warmups: int,
                     key: bool = False) -> dict:
    page = base["page"]
    conn = clone_db(Path(base["path"]), new_workdir("records-run") / f"r{base['meta']['exec_count']}.db")
    try:
        samples: list[float] = []
        load_group_samples: list[float] = []
        sql_sets: list[dict] = []
        query_counts: list[dict] = []
        table_rows: list[dict] = []
        digests: list[str] = []
        statuses: dict = {}
        decorated_last: list[dict] = []
        memory_samples: list[int] = []
        original_query = intent_records._query
        original_load_groups = intent_records._RecordContext._load_groups
        try:
            for round_index in range(warmups + repeats):
                query_sql: list[str] = []
                query_rows: list[tuple[str, int]] = []
                load_times: list[float] = []

                def wrapped_query(query_conn, sql, params=()):
                    rows = original_query(query_conn, sql, params)
                    query_sql.append(str(sql))
                    query_rows.append((_table_from_sql(sql), len(rows)))
                    return rows

                def wrapped_load_groups(self, messages, metas):
                    started = time.perf_counter_ns()
                    value = original_load_groups(self, messages, metas)
                    load_times.append(round((time.perf_counter_ns() - started) / 1e6, 3))
                    return value

                intent_records._query = wrapped_query
                intent_records._RecordContext._load_groups = wrapped_load_groups
                try:
                    elapsed, decorated, sql = _timed_sql(
                        conn,
                        lambda: intent_records.decorate_messages(
                            conn, page["messages"], topic_id=RECORDS_TOPIC
                        ),
                    )
                finally:
                    intent_records._query = original_query
                    intent_records._RecordContext._load_groups = original_load_groups
                decorated_last = decorated
                if round_index >= warmups:
                    samples.append(elapsed)
                    load_group_samples.extend(load_times)
                    sql_sets.append(sql)
                    query_counts.append({"calls": len(query_sql), "rows": len(query_rows)})
                    rows_by_table: Counter[str] = Counter()
                    for table, row_count in query_rows:
                        rows_by_table[table] += row_count
                    table_rows.append(dict(rows_by_table))
                    digests.append(digest(decorated))
                    statuses = dict(Counter(
                        str((item.get("intent_execution") or {}).get("status") or "")
                        for item in decorated if item.get("intent_execution")
                    ))
            for _ in range(ARGS.memory_repeats):
                memory_samples.append(peak_bytes(
                    lambda: intent_records.decorate_messages(
                        conn, page["messages"], topic_id=RECORDS_TOPIC
                    )
                ))
        finally:
            intent_records._query = original_query
            intent_records._RecordContext._load_groups = original_load_groups
        row_aggregate: dict[str, Any] = {}
        for table in sorted({key for rows in table_rows for key in rows}):
            values = [int(rows.get(table, 0)) for rows in table_rows]
            row_aggregate[table] = (
                values[0] if len(set(values)) == 1 else {
                    "median": int(statistics.median(values)),
                    "min": min(values), "max": max(values), "samples": values,
                }
            )
        return {
            **summarize(samples),
            "load_groups_ms": summarize(load_group_samples),
            "sql": merge_counts(sql_sets),
            "query_calls": merge_counts([{"calls": item["calls"]} for item in query_counts]),
            "rows_by_table": row_aggregate,
            "decorated_count": len([item for item in decorated_last if item.get("intent_execution")]),
            "statuses": statuses,
            "digest": digests[0] if digests else None,
            "digest_stable": len(set(digests)) <= 1,
            "peak_memory": summarize_bytes(memory_samples),
            "page_messages": len(page["messages"]),
            "key_scenario": bool(key),
            "db_bytes": base["db_bytes"],
            "table_counts": base["table_counts"],
            "meta": base["meta"],
        }
    finally:
        conn.close()


def run_records_scenario(template: Path) -> dict:
    sizes = _int_list(ARGS.records_sizes)
    out: dict[str, Any] = {
        "parameters": {
            "sizes": sizes,
            "page_limit": 200,
            "page_exec_records": 5,
            "page_text_messages": 195,
            "frag_size": 10,
            "cross_topic_every": 20,
            "coverage": [
                "no retry", "auto retry", "manual retry",
                "multiple failures then success", "failed after retries",
                "different authorization versions", "old record_key format",
                "cross-topic moved messages",
            ],
            "repeats": ARGS.repeats, "key_repeats": ARGS.key_repeats,
            "warmups": ARGS.warmups,
        },
        "sizes": {},
    }
    for size in sizes:
        base = make_records_base(
            template, new_workdir("records-base") / f"r{size}.db", size
        )
        out["sizes"][str(size)] = run_records_case(
            base,
            repeats=max(ARGS.repeats, ARGS.key_repeats) if size >= 10000 else ARGS.repeats,
            warmups=ARGS.warmups,
            key=size >= 10000,
        )
    return out


# ---------------------------------------------------------------------------
# 工具预览
# ---------------------------------------------------------------------------
#
# 2026-12-15 收尾修正（见 docs/performance/phase2.md「收尾复测」）：
#
# * 正式计时轮（measure_production_call）只调用真实生产函数
#   tool_records.previews_for_turns()；计时区间内不包装 _preview/_preview_from_row、
#   不做 UTF-8 编码统计、不重新序列化/遍历结果、不开 tracemalloc、不挂 SQL trace
#   callback、不算摘要、不做正确性校验。
# * 传输量、SQL 次数、峰值内存、摘要与正确性校验在独立轮次完成（measure_* 函数）。
# * 传输统计包装的是**连接**（execute/fetch* 实际交给 Python 的行列数据），不依赖
#   任何一版的派生函数：B 的主查询返回 output 全文，S/T 的主查询返回
#   substr/length/has_nul，两者都能得到非零且可比的值。
# * 探针对 B 与 S/T 都只读：不修改生产代码，也不依赖 T 才有的私有函数。


PREVIEW_FIELDS = (
    "id", "turn_id", "call_id", "seq", "tool_name", "title", "status", "error",
    "duration_ms", "truncated", "output_missing", "missing_reason", "output_chars",
    "preview", "created_at", "code", "category", "recoverable", "result_status",
)


class _TransferStats:
    """连接级传输统计：SQLite 实际交给 Python 的行/列数据（字符数与 UTF-8 字节数）。"""

    def __init__(self) -> None:
        self.sql_calls = 0
        self.rows = 0
        self.cells = 0
        self.chars = 0
        self.bytes = 0
        self.int_cells = 0
        self.blob_bytes = 0
        self.full_output_chars = 0
        self.full_output_bytes = 0
        self.full_output_queries = 0
        self.full_output_rows = 0
        self.preview_chars = 0
        self.preview_bytes = 0
        self.queries: dict[str, dict] = {}

    def query(self, sql: str) -> dict:
        key = " ".join(str(sql or "").split())
        entry = self.queries.get(key)
        if entry is None:
            entry = {
                "sql": key[:240], "calls": 0, "rows": 0, "chars": 0, "bytes": 0,
                "full_output_chars": 0, "full_output_queries": 0,
            }
            self.queries[key] = entry
        entry["calls"] += 1
        return entry

    def summary(self) -> dict:
        return {
            "sql_calls": self.sql_calls,
            "rows_to_python": self.rows,
            "cells_to_python": self.cells,
            "chars_to_python": self.chars,
            "bytes_to_python": self.bytes,
            "int_cells_to_python": self.int_cells,
            "blob_bytes_to_python": self.blob_bytes,
            "full_output_chars_to_python": self.full_output_chars,
            "full_output_bytes_to_python": self.full_output_bytes,
            "full_output_queries": self.full_output_queries,
            "full_output_rows": self.full_output_rows,
            "full_output_read_calls": self.full_output_queries,
            "preview_chars_to_python": self.preview_chars,
            "preview_bytes_to_python": self.preview_bytes,
            "queries": [dict(entry) for entry in self.queries.values()],
        }


class _TransferCursor:
    """包装 sqlite3.Cursor：在 fetch* 时累计返回给 Python 的数据量（仅供统计轮）。"""

    def __init__(self, cursor: sqlite3.Cursor, stats: _TransferStats, sql: str) -> None:
        self._cursor = cursor
        self._stats = stats
        self._query = stats.query(sql)
        self._names = [str(column[0]).lower() for column in (cursor.description or [])]
        if "output" in self._names:
            stats.full_output_queries += 1
            self._query["full_output_queries"] += 1

    def _accumulate(self, rows: Sequence[Any]) -> None:
        stats = self._stats
        query = self._query
        stats.rows += len(rows)
        query["rows"] += len(rows)
        for row in rows:
            values = tuple(row)
            stats.cells += len(values)
            for name, value in zip(self._names, values):
                if isinstance(value, str):
                    chars = len(value)
                    byte_len = len(value.encode("utf-8"))
                    stats.chars += chars
                    stats.bytes += byte_len
                    query["chars"] += chars
                    query["bytes"] += byte_len
                    if name == "output":
                        stats.full_output_chars += chars
                        stats.full_output_bytes += byte_len
                        stats.full_output_rows += 1
                        query["full_output_chars"] += chars
                    elif name == "preview":
                        stats.preview_chars += chars
                        stats.preview_bytes += byte_len
                elif isinstance(value, int):
                    stats.int_cells += 1
                elif isinstance(value, (bytes, bytearray, memoryview)):
                    stats.blob_bytes += len(bytes(value))

    def fetchall(self) -> list[Any]:
        rows = self._cursor.fetchall()
        self._accumulate(rows)
        return rows

    def fetchone(self) -> Any:
        row = self._cursor.fetchone()
        if row is not None:
            self._accumulate([row])
        return row

    def fetchmany(self, size: int | None = None) -> list[Any]:
        rows = self._cursor.fetchmany(size) if size is not None else self._cursor.fetchmany()
        self._accumulate(rows)
        return rows

    def __iter__(self):
        for row in self._cursor:
            self._accumulate([row])
            yield row

    def __getattr__(self, name: str) -> Any:
        return getattr(self._cursor, name)


class _TransferConnection:
    """包装 sqlite3.Connection：只拦截 execute 统计返回数据，其余属性原样透传。"""

    def __init__(self, conn: sqlite3.Connection, stats: _TransferStats) -> None:
        self._conn = conn
        self._stats = stats

    def execute(self, sql: str, parameters: Any = ()) -> _TransferCursor:
        self._stats.sql_calls += 1
        return _TransferCursor(self._conn.execute(sql, parameters), self._stats, sql)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._conn, name)


def _result_payload(previews: Sequence[Mapping[str, Any]]) -> dict:
    """生产函数返回对象的大小（只在统计轮/计时之外调用）。"""
    preview_chars = 0
    preview_bytes = 0
    output_chars_sum = 0
    for item in previews:
        text = "" if item.get("preview") is None else str(item.get("preview"))
        preview_chars += len(text)
        preview_bytes += len(text.encode("utf-8"))
        output_chars_sum += int(item.get("output_chars") or 0)
    payload = json.dumps(previews, ensure_ascii=False, sort_keys=True, default=str)
    return {
        "records": len(previews),
        "preview_chars": preview_chars,
        "preview_bytes": preview_bytes,
        "output_chars_sum": output_chars_sum,
        "payload_chars": len(payload),
        "payload_bytes": len(payload.encode("utf-8")),
    }


def measure_transfer(
    conn: sqlite3.Connection,
    fn: Callable[[sqlite3.Connection], Any],
    *,
    rounds: int = 3,
) -> dict:
    """独立传输统计轮：调用生产函数，统计 SQLite 实际交给 Python 的行/列数据。"""
    db_samples: list[dict] = []
    result_samples: list[dict] = []
    for _ in range(max(1, int(rounds))):
        stats = _TransferStats()
        previews = fn(_TransferConnection(conn, stats))
        db_samples.append(stats.summary())
        result_samples.append(_result_payload(previews))
    return {
        "rounds": len(db_samples),
        "stable": len({json.dumps(item, sort_keys=True) for item in db_samples}) == 1,
        "db_to_python": db_samples[0],
        "result": result_samples[0],
        "samples": db_samples,
        "result_samples": result_samples,
        "note": (
            "db_to_python 为连接级实测：SELECT 结果实际交给 Python 的行/列数据"
            "（chars 为 Unicode 字符数，bytes 为 UTF-8 字节数）；"
            "full_output_read_calls 是投影里含 output 全文列的查询次数"
            "（B 每次 1 次；S/T 常态 0 次，仅含 U+0000 时有 1 次批量回退）。"
            "result 为生产函数返回对象的大小，在计时之外统计。"
        ),
    }


def measure_sql_count(conn: sqlite3.Connection, fn: Callable[[], Any]) -> dict:
    """独立 SQL 计数轮：set_trace_callback 只在这里开启，不用于计时。"""
    queries: list[str] = []
    conn.set_trace_callback(queries.append)
    try:
        fn()
    finally:
        conn.set_trace_callback(None)
    normalized = [" ".join(str(item).split()) for item in queries if str(item or "").strip()]
    return {
        "statements": len(normalized),
        "classified": _sql_classify(normalized),
        "queries": [item[:240] for item in normalized],
    }


def measure_peak_memory(fn: Callable[[], Any]) -> int:
    """独立 tracemalloc 峰值轮（不混入计时）。"""
    return peak_bytes(fn)


def measure_correctness(
    conn: sqlite3.Connection,
    turn_ids: Sequence[str],
    previews: Sequence[Mapping[str, Any]],
) -> dict:
    """计时之外的预览正确性校验：字段/顺序、预览与 output_chars 对库内原文、详情完整。"""
    ids = [str(t) for t in turn_ids if str(t or "")]
    expected: dict[str, dict] = {}
    ordered_ids: list[str] = []
    if ids:
        placeholders = ",".join("?" for _ in ids)
        rows = conn.execute(
            "SELECT id, length(output) AS output_len,"
            " substr(COALESCE(output, ''), 1, ?) AS expected_preview,"
            " instr(CAST(output AS BLOB), X'00') > 0 AS has_nul"
            " FROM tool_records WHERE turn_id IN (" + placeholders + ")"
            " ORDER BY created_at ASC, seq ASC",
            (tool_records.PREVIEW_CHARS, *ids),
        ).fetchall()
        for row in rows:
            record_id = str(row["id"])
            ordered_ids.append(record_id)
            if row["has_nul"]:
                full_row = conn.execute(
                    "SELECT output FROM tool_records WHERE id = ?", (record_id,)
                ).fetchone()
                raw = "" if full_row is None or full_row["output"] is None else str(full_row["output"])
                expected[record_id] = {
                    "output_len": len(raw),
                    "expected_preview": raw[: tool_records.PREVIEW_CHARS],
                }
            else:
                expected[record_id] = {
                    "output_len": int(row["output_len"] or 0),
                    "expected_preview": (
                        "" if row["expected_preview"] is None else str(row["expected_preview"])
                    ),
                }
    by_id = {str(item.get("id")): item for item in previews}
    checks: dict[str, Any] = {
        "record_count": len(previews),
        "expected_record_count": len(expected),
        "record_count_ok": len(previews) == len(expected),
        "fields_ok": all(list(item.keys()) == list(PREVIEW_FIELDS) for item in previews),
        "order_ok": [str(item.get("id")) for item in previews] == ordered_ids,
        "preview_matches_db": all(
            str(item.get("preview") or "") == expected[str(item.get("id"))]["expected_preview"]
            for item in previews if str(item.get("id")) in expected
        ),
        "output_chars_matches_db": all(
            int(item.get("output_chars") or 0) == expected[str(item.get("id"))]["output_len"]
            for item in previews if str(item.get("id")) in expected
        ),
        "preview_len_ok": all(
            len(str(item.get("preview") or "")) == min(tool_records.PREVIEW_CHARS,
                                                           int(item.get("output_chars") or 0))
            for item in previews
        ),
        "output_chars_non_negative": all(
            int(item.get("output_chars") or 0) >= 0 for item in previews
        ),
    }
    detail_id = (
        max(previews, key=lambda item: int(item.get("output_chars") or 0))["id"]
        if previews else None
    )
    detail = tool_records.get_record(conn, detail_id) if detail_id else None
    raw = ""
    if detail_id:
        raw_row = conn.execute(
            "SELECT output FROM tool_records WHERE id = ?", (detail_id,)
        ).fetchone()
        raw = "" if raw_row is None or raw_row["output"] is None else str(raw_row["output"])
    detail_output = "" if detail is None else str(detail.get("output") or "")
    checks["detail_id"] = detail_id
    checks["detail_output_len"] = len(detail_output) if detail is not None else None
    checks["detail_output_complete"] = detail is not None and detail_output == raw
    checks["detail_output_chars_ok"] = (
        detail is not None and int(detail.get("output_chars") or 0) == len(raw)
    )
    checks["detail_preview_ok"] = (
        detail is not None and detail.get("preview") == raw[: tool_records.PREVIEW_CHARS]
    )
    flag_keys = (
        "record_count_ok", "fields_ok", "order_ok", "preview_matches_db",
        "output_chars_matches_db", "preview_len_ok", "output_chars_non_negative",
        "detail_output_complete", "detail_output_chars_ok", "detail_preview_ok",
    )
    checks["all_ok"] = all(bool(checks[key]) for key in flag_keys)
    checks["by_id_count"] = len(by_id)
    return checks


def preview_output(index: int, chars: int, *, edge: str = "normal") -> str:
    if edge == "normal":
        text = (f"工具输出 {index:04d}：" + "这是固定长度的工具结果，用于预览基准。" * 2000)
        return (text + "补" * chars)[:chars]
    if edge == "chinese_emoji":
        return ("中文工具输出😀🎯：" + "内容" * (chars // 2) + "补" * chars)[:chars]
    if edge == "combining":
        return ("e\u0301a\u0308o\u0308" * (chars // 3 + 2))[:chars]
    if edge == "nul":
        return ("abc\x00def" + "x" * chars)[:chars]
    if edge == "truncated":
        return (f"超长输出 {index}：" + "截断正文" * 2000 + "补" * chars)[:chars]
    return ""


def seed_previews(conn: sqlite3.Connection, *, turns: int, chars: int) -> dict:
    base_sec = 1767225600
    topic = PREVIEW_TOPIC
    stamp = _stamp(base_sec)
    insert_rows(conn, "nodes", [{
        "id": topic, "type": "topic", "name": "预览基准", "meta": "{}",
        "created_at": stamp, "updated_at": stamp,
    }])
    fragments = [{
        "id": "pf0000000", "topic_id": topic, "start_message_id": None,
        "end_message_id": None, "summary": None, "summary_model": None,
        "summary_version": 0, "created_at": stamp, "closed_at": None, "meta": "{}",
    }]
    turn_ids = [f"pt{turn:05d}" for turn in range(turns)]
    messages: list[dict] = []
    for index in range(200):
        messages.append({
            "id": f"pm{index:09d}", "fragment_id": "pf0000000",
            "role": "user" if index % 2 == 0 else "assistant",
            "content": history_content(index, 200), "content_type": "text",
            "model": None, "raw": "{}", "created_at": _stamp(base_sec + index),
            "storage_tier": "hot", "turn_id": turn_ids[index % len(turn_ids)],
        })
    records: list[dict] = []
    for index, turn_id in enumerate(turn_ids):
        output = preview_output(index, chars)
        records.append({
            "id": f"tr{index:05d}", "turn_id": turn_id, "topic_id": topic,
            "call_id": f"call{index:05d}", "seq": index,
            "tool_name": "read_file", "arguments": "{}", "output": output,
            "status": "success", "error": "", "duration_ms": index,
            "truncated": 0, "output_missing": 0, "missing_reason": "",
            "created_at": _stamp(base_sec + index),
            "code": None, "category": None, "recoverable": None,
            "result_status": None,
        })
    fragments[0]["start_message_id"] = messages[0]["id"]
    fragments[0]["end_message_id"] = messages[-1]["id"]
    insert_rows(conn, "fragments", fragments)
    insert_rows(conn, "messages", messages)
    insert_rows(conn, "tool_records", records)
    return {
        "turns": turns, "chars": chars, "outputs": [len(row["output"]) for row in records],
        "turn_ids": turn_ids,
    }


def make_previews_base(template: Path, destination: Path, *, turns: int, chars: int) -> dict:
    conn = clone_db(template, destination)
    try:
        meta = seed_transaction(conn, lambda c: seed_previews(c, turns=turns, chars=chars))
        checkpoint(conn)
        page = history_method_page(conn, PREVIEW_TOPIC, None, 200)
        info = {
            "path": destination, "meta": meta, "page": page,
            "db_bytes": db_size_bytes(conn),
            "page_turn_ids": sorted({str(item.get("turn_id") or "") for item in page["messages"]} - {""}),
        }
        return info
    finally:
        conn.close()


def run_previews_case(base: Mapping[str, Any], *, repeats: int, warmups: int,
                      key: bool = False) -> dict:
    conn = clone_db(Path(base["path"]), new_workdir("previews-run") / "p.db")
    try:
        turn_ids = list(base["page_turn_ids"])
        samples: list[float] = []
        history_samples: list[float] = []
        digest_values: list[str] = []
        memory_samples: list[int] = []
        # 1) 正式计时：只调用生产 previews_for_turns；计时区间内无包装/追踪/统计。
        for round_index in range(warmups + repeats):
            elapsed, previews = measure_production_call(
                lambda: tool_records.previews_for_turns(conn, turn_ids)
            )
            if round_index >= warmups:
                samples.append(elapsed)
                # 摘要只在计时结束之后计算（不进入 elapsed）。
                digest_values.append(digest(previews))
        # 2) 历史页（真实 session_messages_page，内部含预览）单独循环、同样只计时生产调用。
        for round_index in range(warmups + repeats):
            elapsed, _page = measure_production_call(
                lambda: history_method_page(conn, PREVIEW_TOPIC, None, 200)
            )
            if round_index >= warmups:
                history_samples.append(elapsed)
        # 3) 独立统计轮：传输量（连接级）/ SQL 次数 / tracemalloc 峰值。
        transfer = measure_transfer(
            conn, lambda c: tool_records.previews_for_turns(c, turn_ids),
            rounds=ARGS.preview_transfer_rounds,
        )
        sql = measure_sql_count(
            conn, lambda: tool_records.previews_for_turns(conn, turn_ids)
        )
        for _ in range(ARGS.memory_repeats):
            memory_samples.append(measure_peak_memory(
                lambda: tool_records.previews_for_turns(conn, turn_ids)
            ))
        # 4) 计时之外：摘要稳定性、正确性校验、详情读取。
        previews = tool_records.previews_for_turns(conn, turn_ids)
        checks = measure_correctness(conn, turn_ids, previews)
        detail_id = checks.get("detail_id")
        detail_times: list[float] = []
        if detail_id:
            for _ in range(5):
                elapsed, _detail = measure_production_call(
                    lambda: tool_records.get_record(conn, detail_id)
                )
                detail_times.append(elapsed)
        return {
            **summarize(samples),
            "sampling": {
                "warmups": warmups,
                "repeats": repeats,
                "key_scenario": bool(key),
                "timer": "time.perf_counter_ns() around tool_records.previews_for_turns() only",
                "timed_span_excludes": [
                    "_preview/_preview_from_row wrapping",
                    "utf-8 encode length statistics",
                    "result re-serialisation",
                    "result traversal",
                    "tracemalloc",
                    "sql statistics",
                    "set_trace_callback",
                    "digest",
                    "correctness checks",
                ],
                "history_page_repeats": len(history_samples),
                "transfer_rounds": transfer["rounds"],
                "sql_count_rounds": 1,
                "memory_repeats": ARGS.memory_repeats,
                "detail_repeats": len(detail_times),
            },
            "history_page_ms": summarize(history_samples),
            # 兼容旧字段名：现在是连接级独立统计轮实测（B 与 S/T 都非零、口径一致）。
            "db_to_python_chars": summarize_bytes(
                [item["chars_to_python"] for item in transfer["samples"]]
            ),
            "db_to_python_bytes": summarize_bytes(
                [item["bytes_to_python"] for item in transfer["samples"]]
            ),
            "transfer": transfer,
            "sql": sql,
            "record_count": {"n": len(previews)},
            "preview_digest": digest_values[0] if digest_values else None,
            "digest_stable": len(set(digest_values)) <= 1,
            "peak_memory": summarize_bytes(memory_samples),
            "detail": {
                "id": detail_id,
                "median_ms": round(statistics.median(detail_times), 3) if detail_times else None,
                "samples_ms": [round(value, 3) for value in detail_times],
                "checks": {
                    name: checks.get(name) for name in (
                        "detail_output_len", "detail_output_complete",
                        "detail_output_chars_ok", "detail_preview_ok",
                    )
                },
            },
            "checks": checks,
            "key_scenario": bool(key),
            "db_bytes": base["db_bytes"],
            "params": {"turns": base["meta"]["turns"], "chars": base["meta"]["chars"]},
        }
    finally:
        conn.close()


#: 总字符数不超过该阈值（20×400、20×4,000、100×4,000）的小规模格点用更多正式样本降噪。
PREVIEW_SMALL_VOLUME = 500_000


def preview_warmups() -> int:
    """工具预览热身轮数：至少 3 轮（--warmups 更大时取大）。"""
    return max(int(ARGS.warmups), int(ARGS.preview_warmups))


def preview_repeats(turns: int, chars: int) -> int:
    """工具预览正式轮数：小规模 40、大规模 20（--repeats 更大时取大）。"""
    volume = int(turns) * int(chars)
    if volume <= PREVIEW_SMALL_VOLUME:
        return max(int(ARGS.repeats), int(ARGS.preview_repeats_small))
    return max(int(ARGS.repeats), int(ARGS.preview_repeats_large))


def run_previews_scenario(template: Path) -> dict:
    specs = _preview_list(ARGS.preview_sizes)
    warmups = preview_warmups()
    out: dict[str, Any] = {
        "parameters": {
            "specs": [f"{turns}x{chars}" for turns, chars in specs],
            "page_limit": 200,
            "preview_chars": tool_records.PREVIEW_CHARS,
            "warmups": warmups,
            "small_volume_threshold_chars": PREVIEW_SMALL_VOLUME,
            "repeats_small": ARGS.preview_repeats_small,
            "repeats_large": ARGS.preview_repeats_large,
            "transfer_rounds": ARGS.preview_transfer_rounds,
            "memory_repeats": ARGS.memory_repeats,
            "timing": "生产函数调用本身（perf_counter_ns）；统计/摘要/校验在计时之外",
            "statistics_rounds": "传输量、SQL 次数、tracemalloc 峰值、摘要、正确性各自独立轮次",
        },
        "cases": {},
    }
    for turns, chars in specs:
        name = f"{turns}x{chars}"
        base = make_previews_base(
            template, new_workdir("previews-base") / f"{name}.db",
            turns=turns, chars=chars,
        )
        key = turns >= 100 and chars >= 40000
        out["cases"][name] = run_previews_case(
            base, repeats=preview_repeats(turns, chars),
            warmups=warmups, key=key,
        )
    if not ARGS.skip_extra:
        out["edges"] = make_preview_edges(template)
    return out


def make_preview_edges(template: Path) -> dict:
    """清理 / 缺失 / 截断 / 中文 Emoji / 组合字符 / 嵌入 U+0000 / 失败记录 的正确性。"""
    conn = clone_db(template, new_workdir("previews-edge") / "edge.db")
    try:
        base_sec = 1767225600
        topic = PREVIEW_TOPIC
        stamp = _stamp(base_sec)
        insert_rows(conn, "nodes", [{
            "id": topic, "type": "topic", "name": "预览边界", "meta": "{}",
            "created_at": stamp, "updated_at": stamp,
        }])
        edges = [
            ("normal", "success", preview_output(0, 500), 0, 0, ""),
            ("truncated", "success", preview_output(1, 2000, edge="truncated"), 1, 0, ""),
            ("chinese_emoji", "success", preview_output(2, 500, edge="chinese_emoji"), 0, 0, ""),
            ("combining", "success", preview_output(4, 500, edge="combining"), 0, 0, ""),
            ("nul", "success", preview_output(3, 500, edge="nul"), 0, 0, ""),
            ("failed", "failed", "", 0, 0, "permission_denied"),
            ("missing", "success", "", 0, 1, "setting"),
            ("retention", "success", "", 0, 1, "retention"),
        ]
        messages: list[dict] = []
        records: list[dict] = []
        for index, (name, status, output, truncated, missing, reason) in enumerate(edges):
            turn_id = f"edge{index:02d}"
            messages.append({
                "id": f"edgepm{index:02d}", "fragment_id": None,
                "role": "user", "content": f"边界消息 {name}", "content_type": "text",
                "model": None, "raw": "{}", "created_at": _stamp(base_sec + index),
                "storage_tier": "hot", "turn_id": turn_id,
            })
            records.append({
                "id": f"edge{index:02d}", "turn_id": turn_id, "topic_id": topic,
                "call_id": f"edgecall{index:02d}", "seq": index,
                "tool_name": "read_file", "arguments": "{}", "output": output,
                "status": status, "error": reason, "duration_ms": index,
                "truncated": truncated, "output_missing": missing,
                "missing_reason": reason, "created_at": _stamp(base_sec + index - 100000),
                "code": None, "category": None, "recoverable": None, "result_status": None,
            })
        insert_rows(conn, "messages", messages)
        insert_rows(conn, "tool_records", records)
        checkpoint(conn)
        turn_ids = [f"edge{index:02d}" for index in range(len(edges))]
        raw_outputs = {
            str(row["id"]): ("" if row["output"] is None else str(row["output"]))
            for row in records
        }
        previews = tool_records.previews_for_turns(conn, turn_ids)
        previews_second = tool_records.previews_for_turns(conn, turn_ids)
        details = {item["id"]: tool_records.get_record(conn, item["id"]) for item in previews}
        detail_checks: dict[str, dict] = {}
        for item in previews:
            record_id = str(item["id"])
            full = details.get(record_id) or {}
            raw = raw_outputs.get(record_id, "")
            detail_checks[record_id] = {
                "output_complete": full.get("output") == raw,
                "output_chars_ok": int(full.get("output_chars") or 0) == len(raw),
                "preview_ok": full.get("preview") == raw[: tool_records.PREVIEW_CHARS],
            }
        # 清理：created_at 早于 cutoff 且 output_missing=0 的行会被 prune_outputs 处理
        # （含 failed 行：它 output 空、output_missing=0，同样会被置为 missing/retention）。
        expected_pruned = [
            f"edge{index:02d}" for index, (name, status, output, truncated, missing, reason)
            in enumerate(edges) if not missing
        ]
        prune_conn = clone_db(Path(TMP_ROOT / "previews-edge" / "edge.db"),
                              new_workdir("previews-edge") / "prune.db")
        try:
            started = time.perf_counter_ns()
            pruned = tool_records.prune_outputs(prune_conn, 1, now=datetime(2026, 1, 2, tzinfo=timezone.utc))
            prune_ms = round((time.perf_counter_ns() - started) / 1e6, 3)
            after = tool_records.previews_for_turns(prune_conn, turn_ids)
            checkpoint(prune_conn)
        finally:
            prune_conn.close()
        after_missing = [item["id"] for item in after if item["output_missing"]]
        nul_index = next(index for index, edge in enumerate(edges) if edge[0] == "nul")
        nul_id = f"edge{nul_index:02d}"
        nul_preview = next((item for item in previews if item["id"] == nul_id), {})
        checks: dict[str, Any] = {
            "all_have_preview": all("preview" in item for item in previews),
            "fields_ok": all(list(item.keys()) == list(PREVIEW_FIELDS) for item in previews),
            "nul_preserved": any("\x00" in str(item.get("preview") or "") for item in previews),
            "emoji_preserved": any("😀" in str(item.get("preview") or "") for item in previews),
            "combining_preserved": any("e\u0301" in str(item.get("preview") or "") for item in previews),
            "chinese_preserved": any("中文工具输出" in str(item.get("preview") or "") for item in previews),
            "truncated_flag": any(item.get("truncated") for item in previews),
            "failed_status": any(item.get("status") == "failed" for item in previews),
            "missing_flag": any(item.get("output_missing") for item in previews),
            "missing_reason_setting": any(item.get("missing_reason") == "setting" for item in previews),
            "missing_reason_retention": any(item.get("missing_reason") == "retention" for item in previews),
            "preview_matches_raw_slice": all(
                str(item.get("preview") or "")
                == raw_outputs.get(str(item["id"]), "")[: tool_records.PREVIEW_CHARS]
                for item in previews
            ),
            "output_chars_matches_raw_len": all(
                int(item.get("output_chars") or 0) == len(raw_outputs.get(str(item["id"]), ""))
                for item in previews
            ),
            "nul_output_chars": int(nul_preview.get("output_chars") or 0),
            "nul_preview_len": len(str(nul_preview.get("preview") or "")),
            "details_complete": all(all(values.values()) for values in detail_checks.values()),
            "repeat_digest_stable": digest(previews) == digest(previews_second),
            "prune_cleared": pruned == len(expected_pruned),
            "prune_after_missing_ids_ok": sorted(after_missing) == sorted(turn_ids),
        }
        checks["all_ok"] = all(
            bool(value) for value in checks.values() if isinstance(value, bool)
        )
        return {
            "records": len(records),
            "turn_ids": turn_ids,
            "previews": previews,
            "previews_digest": digest(previews),
            "details": {
                key: {
                    "output_len": len(str((value or {}).get("output") or "")),
                    "output_chars": int((value or {}).get("output_chars") or 0),
                    "output_sha256": hashlib.sha256(
                        str((value or {}).get("output") or "").encode("utf-8")
                    ).hexdigest(),
                    "arguments": (value or {}).get("arguments"),
                } for key, value in details.items()
            },
            "detail_checks": detail_checks,
            "prune": {
                "pruned": pruned,
                "expected_pruned": expected_pruned,
                "ms": prune_ms,
                "after_missing": after_missing,
            },
            "checks": checks,
        }
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# 组合场景：附件 + 执行记录 + 媒体事实 + 工具预览 + 结束事实
# ---------------------------------------------------------------------------


def seed_composite(conn: sqlite3.Connection) -> dict:
    meta = seed_execution_records(conn, exec_count=200, page_exec=5, page_text=195)
    page_turn_rows = conn.execute(
        "SELECT turn_id FROM messages ORDER BY created_at DESC, id DESC LIMIT 200"
    ).fetchall()
    page_turn_ids = sorted({str(row["turn_id"]) for row in page_turn_rows if row["turn_id"]})
    records: list[dict] = []
    for index, turn_id in enumerate(page_turn_ids):
        records.append({
            "id": f"ctr{index:05d}", "turn_id": turn_id, "topic_id": RECORDS_TOPIC,
            "call_id": f"ccall{index:05d}", "seq": index, "tool_name": "read_file",
            "arguments": "{}", "output": preview_output(index, 4000),
            "status": "success", "error": "", "duration_ms": index,
            "truncated": 0, "output_missing": 0, "missing_reason": "",
            "created_at": _stamp(1767225600 + index),
            "code": None, "category": None, "recoverable": None, "result_status": None,
        })
    insert_rows(conn, "tool_records", records)
    message_rows = conn.execute(
        "SELECT id, turn_id FROM messages ORDER BY created_at DESC, id DESC LIMIT 100"
    ).fetchall()
    attachments: list[dict] = []
    for index, row in enumerate(message_rows):
        attachments.append({
            "id": f"att{index:04d}", "message_id": str(row["id"]),
            "turn_id": str(row["turn_id"]), "topic_id": RECORDS_TOPIC,
            "kind": "reference", "original_name": f"材料{index:03d}.txt",
            "stored_path": None, "source_path": f"D:/qio-dev/_scratch/p2-d/missing-{index}.txt",
            "size_bytes": 1024 + index, "mtime": None, "sha256": None,
            "state": "missing", "error": "源文件已不在原位",
            "created_at": _stamp(1767225600 + index),
            "updated_at": _stamp(1767225600 + index),
            "source_attachment_id": None,
        })
    insert_rows(conn, "attachments", attachments)
    updated = 0
    for row in conn.execute(
        "SELECT id, raw FROM messages ORDER BY created_at DESC, id DESC LIMIT 20"
    ).fetchall():
        try:
            raw = json.loads(row["raw"] or "{}")
        except (TypeError, ValueError):
            raw = {}
        raw["media_facts"] = [{
            "id": f"att{updated % 100:04d}", "label": f"材料{updated:03d}.txt",
            "source": "image_delivered", "read": True, "bytes": 2048,
            "at": _stamp(1767225600 + updated),
        }]
        conn.execute("UPDATE messages SET raw = ? WHERE id = ?",
                     (json.dumps(raw, ensure_ascii=False), row["id"]))
        updated += 1
    meta["tool_records"] = len(records)
    meta["attachments"] = len(attachments)
    meta["media_facts"] = updated
    meta["page_turn_ids"] = page_turn_ids
    return meta


def make_composite_base(template: Path, destination: Path) -> dict:
    conn = clone_db(template, destination)
    try:
        meta = seed_transaction(conn, seed_composite)
        checkpoint(conn)
        page = history_method_page(conn, RECORDS_TOPIC, None, 200)
        info = {
            "path": destination, "meta": meta, "page": page,
            "db_bytes": db_size_bytes(conn),
            "page_turn_ids": sorted({str(item.get("turn_id") or "") for item in page["messages"]} - {""}),
        }
        return info
    finally:
        conn.close()


def run_history_composite(template: Path) -> dict:
    base = make_composite_base(template, new_workdir("history-composite") / "composite.db")
    conn = clone_db(Path(base["path"]), new_workdir("history-composite") / "run.db")
    attachments = AttachmentService(conn, TMP_ROOT / "data")
    journal = TurnJournal(conn)
    try:
        messages = base["page"]["messages"]
        turn_ids = base["page_turn_ids"]
        samples: list[float] = []
        parts: dict[str, list[float]] = {
            "method": [], "previews": [], "attachments": [],
            "decorate": [], "media_facts": [], "turn_facts": [],
        }
        digests: list[str] = []
        memory_samples: list[int] = []
        last_result: dict = {}

        # 组合页正式计时：每一步都只计时生产调用（measure_production_call，计时区间无
        # trace callback/统计）；SQL 次数在下面的独立统计轮里单独数。
        def composite_call(record_parts: bool) -> dict:
            started = time.perf_counter_ns()
            method_elapsed, method_page = measure_production_call(
                lambda: history_method_page(conn, RECORDS_TOPIC, None, 200)
            )
            page_messages = method_page["messages"]
            preview_elapsed, previews = measure_production_call(
                lambda: tool_records.previews_for_turns(conn, turn_ids)
            )
            attach_elapsed, attachment_map = measure_production_call(
                lambda: attachments.payloads_for_messages(page_messages)
            )
            enriched = []
            for message in page_messages:
                items = attachment_map.get(str(message.get("id") or ""))
                if items:
                    updated = dict(message)
                    updated["attachments"] = items
                    enriched.append(updated)
                else:
                    enriched.append(message)
            decorate_elapsed, decorated = measure_production_call(
                lambda: intent_records.decorate_messages(
                    conn, enriched, topic_id=RECORDS_TOPIC
                )
            )
            media_elapsed, media_decorated = measure_production_call(
                lambda: message_media_facts.decorate_messages(conn, decorated)
            )
            facts_elapsed, facts = measure_production_call(
                lambda: journal.facts(turn_ids)
            )
            total_elapsed = round((time.perf_counter_ns() - started) / 1e6, 3)
            if record_parts:
                parts["method"].append(method_elapsed)
                parts["previews"].append(preview_elapsed)
                parts["attachments"].append(attach_elapsed)
                parts["decorate"].append(decorate_elapsed)
                parts["media_facts"].append(media_elapsed)
                parts["turn_facts"].append(facts_elapsed)
            return {
                "total_ms": total_elapsed,
                "messages": len(media_decorated),
                "decorated": sum(1 for item in media_decorated if item.get("intent_execution")),
                "media_facts": sum(1 for item in media_decorated if item.get("media_facts")),
                "attachments": sum(len(items) for items in attachment_map.values()),
                "previews": len(previews),
                "turn_facts": len(facts),
                "sql": dict(composite_sql),
                "digest": digest({
                    "ids": page_ids({"messages": media_decorated}),
                    "decorated": [
                        {
                            "id": item.get("id"),
                            "status": (item.get("intent_execution") or {}).get("status"),
                            "media": len(item.get("media_facts") or []),
                            "attachments": len(item.get("attachments") or []),
                        } for item in media_decorated
                    ],
                    "previews": [(item.get("id"), item.get("output_chars")) for item in previews],
                }),
            }

        # 独立 SQL 统计轮：各步分别测一次（trace callback 只在这个轮次里开启，不计时）。
        composite_sql: dict[str, dict] = {
            "method": measure_sql_count(
                conn, lambda: history_method_page(conn, RECORDS_TOPIC, None, 200)
            )["classified"],
            "previews": measure_sql_count(
                conn, lambda: tool_records.previews_for_turns(conn, turn_ids)
            )["classified"],
            "attachments": measure_sql_count(
                conn, lambda: attachments.payloads_for_messages(messages)
            )["classified"],
            "decorate": measure_sql_count(
                conn, lambda: intent_records.decorate_messages(conn, messages, topic_id=RECORDS_TOPIC)
            )["classified"],
            "media_facts": measure_sql_count(
                conn, lambda: message_media_facts.decorate_messages(conn, messages)
            )["classified"],
            "turn_facts": measure_sql_count(
                conn, lambda: journal.facts(turn_ids)
            )["classified"],
        }
        for round_index in range(ARGS.warmups + ARGS.repeats):
            result = composite_call(round_index >= ARGS.warmups)
            if round_index >= ARGS.warmups:
                samples.append(result["total_ms"])
                digests.append(result["digest"])
                last_result = result
        for _ in range(ARGS.memory_repeats):
            memory_samples.append(peak_bytes(lambda: composite_call(False)))
        return {
            "params": {
                "exec_messages": 200, "page_exec_records": 5,
                "page_text_messages": 195, "attachments": 100,
                "tool_records": len(turn_ids), "media_facts": 20,
                "turn_journal_rows": 200,
            },
            "db_bytes": base["db_bytes"],
            "total": summarize(samples),
            "parts": {key: summarize(values) for key, values in parts.items()},
            "sql": composite_sql,
            "sql_note": "独立统计轮（trace callback 只在该轮开启）；计时轮内无 trace/统计",
            "digest": digests[0] if digests else None,
            "digest_stable": len(set(digests)) <= 1,
            "peak_memory": summarize_bytes(memory_samples),
            "last_result": {key: value for key, value in last_result.items() if key != "digest"},
        }
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# 对比与主入口
# ---------------------------------------------------------------------------


def _get_path(node: Any, path: str) -> Any:
    current = node
    for part in path.split("."):
        if not isinstance(current, Mapping) or part not in current:
            return None
        current = current[part]
    return current


def _walk_metrics(node: Any, path: str = "") -> Iterable[tuple[str, Mapping[str, Any]]]:
    if isinstance(node, Mapping):
        if "samples_ms" in node and "median_ms" in node:
            yield path, node
            return
        for key, value in node.items():
            child = f"{path}.{key}" if path else str(key)
            yield from _walk_metrics(value, child)


def compare_reports(before: Mapping[str, Any], after: Mapping[str, Any]) -> dict:
    settings_before = before.get("settings") or {}
    settings_after = after.get("settings") or {}
    environment_before = before.get("environment") or {}
    environment_after = after.get("environment") or {}
    def comparable_env(env: Mapping[str, Any]) -> dict:
        kept = dict(env)
        kept.pop("process", None)
        kept.pop("python_executable", None)
        return kept

    same_settings = settings_before == settings_after
    same_environment = comparable_env(environment_before) == comparable_env(environment_after)
    items: list[dict] = []
    for path, metric in _walk_metrics(after.get("scenarios") or {}):
        old = _get_path(before.get("scenarios") or {}, path)
        if not isinstance(old, Mapping) or "median_ms" not in old:
            continue
        before_median = old.get("median_ms")
        after_median = metric.get("median_ms")
        reduction = None
        delta = None
        if isinstance(before_median, (int, float)) and isinstance(after_median, (int, float)):
            delta = round(float(after_median) - float(before_median), 3)
            if float(before_median) != 0:
                reduction = round((float(before_median) - float(after_median))
                                  / float(before_median) * 100.0, 2)
        items.append({
            "path": path,
            "unit": "ms",
            "before_n": old.get("n"),
            "after_n": metric.get("n"),
            "before_median": before_median,
            "after_median": after_median,
            "delta_ms": delta,
            "reduction_pct": reduction,
        })
    digest_diffs: list[dict] = []

    def walk_digests(node: Any, path: str = "") -> Iterable[tuple[str, str, Any]]:
        if isinstance(node, Mapping):
            for key in ("digest", "preview_digest", "page_digest", "signature"):
                if key in node and isinstance(node[key], (str, dict, list)):
                    yield path, key, node[key]
            for key, value in node.items():
                child = f"{path}.{key}" if path else str(key)
                yield from walk_digests(value, child)

    for path, key, value in walk_digests(after.get("scenarios") or {}):
        old_value = _get_path(before.get("scenarios") or {}, path + ("." + key if path else key))
        if old_value is not None and old_value != value:
            digest_diffs.append({"path": path, "field": key,
                                 "before": old_value, "after": value})
    return {
        "before_label": before.get("label"),
        "after_label": after.get("label"),
        "before_sha": (before.get("repo") or {}).get("sha"),
        "after_sha": (after.get("repo") or {}).get("sha"),
        "settings_same": same_settings,
        "environment_same": same_environment,
        "items": items,
        "digest_diffs": digest_diffs,
    }


def _print_comparison(comparison: Mapping[str, Any]) -> None:
    print("B/T comparison:")
    print("  before: {label} {sha}".format(
        label=comparison.get("before_label"), sha=comparison.get("before_sha")))
    print("  after:  {label} {sha}".format(
        label=comparison.get("after_label"), sha=comparison.get("after_sha")))
    print("  settings same: {same}; environment same: {env}".format(
        same=comparison.get("settings_same"), env=comparison.get("environment_same")))
    shown = 0
    for item in comparison.get("items") or []:
        if item.get("reduction_pct") is None:
            continue
        print("  {path}: {before:.3f} -> {after:.3f} ms ({reduction:+.1f}%)".format(
            path=item["path"], before=float(item["before_median"]),
            after=float(item["after_median"]), reduction=float(item["reduction_pct"])))
        shown += 1
        if shown >= 80:
            print("  ... (see JSON for the rest)")
            break
    if comparison.get("digest_diffs"):
        print("  output digest differences: {count}".format(
            count=len(comparison["digest_diffs"])))


def _probe_metadata() -> dict:
    return {
        "name": "QIO_Phase2_Probe.py",
        "sha256": file_sha256(Path(__file__).resolve()),
        "python": sys.version,
        "argv": sys.argv,
    }


def _settings_snapshot() -> dict:
    return {
        "scenario": ARGS.scenario,
        "sizes": ARGS.sizes,
        "history_sizes": ARGS.history_sizes,
        "records_sizes": ARGS.records_sizes,
        "preview_sizes": ARGS.preview_sizes,
        "repeats": ARGS.repeats,
        "key_repeats": ARGS.key_repeats,
        "warmups": ARGS.warmups,
        "memory_repeats": ARGS.memory_repeats,
        "preview_warmups": ARGS.preview_warmups,
        "preview_repeats_small": ARGS.preview_repeats_small,
        "preview_repeats_large": ARGS.preview_repeats_large,
        "preview_transfer_rounds": ARGS.preview_transfer_rounds,
        "no_api": bool(ARGS.no_api),
        "skip_extra": bool(ARGS.skip_extra),
        "persistence": "sqlite file + WAL",
        "api_level": "FastAPI route handler called in-process (no HTTP serialization/network)",
    }


def build_report(template: Path, template_info: Mapping[str, Any],
                 started_at: str, started_perf: float,
                 errors: list[dict]) -> dict:
    scenarios: dict[str, Any] = {}
    try:
        if ARGS.scenario in ("all", "board"):
            scenarios["board"] = run_board_scenario(template)
    except Exception as exc:  # noqa: BLE001
        errors.append({"scenario": "board", "error": f"{type(exc).__name__}: {exc}"})
        raise
    try:
        if ARGS.scenario in ("all", "history"):
            scenarios["history"] = run_history_scenario(template)
    except Exception as exc:  # noqa: BLE001
        errors.append({"scenario": "history", "error": f"{type(exc).__name__}: {exc}"})
        raise
    try:
        if ARGS.scenario in ("all", "records"):
            scenarios["records"] = run_records_scenario(template)
    except Exception as exc:  # noqa: BLE001
        errors.append({"scenario": "records", "error": f"{type(exc).__name__}: {exc}"})
        raise
    try:
        if ARGS.scenario in ("all", "previews"):
            scenarios["previews"] = run_previews_scenario(template)
    except Exception as exc:  # noqa: BLE001
        errors.append({"scenario": "previews", "error": f"{type(exc).__name__}: {exc}"})
        raise
    finished_perf = time.perf_counter()
    return {
        "probe": _probe_metadata(),
        "label": ARGS.label,
        "startedAt": started_at,
        "finishedAt": now_iso(),
        "durationSeconds": round(finished_perf - started_perf, 3),
        "environment": collect_environment(),
        "repo": collect_repo(),
        "settings": _settings_snapshot(),
        "template": dict(template_info),
        "scenarios": scenarios,
        "errors": errors,
        "method": {
            "timer": "time.perf_counter_ns()",
            "statistics": "median / P95 nearest-rank / min / max; raw samples kept",
            "warmups": ARGS.warmups,
            "repeats": ARGS.repeats,
            "key_repeats": ARGS.key_repeats,
            "memory": "tracemalloc peak in separate rounds, not mixed with timing",
            "sql": "sqlite3 set_trace_callback around the measured call",
            "fresh_clone_per_sample": "board cases; history arms use one clone per arm",
            "previews_timing": (
                "time.perf_counter_ns() around tool_records.previews_for_turns() only; "
                "no _preview wrapper, no utf-8 statistics, no result re-serialisation, "
                "no SQL trace callback, no tracemalloc, no digest/checks inside the timed span"
            ),
            "previews_statistics": (
                "transfer (row/column data returned to Python, measured by wrapping the "
                "connection), SQL count (trace callback), tracemalloc peak, digest and "
                "correctness checks each run in their own untimed rounds"
            ),
            "previews_sampling": (
                "warmups >= 3; repeats 40 for small grids (total chars <= 500,000), "
                "20 for large grids; raw samples kept; B/S/T runs alternate at process level"
            ),
        },
        "limitations": [
            "P95 with n<20 is effectively near the maximum; it is not a tail estimate.",
            "previews: the timed span covers previews_for_turns() only; history page timing (which includes previews in production) is reported separately.",
            "previews: db_to_python_chars/bytes are connection-level transfer measured in separate rounds; they are not comparable with the first full-matrix files (2026-12-14) whose values came from wrapping _preview.",
            "previews: no model calls and no HTTP layer; the result is a Python list of preview dicts.",
            "Board fresh-clone samples include a cold SQLite page cache and only 1-2 snapshots; a long-lived board with 200 snapshots may differ.",
            "Board API level calls the FastAPI route function in-process; JSON encoding and HTTP transport are excluded.",
            "History/records fixtures are synthetic and deterministic; real databases may have different fragmentation and JSON payload shapes.",
            "The query_adjust history arm is a probe-defined fragment-window query, not a production commit; it is validated only against the synthetic fixture.",
            "Index-only / query-adjust arms are treatment arms for interpretation, not claims about the final implementation.",
            "No model calls, no network, no frontend.",
        ],
    }


def main() -> int:
    started_at = now_iso()
    started_perf = time.perf_counter()
    errors: list[dict] = []
    template_path = new_workdir("template") / "template.db"
    logging.disable(logging.CRITICAL)
    try:
        global SCHEMA_VERSION
        SCHEMA_VERSION = make_template(template_path)
    finally:
        logging.disable(logging.NOTSET)
    template_info = {
        "path": str(template_path),
        "schema_version": SCHEMA_VERSION,
        "bytes": template_path.stat().st_size if template_path.exists() else None,
    }
    report = build_report(template_path, template_info, started_at, started_perf, errors)
    if ARGS.compare:
        try:
            before = json.loads(ARGS.compare.read_text(encoding="utf-8-sig"))
            comparison = compare_reports(before, report)
            report["comparison"] = comparison
            _print_comparison(comparison)
        except Exception as exc:  # noqa: BLE001
            report["comparison"] = {"error": f"{type(exc).__name__}: {exc}"}
            print("comparison failed:", exc)
    payload = json.dumps(report, ensure_ascii=False, indent=1, default=str)
    if ARGS.json_out:
        ARGS.json_out.parent.mkdir(parents=True, exist_ok=True)
        ARGS.json_out.write_text(payload, encoding="utf-8")
        print("wrote", ARGS.json_out)
        print("label", ARGS.label, "sha", (report.get("repo") or {}).get("sha"),
              "duration", report.get("durationSeconds"), "s")
        for scenario_name, scenario in (report.get("scenarios") or {}).items():
            print("scenario", scenario_name, "ok")
    else:
        print(payload)
    code = 0
    if errors:
        print("ERRORS:", json.dumps(errors, ensure_ascii=False))
        code = 1
    if ARGS.compare and isinstance(report.get("comparison"), Mapping):
        comparison = report["comparison"]
        if not comparison.get("settings_same") or not comparison.get("environment_same"):
            code = 3
        elif comparison.get("digest_diffs"):
            code = 2
    if not ARGS.keep_temp:
        shutil.rmtree(TMP_ROOT, ignore_errors=True)
    else:
        print("temp kept at", TMP_ROOT)
    return code


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:  # noqa: BLE001
        print("PROBE FAILED:", type(exc).__name__, exc, file=sys.stderr)
        import traceback
        traceback.print_exc()
        if not ARGS.keep_temp:
            print("temp at", TMP_ROOT, file=sys.stderr)
        sys.exit(1)


# === APPEND ===
