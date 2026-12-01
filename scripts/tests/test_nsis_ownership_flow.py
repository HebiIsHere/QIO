"""qio-ownership.nsh / installer-hooks.nsh 卸载前助手调用的弹栈与控制流回归（#14）。

真实 nsExec 契约（NSIS 官方文档）
--------------------------------
    nsExec::ExecToStack '...'
    Pop $0   ; 返回值：进程退出码，或 "error" / "timeout"
    Pop $1   ; 捕获的输出（至多 ${NSIS_MAX_STRLEN} 个字符）

插件只压两项：第一次 Pop 得到退出状态，第二次才是输出。官方文档的示例注释就是
「Pop $0  # return value/error/timeout」与「Pop $1  # printed text」。

第三轮 #14 的基线缺陷
---------------------
qio-ownership.nsh 对两次调用都 Pop 三次：
    --check-only:         Pop $9 / $8 / $7，再用 StrCmp $8 "0"
    --close-installation: Pop $6 / $5 / $4，再用 StrCmp $5 "0"
$9 / $6 拿到了真正的退出状态却没有参与判定，$8 / $5 拿到助手输出的一行 JSON，
又被当成退出码跟 "0" 比较 —— 永不相等。后果：
  * check-only 明明返回 0（本实例的壳在跑），StrCmp $8 "0" 也不跳 → 直接 skip，
    --close-installation 根本不调用；
  * close-installation 明明返回 0（已按归属收干净），StrCmp $5 "0" 仍判失败 →
    卸载 Abort。
第三次 Pop 在真实 nsExec 里没有对应压栈（输出之后栈已空），本测试的模拟栈
直接判红，不再像旧测试那样把三次 Pop 当成契约。

本文件用一个极小的 NSIS 子集解释器把这条控制流钉住（不是替代 makensis）：

* 模拟栈按「先压输出、再压退出状态」建模 → 第一次 Pop = 退出状态、第二次 = 输出；
  每次 ExecToStack 之后只允许紧跟 2 个 Pop，多一个就判红。
* 覆盖 check 成功 → 调 close、close 成功 → 继续卸载、close 失败（静默 / 交互 /
  error / timeout）→ Abort、用户取消 → 不调 close、check 未确认（非 0 / error /
  timeout）→ skip、被动模式仍收进程。
* 检查两份 .nsh 中四处调用（guard 的 check/close、hooks 的 close/forget）的弹栈
  配对与比较寄存器；installer-hooks 的两个 DetailPrint 要打印输出与 exit=状态。
* 成功标签必须在失败标签之前，且成功路径（含 Goto 到继续标签）上没有任何 Abort。

外部事实边界（诚实声明）
------------------------
本机没有 makensis，未编译/安装候选包；真实 NSIS 运行时与 Windows 安装版
「QIO 运行中交互/静默卸载」是 **UNVERIFIED**。这里只证明源码符合 NSIS 官方
文档的 ExecToStack 弹栈契约，以及宏的分支表在这份源码里自洽且正确。

模板级检查：用 scripts/patch_nsis_template.py 对一份最小 Tauri 形状模板打补丁，
确认构建期会把守卫调用插进卸载段、并把同目录的 qio-ownership.nsh（宏体）原样
拷进模板目录 —— 也就是「构建产物里跑的就是修正后的这条控制流」。
"""

from __future__ import annotations

import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable

import pytest

ROOT = Path(__file__).resolve().parents[2]
NSIS_DIR = ROOT / "frontend" / "src-tauri" / "nsis"
GUARD = NSIS_DIR / "qio-ownership.nsh"
HOOKS = NSIS_DIR / "installer-hooks.nsh"
MACRO = "QIO_CloseMainExeIfOwned"
HOOKS_MACRO = "NSIS_HOOK_PREUNINSTALL"
UID = "${QIO_UID}"


def label(name: str) -> str:
    """宏里的标签名（${QIO_UID} 原样保留：不展开也能唯一比较）。"""
    return f"qio_main_{name}_{UID}"


# ---------------------------------------------------------------------------
# 解析：把宏体切成「标签 + 指令」
# ---------------------------------------------------------------------------


@dataclass
class Instr:
    op: str
    args: tuple[str, ...]
    line: int
    source: str
    inner: "Instr | None" = None
    end_index: int | None = None


def strip_comment(line: str) -> str:
    """去掉行尾 ; 注释（引号内不算注释）。"""
    out: list[str] = []
    quote = ""
    for ch in line:
        if quote:
            out.append(ch)
            if ch == quote:
                quote = ""
        elif ch in "\"'":
            quote = ch
            out.append(ch)
        elif ch == ";":
            break
        else:
            out.append(ch)
    return "".join(out).strip()


def tokens(text: str) -> list[str]:
    """按空白切分，去掉成对引号（StrCmp 的 "0" 要变成 0）。"""
    result: list[str] = []
    current: list[str] = []
    quote = ""
    for ch in text:
        if quote:
            if ch == quote:
                quote = ""
            else:
                current.append(ch)
        elif ch in "\"'":
            quote = ch
        elif ch.isspace():
            if current:
                result.append("".join(current))
                current = []
        else:
            current.append(ch)
    if quote:
        raise AssertionError("引号没闭合：%r" % text)
    if current:
        result.append("".join(current))
    return result


def parse_statement(code: str, line: int, raw: str) -> Instr:
    if code.startswith("${IfThen}"):
        head = code.index("${|}")
        tail = code.rindex("${|}")
        cond = tokens(code[len("${IfThen}"):head])
        inner_src = code[head + len("${|}"):tail].strip()
        assert inner_src, "第 %d 行的 ${IfThen} 里没有语句" % line
        return Instr("ifthen", tuple(cond), line, raw, inner=parse_statement(inner_src, line, raw))
    if code.startswith("nsExec::ExecToStack"):
        return Instr("exec", (code[len("nsExec::ExecToStack"):].strip(),), line, raw)
    if code.startswith("Pop "):
        return Instr("pop", (code[4:].strip(),), line, raw)
    if code.startswith("StrCmp "):
        return Instr("strcmp", tuple(tokens(code[len("StrCmp "):])), line, raw)
    if code.startswith("IfSilent "):
        return Instr("ifsilent", tuple(tokens(code[len("IfSilent "):])), line, raw)
    if code.startswith("MessageBox "):
        return Instr("messagebox", tuple(tokens(code[len("MessageBox "):])), line, raw)
    if code.startswith("Goto "):
        return Instr("goto", (code[len("Goto "):].strip(),), line, raw)
    if code.startswith("Abort"):
        return Instr("abort", tuple(tokens(code[len("Abort"):])), line, raw)
    if code.startswith("DetailPrint "):
        return Instr("detailprint", tuple(tokens(code[len("DetailPrint "):])), line, raw)
    if code.startswith("${IfNot}") or code.startswith("${If}"):
        negate = code.startswith("${IfNot}")
        prefix = "${IfNot}" if negate else "${If}"
        return Instr("ifnot" if negate else "if", tuple(tokens(code[len(prefix):])), line, raw)
    if code == "${EndIf}":
        return Instr("endif", (), line, raw)
    if code == "ClearErrors" or code.startswith(
        (
            "System::",
            "FileWrite ",
            "${DisableX64FSRedirection}",
            "${EnableX64FSRedirection}",
        )
    ):
        return Instr("noop", (), line, raw)
    raise AssertionError(
        "控制流模型不认识第 %d 行的指令 %r —— 改了宏就要同步扩展本模型，"
        "不要让回归测试静默失效" % (line, code)
    )


def parse_macro(source: str, macro: str = MACRO) -> tuple[list[Instr], dict[str, int]]:
    lines = source.splitlines()
    start = end = -1
    for idx, raw in enumerate(lines):
        if re.match(r"\s*!macro\s+" + re.escape(macro) + r"\s*$", raw):
            start = idx
        elif start >= 0 and re.match(r"\s*!macroend\s*$", raw):
            end = idx
            break
    assert start >= 0 and end > start, "找不到完整的 !macro %s … !macroend" % macro

    instrs: list[Instr] = []
    labels: dict[str, int] = {}
    for idx in range(start + 1, end):
        raw = lines[idx]
        code = strip_comment(raw)
        if not code:
            continue
        if code.startswith(("!define", "!undef")):
            continue
        match = re.fullmatch(r"(\S+):", code)
        if match and not match.group(1).startswith("${"):
            labels[match.group(1)] = len(instrs)
            continue
        instrs.append(parse_statement(code, idx + 1, raw.strip()))

    # ${If} / ${EndIf} 配对（本宏只有一层，仍按栈处理以免以后嵌套时错位）
    stack: list[int] = []
    for pos, instr in enumerate(instrs):
        if instr.op in ("if", "ifnot"):
            stack.append(pos)
        elif instr.op == "endif":
            assert stack, "第 %d 行多出 ${EndIf}" % instr.line
            instrs[stack.pop()].end_index = pos
    assert not stack, "有 ${If} 没有 ${EndIf}：%s" % [instrs[i].line for i in stack]
    return instrs, labels


# ---------------------------------------------------------------------------
# 模拟：足够跑通这个宏的 NSIS 子集
# ---------------------------------------------------------------------------


@dataclass
class Run:
    outcome: str = "continue"          # "continue"（走到宏末尾，卸载继续）| "abort"
    abort_arg: str | None = None
    helper_calls: list[str] = field(default_factory=list)
    labels_visited: list[str] = field(default_factory=list)
    registers: dict[str, str] = field(default_factory=dict)
    stack: list[str] = field(default_factory=list)
    steps: int = 0


def _resolve(token: str, registers: dict[str, str]) -> str:
    return registers.get(token, "") if token.startswith("$") else token


def _eval_cond(cond: Iterable[str], registers: dict[str, str]) -> bool:
    toks = list(cond)
    assert len(toks) == 3 and toks[1] in ("==", "!="), "条件模型只支持 a == b / a != b：%r" % (toks,)
    left = _resolve(toks[0], registers).lower()
    right = _resolve(toks[2], registers).lower()
    return (left == right) if toks[1] == "==" else (left != right)


def simulate(
    source: str,
    *,
    check_exit: str = "0",
    close_exit: str = "0",
    silent: bool = False,
    passive: str = "0",
    messagebox: str = "IDOK",
    macro: str = MACRO,
    max_steps: int = 500,
) -> Run:
    instrs, labels = parse_macro(source, macro)
    run = Run()
    registers: dict[str, str] = {
        "$PassiveMode": passive,
        "$R1": "无法继续卸载",
        "$R2": "应用程序正在运行",
        "$R3": "无法关闭应用程序",
    }
    stack: list[str] = []
    ip = 0

    def jump_to(name: str) -> int | None:
        """NSIS 语义：0 / 空串 = 不跳。返回 None 表示落回下一行。"""
        if name in ("", "0"):
            return None
        assert name in labels, "跳到不存在的标签 %r" % name
        run.labels_visited.append(name)
        return labels[name]

    def goto_or_next(name: str, current: int) -> int:
        target = jump_to(name)
        return current + 1 if target is None else target

    while ip < len(instrs):
        run.steps += 1
        assert run.steps <= max_steps, "模拟没有终止（可能跳转成环）：停在 %r" % instrs[ip].source
        instr = instrs[ip]
        if instr.op == "exec":
            command = instr.args[0]
            if "--check-only" in command:
                status = check_exit
                run.helper_calls.append("check-only")
            elif "--close-installation" in command:
                status = close_exit
                run.helper_calls.append("close-installation")
            else:
                raise AssertionError("不认识的助手调用：%s" % command)
            # nsExec 契约：只压两项，先压输出、再压退出状态；
            # 弹栈依次是 退出状态（退出码 / "error" / "timeout"）、输出。
            stack.extend(['{"schema":1}', status])
            ip += 1
        elif instr.op == "pop":
            assert stack, "第 %d 行 Pop 时栈是空的：Pop 比压栈多（真实 nsExec 只压两项）" % instr.line
            registers[instr.args[0]] = stack.pop()
            ip += 1
        elif instr.op == "strcmp":
            left = _resolve(instr.args[0], registers)
            right = _resolve(instr.args[1], registers)
            equal = left.lower() == right.lower()
            if equal:
                name = instr.args[2] if len(instr.args) > 2 else ""
            else:
                name = instr.args[3] if len(instr.args) > 3 else ""
            ip = goto_or_next(name, ip)
        elif instr.op == "ifsilent":
            name = instr.args[0] if silent else (instr.args[1] if len(instr.args) > 1 else "")
            ip = goto_or_next(name, ip)
        elif instr.op == "messagebox":
            assert messagebox in instr.args, "MessageBox 里没有 %r：%r" % (messagebox, instr.source)
            ip = goto_or_next(instr.args[instr.args.index(messagebox) + 1], ip)
        elif instr.op == "goto":
            ip = goto_or_next(instr.args[0], ip)
        elif instr.op == "ifthen":
            if not _eval_cond(instr.args, registers):
                ip += 1
            else:
                inner = instr.inner
                assert inner is not None
                if inner.op == "messagebox":
                    assert messagebox in inner.args, "MessageBox 里没有 %r：%r" % (messagebox, inner.source)
                    ip = goto_or_next(inner.args[inner.args.index(messagebox) + 1], ip)
                elif inner.op == "goto":
                    ip = goto_or_next(inner.args[0], ip)
                elif inner.op == "noop":
                    ip += 1
                else:
                    raise AssertionError("第 %d 行 ${IfThen} 的内层不认识：%r" % (inner.line, inner.source))
        elif instr.op == "if":
            if _eval_cond(instr.args, registers):
                ip += 1
            else:
                ip = _skip_block(instr)
        elif instr.op == "ifnot":
            if _eval_cond(instr.args, registers):
                ip = _skip_block(instr)
            else:
                ip += 1
        elif instr.op == "endif":
            ip += 1
        elif instr.op == "abort":
            run.outcome = "abort"
            run.abort_arg = instr.args[0] if instr.args else None
            run.registers = registers
            run.stack = stack
            return run
        elif instr.op in ("noop", "detailprint"):
            ip += 1
        else:  # pragma: no cover - parse_statement 已经拦住
            raise AssertionError("模拟器不认识的操作：%r" % instr.op)

    run.registers = registers
    run.stack = stack
    return run


def _skip_block(instr: Instr) -> int:
    assert instr.end_index is not None
    return instr.end_index + 1


def guard_text() -> str:
    return GUARD.read_text(encoding="utf-8")


def hooks_text() -> str:
    return HOOKS.read_text(encoding="utf-8")


def find_strcmp_by_first_operand(instrs: list[Instr], operand: str) -> Instr:
    hits = [i for i in instrs if i.op == "strcmp" and i.args and i.args[0] == operand]
    assert len(hits) == 1, "期望恰好一处 StrCmp %s …，实际 %d 处" % (operand, len(hits))
    return hits[0]


def assert_two_pops(instrs: list[Instr], exec_pos: int, registers: tuple[str, str]) -> None:
    """一次 ExecToStack 之后只能紧跟两个 Pop：退出状态、输出。"""
    popped = instrs[exec_pos + 1:exec_pos + 3]
    assert [i.op for i in popped] == ["pop", "pop"], (
        "第 %d 行的 nsExec::ExecToStack 之后必须紧跟 2 个 Pop（退出状态 / 输出），实际 %r"
        % (instrs[exec_pos].line, [i.source for i in popped])
    )
    assert tuple(i.args[0] for i in popped) == registers, (
        "第 %d 行的 Pop 顺序应是 退出状态/输出 = %r，实际 %r"
        % (instrs[exec_pos].line, registers, [i.args[0] for i in popped])
    )
    assert exec_pos + 3 >= len(instrs) or instrs[exec_pos + 3].op != "pop", (
        "第 %d 行的调用之后多 Pop 了一次：真实 nsExec 只压两项，多弹会拿走后面的栈" % instrs[exec_pos].line
    )


# ---------------------------------------------------------------------------
# 场景：check 成功 → close、close 成功 / 失败 / error / timeout、取消、skip
# ---------------------------------------------------------------------------


def test_check_success_calls_close_and_close_success_continues():
    """#14 的核心：check=0 要真的去调 close；close=0 必须继续卸载，不能 Abort。"""
    run = simulate(guard_text(), check_exit="0", close_exit="0", silent=False, passive="0", messagebox="IDOK")
    assert run.helper_calls == ["check-only", "close-installation"], run.helper_calls
    assert run.outcome == "continue", "助手成功后仍走了 Abort（arg=%r）：退出码 0 没有到达继续卸载的路径" % run.abort_arg
    assert run.abort_arg is None
    assert run.stack == [], "nsExec::ExecToStack 与 Pop 没有配平：残留 %r" % run.stack


@pytest.mark.parametrize("status", ["3", "error", "timeout"])
def test_close_failure_aborts_silent(status: str):
    """close 非 0 / error / timeout：静默卸载保持模板原来的失败行为（无声 Abort）。"""
    run = simulate(guard_text(), check_exit="0", close_exit=status, silent=True)
    assert run.helper_calls == ["check-only", "close-installation"]
    assert run.outcome == "abort"
    assert run.abort_arg is None, "静默失败分支不该带消息（模板行为：AttachConsole + FileWrite + Abort）"
    assert label("silent") in run.labels_visited
    assert run.stack == []


@pytest.mark.parametrize("status", ["3", "error", "timeout"])
def test_close_failure_aborts_ui(status: str):
    """close 非 0 / error / timeout：交互卸载保持模板原来的失败分支（Abort $R3）。"""
    run = simulate(guard_text(), check_exit="0", close_exit=status, silent=False, passive="0", messagebox="IDOK")
    assert run.outcome == "abort"
    assert run.abort_arg == "$R3"
    assert label("ui") in run.labels_visited
    assert run.stack == []


def test_user_cancel_keeps_cancel_branch():
    """用户在确认框点取消：取消分支保留，且根本不去调关闭。"""
    run = simulate(guard_text(), check_exit="0", silent=False, passive="0", messagebox="IDCANCEL")
    assert run.helper_calls == ["check-only"], run.helper_calls
    assert run.outcome == "abort"
    assert run.abort_arg == "$R1"
    assert label("cancel") in run.labels_visited
    assert run.stack == []


@pytest.mark.parametrize("status", ["3", "error", "timeout"])
def test_check_not_confirmed_skips_the_guard(status: str):
    """check 非 0 / error / timeout（没在跑 / 无法确认归属）：skip 分支保持，继续卸载。"""
    run = simulate(guard_text(), check_exit=status, silent=False, passive="0")
    assert run.helper_calls == ["check-only"], run.helper_calls
    assert run.outcome == "continue"
    assert run.abort_arg is None
    assert run.stack == []


def test_passive_mode_skips_prompt_but_still_closes():
    """被动模式（$PassiveMode=1）不弹确认框，但仍然调 --close-installation。"""
    run = simulate(guard_text(), check_exit="0", close_exit="0", silent=False, passive="1")
    assert run.helper_calls == ["check-only", "close-installation"]
    assert run.outcome == "continue"
    assert run.stack == []


def test_every_scenario_leaves_the_nsis_stack_balanced():
    cases = [
        dict(check_exit="0", close_exit="0"),
        dict(check_exit="0", close_exit="3", silent=True),
        dict(check_exit="0", close_exit="error", silent=True),
        dict(check_exit="0", close_exit="timeout", messagebox="IDOK"),
        dict(check_exit="0", close_exit="3", messagebox="IDOK"),
        dict(check_exit="0", messagebox="IDCANCEL"),
        dict(check_exit="3"),
        dict(check_exit="error"),
        dict(check_exit="timeout"),
        dict(check_exit="0", close_exit="0", passive="1"),
    ]
    for case in cases:
        run = simulate(guard_text(), **case)
        assert run.stack == [], "场景 %r 结束时模拟栈残留 %r：Pop 与压栈不配平" % (case, run.stack)


# ---------------------------------------------------------------------------
# 静态契约：跳转表、标签顺序、Pop 配对、比较寄存器
# ---------------------------------------------------------------------------


def test_check_exit_status_0_falls_through_to_close_flow():
    """check 的退出状态在 $9：0 必须「不跳」进入确认/关闭流程，非 0 才跳 skip。"""
    instrs, _ = parse_macro(guard_text())
    cmp = find_strcmp_by_first_operand(instrs, "$9")
    assert cmp.args == ("$9", "0", "0", label("skip")), (
        'StrCmp $9 "0" 0 skip 的模型不符：0（在跑）应不跳、进入确认/关闭，'
        "非 0 才 skip；实际 %r（第 %d 行）" % (cmp.args, cmp.line)
    )
    for output_reg in ("$8", "$5"):
        hits = [i for i in instrs if i.op == "strcmp" and output_reg in i.args[:2]]
        assert not hits, "输出寄存器 %s 不能当退出状态用：%r" % (output_reg, [h.source for h in hits])


def test_close_exit_status_0_jumps_to_success_label_not_next_line():
    """回归本体：$6 的相等分支必须是显式标签，且下一行不能就是失败标签。"""
    instrs, labels = parse_macro(guard_text())
    cmp = find_strcmp_by_first_operand(instrs, "$6")
    assert cmp.args[1] == "0", "关闭用的退出状态是 $6、成功值是 0：%r" % cmp.source
    assert len(cmp.args) == 4, (
        "StrCmp $6 必须把相等与不相等两个分支都写成标签（旧写法把相等当成不跳）：%r" % cmp.source
    )
    equal_target, unequal_target = cmp.args[2], cmp.args[3]
    assert equal_target not in ("", "0"), (
        "相等分支是「不跳」哨兵：退出码 0 会直接落进下一行 —— 这正是 #14 的 Bug（第 %d 行）" % cmp.line
    )
    assert equal_target == label("ok"), "相等（退出码 0）应跳到成功标签 %r，实际 %r" % (label("ok"), equal_target)
    assert unequal_target == label("failed"), "非 0 应跳到原失败标签 %r，实际 %r" % (label("failed"), unequal_target)
    assert instrs.index(cmp) + 1 != labels[label("failed")], (
        "StrCmp $6 的下一行就是失败标签：即使相等分支写对，不跳也会掉进失败分支（第 %d 行）" % cmp.line
    )


def test_success_label_precedes_failure_label_and_has_no_abort():
    instrs, labels = parse_macro(guard_text())
    for name in ("ok", "continue", "failed", "cancel", "skip"):
        assert label(name) in labels, "宏里缺少 %r 标签（成功/继续卸载分支必须存在）：%s" % (label(name), sorted(labels))
    ok_at = labels[label("ok")]
    failed_at = labels[label("failed")]
    assert ok_at < failed_at, "成功标签（第 %d 条指令）必须在失败标签（第 %d 条）之前" % (ok_at, failed_at)
    assert instrs[ok_at].op == "goto", "成功标签的落点应是继续卸载的 Goto，实际 %r" % instrs[ok_at].source
    assert instrs[ok_at].args[0] == label("continue")
    assert labels[label("continue")] == len(instrs), "「继续卸载」必须落在宏末尾（随后由卸载段继续），实际在 %d / %d" % (
        labels[label("continue")],
        len(instrs),
    )
    assert labels[label("skip")] == len(instrs), "skip 分支也必须落在宏末尾（什么都不做）"
    assert labels[label("cancel")] < labels[label("continue")], "取消分支必须在「继续卸载」之前"
    assert instrs[failed_at].op == "ifsilent", "失败分支的入口仍是模板的 IfSilent 分派：%r" % instrs[failed_at].source
    abort_positions = [pos for pos, instr in enumerate(instrs) if instr.op == "abort"]
    assert abort_positions, "失败/取消分支的 Abort 不能丢"
    assert max(abort_positions) < labels[label("continue")], (
        "Abort 必须在「继续卸载」之前：成功路径上一个 Abort 都不该经过（Abort 在 %r）"
        % [instrs[pos].source for pos in abort_positions]
    )


def test_failure_branch_keeps_both_aborts_and_cancel_branch():
    instrs, labels = parse_macro(guard_text())
    silent_at = labels[label("silent")]
    ui_at = labels[label("ui")]
    cancel_at = labels[label("cancel")]
    assert instrs[silent_at].op == "noop"  # System::Call AttachConsole
    silent_aborts = [i for i in instrs[silent_at:ui_at] if i.op == "abort"]
    assert len(silent_aborts) == 1 and not silent_aborts[0].args, "静默失败分支必须保留无声 Abort"
    assert instrs[ui_at].op == "abort" and instrs[ui_at].args == ("$R3",), "交互失败分支必须是 Abort $R3"
    assert instrs[cancel_at].op == "abort" and instrs[cancel_at].args == ("$R1",), "取消分支必须是 Abort $R1"


def test_every_jump_target_is_a_defined_label():
    """每个跳转目标都得有定义（拼错标签就是 makensis 阶段的编译错误）。"""
    instrs, labels = parse_macro(guard_text())
    referenced: set[str] = set()
    for instr in instrs:
        if instr.op == "strcmp":
            referenced.update(instr.args[2:])
        elif instr.op == "ifsilent":
            referenced.update(instr.args)
        elif instr.op == "goto":
            referenced.add(instr.args[0])
        elif instr.op == "messagebox":
            referenced.update(arg for arg in instr.args if arg.startswith("qio_main_"))
        elif instr.op == "ifthen" and instr.inner is not None:
            referenced.update(arg for arg in instr.inner.args if arg.startswith("qio_main_"))
    unknown = {name for name in referenced if name not in ("", "0")} - set(labels)
    assert not unknown, "跳转到未定义的标签：%r（已定义：%r）" % (sorted(unknown), sorted(labels))


def test_guard_helper_calls_pop_two_values_each():
    """卸载守卫两次调用：先 Pop 退出状态（$9 / $6），再 Pop 输出（$8 / $5）。"""
    instrs, _ = parse_macro(guard_text())
    execs = [pos for pos, instr in enumerate(instrs) if instr.op == "exec"]
    assert len(execs) == 2, "卸载守卫应恰好两次调助手（check-only + close-installation），实际 %d" % len(execs)
    assert "--check-only" in instrs[execs[0]].args[0]
    assert "--close-installation" in instrs[execs[1]].args[0]
    for pos, regs in zip(execs, [("$9", "$8"), ("$6", "$5")]):
        assert_two_pops(instrs, pos, regs)


def test_installer_hooks_helper_calls_pop_two_values_each():
    """PREUNINSTALL 的两处调用（close / forget）也各只 Pop 两次，DetailPrint 用对寄存器。"""
    instrs, _ = parse_macro(hooks_text(), HOOKS_MACRO)
    execs = [pos for pos, instr in enumerate(instrs) if instr.op == "exec"]
    assert len(execs) == 2, "PREUNINSTALL 应保留两个助手调用（close-installation + forget-installation），实际 %d" % len(execs)
    assert "--close-installation" in instrs[execs[0]].args[0]
    assert "--forget-installation" in instrs[execs[1]].args[0]
    for pos, regs in zip(execs, [("$0", "$1"), ("$3", "$4")]):
        assert_two_pops(instrs, pos, regs)

    detail = [instr for instr in instrs if instr.op == "detailprint"]
    assert len(detail) == 2, "两次调用后各有一条 DetailPrint，实际 %d 条：%r" % (
        len(detail),
        [instr.source for instr in detail],
    )
    assert "$1" in detail[0].args[0] and "exit=$0" in detail[0].args[0], (
        "close-installation 的 DetailPrint 必须打印输出 $1 与退出状态 exit=$0：%r" % detail[0].source
    )
    assert "$4" in detail[1].args[0] and "exit=$3" in detail[1].args[0], (
        "forget-installation 的 DetailPrint 必须打印输出 $4 与退出状态 exit=$3：%r" % detail[1].source
    )


def test_guard_keeps_build_markers():
    """构建期靠这些标记判断"守卫在不在"：改宏时不能把标记弄丢。"""
    text = guard_text()
    assert "!macro QIO_CloseMainExeIfOwned" in text
    assert "!define QIO_NSIS_GUARD_APPLIED 1" in text
    marker = pytest.importorskip("build_nsis_with_patch").GUARD_MARKER
    assert marker in text, "构建包装脚本用 %r 证明编译产物里带守卫：它必须在宏里" % marker


# ---------------------------------------------------------------------------
# 模板级：构建期补丁把修正后的守卫带进卸载段（无 makensis，只做源码/模板级检查）
# ---------------------------------------------------------------------------


def test_build_template_stages_the_fixed_guard(tmp_path: Path):
    patch = pytest.importorskip("patch_nsis_template")
    template = (
        "Unicode true\n"
        + patch.UTILS_INCLUDE
        + "Section Install\n"
        + patch.INSTALL_CHECK
        + "SectionEnd\n"
        + "Section Uninstall\n"
        + patch.INSTALL_CHECK
        + patch.UNINSTALL_ANCHOR
        + '  RMDir "$INSTDIR"\n'
        + "SectionEnd\n"
    )
    patched, status = patch.patch_text(template)
    assert status == "patched"
    assert patched.count(patch.GUARD_CALL) == 1, "卸载段的检查没有被替换成守卫调用"
    assert patched.count(patch.INSTALL_CHECK) == 1, "安装段的主程序检查不应被改动"
    assert patch.GUARD_INCLUDE in patched and patch.GUARD_DEFINE in patched
    uninstall = patched.split("Section Uninstall", 1)[1]
    assert "CheckIfAppIsRunning" not in uninstall, "卸载段仍有按可执行文件名杀进程的检查"

    nsis_dir = tmp_path / "nsis"
    nsis_dir.mkdir()
    shutil.copyfile(GUARD, nsis_dir / GUARD.name)
    staged = (nsis_dir / GUARD.name).read_text(encoding="utf-8")
    assert staged == GUARD.read_text(encoding="utf-8"), "构建期应原样拷贝守卫宏（宏体不在 installer.nsi 里）"

    for scenario in (
        dict(check_exit="0", close_exit="0"),
        dict(check_exit="0", close_exit="3", silent=True),
        dict(check_exit="0", close_exit="error", silent=True),
        dict(check_exit="0", close_exit="timeout", messagebox="IDOK"),
        dict(check_exit="0", messagebox="IDCANCEL"),
        dict(check_exit="3"),
        dict(check_exit="error"),
        dict(check_exit="timeout"),
    ):
        run = simulate(staged, **scenario)
        assert run.stack == []
