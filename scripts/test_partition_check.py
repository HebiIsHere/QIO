"""机器校验测试分区：「-m not serial」与「-m serial」的并集 = 全量、交集 = 空。

用法（repo 根或任意目录均可；脚本自己切到 backend 跑 pytest）：

    python scripts/test_partition_check.py [--marker "not requires_docker"] [--backend-dir DIR] [--targeted]

实现复用 scripts/run_backend_suite.py 的 collect_partition（同一套 marker 组合、插件清单、
分区校验）：正常无 marker 时只做 2 次 pytest --collect-only（并行组、串行组各一次）；
有 marker 时多一次 `-m <marker>` 的 universe 收集（共 3 次）。不再单独收全量，也不会为
全量目录跑 3 次收集。完整 QIO 套件的分区/执行覆盖不变量，由 run_backend_suite.py 在每轮
真实完整运行中用 worker 清单机器校验；本脚本保留人工/CI 可重复的只读校验能力。

条件 skip 说明：--collect-only 只收集、不执行，skipif / importorskip 在并行组与串行组
收集中走同一代码路径，因此不影响并集/交集判定；运行时 skip 计数见 JUnit / worker 清单。

串行清单运行期校验复用 run_backend_suite_support.validate_suite_partition：正常运行
要求每条注册项至少命中 1 个已收集用例；--targeted 仅用于显式声明 --extra-pytest-arg
收窄了 collection 的定向运行（未收集到的注册项记为 unverified）。
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

from run_backend_suite import collect_partition  # noqa: E402 - 需要先把 scripts/ 放进 sys.path
from run_backend_suite_support import configure_output, stage_expression  # noqa: E402

REPO_ROOT = _SCRIPTS_DIR.parent
BACKEND_DIR = REPO_ROOT / "backend"


def _print_sample(label: str, nodeids: tuple[str, ...], limit: int = 20) -> None:
    if not nodeids:
        return
    print(f"{label}（前 {min(limit, len(nodeids))} 条）：")
    for nodeid in list(nodeids)[:limit]:
        print(f"  - {nodeid}")


def main(argv: list[str] | None = None) -> int:
    configure_output()
    parser = argparse.ArgumentParser(
        description="校验 serial / not-serial 两组测试分区：并集=全量、交集=空。",
    )
    parser.add_argument("--marker", default="", help="额外 marker 表达式（与两组 AND 叠加）")
    parser.add_argument(
        "--extra-pytest-arg",
        action="append",
        default=[],
        metavar="ARG",
        help="额外 pytest 参数（可重复；一般不用）",
    )
    parser.add_argument(
        "--backend-dir",
        default=None,
        help="pytest 的工作目录（默认仓库 backend；自测用）",
    )
    parser.add_argument(
        "--targeted",
        action="store_true",
        help="声明 --extra-pytest-arg 收窄了 collection（定向运行）：未收集到的串行"
        "清单条目记为 unverified 而不是缺失",
    )
    args = parser.parse_args(argv)
    backend_dir = Path(args.backend_dir) if args.backend_dir else BACKEND_DIR
    if not backend_dir.is_absolute():
        backend_dir = (Path.cwd() / backend_dir).resolve()
    marker = args.marker.strip()
    print(f"[partition] cwd={backend_dir}")
    print(f"[partition] 全量 marker: {marker if marker else '(无)'}")
    print(f"[partition] 并行组 marker: {stage_expression('parallel', marker)}")
    print(f"[partition] 串行组 marker: {stage_expression('serial', marker)}")
    result = collect_partition(
        backend_dir, marker, args.extra_pytest_arg, targeted=args.targeted
    )
    validation = result.validation
    union = validation.union_count
    print("[partition] 计数：")
    print(f"  全量 selected = {validation.universe_count}")
    print(f"  并行组       = {validation.parallel_count}")
    print(f"  串行组       = {validation.serial_count}")
    print(f"  并集         = {union}")
    print(f"  交集         = {validation.intersection_count}")
    print(f"  漏收（全量 - 并集） = {len(validation.missing)}")
    print(f"  多收（并集 - 全量） = {len(validation.unexpected)}")
    print(f"  重复 nodeid = {len(validation.duplicate_nodeids)}")
    registry = validation.registry
    if registry is not None:
        print(
            f"  串行清单条目 = {registry.entry_count} / 命中 = {len(registry.matched_entries)} "
            f"/ 过滤排除 = {len(registry.excluded_entries)} "
            f"/ 定向未验证 = {len(registry.unverified_entries)} "
            f"/ 缺失 = {len(registry.missing_entries)} "
            f"/ 错放并行 = {len(registry.wrong_parallel)} "
            f"/ 未进串行 = {len(registry.not_serial)}"
        )
        _print_sample("串行清单缺失条目", registry.missing_entries)
        _print_sample("串行清单错放并行用例", registry.wrong_parallel)
        _print_sample("串行清单未进串行组用例", registry.not_serial)
    _print_sample("漏收用例", validation.missing)
    _print_sample("交集用例", validation.overlap)
    _print_sample("多收用例", validation.unexpected)
    _print_sample("重复用例", validation.duplicate_nodeids)
    for error in result.errors[:10]:
        print(f"[partition] ERROR {error[:1000]}")
    print(f"[partition] evidence={result.evidence_dir}")
    print("[partition] 条件 skip：--collect-only 不执行用例，skipif / importorskip 在各阶段收集中")
    print("            走同一代码路径，因此不影响并集/交集；运行时 skip 计数见 JUnit / worker 清单。")
    ok = result.ok
    print("[partition] RESULT " + ("OK" if ok else "FAILED"))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
