"""pytest 套件执行取证插件（由 scripts/run_backend_suite.py 以 -p qio_suite_plugin 加载）。

只在进程环境同时设置 QIO_SUITE_MANIFEST_DIR 与 QIO_SUITE_STAGE 时生效；不改变
收集/执行/退出码，只把真实收集与执行事实写到 manifest_dir/<stage>-<worker>.json：

* all_nodeids：pytest_collection_modifyitems(tryfirst) 在内置 -m/-k 过滤之前的全集；
* selected_nodeids：pytest_collection_finish 时（过滤后）实际选中的 nodeid；
* results：pytest_runtest_logreport 汇总的 setup/call/teardown 秒、outcome 等；
* database：sessionfinish 时读取 conftest 的 DB_CONN_EVENTS / DB_TEMPLATE_BUILD_MS
  （没有该模块/字段时如实写 0/null，不伪造）。

只有真正执行测试的进程写文件：
* 非 xdist 单进程（worker=main, xdist=false）写；
* xdist worker（hasattr(config, "workerinput") 或 PYTEST_XDIST_WORKER）写；
* xdist controller（有 numprocesses 且无 workerinput）不写。
文件名 <stage>-<worker>.json，sessionfinish 只写一次；runner 会读取并交叉校验。
"""

from __future__ import annotations

import json
import os
import platform
import re
import sys
import time
from pathlib import Path
from typing import Any

import pytest

SCHEMA_VERSION = 1
STAGES = {"parallel", "serial", "universe"}
_SAFE_NAME = re.compile(r"[^A-Za-z0-9_.-]+")
_STATE: dict[str, Any] = {}


def _worker_identity(config: Any) -> tuple[str | None, bool]:
    """返回 (writer id, xdist)；xdist controller 返回 (None, True)。"""
    workerinput = getattr(config, "workerinput", None)
    if isinstance(workerinput, dict) and workerinput.get("workerid"):
        return str(workerinput["workerid"]), True
    env_worker = os.environ.get("PYTEST_XDIST_WORKER")
    if env_worker:
        return env_worker, True
    numprocesses = getattr(config.option, "numprocesses", None)
    if numprocesses not in (None, "", 0, "0"):
        return None, True
    return "main", False


def _skip_reason(report: Any) -> str:
    wasxfail = getattr(report, "wasxfail", None)
    if wasxfail:
        return str(wasxfail)[:500]
    longrepr = getattr(report, "longrepr", None)
    if isinstance(longrepr, tuple):
        text = str(longrepr[2]) if len(longrepr) >= 3 else str(longrepr)
    else:
        text = "" if longrepr is None else str(longrepr)
    return text[:500]


def pytest_configure(config: Any) -> None:
    _STATE.clear()
    _STATE["active"] = False
    stage = (os.environ.get("QIO_SUITE_STAGE") or "").strip().lower()
    manifest_dir = (os.environ.get("QIO_SUITE_MANIFEST_DIR") or "").strip()
    if not manifest_dir or stage not in STAGES:
        return
    worker, is_xdist = _worker_identity(config)
    if worker is None:
        return  # xdist controller：只汇总报告，不写文件
    _STATE.update(
        {
            "active": True,
            "stage": stage,
            "manifest_dir": Path(manifest_dir),
            "worker": _SAFE_NAME.sub("_", worker) or "main",
            "xdist": is_xdist,
            "all_nodeids": [],
            "selected_nodeids": [],
            "results": {},
            "started": time.perf_counter(),
            "written": False,
        }
    )


@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(config: Any, items: Any) -> None:
    """在内置 -m/-k 过滤之前记录全集（不修改 items）。"""
    del config
    if not _STATE.get("active"):
        return
    _STATE["all_nodeids"] = [item.nodeid for item in items]


def pytest_collection_finish(session: Any) -> None:
    if not _STATE.get("active"):
        return
    _STATE["selected_nodeids"] = [item.nodeid for item in session.items]


def pytest_runtest_logreport(report: Any) -> None:
    if not _STATE.get("active"):
        return
    when = report.when
    if when not in ("setup", "call", "teardown"):
        return
    results: dict[str, dict[str, Any]] = _STATE["results"]
    entry = results.get(report.nodeid)
    if entry is None:
        entry = {
            "setup": 0.0,
            "call": 0.0,
            "teardown": 0.0,
            "outcome": "passed",
            "skip_reason": None,
            "failed_phase": None,
        }
        results[report.nodeid] = entry
    entry[when] = round(float(report.duration), 6)
    if report.failed:
        if entry["failed_phase"] is None:
            entry["failed_phase"] = when
    elif report.skipped:
        if entry["skip_reason"] is None:
            entry["skip_reason"] = _skip_reason(report)
    if entry["failed_phase"] == "call":
        entry["outcome"] = "failed"
    elif entry["failed_phase"] is not None:
        entry["outcome"] = "error"
    elif entry["skip_reason"] is not None:
        entry["outcome"] = "skipped"
    elif when == "call" and report.passed:
        entry["outcome"] = "passed"


def pytest_sessionfinish(session: Any, exitstatus: Any) -> None:
    del session
    if not _STATE.get("active") or _STATE.get("written"):
        return
    _STATE["written"] = True
    try:
        payload = _build_payload(int(exitstatus))
        _write_manifest(payload)
    except Exception as exc:  # noqa: BLE001 - 取证失败不能影响测试结果/退出码
        print(
            f"[qio_suite_plugin] WARNING failed to write worker manifest: "
            f"{type(exc).__name__}: {exc}",
            file=sys.stderr,
            flush=True,
        )


def _write_manifest(payload: dict[str, Any]) -> None:
    manifest_dir: Path = _STATE["manifest_dir"]
    manifest_dir.mkdir(parents=True, exist_ok=True)
    target = manifest_dir / f"{_STATE['stage']}-{_STATE['worker']}.json"
    tmp = manifest_dir / f".{_STATE['stage']}-{_STATE['worker']}.json.tmp"
    tmp.write_text(
        json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
        encoding="utf-8",
    )
    os.replace(tmp, target)


def _build_payload(exitstatus: int) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "stage": _STATE["stage"],
        "worker": _STATE["worker"],
        "xdist": bool(_STATE["xdist"]),
        "platform": sys.platform,
        "python": platform.python_version(),
        "all_nodeids": list(_STATE["all_nodeids"]),
        "selected_nodeids": list(_STATE["selected_nodeids"]),
        "results": _STATE["results"],
        "database": _database_stats(),
        "wall_seconds": round(time.perf_counter() - _STATE["started"], 3),
        "exitstatus": exitstatus,
    }


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _conftest_modules() -> list[Any]:
    """找已加载的 conftest 模块（pytest 可能以 conftest / tests.conftest 等名字导入）。"""
    modules: list[Any] = []
    seen: set[int] = set()
    for module in list(sys.modules.values()):
        file = getattr(module, "__file__", None)
        if not file or Path(str(file)).name != "conftest.py":
            continue
        if id(module) in seen:
            continue
        seen.add(id(module))
        modules.append(module)
    has_db_attrs = any(
        hasattr(module, "DB_CONN_EVENTS") or hasattr(module, "DB_TEMPLATE_BUILD_MS")
        for module in modules
    )
    if not has_db_attrs:
        try:
            import conftest as imported  # type: ignore[import-not-found]
        except Exception:  # noqa: BLE001 - mini 项目/无 conftest 时不得报错
            return modules
        if id(imported) not in seen:
            modules.append(imported)
    return modules


def _total_seconds(events: list[Any], mode: str) -> float | None:
    relevant = [event for event in events if isinstance(event, dict) and event.get("mode") == mode]
    if not relevant:
        return 0.0
    if not all(_is_number(event.get("duration_ms")) for event in relevant):
        return None
    return round(sum(float(event["duration_ms"]) for event in relevant) / 1000.0, 6)


def _build_seconds(raw: Any) -> float | None:
    if raw is None:
        return None
    if _is_number(raw):
        return round(float(raw) / 1000.0, 6)
    if isinstance(raw, (list, tuple, set)):
        values = list(raw)
        if not all(_is_number(value) for value in values):
            return None
        return round(sum(float(value) for value in values) / 1000.0, 6)
    return None


def _database_stats() -> dict[str, Any]:
    stats: dict[str, Any] = {
        "real_migrations": 0,
        "template_clones": 0,
        "migration_seconds": None,
        "template_clone_seconds": None,
        "template_build_seconds": None,
        "slowest_events": [],
    }
    try:
        modules = _conftest_modules()
    except Exception:  # noqa: BLE001
        modules = []
    events: list[Any] | None = None
    for module in modules:
        candidate = getattr(module, "DB_CONN_EVENTS", None)
        if isinstance(candidate, (list, tuple)):
            events = list(candidate)
            break
    raw_build_ms: Any = None
    for module in modules:
        candidate = getattr(module, "DB_TEMPLATE_BUILD_MS", None)
        if candidate is not None:
            raw_build_ms = candidate
            break
    if events is not None:
        for event in events:
            if not isinstance(event, dict):
                continue
            mode = event.get("mode")
            if mode == "real_migrations":
                stats["real_migrations"] += 1
            elif mode == "template_clone":
                stats["template_clones"] += 1
        stats["migration_seconds"] = _total_seconds(events, "real_migrations")
        stats["template_clone_seconds"] = _total_seconds(events, "template_clone")
        slowest: list[dict[str, Any]] = []
        for event in events:
            if not isinstance(event, dict):
                continue
            duration_ms = event.get("duration_ms")
            if not _is_number(duration_ms):
                continue
            nodeid = str(event.get("nodeid", ""))
            slowest.append(
                {
                    "name": nodeid,
                    "nodeid": nodeid,
                    "mode": str(event.get("mode", "")),
                    "duration_ms": round(float(duration_ms), 3),
                    "seconds": round(float(duration_ms) / 1000.0, 6),
                }
            )
        slowest.sort(key=lambda item: item["duration_ms"], reverse=True)
        stats["slowest_events"] = slowest[:10]
    stats["template_build_seconds"] = _build_seconds(raw_build_ms)
    return stats
