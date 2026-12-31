"""R9-F W2：统一受控启动入口 / 执行边界（契约 §3.3、问题 A）。

覆盖：
* spec_digest 事前核对：程序/argv/cwd/脚本内容变化 → 许可失效，不启动；
* 只读模式不能靠许可绕过；无 execute 授权的 permit 不执行；
* 内部运行数据未经三次确认 → launcher 拒绝；
* 网络白名单无法强制 → 明确「不可用」（不静默降级）；
* 执行前后 guard 事后核验：授权写范围外的修改 → boundary_violation；
  授权写范围内的修改 → authorized_changes（并如实标注 post_checked_only）；
* Windows 真机：enable_write_scope=True 时 Low IL 阻止范围外写入、范围内写入可用；
* 输出上限 / 超时收尾 / 取消语义不回退。
"""

from __future__ import annotations

import asyncio
import os
import sys

import pytest

from agent.security import launch as launch_boundary
from agent.security.launch import (
    ControlledLauncher,
    LaunchSpec,
    build_permit,
    compute_spec_digest,
)
from agent.tools import isolation
from support.async_wait import wait_until

PY = sys.executable
WINDOWS = sys.platform == "win32"
WINDOWS_ONLY = pytest.mark.skipif(not WINDOWS, reason="Windows 内核能力（Job Object / MIC）")


def _program_spec(code: str, **kwargs) -> LaunchSpec:
    return LaunchSpec(kind="program", program=PY, argv=("-c", code), **kwargs)


def _script_spec(code: str, **kwargs) -> LaunchSpec:
    return LaunchSpec(
        kind="script", program=PY, script_source=code, script_name="r9f_check.py", **kwargs
    )


async def _no_spawn(*args, **kwargs):
    raise AssertionError("这次启动必须在创建进程之前被拒绝")


def _record_launched_processes(monkeypatch) -> list:
    """记录 launch 自己创建的进程（忽略 taskkill 辅助进程）。"""
    spawned: list = []
    real_create = asyncio.create_subprocess_exec

    async def _recording(*args, **kwargs):
        name = os.path.basename(str(args[0])).lower() if args else ""
        process = await real_create(*args, **kwargs)
        if not name.startswith("taskkill"):
            spawned.append(process)
        return process

    monkeypatch.setattr(asyncio, "create_subprocess_exec", _recording)
    return spawned


def _assert_process_pipes_closed(process) -> None:
    """断言 launch 返回后 transport、stdout/stderr 管道句柄与 EOF 均已收尾。

    直接检查 asyncio 对象状态，不依赖 GC、警告过滤或固定 sleep。
    Windows Proactor 的读取管道释放 `_sock`；Unix selector 的读取管道释放 `_pipe`。
    两者在 `_call_connection_lost()` 中关闭真实句柄后置为 None，缺失该释放标记
    说明遇到了未知实现，必须显式失败而不是当作已释放。
    """
    transport = getattr(process, "_transport", None)
    assert transport is not None, "子进程 transport 不应被提前丢弃"
    assert transport.is_closing() is True, f"子进程 transport 未关闭: {transport!r}"
    for fd in (1, 2):
        pipe = transport.get_pipe_transport(fd)
        if pipe is None:
            continue
        assert pipe.is_closing() is True, f"fd={fd} 管道 transport 未关闭"
        if sys.platform == "win32":
            assert hasattr(pipe, "_sock"), (
                f"fd={fd} 未知 Windows 管道 transport 实现，无法确认句柄释放: {pipe!r}"
            )
            assert pipe._sock is None, f"fd={fd} 管道句柄仍未关闭"
        elif os.name == "posix":
            assert hasattr(pipe, "_pipe"), (
                f"fd={fd} 未知 Unix 管道 transport 实现，无法确认句柄释放: {pipe!r}"
            )
            assert pipe._pipe is None, f"fd={fd} 管道句柄仍未关闭"
        else:
            raise AssertionError(
                f"fd={fd} 未知平台管道 transport 实现，无法确认句柄释放: {pipe!r}"
            )
    for stream in (process.stdout, process.stderr):
        if stream is not None:
            assert stream.at_eof() is True, "管道未收到 EOF（读取可能仍处于暂停状态）"


def _assert_spawned_reaped(spawned: list) -> None:
    assert spawned, "应至少启动一个子进程"
    for process in spawned:
        _assert_process_pipes_closed(process)


# --------------------------------------------------------------------------
# 事前约束：spec 与 permit 不一致 → 不启动
# --------------------------------------------------------------------------


async def test_program_launch_runs_and_reports_capability_boundaries():
    spec = _program_spec("print('R9F_EXEC_OK')")
    permit = build_permit(spec, mode="unrestricted")

    result = await ControlledLauncher().launch(spec, permit)

    assert result.ok is True, result.error
    assert result.returncode == 0
    assert "R9F_EXEC_OK" in result.stdout
    assert result.spec_digest == permit.spec_digest
    boundaries = (result.isolation or {}).get("capability_boundaries") or []
    assert any("network_not_isolated" in item for item in boundaries)
    assert any("read_not_isolated" in item for item in boundaries)


async def test_launch_rejects_permit_whose_digest_is_for_another_spec(monkeypatch):
    spec = _program_spec("print('A')")
    permit = build_permit(spec, mode="unrestricted")
    monkeypatch.setattr(asyncio, "create_subprocess_exec", _no_spawn)

    mutations = [
        _program_spec("print('B')"),                       # argv 内容变了
        LaunchSpec(kind="program", program=PY, argv=("-c", "print('A')"), cwd=os.getcwd()),  # cwd 变了
        _program_spec("print('A')", script_source=None),   # 等价但 kind 相同，digest 不变（对照）
    ]
    for mutated in mutations[:2]:
        result = await ControlledLauncher().launch(mutated, permit)
        assert result.ok is False
        assert result.category == "permit_mismatch", result.category
        assert "许可失效" in (result.error or "")
        assert "spec_digest" in (result.error or "")
    # 对照：原 spec 未被篡改时 digest 必然一致（这里不启动，只核对摘要）
    assert compute_spec_digest(spec) == permit.spec_digest


async def test_script_content_change_invalidates_permit(monkeypatch):
    spec = _script_spec("print('SAFE')")
    permit = build_permit(spec, mode="unrestricted")
    monkeypatch.setattr(asyncio, "create_subprocess_exec", _no_spawn)

    changed = _script_spec("print('EVIL')")
    result = await ControlledLauncher().launch(changed, permit)

    assert result.ok is False
    assert result.category == "permit_mismatch"
    assert "脚本" in (result.error or "") or "spec_digest" in (result.error or "")


async def test_program_identity_change_invalidates_permit(monkeypatch):
    """同一路径的程序内容变化（换程序）也必须让许可失效。"""
    import tempfile
    from pathlib import Path

    holder = Path(tempfile.mkdtemp(prefix="r9f-prog-"))
    binary = holder / ("prog.exe" if WINDOWS else "prog")
    binary.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    binary.chmod(0o755)
    spec = LaunchSpec(kind="program", program=str(binary))
    permit = build_permit(spec, mode="unrestricted")
    # 审批之后程序文件被替换（同路径、新内容）
    binary.write_text("#!/bin/sh\necho changed\n", encoding="utf-8")
    monkeypatch.setattr(asyncio, "create_subprocess_exec", _no_spawn)

    result = await ControlledLauncher().launch(spec, permit)

    assert result.ok is False
    assert result.category == "permit_mismatch"
    assert "许可失效" in (result.error or "")


async def test_permit_without_execute_operation_is_refused(monkeypatch):
    spec = _program_spec("print('never')")
    permit = build_permit(
        spec, mode="restricted", allowed_operations=("write",), allowed_roots=()
    )
    monkeypatch.setattr(asyncio, "create_subprocess_exec", _no_spawn)

    result = await ControlledLauncher().launch(spec, permit)

    assert result.ok is False
    assert result.category == "permission"
    assert "execute" in (result.error or "")


async def test_unauthorized_permit_is_refused(monkeypatch):
    spec = _program_spec("print('never')")
    good = build_permit(spec, mode="unrestricted")
    from dataclasses import replace

    permit = replace(good, authorized=False, reason="测试：未授权")
    monkeypatch.setattr(asyncio, "create_subprocess_exec", _no_spawn)

    result = await ControlledLauncher().launch(spec, permit)

    assert result.ok is False
    assert result.category == "permission"
    assert "没有获得授权" in (result.error or "")


async def test_read_only_mode_requires_readonly_marker(monkeypatch):
    spec = _program_spec("print('never')")
    # 普通 execute 标记在只读模式下不能启动
    permit = build_permit(spec, mode="read_only", allowed_operations=("execute",))
    monkeypatch.setattr(asyncio, "create_subprocess_exec", _no_spawn)

    result = await ControlledLauncher().launch(spec, permit)

    assert result.ok is False
    assert result.category == "permission"
    assert "只读" in (result.error or "")


async def test_mode_switch_to_read_only_invalidates_previous_permit():
    spec = _program_spec("print('never')")
    permit = build_permit(spec, mode="restricted", allowed_roots=())
    launcher = ControlledLauncher(mode_provider=lambda: "read_only")

    result = await launcher.launch(spec, permit)

    assert result.ok is False
    assert result.category == "permission"
    assert "只读" in (result.error or "")
    assert "许可" in (result.error or "") or "审批" in (result.error or "")


async def test_internal_data_without_three_confirmations_is_refused(tmp_path, monkeypatch):
    data_dir = tmp_path / "qio-data"
    data_dir.mkdir()
    target = data_dir / "qio.db"
    target.write_text("x", encoding="utf-8")
    launcher = ControlledLauncher(internal_data_paths=lambda: [data_dir])
    spec = _program_spec("print(r'" + str(target) + "')")
    permit = build_permit(spec, mode="unrestricted")
    monkeypatch.setattr(asyncio, "create_subprocess_exec", _no_spawn)

    refused = await launcher.launch(spec, permit)

    assert refused.ok is False
    assert refused.category == "permission"
    assert "三次确认" in (refused.error or "")
    assert "qio-data" in (refused.error or "")


async def test_internal_data_with_confirmation_executes(tmp_path):
    data_dir = tmp_path / "qio-data"
    data_dir.mkdir()
    target = data_dir / "qio.db"
    target.write_text("x", encoding="utf-8")
    launcher = ControlledLauncher(internal_data_paths=lambda: [data_dir])
    spec = _program_spec("print(r'" + str(target) + "')")
    permit = build_permit(spec, mode="unrestricted", internal_data_confirmed=True)

    result = await launcher.launch(spec, permit)

    assert result.ok is True, result.error
    assert "qio.db" in result.stdout


async def test_declared_network_hosts_is_explicitly_unavailable(monkeypatch):
    spec = _program_spec("print('never')")
    permit = build_permit(
        spec, mode="unrestricted", network_hosts=("example.com",)
    )
    monkeypatch.setattr(asyncio, "create_subprocess_exec", _no_spawn)

    result = await ControlledLauncher().launch(spec, permit)

    assert result.ok is False
    assert result.category == "unsupported"
    assert "网络" in (result.error or "")
    assert "不可用" in (result.error or "") or "无法" in (result.error or "")


# --------------------------------------------------------------------------
# 事后核验（补充审计）：授权写范围之外/之内的修改
# --------------------------------------------------------------------------


async def test_guard_detects_write_outside_allowed_roots(tmp_path):
    protected = tmp_path / "protected"
    protected.mkdir()
    victim = protected / "business.txt"
    victim.write_text("original", encoding="utf-8")
    allowed = tmp_path / "allowed"
    allowed.mkdir()

    launcher = ControlledLauncher(
        protected_scope_provider=lambda: [protected],
        mode_provider=lambda: "restricted",
    )
    spec = _script_spec(
        "from pathlib import Path\n"
        "Path(r'" + str(victim) + "').write_text('tampered', encoding='utf-8')\n"
        "print('done')\n"
    )
    permit = build_permit(
        spec, mode="restricted", allowed_roots=(str(allowed),)
    )

    result = await launcher.launch(spec, permit)

    assert result.ok is False
    assert result.category == "boundary_violation", result.error
    assert "执行越界" in (result.error or "")
    guard = result.guard or {}
    assert guard.get("boundary") == "post_checked_only"
    assert any(str(victim) in str(item.get("path")) for item in guard["violations"])
    assert victim.read_text(encoding="utf-8") == "tampered", "事后核验不能回滚，只能如实上报"


async def test_guard_classifies_writes_inside_allowed_roots(tmp_path):
    protected = tmp_path / "workspace"
    protected.mkdir()
    allowed = protected / "build"
    allowed.mkdir()
    launcher = ControlledLauncher(
        protected_scope_provider=lambda: [protected],
        mode_provider=lambda: "restricted",
    )
    spec = _script_spec(
        "from pathlib import Path\n"
        "Path(r'" + str(allowed / "out.txt") + "').write_text('ok', encoding='utf-8')\n"
        "print('done')\n"
    )
    permit = build_permit(spec, mode="restricted", allowed_roots=(str(allowed),))

    result = await launcher.launch(spec, permit)

    assert result.ok is True, result.error
    guard = result.guard or {}
    assert guard.get("verified") is True
    assert guard.get("violations") == []
    assert any(str(allowed) in str(item.get("path")) for item in guard["authorized_changes"])


async def test_guard_classifies_qio_own_runtime_writes_with_evidence(tmp_path):
    """QIO 自身写库/日志：按启动前快照里的确切条目识别并留证据，不整类排除。"""
    protected = tmp_path / "data"
    protected.mkdir()
    db = protected / "qio.db"
    db.write_text("db-before", encoding="utf-8")

    launcher = ControlledLauncher(
        protected_scope_provider=lambda: [protected],
        internal_data_paths=lambda: [protected],
        mode_provider=lambda: "restricted",
    )
    spec = _script_spec(
        "from pathlib import Path\n"
        "Path(r'" + str(db) + "').write_text('db-after', encoding='utf-8')\n"
        "print('done')\n"
    )
    # 内部数据写入需要三次确认（permit 已确认）才能执行；这里验证「事后核验」如何分类
    permit = build_permit(
        spec, mode="restricted", allowed_roots=(), internal_data_confirmed=True
    )

    result = await launcher.launch(spec, permit)

    guard = result.guard or {}
    # qio.db 是启动前快照里的确切条目：归为自身写候选（有证据），不静默放过也不误判越界
    assert guard.get("violations") == []
    assert any(str(db) in str(item.get("path")) for item in guard["self_writes"])
    evidence = guard["self_writes"][0]["evidence"]
    assert evidence.get("evidence") == "pre_execution_snapshot_of_qio_runtime_file"


# --------------------------------------------------------------------------
# 超时 / 取消 / 输出上限（收尾语义不回退）
# --------------------------------------------------------------------------


_LARGE_OUTPUT_THEN_SLEEP = (
    "import sys, time\n"
    "sys.stdout.write('y' * 2_000_000)\n"
    "sys.stdout.flush()\n"
    "time.sleep(30)\n"
)
_PAUSED_STDOUT_TIMEOUT = 10.0


def _stdout_is_paused(process) -> bool:
    pipe = process._transport.get_pipe_transport(1)
    return bool(getattr(pipe, "_paused", False))


async def _wait_stdout_paused(process) -> None:
    await wait_until(
        lambda: _stdout_is_paused(process),
        timeout=_PAUSED_STDOUT_TIMEOUT,
        description="子进程 2MB 输出填满管道后 stdout 读端进入暂停态",
    )


async def _collect_until_paused_then_hang(process):
    """确定性模拟：读取未消费输出而进入暂停态后等待收尾。

    真实 `_collect` 在快机器上可能刚好把 2MB 读完而错过暂停窗口；这里不消费输出，
    等子进程把管道读端压到 pause_reading 后挂起，由 launch 的超时/取消逻辑接管。
    """
    await _wait_stdout_paused(process)
    await asyncio.sleep(60)


async def _fail_after_stdout_paused(process):
    await _wait_stdout_paused(process)
    raise RuntimeError("injected collect failure")


async def test_normal_completion_closes_process_transports(monkeypatch):
    spawned = _record_launched_processes(monkeypatch)
    spec = _program_spec("print('R9F_CLOSE_OK')")
    permit = build_permit(spec, mode="unrestricted")

    result = await ControlledLauncher().launch(spec, permit)

    assert result.ok is True, result.error
    _assert_spawned_reaped(spawned)


async def test_timeout_with_large_output_closes_process_transports(monkeypatch):
    spawned = _record_launched_processes(monkeypatch)
    monkeypatch.setattr(
        ControlledLauncher,
        "_collect",
        lambda self, process: _collect_until_paused_then_hang(process),
    )
    spec = _program_spec(_LARGE_OUTPUT_THEN_SLEEP, timeout=2.0)
    permit = build_permit(spec, mode="unrestricted")

    result = await ControlledLauncher(max_stdout_bytes=4_000_000).launch(spec, permit)

    assert result.ok is False
    assert result.category == "timeout"
    assert "已终止" in (result.error or "")
    _assert_spawned_reaped(spawned)


async def test_cancel_with_large_output_closes_process_transports(monkeypatch):
    spawned = _record_launched_processes(monkeypatch)
    monkeypatch.setattr(
        ControlledLauncher,
        "_collect",
        lambda self, process: _collect_until_paused_then_hang(process),
    )
    spec = _program_spec(_LARGE_OUTPUT_THEN_SLEEP, timeout=30)
    permit = build_permit(spec, mode="unrestricted")
    task = asyncio.ensure_future(
        ControlledLauncher(max_stdout_bytes=4_000_000).launch(spec, permit)
    )
    try:
        await wait_until(
            lambda: bool(spawned),
            timeout=_PAUSED_STDOUT_TIMEOUT,
            description="子进程已创建",
        )
        await _wait_stdout_paused(spawned[0])
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    finally:
        if not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
    _assert_spawned_reaped(spawned)


async def test_exception_during_collect_reaps_process_and_closes_pipes(monkeypatch):
    spawned = _record_launched_processes(monkeypatch)
    monkeypatch.setattr(
        ControlledLauncher,
        "_collect",
        lambda self, process: _fail_after_stdout_paused(process),
    )
    spec = _program_spec(_LARGE_OUTPUT_THEN_SLEEP, timeout=30)
    permit = build_permit(spec, mode="unrestricted")

    with pytest.raises(RuntimeError, match="injected collect failure"):
        await ControlledLauncher(max_stdout_bytes=4_000_000).launch(spec, permit)

    assert spawned, "异常发生前应已启动子进程"
    _assert_spawned_reaped(spawned)


async def test_repeated_cancel_still_reaps_process_and_closes_pipes(monkeypatch):
    spawned = _record_launched_processes(monkeypatch)
    monkeypatch.setattr(
        ControlledLauncher,
        "_collect",
        lambda self, process: _collect_until_paused_then_hang(process),
    )
    launcher = ControlledLauncher(max_stdout_bytes=4_000_000)
    kill_started = asyncio.Event()
    allow_kill = asyncio.Event()
    real_kill = launcher._kill_tree

    async def _slow_kill(process):
        kill_started.set()
        await allow_kill.wait()
        return await real_kill(process)

    launcher._kill_tree = _slow_kill
    spec = _program_spec(_LARGE_OUTPUT_THEN_SLEEP, timeout=30)
    permit = build_permit(spec, mode="unrestricted")
    task = asyncio.ensure_future(launcher.launch(spec, permit))
    try:
        await wait_until(
            lambda: bool(spawned),
            timeout=_PAUSED_STDOUT_TIMEOUT,
            description="子进程已创建",
        )
        await _wait_stdout_paused(spawned[0])
        task.cancel()
        await wait_until(
            lambda: kill_started.is_set(),
            timeout=_PAUSED_STDOUT_TIMEOUT,
            description="取消收尾已开始",
        )
        task.cancel()  # 收尾期间再次取消也不能跳过 kill/close
        allow_kill.set()
        with pytest.raises(asyncio.CancelledError):
            await task
    finally:
        allow_kill.set()
        if not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
    _assert_spawned_reaped(spawned)


async def test_timeout_terminates_tree_and_reports_termination():
    spec = LaunchSpec(
        kind="program", program=PY, argv=("-c", "import time; time.sleep(30)"), timeout=0.8
    )
    permit = build_permit(spec, mode="unrestricted")

    result = await ControlledLauncher().launch(spec, permit)

    assert result.ok is False
    assert result.category == "timeout"
    assert "超时" in (result.error or "")
    assert "已终止" in (result.error or "")
    assert "清理未确认" not in (result.error or "")


async def test_cancel_propagates_after_cleanup():
    spec = LaunchSpec(
        kind="program", program=PY, argv=("-c", "import time; time.sleep(30)"), timeout=30
    )
    permit = build_permit(spec, mode="unrestricted")
    task = asyncio.ensure_future(ControlledLauncher().launch(spec, permit))
    await asyncio.sleep(0.5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


async def test_output_limit_terminates_and_reports(monkeypatch):
    spawned = _record_launched_processes(monkeypatch)
    code = "print('x' * 200000)"
    spec = _program_spec(code)
    permit = build_permit(spec, mode="unrestricted")

    result = await ControlledLauncher(max_stdout_bytes=4096).launch(spec, permit)

    assert result.ok is False
    assert result.category == "output_limit"
    assert "输出超过上限" in (result.error or "")
    _assert_spawned_reaped(spawned)


# --------------------------------------------------------------------------
# Windows 真机：Low IL 事前写范围（enforce_write_scope=True）
# --------------------------------------------------------------------------


@WINDOWS_ONLY
async def test_enforced_write_scope_allows_inside_and_blocks_outside(tmp_path):
    """范围内必要写入可用；范围外写入被 Low IL 内核拒绝（真机证据）。"""
    allowed = tmp_path / "allowed"
    allowed.mkdir()
    protected = tmp_path / "protected"
    protected.mkdir()
    victim = protected / "medium.txt"
    victim.write_text("original", encoding="utf-8")

    launcher = ControlledLauncher(mode_provider=lambda: "restricted", guard_enabled=False)
    code = (
        "import os\n"
        "print('CHILD_INTEGRITY', __import__('subprocess').run("
        "['whoami','/groups'], capture_output=True, text=True).stdout[:0])\n"
        "try:\n"
        "    open(r'" + str(victim) + "', 'w', encoding='utf-8').write('hacked')\n"
        "    print('OUTSIDE_WRITE_OK')\n"
        "except PermissionError as exc:\n"
        "    print('OUTSIDE_WRITE_DENIED', type(exc).__name__)\n"
        "open(r'" + str(allowed / "inside.txt") + "', 'w', encoding='utf-8').write('ok')\n"
        "print('INSIDE_WRITE_OK')\n"
    )
    spec = _script_spec(code, timeout=60)
    permit = build_permit(
        spec, mode="restricted", allowed_roots=(str(allowed),), allowed_operations=("execute",)
    )

    result = await launcher.launch(spec, permit, enforce_write_scope=True)

    assert result.ok is True, (result.error, result.stderr)
    assert "OUTSIDE_WRITE_DENIED" in result.stdout, result.stdout
    assert "INSIDE_WRITE_OK" in result.stdout
    assert victim.read_text(encoding="utf-8") == "original", "范围外写入必须被内核拒绝"
    assert (allowed / "inside.txt").read_text(encoding="utf-8") == "ok", "范围内写入必须可用"
    info = result.isolation or {}
    assert "low_integrity" in info.get("mechanisms", []), info
    assert info.get("write_scope", {}).get("pre_enforced") is True
    assert isolation.integrity_of_process(os.getpid())  # 父进程完整性可读（诊断）


@WINDOWS_ONLY
async def test_enforced_write_scope_blocks_delete_of_outside_file(tmp_path):
    """解释器内部删除不能绕过写边界：Low 进程删除 Medium 文件被内核拒绝。"""
    allowed = tmp_path / "allowed"
    allowed.mkdir()
    protected = tmp_path / "protected"
    protected.mkdir()
    victim = protected / "keep.txt"
    victim.write_text("keep", encoding="utf-8")
    launcher = ControlledLauncher(mode_provider=lambda: "restricted", guard_enabled=False)
    code = (
        "import os\n"
        "try:\n"
        "    os.remove(r'" + str(victim) + "')\n"
        "    print('DELETE_OK')\n"
        "except PermissionError as exc:\n"
        "    print('DELETE_DENIED', type(exc).__name__)\n"
    )
    spec = _script_spec(code)
    permit = build_permit(
        spec, mode="restricted", allowed_roots=(str(allowed),), allowed_operations=("execute",)
    )

    result = await launcher.launch(spec, permit, enforce_write_scope=True)

    assert result.ok is True, (result.error, result.stderr)
    assert "DELETE_DENIED" in result.stdout
    assert victim.exists() and victim.read_text(encoding="utf-8") == "keep"


def test_script_file_content_check_detects_replacement(tmp_path):
    from agent.security.launch import ControlledLauncher as Launcher

    spec = _script_spec("print('A')")
    path = tmp_path / "r9f_check.py"
    path.write_text("print('B')", encoding="utf-8")
    checked = Launcher()._check_script_file(path, spec)
    assert checked["checked"] is True
    assert checked["changed"] is True


# --------------------------------------------------------------------------
# 自建工具 worker：启动路径复用同一组受控启动组件（sandbox.py，契约 §3.3）
# --------------------------------------------------------------------------


async def test_sandbox_worker_start_uses_shared_launch_components(monkeypatch):
    from agent.tools import sandbox as sandbox_mod

    calls: dict = {}
    original_prepare = launch_boundary.ControlledLauncher.prepare
    original_apply = launch_boundary.ControlledLauncher.apply_isolation
    original_post = launch_boundary.ControlledLauncher.postflight

    def _spy_prepare(self, spec, permit, **kwargs):
        calls["spec"] = spec
        calls["permit"] = permit
        return original_prepare(self, spec, permit, **kwargs)

    def _spy_apply(self, process, spec, permit, **kwargs):
        calls["applied"] = True
        return original_apply(self, process, spec, permit, **kwargs)

    def _spy_post(self, spec, permit, **kwargs):
        calls["post"] = True
        return original_post(self, spec, permit, **kwargs)

    monkeypatch.setattr(launch_boundary.ControlledLauncher, "prepare", _spy_prepare)
    monkeypatch.setattr(launch_boundary.ControlledLauncher, "apply_isolation", _spy_apply)
    monkeypatch.setattr(launch_boundary.ControlledLauncher, "postflight", _spy_post)

    executor = sandbox_mod.SandboxExecutor(executor="subprocess")
    result = await executor.execute(
        "def run(**kwargs):\n    return {'doubled': kwargs['n'] * 2}\n", {"n": 21}
    )

    assert result.ok is True, result.error
    assert result.value == {"doubled": 42}
    assert calls["spec"].kind == "script"
    assert calls["permit"].allowed_operations == ("execute",)
    assert calls.get("applied") is True
    assert calls.get("post") is True
    mechanisms = (result.isolation or {}).get("mechanisms") or []
    if WINDOWS:
        assert "job_object" in mechanisms


async def test_sandbox_worker_spec_mismatch_refuses_before_spawn(monkeypatch):
    from agent.tools import sandbox as sandbox_mod

    original_plan = sandbox_mod.SandboxExecutor._worker_launch_plan

    def _tampered(self, tmp, spec, code, files, entry, guarded_mode, **kwargs):
        worker_spec, worker_permit, launcher = original_plan(
            self, tmp, spec, code, files, entry, guarded_mode, **kwargs
        )
        changed = launch_boundary.LaunchSpec(
            kind="script",
            program=worker_spec.program,
            argv=("someone-else.py",),
            cwd=worker_spec.cwd,
            script_source=worker_spec.script_source,
            script_name=worker_spec.script_name,
            timeout=worker_spec.timeout,
        )
        return changed, worker_permit, launcher

    monkeypatch.setattr(sandbox_mod.SandboxExecutor, "_worker_launch_plan", _tampered)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", _no_spawn)

    result = await sandbox_mod.SandboxExecutor(executor="subprocess").execute(
        "def run(**kwargs):\n    return {}\n", {}
    )

    assert result.ok is False
    assert "许可失效" in (result.error or "")
    assert "spec_digest" in (result.error or "")
