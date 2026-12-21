<!--
历史归档 A04 — milestones-product-M0-M12.md
本文件是历史开发记录，不是现行状态或指令。原文迁自基线 docs/status.md 第 343–564 行（LF 规范化）。
只新增本说明与显式 HTML 锚点；原始正文未改写、未重排、未删减。旧命令/旧分工/旧约束/旧状态只适用对应时期。
A01 唯一例外：原文以 docs/ 为基准的 performance/... 相对链接（9 个原始行、18 个链接、14 个不同目标），迁移后前缀改为 ../../performance/... 以恢复原目标；逐条记录见 README 链接修正表。
-->
> **历史资料，不是现行状态或指令。** 本文件是历史开发记录，原文迁自基线 `docs/status.md` 的连续行范围；旧命令、旧分工、旧约束、旧状态只适用对应时期，不代表当前实现、当前待办或现行规则。现行状态见 [当前实现](../features.md)、[当前限制](../limitations.md) 与 [历史索引](README.md)。

<a id="h2-status-rules"></a>

## 状态口径

| 状态 | 含义 |
| --- | --- |
| `completed` | 有实现、有自动化测试覆盖主路径，后续可以依赖 |
| `partial` | 主路径可用，但存在本节列出的已知限制 |
| `active` | 正在改，行为或接口可能变化 |
| `planned` | 只有设计，没有实现 |

**给后续编码 Agent 的硬性规则**

1. 不要在本文件写测试数量、事件数量、表数量这类会迅速过期的硬编码数字。要真实数字就去跑命令。
2. 一个能力只有在「代码 + 测试」都在仓库里时才允许标 `completed`。
3. 改完实现要同步改本文件。状态与代码冲突时，以代码为准，并立刻修正本文件。
4. 本文件与 `architecture.md`、`README.md` 的里程碑状态必须一致；`scripts/check_docs.py` 会检查这一点。

---

<a id="container-product-milestones"></a>

## 产品里程碑

<a id="ev-m0"></a>

### M0 — 骨架与事件协议

- **Status：** completed
- **Implementation：** `backend/src/agent/main.py`（`create_app` 工厂）、`api/server.py`（路由）、`api/events.py`（事件信封与类型）、`api/bus.py`（订阅扇出 + 重放缓冲）
- **Tests：** `backend/tests/test_events.py`、`test_events_bus.py`、`test_api_routes.py`
- **Known limitations：** `POST /api/events/test` 只在开发模式（`QIO_DEV_INSECURE=1` 或 `QIO_ENABLE_TEST_EVENTS=1`）注册，生产构建里这条路由根本不存在，且同样要求会话认证；事件类型集合会随功能增长，数量不写死在文档里。
- **后续依赖：** 无（其余里程碑都建立在这一层上）。

<a id="ev-m1"></a>

### M1 — 存储层

- **Status：** completed
- **Implementation：** `storage/schema.py`（顺序迁移，当前 schema 版本见 `SCHEMA_VERSION`）、`storage/migrate.py`、`storage/db.py`（WAL）、`storage/archive.py`（冷归档）、`storage/settings.py`
- **Tests：** `backend/tests/test_storage.py`、`test_settings.py`
- **Known limitations：** 归档与维护由后台任务触发，默认不是常驻高频；SQLite 单写者，写入串行化由后端负责。
- **后续依赖：** M2/M6/M7/M8 的表都通过迁移追加；改动 schema 必须新增一条迁移，不能改历史迁移。

<a id="ev-m2"></a>

### M2 — 凭据层（BYOK）

- **Status：** completed
- **Implementation：** `credentials/store.py`（密钥进 keyring，元数据进 SQLite）、`credentials/policy.py`（按标签解析 + 快照）、`credentials/providers.py`（厂商预设的唯一来源：名称 / 协议 / 地址 / 建议模型 / 类别）、`services/verify.py`（只对**用户选定的地址**做一次真实调用验证）
- **Implementation（2026-09-15 身份边界）：** `endpoint` 视为凭据的**安全身份**而不是普通元数据：变化必须重新输入 secret 并显式确认（`confirm_reconfigure=true`），否则 HTTP 层与 store 双层拒绝；默认只允许 HTTPS，明文 HTTP 仅限 loopback 本地 provider。主 Agent Loop 的凭据解析改为 **`main-loop` 标签优先**（以前排序把专项凭据排在前面，一个 `vision` Key 会被主循环静默拿去用），专项标签只在没有 main-loop 可用时回落。
- **Implementation（2026-09-21 后端可用性）：** 凭据后端的解析改为**惰性**：`CredentialStore` 构造期不再探测系统 keyring，
  第一次真正读写密钥时才解析并缓存。语义上读写不对称是有意的 ——
  **读路径**（`get_secret` / `get_default_secret`）在这台机器没有可用后端时如实返回 `None`
  （应用本来就有「当前没有可用凭据」的降级路径），**写路径**（存 / 轮换 / 删除）仍然大声抛错，
  绝不静默降级到 no-op 后端。动机：headless 环境（CI 的 ubuntu runner、容器、无 SecretService 的机器）
  没有任何可用后端，而旧的构造期抛错会让应用工厂与大量测试在启动阶段直接失败。
- **Implementation（2026-09-28 保存与验证分离）：** 删除「把同一把 Key 依次探测十几家候选厂商」的自动识别模块：
  厂商由用户明确选择，Key 前缀只做**本地**提示，验证请求只发往选定的那一个地址，
  失败也不会转投别家。`credentials` 表新增 `kind` / `verify_state` / `verified_at` / `verify_error` / `is_default`
  （迁移 21，只追加）：历史凭据回填 `legacy`（按老行为视为可用，不误标未验证、不停止使用），并把第一条可用的
  主对话凭据回填为默认项。新建凭据缺省用途 = 主对话；显式提交空用途返回可理解的中文错误（不静默覆盖）。
  保存 = 必要校验 + 安全写入 + 一次自动可用性验证，两者分别反馈（「已保存，模型可用」/「已保存，尚未通过验证」）；
  写入失败不留半条记录。未通过验证的凭据不进自动选择（`CredentialPolicy.resolve` 只认 `verified` / `legacy`），
  因此首次引导也不会误判为已配置完成。显式默认项只影响**合法候选之间**的排序，不绕过停用、撤销、预算与用途限制；
  第一条验证可用的主对话凭据自动成为默认，后续新增不替换（重试与换钥都作用在同一条记录上，带 `client_request_id`
  的重复提交按确定性标识去重）。验证与正式对话共用同一套协议判断（OpenAI 兼容走 `probe_adapter`，Anthropic 走
  `probe_anthropic`），「拿到模型列表」不再被当作「模型可用」。
- **Tests：** `backend/tests/test_credentials.py`、`test_identify.py`、`test_credential_verify.py`、`test_tool_credentials.py`
- **Tests（2026-09-15 追加）：** `test_credential_identity.py`（只改 endpoint 必须被拒、https 默认、loopback 例外）、`test_credential_routing.py`（main-loop 优先、专项凭据只作回落、无匹配用途不得拿别的标签顶上）、`test_credential_endpoint_api.py`（HTTP 层同一套规则）
- **Known limitations：** 真实凭据读写只在 Windows 凭据库上验证过（headless 环境没有可用后端时，
  读路径返回「无凭据」、写路径报错）；预算以 token 计数为主（界面也按 token 显示，不再出现人民币符号）；
  预设里的「建议模型」只是推荐值，是否真的可用由保存后的一次实际调用决定，因此没有可靠默认模型的服务
  （聚合/自定义）要求用户自己选一个模型；`用量上限` 按「进 + 出」合计与真实计量对齐，运行期每次模型调用
  都会累计（主循环、子 agent、后台维护共用 `credentials/usage.py` 的同一份归因），界面把进 / 出分开显示。
- **后续依赖：** M3 适配层、M10 子 agent、embedding 选档都从这里取 Key。

<a id="ev-m3"></a>

### M3 — 模型适配层

- **Status：** completed
- **Implementation：** `adapters/base.py`（内部 `Completion` / `ChatMessage` / `ToolCall` 契约）、`adapters/native.py`、`adapters/text.py`、`adapters/anthropic.py`、`adapters/probe.py`、`adapters/model_context.py`、`adapters/errors.py`（内部错误分类）
- **Tests：** `backend/tests/test_adapters.py`、`test_anthropic_adapter.py`、`test_adapter_contract.py`、`test_adapter_errors.py`、`test_model_context.py`
- **Known limitations：** `unsupported` 档默认拒绝启动，需要用户显式打开强制继续；`text` 档的能力弱于 `native`（不切换话题）。
- **后续依赖：** M4 主循环、M5 选择器、M9 上下文组装都消费这一层的内部模型，不直接接触任何厂商 SDK 对象。

<a id="ev-m4"></a>

### M4 — 主循环

- **Status：** completed
- **Implementation：** `core/loop.py`（PLANNING → TOOL_EXEC → OBSERVING → DONE）、`core/budget.py`（迭代 + token 双预算，native 128 / text 64）、`core/guard.py`（重复失败护栏）
- **Tests：** `backend/tests/test_loop.py`、`test_loop_continue.py`、`test_runaway_guard.py`、`test_budget_defaults.py`
- **Known limitations：** 迭代上限可在设置中覆盖，但不会无限；护栏按「同一调用重复失败」计数，命中后 WARN/BLOCK/HALT。
- **后续依赖：** M9 上下文组装与 M10 工具执行都挂在主循环的规划步上。

<a id="ev-m5"></a>

### M5 — 选择器与工具路由

- **Status：** completed
- **Implementation：** `selector/`（规则层、BM25、ONNX 本地嵌入、远程嵌入）、`services/tool_router.py`（查询只嵌入一次 + 工具描述批量缓存 + 条件暴露）
- **Tests：** `backend/tests/test_selector.py`、`test_tool_router.py`、`test_tool_router_cache.py`、`test_embedding_identity.py`、`test_onnx_backend.py`、`test_remote_embedding.py`
- **Known limitations：** 远程嵌入与本地 ONNX 都需要额外配置或模型文件；缺失时降到 BM25 / 规则层，功能可用但召回质量下降。精排层默认关闭。
- **后续依赖：** M9 检索排序、M10 工具候选展示都复用这一层。

<a id="ev-m6"></a>

### M6 — 记忆域

- **Status：** completed
- **Implementation：** `memory/ingest.py`、`memory/fragment.py`、`memory/summary.py`、`memory/index.py`、`services/memory_lifecycle.py`（封块、滚动摘要、预算压力整理）
- **Implementation（2026-09-15 第三阶段 · 按轮封块）：** 封块阈值以前数的是**消息条数**，而设置页一直写「标准（10 轮）」—— 一轮 = 用户 + 助手两条消息，所以「10 轮」实际只有 5 轮。现在 `FragmentManager(max_turns=...)` 只数 `role='user'` 的消息（工具消息不计入），并且**最后一条是 user 消息时不封块**（否则第 N 轮的助手回答会被写进下一个片段）。设置键正名为 `fragment.max_turns`（读写与运行时共用 `memory/fragment.py::resolve_max_turns`，旧键 `fragment.max_messages` 只作为一次性迁移回退并写回新键）。
- **Tests：** `backend/tests/test_memory.py`、`test_injection_short_term.py`、`test_turn_short_term.py`
- **Tests（2026-09-15 追加）：** `backend/tests/test_fragment_turn_semantics.py`（10 轮 = 20 条消息才封块、工具消息不计轮、半轮不封块）
- **Known limitations：** 摘要与知识提炼依赖主模型调用，失败时降级为原文直引；索引是机械生成，模型不可写。
- **后续依赖：** M9 注入以此为素材；M12 维护任务读取片段做整理。

<a id="ev-m7"></a>

### M7 — 知识域

- **Status：** completed
- **Implementation：** `knowledge/lifecycle.py`（状态机 + supersedes 版本链）、`knowledge/verify.py`（分层验证）、`knowledge/inject.py`、`tools/knowledge_correction.py`（对话式纠错）
- **Implementation（2026-09-15 第三阶段 · 高影响候选进对话）：** 高影响候选（`user_profile` / `agent_self` / `goal`）不再只留在 `pending_review` 等用户主动去 Knowledge Panel 发现 —— `services/memory_lifecycle.py` 把本轮新建的高影响候选登记下来，turn 收尾（回答完成之后）由 `AppContext.emit_knowledge_candidates()` 发 `KNOWLEDGE_CANDIDATE`，前端在**回答完成后**以低干扰卡片给出「保存 / 修改 / 忽略」。新增 `POST /api/knowledge/{id}/ignore`：状态转 `revoked` 并在 `provenance` 记 `ignored_at`，同一内容不再重复提示；低影响候选仍自动生效、不进对话。Knowledge Panel 保留浏览 / 修正 / 归档 / 审核历史，但不再是高影响候选唯一的确认入口。
- **Tests：** `backend/tests/test_knowledge.py`、`test_knowledge_correction.py`、`test_knowledge_mgmt_api.py`
- **Tests（2026-09-15 追加）：** `backend/tests/test_knowledge_candidate_event.py`；前端 `stores/__tests__/phase3Cards.test.ts`（候选只在 `TURN_END` 之后出现、保存 / 修改 / 忽略与失败可重试）
- **Known limitations：** 高影响类别必须用户确认；隐式反馈与自动整理属后续项，见本文末「尚未完成」。
- **后续依赖：** M9 只把 `active` 条目纳入注入面。

<a id="ev-m8"></a>

### M8 — 图导航层

- **Status：** completed
- **Implementation：** `graph/nodes.py`、`graph/edges.py`、`graph/anchors.py`（Anchor 生命周期：位置校验/恢复/推进）、`graph/topics.py`、`graph/layout.py`、`entities/`（识别、抽取、卡片）、`tools/topic_tools.py`、`tools/continue_tool.py`（Agent 显式 `continue_from_fragment`）、`tools/entity_tools.py`
- **Implementation（2026-09-15 第二阶段 · 话题导航与 Planet 浏览景观）：** 新增 `services/navigation.py::TopicNavigationService` 作为 Anchor 的**唯一写入者**（进入话题 / 创建话题 / 确认切换 / 从历史继续），`/api/anchor`、`switch_topic` / `create_topic` / `continue_from_fragment` 与 turn 编排全部改走它；`tests/test_topic_navigation.py` 里有一条源码扫描守卫测试，任何绕过 Navigator 直接写 anchor 的模块都会让它失败。
  「从历史继续」语义修正为**新建接续片段**（迁移 11 增加 `fragments.source_fragment_id`），旧片段零改动，Focus 读来源片段；新增「待确认切换」：用户明确说「切到 X」直接执行，预测器推测只发 `TOPIC_SWITCH_SUGGESTED` 事件并等用户表态。Planet 侧新增 `services/planet.py`（轻量概览 + 确定性浏览序列 / 可前进可后退的游标）与三层数据接口 `GET /api/planet/overview`、`POST /api/planet/browse`、`GET /api/fragments/{id}/messages`；`GET /api/graph/topics/{id}` 不再内联 Message 原文，`message_count` 改为真实计数。星球不再是「固定球面坐标 + 前 16 个话题」，而是「数据层无上限、视觉层固定 16 个槽位、旋转推动话题流」的浏览景观（前端 `planet/browseSession.ts`、`planet/layoutSlots.ts`、`planet/dotPool.ts`、`planet/browseFlow.ts`）。
- **Implementation（2026-09-22 · 工具导航归属）：** `services/navigation.py` 增加工具导航登记（`note_tool_navigation` / `take_tool_navigation`，turn 标记走 ContextVar、回传走共享表，因为子 task 的写入不会传回父上下文）；`tools/topic_tools.py` 的 `create_topic` / `switch_topic` 成功后登记，`services/turn_orchestrator.py::persist` 在写回答前落实；`continue_from_fragment` 刻意不登记（只影响后续提交）。用户导航（另一个请求）读不到本轮 turn 标记，登记不上，因此行为不变。
- **Tests：** `backend/tests/test_graph.py`、`test_anchor_event.py`、`test_anchor_lifecycle.py`、`test_continue_fragment.py`、`test_entities_recognizer.py`、`test_entity_cards.py`、`test_entity_correct.py`、`test_entity_extract.py`、`test_entity_inject.py`、`test_entity_retrieval.py`、`test_topic_tools.py`、`test_topic_dedup.py`、`test_tool_nav_rebind.py`
- **Tests（2026-09-15 追加）：** `test_planet_browse.py`、`test_planet_api_layers.py`、`test_topic_navigation.py`、`test_topic_switch_policy.py`、`test_anchor_no_advance.py`；前端 `planet/__tests__/browseSession.test.ts`、`layoutSlots.test.ts`、`dotPool.test.ts`、`browseFlow.test.ts`、`stores/__tests__/topicSwitch.test.ts`
- **Known limitations：** 实体懒创建依赖提及计数阈值；星球视图的**当前展示布局**在前端按稳定种子临时生成（后端不再为渲染提供永久坐标，`nodes.meta.layout` 仅保留兼容）；浏览排序（哈希 + 近期活跃加权 + 曝光抑制）没有做过体验评估与调参；触控板手势与真机 GPU 帧率未验证。详见 `docs/release-planet-phase2.md`。
- **后续依赖：** M9 的亲和度与 M10 的 `switch_topic` / `create_topic` 都依赖锚点。

<a id="ev-m9"></a>

### M9 — 注入与检索

- **Status：** completed
- **Implementation：** `services/context.py`（ContextAssembler：Focus 块 `标题 + 摘要 + 开头 2 条 + 省略标记 + 结尾 3 条`，受 `FOCUS.max_tokens` 硬上限）、`services/injection.py`（三面聚合 + **按稳定身份去重**：Focus / 短期记忆已给的片段不再从检索重复注入）、`services/retrieval.py`（命中携带 `fragment_id`）、`services/affinity.py`、`services/token_budget.py`（TokenBudgetPlanner + completion reserve + 预算分解）、`services/decay.py`（分类型时间衰减）、`services/params.py`（集中阈值，含 `FOCUS`）
- **Tests：** `backend/tests/test_service_injection.py`、`test_injection_short_term.py`、`test_token_budget.py`、`test_decay.py`、`test_affinity.py`、`test_focus.py`（含 Focus 尾部结论、Token 上限、开放片段、去重）、`test_turn_no_duplicate_query.py`
- **Known limitations：** 注入上限是硬约束，强制项超预算时走确定性截断；阈值集中在 `services/params.py`，改动需要 eval 支撑（见 P3）。
- **后续依赖：** 无下游；被 P1/P2 的 turn 流水线调用。

<a id="ev-m10"></a>

### M10 — 工具创建生命周期

- **Status：** completed
- **Implementation：** `tools/creator.py`、`tools/lifecycle.py`、`tools/dev_tools.py`、`tools/dev_workspace.py`、`tools/tester.py`、`tools/sandbox.py`、`tools/policy.py`、`tools/approval.py`、`tools/subagent_tool.py`、`tools/task_manager.py`、`storage/tool_store.py`
- **Implementation（2026-09-15 第三阶段 · 创建进度与审批表达）：** 工具创建以前在界面上是一串彼此无关的工具卡（`create_tool` → `dev_write_file` → `dev_run_tests` → `dev_submit_tool`），用户看不出走到哪一步。现在 `tools/dev_tools.py` 的 `ToolCreateStatus` 出口按 **`group_id`（开发工作区）** 发 `TOOL_CREATE_STATUS`，phase 为 `proposal / building / testing / testing_passed / testing_failed / waiting_approval / registering / ready / failed`，前端同一张卡原地推进；失败（测试没过 / 用户拒绝 / 超时 / 凭据不可用 / 注册冲突）都带可理解的中文原因。同时 `tools/approval_present.py::describe_tool_call` 把每次工具调用翻译成「想做什么 / 会访问什么 / 影响 / 一次性还是长期」（`description` / `access` / `capabilities` / `scope`），工具执行的审批不再是 `fs_write path=...` 这种只有工程师能读的形式。
- **Tests（2026-09-15 追加）：** `backend/tests/test_tool_create_events.py`、`test_approval_present.py`；前端 `components/__tests__/ApprovalModal.test.ts`（授权范围与访问清单）、`stores/__tests__/phase3Cards.test.ts`（同一 group_id 一张卡）
- **Tests：** `backend/tests/test_tool_lifecycle.py`、`test_dev_tools.py`、`test_dev_workflow_integration.py`、`test_tool_policy.py`、`test_computer_sandbox.py`、`test_subagent.py`、`test_subagent_integration.py`、`test_tool_parallel_cancel.py`、`test_tool_registry_reversible.py`、`test_tool_restore.py`、`test_tool_store.py`、`test_tool_schema_present.py`、`test_tool_pipeline.py`、`test_tool_event_isolation.py`
- **Known limitations：** 受限子进程不是强安全隔离，而且**不强制**文件/网络隔离——实测声明为 PURE 的工具仍可读取用户目录。当前强制力只来自「按声明拒绝高风险」+「剥离环境变量」+「凭据不进工具结果」，谎报能力的工具拦不住。高风险能力在没有可用 Docker 时直接拒绝执行，不做静默降级。子 agent 异步并行上限见 `tools/task_manager.py`。
  隔离说法与「不保护什么」只有一个来源（`tools/policy.py` 的 `isolation_label` / `unprotected_surfaces`，按**真实执行器**推导）；威胁模型与分阶段方案见 `docs/security/tool-execution-isolation.md`。**强制隔离未实现**，不要把它读成已实现。
- **Implementation（2026-09-14 任务04 确认调度）：** 后台任务请求确认不再无条件抢焦点——用户正在输入（输入框/文本域/可编辑区）时到达的审批
  只入队并亮出常驻入口「⚠ 有 N 项操作等待确认」（`components/ApprovalEntry.vue`，顶部居中，避开右下角浮动组件），用户主动点开才显示窗口；
  没在输入时仍立即弹出（直接相关的确认不延迟）。窗口新增「稍后处理」＝只收起窗口、保留待审批任务（不批准也不拒绝）；**Esc 改为按最上层处理**：
  收起窗口、不做决定、入口重新亮出（此前 Esc 完全无效，用户只能被迫做决定）。收起/关闭后焦点归还被打断的输入框（实测回到凭据表单 `INPUT.qio-input`，
  未提交内容不丢）。设置页把两个浮动开关改名为「星球入口贴边后自动隐藏」「设置入口贴边后自动隐藏」，并把取值文案写成「贴边后自动隐藏：开/关」，
  明确**关闭＝入口常显，不是禁用**。
- **后续依赖：** 无下游。
- **性能测量（任务06，dev 与正式构建各一遍，2026-09-15 补）：** 脚本 `scripts/baseline/t06-perf.mjs`（只测量，不改产品源码）。条件：headless Edge/Chromium + ANGLE/SwiftShader 软件渲染、1440×900、DPR 1、估算 123Hz、隔离数据 23 个话题、当前话题 20+ 条消息；dev = Vite 5199，prod = `npm run build` 后 vite preview 5299。七场景实测（dev / prod）：设置往返 **110.4 / 110 fps**（p95 8.5 / 8.4ms，>50ms 0 / 1；点击到设置出现 80 / 67ms、返回 38 / 33ms）；长回答真流式期间切页 **89.6 fps**（p95 16.7ms，>50ms 5）；**生成中打开星球+选话题+展开侧栏 12.9 / 12.9 fps**（p95 250 / 233ms，>50ms 28 / 27；点击到覆盖层出现 212 / 181ms）；**多话题+管理列表旋转与连续选择 11 / 12.1 fps**（p95 166.7 / 99.9ms，>50ms 52 / 49）；大代码与表格滚动 **120.8 / 120.8 fps**（p95 8.4ms，>50ms 0）；连续开关页面与菜单 **114.4 fps**（菜单反馈 1ms）；后台确认到来时输入 **120.2 fps**（>50ms 0）；连续缩放窗口 117 fps；减少动画运行时切换 121.1 fps。**结论：正式构建与 dev 几乎一致 → 瓶颈不在打包方式，而在星球 3D 场景（软件渲染下）；文字与布局场景全部稳在 p95 ≤16.7ms。**
- **性能测量暴露的未完成项（有数字支撑）：** ① 页面标记为隐藏后星球仍在渲染（实测隐藏前后各 1s 的 rAF 帧数 11 → 12），没有「不可见时暂停装饰动画」；② 反复开关后监听器/观察器计数仍在增长（net listeners 88 → 星球×10 后 809 → 设置×10 后 2119；ResizeObserver 4 → 14 → 54），**是否挂在长生命周期目标上并真正泄漏尚未定论**（当前只统计创建/移除次数，未逐目标核对）；③ 关闭后中心点 `elementFromPoint` 命中的是悬浮球内部图形（`ellipse`），无覆盖层残留；④ 星球每次打开都重建整个 three.js 实例（冷启动实测 1.5–3.4s）、侧栏过渡期间逐帧 resize+render，仍未优化。
- **性能优化第一批（2026-09-15，按上面证据做）：** ① **不可见时暂停渲染**：`usePlanetScene` 监听 `visibilitychange`，隐藏时 `cancelAnimationFrame` 停掉渲染循环、恢复时重置时间基准（避免暂停时长被当成一帧 dt 造成跳变），并暴露 `setPaused()` 供调用方使用；实测把页面标记为隐藏后，同一页面 1s 采样从星球在绘时的 **12 帧** 变为 **102 帧**（重负载消失 → 渲染循环确实停了）。② **resize 去重**：画布尺寸没变化（或 `display:none` 导致 0×0）时不再 `setSize` + 补帧，省掉侧栏过渡期间的重复清缓冲/重绘。③ 复测：生成中打开星球/选话题/展开侧栏 **12.9 → 15.1 fps**、管理列表旋转与连续选择 **11 → 14.6 fps**（软件渲染下星球仍是最重场景，属于填充率/着色器成本，真机 GPU 结论待测）。④ **监听器净增长已定性为「不是泄漏」**：按目标类型细分后，窗口与文档的净监听器反而下降（window net 14 → −25、document net −7 → −218）；元素监听器净增 2451 个，但 1743 个曾绑定监听器的元素里 **只有 40 个仍在文档中**，其余 1703 个已随 DOM 移除（可回收）。ResizeObserver 计数增长只反映构造次数，各处在 `onUnmounted`/`onScopeDispose` 里都有 disconnect（按代码检查，未在运行时验证 disconnect 调用次数）。⑤ 仍未做：星球**实例复用**（现在每次打开仍重建 WebGL 场景，冷启动 1.5–3.4s；ConversationView 目前用 `:key` 保证「旧回调不关新页面」，改成常驻复用需要单独一轮验证）。
- **Implementation（2026-09-14 任务04 收尾 · 设置页移动与数字控件）：** 进入设置改成整页只做短淡入、不再整体位移（去掉 `translateY(2px)`）；
  切分类只让右侧内容短淡入（`panel-in`，左栏与页头保持不动，面板仍用 `v-show` 保留，切分类不重建表单、不丢未提交草稿）。
  `QNumber` 新增 `unit` 属性，维护间隔直接显示「24 小时」；加减按钮宽度 22px→30px 并加 `touch-action: manipulation`。
  实测：入场期间 8 次采样 transform 全为 `none`，左栏位移 0.0/0.0、页头位移 0.0，右栏动画名 `panel-in`，加减宽 30px。

<a id="ev-m11"></a>

### M11 — 前端

- **Status：** completed
- **Implementation：** `frontend/src/views/`（对话页、星球页、设置页、调试页）、`frontend/src/components/`、`frontend/src/stores/`、`frontend/src/planet/`、`frontend/src-tauri/`（桌面壳）。2026-09-12 稳定化：审批失败保留待审批项并可重试（失败 ≠ 已授权）、锚点切换以后端成功为准、token 用量按 `turn_id` 归属、流式 Markdown 增量渲染、流式自动跟随（上翻即停）、QNumber 统一 commit 语义、设置页分区反馈与凭据留空不清除、星球详情竞态防护、浮动组件单击不贴靠且 resize 保持贴靠关系。
- **Implementation（2026-09-15 第三阶段 · 状态表达与事件收口）：** 事件集合与后端 `EventType` 完全一致（守卫测试 `backend/tests/test_event_protocol.py`：集合相等、每个事件都有生产者、都必须被前端消费）——删掉 `MEMORY_INJECT`（前端写了 case、后端从来不发；普通用户不需要知道「注入了 4 条记忆」，开发者改看 `/debug` 的单轮 `injection`），补上 `TOOL_START` / `TOOL_CREATE_STATUS` / `KNOWLEDGE_CANDIDATE` / `CREDENTIAL_STATUS` / `FALLBACK` / `APPROVAL_RESULT` 的消费分支。工具卡变成「开始时立刻出现运行中、结束时按 `call_id` 原地更新」（不再等结束才可见、不再出现重复卡，并显示耗时与失败结论）；`SUBAGENT_STATUS` 独立成「独立任务」卡（不再混进普通工具卡，按 `task_id` 原地更新）；工具创建是一张卡（`ToolCreationCard.vue`）；高影响知识候选在**回答完成之后**以低干扰卡片出现（`KnowledgeCandidateCard.vue`，保存 / 修改 / 忽略，修改是很轻的内联编辑）；全局只保留一句整体状态（正在处理 / 正在使用工具 / 等待你确认 / 正在处理独立任务 / 正在整理独立任务的结果），不再暴露内部事件名；审批弹窗新增「授权范围：仅这一次 / 长期生效」并优先显示具体访问清单。
- **Tests（2026-09-15 追加）：** `stores/__tests__/phase3Cards.test.ts`（TOOL_START→TOOL_END 同一张卡、独立任务按 task_id 更新、工具创建按 group_id 推进、候选只在 TURN_END 后出现、凭据/降级提示不含内部标识、notify 轮不清排队标记）、`components/__tests__/MessageStream.test.ts`（整体状态文案与「不出现内部事件名」）
- **Implementation（2026-09-28 凭据表单统一）：** 首次引导的「连接模型」与设置页的凭据弹窗改为**同一个组件**
  （`frontend/src/components/credentials/CredentialForm.vue` + `services/credentials.ts` 的 `useCredentialForm`），
  默认值、校验与提示语不再有第二份实现。基础区只保留厂商（可搜索的 `QCombo`）、API Key（可显隐）、用途
  （默认「主对话」，可点「修改」多选）与「取消 / 保存」；地址、协议、模型、显示名称、用量上限、自定义标签与
  只读的内部标识都收进默认收起的「高级设置」。主按钮固定「保存」（执行中「保存中…」+ 独立的进度/结果区，
  提交期间禁用按钮并中断旧请求：关闭表单、切换厂商或改 Key 之后，旧结果不会覆盖新状态）。选厂商即补齐地址、
  协议与建议模型；「其他 / 自定义服务」直接展开必填项；拿不到模型列表时可手填。凭据卡默认只给结论
  （名称/厂商、模型、中文用途、当前默认标记、启用状态与验证状态），地址/内部标识/版本/审计收进详情，
  常用入口是「编辑」与「更多操作」，「换钥」改名「更换 API Key」（先验证新 Key 再原子替换，失败保留原凭据）。
  文案明确：在 QIO 里撤销或删除凭据**不会**吊销厂商账户里的 API Key。
- **Implementation（2026-09-28 续 · 引导页合并按钮）：** 首次引导「连接模型」这一步只有一个主按钮：
  该保存时它是「保存」，保存并验证通过后自动进入下一步；已经有可用凭据又没在填新的时它是「下一步」。
  「跳过」只在它比主按钮多做一件事时才出现（确实有一份没保存的填写）：已有可用凭据且没在填新的时，
  「跳过」与主按钮是同一件事，因此只保留主按钮；没有任何可用凭据时它仍是「先不配，往下走」的出口。
  表单自己那一行「取消 / 保存」在这一步隐藏（`showActions=false`，由引导页调用表单的 `submit()`）。
  验证没通过就停在原地，原因与「重试验证」显示在表单里。同一个表单里如果**已经写过库**，
  后续的保存一律作用在那条记录上：钥匙没变 = 只重试验证（不写库、不涨版本），钥匙变了 = 原子替换
  （失败保留原凭据），改地址/协议仍要求显式确认 —— 避免「改掉打错的 Key 再点保存」意外新建第二条凭据。
- **Implementation（续 2026-09-14 体验轮）：** 复制的诚实反馈（剪贴板不存在/写入失败一律显示「复制失败」，不再假装成功）、草稿连续（输入草稿存 `session.draft`，切页不丢；发送失败回填草稿并撤掉未获受理的乐观消息）、排队请求失败不再清除仍在运行的任务状态、只有本机发送才把消息流拉回底部（后台任务开始不打断向上阅读）、星球详情加载失败独立可见且可重试（与「从这里继续」的错误分开）、QNumber 手输在真实父组件绑定下也会在失焦/回车时提交一次、知识页筛选框有可见标签与「全部」回退项。动效：设置与星球出现/消失 170–260ms、星球相机 420–460ms、边栏重新居中和宽度过渡同时发生、脚本相机补间遵守 `prefers-reduced-motion`。设计规则同步在 `docs/superpowers/specs/2026-08-09-qio-frontend-design.md`。
- **Implementation（2026-09-14 状态一致性补齐）：** 阅读位置随会话保留（上翻阅读 → 设置/星球 → 返回恢复到原位置，恢复期间的程序性 scroll 不参与跟随判定；容器未完成布局时重试有上限）；设置页记住上次分类与分类列表滚动位置（存 ui store，仅同次运行期）；星球首次数据加载失败有可见失败条与重试；四个设置保存路径（记忆/对话深度/搜索/维护）加请求归属序号，旧响应不回填、不用陈旧成功盖住新的失败；起点请求在页面已关闭时失败会回到对话页可见；代码复制按钮每个独立计时（连续复制不同代码块各自复位）、失败时选中代码作为手动复制退路、`@media (hover: none)` 下默认可见（触屏可发现）；审批失败后焦点回到对话框。
- **Implementation（2026-09-14 动画与反馈统一）：** 动画参数按用途分层落到令牌（按下 80ms / 开关选中 150ms / 菜单弹窗 170ms / 设置打开 220ms / 返回 170ms / 侧栏 210ms / 星球打开 300ms、关闭 200ms / 聚焦 320ms 且短距离 0.6×，曲线 `--ease-out` 打开、`--ease-in` 关闭），并去掉唯一的 `transition: all`；菜单与弹窗补齐出现与退出（退出结束从 DOM 移除，菜单退出期间不拦截点击、模态退出期间保留遮罩拦截），折叠的队列列表也补了短过渡；新增「跟随系统 / 标准 / 减少动画」偏好（`localStorage(qio-motion)` + `html[data-motion]`），CSS 过渡与星球相机补间读同一份结果、运行中切换立即生效，减少动画或时长为零时跳过退出阶段；按钮按下反馈立即开始（`.qio-btn/.qio-select/.opt/.tag-chip/.qio-btn` 独立 80ms 位移），处理中用 `min-width` 固定尺寸避免周围跳动，开关「关闭」与「禁用」视觉上区分；运行中任务与排队项分别用「停止」「取消排队」，取消请求期间显示等待确认、失败留下可见错误；队列项的旧 `TURN_END` 不再结束当前运行状态；流式正文标记 `aria-busy` 且不设 live 区域（不逐字播报）。
- **Implementation（2026-09-14 聊天布局与阅读连续性）：** 对话内容改为**一条居中内容列**（860px）——回答与用户消息同列左右对齐，不再分别贴窗口两端，长文仍受 68ch 行宽限制；输入区固定在内容列正下方（中等窗口为星球入口留通道，≤899px 整宽贴底），默认中性边框 + 较轻阴影，聚焦只加强外框一层（内层 textarea 不再叠边框与光晕）；底部留白仍按输入区高度动态预留，实测滚到底时最后一条内容在输入区上方。滚动：上翻阅读时出现「回到最新消息（N）」，点击才滚动并恢复跟随；自动滚动改用可被滚轮/触屏中断的 rAF 短滚动；贴底前**再次确认用户意图**（布局等待期间用户上翻就不滚）；等待布局与恢复位置都不再依赖固定延时。生成状态只表达可观察阶段：已提交且无助手内容时「已提交，等待模型响应…」，有增量后由流式气泡表达「正在生成」，等待动画只在回答附近播一次（任务列表改静态「运行中」标记）；新消息最多一次 170ms 入场（历史消息不带），长回答积压超过 200 字时该段显示压到 600ms 内追上已到达内容；已取消条目提升到 opacity .75 保持可读。
- **Implementation（2026-09-14 阅读位置收尾）：** 两处「阅读位置」缺口修掉：（1）**本机发送被后端拒绝时把阅读位置放回发送前**
  （新增 `session.sendRejectedSeq` 信号 + 发送前快照；被拒时不进入跟随、「回到最新消息」的虚假未读数作废；用户在请求途中自己滚过则不强行放回。
  实现上必须从判定那一刻起就忽略 `scroll` 事件，否则贴底补送的迟到 `scroll` 会把状态重新判成跟随、把位置冲回底部）；
  （2）**「回到最新消息」在长对话里不再停在半路**（虚拟列表滚动中逐条测量使总高度持续变大，平滑滚动改为每帧重算目标，实测从「距底部 5346px」变为 0）。
  验收脚本同步校准：`A5` 断言恢复为「阅读位置不变」，测试事件的 `turn_id` 每次运行唯一（后端会重放最近事件，固定 id 会让上一轮的 `TURN_END` 混进来），
  `A3/A5` 发送前 `Esc` 收起重放出来的「等待确认」窗口。综合验收 19/19 通过。
- **Tests：** `frontend/src/**/__tests__/*.test.ts`、`frontend/src/smoke.test.ts`、`frontend/src/styles/tokens.test.ts`
- **Implementation（2026-09-15 状态真实性）：** 最终回答的唯一权威来源是 `TURN_END.final_content`：最后一条是「工具前说的中间话」时不再被当成最终答案，`TURN_END` 没有内容时也不会把中间话升级成答案（`stores/events.ts` + `stores/session.ts::applyFinalAnswer` / `markLastAssistantInterim`，中间话始终带 `interim` 并以「◈ 过程」呈现）。`ERROR` 只显示错误、不再结束界面上的 turn（结束只认 `TURN_END`），同一 turn 的重复 `TURN_END`（重连重放）只生效一次。历史读取有 `idle/loading/ready/error` 状态：失败时保留已加载的消息并在对话顶部给「历史记录暂时无法读取 + 重试」（安静的一行，不是错误横幅）。提交后立即用 POST 返回的 `turn_id` 打开停止能力。取消的结局在顶部安静地写「已停止」，不当错误。
- **Implementation（2026-09-15 桌面边界）：** Markdown 链接按协议白名单渲染（只允许 `https/http/mailto`；`javascript:`、`data:`、`file:`、`vbscript:`、协议相对地址、含控制字符的伪装一律退化成纯文本，见 `frontend/src/utils/externalLink.ts`），点击外链不再让 WebView 自己导航而是走 Tauri 官方 open（`plugin:shell|open`），打开失败有可见反馈；`tauri.conf.json` 的 `csp` 从 `null` 换成生产最小权限策略 + 独立的 `devCsp`（字体/图标是 `self` + `data:`，本机后端与 SSE 走 `connect-src http://127.0.0.1:*`）。
- **Known limitations：** 桌面壳只在 Windows 上验证过；应用内浏览器有模块缓存，改前端后需带 `?fresh=N` 强刷。斜杠命令体系未实现。代码块复制仍依赖 `navigator.clipboard`：受限 WebView 下写不进去时现在会显示「复制失败」并选中代码留出手动复制退路，但不保证写入。草稿、阅读位置、设置分类与**非敏感表单草稿**只活在**当前运行期内存**里（刷新页面不保留，也不跨设备）；凭据密钥一类敏感输入不进这份草稿。星球帧率未做过真实设备采样（只测量了状态变化与过渡时长）；聊天区的流畅度同样只有状态与时长测量，没有帧率曲线。后台审批的调度已按任务 04 重做：用户正在输入时不自动弹出（只亮出「有 N 项操作等待确认」入口，由用户主动打开），打开后可按 Esc／「稍后处理」收起并保留待办，焦点回到被打断的表单（实测凭据表单 `INPUT.qio-input`，未提交内容不丢）。仍未验证的是**后端确认成功出队**的端到端路径：假 `approval_id` 不被后端受理，成功出队后的焦点归还只有前端单测覆盖。「停止当前回答 / 取消运行条目」已统一为同一个对象（当前运行的任务），「取消排队」是不同对象、文案保持区分；三种取消的**事件顺序**仍未逐条实测。迟到 `TURN_END` 已加防护并有单测，但真实的取消与完成同时到达仍未在运行中的应用里复现。输入区改为与内容列对齐属于**默认布局变化**：输入区本身不可拖动、没有用户保存位置（星球/设置入口的浮动位置与贴靠未被覆盖，「还原默认布局」照旧）。
- **性能测量口径（2026-09-14 补测）：** 用页面内 rAF 采样记录帧间隔，环境是 **headless Edge + SwiftShader 软件渲染**，只用于发现卡顿、不代表真机 GPU。三段实测：滚动长对话 120.7fps（p95 8.4ms、>50ms 的帧 0）、长回复增量到达 105fps（p95 16.7ms、>50ms 的帧 0）、**星球打开/拖动/关闭 40.5fps（p95 91.8ms、>50ms 的帧 28）**。结论：目前唯一出现长帧的是星球 3D 场景，且处于软件渲染下；真机结论待任务 06 复测（可先评估把环球网格 128×96 降到 96×64，环宽按像素算，不受影响）。
- **触屏与键盘（2026-09-14 补测）：** 触屏用 CDP 合成触摸事件验证（非真机）：直接点复制入口得到「已复制」；向下滑动消息区后停止跟随并出现「回到最新消息」。消息区加了 `tabindex` + `aria-label`，键盘 PageUp 能滚动并停止跟随、End 回到最新；真机手势未验证。
- **星球展开/收起（2026-09-14 演示版）：** 用户反馈原时长「过快、过渡不连贯」，改为两段式：展开＝140ms 铺底 + 420ms 内容淡入/相机收敛（相机一开始就在接近最终构图，不再从远景小球放大）；收起＝180ms 收势（沿视线轻微后撤 + 星球降到 25% + 面板退场）+ 280ms 整体淡出后卸载。实测关闭 531–541ms（原 225ms）、减少动画下 9ms 直接卸载。演示开关 `?planetdemo=slow`（时间线 ×3）用于逐帧观察；**这组时长比任务 02 记录的动画参数更长，是按用户直接反馈调整的（规则同步在设计规范里）**。
- **Implementation（2026-09-14 任务05 星球：加载、选择与管理）：** 打开时按「起点未变就回到上次浏览的话题、起点变了以起点为准」定位（浏览记忆只在运行期内存，`composables/planetSession.ts`）；数据未回来显示「正在加载话题…」、失败显示原因 + 重试，懒加载 chunk 期间 `PlanetBoot` 立即铺底显示「正在打开星球…」，入口按下即 `scale(0.96)`。详情区改为三段式：顶部固定（页签/标题/搜索）、中部可滚动（话题列表自身滚动且高度封顶 42%，详情正文与它各自滚动）、底部固定操作区，浏览器实测操作区不随滚动移动、不覆盖正文（y 793.8 → 793.8，中部底边 794）。面板固定显示「浏览的话题 / 选中的片段 / 已生效的起点」三行，起点取自服务端返回的会话状态。话题点：悬停显示简短名称（移开即消失）、选中话题有持续可见的选中环（修掉了「用世界坐标写局部位置，环跑到球面别处」的坐标错误）、命中范围放大到屏幕 16px/14px、列表项可聚焦并用 Enter/Space 选择、Esc 先收边栏再收星球；辅助网格减弱（经线 45°→60°，透明度 0.35/0.18→0.22/0.1、0.13→0.07），球体结构/融合环/聚焦距离 2.25 未动。收起阶段整层 `pointer-events: none`，父级用「打开序号 + key + seq」保证关闭动画中的迟到回调不会关掉新打开的一层；知识/实体面板把「读取失败」「暂无记录」「没有匹配」分开，并提供重试与清除筛选。
- **Implementation（2026-09-15 第二阶段 · Planet 浏览景观）：** 星球改成窗口驱动：`VISIBLE_CAPACITY = 16`（正面可见约 8 个），数据层不再有「只显示前 16 个话题」的上限；`loadTopics()`（把全部话题聚簇后切前 16 个）被 `attachBrowse(session)` 取代，话题点来自固定容量对象池 `planet/dotPool.ts`，进出只改数据、不 new / dispose。旋转按方位角累计（0.4 rad 一步）推动话题流；**位置规则 = 打开时在整个球面随机铺开（`spreadPositions`）+ 拖动摇动时新话题在球体背面随机落点（`randomBackPosition`）+ 静止时窗口内位置完全不动**。真的掉头才把刚离开的话题连同原位置放回，继续同向旋转一律引入新话题。选中话题在查看期间锁定、不会被回收；搜索或列表命中的话题会注入展示窗口。相机后撤（planet 2.6→2.9、focus 2.25→2.6）并加**纵向限位 35°~145°**（`POLAR_LIMIT`，程序性相机移动同样受限），球体完整落在画面内、四边留白。开发构建里提供只读调试钩子 `window.__qioPlanetWindow()`（生产构建不注册）。
- **后续依赖：** 无下游。

- **任务 04/05 追加（2026-09-14）：** 审批弹窗改为按「它想做什么 → 会访问什么 → 会改变什么 → 为什么需要 → 验证了吗（已验证/未验证）→
  折叠的高级详情（策略指纹、逐条测试结果、raw params）」组织；高风险操作的批准按钮降调为中性实心（不再像品牌色在推荐你点），
  低风险才用主操作色；失败文案先给结论「未做出任何授权」。设置页补上保存模型标注（自动保存分区「修改后自动保存」、
  搜索分区「开关即时保存、数字参数点保存生效」）与「保存中…」等待态；输出速度保存失败不再只写控制台；
  关闭免密钥搜索且无博查/SearXNG 时说明「当前没有可用的联网搜索通道」。净白主题的 `--success/--danger/--warning`
  与 `--text-faint` 按实测调深（旧值在小字上只有 3.16–4.14:1，达不到 4.5:1）；`scripts/baseline/qa/contrast.mjs`
  客观审计现为 **0 项不达标**，另有 2 项「非文本边界」建议项未改（描边对页面底色约 1.6–1.7:1；输入框另有高对比聚焦态，
  加深全部描边会改动整体视觉语言，属待定取舍）。修掉两个状态真实性缺陷：①「从这里继续」切换话题后对话页不再停留在旧话题
  （新增 `session.setAnchorAndSync`：锚点真的变化才 `loadHistory()`；SSE `ANCHOR` 在 `turnRunning` 时不重载以免擦掉流式内容）；
  ②停止按钮在「已提交、服务端运行标识未到」期间不再显示为灰的「停止」（改为「准备中…」，拿到 `turn_id` 后才叫「停止」）。
  聊天页新增 `.skip-link`「跳到输入框」作为第一个键盘焦点位——实测每条消息的复制按钮会占满 Tab 顺序（前 8 个停靠点全是它）。

<a id="ev-m12"></a>

### M12 — 离线维护任务

- **Status：** completed
- **Implementation：** `services/maintenance.py`（矛盾扫描、Dreaming 整理、轨迹→工具候选）、`prompts.py`
- **Tests：** `backend/tests/test_m12_maintenance.py`、`test_m12_trace.py`
- **Known limitations：** 属离线任务，不在运行时关键路径上；失败被隔离，不影响主循环；需要模型调用时走主循环凭据。
- **后续依赖：** 无下游。

---
