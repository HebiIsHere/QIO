"""CI 汇总门禁：校验 plan 要求执行的 job 最终都是 success，未要求的都是 skipped。

输入是 GitHub Actions `toJson(needs)` 的 JSON（环境变量 NEEDS_JSON 或 --needs-file）。
任何不一致都以非 0 退出；不会把「被跳过」伪装成通过。仅用标准库。
"""

from __future__ import annotations

import argparse
import json
import os
import sys

import ci_plan  # 同一份允许清单，避免在门禁里复制分类表

# plan 输出 flag -> ci.yml job 名（与 verify_workflow_contract.py 的契约一致）
PLAN_FLAG_JOBS = (
    ("docs", "docs"),
    ("backend", "backend"),
    ("windows", "backend-windows"),
    ("frontend", "frontend"),
    ("rust", "rust"),
    ("rust_windows", "rust-windows"),
    ("frozen", "frozen-worker"),
    ("install", "install-e2e"),
)

ALL_FLAGS = tuple(flag for flag, _job in PLAN_FLAG_JOBS) + ("full",)
# 定向后端只允许执行已审计的纯逻辑测试/跨语言测试，拒绝把任意字符串带进 CI。
ALLOWED_TARGET_TESTS = (
    frozenset(ci_plan.BACKEND_TEST_TARGETS) | frozenset(ci_plan.FRONTEND_CROSS_LANGUAGE_TESTS)
)


def _truthy(value) -> bool:
    return str(value).strip().lower() == "true"


def evaluate_gate(needs: dict) -> list[str]:
    """返回问题列表；空列表表示通过。"""
    problems: list[str] = []
    if not isinstance(needs, dict):
        return ["needs 不是 JSON 对象"]
    plan = needs.get("plan")
    outputs: dict = {}
    if not isinstance(plan, dict):
        problems.append("needs.plan 缺失（计划 job 没有运行）")
    else:
        if plan.get("result") != "success":
            problems.append(f"plan job 结果应为 success，实际 {plan.get('result')!r}")
        raw_outputs = plan.get("outputs")
        if not isinstance(raw_outputs, dict):
            problems.append("needs.plan.outputs 缺失或不是对象")
        else:
            outputs = raw_outputs
    for flag in ALL_FLAGS:
        if flag not in outputs:
            problems.append(f"plan 输出缺少 flag {flag!r}")
        elif str(outputs.get(flag)).strip().lower() not in {"true", "false"}:
            problems.append(f"plan 输出 {flag} 不是 true/false：{outputs.get(flag)!r}")
    preflight = needs.get("ci-dedup-preflight")
    if not isinstance(preflight, dict) or preflight.get("result") != "success":
        actual = preflight.get("result") if isinstance(preflight, dict) else None
        problems.append(f"ci-dedup-preflight 结果应为 success，实际 {actual!r}")
    if _truthy(outputs.get("full")):
        false_flags = [flag for flag, _job in PLAN_FLAG_JOBS if not _truthy(outputs.get(flag))]
        if false_flags:
            problems.append("plan.full=true 但以下 flag 不是 true：" + ", ".join(false_flags))
    targeted_raw = outputs.get("backend_targeted")
    if "backend_targeted" not in outputs:
        problems.append("plan 输出缺少 flag 'backend_targeted'")
    elif str(targeted_raw).strip().lower() not in {"true", "false"}:
        problems.append(f"plan 输出 backend_targeted 不是 true/false：{targeted_raw!r}")
    targets = str(outputs.get("backend_targets", "")).split()
    if "backend_targets" not in outputs:
        problems.append("plan 输出缺少 'backend_targets'")
    if _truthy(targeted_raw):
        if not _truthy(outputs.get("backend")):
            problems.append("plan.backend_targeted=true 但 backend flag 不是 true")
        if _truthy(outputs.get("full")):
            problems.append("plan.full=true 时不得走定向后端测试（backend_targeted=true）")
        if not targets:
            problems.append("计划要求定向后端测试（backend_targeted=true）但 backend_targets 为空（拒绝空定向）")
        unknown = [target for target in targets if target not in ALLOWED_TARGET_TESTS]
        if unknown:
            problems.append("backend_targets 含未审计/非法测试文件：" + ", ".join(unknown))
    elif targets:
        problems.append("backend_targeted 不为 true 但 backend_targets 非空")
    for flag, job in PLAN_FLAG_JOBS:
        want = _truthy(outputs.get(flag))
        entry = needs.get(job)
        got = entry.get("result") if isinstance(entry, dict) else None
        if want and got != "success":
            problems.append(f"计划要求执行 {job}（{flag}=true），结果应为 success，实际 {got!r}")
        elif not want and got != "skipped":
            problems.append(f"计划未要求 {job}（{flag}=false），应 skipped，实际 {got!r}")
    return problems


def render(needs: dict) -> None:
    plan = needs.get("plan") if isinstance(needs, dict) else None
    outputs = (plan or {}).get("outputs", {}) if isinstance(plan, dict) else {}
    print("== CI gate ==")
    print("plan result:", (plan or {}).get("result") if isinstance(plan, dict) else None)
    print("plan outputs:", json.dumps(outputs, ensure_ascii=False, sort_keys=True))
    for flag, job in PLAN_FLAG_JOBS:
        entry = needs.get(job) if isinstance(needs, dict) else None
        result = entry.get("result") if isinstance(entry, dict) else None
        print(f"  {job:18s} flag={flag:13s} plan={outputs.get(flag)!s:5s} result={result}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="CI gate over toJson(needs)")
    parser.add_argument("--needs-file", default="")
    args = parser.parse_args(argv)
    raw = ""
    if args.needs_file:
        with open(args.needs_file, encoding="utf-8") as handle:
            raw = handle.read()
    else:
        raw = os.environ.get("NEEDS_JSON", "")
    if not raw.strip():
        print("::error title=ci gate::NEEDS_JSON 为空，无法校验计划要求的 job", file=sys.stderr)
        return 1
    try:
        needs = json.loads(raw)
    except json.JSONDecodeError as exc:
        print(f"::error title=ci gate::NEEDS_JSON 不是合法 JSON：{exc}", file=sys.stderr)
        return 1
    if isinstance(needs, dict):
        render(needs)
    problems = evaluate_gate(needs)
    for problem in problems:
        print("::error title=ci gate::" + problem)
    if problems:
        return 1
    print("ci gate: OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
