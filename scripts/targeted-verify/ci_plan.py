"""CI 分级验证计划：按事件/分支/变更路径决定需要真实执行的 job。

安全优先：只有在「普通非 main、非 release 分支的单提交 push」且变更路径能
无歧义归入单一低风险类别时才降级；其余一律 full（所有 job 真跑）。
降级仍保留跨语言联动：
  * 仅 frontend/src/** → frontend + backend 定向（只跑静态确认读取前端源码的跨语言测试）；
  * 仅 frontend/src-tauri/src/**/*.rs → rust + rust_windows + frontend（前端测试读取 Rust 源码）；
  * 白名单顶层纯文档 → 仅 docs；
  * 已审计的纯逻辑 backend 模块 → 对应单个测试文件（Linux py3.11/3.12，Windows 不跑）；
  * 该测试文件自身变更 → 只跑该文件；
  * 其余 backend/**、CI/脚本/依赖/迁移/共享设施 → full。

纯函数 classify_changes() 可单测；CLI 入口只在 plan job 里读取 git 事实后调用它。
脚本仅用标准库。
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path

PLAN_FLAGS = ("docs", "backend", "frontend", "rust", "rust_windows", "windows", "install", "frozen", "full")
# 非 job 开关：backend 是否走定向测试（backend_targets 列出仓库相对测试路径，空格分隔）。
PLAN_EXTRA_FLAGS = ("backend_targeted", "backend_targets")
ZERO_SHA = "0" * 40

# 已确认不会被 backend/frontend 测试或生产代码在运行期读取的顶层文档（显式白名单）。
# 风险文档（SETUP/architecture/QIO-Terminology/frontend-*/status/releases/history/acc 等）
# 以及任何子目录文档、新增未知文档都不在此列 -> 一律 full。
# 已确认不会被 backend/frontend 测试、生产代码或 scripts 在运行期读取/字符串引用的顶层文档
# （显式白名单；由 D:\qio-dev\_test-ci-evidence\check_safe_docs.py 静态扫描确认无引用）。
# 风险文档（SETUP/architecture/QIO-Terminology/frontend-*/status/releases/history/acc 等）、
# 被代码/测试/脚本引用的文档（见 REFERENCED_DOC_PATHS）、任何子目录文档与新增未知文档
# 都不在此列 -> 一律 full。
SAFE_DOC_PATHS = frozenset((
    "docs/ask-user-delivery-20261212.md",
    "docs/conversation-page-030-round-20261109.md",
    "docs/conversation-page-v2-merge-notes.md",
    "docs/e2e-qualification-agent-g.md",
    "docs/engineering-debt-f.md",
    "docs/global-scroll-coverage.md",
    "docs/global-scroll-merge-prep.md",
    "docs/integration-3way-20261025.md",
    "docs/integration-round-20261011.md",
    "docs/interactive-closure-followup-contract.md",
    "docs/interactive-closure-followup-report.md",
    "docs/interactive-content-protection-report.md",
    "docs/interactive-content-protection-verify.md",
    "docs/interactive-draft-races-baseline-failures.md",
    "docs/interactive-draft-races-report.md",
    "docs/interactive-draft-recovery-baseline-failures.md",
    "docs/interactive-draft-recovery-report.md",
    "docs/interactive-draft-recovery-verify.md",
    "docs/interactive-final-closure-report.md",
    "docs/interactive-frontend-verify.md",
    "docs/interactive-markdown-layout-merge-prep.md",
    "docs/interactive-real-model-report.md",
    "docs/interactive-real-model-review.md",
    "docs/interactive-state-recovery-report.md",
    "docs/interactive-ui-a-report.md",
    "docs/interactive-ui-refinement-report.md",
    "docs/interactive-ui-verify-integrated.md",
    "docs/interactive-ui-verify.md",
    "docs/interactive-vision-contract.md",
    "docs/interrupted-turn-recovery-agent-b.md",
    "docs/memory-planet-redesign-20261027.md",
    "docs/planet-032-20261113.md",
    "docs/post-merge-followups-20261026.md",
    "docs/post-merge-integration-cleanup-20261025.md",
    "docs/pr8-windows-acceptance-20261205.md",
    "docs/qio-038-live-audit-delivery.md",
    "docs/qio-window-frame-integration-032.md",
    "docs/qio036-port-cards-20261204.md",
    "docs/qio036-port-uninstall-20261204.md",
    "docs/qio036-uninstall-confirm-20261205.md",
    "docs/qio036-visual-verification.md",
    "docs/r29-delivery-20261207.md",
    "docs/r29-fix-20261207.md",
    "docs/r9-acceptance-matrix.md",
    "docs/r9-merge-notes.md",
    "docs/r9f-acceptance-matrix.md",
    "docs/r9f-merge-notes.md",
    "docs/r9g-merge-notes.md",
    "docs/r9h-merge-notes.md",
    "docs/r9h10-merge-notes.md",
    "docs/r9h10-root-causes.md",
    "docs/r9h11-contract.md",
    "docs/r9h11-merge-notes.md",
    "docs/r9h11-root-causes.md",
    "docs/r9h12-contract.md",
    "docs/r9h12-merge-notes.md",
    "docs/r9h12-root-causes.md",
    "docs/r9h13-contract.md",
    "docs/r9h13-report.md",
    "docs/r9h13-root-causes.md",
    "docs/r9h2-contracts.md",
    "docs/r9h2-merge-notes.md",
    "docs/r9h3-contracts.md",
    "docs/r9h3-merge-notes.md",
    "docs/r9h4-contracts.md",
    "docs/r9h4-merge-notes.md",
    "docs/r9h5-contracts.md",
    "docs/r9h5-merge-notes.md",
    "docs/r9h6-merge-notes.md",
    "docs/r9h7-merge-notes.md",
    "docs/r9h8-merge-notes.md",
    "docs/r9h8-root-causes.md",
    "docs/r9h9-merge-notes.md",
    "docs/r9h9-root-causes.md",
    "docs/radius-flattening-inventory-20261027.md",
    "docs/settings-acceptance-matrix.md",
    "docs/settings-redesign-delivery-20261028.md",
    "docs/settings-visual-fix-20261028.md",
    "docs/terminology-delivery-20261212.md",
    "docs/test-duplication-audit-20261110.md",
    "docs/topic-application-20261110.md",
    "docs/topic-application-p1r-contract-20261110.md",
    "docs/topic-review-20261110.md",
    "docs/topic-review-r1r4-20261111.md",
    "docs/topic-unify-20261111.md",
    "docs/topic-unify-r17-20261111.md",
    "docs/topic-unify-r18-20261111.md",
    "docs/topic-unify-r19-20261111.md",
    "docs/trace-timing-ui.md",
    "docs/ui-feedback-followup-20261027.md",
    "docs/ui-feedback-unification-20261026.md",
    "docs/verification-acc-phase1.md",
    "docs/verification-acc-phase2.md",
    "docs/verification-audit-phase1.md",
    "docs/verification-d-phase1.md",
    "docs/verification-final-boundaries-phase1.md",
    "docs/verification-final-boundaries-phase2.md",
    "docs/verification-r4-phase1.md",
    "docs/verification-r4-phase2.md",
    "docs/verification-r5-phase2.md",
    "docs/verification-r6-phase2.md",
    "docs/verification-r7-phase2.md",
    "docs/verification-r8-phase2.md",
    "docs/verify-ledger-integration-20261011.md",
    "docs/window-audit-report.md",
))

# 已被 backend/tests、backend/src、frontend/src、scripts 中字符串引用（可能被测试/脚本读取）
# 的顶层文档：禁止加入 SAFE_DOC_PATHS，分类必须返回 full。单测/契约用它做回归断言。
REFERENCED_DOC_PATHS = frozenset((
    "docs/ask-user-contract-20261212.md",
    "docs/conversation-page-contract-20261022.md",
    "docs/e2e-install-2026-10-02.md",
    "docs/final-closure-acceptance-matrix.md",
    "docs/integration-contract-20261011.md",
    "docs/integration-review-20261011.md",
    "docs/interactive-final-closure-contract.md",
    "docs/interactive-mode-contract.md",
    "docs/interactive-page-v2-contract.md",
    "docs/interactive-state-recovery-contract.md",
    "docs/interactive-verify-report.md",
    "docs/multi-board-20261207-contract.md",
    "docs/p4-plan.md",
    "docs/process-lifecycle-verification.md",
    "docs/qio-038-live-audit-contract.md",
    "docs/qio-refactor-contract.md",
    "docs/r9-contracts.md",
    "docs/r9f-contracts.md",
    "docs/r9g-contracts.md",
    "docs/r9h-contracts.md",
    "docs/topic-application-contract-20261110.md",
    "docs/topic-review-20261110-contract.md",
    "docs/topic-review-r1r4-contract-20261111.md",
    "docs/topic-unify-20261111-contract.md",
    "docs/topic-unify-r17-contract-20261111.md",
    "docs/topic-unify-r18-contract-20261111.md",
    "docs/topic-unify-r19-contract-20261111.md",
    "docs/verification-audit-phase2.md",
    "docs/verification-d-phase2.md",
))


# 已审计的纯逻辑 backend 模块 -> 恰好覆盖它的测试文件（仓库相对路径）。
# 只保留 boundary_eval（Agent F 复核）：仅被 test_boundary_eval_cases.py 导入，
# 无其它生产调用方/测试；测试只读 boundary_cases.jsonl，不依赖 DB/app/Windows/串行资源。
# 其余曾考虑的模块均已被证明被多个测试间接覆盖，必须回退 full：
#   * model_context 经 AppContext/context registry 被 test_p1_b_context_blocks 等覆盖；
#   * events_bus 经工具管线测试覆盖；
#   * turn_facts 被 test_acc_f_11/20/25、test_fb_d_r5、test_knowledge_proposal_identity、
#     test_records_facts_file_read 等覆盖。
# 任何其它 backend 路径（含上述模块、services/loop/工具/迁移/测试基础设施/共享 fixture/
# 协议/JSONL fixture）都不在表内 -> full。
BACKEND_TARGETS: dict[str, tuple[str, ...]] = {
    "backend/src/agent/eval/boundary_eval.py": ("backend/tests/test_boundary_eval_cases.py",),
}
# 单文件测试变更只允许这些已审计纯逻辑测试自身（无 DB/app/Windows/共享资源依赖）。
BACKEND_TEST_TARGETS: dict[str, tuple[str, ...]] = {
    test: (test,) for targets in BACKEND_TARGETS.values() for test in targets
}
# 静态扫描后端测试对 frontend/src 的真实读取（非注释/契约文字）：
#   * test_event_protocol.py / test_attachment_upload_cors_preflight.py：rglob frontend/src；
#   * test_p2_d_static_boundaries.py / test_p3_d_static_boundaries.py：读 PlanetView/vue；
#   * test_p3_d_batch_api_content.py：rglob frontend/src/*.ts；
#   * test_p4_d_automation_onboarding.py：读 OnboardingWizard.vue。
# 其余 backend 测试不读取 frontend/src（test_interactive_during_heavy_work 只读
# frontend/src-tauri/resources/models，不属于前端源码变更影响面）。
FRONTEND_CROSS_LANGUAGE_TESTS: tuple[str, ...] = (
    "backend/tests/test_attachment_upload_cors_preflight.py",
    "backend/tests/test_event_protocol.py",
    "backend/tests/test_p2_d_static_boundaries.py",
    "backend/tests/test_p3_d_batch_api_content.py",
    "backend/tests/test_p3_d_static_boundaries.py",
    "backend/tests/test_p4_d_automation_onboarding.py",
)
# 共享事件协议是前后端跨语言动态契约：改动这两个文件即使只在前端目录也回退 full，
# 不靠定向清单兜底（新增/改名事件、消费路由都需要完整后端与前端一起验证）。
FRONTEND_FULL_FALLBACK_PATHS = frozenset((
    "frontend/src/services/events.ts",
    "frontend/src/stores/events.ts",
))


@dataclass(frozen=True)
class VerificationPlan:
    docs: bool = False
    backend: bool = False
    frontend: bool = False
    rust: bool = False
    rust_windows: bool = False
    windows: bool = False
    install: bool = False
    frozen: bool = False
    full: bool = False
    backend_targeted: bool = False
    backend_targets: list[str] = field(default_factory=list)
    reasons: list[str] = field(default_factory=list)
    changed_paths: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)

    def to_github_output(self) -> str:
        """GITHUB_OUTPUT 行：job flags + backend_targeted + backend_targets（不含 reasons/changed_paths）。"""
        lines = [
            f"{name}={str(bool(getattr(self, name))).lower()}" for name in PLAN_FLAGS
        ]
        lines.append(f"backend_targeted={str(bool(self.backend_targeted)).lower()}")
        lines.append("backend_targets=" + " ".join(self.backend_targets))
        return "\n".join(lines)


def full_plan(reasons: list[str], changed_paths: list[str] | None = None) -> VerificationPlan:
    return VerificationPlan(
        docs=True,
        backend=True,
        frontend=True,
        rust=True,
        rust_windows=True,
        windows=True,
        install=True,
        frozen=True,
        full=True,
        reasons=list(reasons),
        changed_paths=list(changed_paths or []),
    )


def _is_zero(value: str | None) -> bool:
    if not value:
        return True
    return set(value.strip().lower()) == {"0"}


def _is_release_ref(name: str) -> bool:
    low = name.strip().lower()
    return low in {"release", "releases"} or low.startswith(("release/", "release-", "releases/", "releases-"))


def _normalize(paths: list[str] | tuple[str, ...]) -> list[str]:
    out: list[str] = []
    for raw in paths:
        p = str(raw).strip().replace("\\", "/")
        while p.startswith("./"):
            p = p[2:]
        out.append(p)
    return out


def classify_path(path: str) -> str:
    """单路径归类：docs / frontend / rust / backend_targeted / full（full = 未确认安全，强制全量）。"""
    if not path or path.startswith("/") or re.match(r"^[A-Za-z]:/", path):
        return "full"
    if ".." in path.split("/") or "\x00" in path:
        return "full"
    if path in SAFE_DOC_PATHS:
        return "docs"
    if path in BACKEND_TARGETS or path in BACKEND_TEST_TARGETS:
        return "backend_targeted"
    if path.startswith("frontend/src-tauri/"):
        # 纯 Rust 源码可跑 rust/rust-windows（并联动 frontend，因前端测试读取 Rust 源码）；
        # Cargo.toml/Cargo.lock/tauri.conf.json/build.rs/capabilities/icons 等打包或共享配置一律 full。
        if path.startswith("frontend/src-tauri/src/") and path.endswith(".rs"):
            return "rust"
        return "full"
    if path in FRONTEND_FULL_FALLBACK_PATHS:
        return "full"
    if path.startswith("frontend/src/"):
        return "frontend"
    # 未列入 BACKEND_TARGETS 的 backend/**（含测试/迁移/依赖清单/共享基础设施）、
    # .github/**、scripts/**、根文件、其它未知路径、docs 下未列入白名单的路径 -> full。
    return "full"


def classify_changes(
    changed_paths: list[str] | tuple[str, ...],
    *,
    event_name: str,
    base_sha: str | None = None,
    head_sha: str | None = None,
    ref_name: str = "",
    ref_type: str = "branch",
    commits_ahead: int | None = None,
    shallow: bool = False,
    diff_ok: bool = True,
    renames_or_deletes: bool = False,
    forced_push: bool = False,
) -> VerificationPlan:
    """纯函数：按事件/引用/事实/路径计算验证计划。默认（缺少事实）一律 full。"""
    paths = _normalize(changed_paths)
    reasons: list[str] = []

    def force(reason: str) -> None:
        reasons.append(reason)

    if event_name != "push":
        force(f"事件 {event_name!r} 不是普通分支 push（PR/tag/dispatch/其它事件一律 full）")
    if ref_type != "branch":
        force(f"引用类型 {ref_type!r} 不是 branch")
    if ref_name.startswith("refs/tags/"):
        force("引用是 tag")
    if not ref_name:
        force("缺少分支名（无法确认是否为受保护分支）")
    elif ref_name in {"main", "master"}:
        force(f"受保护分支 {ref_name} 的 push 一律 full")
    elif _is_release_ref(ref_name):
        force(f"release 分支 {ref_name} 的 push 一律 full")
    if shallow:
        force("浅克隆（无法可靠读取完整历史/diff）")
    if not diff_ok:
        force("无法可靠读取 git diff/历史")
    if _is_zero(base_sha):
        force("base SHA 缺失或全零（新分支 / 不可靠 before）")
    if _is_zero(head_sha):
        force("head SHA 缺失或全零（删除分支 / 不可靠 after）")
    if forced_push:
        force("forced push（历史被改写）")
    if commits_ahead is None or commits_ahead != 1:
        force(f"不是单提交 push（commits_ahead={commits_ahead!r}；多提交/未知一律 full）")
    if renames_or_deletes:
        force("包含删除/重命名/类型变更")
    if not paths:
        force("变更文件列表为空（无法确认影响范围）")

    categories = set()
    for path in paths:
        category = classify_path(path)
        categories.add(category)
        if category == "full":
            force(f"路径 {path!r} 属于未确认安全类别（CI/脚本/依赖/迁移/测试基础设施/未知）")
    if not reasons:
        if categories == {"docs"}:
            reasons.append("全部为白名单内纯文档")
            return VerificationPlan(docs=True, reasons=reasons, changed_paths=paths)
        if categories == {"frontend"}:
            reasons.append(
                "仅 frontend/src 下前端源码（不含共享配置/依赖/src-tauri）；"
                "后端跨语言测试会读取前端源码（test_event_protocol 等）→ 同时跑 frontend 与 "
                "定向 backend 跨语言测试（Linux 两版本，非整套后端）"
            )
            return VerificationPlan(
                frontend=True, backend=True, backend_targeted=True,
                backend_targets=list(FRONTEND_CROSS_LANGUAGE_TESTS),
                reasons=reasons, changed_paths=paths,
            )
        if categories == {"backend_targeted"}:
            targets = sorted({
                target
                for path in paths
                for target in (BACKEND_TARGETS.get(path) or BACKEND_TEST_TARGETS.get(path) or ())
            })
            if not targets:
                force("定向规则未映射到任何测试文件")
            else:
                reasons.append(
                    "仅已审计的纯逻辑后端模块/测试文件；只跑对应测试文件"
                    "（Linux py3.11/3.12，Windows 不跑）"
                )
                return VerificationPlan(
                    backend=True, backend_targeted=True, backend_targets=targets,
                    reasons=reasons, changed_paths=paths,
                )
        if categories == {"rust"}:
            reasons.append(
                "仅 frontend/src-tauri/src 下 Rust 源码；"
                "前端 design-guards / window-outline-native 等测试递归读取 Rust 源码 → 同时跑 frontend"
            )
            return VerificationPlan(
                frontend=True, rust=True, rust_windows=True,
                reasons=reasons, changed_paths=paths,
            )
        force("混合/未归类的变更类别：" + ", ".join(sorted(categories)))
    return full_plan(reasons, paths)


def _git(root: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *args], cwd=str(root), capture_output=True, check=False
    )


def parse_name_status(output: bytes) -> tuple[list[str], bool]:
    """解析 git diff --name-status -z -M 输出 -> (paths, 是否有删除/重命名/异常状态)。"""
    fields = output.split(b"\x00")
    if fields and fields[-1] == b"":
        fields.pop()
    paths: list[str] = []
    dangerous = False
    index = 0
    while index < len(fields):
        status = fields[index].decode("utf-8", errors="replace")
        index += 1
        if not status:
            continue
        code = status[0]
        if code in {"R", "C"}:
            dangerous = True
            # 旧路径 + 新路径
            if index + 1 < len(fields):
                old = fields[index].decode("utf-8", errors="replace")
                new = fields[index + 1].decode("utf-8", errors="replace")
                paths.extend([old, new])
            index += 2
        else:
            if code not in {"M", "A"}:
                dangerous = True  # D/T/U/X 等
            if index < len(fields):
                paths.append(fields[index].decode("utf-8", errors="replace"))
            index += 1
    return paths, dangerous


def collect_push_facts(root: Path, base_sha: str, head_sha: str) -> dict:
    """读取 git 事实；任何读取失败都返回 diff_ok=False（分类器会回退 full）。"""
    facts = {
        "commits_ahead": None,
        "shallow": False,
        "diff_ok": False,
        "renames_or_deletes": False,
        "changed_paths": [],
    }
    shallow = _git(root, "rev-parse", "--is-shallow-repository")
    if shallow.returncode != 0:
        return facts
    facts["shallow"] = shallow.stdout.decode("utf-8", errors="replace").strip().lower() == "true"
    if facts["shallow"] or _is_zero(base_sha) or _is_zero(head_sha):
        return facts
    for sha in (base_sha, head_sha):
        exists = _git(root, "cat-file", "-e", sha + "^{commit}")
        if exists.returncode != 0:
            return facts
    count = _git(root, "rev-list", "--count", base_sha + ".." + head_sha)
    if count.returncode != 0:
        return facts
    try:
        facts["commits_ahead"] = int(count.stdout.decode("utf-8", errors="replace").strip())
    except ValueError:
        return facts
    diff = _git(root, "diff", "--name-status", "-z", "-M", base_sha, head_sha)
    if diff.returncode != 0:
        return facts
    paths, dangerous = parse_name_status(diff.stdout)
    facts["changed_paths"] = paths
    facts["renames_or_deletes"] = dangerous
    facts["diff_ok"] = True
    return facts


def plan_from_cli(args) -> VerificationPlan:
    event = str(args.event_name or "")
    ref_name = str(args.ref_name or "")
    ref_type = str(args.ref_type or "")
    base_sha = str(args.base or "")
    head_sha = str(args.head or "")
    forced = str(getattr(args, "forced", "") or "").strip().lower() in {"1", "true", "yes"}
    if event == "push" and ref_type == "branch":
        try:
            facts = collect_push_facts(Path(args.root).resolve(), base_sha, head_sha)
        except Exception:  # noqa: BLE001 - 读取失败必须回退 full
            facts = {"commits_ahead": None, "shallow": False, "diff_ok": False,
                     "renames_or_deletes": False, "changed_paths": []}
        return classify_changes(
            facts["changed_paths"],
            event_name=event,
            base_sha=base_sha,
            head_sha=head_sha,
            ref_name=ref_name,
            ref_type=ref_type,
            commits_ahead=facts["commits_ahead"],
            shallow=facts["shallow"],
            diff_ok=facts["diff_ok"],
            renames_or_deletes=facts["renames_or_deletes"],
            forced_push=forced,
        )
    return classify_changes(
        [],
        event_name=event,
        base_sha=base_sha,
        head_sha=head_sha,
        ref_name=ref_name,
        ref_type=ref_type,
        commits_ahead=None,
        forced_push=forced,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Compute tiered CI verification plan")
    parser.add_argument("--event-name", default="")
    parser.add_argument("--ref-name", default="")
    parser.add_argument("--ref-type", default="")
    parser.add_argument("--base", default="")
    parser.add_argument("--head", default="")
    parser.add_argument("--forced", default="")
    parser.add_argument("--root", default=".")
    parser.add_argument("--github-output", default="")
    parser.add_argument("--json-out", default="")
    args = parser.parse_args(argv)
    plan = plan_from_cli(args)
    payload = json.dumps(plan.to_dict(), ensure_ascii=False, indent=2)
    print("== verification plan ==")
    print(payload)
    if args.github_output:
        out = Path(args.github_output)
        with out.open("a", encoding="utf-8") as handle:
            handle.write(plan.to_github_output() + "\n")
    if args.json_out:
        Path(args.json_out).write_text(payload + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
