"""测试基础设施自测：scripts/test_performance.py 性能统计聚合器。

全部输入用 tmp_path 合成，不运行 pytest 子进程、不依赖真实 JUnit/worker 产物；
证明：多 worker/多阶段合并、参数化 nodeid、跳过/失败原因保留、缺失/损坏输入容错、
null 字段与时间不伪造、慢测试/慢文件/阶段/Wall/worker 负载与 Top 限制、JUnit 回退来源。
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
MODULE_PATH = REPO_ROOT / "scripts" / "test_performance.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("qio_test_performance", MODULE_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


PERF = _load_module()


def _approx(actual: Any, expected: float, tol: float = 1e-6) -> None:
    assert actual is not None, f"expected ~{expected}, got None"
    assert abs(float(actual) - expected) <= tol, (actual, expected)


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def _write_raw(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _write_worker(report_dir: Path, data: dict[str, Any]) -> None:
    path = report_dir / "workers" / f"{data['stage']}-{data['worker']}.json"
    _write_json(path, data)


def _write_junit(
    path: Path,
    *,
    tests: int,
    failures: int = 0,
    errors: int = 0,
    skipped: int = 0,
    testcases: int | None = None,
) -> None:
    body = ""
    if testcases is not None:
        body = "".join('<testcase name="t"/>' for _ in range(testcases))
    _write_raw(
        path,
        '<?xml version="1.0" encoding="utf-8"?>'
        f'<testsuites><testsuite name="pytest" tests="{tests}" failures="{failures}" '
        f'errors="{errors}" skipped="{skipped}" time="1.0">{body}</testsuite></testsuites>',
    )


def _result(
    setup: Any,
    call: Any,
    teardown: Any,
    *,
    outcome: str = "passed",
    skip_reason: str | None = None,
    failed_phase: str | None = None,
) -> dict[str, Any]:
    return {
        "setup": setup,
        "call": call,
        "teardown": teardown,
        "outcome": outcome,
        "skip_reason": skip_reason,
        "failed_phase": failed_phase,
    }


def _database(
    *,
    real_migrations: int = 0,
    template_clones: int = 0,
    migration_seconds: float = 0.0,
    template_clone_seconds: float = 0.0,
    template_build_seconds: float = 0.0,
    slowest_events: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return {
        "real_migrations": real_migrations,
        "template_clones": template_clones,
        "migration_seconds": migration_seconds,
        "template_clone_seconds": template_clone_seconds,
        "template_build_seconds": template_build_seconds,
        "slowest_events": [] if slowest_events is None else slowest_events,
    }


_UNSET = object()


def _worker(
    stage: str,
    worker: str,
    results: dict[str, dict[str, Any]],
    *,
    xdist: bool | None = None,
    wall_seconds: Any = _UNSET,
    exitstatus: Any = _UNSET,
    database: Any = _UNSET,
    platform: str = "TestOS",
    python: str = "3.12.0",
) -> dict[str, Any]:
    selected = list(results.keys())
    if xdist is None:
        xdist = stage == "parallel"
    data: dict[str, Any] = {
        "schema_version": 1,
        "stage": stage,
        "worker": worker,
        "xdist": xdist,
        "platform": platform,
        "python": python,
        "all_nodeids": selected,
        "selected_nodeids": selected,
        "results": results,
    }
    if wall_seconds is not _UNSET:
        data["wall_seconds"] = wall_seconds
    if exitstatus is not _UNSET:
        data["exitstatus"] = exitstatus
    if database is _UNSET:
        data["database"] = _database()
    elif database is not None:
        data["database"] = database
    return data


def _suite_run(
    *,
    stages: dict[str, Any] | None = None,
    env_workers: int = 2,
    platform: str = "TestOS",
    python: str = "3.12.0",
    result: str = "ok",
) -> dict[str, Any]:
    if stages is None:
        stages = {
            "parallel": {"exit_code": 0, "wall_seconds": 10.0, "validation_ok": True},
            "serial": {"exit_code": 0, "wall_seconds": 2.0, "validation_ok": True},
        }
    return {
        "environment": {"platform": platform, "python": python, "workers": env_workers},
        "stages": stages,
        "validation": {"ok": True},
        "result": result,
    }


def _read_report(result: dict[str, Any]) -> dict[str, Any]:
    return json.loads(Path(result["json_path"]).read_text(encoding="utf-8"))


def test_full_report_merges_workers_stages_database_and_ordering(tmp_path):
    stages = {
        "parallel": {"exit_code": 1, "wall_seconds": 12.5, "validation_ok": True},
        "serial": {"exit_code": 0, "wall_seconds": 3.25, "validation_ok": True},
    }
    _write_json(
        tmp_path / "suite-run.json",
        _suite_run(stages=stages, env_workers=2, result="failed"),
    )
    p0 = "tests/test_b.py::test_param[one-2]"
    p1 = "tests/test_a.py::test_skip"
    p2 = "tests/test_a.py::test_fail"
    p3 = "tests/test_a.py::test_error"
    s0 = "tests/test_s.py::test_serial_slow"
    s1 = "tests/test_s.py::test_serial_skip"
    gw0 = _worker(
        "parallel",
        "gw0",
        {
            p0: _result(0.1, 1.0, 0.2),
            p1: _result(0.01, 0.0, 0.0, outcome="skipped", skip_reason="no docker"),
        },
        wall_seconds=7.0,
        database=_database(
            real_migrations=2,
            template_clones=5,
            migration_seconds=0.5,
            template_clone_seconds=0.3,
            template_build_seconds=0.4,
            slowest_events=[
                {"name": "migration", "seconds": 0.2},
                {"name": "clone", "seconds": 0.1},
            ],
        ),
    )
    gw1 = _worker(
        "parallel",
        "gw1",
        {
            p2: _result(0.05, 2.5, 0.1, outcome="failed", failed_phase="call"),
            p3: _result(0.02, 0.0, 0.0, outcome="error", failed_phase="setup"),
        },
        wall_seconds=8.0,
        database=_database(
            real_migrations=1,
            template_clones=3,
            migration_seconds=0.7,
            template_clone_seconds=0.2,
            template_build_seconds=0.6,
            slowest_events=[{"name": "migration", "seconds": 0.4}],
        ),
    )
    main = _worker(
        "serial",
        "main",
        {
            s0: _result(0.3, 3.0, 0.5),
            s1: _result(0.1, 0.1, 0.2, outcome="skipped", skip_reason="platform"),
        },
        xdist=False,
        wall_seconds=4.0,
        database=_database(
            real_migrations=1,
            template_clones=0,
            migration_seconds=0.1,
            template_clone_seconds=0.0,
            template_build_seconds=0.2,
            slowest_events=[{"name": "template_build", "seconds": 0.2}],
        ),
    )
    for worker in (gw0, gw1, main):
        _write_worker(tmp_path, worker)
    _write_junit(tmp_path / "pytest-parallel.xml", tests=4, failures=1, errors=1, skipped=1)
    _write_junit(tmp_path / "pytest-serial.xml", tests=2, failures=0, errors=0, skipped=1)

    result = PERF.write_performance_report(tmp_path)
    assert Path(result["json_path"]) == tmp_path / "test-performance.json"
    assert Path(result["md_path"]) == tmp_path / "test-performance-summary.md"
    assert Path(result["json_path"]).is_file() and Path(result["md_path"]).is_file()
    report = _read_report(result)
    assert report["schema_version"] == 1
    assert report["unmeasured"] == []
    assert report["warnings"] == []
    assert report["errors"] == []

    environment = report["environment"]
    assert environment["platform"] == "TestOS"
    assert environment["python"] == "3.12.0"
    assert environment["workers"] == 2
    assert environment["workers_by_stage"] == {"parallel": ["gw0", "gw1"], "serial": ["main"]}

    parallel = report["stages"]["parallel"]
    serial = report["stages"]["serial"]
    assert parallel["wall_seconds"] == 12.5
    assert parallel["wall_seconds_source"] == "suite-run.json"
    assert parallel["collected"] == 4 and parallel["collected_source"] == "workers.selected_nodeids"
    assert (parallel["executed"], parallel["passed"], parallel["failed"],
            parallel["skipped"], parallel["errors"], parallel["other"]) == (4, 1, 1, 1, 1, 0)
    assert parallel["exit_code"] == 1 and parallel["validation_ok"] is True
    _approx(parallel["sum_setup"], 0.18)
    _approx(parallel["sum_call"], 3.5)
    _approx(parallel["sum_teardown"], 0.3)
    assert parallel["skip_reasons"] == {"no docker": 1}
    assert [entry["nodeid"] for entry in parallel["not_passed"]] == sorted([p1, p2, p3])
    assert serial["wall_seconds"] == 3.25
    assert serial["collected"] == 2
    assert (serial["executed"], serial["passed"], serial["failed"],
            serial["skipped"], serial["errors"], serial["other"]) == (2, 1, 0, 1, 0, 0)
    assert serial["exit_code"] == 0 and serial["validation_ok"] is True
    _approx(serial["sum_setup"], 0.4)
    _approx(serial["sum_call"], 3.1)
    _approx(serial["sum_teardown"], 0.7)
    assert serial["skip_reasons"] == {"platform": 1}
    assert [entry["nodeid"] for entry in serial["not_passed"]] == [s1]

    slowest = report["slowest_tests"]
    assert [entry["nodeid"] for entry in slowest] == [s0, p2, p0, s1, p3, p1]
    assert slowest[0]["stage"] == "serial" and slowest[0]["worker"] == "main"
    _approx(slowest[0]["time"], 3.8)
    by_node = {entry["nodeid"]: entry for entry in slowest}
    assert by_node[p1]["skip_reason"] == "no docker"
    assert by_node[p1]["outcome"] == "skipped"
    assert by_node[p2]["failed_phase"] == "call"
    assert by_node[p3]["outcome"] == "errors" and by_node[p3]["failed_phase"] == "setup"

    files = report["slowest_files"]
    assert [entry["file"] for entry in files] == [
        "tests/test_s.py",
        "tests/test_a.py",
        "tests/test_b.py",
    ]
    assert files[0]["tests"] == 2 and files[0]["skipped"] == 1
    _approx(files[0]["time"], 4.2)
    assert files[1]["tests"] == 3
    assert files[1]["failed"] == 1 and files[1]["errors"] == 1 and files[1]["skipped"] == 1
    _approx(files[1]["time"], 2.68)
    _approx(files[2]["time"], 1.3)

    setups = report["slowest_setup"]
    assert len(setups) == 6 and setups[0]["nodeid"] == s0
    assert all(setups[i]["setup"] >= setups[i + 1]["setup"] for i in range(len(setups) - 1))
    teardowns = report["slowest_teardown"]
    assert len(teardowns) == 6 and teardowns[0]["nodeid"] == s0
    assert all(teardowns[i]["teardown"] >= teardowns[i + 1]["teardown"] for i in range(len(teardowns) - 1))

    assert report["serial_tests_total"] == 2
    assert [entry["nodeid"] for entry in report["serial_tests"]] == [s0, s1]

    workers = {entry["worker"]: entry for entry in report["workers"]}
    assert set(workers) == {"gw0", "gw1", "main"}
    assert workers["gw0"]["wall_seconds"] == 7.0
    assert workers["gw0"]["wall_seconds_source"] == "worker report"
    assert workers["gw0"]["tests"] == 2 and workers["gw0"]["xdist"] is True
    _approx(workers["gw0"]["sum_setup"], 0.11)
    _approx(workers["gw0"]["sum_call"], 1.0)
    _approx(workers["gw0"]["sum_teardown"], 0.2)
    _approx(workers["gw0"]["total_test_seconds"], 1.31)
    assert workers["gw1"]["wall_seconds"] == 8.0 and workers["gw1"]["tests"] == 2
    _approx(workers["gw1"]["sum_call"], 2.5)
    _approx(workers["gw1"]["total_test_seconds"], 2.67)
    assert workers["main"]["wall_seconds"] == 4.0 and workers["main"]["xdist"] is False
    assert workers["main"]["tests"] == 2
    _approx(workers["main"]["sum_setup"], 0.4)
    _approx(workers["main"]["sum_call"], 3.1)
    _approx(workers["main"]["sum_teardown"], 0.7)
    _approx(workers["main"]["total_test_seconds"], 4.2)

    database = report["database"]
    assert database["real_migrations"] == 4
    assert database["template_clones"] == 8
    _approx(database["migration_seconds"], 1.3)
    _approx(database["template_clone_seconds"], 0.5)
    _approx(database["template_build_seconds"], 1.2)
    assert database["status"] == "measured"
    assert database["slowest_events_total"] == 4
    assert [event["seconds"] for event in database["slowest_events"]] == [0.4, 0.2, 0.2, 0.1]
    assert [event["name"] for event in database["slowest_events"]] == [
        "migration",
        "migration",
        "template_build",
        "clone",
    ]

    partition = report["partition"]
    assert partition["parallel_tests"] == 4 and partition["serial_tests"] == 2
    assert partition["overlap_count"] == 0 and partition["overlap_nodeids"] == []
    assert partition["checked"] is True and partition["disjoint"] is True
    assert report["runner_result"] == "failed"
    assert report["inputs"] == {
        "suite_run": "ok",
        "junit": {"parallel": "ok", "serial": "ok"},
        "workers_dir": "ok",
        "worker_reports": 3,
    }
    markdown = Path(result["md_path"]).read_text(encoding="utf-8")
    assert "parallel" in markdown and "serial" in markdown and s0 in markdown
    assert "TestOS" in markdown


def test_missing_inputs_and_null_fields_never_fabricate_values(tmp_path):
    empty = tmp_path / "empty"
    result = PERF.write_performance_report(empty)
    assert Path(result["json_path"]).is_file() and Path(result["md_path"]).is_file()
    report = _read_report(result)
    for stage in ("parallel", "serial"):
        summary = report["stages"][stage]
        for key in (
            "wall_seconds",
            "collected",
            "executed",
            "passed",
            "failed",
            "skipped",
            "errors",
            "other",
            "exit_code",
            "validation_ok",
            "sum_setup",
            "sum_call",
            "sum_teardown",
        ):
            assert summary[key] is None, (stage, key, summary[key])
        assert summary["workers"] == []
        assert summary["counts_source"] is None
        assert summary["collected_source"] is None
    assert report["environment"]["platform"] is None
    assert report["environment"]["python"] is None
    assert report["environment"]["workers"] is None
    for key in (
        "real_migrations",
        "template_clones",
        "migration_seconds",
        "template_clone_seconds",
        "template_build_seconds",
    ):
        assert report["database"][key] is None, key
    assert report["database"]["status"] == "unmeasured"
    assert report["database"]["slowest_events"] == []
    assert report["slowest_tests"] == []
    assert report["slowest_files"] == []
    assert report["slowest_setup"] == []
    assert report["slowest_teardown"] == []
    assert report["serial_tests"] == []
    assert report["serial_tests_total"] is None
    assert report["errors"] == []
    assert "suite-run.json" in report["unmeasured"]
    assert "stages.parallel.wall_seconds" in report["unmeasured"]
    assert "database.real_migrations" in report["unmeasured"]
    assert "stages.serial.sum_call" in report["unmeasured"]

    null_dir = tmp_path / "nulls"
    nodeid = "tests/test_null.py::test_null"
    null_database = {
        "real_migrations": None,
        "template_clones": None,
        "migration_seconds": None,
        "template_clone_seconds": None,
        "template_build_seconds": None,
        "slowest_events": None,
    }
    worker = _worker(
        "parallel",
        "gw0",
        {
            nodeid: {
                "setup": None,
                "call": None,
                "teardown": None,
                "outcome": "passed",
                "skip_reason": None,
                "failed_phase": None,
            }
        },
        database=null_database,
    )
    _write_worker(null_dir, worker)
    result2 = PERF.write_performance_report(null_dir)
    report2 = _read_report(result2)
    parallel = report2["stages"]["parallel"]
    assert (parallel["executed"], parallel["passed"], parallel["failed"],
            parallel["skipped"], parallel["errors"]) == (1, 1, 0, 0, 0)
    assert parallel["collected"] == 1
    assert parallel["sum_setup"] is None
    assert parallel["sum_call"] is None
    assert parallel["sum_teardown"] is None
    assert report2["slowest_tests"] == []
    assert report2["slowest_files"] == []
    assert report2["slowest_setup"] == []
    assert report2["slowest_teardown"] == []
    for key in (
        "real_migrations",
        "template_clones",
        "migration_seconds",
        "template_clone_seconds",
        "template_build_seconds",
    ):
        assert report2["database"][key] is None, key
    assert report2["database"]["status"] == "unmeasured"
    worker_load = report2["workers"][0]
    assert worker_load["tests"] == 1
    assert worker_load["wall_seconds"] is None
    assert worker_load["sum_setup"] is None
    assert worker_load["sum_call"] is None
    assert worker_load["sum_teardown"] is None
    assert worker_load["total_test_seconds"] is None
    assert "workers.parallel.gw0.wall_seconds" in report2["unmeasured"]
    assert "workers.parallel.gw0.results" not in report2["unmeasured"]
    assert "stages.parallel.sum_setup" in report2["unmeasured"]
    assert "database.migration_seconds" in report2["unmeasured"]
    assert report2["errors"] == []
    assert report2["environment"]["platform"] == "TestOS"
    assert report2["environment"]["python"] == "3.12.0"
    assert report2["environment"]["workers"] == 1


def test_corrupt_worker_and_suite_run_are_reported_without_crashing(tmp_path):
    _write_raw(tmp_path / "suite-run.json", "{not valid json")
    _write_raw(tmp_path / "workers" / "parallel-gw0.json", "{broken")
    p_fail = "tests/test_corrupt.py::test_fail"
    p_pass = "tests/test_corrupt.py::test_pass"
    worker = _worker(
        "parallel",
        "gw1",
        {
            p_fail: _result(0.1, 1.0, 0.05, outcome="failed", failed_phase="call"),
            p_pass: _result(0.1, 0.2, 0.0),
        },
        wall_seconds=5.0,
        database=None,
    )
    _write_worker(tmp_path, worker)
    _write_junit(tmp_path / "pytest-parallel.xml", tests=2, failures=1)

    result = PERF.write_performance_report(tmp_path)
    report = _read_report(result)
    sources = {entry["source"] for entry in report["errors"]}
    assert "suite-run.json" in sources
    assert "workers/parallel-gw0.json" in sources
    parallel = report["stages"]["parallel"]
    assert (parallel["executed"], parallel["passed"], parallel["failed"],
            parallel["skipped"], parallel["errors"], parallel["other"]) == (2, 1, 1, 0, 0, 0)
    assert parallel["exit_code"] == 1
    assert parallel["exit_code_source"] == "inferred from JUnit failures/errors"
    assert parallel["wall_seconds"] is None
    assert parallel["validation_ok"] is None
    _approx(parallel["sum_setup"], 0.2)
    _approx(parallel["sum_call"], 1.2)
    _approx(parallel["sum_teardown"], 0.05)
    assert parallel["collected"] == 2
    assert report["workers"][0]["worker"] == "gw1"
    assert report["workers"][0]["wall_seconds"] == 5.0
    assert report["database"]["status"] == "unmeasured"
    assert report["database"]["real_migrations"] is None
    assert "suite-run.json" in report["unmeasured"]
    assert "workers.parallel.gw1.database" in report["unmeasured"]
    assert report["inputs"]["suite_run"] == "invalid"
    assert report["inputs"]["workers_dir"] == "ok"
    assert Path(result["md_path"]).read_text(encoding="utf-8").strip()


def test_junit_fallback_marks_sources_and_keeps_unmeasured_explicit(tmp_path):
    stages = {
        "parallel": {"exit_code": 0, "wall_seconds": 9.5, "validation_ok": True},
        "serial": {"exit_code": 1, "wall_seconds": 2.0, "validation_ok": False},
    }
    _write_json(
        tmp_path / "suite-run.json",
        _suite_run(stages=stages, env_workers=2, result="failed"),
    )
    _write_junit(tmp_path / "pytest-parallel.xml", tests=3, skipped=1)
    _write_junit(tmp_path / "pytest-serial.xml", tests=1, failures=1)

    result = PERF.write_performance_report(tmp_path)
    report = _read_report(result)
    parallel = report["stages"]["parallel"]
    serial = report["stages"]["serial"]
    assert parallel["counts_source"] == "junit"
    assert parallel["executed_source"] == "junit.tests"
    assert (parallel["executed"], parallel["passed"], parallel["failed"],
            parallel["skipped"], parallel["errors"]) == (3, 2, 0, 1, 0)
    assert parallel["collected"] == 3 and parallel["collected_source"] == "junit.tests"
    assert parallel["sum_setup"] is None and parallel["sum_call"] is None
    assert parallel["sum_teardown"] is None
    assert parallel["wall_seconds"] == 9.5
    assert parallel["exit_code"] == 0 and parallel["validation_ok"] is True
    assert (serial["executed"], serial["passed"], serial["failed"],
            serial["skipped"], serial["errors"]) == (1, 0, 1, 0, 0)
    assert serial["collected"] == 1
    assert serial["wall_seconds"] == 2.0
    assert serial["exit_code"] == 1 and serial["validation_ok"] is False
    assert report["slowest_tests"] == [] and report["slowest_files"] == []
    assert report["serial_tests"] == [] and report["serial_tests_total"] is None
    assert report["workers"] == []
    assert report["database"]["status"] == "unmeasured"
    assert "workers directory" in report["unmeasured"]
    assert "workers.parallel (no worker results; counts from JUnit)" in report["unmeasured"]
    assert "stages.parallel.sum_setup" in report["unmeasured"]
    assert (
        "workers.parallel: expected 2 worker report(s) from environment.workers, found 0"
        in report["unmeasured"]
    )
    assert "workers.serial: expected 1 worker report (main), found 0" in report["unmeasured"]
    assert report["errors"] == []
    assert report["runner_result"] == "failed"


def test_skip_and_failure_details_and_parameterized_nodeids_are_preserved(tmp_path):
    stages = {"parallel": {"exit_code": 1, "wall_seconds": 5.0, "validation_ok": True}}
    _write_json(
        tmp_path / "suite-run.json",
        _suite_run(stages=stages, env_workers=1, result="failed"),
    )
    p_skip = "tests/test_r.py::test_skip[param-1]"
    p_fail = "tests/test_r.py::test_fail[param-2]"
    p_error = "tests/test_r.py::test_error[param-3]"
    worker = _worker(
        "parallel",
        "gw0",
        {
            p_skip: _result(0.01, 0.0, 0.0, outcome="skipped", skip_reason="requires docker"),
            p_fail: _result(0.02, 0.2, 0.01, outcome="failed", failed_phase="call"),
            p_error: _result(0.03, 0.0, 0.02, outcome="error", failed_phase="teardown"),
        },
        wall_seconds=5.0,
    )
    _write_worker(tmp_path, worker)
    result = PERF.write_performance_report(tmp_path)
    report = _read_report(result)
    parallel = report["stages"]["parallel"]
    assert (parallel["executed"], parallel["passed"], parallel["failed"],
            parallel["skipped"], parallel["errors"]) == (3, 0, 1, 1, 1)
    assert parallel["skip_reasons"] == {"requires docker": 1}
    problems = {entry["nodeid"]: entry for entry in parallel["not_passed"]}
    assert set(problems) == {p_skip, p_fail, p_error}
    assert problems[p_skip]["outcome"] == "skipped"
    assert problems[p_skip]["skip_reason"] == "requires docker"
    assert problems[p_fail]["outcome"] == "failed" and problems[p_fail]["failed_phase"] == "call"
    assert problems[p_error]["outcome"] == "errors" and problems[p_error]["failed_phase"] == "teardown"
    slowest = {entry["nodeid"]: entry for entry in report["slowest_tests"]}
    assert set(slowest) == {p_skip, p_fail, p_error}
    assert slowest[p_skip]["skip_reason"] == "requires docker"
    assert slowest[p_fail]["failed_phase"] == "call"
    assert slowest[p_error]["failed_phase"] == "teardown"
    assert [entry["nodeid"] for entry in report["slowest_tests"]] == [p_fail, p_error, p_skip]
    assert all(not item.startswith("stages.parallel") for item in report["unmeasured"])
    assert report["errors"] == [] and report["warnings"] == []


def test_duplicate_and_cross_stage_nodeids_are_not_double_counted(tmp_path):
    stages = {
        "parallel": {"exit_code": 0, "wall_seconds": 6.0, "validation_ok": True},
        "serial": {"exit_code": 0, "wall_seconds": 3.0, "validation_ok": True},
    }
    _write_json(tmp_path / "suite-run.json", _suite_run(stages=stages, env_workers=2))
    dup = "tests/test_dup.py::test_same"
    shared = "tests/test_shared.py::test_shared"
    serial_only = "tests/test_serial_only.py::test_s"
    gw0 = _worker(
        "parallel",
        "gw0",
        {
            dup: _result(0.1, 0.3, 0.1),
            shared: _result(0.05, 0.2, 0.05),
        },
        wall_seconds=4.0,
    )
    gw1 = _worker(
        "parallel",
        "gw1",
        {dup: _result(0.2, 0.9, 0.2, outcome="failed", failed_phase="call")},
        wall_seconds=4.0,
    )
    main = _worker(
        "serial",
        "main",
        {
            shared: _result(0.3, 0.7, 0.1),
            serial_only: _result(0.1, 0.3, 0.0),
        },
        xdist=False,
        wall_seconds=3.0,
    )
    for worker in (gw0, gw1, main):
        _write_worker(tmp_path, worker)
    result = PERF.write_performance_report(tmp_path)
    report = _read_report(result)
    parallel = report["stages"]["parallel"]
    serial = report["stages"]["serial"]
    assert (parallel["executed"], parallel["passed"], parallel["failed"]) == (2, 2, 0)
    assert [entry["nodeid"] for entry in parallel["duplicate_nodeids"]] == [dup]
    assert parallel["duplicate_nodeids"][0]["first_worker"] == "gw0"
    assert parallel["duplicate_nodeids"][0]["duplicate_worker"] == "gw1"
    _approx(parallel["sum_setup"], 0.15)
    _approx(parallel["sum_call"], 0.5)
    _approx(parallel["sum_teardown"], 0.15)
    assert (serial["executed"], serial["passed"]) == (2, 2)
    partition = report["partition"]
    assert partition["overlap_count"] == 1
    assert partition["overlap_nodeids"] == [shared]
    assert partition["checked"] is True and partition["disjoint"] is False
    assert partition["parallel_tests"] == 2 and partition["serial_tests"] == 2
    errors_text = " ".join(entry["error"] for entry in report["errors"])
    assert "duplicate nodeid" in errors_text
    assert "both parallel and serial" in errors_text
    assert len(report["errors"]) == 2
    slowest = report["slowest_tests"]
    nodeids = [entry["nodeid"] for entry in slowest]
    assert len(nodeids) == len(set(nodeids)) == 3
    assert nodeids == [dup, serial_only, shared]
    shared_entry = [entry for entry in slowest if entry["nodeid"] == shared][0]
    assert shared_entry["worker"] == "gw0"
    _approx(shared_entry["time"], 0.3)
    assert report["serial_tests_total"] == 2
    assert [entry["nodeid"] for entry in report["serial_tests"]] == [shared, serial_only]
    files = {entry["file"]: entry for entry in report["slowest_files"]}
    assert files["tests/test_shared.py"]["tests"] == 1
    _approx(files["tests/test_shared.py"]["time"], 0.3)
    assert report["warnings"] == []
    assert report["unmeasured"] == []


def test_worker_missing_results_falls_back_to_junit(tmp_path):
    stages = {"parallel": {"exit_code": 0, "wall_seconds": 4.0, "validation_ok": True}}
    _write_json(tmp_path / "suite-run.json", _suite_run(stages=stages, env_workers=1))
    t1 = "tests/test_missing.py::test_1"
    t2 = "tests/test_missing.py::test_2"
    worker = _worker(
        "parallel",
        "gw0",
        {t1: _result(0.1, 0.1, 0.0), t2: _result(0.1, 0.1, 0.0)},
        wall_seconds=4.0,
    )
    del worker["results"]
    _write_worker(tmp_path, worker)
    _write_junit(tmp_path / "pytest-parallel.xml", tests=2)

    result = PERF.write_performance_report(tmp_path)
    report = _read_report(result)
    parallel = report["stages"]["parallel"]
    assert parallel["counts_source"] == "junit"
    assert parallel["executed_source"] == "junit.tests"
    assert (parallel["executed"], parallel["passed"], parallel["failed"],
            parallel["skipped"], parallel["errors"]) == (2, 2, 0, 0, 0)
    assert parallel["collected"] == 2
    assert parallel["collected_source"] == "workers.selected_nodeids"
    assert parallel["sum_setup"] is None and parallel["sum_call"] is None
    assert parallel["sum_teardown"] is None
    worker_load = report["workers"][0]
    assert worker_load["tests"] is None and worker_load["sum_call"] is None
    assert "workers.parallel.gw0.results" in report["unmeasured"]
    assert "workers.parallel (no worker results; counts from JUnit)" in report["unmeasured"]
    assert "stages.parallel.sum_setup" in report["unmeasured"]
    assert report["errors"] == [] and report["warnings"] == []
    assert report["database"]["status"] == "measured"


def test_top_lists_limits_worker_load_and_event_ranking(tmp_path):
    stages = {"parallel": {"exit_code": 0, "wall_seconds": 20.0, "validation_ok": True}}
    _write_json(tmp_path / "suite-run.json", _suite_run(stages=stages, env_workers=1))
    results = {}
    for i in range(35):
        nodeid = f"tests/test_{i % 25:02d}.py::test_perf_{i:02d}[param-{i}]"
        results[nodeid] = _result(
            round(0.01 * (i + 1), 6),
            round(0.1 * (i + 1), 6),
            round(0.001 * (i + 1), 6),
        )
    events = [
        {
            "name": f"ev-{i:02d}",
            "seconds": round(0.01 * (i + 1), 6),
            "duration_ms": round(10 * (i + 1), 3),
            "mode": "real_migrations",
        }
        for i in range(25)
    ]
    worker = _worker(
        "parallel",
        "gw0",
        results,
        wall_seconds=20.0,
        database=_database(slowest_events=events),
    )
    _write_worker(tmp_path, worker)
    result = PERF.write_performance_report(tmp_path)
    report = _read_report(result)
    parallel = report["stages"]["parallel"]
    assert parallel["executed"] == 35 and parallel["passed"] == 35
    assert parallel["collected"] == 35
    assert len(report["slowest_tests"]) == 30
    assert report["slowest_tests"][0]["nodeid"] == "tests/test_09.py::test_perf_34[param-34]"
    assert report["slowest_tests"][-1]["nodeid"] == "tests/test_05.py::test_perf_05[param-5]"
    test_times = [entry["time"] for entry in report["slowest_tests"]]
    assert test_times == sorted(test_times, reverse=True)
    assert len(report["slowest_files"]) == 20
    assert report["slowest_files"][0]["file"] == "tests/test_09.py"
    assert report["slowest_files"][0]["tests"] == 2
    _approx(report["slowest_files"][0]["time"], 4.995)
    file_times = [entry["time"] for entry in report["slowest_files"]]
    assert file_times == sorted(file_times, reverse=True)
    assert len(report["slowest_setup"]) == 20
    assert report["slowest_setup"][0]["nodeid"] == "tests/test_09.py::test_perf_34[param-34]"
    _approx(report["slowest_setup"][0]["setup"], 0.35)
    assert len(report["slowest_teardown"]) == 20
    assert report["slowest_teardown"][0]["nodeid"] == "tests/test_09.py::test_perf_34[param-34]"
    _approx(report["slowest_teardown"][0]["teardown"], 0.035)
    worker_load = report["workers"][0]
    assert worker_load["tests"] == 35
    assert worker_load["wall_seconds"] == 20.0 and worker_load["xdist"] is True
    _approx(worker_load["sum_setup"], 6.3)
    _approx(worker_load["sum_call"], 63.0)
    _approx(worker_load["sum_teardown"], 0.63)
    _approx(worker_load["total_test_seconds"], 69.93)
    _approx(parallel["sum_setup"], 6.3)
    _approx(parallel["sum_call"], 63.0)
    _approx(parallel["sum_teardown"], 0.63)
    database = report["database"]
    assert database["status"] == "measured"
    assert database["real_migrations"] == 0 and database["template_clones"] == 0
    assert database["migration_seconds"] == 0.0
    assert database["template_clone_seconds"] == 0.0
    assert database["template_build_seconds"] == 0.0
    assert database["slowest_events_total"] == 25
    assert len(database["slowest_events"]) == 20
    assert database["slowest_events"][0]["name"] == "ev-24"
    assert database["slowest_events"][0]["mode"] == "real_migrations"
    assert database["slowest_events"][-1]["name"] == "ev-05"
    assert report["serial_tests"] == [] and report["serial_tests_total"] is None
    assert report["errors"] == []


def test_junit_testcase_count_wins_over_inflated_testsuite_attr(tmp_path):
    """pytest 9 + xdist 的 testsuite tests 属性可大于实际 testcase 数；
    执行覆盖以 testcase 元素数为准（与 run_backend_suite_support 的口径一致）。"""
    stages = {"parallel": {"exit_code": 0, "wall_seconds": 10.0, "validation_ok": True}}
    _write_json(tmp_path / "suite-run.json", _suite_run(stages=stages, env_workers=1))
    worker = _worker(
        "parallel",
        "gw0",
        {
            "tests/test_a.py::test_one": _result(0.1, 0.2, 0.05),
            "tests/test_a.py::test_skip": _result(0.1, 0.0, 0.0, outcome="skipped", skip_reason="x"),
        },
        wall_seconds=9.0,
    )
    _write_worker(tmp_path, worker)
    # 模拟 pytest 9 + xdist：tests 属性虚高（5），真实 testcase 只有 2 个。
    _write_junit(tmp_path / "pytest-parallel.xml", tests=5, skipped=1, testcases=2)

    report = _read_report(PERF.write_performance_report(tmp_path))
    parallel = report["stages"]["parallel"]
    assert parallel["junit"]["tests"] == 2
    assert (parallel["executed"], parallel["passed"], parallel["skipped"]) == (2, 1, 1)
    assert report["warnings"] == []
    assert report["errors"] == []


def test_universe_wall_and_exit_derive_from_single_worker_report(tmp_path):
    """universe 只做收集、suite-run 不记它：单个 worker 的墙钟/退出码即阶段值，来源标 worker report。"""
    stages = {
        "parallel": {"exit_code": 0, "wall_seconds": 10.0, "validation_ok": True},
        "serial": {"exit_code": 0, "wall_seconds": 2.0, "validation_ok": True},
    }
    _write_json(tmp_path / "suite-run.json", _suite_run(stages=stages, env_workers=1))
    _write_worker(
        tmp_path,
        _worker("universe", "main", {}, xdist=False, wall_seconds=5.868, exitstatus=0),
    )

    report = _read_report(PERF.write_performance_report(tmp_path))
    universe = report["stages"]["universe"]
    assert universe["wall_seconds"] == 5.868
    assert universe["wall_seconds_source"] == "worker report"
    assert universe["exit_code"] == 0
    assert universe["exit_code_source"] == "worker report"
    assert universe["collected"] == 0 and universe["executed"] == 0
    assert "stages.universe.wall_seconds" not in report["unmeasured"]
    assert "stages.universe.exit_code" not in report["unmeasured"]
    # 执行阶段仍以 suite-run 为准，不被单个 worker 的墙钟覆盖。
    assert report["stages"]["parallel"]["wall_seconds"] == 10.0
    assert report["stages"]["parallel"]["wall_seconds_source"] == "suite-run.json"


def test_multi_worker_non_execution_stage_does_not_fake_stage_wall(tmp_path):
    stages = {"parallel": {"exit_code": 0, "wall_seconds": 10.0, "validation_ok": True}}
    _write_json(tmp_path / "suite-run.json", _suite_run(stages=stages, env_workers=1))
    _write_worker(tmp_path, _worker("collect", "main", {}, xdist=False, wall_seconds=3.0, exitstatus=0))
    _write_worker(tmp_path, _worker("collect", "aux", {}, xdist=False, wall_seconds=1.0, exitstatus=0))

    report = _read_report(PERF.write_performance_report(tmp_path))
    collect = report["stages"]["collect"]
    assert collect["wall_seconds"] is None and collect["wall_seconds_source"] is None
    assert collect["exit_code"] is None and collect["exit_code_source"] is None
    assert "stages.collect.wall_seconds" in report["unmeasured"]
    assert "stages.collect.exit_code" in report["unmeasured"]
