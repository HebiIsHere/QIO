<!--
历史归档 A10 — log-2026-10-09-to-10-11-main-integrations.md
本文件是历史开发记录，不是现行状态或指令。原文迁自基线 docs/status.md 第 3658–4303 行（LF 规范化）。
只新增本说明与显式 HTML 锚点；原始正文未改写、未重排、未删减。旧命令/旧分工/旧约束/旧状态只适用对应时期。
A01 唯一例外：原文以 docs/ 为基准的 performance/... 相对链接（9 个原始行、18 个链接、14 个不同目标），迁移后前缀改为 ../../performance/... 以恢复原目标；逐条记录见 README 链接修正表。
-->
> **历史资料，不是现行状态或指令。** 本文件是历史开发记录，原文迁自基线 `docs/status.md` 的连续行范围；旧命令、旧分工、旧约束、旧状态只适用对应时期，不代表当前实现、当前待办或现行规则。现行状态见 [当前实现](../features.md)、[当前限制](../limitations.md) 与 [历史索引](README.md)。

<a id="log-main-reliability-memory-budget-20261009"></a>

## 本轮变更：main 可靠性、记忆一致性与预算记账（2026-10-09）

本轮在 `origin/main`（`6e073e9`）上修 20 项功能正确性 / 数据完整性 / 任务恢复 / 资源使用 /
用量统计 / 交互问题。**不做网络安全审查**，也不扩到提示词以外的问题。
代码 + 测试 + 独立验证都在仓库里；分支 `fix/main-reliability-memory-20261009-r2`。

<a id="h3-3664"></a>

### 一、实例归属与可靠恢复（R01 / R04 / R05 / R06 / M06）

- **实例归属（R01）**：新增 `backend/src/agent/storage/instance_registry.py` 与迁移 **29**
  （新增 `instances`、`record_owners`，并给 `turn_journal` / `derived_tasks` /
  `pending_approvals` 补归属列）。存活判据是**四态**而不是单一阈值：
  显式退出 → 死；心跳新鲜 → 活；心跳过期**且** pid 不存在 → 死；其余 → 未知。
  **未知一律不改状态**，只在后续维护里重新判定；没有归属的旧记录保守保留并计入待处理。
  第二个实例启动不再把活跃实例的运行中任务、待确认事项、派生任务标成中断。
  Windows 上存活探测用 `OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION)` 只读查询，
  不用 `os.kill(pid, 0)`（实测会带崩解释器）。
- **可靠接受（R04）**：`core/turn.py` 的受理顺序固定为 **先持久化、再派发**；
  台账写失败抛 `JournalWriteError`，`POST /api/turns` 返回 503
  （`{ok:false, accepted:false}`），不入内存队列、不发 `TURN_START`。
  提交之后、派发之前退出的窗口由恢复清单覆盖（记录可见，但不自动执行）。
- **重发关联（R06）**：`claim_for_resend` 在一个事务里完成「老记录 recovered_by/at +
  新记录 + 关联」；并发或重复重发只有一个后继生效；`orphaned_claims()` 列出
  recovered_at 非空但 recovered_by 为空的遗留抢占，`repair_orphan()` 让它重新可重发
  （孤立即记录不再被永久隐藏），出口在 `/api/runtime/state.orphaned_turns`。
- **派生任务恢复（R05）**：`derived_tasks` 用 `owner_instance_id` + `claim_generation`
  做双校验；`recover_stale()` 只回收**确认已退出**实例的任务，未知保留；
  `claim_due` 每次调用都顺带核对一次超期 running 任务（恢复不再只在启动跑一次）；
  完成 / 失败 / 释放都带 `expected_generation`，迟到结果被丢弃。
- **关闭顺序（M06）**：新增 `backend/src/agent/services/background.py`；派生工作统一登记
  在 `app.background`，`aclose` 先 `background.shutdown()`（拒绝新建 → 有界等待 → 取消 →
  确认结束），再停维护 / turn / 独立任务 / 重活，最后关适配器；数据库仍由 lifespan 最后关。
  未结束的派生任务被放回队列（可恢复），关闭过程不会留下永久 running。

<a id="h3-3691"></a>

### 二、知识一致性（R02 / R03 / M02 / M03）

- **版本链唯一当前版本（R02）**：`knowledge/lifecycle.py` 以 `chain_id` / `version` /
  `supersedes_id` 定义链身份；`revise_atomic` / `deactivate_atomic` 在单事务里
  「核对目标仍是当前版本 → 撤销旧行 → 插入并激活新行 → 写关联」，版本不符抛
  `VersionConflict`（HTTP 409，带 current_id / current_version）。迁移 29 只加列**不回填**，
  所以 `chain_of` 会把 `chain_id` 为空的历史行按 supersedes 派生链一并纳入——
  否则同链的第二个 active 会看不见，R02 形同虚设。
  已有同链多 active 的历史冲突用只读 `list_duplicate_active_chains()` 暴露（保留原文与历史）。
- **原子替换（R03）**：撤销与激活在同一事务边界内；注入一次激活写失败后旧版本仍 active、
  有效版本数不为零，解除失败后正常纠正只有新版本生效。
- **范围归属（M02）**：新增 `knowledge/scope.py`；`node_ids` 为空不再等于全局——
  默认表单新建的知识挂到**用户全局节点**并真正进入全局注入路径；范围以真实节点归属为准
  （`topic_id` 只是兼容字段）。旧无归属条目保持 active 但标 `unresolved`
  （管理界面可见可改），不一律改成全局。
- **多目标（M03）**：`services/onboarding.py` 用 `goal:<sha1(内容)>` 作为每个目标的稳定身份，
  多值字段 upsert、不覆盖其他目标；单值字段（称呼 / 背景 / 单值偏好）保持替换语义；
  重复提交幂等；结果清单按实际生效结果生成。

<a id="h3-3710"></a>

### 三、实体与人工纠正（M04 / M05）

- **部分候选不删未提及项（M04）**：`entities/cards.py` 区分「用户明确整张修订」
  （`source="user"`）与「模型部分候选」（默认 `source="auto"`，按字段合并）。
  `entity_cards.field_meta` 记录各字段来源 / 修订版本 / 用户删除墓碑与冲突候选；
  迟到候选在**提交时**再次核对修订版本，冲突时保留人工值并把候选登记为可管理项；
  别名、摘要、类型、属性共用同一套冲突规则。引导表单里用户自己填的称呼 / 背景也标成
  user 来源，不会被后续普通提炼覆盖。
- **实体提炼独立任务（M05）**：实体提炼登记成独立的 `entities` 派生任务（带内容版本、
  尝试次数、可读失败原因、幂等身份），失败只重试实体、不回退已成功的摘要；
  实体只依赖原文，摘要失败时实体仍能产出（基线已有行为，本轮未倒退）；
  历史「摘要已完成、实体缺失」用有边界的补派策略（不覆盖人工修订、不重复建卡）。

<a id="h3-3723"></a>

### 四、模型调用：取消、预算与记账（M07 / M09 / M10 / C01）

- **外层取消回收内层请求（M07）**：`core/loop.py::_await_completion` 在正常完成、
  用户停止、外层 `Task.cancel`、关闭、请求异常五条路径上都显式管理 request 与 waiter；
  外层取消时先取消**并等待**内层请求清理，再继续传播取消，不广泛吞 `CancelledError`。
- **用量耗尽后不再发新请求（M09）**：`credentials/policy.py` 提供
  `remaining_budget`（`None` = 无上限）与 `ensure_budget_available`（耗尽抛
  `BudgetExhausted`）；三个适配器在**每次实际请求**（含内部解析重试）紧邻发送前核对，
  主循环 / 子任务 / 维护 / 后台提炼共用同一规则；耗尽只给简短真实原因，不静默换配置。
- **每次实际请求记一次（M10）**：`credentials/usage.py` 的 `record_request_usage(...)`
  是唯一入账入口（含适配器内部重试的每次响应）；失败但已知用量照记，无用量失败标
  `incomplete` 且不造数；循环内的旧回调按 sink 身份判断，消除双记，展示统计不漏记。
- **文本兼容模式的工具结果（C01）**：`adapters/text.py::_to_text_messages` 把工具请求与
  工具结果转成合法的普通文本消息（带工具名、参数、结果与 call_id 关联），
  不再下发「`role=tool` 但没有 `tool_call_id`」的非法消息，也不靠丢掉工具结果来让请求合法。

<a id="h3-3739"></a>

### 五、导航、设置、更新与完整恢复（M01 / M08 / M11 / M12）

- **明确起点替换未提交的选择（M01）**：明确「进入最新位置」或选择当前开放片段时，
  原子取消 / 替换旧的待接续选择（复用既有取消接口）；单纯浏览不改变起点；
  受理消息时捕获并核对选择与起点的稳定身份，已受理的排队消息不被后续导航改向。
- **设置先全量校验再原子保存（M08）**：新增 `backend/src/agent/services/settings_service.py`
  （校验 → 单事务提交 → 再应用运行时），`api/server.py` 的 memory / loop / maintenance /
  tool history / search 五个设置端点与 computer 端点全部改走它；校验失败返回 400、
  写库失败返回 500，两种情况数据库与运行时都保持整套旧值；工具历史的清理只在提交成功后执行。
- **更新资源在所有出口释放（M11）**：`frontend/src/services/updater.ts` 对取得的 Update
  在信息提取结束、版本不匹配、下载失败、停止后端失败、安装失败等出口明确释放，
  一次性关闭、释放异常不掩盖原始失败，仍保持「用户点击才下载 / 安装」。
- **所有连接入口统一恢复（M12）**：新增 `frontend/src/stores/restore.ts` 作为唯一恢复入口
  （单飞 + 代次 + 同步期间缓冲事件 + 快照后按序补事件），首次连接、刷新、重连、RESYNC
  共用；快照覆盖队列、待确认事项、独立任务、工具事实、过程说明、中断事项与未完成用户消息；
  旧代次 / 旧实例的结果被丢弃；缓冲有上限（`RESYNC_BUFFER_LIMIT`），溢出时登记「需要重新同步」，
  不静默丢事件还宣称同步成功。

<a id="h3-3757"></a>

### 六、冷归档按消息身份还原（L01）

- `backend/src/agent/storage/archive.py` 的归档记录写入稳定消息身份
  （`_archived_message_id`），`restore_message_content` 只返回身份匹配的那一条；
  目标缺失 / 归档损坏 / 旧格式无法确定目标都返回明确的「不可靠还原」，不再把第一条当答案；
  写入改成「先写完整暂存文件并原子发布 → 再在一个事务里登记 DB 引用」，
  任一步失败都回滚并删掉刚发布的归档，不留「DB 说已归档、归档里却没有」的假成功记录。
  冷归档**当前没有接入主要运行流程**，本轮只修既有模块，没有顺手接进生产路径。

<a id="h3-3766"></a>

### 七、本轮实测（命令与结果）

- 后端：`cd backend; uv run --frozen pytest` 全绿（exit 0）。
- 前端：`cd frontend; npm test` 全绿（exit 0）；`npx vue-tsc --noEmit` 通过。
- 运行时 / 预算 / 用法相关改动：`uv run --frozen python -m agent.eval.run` 与同环境基线
  逐项指标一致（评测输出见独立验证组留存的原始日志）。
- 独立验证：`scripts/rm-verify/run_all.ps1` 一键跑「基线 vs 集成后」对照，
  基线反例与修复后结果的原始输出都落在 `scripts/rm-verify/output/`。
- 文档一致性：`python scripts/check_docs.py` 通过。

<a id="h3-3776"></a>

### 八、数据迁移与历史状态处理

- schema 只**追加**迁移（本轮为迁移 **29**），不改历史迁移；重复启动不会重复修复。
  **号段为什么是 29 而不是 26**：`apply_migrations` 是「`target <=` 已记录版本就整条跳过」，
  而基线 `main`（`6e073e9`）自己停在 25，同基线的其它修复分支（附件发送 / 进程审计 /
  统一进程流）已经用掉了 26 / 27 / 28。最初写 26 时，任何被那些分支碰过的存量库
  （例如长期数据目录）都已经记着 26，本轮迁移被整段跳过 → `instances` 表不存在
  → 后端在 `AppContext.__init__` 抛 `no such table: instances` 起不来。
  取 29（已知最大号 + 1）后，无论那些分支先合还是后合，这条迁移对任何存量库都必然生效；
  受控回归见 `backend/tests/test_rm_lead_migration_discipline.py`（构造「版本已到 28、
  缺本轮对象」的历史样例，迁移后对象齐全、存量数据不丢、重复跑幂等），
  并用长期数据目录的副本实测后端从「起不来」变为 `backend_ready=True`、版本推进到 29。
- 历史无归属的 turn / 审批 / 派生任务：保守保留原状态并计入待处理，不自动标中断。
- 历史同链多个 active：只读列出、保留原文与历史，新写入由条件校验保证不再产生重复。
- 历史无归属知识：保持 active 但标 `unresolved`，等用户在管理界面确认，不擅自改成全局。
- 冷归档旧格式：无法确定目标时明确报「不可靠还原」，不做兜底猜测。

<a id="h3-3793"></a>

### 九、仍然存在的限制（诚实边界）

- 实例存的存活判定依赖心跳 + pid 探测：心跳新鲜时不看 pid（避免误判），
  因此「进程刚被杀、心跳还没过期」这一段仍会被判成存活——恢复会推迟到心跳过期，不会误中断。
- R05 的「另一活实例的任务不被抢」有受控用例覆盖；**真实多实例并发**没有在本机复现。（桌面壳自 2026-11-16 起全机单实例；此处的多实例指历史/后端恢复语义。）
- `repair_orphan` 只有库层与只读出口，没有新增 HTTP 修复端点（未在本轮授权范围内定权限语义）。
- 文本兼容模式只做了**本地严格请求结构校验**，没有对任何真实厂商端点做前后对照，
  因此不对「所有厂商原先都失败」下结论。
- 用量记账以「每次实际请求一次」为准；单次请求最终消耗无法预先精确知道，
  所以只保证「已确认耗尽后不再发新请求」，不声称零误差账单预测。
- 前端界面只跑了单元 / 组件测试与类型检查；真实浏览器的窄窗口、滚动、代码块溢出
  仍未在本轮逐项截图复核。

---

<a id="log-history-data-recovery-source-protection-close-20261010"></a>

## 本轮变更：历史数据可恢复、来源保护与关闭真实性（2026-10-10）

本轮在**已合入可靠性修复的 main**（`da0436b`）上修 A01–A06、B01–B02 共 8 项。
主题是「升级前留下的历史数据」与「关闭 / 记账的真实性」。只做功能正确性、历史数据、恢复、
长期信息的用户控制、生命周期、资源释放、预算与记账归属、界面接线；**不涉及网络安全，
不改认证 / 授权 / 隔离 / 安全策略**。

<a id="h3-3815"></a>

### 一、历史无归属的消息终于可操作（A01）

- **缺陷**：升级前的用户消息没有实例归属、状态停在 `queued`。启动恢复按契约保守保留
  （unknown 不改状态），但收件箱只认 `interrupted`、`resend` 只认可重发状态 ——
  这条消息**既不可见也不能继续**，永久卡死。
- **修法**：新增 `backend/src/agent/services/recovery.py`（`RecoveryInbox`）与
  `backend/src/agent/api/recovery_routes.py`，把「可恢复记录」做成**一套规则**，
  同时覆盖确认中断、孤立抢占、历史无归属、归属判不出来、以及卡住的派生任务；
  六种状态分开表达（`ready` / `orphaned_claim` / `legacy_unowned` / `owner_unknown` /
  `derived_stale` / `derived_legacy`），**unknown 绝不批量改成死或中断**。
- **继续的语义**：`queued` / `running` 的开放行先做**接管**——`BEGIN IMMEDIATE` +
  条件 `UPDATE ... WHERE owner_instance_id IS NULL`（只为「无归属」这一精确状态），
  命中 0 行就 409 且**一行不改**；接管之后**沿用既有可靠重发事务**
  （`TurnJournal.claim_for_resend`：老记录 + 新记录 + 关联同一事务），不另写一套派发。
  任何写入之前先检查派发通道，没有通道就 503 且一行不改（绝不假 200）。
- **忽略**：先接管再标记用户已知晓（`status='dismissed'` 终态），**不删除原文**；
  系统通知轮（`notify = 1`）永不进清单、永不可操作。
- **历史派生任务**：无归属的 `running` 派生任务进清单（`derived_legacy`）并可「重新排队」——
  条件更新 + `claim_generation + 1`，`attempts` / `last_error` 原样保留；
  归属者还活着或判不出来时拒绝（重排会让同一件事做两遍，代次只挡迟到写回）。
  已超期的无归属任务由启动恢复自动放回 `pending`（此时不需要用户操作），
  这条行为也被用例钉住，不会被误当成「永久卡住」。
- **界面**（`frontend/src/components/RecoveryInbox.vue`）：并入既有的「未完成事项」槽位
  （不另起页面），显示消息原文、原状态、**一句「为什么现在动不了」**与可用动作；
  详情默认收起；失败就地显示原因并可重试；被截断时如实显示「还有 N 条未显示」。

<a id="h3-3841"></a>

### 二、历史来源未知的实体值会被保护（A02）

- **缺陷**：迁移 29 只加列不回填。升级前用户明确改过的摘要 / 类型 / 属性，
  `field_meta` 是空的、`revision = 0`；自动候选把「来源为空」当成可以覆盖，
  于是**人工值被模型值改掉，而且没有登记任何候选**。
- **修法**：新增 `SOURCE_UNKNOWN`；判定规则是「卡上**已有非空值** + `field_meta` 没有它的来源记录」→
  来源未知，**按用户值保护**：自动候选不得覆盖，冲突进 `user_value` / `source_unknown` 候选。
  **不伪造** `source="user"`（来源就是未知，如实标记）；`aliases` / `summary` / `kind` /
  `attributes.<key>` 共用同一套规则；未提及的字段与属性一律保留；空缺仍可合理补充；
  `user_deleted` 墓碑与已归档卡片不被绕过；提交时仍按 `expected_revision` 做 CAS。
  这是**读写兼容**方案（读时判定），没有为它追加迁移、也没有写回历史标记。

<a id="h3-3853"></a>

### 三、冲突候选由用户真正管理（A04）

- **缺陷**：底层已经保存候选、序列化也返回，但**产品界面没有任何入口**，
  用户看不到、也采纳 / 丢弃不了。
- **修法**：新增 `backend/src/agent/entities/pending.py` 与
  `backend/src/agent/api/entity_pending_routes.py`（列表 / 采纳 / 丢弃），
  前端 `frontend/src/components/planet/EntityCandidates.vue` 并入 `EntityPanel`：
  当前值 / 候选值 / 一句话原因 / 「采纳」「丢弃」，默认收起，不新增弹窗与反复提示。
  - **采纳** = 本次用户的明确决定：写值 + `source="user"` + 新 revision + 移除该候选；
    `expected_revision` 不符 → 409 且零改动；归档卡 `adoptable=false` 并说明
    「该实体已归档；恢复实体是另一个动作」；不支持的候选类型不给「点了没效果」的按钮；
    重复点击幂等。
  - **丢弃** = 只解决这一个候选：不改实体内容值、不影响其他候选，幂等。
    注意：丢弃会**递增卡级 `revision`**——它是卡级 CAS 令牌（丢弃要落
    `field_meta.pending/resolved`），递增之后并发的「丢弃 / 采纳 / 自动提交」
    会以 409 暴露而不是静默覆盖。这条是本轮的**明确定稿**，回归用例按它断言
    （内容值一字不变 + 其它候选仍在 + 用丢弃前的 revision 采纳必须 409 且零改动）。

<a id="h3-3871"></a>

### 四、关闭结果必须反映真实后台状态（A05）

- **缺陷**：后台任务延迟响应取消时，`shutdown` 如实报了 `unfinished`，但 `aclose` 只打一条
  告警就继续 `mark_clean_exit()`、释放适配器；lifespan 随后无条件关数据库 ——
  结果既写了「干净退出」，又出现「关闭后写库」。
- **修法**：`BackgroundTasks.shutdown` 改为**两阶段有界**（等待 → 取消 → 取消确认窗口 →
  final grace → 如实回报），`ShutdownReport` 增加 `still_running` / `phases` / `detail`，
  并通过 `register(..., unit_finished=...)` 声明**底层执行单元**探针 ——
  「asyncio 句柄取消了」不再等于「执行单元结束了」。新增
  `backend/src/agent/services/lifecycle.py`（`CloseReport` / `close_decision` /
  `log_close_report` / `backend_stop_verdict`）。
- **接线**（`AppContext.aclose` + lifespan）：`aclose()` 返回 `CloseReport`；
  `close_decision` 是唯一口径 —— 不干净时**不写干净退出**、**不释放适配器**
  （残留协程还会用它们）、**不关数据库**。lifespan 只在报告干净时才关 DB。
  这样做的数据安全依据：**不关库等于让进程自然退出**，SQLite WAL 崩溃安全，
  而「谁还没结束」已经写在本实例的归属里 —— 下次启动按归属恢复；反过来，
  在残留执行单元还可能写库时先关库，才是真正会丢 / 会炸的路径。
- 「更新前停止后端」：前端 / Tauri 侧本来就要求真实 `verified`（不 verified 就放弃安装），
  无需改动；缺的是 `scripts/e2e_down.py` —— 它以前用「任一端口关闭就报 ok」且**早于真实确认**，
  现改为对该进程负责的端口做**有界轮询真实确认**，确认不了就如实说「未确认停止」。

<a id="h3-3892"></a>

### 五、适配器显式绑定所属账本（A06）

- **缺陷**（限定场景：**同一进程多个 `AppContext`**）：`CredentialPolicy.__init__` 会把
  自己的 store 登记成**进程级默认账本**，后创建的上下文覆盖前一个；适配器若没有显式绑定，
  首次**直接调用**（后台提炼、引导追问、内部重试）就会用最后登记的那个账本 ——
  A 的 0 预算没挡住，用量却记到 B 头上。
- **修法**：`bind_request_accounting(adapter, store, key_id=None)` 成为显式归属权威
  （已有显式绑定不得被后来上下文改写，缓存复用的 adapter 保持原绑定）；
  兜底结果**钉在 adapter 上**，保证「预算核对」与「用量写入」必然是同一个账本；
  新增 `clear_default_accounting_store`（只撤销「当前登记的正是它」那条）。
  Lead 在 `AppContext._create_adapter`（新建 adapter 的唯一路径）里加一行显式绑定。
- **边界**：独立进程之间不共享该全局变量，所以这不是「所有多开都失效」。

<a id="h3-3905"></a>

### 六、高版本存量库不会漏掉后补对象（B01）

- **缺陷**：迁移器按「`target <= 已记录版本` 就跳过」。用户先跑到 29，之后集成其它分支的
  新 26–28 迁移时，低编号条目**永远不会执行** —— 只看版本号看不出这件事。
- **修法**：`storage/schema.py` 追加**补偿迁移 30**（编号 > 29，纯幂等写法，不改 1–29 的含义）；
  `storage/migrate.py` 增加 `REQUIRED_OBJECTS`、`missing_objects()`（**按对象校验**：
  表 / 列 / 索引，不只看数字）与 `verify_required_objects()`（缺失就补偿，仍缺抛可读
  `SchemaIncompleteError`），并在 `apply_migrations()` 结束前调用。
  四种库状态各有断言：只到 25、25 + 其它分支形状的 26–28、**版本已到 29 但本轮对象缺失**、
  全新库；都要求对象齐全、版本推进、存量数据不丢、重复执行幂等。
- **诚实边界**：那三个 26–28 分支**没有**集成到本分支，它们自己的对象本轮无法补偿，
  该组合**未验证**；它们合并前必须把各自的迁移号抬到 **30 以上**，
  否则会被本轮的 30 整段跳过（与 B01 是同一个根因的不同方向）。
  `missing_objects` 是**按名字**校验，同名异形的对象判不出来。

<a id="h3-3920"></a>

### 七、POSIX 低 PID 不再套用 Windows 特殊 PID 规则（B02）

- **缺陷**：`_default_pid_alive` 在**平台判断之前**就 `pid <= 4 → None`，
  于是 POSIX 上合法的 PID 1/2/3/4 一律「判不出来」。
- **修法**：先分平台 —— 通用只拒 `pid <= 0`；Windows 保持 `<= 4 → None`（0/4 是内核伪 pid，
  查询不可靠）与只读 `OpenProcess` 探测；POSIX 的 1/2/3/4 **正常探测**
  （`ProcessLookupError → False`、`PermissionError → True`、其它 `OSError → None`）。
  用替身探测覆盖，**不结束任何真实进程**。

<a id="h3-3929"></a>

### 八、本轮实测（命令与结果）

- 后端：`cd backend; uv run --frozen pytest` 全绿（exit 0）。
- 前端：`cd frontend; npm test` 全绿；`npx vue-tsc --noEmit` 通过。
- 运行时 / 预算：`uv run --frozen python -m agent.eval.run` 与同环境基线对比。
- 界面：真实起后端 + Vite，截图核验恢复收件箱（首次连接 / 刷新 / 失败反馈 / 窄窗口）
  与候选管理区。
- `python scripts/check_docs.py` 通过。
- 独立验证：`scripts/fu-verify/run_all.ps1`（`-Label baseline|after`）给出前后对照，
  原始输出在 `scripts/fu-verify/output/`；其中四处「判据修正 / 设计裁定」在
  `scripts/fu-verify/README.md` 里逐条写明依据（不是放宽期望）。

<a id="h3-3941"></a>

### 九、仍然存在的限制（诚实边界）

- A01「继续」之后的真实模型执行：受控验收用记录型 runner 只断言「恰好一次有效执行」，
  真实链路一律 fake provider。
- A05 用同进程受控实例替代「真被 kill 的进程」；pid 复用与跨机 host 判定未覆盖；
  关闭的有界性前提是事件循环没有被**同步阻塞**（协程里的同步阻塞调用无法被 timeout 打断）。
- A06 的 Anthropic 能力探测会临时建一个没有 `key_id` 的 adapter，那次探测请求不入账
  （既有行为，本轮未改）。
- B01 的 26–28 分支组合未集成、未验证（见上）。
- 候选「保存失败」在后端没有独立契约面，前端用注入 500 覆盖。
---

<a id="log-attachments-send-boundary-20261010"></a>

## 本轮变更：附件与发送边界收口（2026-10-10）

在 `fix/process-attachment-audit-final-boundaries` 之上做的一轮边界收口。中心纪律只有一条：
**所有「异步结果回来后要改文件或改状态」的地方，都要在同一个有效串行边界内再核对一次当下事实，
过期操作一律不得覆盖更新的结果。**

<a id="h3-3959"></a>

### 一、后端附件的提交边界

- 旧问题：提交前的代次/身份检查与最终 `os.replace` 不在同一有效串行边界内；目标在操作开始时不存在时
  身份核对整段被跳过；浏览器上传路径没有代次。旧任务因此可能覆盖更新的重新定位结果并回写旧元数据。
- 现在：提交边界在同一临界区里核对 **代次仍当前 + 提交票号仍最新 + 目标身份未变**，三者同时成立才提交；
  票号随结果回到落库路径，过期结果连行状态都不写（既有孤儿副本补偿契约不变）。上传路径与
  `copy_to_disk(generation=None)` 的旧调用方同样被这条边界保护。

<a id="h3-3967"></a>

### 二、引用型附件的最终接受边界

- 旧问题：引用附件通过初步复核后，克隆或等待期间源文件消失、变得不可读、或被同名文件顶替，
  最终绑定仍报成功。
- 现在：在**最终接受边界**按当下事实复核引用事实（存在、可读、未变差），只允许不变或变好；
  变差即结构化拒绝且不留下克隆行。进入时就缺失的引用仍如实登记为非可用行（既有语义不变）。

<a id="h3-3974"></a>

### 三、前端恢复补丁与轮询结果的归属

- 迟到的恢复补丁：应用前比较「当前本地修订号」与「请求发起时捕获的修订号」，期间有新写入就不应用
  旧的缺失剔除，保留当前记录。
- 旧轮询结果：条目级操作发起时记操作声明序号；不再是最新声明的结果既不写界面也不落盘。
  仍然有效但属于别的话题的结果，只按它自己的原话题落盘。

<a id="h3-3981"></a>

### 四、重新定位与重叠发送（界面）

- 重新定位：原生选择器失败回退到「粘贴路径」时，发起时刻冻结的话题与附件身份一路带到提交，
  不再用提交时刻的当前话题重新冻结；取消路径行、移除附件、切话题与组件卸载都会清掉这份捕获。
- 重叠发送：每次发送持有**自己的**准备状态与取消目标（准备标识、连接控制器、防抖定时器、中止状态），
  某次发送的收尾只清自己那一份；中止入口始终绑定它自己的请求标识。两次带附件的发送会同时停在
  「后端尚未受理」时，第二次在派发前被拒绝并保留草稿与附件。组件卸载只清定时器、**不**中止在途请求
  （中止只由用户显式动作触发，离开页面不得丢掉已经发送的消息）。

<a id="h3-3990"></a>

### 五、中断轮次成功重发后的终态动作

- 旧问题：`interrupted` 行如果持久化的动作表里本来就写着 `resend`，在已经被领取（已成功重发过）
  或系统通知轮上仍会原样透出，用户再点必然得到 409。
- 现在：终态动作表只有**一份**读时投影，可恢复判据是「`interrupted` 且非系统通知且尚未被领取」；
  非可恢复的 `resend` 一律去掉（`cancelled` 仍归一到真正可用的 `retry`）。台账行里的执行事实不改写，
  接口与历史读路径共用这一份投影。

<a id="h3-3998"></a>

### 六、Windows 后端 CI 的测试装置

- 探针子进程明确 UTF-8（`PYTHONIOENCODING` 加标准流 reconfigure），父进程按 UTF-8 解码：
  不再依赖 runner 默认编码（英文 Windows 的 cp1252 会让打印中文的探针直接崩）。
- 拒读/恢复装置：`icacls` 不动继承，只拒读写数据权限；恢复只做一次移除并**复核可读**；
  所有 `icacls` 调用的返回码和主体标识都会被检查，恢复不了就大声失败（带命令、退出码与输出）。
  装置故障不再被当成产品缺陷，也不再被静默当成通过。

<a id="h3-4006"></a>

### 七、本轮实测

- 新增受控回归（受控闸门/承诺对象构造时序，无随机等待）见
  `backend/tests/test_r2_w1_r1_commit_boundary.py`、`backend/tests/test_r2_w1_r2_reference_final_acceptance.py`、
  `backend/tests/test_r2_w4_terminal_facts_projection.py`、`backend/tests/test_r2_w5_windows_ci_harness.py`、
  `frontend/src/components/__tests__/r2-w3-r5-relocate-topic.test.ts`、
  `frontend/src/components/__tests__/r2-w3-r7-overlap-send.test.ts`。
  每一项都先在本轮基线上复现为红，再修到绿。
- `cd frontend; npx vue-tsc --noEmit` 通过；`npx vitest run` 全绿。
- `python scripts/check_docs.py` 通过。

<a id="h3-4017"></a>

### 八、仍然存在的限制

- 本轮的 Windows 侧验证以本机受控条件等价复现 CI 的失败机制；拒读装置的权限口径需要在 GitHub Actions 的
  windows-latest 上实跑复核（本机与 runner 的权限环境不同）。
- 引用型附件的「与登记时同源」只能按登记事实（大小加修改时间）与当前状态秩判断：登记里没有 inode 或
  内容摘要，「同名、同大小、同修改时间」的重建文件在登记事实层面不可区分；要更强需要登记文件身份。
- POSIX 分支的拒读装置（`chmod`）在本机（Windows）无法执行，未实测。
- 本机全量后端套件存在与会话环境相关的既有失败与顺序抖动（部分用例单独跑即通过），因此本机全量结果
  只作对照，不作为合并依据；合并依据是 GitHub Actions。

<a id="h3-4027"></a>

### 九、继续审计发现并已修的问题

本轮在集成之后又做了一轮独立验证与继续审计，发现并修掉了下面几条「同一族根因的残留」：

- **提交票号跨代际误伤（N1）**：票号原先在**工作线程**里领取，所以票号的先后不一定等于代际的先后；
  顺序反转时两个操作会互相作废，附件永远停在「准备中」，绑定要等满等待上限才被拒绝。
  现在代际是硬闸、票号只**在同一代际内**比较（按附件与代际分桶）——过期代际的操作不可能再作废当前代际的操作。
- **兼容调用形状仍带旧缺陷（N3）**：`restorePendingAttachments` 不带选项的那条兼容路径也会按
  「当前本地修订号」判断，期间被更新过的记录不再被旧事实删除。
- **旁路落盘入口（N4）**：`register_upload` 不再自己提交文件，改走与上传同一条提交边界；
  绕过边界的私有落盘入口已删除。
- **上传 worker 的代际错配（N5）**：工作线程原先绑定的是「它自己启动那一刻」的代际，而落库用的是
  「登记时」的代际 —— 登记在前的上传能覆盖后发起的重定位成果，行与磁盘还会不一致。
  现在上传作业携带登记时的代际，提交边界与落库用**同一个**代际。

这四条都有确定性回归：`backend/tests/test_r2_v_n4_n5_upload_boundary.py`（含把
`run_upload_worker` 的代际透传钉死的接线守卫）以及 `backend/tests/test_r2_w1_*.py` 里的 N1 时序用例。




---

<a id="log-closeout-recovery-entry-source-protection-20261010"></a>

## 本轮收口：恢复入口、来源保护与前端一致性（F01–F10，2026-10-10）

本轮在**上一轮补充修复分支**（`fix/reliability-memory-followup-20261010-a7f3` = `d31ea9e`）
之上做独立收口。上一轮 CI 全绿，但独立边界核查仍在 F01–F09 上找到真实缺陷；
本轮逐条修复并补确定性回归（分支 `fix/reliability-followup-closeout-20261010-f01f10`）。

<a id="h3-4056"></a>

### 一、旧执行者还在跑时不能再启动第二次执行（F01）

- **缺陷**：`_turn_actions` 把「没有归属」（`OWNER_NONE`）当成可操作，于是
  `legacy_unowned` / `derived_legacy` 直接给出「继续 / 知道了 / 重新排队」。
  而旧版本（升级前）**不写任何**实例 / 心跳 / 归属记录 —— 「旧 runner 还在跑」和
  「旧 runner 已经退出」在库里留下的形状**完全一样**。核查实测：旧 AppContext 的 runner
  停在事件门上时，继续接口返回 200 并在旧 runner 释放前就开始了第二次执行。
- **修法**：把「没有持久 owner 字段」与「已经证明执行者停止」分开。无归属的开放行
  **仍然可见**，但 continue / ignore / repair / requeue 默认全部禁用并给出原因；
  唯一解锁入口是用户显式确认「旧执行者已停止」（`POST …/confirm-stopped`），
  确认持久化在 `settings` 表里、跨重启有效（**不新增表、不占迁移号**）。
  `derived_tasks.recover_stale()` 不再按超时自动回收无归属的 running 任务：
  超时是时间猜测，不是「执行者已停止」的证据。
- **验收**：新用例覆盖旧版本形状（可见 + 三种动作全被 409 挡住 + 零派发）、
  确认后一次性恢复、确认跨重启有效、两个新版本实例并发仍然只有一个后继、
  派生任务同一套规则。

<a id="h3-4073"></a>

### 二、用户清空的字段不再被自动候选复填（F02）

- **缺陷**：`entities/cards.py` 的摘要 / 类型分支只看「现值是不是空」，现值空就直接写
  自动值，绕过 `SOURCE_USER` 与删除语义。用户 `revise(summary='', kind='')` 清空后，
  下一次自动提炼又把摘要和类型填回来。
- **修法**：空格子也先过 `_conflict_reason`（与 aliases / attributes 共用同一套来源规则）：
  `source=user`（用户设定过 / 明确清空）与迟到结果只登记待处理候选，原值保持为空；
  **从未填写过**的空字段仍可补全；旧记录里已有非空值但来源缺失仍按用户值保护。
- **验收**：用户清空 + 自动候选 / 重复候选 / 迟到候选 / 迁移后的空字段与有值字段 /
  aliases 与属性墓碑规则不回归。

<a id="h3-4084"></a>

### 三、派发失败的继任者在当前运行里可恢复（F03）

- **缺陷**：`claim_for_resend` 成功、`submit` 抛错时接口 503，但后继停在
  `queued` + 本实例归属：它没进内存队列，又因为「归属者还活着」不进恢复清单 ——
  用户在当前运行里看不到、点不到，只能等应用退出后的重启恢复。
- **修法**：后继被改写成显式的 `dispatch_failed`（同一个 turn_id），在恢复清单里
  给出「重新执行 / 知道了」；重试复用**同一个** turn_id（不产生第二个后继、也不静默
  宣称已执行）。两个入口都覆盖：收件箱的 continue 与 `POST /api/turns/{id}/resend`。
  另外补上「提交之前失败」的分支：重发事务整体回滚时，已经落库的那次接管会被
  `TurnJournal.release_takeover` 退回原状，记录仍然可见、可重试。
- **验收**：在提交后派发前、以及提交前两处注入确定性故障；断言 503、只有一个持久后继、
  当前运行内可见可重试、重试后生命周期（running / terminal）正常、重复点击不产生第二次派发。

<a id="h3-4097"></a>

### 四、孤立 claim 的修复遵守 owner 状态（F04）

- **缺陷**：专用恢复清单过滤活 owner，但 `orphaned_claims()` 没有同等过滤，
  前端合并回退数据后会把被排除的项重新显示出来；`repair_orphan` 也不检查 owner，
  活 owner 的孤儿被 200 接受、claim 被清掉。
- **修法**：repair 与 continue / ignore / requeue 共用**同一套 owner 判定**
  （`alive` / `unknown` 一律拒绝，`dead` 或「无归属 + 用户已确认」才放行），
  并且写入本身带 `IFNULL(owner_instance_id,'')` 条件（归属列与权威归属不一致时命中 0 行）。
  `orphaned_claims()` 过滤确认活着的 owner，与专用清单口径一致。
- **验收**：owner 活跃 / 已退出 / 无归属 / unknown / 并发改变状态分别覆盖；
  活跃与 unknown 不会被修复且 claim 不动，已退出的合法孤儿仍可修复，重复请求只生效一次。

<a id="h3-4109"></a>

### 五、读取失败不再伪装成空清单（F05）

- **缺陷**：`RecoveryService` 的 turn / derived 读取捕获 SQLite 错误后返回空数组，
  API 仍然 200 + `total = 0`：故障前有可见记录，接口却报「一条都没有」。
- **修法**：任一来源读不动 → `RecoveryReadError` → `GET /api/recovery/records` 回 503，
  原因里写清**哪一个来源**没读出来；前端保留上一次可见的内容并显示可重试原因。
- **验收**：分别注入 turn / derived 读取失败；断言 503（不是 200 + 空清单）、
  按 kind 请求时未请求的来源不影响本次结果、恢复后重试能读出真实清单。

<a id="h3-4118"></a>

### 六、前端：迟到响应、单一状态来源与复合身份（F06–F09）

- **F06**：候选面板的每次读取用「请求代次 + 当前 entityId」校验写回（数据 / 错误 /
  total / truncated / loading / finally 全部属于当前实体与当前请求），
  切换实体或组件卸载后的迟到响应整段丢弃；A→B 乱序返回时面板只显示 B，操作只发往 B。
- **F07**：收件箱读取记录「实例 + 代次」，实例切换后旧实例的响应不得写 records / total /
  error / loading，也不得清掉新请求的 loading；同一实例内仍然是单飞。
- **F08**：两个恢复入口共用一份状态 —— `interruptedTurns` 从权威快照派生，
  收件箱已覆盖 / 已处理的 id 不再由旧入口重复提供；忽略 / 继续成功后列表、旧入口与
  `total` 一起有依据地收敛（`total` 只减掉确实被处理的那一条，不把未知数量猜成 0），
  真实多页截断提示保留。
- **F09**：跨实体候选的渲染 key、逐行提示、忙碌状态、操作状态都用
  `(entity_id, candidate_id)` 复合身份；操作 URL / body 仍用对应的实体 id，
  **不改**持久化里的历史候选 id。

<a id="h3-4133"></a>

### 七、去掉「测试进程 PID 必须大于 4」的环境假设（F10）

- **缺陷**：`test_fu_verify_b02_pid.py` 断言「测试进程 PID > 4」。核查环境里 pytest
  进程 PID = 2，因此受影响集合 187 passed / 1 failed —— 失败与生产逻辑无关，
  只是一条环境假设（POSIX 上 1/2/3/4 都是合法 PID）。
- **修法**：去掉该假设，改成与 PID 大小无关的两条自证：POSIX 低 PID 逐个用信号 0 探测、
  Windows 分支绝不落 `os.kill`（只走只读 `OpenProcess` 替身）。
  生产逻辑没有为了通过测试而回退。

<a id="h3-4142"></a>

### 八、本轮实测（命令与结果）

- 后端：`cd backend; uv run --frozen pytest`（全量，收敛后跑一次）。
- 前端：`cd frontend; npx vitest run` 与 `npx vue-tsc --noEmit`。
- 基线对照：把同一段缺陷探针分别跑在 `d31ea9e`（基线）与修复分支上 ——
  5 条缺陷在基线**全部复现**，在修复分支**全部消失**。
- `python scripts/check_docs.py` 通过。

<a id="h3-4150"></a>

### 九、仍然存在的限制（诚实边界）

- F01 的「旧执行者已停止」是**用户显式确认**的结论：旧版本不写任何生命周期记录，
  语言层没有可靠的库内证据可推断；本轮不假装能自动检测旧进程。
- F05 只覆盖**清单读取**：单条记录的读取（`_turn_row` / `_derived_row`）失败仍按
  「没有这条记录」处理（409），没有单独的错误码。
- F03 的「原地重试」在当前进程内完成；进程再次崩溃时后继仍是 `dispatch_failed` 行
  （归属者已死 → 走归属判定，仍可在清单里继续重试）。
- F06–F09 只跑了单元 / 组件测试与类型检查，没有新增真实浏览器截图复核。
- 迁移边界与上一轮一致：其他分支的 26–28 号迁移未集成，该组合**未验证**，
  本轮也没有新增迁移。

---

<a id="log-permissions-real-behavior-errors-send-state-20261009"></a>

## 本轮变更：权限与真实行为一致、报错不泄漏、失败如实收尾、发送状态不被迟到消息改错（2026-10-09）

入口：2026-10-09 独立审查的五组反例（分支 fix/main-safety-state-responsiveness-20261009）。全部反例以「未修复基线红 / 集成后绿」的对照测试钉住。

| 问题 | 修法 | Implementation | Tests |
| --- | --- | --- | --- |
`git tag/branch/remote` 只看名字被判只读：git tag v1、git tag -d、--git-dir= 等号形式、-C 指外仓库都能零审批写出 | 自动放行改为结构化判定：可执行文件真实身份（cwd/根内替身不放行）× git 子命令查询/写形态分级 × 等号赋值形式 token × 文件操作数与 fs 工具同规则（红线 deny、根内 auto、根外 approve） | services/computer.py（resolve_program 等） | test_sr_a_computer.py、test_sr_verify_permissions.py（临时真实 git 仓库验证拒绝后零变化） |

命令失败被报成功（带 stderr fatal 仍 ok=True），超时后进程不受控残留 | 成功/失败按真实退出码判定；超时/取消用共享清理函数按 pid 收割进程树并 await 退出验证；清不干净就如实说 | tools/cmd_tools.py、tools/proc_cleanup.py（新） | test_sr_b_exit_code.py、test_sr_b_process_cleanup.py、test_sr_verify_process.py（受控子进程 + 同名诱饵存活） |

日志打码了，但 ERROR 事件 / 重放缓冲 / 恢复快照仍带原文 | bus.publish 建立打码总闸：事件进入重放缓冲与扇出之前打码；错误出口统一 sanitize_error_text（先打码再截断） | api/bus.py、trace/redact.py、services/turn_orchestrator.py、core/loop.py | test_sr_c_redact.py、test_sr_verify_redaction.py（真实 SSE 字节 + 重放 + api_key 结构化字段四路径） |

HTTP 回执晚到把结束的轮拉回 running；超时撤掉已开始的任务 | 发送带 client_request_id（幂等受理、重试复用）；前端四态 sendAttempt：回执只单向前进；无响应失败（非 4xx）一律「正在确认」，按请求身份查证 | core/turn.py、api/server.py（by-request 查证端点）、前端 session.ts、services/sendIdentity.ts（新）、Composer.vue | test_sr_lead_send_identity.py、前端 sr-e-*.spec.ts、sr-f-turn-lifecycle.test.ts、sr-e-composerConfirm.spec.ts |

工具路由（嵌入）与文件 I/O 跑在事件循环线程 | 结构判断留循环、embed/余弦经有界线程执行器、缓存只在循环侧提交；六个 fs 工具的真实 I/O 全部进执行器；fs 写取消用 shield 等待/如实描述「可能已在后台完成」 | services/tool_router.py（route_async）、tools/blocking.py（新）、tools/fs_tools.py、core/loop.py、services/app.py | test_sr_d_*.py（线程身份 + 事件闸门内健康请求/取消推进）、test_sr_verify_responsiveness.py |

**已知限制（不粉饰）**

- 修复前的历史事件/记录没有补打码：总闸只对发布时刻起的事件生效；历史读取路径的出口打码已覆盖（redact 总闸 + sanitize 语义检验）。
- 工具级回执语义变化：shell 命令退出码非 0 现在明确 ok=False（以前被当成成功）。
- POST /api/turns 的 client_request_id 是运行期身份：进程重启后查证返回「本进程没有记录（可能未送达）」，不做跨重启重复执行判断。
- 本轮改动影响工具策略相关评测：uv run --frozen python -m agent.eval.run 输出与修复前基线一致（topic/retrieval/anchor 全指标无回归）。
- 未验证：Windows 安装包 E2E、真机浏览器截图走查（本轮以组件级 + store 级测试替代）。

---

<a id="log-integration-streaming-main-20261011"></a>

## 集成：流式回复修复线并入 main（2026-10-11）

把 `fix/process-attachment-audit-round2`（`cc19b68`，含统一过程区、真实增量、附件生命周期
与 8 轮审计的全部修复）集成到当时的 `origin/main`（`84eb4b4`），并以 **PR #2 合并进 main**：

| 项 | 值 |
| --- | --- |
| 合并前 main | `84eb4b4` |
| 集成分支线头 | `6356c0e`（`integrate/streaming-main-20261011`，保留为历史） |
| **合并提交（当前 main）** | `7ff5e2e`（`merge: 流式回复修复线集成到 main`，父提交 `84eb4b4` + `6356c0e`） |
| 合并 CI | run `38075732622`（push，`7ff5e2e`）：docs / frontend / rust（两个平台）/ frozen worker / install e2e 成功；`backend (windows-latest)` 失败（唯一失败是 R8 取消幂等用例，固定等 1.0 秒的时序敏感断言，本机复跑通过）；两个 Linux backend 任务因 **runner 失联**失败（GitHub 注解：hosted runner lost communication，属基础设施，不是断言） |

<a id="h3-4202"></a>

### 一、数据库

- 来源线三条迁移改号 **26/27/28 → 31/32/33**（SQL 与语义逐字保留）：main 的迁移已到 30，
  `apply_migrations` 只按版本号前进，沿用旧号会被最新 main 的存量库整段跳过，attachments 永不建出。
- 新增**补偿迁移 34**（`COMPENSATION_VERSION` 随之改为 34）：main 的实例归属对象 + 本次新增的
  attachments / 结束事实对象合并为一份幂等语句；`verify_required_objects()` 按对象复核、缺则重放、
  仍缺抛 `SchemaIncompleteError`。只有 CREATE / ADD COLUMN，没有 DROP / DELETE / UPDATE。

<a id="h3-4210"></a>

### 二、运行与事件

- `TurnManager.reserve()` 支持 `request_id`（预留同样算已受理，幂等索引同一份）。
- `/api/turns` 与 `/api/turns/{id}/resend` 统一为「预留 → 准备 → 放行」，同时保留契约 C2
  （持久化失败 → 503 `accepted=false`）与契约 C3（`claim_for_resend` 单事务消费 claim + F03 派发失败标记）。
- 持久接受收口为唯一入口 `_persist_accept()`：`submit()` 与 `reserve()` 对同一故障给出同一结果
  （以前附件预留路径会静默吞掉台账写失败）。
- `claim_for_resend` 的新行插入改为幂等 upsert（兼容 `reserve()` 已经落下的预留行）。

<a id="h3-4219"></a>

### 三、流式用量记账（集成补丁）

`native.stream()` / `anthropic.stream()` 原先不记账：main 的 `accounts_requests=True` 会让 loop
跳过上层补记，于是回答阶段的主路径既不进凭据账本也不受预算上限约束。补丁在两条 `stream()` 的
外层补 `ensure_adapter_request_allowed()`（请求前核对预算）与 `account_adapter_request()` /
`account_adapter_failure()`，并新增 `backend/tests/test_streaming_usage_accounting.py`。

<a id="h3-4226"></a>

### 四、前端

- 发送一律 `api.sendTurn(message, startIdentity.topicId, ids, …)`：起点身份用提交时快照（M01），
  第三参是显式附件绑定数组（契约 §1.4：空数组也成字段）。
- 失败分流统一：只有带 status 的 4xx 算明确拒绝；5xx / 无 status 算「没拿到回执，结果未知」；
  没有结构化 detail 时不伪造附件原因。
- 用户中止带附件的发送（准备期 abort）按「明确未发送」收口，不滑进「正在确认」。
- main 的回执台账与来源线的准备态/过程区/终态动作都保留。

<a id="h3-4235"></a>

### 五、合并收尾补缺（2026-10-11，分支 `fix/streaming-main-closeout-20261011`，从 `7ff5e2e` 起）

合并后在 main `7ff5e2e` 上复核出两处缺口，已在独立分支修掉（未并入互动模式线、无无关重构）：

**缺口一：结构完整性检查漏掉了本线新增的半个 schema。** `REQUIRED_OBJECTS` 只覆盖实例归属
那批对象，于是「版本号已到 34、但 `attachments` 被整张删掉」的库照样被判结构完整、也不补建。
修法：清单补上 `attachments` 表、`attachments.source_attachment_id`、三个附件索引与
`turn_journal` 的 `reason_code / stopped_by / actions`（每项都与补偿迁移 34 的语句一一对应），
缺了就重放 34，仍缺抛 `SchemaIncompleteError`；只追加清单、不改历史迁移。
对照装置：`backend/tests/test_main_closeout_migration_objects.py`（四种升级起点 + 补偿幂等 +
真实业务行的数据保护 + 补不齐时明确失败）。

**缺口二：流式降级时漏记已经真实发出的请求。** `native.stream()` 按异常类别判断要不要记账，
把 `UnsupportedCapability` 一律当成「没有请求发出」；但 `_stream_once()` 可能在已经调用客户端、
读到响应之后才抛它（空异步流 / 非异步响应 / 零增量且看不到 Content-Type）。修法：改成按
**请求事实**判断（`_StreamAttempt`），已请求但无可靠用量记「不完整用量」（不估算 token），
未请求就发现能力不支持则零记账；`stream_options` 被拒后的重试在发出前重新核对预算。
对照装置：`backend/tests/test_main_closeout_streaming_accounting.py`。

**缺口三（CI 层面）：Linux 上探针收尾把 runner 一起 SIGKILL。** `scripts/sr-verify/probes.py`
的 `kill_tree()` 在 POSIX 上无条件 `os.killpg(os.getpgid(pid), SIGKILL)`；诱饵进程与调用方
**同组**，`os.getpgid()` 返回的正是调用方自己的组 → `tests/test_sr_verify_process.py` 跑到收尾时
把 pytest 连同 **runner 的 agent** 一起杀掉（Linux 任务表现为「跑到 ~47 分钟后失联、日志一条都
不上传」，Windows 走 taskkill /T 所以一直绿；定位手段是把整套用例按文件跑、每文件独立会话）。
修法：只在目标**自己就是组长**时才按组收割，否则只杀那一个 pid；诱饵改为自立进程组。顺带修掉
两处「考平台而不是考契约」的 Linux-only 用例（写死 `exit /b 7`、只造 `git.bat`），断言未放松。
对照装置：`backend/tests/test_main_closeout_process_group_scope.py` + Linux CI 实跑。

<a id="h3-4263"></a>

### 六、验证与未验证项

定向（两处缺口的反例、受影响面）与交付前的一次全量后端、前端类型检查与全量、`check_docs.py`、
评测基线对比：结果与本轮分支 CI 的 run ID 逐条记在
`docs/integration/2026-10-11-streaming-into-main.md`。

本轮分支 CI：**分支最终 SHA `2a27e48` 的 run `38121670380`（push）与 `38121674258`（PR）9/9 全绿**
——backend (py3.11) 8 分钟 /
(py3.12) 9 分钟 / (windows-latest) 17 分钟，外加 docs consistency / frontend / rust（两个平台）/
frozen worker / install e2e（12 分钟）。修复前的 run `38078800507` 曾红在「慢推理期间事件循环
停顿」的 100 ms 阈值上（实测 104 ms，本机复跑该文件 13 passed / 4 skipped），那是负载敏感的
既有问题；Linux backend 当时的「runner 失联」真因是上面的缺口三。
**未验证（不粉饰）**：Windows 桌面实机走查（附件发送与中止、重发、历史打开、关闭清理、窄窗口）
本轮仍未做——本检出没有构建好的桌面壳/安装包，Playwright 也未安装，实机交互流程无法在本会话执行；
组件级测试不能替代实机结论。
---

<a id="log-integration-interactive-main-20261011"></a>

## 集成：互动模式线并入 main（2026-10-11）

来源 `fix/interactive-state-recovery-completion`（`866c97d`）并入 main（`7d20b24`），集成分支
`integrate/interactive-main-20261011`；共同基线 `6e073e9`。只做合并与必要兼容修复，不扩展互动功能。

**数据库（本次唯一的 schema 改动）**：互动对象的迁移号从来源线的 **26 改为 35** ——
`apply_migrations` 只按版本号前进（`target <= 已记录版本` 就整段跳过），沿用 26 会被任何
main 存量库整段跳过、互动接口缺表。main 的历史迁移 1–34 原样保留；补偿入口追加为 **36**
（= 迁移 34 的全部语句 + 互动对象），`REQUIRED_OBJECTS` 同步补上互动模式的全部必需表与索引（清单见 backend/src/agent/storage/migrate.py）。不删改用户数据。

**前端**：`session.ts` 保留 main 的受理/幂等/发送动作状态机与地址确认，接入互动线的点击
归属、共享草稿与失败原文；**明确未受理**（4xx / 准备期中止）才登记可恢复原文，
「受理情况未确认」（超时 / 无回执）一律只走「正在确认」，不提供原文恢复、不复用新身份重发。
`Composer.vue` 的附件闸门/准备期中止/失败恢复与互动线通知、让位草稿入口并存；
`ChatDock.vue` 的失败入口与 Composer 读同一份会话事实。

**验证范围（本轮只做针对性验收，不是全量回归）**：迁移五态（空库 / main 34 / 互动 26 /
版本已推进但对象缺失 / 重复启动幂等）与数据保留；互动后端 store/API 用例；
前端类型检查与受影响的 13 个 store/组件用例文件；文档一致性。
**未跑全量测试**：其它未触及路径（含安装包 E2E、rust 侧）与全仓用例不在本轮验证范围内，
不得据此声称「全量回归通过」或「可以发布」。

---
