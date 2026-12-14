# QIO 0.3.8 第一阶段：残留修复与性能优化报告（2026-12-14）

> 2026-12-14 收尾复验（P1-1/P1-2/P2-1 修复、P2-2/P2-3 证据补齐）：见 [closeout-phase1.md](closeout-phase1.md)。

本文只记录本轮**实际执行过**的改动、测试与测量。性能数字一律来自本机同一环境下的 B/C 前后对照；
没有实测的项目明确写为「未验证」。本报告不把 SQL 降幅等同于对话提速，也不把测试替身当作真实模型响应时间。

## 0. 基线与 SHA

| 记号 | 含义 | 完整 SHA |
|---|---|---|
| A | 已验收的修复分支 origin/fix/qio-038-live-audit（本轮基线） | `a682b826fc7a7d94e8bd785bf4f027c70dcb25b6` |
| B | A + 第零步残留修复（只含 interactive.ts 与新增测试） | `a38594138cf043bfa043b7a9300ef6060af8fc84` |
| C | B + 指纹/索引、检索、互动板、待答问题四项优化（性能对照与全量验证的候选） | `b4915067b399947e74caa710fd159f1f05aca1ed` |
| H | 推送版本（C + 本报告/测量数据/测量工具/状态文档；本提交） | 以 `git log` 与远端 `perf/qio-038-phase1` 尖端为准（推送后回填） |

- 交付分支：`perf/qio-038-phase1`（不合并 main、不发布、不改版本号）。
- A→H 的改动**只在本轮范围**：`backend/src/agent/graph/topics.py`、`backend/src/agent/storage/{schema,migrate}.py`、
  `backend/src/agent/services/retrieval.py`、`frontend/src/stores/{interactive,events,restore,questions}.ts`、
  `frontend/src/App.vue`、`frontend/src/components/interactive/{BoardCanvas,BoardCard}.vue` 及其测试与本报告。
  未改模型提示词、工具策略、用户交互规则、模型选择、检索权重/召回规模、依赖与版本号。
- schema 只**追加**迁移 91/92；不修改历史迁移、不重写历史校验值、不清库。

## 1. 第零步：并发读取迟到失败导致成果卡漏刷（B）

**根因**：`runBoardRefresh()` 的失败分支只判断「本次请求的原目标是否已被其它读取覆盖」；
原目标已被覆盖时直接 `return`，跳过了后面的统一结算。于是在 GET-1 失败、GET-2 已成功采用版本 6、
读取期间又收到版本 7 / TURN_END 时，新目标永远留在 pending，成果卡不出现。

**修复**：`if (failed)` → `if (failed && !(versionCovered && unversionedCovered))`；
失败但原目标已覆盖时继续走 `pendingCompensation + reconcilePendingBoardRefresh()` 的统一结算。
成功路径、失败且未覆盖的 300 ms 一次重试、120 ms 合并、同批最多一次补读、任务身份、读取代次、
切板清理、草稿与上传等待保护均未改；不引入轮询、不吞异常。

**复现与验证**（`frontend/src/stores/__tests__/qio038-board-late-failure.test.ts`，可控 Promise 顺序）：

| 场景 | GET-2 返回 | A 上结果 | B 上结果 | 修复后总请求数 | 最终 seq / 卡片正文 |
|---|---|---:|---:|---:|---|
| 只收到版本 7 | 6 | 失败（2 次 / seq 6） | 通过 | 3 | 7 / 新成果 |
| 只收到 TURN_END | 6 | 失败（2 次 / seq 6） | 通过 | 3 | 7 / 新成果 |
| 两者同时收到 | 6 | 失败（2 次 / seq 6） | 通过 | 3 | 7 / 新成果 |
| 只收到版本 7，普通读取已覆盖 | 7 | 通过（对照组） | 通过 | 2 | 7 / 新成果 |

- A 上：3 failed | 1 passed；B 上：4 passed。R25 的常规合并场景实测**恰好 3 次**读取、
  第三次已返回最新版本后**没有**第四次（原先只断言 3..4 次，B 中收紧为恰好 3 次并显式断言不得第 4 次）。
- B 上定向回归：`qio038-board-late-failure`、`qio038-board-refresh-recovery`（R1–R16）、
  `qio038-board-overlap`（R17–R25）、`qio038-board-card-sync`、`r29-board-switch`
  → **5 文件 / 58 用例全通过**。

## 2. 后端：批量生成话题指纹（B → C）

### 2.1 接口与数据等价性

- `TopicService.fingerprint(topic_id, recent_n=5)` 保留原单话题语义与轻量路径（不反查全库）。
- 新增 `list_topic_fingerprint_pairs(recent_n=5) -> list[(Node, TopicFingerprint)]`：一次 `list_topics()`
  （保持 `updated_at DESC` 顺序与空话题）、一次按 topic_id 的片段活动时间聚合（含开放片段，
  只有选中了已关闭片段才填 `last_activity`）、一次「先在已关闭片段内按话题截取最近 N 条、
  再 LEFT JOIN memory_index」的窗口查询。`list_with_fingerprints()` 只投影指纹。
- 拼装规则与旧实现逐字段一致：按话题内唯一片段 ID 计数、同片段索引行累计关键词、
  缺索引片段仍占名额、`Counter.most_common(10)` 同频顺序、首个非空摘要前 80 字符、title 与空值。
- 同 `created_at` 的截断次序先在 A 上实测（rowid 升序），单话题与批量 SQL 都显式使用同一 tie-break，
  两入口在 `recent_n ∈ {-1,0,1,3,5,7}` 与十类边界（无片段/只有开放片段/新旧交错/同时间截断/多索引/
  缺索引/已结束话题/关键词同频/空摘要/超长摘要）下与 **A 实测 golden** 逐字段一致（两个入口都对 golden 断言，
  避免共享同一错误实现却彼此相等）。
- 索引：追加迁移 91 `CREATE INDEX IF NOT EXISTS idx_memory_index_fragment ON memory_index(fragment_id)`；
  迁移 92 为统一补偿入口（原 90 的补偿语句 + 新 DDL）；`COMPENSATION_VERSION=92`，
  `REQUIRED_OBJECTS["indexes"]` 登记该索引。目标库原只有 `idx_memory_index_topic`（topic_id 前导），
  不能代替 fragment_id 查找。
- 实测查询计划：迁移前 `SELECT keywords FROM memory_index WHERE fragment_id=?` 为 `SCAN memory_index`；
  迁移后为 `SEARCH memory_index USING INDEX idx_memory_index_fragment (fragment_id=?)`。
- 升级成本（真实 `apply_migrations`，v90 存量库升级到 92）：100 话题/500 索引行 → 升级 36.0 ms、
  纯建索引 4.9 ms、额外 12,288 B；1000 话题/5000 片段/10000 索引行 → 升级 43.2 ms、纯建索引 6.6 ms、
  额外 167,936 B。升级前后业务表行数与内容 SHA-256 完全相同，原有索引全保留，`foreign_key_check` 为空。
  另验证空库建到 92、再次启动幂等、版本已登记但索引被删后的启动自愈。

### 2.2 B/C 实测（同一解释器、同一探针、repeat=7）

命令（在仓库外运行，原始 JSON 见 `docs/performance/phase1-data/backend-B.json` / `backend-C.json`）：

`@powershell
& <python> docs/performance/tools/QIO_Phase1_Probe.py <B-worktree> --sizes 10 100 500 1000 --repeat 7 > backend-B.json
& <python> docs/performance/tools/QIO_Phase1_Probe.py <C-worktree> --sizes 10 100 500 1000 --repeat 7 --compare backend-B.json > backend-C.json
`@

| 话题数 | 路径 | B SQL | C SQL | SQL 降幅 | B 中位 ms | C 中位 ms | 耗时降幅 | 结果 SHA-256 |
|---:|---|---:|---:|---:|---:|---:|---:|---|
| 10 | 批量指纹 | 81 | 3 | 96.3% | 0.689 | 0.253 | 63.3% | 相同 |
| 10 | 规则预判 | 81 | 3 | 96.3% | 0.664 | 0.290 | 56.3% | 相同 |
| 10 | 默认检索 | 93 | 2 | 97.8% | 1.007 | 0.218 | 78.4% | 相同 |
| 100 | 批量指纹 | 801 | 3 | 99.6% | 16.036 | 3.122 | 80.5% | 相同 |
| 100 | 规则预判 | 801 | 3 | 99.6% | 15.374 | 3.034 | 80.3% | 相同 |
| 100 | 默认检索 | 903 | 2 | 99.8% | 19.538 | 0.665 | 96.6% | 相同 |
| 500 | 批量指纹 | 4001 | 3 | 99.9% | 242.650 | 14.688 | 93.9% | 相同 |
| 500 | 规则预判 | 4001 | 3 | 99.9% | 275.645 | 17.292 | 93.7% | 相同 |
| 500 | 默认检索 | 4503 | 2 | 99.96% | 249.646 | 3.774 | 98.5% | 相同 |
| 1000 | 批量指纹 | 8001 | 3 | 99.96% | 882.309 | 48.507 | 94.5% | 相同 |
| 1000 | 规则预判 | 8001 | 3 | 99.96% | 956.595 | 37.927 | 96.0% | 相同 |
| 1000 | 默认检索 | 9003 | 2 | 99.98% | 930.634 | 8.446 | 99.1% | 相同 |

- 三条路径的 SQL 次数在 C 上为 **3 / 3 / 2**，不随话题数增长；默认检索中仅服务于零权重亲和评分的指纹读取为 **0**。
- 探针 `--compare` 退出码 0，`environment` 完全一致（Python 3.11.16 / SQLite 3.53.1 / repeat=7 /
  探针 SHA-256 `3a48f3a3…5f0259`）；每档返回结果规范化 SHA-256 前后相同。
- 额外场景（同一探针的 `edges`）：非零亲和权重、只重写、只扩展、显式提示、组合、固定时钟时间衰减、
  编辑后重查等 **12 组**结果 SHA-256 全部相同；SQL 例如 weighted 89→5、rewrite 192→5、expand 176→5。
- 目标（1000 话题：规则预判与默认检索 SQL 降 ≥95%、中位耗时降 ≥70%）**已达成**：SQL 降 99.96%/99.98%，
  中位耗时降 96.0%/99.1%。

### 2.3 检索层：按需计算与同次复用（C）

- 单次 `search()` 内惰性加载批量指纹，区分「未计算」与「已计算为空」；默认配置 `affinity_weight == 0`
  且候选生成不需要指纹时**0 次**指纹读取（按实例 `config` 判断，不写死默认值）。
- 显式 `topic_hints` 仍优先：原顺序去重、遵守 `topics_per_query` 上限、不读库；只有无显式提示且启用
  改写/扩展时才用一次批量指纹推断；为少量显式提示改写时只走单话题入口，不读全库。
- 亲和评分只在 `affinity_weight != 0` 时计算，且始终用**原始 query**；改写结果只用于候选生成。
- 已结束话题用批量 `Node.meta["ended_at"]` 判断，去掉逐条 `get_topic()`；已结束话题不加亲和分，
  其记忆仍可被召回。
- 14 组配置（默认 / 亲和 0.35 / 只重写 / 只扩展 / 显式提示 / 关系扩展 / 组合 / 固定时钟时间衰减 / 空候选）
  与 B 逐项比较：文档 ID、顺序、分数、来源、预览、片段 id、话题归属、`effective_query` 全部一致；
  `get_topic` 与 `list_with_fingerprints` 在生产 `search()` 路径均为 0 次（B 上默认配置为 1 次 list + 5 次 get_topic）。
- 无跨轮/进程级缓存：片段关闭、索引编辑、结束、恢复、删除后下一次查询看到最新数据（测试以改库后重查验证）。

## 3. 互动板：删除逐卡分组计算（C）

- `BoardCanvas.vue` 卡片循环里的 `:group-name="groupNameOf(card.id)"` 与
  `:groups="groups.filter((item) => item.id !== groupIdOf(card.id))"` 两处绑定经脚本/模板/插槽/透传/菜单/
  测试挂载/直接调用方全量检索确认**无消费者**后删除；同时删除 `BoardCard` 的两个对应 props、
  仅为此存在的 `BoardGroup` 类型导入与 `groupNameOf()`。没有改成 attrs 透传。
- `groupIdOf()` 保留（拖动/端点/几何在用）并复用 `groupIdByCard`；`groupIdByCard` 改为与
  `interactive/board.ts::groupOfCard()` 同一来源与序列：跳过已删除组、保留首次有效成员关系
  （旧实现「最后一次写入覆盖」在重复成员时会指向最后一个组，与 `groupOfCard` 的语义相反）。
- 保留 BoardLinkLayer 的 `displayGroups`、分组工具栏、入组/退组菜单与事件、折叠/临时组/拖动语义；
  未删卡、未限制组数、未简化 DOM、未禁用动画。
- 逐卡计算计数（组件级独立采样，不计入计时）：40 卡/8 组、一次父级渲染下，B 为 **360 次**
  `groupOfCard`（每卡 9 次）外加每卡 1 个 `groups.filter` 候选数组；C 为 **0 次 / 0 个**。
- 功能与外观：入组、退组、删除、重复成员、折叠展开、拖动组、跨组连线、四角缩放、多选整理、
  意图确认、成果卡更新、编辑焦点与自动保存的定向用例通过；临时 harness 在真实 Chromium 中
  以正常窗（1600×900）与窄窗（760×520）各截前后图，B/C 截图像素级一致（SHA-256 相同）。
- 浏览器性能测量（真实生产构建 + headless Edge，固定输入）：见 §4。

## 4. 互动板 B/C 浏览器实测（真实组件、生产构建）

## 4. 互动板 B/C 浏览器实测（真实组件、生产构建）

**方法**：同一份 harness（真实 @@BoardCanvas@@ + 真实 Pinia 互动 store + 合成板面），@@vite build@@ 生产构建，
headless Edge 159（CDP），固定窗口 1600×900、DPR=1、同一 fixture（1000 卡 / 0 组、固定卡片内容与坐标）、
同一交互路径（首屏挂载 → 沿固定路径拖卡 → 连续缩放 → 框选与多选整理），每轮从相同状态开始；
预热 1 轮 + 正式 5 轮。B/C 两版背靠背、同一 harness 模板与参数、同一机器与后台负载记录。

| 指标（中位数，1000 卡/0 组，5 轮） | B | C | 变化（(B−C)/B） |
|---|---:|---:|---:|
| 首屏到稳定可见帧 ms | 1113.8 | 1281.2 | +15.0%（变慢，噪声） |
| 首屏 render 同步 ms | 687.3 | 662.8 | −3.6% |
| 首屏 script ms | 22.57 | 22.48 | −0.4% |
| 拖卡脚本 ms | 297.8 | 263.9 | **−11.4%** |
| 连续缩放脚本 ms | 11.78 | 9.45 | **−19.8%** |
| 框选脚本 ms | 268.3 | 253.7 | **−5.5%** |
| 整轮脚本合计 ms | 591.1 | 549.8 | **−7.0%** |
| 帧间隔 P95（全程） | 504.7 | 482.5 | −4.4% |
| >33.3ms 慢帧比例（拖卡） | 86.7% | 86.7% | 0 |
| 整轮任务墙钟 ms | 20561 | 20174 | −1.9% |

- **逐卡计算计数**（组件级独立采样，单独于计时）：40 卡/8 组一次父级渲染下，B 为 360 次 @@groupOfCard@@
  （每卡 9 次）外加每卡 1 个 @@groups.filter@@ 候选数组；C 为 **0 次 / 0 个**。目标达成。
- **结论（诚实口径）**：C 在拖卡/缩放/框选与整轮脚本耗时上稳定更低（整轮脚本 −7.0%），但慢帧比例与
  mount 稳定帧没有改善——该场景帧时间主要由 1000 卡的布局/渲染与 headless 软件合成主导，不是逐卡分组查找；
  首屏 mountStable 的 +15% 属噪声（测量期间本机有后台 AI 服务占用，CPU 负载 59%+，两版同受此影响）。
- **未完成场景**：250/50、500/100、1000/200 因单轮耗时不现实（500/100 在异常轮里 6 个正式轮耗时 14.5 分钟）
  本轮未完成；异常轮原始数据保留在 @@_qio038-phase1/verify/out/canvas/_anomalous/@@（不纳入结论）。
  因此浏览器测量只覆盖 1000 卡/0 组这一最需要「逐卡计算」的场景，其它规模未验证。
- 原始数据：_qio038-phase1/verify/out/canvas/{b,c}/（raw/summary/profile/环境 JSON/截图），可复跑脚本见
  @@docs/performance/tools/canvas/@@（harness + CDP driver + prepare）。


## 5. 待答问题：一次真实变化只发起一次必要读取（C）

- 删除 `App.vue` 中按展示列表 `eventList` 长度 watch 再扫描 `QUESTIONS_CHANGED` 的**重复入口**
  （与 `events.ts` 分发处形成双入口）；普通事件只从分发处调用 `useQuestionsStore().refresh()`。
  保留启动首次读取、`connected` 重连补读、页面归属与审批优先；`refreshInFlight/refreshAgain` 串行补读未改。
- 恢复期：区分 300 条展示列表与 500 条恢复缓冲。恢复期间到达 `QUESTIONS_CHANGED` 时在 `events` 登记
  「到达/被淘汰/已随重放分发」，标记跨 `restore` 的内部轮次保留；有效快照 + 按序重放完成后，
  仅对「被缓冲上限淘汰且未随重放分发」的变化补读一次权威待答。恢复失败不补读、不清空已有问题。
- B/C 场景实测（真实 App + 真实 Pinia events/questions，只替换 SSE 传输与外部 HTTP；每场景 repeat=5）：

| 场景 | B GET 增量 | C GET 增量 | B 最终状态 | C 最终状态 | C 最大并发 | C 稳定中位 ms |
|---|---:|---:|---|---|---:|---:|
| 单条 QUESTIONS_CHANGED | 2 | **1** | qgrp_new 可见 | qgrp_new 可见 | 1 | 0.3 |
| 已有 300 条展示事件后再变化 | 1 | 1 | qgrp_new 可见 | qgrp_new 可见 | 1 | 0.8 |
| 普通无关事件 | 0 | 0 | 无 / 不可见 | 无 / 不可见 | 0 | 0 |
| 首次读取未完成时又变化 | 2 | 2 | 先旧组后新组 | 先旧组后新组 | 1 | 186.9 |
| 连接保持时 RESYNC（重放覆盖） | 2 | **1** | qgrp_new 可见 | qgrp_new 可见 | 1 | 95.0 |
| 断线重连 | 1 | 1 | qgrp_new 可见 | qgrp_new 可见 | 1 | 0.4 |
| 恢复缓冲 >500 淘汰早期问题变化 | **0** | **1** | 旧状态 / 不可见 | qgrp_new 可见 | 1 | 158.5 |
| 读取失败后恢复 | 4 | **2** | qgrp_new | qgrp_new | 1 | 139.4 |
| 恢复失败保留已有问题 | 0 | 0 | qgrp_keep 可见 | qgrp_keep 可见 | 0 | 0 |
| 收起后同组刷新 | 4 | **2** | 不自行重开 | 不自行重开 | 1 | 93.9 |
| 仅事件层对照（不挂 App） | 1 | 1 | qgrp_new | qgrp_new | 1 | 1.9 |

- 双入口复现：B 上单条 `QUESTIONS_CHANGED` 触发 2 次 GET；同一条事件只走事件层（不挂 App）为 1 次。
- 淘汰复现：B 上恢复缓冲溢出后 `questionSurvivedBuffer=false`、补读 0 次、页面沿用旧门禁；
  C 上补读 1 次、最终 `qgrp_new` 可见。
- 保持行为（真实 App 集成用例）：稍后回答/收起后同组刷新不重开、草稿保留、拒答后门禁解除且只补读 1 次、
  回答已保存但续作失败时保留重试入口、审批优先。所有场景最大并发 = 1。
- 局限：HTTP/SSE 为替身（0 延迟、同步注入），延迟数字只代表前端串行/重放调度开销，不代表真实网络；
  真实后端 RESYNC 背压与真实网络 RTT 未联调。

## 6. 功能等价性与交叉验证

- 四个模块的定向回归与新增边界用例全部通过；B（修复后基线）上的 R1–R25 回归全绿。
- 真实操作流程交叉检查（本机假厂商 + 真实后端/前端 + 真实浏览器，非真实模型/厂商）：
  - **全栈交叉检查（真实后端/前端/Edge，本机假厂商；C=b4915067）**：隔离数据域 + 真实 Vite + 真实后端 +
  Edge CDP 驱动真实界面。流程共执行 22 项检查：**21 PASS / 1 FAIL**，另在 R1 等待时超时中断（后续 R2 未执行）。
  - 通过项：应用加载与互动板进入（S0/S1）、建卡/成组/连线（S2/S3/S4）、待答弹窗 + `QUESTIONS_CHANGED`=1、
    发送禁用、板面提交真实 409、提问入口唯一、收起后事件重放不自行重开（G1–G5）、拒答后限制解除（D1）、
    新增卡与未保存草稿、板面提交 → 待确认意图卡（M0/S5/M1）、执行轮待答门禁一致（M2）、待答期间可保存草稿且
    重开弹窗草稿仍在（M3）、原草稿仍在/可恢复（M5/M8）、分组/连线/相关对话入口保留（M6）、续作后限制解除（M7）、
    聊天轮可发送（R0）。
  - **M4（成果卡自动出现）判 FAIL，但为附加计数条件**：成果卡已真实写入（kind=reply），截图
    `phase1-data/e2e/C-12-reply-card.png` 显示「QIO 结果」卡在**没有手动刷新**时已在板面上，且收到
    `board_changed(board_version=11)` / `finished` 实时事件；失败的是流程附加条件「回答后 /state GET 数增加」
    （网络日志 19→19，回答后无 /state 请求）。该子条件为何未计数**未能解释**，因此自动化检查不判通过，
    也不据此宣称「自动刷新路径已完全验证」——功能结果只有截图证据。
  - **R1（续作 500 → 重试入口）**：截图 `phase1-data/e2e/C-99-retry-entry.png` 显示「已失败 + 重试」入口存在，
    但流程选择器 `[data-test="turn-process-action-retry"]` 没匹配到这个按钮，等待 120s 超时，R2（点击重试成功）
    未执行。判定为流程选择器问题，产品行为仅有人工截图证据，未由自动化断言确认。
  - 边界：本机假厂商 + 本地 Edge（headless），**不是真实模型/厂商/联网验证**；不写真实用户数据目录。
    原始数据：`phase1-data/e2e/`（flow-result.json、summary.json、PASS-FAIL.md、HTTP-EVENTS.md、provider-summary.md、
    两张关键截图、console.log）；复跑见 `_qio038-phase1/e2e/runbook.md`（仓库外）与 `phase1-data/README.md`。
- 全量验证与 CI：- **本地全量批次（一次，受测代码 = C）**：
  - 后端：`uv run --frozen python ../scripts/run_backend_suite.py --workers 4 --junit-dir junit`
    → 并行阶段 7145 passed / 39 skipped；串行阶段 104 passed / 12 skipped；合计 **7300 项、0 failed、0 error**，
    两阶段 rc=0，`[suite] RESULT OK`（本机耗时约 16.5 分钟）。
  - 前端：`npx vue-tsc --noEmit` exit 0；`npm test`
    → **702 个测试文件 / 6379 个用例全部通过**（0 failed）。
  - 文档：`python scripts/check_docs.py` 通过；`git diff --check A..H` 无输出。
  - 定向模块回归：后端 11 个相关文件 + 新增用例（指纹批量等价性/索引迁移/检索调用次数/预判）通过；
    前端 step0 五文件 58 例、画布 21 文件 180 例、提问 21 文件 120 例等定向批次通过。
- **CI**：只对最终 H 推送一次（不使用 `[skip ci]`、不建 PR、不改 CI 配置）；
  本报告在推送前写入，CI 实际结果见最终交付反馈（同一 SHA）。

## 7. 未达标、未验证与真实限制

- **未验证 / 未做到**（如实列出）：
  - 画布浏览器测量只完成 **1000 卡/0 组**（B/C 各 1 预热 + 5 轮）；250/50、500/100、1000/200 **未完成**，
    原因是单轮耗时不现实（500/100 在异常轮里 6 轮耗时 14.5 分钟）；分组场景只有模板计数，没有帧时间对照。
    异常轮原始数据归档在 `_qio038-phase1/verify/out/canvas/_anomalous/`，不纳入结论。
  - 画布绝对毫秒受本机后台负载污染（HnPCAIService / audiodg 等，测量期间 CPU Load 5%–100% 波动，
    两版 pair1/pair2 方向相反），**不宣称 FPS 收益**；只保留同口径的脚本耗时/慢帧比例对照。
  - 浏览器环境仅 **Edge headless 159**（DPR=1、1600×900、ANGLE Intel Arc 140T），**未验证 Tauri WebView2 桌面壳**，
    也不能把 headless 数据当作 Windows 安装版性能。
  - 提问的 HTTP/SSE 是**替身**（0 延迟、同步注入），稳定耗时只代表前端串行/重放调度开销，**不是真实网络 RTT**；
    真实后端 `bus.py` 背压 RESYNC 未联调。
  - 真实模型语义/准确率、真实厂商网络、长历史 10 万级片段、跨进程缓存场景未验证；
    fake/mock 只证明接线与分支，不证明模型判断质量。
  - 迁移只测了 v90→92 升级与自愈，未对**真实用户数据库**做任何压测/回滚（按纪律禁止）。
  - 全量测试与 CI 是**同机单次**结果，Windows 上 `proc_list` 一类时序用例在极高负载下仍有已知偶发（本轮未出现）。
- **回退办法**：迁移只追加对象（91/92 + 补偿 92），回退代码不会删除索引；如需回退数据库对象，
  仅删除 `idx_memory_index_fragment` 并把 `schema_version` 视为只前进（历史迁移不得改写），
  或使用备份库；**不得删除用户数据**。代码回退按提交/合并撤销（B 之后各模块提交可独立 revert，s2/s3 有先后依赖：先 s2 后 s3）。

## 8. 复跑说明与证据位置

- 后端探针：见 §2.2 命令；脚本已随仓库提交 `docs/performance/tools/QIO_Phase1_Probe.py`；
  原始输出 `docs/performance/phase1-data/backend-{B,C}.json`。
- 画布/提问测量：  - 画布：`docs/performance/tools/canvas/`（真实 BoardCanvas harness 模板 + `driver/run-canvas.mjs`
    + `driver/cdp.mjs`）与 `docs/performance/tools/README.md`；原始数据
    `docs/performance/phase1-data/canvas-{b,c}-*`（summary/probe/环境）；`phase1-verification.md` 是独立验证报告。
  - 提问：`docs/performance/tools/driver/run-questions.mjs`（B 版需先从 C 复制 s5 的三个探针文件，跑完 `git reset --hard`）；
    原始数据 `docs/performance/phase1-data/questions-{b,c}-probe.json` 与 `questions-b-c.csv`。
- 环境：Windows 11（10.0.26200）x64、16 逻辑核、32 GB；Python 3.11.16、SQLite 3.53.1、Node v24.11.1、
  Edge 159.0.4402.55（headless，DPR=1，1600×900）；测量期间暂停其它重负载任务。