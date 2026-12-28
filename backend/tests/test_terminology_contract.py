# -*- coding: utf-8 -*-
"""A4 术语与提示词一致性保护：轻量对应关系、受控摘录与反例检查。

只验证程序实际提供给模型的文本/字段，不调用真实模型；不冻结提示词全文哈希，
不要求摘录或提示词逐字等于生产常量。合法润色和排版变化可以改变标点、空白与
非关键措辞，仍应通过；关键定义缺失、放错模式、重复注入、工具字段映射改错须被
对应检查发现。反例只在内存快照或受控 fixture 上构造，不改生产源文件。
"""

from __future__ import annotations

import copy
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from agent import prompts
from agent.core.message_assembly import build_initial_messages

ROOT = Path(__file__).resolve().parents[2]
DOC_PATH = ROOT / "docs" / "QIO-Terminology.md"
START = "<!-- qio-model-terms:start -->"
END = "<!-- qio-model-terms:end -->"
FIXED_POLICY_ORDER = (
    "MEMORY_POLICY",
    "MEMORY_CONTEXT_RULES",
    "TOPIC_POLICY",
    "MATERIAL_POLICY",
    "TOOL_RESULT_POLICY",
    "ASK_USER_POLICY",
)


# ---------------------------------------------------------------------------
# 1) 公式化、受控的摘录解析（不是把整份文档注入模型）
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class TermSection:
    title: str
    body: str


@dataclass(frozen=True)
class ModelTermsExcerpt:
    version: str
    scope: str
    sections: dict[str, str]
    raw: str


def parse_model_terms_document(raw: str) -> ModelTermsExcerpt:
    """解析文末手工维护的 qio-model-terms 摘录；结构非法抛 ValueError。"""
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError("术语文档为空")
    if raw.count(START) != 1 or raw.count(END) != 1:
        raise ValueError("qio-model-terms 起止标记必须各自恰好出现一次")
    start = raw.find(START)
    end = raw.find(END)
    if start >= end:
        raise ValueError("qio-model-terms 起止标记顺序错误")
    block = raw[start + len(START):end].strip()
    versions = re.findall(r"<!--\s*model-terms-version:\s*([^>]+?)\s*-->", block)
    if len(versions) != 1 or not versions[0]:
        raise ValueError("术语摘录必须恰有一个版本声明")
    scopes = re.findall(r"<!--\s*model-terms-scope:\s*(.+?)\s*-->", block)
    if len(scopes) != 1 or not scopes[0].strip():
        raise ValueError("术语摘录必须恰有一个覆盖范围声明")
    headings = re.findall(r"^##\s+(.+?)\s*$", block, flags=re.MULTILINE)
    if not headings or len(headings) != len(set(headings)):
        raise ValueError("术语摘录段落标题缺失或重复")
    if "每轮通用" not in headings or "互动模式" not in headings:
        raise ValueError("术语摘录缺少必需的模式段落")
    lines = block.splitlines()
    sections: dict[str, list[str]] = {}
    current: list[str] | None = None
    for line in lines:
        match = re.match(r"^##\s+(.+?)\s*$", line)
        if match:
            current = sections.setdefault(match.group(1).strip(), [])
        elif current is not None:
            current.append(line)
    # 检查 start 之前/end 之后没有把标记当作正文内容重复引用。
    return ModelTermsExcerpt(
        version=versions[0].strip(),
        scope=scopes[0].strip(),
        sections={title: "\n".join(lines).strip() for title, lines in sections.items()},
        raw=block,
    )



def _plain(text: str) -> str:
    """容忍非关键排版/标点润色；不移除字段名所需的 [ ] . _ = 和直引号。"""
    cleaned = re.sub(r"[*`\s，。；：、（）()「」“”,;:]", "", str(text or ""))
    return cleaned


def _missing(text: str, phrases: tuple[str, ...] | list[str]) -> list[str]:
    normalized = _plain(text)
    return [phrase for phrase in phrases if _plain(phrase) not in normalized]


# ---------------------------------------------------------------------------
# 2) 四组术语的结构化对应关系：作用域、关键概念、禁止混入的模式与重复上限
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class TermRule:
    name: str
    required: dict[str, tuple[tuple[str, ...], ...]] = field(default_factory=dict)
    forbidden_in: dict[str, tuple[str, ...]] = field(default_factory=dict)
    max_occurrences: dict[str, tuple[tuple[str, int], ...]] = field(default_factory=dict)


def _rules() -> list[TermRule]:
    return [
        TermRule(
            name="公共模式与消息区",
            required={
                "QIO_CORE": (
                    ("对话模式", "以消息交流为主"),
                    ("互动模式", "通过互动板及其消息区交流"),
                    ("消息区", "查看消息", "滚动阅读"),
                ),
            },
            forbidden_in={
                "QIO_CORE": ("消息区把手", "参与讨论只表示允许读取"),
                "PLAIN_SYSTEM": ("消息区把手", "参与讨论只表示允许读取"),
            },
        ),
        TermRule(
            name="消息区把手仅互动模式",
            required={
                "INTERACTIVE_POLICY": (
                    (
                        "消息区把手", "互动对话面板", "顶边居中", "扁长条控件", "展开",
                        "收起", "拖动", "调整消息区高度", "展开对话", "收起对话",
                        "聚焦输入框", "真实工具能力",
                    ),
                ),
            },
            forbidden_in={
                "QIO_CORE": ("消息区把手",),
                "MEMORY_POLICY": ("消息区把手",),
                "TOPIC_POLICY": ("消息区把手",),
                "MATERIAL_POLICY": ("消息区把手",),
                "ASK_USER_POLICY": ("消息区把手",),
                "PLAIN_SYSTEM": ("消息区把手",),
            },
            max_occurrences={"INTERACTIVE_POLICY": (("消息区把手", 1),)},
        ),
        TermRule(
            name="note 所属对象",
            required={
                "INTERACTIVE_POLICY": (
                    ("文字卡", "kind=\"text\"", "正文就是卡片的content", "不是卡片上的备注或批注"),
                    ("文件卡", "kind=\"file\"", "文件卡自身说明", "不是源文件正文"),
                    ("它自身的content是文件卡自身说明",),
                    (
                        "文件卡用户说明", "file_ref.user_note", "材料条目的user_note",
                        "整次提交的提交备注", "delivery.note", "references[].note",
                        "顶层调用note", "源文件正文", "按所属对象解读",
                    ),
                    ("user_note_scope", "provided", "empty", "unavailable", "不能把unavailable当成用户没写"),
                    ("note_added", "新增文字卡", "不表示给卡片加了备注"),
                    ("不能把所有含note的字段都当成文件注释或文字卡正文",),
                    ("源文件正文只认材料或附件读取返回的text", "read=false时没有正文", "truncated"),
                ),
                "TOOL_DESCRIPTIONS[board_read_cards]": (
                    ("content_scope", "kind=text", "文字卡正文", "kind=file", "文件卡自身说明", "不等于源文件正文"),
                    ("file_ref.user_note", "文件卡用户说明", "user_note_scope", "provided", "empty", "unavailable"),
                    ("不凭字段名叫note就都当作文件注释或文字卡正文",),
                ),
                "TOOL_DESCRIPTIONS[reference_board_cards]": (
                    ("卡片引用说明", "顶层", "不写正文", "不代替卡片内容", "board_read_cards", "note_scope"),
                ),
                "ARGUMENT[reference_board_cards][note]": (
                    ("整次引用调用的卡片引用说明", "顶层note", "references[].note", "不写正文", "不代替卡片内容"),
                ),
                "INTERACTIVE_UNDERSTANDING_SYSTEM": (
                    ("note_added", "新增文字卡", "不是给已有卡片加备注"),
                    ("文件卡用户说明", "file_ref.user_note", "user_note", "user_note_scope", "provided", "empty", "unavailable", "不是用户没写"),
                    ("delivery.note", "提交备注", "requirement.note", "不能把这些note都当成文件卡用户说明"),
                    ("materials[].text", "read_attachment", "truncated", "不把文件名或说明当成正文"),
                ),
            },
            forbidden_in={
                "QIO_CORE": ("文件卡用户说明", "delivery.note", "references[].note"),
            },
        ),
        TermRule(
            name="切换话题各阶段",
            required={
                "TOPIC_POLICY": (
                    ("当前话题由程序的导航状态决定", "正在浏览", "查看讨论记录", "检索历史"),
                    ("提出切换话题申请", "用户批准", "导航已执行", "目标话题上下文准备中", "上下文准备失败", "实际完成切换"),
                    ("申请或批准成功不等于导航已执行或全部切换完成", "等待批准时仍在原话题"),
                    ("目标话题上下文仍在准备中", "本轮正式回答要等它准备完成才能给出"),
                    ("已切换到目标话题", "回答准备失败", "正式回答等待恢复", "不退回原话题", "也不把失败说成尚未切换"),
                    ("若导航本身失败", "不宣称已经切换"),
                    ("互动板随目标话题加载", "随这次切换继续的轮次和重新构建的话题上下文归属目标话题"),
                    ("TOPIC_DECISION_POLICY",),
                ),
            },
            forbidden_in={
                "QIO_CORE": ("若导航本身失败", "目标话题上下文仍在准备中", "TOPIC_DECISION_POLICY"),
                "ASK_USER_POLICY": ("若导航本身失败", "目标话题上下文仍在准备中"),
            },
        ),
        TermRule(
            name="统一提问与待答操作",
            required={
                "ASK_USER_POLICY": (
                    ("提问只用于缺失的信息会改变目标", "先自行取得"),
                    ("1..5", "只问剩下的关键项"),
                    ("收起或稍后回答只是收起弹窗", "问题仍待回答"),
                    ("明确不回答是拒答", "两者都不是正式提交", "不会继续执行"),
                    ("用户正式提交回答后", "程序", "实际续作状态继续原请求"),
                    ("答案已保存不等于已继续成功", "续作失败", "重试"),
                ),
                "ASK_USER_TOOL_DESCRIPTION": (
                    ("由专门的界面提问弹窗整组收集答案",),
                    ("1..5", "kind=text", "kind=choice", "2..8"),
                    ("提问成功后本轮暂停", "等待真实待答状态"),
                    ("收起弹窗或稍后回答并未结束等待", "不回答是拒答", "不是正式提交"),
                    ("只有用户正式提交整组答案才保存答案并触发续作", "答案保存不等于续作成功", "答案保留", "可重试"),
                ),
                "INTERACTIVE_POLICY": (
                    ("信息不足时使用ask_user提出必要问题",),
                    ("界面弹窗收集并整组提交", "不创建板面问题卡"),
                    ("收起弹窗或稍后回答只收起通知而不结束等待",),
                    ("明确不回答是拒答", "两者都不是正式提交回答"),
                    ("正式提交整组答案后", "按真实续作状态落实", "答案已保存不等于已经继续成功", "答案保留", "可重试"),
                    ("旧工具仅为历史兼容保留，不是主要提问流程", "不建立ask_user的待答组、门禁或答案续作"),
                    ("提问成功时只呈现弹窗",),
                ),
                "TOOL_DESCRIPTIONS[board_wait_for_input]": (
                    ("历史兼容", "旧等待工具", "不是当前主要提问流程", "新问题用ask_user"),
                    ("不由此旧工具建立待答组", "不把它当作ask_user已待答"),
                    ("返回question_delivered后不要重复提问",),
                ),
            },
            forbidden_in={
                "ASK_USER_POLICY": ("board_wait_for_input",),
                "ASK_USER_TOOL_DESCRIPTION": ("board_wait_for_input",),
                "QIO_CORE": ("专门的界面提问弹窗", "收起弹窗或稍后回答只收起通知"),
            },
        ),
        TermRule(
            name="材料、快照、历史引用与授权分离",
            required={
                "INTERACTIVE_POLICY": (
                    ("当前板面", "提交快照", "历史引用", "已取得的材料", "不同事实"),
                    ("纳入提交、重新纳入或已取得材料不等于修改授权",),
                    ("读取权限与修改授权分别判断",),
                    ("历史快照或引用留存不代表可绕过当前限制重读原件",),
                    ("不能据当前纳入状态推断旧写入授权必然仍有效或已自动失效",),
                    ("旧授权字段匹配或对象版本一致不等于现在仍获准修改",),
                    ("不把尚未完整实现的撤权保障说成现有系统已经做到",),
                    ("参与讨论只表示允许读取", "不等于允许修改正文或写回文件"),
                    ("提交快照是这次提交冻结的对象与内容", "当前板面是目前已保存的状态"),
                    ("确认范围内可以调整实施步骤", "更新意图并重新确认"),
                ),
                "TOOL_DESCRIPTIONS[board_update_card]": (
                    ("查看许可不等于正文修改或文件写回许可", "修改前读取当前内容和版本", "保护用户的新编辑"),
                ),
                "TOOL_DESCRIPTIONS[board_read_cards]": (
                    ("最新材料和提交快照分别使用", "保留真实可读状态"),
                ),
            },
            forbidden_in={
                "QIO_CORE": ("不能据当前纳入状态推断旧写入授权", "读取权限与修改授权分别判断"),
                "ASK_USER_POLICY": ("不把尚未完整实现的撤权保障",),
                "ASK_USER_TOOL_DESCRIPTION": ("不把尚未完整实现的撤权保障",),
            },
        ),
    ]


# ---------------------------------------------------------------------------
# 3) 检查器：快照 → 最终 system 文本，返回问题列表（受控内存副本可验证）
# ---------------------------------------------------------------------------


def _snapshot() -> dict[str, Any]:
    """构造内存提示词快照（后续反例只改这份副本，不改 prompts 模块）。"""
    return {
        "PROMPTS": dict(prompts.PROMPTS),
        # 旧独立理解链的 system 是 prompts.py 的模块级常量，不在 PROMPTS 字典里。
        "INTERACTIVE_UNDERSTANDING_SYSTEM": prompts.INTERACTIVE_UNDERSTANDING_SYSTEM,
        "TOOL_DESCRIPTIONS": dict(prompts.TOOL_DESCRIPTIONS),
        "TOOL_ARGUMENT_DESCRIPTIONS": copy.deepcopy(prompts.TOOL_ARGUMENT_DESCRIPTIONS),
        "ARGUMENT_DESCRIPTIONS": dict(prompts.ARGUMENT_DESCRIPTIONS),
    }


def _render_from(snapshot: dict[str, Any], *, interactive: bool = False) -> str:
    """与生产 system_rules 同序的候选装配；仅用于内存变体反例。"""
    values = snapshot["PROMPTS"]
    parts: list[str] = [values["QIO_CORE"].strip()]
    if interactive and str(values.get("INTERACTIVE_POLICY") or "").strip():
        parts.append(values["INTERACTIVE_POLICY"].strip())
    parts.extend(str(values.get(key) or "").strip() for key in FIXED_POLICY_ORDER)
    return "\n\n".join(part for part in parts if part)


def _extract(snapshot: dict[str, Any]) -> dict[str, Any]:
    values = snapshot["PROMPTS"]
    data: dict[str, Any] = {
        "QIO_CORE": str(values.get("QIO_CORE") or ""),
        "INTERACTIVE_POLICY": str(values.get("INTERACTIVE_POLICY") or ""),
        # ask_user 工具说明的唯一来源是 PROMPTS["ASK_USER_TOOL_DESCRIPTION"]；
        # 规则键名与常量名同名，需显式映射（不是 TOOL_DESCRIPTIONS["ask_user"] 的名字键）。
        "ASK_USER_TOOL_DESCRIPTION": str(values.get("ASK_USER_TOOL_DESCRIPTION") or ""),
        "INTERACTIVE_UNDERSTANDING_SYSTEM": str(snapshot.get("INTERACTIVE_UNDERSTANDING_SYSTEM") or ""),
    }
    for key in FIXED_POLICY_ORDER:
        data[key] = str(values.get(key) or "")
    for name in ("ask_user", "board_read_cards", "board_wait_for_input", "board_update_card", "reference_board_cards", "read_attachment"):
        data[f"TOOL_DESCRIPTIONS[{name}]"] = str(snapshot["TOOL_DESCRIPTIONS"].get(name) or "")
    data["ARGUMENT[reference_board_cards][note]"] = str(
        snapshot["TOOL_ARGUMENT_DESCRIPTIONS"].get("reference_board_cards", {}).get("note") or ""
    )
    data["ARGUMENT[reference_board_cards][references]"] = str(
        snapshot["TOOL_ARGUMENT_DESCRIPTIONS"].get("reference_board_cards", {}).get("references") or ""
    )
    return data


def check_terms(
    snapshot: dict[str, Any],
    *,
    plain_text: str,
    interactive_text: str,
    excerpt_raw: str | None = None,
) -> list[str]:
    """检查快照定义、模式归属、重复注入与两份最终 system 文本；不抛断言。"""
    data = _extract(snapshot)
    # 规则里的 PLAIN_SYSTEM / INTERACTIVE_SYSTEM 禁止项必须实际读取装配文本。
    data["PLAIN_SYSTEM"] = str(plain_text or "")
    data["INTERACTIVE_SYSTEM"] = str(interactive_text or "")
    problems: list[str] = []
    for rule in _rules():
        for key, groups in rule.required.items():
            text = str(data.get(key) or "")
            if not text.strip():
                problems.append(f"{rule.name}: 缺少文本 {key}")
                continue
            for group in groups:
                missing = _missing(text, group)
                if missing:
                    problems.append(f"{rule.name}: {key} 缺少关键概念 {missing}")
        for key, phrases in rule.forbidden_in.items():
            text = str(data.get(key) or "")
            for phrase in phrases:
                if _plain(phrase) in _plain(text):
                    problems.append(f"{rule.name}: {key} 出现错误模式或位置的内容 {phrase!r}")
        for key, limits in rule.max_occurrences.items():
            normalized = _plain(str(data.get(key) or ""))
            for phrase, maximum in limits:
                count = normalized.count(_plain(phrase))
                if count > maximum:
                    problems.append(f"{rule.name}: {key} 重复出现 {phrase!r} ×{count}")
    if "note" in snapshot["ARGUMENT_DESCRIPTIONS"]:
        problems.append("note 不得作为全局同名参数，必须有工具专属对象说明")
    # note 类术语按局部定义/括号释义检查对象-字段-含义归属，补足关键词共存检查的盲区。
    problems.extend(_note_owner_problems(data))
    if excerpt_raw is not None:
        problems.extend(_note_excerpt_problems(excerpt_raw))
    # 把手定义只能属于互动模式 policy（其他 PROMPTS 常量不得出现）。
    owners = [key for key, value in snapshot["PROMPTS"].items() if "消息区把手" in str(value)]
    if owners != ["INTERACTIVE_POLICY"]:
        problems.append(f"消息区把手应只在 INTERACTIVE_POLICY 定义，实际出现在 {owners!r}")
    if any("消息区把手" in str(v) for k, v in snapshot["TOOL_DESCRIPTIONS"].items()):
        problems.append("普通可用的工具说明不应定义互动对话面板的消息区把手")
    # 最终装配文本：重复注入用完整段首句计数；普通模式不得混入互动规则。
    if str(plain_text or "").strip():
        plain_norm = _plain(plain_text)
        if "消息区把手" in plain_text:
            problems.append("PLAIN_SYSTEM: 普通模式最终装配不得包含消息区把手")
        policy_head = _plain(str(data["INTERACTIVE_POLICY"]).splitlines()[0]) if data["INTERACTIVE_POLICY"].strip() else ""
        if policy_head and policy_head in plain_norm:
            problems.append("PLAIN_SYSTEM: 普通模式最终装配不得注入互动政策")
        core_head = _plain(str(data["QIO_CORE"]).splitlines()[0]) if data["QIO_CORE"].strip() else ""
        if core_head and plain_norm.count(core_head) > 1:
            problems.append(f"PLAIN_SYSTEM: 核心规则重复注入 ×{plain_norm.count(core_head)}")
    if str(interactive_text or "").strip():
        interactive_norm = _plain(interactive_text)
        policy_head = _plain(str(data["INTERACTIVE_POLICY"]).splitlines()[0]) if data["INTERACTIVE_POLICY"].strip() else ""
        core_head = _plain(str(data["QIO_CORE"]).splitlines()[0]) if data["QIO_CORE"].strip() else ""
        if policy_head and interactive_norm.count(policy_head) != 1:
            problems.append(f"INTERACTIVE_SYSTEM: 互动政策应恰好注入一次，实际 ×{interactive_norm.count(policy_head)}")
        if core_head and interactive_norm.count(core_head) != 1:
            problems.append(f"INTERACTIVE_SYSTEM: 核心规则应恰好注入一次，实际 ×{interactive_norm.count(core_head)}")
        handle_count = interactive_norm.count("消息区把手")
        if handle_count != 1:
            problems.append(f"INTERACTIVE_SYSTEM: 消息区把手应恰好定义一次，实际 ×{handle_count}")
    return problems


def _actual_texts(snapshot: dict[str, Any]) -> tuple[str, str]:
    plain = build_initial_messages(user_text="普通一轮验术语")
    interactive = build_initial_messages(
        user_text="互动一轮验术语",
        mode_rules=str(snapshot["PROMPTS"].get("INTERACTIVE_POLICY") or ""),
    )
    return str(plain[0].content or ""), str(interactive[0].content or "")


def _variant_problems(snapshot: dict[str, Any], *, interactive: bool = True, excerpt_raw: str | None = None) -> list[str]:
    plain_text = _render_from(snapshot, interactive=False)
    interactive_text = _render_from(snapshot, interactive=interactive)
    return check_terms(snapshot, plain_text=plain_text, interactive_text=interactive_text, excerpt_raw=excerpt_raw)


def _owner_text(text: str) -> str:
    """局部归属检查的排版归一：仅统一标点/空白/Markdown，不冻结整段或整篇原文。"""
    normalized = str(text or "").translate(str.maketrans({"（": "(", "）": ")", "：": ":", "，": ",", "；": ",", ";": ",", "、": ",", "。": "|", "“": chr(34), "”": chr(34), "「": chr(34), "」": chr(34), "『": chr(34), "』": chr(34)}))
    return re.sub(r"[\s`*'\"]+", "", normalized)


# 本轮只检查已明确的 note 类「对象 - 字段 - 含义」局部对应；不是整段或整篇冻结。
# 第四列是该来源中表达该归属的局部定义/句式（只要求语义绑定，不要求连续全文）。
NOTE_OWNER_RULES: dict[str, tuple[tuple[str, str, str], ...]] = {
    "INTERACTIVE_POLICY": (
        ("文字卡正文", "kind=text", r"文字卡\(kind=text\)[^|]{0,36}?(?:正文(?:就)?是卡片的content|content[^|]{0,12}?(?:是|就是|指|即)文字卡正文)"),
        ("文件卡自身说明", "kind=file", r"文件卡\(kind=file\)[^|]{0,30}?(?:自身的content是文件卡自身说明|content[^|]{0,12}?(?:是|就是|指|即)文件卡自身说明)"),
        ("文件卡用户说明", "file_ref.user_note", r"文件卡用户说明[^|]{0,16}?(?:对应|是|指|即)[^|]{0,8}?file_ref\.user_note(?![A-Za-z0-9_])"),
        ("文件卡用户说明", "材料条目 user_note", r"材料条目的user_note(?![A-Za-z0-9_])[^|]{0,60}?文件卡用户说明|文件卡用户说明[^|]{0,60}?材料条目的user_note(?![A-Za-z0-9_])"),
        ("提交备注", "delivery.note", r"(?:提交备注[:=(]?delivery\.note(?![A-Za-z0-9_])|delivery\.note(?![A-Za-z0-9_])[^|]{0,8}?(?:是|指|即|对应|表示)[^|]{0,8}?提交备注)"),
        ("卡片引用说明", "references[].note", r"(?:卡片引用说明[:=(]?references\[\]\.note(?![A-Za-z0-9_])|references\[\]\.note(?![A-Za-z0-9_])[^|]{0,8}?(?:是|指|即|对应|表示)[^|]{0,8}?卡片引用说明)"),
        ("新增文字卡", "note_added", r"note_added[^|]{0,10}?(?:仅指|仅表示|指|是|就是|表示|对应|即)[^|]{0,8}?新增文字卡"),
        ("源文件正文", "材料或附件读取返回的正文", r"源文件正文[^|]{0,12}?(?:只认|只以|来自|取自|是|对应)[^|]{0,24}?(?:材料或附件|材料条目或附件)[^|]{0,16}?读取[^|]{0,8}?(?:返回的?text|真实读取结果)及?[^|]{0,20}?(?:read|截断|truncated|读取范围)"),
    ),
    "INTERACTIVE_UNDERSTANDING_SYSTEM": (
        ("文字卡正文", "cards[].content", r"文字卡\(kind=text\)的content(?:是|就是|指|表示|对应|即)文字卡正文"),
        ("文件卡自身说明", "cards[].content", r"文件卡\(kind=file\)的content(?:是|就是|指|表示|对应|即)文件卡自身的说明"),
        ("文件卡用户说明", "file_ref.user_note", r"(?:文件卡用户说明[^|]{0,60}?file_ref\.user_note(?![A-Za-z0-9_])|file_ref\.user_note(?![A-Za-z0-9_])[^|]{0,16}?(?:是|为|指|对应|即)文件卡用户说明)"),
        ("文件卡用户说明", "材料条目 user_note", r"文件卡用户说明[:：]?[^|]{0,12}?材料条目的user_note(?![A-Za-z0-9_])|材料条目的user_note(?![A-Za-z0-9_])[^|]{0,16}?(?:或|和)[^|]{0,20}?file_ref\.user_note(?![A-Za-z0-9_])"),
        ("提交备注", "delivery.note", r"delivery\.note(?![A-Za-z0-9_])(?:是|指|即|对应|表示)?整次提交的提交备注"),
        ("上下文中的提交备注", "requirement.note", r"提交备注[^|]{0,24}?requirement\.note(?![A-Za-z0-9_])(?![A-Za-z0-9_])"),
        ("源文件正文", "materials[].text / read_attachment", r"源文件正文[^|]{0,12}?只?以[^|]{0,6}?materials\[\]\.text(?![A-Za-z0-9_])[^|]{0,24}?read_attachment[^|]{0,24}?(?:真实|实际)读取结果为准"),
        ("新增文字卡", "note_added", r"note_added[^|]{0,10}?(?:仅指|仅表示|指|是|就是|表示|对应|即)[^|]{0,8}?新增文字卡"),
    ),
    "TOOL_DESCRIPTIONS[board_read_cards]": (
        ("文字卡正文", "kind=text content", r"kind=text的?文字卡正文"),
        ("文件卡自身说明", "kind=file content", r"kind=file的?文件卡自身说明"),
        ("文件卡用户说明", "file_ref.user_note", r"file_ref\.user_note(?![A-Za-z0-9_])(?:是|指|对应|即)文件卡用户说明"),
        ("源文件正文", "read_attachment 实际读取结果", r"源文件正文[^|]{0,10}?read_attachment[^|]{0,24}?(?:实际|真实)读取结果"),
        ("卡片自身说明不等于源文件正文", "content/file", r"file_ref\.user_note(?![A-Za-z0-9_])[^|]{0,100}?不等于卡片自身说明[^|]{0,20}?不等于源文件正文"),
    ),
    "TOOL_DESCRIPTIONS[reference_board_cards]": (
        ("卡片引用说明", "references[].note", r"references[^|]{0,150}?note[^|]{0,5}?(?:是|指|即|对应)[^|]{0,4}?该卡自己的卡片引用说明"),
        ("顶层引用调用说明", "顶层调用 note", r"顶层note[^|]{0,8}?是整次引用调用的说明"),
        ("卡片引用说明", "note_scope", r"note_scope=(?![A-Za-z0-9_])(?:卡片引用说明)"),
    ),
    "TOOL_DESCRIPTIONS[read_attachment]": (
        ("源文件正文", "附件读取返回结果", r"(?:附件的源文件正文|返回的是源文件正文|源文件正文或本次读取范围)"),
    ),
    "ARGUMENT[reference_board_cards][note]": (
        ("顶层引用调用卡片引用说明", "顶层 note", r"卡片引用说明\(顶层note\)"),
        ("每卡卡片引用说明", "references[].note", r"每张卡自己的说明[^|]{0,8}?references\[\]\.note(?![A-Za-z0-9_])"),
    ),
    "ARGUMENT[reference_board_cards][references]": (
        ("每卡卡片引用说明", "references[].note", r"references\[\]\.note(?![A-Za-z0-9_])[^|]{0,6}?是该卡自己的卡片引用说明"),
    ),
    "EXCERPT[互动模式]": (
        ("文字卡正文", "kind=text / content", r"kind=text[^|]{0,24}?卡片正文[^|]{0,20}?content"),
        ("新增文字卡", "note_added", r"note_added[^|]{0,6}?(?:仅指|指|是|就是|表示|对应|即)新增文字卡"),
        ("文件卡自身说明", "kind=file / content", r"kind=file\|?[^|]{0,40}?文件卡自身的content是文件卡自身说明"),
        ("文件卡用户说明", "file_ref.user_note / 材料条目 user_note", r"文件卡用户说明[^|]{0,28}?file_ref\.user_note(?![A-Za-z0-9_])[^|]{0,16}?材料条目的user_note(?![A-Za-z0-9_])|材料条目的user_note(?![A-Za-z0-9_])[^|]{0,20}?file_ref\.user_note(?![A-Za-z0-9_])"),
        ("提交备注", "delivery.note", r"(?:delivery\.note(?![A-Za-z0-9_])\(提交备注\)|提交备注\(delivery\.note(?![A-Za-z0-9_])\))"),
        ("卡片引用说明", "references[].note", r"卡片引用说明[^|]{0,16}?references\[\]\.note(?![A-Za-z0-9_])"),
        ("卡片引用说明", "顶层调用 note", r"references\[\]\.note(?![A-Za-z0-9_])[^|]{0,20}?与?顶层调用note|顶层调用note[^|]{0,16}?卡片引用说明"),
        ("源文件正文", "材料或附件读取返回的 text", r"源文件正文[^|]{0,10}?[^|]{0,20}?(?:实际返回的text|返回的text)与[^|]{0,16}?(?:读取|截断)[^|]{0,8}?为准"),
    ),
}


def _note_owner_problems(data: dict[str, Any], *, only_present: bool = False) -> list[str]:
    """检查每个来源中明确的 note 归属，指出缺失/错配的字段或对象（不抛断言）。"""
    problems: list[str] = []
    for source, rules in NOTE_OWNER_RULES.items():
        if source.startswith("EXCERPT[") and source not in data:
            continue
        normalized = _owner_text(str(data.get(source) or ""))
        if not normalized:
            if not only_present:
                problems.append(f"note 对象归属: 缺少来源 {source}")
            continue
        for owner, field, pattern in rules:
            if not re.search(pattern, normalized):
                problems.append(f"note 对象归属: {source} 中 {field} 未对应「{owner}」")
        if source == "INTERACTIVE_UNDERSTANDING_SYSTEM":
            for req in re.finditer(r"requirement\.note(?![A-Za-z0-9_])(?:\(([^)]{0,12})\)|[:：]([^|]{0,12}))?", normalized):
                annotated = req.group(1) or req.group(2) or ""
                if "卡片引用说明" in annotated:
                    problems.append(f"note 对象归属: {source} 中 requirement.note 被错误对应为「卡片引用说明」")
        if source == "TOOL_DESCRIPTIONS[read_attachment]":
            for wrong in ("文件卡用户说明", "提交备注", "卡片引用说明", "文件注释"):
                if re.search(r"附件的" + re.escape(wrong), normalized):
                    problems.append(f"note 对象归属: {source} 中 源文件正文被错误对应为「{wrong}」")
    return problems


def _note_excerpt_problems(raw: str) -> list[str]:
    """检查模型术语摘录副本的 note 归属；结构与对象对应问题都给出可定位信息。"""
    try:
        parsed = parse_model_terms_document(str(raw or ""))
    except ValueError as exc:
        return [f"note 对象归属: 模型术语摘录结构无效（{exc}）"]
    problems = _note_owner_problems({"EXCERPT[互动模式]": parsed.sections.get("互动模式", "")}, only_present=True)
    return problems


# ---------------------------------------------------------------------------
# 4) 正例：生产实际装配与受控摘录结构一致
# ---------------------------------------------------------------------------


def test_actual_prompt_snapshot_passes_structured_rules():
    snapshot = _snapshot()
    plain_text, interactive_text = _actual_texts(snapshot)
    # 生产 system_rules 与 build_initial_messages 的真实输出是本检查的输入。
    assert plain_text == prompts.system_rules("")
    assert interactive_text == prompts.system_rules(prompts.PROMPTS["INTERACTIVE_POLICY"])
    assert _render_from(snapshot, interactive=False) == plain_text
    assert _render_from(snapshot, interactive=True) == interactive_text
    assert check_terms(snapshot, plain_text=plain_text, interactive_text=interactive_text) == []


def test_document_excerpt_is_scoped_hand_maintained_not_runtime_source():
    raw = DOC_PATH.read_text(encoding="utf-8")
    parsed = parse_model_terms_document(raw)
    assert parsed.version == "1.1"
    assert set(parsed.sections) == {"每轮通用", "互动模式"}
    common = parsed.sections["每轮通用"]
    interactive = parsed.sections["互动模式"]
    assert "消息区把手" not in common
    assert "消息区把手" in interactive
    for term in ("消息区", "当前话题", "切换话题", "话题上下文", "消息附件"):
        assert term in common, f"每轮通用摘录缺少 {term}"
    for phrase in ("提出切换申请", "用户批准", "导航已执行", "上下文准备中", "上下文准备失败", "实际完成切换"):
        assert _missing(common, (phrase,)) == [], f"每轮通用摘录缺少切换阶段：{phrase}"
    for term in ("文件卡自身说明", "文件卡用户说明", "提交备注", "卡片引用说明", "源文件正文", "板面提交", "提交快照", "当前板面", "意图卡", "成果卡", "卡片引用", "ask_user", "board_wait_for_input", "纳入提交", "修改授权"):
        assert term in interactive, f"互动模式摘录缺少 {term}"
    # 未定方向/未完整实现的保障不得写入摘录当成现有功能承诺。
    for forbidden in ("主动推测", "私人卡片", "仅供参考"):
        assert forbidden not in parsed.raw
    assert "产品目标" in interactive and "不宣称系统已完整实现这些保障" in interactive
    assert "不是运行时读取源" in parsed.scope
    # 摘录本身不是生产程序依赖的输入；生产常量/工具不需要读仓库 Markdown。
    prompts_source = (ROOT / "backend" / "src" / "agent" / "prompts.py").read_text(encoding="utf-8")
    assert "QIO-Terminology.md" not in prompts_source
    assert "qio-model-terms" not in prompts_source


@pytest.mark.parametrize(
    "variant",
    ["missing_start", "missing_end", "reversed", "duplicate_start", "duplicate_end", "missing_version", "duplicate_scope", "missing_section", "duplicate_heading"],
)
def test_excerpt_parser_rejects_broken_boundaries_and_metadata(variant: str):
    raw = DOC_PATH.read_text(encoding="utf-8")
    if variant == "missing_start":
        broken = raw.replace(START, "")
    elif variant == "missing_end":
        broken = raw.replace(END, "")
    elif variant == "reversed":
        start = raw.find(START)
        end = raw.find(END)
        broken = raw[:start] + END + raw[start + len(START):end] + START + raw[end + len(END):]
    elif variant == "duplicate_start":
        broken = raw.replace(START, START + "\n" + START, 1)
    elif variant == "duplicate_end":
        broken = raw.replace(END, END + "\n" + END, 1)
    elif variant == "missing_version":
        broken = raw.replace("<!-- model-terms-version: 1.1 -->", "")
    elif variant == "duplicate_scope":
        marker = re.search(r"<!--\s*model-terms-scope:.*?-->", raw, flags=re.DOTALL)
        assert marker is not None
        broken = raw[:marker.end()] + "\n" + marker.group(0) + raw[marker.end():]
    elif variant == "missing_section":
        broken = raw.replace("## 每轮通用", "## 临时段落")
    elif variant == "duplicate_heading":
        broken = raw.replace("## 互动模式", "## 每轮通用\n## 互动模式", 1)
    else:  # pragma: no cover
        raise AssertionError(variant)
    with pytest.raises(ValueError):
        parse_model_terms_document(broken)


# ---------------------------------------------------------------------------
# 5) 反例：关键定义缺失 / 放错模式 / 重复注入 / 对象映射错误必须被检出
# ---------------------------------------------------------------------------


def _replace_policy(snapshot: dict[str, Any], old: str, new: str) -> None:
    values = snapshot["PROMPTS"]
    assert old in values["INTERACTIVE_POLICY"], f"反例注入前未找到待替换片段：{old!r}"
    values["INTERACTIVE_POLICY"] = values["INTERACTIVE_POLICY"].replace(old, new)


def _handle_line(snapshot: dict[str, Any]) -> str:
    return next(
        line for line in str(snapshot["PROMPTS"]["INTERACTIVE_POLICY"]).splitlines() if "消息区把手" in line
    )


def test_missing_handle_definition_is_detected():
    snapshot = _snapshot()
    _replace_policy(snapshot, _handle_line(snapshot), "")
    plain_text, interactive_text = _render_from(snapshot, interactive=False), _render_from(snapshot, interactive=True)
    problems = check_terms(snapshot, plain_text=plain_text, interactive_text=interactive_text)
    assert any("消息区把手" in p for p in problems), problems
    # 恢复内存副本后重新通过。
    restored = _snapshot()
    assert _variant_problems(restored) == []


def test_handle_put_in_plain_core_is_detected_as_wrong_mode():
    snapshot = _snapshot()
    sentence = _handle_line(snapshot)
    _replace_policy(snapshot, sentence, "")
    snapshot["PROMPTS"]["QIO_CORE"] = snapshot["PROMPTS"]["QIO_CORE"] + "\n" + sentence
    plain_text, interactive_text = _render_from(snapshot, interactive=False), _render_from(snapshot, interactive=True)
    problems = check_terms(snapshot, plain_text=plain_text, interactive_text=interactive_text)
    assert any("QIO_CORE" in p and "消息区把手" in p for p in problems), problems
    assert any("PLAIN_SYSTEM" in p and "消息区把手" in p for p in problems), problems
    assert any("INTERACTIVE_SYSTEM" in p or "应只在 INTERACTIVE_POLICY" in p for p in problems), problems


def test_duplicate_interactive_injection_is_detected():
    snapshot = _snapshot()
    duplicated = build_initial_messages(
        user_text="互动一轮重复政策",
        mode_rules=prompts.PROMPTS["INTERACTIVE_POLICY"] + "\n\n" + prompts.PROMPTS["INTERACTIVE_POLICY"],
    )[0].content or ""
    problems = check_terms(snapshot, plain_text=prompts.system_rules(""), interactive_text=duplicated)
    assert any("重复" in p or "恰好注入一次" in p for p in problems), problems


def test_handle_duplicated_in_interactive_policy_is_detected():
    snapshot = _snapshot()
    handle_line = _handle_line(snapshot)
    _replace_policy(snapshot, handle_line, handle_line + "\n" + handle_line)
    problems = _variant_problems(snapshot)
    assert any("重复" in p and "消息区把手" in p for p in problems), problems


def test_missing_note_object_definition_is_detected():
    snapshot = _snapshot()
    _replace_policy(snapshot, "delivery.note", "delivery.remark_removed")
    problems = _variant_problems(snapshot)
    assert any("提交备注" in p or "delivery.note" in p for p in problems), problems


def test_wrong_note_object_replacement_is_detected():
    snapshot = _snapshot()
    # 错误把「文件卡自身说明」统一替换成「文件卡用户说明」：对象定义被混淆。
    _replace_policy(snapshot, "它自身的 content 是「文件卡自身说明」", "它自身的 content 是「文件卡用户说明」")
    problems = _variant_problems(snapshot)
    assert any("文件卡自身说明" in p for p in problems), problems


def test_reference_note_argument_mapped_to_wrong_object_is_detected():
    snapshot = _snapshot()
    snapshot["TOOL_ARGUMENT_DESCRIPTIONS"]["reference_board_cards"]["note"] = (
        "文件卡用户说明：说明这张文件卡的用途，不写正文。"
    )
    problems = _variant_problems(snapshot)
    assert any("reference_board_cards][note]" in p or "卡片引用说明" in p for p in problems), problems
    # 全局同义 note 也禁止。
    snapshot = _snapshot()
    snapshot["ARGUMENT_DESCRIPTIONS"]["note"] = "文件的备注"
    problems = _variant_problems(snapshot)
    assert any("note 不得作为全局同名参数" in p for p in problems), problems


def test_missing_question_pending_distinction_is_detected():
    snapshot = _snapshot()
    _replace_policy(snapshot, "收起弹窗或稍后回答只收起通知而不结束等待", "收起后自动算作已回答")
    problems = _variant_problems(snapshot)
    assert any("收起" in p or "明确不回答是拒答" in p for p in problems), problems


def test_missing_authorization_and_product_gap_boundary_is_detected():
    snapshot = _snapshot()
    _replace_policy(snapshot, "不把尚未完整实现的撤权保障说成现有系统已经做到", "系统已经完整实现撤权保障")
    problems = _variant_problems(snapshot)
    assert any("撤权保障" in p for p in problems), problems


def test_missing_topic_stage_is_detected():
    snapshot = _snapshot()
    # 该阶段口径位于每轮通用的 TOPIC_POLICY，不在 INTERACTIVE_POLICY。
    assert "目标话题上下文仍在准备中" in snapshot["PROMPTS"]["TOPIC_POLICY"]
    snapshot["PROMPTS"]["TOPIC_POLICY"] = snapshot["PROMPTS"]["TOPIC_POLICY"].replace(
        "目标话题上下文仍在准备中", "目标话题上下文已经准备好"
    )
    problems = _variant_problems(snapshot)
    assert any("准备中" in p or "准备完成" in p for p in problems), problems


# ---------------------------------------------------------------------------
# 4.5) R4：对象—字段—含义归属反例（只在内存副本上构造，不改生产文案/文档）
# ---------------------------------------------------------------------------

def test_note_excerpt_owner_accepts_current_and_polished_excerpt():
    raw = DOC_PATH.read_text(encoding="utf-8")
    parsed = parse_model_terms_document(raw)
    snapshot = _snapshot()
    assert _note_excerpt_problems(raw) == []
    # 原文、Markdown 强调、换行/空白与全半角标点变化均不改变对象归属。
    body = parsed.sections["互动模式"]
    polished_body = body.replace("kind=\"text\"", "**kind=\"text\"**").replace("delivery.note", "`delivery.note`")
    polished_body = polished_body.replace("。", "。\n").replace("、", ", ")
    polished = raw.replace(body, polished_body, 1)
    parsed_polished = parse_model_terms_document(polished)
    assert parsed_polished.sections["互动模式"].strip() == polished_body.strip()
    assert _note_excerpt_problems(polished) == []
    assert check_terms(snapshot, plain_text=_render_from(snapshot, interactive=False), interactive_text=_render_from(snapshot, interactive=True), excerpt_raw=polished) == []
    # 合法的非关键文字润色：不改字段/对象绑定含义。
    light_body = body.replace("称为", "叫做")
    assert light_body != body
    light = raw.replace(body, light_body, 1)
    assert _note_excerpt_problems(light) == []


def _mutate_note_excerpt(raw: str, variant: str) -> str:
    def swap_exact(text: str, a: str, b: str) -> str:
        assert a in text and b in text, "excerpt counterexample precondition missing"
        return text.replace(a, "TMP_QIO_A").replace(b, a).replace("TMP_QIO_A", b)
    if variant == "swap_submit_and_reference":
        assert "整次提交的 `delivery.note`（**提交备注**）" in raw and "每卡 `references[].note`" in raw
        swapped = raw.replace("整次提交的 `delivery.note`（**提交备注**）", "整次提交的 TMP_QIO_A（**提交备注**）")
        swapped = swapped.replace("每卡 `references[].note`", "每卡 `delivery.note`")
        return swapped.replace("整次提交的 TMP_QIO_A（**提交备注**）", "整次提交的 `references[].note`（**提交备注**）")
    if variant == "submit_as_card_reference":
        return raw.replace("整次提交的 `delivery.note`（**提交备注**）", "整次提交的 `delivery.note`（**卡片引用说明**）")
    if variant == "file_user_as_submit":
        return raw.replace("称为**文件卡用户说明**：若实际返回的 `file_ref.user_note`", "称为**提交备注**：若实际返回的 `file_ref.user_note`")
    if variant == "missing_file_ref_field":
        return raw.replace("`file_ref.user_note`", "`file_ref.user_note_missing`")
    if variant == "missing_delivery_field":
        return raw.replace("`delivery.note`", "`delivery.note_missing`")
    if variant == "swap_text_content_and_file_user":
        a = "它的卡片正文是实际返回的文字卡 `content`"
        b = "称为**文件卡用户说明**"
        assert a in raw and b in raw
        return raw.replace(a, "它的卡片正文是实际返回的 TMP_OWNER").replace(b, "称为**文字卡正文**").replace("TMP_OWNER", "文件卡用户说明")
    if variant == "note_added_as_file_comment":
        return raw.replace("提交变更中的 `note_added` 仅指新增文字卡", "提交变更中的 `note_added` 仅指文件注释")
    raise AssertionError(variant)


@pytest.mark.parametrize(
    "variant",
    [
        "swap_submit_and_reference",
        "submit_as_card_reference",
        "file_user_as_submit",
        "missing_file_ref_field",
        "missing_delivery_field",
        "swap_text_content_and_file_user",
        "note_added_as_file_comment",
    ],
)
def test_note_excerpt_owner_counterexamples_are_detected(variant: str):
    raw = DOC_PATH.read_text(encoding="utf-8")
    mutated = _mutate_note_excerpt(raw, variant)
    assert mutated != raw, "反例注入没有改变内存副本"
    problems = _note_excerpt_problems(mutated)
    assert any("note 对象归属" in p and "EXCERPT[互动模式]" in p for p in problems), problems
    # 反例注入到 check_terms 的实际检查入口时同样失败，并给出字段/对象定位。
    snapshot = _snapshot()
    problems = _variant_problems(snapshot, excerpt_raw=mutated)
    assert any("note 对象归属" in p and "EXCERPT[互动模式]" in p for p in problems), problems
    # 不修改原文件或正确基线：恢复原始摘录后重新通过。
    assert check_terms(snapshot, plain_text=_render_from(snapshot, interactive=False), interactive_text=_render_from(snapshot, interactive=True), excerpt_raw=raw) == []
    assert _note_excerpt_problems(raw) == []


def test_note_prompts_owner_counterexamples_are_detected():
    cases = [
        ("INTERACTIVE_POLICY", "整次提交的提交备注（delivery.note）", "整次提交的提交备注（references[].note）"),
        ("INTERACTIVE_POLICY", "卡片引用说明（references[].note", "卡片引用说明（delivery.note"),
        ("INTERACTIVE_POLICY", "delivery.note", "delivery.note_missing"),
        ("INTERACTIVE_POLICY", "file_ref.user_note", "file_ref.user_note_missing"),
        ("INTERACTIVE_POLICY", "叫「文件卡用户说明」，对应", "叫「提交备注」，对应"),
        ("INTERACTIVE_POLICY", "正文就是卡片的 content", "正文就是卡片的文件卡用户说明"),
        ("INTERACTIVE_POLICY", "note_added 指新增文字卡", "note_added 指文件注释"),
        ("INTERACTIVE_POLICY", "叫「文件卡用户说明」，对应", "叫「文字卡正文」，对应"),
        ("INTERACTIVE_UNDERSTANDING_SYSTEM", "原提交的 `delivery.note` 是整次提交的**提交备注**", "原提交的 `delivery.note` 是**卡片引用说明**"),
        ("INTERACTIVE_UNDERSTANDING_SYSTEM", "在本上下文里是 `requirement.note`", "在本上下文里是 `requirement.note`（卡片引用说明）"),
        ("INTERACTIVE_UNDERSTANDING_SYSTEM", "在本上下文里是 `requirement.note`", "在本上下文里是 `requirement.note_missing`"),
        ("INTERACTIVE_UNDERSTANDING_SYSTEM", "delivery.note", "delivery.note_missing"),
        ("INTERACTIVE_UNDERSTANDING_SYSTEM", "文件卡材料详情里的用户文字是**文件卡用户说明**", "文件卡材料详情里的用户文字是**提交备注**"),
        ("INTERACTIVE_UNDERSTANDING_SYSTEM", "`note_added` 指新增文字卡", "`note_added` 指文件注释"),
        ("INTERACTIVE_UNDERSTANDING_SYSTEM", "`file_ref.user_note`", "`file_ref.user_note_missing`"),
        ("INTERACTIVE_UNDERSTANDING_SYSTEM", "文字卡（`kind=\"text\"`）的 `content` 是文字卡正文", "文字卡（`kind=\"text\"`）的 `content` 是文件卡用户说明"),
    ]
    for source, old, new in cases:
        snapshot = _snapshot()
        if source == "INTERACTIVE_UNDERSTANDING_SYSTEM":
            original = snapshot["INTERACTIVE_UNDERSTANDING_SYSTEM"]
        else:
            original = snapshot["PROMPTS"][source]
        assert old in original, (source, old)
        mutated = original.replace(old, new)
        assert mutated != original
        if source == "INTERACTIVE_UNDERSTANDING_SYSTEM":
            snapshot["INTERACTIVE_UNDERSTANDING_SYSTEM"] = mutated
        else:
            snapshot["PROMPTS"][source] = mutated
        problems = _variant_problems(snapshot)
        assert any("note 对象归属" in p and source in p for p in problems), (source, old, new, problems)
    # 恢复原始对应关系后的正确快照重新通过。
    assert _variant_problems(_snapshot()) == []


def test_note_swaps_preserve_old_keyword_checks_but_new_owner_checks_reject_both_excerpt_and_prompt():
    "确认旧检查的关键词计数与新增归属检查的差别：交换字段后至少有一处归属错误。"
    raw = DOC_PATH.read_text(encoding="utf-8")
    swapped_excerpt = _mutate_note_excerpt(raw, "swap_submit_and_reference")
    assert "delivery.note" in swapped_excerpt and "references[].note" in swapped_excerpt
    assert "整次提交的 `references[].note`（**提交备注**）" in swapped_excerpt
    assert _note_excerpt_problems(swapped_excerpt)
    snapshot = _snapshot()
    original = snapshot["PROMPTS"]["INTERACTIVE_POLICY"]
    swapped = original.replace("整次提交的提交备注（delivery.note）", "整次提交的提交备注（TMP_A）").replace("卡片引用说明（references[].note", "卡片引用说明（TMP_B）").replace("TMP_A", "references[].note").replace("TMP_B", "delivery.note")
    assert "整次提交的提交备注（references[].note）" in swapped
    snapshot["PROMPTS"]["INTERACTIVE_POLICY"] = swapped
    problems = _variant_problems(snapshot)
    assert any("note 对象归属" in p and "INTERACTIVE_POLICY" in p for p in problems), problems


def test_note_tool_and_argument_owner_counterexamples_are_detected():
    cases = [
        ("TOOL_DESCRIPTIONS", "board_read_cards", "file_ref.user_note", "file_ref.user_note_missing"),
        ("TOOL_DESCRIPTIONS", "board_read_cards", "file_ref.user_note 是文件卡用户说明", "file_ref.user_note 是提交备注"),
        ("TOOL_DESCRIPTIONS", "board_read_cards", "kind=text 的文字卡正文", "kind=text 的文件卡用户说明"),
        ("TOOL_DESCRIPTIONS", "board_read_cards", "file_ref.user_note 是文件卡用户说明", "file_ref.user_note 是文字卡正文"),
        ("TOOL_DESCRIPTIONS", "reference_board_cards", "可选 note 是该卡自己的卡片引用说明", "可选 note 是整次提交的提交备注"),
        ("TOOL_DESCRIPTIONS", "reference_board_cards", "顶层 note 是整次引用调用的说明", "顶层 note 是该卡自己的卡片引用说明"),
        ("TOOL_ARGUMENT_DESCRIPTIONS", "reference_board_cards", "整次引用调用的卡片引用说明", "整次引用调用的提交备注"),
        ("TOOL_ARGUMENT_DESCRIPTIONS", "reference_board_cards", "references[].note 是该卡自己的卡片引用说明", "references[].note 是整次提交的提交备注"),
        ("TOOL_ARGUMENT_DESCRIPTIONS", "reference_board_cards", "references[].note", "references[].note_missing"),
        ("TOOL_DESCRIPTIONS", "read_attachment", "附件的源文件正文", "附件的文件卡用户说明"),
    ]
    for bucket, tool, old, new in cases:
        snapshot = _snapshot()
        if bucket == "TOOL_ARGUMENT_DESCRIPTIONS":
            target = snapshot[bucket][tool]
            original = target.get("note", "") if "references[].note" not in old else target.get("references", "")
            assert old in original, (tool, old)
            mutated = original.replace(old, new)
            assert mutated != original
            target["note" if "references[].note" not in old else "references"] = mutated
        elif bucket == "TOOL_DESCRIPTIONS":
            original = snapshot[bucket][tool]
            assert old in original, (tool, old)
            snapshot[bucket][tool] = original.replace(old, new, 1)
        else:  # pragma: no cover
            raise AssertionError(bucket)
        problems = _variant_problems(snapshot)
        assert any('note 对象归属' in p and tool in p for p in problems), (tool, old, new, problems)
    # 原始快照未被修改，合法基线保持通过。
    assert _variant_problems(_snapshot()) == []


# ---------------------------------------------------------------------------
# 6) 合法润色与非关键排版不得造成脆弱误报
# ---------------------------------------------------------------------------


def _polish(text: str) -> str:
    # 只改强调、断行、全/半角标点与空白；不删除、不改写核心概念。
    polished = text.replace("，", "；").replace("。", "。\n").replace("：", ": ")
    polished = polished.replace("消息区把手", "**消息区把手**")
    polished = polished.replace("文件卡用户说明", "`文件卡用户说明`")
    polished = polished.replace("同步", "同步 ").replace("；", "；\n   ")
    return polished


def test_legal_wording_and_formatting_changes_do_not_trigger_broad_failures():
    snapshot = _snapshot()
    snapshot["PROMPTS"] = {key: (_polish(value) if isinstance(value, str) else value) for key, value in snapshot["PROMPTS"].items()}
    snapshot["TOOL_DESCRIPTIONS"] = {key: (_polish(value) if isinstance(value, str) else value) for key, value in snapshot["TOOL_DESCRIPTIONS"].items()}
    snapshot["INTERACTIVE_UNDERSTANDING_SYSTEM"] = _polish(snapshot["INTERACTIVE_UNDERSTANDING_SYSTEM"])
    # 非关键措辞润色：不改变对象映射/否定语气/阶段先后。
    _replace_policy(snapshot, "点击它展开或收起消息区", "点击该控件即可展开或收起消息区")
    problems = _variant_problems(snapshot)
    assert problems == [], f"合法润色/排版不应造成大范围误报：{problems}"
    # 新增内容前后空白同样是合法排版。
    snapshot2 = _snapshot()
    snapshot2["PROMPTS"]["QIO_CORE"] = "\n\n" + snapshot2["PROMPTS"]["QIO_CORE"] + "\n\n"
    snapshot2["PROMPTS"]["TOPIC_POLICY"] = _polish(snapshot2["PROMPTS"]["TOPIC_POLICY"])
    assert _variant_problems(snapshot2) == []
