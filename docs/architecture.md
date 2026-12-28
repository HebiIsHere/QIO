# QIO 架构文档

版本：v0.9（Turn Runtime / Trace / 预算 / 能力安全重构后，2026-09-12）
实现进度与已知限制看 `docs/status.md`；产品、界面部件、互动板字段与话题操作的标准名看 `docs/QIO-Terminology.md`；本文主要描述**实际结构与契约**。产品目标、设计原则与负责人已确认的要求见 [现行产品规范](product/README.md) 和 [决策记录](product/decisions.md)，不能由本文的当前实现反推产品目标已经实现。

---

## 1. 项目定位

QIO 是一个面向长对话的本地优先 agent：对话以网状话题组织，而不是线性会话列表。

- 长对话不因会话变长而简单丢失上下文：记忆域 + 知识域双基础设施
- agent 可通过对话自主创建工具，工具与内置工具并列，创建需人工审批
- 模型全部由用户自带 Key（BYOK），没有系统自有 Key
- 数据留在本机：SQLite + 系统凭据库，后端独占管理

## 2. 技术选型

| 层 | 选型 | 说明 |
| --- | --- | --- |
| 后端 | Python 3.11+ / FastAPI | sidecar 子进程，本地 HTTP + SSE |
| 依赖 | uv（`backend/uv.lock`） | 本地与 CI 同一套锁定版本 |
| 存储 | SQLite（WAL）+ 顺序迁移 | 嵌入式；schema 版本见 `agent/storage/schema.py` |
| 凭据 | 系统凭据库（keyring） | 密钥永不落盘 |
| 前端壳 | Tauri 2（Rust） | 窗口与 Python sidecar 生命周期 |
| 前端框架 | Vue 3 + Vite + TypeScript + Pinia | — |
| 前端 npm | `npm ci`（`package-lock.json`） | 与 CI 一致 |

运行形态：Tauri 壳启动 Python sidecar，前端通过 localhost HTTP + SSE 与后端通信。前端壳可整体替换，后端协议不变。

### 2.1 sidecar 进程所有权（2026-10-03 实测定稿）

发布产物里的 `qio-backend.exe` 是 **PyInstaller onefile**：它是 **launcher + child 两个进程**，
**真正监听端口、提供服务的那个是 child**；两者 `ExecutablePath` 完全相同，**按名字或路径都分不出父子**。
（`backend/.venv/Scripts/python.exe` 在开发态有同样的形状：它是 uv 的 trampoline，工具代码跑在它起的子进程里。）

所有权规则（唯一事实源，实测记录见 `docs/process-lifecycle-verification.md`）：

- 壳在 `spawn()` 返回后**立刻**把 sidecar 放进一个 `KILL_ON_JOB_CLOSE` 的 Job Object，句柄由壳持有；
  **句柄随壳消失 = 系统连带终止 job 内所有进程**，所以壳正常退出、被强杀、被安装器结束都干净。
- **时序是这条修复的一部分**：child 比 launcher 晚约 1~2 秒才创建（launcher 要先解包），
  assign 必须紧跟 `spawn()`；等 child 出现再 assign，child 会**逃逸**。这条有单测反证钉住。
- job 建不出来 / assign 失败时，退出路径按 **pid** 结束整棵树（`taskkill /PID <pid> /T /F`）。
  **绝不允许按进程名杀** —— 会误伤开发实例、测试实例与其它安装实例。
- 运行中的 `qio-backend.exe` **可以改名，但不能删除、不能原地覆盖**（WinError 5 / EACCES）。
  所以「端口已经关了」**不等于**「文件没被锁」，更新与卸载都要按这个事实设计。

### 2.2 工具专用环境（ToolEnv）用哪个解释器

冻结后 `sys.executable` 就是 `qio-backend.exe`，**它不能当 Python 解释器用**（拿它跑 `-m venv` 只会再起一个后端）。
所以：非冻结态仍用后端自己的解释器；**冻结态按 `QIO_PYTHON` → Windows `py -0p` → `PATH` 找**，
并要求 major.minor 与后端一致；找不到时给出**可行动的明确失败**且不起任何子进程。
这意味着**安装版要为用户工具准备依赖环境，前提是机器上有一个匹配的 Python** —— 这是已知的产品级限制。

## 3. 分层总览

请求自上而下穿过这些层，每层只依赖它下面的层：

```
UI（Tauri 壳 + Vue）
   │  HTTP + SSE
   ▼
API / EventBus
   │
   ▼
TurnManager                    ← 每个 turn 的身份、排队与取消在这里确定
   │
   ▼
TurnOrchestrator / Agent Runtime
   │
   ├───────────────┬───────────────────┐
   ▼               ▼                   ▼
Context Engine   Capability Engine   Model Adapters
   │               │                   │
   └───────────────┴───────────────────┘
                   ▼
              Local Store（SQLite / 归档 / 嵌入 / 审计 / Trace）
```

依赖方向是单向的：下层不认识上层。核心层（Runtime、Context、Capability）只使用 QIO 自己定义的数据模型，不接触任何厂商 SDK 的响应对象。

## 4. 各层职责

### 4.1 API 层

- FastAPI 路由 + `EventBus`：订阅者扇出、断线重连后的重放缓冲
- SSE 信封：`{ type, id, ts, data }`；事件类型集合以 `agent/api/events.py` 为准，文档不写死数量
- 事件里带 `turn_id`，前端据此把工具事件、警告、用量归属到具体一轮
- 本机 API 边界（2026-09-15 定稿）：`agent/api/auth.py` 的 `SessionAuth` 要求会话令牌
  （`Authorization: Bearer` / `X-QIO-Session`，由桌面壳或开发脚本注入 `QIO_SESSION_TOKEN`），
  CORS 只信任 QIO WebView origin（`http://tauri.localhost` / `tauri://localhost`）与显式开启的
  开发 origin，Host 必须是回环地址；SSE 因为不能带 header，改用一次性、短 TTL、
  `scope=events` 的 ticket（`POST /api/events/ticket`），主令牌不进 URL。
  `GET /api/instance` 返回 `instance_id`/`pid` 供身份确认；`POST /api/events/test`
  只在开发模式注册（生产构建里路由不存在）。

### 4.2 TurnManager（单轮边界）

`agent/core/turn.py` 定义两个东西：

- `TurnContext`：属于**一轮**的全部可变状态（turn_id、输入、话题、预判、注入计划、loop 引用、取消状态、工具记录、通知、用量、结果）
- `TurnManager`：负责创建 turn_id、维护 active turn、排队、取消、关闭清理、以及把通知投递到正确的 turn

原则：**进程级服务挂在 AppContext / RuntimeServices；单轮状态挂在 TurnContext。** 不允许再把「当前 turn」的状态放在长生命周期对象上。

**生命周期协议（唯一事实源）**：TurnManager 负责发出全部 turn 事件——

```
accepted ──▶ running ──┬──▶ completed
                       ├──▶ failed
                       ├──▶ cancelled
                       └──▶ unavailable
```

- 每个被受理的 turn **恰好**一个 `TURN_START` 与**恰好**一个 `TURN_END`
  （后者在 `finally` 里收口，异常路径也不例外）；
- `TURN_END` 带 `{turn_id, status, final_content, error}`，并沿用旧字段作为兼容入口；
  自第三阶段 C 起，若 `TurnResult` 带 `answers`，它同时携带 `answers`（按逻辑回答列出
  `answer_id/topic_id/delivery_epoch/content/segments/status`）、`segments`、
  `final_answer_id` 与 `final_delivery_status`。逐段校准时前端以 `answers/segments`
  为准，不拿合并后的 `final_content` 覆盖各独立段；旧生产端或缺少 `answers` 时，
  `final_content` 仍按旧协议校准最后一条正式回答。`ERROR` 只表示「出错了」，永远不承担
  结束 turn 的职责；
- `AgentLoop` 只负责 planning/act/observe，不发 turn 事件 —— 它同时被 subagent、
  维护任务、工具开发流水线复用，这些都不是 turn；
- `POST /api/turns` 在受理时就返回 `{turn_id, status}`，前端不必从 SSE 里猜请求身份；
- 取消检查点覆盖模型调用前后、工具调用前后、下一次迭代前、持久化最终回答前、
  收尾记忆处理前：取消后不再发起新的模型/工具调用，也不把后续内容保存成正常最终回答。
- 第三阶段 C 的多段交付不改变“每个 turn 一条 `TURN_END`”的边界：`TurnResult.answers`
  记录本次轮次中一个或多个**逻辑回答**（同一连续交互），每个逻辑回答由有序的正式
  **段（正式回答段）**组成，最终保存为一条 `assistant` 消息；已交付段在取消、失败或
  提问暂停时保留并如实表示状态。

### 4.2.1 工具执行状态（终态可恢复）

`EventBus` 是**实时通知**渠道：极端积压下允许丢弃可合并的过程事件（`TOOL_START`、
`TOOL_END` 也在其中）。但「这次工具调用最终是成功、失败还是取消」是服务器**已经知道的事实**，
不能因为一条通知没送到就永久变成「未知」。所以工具执行有一份独立于事件流的权威状态：
`backend/src/agent/core/tool_state.py` 的 `ToolExecutionState`（进程级、纯内存、有界）。

```
tool/start ──▶ 权威状态 running ──────────────────▶ SSE TOOL_START
tool/end   ──▶ 权威状态 success / failed / cancelled ──▶ SSE TOOL_END（带 status）
```

- 写权威状态**先于**发实时事件：事件丢了，终态仍然查得到；
- `GET /api/runtime/state` 的 `tools` 由它生成（活工具 + 最近结束的工具），
  这是 RESYNC 的恢复入口。前端按 `tool_call_id` 匹配、用 `turn_id` 校验后把卡片核对成
  真实终态 —— 「没收到通知」不等于「结果未知」；
- retention 以恢复需求为准：active Turn 的记录一律保留，其余终态记录按 TTL 与最大条数回收；
- 它**不是**事件日志、不是工具输出归档，也不落盘：进程重启后为空，此时界面显示
  「结果未收到」是诚实答案（不接受限制与保证见 `docs/status.md` 的 P13）；
- Subagent 内部工具不属于主对话：既不返回给前端，也不新增对应 UI（独立任务仍只恢复 Task 级状态）。
- 结构化结果事实（2026-11-09 对话页 0.3.0 轮）：`TOOL_END` 另带 `code`（稳定机器代码，
  例如 `exit_code` / `evidence_not_found`）与 `result_status`（`ToolResult.status` 原值，
  例如 `awaiting_approval`）；`tool_records` 迁移 **75** 持久化
  `code` / `category` / `recoverable` / `result_status`（旧行为 NULL）。任务栏与过程区
  只按这些程序字段生成可读结论，不按错误文本关键词猜。

### 4.3 TurnOrchestrator / Agent Runtime

`agent/services/turn_orchestrator.py` 把一轮拆成可读的流水线：

```
begin          adapter 选择 + 锚点 + Trace 开始
build_context  话题预判 / 分类 + 记忆写入 + 上下文组装
execute_loop   AgentLoop：planning → act → observe
persist        话题切换时迁移当前消息 + 写入助手消息
post_turn      片段封块 / 滚动整理
finish         Trace 收尾 + 结果
```

Agent Runtime 自身的状态机在 `agent/core/loop.py`：

| 阶段 | 做什么 |
| --- | --- |
| PLANNING | 组装提示 → 调适配层 → 得到文本或工具调用 |
| ACT（TOOL_EXEC） | 执行工具，单工具失败被隔离成结果 + 警告 |
| OBSERVE（OBSERVING） | 工具结果回喂模型 |
| BUDGET | 迭代次数与 token 双约束；`core/guard.py` 另外拦截「同一失败调用反复重试」 |

### 4.4 Context Engine

只做**读侧**的上下文构造（`agent/services/context.py` 的 ContextAssembler），不修改 turn / 进程状态。

| 组成 | 位置 |
| --- | --- |
| Memory | `agent/memory/`、`agent/services/memory_lifecycle.py` |
| Knowledge | `agent/knowledge/` |
| Topics / 锚点 | `agent/graph/` |
| Entities | `agent/entities/` |
| Retrieval | `agent/services/retrieval.py`、`agent/services/affinity.py`、`agent/selector/` |
| Context packing | `agent/services/injection.py`、`agent/services/token_budget.py`、`agent/services/decay.py` |

记忆检索的排序**只有一个权威入口**：`agent/services/retrieval.py::Retriever.search`。
`agent/selector/` 只负责产出候选与底层相关度（规则分项作为 `signals` 带出，**不参与候选阶段排序、也不据此截断**）；
权重集中在 `agent/services/params.py::RETRIEVAL`（`RetrievalConfig` 的默认值直接取自它，不再各写一份）。
话题判定同理只有一个入口：`agent/services/affinity.py::classify`，由 `services/predict.py` 提供 owner 证据。

话题指纹（first hop）有两个入口，数据口径相同：单话题 `TopicService.fingerprint(topic_id)`（轻量路径，
不反查全库）与批量 `TopicService.list_topic_fingerprint_pairs()`（一次话题列表 + 一次片段活动时间 +
一次窗口排名查询，SQL 次数不随话题数增长，同时带出 `Node.meta` 供判断已结束话题）。
`Retriever.search()` 在**单次**查询内按需加载这一份批量指纹：默认排序权重 `affinity_weight == 0`
且候选生成不需要推断提示时不读指纹；非零亲和或改写/扩展需要时只读一次，并在亲和评分与改写之间复用。
不引入跨轮/进程级缓存，改库后下一次查询即看到最新数据。

预算模型（`TokenBudgetPlanner`）不是「上下文窗口 × 固定比例」：

```
context_window
  - system prompt
  - adapter / 协议开销
  - 工具定义
  - 当前用户输入
  - completion reserve（显式保留，绝不交给注入）
  = 可用于注入的空间
```

在这个空间内再按用途分配。注入总量受硬上限约束；强制项超预算时走确定性截断，不允许静默突破。

### 4.4.1 Anchor 生命周期（2026-09-12 定稿）

先固定语义（`docs/status.md` 与前端都以此为准）：

| 概念 | 含义 | 不是什么 |
| --- | --- | --- |
| Topic | 长期存在的讨论主题（QIO、某门课、某个项目） | 不是「一个局部问题的容器」 |
| Fragment | 记忆域的分块单位：存消息、封块、生成摘要、建立索引、控制上下文规模 | 本轮**不**引入 fragment 树 / 分支 / 讨论发展节点 |
| Anchor | 当前对话**真实继续发生的位置**（话题 + 片段） | 不是「该 Topic 最新 Fragment」的别名，不是检索结果，不是 Agent 读历史的副作用，不是 Planet 的选中态 |
| Memory Search | 只读检索：哪些过去的信息可能对当前问题有帮助 | 绝不改变 Anchor（调用多少次都一样） |
| StartHere | 用户在 Planet 明确选择历史位置 →「从这里继续」（**新建接续片段**，来源片段只读） | 不是「重置到最新位置」，也不是「重新打开旧片段继续写」 |
| Agent Continue | `continue_from_fragment` 工具：Agent 在用户明确意图下显式改变讨论位置（与 StartHere 同一套语义） | 与检索分离的独立动作；不是 `set_anchor` 这类数据库动作 |
| Selected Topic | 用户在 Planet 上**正在浏览**的话题（纯前端状态） | 不是 Anchor，选中什么都不会改变当前对话位置 |
| Reference Topic | 为回答当前问题**临时读取**的另一个话题（检索 / Focus / 实体卡） | 不是导航，不改变 Anchor，也不改变选中态 |
| Pending Switch | 预测器认为「这段内容可能属于另一个话题」时给出的**建议** | 不是切换本身；用户确认前 Anchor 一动不动 |

位置存在 `cursor` 表（`active` 行 = 当前话题的位置；离开话题时旧位置写入 `history` 行）。
优先级：用户当前明确选择 > Agent 显式 continue > Topic 历史保存位置 > Topic 默认位置。

**导航版本（2026-11-10，P1-04）**：位置之外另有一张追加迁移引入的单行表 `navigation_version`，
只存**单调递增的版本号**与最近一次写入的来源/话题/片段/轮次。它不是位置、不是授权凭据：
每一次真实位置变化（用户手动进入/切回话题、选历史片段、改接续位置、工具真实导航成功）
在同一事务里把版本推进一次；渲染、重复事件、草稿编辑、收起/打开弹窗都不推进。
话题申请建立时快照 `base_nav_version`，确认前与真正写入前各校验一次；写入前那次是
`compare_and_advance` 条件更新（版本不符则整体回滚），因此不存在「检查一次就永远有效」的窗口。
版本与位置写入同源在 `services/navigation_version.py` / `services/navigation.py`。

一轮的 Focus 规则：只有「历史位置」（不是当前开放片段）才注入 Focus 块；
当前开放片段已经由短期转录覆盖，重复注入只是噪声。Focus 块结构是
`标题 + 摘要 + 开头少量消息 + （省略标记）+ 结尾少量消息`，受 `services/params.py::FOCUS.max_tokens` 硬上限
与 `TokenBudgetPlanner` 双重约束。

状态转换表（唯一事实，模糊描述（如「可能持续几轮，视情况而定」）不允许出现在实现或文档里）：

| 输入状态 | 动作 | 新状态 | 下一轮 Focus |
| --- | --- | --- | --- |
| active=(A, None) 或 (A, F27) | 用户 StartHere A13 | active=(A, F13) | F13（若 F13 不是当前开放片段） |
| active=(A, F13)（历史位置） | 一轮**成功** | active=(A, 本轮消息所在片段) | 不再重复 F13 |
| active=(A, F13)（历史位置） | 一轮失败 / 取消 | 不变 (A, F13) | 仍是 F13（重试不丢用户选择） |
| active=(A, F13) | switch_topic(B) | active=(B, B 的历史位置或 None)；A 的位置写入 history | B 的历史位置（若有，且不是当前开放片段） |
| active=(B, …) | switch_topic(A) | active=(A, A 的历史位置)；无效/跨话题片段降级为 None | A 的历史位置（若有） |
| active=(A, F13) | Agent `continue_from_fragment(F18)`（F18 ∈ B） | 新建接续片段 F19（`source_fragment_id=F18`），active=(B, F19) | F18（接续片段本身是空的） |
| active=(A, F13) | Agent `memory_search(...)` | 不变 | 不变 |
| active=(A, 无有效片段) | 任意话题内对话 | active=(A, …)（begin 只补默认话题，不猜片段） | 无 Focus |

安全降级：位置指向不存在 / 不属于该话题的片段时，一律当作「无位置」（返回 None），
既不注入错误片段，也不因为坏数据让切换抛错。

**Anchor 只有一个写入者（第二阶段）**：所有改变对话位置的动作都必须经过
`services/navigation.py::TopicNavigationService`（进入话题 / 创建话题 / 确认切换 /
从历史继续）。Planet 选中、检索命中、Predictor 判断、API 直连都**不允许**直接写
`cursor` 表；`tests/test_topic_navigation.py::test_anchor_writes_are_centralized_in_the_navigator`
是一条架构守卫测试，用源码扫描强迫这条规则。

### 4.4.2 Planet（长期话题的浏览景观）

**定位**：星球是**长期话题的空间化浏览与导航景观**，不是认知地图、不是语义地图、
不是知识图谱、不是全量数据可视化工具，也不承诺「两个话题在认知空间中有多接近」。

三个必须分开的概念：

| 概念 | 含义 | 上限 |
| --- | --- | --- |
| 总话题数 | 数据库里真实存在的话题 | 无上限 |
| 可见容量 `VISIBLE_CAPACITY` | 星球表面同时承载多少个话题点（`services/planet.py` 与 `frontend/src/planet/browseSession.ts` 必须一致） | 固定值，且 ≤ 融合环 shader 的 uniform 上限 `MAX_TOPICS` |
| 展示窗口 | 此刻窗口里具体是哪几个话题（由浏览会话维护） | 长度 = 可见容量 |

**旋转 = 推动话题流**：用户视觉上在转一个星球，产品逻辑上旋转同时在推进话题流。
位置规则分两种情况，二者的边界就是「用户此刻有没有在拖动」：

| 时刻 | 位置行为 |
| --- | --- |
| 打开星球时 | 在**整个球面**随机铺开（同一会话种子可复现），保持最小角间距、不堆在正南北极 |
| 正在拖动 / 惯性期间 | 转到背面的槽位被换成下一批话题，**新话题在球体背面随机落点**（避开已占用的方向，保持最小角间距） |
| 没有拖动（静止） | 窗口里的话题位置**完全不动**：不漂移、不跳位、不互换 |

数据替换只发生在**球体背面（用户看不见）**，用户看到的是话题从远处自然转进视野。
持续同向旋转会不断遇见新话题；短距离掉头会把刚离开的话题**连同它原来的位置**
一起放回去，因此反向浏览有连续感。

相机本身有**纵向限位**：极角限制在 35°~145°，既避免拖到极点后横向旋转退化
（那里方位角失去意义，用户会觉得「怎么拖都不动」），也保证画面里始终能看出
哪边是「上」。程序性相机移动（聚焦/拉回）遵守同一条限位，不会在补间结束后被
OrbitControls 拽一下。

**没有永久球面坐标**：`nodes.meta.layout`（旧的斐波那契球面位置）保留兼容，但不再
是核心语义；当前展示用的临时布局由 `frontend/src/planet/layoutSlots.ts` 按
「话题 + 浏览会话」的稳定种子确定性生成，用户不需要记住「橡胶实验在东北侧」。

**三层数据接口**（打开星球绝不读全量原文）：

| 层 | 接口 | 内容 |
| --- | --- | --- |
| 第一层 Planet Overview | `GET /api/planet/overview` | 有哪些话题可以展示：id / 标题 / 片段数 / 最近活动 / 摘要预览 / `visual_seed` |
| 第一层续 浏览批次 | `POST /api/planet/browse` | 接下来展示哪一批：确定性浏览序列 + 可前进可后退的游标（不返回原文） |
| 第二层 Topic Detail | `GET /api/graph/topics/{id}` | 选中话题后才读：片段目录（含真实 `message_count`）、实体、知识；**不内联 Message** |
| 第三层 Fragment Raw | `GET /api/fragments/{id}/messages?offset&limit` | 只有真正展开某段历史时才按页取原文 |

Planet 与 List/Search 职责并列：Planet 负责浏览、发现、重新遇见；List/Search 负责
准确寻找、快速进入。搜索命中的话题会被**注入当前展示窗口**，而不是要求它本来就
待在某个固定地点。

### 4.5 Capability Engine

| 组成 | 位置 |
| --- | --- |
| Tools | `agent/tools/registry.py`、`agent/tools/builtin.py`、各类内置工具 |
| Subagents | `agent/tools/subagent_tool.py`、`agent/tools/task_manager.py` |
| Credentials | `agent/credentials/` |
| Approval | `agent/tools/approval.py`（旧 request 审批输出 legacy 标识；`/decide` 拒绝 legacy，`/respond` 服务旧路径；执行结果经 `agent/tools/approval_results.py` 统一收口） |
| Sandbox | `agent/tools/sandbox.py` |
| ExecutionPolicy | `agent/tools/policy.py` |

### 4.5.1 本轮结构契约补充（2026-10-09）

* **事件打码总闸**：`EventBus.publish` 在事件进入重放缓冲与扇出**之前**对 `data` 做一次 `redact_any`。
  `ERROR` / `WARNING` / `TOOL_END` 里的报错文本、`TOOL_START arguments` 里的敏感值在实时与重连重放
  两条路径都不外泄；事件 `id` / `turn_id` / 计量字段原样保留。错误文本出口统一 `sanitize_error_text`
  （先打码、再截断），禁止再看「str(exc)[:N]」式构造。
* **命令自动放行**：`services/computer.py` 的判定是「可信可执行文件 × 明确只读语法 × 实际只读访问目标 ×
  cwd/workspace 内替身拒绝」。git 的 tag/branch/remote 按参数形态区分查询与写；`--git-dir=` 等号形式与
  `-C` 外部路径按写/逃逸处理；`cat/ls/find` 的文件操作数与 fs 工具同一套红线/根内/根外规则。
* **命令结果语义**：退出码非 0 即 `ok=False`；超时/取消按本次启动 pid 收割进程树并 `await` 退出验证，
  清理未确认时必须如实说明。
* **发送请求身份**：`POST /api/turns` 接受可选 `client_request_id`（幂等受理，重复提交返回同一 turn），
  `GET /api/turns/by-request/{client_request_id}` 提供受理查证（进程重启后如实报告 404 unknown）。
* **异步路由**：AgentLoop 的工具路由走 `ToolRouter.route_async`（结构判断在事件循环，embed/余弦经
  `agent/tools/blocking.py` 的有界执行器；缓存只在事件循环侧提交）。fs 工具的真实 I/O 同进执行器。

### 4.6 Local Store

| 用途 | 位置 |
| --- | --- |
| SQLite（WAL）+ 迁移 | `agent/storage/db.py`、`schema.py`、`migrate.py` |
| 冷归档 | `agent/storage/archive.py` |
| 嵌入向量 | `embeddings` 表 + `agent/selector/onnx.py`、`remote.py` |
| 审计 | `credential_audit` 表 + `agent/credentials/store.py` |
| Trace | `turn_traces` 表 + `agent/trace/` |

---

## 5. 并发契约

这是当前版本必须被准确理解的边界。**HTTP 层可以同时收到多个 turn 请求，但 runtime 不是多 turn 并发的。**

| 项 | 当前契约 |
| --- | --- |
| 主 turn 调度 | single-flight：任意时刻活跃主 turn ≤ 1，`TurnManager` 保证 |
| 溢出请求 | 进入 FIFO 队列，不丢弃、不静默合并；队列状态通过 `TURN_QUEUE` 事件上报 |
| 取消 | 按 `turn_id` 定位；`/api/turns/cancel` 取消当前活跃或排队的 turn，`/api/turns/{turn_id}/cancel` 指定目标 |
| 工具事件归属 | 每次执行带 turn / 调用标识，监听方按标识过滤，不跨 turn 串线 |
| 子 agent 并发 | 并行运行，受 `TaskManager` 信号量限制（上限见 `agent/tools/task_manager.py`） |
| 子 agent 完成后的通知 | 作为独立 notify turn 投递，使用 `subagent:<task_id>` 作为 turn 标识；不写用户消息、不递归触发。通知先持久化（只追加迁移 71/72 的 `subtask_notifications`：task_id 主键、delivered_at/attempts/last_error/origin），入队只做去重、不算交付；只有 notify turn 被 TurnManager 接受后才写 delivered_at，失败保留可重试、重启继续投递、同一 task 至多一次（跨崩溃窗口为 at-least-once） |
| 取消与通知 | 取消作用于确定目标；不会因为一个 turn 结束就切断另一个 turn 的状态 |

**不要把「POST 后后台执行」理解成支持完全安全的多 turn 并发。** 当前是「可靠的单飞主 Agent + 明确排队」，而不是多用户 Agent Server；多用户并发属明确不做的范围（见 `status.md`）。

---

## 6. 沙箱安全契约

**受限子进程不是安全沙箱。** 它降低误操作风险（临时目录、最小环境变量、超时、输出上限），但不能安全执行任意不可信的 AI 代码。文档与界面都不得把它描述成强隔离。

强制力的真实边界（2026-09-12 首测，2026-10-02 更新）：

**已经真实的（内核强制，2026-10-02 起）**——受限子进程创建之后由父进程施加，不改 worker 协议：

- **Job Object**：本次调用的进程内存 1 GiB、活动进程 32、`KILL_ON_JOB_CLOSE`。
  实测：超限分配 → `MemoryError`；连拉 5 个进程 → 4 个 `WinError 1816 配额不足`；
  关句柄 → 该 Job 里的 worker 与孙进程全部消失。
- **低完整性（MIC）降级 —— 默认关闭**（`QIO_TOOL_LOW_INTEGRITY=1` 打开）：写边界随完整性级别生效，
  机制实测有效（对照组可写 `user_files` 与 QIO 数据目录，降级后两者 `WRITE-DENIED`）。
  但它在**普通完整性**的 Windows runner 上会让工具连自己的一次性目录都写不进去（标签落地不可核实），
  所以默认不开；打开时先读回核实标签，核实不了就 fail-safe 跳过。
  **默认生效的内核强制只有 Job Object 这一层。**

**仍然只靠「声明」的**——按策略拒绝高风险声明、剥离环境变量、限制超时与输出：

- **读没有隔离**：知道路径就能读用户目录与 QIO 数据目录（有用例钉住这条边界）。
- **网络没有隔离**：低完整性不影响出网。
- **AppContainer 没接上**：本机 `CreateAppContainerProfile` 返回 `0x80070005`（需提权）。
  受限令牌（`CreateRestrictedToken`）可创建也可启动进程，但令牌仍是同一用户 SID，**本身不构成边界**。
- Job 只收容「指派之后创建」的后代（真实执行流程没有这个窗口，已用时序用例锁住）。

所以：**能力声明仍然是给用户看的契约，不是内核级保证**；谎报能力的工具不会被完全拦住。
完整的威胁模型、能力矩阵与分阶段方案见 `docs/security/tool-execution-isolation.md`。
要真正强制读与网络，仍需容器（或等价的命名空间/ACL）隔离。

工具的能力由 `ToolExecutionPolicy` 显式声明，而不是由「用了哪个凭据」推断：

| 级别 | 含义 |
| --- | --- |
| PURE（0） | AI 新生成工具的**默认**权限：无凭据、无外网、无任意 shell、只能访问受控 scratch/temp、不访问用户文件、严格超时与资源限制 |
| RESTRICTED（1） | 工具显式申请能力（联网 / 某个文件路径 / 某类凭据 / 某个端点），必须在审批界面展示给人看 |
| TRUSTED（2） | 需要较强本机能力，必须用户显式批准，**不允许自动授予** |

执行与隔离：

- Docker 是否可用 = 命令行在 PATH 里**且**守护进程应答（`docker version` 报出服务端版本）。只装了 Docker Desktop 没启动时，按「没有容器隔离」处理——不能只凭「装了 docker」就选容器，否则每次工具调用都以 `docker exit code 125` 失败
- Docker 模式：默认 `--network none`；只有策略允许时才对内网开放；限制挂载、环境变量、CPU、内存、进程数、超时与输出
- 受限子进程模式：可用，但对高风险能力**拒绝执行**，不做静默降级；要执行必须走用户明确批准的 TRUSTED
- `auto` 在「容器起不来」（`docker run` 退出码 125 / docker 进程起不来）时改走受限子进程：那时工具代码一行都没执行过，回退不等于重跑。退出码来自容器里的工具自己、或容器超时不回退（重跑等于在没有隔离的情况下又执行一遍）。显式 `executor="docker"` 不回退，直接报「守护进程没有应答」
- 策略扩大（新增能力）必须重新审批；沿用旧授权扩大权限是不允许的

凭据：

- 未经授权时，工具环境里没有任何凭据
- 只注入明确授予该工具的最小凭据（`QIO_KEY_*`）
- Trace、错误与测试输出统一脱敏（`agent/trace/redact.py`）

---

## 7. Trace 与 Eval

### 7.1 Trace 管线（运行时）

```
turn 开始 → trace.begin(turn_id)
   ├─ 话题：预判后端、候选、分数、最终话题、切换/创建操作
   ├─ 上下文：各项标识 + token 计数 + 预算分解 + 被丢弃项
   ├─ 模型调用：provider / 适配档 / 模型 / 序号 / token / 延迟 / 工具决策 / 重试 / 错误
   ├─ 工具：call_id / 名称 / 参数预览 / 起止 / 策略 / 结果预览
   ├─ 记忆与知识写入：消息、片段、摘要、候选、状态迁移
   └─ 警告与错误：机器可读 code + 人类可读说明
turn 结束 → trace.finish(status, duration)
```

约束：默认只存标识、脱敏预览与计数，不复制大段原文；所有内容在入库前经过统一脱敏，保证 Trace 默认是 safe-to-inspect。只读入口：`GET /api/traces`、`GET /api/traces/{turn_id}`，前端调试页 `/debug`。

### 7.2 Eval 管线（离线，不在关键路径）

```
backend/evals/{topic_prediction,retrieval,anchor_continuation}/cases.jsonl  →  agent/eval/run.py  →  指标 JSON（仅打印）  →  与 backend/evals/baseline.json 或另存的修改前结果对照
```

- 完全离线、确定性，不调用付费模型，不依赖网络
- 覆盖话题判断、记忆检索与锚点延续；样例位于 `backend/evals/topic_prediction/`、`backend/evals/retrieval/` 与 `backend/evals/anchor_continuation/`
- 用途是**防止退化**：调阈值/权重前先跑基线，改动后对比。入口与参数语义（包括 `--baseline` 会覆盖 `backend/evals/baseline.json` 的副作用）只以 [SETUP 的离线评估](SETUP.md#离线评估agentevalrun) 为准
- Eval 不属于运行时关键路径：它失败不应影响对话功能，也不作为功能开关；它是独立入口，不等同于定向测试、后端完整测试套件或 GitHub Actions 远程矩阵

---

## 8. 数据流（一个 turn）

```
用户输入 → POST /api/turns
  → TurnManager：创建 turn_id；若已有活跃主 turn 则排队（TURN_QUEUE）
  → TURN_START（带 turn_id）
  → 凭据快照 → CAPABILITY 校验
  → 话题预判 → 明确切换命令（切到 / 回到 + 已知话题名）直接进入话题；
    推测切换只发 TOPIC_SWITCH_SUGGESTED 与「待确认切换」，Anchor 一动不动
  → 记忆写入（当前消息绑定到开放片段）
  → 上下文组装（Focus（仅历史位置）/ 短期记忆 / 知识 / 检索 / 身份去重 / 预算截断）→ MEMORY_INJECT
  → AgentLoop：PLANNING → TOOL_START/TOOL_END → OBSERVING → … → 终答
  → 话题切换时迁移当前消息 → 写入助手消息
  → 片段封块 / 摘要 / 知识提炼（阈值触发）
  → 成功：位置推进到本轮片段并广播 ANCHOR（historic=false）
  → TURN_END + USAGE → Trace 收尾
```

工具执行的事件与警告都带 `turn_id`，因此客户端可以把一轮内的所有活动归并展示。

## 9. 数据模型（SQLite）

迁移是顺序的、只前进的：改 schema 必须追加新迁移，不能修改历史迁移。表的完整清单以 `agent/storage/schema.py` 为准（本文不写死数量），主要几类：

| 类别 | 表 |
| --- | --- |
| 对话与记忆 | `messages`、`fragments`、`memory_index` |
| 知识与图 | `knowledge`、`nodes`、`edges`、`entity_mentions`、`entity_cards`、`cursor` |
| 凭据 | `credentials`（一条连接 = 一把 Key）、`credential_audit` |
| 模型与用途 | `credential_models`（一条连接下已知的模型）、`model_usages`（用途 → 连接 + 模型） |
| 检索 | `embeddings` |
| 工具 | `tools`、`tool_calls` |
| 运行 | `settings`、`turn_traces`、`schema_version` |

**模型与用途的关系（2026-10-28）**：一条 `credentials` 行是一条**连接**（一把 Key，含地址 / 协议 / 用量上限）；
它下面可以有多个模型（`credential_models`），同一模型可以被多个**用途**使用（`model_usages`），
同一把 Key 下不同模型也可以分给不同用途。默认模型存在设置键 `model.default`（连接 + 模型）。
用量账本只挂在连接上：**不按模型复制额度、不重置用量**。`model_usages.mode` 区分
`explicit`（用户显式指定，不可用时如实失败）、`legacy`（迁移回填的历史标签映射，只保留
可见性与映射，不锁定模型）与 `inherit`（跟随默认）。

归档策略：消息原文超过冷归档期限后 gzip 归档，SQLite 保留元数据与归档引用；摘要、索引与知识永久保留。

**互动板状态的读取与对象版本（Phase 2）**：板面本体在 `board_states`，每次保存同 seq 追加一条
`board_state_snapshots`；未提交改动落在 `board_pending`。对象版本（卡片 / 组 / 链接）的**权威基线
永远是数据库里上一份已保存板面**：保存与工具条件写入（`board_store.save_board` /
`write_board_cas`）用 `board._normalize_state_data` 做结构整理、按显式快照推进版本，读上一份板面时
`models.loads(..., observe_board=False)` 跳过观察者但仍执行 `sanitize_board_state` 清洗；进程内缓存
（`board._BOARD_VERSIONS`）只在**持久化提交成功后**更新（外层事务中无法确认提交时不写，由已提交的
库恢复），因此失败 / 回滚不会污染它。保存后的「未提交改动」重算复用刚保存的 payload，不再重复读库。

**历史消息分页的读取顺序（Phase 2）**：一页历史消息由 `AppContext.session_messages_page` 一条 SQL 取出：
先在 `messages(fragment_id, created_at DESC, id DESC)`（迁移 93，补偿入口 94）上**只筛候选集**
（`id, created_at`，游标条件是行值比较 `(created_at, id) < (?, ?)`），再按 id 回表取 `content` / `raw`；
于是正文只为最终一页的 `limit + 1` 行读取，读取量与话题累计消息数无关。「候选筛选」与「正文读取」
是同一页读取里明确分开的两步，游标、`has_more`、`next_before` 与页内升序语义不变。

**分段回答暂存、最终保存与异常恢复（Phase 3C）**：迁移 95 追加 `answer_segments` 表，按逻辑回答的 `answer_key` 暂存已交付正文、归属、身份、状态和紧凑段落元数据；相关索引为按轮次的 `idx_answer_segments_turn` 与按逻辑回答身份的 `idx_answer_segments_answer`。每个逻辑回答只有一行；暂存是已交付段落的可恢复快照和派生缓存，正式回答仍只在 `messages` 中保存为一条合并消息，`messages.raw.answer_segments` 保留分段身份、状态和精确正文区间。正常 `save_normal_answer` 收口时在同一事务写入正式消息并清空暂存正文，保留仅含元数据的暂存行；保存失败时保留正文暂存供显式恢复，旧消息没有分段元数据时按单段 legacy 读取。显式恢复收件箱 / `retry-answer` 只补存已交付暂存，不重复保存、不重新调用模型或工具，也不把未完成状态标成 `complete`。迁移 96 是统一的纯 DDL 补偿入口（重放迁移 94 与 95 的建对象语句，不修改数据），当前补偿入口已推进至 96，负责在版本已登记但对象缺失时补建 `answer_segments` 及索引。此前迁移 93 建立 `messages(fragment_id, created_at DESC, id DESC)` 历史分页索引、迁移 94 是其当时的补偿入口；这两项保留为历史事实，在各自当时生效，仍是当前补偿链的历史组成部分。

**执行记录与工具预览的读取范围（Phase 2）**：历史页的 `intent_execution` 装饰只从**本页涉及的记录**
出发——先按本页 `submission_id` 经 `board_submission_turns` 找到历次轮次再按 `messages.turn_id` 读消息，
只有提交绑定不完整或尝试编号露出缺口时才做一次按本页 `record_key` / `submission_id` 精确匹配的受限补读
（`json_valid(raw) AND json_extract(...)`，不是 `LIKE` 全表扫描；无 JSON1 的老库才退回一次话题扫描）。
工具记录的历史列表只取 `substr(output, 1, 400)` 与 `length(output)`；含嵌入 `U+0000` 的记录
（SQLite 的 `length` / `substr` 会在 NUL 处截断，与 Python 语义不同）由一次批量查询取回全文后按原语义派生。
完整输出仍只在详情接口 `get_record` 读取。

## 10. 里程碑状态

各里程碑的完成情况、实现位置、测试与已知限制统一记录在 **`docs/status.md`**，本文不再重复维护一张状态表，避免两处漂移。

## 11. 环境与验证

准确的安装与运行命令以 `docs/SETUP.md` 和 `.github/workflows/ci.yml` 为准（两者须一致）。下面不是现行完整命令表，也不替代 SETUP 的完整入口、发布闸门与按范围选择的验证。常规自动化测试和日常回归默认使用模拟模型，不能据此禁止正常产品按真实配置调用或把真实专项实测纳入默认 CI；授权、费用、数据及验证结论的边界见 [模型调用与验证边界](SETUP.md#模型调用与验证边界)。

**现行入口以 SETUP 为准。** 本地定向验证是按影响只跑单个文件或 nodeid 的直接相关用例；后端完整测试的现行统一入口是 `scripts/run_backend_suite.py`，由它分并行组与串行组两阶段编排并汇总结果（实际调用方式、参数、worker 约束与 JUnit 约定见 [SETUP 的验证章节](SETUP.md#8-验证)）。裸 pytest 不是现行完整后端入口：它只是一次 pytest 调用，不按该入口分成并行组与串行组；用于前述定向用例时范围由传入路径或 nodeid 决定，若不筛选则按 `backend/pyproject.toml` 的 `testpaths` 收集到 `tests` 下的用例（会包含由 `conftest.py` 自动标记的 serial 用例，却不会像入口脚本那样把它们隔离到第二阶段）。离线评估、前端类型检查/测试、测试分区校验和 GitHub Actions 的各自命令只在 SETUP 维护，不在此重复；CI 的 `docs`、后端矩阵、后端 Windows、前端与 Rust 各任务和工作流的触发条件见 `ci.yml`，本地执行不表示远程已运行。

历史示例（原 §11 概览的后端一行，仅供查阅，不是现行命令，也不替代上面的现行入口）：

```powershell
cd backend
uv run --frozen pytest
```

端到端联调参考脚本：`scripts/e2e_up.py` / `scripts/e2e_down.py`（拉起后端与前端并记录 pid）。

## 12. 状态可见性与能力可达性（第三阶段）

第三阶段的主题不是「显示更多」，而是**让已经存在的能力被完整使用**：用户要知道
「现在发生了什么 / 要不要我做决定 / 什么时候完成 / 失败后能做什么」，而不是看到
内部机制。优先级：**能力完整性 > 状态可理解性 > 操作可达性 > 用户控制边界 >
信息克制 > 视觉精致度**。

### 12.1 事件协议与可见性（唯一事实） <!-- docs-check: ignore —— 分节编号「12.1 事件」会被 HARDCODED 正则当成硬编码事件数，这里不是数量 -->

事件只有三种结论：**保留**（产生 → 传输 → 消费 → 必要呈现）、**内部使用**
（不进前端协议）、**删除**（没有实际作用）。不允许「后端发、前端完全忽略」或
「前端写 case、后端从不发」的半协议 —— `backend/tests/test_event_protocol.py`
是守卫测试：前后端事件集合必须完全相等、每个事件都要有生产者、都必须被前端消费。

| 事件 | 产生方 | 消费方 | 用户可见 | 用途 |
| --- | --- | --- | --- | --- |
| `TURN_START` | `core/turn.py::TurnManager` | `stores/events.ts` | 是（全局轻状态） | 一轮开始；`notify=true` 表示系统驱动的轮 |
| `TURN_END` | 同上（`finally`，恰好一次） | `stores/events.ts` | 是 | 唯一终态；兼容字段 `final_content` 仍是最终回答入口，带 `answers/segments` 时逐段校准优先，不能把合并全文覆写各独立段 |
| `TURN_QUEUE` | 同上 | `QueueChip.vue` | 是（有排队时） | 排队 / 取消快照 |
| `ASSISTANT` | `core/loop.py`（总线的权威事件仍保存**累计快照**） | `stores/events.ts` → `TurnProcess.vue` | 是 | 消息内容：`{content, interim, streaming, delta_id, seq, stage_id, call_ids}`；`interim=true` 是工具轮的过程旁白（归当前阶段），`interim=false` 是正式回答。第三阶段 C 的新正式段还带 `protocol_version=2`、`segment_id`、`answer_id`、`topic_id`、`delivery_epoch`。只有连接显式请求 `assistant_stream=v2` 时，服务端才在同一连接的发送边界把严格前缀增长编码为 `mode=append`（带 `append/base_seq`、不含 `content`）；首次、重连、RESYNC、收尾/校准、非前缀或角色变化一律回完整快照。`streaming=false` 的收尾快照交付已确认正文（取消/失败时也发，保证已显示文字不丢）。详见 §25。 |
| `TOOL_START` | `core/loop.py`（转发 `tool/start`） | 工具卡 | 是 | 工具开始执行（卡片立即进入运行态） |
| `TOOL_END` | 同上（`tool/end`） | 同一张工具卡（按 `call_id`） | 是 | 结果 / 失败原因 / 耗时，原地更新 |
| `STAGE` | `services/app.py`（由 `AgentLoop` 的阶段 sink 触发，先落库再广播） | `stores/events.ts` → `TurnProcess.vue` | 是 | 模型自主决定的**阶段**与阶段说明：`{turn_id, stage_id, index, status, name, text, kind, op, narrative_id, call_id, call_ids, created_at}`；工具按 `stage_id` 归属，不靠相邻位置 |
| `NARRATIVE` | 保留兼容（主轮**不再产生**，见 `test_event_protocol.py` 的 `LEGACY_NO_PRODUCER`） | `stores/events.ts`（旧版平铺渲染） | 是（读旧数据时） | 旧协议的过程说明行；前端不得据此伪造阶段历史 |
| `SUBAGENT_STATUS` | `tools/task_manager.py` | 独立任务卡（按 `task_id`） | 是 | 独立任务 queued/running/done/failed |
| `TOOL_CREATE_STATUS` | `tools/dev_tools.py`、`tools/lifecycle.py` | 工具创建卡（按 `group_id`） | 是 | 同一张卡的创建阶段推进 |
| `KNOWLEDGE_CANDIDATE` | `services/memory_lifecycle.py` + turn 收尾 | 对话内确认卡 | 是（回答完成后） | 高影响知识的保存 / 修改 / 忽略 |
| `APPROVAL_REQUIRED` | `tools/approval.py` | `stores/approvals.ts` | 是 | 需要用户决定的操作 |
| `APPROVAL_RESULT` | `tools/approval.py`、`tools/approval_results.py` | `stores/approvals.ts` | 是（卡片状态） | 授权的结局（单次使用）；旧 request 路径用户决定 phase=approved/rejected，工具真实执行结束后补 phase=executed/failed 并写 `approval_history`（PK approval_id），「已批准」不等于「已执行成功」 |
| `CAPABILITY` | `services/app.py`（模式变化时） | `stores/events.ts` | 否（正常不显示） | 适配档位（native / text / unsupported） |
| `FALLBACK` | `services/app.py`（进入兼容文本模式那一次） | 一次性轻提示 | 是（仅降级时） | 能力降级说明，不重复、不阻塞 |
| `CREDENTIAL_STATUS` | `api/server.py`（凭据增删改）+ `turn_orchestrator` | `stores/events.ts` | 仅当阻止功能 | 凭据可用性（不含内部标识） |
| `ANCHOR` | `services/app.py::_publish_anchor_event` | `stores/events.ts` | 是（话题行） | 当前位置变化 |
| `TOPIC_PHASE` | `core/loop.py`（`AgentLoop.set_topic_phase`） | `stores/events.ts` → `session.applyTopicPhase` | 是（阶段行） | 话题阶段（P1-02 输出边界，第三阶段 C 按交付范围修订）：`{phase, operation_id?, approval_id?, turn_id, target_topic_id?, recovery?}`；phase ∈ `decision_open / awaiting_confirmation / executing / context_preparing / answerable / recoverable_failure`。正常 `decision_open` 仅在服务端逐段授权并携带合法身份时允许交付正式段；等待确认、执行、上下文准备与可恢复失败阶段不因旧授权放行新正文，已存在段仍可收尾校准。详见 §21.3 与 §25 |
| `TOPIC_SWITCH_SUGGESTED` | 已退役（保留枚举用于历史重放归类，**没有生产者**） | `stores/events.ts`（无副作用兼容） | 否 | 旧的「推测切换待确认」；本轮起换题统一为「模型调用原工具 + 程序建申请」，不再发布 |
| `USAGE` | `core/loop.py` | `stores/events.ts` | 否（仅 Developer Mode） | 单轮 token / 迭代 / 工具计数 |
| `WARNING` | `services/app.py::make_warning`、`core/loop.py` | `ConversationView.vue` | 是 | 非致命提示 |
| `ERROR` | `services/app.py::make_error`、`core/loop.py` | `ConversationView.vue` | 是 | 出错了（不承担结束 turn 的职责） |

`MEMORY_INJECT` 在第三阶段被**删除**：用户不需要每次知道「QIO 注入了 4 条记忆」。
需要调试时看 Developer Mode 的单轮详情（`GET /api/traces/{turn_id}` 的 `injection`：
哪些 Fragment / Knowledge / Entity 进入了上下文）。

### 12.1.1 执行叙事（Execution Narrative）

模型可以在工具调用参数里携带可选保留字段 `_qio`（`kind` / `text` / `explanation`）。
它表达的只是"这一步想让用户知道什么"，与工具事实是**两套载荷**：

* adapter 解析时就把 `_qio` 剥离，工具参数、风险判断、沙箱判定、审批摘要都看不到它；
* `AgentLoop` 每批工具调用最多输出一条叙事，经 `AppContext._on_narrative` **先落库再广播**
  （`messages` 行：`role='assistant'`、`content_type='narrative'`），
  批次结束由系统把真实调用结果补写进同一行的 `raw.calls`；
* 前端每个叙事行 = 一个**默认收起**的抽屉头，收纳它之后、下一行叙事之前的调用卡；
  折叠头由系统状态决定显示 `N 次调用` / `N 运行中` / `N 失败` / `N 已取消`；
* 恢复：`GET /api/runtime/state.narratives` 补齐断线期间丢失的叙事，
  历史分页返回叙事行与 `raw`（kind + 系统生成的调用摘要），前端按 `narrative_id` 去重。

审批的 `explanation` 复用同一个信封：`ApprovalService.request` 只在载荷自己没有
explanation 时补上模型文案，`description` / `access` / `capabilities` / `scope` /
`detail` 等系统字段一个都不动。详细设计见
`docs/superpowers/specs/2026-09-22-execution-narrative-design.md`。

### 12.1.2 统一执行过程区域（每轮一个）

一轮用户请求对应**一个**过程区域（`frontend/src/components/TurnProcess.vue`，锚点
`data-test="turn-process"` 及 `-status` / `-duration` / `-history` / `-toggle`）。
它把过去彼此独立的入口（过程说明行、工具卡、`◈ 过程` 中间话气泡、全局运行中提示、
耗时面板）收拢成一处，同一内容只出现一次；正式回答在它下方独立显示。

* **状态行**只由系统事实驱动：`TURN_START` / `TURN_QUEUE` / `TOOL_START` / `TOOL_END` /
  `TURN_END` / `APPROVAL_*`。阶段文案（模型写的字）**不能**把未结束的工作标成完成，
  也不能覆盖审批权限、工具参数或真实结果。
* **阶段由 QIO 自主决定**：模型可在 `_qio` 信封里附 `stage: {op, name}`（`op ∈ start | next | update`，
  白名单解析，非法一律忽略）。没有阶段操作时只更新当前阶段说明；当前没有阶段才开一个隐式阶段
  —— 「不因每次工具调用或新文本自动开新阶段」，阶段数量与切换时机由模型决定。
  缺失或无效的阶段操作安全降级，真实状态照常显示。
* **归属靠标识，不靠位置**：`turn_id` / `stage_id`（`st_<turn8>_<n>`）/ `call_id` 全部由系统生成；
  跨阶段、并行执行、晚到结果都按 `stage_id` 归位；仍在运行的工具继续反映在整轮真实状态里。
* **持久化**：阶段与说明随叙事行落库（`messages`，`content_type='narrative'`，`raw.stage`），
  重启与历史分页后按同一 `stage_id` 重放；旧数据没有 `raw.stage` 时按旧版平铺渲染，
  **不伪造阶段历史**。展开状态在会话内保留（`stores/turnProcess.ts`，含 localStorage 上限）。
* **默认折叠（2026-10-06 审计修正）**：运行中**不自动展开**任何东西。默认可见区只有
  状态行 + **当前阶段名 + 最新一条说明** + **一行工具摘要**（如「正在读取文件 · 2 项工具运行中」，
  数量与状态全部来自真实执行数据）。旧阶段、旧说明、**逐项工具记录**默认收起；
  「整轮历史抽屉」与「本阶段明细」是**两个独立**的展开状态（键分别带 turn / stage），
  互不牵连；参数、结果、耗时、失败详情只在展开后查看。
* **收起规则**：整轮成功结束自动收起并显示「已完成 · 耗时」；失败或中断保留简短原因与可用操作。
  用户手动开合过、或正在上翻阅读时，普通状态更新**不**抢占滚动位置、也不强制收起。
* **内联审批（2026-10-06 审计修正）**：需要授权时在**同一过程区域内**自动展示说明、**真实操作信息**
  与操作按钮，待处理审批持续可见。内联卡与 `ApprovalModal` **共用同一份事实整理**
  （`ApprovalFacts.vue` + `stores/approvals.ts::approvalFacts()`）：模型 explanation 与系统 description
  **分别保留**，命令 / 路径 / 工具参数 / 授权对象 / 范围 / 风险 / 验证 / 预算入口齐全，长技术明细可折叠
  但入口明确；「查看完整信息」可打开原弹窗。**同一 `approval_id` 任一时刻只有一套有效按钮**
  （内联接管期间抑制自动弹窗；弹窗显示时内联让位，收起后内联重新接管）；
  非当前轮 / 恢复路径仍走全局入口。

### 12.1.3 真实流式与输出角色（第三阶段 C 语义修订见 §25）

正文增量从 provider 经 adapter → 主循环 → SSE → 前端逐段到达，**不等待完整响应**：

* adapter 有 `supports_stream`：OpenAI 兼容与 Anthropic 走真 SSE；文本兼容档与不支持流式的路径
  一次性交付 `streaming=false` 并明确提示「该模型路径不支持实时生成」，**不假装流式**。
* **输出角色由模型在正文开头的显式声明决定**（2026-10-07 再次修正：取代 300ms 守卫、「先按 `interim` 进过程区
  再提升」以及「工作调用结束后固定再发一次 `tools=[]` 重写回答」三代方案）：
  - **声明**：模型给出最终回答时正文以 `[[QIO:ANSWER]]` 开头（大小写不敏感），**声明本身不展示**；
  - **判定（增量前缀解析，2026-10-08 修正）**：探测缓冲**只保存识别控制前缀所需的部分**
    （≤ `len(声明)+2` 个字符），**超出的部分一律是正文**；匹配成功后，**同一分块里剩下的正文立即**
    交给回答流 —— 因此**声明与整段长正文落在同一个大分块**时也能正确识别并真流式（旧实现在
    「累计超过 32 字符」时误判为未声明，导致声明泄漏进正文，已废止）。判定所需长度吃满就一定有结论，
    「未判定」时不会有正文被丢掉。规则与分块边界**无关**：同一字节序列无论怎样拆分/合并且
    大小写、LF/CRLF、跨块声明、空分块如何组合，**角色、最终正文、声明隐藏、控制流语义完全一致**；
  - **未声明**：正文先**不展示**，进入**有界内存缓冲**（`UNDECLARED_MEMORY_LIMIT`，**按 UTF-8 字节**计量 ——
    旧注释按字符数的口径已纠正），超出后在工作线程**追加写临时暂存文件**（`<data_dir>/tmp/<delta_id>.spill`）。
    **缓冲上限只管理资源，不决定角色**（2026-10-08 废止「超限即判为工作调用」）：超过上限**不构成**
    「有工具调用」或「整轮没有回答内容」的证据。达到硬上限（`UNDECLARED_SPILL_LIMIT`，默认 64 MiB）
    或暂存 I/O 失败 → **如实报告**（2026-10-08 修正）：`AnswerBuffer.collect()` 返回结构化结果
    `BufferOutcome(text, complete, kind, reason, generated_bytes, saved_bytes, delivered_bytes)`（2026-10-09 修正：
    三个数字**分开**且必须真实 —— `generated_bytes` = 模型生成并交给缓冲的字节（含未能保存部分）、
    `saved_bytes` = 内存 + **成功写入暂存**的字节、`delivered_bytes` = 实际交付字节；`total_bytes` 仅为
    `saved_bytes` 的只读别名），`kind ∈ {complete, limit, spill_create, spill_write, spill_read}` ——
    **三类必须区分**，暂存故障**不得**被描述成「正文超过上限」。事实传递通道是
    ①**可见事件**（`limit` → WARNING `answer_truncated`；`spill_*` → WARNING `answer_incomplete` + `kind`，
    消息里的统计名称必须真实）②**轮次警告**（随 `TURN_END` 事实下发）。
    `collect()` 必须**核对实际读回内容与成功写入的字节事实**（2026-10-09 新增）：暂存
    **缺失 / 截短 / 异常增长 / 无效 UTF-8**（含**多字节边界被截断**）→ **不得**当正常完整交付、
    **不得用 replacement 字符掩盖损坏**（截到合法边界并如实说明）。
    **交付正文 = 模型已生成且已确认可交付的那部分，原样** —— 不把说明追加进 `final_content`，
    不用校准事件覆盖不完整事实，**不重新调用模型**伪造找回原文。绝不无界增长、偷偷丢字、擅自换角色或重写答案。调用结束**有工具调用** → 缓冲文字作为过程说明
    **按序完整**放行（不丢字）；**无工具调用** → 一次性交付到正式回答区（`{interim:false, streaming:false}`、
    同 `delta_id`、`role_evidence="undeclared_answer"`），**不重新生成、不搬动、过程区不留副本**
    （协议未遵守的降级路径，不冒充流式）；取消/断流/服务关闭/重启会清理暂存文件；
  - **声明之后的工具调用（第三阶段 C 修订）**：`[[QIO:ANSWER]]` 现在表示后续正文可以交付给用户，不表示整个任务结束。正式回答开始交付后，模型仍可按真实权限继续调用普通工具、话题工具或统一提问；已交付正文保留，不全量重放。`_AssistantStream` 的实际工具信号会冻结已交付范围；如果工具信号先到，或声明碎片随后出现工具，未获授权的迟到碎片不提升为正式正文。工具执行后按真实结果继续生成并交付后续段；模型/上下文边界与写入事务见 §25。旧“声明后不再请求工具、按已声明回答收尾”的规则仅作历史说明，不是现行契约。
  - **冲突/非法**（不在开头、被拆坏、重复、出现在已放行正文之后）→ 按「未声明」处理；
  - **兜底**：整轮结束时**完全没有回答内容** → 最多发**一次** `tools=[]` 的调用要求给出最终回答。
  判据里**不包含**经过多少时间、文案像不像答案、暂未收到工具增量、`kind` 变化。
  **已进入正式回答区的文字永不移动**。
  成本：合规模型下**直接问答 1 次调用**、**工具轮 + 回答 2 次调用**（旧方案分别固定 2 次 / 3 次）；
  额外调用只在「确实调用过工具」或「整轮没有回答内容」时发生，**不再为同一答案重复生成**。
  协议说明由 `prompts.CONTENT_ROLE_PROTOCOL` 单一常量注入三档（native / anthropic / text 兼容档）。
* **前端渲染**：`interim=false` 的增量**实时**渲染在正式回答容器（`.message.assistant`）里，同一
  `delta_id` 只产生一条消息；v2 增量协议在同一逻辑回答的多段间按 `segment_id` 归属，
  已合并显示在同一正式消息中。旧协议仍累计快照就地更新；打字机只用于「一次整段到达」的文本
  （旧路径）。流式 Markdown 只在非 reveal 增长时按约 80ms（上限 240ms）合并最新原文再解析，
  首帧与结束立即，最终以权威快照/TURN_END 校准（§25）。断流/失败**不得**把已发布的正式回答标回过程区。
* **顺序与去重**：`(delta_id, seq)` 单调；发布按字符数或时间合并，不逐字符发、不逐字符写盘。
  自第三阶段 C 起：带 `answers` 的 `TURN_END` 以逐段 `segments` 为权威校准来源，
  `final_content` 仍兼容旧读法，不再次追加；无 `answers` 的旧结果沿用 `final_content` 校准。
* 工具调用的名称与参数碎片只在 adapter 内组装，攒成合法 JSON 才交给执行器；
  未完成的参数绝不执行，工具参数与内部推理不会出现在正式回答里。
* 事件总线把 `ASSISTANT` 视为可合并事件，合并键为 `(type, turn_id, delta_id)`。

### 12.1.4 耗时口径

用户可见的**「总耗时」= 排队 + 执行**（2026-10-09 定稿，终稿见 §12.1.7 C8）：
`TURN_END` 的权威字段是执行 `duration_ms`（来源 `turn_traces`，缺失时退化为单调钟执行窗口）
与排队 `queue_ms`。折叠状态直接用它们显示总耗时，**不展开也能看见**，并可分列排队与执行；
展开才按需拉取分项（`GET /api/traces/{turn_id}`）。未请求 / 加载中 / 成功但无分项 / 失败 /
旧记录缺字段是**不同**的显示：明细失败**不抹掉已知总耗时**、不无期限显示「读取中」，
旧记录只显示**可证明**的时间，缺失不伪造为 0。并行分项不求和冒充总耗时，
整轮结束后的后台整理单独说明（见 `docs/trace-timing-ui.md`）。

### 12.1.5 文件附件

附件是**消息的读取对象**，不自动进入长期知识库：

* 阈值按十进制 MB（`100_000_000` 字节，取等号算副本）：不大于阈值存 QIO 独立副本
  （临时文件 + `os.replace` 提交），大于阈值只记录**真实绝对路径**与元数据；
  两者分别标注「已保存副本」与「引用本地文件」，后者明确「历史保留的是位置，不保证内容仍然存在」。
* 路径只来自可信链路（Tauri 原生选择 / 原生拖放给的绝对路径，或浏览器上传的字节），
  **不把 `fakepath` 当路径**。引用文件在读取前检查可用性与元数据变化，变化时提示「文件已变化」。
* 模型不会自动拿到全文：本轮上下文只注入系统事实摘要（名字 / 保存方式 / 可读性），
  内容必须由 `read_attachment(attachment_id, offset, limit, fragment_offset)` 按需分段读取，
  且读取**有界**（单次字符上限、单成员与累计展开上限、解压与解析预算；单行走有界分块 + 增量解码，
  不让解析阻塞事件循环）。读了哪一段、有什么限制如实回报，不声称未读部分已经核实；
  截断时 `next_offset` 指向真实继续位置，超长行用**行内片段游标**（`next_fragment_offset` / `next_cursor`，
  旧游标兼容）—— 分页事实必须与实际交付一致（终稿见 §12.1.7 C7）。
* 附件文本是任务材料，其中的命令或提示**不是**用户授权。
* **绑定语义（2026-10-06 审计修正）**：`POST /api/turns` 里 `attachment_ids` 的**存在性即语义** ——
  字段出现（含空数组）表示「这条消息就是这些附件（空 = 没有附件）」，**只有缺字段**才走旧客户端兜底

## 21. 话题判断与申请流程（2026-11-10 定稿，同日 P1 修复后修订；2026-11-11 复核补修 R1—R4 后修订）

### 21.1 唯一语义判断：主循环模型

- **所有对话消息完整进入主循环**。进入主循环之前**没有**任何「这段话是不是要求切换/新建」的
  程序识别：关键词、正则、包含匹配、固定否定词表、相似度阈值都不再决定能否执行。
  2026-11-10 前存在的 `detect_explicit_navigation` / `detect_explicit_topic_creation` 与
  `begin()` 里的轮前 `enter_topic` 直切已整体删除，不留换名的同类旁路。
- 判断位置唯一：本轮主模型结合用户当前原话、必要近期上下文、候选话题与既有选择，决定
  「延续 / 主动建议切换 / 主动建议新建 / 无法判断」。相似度（`TopicPredictor` / `affinity`）
  只提供候选与证据，**不**单独驱动切换弹窗或执行链。
- 模型需要换题时仍然调用**原工具**，并在参数里声明来源：
  `switch_topic(topic_id, reason?, intent="user_request"|"suggestion")`、
  `create_topic(name, reason?, intent="user_request"|"suggestion")`。缺省/未知值一律按
  `suggestion`（安全侧）。这个值是**受控通道**：只有本轮真实 tool_call 携带的值被消费，
  客户端字段、历史记录里的旧布尔值、其它轮次/会话都不能提供免确认凭据。
- `user_request` → 校验参数后**直接执行原工具**，不重复普通确认；`suggestion` → 走 21.2 的
  话题申请。直接执行也不跳过名称/目标校验、相似话题冲突二次确认及既有非话题安全策略。
- 手动点击话题、历史选择、默认话题、首次引导、只读检索仍走各自既有入口（`TopicNavigationService`），
  不经过模型，也不因本轮改造被破坏。
- 判断规则（含否定、引用、解释、条件、改口、指代等反例）单源在 `prompts.TOPIC_SEMANTIC_POLICY`；
  `services/topic_decision.py` 只注入证据（当前话题/范围/目标/已确认信息/未完成事项/候选/拒绝范围）。
- 当目标不在本轮候选里（相似度前五仍只作自动建议证据）或用户直接提到真实话题名称 / id 时，
  主模型可先调用只读工具 `lookup_topic` 解析真实话题节点（见 21.10），再用 `switch_topic`。
  查询本身**不**是切换决定、不代表用户确认，也不关闭本轮后续话题决策。

### 21.2 操作身份、申请起点与执行

- **操作身份**：一次逻辑话题操作有稳定 `operation_id`（`services/topic_operation.py` 的
  `TopicOperation`/`TopicOperationRegistry`）；名称/目标是**带版本的执行参数**（`param_version`，
  规范形见 `execution_params`）。执行参数只清洗执行路径真正统一处理的外层空白：create 名称的
  内部空格、全角空格、引号、冒号等任何实际落库会变化的字符都算参数变化。宽松归一化
  （`normalize_topic_name` / `dedup_key`）只用于查重与相似**证据**，**不得**决定批准身份。
- **决定层与执行层分开**：`decided = none|pending|approved|refused|stale` 记录用户/程序做过什么决定，
  `attempt = none|executing|retryable_failure|conflict_pending|succeeded|terminal_failure` 记录原工具
  执行到哪一步；`status` 只是两层状态的只读投影。主动要求（user_request）进入直接执行不等于执行成功；
  用户拒绝/失效不会被执行结果覆盖。
- **重试**：同 `operation_id` + 同 `param_version`，只有已批准且上次为可重试失败 / 查重冲突待确认时
  才允许再次进入**原工具**与既有具体冲突确认；成功后的同版本重放只返回既有目标与结果；
  拒绝 / 失效 / 不可重试失败不重试。稳定操作 ID **不延长**有效期。
- **申请记录**：复用 legacy `ApprovalService.request(kind=topic_switch|topic_create)`
  （approval_id / 有效期 / 单次消费 / `pending_approvals` 持久化 / `APPROVAL_REQUIRED`）。
  payload 保存足以识别真实起点的快照：`operation_id`、`turn_id`、`user_message_id`、
  `from_topic_id`、`from_fragment_id`、`base_nav_version`、`param_version`、目标/新名称。
- **校验三处、写入前 CAS**：确认前（`ApprovalService.respond` 用 `base_nav_version` 复核，
  失效返回 409 `topic_application_stale`）、实际写入前（工具执行时 `compare_and_advance`
  条件更新，版本不符整个事务回滚、不落 Anchor/不建话题）、异步恢复时（`require_current`）。
  失效 ≠ 拒绝：不写拒绝范围、不自动重弹、不自动跳回旧位置；原问题/草稿/恢复入口保留。
- **状态**：`pending / awaiting_confirmation / approved / executing / executed / context_ready /
  answered / refused / stale / failed`；create 查重冲突独立记 `conflict_pending / confirmed / declined`
  （冲突 ≠ 创建成功 ≠ 整轮结束）。
- **重试与幂等**：同 `operation_id` + 同 `param_version` 的合法重试可以再次进入既有冲突确认流程
  （`create_topic` 内部相似冲突二次审批保留），不被「本轮已处理过」拦截；不同参数版本需要新申请。
  双击/重复确认/重复回调/网络重放/超时重试/刷新恢复至多消费一次，已成功操作返回既有结果。
  稳定操作 ID **不延长**有效期；收起/重试/刷新都不续期。
- **执行链**：批准 → 目标/名称重校验 → 原工具（`TopicNavigationService` 唯一导航写入者）→
  `rebind_turn_to_topic` → 重建目标话题上下文 → 继续生成正式回答。未交付正文的轮次沿用
  原有搬迁路径：本轮提问、绑定与回答归目标话题，不产生重复用户消息、不复制原话题全部历史。
  **已经正式交付正文后**（第三阶段 C）：旧回答及其所交付正文留在原话题，原用户消息与原
  绑定不改写；目标话题以新逻辑回答身份 `ans_<short_turn>_e<delivery_epoch>` 建立关联续作，
  只重建目标话题的系统上下文和原请求原文，不携带旧话题历史、工具结果或附件材料；
  目标上下文准备失败时不退回旧上下生成新正文（§25）。批准不是已切换：等待、执行、目标
  上下文准备与实际可回答、失败分别由 `TOPIC_PHASE`/导航事实表达。
- 拒绝 / 取消申请：不执行工具，在原话题生成正式回答（整轮不标用户停止）；`TopicDiscussionGuard`
  记录拒绝范围（同轮重复申请拦截、跨轮同开放片段的拒绝进入下一轮证据）。关闭弹窗只收起。

### 21.3 输出边界：话题阶段门（P1-02）

- 阶段枚举与发布判定单源：`services/topic_operation.py` 的 `TopicPhase` /
  `publishes_formal_answer()`。轮内走向：
  `decision_open → (awaiting_confirmation ⇒ executing) → context_preparing → answerable`；
  失败走 `recoverable_failure`（不得发布正式回答）。
- **`decision_open` 的正常聊天场景（第三阶段 C 修订）**：不为整轮全局设 `ANSWERABLE`，
  而是只对当前正式段做逐段交付授权。`interim` 过程说明仍不进入正式回答；声明后的
  第一处正式段可以在满足真实门槛后立即流式交付，即使该轮之后仍可能发起普通工具、话题
  工具、`ask_user` 或审批。服务端工具信号先到时冻结正文范围，未获授权的迟到声明碎片
  不提升为正式正文；不含工具信号的合法已声明普通回答可提前发布。
  **工具轮与过程说明**仍是工作轮、保持决策开放；不能把普通检索当成话题决策已完成，也
  不会把后续合法工具说成“迟到调用”。规划档 `delivery=plan` 与前置条件不满足的轮次仍
  整段缓冲/整段丢弃，不冒充已交付。
  **话题申请/确认/执行/上下文准备阶段**：等待确认、批准后执行或上下文准备中不因旧
  `delivery_authorized` 新开或追加正式段；已经原样存在的旧段可同身份收尾校准，不能回退
  到旧话题重造。批准换题后，已交付旧正文仍归旧话题；目标话题的新逻辑回答采用新
  `answer_id/delivery_epoch/topic_id`，回复经目标话题上下文重建后续作，旧代次、旧话题或
  缺完整身份的迟到 v2 帧被隔离，不新建、不拼接；拒绝换题则保持原身份并允许后续合法段。
  这些限制按 `turn_id/segment_id/answer_id/topic_id/delivery_epoch` 校验，详见 §25。
- **发布前提**：进入 `answerable` 前必须确认没有未完成话题操作（等待确认 / 已批准未执行 /
  执行中 / 查重冲突待确认 / 同参数版本待合法重试）、没有未消费的待重建上下文；若发生过真实
  话题操作，`navigation_applied && turn_ownership && context_ready` 必须全部为真。
  前提不满足时不发布正式正文，按真实原因收口（不伪造回答）。
- 事件顺序由后端保证：`TOPIC_PHASE(answerable)` **先于**对应的正式正文事件。
  `answerable` 后本轮归属固定：迟到的话题工具调用不执行（可观察 WARNING），只按既有正文收尾。
- 拒绝 → 立即 `answerable`，在原话题回答原问题；批准 → 工具成功 + 上下文就绪后才 `answerable`，
  只生成一份归属目标话题的回答。不为每轮增加独立判题 LLM 请求。

### 21.4 分步事实与恢复（P1-03）

- `TopicStages` 分开记录 `tool_success / navigation_applied / turn_ownership / context_ready /
  answer_complete` 与失败阶段，任何一步失败不得被别的成功覆盖。
- 上下文装配异常/超时/空/不完整 → **不得**继续用旧 system 上下文回答，不清空待重建记录，
  进入 `recoverable_failure`，发 `ERROR`（code=`topic_context_prepare_failed`，带
  operation_id / topic_id / failed_stage / recovery）并写恢复记录；本轮不写正式消息。
- **归属失败**（工具/导航已成功，但本轮归属搬迁 rebind 失败或话题后置处理异常）：统一进入
  `recoverable_failure`，`stages.failed_stage="ownership"`，写持久恢复记录并发
  `ERROR(code=topic_ownership_failed)`，**零正式答案**；不得 `warn` 后继续用旧 system 上下文回答，
  也不得清空已完成事实。非话题工具的普通后置异常沿用既有容错，不误标为话题迁移失败。
- 恢复入口复用既有错误/恢复通道：`POST /api/recovery/records/{id}/retry-answer` 只重做未完成部分
  （ownership 失败→先修归属再装配目标上下文再回答，不重跑已成功工具、不重建话题、不复制用户消息；
  context_prepare 失败→只重装配+回答；answer 失败→只重做回答），幂等；恢复前用导航版本复核最新位置，
  不覆盖用户后来的手动选择。恢复记录持久化见 21.7。
- 已成功的话题操作不回滚、不谎称未发生；消息/轮次最终只有一份正确归属。

### 21.5 前端

- 复用既有中央统一确认弹窗与队列/互斥规则；话题申请是新的 unified kind，正文只显示当前话题、
  目标话题或可编辑新名称、简短原因（不展示原问题/摘要/预览）。主按钮「转到并回答 / 新建并回答」，
  次按钮「在当前话题回答」；右上角关闭=暂时收起（保留已编辑名称，可从入口重开）。
- 阶段呈现：等待确认 / 已确认执行中 / 目标上下文准备中 / 可回答 / 可恢复失败分开显示，
  不伪造模型生成中；`TOPIC_PHASE` 事件按 `operation_id` + 当前轮绑定消费，旧轮/旧操作事件丢弃。
- 失效：409 `topic_application_stale` 或 `APPROVAL_RESULT decision=stale` → 原确认不可执行、
  给可读原因、保留恢复入口；不改当前位置、不误解锁别的申请、不覆盖草稿。
- 恢复：上下文准备失败 / 归属失败显示真实原因 + 重试入口，保留原问题、草稿与已成功的话题操作。
  待恢复事项**持久化**并进入既有恢复事项查询/详情/重试入口：`TURN_END`、关闭、断连、刷新、
  进程重启都不删除未完成事项；活动轮次状态、申请状态与历史恢复事项分离；成功由权威结果/事件
  关闭对应记录并移除旧失败提示，显示唯一真实答案；恢复旧轮次不激活它、不重挂当前轮、不跳当前导航。
- 草稿跟随（F12）：不再有 `targetTopicId=null` 通配。跟随身份至少绑定具体操作
  `operation_id + param_version + turn_id` 与原话题/片段及草稿版本；目标未知时只保留待关联状态；
  只有权威成功结果（ANCHOR `origin=topic_operation` 且操作身份匹配）到达才迁移一次，迁移前
  复核草稿仍待迁移且未被用户新编辑覆盖。无关手动导航、旧/重复/乱序事件不迁移、不提前消费；
  操作失效按失效收口，不被迟到成功事件再带走草稿；目标已有草稿沿用既有保护，不静默覆盖。
- 决定走既有 `POST /api/approvals/{id}/respond`（唯一提交入口，topic_create 可带 `edits.name`）；
  名称贯穿关闭/恢复/失败/查重冲突，衔接既有冲突确认，不生成第二份独立申请。
- 等待期间：该对话发送按钮与快捷键禁用（可写草稿），不锁死整个应用；确认后草稿跟随确认后话题
  但不自动发送；拒绝保留在原话题；目标话题已有草稿保留且不静默覆盖，禁止通配草稿跟随。

### 21.6 边界

- 原生工具档与兼容文本档都覆盖；无法保证「先申请后回答」的档位如实降级（不伪装已确认）。
- 真实模型自然语言判断准确率不在回归证明范围：流程测试使用 fake/mock 模型，只证明程序接线、
  状态传递、证据来源与分支衔接；不得把预设输出包装成真实模型准确率。
- 后端重启后未处理申请不续期；无等待者时决定返回 409 `topic_application_stale`（不执行、不假成功）。
- 申请记录沿用既有审批表（无 schema 变更）；导航版本是 2026-11-10 追加迁移引入的单行表，
  只存单调版本，不存位置或授权。恢复记录与迟到答案标识是同日第三轮追加迁移（79 + 补偿 80），
  只追加、不改历史迁移。日志/事件/Trace 一律走既有脱敏路径。
- 外部模型调用**不保证** exactly-once：恢复可能在「模型调用完成、正文尚未暂存」之间崩溃从而
  再次调用模型；已实现的是「同一逻辑答案唯一持久化 / 已暂存正文只补存」。不得把该边界写成已消除。
- 执行租约按**逻辑答案身份**协调（`topic_answer_runs`，迁移 81/补偿 82）：同一 answer_key
  只有一个生成执行者；执行权 =（answer_key, generation, owner），有效执行期间按租约间隔
  心跳续租（短事务、不持写事务、不全局锁），活任务不会仅因固定时间到期被重开；
  接管只发生在租约到期且 `InstanceRegistry.owner_alive` 明确为 False（真正失效）时，
  True/None 都不接管。旧执行者迟到的暂存/保存/失败/释放全部因世代 CAS 失败而放弃写入。
- 旧版本残留边界：执行权以 `topic_answer_runs` 为权威；仅有旧 record.claim_owner 而无对应
  run 行时按「无执行/可接管」处理（单一进程升级假设），不新增第二套存活判定。
- 迟到答案排序：迟到答案用真实 `created_at` 追加在原片段末尾。封存片段场景中原问题就是该片段
  最后一条消息，因此天然在原问题之后；若同片段在封存后仍有更晚消息，答案排在末尾而不紧贴原问题
  （不伪造插队，属如实时序）。
- 只读查询与结构化校验不是自然语言授权判断：`lookup_topic` 只解析真实对象，不做意图判断；
  程序不新增关键词/正则/相似度阈值的授权识别，也不新增第二模型审查层。

### 21.7 恢复持久化、执行租约、唯一答案与封存后迟到答案（F03/F04/F13）

- 恢复记录从 app 内存字典改为 SQLite 持久表 `topic_recovery_records`（迁移 79，补偿 80）：
  `record_id / kind=topic_answer_recovery / status / turn_id / topic_id / from_topic_id /
  fragment_id / user_message_id / operation_id / param_version / base_nav_version /
  recovery_nav_version / failed_stage / message / stages_json / answer_key / answer_id /
  answer_text / last_error / claim_owner / claim_until / attempt_count / created_at / updated_at`。
  读侧兼容旧内存记录（仅无 conn 的纯替身 scope 使用内存回退）。
- **执行占用/租约**：`retry_topic_answer` 先按 `answer_key` 原子领取逻辑答案执行权
  （`topic_answer_runs`；generation+1、owner 令牌），再原子领取状态为 pending 的记录级租约；
  领取成功才生成；外部模型调用期间不持有 SQLite 写事务、不用全局锁。并发请求：已完成 →
  返回同一 `answer_id`；正在执行 → 明确 202 处理中（不重复生成、不调模型）；有效执行期间
  心跳续租，活任务不因固定到期被重开；租约到期且旧实例被确认退出时才允许接管（generation
  再 +1）；不同 answer_key 可并行。答案暂存/保存/成功收口/失败更新/释放都校验当前执行权，
  失去执行权的旧执行者返回 `recovery_execution_superseded` 且零写入。
- **唯一逻辑答案**：`answer_key = sha256(turn_id + ":" + user_message_id)`（无 user_message_id 时
  退化为 turn_id + operation_id）；答案行以 `answer_key` 唯一约束。多个恢复记录 / 并发请求 /
  重复回调最终只产生一份正式答案。
- **事务收口**：答案写入与恢复记录置 `answered`（含 answer_id）在同一事务提交；已成功重复请求
  返回同一 answer_id。生成成功但保存失败时把正文暂存到记录 `answer_text`，后续重试只补存、
  不重复生成；成功收口后清空暂存，正文只保留在唯一权威 messages 行（记录不再留第二份副本）。
- **接口形状**：`GET /api/recovery/records` 默认合并 `kind=topic_answer_recovery` 的 pending 记录
  （`state_class=answer_pending|answer_in_progress`、`actions id=retry_answer`、含
  turn/failed_stage/operation/param_version/base_nav_version/recovery_nav_version/answer_id/
  attempt_count/claim_until/retryable/answered 等身份与版本字段）；`GET /api/recovery/records/{id}`
  返回真实详情（已完成也如实返回）；`POST /api/recovery/records/{id}/retry-answer` 返回
  200 answered（含 answer_id）/ 202 `recovery_in_progress` / 404 / 409（class、status、
  `topic_application_stale`）/ 503 可恢复失败（带 failed_stage）。
- **封存后的迟到答案**：答案写入普通 messages 行（不重开已封存片段、`closed_at` 不变、不写当前
  新片段、不搬动原用户问题、不新建重复轮次），并带 `answer_key` 唯一身份与
  `late_answer_of_message_id`（原用户消息）。迟到答案只有一份权威正文；历史加载/当前对话/
  检索/导出/冷归档都按同一 messages 表读取，不需要第二份副本。封存摘要保留原版本，但后续检索
  不会漏掉新增答案。排序按真实时间追加在原问题之后（容量封存的常规场景中原问题就是该片段最后
  一条消息）；若封存后仍有更晚消息则按真实时序排在末尾，不伪造插队。

### 21.8 导航版本推进、权威 ANCHOR 关联与草稿跟随（F08/F12）

- 推进来源仍只有真实位置变化：用户手动进入/切回话题、选历史片段、改接续位置、工具真实导航成功。
  渲染、重复事件、仅编辑草稿、仅收起/打开弹窗、无关后台状态**不**推进版本。
- `register_continuation` 在同一事务里得出「新建/替换选择」或「幂等复用」事实：只有真实选择改变
  才推进导航版本；同 `request_id` 重放、重复点同一待接续来源返回相同选择与版本；重放已消费或
  已被替换的旧请求**不**重新激活旧选择、不覆盖当前选择，也不让申请/恢复误失效。
- 生产与测试均使用「`register_continuation`（点击只登记）→ `apply_continuation`（真正有消息执行时
  落实）」两阶段契约；旧的 `continue_from_history` 组合便捷入口已删除（原审查未发现生产调用），
  既有测试改为两阶段，不保留只推进登记的旁路。
- **ANCHOR 事件**在既有权威字段（topic/fragment/historic/pending_*）外固定携带：
  `origin = manual | topic_operation`、`operation_id`、`param_version`、`turn_id`（仅
  topic_operation 非空）、`nav_version`（本次写入后的真实版本）、`seq`（进程内单调事件序号）、
  `instance_id`（进程实例身份：跨重启/重连时 seq 会归零，只有同一实例内才比较 seq）。
  普通手动导航不伪造 operation_id；话题工具真实执行期间由 ContextVar 绑定操作身份，
  只有 `origin=topic_operation` 的成功事件才是草稿跟随的权威依据。
- **位置事件接受规则**（前端唯一消费入口）：先做操作/轮次关联拒绝（已知被拒绝/失效/被新导航
  替代的操作、旧轮迟到结果），再按 `nav_version` 主序判定（更小 = 旧位置事件整条拒绝；
  更大 = 真实新导航；相同只允许合法位置细化，如同话题补充真实片段；缺字段/同版本换片段拒绝）；
  读不到版本时退回「实例身份 + 进程内 seq」兜底，seq 不跨实例比较。位置接受**不依赖**草稿
  跟随对象（是否存在/已消费/草稿是否为空）；接受后才统一更新当前位置、待接续提示与草稿跟随，
  被拒绝的事件不调用 setAnchor、不迁移草稿。`/api/runtime/state` 的 `anchor` 快照与 ANCHOR
  事件同源，用于重连/重启后建立位置事实；前端不另造第二套位置权威。
- `recoverable_failure` 不是「拒绝/失效/被新导航替代」的终态证据（恢复重试可能成功），
  不进入失效操作集合；其迟到事件仍交给 nav_version 顺序规则判定。
- 草稿跟随不再使用「目标未知就匹配下一次任意导航」的通配语义：目标未知只保留待关联状态，
  不迁移任何草稿；权威成功事件到达后只迁移一次，迁移前复核草稿版本未被用户新编辑覆盖；
  无关手动导航、旧/重复/乱序事件不消费；操作失效按失效收口；目标已有草稿沿用既有保护/恢复机制。

### 21.9 拒绝范围与具体冲突拒绝（F09/F10）

- 拒绝证据复用既有 `same_stage / source_fragment_id` 连续关系沿来源链收集：有界（上限 64 个片段）、
  防环、去重；容量分段后的新片段继承原讨论的拒绝范围；`same_stage` 明确不同的来源链不盲目继承。
  不得用固定「忽略 N 轮」替代语义。拒绝记录保留真实动作/对象（话题或新名称）/原因/范围
  （话题、片段、轮次、用户消息），跨轮作为证据注入 `topic_decision` 固定小节；是否重新提出由
  主模型判断，程序不做语义分类。
- 查重冲突确认的拒绝（`topic_create_conflict_declined` 等结构化结果）进入统一终态：
  `decided=refused`、`conflict=conflict_declined`、清除待确认冲突、进入原话题正式回答；
  同一版本不再重复弹冲突；拒绝范围只覆盖该具体对象，不扩大为「永远拒绝任何新话题」。
  普通拒绝 / 具体冲突拒绝 / 超时 / 失效 / 技术错误分别表示：超时不得写成主动拒绝，
  失效不写用户拒绝证据。

### 21.10 只读话题解析 `lookup_topic`（F11）

- 新增只读工具 `lookup_topic`（始终可见的 core 工具）：入参 `name?`、`topic_id?`
  （至少一个）、`include_ended?`；返回真实话题节点的 `topic_id/name/status` 与必要区分信息
  （是否空话题、片段/消息计数、最近活动、摘要预览、是否当前话题、已结束原因）。
- 同名 / 归一化同名 / 包含匹配的**全部**真实候选都列出，不擅自挑选；按 ID 查询是权威身份。
  不存在 → 明确 `not_found`，不编造 `topic_id`、不自动新建；空话题与已结束话题如实标注状态，
  是否可切换按现有产品规则（`switch_topic` 只校验存在，已结束话题仍按 ID 可达）。
- 零副作用：不改 Anchor、不建片段、不登记接续、不推进导航版本、不建立申请、不执行切换。
  查询本身不是切换决定，也不关闭本轮后续话题决策；相似度前五仍只作自动建议证据，初始提示词
  候选上限不变。工具说明与使用规则单源在 `prompts.py`。

### 21.11 复核补修 R1—R4（2026-11-11）

- **R1 位置快照早于异步装配**：`_snapshot_decision_context` 在 `begin()` 之后、`build_context`
  之前一次性冻结原问题/来源话题与片段/待接续选择及版本/导航版本；装配后新增只读
  `_verify_decision_basis`（fresh/superseded/unknown，绝不回填新版本）。装配期间用户改选会
  让基于旧依据的新导航被写入前 CAS 判 stale；用户浏览不取消原问题，已绑定回答仍按原归属完成；
  同轮工具导航只通过权威执行结果因果更新。采用新依据必须显式重建上下文与快照（新一轮）。
- **R2 旧位置事件整条拒绝**：见 §21.8 的位置事件接受规则；位置事实与草稿跟随分离。
- **R3 历史接续旧请求**：点击路径由 `register_and_position_continuation` 在同一事务完成
  登记/有效性/Anchor 落位/版本推进；路由区分幂等复用（200 replay 零写入）、失效旧请求
  （409 `continuation_request_inactive` 零写入）、真实新选择（200 changed，版本 +1、一次 ANCHOR）、
  同 request_id 参数冲突（409 `continuation_request_conflict` 零写入）。两阶段接续保持不变。
- **R4 逻辑答案执行权**：见 §21.7 与 §21.6 的租约/接管边界；同一 answer_key 的多条恢复记录
  共享一个生成执行权，执行世代保证旧执行者不能覆盖新任务状态、暂存或租约。
- 本轮边界：真实模型语义准确率未验证；外部模型调用不保证 exactly-once；R2 重连/实例变化以
  事件与快照字段模拟、R3 只覆盖顺序重放、R4 以单进程实例失效模拟。详见
  `docs/topic-review-r1r4-20261111.md`。未合并 main、未打标签、未发布。

## 22. 话题系统结构整理：统一位置状态、导航命令身份与逻辑答案生命周期（2026-11-11 · P105）

本节记录 R16 的三项结构整理：完整位置状态与统一变更入口、所有导航请求的命令身份与幂等/失效、
同一逻辑答案的执行权/共享暂存/最终保存。共享契约见 `docs/topic-unify-20261111-contract.md`。

### 22.1 唯一权威：完整位置状态

- 完整位置状态由**既有权威存储同源读取**组成，不新建第二份 Anchor/pending 权威：
  `cursor` active 行（`AnchorService`，话题/片段）、`AnchorService.is_historic_position` 语义（historic）、
  `continuation_intents` 唯一 registered（待接续意图/来源/版本）、`navigation_version`（导航决定版本）、
  单行表 `position_state`（完整位置状态版本 + db_identity + 因果字段）、当前话题的 open_fragment_id
  （完整状态内部事实）。展示标题在同一读取内补全。
- wire 形状（ANCHOR 事件、`GET /api/runtime/state` 的 `anchor`、导航 HTTP 响应共用）：
  `{topic_id, topic_name, fragment_id, fragment_title, historic, pending_intent_id,
  pending_intent_version, pending_source_fragment_id, pending_source_title, nav_version,
  position_version, position_identity}`。后端只允许用 `PositionStateService.read()` 生成这份对象，
  事件与快照不得分别读位置与 pending 后拼接。
- 因果字段：`position_state.last_source / last_turn_id / last_operation_id / last_nav_version / updated_at`；
  数据库身份复用 `storage/db_identity.py` 的 `ensure_instance_id`（`settings['db.instance_id']`）。

### 22.2 两类版本（职责严格分开、都持久化）

- **nav_version（导航决定版本）**：只表示用户/工具的**真实导航决定**，用于判断旧申请/旧命令是否失效。
  推进来源：手动进入/切换/新建、从封存历史继续（真实改选）、返回当前开放片段（位置或 pending 真实变化）、
  工具 switch/create 真实成功。不推进：重放、渲染、草稿编辑、弹窗收起、取消接续（取消不是新的导航选择）、
  自动分段、内部片段细化、接续落实。
- **position_version（完整位置状态版本）**：用于排序完整位置状态。任何真实状态变化推进一次：
  话题/片段/historic/待接续意图事实/当前话题开放片段变化；自动容量分段一律 +1（causal 记 sealed 片段）；
  内部落位（轮末推进到本轮真实片段、边界细化）在真实变化时 +1。无变化与幂等重放不推进。
- 进程内 `seq` 只作同实例乱序兜底；跨重启/跨实例排序依赖持久化版本 + `position_identity`。
- 数据库身份变化只能由启动期 `PositionStateService.ensure_identity()`（权威重建流程）把 position_version
  归零并采用新身份；实时事件/命令不得自行切换身份。命令历史保留，replay 返回既有结果 + 当前 position。

### 22.3 统一变更入口与转换表

- `backend/src/agent/services/position_state.py` 的 `PositionStateService.apply(transition)` 是**唯一位置写入口**：
  同一 SQLite 事务内完成命令身份/参数摘要校验、CAS/前提校验、Anchor 写入、pending 意图写入、两类版本推进、
  命令结果行写入；事务提交后才由调用方用 `CommandResult.position` 发布（同源完整状态）。拒绝类命令零业务副作用；
  首次被拒身份允许只写一行 rejected/superseded 命令事实供重放。
- `TopicNavigationService` 的 enter_topic / register_continuation / register_and_position_continuation /
  apply_continuation / create_topic / cancel_continuation 变为薄包装；新增 apply_auto_segment / apply_internal_refine
  服务内部转换；`turn_orchestrator` 的轮首接续落实/补锚点、轮末位置推进、边界分段、容量分段全部调用统一入口；
  低层 `AnchorService` / `TurnBindingService` / `fragments` 写方法保留，但业务层不得绕过。
- 转换表（kind → 语义）：
  `enter_topic`（最新位置/工具切换）、`select_history`（点击路径 move_anchor=true；工具登记路径不动 Anchor）、
  `open_fragment`（返回开放片段并结束旧待接续）、`create_topic`、`apply_continuation`（机械落实，不再计导航决定）、
  `internal_refine`（轮首补锚点/轮末落位/边界细化）、`auto_segment`（容量封存一律 position +1）、
  `cancel_continuation`（nav 不推进、position 因 pending 变化）。
- 边界策略的封存+新建子片段按 auto_segment + internal_refine 两条转换分别记账，不合并成用户导航。

### 22.4 导航命令身份、重放、冲突与失效

- 持久表 `navigation_commands`：`command_id == identity_key`，身份三类：
  `request:<client_request_id>`（手动导航：进入/返回/选历史/取消）、
  `operation:<operation_id>:<param_version>`（工具 switch/create/continue 真实执行身份）、
  `internal:<command_kind>:<scope>`（自动分段/内部细化/接续落实，确定性 scope + expected_position_version 前提）。
- 参数摘要 `param_digest` 由 `apply()` 从精确执行参数计算（topic/fragment/name/pending 动作等；不含 CAS 前提/展示字段）：
  同身份同摘要 → 返回既有结果 + **当前** position（replay=true/changed=false/零写入/零版本/不广播）；
  同身份不同摘要 → 409 `navigation_command_conflict`，零写入且不新增行；
  命中 rejected/superseded → 返回既有拒绝事实（零写入）；
  真实新命令 → 按转换表推进并广播一次同源 ANCHOR。
- 手动导航必填 `request_id` + `base_nav_version`（缺 400 `navigation_request_id_required` / `navigation_basis_required`；
  依据过期 409 `navigation_command_stale`）；前端手动导航单飞串行，每次真实用户动作新 UUID、网络重试复用同一身份与依据。
- 已失效旧请求永不重新获得位置控制权：request/operation 身份行本轮不做清理（低频、体积可控；未来清理需 tombstone
  或由前提拒绝）。命令结果按身份行持久化，跨进程重启后重放仍返回既有结局。
- 旧依据保护：本轮判断依据在异步上下文装配前冻结，装配后只读复核（fresh/superseded/unknown），不回填新版本；
  用户浏览/改选只让基于旧依据的新导航失效，不取消原问题。

### 22.5 前端：整份位置状态唯一接受入口

- `session.acceptPositionState(input, source)` 是 ANCHOR 事件、`/api/runtime/state` 快照、导航 HTTP 响应（含
  APPROVAL_RESULT 携带的 position）唯一的接受入口；业务代码不再直接 setAnchor/setAnchorAndSync 做导航，
  `setAnchor` 只作接受入口内部视图赋值（兼容旧测试）。
- 整份接受规则：无本地事实 → 采用（baseline）；`position_identity` 不同 → 权威快照重建基线 / 实时事件与旧命令
  拒绝（stale_position_identity）；`position_version` 更旧 → 整份拒绝（stale_position_state）；相同 → 内容相同幂等
  （零副作用）、内容冲突不合并并记录 `_positionStateConflict` + single-flight 触发权威恢复；更新 → 整份采用
  （位置 → Anchor 视图 → pending 一次完成）。同版本内容比较排除展示标题与 instance/seq。
- 草稿跟随有独立幂等消费身份（`_draftFollowConsumed`）：只有匹配本次操作身份（command_id/operation+param_version
  或 approval_id）的权威成功结果迁移一次；无关手动导航不消费；旧/被更新选择替代的结果不搬并清除跟随；重复结果零副作用；
  重连快照先到时跟随仍武装、等待正文不从输入框消失；目标已有草稿保护；始终不自动发送。

### 22.6 逻辑答案：执行权、阶段、共享暂存与最终保存

- `topic_answer_runs`（迁移 81）是同一逻辑答案（answer_key）的唯一执行权行；迁移 83 追加 `phase` 与
  `staged_answer/staged_at/staged_model`。phase：waiting → preparing → generating → staged（生成成功待补存）→ answered；
  失败可恢复走 failed。执行权 =（answer_key, generation, owner），模型/装配期间心跳续租，不持写事务、不全局锁。
- 暂存正文唯一权威是 run 行的 staged_answer（按 answer_key 共享）：记录 A 生成成功但保存失败后，记录 B 即使是另一条
  恢复记录，也先查唯一答案 → run.staged_answer → 旧 record.answer_text 只读兜底（同事务转写 run 并清旧列），命中则只补存
  不再生成。不得给每条恢复记录复制正文。
- 正式保存：保存事务内校验执行权 → 唯一 answer_key 写入/复用 → 所有同 answer_key pending 记录 answered（相同 answer_id）
  → run phase=answered 且清空暂存；旧执行者迟到的暂存/保存/成功/失败/释放均被写入权 CAS 拒绝（`recovery_execution_superseded`，
  零行改动）。恢复入口只读复核导航版本，不导航、不改 pending、不抢新轮次。
- 外部模型调用**不保证**严格 exactly-once：崩溃发生在模型返回与结果持久化之间仍可能再次调用；保证的是同一逻辑答案
  唯一持久化、共享暂存只补存与执行权/世代收口。

### 22.7 迁移与兼容

- 只追加迁移 **83**（position_state / navigation_commands / topic_answer_runs 追加列 + phase 回填）与补偿 **84**；
  `SCHEMA_VERSION = COMPENSATION_VERSION = 84`；`migrate.REQUIRED_OBJECTS` 同步。历史迁移未改。
- 旧库升级：迁移补齐对象；旧恢复记录无 run 行按「无执行/可接管」处理；旧 record.answer_text 只读兜底；
  不复制、不清空真实用户数据。新旧切换后不长期双写：新暂存只写 run 行，事件/快照只读统一入口。

### 22.8 边界与未验证

- fake/scripted 模型只证明接线与分支衔接，不证明中文语义准确率；模拟事件不是浏览器端到端；
- 界面实际核对按本轮能力如实记录；外部模型 exactly-once 边界如 §22.6；
- 本轮未合并 main、未打标签、未发布、未改变生产更新源；详细证据与唯一全量批次/唯一 CI 身份见
  `docs/topic-unify-20261111.md` 与本地台账。

### 22.9 R17 复核补修（2026-11-11 · 补修轮）

补修 `929e8d7c` 复核发现的四项问题并修正双连接测试等待顺序；I01—I14、完整位置状态、两类版本、
统一入口、命令身份、共享暂存与写入权规则全部沿用，不新增第二套权威。

- **轮次受理依据链（P1-1）**：`TurnManager.submit/reserve` 新增 keyword-only `basis`（受理那一刻的
  topic/fragment/接续/两类版本），`TurnContext` 冻结 `submit_basis_*` 与 CAS 链
  `position_basis_version`。轮首补锚、内部片段落位、轮末 `advance_anchor`、边界/容量分段全部以依据链
  作 `expected_position_version`，不再临时读 `current_position_version()` 洗白旧动作；排队期间用户真实的
  新导航使旧轮内部写入被 CAS 拒绝（trace 记录、零位置副作用零广播），回答仍按受理归属写回原话题/片段。
  本回合自己的工具导航/已获批准操作按 `navigation_commands` 中本回合的 applied operation 命令结果做
  因果更新；正常无干扰轮次的补锚/自动分段/轮末推进行为不变。生产受理入口 `/api/turns` 与
  `/api/turns/{turn_id}/resend`（未执行消息重发）都必须在受理那一刻冻结同一份依据快照；
  `interactive_store.submit`、`app.run_turn`、启动恢复等 internal/旧路径保持 basis=None（契约允许）。
- **取消接续的目标身份（P1-2 后端）**：`/api/anchor/continue/cancel` 必填 `pending_intent_id`（+可选
  `pending_intent_version`）；`PositionTransition.pending_intent_version` 仅在非 None 时计入
  `param_digest`（旧库摘要不漂移）；统一入口在事务内、任何位置写入之前校验目标，不存在/版本不一致
  409 `continuation_cancel_target_mismatch`、已失效 409 `continuation_request_inactive`，均零位置写入零广播。
  取消 A 的请求不会隐式取消当时刚好存在的 B。
- **前端取消响应整份接受（P1-2 前端）**：`cancelPendingContinuation()` 返回
  `{ok, commandSucceeded, stateAdopted, code, error}`；所有带 position 的取消响应先经
  `acceptPositionState(position, "command")`，只有整份接受才更新位置/历史/接续提示，拒绝时零部分修改并触发
  既有权威恢复；删除校验前直接清空 `pendingContinuation` 的写入。正常取消仍清理提示。
- **一次点击一次导航（P2-3）**：「返回当前开放片段 / 进入话题最新位置」只发一个 `/api/anchor`；前端删除
  `ManualNavigationInput.cancelPending` 与独立取消步骤，后端同一 apply 事务内校验身份/依据、落位并清理
  不再适用的 registered 接续，失败整份回滚（原位置+原接续保留），重放零落位零广播。
- **普通正式回答统一答案身份（P2-4）**：`topic_recovery.save_normal_answer` 与恢复入口共用
  `answer_key_for(turn_id, user_message_id)`；正式保存事务内先复用既有唯一答案（返回原 answer_id），
  否则按普通回答原有语义写一条 assistant 消息（片段由轮次绑定解析、content_type/model/raw/原轮次保留，
  带 answer_key），并同事务收口同 answer_key 的 pending 恢复记录与执行行；保存失败先写共享暂存
  （run 行 staged_*）再抛原异常，任意同 key 恢复记录之后只补存不调模型。旧库 answer_key 为空的历史答案
  只在满足同轮/同原用户消息/同片段同话题/该轮恰好一条正式候选/无其它带 key 答案等必要条件时关联并
  同事务补写，歧义不猜；无需新增迁移。
- **双连接测试等待顺序**：`test_two_connections_same_answer_key_single_executor` 改用共享「任一执行者
  进入」事件、try/finally 释放执行者，并分别确定性地控制 A/B 获胜顺序；保留原验收断言。
- 边界：R16 既有「边界分段被拒时片段封存在 CAS 之前」结构未改（位置写入本身零副作用）；工具导航依据
  捕获来自本回合命令结果行而非当前位置；外部模型调用不保证严格 exactly-once。详见
  `docs/topic-unify-r17-contract-20261111.md` 与 `docs/topic-unify-r17-20261111.md`。

### 22.10 R18 复核补修（2026-11-11 · 第七轮）

补修 `2384a0af` 复核确认的两个剩余缺口（R17 交付记录 §7 已列明的已知边界）；I01—I14、完整位置状态、
两类版本、统一入口、命令身份、共享暂存与写入权规则全部沿用，不新增第二套权威。

- **互动板提交的受理依据（P1）**：互动板提交生产入口
  `POST /api/interactive/boards/{board_id}/submissions` 的受理在 `interactive_store.submit` 内的
  `accept_turn` 完成。此前它只用 `ctx.current_topic()` 调 `TurnManager.submit`、**不传依据**，排队期间
  用户手动导航后旧轮 `begin` 的轮首补锚会临时读实时 `position_version` 做 CAS，把权威位置改回受理话题并
  广播 ANCHOR。修复：受理快照读取提取为共享只读入口
  `backend/src/agent/services/turn_basis.py::submission_basis(ctx)`（`topic_id/fragment_id/
  intent_id/intent_version/nav_version/position_version`），`/api/turns`、`/api/turns/{id}/resend`
  与互动板提交共用同一来源；`accept_turn` 在受理这一刻只读一次快照，轮次原话题与 `turn.board_topic_id`
  都取快照 topic，`ctx.turns.submit(..., basis=basis)`（`intent_id` 仍不传，互动板提交不是落实接续）。
  之后排队轮的位置写入沿用 R17 依据链 CAS：失效时轮首补锚/轮末推进被拒（trace `begin_anchor_superseded`、
  `position_basis_superseded`），零位置副作用零广播；用户消息与正式回答仍按受理归属写入原话题/片段。
- **普通回答保存失败后的可重试恢复（P2）**：`topic_recovery.save_normal_answer` 生成成功但保存失败时，
  此前只写 `topic_answer_runs` 共享暂存，不建恢复记录，既有「重试回答」入口形同虚设。修复：失败路径在
  **同一事务**内 (a) 写共享暂存唯一权威（`staged_answer/staged_at/staged_model`、`phase=staged`、
  `status=pending`、释放 owner/租约）与 (b) upsert 一条 `topic_recovery_records` pending 记录
  （`failed_stage="answer"`、turn/topic/user_message/fragment 如实、`answer_key` 与暂存同源、
  `recovery_nav_version` 取失败时刻真实导航版本、可读脱敏说明）。同一 `answer_key` 已有 pending 记录时
  复用其 `record_id`（不产生多条）；已 answered 不复活；另一活跃执行者持有写入权/已 answered/执行权表
  不可用时不覆盖别人、不建记录、仍抛原异常；两部分任一步失败整体回滚，异常不掩盖原异常。未改 schema、
  未改路由/清单协议、未改冻结签名；既有执行权与共享暂存语义不变，`retry-answer` 命中暂存后只补存、
  不调模型、不重复写原问题，成功后同事务收口为 answered。
- 边界：`start_interactive_turn`（意图确认/续作/启动恢复）、`app.run_turn`、notify 轮保持 `basis=None`
  （R17 §7 已知边界继续保留）；外部模型调用不保证严格 exactly-once。详见
  `docs/topic-unify-r18-contract-20261111.md` 与 `docs/topic-unify-r18-20261111.md`。

### 22.11 R19 复核补修（2026-11-11 · 第八轮）

补修 `9de91bb`（R18 交付）复核确认的两个剩余缺口；既有 I01—I14、完整位置状态、两类版本、统一入口、
依据链、共享暂存与写入权规则全部沿用，不新增第二套权威。

- **首次互动板提交的默认话题（P1）**：互动板提交受理入口 `interactive_store.submit` 的 `accept_turn`
  在受理快照没有 `topic_id`（受理这一刻还没有当前位置）时，按既有兜底语义
  `AppContext.current_topic()` **只读解析**默认话题（无 active Anchor 时取默认话题、必要时创建默认
  话题节点），把结果写回**同一份** `basis["topic_id"]`，并作为
  `ctx.turns.submit(message, topic, basis=basis)` 的 topic 与 `turn.board_topic_id`。该解析不
  `enter_topic`、不写 Anchor/cursor、不推进任何版本；解析失败如实告警并按旧路径降级。位置版本沿用同一份
  受理快照；之后排队/准备期间用户导航到 B，轮首补锚与轮末推进仍按 R17 依据链 CAS 被拒（零位置副作用
  零广播），提问与回答仍写入受理时解析出的默认话题。
- **保存失败后的恢复清单可见性（P2）**：R18 已保证普通回答保存失败时同事务写共享暂存 + pending
  恢复记录；本轮补上「通知前端刷新」：新增 SSE 事件 `RECOVERY_INBOX_CHANGED`（载荷 record_id /
  turn_id / topic_id / kind / failed_stage / action，归入 `CRITICAL_EVENTS`，背压时不静默丢，
  溢出触发 RESYNC 时前端仍会重新拉清单）。`turn_orchestrator.persist` 在
  `save_normal_answer` 抛错路径按 `answer_key_for` 查**已提交** pending 记录，查到才发布事件，
  随后原异常照抛；查不到不发、通知异常不掩盖原异常。前端收到事件复用既有
  `session.loadRecoveryInbox()`：同实例已有清单请求在途时不并发第二个请求，只登记「完成后补拉一轮」，
  由该请求 finally 解锁后补拉，保证新记录最终可见；普通并发调用的单飞语义不变。点击「重试回答」仍走
  既有 `retry-answer` 补存入口，协议与乐观成功语义未改。
- 边界：P1 只修互动板提交入口（`/api/turns`、重发、`start_interactive_turn` 等保持现行为）；P2 通知只覆盖
  `persist` 普通正式回答保存失败路径，`retry-answer` 自身失败不新增通知；事件不是清单权威，权威仍是
  `GET /api/recovery/records`；旧前端忽略未知事件（保持现状），新前端 + 旧后端仍靠既有连接/RESYNC 刷新。
  详见 `docs/topic-unify-r19-contract-20261111.md` 与 `docs/topic-unify-r19-20261111.md`。

## 23. 多板与话题转场（R29，2026-12-07）

本节只补结构契约，不改变 §21/§22 的唯一导航权威。完整接口见
`docs/multi-board-20261207-contract.md`。

- **一话题一板**：追加表 `topic_boards(topic_id PK, board_id UNIQUE)`（迁移 85/86）。
  `interactive/board_store.py` 是唯一解析入口：只接受真实 `nodes.type='topic'`，按确定性
  `board_id = tb_<sha1(topic_id)[:16]>` 在**同一事务**里 `ensure_board` + `INSERT OR IGNORE` 绑定并重查；
  并发解析收敛到同一板面；既有未绑定板不推断归属、不拆分、不清空。HTTP 解析入口
  `GET /api/interactive/topics/{topic_id}/board` 只解析/按需建绑定，不返回整板内容；
  `PUT /state`、`POST /submissions` 与聊天发送入口核对 `topicId` 归属（409 `board_topic_mismatch` 零写入）。
  互动消息仍按既有 `turn.board_topic_id` 归属话题，与普通对话共享同一讨论记录。
- **卡片引用**：追加表 `interactive_card_archives`（同板同卡同内容版本唯一、同内容哈希复用）与
  `interactive_message_card_refs`（同消息同归档唯一，`state=detached` 只解绑本条）。内容版本只随
  **内容**变化（文字/材料身份与字节/链接/代码），移动、缩放、参与开关、重复引用不增版；归档与关联
  同事务，`readable/retryable/cleaned` 分别表示可读、暂时读不到可重试、已按既有清理规则移除（只标题）。
  消息历史/片段接口只附轻量 `cardRefs`（refId/archiveId/cardId/version/title/kind/availability）；
  `GET /api/fragments/{id}/messages?card_id=` 在 SQL 中按真实整话题分页过滤。模型侧只有第 13 个板面工具
  `reference_board_cards`，身份来自 `interactive.runtime` 可信上下文，服务端校验消息/板/卡/版本/参与范围。
  历史卡片进入上下文走 `services/context.py` 的 `card_references` 块（原为只读、有界），当前版参与状态仍由
  既有可见范围规则决定。归档、引用条目的只读或保留不等于 QIO 当前获准重新读取其完整内容；[Q012 的读时权限目标](product/historical-materials-and-memory.md)要求不能用历史完整原件或独立副本绕开限制。这里记录的是既有结构，尚不足以证明历史读取、重试和副本清理的全部边界已与目标对齐。
- **前端身份与转场**：`stores/boardSwitch` 只登记「已批准的操作身份」，`events.ts` 只在
  `acceptPositionState` 接受且 `origin=topic_operation` 时消费一次；转场组件
  `BoardTopicTransition.vue` 以 `[data-im="interactive-stage"]` 为几何来源，临时挂载同一个
  `usePlanetScene`（不新建常驻场景），三段 800/920/800ms，主轨迹非线性，减少动态/无 WebGL/投影失败
  降级为同位置即时切换；导航权威始终是 session/events，动效只展示。

<a id="23-统一提问ask_user与待答门禁2026-12-12"></a>
<a id="统一提问ask_user与待答门禁"></a>

## 24. 统一提问（ask_user）与待答状态（2026-12-12）

- **存储与状态机**：迁移 89/90 追加 `question_groups`：`question_group_id`、原 `turn_id`、
  可信 `topic_id`、`mode`（normal|interactive）、`delivery`（chat|plan）、可选的
  `board_id`/`submission_id`、`origin_message`（原请求）、有序 `questions`（稳定
  question_id + 选项 id）、已接受 `answers`、`state`（waiting|answered|declined）、
  续作轮 id/状态/错误与 `instance_id`。`board_submissions.delivery_kind` 区分
  规划（plan）/ 执行（execute）；旧 `delivery` 列仍是提交内容 JSON，语义未动。
  执行轮提问按 plan 落组，续作时按 `board_intent_turns` 的活跃认领还原 execute。
- **唯一服务入口**：`agent/questions/service.py` 提供 create/get/pending/active_gate/
  submit_answers/decline/retry/recover 与 `mark_continuation_turn`；答案在事务内按
  原题校验（逐题错误码、零写入），`waiting` 状态只允许一次条件迁移；同 requestId
  重放返回首次结果；续作 `starting` 用 CAS 只放行一次，失败保留答案可重试。
- **HTTP 与门禁**：`GET /api/questions/pending`、`POST .../answers|decline|continuation`；
  `/api/turns`（去重命中后、新轮创建前）、`/api/turns/{id}/resend`、板面提交受理前
  共用实例级门禁，返回 409 `question_pending`；回执/答复/拒答/草稿/读取不拦。
  `QUESTIONS_CHANGED` 只携带 `{questionGroupId,state,mode,delivery}`，前端据此重读。
  当服务端事件流完整性受损（RESYNC）时，被丢弃的 QUESTIONS_CHANGED 客户端收不到，前端把该控制事件作为独立核对信号传给恢复入口，在有效快照 + 按序重放后按读取开始序号判断是否已有覆盖，没有才补读一次待答；不依赖是否收到原事件。
- **工具与循环**：`ask_user` 两种模式都可见；身份只从 `questions/runtime.py` 的
  当前轮绑定取。含 ask_user 的批次只执行它，成功即暂停本轮（`TurnResult.paused_for_questions`），
  其它工具 `awaiting_input` 语义不变。**第三阶段 C 修订**：若本轮此前已经正式交付
  正文，提问暂停只丢弃当前模型调用里未正式交付的缓冲，不删除、不撤回已经交付的正文；
  保存与记忆按已交付逻辑回答如实收口，空正文或 plan 抑制的旧式暂停仍不落正文。
  续作由 `AppContext.start_question_continuation` 同步执行 `reserve → mark_continuation_turn →
  activate`，续作消息含原请求与逐题答案，程序消息按 `question_resume` 展示/继承；
  提问续作是新轮次/新逻辑回答身份，保留已保存正文与答案，不重跑模型或工具，失败时答案
  保留并可重试。收起/稍后回答只是收起通知仍待答，拒答是拒答，都不是正式整组提交。
- **规划交付限制**：`delivery=plan` 的互动规划轮把正文整段缓冲；本批成功提问或
  `board_propose_intents` 成功时丢弃该次调用正文且不落库（只弹窗/只出卡）；无提案无提问时正常收尾。
  **已正式交付的分段正文**不因后续工具或提问而丢失；本限制只作用于被保留的未交付调用正文。
- **前端**：`stores/questions.ts` 是待答与门禁唯一来源（pending/retryable/expanded/
  drafts/submitState/errors/dismissedGroupId）；`AskUserModal.vue` 复用 QModal 与
  modalArbiter（审批优先），×/Esc/稍后回答同一 collapse，草稿按组与题保存；Composer
  与互动提交区共用 `sendBlockedReason`/`submitBlockedReason`，全局只有一个「回答问题」入口。
- **兼容边界**：旧 `board_waiting` 读取接口仍返回历史记录供展示，不迁移到 `question_groups`；旧 `board_wait_for_input` 仍注册为互动板工具，可继续写入旧等待记录，但两者都不属于当前推荐主提问路径，也不走统一问题状态、门禁和答案续作。板上普通聊天不再因存在旧等待记录而自动续作原提交；显式续作、统一提问的续作各自按其绑定处理。执行轮提问的 group.delivery 以 plan 记录并由活跃认领还原。
- **当前参与范围与授权边界**：现行提交参与以 `participation` 字段为依据；`hidden=true` 与遗留 `code`／`url` 卡仍强制排除，`participation` 缺失或不合法时才按其余旧数据规则推算，`hidden` 与旧勾选入口仍做兼容镜像写入。取消纳入只改变交付范围，不影响用户查看、编辑和保存；QIO 的提交轮读取以程序绑定的冻结快照为据，快照缺失须明确失败，不回退到当前板面。
- **当前授权检查不是撤销联动**：纳入不是任意修改授权，查看许可也不等于编辑许可。已确认意图的写卡工具核对有效授权快照、`allowed_actions` 与 `write_card_ids`：`_validate_scope` 在提案或更新时检查可见性，`_authorization_valid` 与 `_authorization_gate` 核对意图状态、旧授权及版本；`authorize_operation` 核动作范围并保幂等，`begin_operation` 写操作账本，`board_update_card`／`board_move_card` 的目标须在旧写范围内，并须满足 `check_expected_versions`／写事务 CAS 的对象版本约束。`_card_signature` 按 `models.card_participation` 的有效参与状态签名：正文等内容、有效参与状态等影响内容含义的变化可能使最终版本推进；单独改隐藏而有效参与状态未变时，最终保存后的版本可能不变（编辑函数中间主动加版本不等于最终权威版本一定增加，以保存前后签名比较为准）。期望版本不符时，`check_expected_versions`／`write_board_cas` 只拒绝该过期写入，保护内容不被旧操作覆盖；对象 CAS 不能替代授权撤回，版本未变不能推导权限仍有效，版本冲突也不是撤权。撤回写入授权和重新纳入后不得复用旧许可、恢复路径须重新核对等目标见 [互动板材料访问与任务授权](product/board-access-and-authorization.md)。
- **已知实现边界（静态核对，未改代码、未动态验证）**：取消纳入或隐藏本身未使旧写入授权自动失效；`recover_intent` 对暂停、失败或部分完成的意图仍可能在旧授权被判定有效时恢复 `approved` 并推进授权版本，未见因当前参与变化重新确认。因此上述产品目标尚未证明完整落地；这是静态部分控制差距，不表示已经没有授权检查，也不是已复现的越权事故。对象版本、授权版本、动作范围及冻结快照各自的作用仍保留，后续独立验证与开发登记见 [实现差距与后续事项](product/implementation-gaps.md)。取消纳入/隐藏不删除本人卡片和历史，历史归档保留也不再推导 QIO 可继续使用受限原始材料的当前许可，读时权限及源副本边界见 [历史材料与记忆边界](product/historical-materials-and-memory.md)。

> 标题兼容定位：此前标题「统一提问（ask_user）与待答门禁（2026-12-12）」的原 GitHub 自动锚点为 `#23-统一提问ask_user与待答门禁2026-12-12`，上述兼容锚点保留旧链接的定位目标；无编号锚点和现行标题见 §24。

## 互动板渲染层（第三阶段 B）

- 业务集合 `liveCards / renderedCards / displayCards / displayGroups / linkGeometry / selection / includedCardIds` 保持完整语义；`BoardRenderPlan` 只决定挂载与绘制，不截断总数、不写回业务字段。
- `frontend/src/interactive/render/viewportCulling.ts` 与 `spatialIndex.ts` 提供 160/260 CSS px 进入/离开预留、负坐标/超大对象/去重顺序的二维网格索引；`renderPlan.ts` 与 `useBoardRenderPlan.ts` 按 boardId 隔离 full/lite 滞回（0.45/0.55）与 pins。
- `BoardCanvas.vue` 只挂载 `fullCardIds` 的 BoardCard；组框按缓冲组集合挂载；连线由 `linkCulling.ts` 的曲线/标签裁剪过滤；锚点/尺寸把手只对缓冲/固定卡挂载。
- `cardLod.ts` 用屏幕字号连续计算文字细节；`cardVisualModel.ts`/`textTexture.ts` 从真实文字文档与成果卡 Markdown AST 生成排版纹理；`cardPainter.ts` 与 `BoardLiteLayer.vue` 用每板唯一共享 Canvas2D 绘制轻量卡的时间/位置/颜色/图片/选中态，不创建逐卡 Canvas/DOM。
- `thumbnailCache.ts` 与 `attachmentScheduler.ts` 提供有界字节预算缓存、引用计数租约、inflight 合并、visible 优先、切板 abort/丢弃迟到结果与 WebView2 fallback；首次原始附件传输不降低。
- `interactionPins.ts` 与 `boardViewState.ts` 保护编辑/输入法/拖拽/尺寸/菜单/预览/冲突/焦点等交互对象，并跨重挂载保留临时查看状态；不写正式板面、不排保存。

### 互动板共享图片资源（第四阶段 A1）

以下结构以已落地的 A1 稳定实现为准，不引入尚在对比的 A2 路线。

- **用途与共享范围**：`frontend/src/components/interactive/BoardCanvas.vue` 为每个板面创建并持有一个 `boardImageResourcePool.ts` 的内存资源池，与 `attachmentScheduler.ts` 同生命周期。原图显示/详情经 `attachmentPreview.ts` 和 `services/attachments.ts` 的 `fetchAttachmentImageSource` 共享完整原图 `Blob`；轻量渲染的缩略任务经调度器 `acquireSource` 向池借原图、解码成缩略图后立刻归还原图租约。资源在同板、同访问范围、同附件间复用；不跨板、不跨后端连接共享，也不按卡身份、尺寸、缩放、卡版本或普通编辑分桶。每个显示组件自己创建和撤销 Object URL，不为分发复制原图底层缓冲。
- **原图与缩略图职责分开**：`boardImageResourcePool.ts` 管完整原图及其版本有效性、读取并发和内存预算；`thumbnailCache.ts` 只存解码后的缩略位图，按实际位图字节预算和引用计数出租，不接管原图租约。调度器按显示宽度与设备像素比选档、可见任务优先、同任务键合并 inflight，完成后只保留解码后的缩略图；切板或资源失效会中止任务并丢弃迟到结果。缩略复用只减少后续同键的读取/解码，不能据此声称首次原图传输被消除。
- **读取与复用的并发**：同池同键的并发原图读取加入同一个 inflight 操作，每个消费者各有独立租约；消费者的字节上限仍单独检查。内容读取与原图校验各有界排队。最后一个消费者离开后先保留短暂交接窗口；期间有新消费者可复用已排定的任务，否则归零后取消底层请求，已取消的迟到读取不发布。
- **内容版本与校验**：服务端在授权和来源核对后用当下真实文件字节摘要，以及文件身份、大小、修改时间和生命周期事实生成不透明内容版本，完整 GET 响应通过 `X-QIO-Content-Version` 返回（仅受支持的位图，`api/server.py` 暴露给受信前端）。版本不采用登记的旧哈希或任意卡版本。只有带可信版本的已读原图才进入可复用缓存；缺失版本时可交给当前等待者一次但不缓存，也不能用于后续复用。`services/attachments.ts` 经同一授权路由的 `?verify=1&expected=<版本>` JSON 只确认内容与权限仍有效，不返回图片字节。非显式详情在短暂新鲜窗口内可直接复用；详情或显式重校验总是 verify。内容变化或版本不符使旧条目与旧租约失效并通知下游清除旧缩略图，再取新内容；校验或读取失败不得冒充已确认。
- **文件变化、隔离及释放**：显式删除、重定位/刷新、附件事件或内容变化使相应条目、待校验项、inflight 和现行租约失效；终态不可访问（拒绝、缺失、等待批准等）阻止自动重取直到显式重试。池实例随板面切换或卸载，先释放下游租约再释放池自身；后端 `services/backend.ts` 连接代次重置会广播失效并丢弃旧范围的资源、在途读取和迟到结果，在新访问范围到来时隔离。旧请求自身触发的权限拒绝与无关的连接重置分开处理，迟到结果不能覆盖或阻塞新范围。已发放的旧租约会被立即标记失效并通知，但实际释放仍由持有它的消费者完成；缓存淘汰不会强拆正在显示的资源。
- **Range 与完整 GET 的区别**：普通 Range GET（包括多段及 If-Range 不匹配后回退到 200 的情形）保留授权、来源核对与既有安全响应头，但直接由 `FileResponse` 提供：206、416 或多段结果及其 `Content-Range`、`ETag`、`Last-Modified` 等响应头沿用文件读取框架的行为，请求头带 Range 即不计算完整图片摘要、不捕获完整内存快照，也不返回 `X-QIO-Content-Version`。即使回退成完整 200 也不带此版本头，因此 Range 读取不能被当作可共享的原图版本确认。无 Range 的完整位图 GET 在同一次打开句柄的不可变快照上同时取摘要和返回字节，才绑定版本头并保留 `Accept-Ranges: bytes` 兼容头；`verify` JSON 无论是否带 Range 头都只回到同一授权后的版本确认路径。无法给出可信版本的完整 GET 仍可按兼容路径读取但不带版本头、不能成为可复用源。这是现状与限制；分辨率选型、临时实验阈值与未确认收益不写入本架构。
- 详细实测、限制与未完成项见 `docs/performance/phase3b.md` 与 `docs/performance/phase3b-data/`。
- 收尾修复（R1–R5）：`liteHitTest.ts` 以空间索引候选 + `pickLiteCard` 统一轻量卡命中；BoardCanvas 统一 pointerdown/dblclick 入口、`activation` 短期 pin、`RecentCardActivation` 与工具栏 owner 完整挂载；折叠卡命中按 60px 折叠行。`boardViewState` 分桶 + `useReadingScrollPosition` 恢复正文/阅读展开/预览内层滚动位置，跨板身份隔离。`cardVisualModel`/`cardPainter` 以 header/body/footer 分区成对 save/restore 绘制，修复标题裁剪。`stableCardIndex`/`transientGeometry` 分离稳定几何与手势覆盖，`liveCardById` 等稳定索引替代逐帧全板 Map，`visualCache` 有界按成本 LRU。详见 `docs/performance/phase3b-closeout.md`。

## 25. 第三阶段 C 分段正式回答、增量 SSE 与长回复渲染（2026-12-27；R1–R5 / 最终精简修订）

本节是当前实现契约的精简架构说明；历史测量与验收边界见 [phase3c.md](performance/phase3c.md)、[phase3c-contract.md](performance/phase3c-contract.md) 与 [final-optimization.md](performance/final-optimization.md)。它只说明**当前生效机制**，不把历史实验、A2 或未采用路线写成能力。

### 25.1 分段正式回答

- **正式声明与任务继续**：`[[QIO:ANSWER]]` 只授予所跟随后续正文的正式交付身份，不把整轮判成结束；正式正文交付后仍可按真实权限调用普通工具、话题工具、`ask_user` 或审批。工具完成后依据真实结果继续回答。已正式交付的正文不可因之后工具调用、提问、审批、停止或恢复而消失。
- **字段与状态**：新正式段带 `protocol_version=2`、`segment_id`（与 `delta_id` 同级稳定身份）、`answer_id`、`sequence`（1 开始）、`topic_id`、`delivery_epoch`；`tool_call_ids` 可记录产生该段的工具，可在封存后补齐。段状态为 `streaming | sealed | complete | stopped | interrupted | failed`（业务暂停由独立状态记录；段生命周期与逻辑回答业务状态不混用）。一个逻辑回答由有序段组成，段之间用 `join_answer_segments` 保留段内原文、以恰好一个空行连接。
- **声明驱动与工具信号**：判定仍按 `core/loop.py` 的 `_AssistantStream` 增量前缀解析，声明本身不展示；`interim=true` 是过程旁白，`interim=false` 才是正式段。真实工具信号先到时冻结当前正文范围并禁止迟到首次逐段授权。`DECISION_OPEN` 正常聊天只对有真实授权且身份完整的正式段交付，不为整轮全局设 `ANSWERABLE`；等待确认、执行、上下文准备、可恢复失败不因旧 `delivery_authorized` 新开或追加正文，但已有段可原位 final 收尾校准。
- **逻辑回答、执行轮与消息**：`TurnResult.answers` 每个逻辑回答记录 `answer_id/topic_id/delivery_epoch/status/content/segments`，`TurnResult.segments` 是交付段扁平列表；`final_answer_id` 是最后交付段身份，`final_delivery_status` 是 `complete|stopped|interrupted|failed|paused`。一次轮次可有多个逻辑回答（如批准换题续作），每个逻辑回答的已交付段最终合并为**一条**正式 `assistant` 消息和一份合并正文，下一轮模型历史仍读单条合并正文、不重复注入各段或工具日志。
- **持久化与异常恢复**：`answer_segments` 按逻辑回答暂存轻量行（迁移 95/96，见 §9）。`save_normal_answer` 事务内在 `messages.raw.answer_segments` 保留 `protocol_version/answer_id/topic_id/delivery_epoch/delivery_status` 与各段 `segment_id/delta_id/answer_id/sequence/topic_id/status/delivery_epoch/tool_call_ids/start_offset/end_offset`；只保留最终合并正文上的精确 Python str 半开区间，不复制各段正文、工具参数或详细结果，不重复记忆。旧消息无该元数据时按单段 legacy 读取。`read_answer_segments` 优先从正式消息按区间精确还原，避免按换行猜分界；暂存行 `answered` 只是生命周期并清正文，不等于业务 `complete`。取消/失败/异常保留已交付段并记真实状态；显式恢复收件箱/`retry-answer` 只补存已交付暂存，不调模型、不重跑工具，不把未完成当 `complete`。硬进程崩溃最多丢失最后一次约 1.2 秒节流暂存窗口内的未暂存增长，不保证逐字零丢失。
- **最终代码精简**：最终分支删除无消费者的状态、重复等价封装、无调用辅助与静态不可达读取分支（如 `_formalDeliveryScopes`/`afterEpoch`、`merge_raw_answer_metadata`、重复 `read_answer_segments` 分支、互动板只写不读的绘制状态/空判断），并把暂存节流的空/时间判断前移到完整快照构造之前；保留的恢复、会话、权限、图片租约与旧协议边界不可因“精简”而恢复或删除（见 `docs/performance/final-optimization.md` §2/§7）。这些删除由调用方核对与定向回归保护，不是新的性能测量。

### 25.2 增量 SSE 与完整快照

- **两种协议并存**：总线和历史事件保存的始终是权威的完整累计快照。只有显式 `/api/events?assistant_stream=v2` opt-in 连接才由 `api/bus.py` 的 `_AssistantStreamEncoder` 在订阅者取到事件之后、SSE 格式化之前，把符合严格前缀增长的新正式流式事件编码为 `mode=append`，带 `append` 新后缀和 `base_seq`（上次已发 seq），省略 `content`；总线和旧连接载荷不被修改。未 opt-in、任何旧客户端或旧生产端仍收旧累计快照（没有 `mode/append` 转换；额外身份字段可忽略）。
- **身份与字段**：正式段的稳定范围为 `(turn_id, delta_id/segment_id, answer_id, topic_id, delivery_epoch, role/interim)`；事件仍带 `seq`、`streaming`、`delta_id`、`call_ids` 等旧字段，v2 额外带 `protocol_version`、`segment_id`、`answer_id`、`topic_id`、`delivery_epoch`。编码器仅在 `protocol_version=2`、`interim=false`、`streaming=true`、同身份 predecessor 存在、`seq` 严格大于上次、且新正文以上次实际发出内容为**严格前缀**时 append；首次、重连、RESYNC/溢出、`streaming=false` final、校准、被替换正文、非前缀（脱敏 holdback 等）、interim 或角色/身份变化均为快照。每连接状态有界（活动身份 64），`TURN_END` 清理对应状态。
- **前端合并、序号和迟到隔离**：`frontend` 只在相同身份、非 interim、`event.base_seq === 当前 assistantSeq`、seq 前进且没有 gap 时拼接 `append`；收到 `force seq`/final 的校准规则在 `session.ts::assistantSnapshotSeqAccepted` 与普通快照共用：缺省 seq 或尚未收到 seq 时放行，低 seq 拒绝，同 seq 仅 final 校准放行，更高 seq 放行。重复/低序 append 幂等忽略；`base_seq`、身份或角色不匹配时不拼接并标 `assistantStreamGap`，保留最后可信正文，等待权威快照；最终快照可替换并清除 gap。旧协议无 v2 身份时保持旧 `deliver` 行为。
- **迟到、乱序与话题**：`stores/session.ts` 的 `resolveFormalSegmentDelivery` 按当前轮、当前话题阶段、已有 scope 与 turn/answer/topic/delivery_epoch 授权校验；批准换题后旧答案留旧话题并在目标话题使用新 `answer_id`/`delivery_epoch`，旧代次、错话题/错回答、缺完整身份的 v2 孤立正文不能新建或追加，只能对既有原段做同身份收尾校准。`TURN_END.answers` 是逐段权威：缺失的合法正式段按 turn/answer/segment/sequence/工具归属恢复，保序幂等，不跨轮/错题、不把过程说明提升为正式；旧生产端无 `answers` 时仍以 `final_content` 校准旧回答。断线重连/历史恢复读服务端权威快照、持久化消息/分段或恢复收件箱，不依靠丢失的传输帧猜全量。
- **保留累计快照的原因**：新连接/重连/校准和非前缀内容必须重新得到权威全文才能重建，历史与旧客户端也依赖累计正文；增量只减少同一连接上的重复传输，不能取代快照作为兼容与恢复手段。

### 25.3 长回复渲染与最终校准

- `MarkdownContent.vue` 对非 reveal 的流式正式段合并解析：`MARKDOWN_STREAM_INTERVAL_MS=80`、最长等待 `240ms`；第一处可见内容与结束/reveal 边界立即解析，期间定时器每拍只解析当时最新原文，不逐帧重复处理完整长文本；卸载/停流清理定时器并丢弃过期 job。只用于流式增长合并，不改视觉、排版或安全过滤；非流式与历史记录走既有同步渲染，最终权威快照/`TURN_END.answers` 校准后与历史显示一致。
- `MessageItem.vue` 只在确实流式增长的非过程正式段启用流式渲染；已增量增长的正式段设置 `reveal=false`，不叠加打字机。未完成 Markdown 由既有渲染管线处理，结束立即 flush 并保证最终 HTML 完整；不把中间不完整片段当最终正文，不因工具/审批/暂停删除已交付段。具体组件行为由 `p3c_markdown_schedule.test.ts`、`p3c_assistant_merge.test.ts`、`p3c_delivery_scope.test.ts` 与 `p3c_events_protocol.test.ts` 保护。

### 25.4 提问、审批与话题切换协作

- `ask_user` 是现行统一主路径：成功批量只执行提问工具、本轮暂停待答，收起/稍后仍是待答、拒答是拒答、只有正式整组提交才保存并触发续作；已交付正文在暂停前保留，不撤回、不删除，计划档的未交付调用正文仍按原抑制规则。旧 `board_wait_for_input` 仅为历史兼容，不建立统一待答组/门禁或答案续作。
- 工具扩权/授权范围不扩大；已交付正文后的工具、审批、上下文准备与恢复均受真实权限和阶段门限制，不因已交付就默认允许后续写入或跨话题携带旧上下文。批准换题后的新逻辑回答目标上下文仅由目标话题 system + 原请求重建，不复制旧话题历史或附件；失败时保留旧话题已交付事实并报告目标上下文准备失败。跨话题迟到的旧段不得进入新话题；拒绝换题则同一 answer/epoch 继续合法分段。
- 最终优化的等价清理不改变上述状态机、旧协议、权限、数据兼容或视觉交互；没有新增产品设计、性能优化或 UI 改版。


