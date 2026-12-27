"""选择器 V01–V24 定向测试。

只读取临时小型 Git 夹具和真实规则/入口路径；不运行被推荐的测试/命令、
不联网、不复制 QIO 仓库、不修改真实开发工作树。Lead 唯一运行：
    python -B -m pytest scripts/tests/test_select_checks.py -q
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE.parent))

import check_selection_rules as rules
import select_checks as sc


# ───────────────────── 通用断言小工具 ─────────────────────

def ids(plan: dict, key: str) -> set[str]:
    return {item["id"] for item in plan[key]}


def names(plan: dict, key: str) -> set[str]:
    return {item["title"] for item in plan[key]}


def checks_text(plan: dict) -> str:
    return "\n".join(n["title"] + "\n" + "\n".join(n.get("reasons", [])) for key in ("required_checks", "adjacent_checks", "manual_checks") for n in plan[key])


def all_command_text(plan: dict) -> str:
    return "\n".join(" ".join(c["argv"]) for c in plan["commands"])


def files_plan(*paths: str) -> dict:
    return sc.build_plan(list(paths), mode="files")


def git(cwd: Path, *args: str) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR"):
        env.pop(key, None)
    env.update({"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_AUTHOR_NAME": "Tester",
                "GIT_AUTHOR_EMAIL": "t@example.test", "GIT_COMMITTER_NAME": "Tester", "GIT_COMMITTER_EMAIL": "t@example.test"})
    return subprocess.run(["git", "-c", "core.autocrlf=false", "-c", "core.quotepath=false", *args], cwd=cwd, env=env, capture_output=True, timeout=15)


def ok_git(cwd: Path, *args: str) -> bytes:
    out = git(cwd, *args)
    assert out.returncode == 0, (args, out.stdout[:400], out.stderr[:400])
    return out.stdout


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    r = tmp_path / "微型仓库"
    r.mkdir()
    ok_git(r, "init", "-b", "main")
    ok_git(r, "config", "user.name", "Tester")
    ok_git(r, "config", "user.email", "t@example.test")
    (r / "base.txt").write_text("line one\nline two\nline three\n", encoding="utf-8")
    (r / "old-module.txt").write_text("legacy content\n", encoding="utf-8")
    ok_git(r, "add", "base.txt", "old-module.txt")
    ok_git(r, "commit", "-m", "fixture initial")
    ok_git(r, "switch", "-c", "feature")
    return r


# ───────────────────── 目录自身与真实路径 ─────────────────────

def test_v23_catalog_shape_and_multi_rule_dedup():
    rule_ids = [r["id"] for r in rules.RULES]
    assert len(rule_ids) == len(set(rule_ids)) >= 40
    assert len(rules.CHECKS) >= 40
    for rid, rule in zip(rule_ids, rules.RULES, strict=True):
        for tag in ("required", "adjacent", "manual"):
            for cid in rule.get(tag, ()):
                assert cid in (rules.CHECKS if tag != "manual" else rules.MANUAL_CHECKS), (rid, tag, cid)
        assert rule["title"].strip() and (rule.get("globs") or rule.get("base"))
    for cid, spec in rules.CHECKS.items():
        assert {"cwd", "argv", "targets", "title"} <= set(spec)
        assert isinstance(spec["argv"][0], str) and spec["argv"]
        assert " ".join(spec["argv"]).lower() != "pytest"
    plan = files_plan("backend/src/agent/trace/redact.py", "backend/tests/test_trace_redact.py")
    assert len(plan["changed_files"]) == 2
    all_ids = [n["id"] for key in ("required_checks", "adjacent_checks", "manual_checks") for n in plan[key]]
    assert len(all_ids) == len(set(all_ids)), "同一检查出现在多个分层未按最高优先级去重"
    red = next(n for n in plan["required_checks"] if n["id"] == "redaction-output-paths")
    assert len(red["reasons"]) >= 2
    assert any("redaction-src" in x for x in red["reasons"])
    # redact.py 与它自身的测试路径分别命中不同规则；相邻检查 trace-api-adjacent 被两规则共享并合并理由。
    trace_adj = next(n for n in plan["adjacent_checks"] if n["id"] == "trace-api-adjacent")
    assert any("redaction-src" in x for x in trace_adj["reasons"]) and any("redaction-tests" in x for x in trace_adj["reasons"])
    assert ids(plan, "matched_rules") >= {"redaction-src", "redaction-tests"}


def test_every_explicit_rule_path_exists_in_tracked_tree():
    # 不以命令 target 存在替代规则 globs 的真实性；失效字面量规则不能悄悄留在目录。
    def tracked(root: Path) -> set[str]:
        out = ok_git(root, "ls-files", "-z")
        return {p.decode("utf-8") for p in out.split(b"\0") if p}

    tracked_paths = tracked(ROOT)
    missing = []
    for rule in rules.RULES:
        for pattern in (*rule.get("base", ()), *rule.get("globs", ())):
            if any(ch in pattern for ch in "*?["):
                continue
            if pattern.replace("\\", "/") not in tracked_paths:
                missing.append((rule["id"], pattern))
    assert missing == [], f"规则的显式路径不在 Git tracked 树: {missing}"

    # 本次验收修正的审计目标必须同时命中真实存在文件，而非仅凭字面量存在于磁盘。
    for path in ("backend/src/agent/services/predict.py", "backend/src/agent/services/affinity.py", "backend/src/agent/tools/security_types.py", "backend/src/agent/services/turn_orchestrator.py", "backend/src/agent/core/events_bus.py", "frontend/src/services/cardReferences.ts"):
        assert path in tracked_paths, path
        assert files_plan(path)["status"] == "ok", path
    assert files_plan("package-lock.json")["warnings"][0]["code"] == "unmatched_file", "仓库没根 package-lock；改前误映射必须移除"
    wrong_security = files_plan("backend/src/agent/security/types.py")
    assert "shared-models" not in ids(wrong_security, "matched_rules"), "失效 shared-models 字面量不对应真实 security/types.py"
    assert "authorization-core" in ids(wrong_security, "matched_rules"), "该真实前缀路径仍由 authorization-core 的 glob 命中"


def test_acceptance_i1_topic_and_affinity_runtime_affects_offline_eval():
    for path in ("backend/src/agent/services/predict.py", "backend/src/agent/services/affinity.py"):
        p = files_plan(path)
        assert "offline-eval" in ids(p, "adjacent_checks"), path
        assert "offline-eval" not in ids(p, "required_checks"), "不是任何后端改动直接阻断项"
        assert "topic-eval-tests" in ids(p, "adjacent_checks"), path
        assert {"manual-offline-eval", "manual-eval-scope", "manual-eval-baseline"} <= ids(p, "manual_checks")
        assert any(c["argv"] == ["uv", "run", "--frozen", "python", "-m", "agent.eval.run"] for c in p["commands"])
        assert not any("--baseline" in c["argv"] for c in p["commands"])
    for path in ("backend/tests/test_topic_decision_evidence.py", "backend/tests/test_predictor.py", "backend/tests/test_eval_regression.py"):
        p = files_plan(path)
        assert "topic-eval-tests" in ids(p, "adjacent_checks") or "topic-eval-tests" in ids(p, "required_checks"), path
        assert "offline-eval" not in ids(p, "required_checks"), path
        assert all("-n" not in c["argv"] for c in p["commands"])
    reg = files_plan("backend/tests/test_eval_regression.py")
    assert {"offline-eval", "topic-eval-tests"} <= ids(reg, "adjacent_checks")


def test_acceptance_i2_anchor_only_manual_eval_is_conditional():
    # 仅锚点位置/生命周期不应借人工说明被无条件要求执行离线评估。
    p = files_plan("backend/src/agent/graph/anchors.py")
    assert "offline-eval" not in ids(p, "adjacent_checks")
    assert not any("agent.eval.run" in " ".join(c["argv"]) for c in p["commands"])
    baseline = next(n for n in p["manual_checks"] if n["id"] == "manual-eval-baseline")
    assert baseline["title"].startswith("只有确认实际影响且获准需要离线评估时")
    assert "不得用 --baseline 覆盖正式基线" in baseline["title"]
    assert not baseline["title"].startswith("在 backend 下"), "不能给所有锚点路径无条件的评估祈使句"
    # 真实运行策略路径仍建议离线评估作为相邻，保留条件措辞与非自动边界。
    policy = files_plan("backend/src/agent/services/params.py")
    assert "offline-eval" in ids(policy, "adjacent_checks")
    assert "只有确认实际影响且获准需要离线评估时" in checks_text(policy)


def test_acceptance_i3_frontend_auth_and_design_guard_adjacency():
    for path in ("frontend/src/components/ApprovalFacts.vue", "frontend/src/components/approval/KnowledgeApprovalBody.vue"):
        p = files_plan(path)
        assert "authorization-ui" in ids(p, "required_checks"), path
        adj = [n for n in p["adjacent_checks"] if n["id"] == "authorization-backend-adjacent"]
        assert len(adj) == 1 and any("authorization-ui-src" in r for r in adj[0]["reasons"])
        assert "authorization-tool-boundary" not in ids(p, "required_checks"), "前端授权界面不是后端执行保护的本体"
        c = adj and next(c for c in p["commands"] if "authorization-backend-adjacent" in c["check_ids"])
        assert c["cwd"] == "backend" and "tests/test_p3_d_authorization_scope.py" in c["argv"]
        assert "tests/test_sr_verify_permissions.py" in c["argv"]
        assert "manual-authorization-expansion" in ids(p, "manual_checks")
        assert "manual-board-auth-semantics" in ids(p, "manual_checks")
        assert "manual-visual-interaction" in ids(p, "manual_checks")
        assert all(c["cwd"] == "frontend" for c in p["commands"] if "authorization-ui" in c.get("check_ids", []))
    for path in ("frontend/src/design-guards.test.ts", "frontend/src/styles/tokens.test.ts"):
        q = files_plan(path)
        assert "styles-tokens-primitives" in ids(q, "required_checks"), path
        assert {"manual-visual-interaction", "manual-visual-render", "manual-visual-design"} <= ids(q, "manual_checks")
        assert all(c["cwd"] == "frontend" for c in q["commands"])


def test_acceptance_compliance_and_cross_paths_regression():
    for path in ("docs/compliance.md", "licenses/README.md", "licenses/texts/MIT.txt"):
        p = files_plan(path)
        assert "third-party-check" in ids(p, "required_checks"), path
        assert "third-party-selftest" in ids(p, "adjacent_checks"), path
        assert "manual-legal-notice" in ids(p, "manual_checks")
        assert "manual-dependency" in ids(p, "manual_checks")
        assert "third-party-selftest" not in ids(p, "required_checks")
    for path in ("scripts/licenses/build_third_party.py", "scripts/licenses/check_third_party.py"):
        p = files_plan(path)
        assert "third-party-check" in ids(p, "required_checks"), path
        assert "third-party-selftest" in ids(p, "required_checks"), path
        assert "third-party-check" not in ids(p, "adjacent_checks")
        assert len(p["commands"]) == 2
    for path in ("backend/src/agent/api/events.py", "backend/src/agent/api/bus.py", "backend/src/agent/core/events_bus.py"):
        p = files_plan(path)
        assert "redaction-output-paths" in ids(p, "required_checks"), path
        assert "event-output-adjacent" in ids(p, "adjacent_checks"), path
        assert "tests/test_acc_b_redact_stream.py" in all_command_text(p)
        assert "manual-log-exception-paths" in ids(p, "manual_checks")
    for path in ("frontend/src/services/cardReferences.ts", "backend/src/agent/services/attachments.py", "backend/src/agent/services/attachment_access.py", "frontend/src/interactive/materials.ts"):
        m = files_plan(path)
        assert "materials-references" in ids(m, "required_checks"), path
        assert "manual-board-auth-semantics" in ids(m, "manual_checks")
        assert "manual-material-read-auth" in ids(m, "manual_checks")
    for path in ("frontend/src/components/cardrefs/__tests__/r29-card-reference.test.ts", "frontend/src/interactive/__tests__/materialType.test.ts"):
        f = files_plan(path)
        assert "interactive-materials" in ids(f, "matched_rules"), path
        assert "materials-references-ui" in ids(f, "adjacent_checks"), path
        assert "tests/test_attachments_service.py" in all_command_text(f)
    for path in ("backend/src/agent/services/turn_orchestrator.py", "backend/src/agent/tools/security_types.py"):
        s = files_plan(path)
        assert "shared-models" in ids(s, "matched_rules"), path
        assert "prompt-runtime-contract" in ids(s, "adjacent_checks"), path
        assert "prompt-runtime-contract" not in ids(s, "required_checks"), path


def test_real_repo_all_command_targets_exist_and_commands_are_targeted():
    for cid, spec in rules.CHECKS.items():
        for target in spec["targets"]:
            # targets 是仓库根相对路径；cwd 只是实际建议命令的工作目录。
            assert (ROOT / target).is_file(), (cid, target, spec["cwd"])
    sample_paths = ["README.md", "AGENTS.md", "docs/SETUP.md", "docs/architecture.md", "docs/QIO-Terminology.md", "docs/product/README.md", "docs/frontend-design.md", "backend/pyproject.toml", "backend/uv.lock", "backend/src/agent/prompts.py", "backend/src/agent/questions/tool.py", "backend/src/agent/storage/migrate.py", "backend/src/agent/trace/redact.py", "backend/src/agent/interactive/materials.py", "backend/src/agent/services/retrieval.py", "backend/src/agent/security/engine.py", "frontend/package.json", "frontend/src/styles/tokens.css", "frontend/src/components/WindowChrome.vue", "scripts/check_docs.py", "licenses/overview.json", "THIRD-PARTY-NOTICES.md", "unknown-for-manual/新文件.xyz"]
    plan = sc.build_plan(sample_paths, mode="files")
    assert "target_missing" not in [w["code"] for w in plan["warnings"]]
    assert not [w for w in plan["warnings"] if w["code"] == "target_missing"]
    for c in plan["commands"]:
        text = " ".join(c["argv"])
        assert text != "pytest" and "pytest -q" not in text
        assert "vitest run" not in text or any(".test." in x or ".spec." in x for x in c["argv"])
        if "pytest" in c["argv"]:
            assert any(x.endswith(".py") or "::" in x for x in c["argv"]), c
            assert "-n" not in c["argv"] and "auto" not in c["argv"]
        assert c["cwd"] in (".", "backend", "frontend")
    # 阴性：不应有任何整套 pytest/Vitest/vue-tsc/构建/CI 派发命令。
    for c in plan["commands"]:
        assert c["argv"] not in (["npm", "test"], ["npm", "run", "build"]), c
        assert not any(x in ("gh", "cargo", "npm") and c["argv"][0] == x and c["argv"][1:2] == ["test"] for x in c["argv"])


def test_v01_no_changes_status_and_text():
    plan = sc.build_plan([], mode="worktree")
    assert plan["status"] == "ok" and plan["changed_files"] == []
    assert plan["required_checks"] == plan["adjacent_checks"] == plan["manual_checks"] == []
    assert plan["warnings"] == [] and plan["commands"] == []
    text = sc.render_text(plan)
    assert "本次修改" in text and "未检测到修改" in text and "未执行测试" in text


def test_v02_ordinary_markdown_only_docs_no_product_suite():
    plan = files_plan("README.md")
    assert "docs-consistency" in ids(plan, "required_checks")
    assert all("pytest" not in " ".join(c["argv"]) for c in plan["commands"])
    assert "manual-doc-refs" in ids(plan, "manual_checks")
    assert plan["unmatched_files"] == [] and plan["status"] == "ok"
    # 产品规范不走泛文档路径，而是产品规范专用规则。
    prod = files_plan("docs/product/README.md")
    assert "product-design-docs" in ids(prod, "matched_rules")
    assert "docs-ordinary" not in ids(prod, "matched_rules")
    assert all("pytest" not in " ".join(c["argv"]) for c in prod["commands"])


def test_v03_agents_root_and_context_contract_docs():
    plan = files_plan("AGENTS.md")
    assert "agents-root" in ids(plan, "matched_rules")
    assert ids(plan, "required_checks") == {"docs-consistency"}
    assert "manual-agent-guidance" in ids(plan, "manual_checks")
    assert "docs-checker-selftest" not in ids(plan, "required_checks")  # 改的是 AGENTS 而非检查器自身
    setup = files_plan("docs/SETUP.md")
    assert "docs-setup" in ids(setup, "matched_rules") and "manual-setup-commands" in ids(setup, "manual_checks")


def test_v04_single_backend_module_direct_narrow_scope():
    plan = files_plan("backend/src/agent/questions/tool.py")
    assert {"ask-user-tool", "ask-user-pending-store"} <= ids(plan, "required_checks")
    assert "ask-user-cross-layer" in ids(plan, "adjacent_checks")
    assert "manual-ask-user-compat" in ids(plan, "manual_checks")
    backend_cmds = [c for c in plan["commands"] if c["cwd"] == "backend"]
    ui_cmds = [c for c in plan["commands"] if c["cwd"] == "frontend"]
    assert backend_cmds and ui_cmds
    assert any("tests/test_ask_user_tool.py" in c["argv"] for c in backend_cmds)
    assert all(c["argv"][:4] == ["uv", "run", "--frozen", "pytest"] and "-q" in c["argv"] for c in backend_cmds)
    assert all(c["argv"][:3] == ["npx", "vitest", "run"] and c["argv"][3].startswith("src/__tests__/questions-") for c in ui_cmds)
    assert not any(x in ("run_backend_suite.py", "pytest") and c["argv"][-1] == "pytest" for c in plan["commands"] for x in c["argv"])
    assert "tests/test_eval_regression.py" not in all_command_text(plan)
    assert plan["status"] == "ok" and plan["unmatched_files"] == []
    # 普通样式或未命中源码不会被冒充为有直接测试。
    generic = files_plan("backend/src/agent/__init__.py")
    assert "unmatched_file" in {w["code"] for w in generic["warnings"]}
    assert generic["status"] == "needs_manual_review"


def test_v05_ordinary_frontend_style_visual_not_full_suite():
    plan = files_plan("frontend/src/styles/scroll.css")
    assert "frontend-css" in ids(plan, "matched_rules")
    assert "styles-tokens-primitives" in ids(plan, "required_checks")
    assert "manual-visual-interaction" in ids(plan, "manual_checks")
    assert plan["required_checks"] and all(c["cwd"] == "frontend" for c in plan["commands"])
    assert all(any(x.endswith(".test.ts") or x.endswith(".spec.ts") for x in c["argv"]) for c in plan["commands"])
    # 无整套 npm test / vue-tsc / 后端测试 / 离线评估
    text = " ".join(" ".join(c["argv"]) for c in plan["commands"])
    assert "vue-tsc" not in text and "npm test" not in text and "agent.eval.run" not in text
    # 组件视觉修改同样不无条件升级全套前后端。
    button = files_plan("frontend/src/components/WindowChrome.vue")
    assert "window-chrome-ui" in ids(button, "required_checks")
    assert "manual-visual-render" in ids(button, "manual_checks")
    assert "manual-visual-design" in ids(button, "manual_checks")
    assert "perf-correctness" not in ids(button, "required_checks")


def test_v06_migration_distinguishes_history_runtime_and_upgrade():
    plan = files_plan("backend/src/agent/storage/migration_p3_d.py")
    req = ids(plan, "required_checks")
    assert {"migrations-history-integrity", "migrations-execution-runtime", "migrations-upgrade-compat"} <= req
    titles = "\n".join(n["title"] for n in plan["required_checks"])
    assert "不代表真实升级" in titles or any("不代表" in n["title"] for n in plan["required_checks"])
    assert "原子性" in titles and "用户数据保留" in titles
    assert "manual-migrations-compat" in ids(plan, "manual_checks")
    assert "Golden/只追加不等于升级成功" in checks_text(plan)
    all_argv = [x for c in plan["commands"] for x in c["argv"]]
    assert "tests/test_migrations_golden.py" in all_argv
    assert "tests/test_migration_atomicity.py" in all_argv
    assert "tests/test_integ_a_migration_upgrade.py" in all_argv
    assert all(c["cwd"] == "backend" for c in plan["commands"])
    # 迁移非任意后端：不附带离线评估或全量后端。
    assert "offline-eval" not in req and "eval" not in " ".join(all_argv)


def test_v07_redaction_and_exception_paths_not_only_happy():
    plan = files_plan("backend/src/agent/trace/redact.py")
    assert "redaction-output-paths" in ids(plan, "required_checks")
    assert "trace-api-adjacent" in ids(plan, "adjacent_checks")
    assert "manual-log-exception-paths" in ids(plan, "manual_checks")
    assert "manual-redaction-coverage" in ids(plan, "manual_checks")
    text = all_command_text(plan)
    for target in ("test_log_redaction_forms.py", "test_redaction_boundaries_phase3.py", "test_acc_f_07_stream_redaction.py"):
        assert target in text
    assert "不代表所有新输出路径" not in plan["notice"]  # notice 不得误称保护完整
    assert plan["notice"].startswith("本次仅生成验证建议，未执行测试")


def test_v08_authorization_scope_and_adjacent_regression():
    plan = files_plan("backend/src/agent/security/engine.py")
    req = ids(plan, "required_checks")
    adj = ids(plan, "adjacent_checks")
    assert "authorization-scope-engine" in req and "authorization-approval-flow" in req
    assert {"authorization-tool-boundary", "authorization-ui"} <= adj
    assert "redaction-output-paths" in adj or "redaction-output-paths" in req
    assert "manual-authorization-expansion" in ids(plan, "manual_checks")
    assert "重新审批" in checks_text(plan)
    # 工具授权类不是互动板材料授权：不应误把两类安全语义混在一起。
    assert "manual-board-auth-semantics" not in ids(plan, "manual_checks")
    assert "manual-authorization-expansion" in ids(plan, "manual_checks")
    assert "offline-eval" not in req and "perf-correctness" not in req and "eval_regression" not in all_command_text(plan)


def test_v09_terminology_prompt_doc_assembly_payload_and_behavior_are_distinct():
    plan = files_plan("backend/src/agent/prompts.py")
    req = ids(plan, "required_checks")
    assert {"terminology-contract-excerpt", "terminology-prompt-assembly", "terminology-tool-payload"} <= req
    assert "terminology-topic-switch" in ids(plan, "adjacent_checks")
    assert "manual-prompt-behavior" in ids(plan, "manual_checks")
    assert "manual-prompt-manual-excerpt" in ids(plan, "manual_checks")
    doc = files_plan("docs/QIO-Terminology.md")
    assert "terminology-contract-excerpt" in ids(doc, "required_checks")
    assert "terminology-prompt-assembly" in ids(doc, "required_checks")  # 文档改术语后建议核对提示词源装配
    text = checks_text(plan)
    assert "fake provider" in text and "真实模型" in text and "手工维护" in text and "不自动注入" in text
    assert "real-model" not in all_command_text(plan) and "真实模型" not in all_command_text(plan)
    assert "mock provider" not in all_command_text(plan) and "agent.eval.run" not in all_command_text(plan)
    # 仅改术语规范 Markdown 时不声称整套生产实现测试都受影响，但建议核对术语与提示词装配。
    assert "docs-checker-selftest" not in ids(doc, "required_checks") and "docs-consistency" in ids(doc, "required_checks")
    # 纯 Markdown 规范改动不应冒称已运行所有术语/生产实现测试为 required-prompt-run。
    assert "commands" not in doc or doc["commands"]
    assert len(doc["commands"]) >= 1


def test_v10_ask_user_tool_pending_save_resume_graph():
    for path in ("backend/src/agent/questions/tool.py", "backend/src/agent/questions/store.py", "backend/src/agent/questions/runtime.py"):
        plan = files_plan(path)
        assert {"ask-user-tool", "ask-user-pending-store"} <= ids(plan, "required_checks"), path
        assert "ask-user-cross-layer" in ids(plan, "adjacent_checks")
        manual_ids = ids(plan, "manual_checks")
        assert "manual-ask-user-compat" in manual_ids
    titles = "\n".join(n["title"] + "\n" + "\n".join(n["reasons"]) for n in plan["required_checks"])
    assert "暂停" in titles and "待答" in titles and "答案保存" in titles and "续作" in titles
    assert "manual-visual-interaction" in ids(plan, "manual_checks")
    assert "ask-user-backend-adjacent" in ids(plan, "adjacent_checks")
    assert "questions-ui" in ids(plan, "adjacent_checks")
    assert any(c["cwd"] == "frontend" for c in plan["commands"]), "相邻分层仍应有提问前端定向命令，但不冒充后端直接回归"
    # 前端命令只指向提问 spec，不自动整套前端。后端直接命令仍覆盖工具/待答。
    assert all(c["argv"][:3] == ["npx", "vitest", "run"] and all(x.endswith(".spec.ts") or x.endswith(".test.ts") for x in c["argv"][3:]) for c in plan["commands"] if c["cwd"] == "frontend")
    assert all(c["argv"][:4] == ["uv", "run", "--frozen", "pytest"] for c in plan["commands"] if c["cwd"] == "backend")
    # 前端提问入口也建议对应前端测试与视觉核对，但不自动启动完整前端测试。
    ui = files_plan("frontend/src/components/questions/AskUserModal.vue")
    # 提问前端改动先跑对应组件测试；后端工具/待答/续作另作相邻，不冒充同一层直接回归。
    assert "questions-ui-src" in ids(ui, "matched_rules")
    assert "questions-backend" not in ids(ui, "matched_rules")
    assert "ask-user-backend-adjacent" in ids(ui, "adjacent_checks"), "修改提问前端也必须关联后端待答/保存/续作的相邻回归"
    assert "questions-ui" in ids(ui, "required_checks"), "前端提问组件改动的直接测试属前端定向状态/弹窗测试"
    assert "ask-user-tool" not in ids(ui, "required_checks")
    assert {c["cwd"] for c in ui["commands"]} == {"frontend", "backend"}
    assert any(c["cwd"] == "frontend" and c["argv"][:3] == ["npx", "vitest", "run"] for c in ui["commands"])
    assert any(c["cwd"] == "backend" and "tests/test_ask_user_resume.py" in c["argv"] for c in ui["commands"])
    assert "manual-visual-interaction" in ids(ui, "manual_checks")
    assert "manual-ask-user-compat" in ids(ui, "manual_checks")


def test_v11_interactive_materials_inclusion_references_and_auth_semantics():
    plan = files_plan("backend/src/agent/interactive/materials.py")
    assert "materials-references" in ids(plan, "required_checks")
    assert "materials-history-context" in ids(plan, "adjacent_checks")
    assert {"manual-board-auth-semantics", "manual-material-read-auth"} <= ids(plan, "manual_checks")
    text = checks_text(plan)
    for phrase in ("用户是否允许 QIO 读取材料", "当前卡是否纳入", "隐藏状态", "已确认历史授权", "修改资格不等于读取资格"):
        assert phrase in text, phrase
    assert "产品目标" not in plan["notice"] and "manual-board-auth-semantics" in ids(plan, "manual_checks")
    assert "manual-material-read-auth" in ids(plan, "manual_checks")
    assert "offline-eval" not in ids(plan, "required_checks") and "eval.run" not in all_command_text(plan)


def test_v12_topic_or_retrieval_eval_only_when_runtime_policy_affected():
    # 话题判断/检索运行参数确实影响离线评估；仅建议，不自动执行也不含 --baseline。
    for path in ("backend/src/agent/services/topic_decision.py", "backend/src/agent/services/params.py", "backend/src/agent/services/decay.py", "backend/src/agent/services/injection.py"):
        p = files_plan(path)
        assert "offline-eval" in ids(p, "adjacent_checks"), path
        assert "manual-offline-eval" in ids(p, "manual_checks")
        assert "manual-eval-baseline" in ids(p, "manual_checks")
        cmd = [c for c in p["commands"] if c["check_id"] == "offline-eval" or "offline-eval" in c.get("check_ids", [])]
        assert cmd and cmd[0]["cwd"] == "backend" and cmd[0]["argv"] == ["uv", "run", "--frozen", "python", "-m", "agent.eval.run"]
        assert "--baseline" not in cmd[0]["argv"]
        assert "topic-eval-tests" in ids(p, "adjacent_checks") and "topic-eval-tests" not in ids(p, "required_checks")
    # 锚点位置/生命周期有真实行为测试，不应把所有锚点相关文件都升级为整套离线评估。
    ap = files_plan("backend/src/agent/graph/anchors.py")
    assert "anchor-continuation-lifecycle" in ids(ap, "required_checks")
    assert "offline-eval" not in ids(ap, "required_checks") and "offline-eval" not in ids(ap, "adjacent_checks")
    assert "offline-eval" not in ids(ap, "adjacent_checks")
    assert "topic-eval-tests" not in ids(ap, "adjacent_checks")
    assert "manual-anchor-eval-scope" in ids(ap, "manual_checks")
    assert "tests/test_anchor_lifecycle.py" in all_command_text(ap)
    assert "tests/test_eval_regression.py" not in all_command_text(ap)
    assert not any(c["argv"][-5:] == ["python", "-m", "agent.eval.run"] for c in ap["commands"])
    # 其余相关运行路径按实际影响推荐评估作为相邻；普通局部无评估、无整套。
    for path in ("backend/src/agent/services/topic_application.py", "backend/src/agent/services/context.py", "backend/src/agent/memory/index.py"):
        p = files_plan(path)
        assert "offline-eval" not in ids(p, "required_checks")
        assert "offline-eval" not in ids(p, "adjacent_checks")
        assert "tests/test_eval_regression.py" not in all_command_text(p)
    # retrieval.py 实际决定检索排序权重；建议相关评估作为相邻回归而非 required，且不自动执行整套。
    rp = files_plan("backend/src/agent/services/retrieval.py")
    assert "offline-eval" in ids(rp, "adjacent_checks") and "offline-eval" not in ids(rp, "required_checks")
    assert "topic-eval-tests" in ids(rp, "adjacent_checks"), "影响检索/注入路径时可相邻核对指标回归测试"
    assert any("tests/test_eval_regression.py" in c["argv"] for c in rp["commands"])
    eval_cmd = [c for c in rp["commands"] if "offline-eval" in c.get("check_ids", [])]
    assert len(eval_cmd) == 1
    assert not any("agent.eval.run" in " ".join(c["argv"]) for c in rp["commands"] if c is not eval_cmd[0])
    assert all(c["cwd"] == "backend" and c["argv"][:2] == ["uv", "run"] for c in rp["commands"])
    assert all(any(x.endswith(".py") for x in c["argv"]) or c["argv"][-2:] == ["-m", "agent.eval.run"] for c in rp["commands"])
    assert "offline-eval" not in [c["check_id"] for c in rp["commands"] if c is not eval_cmd[0]]
    generic = files_plan("backend/src/agent/services/reset_credentials.py")
    assert "offline-eval" not in ids(generic, "required_checks") and "offline-eval" not in ids(generic, "adjacent_checks")
    assert "manual-offline-eval" not in ids(generic, "manual_checks")
    # 检索排序或注入期选择影响离线样本时：建议相关评估作为相邻核对，但不推荐整套评估为 required。
    for path in ("backend/src/agent/services/decay.py", "backend/src/agent/services/injection.py", "backend/src/agent/selector/selector.py"):
        rp = files_plan(path)
        assert "offline-eval" not in ids(rp, "required_checks"), path
        assert "offline-eval" in ids(rp, "adjacent_checks"), path
        assert "manual-eval-baseline" in ids(rp, "manual_checks"), path
        assert "manual-eval-apply-scope" in ids(rp, "manual_checks"), path


def test_v13_dependency_declarations_and_compliance():
    for path in ("backend/uv.lock", "frontend/package-lock.json", "frontend/src-tauri/Cargo.lock", "frontend/src-tauri/Cargo.toml", "backend/pyproject.toml", "THIRD-PARTY-NOTICES.md"):
        plan = files_plan(path)
        assert "third-party-check" in ids(plan, "required_checks"), path
        assert "third-party-selftest" in ids(plan, "adjacent_checks"), path
        assert "manual-dependency" in ids(plan, "manual_checks")
        assert plan["commands"]
        assert any("check_third_party.py" in " ".join(c["argv"]) for c in plan["commands"])
        assert "npm ci" not in all_command_text(plan) and "build_third_party.py" not in all_command_text(plan)
        assert "offline-eval" not in ids(plan, "required_checks")
    # 普通进度模板文档不加测试，仅文档一致性+人工引用；避免命中全产品测试。
    docs = files_plan("licenses/overrides.json")
    assert "third-party-check" in ids(docs, "required_checks")


def test_v14_mixed_front_backend_merges_and_dedups_commands():
    plan = files_plan("backend/src/agent/questions/tool.py", "frontend/src/components/questions/AskUserModal.vue", "README.md")
    assert set(plan["changed_files"]) == {"backend/src/agent/questions/tool.py", "frontend/src/components/questions/AskUserModal.vue", "README.md"}
    cwds = {c["cwd"] for c in plan["commands"]}
    assert {"backend", "frontend", "."} <= cwds
    assert {"questions-backend", "questions-ui-src", "docs-ordinary"} <= ids(plan, "matched_rules")
    pairs = [(c["cwd"], tuple(c["argv"])) for c in plan["commands"]]
    assert len(pairs) == len(set(pairs)), "不同规则重复推荐相同命令"
    # 多规则命中同一检查（redact 与 tests）也不重复分层。
    all_ids = [n["id"] for k in ("required_checks", "adjacent_checks", "manual_checks") for n in plan[k]]
    assert len(all_ids) == len(set(all_ids))
    assert plan["status"] == "ok"
    assert "未执行测试" in plan["notice"]


def test_v15_unrecognized_never_silently_ignored():
    for path in ("weird-file.xyz", "backend/src/agent/unknown_leaf.py", "assets/no-such-extension.qqq"):
        plan = files_plan(path)
        assert plan["changed_files"] == [path]
        assert plan["unmatched_files"] == [path]
        assert plan["status"] == "needs_manual_review"
        assert "unmatched_file" in {w["code"] for w in plan["warnings"]}
        assert not plan["commands"] and not plan["required_checks"] and not plan["adjacent_checks"]
        assert path in sc.render_text(plan) and "未确定范围" in sc.render_text(plan)
        assert "未检测到修改" not in sc.render_text(plan)


def test_v16_mixed_known_and_unknown_keeps_unknown():
    plan = files_plan("docs/architecture.md", "unknown/专题 资料.unknown")
    assert plan["changed_files"] == ["docs/architecture.md", "unknown/专题 资料.unknown"]
    assert plan["unmatched_files"] == ["unknown/专题 资料.unknown"]
    assert "docs-architecture" in ids(plan, "matched_rules")
    assert "docs-consistency" in ids(plan, "required_checks")
    assert plan["status"] == "needs_manual_review"
    assert "manual-arch-callers" in ids(plan, "manual_checks")
    assert len(plan["warnings"]) == 1 and plan["warnings"][0]["code"] == "unmatched_file"


def test_v17_worktree_deletion_and_rename_keep_old_paths(repo: Path):
    ok_git(repo, "mv", "old-module.txt", "renamed-module.txt")
    got = sc.git_changed_files(cwd=repo)
    assert got == ["old-module.txt", "renamed-module.txt"], got
    ok_git(repo, "add", "-A")
    ok_git(repo, "commit", "-m", "rename")
    # 提交后再改一个不同文件：base 分支差异带入两个重命名路径与工作树新改动。
    (repo / "base.txt").write_text("staged+unstaged\n", encoding="utf-8")
    got = sc.git_changed_files(cwd=repo, base="main")
    assert got == ["base.txt", "old-module.txt", "renamed-module.txt"], got
    # 删除必须保留已删除路径。
    ok_git(repo, "rm", "renamed-module.txt")
    ok_git(repo, "commit", "-m", "delete")
    got = sc.git_changed_files(cwd=repo, base="main")
    # HEAD 中先改名后删除：最终 diff 只应保留原路径删除，不应臆造最终树中已不存在的目标路径。
    assert got == ["base.txt", "old-module.txt"], got


def test_v17_real_rule_deleted_backend_path_shows_target_missing(tmp_path: Path):
    fake_root = tmp_path / "only_forward"
    fake_root.mkdir()
    (fake_root / "scripts").mkdir()
    (fake_root / "scripts" / "check_docs.py").write_text("", encoding="utf-8")
    plan = sc.build_plan(["backend/src/agent/questions/tool.py"], mode="files", root=fake_root)
    miss = [w for w in plan["warnings"] if w["code"] == "target_missing"]
    assert miss, plan["warnings"]
    assert any("test_ask_user_tool.py" in w["message"] for w in miss)
    assert plan["commands"] == []
    assert plan["status"] == "needs_manual_review"
    assert "ask-user-tool" in ids(plan, "required_checks"), "检查项应保留但撤回虚假可执行命令"
    assert plan["required_checks"][0]["reasons"]


def test_v18_unicode_space_special_paths_normalized_and_deduped():
    raw = ["docs/中文 目录/说明 $1.md", r"docs\中文 目录\说明 $1.md", "./docs/./中文 目录/说明 $1.md"]
    assert sc.normalize_repo_path(raw[0]) == "docs/中文 目录/说明 $1.md"
    plan = files_plan(*raw)
    assert plan["changed_files"] == ["docs/中文 目录/说明 $1.md"], "Git/Windows 分隔符与重复输入应统一且只保留一次"
    assert plan["unmatched_files"] == [], "合法中文 Markdown 路径应识别为普通文档"
    assert ids(plan, "matched_rules") == {"docs-ordinary"}
    assert "manual-doc-refs" in ids(plan, "manual_checks")
    raw_unknown = files_plan("资料/中文 目录/说明 $1.qqq")
    assert raw_unknown["unmatched_files"] == ["资料/中文 目录/说明 $1.qqq"]
    assert "manual-doc-refs" not in ids(raw_unknown, "manual_checks")  # 未识别路径不臆造文档建议
    docs = files_plan("docs/中文 目录/说明 $1.md", "docs/product/board access '引号'.md")
    assert "docs-product" not in ids(docs, "matched_rules")
    assert "product-design-docs" in ids(docs, "matched_rules")
    assert "docs-ordinary" in ids(docs, "matched_rules")
    assert "docs/product/board access '引号'.md" in docs["changed_files"]
    assert docs["unmatched_files"] == [] and docs["status"] == "ok"
    assert docs["commands"] and all(c["argv"][:3] == ["python", "-B", "scripts/check_docs.py"] for c in docs["commands"])
    # 命令字段保持 argv 对象，路径原样保留不拆词；只表达已识别安全入口，不把用户路径拼入 Shell。
    assert all("中文" not in " ".join(c["argv"]) and "'引号'" not in " ".join(c["argv"]) for c in docs["commands"])


def test_v18_git_fixture_unicode_spaces_special_names(repo: Path):
    dir_ = repo / "专题 资料"
    dir_.mkdir()
    name = "说明 '引号' $dollar 中文.md"
    (dir_ / name).write_text("新内容\n", encoding="utf-8")
    ok_git(repo, "add", "专题 资料", "--", f"专题 资料/{name}")
    got = sc.git_changed_files(cwd=repo)
    assert got == [f"专题 资料/{name}"], got
    (dir_ / name).write_text("新内容2\n", encoding="utf-8")
    plan = sc.build_plan(sc.git_changed_files(cwd=repo), mode="worktree")
    assert plan["changed_files"] == [f"专题 资料/{name}"] and "docs-consistency" in ids(plan, "required_checks")
    # 特殊路径是数据不是 Shell：推荐命令仍是真实脚本 argv，不包含用户路径。
    assert all(name not in " ".join(c["argv"]) for c in plan["commands"])


def test_v19_git_and_base_failures_never_empty_success(tmp_path: Path, repo: Path):
    not_repo = tmp_path / "notrepo"
    not_repo.mkdir()
    with pytest.raises(sc.GitError):
        sc.git_changed_files(cwd=not_repo)
    with pytest.raises(sc.GitError):
        sc.git_changed_files(cwd=repo, base="definitely-no-such-ref")
    with pytest.raises(sc.InputError):
        sc.git_changed_files(cwd=repo, base="--help")
    with pytest.raises(sc.InputError):
        sc.git_changed_files(cwd=repo, base="")
    # 无共同祖先的孤立分支：merge-base 失败，不当成空差异。
    ok_git(repo, "checkout", "--orphan", "unrelated")
    ok_git(repo, "add", "-A")
    ok_git(repo, "commit", "-m", "orphan")
    with pytest.raises(sc.GitError) as excinfo:
        sc.git_changed_files(cwd=repo, base="main")
    assert excinfo.value.code in {"merge_base_failed", "git_error"}
    # CLI 错误路径：退出码非 0 且 JSON error 有可读错误，不是 status=ok changed_files=[]。
    rc = sc.main(["--base", "definitely-no-such-ref", "--json"], cwd=repo)
    assert rc != 0
    rc = sc.main(["--base", "--json"], cwd=repo)
    assert rc == 2
    rc = sc.main(["--json"], cwd=not_repo)
    assert rc == 3


def test_v19_cli_json_error_for_git_unavailable(monkeypatch, capsys, repo: Path):
    def fail_git(*args, **kwargs):
        raise sc.GitError("无法启动本机 Git，不能确定修改范围", code="git_unavailable")
    monkeypatch.setattr(sc, "git_changed_files", fail_git)
    rc = sc.main(["--json"], cwd=repo)
    assert rc == 3
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "error" and payload["error"]["code"] == "git_unavailable"
    assert "changed_files" not in payload


def test_v20_json_stable_fields_parseable_and_matches_text(capsys):
    argv = ["--files", "backend/src/agent/questions/tool.py", "--json"]
    rc = sc.main(argv)
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert {"schema_version", "rules_version", "mode", "status", "changed_files", "matched_rules",
            "required_checks", "adjacent_checks", "manual_checks", "unmatched_files", "warnings",
            "commands", "notice"} <= set(payload)
    assert payload["schema_version"] == 1 and payload["rules_version"] == rules.RULES_VERSION
    assert payload["mode"] == "files" and payload["status"] == "ok"
    assert sc.main(["--files", "backend/src/agent/questions/tool.py"]) == 0
    text = capsys.readouterr().out
    rendered = sc.render_text(payload)
    for key in ("required_checks", "adjacent_checks", "manual_checks"):
        for check in payload[key]:
            assert check["title"] in text
    for c in payload["commands"]:
        assert sc._command_display(c) in text
    assert rendered.splitlines()[0] == text.splitlines()[0] == "本次修改"
    assert text.strip() == rendered.strip()
    # JSON 稳定：同一输入两次规范化顺序一致（缩进后比较）。
    first = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    assert sc.main(argv) == 0
    second = json.dumps(json.loads(capsys.readouterr().out), ensure_ascii=False, sort_keys=True)
    assert first == second
    assert payload["notice"] in text and "未执行测试" in payload["notice"]


def test_v21_missing_command_target_warns_and_does_not_offer_executable(tmp_path: Path):
    root = tmp_path / "repo_slice"
    (root / "scripts").mkdir(parents=True)
    (root / "scripts" / "check_docs.py").write_text("", encoding="utf-8")
    (root / "backend" / "tests").mkdir(parents=True)
    plan = sc.build_plan(["AGENTS.md", "backend/src/agent/trace/redact.py"], mode="files", root=root)
    assert any(w["code"] == "target_missing" for w in plan["warnings"])
    assert plan["status"] == "needs_manual_review"
    for c in plan["commands"]:
        assert c["argv"][-1] == "scripts/check_docs.py", "仅仍完整的目标命令可输出"
    assert "backend" not in {c["cwd"] for c in plan["commands"]}
    assert "redaction-output-paths" in ids(plan, "required_checks")
    assert "未执行" in sc.render_text(plan)
    # 负例：空输出不能伪装成无修改。
    assert "未检测到修改" not in sc.render_text(plan) and plan["changed_files"]


def test_v21_rule_target_symlink_outside_rejected(tmp_path: Path):
    root = tmp_path / "symlinked"
    (root / "scripts").mkdir(parents=True)
    outside = tmp_path / "outside.py"
    outside.write_text("should not be read", encoding="utf-8")
    link = root / "scripts" / "check_docs.py"
    try:
        link.symlink_to(outside)
    except (OSError, NotImplementedError):
        pytest.skip("当前 Windows 环境不允许创建文件符号链接")
    plan = sc.build_plan(["docs/SETUP.md"], mode="files", root=root)
    assert plan["commands"] == []
    assert any(w["code"] == "target_missing" for w in plan["warnings"])


def test_v22_worktree_staged_unstaged_untracked_same_file_no_duplicates(repo: Path):
    # staged 添加 + 再 unstaged 修改同一文件（porcelain XY 常为 AM / MM）。
    (repo / "base.txt").write_text("staged line\nline two\nline three\n", encoding="utf-8")
    ok_git(repo, "add", "--", "base.txt")
    (repo / "base.txt").write_text("staged then worktree\nline two\nline three\n", encoding="utf-8")
    # 未暂存的另一个文件。
    (repo / "old-module.txt").write_text("unstaged only\n", encoding="utf-8")
    # 未跟踪目录必须递归展开，不只是目录名；忽略文件不应出现。
    (repo / "untracked dir" / "子目录").mkdir(parents=True)
    (repo / "untracked dir" / "子目录" / "新 文件.txt").write_text("new\n", encoding="utf-8")
    (repo / ".gitignore").write_text("ignored/\n", encoding="utf-8")
    (repo / "ignored").mkdir()
    (repo / "ignored" / "忽略.txt").write_text("ignored\n", encoding="utf-8")
    got = sc.git_changed_files(cwd=repo)
    assert got == [".gitignore", "base.txt", "old-module.txt", "untracked dir/子目录/新 文件.txt"], got
    assert len(got) == len(set(got)) == 4
    assert ".gitignore" in got and "ignored/忽略.txt" not in got
    # 同一个文件 stage 与 unstaged 的记录只算一次。
    status = ok_git(repo, "status", "--porcelain=v1", "-z", "--untracked-files=all")
    assert status.count(b"base.txt") == 1
    # 提交后 base diff 不丢掉仍保留的本地修改。
    ok_git(repo, "add", "--", "old-module.txt", ".gitignore")
    ok_git(repo, "commit", "-m", "stage some")
    more = sc.git_changed_files(cwd=repo, base="main")
    assert {"base.txt", "old-module.txt", ".gitignore", "untracked dir/子目录/新 文件.txt"} <= set(more)
    assert len(more) == len(set(more))


def test_v22_default_worktree_not_committed_branch_only(repo: Path):
    (repo / "base.txt").write_text("committed change\n", encoding="utf-8")
    ok_git(repo, "add", "base.txt")
    ok_git(repo, "commit", "-m", "feature commit")
    assert sc.git_changed_files(cwd=repo) == [], "默认仅工作目录：分支已提交但当前无修改不是工作树修改"
    assert sc.git_changed_files(cwd=repo, base="main") == ["base.txt"], "--base 才包含分支已提交差异"


def test_v24_no_recommended_command_execution_network_or_worktree_write(repo: Path, monkeypatch, tmp_path: Path):
    (repo / "base.txt").write_text("changed\n", encoding="utf-8")
    before_status = ok_git(repo, "status", "--porcelain=v1", "-z", "--untracked-files=all")
    before_files = sorted(str(p.relative_to(repo)) for p in repo.rglob("*"))
    calls: list = []
    real_run = subprocess.run

    def guarded_run(args, *p, **kw):
        calls.append(args)
        # 选择器只应通过本机 git 读取；任何测试/pytest/uv/vitest/node/python 命令执行都是失败。
        if isinstance(args, list) and args and str(args[0]) != "git":
            raise AssertionError(f"选择器尝试执行非 Git 命令: {args!r}")
        return real_run(args, *p, **kw)

    def no_net(*p, **kw):
        raise AssertionError("选择器不得联网")
    monkeypatch.setattr(sc.subprocess, "run", guarded_run)
    import socket
    monkeypatch.setattr(socket, "create_connection", no_net)
    monkeypatch.setattr(socket, "getaddrinfo", no_net)
    rc = sc.main(["--json"], cwd=repo)
    assert rc == 0
    rc2 = sc.main(["--base", "main", "--json"], cwd=repo)
    assert rc2 == 0
    assert sc.main(["--files", "backend/src/agent/trace/redact.py", "--json"]) == 0
    assert calls and all(c[:2] == ["git", "--no-optional-locks"] or c[0] == "git" for c in calls), calls
    assert all("fetch" not in c and "pull" not in c and "remote" not in c for c in calls)
    assert all("core.fsmonitor=false" in c or "git" == c[0] for c in calls)
    after_status = ok_git(repo, "status", "--porcelain=v1", "-z", "--untracked-files=all")
    after_files = sorted(str(p.relative_to(repo)) for p in repo.rglob("*"))
    assert after_status == before_status and after_files == before_files
    # 真实仓库只做无写入的 --files 显式输入，不能变脏。
    worktree_status = ok_git(ROOT, "status", "--porcelain=v1", "-z", "--untracked-files=all")
    rc3 = sc.main(["--files", "AGENTS.md", "--json"])
    assert rc3 == 0
    assert ok_git(ROOT, "status", "--porcelain=v1", "-z", "--untracked-files=all") == worktree_status


def test_v24_render_and_plan_never_execute_or_open_network(monkeypatch, repo: Path):
    import socket
    def boom(*a, **kw):
        raise AssertionError("计划生成/渲染不得执行子进程或联网")
    monkeypatch.setattr(sc.subprocess, "run", boom)
    monkeypatch.setattr(socket, "create_connection", boom)
    monkeypatch.setattr(socket, "getaddrinfo", boom)
    plan = sc.build_plan(["backend/src/agent/services/retrieval.py", "README.md"], mode="files")
    rendered = sc.render_text(plan)
    assert rendered and "未执行测试" in rendered
    with pytest.raises(AssertionError):
        sc.subprocess.run(["pytest"])  # 确认哨兵可观测：如果生产实现调用 run 会在此可见而非被吞。
    with pytest.raises(AssertionError):
        socket.create_connection(("127.0.0.1", 1))


@pytest.mark.parametrize("bad", ["", "   ", "/etc/passwd", r"C:\Users\x\secret", "//server/share/a", "../outside.py", "a/../../escape", "a\x00b", "a\nb", "docs/", ".git/config", "x/.GIT/hooks"])
def test_v18_invalid_explicit_paths_rejected(bad: str):
    with pytest.raises(sc.InputError):
        sc.normalize_repo_path(bad)
    with pytest.raises(sc.InputError):
        files_plan(bad)


def test_invalid_cli_inputs_and_usage_json(capsys):
    assert sc.main(["--files", "../outside.md"]) == 2
    assert capsys.readouterr().out == ""
    assert sc.main(["--json", "--files", "../outside.md"]) == 2
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "error" and payload["error"]["code"] == "input_error"
    assert sc.main(["--base", "main", "--files", "a.md", "--json"]) == 2
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "error" and payload["error"]["code"] == "input_error"
    assert sc.main(["--definitely-bogus", "--json"]) == 2
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "error" and payload["error"]["code"] == "input_error"
    assert sc.main(["--base", "--json"]) == 2
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "error"


def test_files_need_not_exist_and_mode_prioritizes_files_over_git(tmp_path: Path):
    # 在非 Git 临时目录执行 --files 预判也可用；不读取仓库外内容。
    plan_args = ["--files", r"docs\新增 尚未存在.md", "--json"]
    rc = sc.main(plan_args, cwd=tmp_path)
    assert rc == 0
    # 没有 capsys：直接公共 API 验证预判语义
    p = sc.build_plan(["docs/新增 尚未存在.md"], mode="files")
    assert p["changed_files"] == ["docs/新增 尚未存在.md"]
    assert "docs-consistency" in ids(p, "required_checks") and "manual-doc-refs" in ids(p, "manual_checks")
    assert "unmatched_file" not in {w["code"] for w in p["warnings"]}


def test_base_resolves_mergebase_and_local_ref_not_remote(repo: Path, monkeypatch):
    # 分支前进后本地 main 也前进：base 差异取共同祖先，仅纳入 feature 独有与合并后尚在工作树的差异。
    (repo / "base.txt").write_text("feature\n", encoding="utf-8")
    ok_git(repo, "add", "base.txt")
    ok_git(repo, "commit", "-m", "feature edit")
    ok_git(repo, "switch", "main")
    (repo / "old-module.txt").write_text("main moved\n", encoding="utf-8")
    ok_git(repo, "add", "old-module.txt")
    ok_git(repo, "commit", "-m", "main moved")
    ok_git(repo, "switch", "feature")
    (repo / "main-only.txt").write_text("on main\n", encoding="utf-8")
    ok_git(repo, "add", "main-only.txt")
    ok_git(repo, "commit", "-m", "main-only on feature")
    common = ok_git(repo, "merge-base", "main", "HEAD").decode().strip()
    direct_names = {ln for ln in ok_git(repo, "diff", "--name-only", "main", "HEAD").decode().splitlines() if ln.strip()}
    got = sc.git_changed_files(cwd=repo, base="main")
    direct_names = {ln for ln in ok_git(repo, "diff", "--name-only", "main", "HEAD").decode().splitlines() if ln.strip()}
    assert got == ["base.txt", "main-only.txt"], got
    assert {"base.txt", "main-only.txt", "old-module.txt"} == direct_names, direct_names
    # 若错用直接 diff 而非 merge-base，main 独有的 old-module.txt 也会出现；共同祖先之后 feature 的 base.txt/main-only.txt 才入范围。
    assert set(got) == direct_names - {"old-module.txt"}
    assert common and "offline" not in got
    # 非 HEAD 的本地 ref 可用，但必须存在且为提交；不 fetch。
    assert sc.git_changed_files(cwd=repo, base=common) == ["base.txt", "main-only.txt"]
    calls: list = []
    real_git = sc._git
    def record_git(cwd, args, **kw):
        calls.append(list(args))
        return real_git(cwd, args, **kw)
    monkeypatch.setattr(sc, "_git", record_git)
    sc.git_changed_files(cwd=repo, base="main")
    assert any(args[:2] == ["merge-base", "main"] or (len(args) >= 3 and args[0] == "merge-base") for args in calls)
    # 无 fetch、无写命令。
    for args in calls:
        assert "fetch" not in args and "pull" not in args and "remote" not in args


def test_and_base_mergebase_with_worktree_union(repo: Path):
    (repo / "base.txt").write_text("committed feature\n", encoding="utf-8")
    ok_git(repo, "add", "base.txt")
    ok_git(repo, "commit", "-m", "feature")
    (repo / "old-module.txt").write_text("dirty\n", encoding="utf-8")
    rc = sc.main(["--base", "main", "--json"], cwd=repo)
    assert rc == 0
    # main() 使用真实规则根；只需验证合并产物的构建。JSON 输出不在此捕，调用 API 与文本路径分别验证。
    items = sc.git_changed_files(cwd=repo, base="main")
    assert items == ["base.txt", "old-module.txt"]


def test_main_cwd_only_git_and_real_rules_docs_json(capsys, tmp_path: Path):
    rc = sc.main(["--files", "docs/新增 尚未存在.md", "--json"], cwd=tmp_path)
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["mode"] == "files" and payload["changed_files"] == ["docs/新增 尚未存在.md"]
    assert "docs-setup" not in ids(payload, "matched_rules") and "docs-ordinary" in ids(payload, "matched_rules")
    assert all(c["argv"] == ["python", "-B", "scripts/check_docs.py"] for c in payload["commands"])


def test_docs_files_targets_real_example_database_and_mixed():
    # 普通文档/功能/数据库/跨模块/未知的少量代表输入输出用于最终报告。
    doc = sc.render_text(files_plan("docs/SETUP.md"))
    func = sc.render_text(files_plan("backend/src/agent/questions/tool.py"))
    db = sc.render_text(files_plan("backend/src/agent/storage/migration_p3_d.py"))
    mixed = sc.render_text(files_plan("backend/src/agent/trace/redact.py", "frontend/src/styles/tokens.css", "README.md"))
    unknown = sc.render_text(files_plan("unknown/new.qqq"))
    assert doc.splitlines()[0] == "本次修改" and doc.splitlines()[1].strip() == "docs/SETUP.md"
    assert "docs-consistency" in ids(files_plan("docs/SETUP.md"), "required_checks")
    assert "未执行测试" in func and "未执行测试" in db and "未执行测试" in mixed and "未执行测试" in unknown
    assert "offline-eval" not in ids(files_plan("README.md"), "required_checks")
    assert "migrations-history-integrity" in ids(files_plan("backend/src/agent/storage/migration_p3_d.py"), "required_checks")
    assert "redaction-output-paths" in ids(files_plan("backend/src/agent/trace/redact.py", "frontend/src/styles/tokens.css", "README.md"), "required_checks")
    assert "manual-visual-interaction" in ids(files_plan("frontend/src/styles/tokens.css"), "manual_checks")
    assert "unknown/new.qqq" in unknown and "未确定范围" in unknown
