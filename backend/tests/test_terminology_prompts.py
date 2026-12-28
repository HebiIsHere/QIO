"""术语接入：标准中文名进入集中提示词（全部离线单元断言）。

口径：docs/QIO-Terminology.md 的「QIO 模型可见术语」（版本 1.1）。
* 通用定义（对话模式 / 互动模式 / 消息区）进 PROMPTS["QIO_CORE"]；
* 消息区把手只在互动模式规则里定义一次，普通模式不出现；
* 话题、记忆、材料的语义在既有段落内合并，不另起一套规则；
* 装配级证据：build_initial_messages 的 system 消息与 system_rules 一致（不依赖 API）。
"""

from __future__ import annotations

from agent import prompts
from agent.core.message_assembly import build_initial_messages


def _text(key: str) -> str:
    return prompts.PROMPTS[key]


# ---------------------------------------------------------------------------
# 通用定义：对话模式 / 互动模式 / 消息区
# ---------------------------------------------------------------------------


def test_core_defines_modes_and_message_area_without_the_handle():
    core = _text("QIO_CORE")
    for term in ("对话模式", "互动模式", "消息区"):
        assert term in core, f"QIO_CORE 缺少通用定义：{term}"
    # 互动模式通过互动板及其消息区交流；把手的定义不在这里
    assert "互动板" in core
    assert "消息区把手" not in core

    plain = prompts.system_rules("")
    for term in ("对话模式", "互动模式", "消息区"):
        assert term in plain, f"普通模式 system 缺少通用定义：{term}"
    assert "消息区把手" not in plain, "把手定义只在互动模式规则里，不应进入普通模式"


def test_message_area_handle_is_defined_only_in_interactive_policy():
    owners = [key for key, value in prompts.PROMPTS.items() if "消息区把手" in str(value)]
    assert owners == ["INTERACTIVE_POLICY"], (
        "消息区把手只应在互动模式规则里定义一次，实际出现在：" + repr(owners)
    )


# ---------------------------------------------------------------------------
# 互动模式：互动板 / 卡片 / 提交 / 意图 / 引用
# ---------------------------------------------------------------------------


def test_interactive_policy_uses_standard_terms_once():
    policy = _text("INTERACTIVE_POLICY")
    assert policy.startswith("当前运行于互动模式")
    # 把手：恰好一次，展开 / 收起 / 拖动调高度 / 聚焦输入框都在同一处说明
    assert policy.count("消息区把手") == 1
    for phrase in ("展开", "收起", "拖动", "聚焦输入框", "真实工具能力"):
        assert phrase in policy, f"INTERACTIVE_POLICY 的把手说明缺少：{phrase}"

    interactive = prompts.system_rules(policy)
    assert interactive.count("消息区把手") == 1
    for term in (
        "互动板",
        "卡片",
        "分组",
        "关系",
        "文字卡",
        "文件卡",
        "文件卡用户说明",
        "提交备注",
        "卡片引用说明",
        "板面提交",
        "提交快照",
        "当前板面",
        "意图",
        "意图卡",
        "成果卡",
        "卡片引用",
        "卡片版本",
    ):
        assert term in interactive, f"互动模式 system 缺少标准名：{term}"
    # kind 口径与旧称（结果卡）在同一处说明
    assert 'kind="text"' in interactive
    assert 'kind="file"' in interactive
    assert 'kind="reply"' in interactive
    assert "结果卡" in interactive


def test_interactive_policy_keeps_existing_frozen_wording():
    interactive = prompts.system_rules(_text("INTERACTIVE_POLICY"))
    for kept in (
        "保存次数",
        "第 2 版",
        "不是卡片上的备注",
        "提交给 QIO",
        "意图身份、对象版本、查看权限和授权范围，以程序提供的可信数据为准",
    ):
        assert kept in interactive, f"术语接入不应覆盖既有冻结口径：{kept}"


# ---------------------------------------------------------------------------
# 话题 / 记忆 / 材料：合并进现有段落
# ---------------------------------------------------------------------------


def test_topic_policy_states_navigation_and_switch_facts():
    text = _text("TOPIC_POLICY")
    assert "当前话题由程序的导航状态决定" in text
    for viewing in ("浏览星球", "查看讨论记录", "检索历史"):
        assert viewing in text, f"只读查看行为未按术语说明：{viewing}"
    assert "话题上下文" in text
    assert "互动板随目标话题加载" in text
    assert "跨话题参考" in text and "保留其来源" in text
    for stage in ("申请", "批准", "导航落实", "上下文准备", "完成"):
        assert stage in text, f"切换话题的状态说明缺少：{stage}"
    assert "不宣称已经切换" in text
    # 决策规则仍只在专用区块维护，通用话题政策不复制一套
    assert "TOPIC_DECISION_POLICY" in text


def test_memory_context_rules_define_three_domains():
    text = _text("MEMORY_CONTEXT_RULES")
    for term in ("记忆域", "知识域", "实体域"):
        assert term in text, f"MEMORY_CONTEXT_RULES 缺少：{term}"
    # 知识域带状态和版本；只使用本轮实际提供的数据及来源
    assert "状态和版本" in text
    assert "本轮实际提供的数据及其来源" in text


def test_material_policy_separates_attachment_parts():
    text = _text("MATERIAL_POLICY")
    assert "消息附件" in text
    for part in ("文件名", "用户说明", "摘要", "引用", "源文件正文"):
        assert part in text, f"MATERIAL_POLICY 未区分：{part}"
    assert "不是同一种读取结果" in text
    assert "分别" in text
    assert "未读" in text and "不可用" in text and "截断" in text


def test_standard_terms_live_in_their_designated_constants():
    expected = {
        "QIO_CORE": ("对话模式", "互动模式", "消息区"),
        "TOPIC_POLICY": ("当前话题", "切换话题", "话题上下文", "跨话题参考"),
        "MEMORY_CONTEXT_RULES": ("记忆域", "知识域", "实体域"),
        "MATERIAL_POLICY": ("消息附件",),
        "INTERACTIVE_POLICY": (
            "互动板",
            "文字卡",
            "文件卡",
            "文件卡用户说明",
            "板面提交",
            "提交快照",
            "当前板面",
            "意图",
            "意图卡",
            "成果卡",
            "卡片引用",
            "卡片版本",
            "提交备注",
            "卡片引用说明",
        ),
    }
    for key, terms in expected.items():
        for term in terms:
            assert term in prompts.PROMPTS[key], f"{term} 应出现在 PROMPTS[{key}]"


# ---------------------------------------------------------------------------
# 装配级证据：普通与互动两种 system 消息
# ---------------------------------------------------------------------------


def test_build_initial_messages_plain_and_interactive_systems():
    plain = build_initial_messages(user_text="普通一轮")
    interactive = build_initial_messages(
        user_text="互动一轮", mode_rules=prompts.PROMPTS["INTERACTIVE_POLICY"]
    )
    assert [m.role for m in plain] == ["system", "user"]
    assert [m.role for m in interactive] == ["system", "user"]

    plain_system = plain[0].content or ""
    interactive_system = interactive[0].content or ""

    # 普通：只有通用定义，没有互动板面术语与把手
    for term in ("对话模式", "互动模式", "消息区"):
        assert term in plain_system
    for absent in ("消息区把手", "文件卡用户说明", "提交快照", "成果卡"):
        assert absent not in plain_system, f"普通模式 system 不应出现：{absent}"

    # 互动：通用定义仍在，并包含把手的唯一定义与板面术语
    assert "对话模式" in interactive_system
    assert interactive_system.count("消息区把手") == 1
    for term in ("互动板", "文字卡", "文件卡用户说明", "提交快照", "成果卡", "卡片引用"):
        assert term in interactive_system
    assert prompts.PROMPTS["INTERACTIVE_POLICY"] in interactive_system


# ---------------------------------------------------------------------------
# 旧后台理解路径与工具说明
# ---------------------------------------------------------------------------


def test_interactive_understanding_explains_note_added():
    system = prompts.INTERACTIVE_UNDERSTANDING_SYSTEM
    assert "note_added" in system
    assert "新增文字卡" in system
    # 术语块区分文字卡正文、文件卡自身说明、文件卡用户说明与源文件正文
    assert "文件卡自身的说明" in system
    assert "文件卡用户说明" in system
    assert "file_ref.user_note" in system
    assert "materials[].text" in system
    assert "read_attachment" in system


def test_tool_descriptions_use_standard_terms():
    read_cards = prompts.TOOL_DESCRIPTIONS["board_read_cards"]
    assert "文字卡正文" in read_cards
    assert "文件卡用户说明" in read_cards
    assert "不等于源文件正文" in read_cards
    assert "read_attachment" in read_cards

    reference = prompts.TOOL_DESCRIPTIONS["reference_board_cards"]
    assert "卡片引用说明" in reference
    assert "不写正文" in reference

    attachment = prompts.TOOL_DESCRIPTIONS["read_attachment"]
    assert "源文件正文" in attachment
    assert "消息附件" in attachment
    assert "next_offset" in attachment and "truncated" in attachment

    # note 只在 reference_board_cards 里有专属含义；不放全局同名解释。
    assert "note" not in prompts.ARGUMENT_DESCRIPTIONS
    note = prompts.TOOL_ARGUMENT_DESCRIPTIONS["reference_board_cards"]["note"]
    assert note.startswith("整次引用调用的卡片引用说明")
    assert "不写正文" in note and "不代替卡片内容" in note
    assert "references[].note" in note
    # 同名参数只有一个含义：工具参数说明与工具专属说明一致
    assert prompts.argument_description("reference_board_cards", "note") == note

# ---------------------------------------------------------------------------
# A4：每轮通用 / 互动模式的结构化边界（只检查稳定关键口径，不冻结全文）
# ---------------------------------------------------------------------------


def test_interactive_authorization_policy_separates_read_write_and_product_gap():
    policy = _text("INTERACTIVE_POLICY")
    for phrase in (
        "纳入提交、重新纳入或已取得材料不等于修改授权",
        "读取权限与修改授权分别判断",
        "当前板面、提交快照、历史引用和已取得的材料各是不同事实",
        "不能据当前纳入状态推断旧写入授权必然仍有效或已自动失效",
        "旧授权字段匹配或对象版本一致不等于现在仍获准修改",
        "不把尚未完整实现的撤权保障说成现有系统已经做到",
    ):
        assert phrase in policy, f"互动授权口径缺少：{phrase}"
    assert "主动推测" not in policy, "不把未定的未来状态写成现行互动规则"
    assert "私人卡片" not in policy
    plain = prompts.system_rules("")
    assert "纳入提交、重新纳入或已取得材料不等于修改授权" not in plain


def test_interactive_policy_distinguishes_question_actions_and_legacy_tool():
    policy = _text("INTERACTIVE_POLICY")
    for phrase in (
        "使用 ask_user 提出必要问题",
        "界面弹窗收集并整组提交",
        "收起弹窗或稍后回答只收起通知而不结束等待",
        "明确不回答是拒答",
        "正式提交整组答案",
        "答案已保存不等于已经继续成功",
        "旧工具仅为历史兼容保留，不是主要提问流程",
        "不建立 ask_user 的待答组、门禁或答案续作",
    ):
        assert phrase in policy, f"互动提问口径缺少：{phrase}"
    legacy = prompts.TOOL_DESCRIPTIONS["board_wait_for_input"]
    assert "历史兼容" in legacy and "不是当前主要提问流程" in legacy
    assert "ask_user" in legacy
    ask = prompts.TOOL_DESCRIPTIONS["ask_user"]
    assert ask == _text("ASK_USER_TOOL_DESCRIPTION")
    assert "专门的界面提问弹窗" in ask
    assert "不回答是拒答" in ask and "不是正式提交" in ask
    assert "答案保存不等于续作成功" in ask
    common = prompts.system_rules("")
    assert "ask_user" in common, "统一提问政策必须在通用每轮政策里"
    assert "不回答是拒答，两者都不是正式提交，不会继续执行" in common


def test_topic_policy_covers_all_six_facts_without_claiming_early_completion():
    policy = _text("TOPIC_POLICY")
    for phrase in (
        "提出切换话题申请",
        "用户批准",
        "导航已执行",
        "目标话题上下文准备中",
        "上下文准备失败",
        "实际完成切换",
        "申请或批准成功不等于导航已执行或全部切换完成",
        "目标话题上下文仍在准备中",
        "正式回答要等它准备完成才能给出",
    ):
        assert phrase in policy, f"切换话题阶段口径缺少：{phrase}"
    assert "批准即已切换" not in policy
    assert "上下文准备失败即未切换" not in policy


def test_model_terms_document_block_is_unique_ordered_and_scoped():
    """摘录起止标记唯一、成对、顺序正确，并与生产模式归属一致（不做全文哈希）。"""
    import re
    from pathlib import Path

    from test_terminology_contract import parse_model_terms_document

    doc = Path(__file__).resolve().parents[2] / "docs" / "QIO-Terminology.md"
    raw = doc.read_text(encoding="utf-8")
    parsed = parse_model_terms_document(raw)
    assert parsed.version == "1.1"
    assert set(parsed.sections) == {"每轮通用", "互动模式"}
    assert "消息区把手" not in parsed.sections["每轮通用"]
    assert "消息区把手" in parsed.sections["互动模式"]
    assert "消息区" in parsed.sections["每轮通用"]
    assert raw.count("<!-- qio-model-terms:start -->") == 1
    assert raw.count("<!-- qio-model-terms:end -->") == 1
    assert raw.count("<!-- model-terms-version: 1.1 -->") == 1
    assert raw.count("<!-- model-terms-scope:") == 1
    assert re.search(r"<!--\s*qio-model-terms:start\s*-->", raw) is not None
