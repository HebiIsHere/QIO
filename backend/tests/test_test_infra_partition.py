"""测试基础设施自测：serial / not-serial 分区与串行清单运行期有效性（不收集真实全量套件）。

证明的是入口脚本与分区脚本的**机器可校验**不变量：
* scripts/test_partition_check.py 用最小真实 pytest 项目报并集 = 全量、交集 = 空；
* 带 marker 时 universe 用 `-m <marker>` 过滤后的集合（第三条收集路径）；
* 收集失败时分区脚本非 0 退出且打印 RESULT FAILED；
* 串行清单（文件级 / 用例级）静态上指向真实存在的测试文件与函数/类且写明原因；
* 新的运行期校验从真实收集/选择结果独立派生注册集合 R，校验 R ⊆ S、R ∩ P = ∅、
  注册条目命中与合法过滤（marker / Windows not requires_docker / 定向运行），
  错放并行、缺失模块/函数/参数实例都会让纯校验与真实 runner 非 0 退出；
* 手工构造的 nodeid 集合覆盖正确映射、同前缀函数不误匹配、参数化实例全部入串行；
* 最小真实 pytest/xdist 项目验证 runner 的默认 `--dist worksteal`、串行清单校验通过/
  失败路径、JUnit 与原始测试结果保留。

真实 QIO 套件的「并行组 ∪ 串行组 = 全量、交集 = 空、执行覆盖完整」由
scripts/run_backend_suite.py 在每个真实完整运行中通过 worker 清单机器校验；
串行清单条目是否真的命中当前平台收集到的用例也由同一运行器在完整运行中校验；
自测只操作 tmp_path 下的最小真实 pytest 项目与人工 nodeid 集合，不触发全目录收集。
"""

from __future__ import annotations

import ast
import json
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
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from run_backend_suite_support import (  # noqa: E402 - 需要先把 scripts/ 放进 sys.path
    load_serial_registry,
    validate_suite_partition,
)

MINI_PYPROJECT = """[tool.pytest.ini_options]
testpaths = ["tests"]
addopts = "-q"
markers = [
    "serial: mini serial module",
    "smoke: mini smoke subset",
]
"""

MINI_CONFTEST = """from __future__ import annotations

from pathlib import Path

import pytest

from support.serial_registry import SERIAL_MODULES, SERIAL_NODEIDS


@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(config, items):
    del config
    for item in items:
        module_name = Path(str(item.fspath)).name
        reason = SERIAL_MODULES.get(module_name)
        if reason is None:
            location, _, rest = item.nodeid.partition("::")
            normalized = Path(location).name + "::" + rest
            for prefix, node_reason in SERIAL_NODEIDS.items():
                if normalized == prefix or normalized.startswith(prefix + "["):
                    reason = node_reason
                    break
        if reason is not None and item.get_closest_marker("serial") is None:
            item.add_marker(pytest.mark.serial(reason=reason))
"""

# 故意只应用文件级清单的坏 conftest：用于证明运行期校验能抓住「注册了但没进 serial 组」。
MINI_CONFTEST_MODULE_ONLY = """from __future__ import annotations

import pytest

from support.serial_registry import SERIAL_MODULES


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


def _make_mini_project(
    root: Path,
    *,
    broken_collection: bool = False,
    serial_modules: dict[str, str] | None = None,
    serial_nodeids: dict[str, str] | None = None,
    conftest_source: str = MINI_CONFTEST,
) -> Path:
    if serial_modules is None:
        serial_modules = {"test_serial.py": "mini serial module"}
    if serial_nodeids is None:
        serial_nodeids = {}
    (root / "tests").mkdir(parents=True, exist_ok=True)
    support_dir = root / "tests" / "support"
    support_dir.mkdir(parents=True, exist_ok=True)
    (support_dir / "__init__.py").write_text("", encoding="utf-8")
    (support_dir / "serial_registry.py").write_text(
        "from __future__ import annotations\n\n"
        f"SERIAL_MODULES = {serial_modules!r}\n"
        f"SERIAL_NODEIDS = {serial_nodeids!r}\n",
        encoding="utf-8",
    )
    (root / "pyproject.toml").write_text(MINI_PYPROJECT, encoding="utf-8")
    (root / "tests" / "conftest.py").write_text(conftest_source, encoding="utf-8")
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


def test_partition_script_fails_on_stale_serial_registry(tmp_path):
    """只读分区校验也执行串行清单运行期校验：注册项没有命中任何收集项即失败。"""
    backend = _make_mini_project(
        tmp_path / "backend",
        serial_nodeids={"test_parallel.py::test_gone": "stale nodeid reason"},
    )
    completed = _run_partition(tmp_path, backend, [])
    output = completed.stdout + completed.stderr
    assert completed.returncode != 0, output[-2000:]
    assert "RESULT FAILED" in output, output[-2000:]
    assert "test_parallel.py::test_gone" in output, output[-2000:]
    assert "串行清单缺失条目" in output, output[-2000:]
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
    """串行清单静态有效，且真实规则能通过新的运行期校验（加载不经过 conftest）。

    文件存在、模块含 test_ 函数、nodeid 对应函数/类存在、原因非空是快速静态底线；
    「条目是否真的命中当前平台收集到的用例、命中项是否全部在串行组」由入口脚本在
    每轮真实完整运行里通过 validate_suite_partition 校验（见下方人工集合与真实 runner
    自测）。这里不再调用 --collect-only 扫全仓，避免重复全目录收集。

    conftest 的归一化规则（backend/tests/conftest.py 的 pytest_collection_modifyitems）：
        location, _, rest = item.nodeid.partition("::")
        normalized = Path(location).name + "::" + rest
        if normalized == prefix or normalized.startswith(prefix + "["):
    即清单条目相对 tests/ 写成 "<文件>::<test_函数>" 或 "<文件>::<Test类>::<test_方法>"，
    参数化用例通过 prefix + "[" 的前缀命中；因此静态校验按 "[" 前的基础函数名在 AST
    中查找（文件级条目则只要求模块里至少有一个 test_ 函数/方法，pytest 才收集得到）。
    """
    serial_modules, serial_nodeids, load_errors = load_serial_registry(REPO_ROOT / "backend")
    assert not load_errors, load_errors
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
    # 用真实清单规则构造最小 universe，确认新运行期校验能独立命中每条规则。
    universe = [f"tests/{module}::test_placeholder" for module in serial_modules]
    universe += [f"tests/{prefix}" for prefix in serial_nodeids]
    universe.append("tests/test_unregistered_parallel.py::test_plain")
    serial = universe[:-1]
    result = validate_suite_partition(
        {"parallel": universe, "serial": universe},
        {"parallel": [universe[-1]], "serial": serial},
        None,
        serial_modules=serial_modules,
        serial_nodeids=serial_nodeids,
    )
    assert result.ok, result.errors
    registry = result.registry
    assert registry is not None
    assert registry.missing_entries == () and registry.wrong_parallel == ()
    assert set(registry.expected) == set(serial)
    assert len(registry.matched_entries) == len(serial_modules) + len(serial_nodeids)


def _validate_registry(
    universe: list[str],
    serial_nodes: list[str],
    *,
    modules: dict[str, str] | None = None,
    nodeids: dict[str, str] | None = None,
    all_collected: list[str] | None = None,
    targeted: bool = False,
):
    """构造人工 U/P/S 调用唯一纯校验入口；all_collected 用于模拟 marker 过滤前收集。"""
    serial_set = set(serial_nodes)
    parallel = [nodeid for nodeid in universe if nodeid not in serial_set]
    full = list(all_collected) if all_collected is not None else list(universe)
    return validate_suite_partition(
        {"parallel": full, "serial": full},
        {"parallel": parallel, "serial": list(serial_nodes)},
        list(universe) if all_collected is not None else None,
        serial_modules=modules or {},
        serial_nodeids=nodeids or {},
        targeted=targeted,
    )


def test_runtime_serial_registry_accepts_correct_mapping():
    result = _validate_registry(
        [
            "tests/test_serial_mod.py::test_one",
            "tests/test_serial_mod.py::test_two",
            "tests/test_nodes.py::test_registered",
            "tests/test_nodes.py::test_plain",
        ],
        [
            "tests/test_serial_mod.py::test_one",
            "tests/test_serial_mod.py::test_two",
            "tests/test_nodes.py::test_registered",
        ],
        modules={"test_serial_mod.py": "module reason"},
        nodeids={"test_nodes.py::test_registered": "node reason"},
    )
    assert result.ok, result.errors
    registry = result.registry
    assert registry is not None and registry.ok
    assert registry.expected == (
        "tests/test_nodes.py::test_registered",
        "tests/test_serial_mod.py::test_one",
        "tests/test_serial_mod.py::test_two",
    )
    assert registry.matched_entries == (
        "test_serial_mod.py",
        "test_nodes.py::test_registered",
    )
    assert registry.missing_entries == () and registry.wrong_parallel == ()
    assert registry.not_serial == () and registry.excluded_entries == ()


def test_runtime_serial_registry_rejects_registered_node_in_parallel():
    result = _validate_registry(
        [
            "tests/test_serial_mod.py::test_one",
            "tests/test_nodes.py::test_registered",
            "tests/test_nodes.py::test_plain",
        ],
        ["tests/test_serial_mod.py::test_one"],
        modules={"test_serial_mod.py": "module reason"},
        nodeids={"test_nodes.py::test_registered": "node reason"},
    )
    assert not result.ok
    # 分区本身仍完整、无交集；失败只来自串行注册项被放进并行组。
    assert result.missing == () and result.unexpected == () and result.overlap == ()
    registry = result.registry
    assert registry is not None
    assert registry.wrong_parallel == ("tests/test_nodes.py::test_registered",)
    assert registry.not_serial == ("tests/test_nodes.py::test_registered",)
    assert any(
        "test_nodes.py::test_registered" in error and "parallel" in error
        for error in result.errors
    ), result.errors


def test_runtime_serial_registry_rejects_missing_module():
    result = _validate_registry(
        ["tests/test_nodes.py::test_registered", "tests/test_nodes.py::test_plain"],
        ["tests/test_nodes.py::test_registered"],
        modules={"test_gone.py": "stale module reason"},
        nodeids={"test_nodes.py::test_registered": "node reason"},
    )
    assert not result.ok
    registry = result.registry
    assert registry is not None
    assert registry.missing_entries == ("test_gone.py",)
    assert registry.matched_entries == ("test_nodes.py::test_registered",)
    assert any(
        "test_gone.py" in error and "no collected item" in error for error in result.errors
    ), result.errors


def test_runtime_serial_registry_rejects_missing_function():
    result = _validate_registry(
        ["tests/test_nodes.py::test_registered", "tests/test_nodes.py::test_plain"],
        ["tests/test_nodes.py::test_registered"],
        nodeids={"test_nodes.py::test_gone": "stale nodeid reason"},
    )
    assert not result.ok
    registry = result.registry
    assert registry is not None
    assert registry.missing_entries == ("test_nodes.py::test_gone",)
    assert registry.expected == ()
    assert any(
        "test_nodes.py::test_gone" in error and "no collected item" in error
        for error in result.errors
    ), result.errors


def test_runtime_serial_registry_rejects_missing_parameter_instance():
    """同函数存在但参数实例不在收集中：旧 AST 检查通过，新运行期校验必须失败。"""
    source_tree = ast.parse("def test_param(value):\n    assert value > 0\n")
    assert _symbol_exists(source_tree, ["test_param[gone]"]), "旧静态 AST 检查只看基础函数名"
    result = _validate_registry(
        [
            "tests/test_nodes.py::test_param[1]",
            "tests/test_nodes.py::test_param[2]",
            "tests/test_nodes.py::test_plain",
        ],
        ["tests/test_nodes.py::test_plain"],
        nodeids={"test_nodes.py::test_param[gone]": "node reason"},
    )
    assert not result.ok
    registry = result.registry
    assert registry is not None
    assert registry.missing_entries == ("test_nodes.py::test_param[gone]",)
    assert registry.matched_entries == ()
    assert registry.expected == ()


def test_runtime_serial_registry_rejects_wrong_parameter_placement():
    result = _validate_registry(
        [
            "tests/test_nodes.py::test_param[1]",
            "tests/test_nodes.py::test_param[2]",
            "tests/test_nodes.py::test_plain",
        ],
        ["tests/test_nodes.py::test_param[1]"],
        nodeids={"test_nodes.py::test_param": "node reason"},
    )
    assert not result.ok
    registry = result.registry
    assert registry is not None
    assert registry.expected == (
        "tests/test_nodes.py::test_param[1]",
        "tests/test_nodes.py::test_param[2]",
    )
    assert registry.wrong_parallel == ("tests/test_nodes.py::test_param[2]",)
    assert any(
        "test_nodes.py::test_param" in error and "test_param[2]" in error
        for error in result.errors
    ), result.errors


def test_runtime_serial_registry_does_not_prefix_match_functions():
    result = _validate_registry(
        ["tests/test_nodes.py::test_foo", "tests/test_nodes.py::test_foo_bar"],
        ["tests/test_nodes.py::test_foo"],
        nodeids={"test_nodes.py::test_foo": "node reason"},
    )
    assert result.ok, result.errors
    assert result.registry is not None
    assert result.registry.expected == ("tests/test_nodes.py::test_foo",)
    # 只有同前缀函数存在时，条目必须报缺失，不能误命中 test_foo_bar。
    only_longer = _validate_registry(
        ["tests/test_nodes.py::test_foo_bar", "tests/test_other.py::test_plain"],
        ["tests/test_other.py::test_plain"],
        nodeids={"test_nodes.py::test_foo": "node reason"},
    )
    assert not only_longer.ok
    assert only_longer.registry is not None
    assert only_longer.registry.missing_entries == ("test_nodes.py::test_foo",)
    assert only_longer.registry.expected == ()
    # 文件级规则同样按文件名精确匹配。
    module_result = _validate_registry(
        ["tests/test_gone.py::test_a", "tests/test_gone_extra.py::test_b"],
        ["tests/test_gone.py::test_a"],
        modules={"test_gone.py": "module reason"},
    )
    assert module_result.ok, module_result.errors
    assert module_result.registry is not None
    assert module_result.registry.expected == ("tests/test_gone.py::test_a",)


def test_runtime_serial_registry_allows_marker_excluded_entries():
    full = [
        "tests/test_serial_mod.py::test_excluded_by_marker",
        "tests/test_plain_mod.py::test_serial",
        "tests/test_other.py::test_parallel",
    ]
    result = _validate_registry(
        ["tests/test_plain_mod.py::test_serial", "tests/test_other.py::test_parallel"],
        ["tests/test_plain_mod.py::test_serial"],
        modules={
            "test_serial_mod.py": "legitimately excluded by marker",
            "test_plain_mod.py": "selected serial",
        },
        all_collected=full,
    )
    assert result.ok, result.errors
    registry = result.registry
    assert registry is not None
    assert registry.excluded_entries == ("test_serial_mod.py",)
    assert registry.missing_entries == ()
    assert registry.expected == ("tests/test_plain_mod.py::test_serial",)


def test_runtime_serial_registry_allows_windows_requires_docker_exclusion():
    """真实 registry 的 requires_docker 条目：Windows marker 过滤掉时不算缺失。"""
    modules, nodeids, errors = load_serial_registry(REPO_ROOT / "backend")
    assert not errors and modules and nodeids, errors
    docker_nodeids = {key for key, reason in nodeids.items() if "requires_docker" in reason}
    assert docker_nodeids, "真实串行清单应保留 requires_docker 条目"
    full = [f"tests/{module}::test_placeholder" for module in modules]
    full += [f"tests/{prefix}" for prefix in nodeids]
    full.append("tests/test_plain_parallel.py::test_plain")
    docker_items = {f"tests/{prefix}" for prefix in docker_nodeids}
    selected = [nodeid for nodeid in full if nodeid not in docker_items]
    serial = [
        nodeid for nodeid in selected if nodeid != "tests/test_plain_parallel.py::test_plain"
    ]
    result = _validate_registry(
        selected,
        serial,
        modules=modules,
        nodeids=nodeids,
        all_collected=full,
    )
    assert result.ok, result.errors
    registry = result.registry
    assert registry is not None
    assert registry.missing_entries == ()
    assert set(registry.excluded_entries) == docker_nodeids
    assert docker_items.isdisjoint(registry.expected)


def test_runtime_serial_registry_distinguishes_targeted_runs():
    selected = ["tests/test_nodes.py::test_registered", "tests/test_nodes.py::test_plain"]
    nodeids = {
        "test_nodes.py::test_registered": "node reason",
        "test_nodes.py::test_not_collected": "node reason",
    }
    targeted = _validate_registry(
        selected,
        ["tests/test_nodes.py::test_registered"],
        nodeids=nodeids,
        targeted=True,
    )
    assert targeted.ok, targeted.errors
    registry = targeted.registry
    assert registry is not None
    assert registry.targeted is True
    assert registry.matched_entries == ("test_nodes.py::test_registered",)
    assert registry.unverified_entries == ("test_nodes.py::test_not_collected",)
    assert registry.missing_entries == ()
    # 同样的集合在非 targeted（完整收集）运行里必须报缺失。
    strict = _validate_registry(
        selected, ["tests/test_nodes.py::test_registered"], nodeids=nodeids
    )
    assert not strict.ok
    assert strict.registry is not None
    assert strict.registry.missing_entries == ("test_nodes.py::test_not_collected",)
    # 定向运行仍必须抓住已命中项错放并行。
    wrong = _validate_registry(
        ["tests/test_nodes.py::test_registered", "tests/test_nodes.py::test_plain"],
        ["tests/test_nodes.py::test_plain"],
        nodeids={"test_nodes.py::test_registered": "node reason"},
        targeted=True,
    )
    assert not wrong.ok
    assert wrong.registry is not None
    assert wrong.registry.wrong_parallel == ("tests/test_nodes.py::test_registered",)
    # 即使同时带 --targeted，marker 过滤掉的条目仍归 excluded，不归 unverified。
    marker_and_targeted = _validate_registry(
        selected,
        ["tests/test_nodes.py::test_registered"],
        modules={"test_marker_excluded.py": "marker excluded"},
        nodeids=nodeids,
        all_collected=[
            "tests/test_marker_excluded.py::test_smoke",
            "tests/test_nodes.py::test_registered",
            "tests/test_nodes.py::test_plain",
        ],
        targeted=True,
    )
    assert marker_and_targeted.ok, marker_and_targeted.errors
    assert marker_and_targeted.registry is not None
    assert marker_and_targeted.registry.excluded_entries == ("test_marker_excluded.py",)
    assert marker_and_targeted.registry.unverified_entries == (
        "test_nodes.py::test_not_collected",
    )


def test_runtime_serial_registry_requires_nonempty_reason():
    result = _validate_registry(
        [
            "tests/test_serial_mod.py::test_one",
            "tests/test_nodes.py::test_registered",
            "tests/test_nodes.py::test_plain",
        ],
        ["tests/test_serial_mod.py::test_one", "tests/test_nodes.py::test_registered"],
        modules={"test_serial_mod.py": "  "},
        nodeids={"test_nodes.py::test_registered": ""},
        targeted=True,
    )
    assert not result.ok
    assert result.registry is not None
    assert result.registry.wrong_parallel == ()
    assert sum("empty reason" in error for error in result.errors) == 2, result.errors


def _run_runner(
    tmp_path: Path, backend: Path, *args: str
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(RUNNER), "--backend-dir", str(backend), *args],
        cwd=str(tmp_path),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=_clean_env(),
    )


def test_runner_defaults_to_worksteal_distribution():
    from run_backend_suite import parse_args

    assert parse_args([]).dist == "worksteal"
    assert parse_args(["--dist", "load"]).dist == "load"
    assert parse_args([]).targeted is False
    assert parse_args(["--targeted"]).targeted is True


def test_runner_validates_serial_registry_with_real_xdist(tmp_path):
    backend = _make_mini_project(
        tmp_path / "backend",
        serial_modules={"test_serial.py": "mini serial module"},
        serial_nodeids={"test_parallel.py::test_smoke_parallel": "mini node serial"},
    )
    completed = _run_runner(tmp_path, backend, "--workers", "2", "--junit-dir", "out")
    output = completed.stdout + completed.stderr
    assert completed.returncode == 0, output[-4000:]
    assert "--dist worksteal" in output, output[-2000:]
    assert (
        "[suite] serial-registry entries=2 expected=3 matched=2 excluded=0 "
        "unverified=0 missing=0 wrong_parallel=0 not_serial=0 targeted=False"
    ) in output, output[-3000:]
    out = tmp_path / "out"
    report = json.loads((out / "suite-run.json").read_text(encoding="utf-8"))
    assert report["result"] == "OK"
    assert report["validation"] == {"ok": True, "errors": []}
    registry = report["serial_registry"]
    assert registry["ok"] is True
    assert registry["matched_entries"] == [
        "test_serial.py",
        "test_parallel.py::test_smoke_parallel",
    ]
    assert registry["missing_entries"] == [] and registry["wrong_parallel"] == []
    assert registry["expected_count"] == 3
    workers_dir = out / "workers"
    parallel_manifests = [
        json.loads(path.read_text(encoding="utf-8"))
        for path in sorted(workers_dir.glob("parallel-*.json"))
    ]
    assert len(parallel_manifests) == 2
    assert all(worker["xdist"] is True for worker in parallel_manifests)
    assert set(parallel_manifests[0]["all_nodeids"]) == set(
        parallel_manifests[1]["all_nodeids"]
    )
    assert len(parallel_manifests[0]["all_nodeids"]) == 9
    serial_manifest = json.loads(
        (workers_dir / "serial-main.json").read_text(encoding="utf-8")
    )
    assert serial_manifest["xdist"] is False
    assert len(serial_manifest["selected_nodeids"]) == 3
    assert set(serial_manifest["results"]) == set(serial_manifest["selected_nodeids"])


def test_runner_registry_validation_allows_targeted_run(tmp_path):
    backend = _make_mini_project(
        tmp_path / "backend",
        serial_nodeids={"test_parallel.py::test_beta": "not collected in targeted run"},
    )
    selection_args = (
        "--workers",
        "2",
        "--junit-dir",
        "out",
        "--pytest-arg",
        "tests/test_parallel.py::test_alpha",
        "--pytest-arg",
        "tests/test_serial.py::test_serial_ok",
    )
    # 未显式声明 --targeted：collection 虽被 nodeid 收窄，仍按全量完整性要求判缺失。
    strict = _run_runner(tmp_path, backend, *selection_args)
    strict_report = json.loads(
        (tmp_path / "out" / "suite-run.json").read_text(encoding="utf-8")
    )
    assert strict.returncode != 0, (strict.stdout + strict.stderr)[-4000:]
    assert strict_report["serial_registry"]["targeted"] is False
    assert strict_report["serial_registry"]["missing_entries"] == [
        "test_parallel.py::test_beta"
    ]
    completed = _run_runner(tmp_path, backend, *selection_args, "--targeted")
    output = completed.stdout + completed.stderr
    assert completed.returncode == 0, output[-4000:]
    assert "targeted=True" in output, output[-2000:]
    report = json.loads(
        (tmp_path / "out" / "suite-run.json").read_text(encoding="utf-8")
    )
    assert report["result"] == "OK"
    registry = report["serial_registry"]
    assert registry["targeted"] is True
    assert registry["unverified_entries"] == ["test_parallel.py::test_beta"]
    assert registry["missing_entries"] == []


def test_runner_returns_nonzero_when_runtime_registry_validation_fails(tmp_path):
    """真实测试全过、旧 AST 检查也会通过，但运行期发现缺失条目与错放并行 → 非 0。"""
    backend = _make_mini_project(
        tmp_path / "backend",
        serial_modules={
            "test_serial.py": "mini serial module",
            "test_missing.py": "stale module entry",
        },
        serial_nodeids={"test_parallel.py::test_alpha": "registered but left in parallel"},
        conftest_source=MINI_CONFTEST_MODULE_ONLY,
    )
    # 旧静态检查只要求函数存在：test_alpha 存在，因此会漏掉错放并行。
    assert _symbol_exists(_parse(backend / "tests" / "test_parallel.py"), ["test_alpha"])
    completed = _run_runner(tmp_path, backend, "--workers", "2", "--junit-dir", "out")
    output = completed.stdout + completed.stderr
    assert completed.returncode != 0, output[-4000:]
    assert "RESULT FAILED" in output, output[-2000:]
    assert "[stage parallel]" in output and "[stage serial]" in output, output[-2000:]
    assert "registry ERROR" in output and "test_parallel.py::test_alpha" in output
    out = tmp_path / "out"
    report = json.loads((out / "suite-run.json").read_text(encoding="utf-8"))
    assert report["result"] == "FAILED"
    # 所有真实测试通过，JUnit 与阶段原始 rc 保留；失败只来自串行清单运行期校验。
    assert report["stages"]["parallel"]["exit_code"] == 0
    assert report["stages"]["serial"]["exit_code"] == 0
    assert report["stages"]["parallel"]["validation_ok"] is True
    assert report["stages"]["serial"]["validation_ok"] is True
    assert report["validation"]["ok"] is False
    errors = "\n".join(report["validation"]["errors"])
    assert "test_missing.py" in errors and "test_parallel.py::test_alpha" in errors
    registry = report["serial_registry"]
    assert registry["ok"] is False
    assert registry["missing_entries"] == ["test_missing.py"]
    assert registry["wrong_parallel"] == ["tests/test_parallel.py::test_alpha"]
    assert len(list(out.glob("pytest-*.xml"))) == 2
    evidence = (out / "validation-errors.txt").read_text(encoding="utf-8")
    assert "test_missing.py" in evidence and "test_parallel.py::test_alpha" in evidence
    assert "wrong parallel" in evidence
