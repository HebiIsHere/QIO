# QIO 0.3.8 第一阶段收尾修复与复验报告（2026-12-14）

本文对应独立验收 README（`QIO_Phase1_Closeout_Handoff.zip`）指出的五项缺口，只处理第一阶段收尾，
不启动第二阶段、不合入 main、不发布、不改版本号。所有数字来自本机隔离副本、临时数据库、合成数据和本地假模型；
没有读取或修改用户真实数据。**区分两种比较**：S→T 判断本轮修复效果；B→T 判断第一阶段累计效果。

## 0. 结论（交付时以最终实测与 CI 为准）

- **P1-1（待答通知服务端丢失）**：已修复。S 上新增 waiting / 已 answered 两类丢失均 0 次补读、状态错误；
  T 上各 1 次、状态正确；12 个丢失场景全部符合通过标准。
- **P1-2（Windows 流式边界 CI 失败）**：判定为**测试时序问题**，只改测试；用真实 append 完成信号替代固定 sleep，
  字节边界断言保留。本机未复现 CI 红，最终以唯一一次 CI 的 Windows job 为准。
- **P2-1（单话题 10,000 片段批量指纹退化）**：已修复。S 批量入口 11.869 ms → T 3.430 ms（−71.1%），
  恢复并快于 B（4.760 ms，−27.9%）；结果逐字段相同；多话题仍为 3 条 SQL。
- **P2-2（测量工具与分组画布实测）**：工具已修到从干净副本可复跑、破坏性操作有安全验证；
  画布 B/T 测量见 §5（本轮实际完成的场景与轮数如实列出）。
- **P2-3（真实操作流程）**：可复跑 e2e 驱动已提交；在 S 上 32/32 PASS（M4 成果卡、R1 失败轮重试、
  R2 已保存答案但续作未启动），T 上的复跑见 §6。
- 能否合入、能否开始第二阶段：见文末「交付判断」。

## 1. SHA 与提交

| 记号 | 说明 | 完整 SHA |
|---|---|---|
| S | 开工核实的远端分支尖端（=H） | `f10ea8b231dfa7f0485ac0c6d0d5ff4a47b68cc8` |
| T | 本轮集成与测量候选 | `ced392506844faa039c879c328e9ff3cd1c23076` |
| F | 最终待推送提交（T + 报告/状态/测量结果） | 见推送后远端 `perf/qio-038-phase1` |
| B | 第一阶段性能起点 | `a38594138cf043bfa043b7a9300ef6060af8fc84` |
| C | 第一阶段原测量候选 | `b4915067b399947e74caa710fd159f1f05aca1ed` |

T 相对 S 的产品代码只有 3 个文件：`backend/src/agent/graph/topics.py`、`frontend/src/stores/events.ts`、
`frontend/src/stores/restore.ts`；其余为新增测试、测量工具与 e2e 驱动（无产品行为影响）。
子智能体与提交对应：

| 子智能体 | 工作 | 分支 / 提交（HEAD） |
|---|---|---|
| 1 | P1-1 待答恢复 + 服务端事件总线复现 | `perf/qio-038-phase1-c1`：`70fa6b51`（后端测试）、`96e4637a`（spec/探针）、`2313df4d`（修复） |
| 2 | P1-2 Windows 流式边界 | `perf/qio-038-phase1-c2`：`21139507`（只改测试） |
| 3 | P2-1 单话题长历史 | `perf/qio-038-phase1-c3`：`a4297979`（实现）、`37793560`（测试） |
| 4 | P2-2 测量工具 | `perf/qio-038-phase1-c4`：`1dfc4268`、`638b2546`、`0293ba1d`、`97c8d7a5`、`cc7e93d1` |
| 5 | P2-3 真实流程 e2e | `perf/qio-038-phase1-c5`：`0751d5d0`、`6ec9f707` |
| 6 | 独立验证（只读） | 证据：`_qio038-closeout-verify/REPORT.md`（仓库外） |

## 2. P1-1 连接未断开时服务端丢失待答通知

**根因**：后端 `EventBus` 关键事件溢出/重放游标过期时只发 `RESYNC` 并清空失真区间，被丢弃的
`QUESTIONS_CHANGED` 客户端永远收不到；前端只有「恢复期间真的收到 `QUESTIONS_CHANGED`」才置补读标记，
运行快照又不含待答状态，于是事件流仍在、连接未断的场景下不补读。

**修复**（`events.ts` / `restore.ts`，`2313df4d`）：
- `route()` 收到服务端 `RESYNC` 时记一次丢失信号（序号 + 读取开始序号基线），经 `RestoreOptions.questionsNeedCheck`
  显式传给恢复入口；不靠 `reason === "resync"` 字符串（启动/手动入口同名）。
- `restoreRuntimeState` 首次进入初始化本次核对标记；已有恢复在跑时**提前返回前逻辑或合并**并保留 `_resyncAgain`；
  标记跨 `runRestore` 的 do/while 轮次保留。有效快照采用 + 按序重放完成后判断：
  重放已覆盖最近一次丢失 → 复用；最近一次丢失之后已有读取开始（按 `questionsReadSeq` 读取开始顺序，不用墙钟）
  → 复用；否则补读一次。`replay_cursor_expired` 的丢失发生在断线期间，基线取连接建立时的读取序号。
- 保留 500 条恢复缓冲淘汰补读、`refreshInFlight/refreshAgain` 串行语义、失败/旧实例/旧代次保护；
  不恢复 App 的 300 条展示列表扫描 watcher；不轮询。

**后端真实复现**（`tests/test_events_overflow_resync.py`，真实 `EventBus` + 真实 `stream()`）：
queue_limit=1 与默认 256 × waiting/answered 四种组合都只收到 `RESYNC(subscriber_backlog_overflow)`，
失真区间不再送达、缓冲清空；`replay_cursor_expired` 只发 RESYNC、不补残缺历史。8 例通过。

**S/T 测量**（真实 App + Pinia + events/questions/restore，只替换 SSE/HTTP；每场景 5 次）：

| 场景 | S 新增 pending GET | T 新增 pending GET | S 结果 | T 结果 |
|---|---:|---:|---|---|
| 服务端新增 waiting，仅 RESYNC | 0 | **1** | 不显示新问题、未受限 | 新组可见、受限 |
| 旧组已 answered，仅 RESYNC | 0 | **1** | 旧组仍显示、继续受限 | 旧组消失、恢复发送 |
| 同步期间有一次有效问题重放 | 1 | 1 | 一致 | 一致 |
| 前端 500 条缓冲淘汰问题通知 | 1 | 1 | 一致 | 一致 |
| 相同丢失在恢复中重复通知 | 0 | **1** | 不补读 | 一次 |
| 重连 + replay_cursor_expired 重叠 | 1 | 1 | 复用重连读取 | 复用 |
| 重放后再次丢失 | 1 | **2** | 少一次 | 两次丢失各覆盖一次 |
| 补读失败后重试 | 1 | **2** | 少一次 | 失败后下一次真实变化恢复 |
| 早于丢失的在飞读取不算覆盖 | 1 | **2** | 旧结果覆盖新状态 | 旧结果不覆盖 |
| 同组收起与草稿保留 | 0 | **1** | 未核对 | 不自行弹开、草稿保留 |
| 手动同步 / 失败恢复（不误触发） | 0 | 0 | 一致 | 一致 |

- S 上随包 spec：**2 failed | 1 passed**（随包三项）；扩展后的 spec：**7 failed | 5 passed**；
  T 上同一 spec：**12 passed**。最大 pending 并发全部 ≤1。
- 原 11 组探针 S/T 增量完全相同（1,1,0,2,1,1,1,2,0,2,1），无回归。
- 定向回归：前端 15 文件 117 项、后端 7 文件 73 项通过；`npx vue-tsc --noEmit` exit 0。

## 3. P1-2 Windows 流式输出边界失败（CI #475）

**结论：测试时序问题，不是实现缺陷；只改测试**（`21139507`）。
- 失败用例在 `create_task` 后固定 `sleep(0.25)` 再要求 `.spill` 已存在。`AgentLoop._await_stream` 用
  `_pump` 任务把 adapter 流抽干进无界队列，pump 可先跑到 provider hold，而消费侧
  `AnswerBuffer.append` 还没开始（本机实测领先中位 25.1 ms）。CI Windows 用 `-n 4` 全量 +
  Defender/冷线程池时，250 ms 可能还没轮到这次追加，于是「262,145 字节本应落盘」误红。
- 修复：`_SecondAppendGate` 包装**真实** `AnswerBuffer.append`，第二块追加完成（含 write+flush）后置位
  Event；阈值前/等号/阈值后三组同一信号；有界等待 10 s，任务提前结束/超时带诊断失败；字节上限仍 `256*1024`，
  ASCII 262143/262144/262145、中文按 UTF-8 字节，所有内容/事件/清理断言保留。同类脆弱的
  `test_undeclared_memory_limit_is_measured_in_utf8_bytes` 一并改用同一信号。
- 新增 `test_spill_boundary_wait_does_not_depend_on_the_clock`：把第二块 append 人为拖 400 ms，
  证明旧 250 ms 固定等待会红、新信号不会提前执行。
- 本机 Windows（Python 3.11.16 / 3.12.10、锁文件依赖）修改前后目标用例均通过，**未复现 CI 红**；
  修改后 `test_streaming_deltas.py` 全文件 97 项通过（3.11、3.12、`-n 4` 均通过），相邻落盘 17 项通过，
  24 路 CPU 饱和下目标用例 5/5 通过。Windows 最终结论以唯一一次 CI 的 Windows job 为准。

## 4. P2-1 单话题 10,000 片段批量指纹

**根因**：多话题路径对**整张 fragments 表**做 `ROW_NUMBER()` 分区排名再 JOIN；只有 1 个话题时也走这条，
10,000 片段库上比 B 的逐话题实现更慢（本机 B 4.760 ms、S 11.869 ms）。

**修复**（`a4297979`）：一次 `list_topics()` 后三分支——空库 1 条 SQL；多话题保持原
`_ACTIVITY_BY_TOPIC_SQL + _RANKED_FRAGMENTS_SQL`（3 条）；恰好 1 个话题用
`_SINGLE_TOPIC_RECENT_FRAGMENTS_SQL`（限 topic_id 的有序 `LIMIT` 最近 N 条已关闭片段 +
一次 `LEFT JOIN memory_index`，参数绑定、不 JOIN 后 LIMIT），复用已读 Node 与
`_fragments_from_ranked_rows()/_assemble()`，活动时间复用 `_last_activity()`（含开放片段）。
单话题批量入口 2/3 条 SQL；直接入口 `fingerprint()` 未改；不改迁移 91/92、不叠索引。

**正式测量**（本机，B/S/T 交替顺序 BST/STB/TBS，每版 3 个独立库 × 预热后 7 次 = 每版每入口 21 样本；
1 话题 × 10,000 已关闭片段 × 每片段 1 条索引）：

| 入口 | B 中位 ms | S 中位 ms | T 中位 ms | S→T | B→T |
|---|---:|---:|---:|---:|---:|
| `list_with_fingerprints()` | 4.760 | 11.869 | **3.430** | **−71.1%** | −27.9% |
| `fingerprint("t")` | 4.359 | 3.578 | 3.437 | −3.9% | −21.2% |

- 三批逐批中位数：批量 B 5.500/4.703/4.098、S 11.279/12.340/11.898、T 3.430/3.719/3.200；
  T 在每一批都最低。结果载荷三版逐字段相同（SHA-256 相同）。
- 查询计划：S 为 `CO-ROUTINE ranked … SCAN fragments … TEMP B-TREE`；T 为
  `SEARCH fragments USING INDEX idx_fragments_topic (topic_id=?) … USE TEMP B-TREE FOR ORDER BY` +
  `SEARCH memory_index USING INDEX idx_memory_index_fragment … LEFT-JOIN`；SQL 3 条。
- 等价性：recent_n −1/0/1/3/5/7/超总数、同时间截断、多索引、缺索引、空关键词、开放片段、空话题、
  结束话题 meta、摘要截取、同频排序、编辑后立即重查均与 golden/B/S 一致（49 项测试）；多话题仍是 3 条 SQL。
- 多话题探针（`QIO_Phase1_Probe.py`，10/100/500/1000，repeat 7，S/T 均 `--compare B`）：24/24 摘要相同，
  多话题 SQL 3/3/2 不变；1,000 话题 S→T 见 §7 表。

## 5. P2-2 测量工具与分组画布

工具修复（`c4`，只改 `docs/performance/tools/`）：
- `canvas/prepare.mjs`：显式复制 `index.html/vite.config.mjs/src`（不再复制不存在的 template）、
  独占创建目标目录且拒绝覆盖/删除调用者目录、`--name` 单层校验、`--expect-sha`、junction 解析校验；
- `driver/run-canvas.mjs/run-probe.mjs`：`--target-dir/--out-dir` 统一、真实浏览器输入
  （CDP mouse/key）、视口内可操作点 + `elementFromPoint` 命中+归属校验、卡/组位移/缩放/多选效果断言、
  每阶段记录实际步数；缺文件/SHA 不符/挂载超时/控制台 error/交互 skipped/样本不足都显式失败；
  缺失值写 null 不写 0；
- `driver/run-questions.mjs`：删除 `git reset --hard`；要求可验证的 `--from-ref` 或显式来源；
  先检查三个探针文件可读；默认一次性隔离副本、独占创建、记录路径与哈希、try/finally 只清自身创建且未改动的文件；
  vitest 非零/信号终止/输出无法解析都失败；
- `compare.mjs/README/.gitignore`：参数与文档一致、缺输入失败、`--allow-missing` 显式、测量产物忽略。
- 安全验证：临时测试仓库中「已暂存/未暂存/未跟踪/同名文件」15 个场景，成功/缺引用/复制中断/子进程失败/
  解析异常后 HEAD、索引树、status、工作区全量哈希不变；同名文件保留。
- 画布坐标修正：`canvas/src/main.ts::findGroupTarget()` 不再只判矩形相交，改为取视口内可操作内部点、
  整条路径可达并用 `elementFromPoint` 核对；真实输入（非页面合成事件）。

**正式画布测量**（真实 BoardCanvas + Pinia 生产构建，headless Edge 159，1600×900、DPR 1，
四场景均 1 预热 + 5 正式轮（warmup 单独记录，有效轮为 5）。
B/T 使用同一工具、同一夹具、同一步数 `--steps 0.1`，串行先 B 后 T）：

**说明（累计效果而非本轮收益）**：S 与 T 的画布产品代码/依赖完全相同（差异清单：S..T 只改 topics.py/events.ts/restore.ts + 测试/工具），
因此本表只做 **B→T** 的第一阶段累计对照，S→T 不做重复构建。B 是第一阶段性能起点；T 的 BoardCanvas/BoardCard 与 C 相同。

- 环境：Windows 10.0.26200 x64 / Intel Core Ultra 9 285H / 31.5GB；Node v24.11.1；Edge 159.0.4402.55 headless=new；
  1600×900、DPR=1；四场景均 1 预热 + 5 正式轮；B 与 T 使用同一工具、同一夹具、同一 `--steps 0.1`（实际步数与位移记录在
  `environment*.json`/每轮结果）；串行先 B 后 T，测量期间无其它重负载任务（后台系统服务除外，CPU Load 36%-60%）。
- 输入全部走真实浏览器鼠标/键盘（CDP Input），起终点都在视口内，并用 `elementFromPoint` 核对命中卡片/组头；
  每阶段断言卡/组位置、缩放值、框选成员、多选位移实际改变；缺失值写 null 不写 0。
- 交互断言（四档 × B/T 共 40 个正式轮全部通过）：拖卡 `moved=expected=domMoved=(−140,−80)`；
  拖组 30 个有组轮次 `membersFollow=true`、`domMoved=moved=(72,−60)`（请求 `(140,−60)`，dx 被视口
  右边界截断，`directionMatchesRequested=true`）；缩放 `maxScale=1.71601 > 起始 1.0`（`after` 回到 1.0，
  峰值看 `maxScale`）；框选先选 14/29 张（1000/200 为 14 张）、`selectedDom=1`，多选拖动按产品语义
  收敛为被按下的卡（`directionMatchesRequested=false`，`semantics=free-move/group-reorder`，原始记录
  note 已说明），这是产品行为，不判为测量失败。逐轮字段见 `recompute-canvas.md` 的 Interaction field detail。

**口径（2026-12-14 纠正）**：本表把三个字段分开列——`wallMs` 是整轮实际经过时间
（`rounds[].wallMs`），`roundTaskMs` 是浏览器任务执行时间（`rounds[].metrics.round.taskMs`），
`roundScriptMs` 是浏览器脚本执行时间（`rounds[].metrics.round.scriptMs`）。上一版把 `roundTaskMs`
写成“整轮墙钟”，并据此给出 −78.3% / −89.5%；该标签是错的，那两个数只是任务执行时间，
真正的整轮实际经过时间降幅是 −68.53% / −87.25%。三行都可查 `recompute-canvas.md` 的原始轮次复算。
降幅统一按 `(B−T)/B×100%` 从未舍入中位数计算；慢帧比例用**百分点（pp）**，不写成百分比。

| 场景/指标（中位） | B | T | 变化（(B−T)/B，未舍入） |
|---|---:|---:|---:|
| **s1000x0（1000 卡/0 组）** | | | |
| 首屏稳定 ms | 864.8 | 813.9 | −5.89% |
| 首屏 render 同步 ms | 640.1 | 605.0 | −5.48% |
| 整轮实际经过时间 wallMs | 9185 | 9093 | −1.00% |
| 浏览器任务执行时间 roundTaskMs | 8015.031 | 7937.849 | −0.96% |
| 浏览器脚本执行时间 roundScriptMs | 393.418 | 346.0 | −12.05% |
| 拖卡脚本 ms | 175.5 | 149.7 | −14.70% |
| 框选脚本 ms | 197.1 | 178.7 | −9.35% |
| 帧间隔 P95 ms | 408.3 | 400.0 | −2.03% |
| >33.3ms 慢帧比例 | 16.0% | 16.0% | 0 pp |
| **s250x50（250 卡/50 组）** | | | |
| 首屏稳定 ms | 615.6 | 264.5 | **−57.03%** |
| 首屏 render 同步 ms | 365.4 | 188.0 | **−48.55%** |
| 整轮实际经过时间 wallMs | 13236 | 4165 | **−68.53%** |
| 浏览器任务执行时间 roundTaskMs | 11917.407 | 2584.188 | **−78.32%** |
| 浏览器脚本执行时间 roundScriptMs | 147.918 | 139.046 | −6.00% |
| 拖卡脚本 ms | 57.1 | 51.3 | −10.12% |
| 拖组脚本 ms | 34.1 | 28.8 | −15.49% |
| 框选脚本 ms | 49.7 | 40.2 | −19.20% |
| 帧间隔 P95 ms | 466.6 | 83.3 | **−82.15%** |
| >33.3ms 慢帧比例（全程） | 16.0% | 11.0% | −5.0 pp |
| **s500x100（500 卡/100 组）** | | | |
| 首屏稳定 ms | 3273.1 | 620.3 | **−81.05%** |
| 首屏 render 同步 ms | 1806.0 | 441.5 | **−75.55%** |
| 整轮实际经过时间 wallMs | 79325 | 10110 | **−87.25%** |
| 浏览器任务执行时间 roundTaskMs | 78061.382 | 8202.689 | **−89.49%** |
| 浏览器脚本执行时间 roundScriptMs | 332.043 | 333.941 | +0.57%（噪声） |
| 拖组脚本 ms | 85.4 | 68.6 | −19.69% |
| 帧间隔 P95 ms | 3266.7 | 351.3 | **−89.25%** |
| >33.3ms 慢帧比例（全程） | 16.0% | 19.0% | +3.0 pp（更差） |
| long task 合计 ms | 77613 | 7193 | **−90.73%** |
| **s1000x200（1000 卡/200 组）** | | | |
| 首屏稳定 ms | 25094.4 | 1154.7 | **−95.40%** |
| 整轮实际经过时间 wallMs | 663282 | 17127 | **−97.42%** |
| 浏览器任务执行时间 roundTaskMs | 662191.493 | 15941.793 | **−97.59%** |
| 浏览器脚本执行时间 roundScriptMs | 656.275 | 588.389 | −10.34% |
| 帧间隔 P95 ms | 26676.3 | 708.3 | **−97.34%** |
| 最大帧间隔 ms | 28541.6 | 1149.9 | **−95.97%** |
| >33.3ms 慢帧比例（全程） | 22.64% | 16.94% | −5.70 pp |
| long task 合计 ms | 661353 | 15228 | **−97.70%** |
| heapUsedMB（采样不稳定） | 124.233 | 443.457 | 不作结论 |
| nodes（采样不稳定） | 65683 | 131325 | 不作结论 |

- **结论（诚实口径）**：删除逐卡 `groups.filter(... groupIdOf ...)` 后，**分组越多收益越大**：
  B 的该项对每张卡每个组条目都调用一次 `groupIdOf`（内部再扫描 groups），复杂度约 O(卡 × 组²)。
  0 组场景几乎没有整轮/任务收益（wallMs −1.00%、roundTaskMs −0.96%，只有 roundScriptMs −12.05%）；
  250/50 与 500/100 的 wallMs 分别为 −68.53%/−87.25%，roundTaskMs 为 −78.32%/−89.49%。
  `roundScriptMs` 只在 250/50 降 −6.00%，在 500/100 反而 +0.57%（噪声），说明收益主要来自更少的
  任务执行/长任务，不是脚本 CPU 时间的线性下降。wallMs 与 roundTaskMs 的降幅本来就不会相等
  （前者还含等待、截图与驱动开销），不能把一个当作另一个引用。这修正了上一轮「画布收益只有约 7%」的
  结论——上一轮只测了 0 组场景。1000/200 本轮已完成 B/T 各 1 预热 + 5 正式轮：B 中位单轮 wallMs 663282 ms
  （约 663 s，headless Edge 无头路径下已接近不可用；按 headless 软件渲染口径引用，环境 WebGL 记录为
  ANGLE/Intel Arc D3D11，非桌面壳），T 17127 ms（−97.42%）；roundTaskMs 662191.493 → 15941.793
  （−97.59%）。这是第一阶段 B→T 累计收益，不是本轮 P1 修复的功劳（S/T 画布代码相同）；帧统计同向
  改善（P95 −97.34%、慢帧 −5.70 pp），但 T 慢帧仍 16.94%，不据此宣称帧率或桌面体验改善。
- **不宣称的项**：
  - 内存/DOM 节点采样局限：s500x100 的 B 38.7 vs T 159.0 MB、35,374 vs 70,711 节点，同场景同夹具
    不应有 2 倍节点差；s1000x200 的 T 中位 heap 443.457 MB（样本 73.233–454.478）、131,325 节点
    （65,669–196,149），B 124.233 MB/65,683 节点，方向相反且跨度大。两处都按采样时机/页面状态
    差异处理，**不作为结论**（原始值保留，见 `recompute-canvas.md` 与 raw），不是本轮改动收益。
  - 慢帧比例不是单调改善：s500x100 由 16.0% 升到 19.0%（+3.0 pp，更差），与 wallMs、roundTaskMs、
    P95 的下降方向相反；s1000x0 为 16.0%→16.0%（0 pp），s250x50 为 16.0%→11.0%（−5.0 pp），
    s1000x200 为 22.64%→16.94%（−5.70 pp）但 T 仍 16.94%。因此**不能仅凭耗时缩短宣称帧率或
    桌面体验改善**；本报告没有 Windows 桌面/安装版（Tauri WebView2）证据，只有 headless Edge。
  - **s1000x200 历史尝试**：旧记录只有 B 的 2 个正式轮（wallMs 657212/668131 ms，roundTaskMs
    656208.610/667279.428 ms；SHA a3859413、环境与正式 B 相同），已被本轮 B/T 各 5 轮正式数据取代；
    不作为中位数或对照样本，保留在 `docs/performance/closeout-data/canvas-attempt-s1000x200-B.json`。
- 模板计数（上一轮独立探针、与本轮 T 结构相同）：B 在 1000 卡/0 组为每渲染 1000 个逐卡候选数组、0 次成员查找；
  250/50 为每渲染 250 个数组 + 12,500 次成员查找；T/C 为 0/0（残余少量调用为合法几何/选择重算，与卡数无关）。
- 原始数据与复算：`docs/performance/closeout-data/canvas/`（B/T summary、三档 `environment.json`、
  `raw-*.json.gz`、1000/200 的 `summary-s1000x200.json`/`environment-s1000x200.json`、
  `compare.md`/`compare-canvas.csv`/`compare-backend.csv`、`recompute-canvas.md/.csv/.json`、
  `canvas-check.txt`、旧尝试、关键截图）。`canvas/{b,t}/summary.json` 是两次运行的派生合并，
  单次运行原始产物以 `summary-s*.json`/`raw-*.json.gz`/`environment*.json` 为准。

## 6. P2-3 真实操作流程（M4 / R1 / R2）

可复跑驱动已提交到 `docs/performance/tools/e2e/`（`run_e2e.py`、`flow.mjs`、`lib/`、`make_report.py`）。
- 旧驱动在 S 上复现了上一轮的 M4 判失败与 R1 超时：M4 的 `stateGets` 计数窗口取在补读完成之前（旧日志实际在
  `board_changed v11` 后 214/394/872 ms 各有 `/state` 200），R1 用错了重试入口选择器；截图里入口均存在。
- 新驱动在点击提交答案**之前**注册 request/response/SSE/navigation 监听，按 boardId/submissionId/turnId/
  目标卡 ID/版本关联，请求开始与响应完成分开记录；真实验证：
  - **M4**：`POST /answers` 200、continuation 已开始；`board_changed` 版本与板面 seq 一致；
    自动补读 `/state` 在点击回答后 830 ms、事件后 123 ms 才开始，响应 +16 ms 完成，seq=9；
    `kind=reply` 卡 1 张、DOM 按 `data-card-id` 命中同正文 1 张；`navigation 1→1`、`timeOrigin` 不变
    （无刷新/无导航）；草稿、分组、连线、相关对话入口保留；发送与板面提交恢复；1440×900 与 960×640 无横向溢出。
  - **R1**（续作真实 500 失败）：按失败 turnId 定位到真实可见消息区的 TurnProcess，重试按钮唯一/可见/命中自身/未禁用；
    点击后恰好 1 个 `POST /api/turns`，`retry_of_turn_id=`失败轮，message 与服务器原程序消息逐字一致，
    **0 个 /answers、0 个 /continuation**；新轮 completed、成功正文可见；answers 与 `answer_request_id` 前后不变；
    成果卡仍 1 张；门禁恢复；无内部指令气泡。
  - **R2**（答案已保存但续作未启动）：真实注入 `turns.reserve` 失败构造 `turn_unavailable/retryable`；
    弹窗 `ask-user-saved`+`ask-user-retry` 唯一/可见/可点；点击后恰好 1 个 `POST /continuation`，
    requestId 与 /answers 的不同、**未再 POST /answers**；新轮 completed、门禁恢复、answers 不变。
- 在 S（h=f10ea8b2 内容）上 `run_e2e.py all`：**32/32 PASS，0 失败**（提交后复跑也 32/32）。
- **T（\`ced39250\`）上的复跑**：同一驱动、全新隔离数据域，**32/32 PASS，0 失败，exit 0**：
  - M4：\`POST /answers\` 200、续作 started（turn_b23380d0c84d）；\`board_changed\` 版本 9；自动补读 \`/state\`
    在点击回答后 **528ms**、\`board_changed\` 事件后 **123ms** 才开始，响应 +43ms 完成，采用 seq=9 且与实时 seq 一致；
    \`kind=reply\` 卡 1 张、DOM 按 \`data-card-id\` 与正文各命中 1、无重复；\`navigation 1→1\`、\`timeOrigin\` 不变；
    草稿/分组/连线/相关对话入口保留；发送与板面提交恢复；1440×900 与 960×640 无横向溢出。
  - R1：失败轮 turn_c04a5a7ad14b（真实 500）→ TurnProcess 831×136 可见、重试按钮唯一/可见/命中自身/未禁用；
    点击后恰好 1 个 \`POST /api/turns\`、\`retry_of_turn_id=\`失败轮、message 与服务器原程序消息逐字一致、0 个 /answers/continuation；
    重试轮 completed、成功正文可见、answers 与 answer_request_id 不变、成果卡仍 1 张、门禁恢复、无内部指令气泡。
  - R2：注入 turn_unavailable/retryable → ask-user-saved + ask-user-retry 唯一/可见/可点；点击后恰好 1 个 \`POST /continuation\`、
    requestId 与 /answers 不同、0 次再次 /answers；新轮 completed、answers 不变、continuation_state=started。
  - 证据：\`docs/performance/closeout-data/e2e-T/\`（PASS-FAIL.md、flow-result.json.gz、关键截图、run/backend/flow 日志）。

## 7. 集成后正式测量与全量验证

### 7.1 后端多话题探针（B/S/T，10/100/500/1000，repeat=7，同一解释器/探针）

| 话题数 | 路径 | B SQL | S SQL | T SQL | B ms | S ms | T ms | 摘要 |
|---:|---|---:|---:|---:|---:|---:|---:|---|
| 10 | 批量指纹 | 81 | 3 | 3 | 0.619 | 0.259 | 0.307 | 相同 |
| 10 | 规则预判 | 81 | 3 | 3 | 0.646 | 0.290 | 0.301 | 相同 |
| 10 | 默认检索 | 93 | 2 | 2 | 0.894 | 0.217 | 0.209 | 相同 |
| 100 | 批量指纹 | 801 | 3 | 3 | 12.190 | 3.689 | 2.845 | 相同 |
| 100 | 规则预判 | 801 | 3 | 3 | 12.191 | 3.145 | 2.847 | 相同 |
| 100 | 默认检索 | 903 | 2 | 2 | 15.395 | 1.098 | 0.820 | 相同 |
| 500 | 批量指纹 | 4001 | 3 | 3 | 300.262 | 19.651 | 15.310 | 相同 |
| 500 | 规则预判 | 4001 | 3 | 3 | 295.737 | 16.845 | 16.261 | 相同 |
| 500 | 默认检索 | 4503 | 2 | 2 | 310.356 | 3.702 | 4.397 | 相同 |
| 1000 | 批量指纹 | 8001 | 3 | 3 | 1049.109 | 45.255 | 42.526 | 相同 |
| 1000 | 规则预判 | 8001 | 3 | 3 | 1092.835 | 45.804 | 45.812 | 相同 |
| 1000 | 默认检索 | 9003 | 2 | 2 | 1143.688 | 9.399 | 9.531 | 相同 |

- 1,000 话题 B→T：规则预判 SQL −99.96%、中位 −95.81%；默认检索 SQL −99.98%、中位 −99.17%（相对 B）；
  S→T 在 ±2% 噪声内（多话题路径本轮未改）。24/24 摘要与 12 组 edges 摘要全部相同；environment 完全一致。
- 非零权重/显式提示/只重写/只扩展/组合配置摘要同样相同（examples：weighted SQL 89→5、rewrite 192→5、expand 176→5）。

### 7.2 全量验证与 CI

- **唯一一次本地全量批次**（受测产品代码 = T=`ced39250`；运行时工作区额外只有 F 文档改动，不参与产品行为）：
  - 后端：`uv run --frozen python ../scripts/run_backend_suite.py --workers 4 --junit-dir junit`
    → 并行阶段 **7185 passed / 39 skipped**（7224 项，0 failed/0 error，rc=0）；串行阶段 **104 passed / 12 skipped**
    （116 项，rc=0）；合计 **7340 项、0 失败**，`[suite] RESULT OK`，耗时 956.8s。
  - 前端：`npx vue-tsc --noEmit` exit 0；`npm test` → **704 个测试文件 / 6392 个用例全部通过**，耗时 398.98s。
  - 文档：`python scripts/check_docs.py` 通过（139 个里程碑条目）；`git diff --check` 无输出。
  - 定向回归（集成前/后）：P1-1 前端 15 文件 117 项、后端 7 文件 73 项；P1-2 `test_streaming_deltas.py` 97 项 +
    相邻落盘 17 项；P2-1 指纹等价/检索/预判/迁移 69 项；P2-3 前端 12 文件 108 项；画布/board 五件套与 r29 定向通过。
- **CI**：只对最终 F 推送一次（不使用 `[skip ci]`、不建 PR、不改 CI 配置）；本报告在推送前写入，
  CI 实际结果见最终交付反馈（同一 SHA）。若 Windows backend job 仍失败，按任务书只做本轮相关定位与定向验证，
  不重跑 CI、不再推一次触发第二轮。

## 8. 未验证项、限制与回退

- **未验证 / 未做到**（如实列出）：
  - P1-2 的 Windows 最终确认依赖本轮唯一一次 CI 的 Windows backend job；本机（Windows 3.11/3.12 + 锁文件依赖）
    修改前后目标用例都通过，**没有复现 CI #475 的 250ms 超时**；因此修复依据是确定性延迟实验，不是本机复现。
  - 画布四场景已完成：B/T 各 1 预热 + 5 正式轮（四场景均如此），
    B 中位单轮 wallMs 663282 ms（约 663 s，headless Edge 无头路径下已接近不可用；环境 WebGL 记录为
    ANGLE/Intel Arc D3D11，非桌面壳），T 17127 ms。更早的 B 单场景 2 轮尝试
    （wallMs 657212/668131 ms）已被本轮正式数据取代，保留作历史，不参与中位数或对照。
  - 画布绝对毫秒受本机后台负载影响（HnPCAIService / audiodg 等，测量期间 CPU Load 约 36%-60%），
    只保留同工具、同夹具、同步骤、B/T 背靠背的对照；不把 headless Edge 数据当作 Windows 桌面/安装版帧率。
    `wallMs` / `roundTaskMs` / `roundScriptMs` 已分开记录；旧尝试里的 657/668 s 是 `wallMs`，不是
    `roundTaskMs`。s1000x200 的内存/节点采样不稳定（T heap 73.233–454.478 MB、nodes 65,669–196,149），
    不用于结论；慢帧比例与首屏受负载影响，收益结论以 `wallMs`/`roundTaskMs` 为主并同时报告变差的
    慢帧比例；帧指标不用于宣称帧率改善。
  - R2（答案已保存但续作未启动）的 retryable 状态由临时库触发器注入真实故障构造，不是生产环境自然发生；
    R1 的 500 来自本地假厂商。所有 e2e 都是本机假厂商 + headless Edge，**不是真实模型、真实厂商或桌面壳验证**。
  - 提问探针的 HTTP/SSE 是 0 延迟替身与同步注入，事件到稳定的毫秒只反映前端调度开销，不是真实网络 RTT；
    真实后端 SSE 背压与真实网络未联调。
  - CPU 耗时用 `time.process_time` 采样，在 Windows 上分辨率/线程噪声大（部分样本为 0），只作参考不用于结论。
  - 本地全量只跑一次；CI 只对最终 F 推送一次，失败后不补跑第二次全量/CI。
  - 未对真实用户数据库做任何压测、回滚或删除；迁移 91/92 未改，本轮不新增 schema 迁移。
- **回退办法**：本轮 T 的产品改动只有 `topics.py`（单话题快速路径）、`events.ts`/`restore.ts`（RESYNC 核对补读）
  与一个测试文件；可按提交 revert（c3、c1、c2），不涉及数据库迁移；测量工具与 e2e 驱动只在 `docs/performance/tools/`。
  回退不会删除任何用户数据。

## 9. 复跑说明

以下命令均在本机 PowerShell、仓库外工作目录执行；`<B>`/`<S>`/`<T>` 指对应 SHA 的独立 worktree（含 `backend/.venv`、`frontend/node_modules` 链接）。

```powershell
# 1) 后端多话题探针（B 先测，S/T 用 --compare 对照 B；同一 Python 解释器）
& <python> docs/performance/tools/QIO_Phase1_Probe.py <B> --sizes 10 100 500 1000 --repeat 7 > probe-B.json
& <python> docs/performance/tools/QIO_Phase1_Probe.py <S> --sizes 10 100 500 1000 --repeat 7 --compare probe-B.json > probe-S.json
& <python> docs/performance/tools/QIO_Phase1_Probe.py <T> --sizes 10 100 500 1000 --repeat 7 --compare probe-B.json > probe-T.json

# 2) 单话题 10,000 片段（B/S/T 以 BST/STB/TBS 交替，每版 3 库 x 7 样本）
$env:PYTHONPATH="<B>/backend/src"; & <python> _qio038-closeout/evidence/history.py B >> history-BST.jsonl
$env:PYTHONPATH="<S>/backend/src"; & <python> _qio038-closeout/evidence/history.py S >> history-BST.jsonl
$env:PYTHONPATH="<T>/backend/src"; & <python> _qio038-closeout/evidence/history.py T >> history-BST.jsonl   # 再按 STB/TBS 重复两批

# 3) 待答恢复 12 场景（把 T 的 spec/probe/helpers/fixtures 复制到待测副本的 frontend/src/__tests__）
cd <copy>/frontend; $env:QIO_RESYNC_PROBE_REPEAT="5"; npx vitest run src/__tests__/qio038-resync-recovery-probe.spec.ts

# 4) 画布（B/T 各自 prepare 到仓库外 target-root；同 --steps 0.1、rounds 5、--no-trace）
node docs/performance/tools/canvas/prepare.mjs --name b --worktree <B> --target-root <verify>/canvas/targets --expect-sha a38594138cf043bfa043b7a9300ef6060af8fc84
node docs/performance/tools/canvas/prepare.mjs --name t --worktree <T> --target-root <verify>/canvas/targets --expect-sha ced392506844faa039c879c328e9ff3cd1c23076
node docs/performance/tools/driver/run-canvas.mjs --target b --target-dir <verify>/canvas/targets/b --out-dir <verify>/canvas/b --scenarios s1000x0,s250x50,s500x100 --rounds 5 --steps 0.1 --no-trace
node docs/performance/tools/driver/run-canvas.mjs --target t --target-dir <verify>/canvas/targets/t --out-dir <verify>/canvas/t --scenarios s1000x0,s250x50,s500x100 --rounds 5 --steps 0.1 --no-trace
# s1000x200 本轮单独追加：同上两条，把 --scenarios 换成 s1000x200（B/T 各 1 预热 + 5 正式轮）
# compare 直接读 canvas/{b,t}；--after-target 缺省时先找 t、再找 c，无需改名：
node docs/performance/tools/driver/compare.mjs --out-root <out-root> --allow-missing
# 需要显式指定时：--before-target b --after-target t（历史 b/c 布局仍可用）
# 从 raw-*.json.gz 复算（不读 summary 派生值，脚本内无硬编码期望值）：
node docs/performance/tools/driver/recompute-canvas.mjs --dir docs/performance/closeout-data/canvas --out <evidence>

# 5) 真实全栈 e2e（隔离数据域、假厂商、真实后端/vite/Edge）
cd <T>; & <python> docs/performance/tools/e2e/run_e2e.py all --out <evidence>/e2e-T --label T
& <python> docs/performance/tools/e2e/run_e2e.py report --out <evidence>/e2e-T

# 6) 全量验证（本轮唯一一次）
cd <T>/backend; uv run --frozen python ../scripts/run_backend_suite.py --workers 4 --junit-dir junit
cd <T>/frontend; npx vue-tsc --noEmit; npm test
cd <T>; python scripts/check_docs.py; git diff --check
```

原始数据与格式说明见 `docs/performance/closeout-data/README.md`。
