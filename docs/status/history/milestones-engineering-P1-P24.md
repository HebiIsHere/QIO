<!--
历史归档 A05 — milestones-engineering-P1-P24.md
本文件是历史开发记录，不是现行状态或指令。原文迁自基线 docs/status.md 第 565–1532 行（LF 规范化）。
只新增本说明与显式 HTML 锚点；原始正文未改写、未重排、未删减。旧命令/旧分工/旧约束/旧状态只适用对应时期。
A01 唯一例外：原文以 docs/ 为基准的 performance/... 相对链接（9 个原始行、18 个链接、14 个不同目标），迁移后前缀改为 ../../performance/... 以恢复原目标；逐条记录见 README 链接修正表。
-->
> **历史资料，不是现行状态或指令。** 本文件是历史开发记录，原文迁自基线 `docs/status.md` 的连续行范围；旧命令、旧分工、旧约束、旧状态只适用对应时期，不代表当前实现、当前待办或现行规则。现行状态见 [当前实现](../features.md)、[当前限制](../limitations.md) 与 [历史索引](README.md)。

<a id="container-engineering-strengthening"></a>

## 工程强化

以下不是产品里程碑，而是对已实现能力的重构与加固，按引入顺序编号。

<a id="ev-p1"></a>

### P1 — Turn Runtime 边界与并发契约

- **Status：** completed
- **Implementation：** `core/turn.py`（`TurnContext` + `TurnManager`：主 turn single-flight、FIFO 排队、可取消，**并且是 turn 生命周期的唯一事实源**）、`services/turn_orchestrator.py`（单轮流水线）、`POST /api/turns`（受理即返回 `turn_id`）、`POST /api/turns/cancel`
- **Implementation（2026-09-15 生命周期协议）：** 一个被受理的 turn **恰好**产生一次 `TURN_START` 与一次 `TURN_END`（终态 `completed / failed / cancelled / unavailable`，由 `TurnManager` 在 `finally` 里收口），任何异常路径都不会再让界面停在 running；`POST /api/turns` 不再只回 `accepted`，而是同步返回 `{turn_id, status}`，前端不必从 SSE 里猜请求身份。`AgentLoop` 不再发 `TURN_START` / `TURN_END` —— 它同时被 subagent、维护任务、工具开发流水线复用，以前一个子 agent 的 `TURN_END` 会把用户的主 turn 提前结束。取消（`TurnContext.cancelled`）在「模型调用前后 / 工具调用前后 / 下一次迭代前 / 持久化最终回答前 / 收尾记忆处理前」逐点检查：取消后不再发起新的模型或工具调用、不保存后续内容为正常最终回答、不推进锚点、不做记忆整理，`TURN_END.status = cancelled`；底层 HTTP 请求无法物理中断，但返回值会被丢弃。
- **Tests：** `backend/tests/test_turn_manager.py`、`test_turn_concurrency.py`、`test_turn_identity_events.py`、`test_turn_cancel_api.py`、`test_turn_no_duplicate_query.py`、`test_tool_event_isolation.py`、`test_turn_lifecycle_protocol.py`（四种终态各恰好一个 `TURN_END`、无凭据 → `unavailable`、收尾阶段抛错仍收口、取消不落库）
- **Known limitations：** 这是「可靠的单飞主 Agent + 明确排队」，不是多用户并发 Agent Server。契约细节见 `architecture.md` 的并发契约一节。
- **后续依赖：** P2 的 Trace 以 `turn_id` 为主键。

<a id="ev-p2"></a>

### P2 — Trace 与可观测性

- **Status：** completed
- **Implementation：** `trace/model.py`、`trace/store.py`（`turn_traces` 表）、`trace/recorder.py`、`trace/redact.py`（统一脱敏）、只读 API `/api/traces`、前端 `/debug` 视图
- **Tests：** `backend/tests/test_trace_store.py`、`test_trace_api.py`、`test_trace_redact.py`、`test_trace_turn.py`
- **Known limitations：** Trace 存的是标识、摘要预览与计数，不是完整 prompt；默认脱敏后才是 safe-to-inspect，不要往里塞原文。
- **后续依赖：** 无下游；是调试与未来 eval 的事实来源。

<a id="ev-p3"></a>

### P3 — Context 预算、衰减策略与 Eval 框架

- **Status：** completed
- **Implementation：** `services/token_budget.py`、`services/decay.py`、`services/params.py`、`agent/eval/`（`topic_eval.py`、`retrieval_eval.py`、`run.py`）、数据 `backend/evals/`、基线 `backend/evals/baseline.json`
- **Tests：** `backend/tests/test_token_budget.py`、`test_decay.py`、`test_eval_regression.py`
- **Known limitations：** 评测集是小型、确定性、离线数据集，指标用于**防退化**，不代表生产质量；它不在运行时关键路径上，跑评测失败不应阻塞对话功能。
- **后续依赖：** 调整 topic/retrieval 阈值前应重跑并对比基线。

<a id="ev-p4"></a>

### P4 — 工具能力安全、沙箱与执行策略

- **Status：** completed
- **Implementation：** `tools/policy.py`（能力分级 + 指纹）、`tools/sandbox.py`（按策略收紧）、`tools/approval.py`（能力展示；审批绑定 turn/session + 过期 + 摘要 + 单次使用）、`services/tool_router.py`（缓存与条件暴露）
- **Implementation（2026-09-15 命令与文件边界）：** 命令模型拆成两个工具：`run_program`（`program + argv`、`shell=False`、只读程序白名单 + 参数校验，白名单内可自动执行）与 `run_shell`（交给系统 shell 的自由命令，**每次都要审批**，`plan` 模式直接拒绝）。`ComputerSandbox` 新增 `classify_argv` / `shell_verdict` / `command_verdict_for_program`：含 `| > && ; $(` 等元字符的命令至少 DANGER，修掉「按字符串前缀判安全、却把整条字符串交给 shell」的错配。文件工具统一 `resolve → containment(ComputerSandbox.root()) → 权限判定 → 执行`：相对路径与省略参数以工作区根为基准（不再用 `process.cwd()`），`..`、根外绝对路径、指向根外的 symlink/junction（含嵌套）都只能走审批；`fs_find` 不再沿符号链接目录走出根外。
- **Tests：** `backend/tests/test_tool_policy.py`、`test_computer_sandbox.py`、`test_tool_router_cache.py`、`test_tool_router.py`
- **Tests（2026-09-15 追加）：** `test_shell_boundary.py`（链式命令不得判低危自动执行、`run_shell` 永远要审批、`run_program` 参数校验）、`test_fs_containment.py`（默认根不是 cwd、`..`/根外绝对路径/symlink-junction 逃逸）、`test_approval_binding.py`（单次使用、过期、错 turn/session、摘要不符）
- **Known limitations：** 见 `architecture.md` 的沙箱安全契约；扩大能力必须重新审批，不能沿用旧授权。
- **后续依赖：** M10 的工具创建流程依赖这一层的策略判定。

<a id="ev-p5"></a>

### P5 — Provider 边界、依赖锁定与 CI

- **Status：** completed
- **Implementation：** `adapters/errors.py`、`adapters/base.py`（`finish_reason`）、`backend/uv.lock`、`.github/workflows/ci.yml`、`scripts/setup_env.ps1`
- **Tests：** `backend/tests/test_adapter_contract.py`、`test_adapter_errors.py`、`test_embedding_identity.py`；CI 本身在 push / PR 上执行
- **Known limitations：** 后端本地只在 Python 3.12 验证过，3.11 由 CI 矩阵验证；CI 只对 Rust 做 `cargo check`，不产出完整 Tauri 安装包。
- **后续依赖：** 无下游。

<a id="ev-p7"></a>

### P7 — 集成验收（Dogfooding / E2E / 视觉）

- **Status：** completed
- **Implementation：** 无新增产品功能；本阶段以验证为主，产出 4 个修复：`agent/tools/sandbox.py`（超时终止子进程 + 清理不再抛异常）、`agent/tools/runtime_tools.py`（输出按策略截断）、`frontend/src/components/MessageStream.vue`（悬浮星球不再遮挡消息）、`scripts/e2e-checklist/run_memory_tests.py`（陈旧 API / 缺判空 / 断言污染 / 陈旧 fixture / 外键清理）。
- **Tests：** `backend/tests/test_p7_*.py`（8 个文件），其中两个沙箱回归做了红绿验证；端到端见 `scripts/e2e-checklist/run_memory_tests.py`。
- **Known limitations：** 完整报告与未修项见 `docs/release-qualification.md`。
- **后续依赖：** 无下游；结论供后续迭代参考。

<a id="ev-p8"></a>

### P8 — 本机 API 边界与 turn 生命周期协议

- **Status：** completed
- **Implementation：** `api/auth.py`（`SessionAuth`：会话令牌校验 + origin/Host 策略 + 一次性 SSE ticket）、`api/server.py`（认证中间件、CORS 白名单、`/api/instance`、`/api/events/ticket`；`/api/events/test` 只在开发模式注册）、`config.py`（`QIO_SESSION_TOKEN` / `QIO_SESSION_TOKEN_FILE` / `QIO_DEV_INSECURE` / `QIO_ENABLE_TEST_EVENTS` 与 origin 白名单）、`frontend/src-tauri/src/main.rs`（随机空闲端口 + 后端生成会话令牌写入用户私有临时文件 + `qio_backend_info` 命令把 `{port, token}` 交给自己的 WebView）、`frontend/src/services/backend.ts`（地址与令牌解析，不再硬编码端口）、`api/bus.py` + `api/events.py`（线上 `id:` 行与 cursor 重放）
- **Tests：** `backend/tests/test_api_auth.py`、`test_sse_replay.py`、`test_credential_endpoint_api.py`
- **Known limitations：** 桌面壳的随机端口与令牌交接只在 Windows 上验证过；未在真实打包产物里跑过完整验收。开发脚本 `scripts/e2e_up.py` 默认仍以显式开发豁免（`QIO_DEV_INSECURE=1`）启动，并用 `--secure` 提供带令牌的口径；直接 `uvicorn agent.main:create_app --factory` 且不设任何环境变量时后端会自建令牌并拒绝所有未带令牌的请求（fail-closed，日志里只打印提示、不打印令牌）。
- **后续依赖：** 无下游。

<a id="ev-p9"></a>

### P9 — 第四阶段：视觉统一、交互收口与动效语言

- **Status：** partial
- **Implementation：** `docs/superpowers/specs/2026-09-15-visual-language-phase4-design.md`（规范 v3）；
  `frontend/src/styles/tokens.css`（三层动效 `--mo-1/2/3-*`、曲线集 `--ease-1/2/3-*`、位移 `--shift-*`、晶体玻璃 `--glass-*`）、
  `frontend/src/styles/base.css`（组件原语 + 过渡工具类 + 重写的 reduced-motion 语义）、
  `frontend/src/components/planet/PlanetOrb.vue`（入口小球 = 全屏 Planet 的压缩态）、
  `frontend/src/components/ui/QConfirm.vue`（取代原生确认框的确认层）
- **Implementation（本阶段改了什么）：** 把前三阶段已建立的能力收敛到同一套视觉/交互/动效语言：
  ① 动效分三层（高频简洁、中频柔顺、低频优雅），旧 `--dur-*` 全部降级为别名，页面组件不再散落硬编码值；
  ② Planet 入口小球改成 Planet 本体的压缩态，进入/退出是同一个对象的连续长大与收缩（不再是两个组件淡入淡出）；
  ③ 晶体玻璃材质只用于高层级空间浮层；
  ④ 卡片家族（Approval / Tool Creation / Subagent / 知识候选 / 工具调用）统一骨架与状态表达，状态原位推进；
  ⑤ 原生 `confirm` / `alert` 全部替换为按危险程度分档的确认层；
  ⑥ Knowledge / Entity / Topic Detail 改为「默认阅读、按需编辑」；
  ⑦ reduced-motion 从「全部瞬切」改为「保留淡入淡出、去掉位移与弹性」。
  2026-09-20 追加（用户实测反馈 + 一个死结）：
  ⑧ 星球「变大」的起点改用布局值计算（此前第二次打开会因为残留缩放把起始尺度算成 ≈1，
  表现为「星球直接出现、没有变大」）；⑨ 铺底与长大/收拢改成同一刻起止，对话页随星球渐隐渐显；
  ⑩ 审批在后端已不存在（404）时标记为失效并给一个「知道了」，不再留成永远点不掉的待办
  （其它失败仍保留待办并可重试）；⑪ `.planet-view` 整层背景改为透明（此前它自带不透明底色，
  一挂载就把对话页盖死，导致「对话页随星球渐隐」根本不可见 —— 只有铺底这一层负责遮盖）；
  ⑫ 收起不再做相机后撤（那是旧编排「收势 + 整层淡出」的遗留物，会让收起出现两段缩小：
  相机后撤一段、星球层缩回入口一段；现在收势只降密度、退浮层，体量收缩只有一段）；
  ⑬ **入口小球改为真实星球渲染**（用户要求）：关闭星球时把同一个场景缩到入口尺度常驻渲染
  （慢速自转、低帧率、展开后聚焦当前话题），不再是另画的 2D 压缩态；代价是 three.js 会在对话页
  懒加载并常驻（空闲挂载、正在对话时不抢主线程），WebGL 不可用时仍退回 2D 压缩态；
  ⑭ 打开延迟回到设计值：已预热时不再等数据刷新（点击 → 开始长大 1240ms → 391ms，
  点击 → 场景接管 1891ms → 915ms，设计值约 920ms），展开结束之后才聚焦当前话题；
  ⑮ 收起星球时右侧话题栏**一起退场**（收势阶段宽度收到 0、透明度 0，球态下不出现）——
  此前它只由 open/entered 驱动，会留在对话页上（用户实测反馈）；
  ⑯ 进入星球只剩**一段**动作：聚焦与长大同刻开始、同刻收束，并去掉人为的「激活等待」
  （此前先放大进入、再回正，用户实测反馈为两段动画）；⑰ 入口小球拖动松手后**本体跟着贴边**
  （此前只跟随内联 style 变化，而贴边是 CSS 过渡，本体停在原地再闪现），并按用户要求去掉
  「话题星球」文字标注（保留 title / aria-label）；⑱ 入口小球改为**按自身分辨率渲染**
  （球态画布 = 108px、scale≈1），不再把全屏渲染缩到 ~10% —— 那会让 1 像素宽的轮廓
  被打成断续的点。配套 `renderer.setSize(w, h, false)`：不让 three 写内联尺寸样式；
  ⑲ 球态的**环宽按球体屏幕直径成比例**（0.75%，保底 1.3px）—— 此前为了「看得见」用了固定 1.7px，
  相对粗度是全屏的 2.7 倍，小球看起来是一圈圈加粗的同心环而不是缩小的星球；
 ⑳ 收起与球态共用同一个密度常量 `BALL_REVEAL`（此前收起设 0.12、球态 0.55，
 交接那一帧点阵与网格会突然冒出来，用户实测「最后一帧和缩小状态完全不同」）。
  ㉑ **收缩尾段改在球自己的分辨率下渲染**：屏幕上球直径降到入口球的 1.35 倍时，星球层切到
  入口小球那套布局（画布 108px），并用当前 computed transform 反算球此刻的屏幕几何写回新坐标，
  之后每帧用**同一条令牌曲线**（新增 `frontend/src/utils/easing.ts` 求值）推进到终点 ——
  只有「画布 CSS 尺寸 = 屏幕尺寸」才是真 1:1（把绘图缓冲改小只会更糊）。换布局那一帧实测
  球心偏离应有轨迹 0.01px、半径单帧零回升（新增验收 S2.19）。
  ㉒ **环宽补偿改为「渲染前按当时几何现算」**：视图只交「环在屏幕上的目标宽度」
  （`setRingScreenWidth`），补偿倍数由 `usePlanetScene.applyRingWidthCompensation` 用渲染那一刻的
  `画布 rect 宽 / 布局宽` 现推。起因是用户实测「缩小途中闪一下」——尾段换布局时补偿倍数还是旧约定下的
  ≈2.0（对应整层缩放 0.13），而画布已变成 1:1，那一帧的环被画成 10px 宽的实心斑；
  改成现算后这类「几何与补偿错配」结构上不可能再出现（新增验收 S2.20，逐帧画面复核见
  `scripts/baseline/qa/planet-flash-probe.mjs`）。
  ㉓ **打开时以「当前在聊的话题」为中心**：定位规则由「起点没变就回到上次浏览的话题」改成
  「当前话题优先、浏览记忆只兜底」—— 用户要求「打开前它不在最中心，就在打开的过程中转到中心」。
  旋转本来就在长大过程中发生（实测锚点从偏离 162px 收到 1px，收束点在长大进度 96–99%），
  缺口只是被浏览记忆顶掉了。新增验收 S2.21（对着修复前规则确认会红）。
  ㉔ **收起时也转：转回「打开前的朝向」**：`markReturnOrientation()` 在展开聚焦**之前**记下球体四元数，
  `rotateBack(maxMs)` 在体量收缩段同刻发起，时长按夹角缩放并封顶在 `--mo-3-collapse`
  （超出会和球态自转抢同一个四元数）；曲线用对称的 `easeInOutCubic`，所以收起正好是展开的时间倒放。
  新增验收 S2.22（实测展开 159°、收起首帧仍 159°、末帧 4°），单测 +1。
  代价：大角度会在窗口内转得较快（159°/420ms ≈ 6.6 rad/s）。
- **Tests：** `frontend/src/styles/tokens.test.ts`、`frontend/src/styles/primitives.test.ts`（令牌与降级语义）、
  各组件既有 `__tests__` 的家族契约断言；真实界面验收脚本 `scripts/baseline/qa/phase4.mjs`
- **Known limitations：** 见本文末「尚未完成」里的第四阶段条目。摘要：工具创建卡只做了家族语言统一
  而没有真实端到端跑通；Planet 关键转场只在无头软件渲染（swiftshader）下逐帧验证过，
  真机 GPU 帧率与触控板手势未验证；动效手感未经真人评审；首次打开的 WebGL 冷启动耗时未优化。
  本阶段没有新增后端能力，也没有改变任何状态机。
- **后续依赖：** 后续新增界面必须复用本阶段的令牌与组件原语，不允许再引入新的视觉语法。

---

<a id="ev-p10"></a>

### P10 — 全工程稳定性、逻辑一致性与性能修复

- **Status：** completed
- **Implementation（turn 状态模型）：** `core/turn.py` 的 `TurnContext.status` 明确区分
  `accepted` / `queued` / `running` 与终态；**只有真正开始执行的 worker 才发 `TURN_START`**。
  终态单向：进入 `TERMINAL_STATUSES` 之后不再变化。被取消的 queued turn 变成 tombstone ——
  仍留在底层 `asyncio.Queue` 里，但 worker 取到它会直接跳过（不占用 active、不发任何 turn 事件），
  并且在取消那一刻就兑现它的等待者。`TurnManager.shutdown()` 按「停止受理 → 处理排队 turn
  → resolve pending futures → 取消 worker → 清理」的顺序收尾，`wait()` 超时也会摘掉 waiter。
- **Implementation（前端 turn 状态）：** `frontend/src/stores/session.ts` 拆出
  `activeTurnId`（**只由 `TURN_START` 或后端 `TURN_QUEUE` 快照里的 running 写入**）与
  `queuedTurnIds`；`send()` 不再把 POST 返回的 `turn_id` 当成 active。`stopActiveTurn()`
  已知 active 时精确取消它，还不知道 turn_id 时改为 `POST /api/turns/cancel`（后端只取消 active），
  绝不误伤排队消息。`TURN_END` 归属规则重新审查为：属于当前 active 的必须生效、属于从未开始的
  queued turn 只清理排队登记、active 未知时按去重表收敛、其余迟到事件忽略。
- **Implementation（用量与预算）：** 新增统一内部模型 `ModelUsage(input_tokens / output_tokens /
  total_tokens)`，供应商差异（OpenAI 的 `prompt_tokens/completion_tokens`、Anthropic 的
  `input_tokens/output_tokens`、文本兼容档）全部在 Adapter 层归一化，`AgentLoop` 不再读供应商字段。
  `USAGE` 事件在保留原有 `tokens`（= 输出 token）的同时给出 input / output / total。
  **默认不再使用整轮累计输出 token 作为强制停止条件**（`DEFAULT_TOKEN_BUDGET = 0` 表示不限），
  用户显式配置的预算仍然严格执行；迭代上限、重复失败护栏、provider 自身窗口与单次输出上限照旧。
- **Implementation（上下文预算）：** Adapter 新增 `system_prompt_text()` /
  `protocol_overhead_tokens()` / `tools_in_prompt`，`services/turn_orchestrator.py` 的
  `adapter_prompt_costs()` 把 system prompt（text 档含全部工具说明）、协议开销与工具定义
  真实计入 `TokenBudgetPlanner`，不再恒为 0，也不会把已经拼进 prompt 的工具说明重复计一遍。
- **Implementation（Adapter 生命周期）：** `AppContext` 缓存 adapter / 底层 HTTP client
  （键为凭据 id + 版本 + 端点 + 模型），同一凭据不再每个 Turn 重建连接池；Anthropic 能力探测
  按凭据缓存（默认 1 小时），凭据轮换立即失效；`create_app` 的 lifespan 在关闭时统一 `aclose()`。
- **Implementation（Subagent / EventBus）：** `tools/task_manager.py` 改为「提交即 queued、
  **拿到执行名额之后**才 running」，`await_result` 所有出口清理 waiter，任务记录有数量与 TTL 上限
  并在回收时释放 `full_content`。`api/bus.py` 的订阅者缓冲改为有界：同一 `(类型, turn_id)` 的
  `ASSISTANT` / `USAGE` 只保留最新（累计语义），溢出时先牺牲这类可合并事件，
  `TURN_START` / `TURN_END` / 审批 / 工具生命周期等关键事件优先保留。
- **Implementation（记忆检索与向量）：** `Selector` 新增 `upsert()` / `remove()`，`BM25Backend`
  实现真正的增量（df / doc_len / avgdl 增量维护，打分公式与排序键一个字未改），
  ONNX / 远程向量后端改为维护可复用矩阵（脏标记驱动重建），不再每次 `search()` 都 `np.stack` 全量重组；
  `services/memory_lifecycle.py` 封块后只 `upsert` 新写入的那一条，
  `turn_orchestrator.post_turn` 不再在增量更新之后又全量重建一次。
- **Implementation（数据与安全边界）：** 迁移 12 追加「同一 topic 最多一个开放 fragment」的部分唯一索引，
  迁移前先做**不删数据**的归一化（只归档关闭较早的开放片段），保证旧库仍能启动；
  `storage/db.py` 新增 `transaction()`，「关闭片段 + 写记忆索引」包成原子操作。
  `POST /api/approvals/{id}/respond` 现在真正接收并校验 `turn_id` / `session_id` / `request_digest`，
  前端应答时原样回传，正常审批体验不变。
- **Implementation（前端体验与性能）：** `MarkdownContent.vue` 把解析与显现动画解耦
  （解析按批次节拍，与动画帧率无关；`unified` processor 单例、hljs 结果按 `(lang, code)` 记忆化、
  落定时做一次完整解析）；会话历史改为渐进加载（首屏最近一页 + 向上滚动按游标加载更早，
  游标是 `created_at|id` 复合键，同一时刻写入的消息也不丢不重，插入旧历史时做滚动锚定保持阅读位置）。
- **Implementation（2026-09-20 收尾轮 · 极端时序）：** 四处「只有在极端时序下才会暴露」的状态缺陷：
  ① `api/bus.py` 的事件分类显式化（可合并 `ASSISTANT`/`USAGE`、关键状态转换、控制事件 `RESYNC`），
  缓冲里**全是关键事件**时不再静默丢最旧的一条：仍然保持有界，但会先发一条 `RESYNC`
  告知客户端「这一路事件流已经不完整」，客户端据此重新拉取权威快照；
  ② `TURN_QUEUE` 成为真正的权威快照：既能**恢复**缺失状态，也能**清除**本地已经过期的 active，
  同时 `core/turn.py` 给快照与 `TURN_START` / `TURN_END` 带上单调递增 `revision`，
  新的 `GET /api/turns/queue` 供 resync 使用 —— 旧的权威快照不能覆盖更新的状态；
  ③ `TurnManager.wait(timeout)` 不再删除 / 取消 turn 的 completion future
  （`asyncio.shield`）：某一次等待超时或调用方被取消，都只结束那一次等待，turn 照常跑完并正常 resolve；
  ④ `TaskManager.await_result` 超时返回**真实状态**（排队中报 `queued`，不报 `running`），
  并且兑现 waiter 时传「结局快照」而不是记录对象 —— 任务刚完成就被 retention 回收时，
  waiter 仍然拿得到结果（否则会拿到「done 但没有内容」的假结论）。
  另外 `Selector.select()` 把规则层时效项用到的时钟暴露成可选参数 `now`（`QueryContext` 本来就支持注入）：
  默认仍是当前时间，行为不变；测试 / 评测钉住它之后，「同一份索引、同一时刻」的两次排序才逐位可比
  —— 否则两次调用相隔几微秒，得分会在第 12 位小数上漂移（曾导致约 1/10 的偶发失败）。
- **Tests：** `backend/tests/test_turn_manager.py`、`test_turn_state_sequences.py`、`test_budget_defaults.py`、
  `test_model_usage.py`、`test_context_budget_accuracy.py`、`test_adapter_lifecycle.py`、
  `test_events_backpressure.py`、`test_selector_incremental.py`、`test_memory_selector_wiring.py`、
  `test_session_pagination.py`、`test_db_invariants.py`、`test_approval_binding.py`、`test_subagent.py`；
  前端 `stores/__tests__/turnSequences.test.ts`、`stores/__tests__/historyPagination.test.ts`、
  `components/__tests__/MarkdownStreaming.test.ts`、`stores/__tests__/approvals.test.ts`
- **Tests（2026-09-20 收尾轮追加）：** `backend/tests/test_turn_queue_snapshot.py`（快照 revision 单调、
  事件携带 revision、`GET /api/turns/queue` 与 SSE 快照同源）；`test_events_backpressure.py` 的反例用例
  （满缓冲全是关键事件时不得静默丢失、可合并事件淘汰不触发 resync、事件分类完备性守卫）；
  `test_turn_manager.py` 的 wait 语义用例（超时/取消不破坏 completion future、第二个 waiter 仍拿得到结果）；
  `test_subagent.py` 的 queued/running 超时语义与 retention 竞态用例；
  前端 `turnSequences.test.ts` 的 `TURN_QUEUE` 权威快照用例（清 stale、恢复 running/queued、旧快照不覆盖新状态、
  RESYNC 后重新同步）
- **Known limitations：** 取消仍不能物理中断已经发出的模型 HTTP 请求（返回值会被丢弃，turn 以
  `cancelled` 结束）；流式 Markdown 的单次解析仍是 O(全文长度)，只是频率不再等于动画帧数；
  增量检索的收益依赖后端支持 `supports_incremental`（不支持时自动回退全量重建，行为正确但没有加速）；
  本轮未启动真实浏览器做人工视觉复核（改动以「渲染仍是 source 前缀、逐状态 DOM 一致」为前提）。
- **后续依赖：** 后续新增 turn 状态、用量字段或索引维护路径都应以本节的契约为准。

---

<a id="ev-p11"></a>

### P11 — 稳定性第二轮收敛：恢复协议与生命周期

- **Status：** completed
- **Implementation（Event / RESYNC 恢复协议）：** `api/bus.py` 把 RESYNC 从「顺便发一条提示」
  升级成**硬边界**：关键事件过载时清空该订阅者失真区间的全部缓冲（含触发溢出的那一条），
  只标记需要 resync，此后只有新事件进入；客户端据此拉权威快照，不会被旧事件改回错误状态。
  `Last-Event-ID` 现在有明确三分法：**在 history 里** → 从下一条续传；**正好是最新一条** → 安静等新事件；
  **不存在 / 已被挤出 / 来自旧实例** → `RESYNC`（不得补发最近几条假装连续）。
  RESYNC 自身会写进 history，因此它是一个**合法游标** —— 客户端把它存成 Last-Event-ID 后重连
  不会被当成未知游标（否则每次重连都会再 RESYNC）。
- **Implementation（权威运行状态快照）：** 新增 `GET /api/runtime/state`，返回
  `instance_id` + `revision` + `turn_queue` + `approvals`（仍在等待的审批）+ `tasks`（仍在跑 / 排队的独立任务）。
  RESYNC 之后前端用它一次性恢复：turn 队列、断线期间错过的审批、仍在进行的独立任务，
  并把服务器已不存在的「运行中」工具卡收口为「连接中断，未收到执行结果」。
  审批的**过期**（timeout → `APPROVAL_RESULT(decision=timeout)`）与**取消**
  （等待的那一轮被 Stop → `APPROVAL_RESULT(decision=cancelled)`）都会通知客户端，
  界面不会一直留着已经不可能被批准的 Allow / Reject。
- **Implementation（版本基准与单一状态来源）：** 快照与 `TURN_START` / `TURN_END` 都带
  `instance_id`：同一实例内比较 `revision`，实例变化（后端重启，revision 从头计数）
  则重置基准并接受新实例状态。前端 Turn 队列只有**一个** apply 入口
  （`applyTurnQueue`）：先按 revision / instance 校验，再一次性落地 `turnQueue` +
  `activeTurnId` + `queuedTurnIds`；陈旧事件**整条**不生效（不再出现「active 用新数据、
  QueueChip 用旧数据」的半应用）。
- **Implementation（Event Ownership）：** 前端按 `turn_id` 判定归属：`subagent:task_x`
  的 `ASSISTANT` / `TOOL_START` / `TOOL_END` 不进入主对话，没有主 turn 在跑时带 turn_id 的
  助手输出同样不进；`USAGE` 按**事件自带的 turn_id** 归属，子任务用量不再记到主 turn 上。
- **Implementation（凭据写入原子性）：** `create` 改为「先校验 endpoint（与更新同一套规则：
  远端必须 HTTPS、明文 HTTP 仅限 loopback）→ 写密钥 → 事务内写元数据 + 审计」，
  任一失败都把刚写的密钥删掉；`update_secret` 先记住旧密钥、写新密钥成功后才提交
  version + 审计，失败则把旧密钥写回。不再出现「有元数据没密钥」或「version 涨了密钥没换」。
- **Implementation（应用生命周期）：** 维护调度改在 FastAPI lifespan startup 启动
  （构造阶段没有 running loop，旧代码在那里 `except RuntimeError: pass`，等于从未启动且不出声），
  新增 `stop()`；`_loop` 的异常隔离覆盖**整个循环体**（旧代码引用了早已不存在的
  `ctx._active_loop`，一次 AttributeError 就会永久杀死调度器，真正状态来源改为 `ctx.turns`）。
  `AppContext.aclose()` 现在是统一关机入口：停维护 → `TurnManager.shutdown()` →
  `TaskManager.shutdown()`（取消在跑任务、兑现所有 waiter、把记录收口成终态）→ 关 adapter/HTTP；
  真实入口 `main.create_app()` 再最后关 DB（避免后台任务还在写时连接先断）。
  `TurnManager` / `TaskManager` 关闭后 `submit()` 直接拒绝，不再接一个永远不会执行的任务。
- **Tests：** `backend/tests/test_event_recovery.py`（边界 / 过期游标 / 续传 / RESYNC 游标身份）、
  `test_runtime_state.py`（快照内容、待审批恢复、审批过期与取消通知）、
  `test_credential_atomicity.py`（create / update 失败注入、endpoint 校验）、
  `test_app_lifecycle.py`（真实 startup/shutdown、维护错误隔离、submit 拒绝、任务取消）；
  前端 `stores/__tests__/eventOwnership.test.ts`（归属 + RESYNC 恢复），
  `stores/__tests__/turnSequences.test.ts` 扩充（stale TURN_START / stale 快照不半应用 / 实例切换）。
- **Known limitations：** 事件流仍可能丢可合并的累计型事件（设计如此，状态可由快照恢复）；
  RESYNC 之后「失真区间」内被丢掉的关键事件不再回放，其状态由 `/api/runtime/state` 覆盖。
- **后续依赖：** 新增任何「丢一次事件就会让界面永久停在错误状态」的东西，
  都必须同时进 `/api/runtime/state`。

---

<a id="ev-p12"></a>

### P12 — 稳定性最终收尾：RESYNC 闭环、快照核对与组合更新

- **Status：** completed
- **Implementation（RESYNC 闭环）：** 两条 RESYNC 来源（缓冲过载 / 游标过期）现在共用同一套恢复身份：
  两者产生的 RESYNC 都写进 history，因此客户端把它存成 `Last-Event-ID` 之后重连能被识别，
  不会「每次重连都再 RESYNC」。前端新增 `resyncing` 状态与**同步缓冲**：
  收到 RESYNC 后进入 resyncing → 期间到达的实时事件先缓存 → 拉权威快照并完整应用 →
  再按到达顺序补放缓冲事件 → 回到 normal；同一时间只允许一个同步在跑
  （同步期间再来 RESYNC 只做标记，完成后补一次），既不丢事件也不会被旧 snapshot 覆盖。
  同步失败进入 `failed` 并如实保留错误，不假装已同步。
- **Implementation（快照核对语义）：** 恢复不再「只追加」，而是按状态性质分别处理：
  Turn 队列 **replace**（含 revision / instance 校验）、审批 **reconcile**
  （服务器没列出的 = 已不再 pending，本地移除）、独立任务 **reconcile**
  （不在活动集合里的 running/queued 卡片收口为「结果未收到」）、工具 **reconcile**
  （`/api/runtime/state.tools` 报告此刻真正在跑的工具，不在其中的「运行中」卡片收口）。
  `AgentLoop.active_tools()` 提供该列表，`TOOL_END` 丢失 + 重连后工具卡不会再永久转圈。
- **Implementation（审批路由统一）：** 实时 `APPROVAL_REQUIRED` 与 RESYNC 恢复出来的 pending approval
  走同一个入口 `handleApprovalRequired()`：`kind=continue` 一律进 ContinueBar，
  其余进审批队列（恢复时不抢焦点）。审批身份仍由服务端掌握：应答只需 `approval_id`。
- **Implementation（事件归属补全）：** `WARNING` / `ERROR` 也按 turn_id 判归属：
  `subagent:*` 的警告与错误不再升级成主会话的全局提示 / 错误（它们由任务卡表达）。
- **Implementation（凭据组合更新）：** 新增 `CredentialStore.reconfigure()`，把
  secret + endpoint + 其他元数据当成**一个**操作：校验全部输入（endpoint 变化必须重新输入 secret
  并显式确认）→ 先写密钥 → 事务内写元数据 + 推进 version + 审计；任一步失败都回滚两边。
  如果连密钥回滚都失败，记 **CRITICAL** 并抛 `CredentialRollbackError`（带两个原因），
  绝不让调用方以为「只是没更新」。API 的 `PATCH /api/credentials/{id}` 改为只调用它，
  不再把 `update_secret` 与 `update_metadata` 串起来。
- **Implementation（Maintenance 避让）：** 是否避让主任务改为判断「有没有 active Turn」
  （`ctx.turns.active is not None`），而不是 active AgentLoop —— Turn 处于上下文准备 /
  结果保存 / 收尾阶段时 loop 可能已经不在，但主任务并没有结束。
- **Tests：** `backend/tests/test_event_recovery.py`（过期游标产生的 RESYNC 也是合法游标）、
  `test_active_tools.py`（只有真正在跑的工具被报告）、`test_credential_atomicity.py`
  （组合更新的成功 / 失败回滚 / 回滚失败必须大声报错）、`test_app_lifecycle.py`
  （维护避让任何 active Turn）、`test_runtime_state.py`（应答只需 approval_id）；
  前端 `stores/__tests__/resyncProtocol.test.ts`（同步缓冲、单飞、快照核对、实例切换、失败状态）、
  `approvalRouting.test.ts`（continue 审批两条路径一致）、`eventOwnership.test.ts`（WARNING/ERROR 归属）。
- **Known limitations：** 同步缓冲只在内存里：如果同步期间进程被杀，缓冲事件随之消失
  （下一次连接仍会走 RESYNC + 快照，状态最终一致）。失真区间内被丢弃的关键事件依然回放不了，
  由快照覆盖。
- **后续依赖：** 无下游；这是这一系列稳定性修复的收尾。

---

<a id="ev-p13"></a>

### P13 — 工具终态可恢复：过程可丢，结论不可丢

- **Status：** completed
- **Implementation（权威状态）：** 新增 `agent/core/tool_state.py`：进程级、纯内存、有界的
  `ToolExecutionState`（active + recent terminal tool executions）。每条只留
  `tool_call_id` / `tool_name` / `turn_id` / `status`（running / success / failed / cancelled）/
  起止时间 / 一行错误摘要 —— 不保存完整工具输出、不落盘、不建事件日志。
  身份是 `(turn_id, tool_call_id)`：同一次调用原位更新，跨 Turn 不会互相污染，
  同一个工具名在一轮里连续调用多次也能区分。
- **Implementation（写入顺序）：** `AgentLoop` 在 `tool/start` / `tool/end` 管线里**先**写权威状态、
  **再**发 `TOOL_START` / `TOOL_END`。所以「`TOOL_END` 丢在失真区间里」不会让服务器已经知道的
  终态一起消失。`TOOL_END` 载荷新增 `status`（success / failed / cancelled）：
  工具注册表的取消路径显式标记 cancelled，前端不必从 `ok=false` 反推「取消还是失败」。
- **Implementation（恢复入口）：** `GET /api/runtime/state` 的 `tools` 字段由这份状态生成
  （活工具 + 最近结束的工具），只包含主 Turn：`subagent:*` 等内部循环的调用既不返回、
  也不进 UI —— 产品上独立任务的最小显示单位仍然是「独立任务」。
  属于 active Turn 的 running 记录如实报 running；所属 Turn 已经不在的记录报 unknown
  （服务器不能替它保证「还在跑」）。
- **Implementation（前端核对）：** 工具卡数据模型区分 running / success / failed / cancelled / unknown
  （`session.reconcileTools()`）。优先级：服务器给出的终态 > 本地过期的「运行中」；
  快照之后到达的实时事件 > 快照（同步缓冲按到达顺序补放）；服务器说还在跑时不把已有终态
  降级回运行中；别的 Turn 的 `tool_call_id` 不会被当成这次调用的事实。`TURN_END` 时残余的
  「运行中」卡片也会收口 —— 但下一次快照只要有真实终态，就会改写回 success / failed / cancelled。
- **接受的限制 1：** RESYNC 期间到达的新事件只临时存在内存里。恢复过程中应用被强制结束，
  下次启动重新获取完整快照（不尝试恢复上一次未完成的 resync buffer），不持久化临时缓冲。
- **接受的限制 2：** Subagent 只恢复 Task 级状态（queued / running / done / failed），
  不恢复、也不展示 subagent 内部单个 Tool 的执行明细。
- **保证：** 主 Turn 中只要服务器仍然知道工具最终状态，即使实时 `TOOL_END` 丢失，
  RESYNC 后仍能恢复成 success / failed / cancelled；只有服务器自己也无法确认
  （记录已按 retention 回收、或进程重启过）时，界面才显示「结果未收到」。
- **Tests：** `backend/tests/test_tool_state.py`（权威状态语义与 retention：active Turn 的终态不被提前清理）、
  `backend/tests/test_tool_recovery.py`（`TOOL_END` 丢失后 snapshot 仍能恢复终态、取消不等于失败、
  stale running 只能报 unknown、子任务内部工具不进主 snapshot）、
  `frontend/src/stores/__tests__/toolRecovery.test.ts`（快照核对、同名多次调用、跨 Turn 不串、
  快照与缓冲事件的顺序、`TURN_END` 收敛）、
  `frontend/src/components/__tests__/MessageItem.test.ts`（「已取消」与「结果未收到」有自己的文案）。
- **Known limitations：** 这份状态是**进程内**的：后端重启后它为空，此时界面显示「结果未收到」
  是诚实答案（不伪造终态）；terminal 记录按 TTL 与最大条数回收，回收之后同样回落为「结果未收到」。
  本轮不建设工具执行历史数据库，也不扩大 Subagent 的展示范围。
- **后续依赖：** 无下游。

---

<a id="ev-p14"></a>

### P14 — Execution Narrative（执行叙事层，2026-09-22）

- **Status：** completed
- **Implementation（表达与事实分离）：** 新增 `agent/core/narrative.py`：`Narrative(kind, text, explanation, silent)`
  与白名单解析 `parse_narrative`（只认 `kind` / `text` / `explanation`，其它键丢弃、长度截断、
  过 `trace/redact.redact_text`）。模型在工具调用参数里携带保留字段 `_qio`；
  `NativeAdapter` / `TextAdapter` 解析时用 `split_narrative_arguments` **剥离**它，
  所以工具参数、风险判断、沙箱判定、审批摘要都看不到模型文案。
  `ToolRegistry.specs()` 在每份 parameters 副本里声明可选的 `_qio` 属性（不加入 required）。
- **Implementation（一批一条 + 先说明再执行）：** `AgentLoop` 新增 `narrative_sink` / `narrative_settler`；
  每个工具批次在取消检查之后、真正执行之前取**第一条有效叙事**，注入的 sink 先落库再广播
  `NARRATIVE`，批次结束后把真实终态与耗时补写进同一行的 `raw.calls`（系统生成，模型改不了）。
  子 agent / 维护循环不注入 sink，因此不会往主对话写过程说明。
- **Implementation（审批 explanation）：** `ToolRegistry.execute` 用 ContextVar 挂上"当前调用的叙事"
  （并行调用各 task 隔离）；`ApprovalService.request` 只在载荷自己没有 explanation 时补上模型文案。
  `description` / `access` / `capabilities` / `scope` / `detail` / 事件载荷一个字段都不动，
  审批的单次使用、过期、摘要校验、拒绝/超时/取消语义完全不变。
- **Implementation（落库与恢复）：** 叙事写入 `messages`（`role='assistant'`、`content_type='narrative'`、
  `raw={narrative, calls}`），不新增迁移；`GET /api/runtime/state.narratives` 与历史分页
  （`raw` 一起返回）构成恢复路径，前端按 `narrative_id` 三层去重；
  `FragmentManager.content_tokens` 排除叙事行，展示文本不会让片段提前封存。
- **Implementation（前端）：** 新增 `NarrativeStage.vue`：一行叙事 = 一个**默认收起**的抽屉头，
  收纳它之后、下一行叙事之前的调用卡；折叠头由系统状态显示
  `N 次调用 · 耗时` / `N 运行中` / `N 失败` / `N 已取消`（异常不会因为收纳而消失）；
  历史里抽屉内容来自 `raw.calls` 的系统生成调用摘要。机械提示「正在使用工具」已移除，
  `MessageStream` 不再显示它；`ApprovalModal.vue` 把模型说明单独成段并标注「QIO 的说明」。
- **Tests：** `backend/tests/test_execution_narrative.py`（silent / 执行前顺序 / 批量合并 /
  审批 explanation 与事实不变 / 并行不串味 / `_qio` 不进参数 / 批次结算 / runtime 与历史恢复 /
  容量排除 / 完整一轮端到端）、`frontend/src/stores/__tests__/executionNarrative.test.ts`、
  `frontend/src/components/__tests__/ExecutionNarrativeDrawer.test.ts`、
  frontend/src/components/__tests__/ApprovalModal.test.ts（2026-10-26 已随旧审批展示层删除）。
- **Known limitations：**
  - 工具卡本身**不写入 `messages` 表**（沿用既有边界）：历史里抽屉打开看到的是
    系统生成的调用摘要。2026-09-24 起，工具调用另存于 `tool_records` 表，
    历史与实时都能按记录 id 展开看完整参数与输出（见本文末「工具调用历史」一节）。
  - 叙事是展示记录，不参与记忆整理判断；它会计入片段的摘要输入但不计入容量。
  - 模型可以不写叙事（silent 是默认）；此时不会出现任何过程文案，只保留工具卡。
  - 叙事在取消/失败的轮次里会留在历史中（如实反映"说明过、没做完"）。
- **后续依赖：** 无下游。设计见 `docs/superpowers/specs/2026-09-22-execution-narrative-design.md`。

---

<a id="ev-p15"></a>

### P15 — 应用内联网更新（Updater，2026-09-22）

- **Status：** completed
- **Implementation（真机闭环，2026-09-22）：** 已发布 v0.1.3 → v0.1.6 六个版本，更新源为
  GitHub Releases（`releases/latest/download/latest.json`）。**应用内一键更新已在真机跑通**：
  0.1.5 内点「检查更新」→ 发现 0.1.6 → 下载 → 签名校验通过 → 安装 → 重启后版本为 0.1.6。
  途中修掉三个真实故障：更新插件只读 `TAURI_SIGNING_PRIVATE_KEY`（导致"有安装包、无签名"）、
  后端孤儿进程锁住 `qio-backend.exe` 让安装中止（改用 Windows Job Object 根治）、
  以及残留的失效代理地址让请求一直等（改为读系统代理 + 采用前做连通测试）。
- **Implementation（运行时）：** Tauri 官方 `tauri-plugin-updater`（检查 / 下载 / **签名校验** / 安装）
  + `tauri-plugin-process`（装完重启）；`main.rs` 注册两个插件，`capabilities/default.json` 增加
  `updater:default` 与 `process:allow-restart`，`tauri.conf.json` 开启 `bundle.createUpdaterArtifacts`
  并配置 `plugins.updater`（endpoints = GitHub Releases 的 latest.json，pubkey = 用户生成的 minisign 公钥）。
  更新请求在 Rust 侧发出，**前端 CSP 未放宽**。
- **Implementation（前端）：** `services/updater.ts`（唯一插件入口 + 版本比较 + 错误分类）、
  `stores/updater.ts`（状态机：idle/checking/up-to-date/available/downloading/ready/failed）、
  `components/UpdateCard.vue`（设置 → 数据与维护）；启动后静默检查一次 + 每 24 小时一次，
  设置里可关；**只检查不自动下载**，下载与安装必须用户点击；浏览器开发预览不触发检查。
- **Implementation（发布侧）：** `scripts/build_installer.ps1` 增加第 4 步：校验签名环境变量 →
  产出 `.sig` → 生成 `latest.json` → 复制 exe/.sig/latest.json 到 `dist/` → 汇总 `SHA256SUMS.txt`；
  新增 `scripts/publish_release.ps1`（gh release create + 上传三个资产）。
- **Tests：** `frontend/src/stores/__tests__/updater.test.ts`（版本比较、错误分类、
  状态机正反两条路径、检查失败不得显示成"已是最新"、只有用户点击才 relaunch）、
  `frontend/src/components/__tests__/UpdateCard.test.ts`（各状态按钮文案与可用性）。
- **Known limitations：**
  - 0.1.2 及更早版本没有更新器代码，升级到 0.1.3 需要**手动安装一次**；0.1.5 起已在真机验证；
  - 代理自动适配覆盖"系统代理模式"与 TUN/全局模式的 VPN；**PAC 自动配置脚本、浏览器插件式
    VPN、需要用户名密码的代理不覆盖**（任何非浏览器程序都不行）；
  - 更新包未做 Authenticode 代码签名，安装时 Windows 可能仍提示「已保护你的电脑」；
  - 私钥与口令是信任根：泄露即等于所有已安装实例可被投毒；丢失即无法再发签名更新；
  - 不做差分更新、不做 beta/stable 多通道、不做回滚。
- **后续依赖：** 发布 v0.1.3 时补齐端到端验证。
  设计与实现计划见 `docs/superpowers/specs/2026-09-22-updater-design.md`、
  `docs/superpowers/plans/2026-09-22-updater.md`。

<a id="ev-p16"></a>

### P16 — 统一执行过程 / 真实流式回答 / 文件附件 / 耗时口径（2026-10-06）

- **Status：** partial
- **Implementation（统一过程区域）：** 一轮 = 一个过程区域（`frontend/src/components/TurnProcess.vue`），
  把过去彼此独立的入口（阶段行、工具卡、`◈ 过程` 中间话气泡、全局运行中提示、耗时面板）收拢成一处；
  状态行只由系统事实（TURN_*/TOOL_*/APPROVAL_*）驱动，完成/失败/停止自动收起，用户阅读历史时不抢滚动位置。
- **Implementation（阶段协议）：** 新增 `STAGE` 事件与 `stage_id`（`st_<turn8>_<n>`）。模型可在工具参数的
  `_qio` 信封里附 `stage:{op,name}`（start / next / update，白名单解析）；缺失或非法一律安全降级
  （没有阶段操作只更新当前说明，当前无阶段才开隐式阶段）——不因每次工具调用或新文本自动开阶段。
  阶段与说明随叙事行落库（`messages.raw.stage`）后再广播，工具按 `stage_id` 归属而非相邻位置；
  旧数据没有 `raw.stage` 时按旧版平铺渲染，不伪造阶段历史。
- **Implementation（真实流式）：** adapter 层新增 `supports_stream` / `stream()`（OpenAI 兼容与 Anthropic 走真 SSE，
  文本兼容档明确降级为一次性输出并提示「不支持实时生成」）；正文增量**一到达就以 `interim=true` 实时发布**
  （进过程区，边生成边显示），**唯一可靠的正式回答判据 = 该次调用结束且没有任何工具调用** → 同一 `delta_id`
  原样提升为正式回答（`streaming=false` 收尾快照），调用结束有工具调用则该段留在过程区；
  **没有时间守卫，也没有「正式回答→过程区」的移动**（旧的 300ms 守卫与移动例外已于 2026-10-06 审计废止）。
  按字符/时间合并发布累计快照，`(delta_id, seq)` 单调去重，`TURN_END.final_content` 只做校准；
  工具参数碎片只在 adapter 内组装，未完成的参数绝不执行。
  `TURN_END` 另带轮次结束事实 `reason_code / reason / stopped_by / actions`（系统事实、过 redact、
  只列确实可用的操作；旧记录为 `none` 不伪造）。
- **Implementation（耗时）：** `TURN_END` 增补 `duration_ms / queue_ms / started_at / ended_at`（来源 turn_traces 台账，
  缺失时退化为单调钟执行窗口）；折叠态直接显示「已完成 · 耗时」，不再无期限显示「读取中」；
  仅真正请求明细时才加载，未请求 / 加载中 / 成功无分项 / 失败 / 旧记录五种显示互不混淆，明细失败不抹掉已知总耗时。
- **Implementation（附件）：** 新增 `attachments` 表（追加迁移）与附件服务/接口/工具。不大于 100,000,000 字节
  （十进制 MB，取等号算副本）存独立副本并标注「已保存副本」，大于阈值只记录真实路径并标注「引用本地文件」
  （写明历史保留的是位置）；路径只来自 Tauri 原生选择/拖放的绝对路径或浏览器上传字节，不把 fakepath 当路径；
  内容不进上下文，由 `read_attachment` 按需分段读取；删除附件只清理 QIO 副本，绝不动用户原文件。
- **Tests：** `backend/tests/test_stage_protocol.py`、`test_streaming_deltas.py`、`test_turn_timing_facts.py`、
  `test_attachment_context.py`、`test_attachments_service.py` / `_tools` / `_api`、
  `frontend/src/components/__tests__/TurnProcess.test.ts`、`stores/__tests__/stageStreaming.test.ts` 等；
  独立验证方另有一组 `*_verify` 用例（`backend/tests/test_*_verify.py`、`frontend/src/**/*.verify.test.ts`）。
  附件边界的真机取证另有一个手工脚本 `scripts/verify_attachment_boundaries.py`（含**真实 100MB 复制**的精确等号边界，
  不进 CI，避免每次全量都写 100MB）。
- **Implementation（远端 CI 抓到的两个真缺陷，2026-10-06 已修）：**
  1) **后台复制不再在工作线程碰共享 sqlite 连接**：原先整个 `run_prepare` 被丢进 `asyncio.to_thread`，
     工作线程既读又写与全应用共享的连接（`check_same_thread=False`），在 CI 的 py3.12 / windows 上
     稳定复现 `sqlite3.InterfaceError` 与「刚 POST 成功、马上 GET 404」的幻影状态（本机 py3.11 全绿只是时序运气）。
     现在工作线程只跑纯文件 I/O（`copy_to_disk`），落库回到事件循环线程（`apply_outcome`），
     并有确定性并发用例（闸门卡住复制 + 复制期间高频 GET）守住「同一个连接只有一个线程碰」这条不变量。
  2) **兼容忽略 `stream: true` 的 OpenAI 兼容服务**：这类服务回整段 `application/json`，
     SDK 会给出 0 个 chunk 且不报错 —— 整轮会「没有工具调用」。现在先看响应 `Content-Type`：
     不是 `text/event-stream` 就直接用整段结果（零额外请求），并对裸客户端保留「零增量则只回退一次」的兜底；
     两种路径都如实告知「这条模型路径不支持实时生成」。
- **Known limitations：**
  - **真实厂商端点的 SSE 未验证**（规则禁止真实 Key / 联网）：只验证了协议形状与假厂商分片；
    「不支持流式」的 provider 路径明确降级，不宣称实时生成。
  - **工具轮的过程旁白在该次模型调用结束、阶段就位后才显示**（保证「同一阶段、不并列两个过程气泡」的取舍）；
    正式回答的实时性不受影响。
  - **原生文件选择与 Tauri 拖放只有编译级验证**（`cargo check --offline` 通过），没有在运行中的桌面进程里
    手工点开对话框/拖入文件；浏览器环境拿不到真实路径，只能上传字节（能力限制如实提示）。
  - **真实大于阈值的超大文件未做端到端复制耗时取证**（阈值分类与引用路径已由测试覆盖）。
  - 阶段与说明历史复用 `messages` 的叙事行，没有独立阶段表；阶段在当前实现里不跨 turn 延续。
- **后续依赖：** 真机桌面端手工验证原生选择/拖放与视觉检查（窄窗口、长回答、代码块、附件准备中）。
  设计与分工见 `docs/plans/2026-10-06-unified-process-attachments-streaming.md`，
  结构契约见 `docs/architecture.md` §12.1.2 ~ §12.1.5；
  独立验证方的取证记录见 `docs/verification-d-phase2.md`（含七组验收结论与截图 `docs/verification-shots/`）。

<a id="ev-p17"></a>

### P17 — 审计七项修复（统一过程区 / 流式输出 / 附件，2026-10-06）

- **Status：** partial
- **背景：** 对 P16 交付做独立审计，确认七项与产品规则冲突的问题并逐项修复；本轮**废止**了 P16 引入的两处错误规则：
  300ms 输出角色守卫，以及「正式回答→过程区」的文字移动例外。
- **Implementation（问题 2 · 输出角色）：** 删除 `GUARD_MS` 守卫与 answer→interim 移动。正文增量**一到达就以
  `interim=true` 实时发布**（过程区「生成中」说明，边生成边显示）；**唯一可靠判据 = 该次模型调用结束且没有
  任何工具调用** → 同一 `delta_id` 发 `{interim:false, streaming:false, content=累计全文}` 收尾快照，
  文字**原样提升**为正式回答；有工具调用则留在过程区，阶段就位后同 `delta_id` 补 `stage_id`/`call_ids`。
  工具阶段收尾零正文时补**一次** `tools=[]` 的调用专门产出正式回答（每轮最多一次，成本计入迭代/用量）。
  **已进入正式回答区的文字永不移动**；判据不含时间、文案猜测或 `kind` 变化。
- **Implementation（问题 1 · 内联审批）：** 抽出共用 `ApprovalFacts.vue` + `approvalFacts()`，弹窗与内联卡同一份事实；
  内联展示模型 explanation 与系统 description（分别保留）、真实操作事实（命令/路径/工具参数/授权对象/范围/风险）、
  验证与预算入口，长技术明细可折叠；「查看完整信息」打开原弹窗；内联接管期间**抑制自动弹窗**，
  **同一 `approval_id` 任一时刻只有一套有效按钮**；非当前轮/恢复路径仍走全局入口。
- **Implementation（问题 3 · 附件绑定）：** `attachment_ids` 的**存在性即语义**（出现，含 `[]`，表示这条消息就是这些附件；
  只有**缺字段**才走旧客户端兜底）。前端发送路径一律带该字段；待发附件与话题/草稿绑定并在重建/刷新后可见恢复；
  绑定前校验存在、话题归属与状态，已被别的轮绑定的不再重复绑定。
- **Implementation（问题 4 · 默认折叠）：** 运行中**不自动展开**；默认可见区 = 状态行 + 当前阶段名 + 最新一条说明 +
  **一行**工具摘要；旧阶段/旧说明/逐项工具记录默认收起；整轮历史抽屉与本阶段明细**两个独立**展开状态；
  完成/失败/停止自动收起，手动开合或正在阅读时不被抢占。
- **Implementation（问题 5 · 历史附件）：** 新增 `GET /api/attachments/{id}/content`（只读 QIO 管理的副本、需认证、
  路径由 id 反查、不接受任意路径、`nosniff`）；浏览器认证 `fetch` → Blob 查看/下载；桌面原生打开，
  **可执行/脚本类不自动执行**（改「在文件夹中显示」）；引用型在 missing/changed/failed 时提供**重新定位**入口。
- **Implementation（问题 6 · 后台化）：** 上传改 `request.stream()` **有界分块**（无 `Content-Length` 也强制上限），
  写临时文件 + sha256 在**工作线程**；重新定位/复制同理；事件循环只做落库与 O(1) 判断，
  工作线程**不触碰**共享 sqlite 连接；取消后不得提交为 ready。
- **Implementation（问题 7 · 结束事实）：** `TURN_END` 增补 `reason_code / reason / stopped_by / actions`
  （系统事实、过 redact、≤200 字、只列确实可用的操作）；`reason_code` 含 `provider_error`（仅厂商/传输路径失败）/
  `internal_error`（QIO 自身异常，reason 带真实类名）/ `credential_unavailable` / `tool_failed` /
  `budget|no_progress|guard_halt` / `user_stopped` / `interrupted` / `none`（旧记录不伪造）；
  可恢复的单次工具错误**不等于**整轮失败。前端按 `turn_id` 记进 `TurnFacts` 并展示原因与可用操作。
- **Tests：** 独立验证方（D）先建立 **44 条红 / 24 条绿守卫**的基线（按产品规则而非实现文档），修复后逐项转绿；
  实现方补充 `test_streaming_deltas.py` / `test_turn_timing_facts.py` / `test_attachment_explicit_binding.py` /
  `test_attachment_content_and_background.py` 与前端 `TurnProcessCollapse` / `ApprovalFacts` /
  `assistantPromotion` / `turnFactsReason` / `MessageItemAttachments` 等用例。
- **Known limitations：**
  - 实机交互（默认折叠 / 正式回答稳定性 / 内联审批点击 / 历史附件打开与重定位 / 失败入口）的浏览器级证据见阶段二报告；
    原生选择器、拖放与原生打开仍需在运行中的桌面端手工验证（`cargo check` 不能替代）。
  - 工作线程与事件循环共享 GIL 会带来 10–30ms 抖动（最大单次停顿实测 14–21ms，**不随文件大小增长**；
    累计值随负载波动）。已用对照实验归因，未做「每 N 块主动让出 GIL」的优化（吞吐代价不划算）。
  - 真实厂商端点的流式与兼容行为仍未验证（规则禁止真实 Key / 联网）。
  - 与实机取证同批满载跑时，附件后台化的「最大单次停顿」断言出现过一次越线（单独复跑 13–14ms 通过）；
    断言语义与阈值未改，建议该文件单独跑。
  - 历史分页的附件元数据只加在 `/api/session/context` 与 `/api/session/messages` 两条路由；
    `GET /api/fragments/{fragment_id}/messages` 未改动（前端无调用点）。
- **验证（2026-10-07）：** 独立验证方按产品规则先建立 **44 条红 / 24 条绿守卫**基线，修复后逐项转绿；
  Lead 亲自复跑冻结验收套件（后端 26 + 前端 26 全绿）与两条闸门（后端全量 0 失败、前端 1120 用例 + `vue-tsc` 全绿）。
  **实机交互 37/37 通过**：默认折叠（运行中旧说明与逐项工具卡不可见、展开可回看）、正式回答稳定性
  （provider 结束前已可见；1.2s 迟到工具增量不移字）、内联审批真机点击（允许 → `respond` 200 且本轮继续；
  拒绝 → 命令不执行）、失败原因 + 重试真的再跑一轮、历史附件刷新后仍可打开（`GET /content` 200）
  与引用失效后 `missing` + 重新定位。
  取证见 `docs/verification-audit-phase2.md` 与 `docs/verification-shots-phase2/`（含原始 FAIL 对照）。
- **后续依赖：** 真实厂商端点、桌面壳原生交互（当前用最小 Tauri 桩驱动同一段前端代码）、
  大于阈值的超大文件上传与窄窗口视觉检查仍需在对应环境补齐。

<a id="ev-p18"></a>

### P18 — 三项剩余问题修复（正式回答真流式 / 附件重试复用 / 上传失败收敛，2026-10-07）

- **Status：** partial
- **背景：** 独立复现三项遗留问题：正式回答仍要等调用结束才出现、带附件任务重试静默丢附件、
  分块上传写盘失败后接收端持续等待。本轮同时**取代** P17 的回答角色方案。
- **Implementation（问题一 · 正式回答真流式）：** 角色判据改为「这次调用带不带工具」：
  `tools=[...]` 是**工作调用**（正文进过程区，可多轮/并行调工具）；`tools=[]` 是**回答调用**，
  其正文**从第一个可发布增量起**以 `{interim:false, streaming:true}` **直接进入正式回答区**并持续显示。
  工作调用不再请求工具时进入回答阶段并发起一次回答调用（工作阶段无正文时亦然）；收尾再发同一
  `delta_id` 的累计快照做**校准**（收尾前若有未发布正文先发流式增量，**校准永不成为首次展示来源**）。
  已进正式回答区的文字**永不移动**。成本：每轮固定多一次纯回答调用（最简问答 1→2 次），如实记录。
  前端同步修两处：累计快照被打字机节流导致「文字到了 DOM 不亮」、断流/失败把已发布回答标回过程区。
  另修一处诚实性问题：厂商错误曾被 `openai` SDK 默认 `max_retries=2` 静默重试成「成功」，现按 0 重试并如实失败。
- **Implementation（问题二 · 附件重试复用）：** 新增 `retry_of_turn_id` 显式来源；`bind_for_turn`
  返回 `BindOutcome(bound, rejected)`。**受理前**校验每个 id（存在 / 同话题 / 状态允许 / 未绑定或绑定在
  来源轮），不满足即**结构化 409 且不入队**；`kind=copy` 为新一轮**新建记录并复用已保存副本**
  （`os.link` 硬链接优先、失败退化复制，**绝不重读用户原文件**），新增 `source_attachment_id`（追加迁移）；
  `kind=reference` 克隆**重查**当前可用性与变化；原轮归属与历史不变。响应带**实际绑定回执**，
  前端以回执为准；中断恢复重发同样按此处理。
- **Implementation（问题三 · 上传失败收敛）：** 一次上传 = 一个作业（有界队列 + 终态
  `running|done|failed|cancelled` + 原因 + 工作线程句柄）。接收端排队前看终态，等待空位时**同时**观察终态；
  **结束/中止哨兵不再依赖已无消费者的满队列**；取消能解除工作线程的阻塞读，工作线程失败能解除接收端等待。
  失败/取消后清理临时文件、`prepared` 转 `failed`（带人话原因），**绝不提交 ready**；覆盖建目录/打开/
  写入途中失败、权限、超限、客户端断开、用户取消、服务关闭。仍保持有界内存与字节上限、临时文件 +
  `os.replace` 提交、后台文件 I/O、数据库只在事件循环线程访问。
- **Tests：** 独立验证方按用户可见规则先建立 **26 红 / 12 绿守卫**基线（含三类受控写盘失败、
  分块数超过队列容量、真实重试入口、受控假 provider 暂停在首段正文后），修复后逐项转绿；
  实现方补充流式协议、克隆复用、回执准确性、上传收敛等用例；前端新增正式回答容器/过程容器 DOM 断言。
- **Known limitations：**
  - 真实厂商端点仍未验证（无外网、无真实 Key；全部假 provider / 真 SDK + 假端点）。
  - 原生桌面交互（原生选择器、拖放、原生打开）需在运行中的桌面端手工验证，`cargo check` 不能替代。
  - 工作线程与事件循环共享 GIL 的抖动、以及 `Settings` 的 `QIO_DATA_DIR` 覆盖显式 `data_dir`
    这一测试陷阱，均记录在案（后者本轮未改）。
  - 事件循环线程上的 `_check()/availability()` 会对引用型附件 `stat`，网络盘掉线时可能阻塞（既有风险，未在本轮处理）。
- **阶段二发现并修复的缺陷（实机复现）：** 失败/中断的一轮在**刷新（历史恢复）之后丢失过程区与「重试」入口**
  （实机证据 `processRegionsAfterRefresh:1 / retryAfterRefresh:false`）。两层修复：
  ① 前端把**后端真实给过**的结束事实按 `turn_id` 留一份**有界本机留痕**（后端一旦下发同一条 `turn_facts` 即以它为准）；
  ② **后端权威路径**：`TURN_END` 的 `reason_code/reason/stopped_by/actions` 落进 `turn_journal`
  （**追加迁移 28**，落库前过 redact），并随 `/api/session/context`、`/api/session/messages`（分页）与
  `/api/runtime/state`（RESYNC，只覆盖当前相关轮次）以 `turn_facts` 下发；旧记录无事实**不伪造**。
  实机复验：**20/20**，其中「清掉 localStorage + sessionStorage 再刷新」后过程区与重试入口仍在
  （证明来自后端权威路径而非仅前端留痕）。
- **阶段二修正的验收口径（不是放宽）：** 附件后台化的停顿断言改为**按环境地板标定**
  （同一次运行先测 1 KB 对照地板，硬指标 = `max_stall ≤ max(120ms, 3 × floor_ms)` + 探针推进），
  并带**鉴别力自证**用例：在事件循环上放 400 ms 同步阻塞时实测 402 ms 仍判越线。
  起因：CI run 37542503098 两个 job 各自越线（我们 407 ms / 既有无关测试 103 ms vs 100 ms）→ 2 vCPU runner 被抢占。
- **验证（2026-10-07）：** 独立验证方按用户可见规则先建立 **26 红 / 12 绿守卫**基线，修复后逐项转绿；
  Lead 亲自复跑：后端全量 **EXIT=0**、前端 **134 files / 1148 tests** + `vue-tsc` exit 0、`check_docs` 通过、
  独立验证方 7 个 R4/审计文件全绿；**实机 20/20**（截图与网络台账见阶段二报告）。
  Lead 另有**仓外独立探针**三条：正式回答在 provider 结束前已流式显示（3 条 150 ms 间隔增量、首条早于
  `stream_end`）、原文件删除后重试新轮**读出同一份内容**、写盘失败上传在有限时间内返回且无残留记录。
- **已知风险（记录不修）：** `AttachmentService.delete()` 置位取消后会把取消事件从 `_cancel` 中移除，
  任何**事后**用 `is_cancel_requested()` 轮询的消费者看不到「已取消」（当前由上传作业终态兜住）。
- **后续依赖：** 真实厂商端点与原生桌面交互仍需在对应环境验证；阶段二报告见独立验证方产出。

<a id="ev-p19"></a>

### P19 — 收尾三项：上传终态 / 回答重复 / 附件复制阻塞（2026-10-07）

- **Status：** partial
- **背景：** 上一轮交付后仍有三条遗漏路径：上传工作线程失败后接收端还在等下一块网络数据；
  工作阶段直接写出的完整答案会被再生成一次（过程区与回答区各一份）；重试克隆在硬链接失败后
  用 `shutil.copyfile` **在事件循环线程**同步复制。本轮逐条闭合，并**废止** P18 的「每轮固定多一次回答调用」。
- **Implementation（问题一 · 上传接收端与工作线程共同收敛）：** 接收循环把 `request.stream().__anext__()`
  包成任务，与**作业终态**做 `asyncio.wait(FIRST_COMPLETED)` 竞争 —— 等待网络时同样观察终态，
  **工作线程失败后不需要客户端再发送任何字节**即可进入失败收尾；每轮回收待决读取任务。
  原因归属互不覆盖（写盘失败 > 超限 > 客户端断开 > 用户取消 > 服务关闭）；只有**实际退出**的工作线程
  才被报告为已退出，卡在不可中断磁盘调用时保留真实状态、阻止迟到结果提交 `ready`、并在真正退出后补清理；
  失败/取消不留 `prepared`、不留临时文件、不留无人认领副本。
- **Implementation（问题二 · 内容角色协议）：** 角色由模型在正文开头的 `[[QIO:ANSWER]]` **显式声明**
  （声明不展示）；流式按最长可能前缀缓冲判定，匹配即为回答调用、其后正文**从第一个可发布增量起**
  实时进正式回答区；**未声明**正文先不展示（有界缓冲 256 KB），出现工具调用或超限才放行到过程区，
  调用结束无工具调用则**一次性**交付回答区（`role_evidence="undeclared_answer"`，**不重新生成、不搬动、
  过程区不留副本**）；声明后的迟到工具调用**不执行**并给可见警告；非法/冲突声明按未声明处理；
  整轮完全没有回答内容时才补**一次** `tools=[]` 兜底。协议由 `prompts.CONTENT_ROLE_PROTOCOL` 单常量注入三档。
  **成本：合规直接问答 1 次调用、工具轮 + 回答 2 次**（旧方案固定 2 / 3 次）。
- **Implementation（问题三 · 重试克隆文件 I/O 异步化）：** `AttachmentService.bind_for_turn` 改为 **async**
  三段式：① 事件循环线程校验 + 建 `prepared` 行 + 算目标路径；② `asyncio.to_thread` 只做文件 I/O
  （`os.link` 优先、失败退化为复制，含 stat/大小校验）；③ 回到事件循环线程定稿 `ready`/`failed` 并绑定。
  **不把含数据库操作的整个方法塞进线程**；取消/失败不留 `prepared`、不留半截文件、不留无人认领副本，
  迟到结果按「行是否仍在 `prepared`」校验，绝不提交 `ready`。turns/resend 两处路由由 Lead 接线。
- **Tests：** 独立验证方按用户可见规则先建立反例（问题一 4 红走**真实 ASGI 上传路由**、问题二 6 红、
  问题三 1 红含**线程身份**证据），修复后逐项转绿；问题三另有**100,000,000 字节等号边界**的真实文件验证
  （kind=copy、sha 一致、原轮与新轮都能读出、删除原文件后仍可读、无 `.part` 残留）。
- **验证（2026-10-07）：** 独立验证方按用户可见规则先建立反例（问题一 4 红走**真实 ASGI 上传路由**、
  问题二 6 红、问题三 1 红含线程身份），修复后 **36 条验收全绿**；**实机 15/15**（假 provider + uvicorn + vite +
  msedge/Playwright，10 张截图与网络台账见阶段二报告）；Lead 亲自用**仓外独立探针**复核三条关键：
  客户端暂停时上传请求自己返回且无残留、未声明完整答案进回答区且只 **1 次调用**、硬链接失败后复制线程
  为 `asyncio_1`（非事件循环线程）且闸门关闭期间循环仍在推进。闸门：后端全量 **EXIT=0**、
  前端 **134 files / 1148 tests** + `vue-tsc` 0、`check_docs` 通过。
- **CI 已知 flake（非本轮引入）：** `backend (windows-latest)` 上既有测试
  `test_interactive_during_heavy_work::test_health_probe_stays_responsive_while_slow_prediction_runs`
  （阈值 100ms）在共享 runner 上越线（观测到 1191ms / 121ms），而本轮**未改动**该文件、本机带 6 个抢核进程
  连跑 5 次全绿、上一轮 CI 亦曾通过 —— 判为负载敏感的既有 flake；**未改阈值、未 skip**。
  其余 8 个 job（py3.11 / py3.12 / frontend / install e2e / rust×2 / frozen worker / docs）全绿。
- **Known limitations：**
  - 真实厂商模型是否按协议发出 `[[QIO:ANSWER]]` 未验证（无外网/无真实 Key）；不遵守时走**降级路径**
    （一次性交付、不重复生成），但该次回答**不是流式**。
  - 真实 uvicorn 下**客户端半开连接**（TCP 不 FIN、只是不发数据）的收尾未覆盖（用的是 ASGI 层暂停）；
    「失败与最后一块/成功提交同时到达」的确定性竞态亦未构造。
  - 原生桌面交互与真实厂商端点仍未验证。
  - 事件循环线程上的 sqlite 为 autocommit + 默认 `synchronous=FULL`，每次写都 fsync；CI 上观测到过
    数百毫秒的单次停顿（**推断**归因），本轮未改（可考虑 `synchronous=NORMAL` 或独立写线程）。

<a id="ev-p20"></a>

### P20 — 四项剩余问题：附件就绪放行 / 声明解析 / 长正文退路 / 失败原因保留（2026-10-08）

- **Status：** partial
- **背景：** P19 之后仍有四条路径有洞：附件还在复制时模型已启动；合法声明与大正文落在同一分块时识别失败
  （声明泄漏进正文）；未声明长正文超过缓冲上限后被改判过程区、并在结束时**再生成一次**；查询失败附件状态时
  真实失败原因被通用 `missing` 文案覆盖。
- **Implementation（问题一 · 附件就绪后才放行执行）：** `TurnManager.reserve / activate / abandon` 三段式 ——
  预留分配 turn_id 并落台账但**不入队、不发 TURN_START**；turns 与 resend 两处路由改为
  `precheck → reserve → await 准备 →（失败 abandon + 结构化拒绝）/（成功 activate）`；放行**按预留顺序**（FIFO，
  有界等待兜底）；resend 的 claim **只在准备成功后消费**；准备期断开/取消/关闭 → `abandon` + 清理克隆，
  台账记 `cancelled`（不是 interrupted）。**准备期间模型 0 次调用、工具 0 次执行。**
- **Implementation（问题二 · 增量前缀解析）：** 删除「探测累计超过 32 字符即判未声明」的判据，
  探测缓冲**只保存控制前缀**（`len(声明)+2`），**超出部分一律是正文**；匹配成功后同一分块剩余正文立即进回答流。
  **分块边界无关**：同一字节序列任意拆分/合并，角色、最终正文、声明隐藏、控制流语义完全一致。
- **Implementation（问题三 · 未声明长正文的角色待定退路）：** 新增 `core/answer_buffer.py` ——
  有界内存（`UNDECLARED_MEMORY_LIMIT`，**UTF-8 字节**计量）+ 超出后工作线程追加写暂存文件；
  **缓冲上限只管理资源、不决定角色**（废止「超限即判为工作调用」）；硬上限/暂存失败**如实报告**
  （可见 WARNING `answer_truncated` + 截断事实），绝不无界增长、偷偷丢字或换角色；无工具调用 → 一次性交付
  回答区、**不重新生成**；有工具调用 → 按序完整放行过程区；取消/断流/关闭/重启清理暂存。
- **Implementation（问题四 · 失败原因保留）：** `failed` 与 `missing` 严格区分并**粘性**（GET/列表/历史/payload
  不得覆盖原始原因）；只有显式重试成功或 **sha256 可验证恢复**才转 `ready`；payload 新增 `actions` 与
  `recoverable_from_source`，前端按钮由其驱动 —— 浏览器字节上传给 **`reupload`**（并明说无法从原地址恢复），
  不再给必然失败的 `retry` 或不适用的 `relocate`。
- **Tests：** 独立验证方按用户可见规则先建立反例：问题二/三 **22 红**（声明泄漏 + 角色判错 + 重复生成）、
  问题一 **2 红**（闸门关闭时模型调用=1、准备期取消后仍执行）、问题四 **6 红**（failed 被改判 missing、
  原因被覆盖）；修复后逐项转绿（问题一 8/8 含多附件/排队失败/resend 恢复/准备期关闭；问题四 8/8 含
  5 种注入 × 首次/重复 GET/列表/重新打开一致、重试换新原因）。Lead 另用**仓外独立探针**复核分块无关性
  （7 种拆法）与 20 万字符未声明长正文：**37 项全过，每种拆法只有 1 次模型调用、过程区无副本、无声明泄漏**。
- **验证（2026-10-08）：** 后端全量 **2403 tests / 0 failures / 0 errors / 10 skipped**；前端 **136 files / 1164 tests**
  + `vue-tsc` exit 0；`check_docs` 通过（32 个里程碑）；R6 三个独立验收文件 **43 passed**；
  **实机 18/18**（假 provider + uvicorn + vite + msedge/Playwright，12 张截图 + `summary.json`）；
  CI 在最终 HEAD 上 **9/9 全绿（含 Linux py3.11 / py3.12）**。
- **CI 暴露的两处「装置在 Linux 上不成立」已修（值得记住）：**
  - 复制失败注入原先包 `builtins.open`/`io.open`，**Linux 的 `shutil.copyfile` 走 `_fastcopy_sendfile`**（`os.sendfile`
    直接搬字节），不经过该层 → 注入不命中、克隆实际成功，于是「拒绝」与「模型未启动」两条断言在 Linux 上假红。
    改为打在**真实调用点** `attachments.py:1390 os.link` / `:1393 shutil.copyfile`，跨平台确定。
  - 有界等待用例原先断言 `queued`/`running` 这类**瞬态**快照；Linux 上被兜底放行的空转轮在同一 tick 内跑完，
    采样必然错过（装置诊断实测：哨兵与 runner 起止同时间戳）。改为**不可逆事实**（TURN_START / TURN_END /
    台账未完成集）+ 下界检查，并用**变异测试**证明判据未被放宽（把兜底函数摘成 `return` 后用例照样红）。
- **Known limitations：**
  - 真实厂商模型是否按协议声明仍未验证（无外网/无 Key）；不遵守时走降级路径（一次性交付，不冒充流式）。
  - 有界等待的生产值（60s）未做真实等待验证（用例改为 0.2s 验证兜底逻辑）；进程**崩溃**在准备期的台账路径
    （`queued` → 重启后 `interrupt_stale`）无用例。
  - 暂存盘真实故障（盘满/权限）只做了 OSError 注入模拟；未做真实进程 RSS 采样（只验证有界性与清理）。
  - 有一条未定位观察：复制工作线程被闸门卡住时重活池线程长时间停在 `inject.py list_active_for_node`（SQLite 读），
    怀疑与共享连接写事务有关；同期 API/SSE 仍能推进（已断言），**未定位根因**。
  - 原生桌面交互、安装包 E2E 与真实厂商端点未跑。

<a id="ev-p21"></a>

### P21 — 取消确认 / 附件就绪 / 暂存故障交付 / 等待者收尾（2026-10-08）

- **Status：** partial
- **背景：** P20 之后仍有四条路径有洞：用户中止准备（客户端 abort）后端照样放行执行；首次登记的附件仍
  `prepared`（首次复制没完成）就被当可就绪放行；暂存读取失败只写日志、回答尾部静默丢失；`abandon` 先删
  结果 Future 再 resolve，等待者永不返回。
- **Implementation（问题一 · 可确认取消）：** `X-QIO-Prepare-Id` 标识 + 幂等端点
  `POST /api/turns/prepare/{prepare_id}/cancel`（`cancelled` / `already_started` / `unknown`）；
  **服务端监测到准备期间请求断连也按同一契约 `abandon`**；`activate` 前复核取消标记，迟到的复制成功不得
  重启本轮；前端「中止」以后端**确认**为准（确认前「正在中止…」；`already_started` 走既有停止流程并如实显示，
  不得宣称「没有发送」）。实测：**真 uvicorn + 真 TCP 断连**后释放磁盘闸门，模型调用 0 次、台账 `cancelled`、
  无孤儿克隆、取消端点 200。
- **Implementation（问题二 · 唯一就绪条件）：** copy 必须 `ready` **且副本实际存在、可打开、大小与登记一致**；
  `prepared` **一律不就绪** —— 要么**等待在飞首次准备**（`asyncio.Event` 唤醒，无轮询/固定延时/第二份复制，
  有界 `PREPARE_WAIT_MS=60_000`，实例属性 `prepare_wait_seconds` 供测试收紧），要么**结构化拒绝**
  `attachment_not_ready`（人话原因含重试指引）。覆盖首次登记 / 普通发送 / 旧客户端缺字段兜底 / 重试克隆 /
  resend / 排队；**显式空列表仍表示不带附件**；任一被拒则整个绑定一个字节都不写（不留半绑状态）。
- **Implementation（问题三 · 暂存故障准确交付）：** `AnswerBuffer.collect()` 返回结构化
  `BufferOutcome(text, complete, kind, reason, total_bytes)`，`kind ∈ {complete, limit, spill_create, spill_write,
  spill_read}` —— **读取故障绝不说成「超过上限」**；事实在 `collect()` 之后、清理之前进①**可见事件**
  （`limit` → `answer_truncated`；`spill_*` → `answer_incomplete` + `kind`，写明「已交付 N / 原共 M 字节」）
  ②**轮次警告**；**交付正文 = 已确认可交付的原样部分**（不把说明追加进正文）；`_maybe_fallback` 在结果
  不完整时**不再调用模型**。
- **Implementation（问题四 · 放弃预留先兑现等待者）：** `abandon` 先按既有约定兑现该轮所有等待者再清结果表；
  重复 `abandon`/`cancel`/`shutdown` 幂等；单个等待者超时/取消不影响共享 Future 与其它等待者；终态不被
  迟到 `abandon` 改写；放弃后后续就绪预留仍能推进。
- **Tests：** 独立验证方按用户可见规则先建立反例（问题一 1 红：真 TCP 断连后仍执行；问题二 3 红：prepared
  未就绪被调用；问题三 3 红：读取失败 0 警告 / 创建·写入被说成「超出上限」；问题四 5 红：等待者永不返回），
  修复后**四文件全部转绿**。Lead 亲自复跑四文件（含真 TCP 断连用例）确认。前端「中止确认」由 DOM 用例 +
  实机截图覆盖。
- **验证（2026-10-09）：** 后端全量 **2445 tests / 0 failures / 0 errors / 10 skipped**；前端
  **137 files / 1167 tests** + `vue-tsc` exit 0；`check_docs` 通过；`agent.eval.run` 与基线一致（verdict=skip）。
- **两个集成期发现（都非本轮验收项的错误）：**
  1. **准备期取消的监听任务死锁**（Lead 代修，`_prepare_with_cancel`）：断连监听挂在 Starlette
     `BaseHTTPMiddleware` 的 `wrapped_receive` 上，那个 receive 要等**本请求的响应完成**才返回
     `http.disconnect`，而响应要等路由返回 —— `finally` 里再 `await` 这个被取消的监听任务就是**自己等自己**
     （`test_turn_journal` 两条 resend 用例实测永不返回，全量卡住）。修法：bind 任务**取消并等待**（克隆清理
     挂在它身上）；监听任务**只取消不等待**（CancelledError 在其下一个 await 点送达）。
  2. **就用未就绪附件点发送：前端本就有一道可见闸门**（`attachmentBlockReason`，自附件链路 `9b716ca` 起即有）：
     prepared 附件按「发送」**不发请求**、屏幕显示「附件还在准备中…」。独立验证方的实机装置按
     `data-test` 读原因元素而该元素当时没有 `data-test` → 读成「无任何拒绝提示」，被误列为
     「待定性的观察」。补上 `data-test`（`attach-error`）+ 2 条 DOM 用例定性。
- **Known limitations：**（见 `docs/verification-r7-phase2.md` §4）：60s 生产等待值未真实等待、准备期**进程崩溃**
  台账路径无用例、真实磁盘故障仅 OSError 注入、多实例 tmp 清理竞争、重开对话后警告可见性未验证、
  实机带附件发送的 3 条证据因前端就绪闸门不可达（后端门由 HTTP/ASGI 层覆盖）、HTTP/2 与反代下断连行为、
  真实厂商/原生桌面/安装包未验。
- **Known limitations：**
  - 60s 准备等待生产值未做真实等待验证（用例收紧到亚秒）；准备期**进程崩溃**（非优雅关闭）台账路径无用例。
  - 真实磁盘故障（盘满/掉线）只做 OSError/FileNotFoundError 注入；多实例共用 `<data_dir>/tmp` 的暂存清理竞争未验证。
  - 「重新打开对话后不完整警告是否仍可见」未验证（取决于轮次事实持久化）；警告事实按契约**不进正文**。
  - 事件循环上 sqlite `synchronous=FULL` 的 fsync 停顿（推断，未改）；真实厂商/原生桌面/安装包未验。

<a id="ev-p22"></a>

### P22 — 带附件发送 CORS / 精确取消目标 / 兼容路径整体拒绝 / 暂存完整性（2026-10-09）

- **Status：** partial
- **背景：** P21 之后仍有四条：新取消头 `X-QIO-Prepare-Id` 没进 CORS 允许列表，带附件发送在**浏览器侧的预检
  被直接 400 Disallowed CORS headers** 拦截（r7 报告里「带附件发送 no-request」的真根因）；取消确认返回
  `already_started` 后前端停的是 `stopActiveTurn()`（**另一轮在跑时会被误伤**）；旧客户端兼容路径在等待期间
  **重新枚举**未绑定附件，`_bindable` 不满足即 `continue` —— 复制真实 failed 的附件被静默丢掉、该轮照常执行；
  `AnswerBuffer.collect()` 只把读取 OSError 当故障，暂存被**截短/清空/异常增长**或**多字节边界损坏**时
  仍标 `complete=true`（把成功保存量说成完整生成量）。
- **Implementation（问题一 · CORS）：** `X-QIO-Prepare-Id` 纳入 `allow_headers`（Lead 实施，`725fc75`）；
  保留既有认证、可信来源与 Host 检查；预检过后正式请求仍走认证。前端发送失败给可理解原因、保留草稿与附件。
- **Implementation（问题二 · 精确取消目标）：** `already_started` 回执里的 `turn_id` = 唯一取消目标 ——
  新增 `session.stopTurnById(turnId)`，`Composer` 用 `stopConfirmedTurn` 以它为准；身份缺失明确说明、
  **不静默退回** `stopActiveTurn()`（普通停止按钮语义不变，有用例钉住）；文案依事实（发出停止请求 ≠ 已停止、
  已执行不得称「没有发送」）；`preparingHandled` 让重复点击只问一次。
- **Implementation（问题三 · 兼容路径整体拒绝）：** 进入兼容发送**枚举一次并固定**集合快照，等待期间
  **不重新枚举**；快照内任一附件失败/取消/删除/超时/不可读/被占用 → **结构化拒绝整轮**（复用显式路径同一份
  判据与 code）；等待之后到落库之间**不再有 await**（`_recheck_planned` 按当下事实复核全部再一次落库）；
  快照为空 → 正常执行；历史失败记录不阻断纯文字发送。
- **Implementation（问题四 · 暂存字节事实核对）：** `collect()` 核对实际读回与成功写入的字节事实 ——
  截短/清空/异常增长/非法 UTF-8（含中文末字截断的多字节边界）**不再被当完整交付**、不用 replacement 字符
  掩盖；三个数字分开记（`generated_bytes / saved_bytes / delivered_bytes`，`total_bytes` 降为只读别名），
  警告统计名称真实；事实走可见事件 + 轮次警告，不重调模型。
- **Tests：** 独立验证方先在基线跑出四项红（预检 4 红 / 取消目标 5 红 / 兼容路径 8 红 / 暂存完整性 4 红，
  另有绿守卫确认边界），修复后**同一套断言**在集成分支四文件全绿；实机**跨来源真浏览器 12/12**（请求级观察：
  预检 200、POST 真到达 + prepare 头、回执绑定、`read_attachment`、回答完成；10 张截图 + summary.json）。
- **验证（2026-10-09）：** 后端全量 **2460 tests / 0 failures / 0 errors / 10 skipped**；前端
  **138 files / 1178 tests** + `vue-tsc` exit 0；`check_docs` 通过（34 里程碑）；`agent.eval.run` 与基线一致
  （verdict=skip）。`test_turn_journal.py` 在 Lead 集成树上单独复跑 EXIT=0（独立验证方本机曾停住，判定为其
  环境残留进程所致，非产品问题）。
- **过程记录：** 本轮发生一次 **git stash 跨 worktree 撞车**（`git stash` 是仓库级共享栈）—— A/B 工作区曾
  交叉污染，按共享 FS 复制 + 哈希核对恢复，**多 worktree 禁用 git stash** 已写入契约
  （`docs/plans/2026-10-09-send-cancel-integrity.md`）。
- **Known limitations：**（见 `docs/verification-r8-phase2.md`）真实硬件级损坏未验证（用真实文件操作模拟）、
  多实例共写同一 tmp 目录未验证、100MB 兼容路径与引用型 changed 时序未单独造例、Windows 原生窗口
  与安装包 E2E 未跑、真实厂商未验。

<a id="ev-p23"></a>

### P23 — 对话过程区/流式/附件审计集中修复（F01—F24，2026-10-09）

- **Status：** partial
- **背景：** 对 P16—P22 这条开发线做一次集中审计（F01—F24）：先在**基线**上跑反例（能失败），
  再逐项修复并复跑；同时把 C1—C8 冻结成本轮契约（终稿见 `docs/architecture.md` §12.1.7）。
  审计范围：附件读取与资源边界、流式结束语义、输出脱敏、未声明前缀中断、前端 turn 归属与回答校准、
  Markdown 列表渲染、耗时口径、附件前后端一致性。集成期另发现相邻路径 F25（TOOL_END 出口未脱敏），
  一并登记；逐项判定见文末「本轮判定」。
- **Implementation（附件读取与资源边界 · F01/F02/F21/F22/F23）：** `backend/src/agent/tools/attachment_tools.py`
  - **有界解压/解析**：zip 成员数与单成员字节、累计解压字节、共享字符串与整份解析总量都有预算；
    超资源给**明确、可理解的限制原因**，不伪装成完整读取成功。
  - **超长单行的有界分块与增量解码**：不再按整行分配、不再整文件解码；单行按片段分页。
  - **可中止的读取调度**：解析/解压在「不让事件循环被同步解析阻塞」的前提下推进，取消能中断本轮读取。
  - **编码嗅探的未完成尾字节处理**：被截断的 UTF-8 多字节序列不再被误判成另一种编码。
  - **分页事实与实际交付一致**：截断时 `next_offset` 指向真实继续位置；超长行引入**行内片段游标**
    （`next_fragment_offset` / `next_cursor`），旧游标兼容；元数据反映实际交付内容。
  - **测试：** `backend/tests/test_acc_a_f01_parse_bounds.py`、`test_acc_a_f02_line_bounds.py`、
    `test_acc_a_f21_scheduling.py`、`test_acc_a_f22_encoding.py`、`test_acc_a_f23_paging.py`。
- **Implementation（流式结束语义 · F06）：** `backend/src/agent/adapters/native.py`、`anthropic.py`、
  `core/loop.py`、`core/turn.py`、`storage/turn_journal.py`
  - `TURN_END.status` 终态集合新增 `incomplete`，**只**用于不完整 EOF（`reason_code == "incomplete_stream"`）：
    native 无 `finish_reason`、anthropic 无 `message_stop`、仅 usage/空分块、未结束的工具调用。
  - 厂商合法终止保持诚实区分而不升级为失败：`length_limit`、`content_filter` 的 status 仍是 `completed`，
    只用 `reason_code` 区分。
  - `incomplete` 时：**已确认正文保留**在 `final_content`，**未确认后缀不得出现**，`stopped_by=system`，
    带人话 reason，`actions` 含 `retry`；语义贯穿 adapter → loop → `TURN_END` → 前端 → **历史台账**
    （`turn_journal.record_facts` 落 `reason_code/reason/stopped_by/actions`），刷新后仍是「未完成 + 原因 + retry」。
    终态表现由 `core/turn.py` 的 `TERMINAL_STATUSES` 与 `_completion_status` 定稿；`turn_journal` 的终态
    集合同步接受 `incomplete`（**不折算成 `failed` / `completed`**），刷新 / 重连 / 分页都如实带回。
  - **测试：** `backend/tests/test_acc_b_stream_end.py`、`test_acc_f_06_incomplete_stream.py`、
    `backend/tests/test_acc_b2_incomplete_status.py`。
- **Implementation（输出脱敏跨分块 · F07）：** `backend/src/agent/trace/redact.py`、`core/loop.py`
  - 所有可观测输出（增量 / 累计快照 / 一次性正文 / 最终校准 / 注释 / 事件 / Trace / 历史 / 错误）
    统一走 `redact_text`；**先脱敏再发布**。
  - 跨分块敏感值用**有界未定稿尾部缓冲**（`undecided_tail_length`）：尾部不发布，直到确认没有完整对齐再放行；
    缓冲有界、随流推进释放，**不退化为「整段生成后显示」**。
  - **测试：** `backend/tests/test_acc_b_redact_stream.py`、`test_acc_f_07_stream_redaction.py`。
- **Implementation（F25（相邻路径新发现）· TOOL_END 出口未脱敏）：** `backend/src/agent/core/loop.py`
  - 相邻路径同范围：`TOOL_END` 的 `error` 与 `content_preview` 在**发布之前**过 `redact_text`，并与
    **同源落库**（`tool_state.finish`、工具事实、工具历史 `_record_tool_call`）同口径 —— 工具失败信息里的
    登记敏感值不得从事件出口或历史漏出（Lead 接手，提交 `59c3766`）。
  - 发现方式：独立验证者（acc-f2）在集成分支上用最小反例复现（合成敏感值经必失败工具的 `ToolResult.error`
    进入 `TOOL_END`，SSE 出口原样发布；对照路径均已脱敏）。
  - **测试（反例）：** backend/tests/test_acc_f_25_tool_end_redaction.py（独立验证者产出、尚未并入本分支，
    见「后续依赖」）。
- **Implementation（未声明前缀中断不丢字 · F19）：** `backend/src/agent/core/loop.py`
  - 在短角色前缀阶段被中断时，保留可交付文本并**如实标记未完成**；**完整控制声明不泄漏为正文**。
  - **测试：** `backend/tests/test_acc_b_prefix_interrupt.py`。
- **Implementation（前端 turn 归属与回答校准 · F05/F11/F12）：** `frontend/src/stores/events.ts`、
  `stores/session.ts`、`components/TurnProcess.vue`、`components/MessageStream.vue`、`services/api.ts`；
  后端 `backend/src/agent/core/turn.py`
  - 过程 / 工具 / 回答 / 结束事实按服务端 `turn_id` 归属；**排队 turn 不改变活动轮**。
  - `applyFinalAnswer` 按 **turn 身份**校准（不再用「全文是否相等」判断同一次回答）；系统核对注释走
    `TURN_END` 独立字段 `annotation`（兼容 `final_annotation`），在独立「系统事实」区域渲染；
    `final_content` 保持**纯正文**、正文只出现一次、不重启打字动画。
  - **排队轮取消**留下自己的结束事实：`cancelled` / `reason_code=user_stopped` / `stopped_by=user` /
    `actions` 含 `retry`，立刻发出，不影响活动轮；后端在 `core/turn.py` 里**补发恰好一条 `TURN_END`**
    （`end_actions=("retry",)`，先落台账与 `record_facts` 再清理队列标记），前端 `events.ts` 对「非 active
    但已知 turn」的 END 按该轮归属消费，`TurnProcess.vue` 如实显示「未完成 / 已取消 + 原因 + retry」。
  - **测试：** `frontend/src/stores/__tests__/acc_c_final_answer.test.ts`、`acc_c_queued_cancel.test.ts`、
    `acc_f_05_active_turn_ownership.test.ts`、`acc_f_11_final_answer_annotation.test.ts`、
    `frontend/src/components/__tests__/acc_c_turn_identity.test.ts`。
  - **测试（集成期补齐）：** `backend/tests/test_acc_b2_queued_cancel_end.py`、
    `frontend/src/stores/__tests__/acc_c2_incomplete_turn.test.ts`、
    `frontend/src/components/__tests__/acc_c2_incomplete_ui.test.ts`。
- **Implementation（Markdown 列表内块语义 · F13）：** `frontend/src/components/MarkdownContent.vue`
  - 按 AST **递归渲染列表项内的段落 / 代码块 / 子列表 / 引用 / 表格**，保留转义与链接安全策略。
  - **测试：** `frontend/src/components/__tests__/acc_f_13_markdown_lists.test.ts`、`acc_c_markdown.test.ts`。
- **Implementation（耗时口径 · F14）：** `frontend/src/components/TurnTimingPanel.vue`、`services/trace.ts`；
  后端权威字段 `backend/src/agent/core/turn.py`
  - 用户可见**总耗时 = 排队 + 执行**（可分列），**折叠态即可显示**；明细失败不覆盖已知总耗时、
    不永久显示「读取中」；缺字段的旧记录只显示**可证明**的时间。
  - **测试：** `frontend/src/components/__tests__/acc_c_timing.test.ts`。
- **Implementation（附件前端 · F03/F04/F08/F09/F10/F24 前端）：** `frontend/src/services/attachments.ts`、
  `components/Composer.vue`、`components/MessageItem.vue`、`utils/externalLink.ts`
  - `noopener` 打开判定**不再用 `window.open` 返回值断言失败**（保留 opener 隔离、blob URL 生命周期与去重下载）。
  - 历史重传结果**归属到发起话题的待发送列表**并可恢复；异步结果按 **topic / 操作版本**落地；
    替换只在**指定的新附件 ready 且加入列表**后才提交；暂时恢复失败**不清持久化身份**。
  - **测试：** `frontend/src/services/__tests__/acc_d_attachment_open.test.ts`、
    `acc_d_restore_pending.test.ts`、`acc_d_wait_settled.test.ts`、`acc_f_03_external_open.test.ts`、
    `frontend/src/components/__tests__/acc_d_composer_reupload_replace.test.ts`、
    `acc_d_composer_topic_scope.test.ts`、`acc_d_reupload_result.test.ts`、
    `frontend/src/utils/__tests__/acc_d_external_link.test.ts`。
- **Implementation（附件后端一致性 · F15/F16/F17/F18/F20/F24 后端）：**
  `backend/src/agent/services/attachments.py`、`api/server.py`
  - 绑定跨 `await` 后按**记录身份 / 归属 / 可读性 / 操作版本**条件提交。
  - 多附件重试的中间克隆在后续失败或取消时**完整补偿回滚**（删行 + 删本次副本 + 清 `preparing`，
    原历史副本与归属不动）；取消后仍在执行的线程不得写回已撤销结果（落库前校验代际）。
  - 副本就绪含**真实打开读取探针**（`stat` 正常但打不开的副本不再放行）。
  - 引用消失的大文件重试按**当下事实**重校验；重定位用**代际版本**防止旧后台结果覆盖新结果。
  - 缺失副本可恢复时返回「**已受理且正在准备**」，而不是立即 `missing`。
  - **测试：** `backend/tests/test_acc_e_f15_binding_boundary.py`、`test_acc_e_f16_clone_rollback.py`、
    `test_acc_e_f17_readability.py`、`test_acc_e_f18_reference_retry.py`、
    `test_acc_e_f20_relocate_version.py`、`test_acc_e_f24_preparing_semantics.py`。
- **【回归修复】r8「兼容路径多附件任一失败整轮拒绝」在组合/负载下变红（2026-10-09）：**
  `backend/src/agent/services/attachments.py`（acc-e2）
  - **现象：** `backend/tests/test_r8_compat_path_reject_verify.py` 的多附件用例在组合/负载运行下返回
    200 accepted、`rejected=[]`；单文件运行通过（时序依赖）。
  - **根因：** 兼容兜底把「进入时就能带」（`_entry_carriable`）当成**快照过滤器** —— bad 附件的失败若在
    兼容路径枚举之前落库，它就被过滤掉，于是只剩 ok 附件被绑定并照常执行。
  - **修复：** 集合口径分两层 —— 进入时本话题**至少有一条能带的草稿** → 集合 = 进入时**全部未绑定草稿**
    （含进入即 failed / cancelled / missing / 不可读者）→ 任一条不合格**整轮拒绝**；**一条能带的都没有**
    → 纯文字发送（保住既有集合政策）。
  - **装置同步点：** 冻结用例只补**确定性同步点**（闸门把登记提交卡到兼容路径真正进入等待之后再放行），
    **未改任何断言**；修复实现与用例由 acc-e2 产出（集成分支并入状态以提交记录为准）。
  - **测试：** `backend/tests/test_r8_compat_path_reject_verify.py`（同一份断言，只加同步点）。
- **本轮判定（逐项）：**
  - **本轮修复：** F01—F04、F07—F10、F13—F24（集成分支复跑阶段一反例后转绿）。其中 F15—F24 是更早
    审计登记的对照项，按「先核实是否已有修复 + 反例通过」的口径处理：需要修复的已在本轮落地，
    能证明此前已有修复的只登记提交与验证，不重复实现。
  - **已有修复且反例通过：** F05（基线即绿，修复位于基线的祖先提交 `2b204d7`，反例保留为回归守卫）。
  - **本轮修复（集成期补齐后已落地）：** **F06**（`core/turn.py` 的 `incomplete` 终态出口、历史台账接受
    与前端如实消费）、**F12**（排队轮取消补发恰好一条 `TURN_END`，`end_actions=("retry",)`）、
    **F11 前端消费**（后端独立 `annotation` 字段 + 前端按 turn 身份在独立「系统事实」区域渲染）。
  - **本轮修复（相邻路径新发现）：** **F25**（`TOOL_END` 出口与同源落库脱敏，Lead 接手 `59c3766`；
    反例由独立验证者随阶段二并入）。
  - **本轮修复（回归）：** r8「兼容路径多附件任一失败整轮拒绝」的负载回归（acc-e2，见上）。
  - **未完成 / 未实测：** 见下「Known limitations」。
- **Tests：** 上列每个实现分组都带对应的反例/回归文件；独立验证方另有按产品规则先建红、再逐项转绿的
  基线反例（逐项登记处见 `docs/plans/2026-10-09-process-attachment-audit-consolidation.md` §一）。
- **验证（2026-10-09）：** 本轮文档侧验证 `python scripts/check_docs.py` 退出码 0；
  后端全量与前端 `npx vue-tsc --noEmit` / `npm test`、以及实机取证由独立验证方在阶段二复跑产出
  （具体数量随时会变，不写进本文件）。阶段一的基线反例与逐层证据见本轮验证报告。
- **Known limitations：**
  - **真实厂商端点未实测**：F06 的不完整结束语义只在假 provider 脚本与**真 HTTP + 真 SSE 的本地假厂商**上验证，
    OpenAI / Anthropic 实网行为未验。
  - **Windows / Tauri 原生文件入口未实测**：原生选择器、拖放与原生打开只有编译级验证，没有在运行中的
    桌面进程里手工点过；浏览器环境拿不到真实路径，只能上传字节（能力限制如实提示）。
  - **实机取证与跨层组合（阶段二）已完成**：10 张截图、11/11 通过（`docs/verification-shots-acc/summary.json`、
    `docs/verification-shots-acc/visual-report.md`），跨层组合用例 `backend/tests/test_acc_f_20_cross_layer_combination.py`
    覆盖「排队 + 取消 + 不完整结束 + 注释」的正常与异常两路。真实厂商端点、Windows/Tauri 原生入口仍未实测
    （见 `docs/verification-acc-phase2.md` §六）。
  - **兼容路径（旧客户端不传 `attachment_ids`）下，话题里未绑定的陈旧失败草稿会阻断带附件发送**，
    直到用户删除它或重试成功；**显式 `attachment_ids=[]` 的纯文字发送不受影响**（新客户端一律走显式路径）。
  - **读取预算与分页的旧游标兼容**只覆盖实现声明的旧形态；真实海量超长行文件的端到端分页未做耗时取证。
- **后续依赖：** 阶段一的基线反例见 `docs/verification-acc-phase1.md`；阶段二的逐项判定报告见
  `docs/verification-acc-phase2.md`（含 F25 与 r8 兼容路径回归）；F25 的最小反例见
  `backend/tests/test_acc_f_25_tool_end_redaction.py`。以上均已并入本分支，可被 `python scripts/check_docs.py` 校验。
- 契约终稿见 `docs/architecture.md` §12.1.7，逐项状态表见 `docs/plans/2026-10-09-process-attachment-audit-consolidation.md` §一。

<a id="ev-p24"></a>

### P24 — 七项残留边界问题收尾（R1—R7，2026-10-10）

- **Status：** partial
- **Implementation（本轮修复）：**
  - **R1 定位/复制的代际提交边界**：`backend/src/agent/services/attachments.py` —— 每个复制操作/代际使用
    **独有临时文件**（`temp_path_for`，后缀仍是 `.part` 以便重启清理认领），提交只在覆盖
    「再校验代际 + 核对本操作写出的文件身份（st_dev/st_ino）+ `os.replace`」的**短锁**内完成（锁不覆盖复制）；
    已提交但落库失败时按身份回滚**本操作**的副本（不误删新代际文件）；克隆与上传同纪律。
  - **R2 集合放行的整组复核**：同文件 `_reverify_committed`（不写库、不 `await`）在所有等待结束后按
    **当下事实**复核每条的存在/身份/归属（turn/topic/message）与副本可用性；任一条失效 → 整轮拒绝 +
    完整补偿（`bound` 清空，放行集合 == 实际绑定集合），新克隆不留半成功。
  - **R3 异步附件操作的归属与恢复写回**：`frontend/src/composables/attachmentOps.ts`（新增共享守卫）、
    `components/Composer.vue`、`services/attachments.ts` —— 每个操作在发起时捕获 (topic, 附件, opToken)；
    移除/发送确认使在飞操作失效；removed tombstone 随待发送持久化、跨卸载重挂载仍有效；
    `restorePendingAttachments` 改为**返回补丁**、由 Composer 在修订号一致时合并（只新增，绝不整表回写旧快照）。
  - **R4 选择期话题归属**：同批文件 —— `pickFile`/`addPaths`/`relocate` 在**点击入口**捕获发起 topic 与操作身份，
    返回后不再读 `currentTopicId`；取消只清理自己的选择意图。
  - **R5 系统注记的历史恢复**：`frontend/src/stores/session.ts` 的历史转换读 `raw.annotation`
    （字段优先；仅字段缺失才从正文拆旧内联；并存只渲染一份；异常 raw 不制造虚假提醒），渲染层独立
    「系统事实」区域、正文与注记各一次。后端形状 `{verified, annotation}`（`services/turn_orchestrator.py` 既有）。
  - **R6 回答身份校准**：`TURN_END.answer_id`（= 最终校准目标回答的 `delta_id`；`core/loop.py` 记录最近一条
    非 interim 正式回答、`core/turn.py` 透传，无回答段为 null）；前端 `applyFinalAnswer` 按身份**覆盖式**校准
    （缺省 = 不校准、显式空串 = 清空目标正文、无身份 = 校准该 turn 最后一条正式回答），删除文字相似度/前缀判定
    （`mergeFinalBody`）。
  - **R7 终态动作一致**：`core/turn.py` `user_stopped → ("retry",)`（`interrupted` 保留 `resend`）；
    `storage/turn_journal.py` 与 `api/server.py` 做**读时投影**：cancelled 轮的旧 `resend` 归一成 `retry`、
    真正可恢复（用户消息、未被 claim）的 interrupted 行补 `resend`（已领取/系统通知轮不补），**journal 行不改写**；
    前端 `components/TurnProcess.vue` 与 `stores/session.ts` 同规则归一；`retry` 用既有发送接口创建**新 turn**
    （同话题 + `retry_of_turn_id` + 附件按既有克隆规则），只有点击才执行、重复点击只产生一轮。
- **Tests：** `backend/tests/test_fb_a_r1_stale_relocate_overwrite.py`、`test_fb_a_r2_group_recheck.py`、
  `test_fb_d_r6_answer_id.py`、`test_fb_d_r7_actions_retry_resend.py`、`test_fb_d_r5_history_annotation.py`；
  前端 `fb_b_attachment_ops` / `fb_b_restore_patch` / `fb_b_attachment_ownership` /
  `fb_c_r5_annotation_history` / `fb_c_r5_annotation_dom` / `fb_c_r6_answer_identity` / `fb_c_r7_turn_actions`；
  以及 F01—F25 与 r8 兼容路径等既有回归。
- **Known limitations：**
  - 放行之后、模型真正读取之前，用户仍可能删除文件；R1/R2 不宣称消除这一段，读取侧按当下事实报错。
  - R2 被拒回执里的 id 是本轮克隆行 id（克隆失败时回落到用户请求的源行 id）；前端按「实际请求的那条」理解。
  - `copy_to_disk` 的 `on_commit` 是**测试用**确定性缝（默认 None）。
  - 兼容路径下话题里未绑定的陈旧失败草稿仍会阻断旧客户端带附件发送（P23 既有已知限制）。
- **后续依赖：** 逐项判定与实机取证见 `docs/verification-final-boundaries-phase2.md`；
  基线反例见 `docs/verification-final-boundaries-phase1.md`；契约见 `docs/architecture.md` §12.1.8。


<!-- 并入 main 时的编号处理（2026-10-11）：互动线与 main 各自用过 P16–P24，
     这里把互动线的各轮改号为 P25–P33，正文逐字保留（只改标题编号）。 -->
