"""OnboardingService：首次引导（欢迎页）的状态与落库。

spec: docs/superpowers/specs/2026-08-18-onboarding-design.md
追加规则（2026-09-23）：只要「本版本还没展示过欢迎页」，即便 onboarding 已完成，
也强制展开一次 —— `show_wizard = (not wizard_seen) or (welcome_version != app_version)`。
"""

from __future__ import annotations

import json

import hashlib
import sqlite3
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timezone

from agent.entities.cards import (
    SOURCE_USER,
    EntityAttribute,
    EntityCardCandidate,
    EntityCardService,
)
from agent.graph.nodes import NodeService
from agent.knowledge.lifecycle import KnowledgeItem, KnowledgeService
from agent.services.followups import MAX_QUESTION_CHARS, MAX_QUESTIONS
from agent.storage.db import transaction
from agent.storage.settings import SettingsStore

AUTO_TOPIC_ORIGIN = "system_default"
USER_TOPIC_ORIGINS = frozenset({"user", "onboarding"})

DONE_KEY = "onboarding.done"
SEEN_KEY = "onboarding.wizard_seen"
WELCOME_VERSION_KEY = "onboarding.welcome_version"
HINT_DISMISSED_KEY = "onboarding.hint_dismissed"
DONE_AT_KEY = "onboarding.done_at"
NAME_KEY = "onboarding.name"
SELF_CARD_KEY = "onboarding.self_card_id"

# 「刚更新到这个版本的老用户，无论如何展开一次」——这个门槛是一次性的：
# 只有从低于它的版本升到不低于它的版本时才弹一次，之后的版本更新不再弹。
MIGRATION_VERSION = "0.1.7"


def _version_tuple(value: str) -> tuple[int, ...]:
    parts: list[int] = []
    for chunk in (value or "0").split("."):
        parts.append(int(chunk) if chunk.isdigit() else 0)
    return tuple(parts) or (0,)

# 每个字段一条知识，配上固定前缀：重复提交时按前缀找到同名旧条目并取代它，
# 于是「改掉某一项」不会牵动其他项，也能各自结束。
FIELD_PREFIX = {
    "name": "称呼：",
    "background": "背景：",
    "current_focus": "最近在做：",
    "interests": "长期关注：",
    "familiarity": "熟悉程度：",
    "dont_do": "不要做：",
    "how_to_talk": "表达方式：",
}
PREFERENCE_PREFIX = "偏好（"
GOAL_PREFIX = "目标："
FOLLOWUP_PREFIX = "追问："

PREFERENCE_LABELS = {
    "verbosity": "详略",
    "tone": "语气",
    "explanation": "解释方式",
    "collaboration": "协作方式",
}


def goal_field_key(goal: str) -> str:
    """目标（多值字段）的稳定身份：同内容 = 同一条，不同目标互不覆盖。"""
    digest = hashlib.sha1(goal.strip().encode("utf-8")).hexdigest()
    return f"goal:{digest}"


def normalize_question(question: str) -> str:
    """追问问题的规范化文本（前后端同一个身份口径）。

    NFKC + 去掉全部空白：全角/半角、换行、有无空格都不该让同一道题
    「换一条记录」。实际展示的问题原文另存，不受这里影响。
    """
    text = unicodedata.normalize("NFKC", str(question or ""))
    return "".join(text.split())


def legacy_normalize_question(question: str) -> str:
    """本分支上一版的身份口径（NFKC + 连续空白折叠），只用于兼容旧记录。"""
    text = unicodedata.normalize("NFKC", str(question or ""))
    return " ".join(text.split())


def followup_field_key(question: str) -> str:
    """追问答案的稳定身份：按规范化后的问题文本生成。

    同题 = 同一条知识；同题改答走版本链（新版本取代旧版本）；不同问题互不覆盖。
    """
    digest = hashlib.sha1(normalize_question(question).encode("utf-8")).hexdigest()
    return f"followup:{digest}"


def legacy_followup_field_key(question: str) -> str:
    """上一版分支写入的追问 field_key（兼容查找用，不用于新写入）。"""
    digest = hashlib.sha1(
        legacy_normalize_question(question).encode("utf-8")
    ).hexdigest()
    return f"followup:{digest}"


def _clean_followup_answers(raw: object) -> list[tuple[str, str]]:
    """校验并规范化 followup_answers；空答案不写入，但也不报错。

    整份提交先过这一关，再开始任何写入 —— 条数 / 问题长度沿用追问生成侧的上限。
    """
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ValueError("followup_answers must be a list")
    cleaned: list[tuple[str, str]] = []
    seen: set[str] = set()
    for entry in raw:
        if not isinstance(entry, dict):
            raise ValueError("each followup answer must be an object")
        answer = str(entry.get("answer") or "").strip()
        if not answer:
            continue
        question_raw = str(entry.get("question") or "").strip()
        question_key = normalize_question(question_raw)
        if not question_key:
            raise ValueError("followup question must not be empty")
        if len(question_raw) > MAX_QUESTION_CHARS:
            raise ValueError(
                f"followup question exceeds {MAX_QUESTION_CHARS} characters"
            )
        if len(cleaned) >= MAX_QUESTIONS:
            raise ValueError(
                f"at most {MAX_QUESTIONS} followup answers are allowed"
            )
        if question_key in seen:
            raise ValueError("duplicate followup question")
        seen.add(question_key)
        # 正文保留用户看到的原问题；身份/查重才用规范化文本。
        cleaned.append((question_raw, answer))
    return cleaned


def _same_field(item: KnowledgeItem, prefix: str, identity: str) -> bool:
    """这一行是不是「同一项」：优先按稳定身份，旧行退回前缀匹配（兼容已有数据）。"""
    key = (item.provenance or {}).get("field_key")
    if key:
        return str(key) == identity
    return item.content.startswith(prefix)


def _backfill_field_key(conn: sqlite3.Connection, knowledge_id: str, identity: str) -> None:
    """给旧行补上稳定身份，之后的重复提交/纠正都按身份走。"""
    import json

    row = conn.execute(
        "SELECT provenance FROM knowledge WHERE id = ?", (knowledge_id,)
    ).fetchone()
    if row is None:
        return
    try:
        prov = json.loads(row["provenance"] or "{}")
    except (TypeError, ValueError):
        prov = {}
    if not isinstance(prov, dict) or prov.get("field_key") == identity:
        return
    prov["field_key"] = identity
    conn.execute(
        "UPDATE knowledge SET provenance = ?, updated_at = ? WHERE id = ?",
        (json.dumps(prov, ensure_ascii=False), _now(), knowledge_id),
    )


FOLLOWUP_ANSWER_MARKER = "\n回答："


def _followup_question_of(item: KnowledgeItem) -> str | None:
    """取一条追问知识里保存的问题原文（旧记录没有 provenance 时从正文解析）。

    正文里第一个「回答：」才是问答分隔符；答案正文里自己的「回答：」不参与这里。
    """
    value = (item.provenance or {}).get("followup_question")
    if isinstance(value, str):
        return value
    prefix = FOLLOWUP_PREFIX
    content = str(item.content or "")
    if not content.startswith(prefix):
        return None
    rest = content[len(prefix) :]
    index = rest.find(FOLLOWUP_ANSWER_MARKER)
    return rest if index < 0 else rest[:index]


def _followup_answer_start(content: str, question: str | None) -> int | None:
    """在追问正文里找出**真正的**问答分隔位置（返回答案起点）。

    正文格式是「追问：<问题原文>\n回答：<答案>」。答案本身可以多行，也允许其中
    有一行以「回答：」开头 —— 所以不能取最后一个标记（旧实现用 rfind，会把答案
    正文里的「回答：」当分隔符，截掉前面的内容）。

    这里逐个候选标记核对：标记之前的部分必须就是这道题（按问题身份规范化比较，
    全角/半角、空白差异不影响）。找不到 → None，表示正文已被自由改写、无法可靠
    识别答案。
    """
    text = str(content or "")
    expected = normalize_question(question or "")
    if not text.startswith(FOLLOWUP_PREFIX) or not expected:
        return None
    start = len(FOLLOWUP_PREFIX)
    while True:
        index = text.find(FOLLOWUP_ANSWER_MARKER, start)
        if index < 0:
            return None
        if normalize_question(text[len(FOLLOWUP_PREFIX) : index]) == expected:
            return index + len(FOLLOWUP_ANSWER_MARKER)
        start = index + len(FOLLOWUP_ANSWER_MARKER)


def _followup_answer_of(
    item: KnowledgeItem, question: str | None = None
) -> str | None:
    """取一条追问知识里**当前正文表达的答案**（正文是唯一事实来源）。

    为什么不优先 provenance：知识页的 revise_atomic() 更新正文时会继承旧
    provenance，其中的 followup_answer 可能还是上一版答案；拿它比较会把「正文
    已经是 B」误判成「答案还是 A」，于是同题同答又多建一个版本。

    provenance 里的问答只做辅助识别：
    * 问题用于定位真正的问答分隔位置（旧记录没有 provenance 时从正文取问题原文）；
    * 答案只在**与当前正文一致**时才有比较价值 —— 正文被自由改写成纯答案时，
      整段正文就是答案；其它无法可靠识别的情况返回 None（显式表示「不确定」，
      绝不沿用过期元数据判定为同答）。

    首尾空白按提交时的口径处理，答案内部的换行与内容原样保留。
    """
    content = str(item.content or "")
    for candidate in (question, _followup_question_of(item)):
        start = _followup_answer_start(content, candidate)
        if start is not None:
            return content[start:].strip()
    # 正文里已经看不出问答结构，但整段就是一个答案（知识页只留下了答案）：
    # 正文仍是事实来源。带「追问：/回答：」却对不上问题的正文一律不猜。
    if (
        content.strip()
        and not content.startswith(FOLLOWUP_PREFIX)
        and FOLLOWUP_ANSWER_MARKER not in content
    ):
        return content.strip()
    return None


def _backfill_followup_provenance(
    conn: sqlite3.Connection, knowledge_id: str, question: str, answer: str
) -> None:
    """给旧追问记录补上问题/答案身份；不改正文、不推进版本。"""
    import json

    row = conn.execute(
        "SELECT provenance FROM knowledge WHERE id = ?", (knowledge_id,)
    ).fetchone()
    if row is None:
        return
    try:
        prov = json.loads(row["provenance"] or "{}")
    except (TypeError, ValueError):
        prov = {}
    if not isinstance(prov, dict):
        prov = {}
    if (
        prov.get("followup_answer") == answer
        and prov.get("followup_question") == question
    ):
        return
    prov["followup_answer"] = answer
    prov["followup_question"] = question
    conn.execute(
        "UPDATE knowledge SET provenance = ?, updated_at = ? WHERE id = ?",
        (json.dumps(prov, ensure_ascii=False), _now(), knowledge_id),
    )


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass(frozen=True)
class OnboardingStatus:
    done: bool
    has_credential: bool
    has_name: bool
    has_content: bool
    wizard_seen: bool
    welcome_version: str
    app_version: str
    show_wizard: bool
    hint_dismissed: bool
    required_setup_complete: bool
    can_skip_credential: bool

    def to_dict(self) -> dict:
        return {
            "done": self.done,
            "has_credential": self.has_credential,
            "has_name": self.has_name,
            "has_content": self.has_content,
            "wizard_seen": self.wizard_seen,
            "welcome_version": self.welcome_version,
            "app_version": self.app_version,
            "show_wizard": self.show_wizard,
            "hint_dismissed": self.hint_dismissed,
            "required_setup_complete": self.required_setup_complete,
            "can_skip_credential": self.can_skip_credential,
        }


class OnboardingService:
    def __init__(
        self,
        conn: sqlite3.Connection,
        app_version: str,
        *,
        main_credential=None,
    ) -> None:
        self.conn = conn
        self.app_version = app_version
        self.settings = SettingsStore(conn)
        # 「有没有配好模型」= 主循环**真的能选中**一把密钥，而不是"表里有记录"：
        # 没有用途标签、被禁用、已撤销、预算用尽的密钥都选不中。
        self._main_credential = main_credential

    def _usable_credential(self) -> bool:
        if self._main_credential is not None:
            try:
                return self._main_credential() is not None
            except Exception:  # noqa: BLE001 - 判定失败时退回保守检查
                pass
        row = self.conn.execute(
            "SELECT COUNT(*) AS n FROM credentials WHERE status = 'active' AND enabled = 1"
        ).fetchone()
        return row["n"] > 0

    # -- 状态 -------------------------------------------------------------

    def _has_content(self) -> bool:
        """「主页有没有内容」= 这个客户端不是空白：聊过、建过话题、有过知识或实体卡。"""
        return (
            sum(
                self.conn.execute(f"SELECT COUNT(*) AS n FROM {table}").fetchone()["n"]
                for table in ("messages", "nodes", "knowledge", "entity_cards")
            )
            > 0
        )

    def _first(self, sql: str, params: tuple = ()):
        return self.conn.execute(sql, params).fetchone()

    def _topic_origin(self, meta: dict) -> str:
        return str(meta.get("origin") or meta.get("source") or "").strip()

    def _topic_has_provable_history(self, topic_id: str) -> bool:
        """旧库话题没有来源标记时，只有能证实「确实用过」才算内容。"""
        checks: tuple[tuple[str, tuple], ...] = (
            ("SELECT 1 FROM fragments WHERE topic_id = ? LIMIT 1", (topic_id,)),
            ("SELECT 1 FROM memory_index WHERE topic_id = ? LIMIT 1", (topic_id,)),
            ("SELECT 1 FROM entity_mentions WHERE topic_id = ? LIMIT 1", (topic_id,)),
            ("SELECT 1 FROM cursor WHERE topic_id = ? LIMIT 1", (topic_id,)),
            (
                "SELECT 1 FROM knowledge WHERE topic_id = ? OR instr(node_ids, ?) > 0 LIMIT 1",
                (topic_id, topic_id),
            ),
            ("SELECT 1 FROM edges WHERE src = ? OR dst = ? LIMIT 1", (topic_id, topic_id)),
            ("SELECT 1 FROM board_states WHERE instr(state, ?) > 0 LIMIT 1", (topic_id,)),
            (
                "SELECT 1 FROM board_submissions WHERE instr(resume_state, ?) > 0 "
                "OR instr(before_state, ?) > 0 OR instr(after_state, ?) > 0 LIMIT 1",
                (topic_id, topic_id, topic_id),
            ),
        )
        return any(self._first(sql, params) is not None for sql, params in checks)

    def _has_gate_content(self) -> bool:
        """首次必需配置判定用的「真实内容」：排除程序自动补的空话题与空用户根。

        与 status.has_content 分开：后者是「主页看起来是不是空白」的展示口径；
        门禁只认真实产物（消息 / 知识 / 实体卡 / 板面提交 / 实体节点 / 用户话题）。
        """
        if self._first("SELECT 1 FROM messages LIMIT 1") is not None:
            return True
        if self._first("SELECT 1 FROM knowledge LIMIT 1") is not None:
            return True
        if self._first("SELECT 1 FROM entity_cards LIMIT 1") is not None:
            return True
        if self._first("SELECT 1 FROM board_submissions LIMIT 1") is not None:
            return True
        if self._first("SELECT 1 FROM nodes WHERE type = 'entity' LIMIT 1") is not None:
            return True
        rows = self.conn.execute(
            "SELECT id, meta FROM nodes WHERE type = 'topic'"
        ).fetchall()
        for row in rows:
            try:
                meta = json.loads(row["meta"] or "{}")
            except (TypeError, ValueError):
                meta = {}
            if not isinstance(meta, dict):
                meta = {}
            origin = self._topic_origin(meta)
            if origin == AUTO_TOPIC_ORIGIN:
                continue
            if origin in USER_TOPIC_ORIGINS:
                return True
            if self._topic_has_provable_history(row["id"]):
                return True
        return False

    def _finish_gate(self) -> bool:
        """能否完成首次设置：有可用模型，或本来就是有内容/已完成的老用户。"""
        done = self.settings.get_bool(DONE_KEY, False)
        return done or self._has_gate_content() or self._usable_credential()

    def _require_finish_gate(self) -> None:
        if not self._finish_gate():
            raise ValueError(
                "首次设置需要先配置并验证一把可用的模型凭据（设置 → 模型与服务 / 添加 Key）"
            )

    def status(self) -> OnboardingStatus:
        # 「主页有没有内容」= 这个客户端**不是空白**：聊过、建过话题、有过知识或实体卡，
        # 任何一样都算。新用户（完全没有内容）不能在密钥那一步跳过，也不能关掉引导；
        # 老用户只是再次运行设置助手时，随时可以关。
        #
        # 早期实现只数消息，导致「有 6 个话题、14 条知识、只是没聊过天」的客户端
        # 被判成新用户、引导关不掉 —— 与产品语义不符。
        # 老用户（有内容 / 已完成）可以跳过模型配置，也可以关闭设置助手；
        # 全新空库（哪怕已经被自动建了「默认话题」）不可以。
        done = self.settings.get_bool(DONE_KEY, False)
        has_credential = self._usable_credential()
        has_content = self._has_content()
        can_skip_credential = done or self._has_gate_content()
        required_setup_complete = can_skip_credential or has_credential
        wizard_seen = self.settings.get_bool(SEEN_KEY, False)
        welcome_version = self.settings.get(WELCOME_VERSION_KEY) or ""
        crossing_migration = (
            _version_tuple(welcome_version)
            < _version_tuple(MIGRATION_VERSION)
            <= _version_tuple(self.app_version)
        )
        return OnboardingStatus(
            done=done,
            has_credential=has_credential,
            has_name=bool((self.settings.get(NAME_KEY) or "").strip()),
            has_content=has_content,
            wizard_seen=wizard_seen,
            welcome_version=welcome_version,
            app_version=self.app_version,
            # 欢迎页展示状态与首次必需配置分开：
            # - 没见过 / 跨迁移版本 → 展示一次；
            # - 必需配置没完成 → 即使 wizard_seen=true 也要再次展开（中途退出不能永久跳过）。
            show_wizard=(not wizard_seen) or crossing_migration or (not required_setup_complete),
            hint_dismissed=self.settings.get_bool(HINT_DISMISSED_KEY, False),
            required_setup_complete=required_setup_complete,
            can_skip_credential=can_skip_credential,
        )

    def mark_seen(self) -> OnboardingStatus:
        """向导一旦打开就记「这个版本已经展示过欢迎页」。"""
        self.settings.set(SEEN_KEY, "1")
        self.settings.set(WELCOME_VERSION_KEY, self.app_version)
        return self.status()

    def complete(self) -> OnboardingStatus:
        # 服务端也核对首次必需配置：不能只靠前端按钮显隐。
        self._require_finish_gate()
        self.settings.set(DONE_KEY, "1")
        self.settings.set(DONE_AT_KEY, _now())
        return self.status()

    def set_hint_dismissed(self, dismissed: bool) -> OnboardingStatus:
        self.settings.set(HINT_DISMISSED_KEY, "1" if dismissed else "0")
        return self.status()

    # -- 落库 -------------------------------------------------------------

    def save_profile(
        self,
        *,
        name: str,
        intro: str = "",
        tags: list[dict] | None = None,
        style: str = "",
        goals: list[str] | None = None,
    ) -> dict:
        clean_name = (name or "").strip()
        if not clean_name:
            raise ValueError("name is required")
        clean_tags = [
            {"key": str(t.get("key", "")).strip(), "value": str(t.get("value", "")).strip()}
            for t in (tags or [])
            if str(t.get("key", "")).strip() and str(t.get("value", "")).strip()
        ]
        clean_goals = [str(g).strip() for g in (goals or []) if str(g).strip()]

        knowledge_id = self._write_profile_knowledge(clean_name, intro.strip())
        entity_id = self._write_self_card(clean_name, intro.strip(), clean_tags, style.strip())
        topics = self._seed_topics(clean_goals)
        self.settings.set(NAME_KEY, clean_name)
        return {
            "name": clean_name,
            "knowledge_id": knowledge_id,
            "entity_id": entity_id,
            "topics": topics,
        }

    def _write_profile_knowledge(self, name: str, intro: str) -> str:
        """`user_profile` 知识：内容不变则复用，内容变了则 supersede 旧的。"""
        knowledge = KnowledgeService(self.conn)
        active = [
            item
            for item in knowledge.list_items(category="user_profile")
            if item.state.value == "active"
        ]
        content = f"用户称呼：{name}"
        if intro:
            content = f"{content}；自我介绍：{intro}"
        for item in active:
            if item.content == content:
                return item.id
        supersedes = active[0].id if active else None
        item = knowledge.create(
            category="user_profile",
            content=content,
            provenance={"source": "onboarding"},
            supersedes_id=supersedes,
        )
        knowledge.submit(item.id)
        knowledge.verify(item.id, verified_by="user")
        knowledge.activate(item.id)
        return item.id

    def _write_self_card(self, name: str, intro: str, tags: list[dict], style: str) -> str:
        cards = EntityCardService(self.conn)
        existing = cards.find_by_name(name)
        attributes = [
            EntityAttribute(key=t["key"], value=t["value"], confidence=1.0) for t in tags
        ]
        if style:
            attributes.append(EntityAttribute(key="回答风格", value=style, confidence=1.0))
        card = cards.upsert(
            EntityCardCandidate(
                name=name,
                kind="person",
                summary=intro,
                attributes=attributes,
            ),
            # M04：引导表单是**用户自己填的**，标成 user 来源；否则后续普通提炼
            # 会把它当成模型候选，按字段覆盖掉用户的自述。
            source=SOURCE_USER,
        )
        return card.id if existing is None else existing.id

    def _seed_topics(self, goals: list[str]) -> list[str]:
        nodes = NodeService(self.conn)
        existing = {topic.name for topic in nodes.list_topics()}
        created: list[str] = []
        for goal in goals:
            if goal in existing:
                continue
            nodes.create_topic(goal)
            existing.add(goal)
            created.append(goal)
        return created

    # -- 一次性提交（v2）--------------------------------------------------

    def submit(self, payload: dict) -> dict:
        """核对清单确认后的一次性写入（先校验整份提交，再原子落盘）。"""
        self._require_finish_gate()
        name = str(payload.get("name") or "").strip()
        if not name:
            raise ValueError("name is required")
        # 先校验整份提交（尤其是追问的条数 / 问题长度），再开始写入：
        # 任何一条不合法都返回 400，且数据库里一个字都不写。
        followups = _clean_followup_answers(payload.get("followup_answers"))
        with transaction(self.conn):
            return self._submit_locked(payload, followups)

    def _submit_locked(
        self, payload: dict, followups: list[tuple[str, str]]
    ) -> dict:
        """已通过校验、持有外层事务的写入实现。

        规则：
        - 用户自己填的 → 直接生效（verified_by="user"）；
        - 模型推测的（`inferred`）→ 停在待确认，不参与回答；
        - 每个字段一条知识、挂在「你」或指定话题上；
        - **单值字段**（称呼/背景/最近在做/长期关注/熟悉程度/不要做/表达方式/单值偏好）
          按前缀身份替换旧版本；
        - **多值字段 goals**（M03）按 `goal:<sha1(内容)>` 稳定身份 upsert：
          新目标不撤销其他目标、重复提交不增项、旧目标留在历史链里；
        - `written` 清单按**实际生效结果**生成（`created/reused/superseded/state`），
          不把被本次提交取代的旧条目报成成功。
        """
        name = str(payload.get("name") or "").strip()
        if not name:
            raise ValueError("name is required")

        user_node_id = NodeService(self.conn).get_or_create_user_root().id
        background = str(payload.get("background") or "").strip()
        focus = str(payload.get("current_focus") or "").strip()
        focus_ended = bool(payload.get("current_focus_ended"))
        interests = [str(i).strip() for i in (payload.get("interests") or []) if str(i).strip()]
        familiarity = str(payload.get("familiarity") or "").strip()
        limits = payload.get("limits") or {}
        preferences = payload.get("preferences") or []
        goals = [str(g).strip() for g in (payload.get("goals") or []) if str(g).strip()]
        inferred = payload.get("inferred") or []

        written: list[dict] = []
        written.append(
            self._put_field(
                "user_profile", FIELD_PREFIX["name"], f"{FIELD_PREFIX['name']}{name}", [user_node_id]
            )
        )
        if background:
            written.append(
                self._put_field(
                    "user_profile",
                    FIELD_PREFIX["background"],
                    f"{FIELD_PREFIX['background']}{background}",
                    [user_node_id],
                )
            )
        if focus:
            written.append(
                self._put_field(
                    "user_profile",
                    FIELD_PREFIX["current_focus"],
                    f"{FIELD_PREFIX['current_focus']}{focus}",
                    [user_node_id],
                    ended=focus_ended,
                )
            )
        if interests:
            written.append(
                self._put_field(
                    "user_profile",
                    FIELD_PREFIX["interests"],
                    f"{FIELD_PREFIX['interests']}{'、'.join(interests)}",
                    [user_node_id],
                )
            )
        if familiarity:
            written.append(
                self._put_field(
                    "user_profile",
                    FIELD_PREFIX["familiarity"],
                    f"{FIELD_PREFIX['familiarity']}{familiarity}",
                    [user_node_id],
                )
            )
        if str(limits.get("dont_do") or "").strip():
            written.append(
                self._put_field(
                    "user_profile",
                    FIELD_PREFIX["dont_do"],
                    f"{FIELD_PREFIX['dont_do']}{str(limits['dont_do']).strip()}",
                    [user_node_id],
                )
            )
        if str(limits.get("how_to_talk") or "").strip():
            written.append(
                self._put_field(
                    "user_profile",
                    FIELD_PREFIX["how_to_talk"],
                    f"{FIELD_PREFIX['how_to_talk']}{str(limits['how_to_talk']).strip()}",
                    [user_node_id],
                )
            )

        for pref in preferences:
            kind = str(pref.get("kind") or "").strip()
            value = str(pref.get("value") or "").strip()
            if not kind or not value:
                continue
            label = PREFERENCE_LABELS.get(kind, kind)
            scope = pref.get("scope") or {}
            if str(scope.get("type") or "global") == "topic" and scope.get("topic_title"):
                topic_title = str(scope["topic_title"]).strip()
                node_ids = [self._topic_id(topic_title)]
                prefix = f"{PREFERENCE_PREFIX}{label}·仅{topic_title}）"
            else:
                node_ids = [user_node_id]
                prefix = f"{PREFERENCE_PREFIX}{label}）"
            written.append(
                self._put_field("user_profile", prefix, f"{prefix}：{value}", node_ids)
            )

        topics: list[str] = []
        for goal in goals:
            # M03：目标是多值字段，每条一个稳定身份（goal:<sha1(内容)>），
            # upsert 语义 —— 新目标不会撤销其他目标，重复提交也不增项。
            written.append(
                self._put_field(
                    "goal",
                    GOAL_PREFIX,
                    f"{GOAL_PREFIX}{goal}",
                    [user_node_id],
                    field_key=goal_field_key(goal),
                    multi_value=True,
                )
            )
            topics.append(self._topic_id(goal))

        # 追问答案：问题与答案同时保留在正文里（知识页「用户画像」直接可读）。
        # prefix 带上问题，旧行没有 field_key 时也只会匹配同一道题，不会误伤别题。
        for question, answer in followups:
            prefix = f"{FOLLOWUP_PREFIX}{question}"
            written.append(
                self._put_field(
                    "user_profile",
                    prefix,
                    f"{prefix}\n回答：{answer}",
                    [user_node_id],
                    field_key=followup_field_key(question),
                    followup_question=question,
                    followup_answer=answer,
                )
            )

        pending: list[dict] = []
        for item in inferred:
            content = str(item.get("content") or "").strip()
            if not content:
                continue
            pending.append(
                self._put_pending(
                    category=str(item.get("category") or "user_profile"),
                    content=content,
                    node_ids=[user_node_id],
                    reason=str(item.get("reason") or ""),
                )
            )

        self_card_id = self._ensure_self_card(name, background)
        self.settings.set(NAME_KEY, name)
        return {
            "name": name,
            "self_card_id": self_card_id,
            "written": [item for item in written if item],
            "pending": pending,
            "topics": topics,
        }

    def _topic_id(self, title: str) -> str:
        nodes = NodeService(self.conn)
        for topic in nodes.list_topics():
            if topic.name == title:
                return topic.id
        return nodes.create_topic(title).id

    def _put_field(
        self,
        category: str,
        prefix: str,
        content: str,
        node_ids: list[str],
        *,
        ended: bool = False,
        field_key: str | None = None,
        multi_value: bool = False,
        followup_question: str | None = None,
        followup_answer: str | None = None,
    ) -> dict:
        """写一条字段知识：同一「身份」的旧条目被取代（内容一样就复用）。

        - `field_key` 是这一项的身份（例如「偏好（详略）」「目标：<sha1>」），
          所以不同维度、不同适用范围、**不同目标**互不覆盖；
        - `multi_value=True`（目标）只做 upsert：不撤销其他目标，
          旧目标仍留在版本链/历史里，可查可管理；
        - `multi_value=False`（称呼/背景/单值偏好）保持替换语义：新版本取代
          同身份的旧版本，旧行保留在链上（不删除、可追历史）；
        - 旧行没有 `field_key` 时退回前缀匹配，并顺手补上身份（兼容已有数据）；
        - 「已结束」标记只在本次显式要求时添加，**不会**被重复提交清掉。
        - 追问路径（传 followup_answer）按 **field_key + 当前正文里的答案** 复用：
          问题标点/全半角/空格变化但答案相同 → 原 ID、版本数不变；答案变化才创建
          新版本。比较以知识**当前生效正文**为准（知识页改过答案后 provenance 可能
          是旧值）；正文无法可靠识别答案时按「不同答」处理，不沿用过期元数据。
          这条比较只在追问路径启用，其他字段仍按整段正文比较。
        """
        identity = field_key or prefix
        knowledge = KnowledgeService(self.conn)
        active = [
            item
            for item in knowledge.list_items(category=category)
            if item.state.value == "active"
        ]
        if followup_answer is not None and followup_question is not None:
            # 兼容本分支上一版用「折叠空白」算出的 field_key；旧记录还可能没有
            # followup_question，只能从正文取原问题，再按新口径比较一次。
            allowed = {identity, legacy_followup_field_key(followup_question)}
            current_question = normalize_question(followup_question)
            same = []
            for item in active:
                stored_key = str((item.provenance or {}).get("field_key") or "")
                stored_question = _followup_question_of(item)
                same_question = (
                    stored_question is not None
                    and normalize_question(stored_question) == current_question
                )
                if (
                    stored_key in allowed
                    or same_question
                    or (not stored_key and item.content.startswith(prefix))
                ):
                    same.append(item)
        else:
            same = [item for item in active if _same_field(item, prefix, identity)]
        if followup_answer is not None:
            # 以**当前生效正文**为准比较答案：知识页改过答案后 provenance 可能是旧的，
            # 那一版正文里的答案才是用户现在认可的答案。
            target = next(
                (
                    item
                    for item in same
                    if (_followup_answer_of(item, followup_question) or "").strip()
                    == followup_answer.strip()
                ),
                None,
            )
        else:
            target = next((item for item in same if item.content == content), None)
        created = False
        superseded: str | None = None
        if target is None:
            # 多值字段：绝不取代别的目标；单值字段：取代同身份旧条目
            supersedes = None if multi_value else (same[0].id if same else None)
            superseded = supersedes
            provenance = {"source": "onboarding", "field_key": identity}
            if followup_question is not None:
                provenance["followup_question"] = followup_question
            if followup_answer is not None:
                provenance["followup_answer"] = followup_answer
            new_item = knowledge.create(
                category=category,
                content=content,
                node_ids=node_ids,
                provenance=provenance,
                supersedes_id=supersedes,
            )
            knowledge.submit(new_item.id)
            knowledge.verify(new_item.id, verified_by="user")
            target = knowledge.activate(new_item.id)
            created = True
        else:
            if (target.provenance or {}).get("field_key") != identity:
                _backfill_field_key(self.conn, target.id, identity)
            if followup_answer is not None and followup_question is not None:
                _backfill_followup_provenance(
                    self.conn, target.id, followup_question, followup_answer
                )
        if ended and target is not None and not (target.provenance or {}).get("ended_at"):
            target = knowledge.mark_ended(target.id, reason="onboarding")
        return {
            "id": target.id if target else None,
            "content": content,
            "node_ids": list(node_ids),
            "field": identity,
            "state": target.state.value if target else None,
            "created": created,
            "reused": not created,
            "superseded": superseded,
        }

    def _put_pending(
        self, *, category: str, content: str, node_ids: list[str], reason: str
    ) -> dict:
        """模型推测出来的内容：停在待确认，不参与回答。"""
        from agent.knowledge.lifecycle import CATEGORIES

        safe_category = category if category in CATEGORIES else "general_fact"
        knowledge = KnowledgeService(self.conn)
        existing = [
            item
            for item in knowledge.list_items(category=safe_category)
            if item.content == content and item.state.value == "pending_review"
        ]
        if existing:
            return {"id": existing[0].id, "content": content, "state": "pending_review"}
        created = knowledge.create(
            category=safe_category,
            content=content,
            node_ids=node_ids,
            provenance={"source": "onboarding", "inferred": True, "reason": reason},
        )
        knowledge.submit(created.id)
        return {"id": created.id, "content": content, "state": "pending_review"}

    def _ensure_self_card(self, name: str, summary: str) -> str:
        """始终只有一份「你」：改名时把信息带过去，旧名字记成曾用名。"""
        cards = EntityCardService(self.conn)
        card_id = self.settings.get(SELF_CARD_KEY)
        card = cards.get(card_id) if card_id else None
        if card is None:
            card = cards.find_by_name(name)
        if card is None:
            created = cards.upsert(
                EntityCardCandidate(name=name, kind="person", summary=summary),
                # 引导表单里用户自己填的称呼/背景：标成 user 来源，
                # 免得后续普通提炼把它当成模型候选覆盖掉（M04）。
                source=SOURCE_USER,
            )
            self.settings.set(SELF_CARD_KEY, created.id)
            return created.id

        aliases = list(card.aliases)
        if card.name != name and card.name not in aliases:
            aliases.append(card.name)
        # 以前从对话里学到的别的称呼：并进这一张，不做第二份「你」
        for other in cards.list_active():
            if other.id == card.id:
                continue
            if other.name in {card.name, name} or other.name in aliases:
                if other.name not in aliases:
                    aliases.append(other.name)
                cards.revoke(other.id)
        if card.name != name:
            cards.rename(card.id, name, aliases=aliases)
        elif aliases != card.aliases:
            cards.revise(card.id, aliases=aliases)
        if summary:
            cards.revise(card.id, summary=summary)
        self.settings.set(SELF_CARD_KEY, card.id)
        return card.id
