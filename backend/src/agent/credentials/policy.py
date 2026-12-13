"""Authorization policy (scheme C) and credential snapshots.

Resolution:
1. candidate keys: 状态 active、启用中、**通过过验证**、用途标签与 required_tags
   有交集、预算没用完；
2. ordering: 用户显式设的默认项优先 → `main-loop` 标签优先 → 预算余额降序 →
   key_id 稳定排序。

这三条都是安全语义，不是偏好：

- 主 Agent Loop 以前会优先选中「非 main-loop」标签的凭据（例如一个打 `vision`
  标签的 Key），于是专项凭据被主循环悄悄拿去用；现在主循环优先 `main-loop`，
  其它用途（chat/code/vision/research）只在没有 main-loop 可用时才回落；
- 显式默认项只影响**同一批合法候选之间**的先后：它不能绕过停用、撤销、预算、
  用途标签和验证状态 —— 「设为默认」永远只是排序，不是授权；
- 新建但没通过验证的凭据不进这里：用户可以重试验证，但不会在验证通过之前被
  任何任务自动拿去用。
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from agent.credentials.store import USABLE_VERIFY_STATES, CredentialStore

if TYPE_CHECKING:  # pragma: no cover - 只为类型标注，运行期不导入（避免循环）
    from agent.credentials.usage import RequestAccounting

PRESET_TAGS = [
    "main-loop",
    "subagent",
    "vision",
    "video",
    "audio",
    "research",
    "embedding",
]

#: 主对话（以及「与主对话同一调用路径」的用途）落到政策回退时的候选标签。
#:
#: 定义在 policy 里而不是 services/app.py：用途解析（services/usage_target.py）与
#: 主循环解析必须用**同一批**候选，各写一份就会出现「主对话能用、通用对话不能用」
#: 这种只有在某个标签缺失时才暴露的偏差。services/app.py 仍然导出同名常量，供
#: 既有导入点（onboarding / 测试）继续使用。
MAIN_LOOP_USAGE_TAGS = ["main-loop", "chat", "code", "vision", "research"]


class BudgetExhausted(RuntimeError):
    """这条凭据的累计用量上限已经用完：不再发新的模型请求。

    「没有上限」是另一回事：那种情况不抛，见 :func:`remaining_budget`。
    """

    def __init__(self, key_id: str, remaining: float = 0.0) -> None:
        super().__init__(f"凭据 {key_id} 的用量上限已耗尽（剩余 {remaining:.0f}）")
        self.key_id = key_id
        self.remaining = remaining


# -- 自动候选筛选的排除原因（#16）--------------------------------------------
#
# 为什么要有这一段：`resolve()` 以前把被拦下的候选直接 `continue` 掉，调用方只
# 能看到「一个候选都没有」，于是把「唯一一条连接额度用完 / 已撤销 / 已停用」
# 一律说成「还没有配置凭据」。同一个筛选过程必须把**为什么被排除**一起带出来。
#
# 原因码与运行时 `services/usage_target.py` 的 REASON_* 是同一组字面值（那边会
# 逐项对齐），本模块不 import services（services 依赖本模块）。
EXCLUDE_CREDENTIAL_REVOKED = "credential_revoked"
EXCLUDE_CREDENTIAL_EXPIRED = "credential_expired"
EXCLUDE_CREDENTIAL_DISABLED = "credential_disabled"
EXCLUDE_CREDENTIAL_UNVERIFIED = "credential_unverified"
EXCLUDE_BUDGET_EXHAUSTED = "budget_exhausted"
EXCLUDE_NO_CANDIDATE = "no_credential"


@dataclass(frozen=True)
class CredentialExclusion:
    """一条「有对应用途标签、但被自动选择拦下」的凭据与真实原因。

    `stage` 是被拦下的检查步骤序号（状态 0 → 启用 1 → 验证 2 → 预算 3）：
    数字越大 = 越接近可用。多个候选被不同原因排除时，界面要说的是**最接近
    可用**的那条原因（例如「一条已撤销 + 一条额度用完」里，额度用完才是用户
    真正需要处理的那一条）。
    """

    key_id: str
    reason_code: str
    message: str
    stage: int


def nearest_exclusion(
    exclusions: list[CredentialExclusion] | tuple[CredentialExclusion, ...],
) -> CredentialExclusion | None:
    """最接近可用的那条排除理由；同一 stage 内按 key_id 稳定（不随查询顺序抖动）。"""
    rows = list(exclusions or [])
    if not rows:
        return None
    return sorted(rows, key=lambda item: (-item.stage, item.key_id))[0]


def remaining_budget(store: Any, key_id: str) -> float | None:
    """这条凭据还剩多少累计用量额度。

    * ``None`` = **没有设置上限**（无预算），不是「耗尽」；
    * ``<= 0`` = 已耗尽；
    * ``> 0`` = 还能发请求。

    拿不到账本（凭据不存在 / 读失败）同样返回 None —— 不把「查不到」当成耗尽。
    """
    reader = getattr(store, "budget_left", None)
    if not callable(reader):
        return None
    try:
        left = reader(key_id)
    except Exception:  # noqa: BLE001 - 账本读失败不得变成「请求失败」
        return None
    if left is None:
        return None
    try:
        return float(left)
    except (TypeError, ValueError):
        return None


def ensure_budget_available(store: Any, key_id: str) -> float | None:
    """实际请求前核对累计用量；已耗尽抛 :class:`BudgetExhausted`。

    返回剩余额度（``None`` 表示没有上限）。主循环、子任务、维护、后台提炼与
    内部重试共用这一处判断，不各自实现一套。
    """
    left = remaining_budget(store, key_id)
    if left is not None and left <= 0:
        raise BudgetExhausted(key_id, left)
    return left


@dataclass(frozen=True)
class CredentialRef:
    key_id: str
    version: int
    endpoint: str | None
    default_model: str | None
    tags: tuple[str, ...]
    budget_left: float | None
    is_default: bool = False
    verify_state: str = "legacy"


@dataclass
class Snapshot:
    """A frozen set of resolved credentials for one task/turn."""

    requestor: str
    required_tags: tuple[str, ...]
    refs: list[CredentialRef]
    created_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())

    def by_tag(self, tag: str) -> CredentialRef | None:
        for ref in self.refs:
            if tag in ref.tags:
                return ref
        return None

    def env(self, secrets: dict[str, str]) -> dict[str, str]:
        """Environment-variable injection map (never part of prompts)."""
        env: dict[str, str] = {}
        for ref in self.refs:
            secret = secrets.get(ref.key_id)
            if secret is not None:
                env[f"QIO_KEY_{ref.key_id.upper().replace('-', '_')}"] = secret
        return env


class CredentialPolicy:
    def __init__(
        self, store: CredentialStore, *, register_default_accounting: bool = True
    ) -> None:
        self.store = store
        # 进程内默认凭据库：真实 adapter 在**每次实际请求**上自动归因（见
        # credentials/usage.py）。弱引用，不会把应用/测试的临时库钉住不放。
        #
        # A06（适配器必须显式绑定所属账本）：这里登记的只是**兼容兜底**，不是
        # 归属依据 —— 同一进程里每建一个 AppContext 都会把全局默认库指向自己
        # 那份账本（后建覆盖先建）。真实归属由**建 adapter 的上下文**用
        # ``bind_request_accounting(adapter, self.credentials)`` 显式钉死
        # （接线点：services/app.py::_create_adapter），显式绑定永远优先，所以
        # 「别的上下文后来登记默认库」不会改变已有归属，也不会让别的上下文替你
        # 花额度。``register_default_accounting=False`` 供「同进程里的次要上下文」
        # 使用：它照样按自己的账本做预算与归属，只是不去抢占进程级兜底登记。
        if register_default_accounting:
            from agent.credentials.usage import set_default_accounting_store

            set_default_accounting_store(store)

    def bind_accounting(
        self, adapter: Any, key_id: str | None = None
    ) -> "RequestAccounting | None":
        """把这条 adapter 的每次实际请求显式绑到**本策略的**账本上（A06）。

        这是给「建 adapter 的地方」用的一行接线：绑定后
        ``request_accounting(adapter)`` 必定返回本上下文的账本，不受全局默认库
        被别的上下文覆盖影响；已经显式绑定过的 adapter 保持原归属（不会被改写）。
        归因不了时返回 None。
        """
        from agent.credentials.usage import bind_request_accounting

        return bind_request_accounting(adapter, self.store, key_id)

    def resolve(
        self, requestor: str, required_tags: list[str], limit: int | None = None
    ) -> list[CredentialRef]:
        """自动选择：与 :meth:`resolve_with_exclusions` 同一套判断，只返回可用项。"""
        candidates, _exclusions = self.resolve_with_exclusions(
            requestor, required_tags, limit=limit
        )
        return candidates

    def resolve_with_exclusions(
        self, requestor: str, required_tags: list[str], limit: int | None = None
    ) -> tuple[list[CredentialRef], list[CredentialExclusion]]:
        """自动选择，并带回**每个被排除候选的真实原因**（#16）。

        筛选条件与顺序就是 :meth:`resolve` 原本的顺序（状态 → 启用 → 验证 → 预算），
        唯一的区别是被排除时不静默丢弃，而是记下 (reason_code, message, stage)。
        返回的候选列表与 resolve() 完全一致。
        """
        required = set(required_tags)
        candidates: list[CredentialRef] = []
        exclusions: list[CredentialExclusion] = []
        for meta in self.store.list_credentials():
            if not (set(meta["tags"]) & required):
                continue
            key_id = str(meta.get("id") or "")
            status = str(meta.get("status") or "")
            if status != "active":
                exclusions.append(
                    CredentialExclusion(
                        key_id=key_id,
                        reason_code=(
                            EXCLUDE_CREDENTIAL_EXPIRED
                            if status == "expired"
                            else EXCLUDE_CREDENTIAL_REVOKED
                        ),
                        message=f"凭据 {key_id} 当前状态是 {status or '未知'}（已撤销 / 过期 / 未激活）",
                        stage=0,
                    )
                )
                continue
            if not meta.get("enabled", 1):
                exclusions.append(
                    CredentialExclusion(
                        key_id=key_id,
                        reason_code=EXCLUDE_CREDENTIAL_DISABLED,
                        message=f"凭据 {key_id} 已停用",
                        stage=1,
                    )
                )
                continue
            verify_state = str(meta.get("verify_state") or "unverified")
            if verify_state not in USABLE_VERIFY_STATES:
                exclusions.append(
                    CredentialExclusion(
                        key_id=key_id,
                        reason_code=EXCLUDE_CREDENTIAL_UNVERIFIED,
                        message=f"凭据 {key_id} 还没有通过验证（{verify_state}）",
                        stage=2,
                    )
                )
                continue
            # 预算口径只有一处：remaining_budget（None = 没有上限，不是耗尽）。
            budget_left = remaining_budget(self.store, key_id)
            if budget_left is not None and budget_left <= 0:
                exclusions.append(
                    CredentialExclusion(
                        key_id=key_id,
                        reason_code=EXCLUDE_BUDGET_EXHAUSTED,
                        message=f"凭据 {key_id} 的累计用量上限已耗尽",
                        stage=3,
                    )
                )
                continue
            candidates.append(
                CredentialRef(
                    key_id=key_id,
                    version=meta["version"],
                    endpoint=meta.get("endpoint"),
                    default_model=meta.get("default_model"),
                    tags=tuple(meta["tags"]),
                    budget_left=budget_left,
                    is_default=bool(meta.get("is_default")),
                    verify_state=verify_state,
                )
            )
        # 显式默认项优先，其次 main-loop，其余按预算余额降序，最后按 key_id 保证稳定。
        candidates.sort(
            key=lambda r: (
                0 if r.is_default else 1,
                0 if "main-loop" in r.tags else 1,
                -(r.budget_left if r.budget_left is not None else float("inf")),
                r.key_id,
            )
        )
        if limit is not None:
            candidates = candidates[:limit]
        return candidates, exclusions
    def snapshot(self, requestor: str, required_tags: list[str]) -> Snapshot:
        refs = self.resolve(requestor, required_tags)
        return Snapshot(
            requestor=requestor,
            required_tags=tuple(required_tags),
            refs=refs,
        )
