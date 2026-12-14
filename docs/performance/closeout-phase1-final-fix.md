# QIO 0.3.8 第一阶段最后一轮定向修复报告（2026-12-14）

本轮只做三项：**P1** 修复「重连读取错误覆盖后来被淘汰的问题通知」、**P2** 补齐 1,000 卡 / 200 组画布对照并纠正报告计时口径、
**P3** 只清理八个证据文件的空白。不合入 main、不开 PR、不发布、不改版本号、不进入第二阶段。

**纪律（本轮硬约束，实际执行情况见 §6）**：全量测试 0 次、CI 0 次、推送 1 次（最终 HEAD 提交信息带字面量 `[skip ci]`）。
只跑定向用例、指定场景性能测量、数据复算与本轮差异检查。四名子智能体各用独立工作树、互斥文件范围；主智能体独占集成、报告与推送。

## 1. SHA 与提交归属

| 记号 | 内容 | 完整 SHA |
|---|---|---|
| BASE | 开工核实的远端分支尖端（= 上轮交付 S） | `bcd6eb0a57fca46927c88b55af6d36b7643ead06` |
| S1（子智能体 1） | P1 实现：events.ts / questions.ts / restore.ts | `3129284f24aa3e362927fa4e73846f8bf251367c` |
| S2（子智能体 2） | 四场景 spec（BASE 上 2/4）与相邻对照两条 | `bfe0755fcc887feb6961ed08dbd730f8fc394838`、`54086c96823764cb602cf69306d2d6f9ebc518c1` |
| S3（子智能体 3） | 画布计时口径、复算工具、三档复算与最大档数据 | `daa864104a01a9173ffd026b870b1a1292e11452`（+ 最大档数据并入的后续提交） |
| S4（子智能体 4） | 八个证据文件空白清理 | `55c899b6374be1f8732055acc2514e349efc237c` |
| F | 最终推送提交（集成 + 报告 + 状态） | 见推送后远端 `perf/qio-038-phase1` |

四名子智能体各用从 BASE 切出的独立工作树（`qio-p1f-impl` / `-test` / `-canvas` / `-evidence`），主智能体在 `qio-p1f-lead` 集成，
最终由主智能体向 `perf/qio-038-phase1` 推送一次。子智能体不推送、不开 PR、不触发任何工作流。

## 2. P1 重连读取错误覆盖后来被淘汰的问题通知

### 2.1 先证明问题（子智能体 2 独立执行）

交接包 `qio038-resync-order.spec.ts` 三处 SHA256 一致（ZIP 原件 / 解压件 / 工作树 = `A3555A52…6121A`），
四场景与原始断言一字未改。BASE 上 `Tests 2 failed | 2 passed (4)`：「通知被淘汰」两例 `calls=1`（期望 2），
新增方向 `pendingGroupId="" / blocked=false / visible=false`，旧问题解决方向仍 `pendingGroupId="old" / blocked=true`；
两例正常重放通过。四条 JSON 与交接包 `latest.log`（S）**逐字段一致**，与 `before.log`（H，4/4）的差异只在淘汰两例。

### 2.2 根因

`restore.ts` 结算把「重连读取」当成万能覆盖：

```ts
const coveredByRead = serverLoss && events.questionsReadSeq > events.resyncQuestionsLostReadSeq
```

`replay_cursor_expired` 的丢失基线取 `questionsReadSeqAtConnect`（连接前序号）。重连读取让序号 +1 之后这个不等式
永远成立 —— 连**它之后才到达、随后被 500 条恢复缓冲淘汰**的通知也一并被跳过。重连读取只能证明断线期间的丢失被覆盖，
不能证明「之后才发生的变化」被读过。旧实现还有第二个问题：读取序号由「`questions.refreshing` 上升沿」计数，
而一次 `refresh()` 的 do/while 链里可能真正读多次，第二次 GET 不会被计数。

### 2.3 修复（最小改动，只兜底一次）

1. `questions.ts`：新增只增的 `readSeq`（每次**真正**调用 `fetchPendingQuestions()` 之前 +1，命中在飞链、只设
   `refreshAgain` 时不计数），作为唯一的「读取开始顺序」来源；`events.ts` 的 `questionsReadSeq` 改为读它，
   删除被取代的 `trackQuestionsReads()/stopQuestionsReadTracking()` 与模块级 watcher（不留两套计数，
   questions 不 import events，依赖方向不变）。
2. `events.ts`：新增恢复期状态 `resyncQuestionsLastChangeReadSeq`（-1 = 无变化），在 `route()` 的 resyncing 分支里
   与 `resyncQuestionsChanged = true` **同一处**、以**事件抵达那一刻**记录（多次取最后一条）。缓冲顺序与 500 淘汰上限未改。
3. `restore.ts`：首次进入初始化该值、跨 do/while 内部轮次保留、finally 与其它 `resyncQuestions*` 一起清理；结算分开算两种覆盖：

```ts
const seq = questions.readSeq
const replayCoversLoss = events.resyncQuestionsReplayed && events.resyncQuestionsReplayCoveredLoss === lossSeq
const needServerRead = serverLoss && !replayCoversLoss && seq <= events.resyncQuestionsLostReadSeq
const needBufferedRead = events.resyncQuestionsChanged && !events.resyncQuestionsReplayed &&
  seq <= events.resyncQuestionsLastChangeReadSeq
if (settled?.ok && (needServerRead || needBufferedRead)) void questions.refresh()
```

只有**变化抵达之后才发起**的读取（序号严格更大）才算覆盖；恢复失败（`settled.ok === false`）不补读、不清空；
同一轮最多一次兜底；不用墙钟、不轮询、不扩大缓冲、不丢弃重放事件、不放宽断言。

### 2.4 修复前后四场景（子智能体 2 在独立工作树合并 `3129284f` 后复测）

| 场景 | BASE calls | 修复后 calls | maxInFlight | 修复后终态 |
|---|---:|---:|---:|---|
| 新增待答 · 通知被淘汰 | 1 | **2** | 1 | `pendingGroupId=new`、visible、blocked |
| 新增待答 · 正常重放 | 2 | 2 | 1 | 同 H |
| 旧问题解决 · 通知被淘汰 | 1 | **2** | 1 | 空组、收起、解除门禁 |
| 旧问题解决 · 正常重放 | 2 | 2 | 1 | 同 H |

**BASE 四行 = 交接包 `latest.log`（S），FIXED 四行 = `before.log`（H）**，程序逐字段比对 10 个字段全等
（`dropped` 1/0/1/0 一致）：修复把 S 的淘汰两例精确拉回 H，且两条原本通过的场景没有变成 3 次读取。

### 2.5 既有 12 组恢复场景（`qio038-resync-recovery-probe.spec.ts`，集成树实测）

| 场景 | 期望 Δ | 修复后 Δ | 最大并发 |
|---|---:|---:|---:|
| server-loss-new-waiting | 1 | 1 | 1 |
| server-loss-resolved-answered | 1 | 1 | 1 |
| server-loss-with-replay（有效重放） | 1 | 1 | 1 |
| server-loss-buffer-dropped（前端单独淘汰） | 1 | 1 | 1 |
| server-loss-repeated-during-recovery | 1 | 1 | 1 |
| **reconnect-with-expired-cursor-resync（无新变化仍只 1 次）** | 1 | **1** | 1 |
| server-loss-replay-then-second-loss | 2 | 2 | 1 |
| server-loss-fallback-read-failed-then-retry | 2 | 2 | 1 |
| server-loss-stale-read-not-coverage | 2 | 2 | 1 |
| server-loss-same-group-collapsed-draft | 1 | 1 | 1 |
| manual-resync-no-question-check | 0 | 0 | 0 |
| **server-loss-restore-failure（失败不清空）** | 0 | **0** | 0 |

12 行 Δ 与终态和 BASE **逐行完全相同**（程序化比对 `ALL_SCENARIOS_OK_AND_UNCHANGED=true`）：修复只改了
「淘汰 + 新变化」这一种判断。

### 2.6 新增相邻对照（独立文件 `qio038-resync-order-adjacent.spec.ts`，未改原四场景）

- **a** 新变化之后已有真实读取（按序重放触发、在变化之后开始并完成）→ 兜底不再多读：BASE 与修复后均绿
  （calls=2，80 ms 安静窗口内仍为 2）。它是防「修复后过度补读」的守卫。
- **b** 变化前发出的旧读取受控挂住、变化到达后旧值才返回 → 必须再由一次读取拿到最新状态：BASE **红**
  （calls=1、终态停在旧值），修复后**绿**（calls=2、maxInFlight=1、终态为新值，且恢复结束时旧读取仍在飞）。

### 2.7 定向回归（集成树，主智能体复跑）

| 命令 | 结果 |
|---|---|
| `npx --no-install vitest run src/__tests__/qio038-resync-order.spec.ts src/__tests__/qio038-resync-order-adjacent.spec.ts --testTimeout 30000` | 2 files / 6 passed（四场景 calls 均 2、maxInFlight 1） |
| `vitest run … qio038-resync-recovery.spec.ts qio038-resync-recovery-probe.spec.ts qio038-questions-refresh.spec.ts --maxWorkers=1` | 3 files / 27 passed |
| `vitest run … questions-store.spec.ts questions-integration-store.spec.ts eventBufferOverflow.test.ts eventBufferOverflow.verify.test.ts rm-e-restore.spec.ts --maxWorkers=1` | 5 files / 33 passed |
| `npx --no-install vue-tsc --noEmit` | exit 0 |

## 3. P2 画布：最大档实测与计时口径纠正

### 3.1 口径纠正

上一版把 `round.metrics.round.taskMs`（浏览器任务执行时间）写成「整轮墙钟」。正确映射：

| 名称 | 原始字段 | 报告字段 |
|---|---|---|
| 整轮实际经过时间 | `round.wallMs` | `wallMs` |
| 浏览器任务执行时间 | `round.metrics.round.taskMs` | `roundTaskMs` |
| 浏览器脚本执行时间 | `round.metrics.round.scriptMs` | `roundScriptMs` |

`run-canvas.mjs` 的轮次汇总本就同时产出三项，缺口在 `compare.mjs` 的 `metricList`（缺 `wallMs`/`roundTaskMs`）。
现在 `compare.mjs` 显式包含三项、按 `canvas/{b,t}` 读取（`--before-target`/`--after-target`，缺省先找 t 再找 c，
历史 b/c 布局仍可用），比较 JSON / CSV / Markdown 单位一致，缺值写 null 不写 0，降幅一律用**未舍入中位数**
按 (B−T)/B 计算。三档已入库数据用新脚本 `recompute-canvas.mjs` 从 `raw-*.json.gz` 复算（脚本内无硬编码期望值）。

### 3.2 三档复算（排除预热，5 个有效轮）

| 卡片 / 分组 | wallMs B → T | roundTaskMs B → T | roundScriptMs B → T |
|---|---|---:|---:|
| 1,000 / 0 | 9,185 → 9,093（−1.00%） | 8,015.031 → 7,937.849（−0.96%） | 393.418 → 346.000（−12.05%） |
| 250 / 50 | 13,236 → 4,165（−68.53%） | 11,917.407 → 2,584.188（−78.32%） | 147.918 → 139.046（−6.00%） |
| 500 / 100 | 79,325 → 10,110（−87.25%） | 78,061.382 → 8,202.689（−89.49%） | 332.043 → 333.941（+0.57%，噪声） |

六份归档的 SHA、场景、有效轮数与交互断言全部复核通过（`recompute-canvas.md` 的 Checks 表 6/6 PASS），
与人工独立复算的校验值逐项一致。慢帧比例：1,000/0 16.0%→16.0%、250/50 16.0%→11.0%（−5.0 pp）、
**500/100 16.0%→19.0%（+3.0 pp，更差）**；内存采样（B 38.7 vs T 159.0 MB、节点 35,374 vs 70,711）
判定为采样时机差异，**不作为结论**。

### 3.3 1,000 卡 / 200 组（本轮新测，B→T 第一阶段累计）

同一台机器、同一套驱动、Edge 159.0.4402.55 headless、1600×900、DPR 1、生产构建、`--steps 0.1`、`--no-trace`，
串行先 B 后 T，测量期间无其它重负载任务；两版各 1 预热 + 5 正式轮（预热不计入中位数）。

| 指标（中位） | B（a3859413） | T（ced39250） | 变化 |
|---|---:|---:|---:|
| 整轮实际经过时间 wallMs | 663,282 ms | **17,127 ms** | **−97.42%** |
| 浏览器任务执行时间 roundTaskMs | 662,191.493 ms | 15,941.793 ms | −97.59% |
| 浏览器脚本执行时间 roundScriptMs | 656.275 ms | 588.389 ms | −10.34% |
| 首屏稳定 mountStableMs | 25,094.4 ms | 1,154.7 ms | −95.40% |
| 帧间隔 P95 | 26,676.3 ms | 708.3 ms | −97.34% |
| 最长帧 | 28,541.6 ms | 1,149.9 ms | −95.97% |
| >33.3ms 慢帧比例 | 22.64% | 16.94% | −5.70 pp |
| long task 合计 | 661,353 ms | 15,228 ms | −97.70% |
| heapUsedMB | 124.233 | 443.457 | **采样不稳定，不作结论** |
| DOM 节点 | 65,683 | 131,325 | **采样不稳定（65,669–196,149），不作结论** |
| consoleError | 0 | 0 | — |

- B 单轮约 663 秒（11 分钟），T 单轮约 17 秒；B 的帧间隔 P95 达 26.7 秒，即每帧数秒，**在 headless 渲染路径下已接近不可用**（环境记录的 WebGL 为 ANGLE / Intel Arc D3D11，非 SwiftShader；未测试桌面壳）。
- 这是**第一阶段 B→T 的累计收益**，不归属本轮的 P1 恢复逻辑修复（两者的产品代码差异清单见 `closeout-phase1.md` §5）。
- 1000/200 的内存在两版间方向相反且样本跨度六倍（T 73–454 MB、节点 65,669–196,149），与 500/100 的既有判断同一口径：
  **采样时机差异，不作为结论**；慢帧比例虽有改善（−5.70 pp）但绝对值仍 16.94%，**不宣称帧率或桌面体验已改善**。

## 4. P3 八个证据文件空白清理

只删行尾空格/制表符与文件末尾多余空行，末尾保留一个换行，保留编码、BOM、行内间距、日志内容与 JSON：

| 文件 | 诊断 | 字节 前→后 | 行数 前→后 |
|---|---|---:|---|
| e2e-S-PASS-FAIL.md | 1（EOF 空行） | 25,050 → 25,048 | 128 → 127 |
| e2e-T/PASS-FAIL.md | 1（EOF 空行） | 24,965 → 24,963 | 128 → 127 |
| questions-S-orig11.log | 12（11 行尾 + EOF） | 8,714 → 8,657 | 28 → 27 |
| questions-T-orig11.log | 12 | 8,707 → 8,650 | 28 → 27 |
| questions-S-resync.log | 13 | 17,578 → 17,492 | 29 → 28 |
| questions-T-resync.log | 13 | 17,338 → 17,252 | 29 → 28 |
| questions-S-spec.log | 3 | 18,091 → 18,087 | 245 → 244 |
| questions-T-spec.log | 1（EOF 空行） | 9,551 → 9,549 | 58 → 57 |

证明：规范化（只删行尾 `[ \t]` 与尾部空行）结果与实际新文件 **8/8 字节相等**；提交对象层面
`normalize(BASE blob) == HEAD blob` 8/8；`git diff -w --ignore-blank-lines BASE..HEAD` 对这 8 个文件空输出。
清理后 `git diff --check BASE..HEAD` 与 `git diff --check f10ea8b2..HEAD` **均无输出、exit 0**
（清理前 `f10ea8b2..HEAD` 为 56 条诊断：48 条 trailing whitespace + 8 条 EOF 空行，全部落在这 8 个文件内，没有第 9 个文件）。

## 5. 未验证 / 边界（诚实声明）

- **未跑全量**：`npm test`、无过滤 vitest、后端 pytest / `run_backend_suite.py`、整套 E2E、仓库 CI 脚本、
  GitHub Actions 手动工作流一律未执行；本报告的「通过」都指 §2.7 列出的定向文件与 §2.5 的场景。
- **未触发 CI**：推送 HEAD 带 `[skip ci]`；没有用 rerun / workflow_dispatch / PR / 第二次 push 验证，
  也没有把上一轮 #476 的绿灯算作本轮结果。
- P1 的验证层级是 **App 集成层**（真实 App.vue + 真实 Pinia 的 events/questions/restore，只替换 SSE 传输与外部 HTTP），
  没有真实后端 SSE 抖动与真机浏览器证据；`readSeq` 只增、`resetForTest()` 不清零（无测试依赖该值）。
- 画布只有 headless Edge 159（1600×900、DPR 1、生产构建），**不是** Windows 桌面 / Tauri 安装版帧率；
  绝对毫秒受本机后台负载影响，结论只取同机、同工具、同夹具、同参数的 B/T 对照。
- 慢帧比例在 500/100 上反而 +3.0 pp、1000/200 的内存与节点采样不稳定，因此本轮**不宣称**帧率或桌面体验改善，
  只宣称 wallMs / roundTaskMs 的下降。

## 6. 实际执行的命令与次数（主智能体统计）

| 类别 | 内容 | 次数 |
|---|---|---:|
| 定向 vitest | 四场景 + 相邻对照；恢复三件套；存储/缓冲相关五件套（子智能体 2 另做 BASE 基线） | 见 §2.7 |
| 类型检查 | `npx --no-install vue-tsc --noEmit`（集成树） | 1 |
| 画布实测 | `run-canvas.mjs` s1000x200：B 5 轮（4,610 s）+ T 5 轮 | 2 次进程 |
| 数据复算 | `recompute-canvas.mjs` + `canvas-check.py` + `compare.mjs` | 3 次进程 |
| 全量测试 | — | **0** |
| CI / 工作流 | — | **0** |
| 推送 | 最终一次 `git push origin HEAD:refs/heads/perf/qio-038-phase1` | **1** |
