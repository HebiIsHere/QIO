"""测试基础设施自测：serial / not-serial 分区与串行清单有效性（不再收集真实全量套件）。

证明的是入口脚本与分区脚本的**机器可校验**不变量：
* scripts/test_partition_check.py 用最小真实 pytest 项目报并集 = 全量、交集 = 空；
* 带 marker 时 universe 用 `-m <marker>` 过滤后的集合（第三条收集路径）；
* 收集失败时分区脚本非 0 退出且打印 RESULT FAILED；
* conftest 的串行清单（文件级 / 用例级）静态上指向真实存在的测试文件与函数/类，
  且每条都写明原因（运行期“每个条目真的命中 serial 用例”由 conftest 与运行器的
  真实完整批次校验承担，避免自测再扫一遍全仓）。

真实 QIO 套件的「并行组 ∪ 串行组 = 全量、交集 = 空、执行覆盖完整」由
scripts/run_backend_suite.py 在每个真实完整运行中通过 worker 清单机器校验；
自测只操作 tmp_path 下的最小真实 pytest 项目，不触发全目录收集。
"""

from __future__ import annotations

import ast
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
TESTS_DIR = REPO_ROOT / "backend" / "tests"
PARTITION_SCRIPT = REPO_ROOT / "scripts" / "test_partition_check.py"
RUNNER = REPO_ROOT / "scripts" / "run_backend_suite.py"

MINI_PYPROJECT = """[tool.pytest.ini_options]
testpaths = ["tests"]
addopts = "-q"
markers = [
    "serial: mini serial module",
    "smoke: mini smoke subset",
]
"""

MINI_CONFTEST = """from __future__ import annotations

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
"""

MINI_SERIAL = """from __future__ import annotations

import pytest


def test_serial_ok():
    assert True


@pytest.mark.smoke
def test_serial_smoke():
    assert True
"""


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


def _make_mini_project(root: Path, *, broken_collection: bool = False) -> Path:
    (root / "tests").mkdir(parents=True, exist_ok=True)
    (root / "pyproject.toml").write_text(MINI_PYPROJECT, encoding="utf-8")
    (root / "tests" / "conftest.py").write_text(MINI_CONFTEST, encoding="utf-8")
    (root / "tests" / "test_parallel.py").write_text(MINI_PARALLEL, encoding="utf-8")
    (root / "tests" / "test_serial.py").write_text(MINI_SERIAL, encoding="utf-8")
    if broken_collection:
        (root / "tests" / "test_broken.py").write_text(
            "raise RuntimeError(\"mini collection boom\")\n", encoding="utf-8"
        )
    return root


def _run_partition(tmp_path: Path, backend: Path, extra: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(PARTITION_SCRIPT), "--backend-dir", str(backend), *extra],
        cwd=str(tmp_path),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=_clean_env(),
    )


def _counts(output: str) -> dict[str, int]:
    return {
        name: int(value)
        for name, value in re.findall(
            r"(全量 selected|并行组|串行组|并集|交集)\s*=\s*(\d+)", output
        )
    }


def _evidence_dir(output: str) -> Path:
    match = re.search(r"\[partition\] evidence=(.+)$", output, re.MULTILINE)
    assert match, output[-2000:]
    return Path(match.group(1).strip())


def test_partition_script_reports_complete_partition(tmp_path):
    """并集 = 全量、交集 = 空；计数清单必须可解析且非空。"""
    backend = _make_mini_project(tmp_path / "backend")
    completed = _run_partition(tmp_path, backend, [])
    output = completed.stdout + completed.stderr
    assert completed.returncode == 0, f"分区校验失败：" + output[-3000:]
    assert "RESULT OK" in output
    counts = _counts(output)
    assert set(counts) == {"全量 selected", "并行组", "串行组", "并集", "交集"}, output
    assert counts["全量 selected"] == 9, output
    assert counts["并行组"] == 7, output
    assert counts["串行组"] == 2, output
    assert counts["并集"] == counts["全量 selected"], output
    assert counts["交集"] == 0, output
    assert "重复 nodeid = 0" in output
    evidence = _evidence_dir(output)
    try:
        assert not evidence.resolve().is_relative_to(REPO_ROOT.resolve()), (
            f"分区校验把证据写进了仓库：{evidence}"
        )
        assert not (backend / "workers").exists()
        assert not (backend / "suite-run.json").exists()
    finally:
        shutil.rmtree(evidence, ignore_errors=True)


def test_partition_script_uses_marker_filtered_universe(tmp_path):
    """有 --marker 时 universe 来自 `--collect-only -m <marker>`，不是未过滤全量。"""
    backend = _make_mini_project(tmp_path / "backend")
    completed = _run_partition(tmp_path, backend, ["--marker", "smoke"])
    output = completed.stdout + completed.stderr
    assert completed.returncode == 0, output[-3000:]
    assert "RESULT OK" in output
    counts = _counts(output)
    assert counts["全量 selected"] == 2, output
    assert counts["并行组"] == 1, output
    assert counts["串行组"] == 1, output
    assert counts["并集"] == 2, output
    assert counts["交集"] == 0, output
    assert "[partition] collect universe" in output, output[-2000:]
    evidence = _evidence_dir(output)
    shutil.rmtree(evidence, ignore_errors=True)


def test_partition_script_passes_extra_pytest_args(tmp_path):
    """--extra-pytest-arg 必须同时传给并行组、串行组与 universe 收集。"""
    backend = _make_mini_project(tmp_path / "backend")
    completed = _run_partition(
        tmp_path,
        backend,
        [
            "--extra-pytest-arg",
            "tests/test_parallel.py::test_alpha",
            "--extra-pytest-arg",
            "tests/test_serial.py::test_serial_ok",
        ],
    )
    output = completed.stdout + completed.stderr
    assert completed.returncode == 0, output[-3000:]
    counts = _counts(output)
    assert counts["全量 selected"] == 2, output
    assert counts["并行组"] == 1, output
    assert counts["串行组"] == 1, output
    evidence = _evidence_dir(output)
    shutil.rmtree(evidence, ignore_errors=True)


def test_partition_script_fails_on_collection_error(tmp_path):
    backend = _make_mini_project(tmp_path / "backend", broken_collection=True)
    completed = _run_partition(tmp_path, backend, [])
    output = completed.stdout + completed.stderr
    assert completed.returncode != 0, output[-2000:]
    assert "RESULT FAILED" in output, output[-2000:]
    assert "[partition] ERROR" in output, output[-2000:]
    evidence = _evidence_dir(output)
    shutil.rmtree(evidence, ignore_errors=True)


def test_runner_collect_only_reuses_partition_check(tmp_path):
    """run_backend_suite.py --collect-only 复用 collect_partition（不执行测试）。"""
    backend = _make_mini_project(tmp_path / "backend")
    completed = subprocess.run(
        [sys.executable, str(RUNNER), "--collect-only", "--backend-dir", str(backend)],
        cwd=str(tmp_path),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=_clean_env(),
    )
    output = completed.stdout + completed.stderr
    assert completed.returncode == 0, output[-3000:]
    assert "RESULT OK" in output
    assert "collect-only full=9" in output, output[-2000:]
    assert "parallel=7 serial=2" in output, output[-2000:]
    match = re.search(r"\[suite\] evidence=(.+)$", output, re.MULTILINE)
    assert match, output[-2000:]
    shutil.rmtree(Path(match.group(1).strip()), ignore_errors=True)


def _parse(path: Path) -> ast.Module:
    # utf-8-sig：部分测试文件带 UTF-8 BOM，按 utf-8 读取会在源码开头留下 BOM 字符，ast.parse 报错。
    return ast.parse(path.read_text(encoding="utf-8-sig"), filename=str(path))


def _has_test_function(tree: ast.Module) -> bool:
    """模块里至少有一个 test_ 函数，或 Test* 类里有一个 test_ 方法（pytest 默认收集规则）。"""
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith(
            "test_"
        ):
            return True
        if isinstance(node, ast.ClassDef) and node.name.startswith("Test"):
            if any(
                isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef))
                and child.name.startswith("test_")
                for child in node.body
            ):
                return True
    return False


def _symbol_exists(tree: ast.Module, parts: list[str]) -> bool:
    """测试模块顶层存在 function，或 ClassDef 内存在 method（参数化后缀按前缀取函数名）。"""
    body = tree.body
    for index, raw_part in enumerate(parts):
        name = raw_part.split("[", 1)[0]
        if index == len(parts) - 1:
            return any(
                isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name
                for node in body
            )
        class_node = next(
            (
                node
                for node in body
                if isinstance(node, ast.ClassDef) and node.name == name
            ),
            None,
        )
        if class_node is None:
            return False
        body = class_node.body
    return False


def test_serial_registry_entries_are_effective():
    """conftest 的串行清单静态有效：文件存在、模块含 test_ 函数、nodeid 对应函数/类存在、原因非空。

    运行期「每个条目的前缀确实命中 serial 用例」由 conftest 与完整入口脚本的真实运行校验；
    这里不再调用 --collect-only 扫全仓（那是本文件要消除的重复全目录收集）。

    conftest 的归一化规则（backend/tests/conftest.py 的 pytest_collection_modifyitems）：
        location, _, rest = item.nodeid.partition("::")
        normalized = Path(location).name + "::" + rest
        if normalized == prefix or normalized.startswith(prefix + "["):
    即清单条目相对 tests/ 写成 "<文件>::<test_函数>" 或 "<文件>::<Test类>::<test_方法>"，
    参数化用例通过 prefix + "[" 的前缀命中；因此静态校验按 "[" 前的基础函数名在 AST
    中查找（文件级条目则只要求模块里至少有一个 test_ 函数/方法，pytest 才收集得到）。
    """
    import conftest

    serial_modules = conftest.SERIAL_MODULES
    serial_nodeids = conftest.SERIAL_NODEIDS
    assert serial_modules or serial_nodeids, "串行清单为空：串行分组没有生效"
    for module, reason in serial_modules.items():
        assert reason.strip(), f"{module} 缺少串行原因"
        path = TESTS_DIR / module
        assert path.is_file(), f"串行清单里的 {module} 文件不存在（清单失效）"
        tree = _parse(path)
        assert _has_test_function(tree), (
            f"串行清单里的 {module} 没有任何 test_ 测试函数/方法：清单条目不可能命中收集")
    for node_prefix, reason in serial_nodeids.items():
        assert reason.strip(), f"{node_prefix} 缺少串行原因"
        location, _, rest = node_prefix.partition("::")
        parts = [part for part in rest.split("::") if part]
        assert parts, f"{node_prefix} 不是文件::函数/类::方法 形式的 nodeid"
        path = TESTS_DIR / location
        assert path.is_file(), f"串行清单里的 {location} 文件不存在（清单失效）"
        tree = _parse(path)
        assert parts[-1].split("[", 1)[0].startswith("test_"), (
            f"串行清单里的 {node_prefix} 指向的函数名不是 test_：conftest 归一化后不可能命中收集"
        )
        assert _symbol_exists(tree, parts), (
            f"串行清单里的 {node_prefix} 在 {location} 的 AST 中找不到对应的测试函数/类"
        )
