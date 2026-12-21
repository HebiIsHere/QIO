"""A3 工具权限与授权范围保护（真实应用装配，HTTP + sqlite + 文件工具 + 审批执行器）。

这些用例只补已有引擎/审批状态机单测之外的用户可见结果闭环：
* 拒绝一次真实的文件写入后，文件、待审批记录、审批历史和审计都必须一致；
* 只读模式拒绝写入并不产生待审批，读取仍可用；之后由用户确认切到受限模式，
  写入仍只在用户批准后发生（读取能力或旧的拒绝都不会放大授权）；
* 同一文件的新内容是新范围，旧待审批不会覆盖较新的合法写入；另一份文件
  仍可在自己的新审批中写入（合法的相邻变化不被整体阻断）。

不启动真实模型/外网/子进程：只调用真实 create_app、工具注册表、SQLite 审批存储和
临时工作区；审批由测试通过用户 HTTP 接口作出（文件工具只做临时目录内的真实写入）。
"""

from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient

from agent.adapters.base import ToolCall
from agent.api.server import create_app
from agent.config import Settings
from agent.credentials.store import MemoryKeyring
from agent.security.context import requirement_context
from agent.storage.settings import SettingsStore
from agent.tools import dev_auth
from agent.tools.approval import ApprovalResult
from agent.tools.dev_workspace import DevWorkspace
from agent.tools.sandbox import SandboxExecutor
from agent.tools.spec import ToolDefinition


@pytest.fixture()
def app_client(db_conn, settings: Settings, tmp_path):
    """真实应用，工作区/设置数据库都在临时目录；不读取或写入用户真实配置。"""
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    store = SettingsStore(db_conn)
    store.set("computer.root_dir", str(workspace))
    store.set("computer.permission_mode", "restricted")
    app = create_app(settings, db_conn)
    ctx = app.state.ctx
    ctx.credentials._kr = MemoryKeyring()
    # 不调用任何真实模型审查：本文件只验证普通人工审批与拒绝闭环（与 R9 验收同法）。
    ctx.authorization.reviewer = None
    with TestClient(app) as client:
        client.workspace = workspace
        yield client


def _on_loop(client: TestClient, fn):
    """在应用事件循环线程访问同一 SQLite 连接（执行器可能同时在写审批行）。"""
    return client.portal.call(fn)


def _bind(client: TestClient, text: str):
    def _record():
        ctx = client.app.state.ctx
        requirement = ctx.requirements.record_user_message(
            text=text, message_id="msg_a3_scope", turn_id="turn_a3_scope"
        )
        return ctx.requirements.binding_for(requirement.requirement_id)

    binding = _on_loop(client, _record)
    assert binding is not None
    return binding


def _exec(client: TestClient, name: str, arguments: dict, binding):
    async def _do():
        with requirement_context(binding):
            return await client.app.state.ctx.registry.execute(
                ToolCall(id="call_a3_scope", name=name, arguments=arguments)
            )

    return client.portal.call(_do)


def _set_mode(client: TestClient, mode: str) -> None:
    response = client.put(
        "/api/security/mode", json={"mode": mode, "user_confirmed": True}
    )
    assert response.status_code == 200, response.text


def _approval_rows(client: TestClient, approval_id: str) -> dict:
    def _read():
        return client.app.state.ctx.conn.execute(
            "SELECT approval_id, state, result, error FROM pending_approvals "
            "WHERE approval_id = ?",
            (approval_id,),
        ).fetchone()

    row = _on_loop(client, _read)
    assert row is not None, f"审批记录不存在：{approval_id}"
    return dict(row)


def _wait_terminal(client: TestClient, approval_id: str, timeout: float = 10.0) -> dict:
    deadline = time.time() + timeout
    terminal = ("completed", "failed", "invalidated", "rejected", "cancelled", "expired")
    while time.time() < deadline:
        row = _approval_rows(client, approval_id)
        if row["state"] in terminal:
            return row
        time.sleep(0.03)
    raise AssertionError(f"审批 {approval_id} 未在 {timeout}s 内到达终态：{row}")


def _history_for(client: TestClient, approval_id: str) -> list[dict]:
    history = _on_loop(client, lambda: client.app.state.ctx.approvals.history(limit=200))
    return [item for item in history if item.get("approval_id") == approval_id]


def _audit_actions(client: TestClient, approval_id: str) -> list[str]:
    trail = _on_loop(
        client, lambda: client.app.state.ctx.approvals.store.audit_trail(approval_id)
    )
    return [item["action"] for item in trail]


def _stored(client: TestClient, approval_id: str) -> dict:
    return _on_loop(client, lambda: client.app.state.ctx.approvals.store.get(approval_id))


def _approval_count(client: TestClient) -> int:
    def _count():
        row = client.app.state.ctx.conn.execute(
            "SELECT COUNT(*) AS n FROM pending_approvals"
        ).fetchone()
        return int(row["n"])

    return _on_loop(client, _count)


def test_rejected_real_fs_write_preserves_file_and_has_no_success_record(app_client):
    client = app_client
    ctx = client.app.state.ctx
    target = client.workspace / "受保护.txt"
    original = "用户原文\n"
    target.write_text(original, encoding="utf-8")
    binding = _bind(client, "请把受保护.txt 改成新的内容")

    pending = _exec(
        client, "fs_write", {"path": str(target), "content": "拟写入的新内容"}, binding
    )
    assert pending.ok is True and pending.code == "pending_approval", (
        pending.error, pending.code, pending.data
    )
    approval_id = pending.data["approval_id"]
    assert target.read_text(encoding="utf-8") == original, "等待审批本身不得写入文件"
    assert _stored(client, approval_id)["state"] == "waiting"

    rejected = client.post(
        f"/api/approvals/{approval_id}/decide", json={"decision": "reject"}
    )
    assert rejected.status_code == 200, rejected.text
    row = _wait_terminal(client, approval_id)

    assert row["state"] == "rejected"
    assert result_is_empty(row.get("result")), "被拒绝的审批不得伪造执行结果"
    assert target.read_text(encoding="utf-8") == original, "拒绝后受保护文件必须保持原样"
    stored = _stored(client, approval_id)
    assert stored["state"] == "rejected"
    assert not (stored.get("result") or {}), stored

    history = _history_for(client, approval_id)
    assert history and history[0]["outcome"] == "rejected", history
    assert all(
        item["outcome"] not in ("executed", "completed") for item in history
    ), "拒绝不得留下已执行/成功的审批历史"
    actions = _audit_actions(client, approval_id)
    assert "rejected" in actions, actions
    assert not any(a in ("claimed", "executed", "completed") for a in actions), actions

    replay = client.post(
        f"/api/approvals/{approval_id}/decide", json={"decision": "approve"}
    )
    assert replay.status_code == 409, replay.text
    assert _approval_rows(client, approval_id)["state"] == "rejected"
    assert target.read_text(encoding="utf-8") == original, "被拒绝的审批重放不能执行"
    assert _approval_count(client) == 1, "重放拒绝不应生成新的待审批"


def result_is_empty(value) -> bool:
    return value is None or value in ({}, "", "{}")


def test_read_only_write_denied_without_side_effect_then_user_allows_and_approves(app_client):
    client = app_client
    ctx = client.app.state.ctx
    target = client.workspace / "只读边界.txt"
    original = "原始内容"
    target.write_text(original, encoding="utf-8")
    binding = _bind(client, "读取这个文件；不要修改它")
    _set_mode(client, "read_only")

    read = _exec(client, "fs_read", {"path": str(target)}, binding)
    assert read.ok is True and original in (read.content or ""), (read.error, read.content)

    denied = _exec(
        client, "fs_write", {"path": str(target), "content": "只读模式不能写"}, binding
    )
    assert denied.ok is False, denied
    assert denied.category == "permission"
    assert "只读" in (denied.error or ""), denied.error
    assert target.read_text(encoding="utf-8") == original
    assert _approval_count(client) == 0, "只读拒绝应是直接拒绝，不是待审批"
    recorded = _on_loop(client, lambda: ctx.approvals.history(limit=200))
    assert recorded == [], "被拒绝的只读写入不得生成审批成功记录"
    recent = ctx.authorization.audit.recent(limit=50)
    assert any(
        item["effect_kind"] == "write"
        and item["verdict"] == "deny"
        and item["mode"] == "read_only"
        and str(target) in item["targets"]
        for item in recent
    ), "拒绝必须保留授权判定审计"

    with pytest.raises(PermissionError):
        ctx.authorization.set_mode("unrestricted")
    assert ctx.authorization.mode().value == "read_only", "非用户发起不能提高权限模式"
    client.put(
        "/api/security/mode",
        json={"mode": "unrestricted", "user_confirmed": False},
    )
    assert ctx.authorization.mode().value == "read_only", "API 未获用户确认不能提高权限模式"

    _set_mode(client, "restricted")
    again = _exec(
        client, "fs_write", {"path": str(target), "content": "用户批准后的内容"}, binding
    )
    assert again.ok is True and again.code == "pending_approval", (
        again.error, again.code, again.data
    )
    approval_id = again.data["approval_id"]
    assert target.read_text(encoding="utf-8") == original, "模式放宽不等于写入获准"
    approved = client.post(
        f"/api/approvals/{approval_id}/decide", json={"decision": "approve"}
    )
    assert approved.status_code == 200, approved.text
    row = _wait_terminal(client, approval_id)
    assert row["state"] == "completed", row
    assert target.read_text(encoding="utf-8") == "用户批准后的内容"
    history = _history_for(client, approval_id)
    assert history and history[0]["outcome"] == "executed", history


def test_new_content_is_new_scope_and_stale_approval_never_overwrites_latest_write(app_client):
    client = app_client
    ctx = client.app.state.ctx
    target = client.workspace / "预算.md"
    original = "预算=10"
    target.write_text(original, encoding="utf-8")
    binding = _bind(client, "把预算文件改成预算=99")

    first = _exec(client, "fs_write", {"path": str(target), "content": "预算=11"}, binding)
    second = _exec(client, "fs_write", {"path": str(target), "content": "预算=99"}, binding)
    assert first.ok is True and first.code == "pending_approval", (first.error, first.data)
    assert second.ok is True and second.code == "pending_approval", (second.error, second.data)
    first_id = first.data["approval_id"]
    second_id = second.data["approval_id"]
    assert first_id != second_id, "内容变化不能复用同一个待审批对象"
    first_row = _stored(client, first_id)
    second_row = _stored(client, second_id)
    assert first_row["state"] == "waiting" and second_row["state"] == "waiting"
    assert first_row["fingerprint"] != second_row["fingerprint"], (
        "写入内容摘要变化必须体现在审批绑定中"
    )
    assert target.read_text(encoding="utf-8") == original

    second_approved = client.post(
        f"/api/approvals/{second_id}/decide", json={"decision": "approve"}
    )
    assert second_approved.status_code == 200, second_approved.text
    assert _wait_terminal(client, second_id)["state"] == "completed"
    assert target.read_text(encoding="utf-8") == "预算=99"
    assert _stored(client, first_id)["state"] == "waiting", (
        "另一项合法写入完成不应把仍有效的原审批误报为拒绝"
    )

    first_approved = client.post(
        f"/api/approvals/{first_id}/decide", json={"decision": "approve"}
    )
    assert first_approved.status_code == 200, first_approved.text
    stale = _wait_terminal(client, first_id)
    assert stale["state"] in ("failed", "invalidated"), stale
    assert "invalidated" in str(stale.get("error") or ""), stale
    assert target.read_text(encoding="utf-8") == "预算=99", (
        "覆盖前对象已变：旧审批不能覆盖较新的合法结果"
    )
    stale_history = _history_for(client, first_id)
    assert stale_history and stale_history[0]["outcome"] == "failed", stale_history
    assert _stored(client, second_id)["state"] == "completed"
    second_history = _history_for(client, second_id)
    assert second_history and second_history[0]["outcome"] == "executed", second_history

    neighbor = client.workspace / "预算说明.md"
    neighbor.write_text("旧说明", encoding="utf-8")
    third = _exec(
        client, "fs_write", {"path": str(neighbor), "content": "新说明"}, binding
    )
    assert third.ok is True and third.code == "pending_approval", (third.error, third.data)
    third_id = third.data["approval_id"]
    third_approved = client.post(
        f"/api/approvals/{third_id}/decide", json={"decision": "approve"}
    )
    assert third_approved.status_code == 200, third_approved.text
    assert _wait_terminal(client, third_id)["state"] == "completed"
    assert neighbor.read_text(encoding="utf-8") == "新说明"
    assert target.read_text(encoding="utf-8") == "预算=99", "相邻对象的合法写入不影响已保留结果"


class _DevApprovals:
    """只返回用户决定；dev_auth 的持久授权记录由真实 DevWorkspace 落盘。"""

    def __init__(self, decision: str, *, lifetime: str = "once") -> None:
        self.decision = decision
        self.lifetime = lifetime
        self.requests: list[tuple[str, dict]] = []

    async def request(self, kind: str, payload: dict, **kwargs):
        self.requests.append((kind, dict(payload)))
        overrides = {"lifetime": self.lifetime} if self.decision == "approved" else None
        return ApprovalResult("appr_dev_a3", self.decision, None, overrides)


async def test_dev_once_grant_content_change_forces_new_approval_and_is_not_consumed(tmp_path):
    """开发测试的 once 授权绑定被批准的那一版生成代码；内容改了旧授权不能放行。"""
    ws = DevWorkspace(tmp_path / "dev-ws")
    task = ws.create("求和工具")
    definition = ToolDefinition(
        name="add_numbers",
        description="求和",
        code="def run(**kwargs):\n    return {'ok': True}",
        tests=[{"name": "t", "input": {}, "expect": {"ok": True}}],
    )
    ws.write_definition(task.id, definition)
    sandbox = SandboxExecutor(executor="subprocess")
    approved_version = ws.content_digest(task.id)

    first = _DevApprovals("approved")
    issued = await dev_auth.ensure_test_authorization(
        workspaces=ws, approvals=first, sandbox=sandbox,
        task_id=task.id, definition=definition,
    )
    assert issued is None, getattr(issued, "error", "")
    assert len(first.requests) == 1 and first.requests[0][0] == "tool_execution"
    row = ws.authorizations()[0]
    assert row["lifetime"] == "once"
    assert row["content_digest"] == approved_version
    assert row["state"] == "valid", row

    # 同一版内容且尚未执行：授权仍有效，复用而不重复询问（合法的相邻不变行为）。
    same = dev_auth.execution_identity(
        task_id=task.id, definition=definition, executor="subprocess",
        content_digest=ws.content_digest(task.id),
    )
    assert ws.test_authorization_state(task.id, identity=same.as_request())["state"] == "valid"

    # 修改被测生成代码：摘要变了，旧 once 授权失效；请求必须被重新提出。
    ws.write_file(task.id, "tool.py", "def helper():\n    return 2\n")
    changed_version = ws.content_digest(task.id)
    assert changed_version != approved_version
    moved = dev_auth.execution_identity(
        task_id=task.id, definition=definition, executor="subprocess",
        content_digest=changed_version,
    )
    assert ws.test_authorization_state(task.id, identity=moved.as_request())["state"] == "stale"

    refused = _DevApprovals("rejected")
    blocked = await dev_auth.ensure_test_authorization(
        workspaces=ws, approvals=refused, sandbox=sandbox,
        task_id=task.id, definition=definition,
    )
    assert blocked is not None and blocked.ok is False
    assert blocked.category == "permission"
    assert len(refused.requests) == 1, "内容变化必须重新征求确认，不能直接沿用 once 授权"
    assert refused.requests[0][1]["execution_identity"]["content_digest"] == changed_version
    assert ws.status(task.id)["test_runs"] == 0
    assert ws.status(task.id)["last_test_passed"] is None, "未获授权不得留下测试成功记录"
    stored = ws.authorizations()[0]
    assert stored["content_digest"] == approved_version, "拒绝不得改写原已记录的授权快照"
    assert not stored.get("consumed_at"), "被拒绝的新版本不能提前消费原一次性授权"
    assert ws.test_authorization_state(task.id, identity=moved.as_request())["state"] == "stale"
    # 仅看记录本身（无本次执行的 identity）仍显示记录有效；是否覆盖本次内容由上面的 identity 判定。

    # 用户重新明确批准新版本：得到绑定新摘要的新 once 授权；随后首次实际放行才消费。
    renewed = _DevApprovals("approved")
    admitted = await dev_auth.ensure_test_authorization(
        workspaces=ws, approvals=renewed, sandbox=sandbox,
        task_id=task.id, definition=definition,
    )
    assert admitted is None, getattr(admitted, "error", "")
    assert len(renewed.requests) == 1
    assert ws.authorizations()[0]["content_digest"] == changed_version
    assert ws.test_authorization_state(task.id, identity=moved.as_request())["state"] == "valid"

    after_use = _DevApprovals("rejected")
    used = await dev_auth.ensure_test_authorization(
        workspaces=ws, approvals=after_use, sandbox=sandbox,
        task_id=task.id, definition=definition,
    )
    assert used is None, "有效的新版本 once 授权应放行第一次执行"
    assert after_use.requests == [], "尚未消费时不应再次询问"
    assert ws.authorizations()[0]["state"] == "consumed"

    second_try = _DevApprovals("rejected")
    blocked_again = await dev_auth.ensure_test_authorization(
        workspaces=ws, approvals=second_try, sandbox=sandbox,
        task_id=task.id, definition=definition,
    )
    assert blocked_again is not None and blocked_again.ok is False
    assert len(second_try.requests) == 1, "一次性授权用完后不能因重试自动恢复"
    assert ws.authorizations()[0]["state"] == "consumed"
    assert ws.status(task.id)["test_runs"] == 0
