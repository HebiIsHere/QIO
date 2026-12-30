"""测试基础设施自测：scripts/run_backend_suite.py 两阶段入口（最小真实 pytest 项目）。

证明：
* 两阶段都真的执行（第一阶段失败也不跳过第二阶段），返回码传播；
* JUnit 严格分文件：pytest-parallel.xml / pytest-serial.xml，互不覆盖；输出只进 report_dir；
* 分组真的按 serial marker（mini 项目的 conftest 自行标记 serial，不依赖 QIO conftest）；
* xdist 实际生效：parallel worker 清单 xdist=true 且 worker 非 main；serial 为 main/false；
* worker 清单契约：all_nodeids / selected_nodeids / results / suite-run.json 完整；
* marker 表达式与两组 AND 叠加、--pytest-arg 原样传递、有 marker 时额外一次 universe 收集；
* 空选择（pytest exit 5）、收集失败、子进程启动失败、JUnit 缺失/损坏、worker 清单缺失
  都让入口非 0，并保留阶段原始 rc 与摘要；
* 未传 --junit-dir 时在临时 report_dir 执行完整校验、不污染仓库；
* 路径含空格/中文、调用者 cwd 不同、相对 --junit-dir 都按预期工作。

不再调用旧的全实 QIO 套件子集；真实全量套件的收集/执行覆盖由 runner 在完整运行中校验。
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
RUNNER = REPO_ROOT / "scripts" / "run_backend_suite.py"

PARALLEL_JUNIT = "pytest-parallel.xml"
SERIAL_JUNIT = "pytest-serial.xml"
JUNIT_DIR = "junit out"
PASS_ARGS = (
    "--pytest-arg",
    "tests/test_parallel.py",
    "--pytest-arg",
    "tests/test_serial.py",
)
# 通过 -p 加载的“破坏者”插件：controller 也存在，用它验证 JUnit/清单缺失场景。
TAMPER_ARGS = ("--pytest-arg=-p", "--pytest-arg=tamper_plugin")

MINI_PYPROJECT = """[tool.pytest.ini_options]
testpaths = ["tests"]
addopts = "-q"
markers = [
    "serial: mini serial module",
    "smoke: mini smoke subset",
]
"""

MINI_CONFTEST = """from __future__ import annotations

import os
from pathlib import Path

import pytest

SERIAL_MODULES = {"test_serial.py": "mini serial module"}


def pytest_collection_modifyitems(config, items):
    del config
    for item in items:
        reason = SERIAL_MODULES.get(item.path.name)
        if reason and item.get_closest_marker("serial") is None:
            item.add_marker(pytest.mark.serial(reason=reason))
"""

MINI_PARALLEL = """from __future__ import annotations

from pathlib import Path

import pytest


def test_alpha():
    assert 1 + 1 == 2


def test_beta():
    assert True


@pytest.mark.parametrize("value", [1, 2, 3])
def test_param(value):
    assert value > 0


@pytest.mark.smoke
def test_smoke_parallel():
    assert True


@pytest.mark.skip(reason="mini skip")
def test_skipped():
    assert True


def test_cwd_is_backend_root():
    assert (Path.cwd() / "pyproject.toml").is_file()
    assert (Path.cwd() / "tests" / "test_parallel.py").is_file()
"""

MINI_SERIAL = """from __future__ import annotations

import pytest


def test_serial_ok():
    assert True


@pytest.mark.smoke
def test_serial_smoke():
    assert True
"""

MINI_FAILURE_PARALLEL = """def test_parallel_failure():
    assert False, "mini parallel failure"
"""

MINI_FAILURE_SERIAL = """def test_serial_failure():
    assert False, "mini serial failure"
"""

TAMPER_PLUGINS = {
    "junit_missing": """from __future__ import annotations

from pathlib import Path


def pytest_unconfigure(config):
    if hasattr(config, "workerinput"):
        return
    xmlpath = getattr(config.option, "xmlpath", None)
    if xmlpath:
        Path(xmlpath).unlink(missing_ok=True)
""",
    "junit_corrupt": """from __future__ import annotations

from pathlib import Path


def pytest_unconfigure(config):
    if hasattr(config, "workerinput"):
        return
    xmlpath = getattr(config.option, "xmlpath", None)
    if xmlpath:
        Path(xmlpath).write_text("<testsuite", encoding="utf-8")
""",
    "junit_extra_testcase": """from __future__ import annotations

import xml.etree.ElementTree as ET
from pathlib import Path


def pytest_unconfigure(config):
    if hasattr(config, "workerinput"):
        return
    xmlpath = getattr(config.option, "xmlpath", None)
    if not xmlpath:
        return
    path = Path(xmlpath)
    if not path.is_file():
        return
    tree = ET.parse(path)
    root = tree.getroot()
    suite = next(root.iter("testsuite"), None)
    if suite is None:
        return
    ET.SubElement(
        suite,
        "testcase",
        {"classname": "tests.tamper", "name": "test_extra", "time": "0"},
    )
    tree.write(path, encoding="utf-8", xml_declaration=True)
""",
    "manifest_missing": """from __future__ import annotations

import os
from pathlib import Path


def pytest_unconfigure(config):
    if hasattr(config, "workerinput"):
        return
    manifest_dir = os.environ.get("QIO_SUITE_MANIFEST_DIR")
    stage = os.environ.get("QIO_SUITE_STAGE")
    if manifest_dir and stage:
        for path in Path(manifest_dir).glob(f"{stage}-*.json"):
            path.unlink(missing_ok=True)
""",
}


def _clean_env() -> dict[str, str]:
    env = dict(os.environ)
    for name in (
        "PYTEST_ADDOPTS",
        "PYTEST_XDIST_WORKER",
        "PYTEST_XDIST_TESTRUNUID",
        "QIO_SUITE_MANIFEST_DIR",
        "QIO_SUITE_STAGE",
        "GITHUB_STEP_SUMMARY",
    ):
        env.pop(name, None)
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def _make_mini_project(
    root: Path, *, broken_collection: bool = False, tamper: str | None = None
) -> Path:
    (root / "tests").mkdir(parents=True, exist_ok=True)
    (root / "pyproject.toml").write_text(MINI_PYPROJECT, encoding="utf-8")
    (root / "tests" / "conftest.py").write_text(MINI_CONFTEST, encoding="utf-8")
    if tamper:
        (root / "tamper_plugin.py").write_text(TAMPER_PLUGINS[tamper], encoding="utf-8")
    (root / "tests" / "test_parallel.py").write_text(MINI_PARALLEL, encoding="utf-8")
    (root / "tests" / "test_serial.py").write_text(MINI_SERIAL, encoding="utf-8")
    (root / "tests" / "test_failure_parallel.py").write_text(
        MINI_FAILURE_PARALLEL, encoding="utf-8"
    )
    (root / "tests" / "test_failure_serial.py").write_text(
        MINI_FAILURE_SERIAL, encoding="utf-8"
    )
    if broken_collection:
        (root / "tests" / "test_broken.py").write_text(
            "raise RuntimeError(\"mini collection boom\")\n", encoding="utf-8"
        )
    return root


def _run_suite(
    tmp_path: Path,
    backend: Path,
    extra: tuple[str, ...] | list[str] = (),
    *,
    junit_dir: str | None = JUNIT_DIR,
    workers: int = 2,
) -> tuple[subprocess.CompletedProcess[str], Path | None]:
    out = (tmp_path / junit_dir) if junit_dir is not None else None
    cmd = [
        sys.executable,
        str(RUNNER),
        "--workers",
        str(workers),
        "--backend-dir",
        str(backend),
    ]
    if junit_dir is not None:
        cmd += ["--junit-dir", junit_dir]
    cmd += list(extra)
    completed = subprocess.run(
        cmd,
        cwd=str(tmp_path),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=_clean_env(),
    )
    return completed, out


def _junit_counts(path: Path) -> dict[str, int]:
    root = ET.parse(path).getroot()
    return {
        key: sum(int(suite.get(key) or 0) for suite in root.iter("testsuite"))
        for key in ("tests", "failures", "errors", "skipped")
    }


def _load_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def test_runner_runs_both_stages_and_writes_split_junit(tmp_path):
    backend = _make_mini_project(tmp_path / "backend")
    completed, out = _run_suite(tmp_path, backend, PASS_ARGS)
    assert out is not None
    output = completed.stdout + completed.stderr
    assert completed.returncode == 0, output[-4000:]
    for token in ("[stage parallel]", "[stage serial]", "RESULT OK"):
        assert token in output, output[-2000:]
    parallel_junit = out / PARALLEL_JUNIT
    serial_junit = out / SERIAL_JUNIT
    assert parallel_junit.is_file() and serial_junit.is_file(), "两阶段的 JUnit 必须分文件落盘"
    parallel = _junit_counts(parallel_junit)
    serial = _junit_counts(serial_junit)
    assert parallel["tests"] == 8, parallel
    assert parallel["skipped"] == 1, parallel
    assert serial["tests"] == 2, serial
    assert parallel["failures"] == 0 and parallel["errors"] == 0, parallel
    assert serial["failures"] == 0 and serial["errors"] == 0, serial
    # 入口只把证据写进 report_dir，不污染 backend（pytest cwd）与仓库。
    xml_files = sorted(path.name for path in out.glob("*.xml"))
    assert xml_files == [PARALLEL_JUNIT, SERIAL_JUNIT], xml_files
    assert not (backend / PARALLEL_JUNIT).exists()
    assert not (backend / SERIAL_JUNIT).exists()
    assert not (backend / "workers").exists()


def test_runner_writes_worker_manifests_and_suite_report(tmp_path):
    backend = _make_mini_project(tmp_path / "backend")
    completed, out = _run_suite(tmp_path, backend, PASS_ARGS)
    assert out is not None
    output = completed.stdout + completed.stderr
    assert completed.returncode == 0, output[-4000:]
    report = _load_json(out / "suite-run.json")
    assert report["schema_version"] == 1
    assert report["result"] == "OK"
    assert report["validation"] == {"ok": True, "errors": []}
    assert report["environment"]["workers"] == 2
    assert report["environment"]["platform"]
    assert report["environment"]["python"]
    assert Path(report["environment"]["report_dir"]).resolve() == out.resolve()
    for stage in ("parallel", "serial"):
        stage_data = report["stages"][stage]
        assert stage_data["exit_code"] == 0
        assert stage_data["validation_ok"] is True
        assert stage_data["junit"] == f"pytest-{stage}.xml"
        assert stage_data["wall_seconds"] >= 0
    assert report["stages"]["parallel"]["tests"] == 8
    assert report["stages"]["parallel"]["collected"] == 8
    assert report["stages"]["parallel"]["executed"] == 8
    assert report["stages"]["serial"]["tests"] == 2
    assert report["stages"]["serial"]["collected"] == 2
    assert report["stages"]["serial"]["executed"] == 2
    workers_dir = out / "workers"
    parallel_files = sorted(path.name for path in workers_dir.glob("parallel-*.json"))
    assert parallel_files == ["parallel-gw0.json", "parallel-gw1.json"], parallel_files
    serial_files = sorted(path.name for path in workers_dir.glob("serial-*.json"))
    assert serial_files == ["serial-main.json"], serial_files
    parallel_workers = [_load_json(workers_dir / name) for name in parallel_files]
    for worker in parallel_workers:
        assert worker["schema_version"] == 1
        assert worker["stage"] == "parallel"
        assert worker["xdist"] is True, "parallel 阶段必须真的走 xdist"
        assert worker["worker"] in ("gw0", "gw1")
        assert worker["worker"] != "main"
        assert isinstance(worker["wall_seconds"], (int, float))
        assert len(worker["all_nodeids"]) == 10, "all_nodeids 是 -m 过滤前的全量收集"
        assert set(worker["selected_nodeids"]) < set(worker["all_nodeids"])
        assert len(worker["selected_nodeids"]) == 8
        assert set(worker["results"]) <= set(worker["selected_nodeids"])
        assert "database" in worker
    executed_union = set()
    for worker in parallel_workers:
        executed_union.update(worker["results"])
    assert executed_union == set(parallel_workers[0]["selected_nodeids"])
    serial_worker = _load_json(workers_dir / "serial-main.json")
    assert serial_worker["xdist"] is False
    assert serial_worker["worker"] == "main"
    assert set(serial_worker["results"]) == set(serial_worker["selected_nodeids"])
    assert len(serial_worker["selected_nodeids"]) == 2
    # 两阶段 all_nodeids 一致（同一份全量收集；xdist 没有丢/多收集）。
    assert set(parallel_workers[0]["all_nodeids"]) == set(serial_worker["all_nodeids"])
    # 结果语义：skip 带原因、通过用例 outcome=passed。
    by_nodeid: dict[str, dict] = {}
    for worker in parallel_workers:
        by_nodeid.update(worker["results"])
    skipped = [entry for nodeid, entry in by_nodeid.items() if "test_skipped" in nodeid]
    assert len(skipped) == 1, by_nodeid
    assert skipped[0]["outcome"] == "skipped" and skipped[0]["skip_reason"]
    passed = [entry for nodeid, entry in by_nodeid.items() if nodeid.endswith("::test_alpha")]
    assert len(passed) == 1 and passed[0]["outcome"] == "passed"


def test_runner_continues_serial_stage_after_parallel_failure(tmp_path):
    backend = _make_mini_project(tmp_path / "backend")
    (backend / "tests" / "test_failure_serial.py").unlink()
    completed, out = _run_suite(tmp_path, backend)
    assert out is not None
    output = completed.stdout + completed.stderr
    assert completed.returncode != 0, output[-2000:]
    assert "RESULT FAILED" in output, output[-2000:]
    assert "[stage parallel]" in output and "[stage serial]" in output, output[-2000:]
    assert "[stage serial] rc=0" in output, output[-2000:]
    parallel = _junit_counts(out / PARALLEL_JUNIT)
    serial = _junit_counts(out / SERIAL_JUNIT)
    assert parallel["tests"] == 9 and parallel["failures"] == 1, parallel
    assert serial["tests"] == 2 and serial["failures"] == 0, serial
    assert serial["errors"] == 0, serial
    report = _load_json(out / "suite-run.json")
    assert report["result"] == "FAILED"
    assert report["stages"]["parallel"]["exit_code"] != 0
    assert report["stages"]["serial"]["exit_code"] == 0
    assert report["stages"]["serial"]["validation_ok"] is True
    assert report["validation"]["ok"] is True
    assert report["stages"]["serial"]["executed"] == 2


def test_runner_returns_nonzero_when_a_stage_selects_nothing(tmp_path):
    """两阶段都跑完再退出：即使第一阶段已经失败（选不到用例 = exit 5），第二阶段仍有输出。"""
    backend = _make_mini_project(tmp_path / "backend")
    completed, out = _run_suite(
        tmp_path, backend, ["--marker", "qio_marker_that_matches_nothing"]
    )
    assert out is not None
    output = completed.stdout + completed.stderr
    assert completed.returncode != 0, output[-2000:]
    assert "RESULT FAILED" in output, output[-2000:]
    assert "[stage parallel]" in output and "[stage serial]" in output, output[-2000:]
    report = _load_json(out / "suite-run.json")
    assert report["result"] == "FAILED"
    assert report["validation"]["ok"] is False
    assert any("empty" in error for error in report["validation"]["errors"]), report["validation"]


def test_runner_reports_collection_error(tmp_path):
    backend = _make_mini_project(tmp_path / "backend", broken_collection=True)
    completed, out = _run_suite(tmp_path, backend)
    assert out is not None
    output = completed.stdout + completed.stderr
    assert completed.returncode != 0, output[-2000:]
    assert "RESULT FAILED" in output, output[-2000:]
    assert "[stage parallel]" in output and "[stage serial]" in output, output[-2000:]
    report = _load_json(out / "suite-run.json")
    assert report["result"] == "FAILED"
    assert report["validation"]["ok"] is False
    assert report["stages"]["parallel"]["exit_code"] != 0
    assert report["stages"]["serial"]["exit_code"] != 0


def test_runner_reports_subprocess_launch_failure(tmp_path):
    backend = tmp_path / "missing backend dir"
    completed, out = _run_suite(tmp_path, backend, PASS_ARGS)
    assert out is not None
    output = completed.stdout + completed.stderr
    assert completed.returncode != 0, output[-2000:]
    assert "[stage parallel]" in output and "[stage serial]" in output, output[-2000:]
    assert "could not start pytest" in output, output[-2000:]
    assert "RESULT FAILED" in output, output[-2000:]
    report = _load_json(out / "suite-run.json")
    assert report["stages"]["parallel"]["exit_code"] == 127
    assert report["stages"]["serial"]["exit_code"] == 127
    assert report["validation"]["ok"] is False
    assert any("could not start pytest" in error for error in report["validation"]["errors"])


@pytest.mark.parametrize("tamper", ["junit_missing", "junit_corrupt"])
def test_runner_detects_missing_or_corrupt_junit(tmp_path, tamper):
    """测试本身 rc=0，但 JUnit 被删/损坏：阶段原始 rc 保留，校验失败使最终非 0。"""
    backend = _make_mini_project(tmp_path / "backend", tamper=tamper)
    completed, out = _run_suite(tmp_path, backend, TAMPER_ARGS + PASS_ARGS)
    assert out is not None
    output = completed.stdout + completed.stderr
    assert completed.returncode != 0, output[-3000:]
    assert "RESULT FAILED" in output, output[-2000:]
    report = _load_json(out / "suite-run.json")
    assert report["result"] == "FAILED"
    assert report["stages"]["parallel"]["exit_code"] == 0
    assert report["stages"]["serial"]["exit_code"] == 0
    assert report["stages"]["parallel"]["validation_ok"] is False
    assert report["stages"]["serial"]["validation_ok"] is False
    assert report["validation"]["ok"] is False
    assert any("junit report" in error for error in report["validation"]["errors"]), report["validation"]
    evidence = out / "validation-errors.txt"
    assert evidence.is_file(), "校验失败必须写取证文件"
    assert "junit report" in evidence.read_text(encoding="utf-8")


def test_runner_detects_junit_testcase_count_mismatch(tmp_path):
    """JUnit testcase 元素数与 manifest results 执行数不一致：pytest rc=0 也判校验失败。"""
    backend = _make_mini_project(tmp_path / "backend", tamper="junit_extra_testcase")
    completed, out = _run_suite(tmp_path, backend, TAMPER_ARGS + PASS_ARGS)
    assert out is not None
    output = completed.stdout + completed.stderr
    assert completed.returncode != 0, output[-3000:]
    assert "RESULT FAILED" in output, output[-2000:]
    report = _load_json(out / "suite-run.json")
    assert report["result"] == "FAILED"
    assert report["stages"]["parallel"]["exit_code"] == 0
    assert report["stages"]["serial"]["exit_code"] == 0
    assert report["stages"]["parallel"]["validation_ok"] is False
    assert report["stages"]["serial"]["validation_ok"] is False
    assert report["validation"]["ok"] is False
    assert any(
        "junit testcase count" in error for error in report["validation"]["errors"]
    ), report["validation"]
    assert not any(
        "junit report" in error for error in report["validation"]["errors"]
    ), report["validation"]
    evidence = out / "validation-errors.txt"
    assert evidence.is_file()
    assert "junit testcase count" in evidence.read_text(encoding="utf-8")


def test_runner_detects_missing_worker_manifest(tmp_path):
    """worker 清单缺失（收集/执行事实丢失）必须校验失败并写取证文件。"""
    backend = _make_mini_project(tmp_path / "backend", tamper="manifest_missing")
    completed, out = _run_suite(tmp_path, backend, TAMPER_ARGS + PASS_ARGS)
    assert out is not None
    output = completed.stdout + completed.stderr
    assert completed.returncode != 0, output[-3000:]
    assert "RESULT FAILED" in output, output[-2000:]
    report = _load_json(out / "suite-run.json")
    assert report["stages"]["parallel"]["exit_code"] == 0
    assert report["stages"]["serial"]["exit_code"] == 0
    assert report["validation"]["ok"] is False
    assert any(
        "no worker manifest files" in error for error in report["validation"]["errors"]
    ), report["validation"]
    evidence = out / "validation-errors.txt"
    assert evidence.is_file(), "校验失败必须写取证文件"
    assert "no worker manifest files" in evidence.read_text(encoding="utf-8")
    assert not list((out / "workers").glob("parallel-*.json"))


def test_runner_passes_marker_and_uses_marker_filtered_universe(tmp_path):
    backend = _make_mini_project(tmp_path / "backend")
    completed, out = _run_suite(tmp_path, backend, ["--marker", "smoke"])
    assert out is not None
    output = completed.stdout + completed.stderr
    assert completed.returncode == 0, output[-4000:]
    assert "[suite] universe collect rc=0" in output, output[-2000:]
    parallel = _junit_counts(out / PARALLEL_JUNIT)
    serial = _junit_counts(out / SERIAL_JUNIT)
    assert parallel["tests"] == 1, parallel
    assert serial["tests"] == 1, serial
    report = _load_json(out / "suite-run.json")
    assert report["validation"]["ok"] is True
    assert report["stages"]["parallel"]["collected"] == 1
    assert report["stages"]["serial"]["collected"] == 1
    universe = _load_json(out / "workers" / "universe-main.json")
    assert universe["stage"] == "universe"
    assert universe["xdist"] is False
    assert len(universe["selected_nodeids"]) == 2, universe["selected_nodeids"]
    assert len(universe["all_nodeids"]) == 12, "universe 的 all 是过滤前全量"
    # 无 marker 时 universe 不落清单；有 marker 时只多一次 collect-only。
    assert len(list((out / "workers").glob("universe-*.json"))) == 1


def test_runner_without_junit_dir_uses_temp_report_dir_and_still_validates(tmp_path):
    backend = _make_mini_project(tmp_path / "backend")
    completed, out = _run_suite(tmp_path, backend, PASS_ARGS, junit_dir=None)
    assert out is None
    output = completed.stdout + completed.stderr
    assert completed.returncode == 0, output[-4000:]
    match = re.search(r"\[suite\] report_dir=(.+)$", output, re.MULTILINE)
    assert match, output[-3000:]
    report_dir = Path(match.group(1).strip())
    try:
        assert not report_dir.resolve().is_relative_to(REPO_ROOT.resolve())
        assert (report_dir / "suite-run.json").is_file()
        assert (report_dir / PARALLEL_JUNIT).is_file()
        assert (report_dir / SERIAL_JUNIT).is_file()
        report = _load_json(report_dir / "suite-run.json")
        assert report["validation"]["ok"] is True
        assert report["stages"]["parallel"]["exit_code"] == 0
        assert report["stages"]["serial"]["exit_code"] == 0
        assert report["environment"]["junit_dir"] is None
    finally:
        shutil.rmtree(report_dir, ignore_errors=True)


def test_runner_handles_paths_with_spaces_and_unicode(tmp_path):
    backend = _make_mini_project(tmp_path / "backend 目录 with space")
    completed, out = _run_suite(tmp_path, backend, PASS_ARGS, junit_dir="junit out 空格")
    assert out is not None
    output = completed.stdout + completed.stderr
    assert completed.returncode == 0, output[-4000:]
    assert (out / PARALLEL_JUNIT).is_file()
    assert (out / SERIAL_JUNIT).is_file()
    assert (out / "suite-run.json").is_file()
    assert not (backend / PARALLEL_JUNIT).exists()
    assert not (backend / "workers").exists()
    report = _load_json(out / "suite-run.json")
    assert report["environment"]["backend_dir"] == str(backend)
    assert report["stages"]["parallel"]["tests"] == 8
    assert report["validation"]["ok"] is True
