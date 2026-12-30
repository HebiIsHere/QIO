from __future__ import annotations

import argparse
import copy
import json
import re
import sys
from pathlib import Path

try:
    import yaml
except ModuleNotFoundError as exc:
    print(f"::error title=workflow contract::PyYAML missing: {exc}")
    raise SystemExit(2)

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW_DIR = ROOT / ".github" / "workflows"
CI_FILE = WORKFLOW_DIR / "ci.yml"
TARGETED_FILE = WORKFLOW_DIR / "targeted-verify.yml"

# 与 targeted-verify.yml 共用同一份 SHA 判定实现：ci.yml 的 workflow_dispatch 身份校验调用
# 的就是 verify_sha.py。这里直接 import 它的纯判定函数，「不一致会红」由同一份代码证明，
# 而不是靠 workflow 文本里出现了某个字符串。
sys.path.insert(0, str(Path(__file__).resolve().parent))
import ci_plan  # noqa: E402
from verify_sha import check_sha as verify_sha_check  # noqa: E402

DOLLAR = "$"

CI_REQUIRED_JOBS = (
    "docs",
    "backend",
    "backend-windows",
    "frontend",
    "rust",
    "rust-windows",
    "frozen-worker",
    "install-e2e",
)

TARGETED_REQUIRED_CHOICES = (
    "docs",
    "backend-py311",
    "backend-py312",
    "windows",
    "frontend",
    "rust",
    "rust-windows",
    "frozen-worker",
)

TARGETED_REQUIRED_BUILD_COMMANDS = (
    "npx vue-tsc --noEmit",
    "npm run build",
    "cargo check",
    "cargo test",
    "uv sync --frozen --extra dev",
)

# 定向筛选必须同时满足「输入参数存在」与「真的交给测试命令」。这两组标记分开写，
# 免得只断言了输入名就以为筛选生效了。
FILTER_MARKERS = (
    ("pytest_node_ids", "PYTEST_NODE_IDS", "PYTEST_K", "-k"),
    ("vitest_files", "VITEST_FILES", "VITEST_NAME", "-t"),
)
FILTER_INPUT_NAMES = ("pytest_node_ids", "vitest_files", "vitest_name")
FILTER_MARKER_NEEDLES = FILTER_INPUT_NAMES + (
    "PYTEST_NODE_IDS",
    "PYTEST_K",
    "-k",
    "VITEST_FILES",
    "VITEST_NAME",
    "--testNamePattern",
)

# selftest 合成用例的文本：既给 check_targeted 用，也给筛选标记的「同源」元断言用。
# 它必须包含真实 workflow 里的筛选标记，否则合成用例只是自说自话。
_SELFTEST_TARGETED_TEXT = "\n".join(
    [
        "--requested --actual --actual-from --expected-ref --durations node_id vitest ref ::",
        "pytest_node_ids vitest_files vitest_name",
        "PYTEST_NODE_IDS PYTEST_K -k VITEST_FILES VITEST_NAME --testNamePattern",
        "SKIPPED no runnable checks",
        "npx vue-tsc --noEmit",
        "npm run build",
        "cargo check",
        "cargo test",
        "uv sync --frozen --extra dev",
        "actions/checkout@v5",
    ]
)

# selftest 用的合成 composite action 文本（与真实 action.yml 同一组断言）。
_SELFTEST_ACTION_TEXT = "\n".join(
    [
        "ref: " + DOLLAR + "{{ inputs.ref }}",
        "python scripts/targeted-verify/verify_sha.py --requested x --actual x --actual-from arg --expected-ref y",
        'actual="' + DOLLAR + '(git rev-parse HEAD)"',
    ]
)

TARGETED_REQUIRED_INPUTS = (
    "ref",
    "sha",
    "targets",
    "pytest_node_ids",
    "pytest_k",
    "vitest_files",
    "vitest_name",
    "verify_sha_self_test",
)

# ── 分级验证 / 并发去重 / 证据契约（Agent E 改造）──────────────────────────────
# ci.yml: plan job 根据事件/引用/变更文件计算 flags；PR/main/tag/release/dispatch/full
# 回退强制全矩阵；只有普通非 main/release 分支的单提交 push 才可能降级：
#   白名单纯文档 → docs；仅 frontend/src → frontend + backend（后端跨语言测试读取前端源码）；
#   仅 frontend/src-tauri/src/**/*.rs → rust + rust-windows + frontend（前端测试读取 Rust 源码）。
# 并发：PR 按 PR 号、普通分支按分支、dispatch 按 expected_sha 分组；main/release*（大小写不敏感）
# /tag/dispatch 永不取消（release 系与 main/tag 按 ref+SHA 分组，不互相取消排队运行）。
# PR 与同 SHA 的 push 不再共享键（验证的是不同提交/语义）。
CI_PUSH_PATTERNS = (
    "**",
    "!fix/pm-*",
    "!verify/pm-*",
)
CI_PUSH_TAG_PATTERNS = ("**",)
CI_PUSH_MUST_MATCH = (
    "main",
    "fix/other-defect",
    "feat/conversation-page-v2",
    "releases/2026-10",
    "fix/post-merge-integration-cleanup-20261025",
)
CI_PUSH_MUST_NOT_MATCH = (
    "fix/pm-a-approval-results",
    "fix/pm-b-interactive-mode",
    "fix/pm-c-legacy-cleanup",
    "fix/pm-d-desktop-ci-docs",
    "verify/pm-e-acceptance",
)
CI_DISPATCH_INPUTS = ("ref", "expected_sha")
# P1（fu3）：dispatch 的完整矩阵里，每个测试 job 的 checkout 都必须检出被 preflight 校验的
# 提交。只校验 preflight 自己的 checkout 不够 —— 其余 job 的默认 actions/checkout 在
# workflow_dispatch 下检出的是 github.sha（派发 ref 尖端），可能不等于 expected_sha，于是
# 「校验的是 A、测试的是 B」。push/PR 时该输入为空，回退 github.sha（与默认 checkout 同一提交）。
CI_DISPATCH_CHECKOUT_REF_EXPR = "inputs.expected_sha || github.sha"

CI_PLAN_JOB = "plan"
CI_GATE_JOB = "ci-gate"
CI_PLAN_SCRIPT = "scripts/targeted-verify/ci_plan.py"
CI_PLAN_TEST_SCRIPT = "scripts/targeted-verify/test_ci_plan.py"
CI_GATE_SCRIPT = "scripts/targeted-verify/ci_gate.py"
# plan 输出 flag -> 对应 job（flag=false 时该 job 必须 skipped；true 时必须 success）。
CI_PLAN_FLAG_JOBS = (
    ("docs", "docs"),
    ("backend", "backend"),
    ("windows", "backend-windows"),
    ("frontend", "frontend"),
    ("rust", "rust"),
    ("rust_windows", "rust-windows"),
    ("frozen", "frozen-worker"),
    ("install", "install-e2e"),
)
CI_PLAN_FLAGS = tuple(flag for flag, _job in CI_PLAN_FLAG_JOBS) + ("full",)
# plan 额外输出：定向后端模式与允许的测试文件列表（非 job flag，由 ci_gate 校验）。
CI_PLAN_EXTRA_FLAGS = ("backend_targeted", "backend_targets")
# 与 CI_REQUIRED_JOBS 一致：这些 job 都必须显式检出受测提交（含 plan / ci-gate）。
CI_TEST_CHECKOUT_JOBS = CI_REQUIRED_JOBS + (CI_PLAN_JOB, CI_GATE_JOB)

# 前端脚本契约：本地/Tauri build 仍包含完整 typecheck；CI 通过 typecheck + build:ci 去重，
# 避免同一 job 里 vue-tsc 跑两遍（Tests 仍跑全部 vitest）。
CI_FRONTEND_SCRIPTS = (
    ("dev", "vite"),
    ("test", "vitest run"),
    ("typecheck", "vue-tsc --noEmit"),
    ("build", "vue-tsc --noEmit && vite build"),
    ("build:ci", "vite build"),
    ("preview", "vite preview"),
    ("tauri", "tauri"),
)

# 并发表达式（与 ci.yml 同一条）：PR 按 PR 号；dispatch 按 expected_sha；
# 普通非 main/release 分支 push 按分支名（新提交取消旧提交）；main/release/tag 按 ref+SHA
# （不同提交各有独立组键，不互相取消排队中的运行，且取消策略为 false）。
CI_CONCURRENCY_GROUP = (
    "ci-${{ github.workflow }}-${{ github.event_name == 'pull_request' && "
    "format('pr-{0}', github.event.pull_request.number) || github.event_name == 'workflow_dispatch' && "
    "format('dispatch-{0}', inputs.expected_sha) || github.event_name == 'push' && "
    "github.ref_type == 'branch' && github.ref_name != 'main' && "
    "!startsWith(github.ref_name, 'release') && !startsWith(github.ref_name, 'Release') && "
    "!startsWith(github.ref_name, 'RELEASE') && !contains(github.ref_name, 'release') && "
    "format('branch-{0}', github.ref_name) || "
    "format('ref-{0}-{1}-{2}', github.ref_type, github.ref_name, github.sha) }}"
)
CI_CANCEL_IN_PROGRESS = (
    "${{ github.event_name == 'pull_request' || (github.event_name == 'push' && "
    "github.ref_type == 'branch' && github.ref_name != 'main' && "
    "!startsWith(github.ref_name, 'release') && !startsWith(github.ref_name, 'Release') && "
    "!startsWith(github.ref_name, 'RELEASE') && !contains(github.ref_name, 'release')) }}"
)

# ── 2026-11-10 本轮测试提速契约（F：CI 内不得重复执行同一既定测试集）──────────────
# 全量后端测试的唯一入口由 scripts/run_backend_suite.py 提供（契约 §5/§7）：
#   并行组（-m "not serial"）→ JUnit <dir>/pytest-parallel.xml
#   串行组（-m serial）       → JUnit <dir>/pytest-serial.xml
# CI 的 backend（Linux，py3.11/3.12）与 backend-windows 两个 job 必须**各只调用它一次**。
# 历史写法「先单独 pytest tests/test_sandbox_worker.py tests/test_tool_worker.py，
# 再 pytest -q 全量」会让同一批用例在同一个 job 里执行两次，而且两步都写同一个
# pytest-results.xml（第二阶段直接覆盖第一阶段的证据）。这两件事都不允许回来，
# 所以下面既是「去重」断言，也是「分阶段证据」断言。
CI_BACKEND_SUITE_SCRIPT = "scripts/run_backend_suite.py"
CI_BACKEND_SUITE_JOBS = ("backend", "backend-windows")
CI_BACKEND_WORKERS_FLAG = "--workers"
# 契约 §7 钉死 Linux / Windows 都用 4 个受控 worker（不用 xdist auto）。
CI_BACKEND_WORKERS_VALUE = "4"
CI_BACKEND_JUNIT_DIR_FLAG = "--junit-dir"
# 分阶段 JUnit 文件名：失败注解与 artifact 上传都依赖它们，任何阶段都不该被覆盖丢失。
CI_BACKEND_STAGE_JUNIT_FILES = ("pytest-parallel.xml", "pytest-serial.xml")
# 这两个文件已被全量 pytest 包含（testpaths=tests，且没有排除项），单独再跑一遍就是重复覆盖。
CI_BACKEND_DUPLICATE_SELECTORS = ("tests/test_sandbox_worker.py", "tests/test_tool_worker.py")
# Windows runner 没有 docker 守护进程：入口必须把 requires_docker 用例排除，且分组后再排除。
CI_BACKEND_WINDOWS_MARKER = "not requires_docker"
# frozen worker 源码冒烟是非 pytest 步骤：去重只删重复的 pytest 执行，不许顺手删冒烟。
CI_BACKEND_SMOKE_SCRIPT = "frozen_worker_smoke.py"
# 去重不得顺带缩减矩阵/平台覆盖（两个 Python 版本、Linux + Windows 都保留）。
CI_MATRIX_BACKEND_PYTHONS = ("3.11", "3.12")
CI_RUNNER_BACKEND = "ubuntu-24.04"
CI_RUNNER_BACKEND_WINDOWS = "windows-latest"

# 触发场景表：用 ci.yml 的真实规则计算「什么事件会不会触发、并发键/取消/计划 full」。
# 每条都带期望值 —— 与 YAML 实际规则不一致就 fail，这张表是断言不是说明文档。
# 字段：id / event / ref / ref_type / ref_name / sha（事件提交）/ head（PR 头提交）/
#       pr（PR 号）/ expected_sha（dispatch 输入）/ expect（是否触发 run）/
#       expect_cancel（并发是否取消旧运行）/ expect_full（分类器是否必须 full）/ note
CI_SCENARIOS = (
    {"id": "main-a", "event": "push", "ref": "refs/heads/main", "ref_type": "branch",
     "ref_name": "main", "sha": "a" * 40, "head": None, "expected_sha": None,
     "expect": True, "expect_cancel": False, "expect_full": True, "note": "main 门禁：必须 full"},
    {"id": "main-b", "event": "push", "ref": "refs/heads/main", "ref_type": "branch",
     "ref_name": "main", "sha": "b" * 40, "head": None, "expected_sha": None,
     "expect": True, "expect_cancel": False, "expect_full": True,
     "note": "main 不同提交组键不同（不取消排队中的其它 main 运行）"},
    {"id": "branch-a", "event": "push", "ref": "refs/heads/fix/other-defect", "ref_type": "branch",
     "ref_name": "fix/other-defect", "sha": "a" * 40, "head": None, "expected_sha": None,
     "expect": True, "expect_cancel": True, "expect_full": False,
     "note": "普通分支：允许降级、按分支取消旧提交；纯 frontend/src 需 frontend+backend，纯 Rust 需 rust+rust_windows+frontend"},
    {"id": "branch-b", "event": "push", "ref": "refs/heads/fix/other-defect", "ref_type": "branch",
     "ref_name": "fix/other-defect", "sha": "b" * 40, "head": None, "expected_sha": None,
     "expect": True, "expect_cancel": True, "expect_full": False, "note": "同分支新提交与旧提交同组（新取消旧）"},
    {"id": "branch-other", "event": "push", "ref": "refs/heads/feat/conversation-page-v2",
     "ref_type": "branch", "ref_name": "feat/conversation-page-v2", "sha": "b" * 40, "head": None,
     "expected_sha": None, "expect": True, "expect_cancel": True, "expect_full": False,
     "note": "普通分支门禁：不受本轮排除影响"},
    {"id": "pm-excluded", "event": "push", "ref": "refs/heads/fix/pm-a-approval-results",
     "ref_type": "branch", "ref_name": "fix/pm-a-approval-results", "sha": "1" * 40, "head": None,
     "expected_sha": None, "expect": False, "expect_cancel": True, "expect_full": False,
     "note": "本轮工作分支：不自动跑，改用 targeted-verify"},
    {"id": "verify-excluded", "event": "push", "ref": "refs/heads/verify/pm-e-acceptance",
     "ref_type": "branch", "ref_name": "verify/pm-e-acceptance", "sha": "2" * 40, "head": None,
     "expected_sha": None, "expect": False, "expect_cancel": True, "expect_full": False,
     "note": "本轮验收分支：不自动跑"},
    {"id": "integration", "event": "push", "ref": "refs/heads/fix/post-merge-integration-cleanup-20261025",
     "ref_type": "branch", "ref_name": "fix/post-merge-integration-cleanup-20261025", "sha": "3" * 40,
     "head": None, "expected_sha": None, "expect": True, "expect_cancel": True, "expect_full": False,
     "note": "本轮集成分支 push：本轮唯一一次完整矩阵"},
    {"id": "tag", "event": "push", "ref": "refs/tags/integ-candidate", "ref_type": "tag",
     "ref_name": "integ-candidate", "sha": "4" * 40, "head": None, "expected_sha": None,
     "expect": True, "expect_cancel": False, "expect_full": True, "note": "tag push：必须 full、不得被取消"},
    {"id": "release-slash", "event": "push", "ref": "refs/heads/release/0.4", "ref_type": "branch",
     "ref_name": "release/0.4", "sha": "6" * 40, "head": None, "expected_sha": None,
     "expect": True, "expect_cancel": False, "expect_full": True, "note": "release/* 分支：必须 full、不得被取消"},
    {"id": "release-dash", "event": "push", "ref": "refs/heads/release-0.4", "ref_type": "branch",
     "ref_name": "release-0.4", "sha": "7" * 40, "head": None, "expected_sha": None,
     "expect": True, "expect_cancel": False, "expect_full": True, "note": "release-* 分支：必须 full、不得被取消"},
    {"id": "releases", "event": "push", "ref": "refs/heads/releases/2026-10", "ref_type": "branch",
     "ref_name": "releases/2026-10", "sha": "8" * 40, "head": None, "expected_sha": None,
     "expect": True, "expect_cancel": False, "expect_full": True, "note": "releases/* 分支：必须 full、不得被取消"},
    {"id": "release-slash-b", "event": "push", "ref": "refs/heads/release/0.4", "ref_type": "branch",
     "ref_name": "release/0.4", "sha": "9" * 40, "head": None, "expected_sha": None,
     "expect": True, "expect_cancel": False, "expect_full": True,
     "note": "release 分支不同提交组键不同（不互相取消排队中的运行）"},
    {"id": "releases-dash", "event": "push", "ref": "refs/heads/releases-2026-10", "ref_type": "branch",
     "ref_name": "releases-2026-10", "sha": "5" * 40, "head": None, "expected_sha": None,
     "expect": True, "expect_cancel": False, "expect_full": True,
     "note": "releases-* 分支：分类 full、不得被取消"},
    {"id": "releases-dash-b", "event": "push", "ref": "refs/heads/releases-2026-10", "ref_type": "branch",
     "ref_name": "releases-2026-10", "sha": "c" * 40, "head": None, "expected_sha": None,
     "expect": True, "expect_cancel": False, "expect_full": True,
     "note": "releases-* 分支不同提交组键不同（不互相取消排队中的运行）"},
    {"id": "release-title", "event": "push", "ref": "refs/heads/Release/1.0", "ref_type": "branch",
     "ref_name": "Release/1.0", "sha": "d" * 40, "head": None, "expected_sha": None,
     "expect": True, "expect_cancel": False, "expect_full": True,
     "note": "Release/*（大写开头）：分类 full、不得被取消"},
    {"id": "release-upper", "event": "push", "ref": "refs/heads/RELEASE/2.0", "ref_type": "branch",
     "ref_name": "RELEASE/2.0", "sha": "e" * 40, "head": None, "expected_sha": None,
     "expect": True, "expect_cancel": False, "expect_full": True,
     "note": "RELEASE/*（全大写）：分类 full、不得被取消"},
    {"id": "release-substring", "event": "push", "ref": "refs/heads/fix/release-notes", "ref_type": "branch",
     "ref_name": "fix/release-notes", "sha": "7" * 40, "head": None, "expected_sha": None,
     "expect": True, "expect_cancel": False, "expect_full": False,
     "note": "含 release 子串的普通分支：并发表达式保守保护（不取消、按 ref+SHA），分类器按前缀仍允许降级"},
    {"id": "release-substring-b", "event": "push", "ref": "refs/heads/fix/release-notes", "ref_type": "branch",
     "ref_name": "fix/release-notes", "sha": "8" * 40, "head": None, "expected_sha": None,
     "expect": True, "expect_cancel": False, "expect_full": False,
     "note": "含 release 子串分支的不同提交也按 ref+SHA 分组（保守保护，不互相取消排队）"},
    {"id": "pr42", "event": "pull_request", "ref": "refs/pull/42/merge", "ref_type": "",
     "ref_name": "42/merge", "sha": "c" * 40, "head": "a" * 40, "pr": 42, "expected_sha": None,
     "expect": True, "expect_cancel": True, "expect_full": True, "note": "PR 门禁：按 PR 号分组并取消旧运行"},
    {"id": "pr42-next", "event": "pull_request", "ref": "refs/pull/42/merge", "ref_type": "",
     "ref_name": "42/merge", "sha": "d" * 40, "head": "b" * 40, "pr": 42, "expected_sha": None,
     "expect": True, "expect_cancel": True, "expect_full": True, "note": "同 PR 新提交：同组（新取消旧）"},
    {"id": "pr43", "event": "pull_request", "ref": "refs/pull/43/merge", "ref_type": "",
     "ref_name": "43/merge", "sha": "e" * 40, "head": "b" * 40, "pr": 43, "expected_sha": None,
     "expect": True, "expect_cancel": True, "expect_full": True, "note": "不同 PR：不同组"},
    {"id": "pr44-work-branch", "event": "pull_request", "ref": "refs/pull/44/merge", "ref_type": "",
     "ref_name": "44/merge", "sha": "f" * 40, "head": "1" * 40, "pr": 44, "expected_sha": None,
     "expect": True, "expect_cancel": True, "expect_full": True,
     "note": "本轮工作分支开 PR 仍跑完整矩阵（PR 门禁不被 push 排除影响）"},
    {"id": "dispatch-a", "event": "workflow_dispatch",
     "ref": "refs/heads/fix/post-merge-integration-cleanup-20261025", "ref_type": "branch",
     "ref_name": "fix/post-merge-integration-cleanup-20261025", "sha": "a" * 40, "head": None,
     "expected_sha": "a" * 40, "expect": True, "expect_cancel": False, "expect_full": True,
     "expect_sha_ok": True,
     "note": "dispatch：按 expected_sha 分组、锁 SHA、不得被取消"},
    {"id": "dispatch-b", "event": "workflow_dispatch", "ref": "refs/tags/integ-candidate",
     "ref_type": "tag", "ref_name": "integ-candidate", "sha": "b" * 40, "head": None,
     "expected_sha": "a" * 40, "expect": True, "expect_cancel": False, "expect_full": True,
     "expect_sha_ok": False,
     "note": "dispatch：expected_sha 与 ref 尖端不一致 → preflight 失败、run 红（同上，本轮不依赖）"},
)

class WorkflowLoader(yaml.SafeLoader):
    pass


def _ignore_unknown(loader, _suffix, node):
    if isinstance(node, yaml.ScalarNode):
        return loader.construct_scalar(node)
    if isinstance(node, yaml.SequenceNode):
        return loader.construct_sequence(node)
    return loader.construct_mapping(node)


WorkflowLoader.add_multi_constructor("!", _ignore_unknown)


class Report:
    def __init__(self, title, verbose=False):
        self.title = title
        self.verbose = verbose
        self.rows = []

    def check(self, name, ok, detail=""):
        self.rows.append((name, bool(ok), detail))
        if self.verbose and not ok:
            print("    [FAIL] " + name + ("  -- " + detail if detail else ""))
        return bool(ok)

    def check_in(self, name, needle, haystack):
        ok = needle in haystack
        return self.check(name, ok, "" if ok else "missing " + repr(needle))

    def failed(self):
        return [row for row in self.rows if not row[1]]

    def render(self):
        width = max((len(row[0]) for row in self.rows), default=10)
        print("== " + self.title + " ==")
        for name, ok, detail in self.rows:
            mark = "PASS" if ok else "FAIL"
            line = "  [" + mark + "] " + name.ljust(width)
            if detail:
                line += "  -- " + detail
            print(line)
        bad = self.failed()
        if bad:
            print("::" + self.title + "::ERROR " + str(len(bad)) + " assertions failed: " + "; ".join(r[0] for r in bad))
            return 1
        print("  -> " + str(len(self.rows)) + " assertions passed")
        return 0


def load_workflow(path):
    data = yaml.load(path.read_text(encoding="utf-8"), Loader=WorkflowLoader)
    if not isinstance(data, dict):
        raise SystemExit("::error title=workflow parse::not a mapping: " + str(path))
    return data


def workflow_text(workflow):
    return yaml.safe_dump(workflow, allow_unicode=True, sort_keys=False)


def github_branch_matches(pattern, branch):
    """按 GitHub 分支过滤语义匹配（本项目只用 * 与 **；? 由契约断言拒绝，避免假匹配）。"""
    import re as _re

    out = []
    index = 0
    while index < len(pattern):
        if pattern.startswith("**", index):
            out.append(".*")
            index += 2
        elif pattern[index] == "*":
            out.append("[^/]*")
            index += 1
        else:
            out.append(_re.escape(pattern[index]))
            index += 1
    return _re.fullmatch("".join(out), branch) is not None


def push_branch_triggered(patterns, branch):
    """GitHub push.branches 求值：按顺序匹配，后面的负向模式覆盖前面的正向匹配。"""
    matched = False
    for raw in patterns or ():
        pattern = str(raw)
        negative = pattern.startswith("!")
        body = pattern[1:] if negative else pattern
        if github_branch_matches(body, branch):
            matched = not negative
    return matched


# ── GitHub Actions 表达式求值（只覆盖本仓库 concurrency 表达式实际用到的子集）─────
def _gha_context(*, event_name, ref_name="", ref_type="branch", sha="", head_sha=None,
                 pr_number=None, expected_sha="", workflow="CI"):
    return {
        "github.workflow": workflow,
        "github.event_name": event_name,
        "github.ref_name": ref_name,
        "github.ref_type": ref_type,
        "github.sha": sha,
        "github.event.pull_request.head.sha": head_sha,
        "github.event.pull_request.number": pr_number,
        "inputs.expected_sha": expected_sha,
    }


_GHA_IDENT = re.compile(r"\b(?:github|inputs)\.[A-Za-z0-9_.]+")


def _eval_gha(expr, ctx):
    body = str(expr).strip()
    if body.startswith(DOLLAR + "{{") and body.endswith("}}"):
        body = body[3:-2].strip()
    body = body.replace("&&", " and ").replace("||", " or ")
    body = re.sub(r"!(?!=)", " not ", body)
    body = re.sub(r"\bstartsWith\s*\(", "_startsWith(", body)
    body = re.sub(r"\bcontains\s*\(", "_contains(", body)
    body = re.sub(r"\bformat\s*\(", "_format(", body)
    body = _GHA_IDENT.sub(lambda m: repr(ctx.get(m.group(0))), body)
    env = {
        "__builtins__": {},
        "_format": lambda fmt, *items: str(fmt).format(*items),
        # GitHub 字符串函数/比较不区分大小写（与 ci.yml 的 release 保护一致）。
        "_startsWith": lambda value, prefix: str(value).lower().startswith(str(prefix).lower()),
        "_contains": lambda value, item: str(item).lower() in str(value).lower(),
    }
    return eval(body, env, {})  # noqa: S307 - 只求值本仓库 workflow 里的固定表达式


def evaluate_concurrency_group(group, **ctx):
    """把 concurrency.group 里的 ${{ ... }} 表达式展开成实际组键。"""
    text = str(group)
    env = _gha_context(**ctx)
    def repl(match):
        return str(_eval_gha(match.group(1), env))
    return re.sub(r"\$\{\{(.*?)\}\}", repl, text)


def evaluate_cancel_in_progress(expr, **ctx):
    """把 concurrency.cancel-in-progress（布尔或表达式）求值为 bool。"""
    if isinstance(expr, bool):
        return expr
    value = _eval_gha(expr, _gha_context(**ctx))
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() == "true"


def _scenario_context(spec):
    return dict(
        event_name=spec["event"],
        ref_name=spec.get("ref_name", ""),
        ref_type=spec.get("ref_type", ""),
        sha=spec.get("sha", ""),
        head_sha=spec.get("head"),
        pr_number=spec.get("pr"),
        expected_sha=spec.get("expected_sha") or "",
        workflow="CI",
    )


def build_scenario_rows(workflow):
    """用 workflow 实际规则计算触发/并发场景表（含每条是否与期望一致）。"""
    on = parse_on(workflow)
    push = on.get("push")
    branches = push.get("branches") if isinstance(push, dict) else None
    tags = push.get("tags") if isinstance(push, dict) else None
    concurrency = workflow.get("concurrency") or {}
    group = str(concurrency.get("group", ""))
    cancel_expr = concurrency.get("cancel-in-progress")
    rows = []
    for spec in CI_SCENARIOS:
        event = spec["event"]
        ref = spec["ref"]
        ref_type = spec.get("ref_type", "")
        ref_name = spec.get("ref_name", "")
        sha = spec["sha"]
        head = spec.get("head")
        runs = False
        sha_ok = None
        tested = sha
        if event == "push":
            if ref_type == "tag":
                runs = bool(tags) and push_branch_triggered(tags, ref_name)
            else:
                runs = bool(branches) and push_branch_triggered(branches, ref_name)
        elif event == "pull_request":
            runs = "pull_request" in on
            tested = head or sha
        elif event == "workflow_dispatch":
            runs = "workflow_dispatch" in on
            expected = spec.get("expected_sha")
            # dispatch 的 run 一定被创建；身份校验在 preflight 里比较 ref 尖端（= github.sha）
            # 与 expected_sha，不一致整个 run 红。
            sha_ok = None if expected is None else (expected == sha)
        ctx = _scenario_context(spec)
        key = evaluate_concurrency_group(group, **ctx)
        cancelled = evaluate_cancel_in_progress(cancel_expr, **ctx)
        runs_ok = runs is spec["expect"]
        sha_expect = spec.get("expect_sha_ok")
        sha_ok_ok = True if sha_expect is None else (sha_ok is sha_expect)
        cancel_ok = cancelled is spec["expect_cancel"]
        rows.append(
            {
                "id": spec["id"],
                "event": event,
                "ref": ref,
                "tested": tested,
                "runs": runs,
                "expect": spec["expect"],
                "runs_ok": runs_ok,
                "sha_ok": sha_ok,
                "sha_ok_ok": sha_ok_ok,
                "cancel": cancelled,
                "cancel_ok": cancel_ok,
                "key": key,
                "note": spec["note"],
                "ok": runs_ok and sha_ok_ok and cancel_ok,
            }
        )
    return rows


def check_scenarios(workflow, rep):
    """场景表断言：事件语义、dispatch 身份校验、并发键与取消策略。"""
    rows = build_scenario_rows(workflow)
    by = {row["id"]: row for row in rows}
    rep.check("场景表：所有场景的触发结论与期望一致", all(row["runs_ok"] for row in rows),
              "; ".join(row["id"] for row in rows if not row["runs_ok"]))
    rep.check("场景表：dispatch 身份校验结论与期望一致（不一致/缩写会红）",
              all(row["sha_ok_ok"] for row in rows),
              "; ".join(row["id"] for row in rows if not row["sha_ok_ok"]))
    rep.check("场景表：取消策略与期望一致（PR/普通分支取消；main/release/tag/dispatch 不取消）",
              all(row["cancel_ok"] for row in rows),
              "; ".join(row["id"] for row in rows if not row["cancel_ok"]))
    rep.check("场景表：同分支不同提交同组（新提交取消旧提交）",
              by["branch-a"]["key"] == by["branch-b"]["key"],
              by["branch-a"]["key"] + " vs " + by["branch-b"]["key"])
    rep.check("场景表：不同分支不同组",
              by["branch-a"]["key"] != by["branch-other"]["key"],
              by["branch-a"]["key"] + " vs " + by["branch-other"]["key"])
    rep.check("场景表：普通分支 push 与 main push 不同组（main 不被普通分支取消）",
              by["branch-a"]["key"] != by["main-a"]["key"],
              by["branch-a"]["key"] + " vs " + by["main-a"]["key"])
    rep.check("场景表：main 不同提交组键不同（不互相取消排队中的运行）",
              by["main-a"]["key"] != by["main-b"]["key"],
              by["main-a"]["key"] + " vs " + by["main-b"]["key"])
    rep.check("场景表：同 PR 不同提交同组（新提交取消旧提交）",
              by["pr42"]["key"] == by["pr42-next"]["key"],
              by["pr42"]["key"] + " vs " + by["pr42-next"]["key"])
    rep.check("场景表：不同 PR 不同组",
              by["pr42"]["key"] != by["pr43"]["key"],
              by["pr42"]["key"] + " vs " + by["pr43"]["key"])
    rep.check("场景表：同 SHA 的 PR 与分支 push 不共享组键（PR 验证 merge ref，push 验证分支提交）",
              by["pr42"]["key"] != by["branch-a"]["key"],
              by["pr42"]["key"] + " vs " + by["branch-a"]["key"])
    group = str((workflow.get("concurrency") or {}).get("group", ""))
    dispatch_ctx = _scenario_context({"event": "workflow_dispatch", "ref_type": "branch",
                                      "ref_name": "fix/other-defect",
                                      "sha": "a" * 40, "head": None, "pr": None,
                                      "expected_sha": "9" * 40})
    other_dispatch_key = evaluate_concurrency_group(group, **dispatch_ctx)
    rep.check("场景表：dispatch 按键中 expected_sha 分组（同 expected_sha 同组、不同 expected_sha 不同组）",
              by["dispatch-a"]["key"] == by["dispatch-b"]["key"]
              and by["dispatch-a"]["key"] != other_dispatch_key,
              by["dispatch-a"]["key"] + " / " + by["dispatch-b"]["key"] + " / " + other_dispatch_key)
    rep.check("场景表：分支/PR 组键不包含 40 位提交 SHA（修复推送照常同组）",
              all(sha not in by[key_id]["key"]
                  for key_id in ("branch-a", "branch-b", "pr42", "pr42-next")
                  for sha in ("a" * 40, "b" * 40, "c" * 40, "d" * 40)),
              "branch/pr key should be identity-based, not SHA-based")
    rep.check("场景表：tag / release 场景不被普通分支 push 取消（含大小写变体）",
              all(not by[key_id]["cancel"] for key_id in (
                  "tag", "release-slash", "release-dash", "releases", "releases-dash",
                  "release-title", "release-upper",
              ))
              and by["branch-a"]["cancel"],
              "tag/release cancel policy")
    rep.check("场景表：release 分支不同提交组键不同（不互相取消排队中的运行）",
              by["release-slash"]["key"] != by["release-slash-b"]["key"],
              by["release-slash"]["key"] + " vs " + by["release-slash-b"]["key"])
    rep.check("场景表：releases-* 分支不同提交组键不同（不互相取消排队中的运行）",
              by["releases-dash"]["key"] != by["releases-dash-b"]["key"],
              by["releases-dash"]["key"] + " vs " + by["releases-dash-b"]["key"])
    rep.check("场景表：含 release 子串的普通分支不同提交组键不同（保守保护）",
              by["release-substring"]["key"] != by["release-substring-b"]["key"],
              by["release-substring"]["key"] + " vs " + by["release-substring-b"]["key"])
    rep.check("场景表：Release/RELEASE/releases- 分支不被普通分支规则取消",
              all(not by[key_id]["cancel"] for key_id in (
                  "release-title", "release-upper", "releases-dash",
              )),
              "case-insensitive release protection")


def print_scenarios(workflow):
    """把场景表的计算过程与结论打印出来（CI 日志里可审计）。"""
    rows = build_scenario_rows(workflow)
    print("== 触发/并发场景表（由 ci.yml 实际规则计算；FAIL 表示规则与契约不符） ==")
    print("  tier: 白名单纯文档→docs；仅 frontend/src→frontend+backend（后端跨语言测试读取前端源码）；"
          "仅 src-tauri/src/*.rs→rust+rust-windows+frontend（前端测试读取 Rust 源码）；其余 full")
    print("  " + " | ".join(("id", "事件", "ref", "触发", "取消", "dispatch校验", "并发键", "说明")))
    for row in rows:
        mark = "OK  " if row["ok"] else "FAIL"
        sha_state = "-" if row["sha_ok"] is None else ("通过" if row["sha_ok"] else "红")
        print(
            "  " + mark + " | "
            + row["id"] + " | "
            + row["event"] + " | "
            + row["ref"] + " | "
            + ("是" if row["runs"] else "否") + " | "
            + ("是" if row["cancel"] else "否") + " | "
            + sha_state + " | "
            + row["key"] + " | "
            + row["note"]
        )
    bad = [row for row in rows if not row["ok"]]
    print("  -> " + str(len(rows)) + " 个场景，" + str(len(bad)) + " 个与契约不符")
    return not bad

def check_filter_markers(text, rep):
    """筛选契约的共用断言：真实 workflow 文本与 selftest 合成文本都过这一份。"""
    for needle in FILTER_MARKER_NEEDLES:
        rep.check_in("filter marker " + repr(needle) + " present", needle, text)


def parse_on(workflow):
    for key in ("on", True, "true", "True"):
        if key in workflow:
            value = workflow[key]
            break
    else:
        return {}
    if value is None:
        return {}
    if isinstance(value, str):
        return {value: None}
    if isinstance(value, list):
        return {str(item): None for item in value}
    if isinstance(value, dict):
        return {str(key): item for key, item in value.items()}
    return {}


def check_dispatch_preflight(job, text, rep):
    """dispatch 的身份校验必须是真实断言，不是打印：checkout + verify_sha.py + dispatch 守卫。"""
    if not isinstance(job, dict):
        job = {}
    steps = job.get("steps") or []
    checkout_steps = []
    verify_steps = []
    for step in steps:
        if not isinstance(step, dict):
            continue
        uses = str(step.get("uses", ""))
        run = str(step.get("run", ""))
        if uses.startswith("actions/checkout@"):
            checkout_steps.append(step)
        if "verify_sha.py" in run:
            verify_steps.append(step)
    rep.check("ci.yml/ci-dedup-preflight: dispatch 会 checkout 输入 ref", bool(checkout_steps),
              "steps=" + repr([step.get("name") for step in steps]))
    if checkout_steps:
        checkout_text = workflow_text(checkout_steps[0])
        rep.check_in("ci.yml/ci-dedup-preflight: checkout ref 来自 inputs.ref", "inputs.ref", checkout_text)
        rep.check("ci.yml/ci-dedup-preflight: checkout 只在 dispatch 执行（其它事件不花 checkout 时间）",
                  "workflow_dispatch" in str(checkout_steps[0].get("if", "")), repr(checkout_steps[0].get("if")))
    rep.check("ci.yml/ci-dedup-preflight: dispatch 调用 verify_sha.py 做真实 SHA 断言", bool(verify_steps),
              "steps=" + repr([step.get("name") for step in steps]))
    if verify_steps:
        verify_text = workflow_text(verify_steps[0])
        for needle in ("--requested", "--expected-ref"):
            rep.check_in("ci.yml/ci-dedup-preflight: SHA 断言参数 " + needle, needle, verify_text)
        rep.check("ci.yml/ci-dedup-preflight: SHA 断言只在 dispatch 执行",
                  "workflow_dispatch" in str(verify_steps[0].get("if", "")), repr(verify_steps[0].get("if")))
    rep.check_in("ci.yml: preflight 打印实际受测提交", "tested commit", text)
    rep.check_in("ci.yml: preflight 打印去重键", "dedup key", text)
    # 「不一致会红」用同一份判定实现直接证明（ci.yml 的 dispatch 步骤调用的就是这份脚本）。
    same_ok, _ = verify_sha_check("a" * 40, "a" * 40, label="ci-contract")
    mismatch_ok, _ = verify_sha_check("a" * 40, "b" * 40, label="ci-contract")
    short_ok, _ = verify_sha_check("a" * 7, "a" * 40, label="ci-contract")
    rep.check("ci.yml: dispatch SHA 校验对不一致/缩写判定失败（与 targeted-verify 同一实现）",
              same_ok and not mismatch_ok and not short_ok,
              f"same={same_ok} mismatch={mismatch_ok} short_ok={short_ok}")


def job_checkout_steps(job):
    """一个 job 里的 actions/checkout 步骤（只看结构，不看注释）。"""
    if not isinstance(job, dict):
        return []
    steps = job.get("steps") or []
    return [
        step
        for step in steps
        if isinstance(step, dict) and str(step.get("uses", "")).startswith("actions/checkout@")
    ]


def check_dispatch_checkouts(jobs, text, rep):
    """dispatch 的完整矩阵里，每个测试 job 都必须检出被 preflight 校验过的提交。"""
    rep.check_in(
        "ci.yml: 说明 dispatch 时所有测试 job 按 expected_sha 检出",
        CI_DISPATCH_CHECKOUT_REF_EXPR,
        text,
    )
    for name in CI_TEST_CHECKOUT_JOBS:
        job = jobs.get(name)
        if not isinstance(job, dict):
            rep.check("ci.yml/" + name + ": 测试 job 存在（以便检查 checkout）", False, "missing job")
            continue
        checkouts = job_checkout_steps(job)
        rep.check(
            "ci.yml/" + name + ": 有且只有一个测试 checkout",
            len(checkouts) == 1,
            "checkouts=" + repr(len(checkouts)),
        )
        if not checkouts:
            continue
        checkout = checkouts[0]
        checkout_text = workflow_text(checkout)
        rep.check(
            "ci.yml/" + name + ": dispatch 时 checkout 按 expected_sha（校验过的提交）",
            CI_DISPATCH_CHECKOUT_REF_EXPR in checkout_text,
            "checkout=" + repr(checkout),
        )
        rep.check(
            "ci.yml/" + name + ": 不用 ref 尖端（inputs.ref）替代 expected_sha",
            "inputs.ref" not in checkout_text,
            "checkout=" + repr(checkout),
        )
        rep.check(
            "ci.yml/" + name + ": push/PR 回退 github.sha 且 checkout 不被事件条件跳过",
            "github.sha" in checkout_text and "if" not in checkout,
            "checkout=" + repr(checkout),
        )


def step_run_texts(job):
    """一个 job 里所有带 run 的步骤：[(step, run_text)]（只看结构，不看注释）。"""
    if not isinstance(job, dict):
        return []
    steps = job.get("steps") or []
    out = []
    for step in steps:
        if not isinstance(step, dict):
            continue
        text = str(step.get("run", ""))
        if text.strip():
            out.append((step, text))
    return out


def suite_entry_steps(job):
    """调用了全量后端唯一入口的步骤。"""
    return [(step, text) for step, text in step_run_texts(job) if CI_BACKEND_SUITE_SCRIPT in text]


def check_backend_suite(jobs, rep):
    """CI 内同一后端测试集只能执行一次：统一入口 + 分阶段 JUnit 证据 + 覆盖不缩水。

    这不是「文本里有某个字符串」的检查：入口步骤的数量、是否无条件执行、参数、
    以及注解/上传步骤能不能读到两个阶段的证据文件，都按 YAML 结构逐项断言。
    """
    for name, marker in (("backend", None), ("backend-windows", CI_BACKEND_WINDOWS_MARKER)):
        job = jobs.get(name)
        steps = step_run_texts(job)
        entries = suite_entry_steps(job)
        rep.check(
            "ci.yml/" + name + ": 全量后端测试只走唯一入口 " + CI_BACKEND_SUITE_SCRIPT,
            len(entries) == 1,
            "suite steps=" + repr([str(step.get("name")) for step, _ in entries]),
        )
        if not entries:
            continue
        entry, entry_text = entries[0]
        rep.check(
            "ci.yml/" + name + ": 入口步骤不按事件/条件跳过（push/PR/dispatch 都跑）",
            "if" not in entry,
            "if=" + repr(entry.get("if")),
        )
        rep.check(
            "ci.yml/" + name + ": 入口用受控 " + CI_BACKEND_WORKERS_FLAG + " " + CI_BACKEND_WORKERS_VALUE,
            CI_BACKEND_WORKERS_FLAG in entry_text and CI_BACKEND_WORKERS_VALUE in entry_text,
            entry_text[:400],
        )
        rep.check(
            "ci.yml/" + name + ": 入口带 " + CI_BACKEND_JUNIT_DIR_FLAG + "（分阶段 JUnit 落盘，不靠单份 pytest-results.xml）",
            CI_BACKEND_JUNIT_DIR_FLAG in entry_text,
            entry_text[:400],
        )
        if marker:
            rep.check(
                "ci.yml/" + name + ": 入口带 --marker " + repr(marker) + "（Windows 没有 docker 守护进程）",
                "--marker" in entry_text and marker in entry_text,
                entry_text[:400],
            )
        # 同一 job 里任何步骤都不得再单独选中全量已包含的 worker 测试文件。
        duplicated = [
            str(step.get("name"))
            for step, text in steps
            if any(selector in text for selector in CI_BACKEND_DUPLICATE_SELECTORS)
        ]
        rep.check(
            "ci.yml/" + name + ": 不再单独执行全量已包含的 worker 测试文件（无重复覆盖）",
            not duplicated,
            "steps=" + repr(duplicated),
        )
        # 单份 pytest-results.xml 会被第二阶段覆盖：入口不得再用 PYTEST_ADDOPTS 落单一 JUnit。
        addopts = []
        for step, _text in steps:
            env = step.get("env")
            if isinstance(env, dict):
                addopts.append(str(env.get("PYTEST_ADDOPTS", "")))
        rep.check(
            "ci.yml/" + name + ": 不用 PYTEST_ADDOPTS 落单份 JUnit（会覆盖上一阶段证据）",
            not any("junitxml" in item.lower() for item in addopts),
            repr(addopts),
        )
        # 失败注解必须按阶段读两份 JUnit：任一阶段失败都要能定位，不能被后续覆盖。
        annotated = False
        for step, text in steps:
            haystack = str(step.get("name", "")) + "\n" + text
            if all(file_name in haystack for file_name in CI_BACKEND_STAGE_JUNIT_FILES):
                annotated = True
                break
        rep.check(
            "ci.yml/" + name + ": 失败注解读取两个阶段的 JUnit（pytest-parallel / pytest-serial）",
            annotated,
            "steps=" + repr([str(step.get("name")) for step, _ in steps]),
        )
        # 证据要能下载：上传步骤在失败时也执行，路径覆盖分阶段 JUnit。
        uploads = [
            step
            for step in (job.get("steps") or [])
            if isinstance(step, dict) and str(step.get("uses", "")).startswith("actions/upload-artifact@")
        ]
        rep.check(
            "ci.yml/" + name + ": 上传分阶段 JUnit 证据（另存一份，注解之外可下载）",
            bool(uploads),
            "steps=" + repr([str(step.get("name")) for step in uploads]),
        )
        if uploads:
            upload = uploads[0]
            upload_text = workflow_text(upload)
            rep.check(
                "ci.yml/" + name + ": 上传步骤失败也执行（if: always()）",
                "always()" in str(upload.get("if", "")),
                repr(upload.get("if")),
            )
            upload_path = str((upload.get("with") or {}).get("path", ""))
            rep.check(
                "ci.yml/" + name + ": 上传路径覆盖 junit 目录下所有证据（含非 XML 统计产物）",
                "junit/*" in upload_path.lower() and ".xml" not in upload_path.lower(),
                "path=" + repr(upload_path),
            )
            rep.check(
                "ci.yml/" + name + ": 证据缺失时只警告（if-no-files-found: warn）",
                str((upload.get("with") or {}).get("if-no-files-found", "")) == "warn",
                repr((upload.get("with") or {}).get("if-no-files-found")),
            )
            upload_name = str((upload.get("with") or {}).get("name", ""))
            rep.check(
                "ci.yml/" + name + ": 主证据 artifact 名称含平台/版本（backend-evidence-*）",
                upload_name.startswith("backend-evidence-")
                and ("py${{ matrix.python-version }}" in upload_name if name == "backend"
                     else "windows-py3.12" in upload_name),
                "name=" + repr(upload_name),
            )
            rep.check(
                "ci.yml/" + name + ": 主证据排除体积大的 workers/*.json（失败时单独上传）",
                "!backend/junit/workers/**" in upload_path,
                "path=" + repr(upload_path),
            )
            worker_uploads = [
                step for step in (job.get("steps") or [])
                if isinstance(step, dict)
                and str(step.get("uses", "")).startswith("actions/upload-artifact@")
                and "backend/junit/workers/*.json" in str((step.get("with") or {}).get("path", ""))
            ]
            rep.check(
                "ci.yml/" + name + ": workers/*.json 仅在失败时单独上传",
                bool(worker_uploads)
                and all("failure()" in str(step.get("if", "")) for step in worker_uploads),
                "steps=" + repr([str(step.get("name")) for step in worker_uploads]),
            )
    # 非 pytest 的 worker 冒烟必须保留：去重删的是重复的 pytest 执行，不是冒烟。
    backend = jobs.get("backend") or {}
    backend_entries = suite_entry_steps(backend)
    if backend_entries:
        entry, entry_text = backend_entries[0]
        env = entry.get("env") if isinstance(entry.get("env"), dict) else {}
        rep.check(
            "ci.yml/backend: 入口绑定 plan 的 backend_targeted/backend_targets（定向模式由计划控制）",
            str(env.get("BACKEND_TARGETED", "")).strip()
            == DOLLAR + "{{ needs.plan.outputs.backend_targeted }}"
            and str(env.get("BACKEND_TARGETS", "")).strip()
            == DOLLAR + "{{ needs.plan.outputs.backend_targets }}",
            repr(env),
        )
        rep.check(
            "ci.yml/backend: 定向分支只接受 plan 的 backend/tests/test_*.py，拒绝空列表/缺失文件并写 pytest-targeted.xml",
            all(token in entry_text for token in (
                "backend/tests/test_*.py", "拒绝空跑", "[ ! -f", "pytest-targeted.xml",
            )),
            entry_text[:600],
        )
    smoke = [step for step, text in step_run_texts(backend) if CI_BACKEND_SMOKE_SCRIPT in text]
    rep.check(
        "ci.yml/backend: 保留 frozen worker 源码冒烟（非 pytest，不因去重删掉）",
        bool(smoke),
        "steps=" + repr([str(step.get("name")) for step in smoke]),
    )
    # 去重不得缩水矩阵/平台覆盖：py3.11 + py3.12、Linux + Windows 都还在。
    matrix = ((backend.get("strategy") or {}).get("matrix") or {}) if isinstance(backend, dict) else {}
    versions = tuple(str(item) for item in (matrix.get("python-version") or []))
    rep.check(
        "ci.yml/backend: 矩阵仍覆盖 py3.11 + py3.12（平台/版本覆盖不因去重减少）",
        versions == CI_MATRIX_BACKEND_PYTHONS,
        repr(versions),
    )
    rep.check(
        "ci.yml/backend: 仍跑在固定 Linux runner " + CI_RUNNER_BACKEND,
        str(backend.get("runs-on")) == CI_RUNNER_BACKEND,
        repr(backend.get("runs-on")),
    )
    windows = jobs.get("backend-windows") or {}
    rep.check(
        "ci.yml/backend-windows: 仍跑 Windows runner（发布平台覆盖不因去重减少）",
        str(windows.get("runs-on")) == CI_RUNNER_BACKEND_WINDOWS,
        repr(windows.get("runs-on")),
    )


def _as_list(value):
    if value is None:
        return []
    if isinstance(value, list):
        return [str(item) for item in value]
    return [str(value)]


def check_plan_job(jobs, rep):
    """plan job：稳定输出所有 flag，分类器参数/环境变量来自真实事件上下文，且每次跑单测。"""
    job = jobs.get(CI_PLAN_JOB)
    rep.check("ci.yml: plan job 存在（分级验证计划入口）", isinstance(job, dict), "type=" + repr(type(job).__name__))
    if not isinstance(job, dict):
        return
    rep.check("ci.yml/plan: 总是运行（无 job 级 if）", "if" not in job, repr(job.get("if")))
    rep.check("ci.yml/plan: 跑在固定 Linux runner " + CI_RUNNER_BACKEND,
              str(job.get("runs-on")) == CI_RUNNER_BACKEND, repr(job.get("runs-on")))
    outputs = job.get("outputs") if isinstance(job.get("outputs"), dict) else {}
    for flag in CI_PLAN_FLAGS + CI_PLAN_EXTRA_FLAGS:
        want = DOLLAR + "{{ steps.plan.outputs." + flag + " }}"
        rep.check("ci.yml/plan: 输出 flag " + flag + " 绑定 steps.plan.outputs." + flag,
                  outputs.get(flag) == want, repr(outputs.get(flag)))
    steps = job.get("steps") if isinstance(job.get("steps"), list) else []
    plan_steps = [step for step in steps if isinstance(step, dict) and str(step.get("id", "")) == "plan"]
    rep.check("ci.yml/plan: 分类步骤 id=plan 唯一", len(plan_steps) == 1,
              "ids=" + repr([str(s.get("id")) for s in steps if isinstance(s, dict)]))
    if plan_steps:
        step = plan_steps[0]
        run = str(step.get("run", ""))
        rep.check_in("ci.yml/plan: 调用分类器脚本 " + CI_PLAN_SCRIPT, CI_PLAN_SCRIPT, run)
        for arg in ("--event-name", "--ref-name", "--ref-type", "--base", "--head", "--forced", "--github-output"):
            rep.check_in("ci.yml/plan: 分类器参数 " + arg, arg, run)
        rep.check_in("ci.yml/plan: 结果写入 GITHUB_OUTPUT", "GITHUB_OUTPUT", run)
        env = step.get("env") if isinstance(step.get("env"), dict) else {}
        expected_env = {
            "PLAN_EVENT_NAME": DOLLAR + "{{ github.event_name }}",
            "PLAN_REF_NAME": DOLLAR + "{{ github.ref_name }}",
            "PLAN_REF_TYPE": DOLLAR + "{{ github.ref_type }}",
            "PLAN_BASE_SHA": DOLLAR + "{{ github.event.before }}",
            "PLAN_HEAD_SHA": DOLLAR + "{{ github.sha }}",
            "PLAN_FORCED": DOLLAR + "{{ github.event.forced }}",
        }
        for key, want in expected_env.items():
            rep.check("ci.yml/plan: 环境变量 " + key + " = " + want,
                      str(env.get(key, "")).strip() == want, repr(env.get(key)))
    test_steps = [step for step in steps if isinstance(step, dict) and CI_PLAN_TEST_SCRIPT in str(step.get("run", ""))]
    rep.check("ci.yml/plan: 每次运行分类器单测 " + CI_PLAN_TEST_SCRIPT, bool(test_steps),
              "steps=" + repr([str(s.get("name")) for s in steps if isinstance(s, dict)]))


def check_gate_job(jobs, rep):
    """ci-gate：always() 运行，needs 覆盖 plan/preflight/所有矩阵 job，输入 toJson(needs)，调用门禁脚本。"""
    job = jobs.get(CI_GATE_JOB)
    rep.check("ci.yml: ci-gate job 存在", isinstance(job, dict), "type=" + repr(type(job).__name__))
    if not isinstance(job, dict):
        return
    rep.check("ci.yml/ci-gate: if: always()（失败/跳过也要汇总）",
              str(job.get("if", "")).strip() == "always()", repr(job.get("if")))
    needs = _as_list(job.get("needs"))
    required_needs = [CI_PLAN_JOB, "ci-dedup-preflight"] + list(CI_REQUIRED_JOBS)
    missing = [name for name in required_needs if name not in needs]
    rep.check("ci.yml/ci-gate: needs 覆盖 plan/preflight/所有矩阵 job", not missing,
              "missing=" + repr(missing))
    steps = job.get("steps") if isinstance(job.get("steps"), list) else []
    gate_steps = [step for step in steps if isinstance(step, dict) and CI_GATE_SCRIPT in str(step.get("run", ""))]
    rep.check("ci.yml/ci-gate: 调用汇总门禁脚本 " + CI_GATE_SCRIPT, len(gate_steps) == 1,
              "steps=" + repr([str(s.get("name")) for s in steps if isinstance(s, dict)]))
    if gate_steps:
        env = gate_steps[0].get("env") if isinstance(gate_steps[0].get("env"), dict) else {}
        rep.check("ci.yml/ci-gate: 传入 toJson(needs)",
                  str(env.get("NEEDS_JSON", "")).strip() == DOLLAR + "{{ toJson(needs) }}",
                  repr(env.get("NEEDS_JSON")))


def check_frontend_scripts(rep, package=None, tauri_config=None):
    """前端脚本契约：build 保持完整 typecheck；CI 用 typecheck + build:ci 去重；Tauri 仍走完整 build。"""
    if package is None:
        package = json.loads((ROOT / "frontend" / "package.json").read_text(encoding="utf-8"))
    if tauri_config is None:
        tauri_config = json.loads(
            (ROOT / "frontend" / "src-tauri" / "tauri.conf.json").read_text(encoding="utf-8")
        )
    scripts = package.get("scripts") if isinstance(package, dict) else None
    rep.check("frontend/package.json: scripts 存在", isinstance(scripts, dict), repr(scripts))
    scripts = scripts if isinstance(scripts, dict) else {}
    for name, expected in CI_FRONTEND_SCRIPTS:
        rep.check("frontend/package.json: " + name + " 脚本 = " + repr(expected),
                  scripts.get(name) == expected, repr(scripts.get(name)))
    rep.check("frontend/package.json: 新增 typecheck（CI Typecheck 去重入口）", "typecheck" in scripts)
    rep.check("frontend/package.json: 新增 build:ci（CI Build 去重入口）", "build:ci" in scripts)
    tauri_build = (tauri_config.get("build") if isinstance(tauri_config, dict) else None) or {}
    rep.check(
        "frontend/src-tauri/tauri.conf.json: beforeBuildCommand 仍为 npm run build（Tauri 打包保留完整 typecheck）",
        tauri_build.get("beforeBuildCommand") == "npm run build",
        repr(tauri_build.get("beforeBuildCommand")),
    )
    rep.check(
        "frontend/src-tauri/tauri.conf.json: beforeDevCommand 仍为 npm run dev",
        tauri_build.get("beforeDevCommand") == "npm run dev",
        repr(tauri_build.get("beforeDevCommand")),
    )


def check_frontend_steps(jobs, rep):
    """CI frontend job：Typecheck=npm run typecheck、Tests=npm test、Build=npm run build:ci。"""
    job = jobs.get("frontend") or {}
    steps = job.get("steps") if isinstance(job.get("steps"), list) else []
    by_name = {str(step.get("name", "")): str(step.get("run", ""))
               for step in steps if isinstance(step, dict)}
    typecheck_run = by_name.get("Typecheck", "")
    tests_run = by_name.get("Tests", "")
    build_run = by_name.get("Build", "")
    rep.check("ci.yml/frontend: Typecheck 用 npm run typecheck（不再直接 npx vue-tsc）",
              "npm run typecheck" in typecheck_run and "npx vue-tsc" not in typecheck_run, repr(typecheck_run))
    rep.check("ci.yml/frontend: Tests 仍用 npm test（全部测试，无筛除）",
              "npm test" in tests_run and "--testNamePattern" not in tests_run, repr(tests_run))
    rep.check("ci.yml/frontend: Build 用 npm run build:ci（不再重复 vue-tsc）",
              "npm run build:ci" in build_run, repr(build_run))
    rep.check("ci.yml/frontend: Build 不再调用完整 npm run build",
              not re.search(r"npm run build(?!:)", build_run), repr(build_run))
    all_run = "\n".join(str(step.get("run", "")) for step in steps if isinstance(step, dict))
    rep.check("ci.yml/frontend: job 内不再出现 npx vue-tsc --noEmit（避免与 typecheck 重复）",
              "npx vue-tsc" not in all_run, repr(all_run[:200]))


def check_gate_script(rep):
    """门禁脚本本身必须真会红：要求执行的 job skipped/failed/plan 失败/preflight 失败都不通过。"""
    from ci_gate import evaluate_gate
    good_outputs = {flag: "true" for flag in CI_PLAN_FLAGS}
    good_outputs.update({"backend_targeted": "false", "backend_targets": ""})
    good = {
        "plan": {"result": "success", "outputs": good_outputs},
        "ci-dedup-preflight": {"result": "success"},
    }
    for _flag, job_name in CI_PLAN_FLAG_JOBS:
        good[job_name] = {"result": "success"}
    rep.check("ci-gate 脚本：计划全要求且全部 success 时通过", not evaluate_gate(good),
              repr(evaluate_gate(good)))
    mutations = (
        ("计划要求但被 skipped", lambda needs: needs["backend"].update({"result": "skipped"})),
        ("计划要求但失败", lambda needs: needs["frontend"].update({"result": "failure"})),
        ("plan 失败", lambda needs: needs["plan"].update({"result": "failure"})),
        ("preflight 失败", lambda needs: needs["ci-dedup-preflight"].update({"result": "failure"})),
        ("未要求却运行成功", lambda needs: (needs["plan"]["outputs"].update({"frontend": "false"}),
                                      needs["frontend"].update({"result": "success"}))),
        ("定向列表为空", lambda needs: needs["plan"]["outputs"].update({
            "full": "false", "backend_targeted": "true", "backend_targets": ""})),
        ("定向目标未审计", lambda needs: needs["plan"]["outputs"].update({
            "full": "false", "backend_targeted": "true",
            "backend_targets": "backend/tests/test_loop.py"})),
    )
    for label, mutate in mutations:
        needs = copy.deepcopy(good)
        mutate(needs)
        rep.check("ci-gate 脚本：必须失败 — " + label, bool(evaluate_gate(needs)), "gate unexpectedly passed")


def _plan_attr(plan, name):
    if isinstance(plan, dict):
        return plan.get(name)
    return getattr(plan, name, None)


def _call_plan(classifier, paths, **overrides):
    kwargs = dict(
        event_name="push",
        base_sha="a" * 40,
        head_sha="b" * 40,
        ref_name="feat/demo",
        ref_type="branch",
        commits_ahead=1,
        shallow=False,
        diff_ok=True,
        renames_or_deletes=False,
        forced_push=False,
    )
    kwargs.update(overrides)
    return classifier(list(paths), **kwargs)


def check_plan_policy(rep, classifier=None):
    """分类器策略契约：默认 full；只有白名单文档/frontend/src/Rust 源码可降级。"""
    if classifier is None:
        from ci_plan import classify_changes as classifier
    safe_doc = "docs/engineering-debt-f.md"

    def expect_full(why, paths=(safe_doc,), **overrides):
        plan = _call_plan(classifier, paths, **overrides)
        rep.check("分类策略：full 回退 — " + why, bool(_plan_attr(plan, "full")),
                  "reasons=" + repr(_plan_attr(plan, "reasons")))

    def expect_tier(why, paths, flag, **overrides):
        plan = _call_plan(classifier, paths, **overrides)
        ok = not bool(_plan_attr(plan, "full")) and bool(_plan_attr(plan, flag))
        rep.check("分类策略：安全降级 — " + why + " → 仅 " + flag, ok,
                  "full=" + repr(_plan_attr(plan, "full"))
                  + " flags=" + repr({f: _plan_attr(plan, f) for f in CI_PLAN_FLAGS}))

    expect_tier("白名单纯文档", [safe_doc, "docs/interactive-closure-followup-report.md"], "docs")
    expect_tier("仅 frontend/src", ["frontend/src/App.vue", "frontend/src/stores/__tests__/session.test.ts"], "frontend")
    expect_tier("仅 frontend/src-tauri/src 下 .rs", ["frontend/src-tauri/src/main.rs"], "rust")
    docs_plan = _call_plan(classifier, [safe_doc])
    rep.check("分类策略：白名单纯文档只要求 docs（其它 job 全部跳过）",
              bool(_plan_attr(docs_plan, "docs"))
              and not any(bool(_plan_attr(docs_plan, flag))
                          for flag in ("backend", "frontend", "rust", "rust_windows", "windows", "install", "frozen", "full")),
              repr(_plan_attr(docs_plan, "reasons")))
    front_plan = _call_plan(classifier, ["frontend/src/App.vue"])
    rep.check(
        "分类策略：仅 frontend/src 必须 frontend + backend（后端跨语言测试会读取前端源码；"
        "定向只跑静态确认的跨语言测试；windows/docs/rust/install/frozen 不跑）",
        bool(_plan_attr(front_plan, "frontend")) and bool(_plan_attr(front_plan, "backend"))
        and bool(_plan_attr(front_plan, "backend_targeted"))
        and list(_plan_attr(front_plan, "backend_targets") or [])
        == list(ci_plan.FRONTEND_CROSS_LANGUAGE_TESTS)
        and not any(bool(_plan_attr(front_plan, flag))
                    for flag in ("docs", "rust", "rust_windows", "windows", "install", "frozen", "full")),
        repr(_plan_attr(front_plan, "reasons")),
    )
    for module, targets in ci_plan.BACKEND_TARGETS.items():
        plan = _call_plan(classifier, [module])
        rep.check(
            "分类策略：已审计纯逻辑后端模块 " + module + " → 仅定向 " + ", ".join(targets),
            not bool(_plan_attr(plan, "full")) and bool(_plan_attr(plan, "backend"))
            and bool(_plan_attr(plan, "backend_targeted"))
            and list(_plan_attr(plan, "backend_targets") or []) == list(targets)
            and not any(bool(_plan_attr(plan, flag))
                        for flag in ("docs", "frontend", "rust", "rust_windows", "windows", "install", "frozen")),
            repr(_plan_attr(plan, "reasons")),
        )
    for test_path, targets in ci_plan.BACKEND_TEST_TARGETS.items():
        plan = _call_plan(classifier, [test_path])
        rep.check(
            "分类策略：已审计纯逻辑后端测试 " + test_path + " → 仅定向自身",
            not bool(_plan_attr(plan, "full")) and bool(_plan_attr(plan, "backend"))
            and bool(_plan_attr(plan, "backend_targeted"))
            and list(_plan_attr(plan, "backend_targets") or []) == list(targets),
            repr(_plan_attr(plan, "reasons")),
        )
    rep.check(
        "分类策略：仅 frontend/src 的 reasons 说明后端跨语言测试读取前端源码",
        any("跨语言" in str(reason) or "跨语言测试" in str(reason)
            for reason in (_plan_attr(front_plan, "reasons") or ())),
        repr(_plan_attr(front_plan, "reasons")),
    )
    rust_plan = _call_plan(classifier, ["frontend/src-tauri/src/main.rs"])
    rep.check(
        "分类策略：仅 Rust 源码必须 rust + rust_windows + frontend（前端测试递归读取 Rust 源码；"
        "docs/backend/windows/install/frozen 不跑）",
        bool(_plan_attr(rust_plan, "rust")) and bool(_plan_attr(rust_plan, "rust_windows"))
        and bool(_plan_attr(rust_plan, "frontend"))
        and not any(bool(_plan_attr(rust_plan, flag))
                    for flag in ("docs", "backend", "windows", "install", "frozen", "full")),
        repr(_plan_attr(rust_plan, "reasons")),
    )
    rep.check(
        "分类策略：仅 Rust 源码的 reasons 说明前端测试读取 Rust 源码",
        any("design-guards" in str(reason) or "读取 Rust 源码" in str(reason)
            for reason in (_plan_attr(rust_plan, "reasons") or ())),
        repr(_plan_attr(rust_plan, "reasons")),
    )

    # 被代码/测试/脚本字符串引用的文档与白名单必须互斥；这些文档即使只改它也必须 full。
    rep.check(
        "分类策略：被代码/测试/脚本引用的文档不在 SAFE_DOC_PATHS（必须 full）",
        not (ci_plan.SAFE_DOC_PATHS & ci_plan.REFERENCED_DOC_PATHS),
        "overlap=" + repr(sorted(ci_plan.SAFE_DOC_PATHS & ci_plan.REFERENCED_DOC_PATHS)),
    )
    for doc in sorted(ci_plan.REFERENCED_DOC_PATHS):
        expect_full("被引用的风险文档 " + doc, paths=(doc,))
    for doc in ("docs/r9-contracts.md", "docs/interactive-mode-contract.md"):
        rep.check(
            "分类策略：引用文档 " + doc + " 必须登记为引用文档且不在白名单",
            doc in ci_plan.REFERENCED_DOC_PATHS and doc not in ci_plan.SAFE_DOC_PATHS,
            "referenced=" + repr(doc in ci_plan.REFERENCED_DOC_PATHS),
        )
    risky_paths = (
        "docs/SETUP.md", "docs/architecture.md", "docs/QIO-Terminology.md",
        "docs/frontend-design.md", "docs/releases/v0.3.9.md",
        "docs/history/agent-coordination/README.md", "docs/acc/acc-f-f11-events.json",
        "docs/unknown-new-report.md", "AGENTS.md", "README.md",
        "frontend/package.json", "frontend/package-lock.json", "frontend/vite.config.ts",
        "frontend/vitest.config.ts", "frontend/tsconfig.json", "frontend/index.html",
        "frontend/src/services/events.ts", "frontend/src/stores/events.ts",
        "frontend/src-tauri/tauri.conf.json", "frontend/src-tauri/Cargo.toml", "frontend/src-tauri/build.rs",
        "backend/src/agent/services/app.py", "backend/tests/conftest.py",
        "backend/tests/support/serial_registry.py", "backend/uv.lock", "backend/pyproject.toml",
        "backend/tests/test_token_budget.py", "backend/src/agent/eval/boundary_cases.jsonl",
        "backend/src/agent/core/loop.py",
        "backend/src/agent/adapters/model_context.py", "backend/src/agent/core/events_bus.py",
        "backend/src/agent/core/turn_facts.py", "backend/tests/test_model_context.py",
        "backend/tests/test_events_bus.py", "backend/tests/test_turn_facts.py",
        "scripts/run_backend_suite.py", "scripts/build_installer.ps1",
        "scripts/targeted-verify/ci_plan.py", "scripts/targeted-verify/ci_gate.py",
        "scripts/targeted-verify/verify_workflow_contract.py", "scripts/targeted-verify/test_ci_plan.py",
        ".github/workflows/ci.yml", "unknown/file.bin",
    )
    for path in risky_paths:
        expect_full("路径 " + path, paths=(path,))
    expect_full("混合 frontend + rust", paths=["frontend/src/App.vue", "frontend/src-tauri/src/main.rs"])
    expect_full("混合 docs + frontend", paths=[safe_doc, "frontend/src/App.vue"])
    expect_full("混合 frontend + backend", paths=["frontend/src/App.vue", "backend/src/agent/eval/boundary_eval.py"])
    expect_full("混合纯后端模块 + docs", paths=["backend/src/agent/eval/boundary_eval.py", safe_doc])
    expect_full("空变更列表", paths=[])
    expect_full("非 push 事件 pull_request", event_name="pull_request")
    expect_full("非 push 事件 workflow_dispatch", event_name="workflow_dispatch")
    expect_full("main 分支 push", ref_name="main")
    expect_full("release/* 分支 push", ref_name="release/0.4")
    expect_full("release-* 分支 push", ref_name="release-0.4")
    expect_full("releases/* 分支 push", ref_name="releases/2026-10")
    expect_full("tag push（ref_type=tag）", ref_type="tag", ref_name="v1.2.3")
    expect_full("新分支 before=0000", base_sha="0" * 40)
    expect_full("删除分支 after=0000", head_sha="0" * 40)
    expect_full("多提交 push（commits_ahead=2）", commits_ahead=2)
    expect_full("提交数未知（commits_ahead=None）", commits_ahead=None)
    expect_full("浅克隆", shallow=True)
    expect_full("git diff 不可读", diff_ok=False)
    expect_full("删除/重命名", renames_or_deletes=True)
    expect_full("forced push", forced_push=True)
    for spec in CI_SCENARIOS:
        kwargs = dict(
            event_name=spec["event"],
            ref_name=spec.get("ref_name", ""),
            ref_type=spec.get("ref_type", ""),
            base_sha="a" * 40,
            head_sha=spec.get("sha") or "b" * 40,
            commits_ahead=1 if spec["event"] == "push" and spec.get("ref_type") == "branch" else None,
        )
        plan = _call_plan(classifier, [safe_doc], **kwargs)
        rep.check("分类策略：场景 " + spec["id"] + " expect_full=" + str(spec["expect_full"]),
                  bool(_plan_attr(plan, "full")) is spec["expect_full"],
                  "reasons=" + repr(_plan_attr(plan, "reasons")))


def check_ci(workflow, text, rep):
    on = parse_on(workflow)
    rep.check("ci.yml: still triggered by push (main/ordinary branches keep their gate)", "push" in on, "on=" + repr(sorted(on)))
    rep.check("ci.yml: still triggered by pull_request", "pull_request" in on, "on=" + repr(sorted(on)))

    push = on.get("push")
    patterns = push.get("branches") if isinstance(push, dict) else None
    rep.check("ci.yml: push declares a branch allowlist", isinstance(patterns, list) and bool(patterns), "push=" + repr(push))
    rep.check("ci.yml: push declares a tag allowlist (tag push 强制 full)",
              isinstance(push, dict) and isinstance(push.get("tags"), list) and bool(push.get("tags")), "push=" + repr(push))
    if isinstance(push, dict):
        tags = push.get("tags")
        rep.check("ci.yml: push tags 覆盖所有 tag（**）", tuple(tags or ()) == CI_PUSH_TAG_PATTERNS, repr(tags))
    if isinstance(patterns, list) and patterns:
        rep.check("ci.yml: push allowlist 与契约逐项一致（只额外排除本轮工作分支）",
                  tuple(patterns) == CI_PUSH_PATTERNS, repr(patterns))
        rep.check("ci.yml: 第一条模式是 '**'（全分支基线）", patterns[0] == "**", repr(patterns[0]))
        rep.check("ci.yml: 后续模式全部是负向排除（! 前缀）",
                  all(isinstance(item, str) and item.startswith("!") and len(item) > 1 for item in patterns[1:]),
                  repr(list(patterns[1:])))
        rep.check("ci.yml: 模式里不使用 ?（本契约的匹配器不实现它的 GitHub 语义）",
                  all("?" not in str(item) for item in patterns), repr(patterns))
        for branch in CI_PUSH_MUST_MATCH:
            rep.check("ci.yml: push 仍触发完整矩阵 " + branch, push_branch_triggered(patterns, branch) is True)
        for branch in CI_PUSH_MUST_NOT_MATCH:
            rep.check("ci.yml: 本轮工作分支不自动跑矩阵 " + branch, push_branch_triggered(patterns, branch) is False)

    # workflow_dispatch：按完整 SHA 锁定、强制 full（plan 对 dispatch 恒为 full）。
    dispatch = on.get("workflow_dispatch")
    rep.check("ci.yml: workflow_dispatch 存在（按完整 SHA 锁定的完整矩阵入口）", isinstance(dispatch, dict), repr(dispatch))
    dispatch_inputs = (dispatch.get("inputs") if isinstance(dispatch, dict) else {}) or {}
    missing_inputs = [name for name in CI_DISPATCH_INPUTS if name not in dispatch_inputs]
    rep.check("ci.yml: dispatch 输入 ref + expected_sha 都在", not missing_inputs, "missing " + repr(missing_inputs))
    for name in CI_DISPATCH_INPUTS:
        spec = dispatch_inputs.get(name) or {}
        rep.check("ci.yml: dispatch 输入 " + name + " 必填", spec.get("required") is True, repr(spec))
    rep.check("ci.yml: no schedule (dedup must not add timed triggers)", "schedule" not in on)

    concurrency = workflow.get("concurrency")
    rep.check("ci.yml: workflow-level concurrency declared", isinstance(concurrency, dict), repr(concurrency))
    if isinstance(concurrency, dict):
        group = str(concurrency.get("group", ""))
        cancel = concurrency.get("cancel-in-progress")
        rep.check("ci.yml: concurrency 键包含 PR 号（PR 按 PR 号分组）",
                  "github.event.pull_request.number" in group, group)
        rep.check("ci.yml: concurrency 键包含 ref_type/ref_name（分支/标签按 ref 分组）",
                  "github.ref_name" in group and "github.ref_type" in group, group)
        rep.check("ci.yml: concurrency 键包含 dispatch expected_sha",
                  "inputs.expected_sha" in group, group)
        rep.check("ci.yml: concurrency 键带 workflow 前缀", "github.workflow" in group, group)
        rep.check("ci.yml: cancel-in-progress 是表达式而非硬编码（main/release/tag/dispatch 不得被取消）",
                  isinstance(cancel, str) and DOLLAR + "{{" in cancel, repr(cancel))
        release_tokens = (
            "startsWith(github.ref_name, 'release')",
            "startsWith(github.ref_name, 'Release')",
            "startsWith(github.ref_name, 'RELEASE')",
            "contains(github.ref_name, 'release')",
        )
        rep.check(
            "ci.yml: concurrency 组键与取消策略一致地保护 release 系分支（大小写不敏感）",
            isinstance(cancel, str) and all(tok in group and tok in cancel for tok in release_tokens),
            "group=" + group,
        )

    # 只看 YAML 语义（注释里提到跳过标记不算禁用 CI；注释本身不会改变任何行为）。
    workflow_body = workflow_text(workflow)
    rep.check("ci.yml: no skip-ci style check disabling",
              "skip ci" not in workflow_body and "skip-checks" not in workflow_body)

    jobs = workflow.get("jobs") or {}
    missing = [name for name in CI_REQUIRED_JOBS if name not in jobs]
    rep.check("ci.yml: every existing job kept (branch-protection check names unchanged)", not missing, "missing " + repr(missing))
    # 分级条件：每个矩阵 job 的 if 必须严格等于其 plan flag 的 true 判断；不得用事件名等其它条件。
    for flag, name in CI_PLAN_FLAG_JOBS:
        job = jobs.get(name)
        if not isinstance(job, dict):
            rep.check("ci.yml/" + name + ": 测试 job 存在", False, "missing job")
            continue
        expected_if = "needs.plan.outputs." + flag + " == 'true'"
        got_if = " ".join(str(job.get("if", "")).split())
        rep.check("ci.yml/" + name + ": job 条件必须由 plan flag 控制（" + expected_if + "）",
                  got_if == expected_if, "if=" + repr(job.get("if")))
        needs = _as_list(job.get("needs"))
        rep.check("ci.yml/" + name + ": needs 包含 plan", CI_PLAN_JOB in needs, "needs=" + repr(job.get("needs")))
    check_plan_job(jobs, rep)
    check_gate_job(jobs, rep)
    rep.check_in("ci.yml: docs job runs the workflow-contract assertions", "verify_workflow_contract.py", text)
    rep.check_in("ci.yml: 写明 dispatch 需默认分支已有触发器（真实限制，本轮不依赖）", "默认分支", text)
    check_dispatch_preflight(jobs.get("ci-dedup-preflight") or {}, text, rep)
    check_dispatch_checkouts(jobs, text, rep)
    # 测试提速（F）：backend / backend-windows 只能通过唯一入口跑一次后端测试，
    # 并且保留分阶段 JUnit 证据；矩阵与平台覆盖不因去重缩水。
    check_backend_suite(jobs, rep)
    check_frontend_steps(jobs, rep)
    check_gate_script(rep)
    # 分类器策略与真实实现直接核对（含场景表的 expect_full）。
    check_plan_policy(rep)

def check_targeted(workflow, text, rep, action_text=None):
    on = parse_on(workflow)
    rep.check("targeted-verify.yml: only trigger is workflow_dispatch", sorted(on) == ["workflow_dispatch"], "on=" + repr(sorted(on)))
    dispatch = on.get("workflow_dispatch")
    inputs = {}
    if isinstance(dispatch, dict):
        inputs = dispatch.get("inputs") or {}
    rep.check("targeted-verify.yml: workflow_dispatch declares inputs", bool(inputs), "inputs=" + repr(sorted(inputs)))
    missing = [name for name in TARGETED_REQUIRED_INPUTS if name not in inputs]
    rep.check("targeted-verify.yml: ref / sha / filters / target selector all present", not missing, "missing " + repr(missing))

    sha_input = inputs.get("sha") or {}
    rep.check("targeted-verify.yml: sha input is required", sha_input.get("required") is True, repr(sha_input))
    ref_input = inputs.get("ref") or {}
    rep.check("targeted-verify.yml: ref input has a default", "default" in ref_input, repr(ref_input))

    targets = inputs.get("targets") or {}
    options = targets.get("options") or []
    missing_targets = [name for name in TARGETED_REQUIRED_CHOICES if name not in options]
    rep.check("targeted-verify.yml: each CI item selectable (backend py3.11/3.12/windows/frontend/rust/docs...)", not missing_targets, "missing " + repr(missing_targets))
    rep.check("targeted-verify.yml: targets is a choice selector", targets.get("type") == "choice", repr(targets.get("type")))

    concurrency = workflow.get("concurrency")
    rep.check("targeted-verify.yml: workflow-level concurrency declared", isinstance(concurrency, dict), repr(concurrency))
    if isinstance(concurrency, dict):
        group = str(concurrency.get("group", ""))
        rep.check("targeted-verify.yml: concurrency group keyed on github.ref", "github.ref" in group, group)
    rep.check("targeted-verify.yml: contents read permission declared", "permissions" in workflow)

    jobs = workflow.get("jobs") or {}
    rep.check("targeted-verify.yml: verify-sha job exists", "verify-sha" in jobs, "jobs=" + repr(sorted(jobs)))

    checkout_jobs = []
    verify_jobs = []
    for name, job in jobs.items():
        if not isinstance(job, dict):
            continue
        steps = job.get("steps") or []
        if not isinstance(steps, list):
            continue
        uses = [str(step.get("uses", "")) for step in steps if isinstance(step, dict)]
        runs = [str(step.get("run", "")) for step in steps if isinstance(step, dict)]
        has_checkout = any(item.startswith("actions/checkout@") for item in uses)
        has_verify = any("verify_sha.py" in item for item in runs)
        if has_checkout:
            checkout_jobs.append(name)
        if has_verify:
            verify_jobs.append(name)
        if name == "verify-sha":
            rep.check("targeted-verify.yml/verify-sha: verification script invoked", has_verify)
            continue
        if not has_checkout:
            continue
        rep.check("targeted-verify.yml/" + name + ": checks out the requested ref/sha explicitly", "ref" in text)
        rep.check("targeted-verify.yml/" + name + ": asserts actual SHA after checkout", has_verify, "job does not call verify_sha.py")
    rep.check("targeted-verify.yml: at least one job really checks out", bool(checkout_jobs), repr(checkout_jobs))
    rep.check("targeted-verify.yml: SHA assertion in more than one job (per-job evidence)", len(verify_jobs) >= 2, repr(verify_jobs))

    # SHA 核验的调用参数在复用的 composite action 里（jobs 通过它 checkout + 核验），
    # 所以断言要把 action 文本一起看，否则「参数还在不在」根本查不到。
    if action_text is None:
        action_file = ROOT / ".github" / "actions" / "verify-checkout" / "action.yml"
        rep.check("verify-checkout composite action 存在", action_file.exists(), str(action_file))
        action_text = action_file.read_text(encoding="utf-8") if action_file.exists() else ""
    sha_text = text + "\n" + action_text
    for needle in ("--requested", "--actual", "--expected-ref", "--actual-from"):
        rep.check_in("targeted-verify.yml: SHA arg " + needle + " present", needle, sha_text)
    rep.check_in("verify-checkout action: 显式 checkout 输入 ref", "ref: " + DOLLAR + "{{ inputs.ref }}", action_text)
    rep.check_in("verify-checkout action: 实际 SHA 取自 git rev-parse HEAD", "git rev-parse HEAD", action_text)
    rep.check_in("verify-checkout action: 不把 GITHUB_SHA 当实际 SHA", "--actual-from arg", action_text)

    # 精确筛选：不接受「只给文件就整套跑」那种含糊入口。
    check_filter_markers(text, rep)
    rep.check_in("targeted-verify.yml: node-id style pytest selection supported", "::", text)

    backend_job = jobs.get("backend") or {}
    backend_text = workflow_text(backend_job)
    for needle in ("PYTEST_NODE_IDS", "-k", "PYTEST_K"):
        rep.check_in("targeted-verify.yml/backend: pytest 按 " + needle + " 筛选", needle, backend_text)
    has_reject_guard = "拒绝跑整套" in backend_text
    rep.check(
        "targeted-verify.yml/backend: 没给筛选参数时拒绝跑整套（额度红线）",
        has_reject_guard,
        "" if has_reject_guard else "backend job 缺少「拒绝无筛选整套重跑」的保护",
    )
    frontend_job = jobs.get("frontend") or {}
    frontend_text = workflow_text(frontend_job)
    for needle in ("VITEST_FILES", "--testNamePattern", "VITEST_NAME"):
        rep.check_in("targeted-verify.yml/frontend: vitest 按 " + needle + " 筛选", needle, frontend_text)

    # 元断言：上面的筛选标记必须与 selftest 合成用例里的 job 定义同源，否则「绿色」只证明
    # 断言文本存在，不证明真的在筛。这里把 selftest 用例文本也过一遍同一组断言。
    probe = Report("selftest-filter-parity", verbose=rep.verbose)
    check_filter_markers(_SELFTEST_TARGETED_TEXT, probe)
    rep.check(
        "selftest 合成用例通过同一组筛选断言（防止断言退化成「文本存在」）",
        not probe.failed(),
        "; ".join(row[0] for row in probe.failed()),
    )
    for needle in TARGETED_REQUIRED_BUILD_COMMANDS:
        rep.check_in("targeted-verify.yml: can run build/check missing from failed CI: " + repr(needle), needle, text)

    rep.check("targeted-verify.yml: summary job exists", "summary" in jobs, "jobs=" + repr(sorted(jobs)))
    rep.check_in("targeted-verify.yml: summary prints SKIPPED explicitly", "SKIPPED", text)
    rep.check_in("targeted-verify.yml: fails when nothing was runnable", "no runnable checks", text)


def check_no_skip_ci(rep):
    hits = []
    for path in sorted(WORKFLOW_DIR.glob("*.yml")):
        text = path.read_text(encoding="utf-8")
        for line in text.splitlines():
            stripped = line.strip()
            if stripped.startswith("#"):
                continue
            if re.search(r"skip[\s_-]?ci|skip-checks", stripped, re.I):
                hits.append(path.name + ": " + stripped)
    rep.check("all workflows: no skip-ci style disabling", not hits, "; ".join(hits))


def _selftest_checkout_step():
    """selftest 合成用例的 checkout 步骤（与真实 ci.yml 同一形状）。"""
    return {
        "uses": "actions/checkout@v5",
        "with": {"ref": DOLLAR + "{{ " + CI_DISPATCH_CHECKOUT_REF_EXPR + " }}"},
    }


def _selftest_suite_steps(*, windows=False):
    """selftest 合成用例的合规 backend 步骤：唯一入口 + 分阶段 JUnit + 注解/上传。"""
    suite = "uv run --frozen python ../scripts/run_backend_suite.py --workers 4 --junit-dir junit"
    if windows:
        suite += ' --marker "not requires_docker"'
    entry_run = (
        "set -euo pipefail\n"
        "if [ \"${BACKEND_TARGETED}\" = \"true\" ]; then\n"
        "  # 拒绝空跑；只接受 backend/tests/test_*.py\n"
        "  if [ -z \"${BACKEND_TARGETS}\" ]; then echo 拒绝空跑; exit 1; fi\n"
        "  if [ ! -f tests/x.py ]; then exit 1; fi\n"
        "  uv run --frozen pytest -q --junitxml=junit/pytest-targeted.xml tests/x.py\n"
        "else\n"
        "  " + suite + "\n"
        "fi"
    )
    entry = {"name": "Run backend suite (parallel + serial) or targeted plan", "run": entry_run}
    if not windows:
        entry["env"] = {
            "BACKEND_TARGETED": DOLLAR + "{{ needs.plan.outputs.backend_targeted }}",
            "BACKEND_TARGETS": DOLLAR + "{{ needs.plan.outputs.backend_targets }}",
        }
    upload_name = "backend-evidence-windows-py3.12" if windows else "backend-evidence-py${{ matrix.python-version }}"
    worker_name = "backend-worker-manifests-windows" if windows else "backend-worker-manifests-py${{ matrix.python-version }}"
    return [
        {
            "name": "Real worker smoke (source)",
            "run": "uv run --frozen python ../scripts/frozen_worker_smoke.py --script src/agent/tool_worker.py",
        },
        entry,
        {
            "name": "Upload staged JUnit evidence",
            "if": "always()",
            "uses": "actions/upload-artifact@v4",
            "with": {
                "name": upload_name,
                "path": "backend/junit/*\n!backend/junit/workers/**",
                "if-no-files-found": "warn",
            },
        },
        {
            "name": "Upload worker manifests on failure",
            "if": "failure()",
            "uses": "actions/upload-artifact@v4",
            "with": {
                "name": worker_name,
                "path": "backend/junit/workers/*.json",
                "if-no-files-found": "warn",
            },
        },
        {
            "name": "Summarize test failures",
            "if": "failure()",
            "run": "python - <<'PY'\nSTAGES = " + repr(list(CI_BACKEND_STAGE_JUNIT_FILES)) + "\nPY",
        },
    ]


def _selftest_suite_step(data, job="backend"):
    """从合成 workflow 里取入口步骤，供「加回去/改坏」的变体断言使用。"""
    for step in data["jobs"][job]["steps"]:
        if CI_BACKEND_SUITE_SCRIPT in str(step.get("run", "")):
            return step
    raise AssertionError("synthetic suite entry step missing for " + job)


def selftest(verbose=False):
    print("== selftest: break each contract, assertions must go red ==")
    import copy

    rep = Report("selftest")
    def _gated_job(flag, extra_steps=None, **extra):
        job = {
            "needs": "plan",
            "if": "needs.plan.outputs." + flag + " == 'true'",
            "steps": [_selftest_checkout_step(), *(extra_steps or [])],
        }
        job.update(extra)
        return job

    flag_by_job = {job: flag for flag, job in CI_PLAN_FLAG_JOBS}
    good_ci = {
        "on": {
            "push": {"branches": list(CI_PUSH_PATTERNS), "tags": list(CI_PUSH_TAG_PATTERNS)},
            "pull_request": None,
            "workflow_dispatch": {"inputs": {name: {"required": True, "type": "string"} for name in CI_DISPATCH_INPUTS}},
        },
        "concurrency": {
            "group": CI_CONCURRENCY_GROUP,
            "cancel-in-progress": CI_CANCEL_IN_PROGRESS,
        },
        "jobs": {name: _gated_job(flag_by_job[name]) for name in CI_REQUIRED_JOBS},
    }
    good_ci["jobs"]["ci-dedup-preflight"] = {
        "steps": [
            {
                "name": "Checkout the dispatched ref",
                "uses": "actions/checkout@v5",
                "if": "github.event_name == 'workflow_dispatch'",
                "with": {"ref": "inputs.ref"},
            },
            {
                "name": "Assert dispatched ref tip equals expected SHA",
                "if": "github.event_name == 'workflow_dispatch'",
                "run": "python scripts/targeted-verify/verify_sha.py --requested X --expected-ref Y",
            },
        ]
    }
    # 合成用例必须与真实 ci.yml 的新形状一致：plan/gate + 每个 job 的 plan flag 条件 +
    # backend 唯一入口（分阶段 JUnit + 注解/上传）+ frontend 三个去重脚本。
    good_ci["jobs"]["backend"].update({
        "runs-on": CI_RUNNER_BACKEND,
        "strategy": {
            "fail-fast": False,
            "matrix": {"python-version": list(CI_MATRIX_BACKEND_PYTHONS)},
        },
    })
    good_ci["jobs"]["backend"]["steps"] = [_selftest_checkout_step(), *_selftest_suite_steps()]
    good_ci["jobs"]["backend-windows"]["runs-on"] = CI_RUNNER_BACKEND_WINDOWS
    good_ci["jobs"]["backend-windows"]["steps"] = [
        _selftest_checkout_step(), *_selftest_suite_steps(windows=True)
    ]
    good_ci["jobs"]["frontend"]["steps"] = [
        _selftest_checkout_step(),
        {"name": "Typecheck", "run": "npm run typecheck\n"},
        {"name": "Tests", "run": "npm test\n"},
        {"name": "Build", "run": "npm run build:ci\n"},
    ]
    good_ci["jobs"][CI_PLAN_JOB] = {
        "runs-on": CI_RUNNER_BACKEND,
        "outputs": {flag: DOLLAR + "{{ steps.plan.outputs." + flag + " }}"
                    for flag in CI_PLAN_FLAGS + CI_PLAN_EXTRA_FLAGS},
        "steps": [
            _selftest_checkout_step(),
            {
                "name": "Compute verification plan",
                "id": "plan",
                "env": {
                    "PLAN_EVENT_NAME": DOLLAR + "{{ github.event_name }}",
                    "PLAN_REF_NAME": DOLLAR + "{{ github.ref_name }}",
                    "PLAN_REF_TYPE": DOLLAR + "{{ github.ref_type }}",
                    "PLAN_BASE_SHA": DOLLAR + "{{ github.event.before }}",
                    "PLAN_HEAD_SHA": DOLLAR + "{{ github.sha }}",
                    "PLAN_FORCED": DOLLAR + "{{ github.event.forced }}",
                },
                "run": ("python " + CI_PLAN_SCRIPT
                        + " --event-name x --ref-name x --ref-type x --base x --head x"
                        + " --forced x --github-output " + DOLLAR + "GITHUB_OUTPUT"),
            },
            {"name": "Classifier unit tests", "run": "python " + CI_PLAN_TEST_SCRIPT},
        ],
    }
    good_ci["jobs"][CI_GATE_JOB] = {
        "runs-on": CI_RUNNER_BACKEND,
        "needs": [CI_PLAN_JOB, "ci-dedup-preflight"] + list(CI_REQUIRED_JOBS),
        "if": "always()",
        "steps": [
            _selftest_checkout_step(),
            {
                "name": "Verify planned jobs actually succeeded",
                "env": {"NEEDS_JSON": DOLLAR + "{{ toJson(needs) }}"},
                "run": "python " + CI_GATE_SCRIPT,
            },
        ],
    }
    text_ci = (
        "python scripts/targeted-verify/verify_workflow_contract.py tested commit dedup key 默认分支 "
        + CI_DISPATCH_CHECKOUT_REF_EXPR
    )

    def run_ci(data, name):
        scoped = Report(name, verbose=verbose)
        check_ci(data, text_ci, scoped)
        return scoped

    def broken_ci(mutator, name):
        data = copy.deepcopy(good_ci)
        mutator(data)
        return run_ci(data, name)

    sub = run_ci(good_ci, "selftest-ci-good")
    rep.check("intact ci.yml passes", not sub.failed(), "; ".join(row[0] for row in sub.failed()))
    scoped = broken_ci(lambda data: data.pop("concurrency"), "selftest-ci-no-concurrency")
    rep.check("removing concurrency must fail", any("concurrency" in row[0] for row in scoped.failed()))

    def wrong_group(data):
        data["concurrency"] = {"group": "ci-" + DOLLAR + "{{ github.ref }}", "cancel-in-progress": True}

    scoped = broken_ci(wrong_group, "selftest-ci-wrong-group")
    rep.check(
        "keying concurrency on github.ref must fail",
        any("concurrency 键包含 PR 号" in row[0] for row in scoped.failed()),
    )

    def legacy_sha_group(data):
        data["concurrency"] = {
            "group": "ci-" + DOLLAR + "{{ github.workflow }}-" + DOLLAR
                     + "{{ github.event.pull_request.head.sha || github.sha }}",
            "cancel-in-progress": CI_CANCEL_IN_PROGRESS,
        }

    scoped = broken_ci(legacy_sha_group, "selftest-ci-legacy-sha-group")
    rep.check(
        "the legacy SHA-keyed concurrency group must fail (PR/push 不共享、按身份分组)",
        any("concurrency 键包含 PR 号" in row[0] for row in scoped.failed()),
    )

    def cancel_hardcoded_true(data):
        data["concurrency"]["cancel-in-progress"] = True

    scoped = broken_ci(cancel_hardcoded_true, "selftest-ci-cancel-true")
    rep.check(
        "hardcoded cancel-in-progress=true must fail (main/release/tag/dispatch 不得被取消)",
        any("cancel-in-progress 是表达式" in row[0] for row in scoped.failed()),
    )

    def drop_tags(data):
        data["on"]["push"].pop("tags", None)

    scoped = broken_ci(drop_tags, "selftest-ci-no-tags")
    rep.check(
        "dropping tag trigger must fail (tag push 必须 full)",
        any("tag allowlist" in row[0] for row in scoped.failed()),
    )

    def drop_plan(data):
        data["jobs"].pop(CI_PLAN_JOB, None)

    scoped = broken_ci(drop_plan, "selftest-ci-no-plan")
    rep.check(
        "dropping the plan job must fail",
        any("plan job 存在" in row[0] for row in scoped.failed()),
    )

    def drop_plan_output(data):
        data["jobs"][CI_PLAN_JOB]["outputs"].pop("frontend", None)

    scoped = broken_ci(drop_plan_output, "selftest-ci-plan-output")
    rep.check(
        "dropping a plan output flag must fail",
        any("plan: 输出 flag frontend" in row[0] for row in scoped.failed()),
    )

    def plan_conditional(data):
        data["jobs"][CI_PLAN_JOB]["if"] = "github.event_name == 'push'"

    scoped = broken_ci(plan_conditional, "selftest-ci-plan-conditional")
    rep.check(
        "a conditional plan job must fail",
        any("plan: 总是运行" in row[0] for row in scoped.failed()),
    )

    def drop_plan_tests(data):
        data["jobs"][CI_PLAN_JOB]["steps"] = [
            step for step in data["jobs"][CI_PLAN_JOB]["steps"]
            if CI_PLAN_TEST_SCRIPT not in str(step.get("run", ""))
        ]

    scoped = broken_ci(drop_plan_tests, "selftest-ci-plan-no-tests")
    rep.check(
        "dropping the classifier unit tests must fail",
        any("每次运行分类器单测" in row[0] for row in scoped.failed()),
    )

    def plan_drops_event_env(data):
        data["jobs"][CI_PLAN_JOB]["steps"][1]["env"].pop("PLAN_BASE_SHA", None)

    scoped = broken_ci(plan_drops_event_env, "selftest-ci-plan-env")
    rep.check(
        "not passing github.event.before to the classifier must fail",
        any("PLAN_BASE_SHA" in row[0] for row in scoped.failed()),
    )

    def drop_job_if(data):
        data["jobs"]["frontend"].pop("if", None)

    scoped = broken_ci(drop_job_if, "selftest-ci-no-job-if")
    rep.check(
        "removing a job's plan gate must fail",
        any("job 条件必须由 plan flag 控制" in row[0] for row in scoped.failed()),
    )

    def wrong_job_flag(data):
        data["jobs"]["frontend"]["if"] = "needs.plan.outputs.backend == 'true'"

    scoped = broken_ci(wrong_job_flag, "selftest-ci-wrong-job-flag")
    rep.check(
        "gating a job on the wrong plan flag must fail",
        any("job 条件必须由 plan flag 控制" in row[0] for row in scoped.failed()),
    )

    def event_condition_job(data):
        data["jobs"]["backend"]["if"] = "github.event_name == 'push'"

    scoped = broken_ci(event_condition_job, "selftest-ci-event-condition-job")
    rep.check(
        "an event-based job condition must fail (dispatch/main/tag/release 必须真跑)",
        any("job 条件必须由 plan flag 控制" in row[0] for row in scoped.failed()),
    )

    def drop_gate(data):
        data["jobs"].pop(CI_GATE_JOB, None)

    scoped = broken_ci(drop_gate, "selftest-ci-no-gate")
    rep.check(
        "dropping ci-gate must fail",
        any("ci-gate job 存在" in row[0] for row in scoped.failed()),
    )

    def gate_not_always(data):
        data["jobs"][CI_GATE_JOB]["if"] = "success()"

    scoped = broken_ci(gate_not_always, "selftest-ci-gate-not-always")
    rep.check(
        "ci-gate without if: always() must fail",
        any("ci-gate: if: always()" in row[0] for row in scoped.failed()),
    )

    def gate_no_needs_json(data):
        data["jobs"][CI_GATE_JOB]["steps"][1]["env"].clear()

    scoped = broken_ci(gate_no_needs_json, "selftest-ci-gate-no-needs-json")
    rep.check(
        "ci-gate without toJson(needs) must fail",
        any("传入 toJson(needs)" in row[0] for row in scoped.failed()),
    )

    def gate_missing_needs(data):
        data["jobs"][CI_GATE_JOB]["needs"].remove("backend")

    scoped = broken_ci(gate_missing_needs, "selftest-ci-gate-missing-needs")
    rep.check(
        "ci-gate missing a required matrix job in needs must fail",
        any("ci-gate: needs 覆盖" in row[0] for row in scoped.failed()),
    )

    def frontend_full_build(data):
        for step in data["jobs"]["frontend"]["steps"]:
            if step.get("name") == "Build":
                step["run"] = "npm run build\n"

    scoped = broken_ci(frontend_full_build, "selftest-ci-frontend-duplicate-typecheck")
    rep.check(
        "Build falling back to 'npm run build' must fail (vue-tsc would run twice)",
        any("Build 不再调用完整 npm run build" in row[0] for row in scoped.failed()),
    )

    def frontend_npx_typecheck(data):
        for step in data["jobs"]["frontend"]["steps"]:
            if step.get("name") == "Typecheck":
                step["run"] = "npx vue-tsc --noEmit\n"

    scoped = broken_ci(frontend_npx_typecheck, "selftest-ci-frontend-npx-typecheck")
    rep.check(
        "Typecheck bypassing npm run typecheck must fail",
        any("Typecheck 用 npm run typecheck" in row[0] for row in scoped.failed()),
    )

    def upload_xml_only(data):
        for step in data["jobs"]["backend"]["steps"]:
            if str(step.get("uses", "")).startswith("actions/upload-artifact@"):
                step["with"]["path"] = "backend/junit/*.xml"

    scoped = broken_ci(upload_xml_only, "selftest-ci-upload-xml-only")
    rep.check(
        "uploading only junit/*.xml must fail (non-XML stats evidence lost)",
        any("上传路径覆盖 junit 目录下所有证据" in row[0] for row in scoped.failed()),
    )

    # 前端脚本契约自身可红：把 build 改成仅 vite build 必须失败。
    package = json.loads((ROOT / "frontend" / "package.json").read_text(encoding="utf-8"))
    probe = Report("selftest-frontend-scripts-good", verbose=verbose)
    check_frontend_scripts(probe, package=package)
    rep.check("frontend package scripts contract passes", not probe.failed(),
              "; ".join(row[0] for row in probe.failed()))
    broken_package = copy.deepcopy(package)
    broken_package["scripts"]["build"] = "vite build"
    probe = Report("selftest-frontend-scripts-bad", verbose=verbose)
    check_frontend_scripts(probe, package=broken_package)
    rep.check("build dropping vue-tsc must fail", any("build 脚本" in row[0] for row in probe.failed()))
    tauri_config = json.loads(
        (ROOT / "frontend" / "src-tauri" / "tauri.conf.json").read_text(encoding="utf-8")
    )
    broken_tauri = copy.deepcopy(tauri_config)
    broken_tauri["build"]["beforeBuildCommand"] = "npm run build:ci"
    probe = Report("selftest-tauri-config-bad", verbose=verbose)
    check_frontend_scripts(probe, package=package, tauri_config=broken_tauri)
    rep.check(
        "Tauri beforeBuildCommand switching to build:ci must fail",
        any("beforeBuildCommand" in row[0] for row in probe.failed()),
    )

    # 分类策略断言自身可红：always-full / never-full 的实现都必须让契约失败。
    always_full = lambda paths, **kw: {flag: True for flag in CI_PLAN_FLAGS} | {"reasons": ["always"]}
    probe = Report("selftest-plan-policy-full", verbose=verbose)
    check_plan_policy(probe, classifier=always_full)
    rep.check(
        "an always-full classifier must fail downgrade checks",
        any("安全降级" in row[0] for row in probe.failed()),
    )
    never_full = lambda paths, **kw: (
        {flag: False for flag in CI_PLAN_FLAGS} | {"docs": True, "reasons": ["never"]}
    )
    probe = Report("selftest-plan-policy-never", verbose=verbose)
    check_plan_policy(probe, classifier=never_full)
    rep.check(
        "a never-full classifier must fail full-fallback checks",
        any("full 回退" in row[0] for row in probe.failed()),
    )
    never_full_names = [row[0] for row in probe.failed()]
    rep.check(
        "a docs-only classifier must fail for referenced docs "
        "(docs/r9-contracts.md, docs/interactive-mode-contract.md)",
        any("docs/r9-contracts.md" in name for name in never_full_names)
        and any("docs/interactive-mode-contract.md" in name for name in never_full_names),
        "failed=" + repr(never_full_names[:8]),
    )
    rep.check(
        "referenced docs regression list is non-empty and disjoint from SAFE_DOC_PATHS",
        bool(ci_plan.REFERENCED_DOC_PATHS)
        and not (ci_plan.REFERENCED_DOC_PATHS & ci_plan.SAFE_DOC_PATHS),
        "referenced=" + repr(len(ci_plan.REFERENCED_DOC_PATHS)),
    )

    def tier_without_cross_language(paths, **kw):
        """模拟「忘记联动跨语言测试」的错误分类器：frontend-only / rust-only 不拉对侧 job。"""
        flags = {flag: False for flag in CI_PLAN_FLAGS}
        joined = " ".join(str(p) for p in paths)
        if "frontend/src-tauri/src/" in joined:
            flags["rust"] = True
            flags["rust_windows"] = True
        elif "frontend/src/" in joined:
            flags["frontend"] = True
        elif paths and all(str(p) in ci_plan.SAFE_DOC_PATHS for p in paths):
            flags["docs"] = True
        else:
            for flag in CI_PLAN_FLAGS:
                if flag != "reasons":
                    flags[flag] = True
        flags["reasons"] = ["simulated without cross-language linkage"]
        return flags

    probe = Report("selftest-plan-policy-cross-language", verbose=verbose)
    check_plan_policy(probe, classifier=tier_without_cross_language)
    cross_language_names = [row[0] for row in probe.failed()]
    rep.check(
        "frontend-only classifier missing backend must fail",
        any("仅 frontend/src 必须 frontend + backend" in name for name in cross_language_names),
        "failed=" + repr(cross_language_names[:8]),
    )
    rep.check(
        "rust-only classifier missing frontend must fail",
        any("仅 Rust 源码必须 rust + rust_windows + frontend" in name for name in cross_language_names),
        "failed=" + repr(cross_language_names[:8]),
    )

    def narrow_push(data):
        data["on"]["push"]["branches"] = ["main"]

    scoped = broken_ci(narrow_push, "selftest-ci-narrow-push")
    rep.check("narrowing push to main must fail", any("push allowlist" in row[0] for row in scoped.failed()))

    def exclude_main(data):
        data["on"]["push"]["branches"] = ["**", "!main"]

    scoped = broken_ci(exclude_main, "selftest-ci-main-excluded")
    rep.check("excluding main from push must fail", any("push 仍触发完整矩阵 main" in row[0] for row in scoped.failed()))

    def drop_round_exclusions(data):
        data["on"]["push"]["branches"] = ["**"]

    scoped = broken_ci(drop_round_exclusions, "selftest-ci-no-round-exclusion")
    rep.check("dropping the round-branch exclusions must fail", any("本轮工作分支不自动跑矩阵" in row[0] for row in scoped.failed()))

    def exclude_integration_branch(data):
        data["on"]["push"]["branches"] = ["**", "!fix/post-merge-*"]

    scoped = broken_ci(exclude_integration_branch, "selftest-ci-integration-excluded")
    rep.check("excluding the round integration branch must fail", any(
        "push 仍触发完整矩阵 fix/post-merge-integration-cleanup-20261025" in row[0] for row in scoped.failed()
    ))

    def drop_expected_sha(data):
        data["on"]["workflow_dispatch"]["inputs"].pop("expected_sha", None)

    scoped = broken_ci(drop_expected_sha, "selftest-ci-dispatch-inputs")
    rep.check("dropping expected_sha input must fail", any("expected_sha" in row[0] for row in scoped.failed()))

    def drop_dispatch_assert(data):
        data["jobs"]["ci-dedup-preflight"] = {
            "steps": [
                {
                    "name": "Checkout the dispatched ref",
                    "uses": "actions/checkout@v5",
                    "if": "github.event_name == 'workflow_dispatch'",
                    "with": {"ref": "inputs.ref"},
                }
            ]
        }

    scoped = broken_ci(drop_dispatch_assert, "selftest-ci-dispatch-assert")
    rep.check("dropping the dispatch SHA assertion must fail", any("verify_sha.py" in row[0] for row in scoped.failed()))

    def add_job_if(data):
        data["jobs"]["backend"] = {"steps": [], "if": "github.event_name == 'push'"}

    scoped = broken_ci(add_job_if, "selftest-ci-conditional-job")
    rep.check(
        "conditionally skipping a matrix job must fail",
        any("job 条件必须由 plan flag 控制" in row[0] for row in scoped.failed()),
    )

    def job_default_checkout(data):
        data["jobs"]["backend"]["steps"] = [{"uses": "actions/checkout@v5"}]

    scoped = broken_ci(job_default_checkout, "selftest-ci-job-default-checkout")
    rep.check(
        "a test job with default checkout must fail",
        any("dispatch 时 checkout 按 expected_sha" in row[0] for row in scoped.failed()),
    )

    def job_tip_ref_checkout(data):
        data["jobs"]["frontend"]["steps"] = [
            {"uses": "actions/checkout@v5", "with": {"ref": DOLLAR + "{{ inputs.ref }}"}}
        ]

    scoped = broken_ci(job_tip_ref_checkout, "selftest-ci-job-tip-ref")
    rep.check(
        "a test job checking out inputs.ref must fail",
        any("dispatch 时 checkout 按 expected_sha" in row[0] for row in scoped.failed()),
    )

    def job_conditional_checkout(data):
        data["jobs"]["rust"]["steps"] = [
            {
                "uses": "actions/checkout@v5",
                "if": "github.event_name == 'workflow_dispatch'",
                "with": {"ref": DOLLAR + "{{ " + CI_DISPATCH_CHECKOUT_REF_EXPR + " }}"},
            }
        ]

    scoped = broken_ci(job_conditional_checkout, "selftest-ci-job-conditional-checkout")
    rep.check(
        "conditionally skipping checkout on push/PR must fail",
        any("push/PR 回退 github.sha" in row[0] for row in scoped.failed()),
    )

    def job_missing_checkout(data):
        data["jobs"]["docs"]["steps"] = []

    scoped = broken_ci(job_missing_checkout, "selftest-ci-job-no-checkout")
    rep.check(
        "a test job without checkout must fail",
        any("有且只有一个测试 checkout" in row[0] for row in scoped.failed()),
    )

    # ── 测试提速（F）：下面每个变体都必须让「CI 无重复执行 + 分阶段证据」断言变红 ──
    def readd_duplicate_worker_step(data):
        data["jobs"]["backend"]["steps"].append(
            {
                "name": "Fake worker protocol tests (Linux)",
                "run": "uv run --frozen pytest -q tests/test_sandbox_worker.py tests/test_tool_worker.py",
            }
        )

    scoped = broken_ci(readd_duplicate_worker_step, "selftest-ci-duplicate-worker")
    rep.check(
        "re-adding the separately-run worker tests must fail (same set would run twice)",
        any("无重复覆盖" in row[0] for row in scoped.failed()),
    )

    def drop_junit_dir(data):
        _selftest_suite_step(data)["run"] = (
            "uv run --frozen python ../scripts/run_backend_suite.py --workers 4"
        )

    scoped = broken_ci(drop_junit_dir, "selftest-ci-no-junit-dir")
    rep.check(
        "dropping --junit-dir must fail (staged evidence would be lost)",
        any("分阶段 JUnit 落盘" in row[0] for row in scoped.failed()),
    )

    def drop_workers(data):
        _selftest_suite_step(data)["run"] = (
            "uv run --frozen python ../scripts/run_backend_suite.py --junit-dir junit"
        )

    scoped = broken_ci(drop_workers, "selftest-ci-no-workers")
    rep.check(
        "dropping the controlled --workers must fail",
        any("受控 --workers" in row[0] for row in scoped.failed()),
    )

    def conditional_entry(data):
        _selftest_suite_step(data)["if"] = "github.event_name == 'push'"

    scoped = broken_ci(conditional_entry, "selftest-ci-conditional-entry")
    rep.check(
        "conditionally skipping the suite entry must fail",
        any("入口步骤不按事件/条件跳过" in row[0] for row in scoped.failed()),
    )

    def windows_without_marker(data):
        _selftest_suite_step(data, "backend-windows")["run"] = (
            "uv run --frozen python ../scripts/run_backend_suite.py --workers 4 --junit-dir junit"
        )

    scoped = broken_ci(windows_without_marker, "selftest-ci-windows-no-marker")
    rep.check(
        "windows job without the requires_docker marker must fail",
        any("not requires_docker" in row[0] for row in scoped.failed()),
    )

    def add_single_junit_addopts(data):
        _selftest_suite_step(data)["env"] = {"PYTEST_ADDOPTS": "--junitxml=pytest-results.xml"}

    scoped = broken_ci(add_single_junit_addopts, "selftest-ci-single-junitxml")
    rep.check(
        "re-adding a single pytest-results.xml must fail (stage evidence overwritten)",
        any("PYTEST_ADDOPTS" in row[0] for row in scoped.failed()),
    )

    def drop_stage_annotation(data):
        for step in data["jobs"]["backend"]["steps"]:
            if "Summarize" in str(step.get("name", "")):
                step["run"] = "python - <<'PY'\nimport glob\nprint(glob.glob('pytest-results.xml'))\nPY"
                step.pop("if", None)

    scoped = broken_ci(drop_stage_annotation, "selftest-ci-annotation-one-stage")
    rep.check(
        "a failure summary that only reads one stage JUnit must fail",
        any("失败注解读取两个阶段" in row[0] for row in scoped.failed()),
    )

    def drop_upload(data):
        data["jobs"]["backend"]["steps"] = [
            step for step in data["jobs"]["backend"]["steps"]
            if not str(step.get("uses", "")).startswith("actions/upload-artifact@")
        ]

    scoped = broken_ci(drop_upload, "selftest-ci-no-junit-upload")
    rep.check(
        "dropping the staged JUnit upload must fail",
        any("上传分阶段 JUnit 证据" in row[0] for row in scoped.failed()),
    )

    def shrink_matrix(data):
        data["jobs"]["backend"]["strategy"]["matrix"]["python-version"] = ["3.11"]

    scoped = broken_ci(shrink_matrix, "selftest-ci-shrunk-matrix")
    rep.check(
        "shrinking the backend python matrix must fail (dedup must not cut coverage)",
        any("矩阵仍覆盖" in row[0] for row in scoped.failed()),
    )

    def drop_source_smoke(data):
        data["jobs"]["backend"]["steps"] = [
            step for step in data["jobs"]["backend"]["steps"]
            if CI_BACKEND_SMOKE_SCRIPT not in str(step.get("run", ""))
        ]

    scoped = broken_ci(drop_source_smoke, "selftest-ci-no-source-smoke")
    rep.check(
        "dropping the non-pytest frozen-worker smoke must fail",
        any("保留 frozen worker 源码冒烟" in row[0] for row in scoped.failed()),
    )

    def windows_runner_changed(data):
        data["jobs"]["backend-windows"]["runs-on"] = "ubuntu-24.04"

    scoped = broken_ci(windows_runner_changed, "selftest-ci-windows-runner")
    rep.check(
        "moving the windows job to Linux must fail (platform coverage lost)",
        any("仍跑 Windows runner" in row[0] for row in scoped.failed()),
    )

    scoped = Report("selftest-scenarios-good", verbose=verbose)
    check_scenarios(good_ci, scoped)
    rep.check("intact scenario table passes", not scoped.failed(), "; ".join(row[0] for row in scoped.failed()))

    scenario_broken = copy.deepcopy(good_ci)
    scenario_broken["on"]["push"]["branches"] = ["**", "!main"]
    scoped = Report("selftest-scenarios-bad", verbose=verbose)
    check_scenarios(scenario_broken, scoped)
    rep.check("scenario table catches an excluded main branch", bool(scoped.failed()))

    scenario_no_tags = copy.deepcopy(good_ci)
    scenario_no_tags["on"]["push"].pop("tags", None)
    scoped = Report("selftest-scenarios-no-tags", verbose=verbose)
    check_scenarios(scenario_no_tags, scoped)
    rep.check("scenario table catches a missing tag trigger", bool(scoped.failed()))

    scenario_cancel = copy.deepcopy(good_ci)
    scenario_cancel["concurrency"]["cancel-in-progress"] = True
    scoped = Report("selftest-scenarios-cancel", verbose=verbose)
    check_scenarios(scenario_cancel, scoped)
    rep.check(
        "hardcoded cancel-in-progress=true must fail the scenario table "
        "(main/release/tag/dispatch 不得被取消)",
        bool(scoped.failed()),
    )

    old_case_sensitive_group = (
        "ci-" + DOLLAR + "{{ github.workflow }}-" + DOLLAR
        + "{{ github.event_name == 'pull_request' && format('pr-{0}', github.event.pull_request.number) "
        + "|| github.event_name == 'workflow_dispatch' && format('dispatch-{0}', inputs.expected_sha) "
        + "|| github.event_name == 'push' && github.ref_type == 'branch' && github.ref_name != 'main' "
        + "&& !startsWith(github.ref_name, 'release/') && !startsWith(github.ref_name, 'release-') "
        + "&& !startsWith(github.ref_name, 'releases/') && format('branch-{0}', github.ref_name) "
        + "|| format('ref-{0}-{1}-{2}', github.ref_type, github.ref_name, github.sha) }}"
    )
    old_case_sensitive_cancel = (
        "${{ github.event_name == 'pull_request' || (github.event_name == 'push' && "
        "github.ref_type == 'branch' && github.ref_name != 'main' && "
        "!startsWith(github.ref_name, 'release/') && !startsWith(github.ref_name, 'release-') && "
        "!startsWith(github.ref_name, 'releases/')) }}"
    )
    scenario_case = copy.deepcopy(good_ci)
    scenario_case["concurrency"]["group"] = old_case_sensitive_group
    scenario_case["concurrency"]["cancel-in-progress"] = old_case_sensitive_cancel
    scoped = Report("selftest-scenarios-release-case", verbose=verbose)
    check_scenarios(scenario_case, scoped)
    rep.check(
        "old case-sensitive release exclusion must fail the scenario table "
        "(Release*/RELEASE*/releases-* 必须受保护)",
        bool(scoped.failed()),
    )
    scenario_group_case = copy.deepcopy(good_ci)
    scenario_group_case["concurrency"]["group"] = old_case_sensitive_group
    scoped = Report("selftest-scenarios-release-group-case", verbose=verbose)
    check_scenarios(scenario_group_case, scoped)
    rep.check(
        "old case-sensitive group protection must fail the scenario table "
        "(release 分支必须按 ref+SHA 分组，不互相取消排队运行)",
        bool(scoped.failed()),
    )

    scenario_sha_group = copy.deepcopy(good_ci)
    scenario_sha_group["concurrency"]["group"] = (
        "ci-" + DOLLAR + "{{ github.workflow }}-" + DOLLAR
        + "{{ github.event.pull_request.head.sha || github.sha }}"
    )
    scoped = Report("selftest-scenarios-sha-group", verbose=verbose)
    check_scenarios(scenario_sha_group, scoped)
    rep.check(
        "the legacy SHA-keyed group must fail the scenario table "
        "(PR/push 不能共享、按分支/PR 取消)",
        bool(scoped.failed()),
    )

    scenario_missing_plan = copy.deepcopy(good_ci)
    scenario_missing_plan["jobs"].pop(CI_PLAN_JOB, None)
    scoped = Report("selftest-scenarios-no-plan", verbose=verbose)
    check_ci(scenario_missing_plan, text_ci, scoped)
    rep.check("ci contract catches a missing plan job", any("plan job 存在" in row[0] for row in scoped.failed()))

    scoped = Report("selftest-gate-good", verbose=verbose)
    check_gate_script(scoped)
    rep.check("gate script checks pass on the real script", not scoped.failed(),
              "; ".join(row[0] for row in scoped.failed()))

    good_inputs = {name: {"required": True, "default": "x"} for name in TARGETED_REQUIRED_INPUTS}
    good_inputs["targets"] = {"type": "choice", "options": list(TARGETED_REQUIRED_CHOICES)}
    good_targeted = {
        "on": {"workflow_dispatch": {"inputs": good_inputs}},
        "concurrency": {"group": "targeted-verify-" + DOLLAR + "{ github.ref }"},
        "permissions": {"contents": "read"},
        "jobs": {
            "verify-sha": {"steps": [{"run": "python scripts/targeted-verify/verify_sha.py --requested x --actual y --actual-from arg"}]},
            "backend": {
                "steps": [
                    {"uses": "actions/checkout@v5"},
                    {"run": "python scripts/targeted-verify/verify_sha.py --requested x --actual y --actual-from arg --expected-ref refs/heads/main"},
                    {"run": "uv run --frozen pytest $env:PYTEST_NODE_IDS -k $env:PYTEST_K"},
                    {"run": "if (no PYTEST_NODE_IDS and no PYTEST_K) { 拒绝跑整套 }"},
                ]
            },
            "frontend": {
                "steps": [
                    {"uses": "actions/checkout@v5"},
                    {"run": "python scripts/targeted-verify/verify_sha.py --requested x --actual y --actual-from arg"},
                    {"run": "npx vitest run $env:VITEST_FILES --testNamePattern $env:VITEST_NAME"},
                ]
            },
            "summary": {"steps": [{"run": "echo SKIPPED; echo no runnable checks"}]},
        },
    }
    text_targeted = _SELFTEST_TARGETED_TEXT
    sub = Report("selftest-targeted-good", verbose=verbose)
    check_targeted(good_targeted, text_targeted, sub, action_text=_SELFTEST_ACTION_TEXT)
    rep.check("intact targeted-verify.yml passes", not sub.failed(), "; ".join(r[0] for r in sub.failed()))

    broken_inputs = dict(good_inputs)
    broken_inputs.pop("sha")
    broken_targeted = {
        "on": {"workflow_dispatch": {"inputs": broken_inputs}},
        "concurrency": good_targeted["concurrency"],
        "permissions": {"contents": "read"},
        "jobs": {
            "verify-sha": {"steps": [{"run": "echo no verification"}]},
            # 故意保留 checkout、去掉 SHA 核验：这正是「旧 CI 重跑旧提交」的形状。
            "backend": {
                "steps": [
                    {"uses": "actions/checkout@v5"},
                    {"run": "npx vue-tsc --noEmit"},
                    {"run": "pytest $env:PYTEST_NODE_IDS -k $env:PYTEST_K"},
                    {"run": "if (no PYTEST_NODE_IDS and no PYTEST_K) { 拒绝跑整套 }"},
                ]
            },
            "summary": {"steps": [{"run": "echo SKIPPED; echo no runnable checks"}]},
        },
    }
    sub = Report("selftest-targeted-broken", verbose=verbose)
    check_targeted(broken_targeted, text_targeted, sub, action_text=_SELFTEST_ACTION_TEXT)
    rep.check("dropping the sha input must fail", any("sha input" in row[0] for row in sub.failed()))
    rep.check("dropping the SHA assertion must fail", any("asserts actual SHA" in row[0] for row in sub.failed()))

    for row in rep.failed():
        print("  [OUTER FAIL] " + row[0] + ("  -- " + row[2] if row[2] else ""))
    print("  -> selftest: " + str(len(rep.rows)) + " checks, " + str(len(rep.failed())) + " failed")
    return 1 if rep.failed() else 0


def main(argv=None):
    parser = argparse.ArgumentParser(description="parse workflow yaml and assert trigger/verify/filter contract")
    parser.add_argument("--selftest", action="store_true", help="prove the assertions can go red")
    parser.add_argument("--scenarios", action="store_true", help="只打印触发场景表（仍按真实规则判定，失败退出 1）")
    parser.add_argument("--verbose", action="store_true", help="print every failed assertion inside selftest")
    args = parser.parse_args(argv)

    if args.selftest:
        return selftest(verbose=args.verbose)

    if not CI_FILE.exists() or not TARGETED_FILE.exists():
        print("::error title=workflow contract::missing ci.yml or targeted-verify.yml")
        return 1

    ci = load_workflow(CI_FILE)
    targeted = load_workflow(TARGETED_FILE)

    if args.scenarios:
        return 0 if print_scenarios(ci) else 1

    rep = Report("workflow contract")
    print("parsed: " + str(CI_FILE.relative_to(ROOT)) + " / " + str(TARGETED_FILE.relative_to(ROOT)))
    check_ci(ci, workflow_text(ci) + CI_FILE.read_text(encoding="utf-8"), rep)
    check_frontend_scripts(rep)
    check_targeted(targeted, workflow_text(targeted) + TARGETED_FILE.read_text(encoding="utf-8"), rep)
    check_scenarios(ci, rep)
    check_no_skip_ci(rep)
    print_scenarios(ci)
    return rep.render()


if __name__ == "__main__":
    sys.exit(main())
