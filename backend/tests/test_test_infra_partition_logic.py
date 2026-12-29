"""测试基础设施纯逻辑自测（不启动 pytest 子进程、不扫全仓）。

覆盖 scripts/run_backend_suite_support.py 的 validate_partition / marker 组合 /
无 marker 与有 marker 的 universe 处理；真实子进程行为见 test_test_infra_runner.py
与 test_test_infra_partition.py。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from run_backend_suite_support import junit_execution_errors, load_worker_manifests  # noqa: E402
from run_backend_suite_support import marker_and, stage_expression, validate_partition  # noqa: E402
from run_backend_suite_support import summarize_junit_xml, validate_suite_partition  # noqa: E402


def test_validate_partition_accepts_complete_disjoint_sets():
    one = "tests/test_a.py::test_one"
    two = "tests/test_a.py::test_two"
    serial = "tests/test_b.py::test_serial"
    result = validate_partition([one, two, serial], [one, two], [serial])
    assert result.ok, result.errors
    assert result.errors == ()
    assert result.universe_count == 3
    assert result.parallel_count == 2
    assert result.serial_count == 1
    assert result.union_count == 3
    assert result.intersection_count == 0
    assert result.missing == ()
    assert result.unexpected == ()
    assert result.overlap == ()
    assert result.empty == ()
    assert result.duplicate_nodeids == ()


def test_validate_partition_detects_overlap():
    result = validate_partition(["a", "b", "c"], ["a", "b"], ["b", "c"])
    assert not result.ok
    assert result.overlap == ("b",)
    assert result.intersection_count == 1
    assert result.missing == () and result.unexpected == ()
    assert any("overlap" in error for error in result.errors), result.errors


def test_validate_partition_detects_missing_tests():
    result = validate_partition(["a", "b", "c"], ["a"], ["c"])
    assert not result.ok
    assert result.missing == ("b",)
    assert result.union_count == 2
    assert any("missing" in error for error in result.errors), result.errors


def test_validate_partition_detects_unexpected_tests():
    result = validate_partition(["a"], ["a", "b"], ["c"])
    assert not result.ok
    assert result.unexpected == ("b", "c")
    assert result.missing == ()
    assert any("unexpected" in error for error in result.errors), result.errors


def test_validate_partition_flags_empty_sets():
    empty = validate_partition([], [], [])
    assert not empty.ok
    assert empty.empty == ("universe", "parallel", "serial")
    assert all("empty" in error for error in empty.errors), empty.errors
    assert empty.missing == () and empty.unexpected == () and empty.overlap == ()

    no_serial = validate_partition(["a"], ["a"], [])
    assert not no_serial.ok
    assert no_serial.empty == ("serial",)
    assert no_serial.missing == ()


def test_validate_partition_detects_duplicates_before_set_conversion():
    duplicate = "tests/test_a.py::test_one"
    result = validate_partition(
        [duplicate, "tests/test_b.py::test_two", "tests/test_c.py::test_serial", duplicate],
        [duplicate, "tests/test_b.py::test_two"],
        ["tests/test_c.py::test_serial"],
    )
    assert not result.ok
    assert result.duplicate_nodeids == (duplicate,)
    assert result.missing == () and result.unexpected == () and result.overlap == ()
    assert any("duplicate" in error for error in result.errors), result.errors

    # 同一个 nodeid 在并行组列表里出现两次：转 set 后会消失，必须在转换前抓到。
    parallel_dup = validate_partition(["a", "b"], ["a", "a"], ["b"])
    assert not parallel_dup.ok
    assert parallel_dup.duplicate_nodeids == ("a",)
    assert any("duplicate" in error for error in parallel_dup.errors), parallel_dup.errors


def test_marker_expressions_are_combined_with_and():
    assert marker_and("not serial", "") == "not serial"
    assert marker_and("serial", "   ") == "serial"
    assert marker_and("not serial", " not requires_docker ") == (
        "not serial and (not requires_docker)"
    )
    assert stage_expression("parallel", "smoke") == "not serial and (smoke)"
    assert stage_expression("serial", "smoke") == "serial and (smoke)"
    assert stage_expression("parallel", "") == "not serial"
    assert stage_expression("serial", "") == "serial"
    with pytest.raises(ValueError):
        stage_expression("universe", "smoke")


def test_suite_partition_without_marker_uses_full_collection_as_universe():
    all_ids = ["t::one", "t::two", "t::three"]
    result = validate_suite_partition(
        {"parallel": all_ids, "serial": all_ids},
        {"parallel": ["t::one", "t::two"], "serial": ["t::three"]},
        None,
    )
    assert result.ok, result.errors
    assert result.universe_count == 3
    assert result.missing == () and result.unexpected == () and result.overlap == ()


def test_suite_partition_with_marker_uses_filtered_universe():
    all_ids = ["t::one", "t::two", "t::three"]
    result = validate_suite_partition(
        {"parallel": all_ids, "serial": all_ids, "universe": all_ids},
        {"parallel": ["t::one"], "serial": ["t::three"]},
        ["t::one", "t::three"],
    )
    assert result.ok, result.errors
    assert result.universe_count == 2
    assert result.missing == () and result.unexpected == ()

    # universe 若用了全量（含被 marker 排除的 two），就会报漏收——验证 marker 过滤生效。
    wrong = validate_suite_partition(
        {"parallel": all_ids, "serial": all_ids, "universe": all_ids},
        {"parallel": ["t::one"], "serial": ["t::three"]},
        all_ids,
    )
    assert not wrong.ok
    assert wrong.missing == ("t::two",)


def test_suite_partition_detects_xdist_dropped_collection_via_all_nodeids():
    result = validate_suite_partition(
        {"parallel": ["t::one"], "serial": ["t::one", "t::two"]},
        {"parallel": ["t::one"], "serial": ["t::one", "t::two"]},
        None,
    )
    assert not result.ok
    assert any(
        "all_nodeids mismatch" in error and "parallel" in error for error in result.errors
    ), result.errors
    # 分区本身（在各自 all_nodeids 范围内）没有漏收；失败来自跨阶段 all 不一致。
    assert result.missing == ()

def test_load_worker_manifests_reports_invalid_utf8_and_deep_json(tmp_path):
    """损坏的 worker 清单（非法 UTF-8 / 过深 JSON）必须变成校验错误，不能让 runner 崩溃。"""
    bad_utf8 = tmp_path / "bad_utf8"
    bad_utf8.mkdir()
    (bad_utf8 / "parallel-main.json").write_bytes(b"\xff\xfe{}")
    manifests, errors = load_worker_manifests(bad_utf8, "parallel")
    assert manifests == []
    assert any("unreadable/corrupt" in error for error in errors), errors
    assert any("Unicode" in error for error in errors), errors

    deep = tmp_path / "deep"
    deep.mkdir()
    (deep / "parallel-main.json").write_text("[" * 20000 + "]" * 20000, encoding="utf-8")
    manifests, errors = load_worker_manifests(deep, "parallel")
    assert manifests == []
    assert any("unreadable/corrupt" in error for error in errors), errors
    assert any("RecursionError" in error for error in errors), errors


def test_junit_testcase_count_uses_elements_not_tests_attribute():
    """pytest 9 + xdist 下 tests 属性可能大于 testcase 元素数；执行覆盖必须数 testcase。"""
    xml = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<testsuites><testsuite name="pytest" tests="7862" failures="0" errors="0" skipped="1">'
        '<testcase classname="tests.t" name="test_a" time="0.1"/>'
        '<testcase classname="tests.t" name="test_b" time="0.0"><skipped message="skip"/></testcase>'
        "</testsuite></testsuites>"
    )
    counts, testcases, suites = summarize_junit_xml(xml)
    assert counts["tests"] == 7862
    assert counts["skipped"] == 1
    assert testcases == 2
    assert suites == 1


def test_junit_execution_errors_detects_testcase_executed_mismatch():
    executed = ["t::test_a", "t::test_b"]
    assert junit_execution_errors("parallel", 2, executed) == []
    mismatch = junit_execution_errors("parallel", 3, executed)
    assert mismatch, "testcase 数（3）!= executed（2）必须作为阶段校验错误"
    assert "junit testcase count 3" in mismatch[0] and "executed results 2" in mismatch[0], mismatch
    # skipped 用例也在 executed 里，也应有 testcase。
    skipped_mismatch = junit_execution_errors("serial", 1, ["t::test_a", "t::test_skipped"])
    assert skipped_mismatch and "executed results 2" in skipped_mismatch[0], skipped_mismatch
    # executed 按去重后的集合计数。
    assert junit_execution_errors("parallel", 1, ["t::test_a", "t::test_a"]) == []
    # JUnit 缺失/损坏（None）由已有 JUnit 错误负责；collect-only 不做执行核对。
    assert junit_execution_errors("parallel", None, executed) == []
    assert junit_execution_errors("parallel", 0, executed, collect_only=True) == []
