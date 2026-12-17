# QIO 0.3.8 第三阶段 B 最终轻量化验收 — 独立复核（最终）

- **日期**：2026-12-17
- **复核者**：独立新复核者（reviewer-final；未参与本轮生产代码、测量/桌面脚本或数据采集实现）
- **方式**：仅只读检查最终 JSON/日志、git 与文件哈希，并做小算术复算；未运行浏览器、桌面、测试、构建、性能或内存测量，未启动服务。只写了本文件，未改其他文档、脚本或代码。
- **复核对象**：`docs/performance/phase3b-final.md`、`docs/status.md` P131、`docs/performance/phase3b-data/final/**`；以及本地 `D:/qio-dev/QIO_Phase3B_Closeout/raw/final-formal-BT-isolated/`、`raw/final-desktop7/`、`raw/final-short-check-180d/` 与 `raw/final-*.log`。

## 结论

- **在重新确定的轻量化验收范围内：支持。** 报告的主数字可由 raw 独立复算；身份/隔离/清理/测试数与范围声明与证据一致。此结论是只读证据复核，**不是独立重跑**。
- **未验证 / 主动取消**：60 分钟耐久与长期泄漏（NOT VERIFIED / OUT_OF_SCOPE）、D0–D5 完整矩阵、≥10 样本、P95、全量测试/CI、新构建、同机桌面 B/T 对照（NOT_TESTED）。3 分钟短时 PASS 不得表述为长期耐久。
- **未发现影响结论的重大数据不一致。** 有两项需在最终提交前处理的非阻断文档/元数据问题：独立复核仍链接/标注为旧的 INITIAL 稿；`frontendTree` 哈希不能按当前可重建状态复算命中（详见 §6）。两者均不改变生产源码未变、性能数字与 PASS 结论。

## 1. 身份、构建与证据来源

- 只读 git：`HEAD = S = e5232607e777f680ad1487c18638bc306f64dc8a`；`T = 89f66129c08367a5ff62e3e0a226d54547c47ce5` 是 HEAD 祖先；`B = 940f95fd2779a7eab06fac6c712c61b68ed4c18a`。`git diff --stat 89f66129..HEAD -- frontend/src backend/src src-tauri` 为空；两端 `frontend/src` git tree 均为 `0d2f8189…`、`backend/src` 均为 `c1e5fbaa…`。工作树只有 docs 与 2 个测试文件改动（`irl-verify-panzoom-draft.test.ts` 修改、`phase3b-final-card-interactions.test.ts` 新增）。**“本轮生产源码未变”成立。**
- 独立重算 dist 树（path+NUL+hex+newline）：B = 429 文件 / 20,027,490 B / `cf6109f3…e98c1`；T = 429 文件 / 20,114,318 B / `efec55a3…b25c9c`，与 build-identity/raw 一致。隔离目录中 exe SHA-256 `4b29ad43…ec4d5`、sidecar `d3bbe07c…98df5` 实算一致；6 张截图 SHA 全匹配；build-identity 所列 8 个 harness 文件 SHA/字节数全匹配。
- 来源链：final 的 `performance-B.json`/`performance-T.json` 与 raw 同名文件逐字节相同；`performance-summary.json` 的 `scenarios` 与 raw.summary 相同，`comparison` 为 raw 汇总的校准/扩展版（`comparisonNative` 与 raw.summary.comparison 完全相同，且 15 项数值经复算一致）。`desktop-summary.json` 与 `raw/final-desktop7/desktop-summary.json` 逐字节相同。`short-memory-summary.json`/`short-memory-operations.json` 与 `final-short-check-180d` 的 short-summary 与 operations 相同。未发现旧 closeout 数据被当作本轮。
- 正式 `raw.json`：24 samples = 6 warmup + 18 formal；全部 `valid=true`、`invalidReasons=[]`、`errors=[]`、`pageErrors=[]`；`formalDataComplete=true`、`warmupAllValid=true`、`dataStatus=COMPLETE_VALID_3_PER_VERSION`、`errors=0`。每场景每版 1 warm + 3 正式、round 1..3；每场景顺序 B warm→T warm→B1→T1→T2→B2→B3→T3。
- 24/24 逐样本 `servedVersion`/`servedUrl`/`servedDist` 与版本一致：B→`…/build/dist-B` + `http://127.0.0.1:56817`；T→`…/build/T` + `http://127.0.0.1:56816`；无交叉静态源。18 个正式样本的 drag/pan/zoom 各 `verification.ok=true`、`reasons=[]`（共 54/54 动作通过），drag 实际位移 `{dx:12,dy:0}`；资源核算 `expectedVisible=20`、`missingCount=0`、`duplicateCount=0`、`coverageComplete=true`。

## 2. 正式浏览器 B/T：15 个中位改善比例（独立复算）

公式 `(B−T)/B×100%`；每格中位取自该场景该版 3 个正式样本（warmup 不计）；均与 `comparison`/`comparisonNative`/报告表一致（到 2 位小数）。

| 场景 | 指标 | B 中位 ms | T 中位 ms | 改善 |
|---|---|---:|---:|---:|
| L1 100 卡 | 挂载首绘 | 164.8 | 151.4 | +8.13% |
| L1 | 挂载稳定 | 210.4 | 168.4 | +19.96% |
| L1 | 拖动 | 505.5 | 480.9 | +4.87% |
| L1 | 平移 | 457.4 | 421.8 | +7.78% |
| L1 | 缩放 | 380.7 | 309.9 | +18.60% |
| L2 500 混合 | 挂载首绘 | 966.3 | 246.4 | +74.50% |
| L2 | 挂载稳定 | 12039.7 | 610.0 | +94.93% |
| L2 | 拖动 | 1945.3 | 863.3 | +55.62% |
| L2 | 平移 | 2206.7 | 605.8 | +72.55% |
| L2 | 缩放 | 1166.3 | 511.6 | +56.13% |
| L3 1000 卡 | 挂载首绘 | 955.0 | 181.4 | +81.01% |
| L3 | 挂载稳定 | 1118.6 | 250.5 | +77.61% |
| L3 | 拖动 | 1632.9 | 872.4 | +46.57% |
| L3 | 平移 | 1767.1 | 541.1 | +69.38% |
| L3 | 缩放 | 1242.8 | 502.4 | +59.58% |

15/15 原始三样本/中位/比例已从 raw 复算并核对通过；另复核了 27 个次级 component 中位（firstResponse/inputTrajectory/maxFrameGap），均与 summary 一致。L2 `imageReadyMs` 中位 B 967.1→T 246.4 与报告一致；L1/L3 为 null（不适用）。**n=3 仅作描述性中位，不是 P95/显著性结论**；例如 L2 B `boardStableMs=[10854.1,12039.7,21205.3]`、heap 三样本 `[48700532,105697692,105724156]` 波动很大，报告已保留并提示。

**资源中位（正式样本初始稳定、强制 GC 后；独立复算，全部匹配）**

| 场景 | heapUsed B→T (B) | domNodes | liveDomNodes | listeners | fullMounted | litePainted | expectedVisible | missing/dup |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| L1 | 14,261,092→10,964,164 | 4761→1242 | 1664→465 | 1910→675 | 100→20 | 0→0 | 20→20 | 0/0→0/0 |
| L2 | 105,697,692→18,801,236 | 38343→1804 | 15650→742 | 13879→826 | 500→20 | 0→0 | 20→20 | 0/0→0/0 |
| L3 | 64,004,184→17,509,176 | 44361→1242 | 15164→465 | 17210→675 | 1000→20 | 0→0 | 20→20 | 0/0→0/0 |

（报告 MB 为十进制 MB；14.26→10.96 / 105.70→18.80 / 64.00→17.51 均对。）正式初始 100% 时 T `litePainted=0`、fullMounted=20，与“轻量层只在低倍/短时/桌面场景出现”的口径一致；短时与桌面确实有 lite 命中。

**负向/边界项（核对报告是否如实）**

- `boardEnterMs` L3：B 正式 `[26.1,27.3,936.0]` 中位 27.3；T `[50.8,41.7,90.9]` 中位 50.8；+23.5ms、+86.08%。超过 15% 但绝对差 <30ms，**不满足“同时 >15% 且 >30ms”**，报告明确披露并引用该门槛。补充观察：B 的 936.0ms 单值使该中位差本身不稳健（报告未列该单点，但未删样本；T 均值反低于 B）。
- `appStartupMs` L2（不在 summary comparison，仅报告 §3 披露）：B 正式 `[380.7,387.7,581.2]` 中位 387.7；T `[671.7,392.9,577.9]` 中位 577.9；+190.2ms（+49.06%）；两版原始区间大幅重叠（392.9–581.2），预热 B 520.6→T 405.5 反向。报告如实写了中位差、原始样本、重叠与“非 10.4 必需操作指标、不据此宣称改善、未追加配对采样”。**若把同一门槛机械用于该附带指标的中位数，会满足 >15% 且 >30ms**；但报告按任务书口径将其列为附带观测。只读材料中未找到可核的任务书正文，故我不能独立裁定“必需指标”清单——此点按“已披露、口径依赖”记录，不判为隐瞒。
- 其余次要指标（boardEnter L1 45.1→41.5、L2 52.9→26.5；boardDataReadyToPaint 三场景改善；firstResponse 等 27 项）复算与 summary 一致。

## 3. Windows 桌面 W1/W2（真实 Tauri Release + WebView2）

- `desktop-summary.json`：`ok=true`、`result=PASS`、`isTauriRelease=true`、`notChromium=true`、`scope` 明写不含同机 B 桌面对照。两个场景均为 T 的 Release（sourceCommit 89f66129）；WebView2 命令行含 `msedgewebview2.exe --embedded-browser-webview=1 --webview-exe-name=qio-T.exe`，CDP `Browser=Edg/159.0.4402.55`，页面 `http://tauri.localhost/#/`。**不是 headless Chromium**。
- exe/sidecar 哈希见 §1（隔离副本实算一致）。隔离：W1/W2 各自 `data-W1/2`、`webview-W1/2` 目录且存在；`webviewIsolated=true`；启动前 otherQio=[]；结束时 `allOwnedPidsExited=true`、`remaining=[]`、`otherQioRemaining=[]`。每场景 owned tree = 1 qio-T + 6 WebView2 + 2 qio-backend + 1 conhost，共 10。
- **W1**：`ok=true`、`errors=[]`、`pageErrorCount=0`、`wrongNewCards=[]`。20 DOM 卡；拖动 f00001 x 80→98（Δ18=expected，saved，view 未变）；zoom 到 0.324652 后 lite 72；点击 f00002 的 Pinia `store.selection=[f00002]`、UI 选中一致（`fullCardsAfter` 对应 selected=true）；恢复 scale 1；编辑 f00002 保存 219ms；切对话再进入后 100 张/ID 一致、其他卡不变、pageErrors=[]。资源：JS heap 18,345,124 B、DOM 2821、listeners 1237；RSS/private 分类值与报告逐个一致（qio_main 54,337,536/25,378,816；webview2 1,203,916,800/967,143,424；backend 292,044,800/761,450,496；other 7,647,232/1,269,760）。
- **W2**：`ok=true`、`errors=[]`、`pageErrorCount=0`。500 张（text 167/reply 168/file 165）、50 组、50 连线、83 图片文件名卡、2 张 512×512 封面 complete 2/2、初始 DOM 20；pan Δ(42,26)、scale 0.324652；viewAll→scale 0.063649、expectedVisible 500、lite 500、593ms；lite 点选 f00005 Pinia/UI 一致；低倍拖动 scale 0.063649，x 1136→1198.844639，actual dx 62.844639 vs expected 62.844664（保存成功）；恢复 0.94708（12 次滚轮）；编辑 f00001 保存 297ms；重进 500 张/ID 一致、其他卡不变、pageErrors=[]；RESET→可读 14391ms（报告注明含刻意等待、非纯渲染值）；资源：heap 43,004,128 B、DOM 7325、listeners 2313；RSS/private 分类值一致（qio_main 66,396,160/32,182,272；webview2 1,713,430,528/1,456,500,736；backend 303,353,856/772,890,624；other 7,634,944/1,236,992）。
- 6 张截图在 final/screenshots 与 raw/final-desktop7/w1|w2 均存在、SHA 与 bytes 全匹配。报告 §4/§6 明确写“没有桌面同机 B/T 对照 / NOT_TESTED”，未发现以浏览器 B/T 冒充桌面 B/T 的表述。
- 排除的尝试：`final-desktop1–3` 为 FAIL_OR_PARTIAL；`final-desktop4–6` 虽 `ok=true` 但 W2 `errors` 有 1 条；最终只引用 `final-desktop7`（W1/W2 errors=[]）。这些前序尝试未被计入。

## 4. 180 秒短时检查

- `elapsedSec=182.016`、`exitReason=deadline`、`deadlineReached=true`、`loopElapsedSec=180`；`totalOps=113`、`successfulOps=113`、`failedOps=0`、`invalid=0`、`failureReasons=[]`、`pageErrors=[]`、`cleanupOps=0`。`short-memory-summary` 与 180d raw.summary 完全一致，operations 113 条与 raw.operations 完全相同。
- 由 operations 独立重算 byKind：**pan 13/13、zoomOut 13/13、liteDrag 13/13、restoreZoom 13/13、normalDrag 13/13、viewAll 12/12、restoreNormal 12/12、enterConversation 12/12、reenterBoard 12/12**；9 类 required 全部 `ok=true`，`allRequiredCategoriesSucceeded=true`。
- `liteDrag` 13/13：均有 `targetCardId`、`targetMode=lite`、`scale`（0.40657 或 0.401495）、`beforePosition`、`afterPosition`、`expectedDelta`、`actualDelta`、`success=true`、`failureReason=null`；`verification.ok=true` 且无 reasons/pageErrors；逐条数值自洽（示例 f00005，scale .401495：x 1171.6768→1191.6023，expected +19.9255，actual +19.926）。
- 资源（H0/M1/M2/E；仅 H0/E 强制 GC；H0 在 scale 1，M1 0.401495，M2/E 0.987519）：

| 样本 | elapsed s | heapUsed B | domNodes | liveDOM | listeners | full/lite | expected | missing/dup |
|---|---:|---:|---:|---:|---:|---|---:|---|
| H0 | 0 | 17,586,168 | 1796 | 734 | 816 | 20/0 | 20 | 0/0 |
| M1 | 61.563 | 75,821,676 | 10209 | 634 | 7124 | 0/20 | 20 | 0/0 |
| M2 | 122.079 | 79,936,612 | 11911 | 741 | 8499 | 20/0 | 20 | 0/0 |
| E | 182.016 | 26,642,608 | 1846 | 741 | 828 | 20/0 | 20 | 0/0 |

  H0→E：heap +9,056,440 B、domNodes +50（+2.78%）、liveDOM +7、listeners +12（+1.47%）；4 个样本的上述字段全部与 summary 一致。M1/M2 是不同缩放状态且未 GC，报告未将其当泄漏趋势。
- 报告与 summary 均明确 `longTermDurability=NOT VERIFIED`，多处写“不是 60 分钟耐久/长期无泄漏证明”，未把短时 PASS 说成耐久。
- 早期试跑已排除：180（181.172s，45 ops/31 成功/14 失败，FAIL）、180b（182.031s，162 ops/141/21，FAIL）、180c（raw 无 summary，errors 含 fatal 连接被拒）。最终仅用 180d，报告 §2 亦如实写了 3 次失败试跑未计入。说明：ISO 起止 18:27:24.104→18:30:45.184 与 `elapsedSec` 182.016 有约 0.23s 记录时点差（loopStart 18:27:42.941 起算），不影响“约 180 秒”判定。

## 5. 定向回归与文档一致性

| 项 | 独立核对结果 | 证据 |
|---|---|---|
| 前端定向 | 16 个 test 文件、158 tests passed、0 failed、0 skipped；文件行用例数求和=158 | 解码 `raw/final-frontend-targeted.log`（UTF-16LE）末尾 `Test Files 16 passed (16)` / `Tests 158 passed (158)`，无 FAIL/skip 行 |
| 三历史文件 | infinite 4 + irl 3 + fix025 24 = **31**，全 passed | 同日志逐文件行 |
| 新 I01–I14 | 10 个 test（I01–I05 合 1 项，I06–I14 各 1 项），10/10 passed；覆盖 I01–I14 | 同日志 `phase3b-final-card-interactions.test.ts (10 tests)` |
| vue-tsc | exitCode 0，`diagnostics: none`，日志 0 字节 | `raw/final-vue-tsc2-result.txt`、`raw/final-vue-tsc2.log`（旧的 `final-vue-tsc.log` 是修复前失败记录，未用作最终引用） |
| Python 工具单测 | `Ran 33 tests … OK`；33 个 `... ok`；contract 11 + core 17 = 28，lightweight_test 5；baseline 日志 `Ran 28 … OK` | `raw/final-python-tools.log`、`final-python-tools-baseline.log` |
| check-docs / diff-check | `文档一致性检查通过（140 个里程碑条目）`；`git diff --check` 退出 0 | `raw/final-check-docs.log`；本次复核重跑只读 `git diff --check` |

`regression-summary.json` 的计数、日志路径、变更清单与上述日志一致；`docs/performance/phase3b-final.md` 的 15 个表值、资源表、W1/W2 与短时数字逐项可对上 summary；`docs/status.md` 顶部 P131 的 B/S/T、24/24、16/158、31/31、33 tests、短时 182.016/113、取消项表述与报告一致；final/README 的目录说明与文件一致。

## 6. 不一致 / 待修正项（均为非阻断）

1. **独立复核仍指向旧的 INITIAL 稿（需 Lead 最终提交前改链接）。** `phase3b-final.md:155`、`final/README.md:15`、`docs/status.md` P131 均指向 `independent-review.md`；该文件开头自述“初步复核（INITIAL）—— 未完成最终数据复核，不写 PASS/DONE”，末尾仍是待办清单；`regression-summary.json.independentReview.status` 仍为 `pending-final-update-at-commit-time`。本文件（`independent-review-final.md`）是新的最终复核，Lead 应把上述引用/状态改到本文件，否则“最终报告已含最终独立复核”的字面自相矛盾。**这是文档状态问题，不是数据错误。**
2. **`frontendTree` 哈希不可复算/口径混用（元数据）。** performance-B/T/summary 的 `buildIdentity.frontendTree=c498f588…` 未能用当前工作树 tree_manifest（`d118aa66…`，含新增测试）、去掉新增测试的重建（`50c85b6a…`）、HEAD 提交的 tree_manifest（`9cac60eb…`）或 git tree（`0d2f8189…`）复算命中；`build-identity.json.currentWorktreeFrontendTreeIncludingTests=0d2f8189` 也不反映当前工作树。报告同时用 `0d2f8189`（git tree）与 `c498f588`（tree_manifest）但未说明算法差异。生产源码未变已由 commit/tree/dist 哈希独立确认，故不影响结论；建议最终提交前更正该字段/说明采集时点，避免把测试工作树哈希当生产身份。
3. **试跑目录自身的 summary 状态有误导可能。** `final-formal-BT-INVALID-shared-static-T/performance-summary.json` 的 `dataStatus` 仍为 `COMPLETE_VALID_3_PER_VERSION`（无 served* 字段，B fullMounted=20 与 T 相同，可辨为共用 T 静态源）；该目录未被 final 引用，但仅靠目录名“INVALID”。同样，`final-desktop4–6` 的 `ok=true` 却有 W2 error 1，最终只采用 7。建议靠目录隔离即可，切勿误引。
4. **范围表小项**：`P95` 仅在正文三处写“不是 P95”，未单列进 §6 的 OUT_OF_SCOPE 行；“新 Tauri 构建 0 次”在 §1 写明、新安装包在 §6 行，但无单独“新构建”行。按现有文字没有把其声称为 PASS，属表述可再显式化。

## 7. 限制

- 本次为**只读桌面复核**：没有重跑浏览器 B/T、桌面 W1/W2、180s、vitest/vue-tsc/Python 单测或 `check_docs.py`（只读了其日志）；没有重新构建 dist/exe。数字可信度依赖 raw 采集时脚本的正确性（本轮复核核对了字段/identity/统计口径，但未审计全部测量脚本实现）。
- 只有 3 个正式样本/版本（n=3），结论为描述性中位数；不能推出 P95、显著性、长期趋势。L2 boardStable/heap 等方差很大，报告已如实标注。
- 未独立定位任务书正文；关于“10.4 必需操作指标”与“同时 >15% 且 >30ms”的门槛归属，依赖报告/Lead 的转述，只核对了数值与报告是否披露。
- 未复核 raw 中未涉及本轮最终结论的历史目录（只确认它们未被 final 引用）；未验证桌面 GPU 专用内存（报告只记 WebGL renderer，未声称 GPU 内存）。

**复核结论复述：在轻量化范围内支持；重大不一致未发现；需修正独立复核链接/状态与 frontendTree 元数据；长期耐久、完整矩阵、同机桌面 B/T、全量/CI/新构建均仍未验证或主动取消。**


---

## Lead 提交前处置记录（不改变复核者结论）

- 已将该复核定为 canonical `independent-review.md`；原 Agent D INITIAL 初稿归档为 `independent-review-initial.md`，不再作为最终结论。
- `build-identity.json` / `performance-summary.json` 的 `frontendTree` 已从不可复算的 c498f588… 更正为 T 的 git tree 0d2f8189…（算法已注明），并把当前含新增测试的工作树 manifest d118aa66… 单独记录；见 §6 的更正说明。
- §6 已加入 P95/置信区间 NOT_TESTED 与“本轮 0 次新 Tauri 构建”两行。
- 旧的回归摘要独立复核状态已更新为 final-completed；D 初稿中的 INITIAL 状态仅作为历史记录保留。
