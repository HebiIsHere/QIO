"""ci_plan / ci_gate 的纯函数单测（stdlib unittest，不调用 git/测试/构建）。

运行：python scripts/targeted-verify/test_ci_plan.py
"""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import ci_gate  # noqa: E402
import ci_plan  # noqa: E402
from ci_plan import VerificationPlan, classify_changes, full_plan, parse_name_status  # noqa: E402

BASE = "a" * 40
HEAD = "b" * 40


def push(paths, **overrides):
    kwargs = dict(
        event_name="push",
        base_sha=BASE,
        head_sha=HEAD,
        ref_name="feat/demo",
        ref_type="branch",
        commits_ahead=1,
        shallow=False,
        diff_ok=True,
        renames_or_deletes=False,
        forced_push=False,
    )
    kwargs.update(overrides)
    return classify_changes(list(paths), **kwargs)


def assert_full(test, plan, why=""):
    test.assertTrue(plan.full, why or plan.reasons)
    test.assertTrue(plan.docs and plan.backend and plan.frontend and plan.rust)
    test.assertTrue(plan.rust_windows and plan.windows and plan.install and plan.frozen)


class ClassifyTierTests(unittest.TestCase):
    def test_safe_docs_only_runs_docs(self):
        plan = push(["docs/engineering-debt-f.md", "docs/interactive-closure-followup-report.md"])
        self.assertEqual(plan.to_dict()["docs"], True)
        self.assertFalse(plan.full)
        for flag in ("backend", "frontend", "rust", "rust_windows", "windows", "install", "frozen"):
            self.assertFalse(getattr(plan, flag), flag)

    def test_code_or_test_referenced_docs_force_full(self):
        # 被 backend/tests、backend/src、frontend/src、scripts 字符串引用过的文档一律 full。
        referenced = sorted(ci_plan.REFERENCED_DOC_PATHS)
        self.assertTrue(referenced)
        self.assertFalse(ci_plan.SAFE_DOC_PATHS & ci_plan.REFERENCED_DOC_PATHS)
        for path in referenced:
            with self.subTest(path=path):
                assert_full(self, push([path]), path)
        for path in ("docs/r9-contracts.md", "docs/interactive-mode-contract.md"):
            self.assertIn(path, referenced)
            self.assertNotIn(path, ci_plan.SAFE_DOC_PATHS)

    def test_frontend_src_only_runs_frontend_and_targeted_cross_language_backend(self):
        # 后端跨语言测试会读取前端源码（test_event_protocol 等），因此 frontend/src 变更
        # 必须同时跑 frontend 与静态确认读取前端源码的定向后端测试（windows 不跑）。
        plan = push(["frontend/src/App.vue", "frontend/src/stores/__tests__/session.test.ts"])
        self.assertTrue(plan.frontend)
        self.assertTrue(plan.backend)
        self.assertTrue(plan.backend_targeted)
        self.assertEqual(plan.backend_targets, list(ci_plan.FRONTEND_CROSS_LANGUAGE_TESTS))
        self.assertFalse(plan.full)
        self.assertTrue(any("跨语言" in reason for reason in plan.reasons), plan.reasons)
        for flag in ("docs", "rust", "rust_windows", "windows", "install", "frozen"):
            self.assertFalse(getattr(plan, flag), flag)

    def test_pure_backend_modules_run_only_their_mapped_test_files(self):
        for module, targets in ci_plan.BACKEND_TARGETS.items():
            with self.subTest(module=module):
                plan = push([module])
                self.assertFalse(plan.full)
                self.assertTrue(plan.backend)
                self.assertTrue(plan.backend_targeted)
                self.assertEqual(plan.backend_targets, list(targets))
                for flag in ("docs", "frontend", "rust", "rust_windows", "windows", "install", "frozen"):
                    self.assertFalse(getattr(plan, flag), flag)

    def test_pure_backend_test_file_runs_only_itself(self):
        for path, targets in ci_plan.BACKEND_TEST_TARGETS.items():
            with self.subTest(path=path):
                plan = push([path])
                self.assertFalse(plan.full)
                self.assertTrue(plan.backend and plan.backend_targeted)
                self.assertEqual(plan.backend_targets, list(targets))
                for flag in ("docs", "frontend", "rust", "windows", "install", "frozen"):
                    self.assertFalse(getattr(plan, flag), flag)

    def test_pure_backend_module_with_its_test_stays_targeted(self):
        module = "backend/src/agent/eval/boundary_eval.py"
        plan = push([module, "backend/tests/test_boundary_eval_cases.py"])
        self.assertFalse(plan.full)
        self.assertEqual(plan.backend_targets, ["backend/tests/test_boundary_eval_cases.py"])

    def test_removed_multiply_covered_backend_modules_force_full(self):
        for path in ("backend/src/agent/adapters/model_context.py",
                     "backend/src/agent/core/events_bus.py",
                     "backend/src/agent/core/turn_facts.py",
                     "backend/tests/test_model_context.py",
                     "backend/tests/test_events_bus.py",
                     "backend/tests/test_turn_facts.py"):
            with self.subTest(path=path):
                assert_full(self, push([path]), path)

    def test_unlisted_or_shared_backend_paths_force_full(self):
        for path in ("backend/src/agent/core/loop.py", "backend/src/agent/tools/base.py",
                     "backend/src/agent/eval/boundary_cases.jsonl",
                     "backend/tests/test_token_budget.py", "backend/tests/test_eval_regression.py",
                     "backend/tests/conftest.py", "backend/tests/support/async_wait.py",
                     "backend/tests/fixtures/answers.json", "scripts/targeted-verify/ci_plan.py",
                     "scripts/targeted-verify/ci_gate.py",
                     "scripts/targeted-verify/verify_workflow_contract.py",
                     ".github/workflows/ci.yml"):
            with self.subTest(path=path):
                assert_full(self, push([path]), path)

    def test_mixed_pure_backend_with_other_tiers_forces_full(self):
        for paths in (
            ["backend/src/agent/eval/boundary_eval.py", "frontend/src/App.vue"],
            ["backend/src/agent/eval/boundary_eval.py", "docs/engineering-debt-f.md"],
            ["backend/tests/test_boundary_eval_cases.py", "frontend/src-tauri/src/main.rs"],
        ):
            with self.subTest(paths=paths):
                assert_full(self, push(paths), repr(paths))

    def test_targeted_mappings_are_allowlisted_and_exist(self):
        root = Path(__file__).resolve().parents[2]
        for module, targets in ci_plan.BACKEND_TARGETS.items():
            self.assertTrue((root / module).is_file(), module)
            self.assertTrue(targets)
            for target in targets:
                self.assertIn(target, ci_plan.BACKEND_TEST_TARGETS)
                self.assertTrue((root / target).is_file(), target)
        for target in ci_plan.FRONTEND_CROSS_LANGUAGE_TESTS:
            self.assertTrue((root / target).is_file(), target)
        self.assertFalse(
            set(ci_plan.BACKEND_TEST_TARGETS) & set(ci_plan.FRONTEND_CROSS_LANGUAGE_TESTS)
        )

    def test_rust_source_only_runs_rust_pair_and_frontend(self):
        # 前端 design-guards / window-outline-native 测试递归读取 Rust 源码，
        # 因此 Rust 源码变更必须同时跑 frontend（windows backend 不跑）。
        plan = push(["frontend/src-tauri/src/main.rs", "frontend/src-tauri/src/lib.rs"])
        self.assertTrue(plan.rust and plan.rust_windows)
        self.assertTrue(plan.frontend)
        self.assertFalse(plan.full)
        self.assertTrue(any("Rust 源码" in reason for reason in plan.reasons), plan.reasons)
        for flag in ("docs", "backend", "windows", "install", "frozen"):
            self.assertFalse(getattr(plan, flag), flag)

    def test_docs_allowlist_is_explicit_known_top_level_reports(self):
        # 白名单里的文件都是 docs 顶层报告；风险文档/子目录/新文件都必须 full。
        for path in ("docs/SETUP.md", "docs/architecture.md", "docs/QIO-Terminology.md",
                     "docs/frontend-design.md", "docs/status.md", "docs/releases/v0.3.9.md",
                     "docs/history/agent-coordination/README.md", "docs/acc/acc-f.md",
                     "docs/product/README.md", "docs/plans/2026-10-09-x.md",
                     "docs/unknown-new-report.md", "README.md", "AGENTS.md",
                     "docs/acc/acc-f-f11-events.json", "docs/releases/release-history.jsonl"):
            with self.subTest(path=path):
                assert_full(self, push([path]), path)

    def test_whitelist_contains_only_top_level_docs(self):
        for path in ci_plan.SAFE_DOC_PATHS:
            self.assertTrue(path.startswith("docs/"), path)
            self.assertNotIn("/", path[len("docs/"):], path)
            self.assertTrue(path.endswith(".md"), path)
            self.assertTrue(ci_plan.classify_path(path) == "docs", path)

    def test_frontend_shared_event_protocol_forces_full(self):
        for path in sorted(ci_plan.FRONTEND_FULL_FALLBACK_PATHS):
            with self.subTest(path=path):
                assert_full(self, push([path]), path)

    def test_frontend_shared_config_or_deps_force_full(self):
        for path in ("frontend/package.json", "frontend/package-lock.json", "frontend/vite.config.ts",
                     "frontend/vitest.config.ts", "frontend/vite.e2e.config.ts", "frontend/tsconfig.json",
                     "frontend/index.html", "frontend/src-tauri/tauri.conf.json",
                     "frontend/src-tauri/Cargo.toml", "frontend/src-tauri/Cargo.lock",
                     "frontend/src-tauri/build.rs", "frontend/src-tauri/capabilities/default.json",
                     "frontend/scripts/build.mjs", "frontend/visual/probe.mjs"):
            with self.subTest(path=path):
                assert_full(self, push([path]), path)

    def test_backend_and_infra_paths_force_full(self):
        for path in ("backend/src/agent/services/app.py", "backend/tests/conftest.py",
                     "backend/tests/support/serial_registry.py", "backend/uv.lock", "backend/pyproject.toml",
                     "backend/src/agent/storage/migrations/001.py", ".github/workflows/ci.yml",
                     "scripts/run_backend_suite.py", "scripts/targeted-verify/ci_plan.py",
                     "scripts/build_installer.ps1", "uv.lock", "pyproject.toml", "package.json",
                     "LICENSE", "THIRD-PARTY-NOTICES.md", "Makefile", "unknown/new.bin"):
            with self.subTest(path=path):
                assert_full(self, push([path]), path)

    def test_mixed_changes_force_full(self):
        for paths in (["frontend/src/App.vue", "frontend/src-tauri/src/main.rs"],
                      ["frontend/src/App.vue", "docs/engineering-debt-f.md"],
                      ["docs/engineering-debt-f.md", "backend/src/agent/services/app.py"],
                      ["docs/engineering-debt-f.md", "scripts/run_backend_suite.py"]):
            with self.subTest(paths=paths):
                assert_full(self, push(paths), repr(paths))

    def test_invalid_paths_force_full(self):
        for paths in (["../frontend/src/App.vue"], ["/frontend/src/App.vue"], ["C:/frontend/src/App.vue"], []):
            with self.subTest(paths=paths):
                assert_full(self, push(paths), repr(paths))


class ClassifyForceFullTests(unittest.TestCase):
    def test_non_push_events_force_full(self):
        for event in ("pull_request", "workflow_dispatch", "schedule", "workflow_call", "release", "push_other"):
            with self.subTest(event=event):
                plan = push(["docs/engineering-debt-f.md"], event_name=event)
                assert_full(self, plan, event)

    def test_tag_events_force_full(self):
        for ref_type, ref in (("tag", "v1.2.3"), ("branch", "refs/tags/v1.2.3"), ("", "v1.2.3")):
            with self.subTest(ref_type=ref_type):
                assert_full(self, push(["docs/engineering-debt-f.md"], ref_type=ref_type, ref_name=ref), ref)

    def test_protected_branches_force_full(self):
        for ref in ("main", "master", "release/1.2", "release-0.4", "releases/2026-10",
                    "releases-2026-10", "Release/1.0", "RELEASE/2.0", "ReLease/3.0", "release"):
            with self.subTest(ref=ref):
                assert_full(self, push(["docs/engineering-debt-f.md"], ref_name=ref), ref)

    def test_new_or_deleted_branch_force_full(self):
        assert_full(self, push(["docs/engineering-debt-f.md"], base_sha="0" * 40), "new branch")
        assert_full(self, push(["docs/engineering-debt-f.md"], head_sha="0" * 40), "deleted branch")
        assert_full(self, push(["docs/engineering-debt-f.md"], base_sha=""), "missing base")
        assert_full(self, push(["docs/engineering-debt-f.md"], base_sha=None), "none base")
        assert_full(self, push(["docs/engineering-debt-f.md"], head_sha=""), "missing head")
        assert_full(self, push(["docs/engineering-debt-f.md"], head_sha=None), "none head")

    def test_multi_commit_or_unknown_commit_count_force_full(self):
        for count in (None, 0, 2, 5):
            with self.subTest(count=count):
                assert_full(self, push(["docs/engineering-debt-f.md"], commits_ahead=count), str(count))

    def test_shallow_or_unreadable_diff_force_full(self):
        assert_full(self, push(["docs/engineering-debt-f.md"], shallow=True), "shallow")
        assert_full(self, push(["docs/engineering-debt-f.md"], diff_ok=False), "diff")

    def test_rename_delete_or_forced_push_force_full(self):
        assert_full(self, push(["docs/engineering-debt-f.md"], renames_or_deletes=True), "rename")
        assert_full(self, push(["docs/engineering-debt-f.md"], forced_push=True), "forced")

    def test_missing_ref_name_forces_full(self):
        assert_full(self, push(["docs/engineering-debt-f.md"], ref_name=""), "no ref")

    def test_ordinary_development_branch_still_allows_downgrade(self):
        plan = push(["docs/engineering-debt-f.md"], ref_name="fix/other-defect")
        self.assertFalse(plan.full)
        self.assertTrue(plan.docs)


class PlanSerializationTests(unittest.TestCase):
    def test_full_plan_json_and_github_output(self):
        plan = full_plan(["测试"], ["a.py"])
        payload = plan.to_dict()
        self.assertEqual(json.loads(json.dumps(payload)), payload)
        for flag in ci_plan.PLAN_FLAGS:
            self.assertTrue(payload[flag], flag)
        lines = dict(line.split("=", 1) for line in plan.to_github_output().splitlines())
        self.assertEqual(set(lines), set(ci_plan.PLAN_FLAGS) | set(ci_plan.PLAN_EXTRA_FLAGS))
        for flag in ci_plan.PLAN_FLAGS:
            self.assertEqual(lines[flag], "true", flag)
        self.assertEqual(lines["backend_targeted"], "false")
        self.assertEqual(lines["backend_targets"], "")

    def test_single_tier_plan_github_output(self):
        plan = VerificationPlan(frontend=True)
        lines = dict(line.split("=", 1) for line in plan.to_github_output().splitlines())
        self.assertEqual(lines["frontend"], "true")
        self.assertEqual(lines["full"], "false")
        self.assertEqual(lines["backend"], "false")


class NameStatusTests(unittest.TestCase):
    def test_modified_and_added(self):
        raw = b"M\x00frontend/src/App.vue\x00A\x00frontend/src/new.ts\x00"
        paths, dangerous = parse_name_status(raw)
        self.assertEqual(paths, ["frontend/src/App.vue", "frontend/src/new.ts"])
        self.assertFalse(dangerous)

    def test_rename_and_delete_are_dangerous(self):
        raw = b"R100\x00frontend/src/old.ts\x00frontend/src/new.ts\x00D\x00frontend/src/gone.ts\x00"
        paths, dangerous = parse_name_status(raw)
        self.assertTrue(dangerous)
        self.assertIn("frontend/src/old.ts", paths)
        self.assertIn("frontend/src/new.ts", paths)
        self.assertIn("frontend/src/gone.ts", paths)

    def test_copy_or_typechange_is_dangerous(self):
        _, dangerous = parse_name_status(b"C090\x00a\x00b\x00T\x00c\x00")
        self.assertTrue(dangerous)


def _needs(**flags):
    outputs = {flag: "true" for flag in ci_plan.PLAN_FLAGS if flag != "full"}
    outputs.update({"backend_targeted": "false", "backend_targets": ""})
    if flags:
        for key, value in flags.items():
            outputs[key] = value if isinstance(value, str) else ("true" if value else "false")
    outputs.setdefault("full", "false")
    needs = {
        "plan": {"result": "success", "outputs": outputs},
        "ci-dedup-preflight": {"result": "success"},
    }
    for flag, job in ci_gate.PLAN_FLAG_JOBS:
        needs[job] = {"result": "success" if outputs.get(flag) == "true" else "skipped"}
    return needs


class CiGateTests(unittest.TestCase):
    def test_all_required_success_and_unused_skipped_passes(self):
        self.assertEqual(ci_gate.evaluate_gate(_needs()), [])
        needs = _needs(frontend=True, docs=False, backend=False, windows=False, rust=False,
                       rust_windows=False, frozen=False, install=False)
        self.assertEqual(ci_gate.evaluate_gate(needs), [])

    def test_required_job_skipped_fails(self):
        needs = _needs()
        needs["backend"]["result"] = "skipped"
        problems = ci_gate.evaluate_gate(needs)
        self.assertTrue(any("backend" in item for item in problems), problems)

    def test_required_job_failed_or_cancelled_fails(self):
        for result in ("failure", "cancelled"):
            needs = _needs()
            needs["frontend"]["result"] = result
            with self.subTest(result=result):
                problems = ci_gate.evaluate_gate(needs)
                self.assertTrue(any("frontend" in item for item in problems), problems)

    def test_plan_or_preflight_failure_fails(self):
        needs = _needs()
        needs["plan"]["result"] = "failure"
        self.assertTrue(ci_gate.evaluate_gate(needs))
        needs = _needs()
        needs["ci-dedup-preflight"]["result"] = "failure"
        self.assertTrue(any("preflight" in item for item in ci_gate.evaluate_gate(needs)))

    def test_not_required_job_runs_fails(self):
        needs = _needs(frontend=True, docs=False, backend=False, windows=False, rust=False,
                       rust_windows=False, frozen=False, install=False)
        needs["backend"]["result"] = "success"
        problems = ci_gate.evaluate_gate(needs)
        self.assertTrue(any("backend" in item for item in problems), problems)

    def test_missing_flag_or_output_fails(self):
        needs = _needs()
        del needs["plan"]["outputs"]["frozen"]
        self.assertTrue(any("frozen" in item for item in ci_gate.evaluate_gate(needs)))
        needs = _needs()
        del needs["plan"]["outputs"]
        self.assertTrue(ci_gate.evaluate_gate(needs))

    def test_full_true_with_false_flag_fails(self):
        needs = _needs(full=True, frontend=True, docs=False, backend=False, windows=False, rust=False,
                       rust_windows=False, frozen=False, install=False)
        problems = ci_gate.evaluate_gate(needs)
        self.assertTrue(any("full=true" in item for item in problems), problems)

    def test_non_object_needs_fails(self):
        self.assertTrue(ci_gate.evaluate_gate([]))
        self.assertTrue(ci_gate.evaluate_gate({}))

    def _targeted_needs(self):
        target = "backend/tests/test_boundary_eval_cases.py"
        return _needs(backend=True, windows=False, frontend=False, docs=False, rust=False,
                      rust_windows=False, frozen=False, install=False,
                      backend_targeted=True, backend_targets=target)

    def test_targeted_plan_passes_gate(self):
        self.assertEqual(ci_gate.evaluate_gate(self._targeted_needs()), [])

    def test_targeted_empty_list_fails(self):
        needs = self._targeted_needs()
        needs["plan"]["outputs"]["backend_targets"] = ""
        problems = ci_gate.evaluate_gate(needs)
        self.assertTrue(any("定向测试目标缺失或为空" in item for item in problems), problems)
        needs = self._targeted_needs()
        needs["plan"]["outputs"]["backend_targets"] = "   "
        problems = ci_gate.evaluate_gate(needs)
        self.assertTrue(any("定向测试目标缺失或为空" in item for item in problems), problems)
        needs = self._targeted_needs()
        del needs["plan"]["outputs"]["backend_targets"]
        problems = ci_gate.evaluate_gate(needs)
        self.assertTrue(any("定向测试目标缺失或为空" in item for item in problems), problems)

    def test_targeted_unknown_or_roguish_target_fails(self):
        for target in ("backend/tests/test_loop.py", "backend/src/agent/core/events_bus.py",
                       "tests/test_model_context.py; rm -rf /", "../backend/tests/test_model_context.py"):
            with self.subTest(target=target):
                needs = self._targeted_needs()
                needs["plan"]["outputs"]["backend_targets"] = target
                problems = ci_gate.evaluate_gate(needs)
                self.assertTrue(any("未审计/非法" in item for item in problems), problems)

    def test_targeted_but_backend_flag_false_fails(self):
        needs = self._targeted_needs()
        needs["plan"]["outputs"]["backend"] = "false"
        needs["backend"]["result"] = "skipped"
        problems = ci_gate.evaluate_gate(needs)
        self.assertTrue(any("backend flag" in item for item in problems), problems)

    def test_full_plan_with_targeted_flag_fails(self):
        needs = _needs(full=True, backend_targeted=True, backend_targets="backend/tests/test_boundary_eval_cases.py")
        problems = ci_gate.evaluate_gate(needs)
        self.assertTrue(any("full=true" in item and "定向" in item for item in problems), problems)

    def test_targeted_backend_job_wrongly_skipped_fails(self):
        needs = self._targeted_needs()
        needs["backend"]["result"] = "skipped"
        problems = ci_gate.evaluate_gate(needs)
        self.assertTrue(any("backend" in item and "skipped" in item for item in problems), problems)

    def test_backend_targeted_true_but_job_success_while_not_required_fails(self):
        needs = self._targeted_needs()
        needs["backend-windows"]["result"] = "success"
        problems = ci_gate.evaluate_gate(needs)
        self.assertTrue(any("backend-windows" in item for item in problems), problems)

    def test_targeted_targets_without_flag_fails(self):
        needs = self._targeted_needs()
        needs["plan"]["outputs"]["backend_targeted"] = "false"
        problems = ci_gate.evaluate_gate(needs)
        self.assertTrue(any("非定向模式不得携带测试目标" in item for item in problems), problems)

    def test_non_targeted_with_targets_fails_in_full_and_partial_modes(self):
        hostile = "backend/tests/test_boundary_eval_cases.py"
        for label, needs in (
            ("full", _needs(full=True, backend_targeted=False, backend_targets=hostile)),
            ("partial", _needs(backend=False, windows=False, frontend=True, docs=False, rust=False,
                               rust_windows=False, frozen=False, install=False,
                               backend_targeted=False, backend_targets=hostile)),
        ):
            with self.subTest(mode=label):
                problems = ci_gate.evaluate_gate(needs)
                self.assertTrue(any("非定向模式不得携带测试目标" in item for item in problems), problems)

    def test_full_mode_allows_empty_or_missing_backend_targets(self):
        for value in ("", "   ", None):
            with self.subTest(targets=value):
                needs = _needs(full=True)
                if value is None:
                    del needs["plan"]["outputs"]["backend_targets"]
                else:
                    needs["plan"]["outputs"]["backend_targets"] = value
                self.assertEqual(ci_gate.evaluate_gate(needs), [])

    def test_non_targeted_mode_allows_empty_or_missing_backend_targets(self):
        for value in ("", "   ", None):
            with self.subTest(targets=value):
                needs = _needs(frontend=True, docs=False, backend=False, windows=False, rust=False,
                               rust_windows=False, frozen=False, install=False)
                if value is None:
                    del needs["plan"]["outputs"]["backend_targets"]
                else:
                    needs["plan"]["outputs"]["backend_targets"] = value
                self.assertEqual(ci_gate.evaluate_gate(needs), [])

    def test_backend_targeted_missing_or_non_boolean_fails(self):
        needs = _needs()
        del needs["plan"]["outputs"]["backend_targeted"]
        problems = ci_gate.evaluate_gate(needs)
        self.assertTrue(any("backend_targeted" in item and "缺少" in item for item in problems), problems)
        for value in ("yes", "1", "", "0", "maybe", None, "true,false"):
            with self.subTest(value=value):
                needs = _needs()
                needs["plan"]["outputs"]["backend_targeted"] = value
                problems = ci_gate.evaluate_gate(needs)
                self.assertTrue(
                    any("backend_targeted" in item and "不是 true/false" in item for item in problems),
                    problems,
                )

    def test_all_required_jobs_missing_skipped_cancelled_or_failed_fail(self):
        required_jobs = [job for _flag, job in ci_gate.PLAN_FLAG_JOBS] + ["plan", "ci-dedup-preflight"]
        for job in required_jobs:
            for state in ("missing", "skipped", "cancelled", "failure"):
                with self.subTest(job=job, state=state):
                    needs = _needs(full=True)
                    if state == "missing":
                        del needs[job]
                    else:
                        needs[job]["result"] = state
                    problems = ci_gate.evaluate_gate(needs)
                    self.assertTrue(problems, (job, state))
                    self.assertTrue(any(job in item for item in problems), (job, state, problems))


if __name__ == "__main__":
    unittest.main(verbosity=2)
