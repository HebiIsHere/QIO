"""后端全量测试统一入口（本地与 CI 共用）。

契约 §7（docs/topic-application-contract-20261110.md）：

    python scripts/run_backend_suite.py [--workers N] [--junit-dir DIR] [--marker "not requires_docker"]

两个阶段（都按 marker 分组，不按名字/路径排除任何测试）：

1. 并行组：pytest -m "not serial [and (marker)]" -n N --dist worksteal（可用 --dist 覆盖）
   JUnit: <junit-dir>/pytest-parallel.xml
2. 串行组：pytest -m "serial [and (marker)]" -p no:xdist
   JUnit: <junit-dir>/pytest-serial.xml

分组不变量：两组并集 = 全量收集、交集 = 空；现在由运行器在自己的真实执行过程中
机器校验：pytest 插件 scripts/qio_suite_plugin.py 给每个执行进程写 worker 清单
（<report_dir>/workers/<stage>-<worker>.json），运行器读取并校验：

* 同一阶段各 xdist worker 的 all_nodeids 一致；所有阶段的 all_nodeids 一致
  （serial 单进程为基准，能发现 xdist 丢/多收集）；
* parallel.selected ∪ serial.selected == universe、交集为空、无重复 nodeid；
  无 --marker 时 universe = all_nodeids；有 --marker 时额外一次 `--collect-only -m marker`
  得到环境筛选后的 universe（只在 marker 非空时，不重复多轮）；
* 每个阶段 results 的 nodeid 集合 == selected_nodeids（防止 worker 崩溃/静默漏跑）。
* 串行清单运行期校验：直接读取 backend/tests/support/serial_registry.py（唯一规则
  来源，不导入 conftest/app/db/model），从本次真实 universe 独立派生注册集合 R，
  校验 R ⊆ S、R ∩ P = ∅；正常全量运行中每条注册项须命中 >=1 个收集项，错误
  参数化实例、缺失模块/函数与错放并行都会让最终结果非 0。marker 过滤掉的条目
  （如 Windows 的 not requires_docker）记入 excluded；只有显式 --targeted 的
  定向运行里被 collection 收窄而未收集到的条目才记入 unverified。

只要传了 --junit-dir 就用它作 report_dir；没传时在系统临时目录建 report_dir（不污染仓库），
仍然执行完整校验并打印证据路径。report_dir 下产出 suite-run.json（供 test_performance.py
生成 test-performance.json / test-performance-summary.md）；运行结束前尝试调用
test_performance.write_performance_report(report_dir)，统计失败只警告，不改变测试结果。

两阶段都会执行完（第一阶段失败不跳过第二阶段），任一阶段 exit code 非 0、JUnit 缺失/损坏、
worker 清单缺失/损坏或校验失败 → 脚本非 0 退出；阶段原始 rc 保留在输出与 suite-run.json。

退出码：0 = 两阶段都通过且校验通过；1 = 至少一个阶段失败或校验失败；130 = 被中断。
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

from run_backend_suite_support import (  # noqa: E402 - 需要先把 scripts/ 放进 sys.path
    STAGE_JUNIT,
    PartitionValidation,
    SerialRegistryValidation,
    configure_output,
    junit_execution_errors,
    load_serial_registry,
    load_worker_manifests,
    marker_and,
    stage_expression,
    summarize_junit_xml,
    summarize_stage_manifests,
    validate_suite_partition,
)

REPO_ROOT = _SCRIPTS_DIR.parent
BACKEND_DIR = REPO_ROOT / "backend"
PLUGIN_NAME = "qio_suite_plugin"
STAGE_NAMES = ("parallel", "serial")
_ENV_STRIP = (
    "PYTEST_ADDOPTS",
    "PYTEST_XDIST_WORKER",
    "PYTEST_XDIST_TESTRUNUID",
    "QIO_SUITE_MANIFEST_DIR",
    "QIO_SUITE_STAGE",
)


def _pytest_env() -> dict[str, str]:
    """子进程 pytest 的环境：去掉会重复注入参数/报告的变量，前置 scripts/ 以加载插件。"""
    env = dict(os.environ)
    for name in _ENV_STRIP:
        env.pop(name, None)
    scripts = str(_SCRIPTS_DIR)
    existing = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = scripts + (os.pathsep + existing if existing else "")
    return env


def _reset_manifests(manifest_dir: Path, stage: str) -> None:
    """清掉本阶段上一次运行残留的 worker 清单，避免旧 worker 文件污染本轮校验。"""
    manifest_dir.mkdir(parents=True, exist_ok=True)
    for path in manifest_dir.glob(f"{stage}-*.json"):
        try:
            path.unlink()
        except OSError:
            pass


def _read_junit(path: Path) -> tuple[dict[str, int] | None, int | None, str | None]:
    """读取 JUnit XML 汇总；返回 (tests/failures/errors/skipped 计数, testcase 元素数, 错误)。"""
    if not path.is_file():
        return None, None, f"junit report missing: {path}"
    try:
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError) as exc:
        return None, None, f"junit report corrupt: {path.name}: {type(exc).__name__}: {exc}"
    try:
        counts, testcases, suites = summarize_junit_xml(text)
    except (ET.ParseError, TypeError, ValueError, RecursionError) as exc:
        return None, None, f"junit report corrupt: {path.name}: {type(exc).__name__}: {exc}"
    if suites == 0:
        return None, None, f"junit report has no testsuite: {path.name}"
    return counts, testcases, None


def _failed_cases(path: Path, limit: int = 10) -> list[str]:
    """从 JUnit XML 取失败/错误用例名，供失败摘要使用。"""
    try:
        root = ET.parse(path).getroot()
    except (OSError, ET.ParseError):
        return []
    failed: list[str] = []
    for case in root.iter("testcase"):
        if case.find("failure") is not None or case.find("error") is not None:
            failed.append(f"{case.get('classname')}::{case.get('name')}")
    return failed[:limit]


def _registry_report(registry: SerialRegistryValidation | None) -> dict[str, Any] | None:
    """串行清单运行期校验的结构化取证（放进 suite-run.json 顶层）。"""
    if registry is None:
        return None
    return {
        "ok": registry.ok,
        "entry_count": registry.entry_count,
        "targeted": registry.targeted,
        "expected_count": len(registry.expected),
        "matched_entries": list(registry.matched_entries),
        "excluded_entries": list(registry.excluded_entries),
        "unverified_entries": list(registry.unverified_entries),
        "missing_entries": list(registry.missing_entries),
        "wrong_parallel": list(registry.wrong_parallel),
        "not_serial": list(registry.not_serial),
        "errors": list(registry.errors),
    }


def _print_registry_validation(
    registry: SerialRegistryValidation | None,
    prefix: str = "[suite]",
    *,
    show_errors: bool = True,
) -> None:
    if registry is None:
        return
    print(
        f"{prefix} serial-registry entries={registry.entry_count} "
        f"expected={len(registry.expected)} matched={len(registry.matched_entries)} "
        f"excluded={len(registry.excluded_entries)} "
        f"unverified={len(registry.unverified_entries)} "
        f"missing={len(registry.missing_entries)} "
        f"wrong_parallel={len(registry.wrong_parallel)} "
        f"not_serial={len(registry.not_serial)} targeted={registry.targeted}",
        flush=True,
    )
    if show_errors:
        for error in registry.errors[:10]:
            print(f"{prefix} registry ERROR {error[:1000]}", flush=True)


def _run_stage(
    name: str,
    expression: str,
    *,
    backend_dir: Path,
    junit_path: Path,
    workers: int,
    use_xdist: bool,
    dist: str,
    manifest_dir: Path,
    extra_args: Sequence[str],
) -> dict[str, Any]:
    """跑一个阶段并返回 {exit_code, wall_seconds, junit, counts, junit_testcases, failures, junit_error, launch_error}。"""
    cmd = [sys.executable, "-m", "pytest", "-p", PLUGIN_NAME, "-m", expression]
    if use_xdist:
        cmd += ["-n", str(workers)]
        cmd += ["--dist", dist]
    else:
        cmd += ["-p", "no:xdist"]
    cmd.append(f"--junitxml={junit_path}")
    cmd += list(extra_args)
    env = _pytest_env()
    env["QIO_SUITE_MANIFEST_DIR"] = str(manifest_dir)
    env["QIO_SUITE_STAGE"] = name
    try:
        junit_path.unlink(missing_ok=True)  # 不让上一次运行的 JUnit 冒充本次结果
    except OSError:
        pass
    print(f"[stage {name}] cwd={backend_dir}")
    print(f"[stage {name}] cmd={' '.join(cmd)}", flush=True)
    started = time.perf_counter()
    launch_error = None
    try:
        completed = subprocess.run(cmd, cwd=str(backend_dir), env=env)
        code = int(completed.returncode)
    except KeyboardInterrupt:
        print(f"[stage {name}] interrupted", flush=True)
        raise
    except OSError as exc:
        code = 127
        launch_error = (
            f"stage {name}: could not start pytest "
            f"({type(exc).__name__}: {exc})"
        )
        print(f"[stage {name}] {launch_error}", flush=True)
    elapsed = time.perf_counter() - started
    counts, junit_testcases, junit_error = _read_junit(junit_path)
    failures = _failed_cases(junit_path) if code != 0 else []
    detail = (
        " ".join(f"{key}={value}" for key, value in counts.items())
        if counts
        else "no junit report"
    )
    print(
        f"[stage {name}] rc={code} elapsed={elapsed:.1f}s {detail} junit={junit_path}",
        flush=True,
    )
    for case in failures:
        print(f"[stage {name}] FAILED {case}", flush=True)
    return {
        "exit_code": code,
        "wall_seconds": round(elapsed, 3),
        "junit": junit_path.name,
        "counts": counts,
        "junit_testcases": junit_testcases,
        "failures": failures,
        "junit_error": junit_error,
        "launch_error": launch_error,
    }


def _run_collect_only(
    stage: str,
    expression: str,
    *,
    backend_dir: Path,
    manifest_dir: Path,
    extra_args: Sequence[str],
) -> tuple[int, float, str]:
    """只收集不执行：同一插件记录清单，返回 (rc, 秒, 输出尾部)。"""
    cmd = [
        sys.executable,
        "-m",
        "pytest",
        "-p",
        PLUGIN_NAME,
        "--collect-only",
        "-q",
        "--no-header",
        "-m",
        expression,
        *extra_args,
    ]
    env = _pytest_env()
    env["QIO_SUITE_MANIFEST_DIR"] = str(manifest_dir)
    env["QIO_SUITE_STAGE"] = stage
    env["PYTHONIOENCODING"] = "utf-8"
    started = time.perf_counter()
    try:
        completed = subprocess.run(
            cmd,
            cwd=str(backend_dir),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    except OSError as exc:
        return (
            127,
            round(time.perf_counter() - started, 3),
            f"could not start pytest ({type(exc).__name__}: {exc})",
        )
    tail = ((completed.stdout or "")[-2000:] + " | " + (completed.stderr or "")[-2000:]).strip()
    return int(completed.returncode), round(time.perf_counter() - started, 3), tail


@dataclass(frozen=True)
class PartitionCollectResult:
    """collect_partition 的结果（供 test_partition_check.py 与 runner --collect-only 复用）。"""

    validation: PartitionValidation
    stage_errors: Mapping[str, tuple[str, ...]]
    universe_selected: tuple[str, ...] | None
    evidence_dir: Path

    @property
    def errors(self) -> tuple[str, ...]:
        collected: list[str] = []
        for stage in ("parallel", "serial", "universe"):
            collected.extend(self.stage_errors.get(stage, ()))
        collected.extend(self.validation.errors)
        return tuple(collected)

    @property
    def ok(self) -> bool:
        return self.validation.ok and not any(self.stage_errors.values())


def collect_partition(
    backend_dir: Path,
    marker: str,
    extra_args: Sequence[str],
    *,
    evidence_dir: Path | None = None,
    targeted: bool = False,
) -> PartitionCollectResult:
    """只读分区校验：并行/串行阶段各一次 collect-only；有 marker 时多一次 universe。

    无 marker 两次收集、有 marker 三次收集（不再单独收全量/不做 3+ 次全目录收集）。
    清单写到临时 evidence_dir/workers，不写仓库。
    """
    marker = (marker or "").strip()
    if evidence_dir is None:
        evidence_dir = Path(tempfile.mkdtemp(prefix="qio-partition-"))
    evidence_dir.mkdir(parents=True, exist_ok=True)
    manifest_dir = evidence_dir / "workers"
    for stage_name in ("parallel", "serial", "universe"):
        _reset_manifests(manifest_dir, stage_name)
    stage_errors: dict[str, tuple[str, ...]] = {}
    stage_all: dict[str, tuple[str, ...]] = {}
    stage_selected: dict[str, tuple[str, ...]] = {}
    registry_modules, registry_nodeids, registry_load_errors = load_serial_registry(backend_dir)
    for stage in STAGE_NAMES:
        _reset_manifests(manifest_dir, stage)
        expression = stage_expression(stage, marker)
        rc, elapsed, tail = _run_collect_only(
            stage,
            expression,
            backend_dir=backend_dir,
            manifest_dir=manifest_dir,
            extra_args=extra_args,
        )
        errors: list[str] = []
        if rc != 0:
            errors.append(f"collect-only failed for stage {stage}: rc={rc}: {tail}")
        manifests, load_errors = load_worker_manifests(manifest_dir, stage)
        summary = summarize_stage_manifests(
            stage,
            manifests,
            collect_only=True,
            expect_xdist=False,
            expected_worker_count=1,
            load_errors=load_errors,
        )
        errors.extend(summary.errors)
        stage_errors[stage] = tuple(errors)
        stage_all[stage] = summary.all_nodeids
        stage_selected[stage] = summary.selected_nodeids
        print(
            f"[partition] collect {stage} rc={rc} elapsed={elapsed:.1f}s "
            f"selected={len(set(summary.selected_nodeids))}",
            flush=True,
        )
    universe_selected: tuple[str, ...] | None = None
    if marker:
        stage = "universe"
        _reset_manifests(manifest_dir, stage)
        rc, elapsed, tail = _run_collect_only(
            stage,
            marker,
            backend_dir=backend_dir,
            manifest_dir=manifest_dir,
            extra_args=extra_args,
        )
        errors = []
        if rc != 0:
            errors.append(f"collect-only universe failed: rc={rc}: {tail}")
        manifests, load_errors = load_worker_manifests(manifest_dir, stage)
        summary = summarize_stage_manifests(
            stage,
            manifests,
            collect_only=True,
            expect_xdist=False,
            expected_worker_count=1,
            load_errors=load_errors,
        )
        errors.extend(summary.errors)
        stage_errors[stage] = tuple(errors)
        stage_all[stage] = summary.all_nodeids
        universe_selected = summary.selected_nodeids
        print(
            f"[partition] collect universe rc={rc} elapsed={elapsed:.1f}s "
            f"selected={len(set(universe_selected))}",
            flush=True,
        )
    validation = validate_suite_partition(
        stage_all,
        {
            "parallel": stage_selected.get("parallel", ()),
            "serial": stage_selected.get("serial", ()),
        },
        universe_selected,
        serial_modules=registry_modules,
        serial_nodeids=registry_nodeids,
        targeted=targeted,
        registry_errors=registry_load_errors,
    )
    return PartitionCollectResult(
        validation=validation,
        stage_errors=stage_errors,
        universe_selected=universe_selected,
        evidence_dir=evidence_dir,
    )


def _write_json_atomic(path: Path, data: Any, *, indent: int | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(
        json.dumps(data, ensure_ascii=False, indent=indent),
        encoding="utf-8",
    )
    os.replace(tmp, path)


def _write_validation_evidence(
    report_dir: Path, errors: Sequence[str], validation: PartitionValidation
) -> Path:
    path = report_dir / "validation-errors.txt"
    lines = ["QIO backend suite validation FAILED", f"report_dir: {report_dir}", "", "errors:"]
    for error in errors:
        lines.append(f"- {error}")
    lines += ["", "samples:"]
    for label, values in (
        ("missing (universe - (parallel|serial))", validation.missing),
        ("unexpected ((parallel|serial) - universe)", validation.unexpected),
        ("overlap (parallel & serial)", validation.overlap),
        ("duplicate nodeids", validation.duplicate_nodeids),
    ):
        lines.append(f"{label}: {len(values)}")
        for item in list(values)[:20]:
            lines.append(f"  - {item}")
    registry = validation.registry
    if registry is not None:
        lines += ["", "serial registry:"]
        lines.append(
            f"targeted: {registry.targeted}; entries: {registry.entry_count}; "
            f"expected: {len(registry.expected)}; "
            f"matched entries: {len(registry.matched_entries)}; "
            f"excluded: {len(registry.excluded_entries)}; "
            f"unverified: {len(registry.unverified_entries)}; "
            f"missing entries: {len(registry.missing_entries)}; "
            f"wrong parallel: {len(registry.wrong_parallel)}; "
            f"not serial: {len(registry.not_serial)}"
        )
        for label, values in (
            ("missing registry entries", registry.missing_entries),
            ("wrong parallel (R & P)", registry.wrong_parallel),
            ("not serial (R - S)", registry.not_serial),
            ("excluded by filter", registry.excluded_entries),
            ("unverified (targeted run)", registry.unverified_entries),
        ):
            lines.append(f"{label}: {len(values)}")
            for item in list(values)[:20]:
                lines.append(f"  - {item}")
        for error in registry.errors[:20]:
            lines.append(f"  ! {error}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _maybe_write_performance_report(report_dir: Path) -> None:
    """运行结束调用 test_performance.write_performance_report(report_dir)。

    模块由 Agent F 提供，可能缺席；失败只打印警告，不改变/不掩盖测试结果或退出码。
    """
    try:
        import test_performance
    except Exception as exc:  # noqa: BLE001 - 性能统计是附加产物，不能影响测试结果
        print(
            f"[suite] performance report not generated "
            f"(import test_performance failed: {type(exc).__name__}: {exc})",
            flush=True,
        )
        return
    writer = getattr(test_performance, "write_performance_report", None)
    if not callable(writer):
        print(
            "[suite] performance report not generated "
            "(test_performance.write_performance_report not found)",
            flush=True,
        )
        return
    try:
        result = writer(report_dir)
    except Exception as exc:  # noqa: BLE001 - 同上
        print(
            f"[suite] WARNING performance report failed: {type(exc).__name__}: {exc}",
            flush=True,
        )
        return
    md_path: Path | None = None
    if isinstance(result, dict):
        for key in ("md_path", "markdown_path"):
            value = result.get(key)
            if value:
                md_path = Path(str(value))
                break
    elif isinstance(result, (str, Path)):
        md_path = Path(result)
    if md_path is None:
        candidate = report_dir / "test-performance-summary.md"
        md_path = candidate if candidate.is_file() else None
    if md_path is None or not md_path.is_file():
        print("[suite] performance report generated without a markdown file", flush=True)
        return
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
    if not summary_path:
        print(f"[suite] performance_summary={md_path}", flush=True)
        return
    try:
        text = md_path.read_text(encoding="utf-8")
        with open(summary_path, "a", encoding="utf-8") as handle:
            handle.write(text if text.endswith("\n") else text + "\n")
    except Exception as exc:  # noqa: BLE001 - 摘要追加失败不能改变测试结果
        print(
            f"[suite] WARNING could not append to GITHUB_STEP_SUMMARY: {type(exc).__name__}: {exc}",
            flush=True,
        )
        return
    print(f"[suite] performance_summary appended to GITHUB_STEP_SUMMARY: {md_path}", flush=True)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="后端全量测试统一入口：并行组（xdist）+ 串行组（serial）。",
    )
    parser.add_argument("--workers", type=int, default=4, help="并行组 xdist worker 数（默认 4；禁止 auto）")
    parser.add_argument(
        "--dist",
        default="worksteal",
        choices=("worksteal", "load", "loadscope", "loadfile", "loadgroup"),
        help="并行组 xdist 调度策略（默认 worksteal，避免长尾用例块堆积在单个 worker）",
    )
    parser.add_argument(
        "--junit-dir",
        default=None,
        help="JUnit/报告输出目录（相对调用者当前目录解析）；两个阶段分别写 pytest-parallel.xml / pytest-serial.xml",
    )
    parser.add_argument("--marker", default="", help='附加 marker 表达式（两组都用 AND 叠加），如 "not requires_docker"')
    parser.add_argument(
        "--pytest-arg",
        action="append",
        default=[],
        metavar="ARG",
        help="额外 pytest 参数（可重复；本地小样本调试用，CI 不用）",
    )
    parser.add_argument(
        "--backend-dir",
        default=None,
        help="pytest 的工作目录（默认仓库 backend；自测用）",
    )
    parser.add_argument(
        "--collect-only",
        action="store_true",
        help="只做分区收集校验（复用 test_partition_check 的收集/校验逻辑，不执行测试）",
    )
    parser.add_argument(
        "--targeted",
        action="store_true",
        help="显式声明这是收窄 collection 的定向运行（配合 --pytest-arg 选择用例）："
        "未收集到的串行清单条目记为 unverified 而不是缺失；全量运行不要传",
    )
    args = parser.parse_args(argv)
    if args.workers < 1:
        parser.error("--workers 必须 >= 1")
    return args


def main(argv: list[str] | None = None) -> int:
    configure_output()
    args = parse_args(argv)
    backend_dir = Path(args.backend_dir) if args.backend_dir else BACKEND_DIR
    if not backend_dir.is_absolute():
        backend_dir = (Path.cwd() / backend_dir).resolve()
    extra = list(args.pytest_arg)
    marker = args.marker.strip()

    if args.collect_only:
        result = collect_partition(backend_dir, marker, extra, targeted=args.targeted)
        validation = result.validation
        for error in result.errors[:10]:
            print(f"[suite] ERROR {error[:1000]}", flush=True)
        print(
            f"[suite] collect-only full={validation.universe_count} "
            f"parallel={validation.parallel_count} serial={validation.serial_count} "
            f"union={validation.union_count} overlap={validation.intersection_count} "
            f"missing={len(validation.missing)} unexpected={len(validation.unexpected)} "
            f"duplicate={len(validation.duplicate_nodeids)}",
            flush=True,
        )
        _print_registry_validation(validation.registry, "[suite]", show_errors=False)
        print(f"[suite] evidence={result.evidence_dir}", flush=True)
        print("[suite] RESULT " + ("OK" if result.ok else "FAILED"), flush=True)
        return 0 if result.ok else 1

    if args.junit_dir:
        report_dir = Path(args.junit_dir)
        if not report_dir.is_absolute():
            report_dir = (Path.cwd() / report_dir).resolve()
    else:
        report_dir = Path(tempfile.mkdtemp(prefix="qio-suite-"))
    report_dir.mkdir(parents=True, exist_ok=True)
    manifest_dir = report_dir / "workers"
    for stage_name in ("parallel", "serial", "universe"):
        _reset_manifests(manifest_dir, stage_name)
    try:
        (report_dir / "validation-errors.txt").unlink(missing_ok=True)
    except OSError:
        pass
    print(
        f"[suite] backend={backend_dir} workers={args.workers} "
        f"marker={marker!r} report_dir={report_dir}",
        flush=True,
    )
    started_at = datetime.now(timezone.utc).isoformat()
    suite_started = time.perf_counter()
    registry_modules, registry_nodeids, registry_load_errors = load_serial_registry(backend_dir)
    for error in registry_load_errors:
        print(f"[suite] registry ERROR {error[:1000]}", flush=True)
    stages: dict[str, dict[str, Any]] = {}
    stage_errors: dict[str, list[str]] = {}
    stage_all: dict[str, tuple[str, ...]] = {}
    stage_selected: dict[str, tuple[str, ...]] = {}
    for name, use_xdist in (("parallel", True), ("serial", False)):
        expression = stage_expression(name, marker)
        junit_path = report_dir / STAGE_JUNIT[name]
        _reset_manifests(manifest_dir, name)
        data = _run_stage(
            name,
            expression,
            backend_dir=backend_dir,
            junit_path=junit_path,
            workers=args.workers,
            use_xdist=use_xdist,
            dist=args.dist,
            manifest_dir=manifest_dir,
            extra_args=extra,
        )
        manifests, load_errors = load_worker_manifests(manifest_dir, name)
        summary = summarize_stage_manifests(
            name,
            manifests,
            collect_only=False,
            expect_xdist=use_xdist,
            expected_worker_count=args.workers if use_xdist else 1,
            load_errors=load_errors,
        )
        errors = list(summary.errors)
        if data["launch_error"]:
            errors.append(data["launch_error"])
        if data["junit_error"]:
            errors.append(data["junit_error"])
        # JUnit testcase 元素数必须与 results 去重后的执行数一致（skipped 也应有 testcase；
        # 不用 testsuite tests 属性，pytest 9 + xdist 下它可能大于 testcase 数）。
        errors.extend(
            junit_execution_errors(name, data["junit_testcases"], summary.result_nodeids)
        )
        stage_errors[name] = errors
        stage_all[name] = summary.all_nodeids
        stage_selected[name] = summary.selected_nodeids
        counts = data["counts"] or {}
        stages[name] = {
            "exit_code": data["exit_code"],
            "wall_seconds": data["wall_seconds"],
            "tests": counts.get("tests") if data["counts"] is not None else None,
            "collected": len(set(summary.selected_nodeids)),
            "executed": len(summary.result_nodeids),
            "validation_ok": not errors,
            "junit": data["junit"],
            "counts": data["counts"],
            "failures": data["failures"][:10],
            "errors": errors,
        }
        print(
            f"[stage {name}] validation_ok={not errors} "
            f"collected={len(set(summary.selected_nodeids))} "
            f"executed={len(summary.result_nodeids)}",
            flush=True,
        )
        for error in errors[:5]:
            print(f"[stage {name}] validation error: {error[:1000]}", flush=True)
    marker_universe: tuple[str, ...] | None = None
    if marker:
        stage = "universe"
        _reset_manifests(manifest_dir, stage)
        rc, elapsed, tail = _run_collect_only(
            stage,
            marker,
            backend_dir=backend_dir,
            manifest_dir=manifest_dir,
            extra_args=extra,
        )
        universe_errors: list[str] = []
        if rc != 0:
            universe_errors.append(f"collect-only universe failed: rc={rc}: {tail}")
        manifests, load_errors = load_worker_manifests(manifest_dir, stage)
        summary = summarize_stage_manifests(
            stage,
            manifests,
            collect_only=True,
            expect_xdist=False,
            expected_worker_count=1,
            load_errors=load_errors,
        )
        universe_errors.extend(summary.errors)
        stage_errors[stage] = universe_errors
        stage_all[stage] = summary.all_nodeids
        marker_universe = summary.selected_nodeids
        print(
            f"[suite] universe collect rc={rc} elapsed={elapsed:.1f}s "
            f"selected={len(set(marker_universe))}",
            flush=True,
        )
        for error in universe_errors[:5]:
            print(f"[suite] universe validation error: {error[:1000]}", flush=True)
    validation = validate_suite_partition(
        stage_all,
        {
            "parallel": stage_selected.get("parallel", ()),
            "serial": stage_selected.get("serial", ()),
        },
        marker_universe,
        serial_modules=registry_modules,
        serial_nodeids=registry_nodeids,
        targeted=args.targeted,
        registry_errors=registry_load_errors,
    )
    all_errors: list[str] = []
    for name in ("parallel", "serial", "universe"):
        all_errors.extend(stage_errors.get(name, []))
    all_errors.extend(validation.errors)
    validation_ok = not all_errors
    stage_failed = [
        name
        for name in ("parallel", "serial")
        if stages[name]["exit_code"] != 0 or not stages[name]["validation_ok"]
    ]
    failed_stages = list(stage_failed)
    if not validation_ok and not failed_stages:
        failed_stages.append("validation")
    suite_ok = all(stages[name]["exit_code"] == 0 for name in ("parallel", "serial")) and validation_ok
    suite_report = {
        "schema_version": 1,
        "environment": {
            "platform": sys.platform,
            "python": platform.python_version(),
            "backend_dir": str(backend_dir),
            "workers": args.workers,
            "marker": marker,
            "pytest_args": extra,
            "junit_dir": str(report_dir) if args.junit_dir else None,
            "report_dir": str(report_dir),
            "started_at": started_at,
            "finished_at": datetime.now(timezone.utc).isoformat(),
            "wall_seconds": round(time.perf_counter() - suite_started, 3),
        },
        "stages": stages,
        "validation": {"ok": validation_ok, "errors": all_errors},
        "serial_registry": _registry_report(validation.registry),
        "result": "OK" if suite_ok else "FAILED",
    }
    suite_report_path = report_dir / "suite-run.json"
    _write_json_atomic(suite_report_path, suite_report, indent=2)
    if not validation_ok:
        evidence = _write_validation_evidence(report_dir, all_errors, validation)
        print(
            f"[suite] validation FAILED missing={len(validation.missing)} "
            f"extra={len(validation.unexpected)} overlap={len(validation.overlap)} "
            f"duplicate={len(validation.duplicate_nodeids)}",
            flush=True,
        )
        for label, values in (
            ("missing", validation.missing),
            ("extra", validation.unexpected),
            ("overlap", validation.overlap),
            ("duplicate", validation.duplicate_nodeids),
        ):
            for item in list(values)[:5]:
                print(f"[suite] {label}: {item}", flush=True)
        _print_registry_validation(validation.registry, "[suite]")
        print(f"[suite] validation_evidence={evidence}", flush=True)
    else:
        _print_registry_validation(validation.registry, "[suite]", show_errors=False)
    _maybe_write_performance_report(report_dir)
    total_tests = 0
    total_failed = 0
    total_elapsed = 0.0
    for name in ("parallel", "serial"):
        stage_counts = stages[name]["counts"] or {}
        total_tests += stage_counts.get("tests", 0)
        total_failed += stage_counts.get("failures", 0) + stage_counts.get("errors", 0)
        total_elapsed += stages[name]["wall_seconds"]
    print(
        f"[suite] stages={len(stages)} tests={total_tests} failed={total_failed} "
        f"elapsed={total_elapsed:.1f}s failed_stages={failed_stages or 'none'}",
        flush=True,
    )
    print(f"[suite] report_dir={report_dir}", flush=True)
    print(f"[suite] suite_report={suite_report_path}", flush=True)
    suffix = f" ({(', '.join(failed_stages))})" if failed_stages else ""
    print("[suite] RESULT " + ("OK" if suite_ok else "FAILED") + suffix, flush=True)
    return 0 if suite_ok else 1


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        raise SystemExit(130)
