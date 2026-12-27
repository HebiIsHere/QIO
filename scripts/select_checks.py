#!/usr/bin/env python3
"""QIO 轻量变更到验证建议的选择器（标准库 only）。

默认只读取本机 Git 状态并打印验证建议，绝不运行推荐命令、不联网、不 fetch、
不写入报告，也不修改工作树。规则唯一来源为 check_selection_rules.py。
用法与分类见 docs/SETUP.md 的“定向验证选择器”小节。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path
from typing import Callable, Sequence

from check_selection_rules import CHECKS, MANUAL_CHECKS, RULES, RULES_VERSION

SCHEMA_VERSION = 1
REPO_ROOT = Path(__file__).resolve().parents[1]
NOTICE = "本次仅生成验证建议，未执行测试、构建或 CI，也未写入报告；请结合实际调用关系补充判断。"


class SelectionError(RuntimeError):
    """规则目录或执行环境的错误；CLI 映射为退出码 3，不伪装成空计划。"""

    def __init__(self, message: str, *, code: str = "execution_error"):
        super().__init__(message)
        self.code = code



class GitError(SelectionError):
    """本机 Git 仓库发现、状态/差异读取或基线解析失败。"""

    def __init__(self, message: str, *, code: str = "git_error"):
        super().__init__(message, code=code)


class InputError(ValueError):
    """调用者输入错误（非法路径/参数/无意义的组合）。"""


# ───────────────────────────── 路径与 glob ─────────────────────────────

def normalize_repo_path(raw: str) -> str:
    """把仓库相对路径规范成 POSIX 形式；不接受越界、盘符或目录式尾斜杠。"""
    if not isinstance(raw, str):
        raise InputError("路径必须是文本")
    if not raw or not raw.strip():
        raise InputError("路径不能为空")
    if "\x00" in raw or any(ord(ch) < 32 for ch in raw):
        raise InputError("路径不能包含控制字符")
    text = raw.replace("\\", "/")
    if text.startswith("/") or text.startswith("//"):
        raise InputError("只接受仓库内相对路径，不接受绝对路径或网络路径")
    if re.match(r"^[A-Za-z]:", text):
        raise InputError("只接受仓库内相对路径，不接受盘符或 Windows 绝对路径")
    if text.endswith("/"):
        raise InputError("路径应指向文件，不接受目录式尾斜杠")
    parts: list[str] = []
    for part in text.split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            if not parts:
                raise InputError("路径不能越出仓库根目录")
            parts.pop()
            continue
        if part.lower() == ".git":
            raise InputError("路径不能指向仓库元数据 .git")
        parts.append(part)
    if not parts:
        raise InputError("规范化后没有有效路径段")
    return "/".join(parts)


def _glob_regex(pattern: str) -> re.Pattern[str]:
    """POSIX 仓库相对 glob：* 不跨 /，**/ 匹配零或多层目录。"""
    out: list[str] = ["^"]
    i = 0
    while i < len(pattern):
        ch = pattern[i]
        if ch == "*" and i + 1 < len(pattern) and pattern[i + 1] == "*":
            i += 2
            if i < len(pattern) and pattern[i] == "/":
                out.append("(?:.*/)?")
                i += 1
            else:
                out.append(".*")
            continue
        if ch == "*":
            out.append("[^/]*")
        elif ch == "?":
            out.append("[^/]")
        elif ch == "[":
            end = pattern.find("]", i + 1)
            if end < 0:
                out.append(re.escape(ch))
            else:
                inner = pattern[i + 1:end]
                if inner.startswith("!"):
                    inner = "^" + inner[1:]
                out.append("[" + inner + "]")
                i = end
        else:
            out.append(re.escape(ch))
        i += 1
    out.append("$")
    return re.compile("".join(out))


def _matches(path: str, pattern: str) -> bool:
    return _glob_regex(pattern).match(path) is not None


# 供规则校验或调用方复用的小工具（不访问文件系统）。
def path_matches_glob(path: str, pattern: str) -> bool:
    return _matches(path, pattern)


# ───────────────────────────── 计划构建 ─────────────────────────────

def _validate_catalog() -> None:
    for check_id, spec in CHECKS.items():
        if not isinstance(check_id, str) or not check_id:
            raise SelectionError("规则目录存在空 check id")
        argv = spec.get("argv") if isinstance(spec, dict) else None
        targets = spec.get("targets") if isinstance(spec, dict) else None
        if (not isinstance(argv, list) or not argv or not all(isinstance(x, str) and x for x in argv)
                or not isinstance(spec.get("cwd"), str) or spec.get("cwd") not in (".", "backend", "frontend")
                or not isinstance(targets, list) or not targets
                or not all(isinstance(x, str) and x for x in targets)):
            raise SelectionError(f"建议命令定义非法：{check_id}")
    for rule in RULES:
        required = rule.get("required", ())
        adjacent = rule.get("adjacent", ())
        manual = rule.get("manual", ())
        for check_id in required + adjacent:
            if check_id not in CHECKS:
                raise SelectionError(f"规则 {rule.get('id')} 引用了不存在的验证 {check_id}")
        for manual_id in manual:
            if manual_id not in MANUAL_CHECKS:
                raise SelectionError(f"规则 {rule.get('id')} 引用了不存在的人工检查 {manual_id}")


def _is_inside_file(root: Path, rel: str) -> bool:
    try:
        target = normalize_repo_path(rel)
        candidate = (root / target).resolve()
        return candidate.is_relative_to(root) and candidate.is_file()
    except (OSError, RuntimeError, InputError):
        return False


def _add_reason(reasons: dict[str, list[str]], key: str, line: str) -> None:
    if line not in reasons[key]:
        reasons[key].append(line)


_BACKEND_PYTEST = ("uv", "run", "--frozen", "pytest")
_ROOT_PYTEST = ("python", "-B", "-m", "pytest")
_FRONTEND_VITEST = ("npx", "vitest", "run")
# 仅配置中实际使用的启动器/环境；其他命令保持原有完整 argv 去重，不猜语义。
_TEST_RUNNER_PREFIXES: tuple[tuple[str, ...], ...] = (_BACKEND_PYTEST, _ROOT_PYTEST, _FRONTEND_VITEST)
_TEST_CODE_EXTS = (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs")


def _direct_test_spec(root: Path, path: str) -> dict | None:
    """按已配置目录/命名约定识别真实测试文件的定向入口；不读取或执行测试内容。"""
    if not _is_inside_file(root, path):
        return None
    name = path.rsplit("/", 1)[-1]
    if path.startswith("backend/tests/"):
        if name.endswith(".py") and (name.startswith("test_") or name.endswith("_test.py")):
            return {
                "title": f"直接验证变更测试：{path}",
                "cwd": "backend",
                "argv": list(_BACKEND_PYTEST) + [path[len("backend/"):], "-q"],
                "targets": [path],
            }
        return None
    if path.startswith(("scripts/tests/", "scripts/targeted-verify/")):
        if name.endswith(".py") and (name.startswith("test_") or name.endswith("_test.py")):
            return {
                "title": f"直接验证变更测试：{path}",
                "cwd": ".",
                "argv": list(_ROOT_PYTEST) + [path, "-q"],
                "targets": [path],
            }
        return None
    if path.startswith("frontend/src/") and name.endswith((".test.ts", ".spec.ts")):
        if len(name) > len(".test.ts"):
            return {
                "title": f"直接验证变更测试：{path}",
                "cwd": "frontend",
                "argv": list(_FRONTEND_VITEST) + [path[len("frontend/"):]],
                "targets": [path],
            }
    return None


def _looks_like_test_candidate(path: str) -> bool:
    """测试外观或位于测试目录的代码文件；入口不能确认时交人工核对。"""
    name = path.rsplit("/", 1)[-1]
    if name.endswith(".py") and (name.startswith("test_") or name.endswith("_test.py")):
        return True
    if name.endswith(tuple(f".{marker}{ext}" for marker in ("test", "spec") for ext in _TEST_CODE_EXTS)):
        return True
    if path.startswith("backend/tests/") and name.endswith(".py"):
        return True
    if path.startswith(("scripts/tests/", "scripts/targeted-verify/")) and name.endswith(".py"):
        return True
    if path.startswith("frontend/src/") and name.endswith(_TEST_CODE_EXTS):
        return any(part in ("__tests__", "__mocks__") for part in path.split("/")[2:-1])
    return False


def _runner_args(argv: Sequence[str]) -> dict | None:
    """识别测试运行器及其（前导、目标、选项）形状；选项出现在中间时不猜目标语义。"""
    for prefix in _TEST_RUNNER_PREFIXES:
        if tuple(argv[:len(prefix)]) != prefix:
            continue
        rest = list(argv[len(prefix):])
        targets: list[str] = []
        index = 0
        while index < len(rest) and not rest[index].startswith("-"):
            targets.append(rest[index])
            index += 1
        options = rest[index:]
        return {
            "prefix": prefix,
            "targets": targets,
            "options": tuple(options),
            "canonical": all(token.startswith("-") for token in options),
            "has_target": any(not token.startswith("-") for token in rest),
        }
    return None


def build_plan(changed_files: Sequence[str], *, mode: str, root: Path = REPO_ROOT) -> dict:
    """从变更路径生成稳定 JSON 计划。root 仅用于校验推荐命令目标。"""
    if mode not in ("worktree", "base", "files"):
        raise InputError("未知的 mode")
    root = Path(root).resolve()
    try:
        normalized = sorted({normalize_repo_path(p) for p in changed_files})
    except InputError:
        raise
    # 规则目录本身的错误属于执行错误（退出码 3）；不能用空列表掩盖。
    _validate_catalog()

    matched_rules: list[dict] = []
    tier_for: dict[str, int] = {}
    from collections import defaultdict
    reasons: dict[str, list[str]] = defaultdict(list)
    warnings: list[dict] = []
    tier_names = ("required", "adjacent", "manual")

    for rule in RULES:
        rid = rule["id"]
        title = rule["title"]
        bases = tuple(rule.get("base", ()))
        globs = tuple(rule.get("globs", ()))
        excludes = tuple(rule.get("exclude", ()))
        matched: list[str] = []
        for path in normalized:
            if any(path == base for base in bases) or any(_matches(path, pat) for pat in globs):
                if any(_matches(path, pat) for pat in excludes):
                    continue
                matched.append(path)
        if not matched:
            continue
        matched_rules.append({"id": rid, "title": title, "matched_files": matched})
        for path in matched:
            basis = f"规则 {rid}「{title}」命中 {path}"
            for tier_index, tier_name in enumerate(tier_names):
                for check_id in rule.get(tier_name, ()):
                    if check_id not in tier_for or tier_index < tier_for[check_id]:
                        tier_for[check_id] = tier_index
                    _add_reason(reasons, check_id, f"{basis}：{tier_name}")
                    # 以上理由合并保留：同一检查被多条规则命中时不会只留在最后一条。

    # 变更测试自身优先于相邻规则：通用识别真实测试入口，不逐文件硬编码样本。
    specs: dict[str, dict] = dict(CHECKS)
    candidate_paths: set[str] = set()
    unconfirmed_test_paths: list[str] = []
    for path in normalized:
        direct = _direct_test_spec(root, path)
        if direct is not None:
            did = f"direct-test:{path}"
            specs[did] = direct
            tier_for[did] = 0
            candidate_paths.add(path)
            _add_reason(
                reasons,
                did,
                f"直接测试入口：变更测试文件真实存在，可确认为定向入口：{path}（cwd={direct['cwd']}；只生成建议，不自动执行）",
            )
        elif _looks_like_test_candidate(path):
            candidate_paths.add(path)
            unconfirmed_test_paths.append(path)
    if unconfirmed_test_paths:
        tier_for.setdefault("manual-test-entry", 2)
        for path in unconfirmed_test_paths:
            warnings.append({
                "code": "test_entry_unconfirmed",
                "message": f"无法确认测试执行入口：{path}；请人工核对真实入口与实际影响范围（删除/重命名时另核对旧、新路径）；未生成直接验证命令。",
            })
            _add_reason(
                reasons,
                "manual-test-entry",
                f"无法确认测试执行入口，需人工核对：{path}；不生成直接验证命令，须核对真实执行方式及删除/重命名的旧、新路径影响。",
            )

    def ordered(tier: int, names: dict[str, str]) -> list[dict]:
        result: list[dict] = []
        for cid, hit_tier in tier_for.items():
            if hit_tier != tier:
                continue
            title = specs[cid].get("title") if cid in specs else names.get(cid)
            if not isinstance(title, str) or not title:
                raise SelectionError(f"缺少检查说明：{cid}")
            result.append({"id": cid, "title": title, "reasons": reasons[cid]})
        return result

    required_checks = ordered(0, MANUAL_CHECKS)
    adjacent_checks = ordered(1, MANUAL_CHECKS)
    manual_checks = ordered(2, MANUAL_CHECKS)

    commands: list[dict] = []
    seen_commands: dict[tuple[str, tuple[str, ...]], dict] = {}
    # 同 cwd/前导/选项签名的测试目标归属：先出现的命令保留完整目标与原 argv。
    target_owner: dict[tuple[str, tuple[str, ...], tuple[str, ...]], dict[str, dict]] = {}
    for check in required_checks + adjacent_checks:
        cid = check["id"]
        spec = specs.get(cid)
        if spec is None:
            raise SelectionError(f"检查 {cid} 没有命令定义")
        missing = [t for t in spec["targets"] if not _is_inside_file(root, t)]
        if missing:
            for target in missing:
                warnings.append({
                    "code": "target_missing",
                    "message": f"建议命令目标不存在或不是仓库内普通文件：{target}（检查 {cid}）",
                })
            # 只要一个目标失效，整条命令就不提供给用户，避免虚假可执行结果。
            continue
        argv = list(spec["argv"])
        runner = _runner_args(argv)
        if runner is not None and not runner["has_target"]:
            # 去重/合成/异常规则都不得退化为无可选目标的整套 pytest/Vitest。
            warnings.append({
                "code": "test_command_without_target",
                "message": f"测试运行器命令缺少可选测试目标，已撤回（检查 {cid}）；不能提供可能触发整套测试的命令。",
            })
            continue
        key = (str(spec["cwd"]), tuple(argv))
        if key in seen_commands:
            existing = seen_commands[key]
            if cid not in existing["check_ids"]:
                existing["check_ids"].append(cid)
            continue
        if runner is not None and runner["canonical"] and runner["targets"]:
            base = "" if str(spec["cwd"]) == "." else str(spec["cwd"]) + "/"
            identities: list[str] = []
            comparable = True
            for target in runner["targets"]:
                try:
                    identities.append(normalize_repo_path(f"{base}{target}"))
                except InputError:
                    comparable = False
                    break
            if comparable:
                signature = (str(spec["cwd"]), runner["prefix"], runner["options"])
                owners = target_owner.setdefault(signature, {})
                remaining: list[str] = []
                for target, identity in zip(runner["targets"], identities):
                    owner = owners.get(identity)
                    if owner is None:
                        remaining.append(target)
                    elif cid not in owner["check_ids"]:
                        # 直接/先出现的命令仍实际覆盖此目标；关联被覆盖检查并保留其检查项/理由。
                        owner["check_ids"].append(cid)
                if not remaining:
                    # 全部目标已被更早兼容命令覆盖：不输出空命令，也不删除检查项。
                    continue
                prefix_len = len(runner["prefix"])
                tail = argv[prefix_len + len(runner["targets"]):]
                new_argv = argv[:prefix_len] + remaining + tail
                entry = {"cwd": spec["cwd"], "argv": new_argv, "check_id": cid, "check_ids": [cid]}
                seen_commands[(str(spec["cwd"]), tuple(new_argv))] = entry
                commands.append(entry)
                for identity in identities:
                    owners.setdefault(identity, entry)
                continue
        entry = {"cwd": spec["cwd"], "argv": argv, "check_id": cid, "check_ids": [cid]}
        seen_commands[key] = entry
        commands.append(entry)

    unmatched: list[str] = []
    known_paths = {p for rule in matched_rules for p in rule["matched_files"]}
    known_paths.update(candidate_paths)
    for path in normalized:
        if path not in known_paths:
            unmatched.append(path)
            warnings.append({
                "code": "unmatched_file",
                "message": f"未识别修改：{path}；请人工确定实际影响范围和相关验证。",
            })

    status = "needs_manual_review" if (unmatched or warnings) else "ok"
    return {
        "schema_version": SCHEMA_VERSION,
        "rules_version": RULES_VERSION,
        "mode": mode,
        "status": status,
        "changed_files": normalized,
        "matched_rules": matched_rules,
        "required_checks": required_checks,
        "adjacent_checks": adjacent_checks,
        "manual_checks": manual_checks,
        "unmatched_files": unmatched,
        "warnings": warnings,
        "commands": commands,
        "notice": NOTICE,
    }


# ───────────────────────────── 仅本机 Git 识别 ─────────────────────────────

def _git_env() -> dict[str, str]:
    env = dict(os.environ)
    # 纯读取：不取可选锁、不触发自动 GC、不等待终端、不弹凭据/分页器。
    env["GIT_OPTIONAL_LOCKS"] = "0"
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GIT_PAGER"] = "cat"
    env["LC_ALL"] = "C"
    return env


def _git(cwd: Path, args: Sequence[str], *, code: str = "git_error") -> bytes:
    argv = ["git", "--no-optional-locks", "-c", "core.fsmonitor=false", "-C", str(cwd), *args]
    try:
        completed = subprocess.run(
            argv,
            cwd=str(cwd),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
            env=_git_env(),
            shell=False,
        )
    except OSError:
        raise GitError("无法启动本机 Git，不能确定修改范围", code="git_unavailable") from None
    if completed.returncode != 0:
        label = " ".join(args[:2])
        raise GitError(f"本机 Git 读取失败（{label}，退出码 {completed.returncode}）", code=code)
    return completed.stdout


def _decode_git_path(raw: bytes) -> str:
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        # Windows 上 Git 可输出 UTF-8；非 UTF-8 字节不能静默丢弃，否则会漏验证。
        raise GitError("Git 返回了无法解码的路径，需人工确定修改范围", code="path_decode_error") from None
    try:
        return normalize_repo_path(text)
    except InputError:
        raise GitError("Git 返回了无法安全映射的仓库路径（例如控制字符），需人工确定修改范围", code="path_rejected") from None


def _status_paths(root: Path) -> set[str]:
    out = _git(root, ["status", "--porcelain=v1", "-z", "--untracked-files=all"])
    fields = out.split(b"\0")
    found: set[str] = set()
    index = 0
    while index < len(fields):
        record = fields[index]
        index += 1
        if not record:
            continue
        if len(record) < 4 or record[2:3] != b" ":
            raise GitError("Git 状态输出格式异常，不能可靠识别修改范围", code="unexpected_git_output")
        xy = record[:2].decode("ascii", errors="replace")
        found.add(_decode_git_path(record[3:]))
        if "R" in xy or "C" in xy:
            if index >= len(fields) or not fields[index]:
                raise GitError("Git 重命名状态缺少原路径，不能可靠识别修改范围", code="unexpected_git_output")
            found.add(_decode_git_path(fields[index]))
            index += 1
    return found


def _committed_diff_paths(root: Path, base: str) -> set[str]:
    if not isinstance(base, str) or not base.strip():
        raise InputError("基线不能为空")
    if base.startswith("-") or any(ord(c) < 32 for c in base) or "\x00" in base:
        raise InputError("基线名称非法（不接受选项式名称或控制字符）")
    base_sha = _git(
        root, ["rev-parse", "--verify", "--end-of-options", f"{base}^{{commit}}"], code="base_not_found"
    ).strip()
    head_sha = _git(root, ["rev-parse", "--verify", "--end-of-options", "HEAD^{commit}"], code="head_not_found").strip()
    try:
        merged = _git(root, ["merge-base", base_sha.decode("ascii"), head_sha.decode("ascii")], code="merge_base_failed").strip()
    except UnicodeDecodeError:
        raise GitError("Git 返回的提交标识异常", code="unexpected_git_output") from None
    merged_sha = merged.decode("ascii")
    # 直接提交差异会把 base 上工作目录从未包含的提交也算进来；这里采用 base 与 HEAD 的共同祖先。
    out = _git(
        root,
        ["diff", "--no-ext-diff", "--no-textconv", "--name-status", "-z", "--find-renames", merged_sha, "HEAD", "--"],
        code="diff_failed",
    )
    fields = out.split(b"\0")
    found: set[str] = set()
    index = 0
    while index < len(fields):
        token = fields[index].strip()
        index += 1
        if not token:
            continue
        if not re.fullmatch(rb"[ACDMRTUXB][0-9]*", token):
            raise GitError("Git 提交差异格式异常，不能可靠识别修改范围", code="unexpected_git_output")
        status_letter = token[:1]
        path_count = 2 if status_letter in (b"R", b"C") else 1
        if index + path_count > len(fields):
            raise GitError("Git 提交差异记录缺少路径，不能可靠识别修改范围", code="unexpected_git_output")
        for k in range(path_count):
            if fields[index + k]:
                found.add(_decode_git_path(fields[index + k]))
        index += path_count
    return found


def git_changed_files(cwd: Path | str | None = None, base: str | None = None) -> list[str]:
    """返回仓库相对路径的有序去重列表。

    base=None：仅当前工作树的暂存、未暂存与非忽略未跟踪（含已展开目录），
    不含“之前已提交但当前无差异”的内容。
    base 指定：只在本机解析提交，采用 merge-base(base, HEAD) 到 HEAD 的已提交
    差异，再并入完整工作树状态。绝不 fetch，不隐式猜远程或分支。
    任何失败抛 GitError/InputError，绝不返回虚假空列表。
    """
    where = Path.cwd() if cwd is None else Path(cwd)
    if not where.exists() or not where.is_dir():
        raise GitError("当前目录不存在，不能读取本机 Git 工作树", code="cwd_invalid")
    top = _git(where, ["rev-parse", "--show-toplevel"], code="not_a_repository").rstrip(b"\r\n")
    if not top:
        raise GitError("不能定位 Git 仓库根目录", code="not_a_repository")
    try:
        root = Path(os.fsdecode(top)).resolve()
    except (OSError, UnicodeDecodeError):
        raise GitError("Git 仓库根目录路径无法解析", code="not_a_repository") from None
    found: set[str] = set()
    if base is not None:
        found.update(_committed_diff_paths(root, base))
    found.update(_status_paths(root))
    return sorted(found)


# ───────────────────────────── 输出 ─────────────────────────────

def _command_display(entry: dict) -> str:
    argv = [str(x) for x in entry["argv"]]
    return f"cwd={entry['cwd']} | {shlex.join(argv)}"


def render_text(plan: dict) -> str:
    """把成功计划渲染为短文本；只读 dict，不重新查 Git 或文件系统。"""
    if plan.get("status") == "error":
        return f"错误：{plan.get('error', {}).get('message', '未知错误')}"
    lines: list[str] = []
    changed = plan.get("changed_files", [])
    lines.append("本次修改")
    if changed:
        lines.extend(f"  {p}" for p in changed)
    else:
        lines.append("  未检测到修改。")

    def section(heading: str, key: str, with_reasons: bool = True) -> None:
        lines.append(heading)
        entries = plan.get(key, [])
        if not entries:
            lines.append("  无")
            return
        for entry in entries:
            lines.append(f"  {entry['title']}")
            if with_reasons:
                for reason in entry.get("reasons", []):
                    lines.append(f"    - {reason}")

    section("直接相关验证", "required_checks")
    section("相邻回归", "adjacent_checks")
    section("人工核对", "manual_checks")
    lines.append("推荐命令")
    commands = plan.get("commands", [])
    if commands:
        lines.extend(f"  {_command_display(c)}" for c in commands)
    else:
        lines.append("  无可用推荐命令。")
    lines.append("未确定范围")
    unmatched = plan.get("unmatched_files", [])
    if unmatched:
        lines.extend(f"  {p}" for p in unmatched)
    else:
        lines.append("  无")
    warnings = plan.get("warnings", [])
    if warnings:
        lines.append("警告")
        lines.extend(f"  - {w['message']}" for w in warnings)
    lines.append("说明")
    lines.append(f"  {plan.get('notice', NOTICE)}")
    return "\n".join(lines)


def _configure_output() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            if getattr(stream, "encoding", "").lower().replace("-", "") != "utf8":
                reconfigure = getattr(stream, "reconfigure", None)
                if reconfigure is not None:
                    reconfigure(encoding="utf-8", errors="backslashreplace")
        except (AttributeError, OSError, ValueError):
            continue


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> None:  # type: ignore[override]
        raise InputError(f"参数错误：{message}")


def _build_parser() -> argparse.ArgumentParser:
    parser = _Parser(
        prog="select_checks.py",
        description="按实际变更推荐本地定向验证；只生成计划，不执行任何测试或网络请求。",
        epilog="示例：python -B scripts/select_checks.py --base HEAD~1 --json；显式路径请用仓库相对路径，"
               "以 - 开头的文件名写为 ./--name 或使用 --files=--name。",
    )
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--base", metavar="REF", help="用本机提交 REF 与 HEAD 的 merge-base 到 HEAD 的已提交差异，再并入工作树修改；不 fetch。")
    group.add_argument("--files", nargs="+", metavar="PATH", help="显式仓库相对路径；用于开工前预判或指定范围，路径不必存在；不与 --base 同用。")
    parser.add_argument("--json", action="store_true", help="输出稳定 JSON（含 schema_version、分类检查与警告/错误）。")
    return parser


def _emit_error(code: str, message: str, json_mode: bool) -> None:
    if json_mode:
        payload = {
            "schema_version": SCHEMA_VERSION,
            "rules_version": RULES_VERSION,
            "status": "error",
            "error": {"code": code, "message": message},
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(f"错误：{message}", file=sys.stderr)


def main(argv: Sequence[str] | None = None, *, cwd: Path | str | None = None) -> int:
    """命令行入口；成功计划返回 0，输入错误 2，Git/执行错误 3。"""
    raw = list(sys.argv[1:] if argv is None else argv)
    json_hint = "--json" in raw
    _configure_output()
    try:
        args = _build_parser().parse_args(raw)
    except InputError as exc:
        _emit_error("input_error", str(exc), json_hint)
        return 2
    json_mode = bool(args.json)
    try:
        if args.base is not None:
            mode = "base"
            names = git_changed_files(cwd=cwd, base=args.base)
        elif args.files is not None:
            mode = "files"
            names = sorted({normalize_repo_path(p) for p in args.files})
        else:
            mode = "worktree"
            names = git_changed_files(cwd=cwd)
        plan = build_plan(names, mode=mode, root=REPO_ROOT)
        if json_mode:
            print(json.dumps(plan, ensure_ascii=False, indent=2))
        else:
            print(render_text(plan))
        return 0
    except InputError as exc:
        _emit_error("input_error", str(exc), json_mode)
        return 2
    except SelectionError as exc:
        _emit_error(getattr(exc, "code", "execution_error"), str(exc), json_mode)
        return 3
    except Exception:
        # 自身意外错误绝不能呈现为“无需验证”。不回显原始异常/用户路径。
        _emit_error("internal_error", "选择器内部执行失败，不能生成可靠验证计划", json_mode)
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
