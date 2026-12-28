"""轻量、只读的验证建议规则表（Phase 4，schema v1）。

这是验证映射的唯一维护来源；select_checks.py 只负责范围识别、合并和渲染。
规则仅按仓库相对路径匹配：路径命中说明“建议检查这里”，不证明运行期依赖、
授权已完整保护或产品目标已经实现。共享模块、权限、迁移与视觉语义仍需核对
实际调用方与人工判断。每条规则给出：直接相关（required）、相邻回归（adjacent）、
人工核对（manual）及可复制到终端执行的命令引用；命令是 argv，不拼 Shell。

新增规则：先确认目标文件在真实工作树中存在，再添加 CHECKS（含 argv/targets）
和 RULES；不要加入整套 pytest/Vitest 或 [skip ci] 的 CI 指令。命令目标缺失时
选择器会告警并撤回命令，不会把已失效路径当成可执行建议。
"""

from __future__ import annotations

RULES_VERSION = "phase4-v2"


def _backend(*files: str) -> list[str]:
    return ["uv", "run", "--frozen", "pytest", *[f"tests/{name}.py" for name in files], "-q"]


def _frontend(*files: str) -> list[str]:
    return ["npx", "vitest", "run", *files]


def _root(*files: str) -> list[str]:
    return ["python", "-B", *files]


CHECKS: dict[str, dict[str, object]] = {
    # ---- 文档与入口 ----
    "docs-consistency": {
        "title": "文档一致性检查（覆盖有限，不代表业务语义正确）",
        "cwd": ".", "argv": _root("scripts/check_docs.py"),
        "targets": ["scripts/check_docs.py"],
    },
    "docs-checker-selftest": {
        "title": "文档检查器自检（受控注入缺陷，确认检查自身会报错）",
        "cwd": ".", "argv": _root("scripts/check_docs.py", "--selftest"),
        "targets": ["scripts/check_docs.py"],
    },
    "selector-selftest": {
        "title": "验证选择器定向单元测试（由维护者显式执行，不自动运行）",
        "cwd": ".", "argv": _root("-m", "pytest", "scripts/tests/test_select_checks.py", "-q"),
        "targets": ["scripts/tests/test_select_checks.py", "scripts/select_checks.py", "scripts/check_selection_rules.py"],
    },
    "workflow-contract": {
        "title": "目标工作流契约自检（需要本机已有 PyYAML，不派发工作流）",
        "cwd": ".", "argv": _root("scripts/targeted-verify/verify_workflow_contract.py"),
        "targets": ["scripts/targeted-verify/verify_workflow_contract.py"],
    },
    "workflow-contract-selftest": {
        "title": "工作流契约检查器自检（不运行 CI）",
        "cwd": ".", "argv": _root("scripts/targeted-verify/verify_workflow_contract.py", "--selftest"),
        "targets": ["scripts/targeted-verify/verify_workflow_contract.py"],
    },
    "verify-sha-tests": {
        "title": "工作流 SHA 身份判定定向测试",
        "cwd": ".", "argv": _root("-m", "pytest", "scripts/targeted-verify/test_verify_sha.py", "-q"),
        "targets": ["scripts/targeted-verify/test_verify_sha.py"],
    },
    "release-gate-selftest": {
        "title": "发布闸门自检（受控缺陷，不构建安装包）",
        "cwd": ".", "argv": _root("scripts/release_gate.py", "--selftest"),
        "targets": ["scripts/release_gate.py"],
    },
    "release-script-tests": {
        "title": "发布签名/清单脚本的定向单元测试",
        "cwd": ".", "argv": _root("-m", "pytest", "scripts/tests/test_release_gate_signing.py", "scripts/tests/test_release_gate_update_manifest.py", "-q"),
        "targets": ["scripts/tests/test_release_gate_signing.py", "scripts/tests/test_release_gate_update_manifest.py"],
    },
    "minisign-verify-tests": {
        "title": "更新签名验签定向单元测试",
        "cwd": ".", "argv": _root("-m", "pytest", "scripts/tests/test_minisign_verify.py", "-q"),
        "targets": ["scripts/tests/test_minisign_verify.py"],
    },
    # ---- 术语、提示词与提问 ----
    "terminology-contract-excerpt": {
        "title": "术语对应/模型可见摘录与字段的受控契约断言（含源文本，非真实模型行为）",
        "cwd": "backend", "argv": _backend("test_terminology_contract"),
        "targets": ["backend/tests/test_terminology_contract.py"],
    },
    "terminology-prompt-assembly": {
        "title": "集中提示词文本及真实入口消息的离线装配断言（fake provider，非真实模型）",
        "cwd": "backend", "argv": _backend("test_terminology_prompts", "test_terminology_requests"),
        "targets": ["backend/tests/test_terminology_prompts.py", "backend/tests/test_terminology_requests.py"],
    },
    "terminology-tool-payload": {
        "title": "工具结果/模型可见载荷字段的术语区分（离线，不代表模型行为）",
        "cwd": "backend", "argv": _backend("test_terminology_materials"),
        "targets": ["backend/tests/test_terminology_materials.py"],
    },
    "terminology-topic-switch": {
        "title": "话题切换后上下文术语/归属的离线行为断言（fake provider，非真实模型行为）",
        "cwd": "backend", "argv": _backend("test_terminology_topic_switch"),
        "targets": ["backend/tests/test_terminology_topic_switch.py"],
    },
    "prompt-runtime-contract": {
        "title": "提示词与集中装配的定向测试（离线契约）",
        "cwd": "backend", "argv": _backend("test_p1_a_prompts", "test_p1_d_prompts_contract", "test_p1_a_message_assembly", "test_p1_d_message_assembly_contract"),
        "targets": ["backend/tests/test_p1_a_prompts.py", "backend/tests/test_p1_d_prompts_contract.py", "backend/tests/test_p1_a_message_assembly.py", "backend/tests/test_p1_d_message_assembly_contract.py"],
    },
    "event-output-adjacent": {
        "title": "事件协议/总线回归（脱敏行为仍需结合具体出口核对）",
        "cwd": "backend", "argv": _backend("test_events", "test_events_bus"),
        "targets": ["backend/tests/test_events.py", "backend/tests/test_events_bus.py"],
    },
    "ask-user-tool": {
        "title": "ask_user 工具参数、结果形状与主循环暂停",
        "cwd": "backend", "argv": _backend("test_ask_user_tool", "test_ask_user_loop"),
        "targets": ["backend/tests/test_ask_user_tool.py", "backend/tests/test_ask_user_loop.py"],
    },
    "ask-user-pending-store": {
        "title": "问题组待答状态、答案保存、拒绝与续作/重启恢复",
        "cwd": "backend", "argv": _backend("test_questions_store", "test_questions_recovery", "test_ask_user_resume"),
        "targets": ["backend/tests/test_questions_store.py", "backend/tests/test_questions_recovery.py", "backend/tests/test_ask_user_resume.py"],
    },
    "ask-user-cross-layer": {
        "title": "提问 HTTP/装配门禁与交付限制的相邻回归",
        "cwd": "backend", "argv": _backend("test_ask_user_integration_flow", "test_ask_user_integration_gate", "test_ask_user_delivery", "test_questions_api"),
        "targets": ["backend/tests/test_ask_user_integration_flow.py", "backend/tests/test_ask_user_integration_gate.py", "backend/tests/test_ask_user_delivery.py", "backend/tests/test_questions_api.py"],
    },
    "ask-user-backend-adjacent": {
        "title": "提问前端改动触发的后端相邻回归：工具结果、待答与答案保存",
        "cwd": "backend", "argv": _backend("test_ask_user_tool", "test_questions_store", "test_ask_user_resume"),
        "targets": ["backend/tests/test_ask_user_tool.py", "backend/tests/test_questions_store.py", "backend/tests/test_ask_user_resume.py"],
    },
    "questions-ui": {
        "title": "提问弹窗/状态恢复/入口的前端组件测试",
        "cwd": "frontend", "argv": _frontend("src/__tests__/questions-store.spec.ts", "src/__tests__/questions-modal.spec.ts", "src/__tests__/questions-resume-message.spec.ts"),
        "targets": ["frontend/src/__tests__/questions-store.spec.ts", "frontend/src/__tests__/questions-modal.spec.ts", "frontend/src/__tests__/questions-resume-message.spec.ts"],
    },
    # ---- 数据库迁移 ----
    "migrations-history-integrity": {
        "title": "迁移只追加/历史 Golden 完整性（不代表真实升级或数据保留已完成）",
        "cwd": "backend", "argv": _backend("test_migrations_golden", "test_migrations_append_only_verify", "test_p2_d_migration_append_only"),
        "targets": ["backend/tests/test_migrations_golden.py", "backend/tests/test_migrations_append_only_verify.py", "backend/tests/test_p2_d_migration_append_only.py"],
    },
    "migrations-execution-runtime": {
        "title": "迁移实际执行行为：失败回滚原子性、半截库自愈与幂等",
        "cwd": "backend", "argv": _backend("test_migration_atomicity"),
        "targets": ["backend/tests/test_migration_atomicity.py"],
    },
    "migrations-upgrade-compat": {
        "title": "旧库升级、用户数据保留与旧字段/约束兼容的定向回归",
        "cwd": "backend", "argv": _backend("test_fu_w2_upgrade_path", "test_integ_a_migration_upgrade", "test_legacy_relation_migration", "test_legacy_relations_migration"),
        "targets": ["backend/tests/test_fu_w2_upgrade_path.py", "backend/tests/test_integ_a_migration_upgrade.py", "backend/tests/test_legacy_relation_migration.py", "backend/tests/test_legacy_relations_migration.py"],
    },
    # ---- 日志脱敏与异常输出 ----
    "redaction-output-paths": {
        "title": "日志、异常表单、Trace、错误与流式输出脱敏边界",
        "cwd": "backend", "argv": _backend("test_log_redaction_forms", "test_redaction_boundaries_phase3", "test_trace_redact", "test_tool_record_redaction", "test_acc_f_07_stream_redaction", "test_acc_b_redact_stream", "test_acc_f_25_tool_end_redaction", "test_sr_verify_redaction"),
        "targets": [f"backend/tests/{n}.py" for n in ("test_log_redaction_forms", "test_redaction_boundaries_phase3", "test_trace_redact", "test_tool_record_redaction", "test_acc_f_07_stream_redaction", "test_acc_b_redact_stream", "test_acc_f_25_tool_end_redaction", "test_sr_verify_redaction")],
    },
    "trace-api-adjacent": {
        "title": "Trace API 与落盘相邻回归",
        "cwd": "backend", "argv": _backend("test_trace_api", "test_trace_phases", "test_trace_store"),
        "targets": ["backend/tests/test_trace_api.py", "backend/tests/test_trace_phases.py", "backend/tests/test_trace_store.py"],
    },
    # ---- 权限与工具授权 ----
    "authorization-scope-engine": {
        "title": "授权范围判定与审批：扩权重审、旧授权不自动放大、越权负例",
        "cwd": "backend", "argv": _backend("test_authorization_engine", "test_authorization_scope_phase3", "test_dev_authorization_scope", "test_p3_d_authorization_scope"),
        "targets": ["backend/tests/test_authorization_engine.py", "backend/tests/test_authorization_scope_phase3.py", "backend/tests/test_dev_authorization_scope.py", "backend/tests/test_p3_d_authorization_scope.py"],
    },
    "authorization-approval-flow": {
        "title": "审批 API、一次批准与旧接口兼容（局部保护，不代表全部授权边界）",
        "cwd": "backend", "argv": _backend("test_approval_api", "test_approval_binding", "test_approval_lifecycle", "test_approval_persistence", "test_knowledge_approval_api", "test_approved_operations"),
        "targets": ["backend/tests/test_approval_api.py", "backend/tests/test_approval_binding.py", "backend/tests/test_approval_lifecycle.py", "backend/tests/test_approval_persistence.py", "backend/tests/test_knowledge_approval_api.py", "backend/tests/test_approved_operations.py"],
    },
    "authorization-tool-boundary": {
        "title": "工具执行边界/受限子进程与越权拒绝（仍不是安全沙箱）",
        "cwd": "backend", "argv": _backend("test_tool_policy", "test_sr_verify_permissions", "test_shell_boundary", "test_r9f_exec_boundary"),
        "targets": ["backend/tests/test_tool_policy.py", "backend/tests/test_sr_verify_permissions.py", "backend/tests/test_shell_boundary.py", "backend/tests/test_r9f_exec_boundary.py"],
    },
    "authorization-ui": {
        "title": "审批入口/事实展示的相邻前端回归",
        "cwd": "frontend", "argv": _frontend("src/components/__tests__/ApprovalFacts.test.ts", "src/__tests__/approvalUiSingleEntry.test.ts"),
        "targets": ["frontend/src/components/__tests__/ApprovalFacts.test.ts", "frontend/src/__tests__/approvalUiSingleEntry.test.ts"],
    },
    "authorization-backend-adjacent": {
        "title": "前端审批展示改写触发的后端授权相邻回归",
        "cwd": "backend", "argv": _backend("test_authorization_engine", "test_authorization_scope_phase3", "test_p3_d_authorization_scope", "test_approval_lifecycle", "test_knowledge_approval_api", "test_sr_verify_permissions"),
        "targets": [f"backend/tests/{n}.py" for n in ("test_authorization_engine", "test_authorization_scope_phase3", "test_p3_d_authorization_scope", "test_approval_lifecycle", "test_knowledge_approval_api", "test_sr_verify_permissions")],
    },
    # ---- 话题、互动板、互动材料与引用 ----
    "topic-application": {
        "title": "话题申请、切换策略、话题绑定板与上下文",
        "cwd": "backend", "argv": _backend("test_topic_switch_policy", "test_topic_application_approval", "test_r29_topic_board", "test_terminology_topic_switch"),
        "targets": ["backend/tests/test_topic_switch_policy.py", "backend/tests/test_topic_application_approval.py", "backend/tests/test_r29_topic_board.py", "backend/tests/test_terminology_topic_switch.py"],
    },
    "topic-board-ui": {
        "title": "话题与板面绑定的前端相邻回归",
        "cwd": "frontend", "argv": _frontend("src/stores/__tests__/r29-topic-board.test.ts"),
        "targets": ["frontend/src/stores/__tests__/r29-topic-board.test.ts"],
    },
    "materials-references": {
        "title": "互动材料纳入/解析与引用（局部前后端保护）",
        "cwd": "backend", "argv": _backend("test_interactive_materials", "test_r29_card_references", "test_r29_reference_rebind", "test_r29_reference_version", "test_r29_message_card_refs", "test_attachments_service"),
        "targets": [f"backend/tests/{n}.py" for n in ("test_interactive_materials", "test_r29_card_references", "test_r29_reference_rebind", "test_r29_reference_version", "test_r29_message_card_refs", "test_attachments_service")],
    },
    "materials-history-context": {
        "title": "历史引用版本进入上下文、附件历史与可见范围的相邻回归",
        "cwd": "backend", "argv": _backend("test_r29_acceptance_context", "test_attachment_history", "test_phase2_visibility_index"),
        "targets": ["backend/tests/test_r29_acceptance_context.py", "backend/tests/test_attachment_history.py", "backend/tests/test_phase2_visibility_index.py"],
    },
    "materials-references-ui": {
        "title": "互动材料/卡片引用前端相邻回归",
        "cwd": "frontend", "argv": _frontend("src/components/interactive/__tests__/r29-board-card-refs.test.ts", "src/components/__tests__/r29-card-ref-sync.test.ts", "src/components/cardrefs/__tests__/r29-card-reference.test.ts", "src/interactive/__tests__/materialType.test.ts"),
        "targets": ["frontend/src/components/interactive/__tests__/r29-board-card-refs.test.ts", "frontend/src/components/__tests__/r29-card-ref-sync.test.ts", "frontend/src/components/cardrefs/__tests__/r29-card-reference.test.ts", "frontend/src/interactive/__tests__/materialType.test.ts"],
    },
    # ---- 记忆、检索、话题判断与离线评估 ----
    "memory-retrieval-direct": {
        "title": "记忆/检索直接行为与邻居回归（离线、fake provider）",
        "cwd": "backend", "argv": _backend("test_memory", "test_selector", "test_entity_retrieval", "test_memory_selector_wiring"),
        "targets": ["backend/tests/test_memory.py", "backend/tests/test_selector.py", "backend/tests/test_entity_retrieval.py", "backend/tests/test_memory_selector_wiring.py"],
    },
    "memory-contract-ui": {
        "title": "记忆写入绑定/契约的相邻保护（不代表完整遗忘与读时权限已保护）",
        "cwd": "backend", "argv": _backend("test_memory_writer_binding", "test_p1_d_memory_contract", "test_p7_memory_authority"),
        "targets": ["backend/tests/test_memory_writer_binding.py", "backend/tests/test_p1_d_memory_contract.py", "backend/tests/test_p7_memory_authority.py"],
    },
    "offline-eval": {
        "title": "相关离线评估（固定样本，按 SETUP；禁止自动执行或覆盖正式基线）",
        "cwd": "backend", "argv": ["uv", "run", "--frozen", "python", "-m", "agent.eval.run"],
        "targets": ["backend/src/agent/eval/run.py", "backend/evals/baseline.json"],
    },
    "topic-eval-tests": {
        "title": "话题判断/锚点/检索离线评估集的定向相邻测试",
        "cwd": "backend", "argv": _backend("test_eval_regression", "test_boundary_eval_cases", "test_topic_eval_recorded", "test_anchor_eval", "test_topic_decision_evidence", "test_predictor"),
        "targets": [f"backend/tests/{n}.py" for n in ("test_eval_regression", "test_boundary_eval_cases", "test_topic_eval_recorded", "test_anchor_eval", "test_topic_decision_evidence", "test_predictor")],
    },
    "anchor-continuation-lifecycle": {
        "title": "锚点生命周期/位置选择/取消与续作的行为保护",
        "cwd": "backend", "argv": _backend("test_anchor_lifecycle", "test_anchor_cancel_api", "test_anchor_event", "test_anchor_no_advance", "test_r15_b_r3_anchor_replay"),
        "targets": [f"backend/tests/{n}.py" for n in ("test_anchor_lifecycle", "test_anchor_cancel_api", "test_anchor_event", "test_anchor_no_advance", "test_r15_b_r3_anchor_replay")],
    },
    # ---- 前端组件、样式与性能相邻回归 ----
    "styles-tokens-primitives": {
        "title": "样式令牌/原语/滚动 CSS 守卫与设计守卫静态测试",
        "cwd": "frontend", "argv": _frontend("src/styles/tokens.test.ts", "src/styles/primitives.test.ts", "src/styles/scroll.test.ts", "src/design-guards.test.ts"),
        "targets": ["frontend/src/styles/tokens.test.ts", "frontend/src/styles/primitives.test.ts", "frontend/src/styles/scroll.test.ts", "frontend/src/design-guards.test.ts"],
    },
    "window-chrome-ui": {
        "title": "窗口外观组件定向测试（不含全量 Vitest）",
        "cwd": "frontend", "argv": _frontend("src/components/__tests__/WindowChrome.test.ts"),
        "targets": ["frontend/src/components/__tests__/WindowChrome.test.ts"],
    },
    "message-item-ui": {
        "title": "消息项组件定向测试（渲染不等于真实视觉验收）",
        "cwd": "frontend", "argv": _frontend("src/components/__tests__/MessageItem.test.ts"),
        "targets": ["frontend/src/components/__tests__/MessageItem.test.ts"],
    },
    "composer-ui": {
        "title": "输入区组件定向测试与交互核对",
        "cwd": "frontend", "argv": _frontend("src/components/__tests__/Composer.test.ts", "src/__tests__/questions-composer-gate.spec.ts"),
        "targets": ["frontend/src/components/__tests__/Composer.test.ts", "frontend/src/__tests__/questions-composer-gate.spec.ts"],
    },
    "planet-ui": {
        "title": "星球视图/停靠栏定向组件测试（视觉仍需人工）",
        "cwd": "frontend", "argv": _frontend("src/views/__tests__/PlanetView.test.ts", "src/components/__tests__/PlanetDock.test.ts"),
        "targets": ["frontend/src/views/__tests__/PlanetView.test.ts", "frontend/src/components/__tests__/PlanetDock.test.ts"],
    },
    "perf-correctness": {
        "title": "预算与事件循环响应性的正确性回归（非正式性能基准）",
        "cwd": "backend", "argv": _backend("test_budget_defaults", "test_context_budget_accuracy", "test_token_budget", "test_interactive_during_heavy_work", "test_p4_lead_heavy_safety", "test_sr_verify_responsiveness"),
        "targets": [f"backend/tests/{n}.py" for n in ("test_budget_defaults", "test_context_budget_accuracy", "test_token_budget", "test_interactive_during_heavy_work", "test_p4_lead_heavy_safety", "test_sr_verify_responsiveness")],
    },
    "perf-frontend-correctness": {
        "title": "前端视口/资源池定向回归（测量须单独授权与前对照）",
        "cwd": "frontend", "argv": _frontend("src/interactive/render/__tests__/phase3b-a-viewportCulling.test.ts", "src/interactive/render/__tests__/phase4a1-image-resource-pool.test.ts"),
        "targets": ["frontend/src/interactive/render/__tests__/phase3b-a-viewportCulling.test.ts", "frontend/src/interactive/render/__tests__/phase4a1-image-resource-pool.test.ts"],
    },
    # ---- Phase 3C 分段正式回答/持久化/增量 SSE/长回复渲染与最终精简（离线定向回归，非性能基准） ----
    "answer-segment-delivery": {
        "title": "分段正式回答交付/收尾/工具与提问续作定向回归（非正式性能基准）",
        "cwd": "backend", "argv": _backend("test_p3c_stream_closeout", "test_p3c_lead_integration", "test_p3c_topic_switch_delivered", "test_p3c_ask_user_after_delivery", "test_streaming_deltas", "test_stage_protocol"),
        "targets": [f"backend/tests/{n}.py" for n in ("test_p3c_stream_closeout", "test_p3c_lead_integration", "test_p3c_topic_switch_delivered", "test_p3c_ask_user_after_delivery", "test_streaming_deltas", "test_stage_protocol")],
    },
    "answer-segment-persistence": {
        "title": "分段回答暂存/正式保存/恢复幂等与旧消息兼容（非正式性能基准，不代表升级全程）",
        "cwd": "backend", "argv": _backend("test_p3c_segment_persistence", "test_p3c_answer_metadata_closeout"),
        "targets": ["backend/tests/test_p3c_segment_persistence.py", "backend/tests/test_p3c_answer_metadata_closeout.py"],
    },
    "ask-user-after-delivery": {
        "title": "交付正文后的提问暂停/续作与已交付正文保留（离线）",
        "cwd": "backend", "argv": _backend("test_p3c_ask_user_after_delivery"),
        "targets": ["backend/tests/test_p3c_ask_user_after_delivery.py"],
    },
    "topic-switch-after-delivery": {
        "title": "已交付正文归属/目标话题续作与重放幂等（离线）",
        "cwd": "backend", "argv": _backend("test_p3c_topic_switch_delivered"),
        "targets": ["backend/tests/test_p3c_topic_switch_delivered.py"],
    },
    "incremental-sse-events": {
        "title": "增量 SSE 协议/重连重放与事件序号/身份/迟到事件回归（离线，非性能基准）",
        "cwd": "backend", "argv": _backend("test_p3c_incremental_sse", "test_events", "test_sse_replay", "test_events_overflow_resync", "test_bus_replay_policy", "test_turn_state_sequences", "test_turn_identity_events"),
        "targets": [f"backend/tests/{n}.py" for n in ("test_p3c_incremental_sse", "test_events", "test_sse_replay", "test_events_overflow_resync", "test_bus_replay_policy", "test_turn_state_sequences", "test_turn_identity_events")],
    },
    "assistant-stream-delivery-ui": {
        "title": "前端增量正文合并/稳定身份/迟到与序号校准/交付范围定向回归（非性能基准）",
        "cwd": "frontend", "argv": _frontend("src/__tests__/p3c_assistant_merge.test.ts", "src/__tests__/p3c_delivery_scope.test.ts", "src/__tests__/p3c_events_protocol.test.ts", "src/stores/__tests__/eventOwnership.test.ts", "src/stores/__tests__/turnSequences.test.ts"),
        "targets": ["frontend/src/__tests__/p3c_assistant_merge.test.ts", "frontend/src/__tests__/p3c_delivery_scope.test.ts", "frontend/src/__tests__/p3c_events_protocol.test.ts", "frontend/src/stores/__tests__/eventOwnership.test.ts", "frontend/src/stores/__tests__/turnSequences.test.ts"],
    },
    "long-reply-render": {
        "title": "长回复 Markdown 流式合并调度与旧流式渲染回归（非视觉验收）",
        "cwd": "frontend", "argv": _frontend("src/__tests__/p3c_markdown_schedule.test.ts", "src/components/__tests__/MarkdownStreaming.test.ts"),
        "targets": ["frontend/src/__tests__/p3c_markdown_schedule.test.ts", "frontend/src/components/__tests__/MarkdownStreaming.test.ts"],
    },
    "board-state-render-slim": {
        "title": "互动板状态/画布/Lite 绘制的最终精简定向保护（非全量，非视觉验收）",
        "cwd": "frontend", "argv": _frontend("src/interactive/__tests__/boardCanvas.test.ts", "src/interactive/__tests__/boardPerCardGroupLookup.test.ts", "src/components/interactive/__tests__/phase3b-e-lite-layer.test.ts", "src/stores/__tests__/pm032-board-save-isolation.test.ts"),
        "targets": ["frontend/src/interactive/__tests__/boardCanvas.test.ts", "frontend/src/interactive/__tests__/boardPerCardGroupLookup.test.ts", "frontend/src/components/interactive/__tests__/phase3b-e-lite-layer.test.ts", "frontend/src/stores/__tests__/pm032-board-save-isolation.test.ts"],
    },
    # ---- 依赖、合规、验证脚本自身 ----
    "third-party-check": {
        "title": "第三方声明覆盖率与许可合规检查（离线，不安装依赖）",
        "cwd": ".", "argv": _root("scripts/licenses/check_third_party.py"),
        "targets": ["scripts/licenses/check_third_party.py"],
    },
    "third-party-selftest": {
        "title": "合规检查器自检（合成缺失/许可反例，不联网）",
        "cwd": ".", "argv": _root("scripts/licenses/check_third_party.py", "--selftest"),
        "targets": ["scripts/licenses/check_third_party.py"],
    },
}

# 每条 RULE: id, title, base(精确路径)/globs(包含支持), exclude, required, adjacent, manual
# 同一检查在 required/adjacent/manual 之间只保留最高优先级，合并所有命中依据。
RULES = (
    dict(id="docs-ordinary", title="普通 Markdown 文档", globs=("**/*.md",),
         exclude=("AGENTS.md", "docs/product/**", "docs/QIO-Terminology.md", "docs/frontend-design.md", "docs/SETUP.md", "docs/architecture.md", "docs/status/**", "docs/releases/**"),
         required=("docs-consistency",), adjacent=(), manual=("manual-doc-refs",)),
    dict(id="agents-root", title="根开发指令", base=("AGENTS.md",),
         required=("docs-consistency",), adjacent=(), manual=("manual-agent-guidance",)),
    dict(id="docs-setup", title="安装/验证/发布说明", base=("docs/SETUP.md",),
         required=("docs-consistency",), adjacent=(), manual=("manual-setup-commands", "manual-ci-skip")),
    dict(id="docs-architecture", title="架构与兼容契约", base=("docs/architecture.md",),
         required=("docs-consistency",), adjacent=(), manual=("manual-arch-callers",)),
    dict(id="docs-status", title="当前状态/限制入口", globs=("docs/status/**/*.md",),
         required=("docs-consistency",), adjacent=(), manual=("manual-status-facts",)),
    dict(id="product-design-docs", title="产品规范、设计原则与决定/差距", globs=("docs/product/**/*.md",),
         required=("docs-consistency",), adjacent=(), manual=("manual-product-gap",)),
    dict(id="terminology-doc", title="产品术语规范与模型可见摘录", base=("docs/QIO-Terminology.md",),
         required=("docs-consistency", "terminology-contract-excerpt", "terminology-prompt-assembly", "terminology-tool-payload"), adjacent=("terminology-topic-switch",), manual=("manual-terminology-excerpt", "manual-prompt-manual-excerpt", "manual-prompt-behavior")),
    dict(id="terminology-craft-docs", title="提问/交付相关现行约定", globs=("docs/ask-user-*.md",),
         required=("docs-consistency",), adjacent=(), manual=("manual-terminology-excerpt",)),
    dict(id="frontend-design", title="前端设计/视觉依据", globs=("docs/frontend-design.md", "docs/frontend-components.md", "docs/frontend-requirements.md"),
         required=("docs-consistency", "styles-tokens-primitives"), adjacent=(), manual=("manual-visual-design",)),
    dict(id="compliance-docs", title="第三方与合规说明", globs=("docs/compliance.md", "licenses/README.md", "licenses/overrides.json", "licenses/texts/*.txt"),
         required=("third-party-check",), adjacent=("third-party-selftest",), manual=("manual-legal-notice", "manual-dependency")),
    dict(id="workflow-scripts", title="GitHub Actions 工作流契约与跳过机制", globs=(".github/workflows/*.yml",),
         required=("workflow-contract",), adjacent=("workflow-contract-selftest",), manual=("manual-workflows", "manual-ci-skip")),
    dict(id="workflow-contract-script", title="工作流契约验证器自身", base=("scripts/targeted-verify/verify_workflow_contract.py",),
         required=("workflow-contract",), adjacent=("workflow-contract-selftest", "verify-sha-tests"), manual=("manual-workflows",)),
    dict(id="verify-sha", title="工作流 SHA 身份校验脚本", globs=("scripts/targeted-verify/verify_sha.py", "scripts/targeted-verify/test_verify_sha.py"),
         required=("verify-sha-tests",), adjacent=("workflow-contract",), manual=("manual-workflows",)),
    dict(id="docs-checker", title="文档一致性检查器自身及测试", globs=("scripts/check_docs.py", "scripts/tests/test_check_docs*.py"),
         required=("docs-checker-selftest",), adjacent=("docs-consistency",), manual=("manual-checker-scope",)),
    dict(id="selector-self", title="验证选择器/规则/测试自身", globs=("scripts/select_checks.py", "scripts/check_selection_rules.py", "scripts/tests/test_select_checks.py"),
         required=("selector-selftest",), adjacent=(), manual=("manual-selector-rules",)),
    dict(id="license-check-scripts", title="第三方合规检查/生成脚本", globs=("scripts/licenses/**/*.py",),
         required=("third-party-check", "third-party-selftest"), adjacent=(), manual=("manual-legal-notice",)),
    dict(id="release-scripts", title="发布与更新验签脚本", globs=("scripts/release_gate.py", "scripts/release_signing.py", "scripts/minisign_verify.py", "scripts/publish_release.ps1", "scripts/update_delta.py", "scripts/tests/test_release_*.py", "scripts/tests/test_publish_release_formal.py", "scripts/tests/test_minisign_verify.py"),
         required=("release-script-tests",), adjacent=("release-gate-selftest", "minisign-verify-tests"), manual=("manual-release",)),
    dict(id="terminology-prompts", title="术语文案、模型可见摘录与集中提示词源", globs=("backend/src/agent/prompts.py", "backend/src/agent/interactive/prompts.py"),
         required=("terminology-contract-excerpt", "terminology-prompt-assembly", "terminology-tool-payload"), adjacent=("terminology-topic-switch",), manual=("manual-prompt-behavior", "manual-prompt-manual-excerpt")),
    dict(id="prompt-assembly-and-terms-tests", title="提示词装配/术语定向测试自身", globs=("backend/tests/test_terminology_*.py", "backend/tests/test_p1_*prompt*.py", "backend/tests/test_p2_d_frozen_models_prompts.py"),
         required=("terminology-contract-excerpt", "terminology-prompt-assembly"), adjacent=("terminology-tool-payload", "terminology-topic-switch", "prompt-runtime-contract"), manual=("manual-prompt-behavior", "manual-prompt-manual-excerpt")),
    dict(id="migrations-append", title="数据库迁移/运行器/历史 Golden 保护", globs=("backend/src/agent/storage/migrate.py", "backend/src/agent/storage/migration_*.py", "backend/src/agent/storage/attachment_migration.py", "backend/src/agent/storage/schema.py", "backend/tests/fixtures/migrations_golden.json", "backend/tests/test_*migration*.py"),
         required=("migrations-history-integrity", "migrations-execution-runtime", "migrations-upgrade-compat"), adjacent=(), manual=("manual-migrations-compat",)),
    dict(id="redaction-src", title="日志、事件、Trace 与错误脱敏实现", globs=("backend/src/agent/trace/redact.py", "backend/src/agent/trace/*.py", "backend/src/agent/api/events.py", "backend/src/agent/api/bus.py", "backend/src/agent/core/events_bus.py", "backend/src/agent/adapters/errors.py", "backend/tests/test_trace_redact.py"),
         required=("redaction-output-paths",), adjacent=("trace-api-adjacent", "event-output-adjacent"), manual=("manual-redaction-coverage", "manual-log-exception-paths", "manual-more-domains")),
    dict(id="redaction-tests", title="脱敏定向测试自身", globs=("backend/tests/test_log_redaction_forms.py", "backend/tests/test_redaction_boundaries_phase3.py", "backend/tests/test_trace_redact.py", "backend/tests/test_tool_record_redaction.py", "backend/tests/test_acc_f_07_stream_redaction.py", "backend/tests/test_acc_b_redact_stream.py", "backend/tests/test_acc_f_25_tool_end_redaction.py", "backend/tests/test_sr_verify_redaction.py"),
         required=("redaction-output-paths",), adjacent=("trace-api-adjacent", "event-output-adjacent"), manual=("manual-redaction-coverage", "manual-log-exception-paths")),
    dict(id="authorization-core", title="工具授权、审批、范围与执行边界", globs=("backend/src/agent/security/*.py", "backend/src/agent/tools/approval*.py", "backend/src/agent/tools/approved_operations.py", "backend/src/agent/tools/dev_auth.py", "backend/src/agent/tools/policy.py", "backend/src/agent/tools/security_gate.py", "backend/src/agent/api/auth.py", "backend/src/agent/api/knowledge_approval_routes.py", "backend/tests/test_authorization*.py", "backend/tests/test_approval*.py", "backend/tests/test_knowledge_approval_api.py", "backend/tests/test_dev_authorization*.py", "backend/tests/test_p3_d_authorization_scope.py", "backend/tests/test_sr_verify_permissions.py"),
         required=("authorization-scope-engine", "authorization-approval-flow"), adjacent=("authorization-tool-boundary", "authorization-ui", "redaction-output-paths"), manual=("manual-authorization-boundaries", "manual-authorization-expansion", "manual-more-domains")),
    dict(id="authorization-ui-src", title="前端审批/材料授权交互", globs=("frontend/src/components/approval/*.vue", "frontend/src/components/ApprovalFacts.vue"),
         required=("authorization-ui",), adjacent=("authorization-backend-adjacent",), manual=("manual-authorization-boundaries", "manual-authorization-expansion", "manual-board-auth-semantics", "manual-visual-interaction")),
    dict(id="topic-board-src", title="话题判断/切换、一话题一板绑定", globs=("backend/src/agent/services/topic_application.py", "backend/src/agent/services/topic_decision.py", "backend/src/agent/services/topic_operation.py", "backend/src/agent/graph/topics.py", "backend/src/agent/interactive/board.py", "backend/src/agent/interactive/board_store.py", "backend/src/agent/interactive/board_tools.py", "backend/src/agent/storage/migration_r29_topic_boards.py", "frontend/src/stores/questions.ts", "frontend/src/stores/memoryQuestions.ts", "frontend/src/services/questions.ts"),
         adjacent=("topic-application", "topic-board-ui"), manual=("manual-topic-board-binding",)),
    dict(id="topic-board-tests", title="话题与互动板定向保护测试", globs=("backend/tests/test_r29_topic_board.py", "backend/tests/test_topic_switch_policy.py", "backend/tests/test_topic_application*.py", "frontend/src/stores/__tests__/r29-topic-board.test.ts"),
         required=("topic-application",), adjacent=("topic-board-ui",), manual=("manual-topic-board-binding",)),
    dict(id="interactive-materials", title="互动材料、卡片引用、历史材料", globs=("backend/src/agent/interactive/materials.py", "backend/src/agent/interactive/card_references.py", "backend/src/agent/interactive/text_card.py", "backend/src/agent/services/attachments.py", "backend/src/agent/services/attachment_access.py", "backend/tests/test_interactive_materials.py", "backend/tests/test_r29_*.py", "backend/tests/test_attachments_service.py", "backend/tests/test_attachment_history.py", "backend/tests/test_phase2_visibility_index.py", "frontend/src/components/interactive/FileCardMaterialPanel.vue", "frontend/src/components/interactive/MaterialPreviewHost.vue", "frontend/src/components/interactive/CardReferenceList.vue", "frontend/src/components/cardrefs/CardReferencePanel.vue", "frontend/src/components/CardReferenceChip.vue", "frontend/src/services/cardReferences.ts", "frontend/src/interactive/materials.ts", "frontend/src/components/__tests__/r29-*.test.ts", "frontend/src/components/interactive/__tests__/r29-*.test.ts", "frontend/src/components/cardrefs/__tests__/r29-*.test.ts", "frontend/src/interactive/__tests__/materialType.test.ts"),
         required=("materials-references",), adjacent=("materials-history-context", "materials-references-ui"), manual=("manual-board-auth-semantics", "manual-material-read-auth", "manual-more-domains")),
    dict(id="memory-retrieval-src", title="记忆、检索与上下文注入", globs=("backend/src/agent/memory/*.py", "backend/src/agent/selector/*.py", "backend/src/agent/services/retrieval.py", "backend/src/agent/services/context.py", "backend/src/agent/services/injection.py", "backend/src/agent/services/decay.py", "backend/src/agent/services/affinity.py", "backend/src/agent/services/predict.py", "backend/src/agent/tools/memory_search.py", "backend/src/agent/tools/topic_lookup.py", "backend/src/agent/tools/topic_tools.py"),
         required=("memory-retrieval-direct",), adjacent=("memory-contract-ui",), manual=("manual-memory-scope",)),
    dict(id="memory-tests", title="记忆与检索定向测试自身", globs=("backend/tests/test_memory*.py", "backend/tests/test_selector*.py", "backend/tests/test_entity_retrieval.py", "backend/tests/test_p1_d_memory_contract.py", "backend/tests/test_p3_memory_topic_experiments.py"),
         required=("memory-retrieval-direct",), adjacent=("memory-contract-ui",), manual=("manual-memory-scope",)),
    dict(id="eval-test-assets", title="离线评估测试/固定样本的维护", globs=("backend/tests/test_eval_regression.py", "backend/tests/test_topic_eval_recorded.py", "backend/tests/test_anchor_eval.py", "backend/tests/test_boundary_eval_cases.py"),
         required=(), adjacent=("topic-eval-tests", "offline-eval"), manual=("manual-eval-scope", "manual-eval-baseline")),
    dict(id="eval-test-evidence", title="预测器/话题判断证据测试", globs=("backend/tests/test_topic_decision_evidence.py", "backend/tests/test_predictor.py"),
         required=("topic-eval-tests",), adjacent=(), manual=("manual-eval-scope", "manual-eval-apply-scope")),
    dict(id="offline-eval-runtime-policy", title="实际影响话题判断、检索或锚点延续的运行策略/预算/参数", globs=("backend/src/agent/services/topic_decision.py", "backend/src/agent/services/params.py", "backend/src/agent/services/predict.py", "backend/src/agent/services/affinity.py", "backend/src/agent/services/retrieval.py", "backend/src/agent/services/decay.py", "backend/src/agent/services/injection.py", "backend/src/agent/selector/selector.py", "backend/src/agent/selector/bm25.py", "backend/src/agent/eval/topic_eval.py", "backend/src/agent/eval/retrieval_eval.py", "backend/src/agent/eval/anchor_eval.py", "backend/src/agent/eval/run.py", "backend/evals/baseline.json"),
         adjacent=("topic-eval-tests", "offline-eval"), manual=("manual-offline-eval", "manual-eval-scope", "manual-eval-baseline", "manual-eval-apply-scope")),
    dict(id="anchor-continuation-runtime", title="锚点位置/延续运行路径（不等于预测打分本身）", globs=("backend/src/agent/graph/anchors.py", "backend/tests/test_anchor_*.py", "backend/tests/test_r14_lead_anchor_event.py", "backend/tests/test_r15_b_r3_anchor_replay.py"),
         required=("anchor-continuation-lifecycle",), adjacent=(), manual=("manual-eval-scope", "manual-eval-baseline", "manual-anchor-eval-scope")),
    dict(id="frontend-css", title="普通前端样式与可访问性守卫", globs=("frontend/src/styles/*.css",),
         required=("styles-tokens-primitives",), adjacent=(), manual=("manual-visual-interaction", "manual-visual-design", "manual-visual-render")),
    dict(id="window-chrome-component", title="窗口/按钮外观相关组件", globs=("frontend/src/components/WindowChrome.vue", "frontend/src/components/__tests__/WindowChrome.test.ts"),
         required=("window-chrome-ui",), adjacent=("styles-tokens-primitives",), manual=("manual-visual-interaction", "manual-visual-render", "manual-visual-design")),
    dict(id="message-item-component", title="消息项组件", globs=("frontend/src/components/MessageItem.vue", "frontend/src/components/__tests__/MessageItem.test.ts"),
         required=("message-item-ui",), adjacent=("styles-tokens-primitives",), manual=("manual-visual-interaction",)),
    dict(id="composer-component", title="输入区组件", globs=("frontend/src/components/Composer.vue", "frontend/src/components/__tests__/Composer.test.ts"),
         required=("composer-ui",), adjacent=(), manual=("manual-visual-interaction",)),
    dict(id="planet-component", title="星球视图/停靠栏组件", globs=("frontend/src/views/PlanetView.vue", "frontend/src/composables/usePlanetScene.ts", "frontend/src/planet/*.ts", "frontend/src/components/PlanetDock.vue", "frontend/src/components/__tests__/PlanetDock.test.ts", "frontend/src/views/__tests__/PlanetView.test.ts"),
         adjacent=("planet-ui",), manual=("manual-visual-interaction", "manual-performance")),
    dict(id="frontend-design-test", title="前端设计守卫测试（静态守卫不等于真实视觉验收）", globs=("frontend/src/design-guards.test.ts", "frontend/src/styles/*.test.ts"),
         required=("styles-tokens-primitives",), adjacent=(), manual=("manual-visual-interaction", "manual-visual-render", "manual-visual-design")),
    dict(id="questions-backend", title="提问工具、状态机、续作与恢复", globs=("backend/src/agent/questions/*.py", "backend/tests/test_ask_user_*.py", "backend/tests/test_questions_*.py"),
         required=("ask-user-tool", "ask-user-pending-store"), adjacent=("ask-user-cross-layer", "questions-ui", "ask-user-backend-adjacent"), manual=("manual-visual-interaction", "manual-ask-user-compat")),
    dict(id="questions-ui-src", title="统一提问前端入口/弹窗/状态", globs=("frontend/src/components/questions/*.vue", "frontend/src/services/questions.ts", "frontend/src/stores/questions.ts", "frontend/src/stores/memoryQuestions.ts", "frontend/src/__tests__/questions-*.spec.ts", "frontend/src/__tests__/qio038-question*.spec.ts"),
         required=("questions-ui",), adjacent=("ask-user-backend-adjacent",), manual=("manual-visual-interaction", "manual-ask-user-compat")),
    dict(id="performance-backend", title="后端性能/预算/事件循环响应性", globs=("backend/src/agent/core/budget.py", "backend/src/agent/services/token_budget.py", "backend/src/agent/services/heavy.py", "backend/src/agent/maintenance/scheduler.py", "backend/tests/test_budget_defaults.py", "backend/tests/test_context_budget_accuracy.py", "backend/tests/test_token_budget.py", "backend/tests/test_interactive_during_heavy_work.py", "backend/tests/test_p4_lead_heavy_safety.py", "backend/tests/test_sr_verify_responsiveness.py"),
         required=("perf-correctness",), adjacent=(), manual=("manual-performance", "manual-perf-plan")),
    dict(id="performance-frontend", title="前端性能/资源池/视口", globs=("frontend/src/interactive/render/*.ts", "frontend/src/interactive/render/__tests__/phase*.ts"),
         adjacent=("perf-frontend-correctness",), manual=("manual-performance", "manual-visual-interaction")),
    dict(id="shared-models", title="共享数据模型/工具契约/消息装配", globs=("backend/src/agent/interactive/models.py", "backend/src/agent/tools/contracts.py", "backend/src/agent/tools/schema.py", "backend/src/agent/tools/security_types.py", "backend/src/agent/tools/security_gate.py", "backend/src/agent/memory/contract.py", "backend/src/agent/core/message_assembly.py", "backend/src/agent/core/loop.py", "backend/src/agent/services/turn_orchestrator.py", "backend/tests/test_model_context.py", "backend/tests/test_tool_router.py", "backend/tests/test_loop.py"),
         adjacent=("prompt-runtime-contract", "event-output-adjacent"), manual=("manual-shared-deps", "manual-shared-callers")),
    dict(id="dependency-manifests", title="依赖声明、锁文件与打包配置", globs=("package.json", "backend/pyproject.toml", "backend/uv.lock", "frontend/package.json", "frontend/package-lock.json", "frontend/src-tauri/Cargo.toml", "frontend/src-tauri/Cargo.lock", "frontend/src-tauri/tauri.conf.json", "THIRD-PARTY-NOTICES.md"),
         required=("third-party-check",), adjacent=("third-party-selftest",), manual=("manual-dependency",)),
    dict(id="release-config-docs", title="发布说明/约定", globs=("docs/releases/**/*.md",),
         required=("docs-consistency",), adjacent=(), manual=("manual-release",)),
    dict(id="release-root-config", title="发布/构建脚本", globs=("scripts/build_*.ps1", "scripts/build_*.py"),
         required=(), adjacent=(), manual=("manual-release",)),
    # ---- Phase 3C / 最终精简（规则只给路径级建议；历史报告/数据不自动触发性能流程） ----
    dict(id="answer-segment-core", title="分段正式回答核心（分段、交付与流式合并）", globs=("backend/src/agent/core/answer_segments.py", "backend/src/agent/core/loop.py"),
         required=("answer-segment-delivery",), adjacent=("answer-segment-persistence",), manual=("manual-prompt-behavior", "manual-performance")),
    dict(id="answer-segment-services", title="回答分段暂存/持久化与恢复", globs=("backend/src/agent/services/answer_segments.py", "backend/src/agent/services/answer_persistence.py", "backend/src/agent/services/topic_recovery.py", "backend/src/agent/services/turn_orchestrator.py", "backend/src/agent/memory/ingest.py", "backend/src/agent/api/recovery_routes.py"),
         required=("answer-segment-persistence",), adjacent=("answer-segment-delivery", "incremental-sse-events"), manual=("manual-shared-deps", "manual-shared-callers")),
    dict(id="answer-stream-sse-core", title="逐连接增量 SSE 与控制事件编码", globs=("backend/src/agent/api/bus.py", "backend/src/agent/api/server.py"),
         required=("incremental-sse-events",), adjacent=("answer-segment-delivery",), manual=("manual-redaction-coverage", "manual-shared-callers")),
    dict(id="answer-segment-events", title="事件与轮询/事件序号身份", globs=("backend/src/agent/api/events.py",),
         required=("incremental-sse-events",), adjacent=("answer-segment-delivery",), manual=("manual-shared-deps", "manual-shared-callers")),
    dict(id="answer-segment-turn", title="Turn 结束事实与分段正式回答最终交付", base=("backend/src/agent/core/turn.py",),
         required=("answer-segment-delivery",), adjacent=("answer-segment-persistence", "incremental-sse-events"), manual=("manual-shared-deps", "manual-shared-callers")),
    dict(id="topic-application-segment", title="已交付正文后的话题切换续作", globs=("backend/src/agent/services/topic_application.py",),
         adjacent=("topic-switch-after-delivery", "answer-segment-persistence"), manual=("manual-topic-board-binding", "manual-shared-callers")),
    dict(id="answer-stream-frontend", title="前端增量正文合并、身份范围、迟到/序号校准", globs=("frontend/src/stores/session.ts", "frontend/src/stores/events.ts", "frontend/src/services/events.ts"),
         required=("assistant-stream-delivery-ui",), adjacent=("long-reply-render",), manual=("manual-shared-deps", "manual-shared-callers")),
    dict(id="answer-render-frontend", title="长回复 Markdown 增量合并与渲染调度", globs=("frontend/src/components/MarkdownContent.vue", "frontend/src/components/MessageItem.vue"),
         required=("long-reply-render",), adjacent=("assistant-stream-delivery-ui",), manual=("manual-visual-interaction",)),
    dict(id="board-final-slim-src", title="互动板最终精简（状态/画布/Lite 绘制保护）", globs=("frontend/src/stores/interactive.ts", "frontend/src/components/interactive/BoardCanvas.vue", "frontend/src/components/interactive/BoardLiteLayer.vue"),
         required=("board-state-render-slim",), adjacent=("perf-frontend-correctness",), manual=("manual-performance", "manual-visual-interaction")),
    dict(id="p3c-adjacent-event-ui", title="事件身份/轮询序列前端回归", globs=("frontend/src/stores/__tests__/eventOwnership.test.ts", "frontend/src/stores/__tests__/turnSequences.test.ts"),
         required=("assistant-stream-delivery-ui",), adjacent=("incremental-sse-events",), manual=("manual-shared-deps", "manual-shared-callers")),
    dict(id="answer-segment-events-tests", title="分段/增量 SSE 与事件回归测试", globs=("backend/tests/test_p3c_*.py", "backend/tests/test_events.py", "backend/tests/test_sse_replay.py", "backend/tests/test_events_overflow_resync.py", "backend/tests/test_bus_replay_policy.py", "backend/tests/test_turn_state_sequences.py", "backend/tests/test_turn_identity_events.py"),
         required=("incremental-sse-events",), adjacent=("answer-segment-delivery", "answer-segment-persistence"), manual=("manual-more-domains",)),
    dict(id="answer-ui-tests", title="前端分段交付/渲染/精简保护测试自身", globs=("frontend/src/__tests__/p3c_*.test.ts", "frontend/src/stores/__tests__/eventOwnership.test.ts", "frontend/src/stores/__tests__/turnSequences.test.ts", "frontend/src/interactive/__tests__/boardCanvas.test.ts", "frontend/src/interactive/__tests__/boardPerCardGroupLookup.test.ts", "frontend/src/components/interactive/__tests__/phase3b-e-lite-layer.test.ts", "frontend/src/stores/__tests__/pm032-board-save-isolation.test.ts", "frontend/src/components/__tests__/MarkdownStreaming.test.ts"),
         adjacent=("assistant-stream-delivery-ui", "long-reply-render", "board-state-render-slim"), manual=("manual-more-domains", "manual-test-entry")),
    dict(id="answer-history-reports", title="性能报告与历史证据（只读追溯，不自动推荐性能验证）", globs=("docs/performance/**/*.md", "docs/performance/**/*", "docs/status/history/performance-*.md"),
         manual=("manual-doc-refs", "manual-performance")),
)

MANUAL_CHECKS = {
    "manual-doc-refs": "核对改动后的引用、链接、现行命令和目标范围；check_docs 只覆盖部分文档，不能代替语义核对。",
    "manual-agent-guidance": "核对根指令入口、按任务阅读与必要约束仍在；范围仅此文档治理，不固化新设计。",
    "manual-setup-commands": "核对 SETUP 中命令、工作目录、锚点与发布/验证边界仍与仓库及工作流一致。",
    "manual-arch-callers": "核对本次契约变化涉及的真实调用方、共享数据结构、兼容与相邻回归；路径映射不是依赖图。",
    "manual-status-facts": "区分静态实现、验证结论与产品目标；不要写过期统计或声称未运行的功能已验收。",
    "manual-product-gap": "按相关规范核对产品目标与现行实现差距；不修改无关产品决策，不把目标写成现有能力。",
    "manual-terminology-excerpt": "核对 QIO 术语规范正文与手工维护的模型可见摘录；摘录不会自动同步到生产提示词。",
    "manual-visual-design": "保留既有交互、兼容、无障碍与设计判断；未定视觉事项不自行定稿，不固化新的全局设计参数。",
    "manual-legal-notice": "确认第三方声明/许可文本与锁文件一致，且未引入未声明组件；以现有合规检查为基线而非全部证据。",
    "manual-workflows": "核对触发条件、跳过机制和执行范围；[skip ci] 不是长期默认，不手动派发或修改共享工作流。",
    "manual-checker-scope": "检查器只覆盖部分一致性与格式；核对检查本身未被削弱，并补充实际文档语义。",
    "manual-selector-rules": "确认规则仍指向真实入口、可解释、不过度推荐；维护映射以规则源码为唯一来源。",
    "manual-release": "发布/集成/明确要求完整验证时按 SETUP 发布流程与完整入口执行；局部计划不能冒充正式发布验收。",
    "manual-prompt-behavior": "字符串/装配/离线 fake provider 断言不等于真实模型行为；真实模型专项须另行明确授权。",
    "manual-migrations-compat": "Golden/只追加不等于升级成功；核对旧库升级、旧数据保留、旧字段/索引兼容与失败自愈，必要时真实迁移验证。",
    "manual-redaction-coverage": "逐一核对新日志/错误/事件/Trace/异常回退出口是否经统一脱敏；测试存在不代表所有新输出路径自动受保护。",
    "manual-authorization-boundaries": "核对工具扩权需重新审批、旧授权不自动扩大，并覆盖越权负例；测试存在不等于全授权边界已完成。",
    "manual-board-auth-semantics": "区分可见、QIO 可读取、当前卡纳入、隐藏、已确认历史授权、修改权限与记忆边界；不要把局部测试/目标当完整实现。",
    "manual-topic-board-binding": "核对话题切换后对应互动板、上下文、绑定关系与相关行为；必要时按 SETUP 做相关离线评估，未经授权不覆盖基线。",
    "manual-memory-scope": "核对记忆写入/读取/召回边界与检索相邻调用；局部保护不代表完整遗忘或读时权限已验证。",
    "manual-offline-eval": "仅当修改实际影响话题判断、检索、锚点延续或运行策略时，按 SETUP 对照修改前后指标；不自动运行或加 --baseline。",
    "manual-visual-interaction": "核对真实视觉、交互、窄窗、滚动/长内容和目标资源加载；组件测试与静态 CSS 守卫不等于人工视觉验收，不新增全局设计定稿。",
    "manual-ask-user-compat": "核对工具调用、待答限制、稍后回答/拒绝、答案保存、续作恢复与旧等待接口兼容边界；离线测试不代表真实模型总能有效提问。",
    "manual-performance": "核对改动实际影响与调用方；必要性能对照须先确认授权、基线、环境和范围。只有正确性回归不等于已测量收益。",
    "manual-shared-deps": "路径映射不识别全部动态依赖；继续核对实际调用方、兼容性和相邻回归，必要时补充非全量定向验证。",
    "manual-dependency": "核对声明/锁文件一致性、第三方许可与通知重生成；默认不联网、不安装依赖，不由选择器自动更新生成物。",
    "manual-ci-skip": "本地定向验证通过不表示远程 Actions 已运行；真实状态以远程记录为准。推送前的跳过机制与门禁条件另核实，不修改工作流，不把 [skip ci] 当长期默认。",
    "manual-authorization-expansion": "核对工具扩大权限是否重新审批、旧授权不自动扩大、读取/纳入/修改授权彼此区分，并检查旧授权兼容与越权负例；现有保护并非全量。",
    "manual-log-exception-paths": "核对新增/修改输出是否经过统一脱敏，尤其异常回退、Trace、错误 JSON、事件与流式尾部；审计全部新出口而不是只靠有限测试。",
    "manual-material-read-auth": "核对用户是否允许 QIO 读取材料、当前卡是否纳入、隐藏状态与已确认历史授权分别判断；修改资格不等于读取资格，不能把产品目标当已实现。",
    "manual-prompt-manual-excerpt": "QIO 术语摘录为手工维护，不自动注入生产提示词；核对实际集中提示词源与装配路径，不推定摘录会进入模型。",
    "manual-more-domains": "同一文件命中多个子域或跨模块修改时，逐条核对额外调用方/权限/数据边界并补足定向验证；路径规则可能只覆盖主要命中，不代表动态依赖图。",
    "manual-shared-callers": "共享数据结构/模块的路径规则不等同依赖分析：核对生产调用方、模块边界、兼容路径和相邻回归；不要自动升级为全套测试。",
    "manual-visual-render": "核对视觉与交互、当前稳定渲染、缩放、降级、无障碍与窄窗长内容；普通样式建议不固定新设计参数，不替代人工截图/真实界面核对。",
    "manual-perf-plan": "对性能影响先核对受影响路径、现有基线与授权范围；必要的前后对照/正确性回归单独确认，不能用本计划冒充已执行正式基准，也不固化指标。",
    "manual-eval-baseline": "只有确认实际影响且获准需要离线评估时，才在 backend 下按 SETUP 用同一命令分别记录修改前后输出并逐项比较；不得用 --baseline 覆盖正式基线，结论以实际测量为准。",
    "manual-eval-apply-scope": "按修改实际影响判断是否需执行相关离线评估；本计划不自动运行，也不为任意后端改动推荐整套评估。确认选择器/检索/注入等运行路径的影响范围后再执行相关评估。",
    "manual-eval-scope": "只在改动实际影响话题判断、检索、锚点延续或相关运行策略时推荐离线评估；普通后端改动不自动推荐。需人工确认影响的真实调用方。",
    "manual-anchor-eval-scope": "锚点位置/生命周期本身先跑直接行为回归；仅当修改实际改变锚点延续打分、运行策略或相邻检索路径时，再按 SETUP 执行相关离线评估。",
    "manual-test-entry": "人工核对测试执行入口、真实执行方式与受影响的旧/新路径；无法确认入口时不生成直接命令，删除的测试不得推荐失效路径，也不猜测整套运行。",
}
