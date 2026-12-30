"""测试性能统计聚合器（只读聚合，不执行测试、不启动子进程）。

用法（每个完整运行结束后调用一次）::

    python scripts/test_performance.py <report_dir>

读取 ``<report_dir>/suite-run.json``、``workers/*.json`` 和
``pytest-parallel.xml`` / ``pytest-serial.xml``，写出：

* ``<report_dir>/test-performance.json``
* ``<report_dir>/test-performance-summary.md``

聚合约定：
* 每个 stage 内按 nodeid 去重（重复项记入 errors，不重复计时）；跨 stage
  的 nodeid 应互斥，重叠只记一次全局慢测试并报错，不重复计时。
* 任何缺失的测量值写 ``null`` 并列入 ``unmeasured``，不伪造墙钟/耗时。
* worker JSON / suite-run.json / JUnit 缺失或损坏时继续聚合其余输入，
  损坏项写入 ``errors``；写入采用“先临时文件再原子替换”，不会留下半截文件。
* 报告不包含日志、答案、密钥或环境变量。
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1
STAGE_ORDER = ("parallel", "serial")
EXECUTION_STAGES = ("parallel", "serial")
JUNIT_FILES = {
    "parallel": "pytest-parallel.xml",
    "serial": "pytest-serial.xml",
}
TOP_TESTS = 30
TOP_FILES = 20
TOP_PHASE = 20
TOP_EVENTS = 20
MD_TESTS = 20
MD_FILES = 20
MD_PHASE = 10
TIME_FIELD_KEYS = (
    "seconds",
    "time",
    "duration",
    "duration_seconds",
    "elapsed",
    "elapsed_seconds",
)
_OUTCOME_ALIASES = {
    "passed": "passed",
    "pass": "passed",
    "success": "passed",
    "xpassed": "passed",
    "xpass": "passed",
    "failed": "failed",
    "fail": "failed",
    "skipped": "skipped",
    "skip": "skipped",
    "xfailed": "skipped",
    "xfail": "skipped",
    "error": "errors",
    "errors": "errors",
    "errored": "errors",
}


def _rounded(value: float | int | None) -> float | None:
    if value is None:
        return None
    num = float(value)
    if not math.isfinite(num):
        return None
    return round(num, 6)


def _number(value: Any) -> float | None:
    """非负有限数字（bool 不算数字）。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    num = float(value)
    if not math.isfinite(num) or num < 0:
        return None
    return num


def _count(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


def _read_json(
    path: Path, label: str, errors: list[dict[str, str]]
) -> tuple[Any | None, str]:
    """返回 (data, status)；status 为 ok / missing / invalid。"""
    if not path.is_file():
        return None, "missing"
    try:
        with path.open("r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, UnicodeDecodeError, ValueError, RecursionError) as exc:
        errors.append({"source": label, "error": f"{type(exc).__name__}: {exc}"})
        return None, "invalid"
    return data, "ok"


def _read_junit(
    path: Path, label: str, errors: list[dict[str, str]]
) -> tuple[dict[str, int] | None, str]:
    if not path.is_file():
        return None, "missing"
    totals = {"tests": 0, "failures": 0, "errors": 0, "skipped": 0}
    try:
        root = ET.parse(path).getroot()
        for suite in root.iter("testsuite"):
            for key in totals:
                raw = suite.get(key)
                if raw is not None:
                    totals[key] += int(raw)
        # pytest 9 + xdist 下 testsuite 的 tests 属性可能大于实际 testcase 元素数
        # （与 run_backend_suite_support.summarize_junit_xml 的口径一致）；
        # 执行覆盖核对应以 testcase 元素数为准，不能用 tests 属性。
        testcases = sum(1 for _ in root.iter("testcase"))
        if testcases:
            totals["tests"] = testcases
    except (OSError, ET.ParseError, TypeError, ValueError) as exc:
        errors.append({"source": label, "error": f"{type(exc).__name__}: {exc}"})
        return None, "invalid"
    return totals, "ok"


def _normalize_result(
    nodeid: str, raw: Any, stage: str, worker: str
) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    setup = _number(raw.get("setup"))
    call = _number(raw.get("call"))
    teardown = _number(raw.get("teardown"))
    phases = [value for value in (setup, call, teardown) if value is not None]
    raw_outcome = raw.get("outcome")
    outcome = None
    if isinstance(raw_outcome, str):
        outcome = _OUTCOME_ALIASES.get(raw_outcome.strip().lower())
    skip_reason = raw.get("skip_reason")
    failed_phase = raw.get("failed_phase")
    return {
        "nodeid": nodeid,
        "stage": stage,
        "worker": worker,
        "setup": setup,
        "call": call,
        "teardown": teardown,
        "time": _rounded(sum(phases)) if phases else None,
        "outcome": outcome,
        "raw_outcome": raw_outcome if isinstance(raw_outcome, str) else None,
        "skip_reason": skip_reason if isinstance(skip_reason, str) else None,
        "failed_phase": failed_phase if isinstance(failed_phase, str) else None,
    }


def _parse_worker(
    path: Path, report_dir: Path, errors: list[dict[str, str]]
) -> dict[str, Any] | None:
    try:
        label = path.relative_to(report_dir).as_posix()
    except ValueError:
        label = path.name
    data, status = _read_json(path, label, errors)
    if status != "ok":
        return None
    if not isinstance(data, dict):
        errors.append({"source": label, "error": "worker report is not a JSON object"})
        return None
    schema = data.get("schema_version")
    if schema is not None and schema != 1:
        errors.append({"source": label, "error": f"unsupported schema_version: {schema!r}"})
        return None

    stem = path.stem
    raw_stage = data.get("stage")
    raw_worker = data.get("worker")
    stage = raw_stage.strip() if isinstance(raw_stage, str) and raw_stage.strip() else None
    worker = raw_worker.strip() if isinstance(raw_worker, str) and raw_worker.strip() else None
    if stage is None:
        for known in ("parallel", "serial", "universe"):
            prefix = known + "-"
            if stem.startswith(prefix):
                stage = known
                if worker is None:
                    worker = stem[len(prefix):]
                break
    if worker is None and stage is not None and stem.startswith(stage + "-"):
        worker = stem[len(stage) + 1:]
    if stage is None:
        errors.append({"source": label, "error": "worker report has no stage"})
        return None
    if not worker:
        worker = stem or "unknown"

    missing: list[str] = []
    xdist_raw = data.get("xdist")
    xdist = xdist_raw if isinstance(xdist_raw, bool) else None
    if xdist is None:
        missing.append("xdist")
    platform = data.get("platform") if isinstance(data.get("platform"), str) else None
    python = data.get("python") if isinstance(data.get("python"), str) else None
    wall = _number(data.get("wall_seconds"))
    if wall is None and data.get("wall_seconds") is not None:
        errors.append({
            "source": label,
            "error": "wall_seconds is not a non-negative finite number",
        })
    raw_exitstatus = data.get("exitstatus")
    exitstatus = (
        raw_exitstatus
        if isinstance(raw_exitstatus, int) and not isinstance(raw_exitstatus, bool)
        else None
    )

    all_raw = data.get("all_nodeids")
    if isinstance(all_raw, list):
        all_nodeids = [item for item in all_raw if isinstance(item, str)]
    else:
        all_nodeids = None
        missing.append("all_nodeids")
    selected_raw = data.get("selected_nodeids")
    if isinstance(selected_raw, list):
        selected_nodeids = [item for item in selected_raw if isinstance(item, str)]
    else:
        selected_nodeids = None
        missing.append("selected_nodeids")

    results_raw = data.get("results")
    results: list[dict[str, Any]] = []
    results_present = False
    if isinstance(results_raw, dict):
        results_present = True
        for nodeid, item in results_raw.items():
            if not isinstance(nodeid, str) or not nodeid:
                errors.append({"source": label, "error": "results contains an invalid nodeid key"})
                continue
            record = _normalize_result(nodeid, item, stage, worker)
            if record is None:
                errors.append({
                    "source": label,
                    "error": f"results[{nodeid!r}] is not a JSON object",
                })
                continue
            results.append(record)
    elif results_raw is None:
        missing.append("results")
    else:
        missing.append("results")
        errors.append({"source": label, "error": "results is not a JSON object"})

    database_raw = data.get("database")
    if isinstance(database_raw, dict):
        database = database_raw
    else:
        database = None
        missing.append("database")
        if database_raw is not None:
            errors.append({"source": label, "error": "database is not a JSON object"})

    return {
        "file": label,
        "stage": stage,
        "worker": worker,
        "xdist": xdist,
        "platform": platform,
        "python": python,
        "wall_seconds": wall,
        "exitstatus": exitstatus,
        "all_nodeids": all_nodeids,
        "selected_nodeids": selected_nodeids,
        "results": results,
        "results_present": results_present,
        "database": database,
        "missing_fields": missing,
    }


def _phase_sums(
    records: list[dict[str, Any]], present: bool
) -> tuple[dict[str, float | None], dict[str, int | None]]:
    sums: dict[str, float | None] = {}
    missing: dict[str, int | None] = {}
    for phase in ("setup", "call", "teardown"):
        key = "sum_" + phase
        if not present:
            sums[key] = None
            missing[phase] = None
            continue
        vals = [record[phase] for record in records if record[phase] is not None]
        missing[phase] = len(records) - len(vals)
        if not records:
            sums[key] = 0.0
        elif vals:
            sums[key] = _rounded(sum(vals))
        else:
            sums[key] = None
    return sums, missing


def _wall_from_container(container: Any, worker: str) -> float | None:
    if isinstance(container, dict):
        if worker in container:
            entry = container[worker]
            if isinstance(entry, dict):
                return _number(entry.get("wall_seconds"))
            return _number(entry)
    elif isinstance(container, list):
        for entry in container:
            if not isinstance(entry, dict):
                continue
            name = entry.get("worker")
            if name is None:
                name = entry.get("name")
            if name is None:
                name = entry.get("id")
            if name == worker:
                return _number(entry.get("wall_seconds"))
    return None


def _suite_worker_wall(suite_run: dict[str, Any] | None, stage: str, worker: str) -> float | None:
    if not isinstance(suite_run, dict):
        return None
    containers: list[Any] = []
    stages = suite_run.get("stages")
    if isinstance(stages, dict):
        stage_data = stages.get(stage)
        if isinstance(stage_data, dict):
            for key in ("workers", "worker_walls", "worker_wall_seconds"):
                if key in stage_data:
                    containers.append(stage_data[key])
    for key in ("workers", "worker_walls", "worker_wall_seconds"):
        if key in suite_run:
            containers.append(suite_run[key])
    for container in containers:
        value = _wall_from_container(container, worker)
        if value is not None:
            return value
    return None


def _worker_load_entry(
    worker: dict[str, Any],
    suite_run: dict[str, Any] | None,
    errors: list[dict[str, str]],
    unmeasured: list[str],
) -> dict[str, Any]:
    wall = worker["wall_seconds"]
    wall_source = "worker report" if wall is not None else None
    if wall is None:
        alt = _suite_worker_wall(suite_run, worker["stage"], worker["worker"])
        if alt is not None:
            wall = alt
            wall_source = "suite-run.json"
    if wall is None:
        unmeasured.append(f"workers.{worker['stage']}.{worker['worker']}.wall_seconds")
    if worker["results_present"]:
        records = worker["results"]
        tests: int | None = len(records)
        sums, _ = _phase_sums(records, True)
        measured = [sums[key] for key in ("sum_setup", "sum_call", "sum_teardown")]
        if not records:
            total = 0.0
        elif any(value is not None for value in measured):
            total = _rounded(sum(value for value in measured if value is not None))
        else:
            total = None
    else:
        tests = None
        sums = {"sum_setup": None, "sum_call": None, "sum_teardown": None}
        total = None
    return {
        "stage": worker["stage"],
        "worker": worker["worker"],
        "file": worker["file"],
        "xdist": worker["xdist"],
        "wall_seconds": _rounded(wall),
        "wall_seconds_source": wall_source,
        "tests": tests,
        "sum_setup": sums["sum_setup"],
        "sum_call": sums["sum_call"],
        "sum_teardown": sums["sum_teardown"],
        "total_test_seconds": total,
    }


def _suite_validation_ok(suite_run: dict[str, Any] | None, stage: str) -> bool | None:
    if not isinstance(suite_run, dict):
        return None
    stages = suite_run.get("stages")
    if isinstance(stages, dict):
        stage_data = stages.get(stage)
        if isinstance(stage_data, dict) and isinstance(stage_data.get("validation_ok"), bool):
            return stage_data["validation_ok"]
    validation = suite_run.get("validation")
    if isinstance(validation, bool):
        return validation
    if isinstance(validation, dict):
        candidates = [validation.get(stage)]
        nested = validation.get("stages")
        if isinstance(nested, dict):
            candidates.append(nested.get(stage))
        for candidate in candidates:
            if isinstance(candidate, bool):
                return candidate
            if isinstance(candidate, dict) and isinstance(candidate.get("ok"), bool):
                return candidate["ok"]
        if isinstance(validation.get("ok"), bool):
            return validation["ok"]
    return None


def _test_entry(record: dict[str, Any]) -> dict[str, Any]:
    outcome = record["outcome"]
    if outcome is None:
        outcome = record["raw_outcome"]
    return {
        "nodeid": record["nodeid"],
        "stage": record["stage"],
        "worker": record["worker"],
        "time": _rounded(record["time"]),
        "setup": _rounded(record["setup"]),
        "call": _rounded(record["call"]),
        "teardown": _rounded(record["teardown"]),
        "outcome": outcome,
        "skip_reason": record["skip_reason"],
        "failed_phase": record["failed_phase"],
    }


def _time_sort_key(record: dict[str, Any]) -> tuple[float, str]:
    time_value = record["time"]
    return (-time_value if time_value is not None else float("inf"), record["nodeid"])


def _summarize_stage(
    stage: str,
    stage_workers: list[dict[str, Any]],
    junit_counts: dict[str, int] | None,
    suite_stage: dict[str, Any],
    suite_run: dict[str, Any] | None,
    errors: list[dict[str, str]],
    unmeasured: list[str],
    warnings: list[str],
) -> tuple[dict[str, Any], dict[str, dict[str, Any]], bool]:
    if not isinstance(suite_stage, dict):
        suite_stage = {}
    worker_loads = [
        _worker_load_entry(worker, suite_run, errors, unmeasured)
        for worker in sorted(stage_workers, key=lambda w: (w["worker"], w["file"]))
    ]
    # Worker 墙钟 max/min：只看真正报告了墙钟的 worker；它是并行阶段尾部不均衡的
    # 直接证据，与 sum_*（用例累计耗时）分开统计，不把累计耗时冒充墙钟。
    timed_walls = [
        entry
        for entry in worker_loads
        if isinstance(entry.get("wall_seconds"), (int, float))
        and not isinstance(entry.get("wall_seconds"), bool)
    ]
    worker_wall: dict[str, Any] = {
        "worker_wall_min_seconds": None,
        "worker_wall_max_seconds": None,
        "worker_wall_min_worker": None,
        "worker_wall_max_worker": None,
        "worker_wall_spread_seconds": None,
    }
    if timed_walls:
        lowest = min(timed_walls, key=lambda entry: (float(entry["wall_seconds"]), entry["worker"]))
        highest = max(timed_walls, key=lambda entry: (float(entry["wall_seconds"]), entry["worker"]))
        worker_wall = {
            "worker_wall_min_seconds": _rounded(lowest["wall_seconds"]),
            "worker_wall_max_seconds": _rounded(highest["wall_seconds"]),
            "worker_wall_min_worker": lowest["worker"],
            "worker_wall_max_worker": highest["worker"],
            "worker_wall_spread_seconds": _rounded(
                float(highest["wall_seconds"]) - float(lowest["wall_seconds"])
            ),
        }

    results_workers = [worker for worker in stage_workers if worker["results_present"]]
    records_by_id: dict[str, dict[str, Any]] = {}
    duplicates: list[dict[str, str]] = []
    for worker in results_workers:
        for record in worker["results"]:
            existing = records_by_id.get(record["nodeid"])
            if existing is not None:
                duplicates.append({
                    "nodeid": record["nodeid"],
                    "first_worker": existing["worker"],
                    "duplicate_worker": record["worker"],
                })
                errors.append({
                    "source": f"workers.{stage}",
                    "error": (
                        f"duplicate nodeid across workers: {record['nodeid']!r} "
                        f"(kept worker {existing['worker']}, ignored worker {record['worker']})"
                    ),
                })
                continue
            records_by_id[record["nodeid"]] = record
    records = sorted(records_by_id.values(), key=lambda r: r["nodeid"])
    has_worker_results = bool(results_workers)

    count_keys = ("passed", "failed", "skipped", "errors", "other")
    counts: dict[str, int | None]
    if has_worker_results:
        counts = {key: 0 for key in count_keys}
        for record in records:
            outcome = record["outcome"]
            target = outcome if outcome in ("passed", "failed", "skipped", "errors") else "other"
            counts[target] = int(counts[target] or 0) + 1
        counts_source: str | None = "workers"
        if counts["other"]:
            warnings.append(f"stages.{stage}: {counts['other']} result(s) with unknown/missing outcome")
    elif junit_counts is not None:
        failures = junit_counts["failures"]
        errors_count = junit_counts["errors"]
        skipped = junit_counts["skipped"]
        tests = junit_counts["tests"]
        passed = tests - failures - errors_count - skipped
        if passed < 0:
            warnings.append(f"stages.{stage}: JUnit counts are inconsistent; passed clamped to 0")
            passed = 0
        counts = {
            "passed": passed,
            "failed": failures,
            "skipped": skipped,
            "errors": errors_count,
            "other": 0,
        }
        counts_source = "junit"
    else:
        counts = {key: None for key in count_keys}
        counts_source = None

    if has_worker_results:
        executed: int | None = len(records)
        executed_source: str | None = "workers.results"
    elif junit_counts is not None:
        executed = junit_counts["tests"]
        executed_source = "junit.tests"
    else:
        executed = None
        executed_source = None

    if counts_source is None:
        for key in count_keys:
            unmeasured.append(f"stages.{stage}.{key}")
        unmeasured.append(f"stages.{stage}.executed")
        unmeasured.append(f"workers.{stage} (no worker results)")
    elif counts_source == "junit":
        unmeasured.append(f"workers.{stage} (no worker results; counts from JUnit)")

    if has_worker_results and junit_counts is not None:
        worker_tests = sum(int(counts[key] or 0) for key in count_keys)
        if (
            worker_tests != junit_counts["tests"]
            or counts["failed"] != junit_counts["failures"]
            or counts["errors"] != junit_counts["errors"]
            or counts["skipped"] != junit_counts["skipped"]
        ):
            warnings.append(
                f"stages.{stage}: worker counts (tests={worker_tests}, "
                f"failed={counts['failed']}, errors={counts['errors']}, "
                f"skipped={counts['skipped']}) differ from JUnit "
                f"(tests={junit_counts['tests']}, failures={junit_counts['failures']}, "
                f"errors={junit_counts['errors']}, skipped={junit_counts['skipped']})"
            )

    wall = _number(suite_stage.get("wall_seconds"))
    wall_source = "suite-run.json" if wall is not None else None
    if wall is None and stage not in JUNIT_FILES and len(stage_workers) == 1:
        # 非执行阶段（如只做收集的 universe）没有 JUnit，suite-run 也可能不记它：
        # 单个 worker 的墙钟就是该阶段墙钟；多个 worker 时取 max 只是下界，不冒充墙钟。
        derived_wall = stage_workers[0]["wall_seconds"]
        if derived_wall is not None:
            wall = derived_wall
            wall_source = "worker report"
    if wall is None:
        raw_wall = suite_stage.get("wall_seconds")
        if raw_wall is not None:
            errors.append({
                "source": f"suite-run.json:stages.{stage}.wall_seconds",
                "error": "not a non-negative finite number",
            })
        unmeasured.append(f"stages.{stage}.wall_seconds")

    raw_exit = suite_stage.get("exit_code")
    exit_code = raw_exit if isinstance(raw_exit, int) and not isinstance(raw_exit, bool) else None
    exit_source: str | None = "suite-run.json" if exit_code is not None else None
    if exit_code is None and stage not in JUNIT_FILES and len(stage_workers) == 1:
        derived_exit = stage_workers[0].get("exitstatus")
        if isinstance(derived_exit, int) and not isinstance(derived_exit, bool):
            exit_code = derived_exit
            exit_source = "worker report"
    if exit_code is None:
        if raw_exit is not None:
            errors.append({
                "source": f"suite-run.json:stages.{stage}.exit_code",
                "error": "exit_code is not an integer",
            })
        if junit_counts is not None and (junit_counts["failures"] > 0 or junit_counts["errors"] > 0):
            exit_code = 1
            exit_source = "inferred from JUnit failures/errors"
        else:
            unmeasured.append(f"stages.{stage}.exit_code")

    validation_ok = _suite_validation_ok(suite_run, stage)
    validation_source = "suite-run.json" if validation_ok is not None else None
    if validation_ok is None:
        raw_validation = suite_stage.get("validation_ok")
        if raw_validation is not None and not isinstance(raw_validation, bool):
            errors.append({
                "source": f"suite-run.json:stages.{stage}.validation_ok",
                "error": "validation_ok is not a boolean",
            })
        unmeasured.append(f"stages.{stage}.validation_ok")

    sums, phase_missing = _phase_sums(records, has_worker_results)
    if not has_worker_results:
        for phase in ("setup", "call", "teardown"):
            unmeasured.append(f"stages.{stage}.sum_{phase}")
    else:
        for phase in ("setup", "call", "teardown"):
            key = "sum_" + phase
            if sums[key] is None:
                unmeasured.append(f"stages.{stage}.{key}")
            elif phase_missing[phase]:
                unmeasured.append(
                    f"stages.{stage}.{key} (partial: {phase_missing[phase]} result(s) missing timing)"
                )

    selected_lists = [
        worker["selected_nodeids"]
        for worker in stage_workers
        if worker["selected_nodeids"] is not None
    ]
    collected: int | None = None
    collected_source: str | None = None
    if selected_lists:
        union = set()
        for selected in selected_lists:
            union.update(selected)
        if union or executed in (0, None):
            collected = len(union)
            collected_source = "workers.selected_nodeids"
            if len(selected_lists) < len(stage_workers):
                unmeasured.append(
                    f"stages.{stage}.collected (partial: {len(selected_lists)}/"
                    f"{len(stage_workers)} workers report selected_nodeids)"
                )
        else:
            warnings.append(
                f"stages.{stage}: selected_nodeids is empty but {executed} test result(s) exist; "
                "not using worker-selected count"
            )
    if collected is None:
        raw_collected = suite_stage.get("collected")
        suite_collected = _count(raw_collected)
        if suite_collected is not None:
            collected = suite_collected
            collected_source = "suite-run.json"
        elif raw_collected is not None:
            errors.append({
                "source": f"suite-run.json:stages.{stage}.collected",
                "error": "collected is not a non-negative integer",
            })
        elif junit_counts is not None:
            collected = junit_counts["tests"]
            collected_source = "junit.tests"
        if collected is None:
            unmeasured.append(f"stages.{stage}.collected")

    skip_reasons: dict[str, int] = {}
    not_passed: list[dict[str, Any]] = []
    for record in records:
        if record["outcome"] == "skipped":
            reason = record["skip_reason"] if record["skip_reason"] is not None else "(unspecified)"
            skip_reasons[reason] = skip_reasons.get(reason, 0) + 1
        if record["outcome"] != "passed":
            not_passed.append(_test_entry(record))
    skip_reasons = dict(sorted(skip_reasons.items()))
    not_passed.sort(key=lambda item: item["nodeid"])

    summary: dict[str, Any] = {
        "wall_seconds": _rounded(wall),
        "wall_seconds_source": wall_source,
        "collected": collected,
        "collected_source": collected_source,
        "executed": executed,
        "executed_source": executed_source,
        "passed": counts["passed"],
        "failed": counts["failed"],
        "skipped": counts["skipped"],
        "errors": counts["errors"],
        "other": counts["other"],
        "counts_source": counts_source,
        "exit_code": exit_code,
        "exit_code_source": exit_source,
        "validation_ok": validation_ok,
        "validation_source": validation_source,
        "sum_setup": sums["sum_setup"],
        "sum_call": sums["sum_call"],
        "sum_teardown": sums["sum_teardown"],
        "missing_phase_counts": phase_missing,
        **worker_wall,
        "workers": worker_loads,
        "duplicate_nodeids": duplicates,
        "skip_reasons": skip_reasons,
        "not_passed": not_passed,
        "junit": junit_counts,
    }
    return summary, records_by_id, has_worker_results


def _files_summary(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    groups: dict[str, dict[str, Any]] = {}
    for record in records:
        nodeid = record["nodeid"]
        file_key = nodeid.split("::", 1)[0] if "::" in nodeid else nodeid
        group = groups.get(file_key)
        if group is None:
            group = {
                "file": file_key,
                "tests": 0,
                "passed": 0,
                "failed": 0,
                "skipped": 0,
                "errors": 0,
                "other": 0,
                "time_values": [],
                "setup_values": [],
                "call_values": [],
                "teardown_values": [],
            }
            groups[file_key] = group
        group["tests"] += 1
        outcome = record["outcome"]
        target = outcome if outcome in ("passed", "failed", "skipped", "errors") else "other"
        group[target] += 1
        if record["time"] is not None:
            group["time_values"].append(record["time"])
        for phase in ("setup", "call", "teardown"):
            if record[phase] is not None:
                group[phase + "_values"].append(record[phase])
    files: list[dict[str, Any]] = []
    for file_key in sorted(groups):
        group = groups[file_key]
        if not group["time_values"]:
            continue
        files.append({
            "file": file_key,
            "tests": group["tests"],
            "time": _rounded(sum(group["time_values"])),
            "setup": _rounded(sum(group["setup_values"])) if group["setup_values"] else None,
            "call": _rounded(sum(group["call_values"])) if group["call_values"] else None,
            "teardown": _rounded(sum(group["teardown_values"])) if group["teardown_values"] else None,
            "passed": group["passed"],
            "failed": group["failed"],
            "skipped": group["skipped"],
            "errors": group["errors"],
            "other": group["other"],
        })
    files.sort(key=lambda item: (-float(item["time"]), item["file"]))
    return files[:TOP_FILES]


def _normalize_event(item: dict[str, Any], stage: str, worker: str) -> dict[str, Any] | None:
    seconds: float | None = None
    for key in TIME_FIELD_KEYS:
        if key in item:
            seconds = _number(item.get(key))
            if seconds is not None:
                break
    if seconds is None:
        return None
    name: str | None = None
    for key in ("name", "event", "kind", "label"):
        value = item.get(key)
        if isinstance(value, str) and value.strip():
            name = value.strip()[:200]
            break
    event: dict[str, Any] = {
        "name": name or "(unnamed)",
        "seconds": _rounded(seconds),
        "stage": stage,
        "worker": worker,
    }
    allowed_string_keys = ("event", "kind", "phase", "mode", "nodeid", "table", "operation")
    for key in allowed_string_keys:
        value = item.get(key)
        if isinstance(value, str) and value.strip():
            event[key] = value.strip()[:200]
    skip_keys = {
        *TIME_FIELD_KEYS,
        "name",
        "event",
        "kind",
        "label",
        "phase",
        "mode",
        "nodeid",
        "table",
        "operation",
        "stage",
        "worker",
    }
    for key, value in item.items():
        if not isinstance(key, str) or key in skip_keys:
            continue
        if isinstance(value, bool):
            event[key] = value
        elif isinstance(value, int):
            event[key] = value
        elif isinstance(value, float) and math.isfinite(value):
            event[key] = _rounded(value)
    return event


def _aggregate_database(
    workers: list[dict[str, Any]],
    errors: list[dict[str, str]],
    unmeasured: list[str],
    warnings: list[str],
) -> dict[str, Any]:
    """汇总数据库实测数据；只包含 parallel/serial 执行 worker，不含 universe。"""
    execution_workers = [worker for worker in workers if worker["stage"] in EXECUTION_STAGES]
    field_specs = (
        ("real_migrations", "count"),
        ("template_clones", "count"),
        ("migration_seconds", "time"),
        ("template_clone_seconds", "time"),
        ("template_build_seconds", "time"),
    )
    aggregated: dict[str, int | float | None] = {}
    partial_fields: list[str] = []
    missing_fields: list[str] = []
    workers_reporting = sum(
        1 for worker in execution_workers if isinstance(worker["database"], dict)
    )
    for field, kind in field_specs:
        samples: list[float | int] = []
        missing_workers: list[str] = []
        for worker in execution_workers:
            database = worker["database"]
            identity = f"{worker['stage']}.{worker['worker']}"
            if not isinstance(database, dict):
                missing_workers.append(identity)
                continue
            raw = database.get(field)
            value: int | float | None = _count(raw) if kind == "count" else _number(raw)
            if value is None:
                missing_workers.append(identity)
            else:
                samples.append(value)
        if samples:
            if kind == "count":
                aggregated[field] = int(sum(int(value) for value in samples))
            else:
                aggregated[field] = _rounded(sum(float(value) for value in samples))
        else:
            aggregated[field] = None
        if not samples:
            missing_fields.append(field)
            unmeasured.append(f"database.{field}")
        elif missing_workers:
            partial_fields.append(field)
            unmeasured.append(
                f"database.{field} (partial: missing from {', '.join(missing_workers)})"
            )

    events: list[dict[str, Any]] = []
    events_reported = 0
    events_missing_time = 0
    events_invalid = 0
    for worker in execution_workers:
        database = worker["database"]
        if not isinstance(database, dict):
            continue
        raw_events = database.get("slowest_events")
        if not isinstance(raw_events, list):
            if raw_events is not None:
                events_invalid += 1
            continue
        events_reported += 1
        for item in raw_events:
            if not isinstance(item, dict):
                events_invalid += 1
                continue
            event = _normalize_event(item, worker["stage"], worker["worker"])
            if event is None:
                events_missing_time += 1
                continue
            events.append(event)
    if events_invalid:
        errors.append({
            "source": "workers",
            "error": f"database.slowest_events: {events_invalid} invalid event(s) ignored",
        })
    if events_missing_time:
        unmeasured.append(
            f"database.slowest_events (partial: {events_missing_time} event(s) without numeric seconds)"
        )
    if not events_reported:
        unmeasured.append("database.slowest_events")
    events.sort(key=lambda event: (
        -float(event["seconds"]),
        str(event.get("name", "")),
        str(event.get("stage", "")),
        str(event.get("worker", "")),
    ))
    top_events = events[:TOP_EVENTS]
    total_workers = len(execution_workers)
    all_fields_measured = all(aggregated[field] is not None for field, _ in field_specs)
    any_measured = any(aggregated[field] is not None for field, _ in field_specs) or events_reported > 0
    if not any_measured:
        status = "unmeasured"
    elif (
        all_fields_measured
        and workers_reporting == total_workers
        and not partial_fields
        and events_reported == total_workers
        and events_missing_time == 0
        and events_invalid == 0
    ):
        status = "measured"
    else:
        status = "partial"
    # DB 初始化 = 每 worker 模板构建 + 每次测试模板克隆；db_total 另加真实迁移。
    # 任一输入缺失时保持 null（不拿部分值当完整合计）。
    def _sum_optional(*values: float | None) -> float | None:
        if any(value is None for value in values):
            return None
        return _rounded(sum(float(value) for value in values))

    db_init_seconds = _sum_optional(
        aggregated["template_build_seconds"], aggregated["template_clone_seconds"]
    )
    db_total_seconds = _sum_optional(
        aggregated["migration_seconds"],
        aggregated["template_build_seconds"],
        aggregated["template_clone_seconds"],
    )
    return {
        "real_migrations": aggregated["real_migrations"],
        "template_clones": aggregated["template_clones"],
        "migration_seconds": aggregated["migration_seconds"],
        "template_clone_seconds": aggregated["template_clone_seconds"],
        "template_build_seconds": aggregated["template_build_seconds"],
        "db_init_seconds": db_init_seconds,
        "db_total_seconds": db_total_seconds,
        "slowest_events": top_events,
        "slowest_events_total": len(events),
        "status": status,
        "partial_fields": sorted(partial_fields),
        "unmeasured_fields": sorted(missing_fields),
        "workers_reporting": workers_reporting,
        "workers_total": total_workers,
    }


def _stage_rank(stage: str) -> int:
    try:
        return STAGE_ORDER.index(stage)
    except ValueError:
        return len(STAGE_ORDER)


def _safe_env_workers(raw: Any) -> Any:
    if isinstance(raw, bool):
        return None
    if isinstance(raw, (int, str)):
        return raw
    if isinstance(raw, list) and all(isinstance(item, str) for item in raw):
        return list(raw)
    if isinstance(raw, dict) and all(isinstance(key, str) for key in raw):
        if all(
            isinstance(value, (int, str, bool)) and not isinstance(value, float)
            for value in raw.values()
        ):
            return dict(raw)
    return None


def _build_report(report_dir: Path) -> dict[str, Any]:
    errors: list[dict[str, str]] = []
    warnings: list[str] = []
    unmeasured: list[str] = []

    suite_data, suite_status = _read_json(report_dir / "suite-run.json", "suite-run.json", errors)
    suite_run: dict[str, Any] | None = None
    if suite_status == "ok":
        if isinstance(suite_data, dict):
            suite_run = suite_data
        else:
            suite_status = "invalid"
            errors.append({"source": "suite-run.json", "error": "suite-run.json is not a JSON object"})
    if suite_run is None:
        unmeasured.append("suite-run.json")
    suite_stages = suite_run.get("stages") if isinstance(suite_run, dict) else None
    if not isinstance(suite_stages, dict):
        suite_stages = {}

    junit_counts_by_stage: dict[str, dict[str, int] | None] = {}
    junit_status_by_stage: dict[str, str] = {}
    for stage, filename in JUNIT_FILES.items():
        counts, status = _read_junit(report_dir / filename, filename, errors)
        junit_counts_by_stage[stage] = counts
        junit_status_by_stage[stage] = status

    workers_dir = report_dir / "workers"
    workers: list[dict[str, Any]] = []
    if not workers_dir.is_dir():
        workers_status = "missing"
        unmeasured.append("workers directory")
    else:
        paths = sorted(
            (path for path in workers_dir.glob("*.json") if path.is_file()),
            key=lambda path: path.name,
        )
        if not paths:
            workers_status = "empty"
            unmeasured.append("workers/*.json")
        else:
            workers_status = "ok"
        seen_workers: dict[tuple[str, str], str] = {}
        for path in paths:
            worker = _parse_worker(path, report_dir, errors)
            if worker is None:
                continue
            key = (worker["stage"], worker["worker"])
            if key in seen_workers:
                errors.append({
                    "source": worker["file"],
                    "error": (
                        f"duplicate worker report for stage={worker['stage']} "
                        f"worker={worker['worker']} (already read from {seen_workers[key]}); ignored"
                    ),
                })
                continue
            seen_workers[key] = worker["file"]
            workers.append(worker)
            for field in worker["missing_fields"]:
                unmeasured.append(f"workers.{worker['stage']}.{worker['worker']}.{field}")

    display_workers = sorted(
        workers, key=lambda w: (_stage_rank(w["stage"]), w["stage"], w["worker"], w["file"])
    )
    env_in = (
        suite_run.get("environment")
        if isinstance(suite_run, dict) and isinstance(suite_run.get("environment"), dict)
        else {}
    )
    platform_value = env_in.get("platform") if isinstance(env_in.get("platform"), str) else None
    platform_source = "suite-run.json" if platform_value is not None else None
    if platform_value is None:
        for worker in display_workers:
            if worker["platform"]:
                platform_value = worker["platform"]
                platform_source = "worker reports"
                break
    python_value = env_in.get("python") if isinstance(env_in.get("python"), str) else None
    python_source = "suite-run.json" if python_value is not None else None
    if python_value is None:
        for worker in display_workers:
            if worker["python"]:
                python_value = worker["python"]
                python_source = "worker reports"
                break
    raw_env_workers = _safe_env_workers(env_in.get("workers"))
    if raw_env_workers is not None:
        env_workers = raw_env_workers
        env_workers_source: str | None = "suite-run.json"
    else:
        execution_reports = [w for w in workers if w["stage"] in EXECUTION_STAGES]
        if execution_reports:
            env_workers = len(execution_reports)
            env_workers_source = "worker reports"
        else:
            env_workers = None
            env_workers_source = None
    if platform_value is None:
        unmeasured.append("environment.platform")
    if python_value is None:
        unmeasured.append("environment.python")
    if env_workers is None:
        unmeasured.append("environment.workers")
    expected_parallel: int | None = None
    if isinstance(raw_env_workers, int) and not isinstance(raw_env_workers, bool):
        expected_parallel = raw_env_workers if raw_env_workers > 0 else None
    elif isinstance(raw_env_workers, (list, dict)) and raw_env_workers:
        expected_parallel = len(raw_env_workers)
    observed_parallel = len({
        worker["worker"] for worker in workers if worker["stage"] == "parallel"
    })
    if expected_parallel is not None and observed_parallel < expected_parallel:
        unmeasured.append(
            f"workers.parallel: expected {expected_parallel} worker report(s) from "
            f"environment.workers, found {observed_parallel}"
        )
    serial_expected = (
        isinstance(suite_stages, dict) and isinstance(suite_stages.get("serial"), dict)
    ) or junit_status_by_stage.get("serial") == "ok"
    observed_serial = len({
        worker["worker"] for worker in workers if worker["stage"] == "serial"
    })
    if serial_expected and observed_serial == 0:
        unmeasured.append("workers.serial: expected 1 worker report (main), found 0")
    workers_by_stage: dict[str, list[str]] = {}
    for worker in display_workers:
        names = workers_by_stage.setdefault(worker["stage"], [])
        if worker["worker"] not in names:
            names.append(worker["worker"])
    environment = {
        "platform": platform_value,
        "platform_source": platform_source,
        "python": python_value,
        "python_source": python_source,
        "workers": env_workers,
        "workers_source": env_workers_source,
        "workers_by_stage": workers_by_stage,
    }

    stage_names = list(STAGE_ORDER)
    extra_stages = sorted({worker["stage"] for worker in workers} - set(stage_names))
    stage_names.extend(extra_stages)
    stage_summaries: dict[str, dict[str, Any]] = {}
    stage_records: dict[str, dict[str, dict[str, Any]]] = {}
    stage_has_results: dict[str, bool] = {}
    for stage in stage_names:
        stage_workers = [worker for worker in workers if worker["stage"] == stage]
        suite_stage = suite_stages.get(stage) if isinstance(suite_stages, dict) else {}
        if not isinstance(suite_stage, dict):
            suite_stage = {}
        summary, records_by_id, has_results = _summarize_stage(
            stage,
            stage_workers,
            junit_counts_by_stage.get(stage),
            suite_stage,
            suite_run,
            errors,
            unmeasured,
            warnings,
        )
        stage_summaries[stage] = summary
        stage_records[stage] = records_by_id
        stage_has_results[stage] = has_results

    all_worker_loads = [
        entry for stage in stage_names for entry in stage_summaries[stage]["workers"]
    ]
    all_worker_loads.sort(
        key=lambda entry: (_stage_rank(entry["stage"]), entry["stage"], entry["worker"], entry["file"])
    )

    parallel_records = stage_records.get("parallel", {})
    serial_records = stage_records.get("serial", {})
    overlap = sorted(set(parallel_records) & set(serial_records))
    overlap_checked = bool(stage_has_results.get("parallel")) and bool(stage_has_results.get("serial"))
    if overlap:
        sample = ", ".join(overlap[:3])
        errors.append({
            "source": "workers",
            "error": f"{len(overlap)} nodeid(s) appear in both parallel and serial stages (e.g. {sample})",
        })
    partition = {
        "parallel_tests": len(parallel_records) if stage_has_results.get("parallel") else None,
        "serial_tests": len(serial_records) if stage_has_results.get("serial") else None,
        "overlap_count": len(overlap),
        "overlap_nodeids": overlap[:50],
        "overlap_truncated": len(overlap) > 50,
        "checked": overlap_checked,
        "disjoint": len(overlap) == 0 if overlap_checked else None,
    }

    unique_records: dict[str, dict[str, Any]] = {}
    for stage in EXECUTION_STAGES:
        for nodeid in sorted(stage_records.get(stage, {})):
            if nodeid not in unique_records:
                unique_records[nodeid] = stage_records[stage][nodeid]
    all_records = list(unique_records.values())
    measured_tests = [record for record in all_records if record["time"] is not None]
    measured_tests.sort(key=lambda record: (-float(record["time"]), record["nodeid"]))
    slowest_tests = [_test_entry(record) for record in measured_tests[:TOP_TESTS]]

    def top_phase(phase: str, limit: int) -> list[dict[str, Any]]:
        measured = [record for record in all_records if record[phase] is not None]
        measured.sort(key=lambda record: (-float(record[phase]), record["nodeid"]))
        return [_test_entry(record) for record in measured[:limit]]

    serial_records_list = sorted(serial_records.values(), key=_time_sort_key)
    serial_tests = [_test_entry(record) for record in serial_records_list]
    serial_tests_total = len(serial_records_list) if stage_has_results.get("serial") else None

    database = _aggregate_database(workers, errors, unmeasured, warnings)

    runner_result: Any = None
    if isinstance(suite_run, dict):
        raw_result = suite_run.get("result")
        if isinstance(raw_result, (str, bool, int)):
            runner_result = raw_result
        elif isinstance(raw_result, float) and math.isfinite(raw_result):
            runner_result = raw_result

    inputs = {
        "suite_run": suite_status,
        "junit": {stage: junit_status_by_stage[stage] for stage in JUNIT_FILES},
        "workers_dir": workers_status,
        "worker_reports": len(workers),
    }
    report: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "environment": environment,
        "stages": stage_summaries,
        "database": database,
        "workers": all_worker_loads,
        "slowest_tests": slowest_tests,
        "slowest_files": _files_summary(all_records),
        "slowest_setup": top_phase("setup", TOP_PHASE),
        "slowest_call": top_phase("call", TOP_PHASE),
        "slowest_teardown": top_phase("teardown", TOP_PHASE),
        "serial_tests": serial_tests,
        "serial_tests_total": serial_tests_total,
        "partition": partition,
        "runner_result": runner_result,
        "inputs": inputs,
        "unmeasured": sorted(set(unmeasured)),
        "warnings": sorted(set(warnings)),
        "errors": sorted(errors, key=lambda item: (item.get("source", ""), item.get("error", ""))),
    }
    return report


def _md_text(value: Any) -> str:
    if value is None:
        return "unmeasured"
    text = str(value).replace("\n", " ").replace("\r", " ").replace("|", "\\|")
    return text


def _md_seconds(value: Any) -> str:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return "unmeasured"
    return f"{float(value):.3f}"


def _render_markdown(report: dict[str, Any]) -> str:
    lines: list[str] = []
    environment = report["environment"]
    lines.append("# 测试性能报告")
    lines.append("")
    lines.append("## 环境")
    lines.append("")
    lines.append(f"- platform: `{_md_text(environment['platform'])}`")
    lines.append(f"- python: `{_md_text(environment['python'])}`")
    lines.append(f"- workers: `{_md_text(environment['workers'])}`")
    lines.append("")
    lines.append("## 阶段")
    lines.append("")
    stage_names = list(STAGE_ORDER) + [
        stage for stage in report["stages"] if stage not in STAGE_ORDER
    ]
    lines.append(
        "| stage | wall_s | collected | executed | passed | failed | skipped | errors | "
        "exit_code | validation_ok | sum_setup | sum_call | sum_teardown |"
    )
    lines.append("| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- | ---: | ---: | ---: |")
    for stage in stage_names:
        summary = report["stages"][stage]
        lines.append(
            "| " + " | ".join([
                stage,
                _md_seconds(summary["wall_seconds"]),
                _md_text(summary["collected"]),
                _md_text(summary["executed"]),
                _md_text(summary["passed"]),
                _md_text(summary["failed"]),
                _md_text(summary["skipped"]),
                _md_text(summary["errors"]),
                _md_text(summary["exit_code"]),
                _md_text(summary["validation_ok"]),
                _md_seconds(summary["sum_setup"]),
                _md_seconds(summary["sum_call"]),
                _md_seconds(summary["sum_teardown"]),
            ]) + " |"
        )
    lines.append("")
    lines.append("墙钟（wall_s）与 sum_*（用例 setup/call/teardown 累计）分列；缺失显示 unmeasured。")
    lines.append("universe 为仅收集阶段（有 marker 时运行的 --collect-only）：executed=0 属正常；其墙钟在 suite-run 未记录时取单 worker 报告（来源见 JSON wall_seconds_source）。")
    lines.append("")
    lines.append("## 数据库")
    lines.append("")
    database = report["database"]
    lines.append("| real_migrations | template_clones | migration_s | template_clone_s | template_build_s | db_init_s | db_total_s | status |")
    lines.append("| ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |")
    lines.append(
        "| " + " | ".join([
            _md_text(database["real_migrations"]),
            _md_text(database["template_clones"]),
            _md_seconds(database["migration_seconds"]),
            _md_seconds(database["template_clone_seconds"]),
            _md_seconds(database["template_build_seconds"]),
            _md_seconds(database.get("db_init_seconds")),
            _md_seconds(database.get("db_total_seconds")),
            database["status"],
        ]) + " |"
    )
    lines.append("")
    lines.append("db_init_s = template_build_s + template_clone_s（DB 初始化）；db_total_s = db_init_s + migration_s（真实迁移）；均为跨 worker 累计，不是墙钟。")
    events = database["slowest_events"]
    if events:
        lines.append("")
        lines.append("### 慢事件 Top")
        lines.append("")
        lines.append("| event | seconds | worker |")
        lines.append("| --- | ---: | --- |")
        for event in events[:10]:
            lines.append(
                f"| {_md_text(event.get('name'))} | {_md_seconds(event.get('seconds'))} "
                f"| {_md_text(event.get('stage'))}/{_md_text(event.get('worker'))} |"
            )
    lines.append("")
    lines.append(f"## 慢测试 Top {MD_TESTS}（JSON 为 Top {TOP_TESTS}）")
    lines.append("")
    lines.append("| nodeid | time_s | setup | call | teardown | outcome |")
    lines.append("| --- | ---: | ---: | ---: | ---: | --- |")
    for record in report["slowest_tests"][:MD_TESTS]:
        lines.append(
            f"| {_md_text(record['nodeid'])} | {_md_seconds(record['time'])} "
            f"| {_md_seconds(record['setup'])} | {_md_seconds(record['call'])} "
            f"| {_md_seconds(record['teardown'])} | {_md_text(record['outcome'])} |"
        )
    lines.append("")
    lines.append(f"## 慢文件 Top {MD_FILES}（JSON 为 Top {TOP_FILES}）")
    lines.append("")
    lines.append("| file | tests | time_s | setup | call | teardown |")
    lines.append("| --- | ---: | ---: | ---: | ---: | ---: |")
    for entry in report["slowest_files"][:MD_FILES]:
        lines.append(
            f"| {_md_text(entry['file'])} | {_md_text(entry['tests'])} "
            f"| {_md_seconds(entry['time'])} | {_md_seconds(entry['setup'])} "
            f"| {_md_seconds(entry['call'])} | {_md_seconds(entry['teardown'])} |"
        )
    lines.append("")
    lines.append(f"## 慢阶段 Top {MD_PHASE}（JSON 各为 Top {TOP_PHASE}）")
    lines.append("")
    for title, key, phase, label in (
        ("慢 setup", "slowest_setup", "setup", "setup_s"),
        ("慢 call", "slowest_call", "call", "call_s"),
        ("清理（teardown）", "slowest_teardown", "teardown", "teardown_s"),
    ):
        lines.append(f"### {title} Top {MD_PHASE}")
        lines.append("")
        lines.append(f"| nodeid | worker | {label} | total_s | outcome |")
        lines.append("| --- | --- | ---: | ---: | --- |")
        for record in report[key][:MD_PHASE]:
            lines.append(
                f"| {_md_text(record['nodeid'])} | {_md_text(record['worker'])} "
                f"| {_md_seconds(record[phase])} | {_md_seconds(record['time'])} "
                f"| {_md_text(record['outcome'])} |"
            )
        lines.append("")
    lines.append("## Worker 墙钟 max/min")
    lines.append("")
    lines.append("| stage | workers | min_s | max_s | spread_s | min_worker | max_worker |")
    lines.append("| --- | ---: | ---: | ---: | ---: | --- | --- |")
    for stage in stage_names:
        summary = report["stages"][stage]
        if summary.get("worker_wall_min_seconds") is None:
            continue
        timed_workers = [
            entry for entry in report["workers"]
            if entry["stage"] == stage and entry.get("wall_seconds") is not None
        ]
        lines.append(
            "| " + " | ".join([
                stage,
                str(len(timed_workers)),
                _md_seconds(summary["worker_wall_min_seconds"]),
                _md_seconds(summary["worker_wall_max_seconds"]),
                _md_seconds(summary["worker_wall_spread_seconds"]),
                _md_text(summary["worker_wall_min_worker"]),
                _md_text(summary["worker_wall_max_worker"]),
            ]) + " |"
        )
    lines.append("")
    lines.append("spread_s = max worker wall - min worker wall（尾部不均衡）；worker 墙钟与用例累计耗时（sum_*）分开统计。")
    lines.append("")
    lines.append("## Worker 负载")
    lines.append("")
    lines.append("| stage | worker | xdist | wall_s | tests | sum_setup | sum_call | sum_teardown |")
    lines.append("| --- | --- | --- | ---: | ---: | ---: | ---: | ---: |")
    for entry in report["workers"]:
        lines.append(
            f"| {_md_text(entry['stage'])} | {_md_text(entry['worker'])} "
            f"| {_md_text(entry['xdist'])} | {_md_seconds(entry['wall_seconds'])} "
            f"| {_md_text(entry['tests'])} | {_md_seconds(entry['sum_setup'])} "
            f"| {_md_seconds(entry['sum_call'])} | {_md_seconds(entry['sum_teardown'])} |"
        )
    serial_total = report["serial_tests_total"]
    lines.append("")
    lines.append(f"## 串行测试（总数 {_md_text(serial_total)}，JSON 含全部；下表 Top 10）")
    lines.append("")
    lines.append("| nodeid | time_s | outcome | skip_reason / failed_phase |")
    lines.append("| --- | ---: | --- | --- |")
    for record in report["serial_tests"][:10]:
        detail = record.get("skip_reason") if record.get("skip_reason") is not None else record.get("failed_phase")
        lines.append(
            f"| {_md_text(record['nodeid'])} | {_md_seconds(record['time'])} "
            f"| {_md_text(record['outcome'])} | {_md_text(detail)} |"
        )
    if report["unmeasured"]:
        lines.append("")
        lines.append("## 未测量")
        lines.append("")
        for item in report["unmeasured"]:
            lines.append(f"- {_md_text(item)}")
    if report["errors"]:
        lines.append("")
        lines.append("## 聚合错误")
        lines.append("")
        for item in report["errors"]:
            lines.append(f"- {_md_text(item['source'])}: {_md_text(item['error'])}")
    if report["warnings"]:
        lines.append("")
        lines.append("## 警告")
        lines.append("")
        for item in report["warnings"]:
            lines.append(f"- {_md_text(item)}")
    lines.append("")
    return "\n".join(lines)


def _write_temp(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temp_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent)
    )
    try:
        with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(text)
    except BaseException:
        try:
            os.unlink(temp_name)
        except OSError:
            pass
        raise
    return Path(temp_name)


def write_performance_report(report_dir: str | Path) -> dict[str, Any]:
    """聚合 report_dir 下的性能输入并原子写出 JSON + Markdown。

    返回报告 dict 并向其中加入 ``json_path`` / ``md_path``。输入的缺失或损坏不会
    抛异常；只有输出文件写入失败才抛出 OSError。
    """
    target_dir = Path(report_dir)
    report = _build_report(target_dir)
    json_path = target_dir / "test-performance.json"
    md_path = target_dir / "test-performance-summary.md"
    json_text = json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    md_text = _render_markdown(report)
    json_temp: Path | None = None
    md_temp: Path | None = None
    try:
        json_temp = _write_temp(json_path, json_text)
        md_temp = _write_temp(md_path, md_text)
        os.replace(json_temp, json_path)
        json_temp = None
        os.replace(md_temp, md_path)
        md_temp = None
    finally:
        for temp_path in (json_temp, md_temp):
            if temp_path is not None:
                try:
                    temp_path.unlink()
                except OSError:
                    pass
    result = dict(report)
    result["json_path"] = str(json_path)
    result["md_path"] = str(md_path)
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="聚合 suite-run/workers/JUnit，输出 test-performance.json 与摘要 Markdown。",
    )
    parser.add_argument("report_dir", help="包含 suite-run.json、workers/、pytest-*.xml 的目录")
    args = parser.parse_args(argv)
    try:
        result = write_performance_report(args.report_dir)
    except Exception as exc:  # noqa: BLE001 - CLI 给出简明失败信息，非零退出
        print(f"test-performance: failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    print(result["json_path"])
    print(result["md_path"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
