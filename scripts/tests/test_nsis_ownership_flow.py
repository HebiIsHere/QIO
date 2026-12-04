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
* 第二轮 #14（本文件下半部分）：真实安装包里 `NSIS_HOOK_PREUNINSTALL` 在模板守卫
  `QIO_CloseMainExeIfOwned` **之前**执行（生成模板 Section Uninstall 的既有顺序），
  所以交互确认必须落在那里、落在**任何关闭动作之前**：
    - 在跑 → 先弹 MB_OKCANCEL，确认后才调 --close-installation；
    - 取消 → Abort，且**一次 close 都不调**（实例继续跑、安装文件保留）；
    - close 非 0 / error / timeout → 显示原因并 Abort（不再"往下走"）；
    - 静默（/S）与被动模式（/P）不弹框；静默失败同样 Abort，并把原因写进控制台；
    - 没在跑 / 无法确认（check 非 0）→ 不弹框，继续卸载（绝不回退成按名字杀）。
* 检查两份 .nsh 中四处调用（guard 的 check/close、hooks 的 check/close）的弹栈
  配对与比较寄存器；两处 DetailPrint 要打印输出与 exit=状态。
* hooks 与模板守卫的衔接：PREUNINSTALL 收干净之后，守卫拿到的 check 是 3 →
  走 skip，不重复弹框、也不重复关（同一次卸载里只有一个确认框）。
* 归属记录迁移（--forget-installation / 用户目录记录）不在本次最小移植里。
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
    """模板守卫宏里的标签名（${QIO_UID} 原样保留：不展开也能唯一比较）。"""
    return f"qio_main_{name}_{UID}"


def hooks_label(name: str) -> str:
    """卸载前钩子宏里的标签名（前缀与守卫区分开，两边互不认错）。"""
    return f"qio_preuninstall_{name}_{UID}"


# MessageBox 的按钮 ID：只有这些 token 才是「按钮 → 跳转」对，其余都算文案。
MESSAGEBOX_BUTTONS = frozenset(
    {"IDOK", "IDCANCEL", "IDABORT", "IDRETRY", "IDIGNORE", "IDYES", "IDNO", "IDCLOSE", "IDTIMEOUT"}
)


def messagebox_returns(args: tuple[str, ...], line: int) -> dict[str, str]:
    """把 MessageBox 的参数切成「按钮 → 跳转目标」。

    args[0] 是 MB_* 标志；后面是文案，以及若干成对的「按钮 标签」。
    MB_OK 这类单按钮框**没有**按钮对 —— 点掉就继续，所以这里返回空表，
    不能像旧模型那样要求每个框都必须有 IDOK。
    """
    table: dict[str, str] = {}
    index = 1
    while index < len(args):
        token = args[index]
        if token in MESSAGEBOX_BUTTONS:
            target = args[index + 1] if index + 1 < len(args) else ""
            assert not target.startswith(("+", "-")), (
                "第 %d 行 MessageBox 用了相对跳转 %r：控制流模型只支持显式标签" % (line, target)
            )
            table[token] = target
            index += 2
        else:
            index += 1
    return table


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
    # 时间线：'check-only' / 'close-installation' / 'messagebox'，按发生顺序。
    # 「确认在 close 之前」「静默一个框都没弹」都靠它断言，而不是靠"看起来对"。
    events: list[str] = field(default_factory=list)
    messageboxes: list[str] = field(default_factory=list)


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

    def show_messagebox(instr: Instr, current: int) -> int:
        """弹一个框：带按钮对的按模拟点击跳转，单按钮框（MB_OK …）点掉就继续。"""
        returns = messagebox_returns(instr.args, instr.line)
        run.messageboxes.append(instr.source)
        run.events.append("messagebox")
        if not returns:
            return current + 1
        assert messagebox in returns, (
            "模拟的点击 %r 不在这个框的按钮里（第 %d 行）：%r"
            % (messagebox, instr.line, sorted(returns))
        )
        return goto_or_next(returns[messagebox], current)

    while ip < len(instrs):
        run.steps += 1
        assert run.steps <= max_steps, "模拟没有终止（可能跳转成环）：停在 %r" % instrs[ip].source
        instr = instrs[ip]
        if instr.op == "exec":
            command = instr.args[0]
            if "--check-only" in command:
                status = check_exit
                run.helper_calls.append("check-only")
                run.events.append("check-only")
            elif "--close-installation" in command:
                status = close_exit
                run.helper_calls.append("close-installation")
                run.events.append("close-installation")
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
            ip = show_messagebox(instr, ip)
        elif instr.op == "goto":
            ip = goto_or_next(instr.args[0], ip)
        elif instr.op == "ifthen":
            if not _eval_cond(instr.args, registers):
                ip += 1
            else:
                inner = instr.inner
                assert inner is not None
                if inner.op == "messagebox":
                    ip = show_messagebox(inner, ip)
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

    # PREUNINSTALL 的两次调用同样要配平（多 Pop 一次就会把后面的栈吃掉）
    for case in [
        dict(check_exit="0", close_exit="0"),
        dict(check_exit="0", close_exit="0", silent=True),
        dict(check_exit="0", close_exit="3", silent=True),
        dict(check_exit="0", close_exit="error", silent=True),
        dict(check_exit="0", close_exit="timeout", messagebox="IDOK"),
        dict(check_exit="0", close_exit="3", messagebox="IDOK"),
        dict(check_exit="0", messagebox="IDCANCEL"),
        dict(check_exit="0", close_exit="0", passive="1"),
        dict(check_exit="3"),
        dict(check_exit="error"),
        dict(check_exit="timeout"),
    ]:
        run = simulate(hooks_text(), macro=HOOKS_MACRO, **case)
        assert run.stack == [], "PREUNINSTALL 场景 %r 结束时模拟栈残留 %r：Pop 与压栈不配平" % (case, run.stack)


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


def test_hooks_helper_calls_pop_two_values_each():
    """PREUNINSTALL 两次调用：先 Pop 退出状态（$9 / $6），再 Pop 输出（$8 / $5）。"""

    instrs, _ = parse_macro(hooks_text(), HOOKS_MACRO)
    execs = [pos for pos, instr in enumerate(instrs) if instr.op == "exec"]
    assert len(execs) == 2, (
        "PREUNINSTALL 应恰好两次调助手（check-only + close-installation），实际 %d：%r"
        % (len(execs), [instrs[pos].source for pos in execs])
    )
    assert "--check-only" in instrs[execs[0]].args[0]
    assert "--close-installation" in instrs[execs[1]].args[0]
    for pos, regs in zip(execs, [("$9", "$8"), ("$6", "$5")]):
        assert_two_pops(instrs, pos, regs)

    # 输出寄存器不许当退出状态用：旧写法把 JSON 输出跟 "0" 比，永不相等。
    for output_reg in ("$8", "$5"):
        hits = [i for i in instrs if i.op == "strcmp" and output_reg in i.args[:2]]
        assert not hits, "输出寄存器 %s 不能当退出状态用：%r" % (output_reg, [h.source for h in hits])

    detail = [instr for instr in instrs if instr.op == "detailprint"]
    assert len(detail) == 2, "两次调用各应有一条 DetailPrint，实际 %d 条：%r" % (
        len(detail),
        [instr.source for instr in detail],
    )
    assert "$8" in detail[0].args[0] and "exit=$9" in detail[0].args[0], (
        "check-only 的 DetailPrint 必须打印输出 $8 与退出状态 exit=$9：%r" % detail[0].source
    )
    assert "$5" in detail[1].args[0] and "exit=$6" in detail[1].args[0], (
        "close-installation 的 DetailPrint 必须打印输出 $5 与退出状态 exit=$6：%r" % detail[1].source
    )


# ---------------------------------------------------------------------------
# #14 第二轮：PREUNINSTALL 里的交互确认必须发生在**任何关闭动作之前**
# ---------------------------------------------------------------------------


def test_hooks_prompts_before_closing_when_the_instance_runs():
    """在跑 + 交互：时间线必须是 check → 确认框 → close（顺序就是 bug 本身）。"""
    run = simulate(hooks_text(), check_exit="0", close_exit="0", silent=False, passive="0",
                   messagebox="IDOK", macro=HOOKS_MACRO)
    assert run.events == ["check-only", "messagebox", "close-installation"], (
        "确认框必须夹在 check 与 close 之间，实际时间线 %r" % (run.events,)
    )
    assert "MessageBox MB_OKCANCEL " in run.messageboxes[0], (
        "确认框必须是 MB_OKCANCEL（用户要能取消），实际 %r" % run.messageboxes[0]
    )
    assert "$PassiveMode != 1" in run.messageboxes[0], (
        "确认框必须只在有交互界面时弹（被动模式 /P 不该看到它）：%r" % run.messageboxes[0]
    )
    assert '"${QIO_PREUNINSTALL_PROMPT}"' in run.messageboxes[0], (
        "确认框文案要用编译期字面量：$R2 在卸载器里是空的（模板填充它的宏已被守卫替换）"
    )
    assert "$R2" not in run.messageboxes[0], "别用 $R2 当文案：卸载器运行时它是空串"
    assert run.outcome == "continue", "确认 + 关闭成功之后必须继续卸载（abort_arg=%r）" % run.abort_arg
    assert run.stack == []


def test_hooks_prompt_text_explains_running_and_asks_to_continue():
    """文案本身要说明「QIO 正在运行 + 关闭并继续卸载 + 取消的后果」。"""
    match = re.search(r'!define QIO_PREUNINSTALL_PROMPT "([^"]+)"', hooks_text())
    assert match, "缺 !define QIO_PREUNINSTALL_PROMPT：确认框会没有文字"
    prompt = match.group(1)
    for needle in ("QIO 正在运行", "关闭", "继续卸载", "取消"):
        assert needle in prompt, "确认框文案缺 %r：%r" % (needle, prompt)
    failure = re.search(r'!define QIO_PREUNINSTALL_CLOSE_FAILED "([^"]+)"', hooks_text())
    assert failure, "缺 !define QIO_PREUNINSTALL_CLOSE_FAILED：关闭失败时没有可读原因"
    assert "安装文件" in failure.group(1), (
        "失败提示要说明安装文件保留（用户最关心的就是这个）：%r" % failure.group(1)
    )


def test_hooks_cancel_never_closes_and_stops_the_uninstall():
    """取消：Abort，且**一次 close 都不调** —— 实例继续跑、安装文件保留。"""
    run = simulate(hooks_text(), check_exit="0", close_exit="0", silent=False, passive="0",
                   messagebox="IDCANCEL", macro=HOOKS_MACRO)
    assert run.events == ["check-only", "messagebox"], "取消之后不该再有任何助手调用：%r" % (run.events,)
    assert run.helper_calls == ["check-only"], run.helper_calls
    assert run.outcome == "abort", "取消必须停止卸载"
    assert hooks_label("cancel") in run.labels_visited
    assert run.stack == []


@pytest.mark.parametrize("status", ["3", "error", "timeout"])
def test_hooks_close_failure_aborts_and_shows_the_reason(status: str):
    """close 非 0 / error / timeout：交互卸载要显示原因并 Abort（不能继续删文件）。"""
    run = simulate(hooks_text(), check_exit="0", close_exit=status, silent=False, passive="0",
                   messagebox="IDOK", macro=HOOKS_MACRO)
    assert run.helper_calls == ["check-only", "close-installation"], run.helper_calls
    assert run.outcome == "abort", "关闭失败必须停止卸载（实际继续了）"
    assert hooks_label("failed") in run.labels_visited
    assert hooks_label("ui") in run.labels_visited, "交互失败应走 ui 分支"
    assert hooks_label("silent") not in run.labels_visited, "交互卸载不该走静默分支"
    assert len(run.messageboxes) == 2, "交互失败应有「确认框 + 失败原因框」，实际 %r" % (run.messageboxes,)
    reason_box = run.messageboxes[-1]
    assert '"${QIO_PREUNINSTALL_CLOSE_FAILED}' in reason_box, "失败框要说清为什么停下：%r" % reason_box
    assert "$5" in reason_box and "exit=$6" in reason_box, (
        "失败框要带上助手的诊断输出（$5，已脱敏）与退出状态：%r" % reason_box
    )
    assert run.stack == []


@pytest.mark.parametrize("status", ["3", "error", "timeout"])
def test_hooks_silent_never_prompts_and_aborts_on_failure(status: str):
    """静默卸载：不弹任何框；关闭失败同样 Abort（不把半份安装删掉）。"""
    run = simulate(hooks_text(), check_exit="0", close_exit=status, silent=True, macro=HOOKS_MACRO)
    assert run.messageboxes == [], "静默卸载弹了框：%r" % (run.messageboxes,)
    assert run.events == ["check-only", "close-installation"], run.events
    assert run.outcome == "abort", "静默卸载关闭失败也必须停下"
    assert hooks_label("silent") in run.labels_visited
    assert run.stack == []


def test_hooks_silent_close_failure_writes_a_readable_reason():
    """静默失败分支要把原因写进控制台（与模板的失败分支同一做法），Abort 本身无消息。"""
    instrs, labels = parse_macro(hooks_text(), HOOKS_MACRO)
    silent_at = labels[hooks_label("silent")]
    ui_at = labels[hooks_label("ui")]
    silent_block = instrs[silent_at:ui_at]
    writes = [instr for instr in silent_block if instr.op == "noop" and "FileWrite" in instr.source]
    assert writes, "静默失败分支没有 FileWrite：/S 下用户看不到任何原因"
    assert "$5" in writes[0].source and "$6" in writes[0].source, (
        "静默失败要把助手的诊断输出（$5）与退出状态（$6）写出来：%r" % writes[0].source
    )
    aborts = [instr for instr in silent_block if instr.op == "abort"]
    assert len(aborts) == 1 and not aborts[0].args, "静默失败分支必须是无声 Abort"
    assert instrs[ui_at].op == "messagebox", "交互失败分支第一条应是说明原因的 MessageBox"
    assert any(instr.op == "abort" for instr in instrs[ui_at:labels[hooks_label("continue")]]), (
        "交互失败分支必须 Abort"
    )


def test_hooks_silent_success_closes_without_any_prompt():
    """静默卸载 + 关闭成功：一个框都不弹，直接继续卸载。"""
    run = simulate(hooks_text(), check_exit="0", close_exit="0", silent=True, macro=HOOKS_MACRO)
    assert run.messageboxes == [], "静默卸载弹了框：%r" % (run.messageboxes,)
    assert run.events == ["check-only", "close-installation"], run.events
    assert run.outcome == "continue"
    assert run.stack == []


def test_hooks_passive_mode_closes_without_a_prompt():
    """被动模式（/P）也不弹框：与模板守卫的 $PassiveMode 判断保持一致。"""
    run = simulate(hooks_text(), check_exit="0", close_exit="0", silent=False, passive="1",
                   macro=HOOKS_MACRO)
    assert run.messageboxes == [], "被动模式弹了框：%r" % (run.messageboxes,)
    assert run.events == ["check-only", "close-installation"], run.events
    assert run.outcome == "continue"


@pytest.mark.parametrize("status", ["3", "error", "timeout"])
def test_hooks_no_running_instance_continues_without_a_prompt(status: str):
    """没在跑 / 无法确认（check 非 0）：不弹框、不 close，直接继续卸载。"""
    run = simulate(hooks_text(), check_exit=status, silent=False, passive="0", macro=HOOKS_MACRO)
    assert run.messageboxes == [], "没有在跑的实例却弹了框：%r" % (run.messageboxes,)
    assert run.events == ["check-only"], "check 非 0 时不该再去调 close：%r" % (run.events,)
    assert run.outcome == "continue"
    assert hooks_label("continue") in run.labels_visited
    assert run.stack == []


def test_hooks_close_exit_zero_reaches_the_continue_label():
    """close 的退出状态在 $6：0 必须跳到「继续卸载」，非 0 才跳失败标签。"""
    instrs, labels = parse_macro(hooks_text(), HOOKS_MACRO)
    checks = [i for i in instrs if i.op == "strcmp" and i.args and i.args[0] == "$6"]
    assert len(checks) == 1, "期望恰好一处 StrCmp $6 …，实际 %d" % len(checks)
    cmp = checks[0]
    assert cmp.args == ("$6", "0", hooks_label("continue"), hooks_label("failed")), (
        "close 的判定应是 StrCmp $6 \"0\" continue failed（0/空串是不跳哨兵，成功必须显式跳走）：%r"
        % (cmp.args,)
    )
    checks9 = [i for i in instrs if i.op == "strcmp" and i.args and i.args[0] == "$9"]
    assert len(checks9) == 1, "期望恰好一处 StrCmp $9 …，实际 %d" % len(checks9)
    assert checks9[0].args == ("$9", "0", "0", hooks_label("continue")), (
        'check 的判定应是 StrCmp $9 "0" 0 continue：0（在跑）不跳、继续往下确认/关闭：%r'
        % (checks9[0].args,)
    )
    continue_at = labels[hooks_label("continue")]
    assert continue_at == len(instrs) - 1, "「继续卸载」后面只该有还原文件系统重定向这一句"
    assert "${EnableX64FSRedirection}" in instrs[continue_at].source, (
        "「继续卸载」必须还原开头 Disable 的 64 位文件系统重定向（后面还要 Delete / RMDir）"
    )
    assert not [i for i in instrs[continue_at:] if i.op == "abort"], (
        "「继续卸载」之后不能再有 Abort：那是成功路径"
    )


def test_hooks_jump_targets_are_all_defined():
    instrs, labels = parse_macro(hooks_text(), HOOKS_MACRO)
    referenced: set[str] = set()
    for instr in instrs:
        if instr.op == "strcmp":
            referenced.update(instr.args[2:])
        elif instr.op == "ifsilent":
            referenced.update(instr.args)
        elif instr.op == "goto":
            referenced.add(instr.args[0])
        elif instr.op == "messagebox":
            referenced.update(messagebox_returns(instr.args, instr.line).values())
        elif instr.op == "ifthen" and instr.inner is not None:
            referenced.update(messagebox_returns(instr.inner.args, instr.inner.line).values())
    unknown = {name for name in referenced if name not in ("", "0")} - set(labels)
    assert not unknown, "跳转到未定义的标签：%r（已定义：%r）" % (sorted(unknown), sorted(labels))


def test_hooks_only_touch_this_install_dir_and_never_kill_by_name():
    """所有助手调用都带 --install-dir "$INSTDIR"；钩子里没有按进程名的兜底。"""
    code = "\n".join(line for line in (strip_comment(raw) for raw in hooks_text().splitlines()) if line)
    lowered = code.lower()
    for forbidden in ("killprocesscurrentuser", "findprocesscurrentuser", "checkifappisrunning",
                      "taskkill /im", "taskkill /f /im"):
        assert forbidden not in lowered, (
            "钩子代码里出现按名字杀进程的兜底 %r：那会误杀另一个安装目录的实例" % forbidden
        )
    calls = re.findall(r'nsExec::ExecToStack\s+\'([^\']+)\'', code)
    assert len(calls) == 2, "PREUNINSTALL 应有两次助手调用，实际 %r" % (calls,)
    for call in calls:
        assert '--install-dir "$INSTDIR"' in call, "调用没限定本安装目录：%r" % call
        assert "qio-uninstall-helper.exe" in call, call


def test_hooks_closing_the_instance_lets_the_template_guard_skip_silently():
    """PREUNINSTALL 收干净后，守卫拿到 check=3 → skip：同一次卸载只有一个确认框。"""
    hooks = simulate(hooks_text(), check_exit="0", close_exit="0", silent=False, passive="0",
                     messagebox="IDOK", macro=HOOKS_MACRO)
    assert hooks.outcome == "continue"
    assert hooks.helper_calls == ["check-only", "close-installation"]
    guard = simulate(guard_text(), check_exit="3", silent=False, passive="0", messagebox="IDOK")
    assert guard.outcome == "continue", "实例已退出，守卫不该 Abort（arg=%r）" % guard.abort_arg
    assert guard.helper_calls == ["check-only"], (
        "实例已经退出，守卫不该再关一次：%r" % (guard.helper_calls,)
    )
    assert guard.messageboxes == [], "同一次卸载里守卫又弹了一个确认框"
    assert guard.stack == []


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

# Tauri 生成的卸载段开头就是这一段（2026-12-04 生成模板的 Section Uninstall 实测形状）。
TAURI_PREUNINSTALL_INSERT = (
    "  !ifmacrodef NSIS_HOOK_PREUNINSTALL\n"
    "    !insertmacro NSIS_HOOK_PREUNINSTALL\n"
    "  !endif\n"
)


def test_patched_template_runs_the_preuninstall_hooks_before_the_guard():
    """模板顺序钉死：钩子最先执行、守卫紧随其后、然后才开始删文件。

    这正是 #14 第二轮的成因 —— 老钩子里的 --close-installation 抢在守卫之前把实例
    收掉了，守卫里的确认框永远轮不到。所以确认必须写在钩子里（在钩子里先确认再关）。
    """
    patch = pytest.importorskip("patch_nsis_template")
    template = (
        "Unicode true\n"
        + patch.UTILS_INCLUDE
        + "Section Install\n"
        + patch.INSTALL_CHECK
        + "SectionEnd\n"
        + "Section Uninstall\n"
        + TAURI_PREUNINSTALL_INSERT
        + patch.INSTALL_CHECK
        + patch.UNINSTALL_ANCHOR
        + '  RMDir "$INSTDIR"\n'
        + "SectionEnd\n"
    )
    patched, status = patch.patch_text(template)
    assert status == "patched"
    hook_at = patched.index("!insertmacro NSIS_HOOK_PREUNINSTALL")
    guard_at = patched.index(patch.GUARD_CALL)
    anchor_at = patched.index(patch.UNINSTALL_ANCHOR)
    assert hook_at < guard_at < anchor_at, (
        "卸载段顺序不对：钩子必须最先执行（确认+关闭）、守卫紧随其后、最后才删文件"
    )
    uninstall = patched.split("Section Uninstall", 1)[1]
    assert "CheckIfAppIsRunning" not in uninstall, "卸载段仍有按可执行文件名杀进程的检查"
    assert patched.count(patch.GUARD_CALL) == 1, "守卫调用必须仍然恰好一处"
