"""QIO 测试套件脚本的共享纯逻辑（不启动子进程、不执行测试）。

scripts/run_backend_suite.py（编排/执行）与 scripts/test_partition_check.py（只读分区校验）
共用：marker 表达式组合、分区校验、worker 清单读取/汇总、控制台编码设置。
这里不启动任何子进程，方便 backend/tests/test_test_infra_partition_logic.py 直接测试。
"""

from __future__ import annotations

import json
import sys
import xml.etree.ElementTree as ET
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence

WORKER_MANIFEST_SCHEMA_VERSION = 1
STAGES = ("parallel", "serial")
STAGE_JUNIT = {"parallel": "pytest-parallel.xml", "serial": "pytest-serial.xml"}
JUNIT_KEYS = ("tests", "failures", "errors", "skipped")


def configure_output() -> None:
    """报告层必须能在任何控制台编码下工作（英文 Windows 的 cp1252 也不能崩）。

    与 scripts/check_docs.py 同一套做法：tty 保留自身编码 + backslashreplace；
    重定向/CI 写 UTF-8 字节。CI 曾在 Windows 上因中文输出 UnicodeEncodeError 失败。
    """
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            is_tty = bool(getattr(stream, "isatty", lambda: False)())
        except (OSError, ValueError):
            is_tty = False
        try:
            if is_tty:
                reconfigure(errors="backslashreplace")
            else:
                reconfigure(encoding="utf-8", errors="backslashreplace")
        except (AttributeError, OSError, ValueError):
            continue


def marker_and(base: str, marker: str) -> str:
    """把阶段基础表达式与用户 marker 表达式用 AND 组合（括号包裹用户表达式）。"""
    marker = (marker or "").strip()
    if not marker:
        return base
    return f"{base} and ({marker})"


def stage_expression(stage: str, marker: str) -> str:
    """返回某阶段实际传给 pytest -m 的表达式。"""
    if stage == "parallel":
        return marker_and("not serial", marker)
    if stage == "serial":
        return marker_and("serial", marker)
    raise ValueError(f"unknown stage: {stage!r}")


def summarize_junit_xml(xml_text: str) -> tuple[dict[str, int], int, int]:
    """从 JUnit XML 文本汇总计数，返回 (tests/failures/errors/skipped, testcase 数, testsuite 数)。

    pytest 9 + xdist 下 testsuite 的 tests 属性可能大于实际 testcase 元素数
    （实测 7862 vs 7777），执行覆盖核对只能用 testcase 元素数，不能用 tests 属性。
    XML 损坏抛 ET.ParseError；属性不是整数抛 TypeError/ValueError，由调用方转成校验错误。
    """
    root = ET.fromstring(xml_text)
    counts = {key: 0 for key in JUNIT_KEYS}
    suites = 0
    for suite in root.iter("testsuite"):
        suites += 1
        for key in counts:
            counts[key] += int(suite.get(key) or 0)
    testcases = sum(1 for _ in root.iter("testcase"))
    return counts, testcases, suites


def junit_execution_errors(
    stage: str,
    testcase_count: int | None,
    executed_nodeids: Sequence[str],
    *,
    collect_only: bool = False,
) -> list[str]:
    """JUnit testcase 元素数必须等于该阶段 results 去重后的执行数（skipped 也应有 testcase）。

    JUnit 缺失/损坏时 testcase_count 为 None，由调用方已有的 JUnit 错误负责；
    collect-only 不执行测试，不做此核对。不一致（collection/setup error 产生额外
    testcase、worker 静默漏跑等）必须作为阶段校验失败，不得静默忽略。
    """
    if collect_only or testcase_count is None:
        return []
    executed = len(set(executed_nodeids))
    if testcase_count != executed:
        return [
            f"stage {stage}: junit testcase count {testcase_count} "
            f"!= executed results {executed}"
        ]
    return []


@dataclass(frozen=True)
class PartitionValidation:
    """并行/串行分组与全量集合的校验结果（纯数据）。"""

    ok: bool
    errors: tuple[str, ...]
    duplicate_nodeids: tuple[str, ...]
    overlap: tuple[str, ...]
    missing: tuple[str, ...]
    unexpected: tuple[str, ...]
    empty: tuple[str, ...]
    universe_count: int
    parallel_count: int
    serial_count: int
    union_count: int
    intersection_count: int


def _duplicates(values: Sequence[str]) -> list[str]:
    counts = Counter(values)
    return sorted(nodeid for nodeid, count in counts.items() if count > 1)


def _sample(values: Sequence[str], limit: int = 5) -> str:
    items = list(values)
    shown = ", ".join(repr(item) for item in items[:limit])
    if len(items) > limit:
        shown += f", ... (+{len(items) - limit})"
    return shown


def validate_partition(
    universe: Sequence[str],
    parallel: Sequence[str],
    serial: Sequence[str],
    *,
    extra_errors: Sequence[str] = (),
) -> PartitionValidation:
    """校验「并行组 ∪ 串行组 = 全量、交集 = 空、无重复、无空集」。

    入参可以是任意序列（list/tuple/set）；重复 nodeid 在转成 set 之前按计数检查，
    否则 set 会把重复悄悄吞掉。extra_errors 用于把跨阶段 all_nodeids 不一致等
    全局问题并入同一个校验结果。
    """
    universe_list = list(universe)
    parallel_list = list(parallel)
    serial_list = list(serial)
    errors: list[str] = list(extra_errors)
    dup_universe = _duplicates(universe_list)
    dup_parallel = _duplicates(parallel_list)
    dup_serial = _duplicates(serial_list)
    for label, dups in (
        ("universe", dup_universe),
        ("parallel", dup_parallel),
        ("serial", dup_serial),
    ):
        if dups:
            errors.append(f"duplicate nodeids in {label}: {len(dups)} ({_sample(dups)})")
    universe_set = set(universe_list)
    parallel_set = set(parallel_list)
    serial_set = set(serial_list)
    overlap = sorted(parallel_set & serial_set)
    missing = sorted(universe_set - (parallel_set | serial_set))
    unexpected = sorted((parallel_set | serial_set) - universe_set)
    empty = tuple(
        name
        for name, values in (
            ("universe", universe_set),
            ("parallel", parallel_set),
            ("serial", serial_set),
        )
        if not values
    )
    if overlap:
        errors.append(f"parallel/serial overlap: {len(overlap)} ({_sample(overlap)})")
    if missing:
        errors.append(f"missing from parallel+serial: {len(missing)} ({_sample(missing)})")
    if unexpected:
        errors.append(f"unexpected (not in universe): {len(unexpected)} ({_sample(unexpected)})")
    for name in empty:
        errors.append(f"empty {name} selection")
    duplicate_nodeids = tuple(sorted(set(dup_universe) | set(dup_parallel) | set(dup_serial)))
    return PartitionValidation(
        ok=not errors,
        errors=tuple(errors),
        duplicate_nodeids=duplicate_nodeids,
        overlap=tuple(overlap),
        missing=tuple(missing),
        unexpected=tuple(unexpected),
        empty=empty,
        universe_count=len(universe_set),
        parallel_count=len(parallel_set),
        serial_count=len(serial_set),
        union_count=len(parallel_set | serial_set),
        intersection_count=len(overlap),
    )


def validate_suite_partition(
    stage_all: Mapping[str, Sequence[str]],
    stage_selected: Mapping[str, Sequence[str]],
    universe_selected: Sequence[str] | None = None,
) -> PartitionValidation:
    """校验运行器/分区脚本的完整不变量。

    * stage_all：各阶段收集阶段（-m 过滤前）的 all_nodeids；必须彼此相等
      （xdist 每个 worker 都收集全集，serial 单进程为基准）。
    * stage_selected：parallel / serial 阶段过滤后实际选中的 nodeid。
    * universe_selected：有 --marker 时额外一次 --collect-only -m <marker> 的
      选中集合；无 --marker 时传 None，此时 universe = 全量 all_nodeids（取 serial）。
    """
    errors: list[str] = []
    names = sorted(stage_all)
    baseline_name = "serial" if "serial" in stage_all else (names[0] if names else None)
    if baseline_name is not None:
        baseline = set(stage_all[baseline_name])
        for name in names:
            if name == baseline_name:
                continue
            candidate = set(stage_all[name])
            missing_all = sorted(baseline - candidate)
            extra_all = sorted(candidate - baseline)
            if missing_all or extra_all:
                errors.append(
                    f"all_nodeids mismatch: {name} vs {baseline_name} "
                    f"missing={len(missing_all)} ({_sample(missing_all)}) "
                    f"extra={len(extra_all)} ({_sample(extra_all)})"
                )
    parallel = stage_selected.get("parallel", ())
    serial = stage_selected.get("serial", ())
    if universe_selected is None:
        if "serial" in stage_all:
            universe: Sequence[str] = stage_all["serial"]
        elif names:
            universe = stage_all[names[0]]
        else:
            universe = ()
    else:
        universe = universe_selected
    return validate_partition(universe, parallel, serial, extra_errors=errors)


@dataclass(frozen=True)
class WorkerManifest:
    """一个 pytest 执行进程（xdist worker / 单进程 main）落盘的执行清单。"""

    path: Path
    worker: str
    xdist: bool
    all_nodeids: tuple[str, ...]
    selected_nodeids: tuple[str, ...]
    results: Mapping[str, Any]


def load_worker_manifests(
    manifest_dir: Path, stage: str
) -> tuple[list[WorkerManifest], list[str]]:
    """读取 <manifest_dir>/<stage>-*.json；返回 (有效清单, 错误列表)。"""
    manifests: list[WorkerManifest] = []
    errors: list[str] = []
    files = sorted(manifest_dir.glob(f"{stage}-*.json")) if manifest_dir.is_dir() else []
    if not files:
        errors.append(f"no worker manifest files for stage {stage!r} in {manifest_dir}")
        return manifests, errors
    for path in files:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, ValueError, RecursionError) as exc:
            # UnicodeError：非法 UTF-8；RecursionError：过深嵌套 JSON；ValueError 含 JSONDecodeError。
            # 这些都属于“清单损坏”，必须变成校验错误，不能让 runner 崩溃到拿不到
            # suite-run.json / 取证文件。
            errors.append(
                f"worker manifest unreadable/corrupt: {path.name}: {type(exc).__name__}: {exc}"
            )
            continue
        if not isinstance(data, dict):
            errors.append(f"worker manifest is not an object: {path.name}")
            continue
        problems: list[str] = []
        if data.get("schema_version") != WORKER_MANIFEST_SCHEMA_VERSION:
            problems.append(f"schema_version={data.get('schema_version')!r}")
        if data.get("stage") != stage:
            problems.append(f"stage={data.get('stage')!r}")
        worker = data.get("worker")
        if not isinstance(worker, str) or not worker:
            problems.append(f"worker={worker!r}")
        if not isinstance(data.get("xdist"), bool):
            problems.append(f"xdist={data.get('xdist')!r}")
        for key in ("platform", "python"):
            if not isinstance(data.get(key), str):
                problems.append(f"{key} must be string")
        for key in ("all_nodeids", "selected_nodeids"):
            value = data.get(key)
            if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
                problems.append(f"{key} must be list[str]")
        if not isinstance(data.get("results"), dict):
            problems.append("results must be object")
        if not isinstance(data.get("database"), dict):
            problems.append("database must be object")
        if problems:
            errors.append(f"worker manifest invalid {path.name}: " + "; ".join(problems))
            continue
        manifests.append(
            WorkerManifest(
                path=path,
                worker=str(worker),
                xdist=bool(data["xdist"]),
                all_nodeids=tuple(data["all_nodeids"]),
                selected_nodeids=tuple(data["selected_nodeids"]),
                results=data["results"],
            )
        )
    return manifests, errors


@dataclass(frozen=True)
class StageManifestSummary:
    """一个阶段所有 worker 清单交叉校验后的汇总。"""

    stage: str
    all_nodeids: tuple[str, ...]
    selected_nodeids: tuple[str, ...]
    result_nodeids: tuple[str, ...]
    errors: tuple[str, ...]


def summarize_stage_manifests(
    stage: str,
    manifests: Sequence[WorkerManifest],
    *,
    collect_only: bool,
    expect_xdist: bool,
    expected_worker_count: int,
    load_errors: Sequence[str] = (),
) -> StageManifestSummary:
    """校验同一阶段各 worker 的清单并汇总。

    * 每个 worker 的 all_nodeids / selected_nodeids 必须一致（xdist 收集全集）。
    * 非 collect-only 时，所有 worker 的 results 并集必须恰好等于 selected_nodeids
      （防止 worker 崩溃/静默漏跑）；执行过的 nodeid 不得由两个 worker 重复执行。
    """
    errors: list[str] = list(load_errors)
    if not manifests:
        errors.append(f"stage {stage}: no usable worker manifests")
        return StageManifestSummary(stage, (), (), (), tuple(errors))
    file_names = [manifest.path.name for manifest in manifests]
    if len(manifests) != expected_worker_count:
        errors.append(
            f"stage {stage}: expected {expected_worker_count} worker manifest(s), "
            f"found {len(manifests)}: {file_names}"
        )
    worker_ids = [manifest.worker for manifest in manifests]
    if len(set(worker_ids)) != len(worker_ids):
        errors.append(f"stage {stage}: duplicate worker ids: {sorted(worker_ids)}")
    expected_ids = (
        {f"gw{index}" for index in range(expected_worker_count)} if expect_xdist else {"main"}
    )
    if set(worker_ids) != expected_ids:
        errors.append(
            f"stage {stage}: worker ids {sorted(set(worker_ids))} != expected {sorted(expected_ids)}"
        )
    for manifest in manifests:
        if manifest.xdist != expect_xdist:
            errors.append(
                f"stage {stage}: worker {manifest.worker} xdist={manifest.xdist}, "
                f"expected {expect_xdist}"
            )
        expected_name = f"{stage}-{manifest.worker}.json"
        if manifest.path.name != expected_name:
            errors.append(
                f"stage {stage}: manifest file {manifest.path.name} does not match worker "
                f"{manifest.worker!r} (expected {expected_name})"
            )
        for field, values in (
            ("all_nodeids", manifest.all_nodeids),
            ("selected_nodeids", manifest.selected_nodeids),
        ):
            dups = _duplicates(values)
            if dups:
                errors.append(
                    f"stage {stage} worker {manifest.worker}: duplicate {field}: "
                    f"{len(dups)} ({_sample(dups)})"
                )
    baseline = manifests[0]
    baseline_all = set(baseline.all_nodeids)
    baseline_selected = set(baseline.selected_nodeids)
    for manifest in manifests[1:]:
        all_set = set(manifest.all_nodeids)
        if all_set != baseline_all:
            missing_all = sorted(baseline_all - all_set)
            extra_all = sorted(all_set - baseline_all)
            errors.append(
                f"stage {stage}: worker {manifest.worker} collected a different all_nodeids "
                f"set: missing={len(missing_all)} ({_sample(missing_all)}) "
                f"extra={len(extra_all)} ({_sample(extra_all)})"
            )
        selected_set = set(manifest.selected_nodeids)
        if selected_set != baseline_selected:
            missing_selected = sorted(baseline_selected - selected_set)
            extra_selected = sorted(selected_set - baseline_selected)
            errors.append(
                f"stage {stage}: worker {manifest.worker} selected a different nodeid set: "
                f"missing={len(missing_selected)} ({_sample(missing_selected)}) "
                f"extra={len(extra_selected)} ({_sample(extra_selected)})"
            )
    executed_by: dict[str, str] = {}
    for manifest in manifests:
        for nodeid in manifest.results:
            if nodeid in executed_by:
                errors.append(
                    f"stage {stage}: nodeid executed by multiple workers "
                    f"({executed_by[nodeid]}, {manifest.worker}): {nodeid}"
                )
            else:
                executed_by[nodeid] = manifest.worker
    result_set = set(executed_by)
    if not collect_only:
        not_executed = sorted(baseline_selected - result_set)
        unexpected = sorted(result_set - baseline_selected)
        if not_executed:
            errors.append(
                f"stage {stage}: selected but not executed: {len(not_executed)} "
                f"({_sample(not_executed)})"
            )
        if unexpected:
            errors.append(
                f"stage {stage}: executed but not selected: {len(unexpected)} "
                f"({_sample(unexpected)})"
            )
    elif result_set:
        errors.append(
            f"stage {stage}: collect-only run recorded executed tests: {len(result_set)} "
            f"({_sample(sorted(result_set))})"
        )
    not_collected = sorted(baseline_selected - baseline_all)
    if not_collected:
        errors.append(
            f"stage {stage}: selected nodeids missing from all_nodeids: "
            f"{len(not_collected)} ({_sample(not_collected)})"
        )
    return StageManifestSummary(
        stage=stage,
        all_nodeids=tuple(baseline.all_nodeids),
        selected_nodeids=tuple(baseline.selected_nodeids),
        result_nodeids=tuple(sorted(result_set)),
        errors=tuple(errors),
    )
