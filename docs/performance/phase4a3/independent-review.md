# QIO 0.3.8 Phase 4A3 — 独立审查与优化必要性评估（Agent E，最终版）

> **状态：最终独立复核（2026-12-21）。** 审查对象为 Lead 正式交付的 A1 固定源码实测、`docs/performance/phase4a3/` 原始 JSON、补充诊断以及 Lead 的 `results-summary.json`、`REPORT.md`、`opening-performance.md`、`interaction-performance.md`、`resource-lifecycle.md`、`comparison-corrections.md`、`phase4b-recommendations.md`、`phase4a-closeout.md`。Agent E 只做了只读静态阅读、原始数据独立复算和本文写入；**没有**启动浏览器/桌面应用/后端、运行测试、性能测量或构建，没有改生产、正式测试、配置、依赖、锁文件或工作流。预审版中被证实的内容保留，结论以下文为准。

## 1. 结论摘要

1. **受测身份与口径：源身份为 A1 固定版 `5996e4a4c6e5c5c5e58ca2aa56c0d7c32329fb9f`；未夹带 A2。** 但正式 raw 与 `results-summary.json` 没有构建时 `distTreeSha256`、后端进程可执行文件/源码摘要等字段；正式评测记录的 `baseline` 只是常量字符串。你告知的 `dist-B-5996e4a4`（429 files、tree sha256 `2fe7e10e…6a6fb`）未能从只读 raw 复核（只读旧 A1/A2 acceptance 工作目录的 `dist-B` 等不是本轮产物；正式 raw 未带本轮 dist 树 hash）。**“dist-B 未改、实测确实由它提供”属于 UNVERIFIED 过程声明，不推翻源身份，但不应写成独立 raw 已验证。** 本轮测的是 **Chromium headless（Chrome 159）+隔离真实 A1 uvicorn**，不是 Tauri 桌面，不是完整安装包，也不是全量测试/CI/耐久。
2. **13 个正式轮原始数据均存在且 `valid=true`、`invalidReasons=[]`、`errors=[]`、`pageErrors=[]`；按记录的有效性标准成立。** 独立重算 S0–S3 的 T0–T9/中位数/偏差、S2/S3 全部正式 rAF 分段统计、所有轮监控 CPU/RSS 与 S4 三轮原始打开/资源计数均与 `results-summary.json` 一致（浮点显示舍入除外）。没有发现影响结论的篡改、数值错误或场景混用。
3. **测量边界是结论等级的一部分。** T0 是捕获阶段 `isTrusted=true` 的 Playwright 点击，但 Playwright/CDP 自动化本身有调度延迟；没有 T6 真实可操作毫秒。补充 CDP 是另一个非正式会话，只证明“T8 左右能真实平移/选中”，不能与正式 T0–T9 合并。S0 两次到 7 s `maxDurationMs` 退出并只到 T4 是设计行为，不能把 490.15 ms 当“空板可交互/全部加载完成”。S3 的 T8 是 `empty=true,targetImageCount=0` 的空集即时记录，**不能当图片 ready**；只有 T5/T9 可作纯文字时间参照。正式 Playwright 每段输入仅约 5–10 个事件（见后文），所以“正式口径平滑”不等于密集/真实用户输入都平滑。
4. **最有证据的优化对象是跨 Lite 阈值（100%→约 29% 的 Lite 进入、约 29%→100% 恢复）。** S2 正式三轮进入 Lite max 62.5/90.3/97.3 ms（>50ms 2/6/3、LongTask 1/3/1、最大 59/94/71 ms）；恢复普通 max 55.9/62.5/76.2 ms（>50ms 4/4/2、LongTask 1/1/1、最大 65/71/85 ms）；S3 无图对照也各有一个 53/77 ms 级 LongTask 但幅度较轻。**现象可确认在这个场景有重复的毫秒级帧间隙；具体工作占比、普通用户是否感到明显卡顿、优化能省多少是推断/未证实。** 我同意 **B1 P1 值得优先小范围立项，但应先短时 trace 再做最小改动**；不能凭此直接重写渲染架构或承诺消除“500 ms 卡顿”。
5. **B2（首开默认板前置加载）是合理的 P2 小课题，不是 P1 或已证实收益。** 原始时间线证明目标 state GET 在默认板 state/全套请求之后，T1→T2 约 0.12–0.22 s、T2→T3 约 0.25–0.33 s；默认板请求不是目标附件请求，不能描述为多余图片传输。首开 8 个目标附件恰好一次读取无错；S1/S2/S3 轮内附件集合/数量与平台可见卡片一致。是否可以把默认板等待移走/并行、能省多少受 topic 就绪、后端热态与竞态影响，**HYPOTHESIS/UNVERIFIED**，小范围原型/前后测再决定。
6. **B3（高密度 CDP 输入/停止输入后的懒加载长帧）仅支持 RESEARCH，不应直接排期。** 非正式 CDP 诊断中真实 S2 平移 P50 27.8–34.7 ms、>33.3ms 比例约 37.5%（144 帧 54 个）而同输入纯静态 HTML 98% 以上帧 ≤33.3 ms（只有一次 145.7 ms 瞬时尖峰，其他 repeat 为 0/8.7–10 ms）说明并非“CDP 本身必然让所有页面慢”，但 S2 高频与正式 Playwright 的输入频率/并发请求/时刻不同；**因果不可从两场景直接定**。诊断的 `post-stop-recovery` 有 ≥33.3ms 8 帧、2 个 52ms LongTask，但 `fetchCalls` 中的批量附件读取发生在该段前的 Lite/恢复附近，诊断没有保存逐帧与逐请求的配对时间线，**不能断言这些长帧就是图片懒加载造成**；只能写 OBSERVED 的相关窗口，归因/普通用户影响 UNVERIFIED。
7. **资源结论：不确认泄漏，不确认 memory 积累，不鼓励再建缓存层。** S4 同文档三轮每轮退出都重新读 8 次/22,272,382 B（新页面池，正常生命周期），退出 DOM 0 / active URL 0 / active Blob 0，主动对象 URL 账 108 created=108 revoked；普通显示 ImageBitmap 0/0（Lite M6 时每轮 20/20、open 0）。退出后 JS 堆/进程组 RSS 有偏高与波动，**不能证明趋势单调或长期无泄漏**；GPU/VRAM、GC 时机、磁盘/硬缺页未测。owned RSS 是进程组工作集**求和，含共享页重复计，非独占物理内存**；资源监控只按 0.4 s 采样漏短峰。监控自身 Python RSS 50–55 MiB（单列 measurement_python）、CPU 自己估计约 90 多单核% 被 monoitor 排除 owned 但仍消耗物理机资源；不能把 owned CPU/RSS 说成“含全部工具自身”，也不能把系统整机 CPU（含工具）说成应用 CPU。
8. **证据等级校正/建议。** 我同意不进 4B 的其他项：完整 A2 重启、新派生磁盘缓存/Pillow/多档状态机、再建“重复读取缓存层/后台清理”、大架构重写都无本轮证据支持；简化版前端解码/驻留只有间接对比证据、无实现版本，仅 RESEARCH/DEFER。Lead 把 B1 写为“主要成因 OBSERVED”、把 B2 写为“时间线 OBSERVED、收益 HYPOTHESIS”、B3 RESEARCH 的方向大体正确。**建议把“用户能感知顿一下”“S2 明显更重说明与图片显示/释放相关”“约 125 ms 为用户级卡顿”等口吻明确标为推断；不要称 L1 的 `wait_normal` 是 544.6 ms 那个值（首轮是 465.8，三元重排为 405.4/575.9/544.6），T7→T8 应写 94–310 ms（不是 94–205）。** 详细见 §8。

## 2. 独立复核的方法与身份

- **方法**：只用 Python 标准库只读 JSON/JSONL；从 `data/S{0..4}/r*/round.json`、`opening.json`、`reenter-snapshot.json`、`interaction-export.json`、`resource-*.json`、`monitor.jsonl/summary.json`、`evidence/**` 原始字段与 `history-recompute.json`/历史 raw 逐项重算并与 `results-summary.json`/Lead 文档对照。复算脚本见 `scripts/review_recompute.py`（仅读数据，默认不写文件）；本报告是本轮唯一修改的独立审查文件。没有采用 Lead 的摘要作为测量源。
- **只读身份（开工/最终仍成立）**：

| 角色 | 固定 HEAD | 本轮用途 |
|---|---|---|
| 交付 `perf/qio-038-phase4a3` | `5996e4a4c6e5c5c5e58ca2aa56c0d7c32329fb9f` | 每轮 raw `baseline/version` 均指向它；A1 worktree HEAD 一致；开工工作树干净 |
| A1 `perf/qio-038-phase4a1` | 同上 `5996e4a4…` | 唯一生产来源（逻辑无改动） |
| A2 `perf/qio-038-phase4a2` | `e96bb8c336c53ffaa3dcfeec5f5f144f9744de8f` | 未包含（`merge-base HEAD A2 == HEAD`、A2 专属 `image_preview*.py`/`imageResolution.ts` 不存在；相对 A1 的 diff 全是 A2 增量） |
| 历史对比 `perf/qio-038-phase4a-comparison` | `b821848f64bcdfd629bfdc9faf743543edacebd1` | 只作历史更正资料，不并入当前测量 |

- **环境（raw/browserVersion/监控）**：Win11 x64、Intel Core Ultra 9 285H、16 逻辑核、物理约 33.82 GB（31.5 GiB）；Chrome headless 159.0.8154.112（Playwright Chromium；不是 Edge/不是桌面）；1656×1026、DPR 1、实际 `.board-viewport` 1600×900；每正式轮新 Chrome、新隔离后端、seed 重建（S4 例外：同 Chrome/同后端/同文档三轮，从新的隔离 S4 data clone 出发，不是复用 S2 数据目录）。DPR/可见性 raw 显示 visible。
- **构建/后端 artifact 身份缺口**：raw 每轮有 `baseline`、`version='A1'`、seed data hash、浏览器版本与 monitor PIDs，但没有 `distTreeSha256`/后端源码 hash；只读当前文件不能证明历史测量时使用你告知的 dist-B hash。A1 固定源码本身的问题 1/2 已确认；该项保留为流程证据 HYPOTHESIS，不计为已证伪。

## 3. 独立复算结果（原始数据直接重算）

### 3.1 轮次、有效性、S0 特殊边界

| 场景 | 正式轮（原始文件） | 有效性（round/opening/other） | 说明 |
|---|---|---|---|
| S0 空板 | 2（r1/r2） | round.valid=true；opening.valid=null 无全 15 校验（S0 特殊路径）、T0–T4 存在，M1 后 boardSurface=true | 两次 state.phase=timeout/timeoutReason=maxDurationMs/samples=983；T4 后无卡片故无 T5/T7/T8/T9，7 s 配置到期自然退出；应称“到 T4 挂载超时退出”，不是通过全图指标 |
| S1 日常混合 | 3（r1..r3） | opening.valid 全 true、16 checks 全 true；S1 重进 valid 全 true；round.valid 全 true | T0–T9 均存在；首屏 8 附件集合正确；重进 T8/T9 存在 |
| S2 中等板 | 3（r1..r3） | opening.valid/16 checks 全部 true；round.valid=true | T7/T8/T9 都有；gestures 7 段均 ok=true（首帧丢弃1、hidden/nonpositive=0） |
| S3 纯文字对照 | 2（r1/r2） | opening.valid=true；T7 checksN_A、T8 空集；round.valid=true | S3 无图，T8 是空集 vacuous；只有 6 段（无 drag-image），不得把它当图就绪/全套 T5–T9 |
| S4 同文档三轮 | 1 组 3 轮 | round.valid=true，三个 cycle.valid=true、opening phase=settled、T8/T9 存在 | 不是三轮独立浏览器；汇总写 2+3+3+2+3 个 cycle（13 轮/一组）需明确不把三 cycle 当 3 个独立 formal round |

- 13 个正式 round（S0 r1-2、S1 r1-3、S2 r1-3、S3 r1-2、S4 cycle1-3）均无无效采样；`valid=true` **仅表示按设计可计入描述性统计**，不表示性能达标/目标通过。预期 S0 无 T5-T9、S3 无 T7 与 `empty T8` 不是错误，也不能补零/补时间代入。

### 3.2 打开时间（`opening.relativeMs` 从同页 T0 计算；逐样本重算与 `results-summary.json` 一致）

| 指标 / 场景 | S0 | S1 | S2 | S3 |
|---|---:|---:|---:|---:|
| T1（路由开始） | 319.9/247.0 → 中位 283.45 | 271.3/315.2/403.0 → 315.2 | 291.7/414.1/337.3 → 337.3 | 308.9/353.9 → 331.4 |
| T2（目标 state GET 发出） | 473.0/393.0 → 433.0 | 431.1/468.4/564.6 → 468.4 | 461.7/564.2/487.0 → 487.0 | 484.6/501.8 → 493.2 |
| T3（目标 state 正文读出） | 521.3/459.0 → 490.15 | 679.3/711.5/783.5 → 711.5 | 716.8/861.6/718.9 → 718.9 | 674.7/646.0 → 660.4 |
| T4（首 rAF 非零板/viewport 挂载） | 521.3/459.0 → 490.15 | 679.4/711.5/783.5 → 711.5 | 716.8/861.7/719.0 → 719.0 | 674.9/646.0 → 660.5 |
| T5（首个可见满卡 rAF） | N/A | 681.1/712.9/784.9 → 712.9 | 718.9/862.9/719.9 → 719.9 | 675.7/646.7 → 661.2 |
| T7（首个目标图 decode-ready） | N/A | 796.8/858.1/934.9 → 858.1 | 847.9/999.9/831.1 → 847.9 | N/A |
| T8（所有目标可见图 ready 连续3帧） | N/A | 934.5/1052.3/1075.6 → **1052.3** | 1158.1/1136.8/1068.2 → **1136.8** | N/A（empty 记录 675.8/646.9） |
| T9（稳定后 300ms 安静） | N/A（timeout） | 1226.3/1343.8/1367.3 → 1343.8 | 1357.8/1414.6/1287.8 → 1357.8 | 980.5/969.9 → 975.2 |

- **T5 是“首次观察到有可见卡片的 rAF”，不是完整可操作或图片完成。** T5 抽样详情 `cards` 显示多数图 `decoded='pending'`/`no-element`，T7/T8 才逐图 ready；T4/T5 同帧或 1–2 ms 差距。T5→T8 逐轮差重算：S1 253.4/339.4/290.7 → 中位 290.7；S2 439.2/273.9/348.3 → 中位 348.3。**T5 与 T8 的时间差不能全归因于图片解码**（还含卡片绘制/布局/异步更新）。
- T5/T8/T9 是从 T0 点击后页面内 performance.now 比较；T0 之前有 Playwright 自动化的派发/调度不可单独量化。T7→T8 重算范围应为 S1 115.7–194.2 ms、S2 111.2–310.2 ms（S2 r2 310.2 ms 是最大轮间差，因此 Lead 的“94–205 ms”忽略该轮，见 §8）。
- **T0–T9 是同一点击过程中的并行/异步标记，不是串行分段相加。** T1 可视为路由开始，T2 之前还有路由/取当前话题等；T2→T3约 219–306 ms（本地热态后端）不能全归因为一次网络往返或产品必须耗时。

### 3.3 目标附件、可见卡片与来源校验

- S1/S2/S3 opening/reenter 原始 checks 全 true；`openingValidation.expectedAttachmentIds`、`observedAttachmentIds`、`state.targets.attachmentIds`、配置 `targetAttachmentIds`、T8 `detail.targets` 映射均同集合。接触的附件请求逐轮**只有** 8 个 `attachment-content GET status=200 outcome=done verify=false`、无 verify（应称本轮开屏无 verify）、无 error/rejected、bytes 每轮合计 **22,272,382**；与状态/配置目标一致。这是正常 A1 共享池一次读服务 8 个封面，不是重复浪费。
- S1 重进 r1/r2/r3 同样 8/22,272,382 B、无 verify、目标集合完全一致（未继承 A2 跨场景异常）；S1 regionPan `ty=-1180, scale=1`，regionReturn `ty=0`，S2/S3 同样到 -1180 后回到 0；S4 三轮同样 ty=-1180→0（修复前最早误用 S2 旧目录的 S4 草稿不算正式，正式 `dataDirReusedFromS2=false`）。S2 导出 `fetchCalls` 中另有本轮目标附件的 content GET（来自同一文档前半段浏览下/上区域时的懒加载）；它们不是开场/重进那 8 次读取，也不是跨场景或新轮附件。S3 只有 3 条（state PUT/visible-range/memory pending）。
- **初始化/最终画布位置**：S1/S2/S3 正式 M0 与 opening T4/M2/M3 初值 tx=ty=0、scale 1；S1 M9 退出后 board root 卸下、M10 回重进 view 0/0/1、8 张 img cover ready，S1 reenter 给 `ty=0`。S2 r1/r2 的最终普通显示（M8b）tx/ty≈28.15/19.63、28.33/20.14 是连续 pan 保留了开始后实际拖动位移（正常），r3≈0.01/0.0003；S3 最终 tx/ty≈16.29/55.19、24.13/12.18。这里 **没有 R2 历史 S3 最终 -1182 或永久偏移的问题**；但不要把所有场景最终状态写成 ty=0：初始 ty=0 是所有正式轮，S2/S3 的最终手势终点取决于真实指针路径而非强制归零。退出 M9/M10 的 view 对象回 0/0/1 是卸载后 snapshot 默认值，不是回到板面；S4 exit 同样 boardSurface=false/domCards=0/URL 0。
- **话题与板一致**：raw opening 的截图/标记 `T4/T5` boardId/topicId 与 `seed` 绑定一致，所有正式轮 DOM 的 board/topic 检查与 scope/目标 state GET 都通过；每轮用不同 board/topic/id，S4 同组同一 board/topic。未发现选错板、串板或 A2 式跨场景流量；只有 S4 同组有意复用板/同文档，用于退出/重进生命周期，不能与其他轮混当独立重复。

### 3.4 图片完成可靠性与帧指标

- **打开 T7/T8 可靠度高于仅 `complete`**：`opening_probe.js` `ready = complete && complete nw>0 && nh>0 && (decode() resolved || no-decode-api) && visible (style opacity/visibility + viewport overlap + img×card overlap) && detail ready`；T7 只记首个/当帧 readyCount，T8 用同一目标 ready 状态连续 3 个 rAF 满足 `allReadyFrames>=3`。T7 首帧 readyCount 在 S2 r2/r3 只有 1 张而非 4 是采样时序（不同 decode promise 解析速度），T8 最终 8/8，不能用 T7 秒数推“全部首张齐”。
- **T8 在 S1/S2 是原生 `<img>` 完整封面（naturalWidth=3200,naturalHeight=2400, blob），没有把 T8 当“浏览器已合成到屏幕”证明**：raster/合成、GPU 上传、真实用户端帧不拆分（UNVERIFIED）。补充诊断和资源数据支持有真实显示，但非正式指标不做正式 T8。
- **正式手势 rAF 重算（S2/S3）**：我从 `interaction-export.json` 每个分段的原始 `deltas`（已剔除首帧 1、hidden 0、nonpositive 0）重算 n、min/mean/P50/P95/P99/Max、strict `>16.7,>33.3,>50,>100,>250` 计数和比率（分母=该段 `deltas` 的长度），与 `round.json` 的 `endSummary.raf` 逐字段完全一致（均值/P99 只差格式舍入）。阈值字段 `thresholdsMs=[16.7,33.3,50,100,250]`、`thresholdComparison='strictly-greater-than'`；没找到 `over32` 字段混用；源 JS 明确 `if(v>33.3)`。**这只保证 4A3 正式正确，不追溯改变历史 R3。**

| 场景/分段 | n 三轮（S2）或两轮（S3） | P50 | P95 | P99 | Max（轮值） | >33.3 帧 / 比例 | >50 / >100 | LongTask overlap（个数；总 ms；单最大） |
|---|---:|---:|---:|---:|---|---|---|---|
| S2 pan | 831/821/828 | 6.9 | 7.1 | 7.1–7.2 | 14/20.9/20.9 | 0/0/0；0% | 0/0 | 0/0/0 |
| S2 drag-text | 754/804/755 | 6.9 | 7.1 | 8.09–13.8 | 34.8/34.8/34.8 | 1/2/1；0.132–0.249% | 0/0 | 0/0/0 |
| S2 drag-image | 745/736/786 | 6.9 | 7.1 | 13.8–13.9 | 27.8/34.7/41.7 | 0/1/2；0.136–0.254% | 0/0 | 0/0/0 |
| S2 zoom-continuous | 851/841/832 | 6.9 | 7.1 | 13.8–14.0 | 20.9/20.9/20.8 | 0/0/0；0% | 0/0 | 0/0/0 |
| S2 lite-out | **557/515/539** | 6.9/6.9/7.0 | 7.98/7.76/9.14 | 34.7/66.53/34.8 | **90.3/97.3/62.5** | **9/17/10；1.616/3.301/1.855%** | **2/6/3**；0/0 | **1/3/1；94/177/59；单最大 94/71/59** |
| S2 restore-normal | 645/691/624 | 6.9 | 7.1 | 27.7/21.49/20.78 | **76.2/62.5/55.9** | **5/6/3；0.775/0.868/0.481%** | **4/4/2**；0/0 | **1/1/1；85/71/65；单最大 85/71/65** |
| S2 post-stop-recovery | 440/453/432 | 6.9 | 7.1 | 7.1–7.3 | 10.4/8.8/9.9 | 0/0/0 | 0/0 | 0/0/0 |
| S3 pan | 870/814 | 6.9 | 7.1 | 7.20–7.23 | 13.9/13.9 | 0/0 | 0/0 | 0/0 |
| S3 drag-text | 782/722 | 6.9 | 7.1 | 13.9 | 48.7/48.6 | 1/1；0.128/0.139% | 0/0 | 0/0 |
| S3 zoom-continuous | 824/815 | 6.9 | 7.1 | 13.55–13.9 | 27.8/34.7 | 0/1；0/0.123% | 0/0 | 0/0 |
| S3 lite-out | 596/615 | 6.9 | 7.1 | 8.42/8.26 | 48.6/48.5 | 2/2；0.336/0.325% | 0/0 | 1/1；53/53；单最大 53/53 |
| S3 restore-normal | 621/658 | 6.9 | 7.1 | 8.48/8.89 | 48.7/69.3 | 1/1；0.161/0.152% | 0/1 | 1/1；59/77；单最大 59/77 |
| S3 post-stop-recovery | 445/448 | 6.9 | 7.08/7.1 | 7.1 | 9.7/10.4 | 0/0 | 0/0 | 0/0 |

- 表内 LongTask 为存在时间区间与分段的 `overlap`（startedInSegment 与 overlap 同值重算）；第 2 轮 S2 lite-out 的 3 个长任务有 1 个跨入下段/恢复窗口，故 **overlap 总计 177 ms 无重复按项（71+54+52），不能把各段 LT 相加当总独占时间**。S2 r2 LongTask total 最大 71 ms，不是 177。S2 正式所有段没有 >100 ms 或 >250 ms 的 rAF 间隙，LongTask 最大 94 ms。
- **帧统计窗口包含整个分段的自动化 zoom/wait（含等待 Lite 稳定等）而不是只到一次关键跨阈值帧**；S2 r2 `restore-normal` 的 6 个 >33.3 和 LT 71 ms 不能直接与所有其它段相比系数。S3 r2 `restore-normal` 的 >50ms 只有 1 帧，不是“纯文字也同 S2 严重”。P50/P95 在 144 Hz headless 上限约 6.9–7.1 ms；这是有效采样频率，不是显示器刷新率结论。
- 主要帧风险已被正式数据排除：Throttle/后台 hidden=0/每段 ok=true；没有 `maxRafsWithSameTimestamp>1`；没有重复 0/负帧纳入；S2/S3 帧数据都从同一探针版本。非正式诊断存在更长的窗口与不同输入密度，见 §3.6，不并入正式中位数。

### 3.5 监控/资源（强约束之一）

| 正式轮/组 | 原始有效样本 | owned RSS 峰值（working set 求和，非独占） | owned Private / USS 峰值 | owned CPU 平均（单核当量%）/峰 | system CPU 平均/峰% | 系统可用内存最小 GiB | 监控自身 RSS 峰 / own CPU 均峰 |
|---|---:|---:|---|---:|---:|---:|---|
| S0 r1 | 44 | 1,212,157,952 B ≈1.129 GiB | 1.269 GiB / 0.663 GiB | 27.397 / 193.798 | 33.732 / 54.6 | 5.412 | 50.4 MiB / 92.1 / 139.9 |
| S0 r2 | 46 | 1,210,810,368 B ≈1.128 GiB | 1.268 / 0.664 | 18.462 / 151.807 | 32.396 / 58.3 | 6.669 | 50.9 / 91.1 / 155.2 |
| S1 r1–r3 | 108/99/111 | 1.607/1.619/1.612 GiB（1,725,960,192 /1,738,571,776 /1,730,560,000） | 中位约 1.629 / 1.032 GiB | 29.601/31.026/33.625；峰 343.75/357.316/282.466 | 33.739/35.318/34.896；峰 54.3/61.2/55.9 | 5.461/5.534/5.672 | 50.5/51.4/50.6 MiB；均 92–94，峰 137–172 |
| S2 r1–r3 | 216/220/221 | 1.666/1.558/1.633 GiB（1,789,337,600/1,672,855,552/1,753,571,328） | 中位约 1.621 / 1.024 GiB | 29.866/31.961/30.039；峰 291.896/351.885/235.18 | 37.243/35.496/35.255；峰 59.1/65.7/60.8 | 5.487/5.985/6.137 | 54.0/54.6/54.4 MiB；均 93，峰 129–165 |
| S3 r1–r2 | 205/209 | 1.130/1.139 GiB | 中位约 1.279 / 0.679 GiB | 23.642/21.954；峰 128.719/145.274 | 35.243/33.029；峰 64.5/64.8 | 6.239/6.347 | 52.9/53.7 MiB；均 93，峰 135–170 |
| S4 三轮一组 | 343 | **1.908 GiB（1.908 GiB = 2,049,183,744 B）** | **1.973 / 1.347 GiB**（2,118,914,048 / 1,446,559,744） | **30.279** / 304.324 | 35.782 / **72.8** | **5.033** | 51.5 MiB / 94.69 / 143.02 |

- 重算每个 `monitor.jsonl` sample 的 owned 峰与 `monitor-summary.json` 完全一致；CPU 均值为有效样本简单平均（首样本 CPU 无增量为空），owned/system CPU 分子分母口径不同：owned 100=单核满，多线程可>100%；system 是整机百分比（owned 整机平均约 1.7–2.1%）。S4 owned CPU 平均约 1.89% 整机。**测量工具自身**：monitor Python 的 PID 每轮在 `inputs.exclude_pids`、不在 owned 进程列表；S1 r1 例如 PID 46616，自身 RSS 峰 52,981,760 B（50.5 MiB），自身 CPU 估均 93.991 单核%（137.5 pk）；其他轮 50–55 MiB。其 CPU/RSS 不并入 owned 是设计；其系统级占用仍影响整机 CPU 与可用内存/调度，用户不能断章取义成“监控零成本”。driver `node.exe` 被归 owned，因此 owned 混合含 Playwright 驱动器。资源探针/JS 包装应有开销但独立轻量运行无单独归因。
- **阈值反复 hard exceedance 的如实披露**：13 个正式轮/组里 S0 r1、S1 r1–r3、S2 r1–r3、S4（共 8 个正式轮/组）各有 1–4 次 `available_memory_below_minimum`（阈值 6 GiB，系统可用最低见上表；S0 r1 5.412 GiB 被标 hard），另 S2 r3 没有该 hard。`monitor-abort.json`、`halt_recommended=true` 在这些轮存在；`abort_triggered` 在任意 exceedance（包括 heuristic）时为 true，因此全部 13 个正式轮/组的 summary 都是 true，不能把它当“全部有 hard 阈值”；runner 未因建议中止而停止/剔除，「round_complete」是 runner 结束 normal 后记录，**不是监视器没有报警**。S0 r2、S3 r1/r2 无 available_memory hard；S2 r2 可用最小值 5.985 GiB 越阈、S2 r3 6.137 GiB 未越。全部 13 个正式轮/组都有 **heuristic `monitor_sampling_late_or_contention`**，每轮 `late_by_max_s` 约 5.6–18.2 s、`observed_gap_s.max` 0.734–0.969 s、显著比名义 0.4 s 长。`owned` 进程数最多14，CPU未持续>80%（阈值 streak 5，formal 轮 `system_cpu_max_above_streak=0`），owned RSS 最高 2,049,183,744 B <4 GiB 和 25% 物理，但 **系统可用内存多轮低于默认保守下限** 是环境压力/采样质量限制。可用内存低于阈值不等于产品泄漏或数据无效，但降低了绝对内存/峰值比较精度，且不能写“所有正式轮均无 hard exceedance”。监控迟到不等于产品卡顿证据，可能来自监控自身调度饥饿/主机其他进程；CPU/RSS 要结合 sample count 与 max gap，不将其当硬实时计时。

### 3.6 补充诊断（非正式，不纳入中位数）

- `evidence/diagnostic-cdp-input/diagnostic.json` 独立会话：`operability` 初始 T8 后真实 CDP 空白拖 48×32 → before view tx/ty=0/0、after 48/32、反拖回 0/0；点击 `s2-text-03` selected `[]→['s2-text-03']`；800 ms 后 view 仍 0/0，`panWorked/selectionWorked/notOverwrittenAfterInit=true`。pageErrors=[]、opening phase=settled，只证明该补充会话在 T8 附近真实可交互（可操作性有实证据，不是 T6 正式毫秒）。
- `interaction-cdp-export.json` 7 段原始 deltas 可重算与 `diagnostic.json` 一致；真实 S2 高密 CDP pan P50 27.8–34.7 ms、P95 48.69–48.70、Max 48.7–69.5、>33.3 54–74 帧（n=132–144；约 37–57%），zoom P95 34.8–48.7、>33.3 26–28 帧；CDP 高频每段约 3–4 s 121–138 moves，很密，不能等同正式 Playwright 每段 5–10 个 move 或真实用户鼠标。`lite-out` 诊断 max 124.9、1 帧 >100、11 帧 >33.3、LT 4/267 ms；`post-stop-recovery` 8 帧 >33.3、2 个 52ms LT（overlap 2/104ms）。**这些非正式不能覆盖正式 Lite max≤97.3、无 >100 的事实，也不能用来硬证“约 500ms 卡顿”存在。**
- `evidence/diagnostic-input-control/control.json` 以同 CDP 高密输入纯静态 HTML（无板）3 次：n=576/594/595 帧，P50 6.9、P95 7.0–7.1、Max 145.7（一次瞬时尖峰）/8.7/10.0，>33.3 1/0/0；真实 S2 同输入 3 次：n=132/142/140、P50 34.6–34.7、P95 48.7、>33.3 74/72/71（约 51–56%）。**可引用为“纯静态同输入通常仍平滑，故不是 CDP 高频必然拖慢所有页；真实板高频时有明显额外 >33.3 帧（相关/OBSERVED），共同成因未证。”** 诊断采样的 rAF 窗口长度（纯页 4.6–13.5 s、S2 6.9–15.9 s）和并发请求/起点不同，不能据此填出产品优化后的保证；`control.json` 没有保存 per-frame 原始 d eltas，不能复核更细阈值 32 ms 等；工具自身的 CDP 调度贡献不能完全分离。
- **恢复后长帧与懒加载**：`diagnostic.json` `cdp-post-stop-recovery` max 55.6、8 帧 >33.3、2 个 52 ms；同一 `interaction-cdp-export.json` 的 `fetchCalls` 有 63 条（大量附件 GET，8 个初始目标附件之外还有重读/重进区域；含 aborted=true 的 3 条请求，约成功 200 的周边在 Lite/恢复前后），而 `diag` `liteResources.url` 为 created17/revoked16/active1；`resource-after-cdp` created31/revoked23/active8。因而可写“诊断有恢复/懒加载相关的后续 content 请求与长帧共现（OBSERVED）”，**不能写这些 52ms 必然是懒加载图片引起**：请求没逐帧配对且 CDP 负载/自身噪声存在。early draft 的“一次187.6 ms”在现有 `diagnostic.json`/export 中找不到对应的首轮值（当前为 124.9/76.3 等），应删除/明确非正式早先轮证据缺失。
- `diag.savedBackendState.seq=10, cards=90` 与正式 S2 每轮 seq 从 1→3 不同：补充操作另有选中/拖动/恢复后的持久化，不能与正式 S2 seq3 或后端状态混计；S3 saved seq=2（r1/r2 均是）；S4 正式后端 seq3→后来等无统一期望。`diagnostic` 的 `savedBackendState.seq=10` 未被 Lead 主报告准确复述（Lead 给“3→后来7/10?”说法不一，最终以 raw `diagnostic.json` seq=10 为准；只是非正式状态）。

### 3.7 S4 生命周期原始复核（同文档三轮）

| cycle | opening T8/T9 ms | opening content | M_in → M_browse → exit0.5 URL created/revoked/active | exit DOM img/cover | ImageBitmap open=0 | M_in heap → exit0.5/exitSettle |
|---|---:|---|---|---|---|---|
| 1 | 1153.1 / 1431.1 | 8/22,272,382 B | 8/0/8 → 28/8/20 → 36/36/0 | 0 / 0 | create0 close0 → 0/0 | 24.23 MB → 17.29/18.48 MB（exit S4 选 0.5/3.5s） |
| 2 | 517.4 / 809.1 | 8/22,272,382 B | 44/36/8 → 64/44/20 → 72/72/0 | 0 / 0 | 0/0 → 0/0 | 20.37 → 24.21/25.76 MB |
| 3 | 380.5 / 672.1 | 8/22,272,382 B | 80/72/8 → 100/80/20 → 108/108/0 | 0 / 0 | 0/0 → 0/0 | 16.4 → 21.73/21.07 MB（exit 0.5/7.5s） |

- URL created=revoked 计数一致（S4 三轮累计到 exit 108/108），중退出 active 0；但 M_browse 多出 12 个对象 URL（20 active，created28/revoked8）与浏览多出 12 张图正常对应，**不能把 S4 所有周期都写成仅 8 个 active**：初始/恢复普通 8；browse 20；Lite 1（选中保留完整卡）。S4 的 exit 后 heap 偏高且 cycle2 最大值比出 cycle1 高，属浏览器保留/延迟 GC/页缓存的 HYPOTHESIS；不是内存独占。
- S4 monitor 343 samples，完成于 ~140 s；三轮的进入/浏览/退出区间没有看到单调单向累积；`rssPeakBreakdown` 最大 owned peak 1.908 GiB 来自所述三轮观测，不能当长期趋势。`monitor.jsonl` 有 hard 系统 avail<6 GiB 3 次 + heuristic；监控持续 140 s 后写 s4_complete。各 cycle 的监控窗口来自 `results-summary.json`：K1 88 样本 owned RSS 1,391.5–1,599.1 MiB、K2 100 样本 1,539.5–1,814.4 MiB、K3 116 样本 1,567.8–1,905.0 MiB——这些窗口包含三轮进入与浏览（并非单看退出后停留），不能把区间上升当作累积证明。

### 3.8 历史 R1/R2/R3 独立复核（只作历史更正，不与 4A3 混算）

- 我已独立只读核对历史 `phase4a-comparison` 的 30 个raw JSON（A1/A2 各15，合计 18,494,163 bytes）；`history-recompute.json.inputs.raw_files` 的 sha256/bytes 30/30 匹配，10 个历史 source 文件 hash 10/10 匹配；历史工作树 HEAD 未改。
- **R3（有实锤）**：历史 `_lead_run.py` 将 `job.get('over32')` 写入结果字段 `over33_3`，`browser_session.py` 确有两种计数字段、`comparison_observer.py` 以 `dt>32` 增 `longFrames32`。历史 raw 没有 `over32` 数值字段或逐帧数组，仅 `rawJobKeys` 提及两个名字；历史 S4 表上的 0.663%/0.851% 中位比例是 **>32 ms**，不是 >33.3 ms。独立重算历史 6 轮的 stored ratio=count/denom 均吻合（A1 20/3017=0.66291%、8/3831=0.20882%、33/3071=1.0746%，中位0.66291%，pooled 61/9919=0.61498%；A2 27/3173=0.85093%、29/3061=0.94740%、18/3325=0.54135%，中位0.85093%，pooled 74/9559=0.77414%）；**不能把历史 S4 比例重标为 4A3 的 >33.3**，历史真 >33.3 UNVERIFIED。历史中位/P95/P99/longTasks不受 alias 影响但须只当历史描述性背景。Lead 的 `comparison-corrections.md` 可接受。
- **R2（历史超时/几何）**：历史 `S3` 两版各 2 轮 zoomRestore100 等待上限 30,669.21/30,584.20（A1）与 30,347.52/30,516.20（A2）ms，是全卡 ready 等待上限超时，不能当真实恢复时间；`latest` 两张 near-threshold pending 并不是实际成功，`dx/dy` 最后仍未回到原区域；历史 `_lead_run.pan_to_ty` max_drags 12、最终 ty=-1182、restore 后可见为 17–32 而非 1–16。我抽查原 raw 与脚本锚点与此一致；4A3 的 pan 3 drags —1180→0 是本轮新数据，已修复能力验证，但不反推历史当时恢复成功。
- **R1（历史跨场景污染）**：独立读取历史 A2 S1-r1 初始 15 全量/13,173,998 B、S1-r2/3 15/14 次，S6 首开 5/6/6 与 A2 额外图片同字节，已与历史 Agent D 的 raw 核验方向一致；历史 raw S1-r1 与 S6-r1 的 A1 对照干净。`history-recompute.json.r1.origin_assessment` 写机制 **not_proven HYPOTHESIS/未证** 是对的；历史 `fixture`/DB 等污染证据不能归为 A1/A3 正式问题。Lead R1 更正只用于撤回历史精确退化百分比，不改变停 A2 决策。
- **判定**：同意的 R3 实锤、R2 删失/几何不返回和 R1 历史A2污染机制未证；若最终报告继续使用旧的 64%/66.4%/0.663%/0.851%/64% 而不标更正就需改。Lead 的 `comparison-corrections.md` 口径大体诚实，建议不把未精确复算的百分比写入 executive summary。

## 4. 任务书第二十节 15 项独立审查判定（最终）

| # | 审查项（第二十节） | 结论与证据（通过/部分/未证实） |
|---|---|---|
| 1 | 受测生产代码完全等于 A1 固定版本 | **源身份通过；artifact未证实。** worktree HEAD=5996e4a4 与 A1 同 SHA，每 raw `baseline` 一致；无A2祖先；但你告知 dist-B tree sha/429 文件未落 raw，我无法独立核验“测试时使用确为改前dist”。不能写已独立验证 dist/sidecar 字节。 |
| 2 | 是否意外引入 A2 生产代码 | **通过（静态）**：merge-base、diff 文件名单、A2专属文件不存在、依赖锁增量未入 A1；现象都是 A1 共享池/verify 风格。未发现 runtime 新 preview 端点/多档或 Pillow。 |
| 3 | 测试数据是否独立 | **通过（按设计）**：S0–S3 每轮新隔离数据/seed/后端/Chrome，seed dataDirHash 单列；S4 刻意同进程/文档 3 cycles 且正式 `dataDirReusedFromS2=false`；三轮 cycle 重进都以新页面/池读回 8/22.27MB。不能把 S4 cycles 当独立 formal rounds；数据共享系有意。 |
| 4 | 是否跨场景图片请求 | **通过（正式）**：opening/reenter 逐轮目标附件集合=配置/state.targets，8个附件、22,272,382 B、无 verify/failed；S4 三轮每轮同目标集合；S2/S3 的 gesture fetchCalls 只有本轮 board state/visible-range/memory pending 等（无附件重读）；S1 region 等图像 ready 从池/内存复用无额外整图计数（raw 只有 ready 证据，network for gesture 非全量但 opening+reenter 校验充分）。**不把历史 A2 污染归 A1；补充 CDP 的额外 47 content calls 只在非正式诊断，是另一个操作序列。** |
| 5 | 当前话题与互动板一致 | **通过**：raw T4/T5 `boardId/topicId` 与 seed 相等、domBoard/domTopic/scope checks true、targetBoardStateGET true、目标 state 请求在配置 board 上；每个场景/轮独立 id，S4 同组有意同板。不是 `target_board` 选错板。 |
| 6 | 真实目标可见图片是否满足 | **主要通过/有边界**：T7/T8只认可见原生 img（正面积交叉+可见样式+decode完成）；S1/S2 每轮目标 8 张=blob/3200×2400，T8 8/8 连续3帧；S2 的 T5 多为部分/decode pending，不能当完成。S3无图空集/N/A，不当通过图指标。仅验证 Chromium headless，真实桌面/GPU及所有离屏缓冲未验证；T7 的 readyCount 不始终多样（r2/r3首帧1），勿写4张均齐。 |
| 7 | 初始和最终画布位置是否正确 | **通过（按各场景真实状态）**：所有正式 opening/M0 初始0/0/1；S1平移 -1180→回归0；S4同；S2/S3手势最终因连续真实平移保留 tx/ty偏移（r1/r2约28/20，r3近0；S3几组16–55），这是正确的保存/显示态而非错误归零；勿在报告写 S2/S3最终ty均0（Lead消息所述与raw不符，Lead REPORT正文已写实）。退出后view默认0仅卸载态。 |
| 8 | 图片完成显示判断是否可靠 | **通过但有定义边界**：complete+natural>0+`img.decode()` resolved+可见/正面积交叉+连续2 rAF等待器/3 rAF打开；资源M2/M3/M7 cover 8 complete/8 ready、blob，T7/T8实际解码样本稳定；不是只自然宽或网络200。T8不证明屏幕合成/用户视觉无闪；T7是首个采样若干图可能不是只一张；S3无图不适用。 |
| 9 | 可操作时间与图片完成时间分开 | **通过/明确未证实**：T5可见卡出现、T7/T8图片ready、T9稳定分开；不把all-ready当可操作，也没用交互完成掩盖图片。T5只是代理，非真实 T6 可操作毫秒；补充诊断另证T8后能 pan/select，没有正式 T6。未测可靠 T5→可操作差值；T9 是200后等安静不是图片完成。 |
| 10 | 帧间隔阈值/统计方式正确 | **正式通过（独立重算）**：正式 raw deltas n=3810?各轮/段均按实际重算一致；阈值严格 >33.3、不是 >32；比例分母=段内接受正间隔帧数；median/P95/P99/max/>50/>100/>250/LongTask all recomputed from raw。T8+T9行无over32字段；源 JS点可查。窗口内包含自动化等待且各轮 n不同；rAF不代表输入到帧/用户卡顿。历史 R3 的 >32误标已更正，不得混用。 |
| 11 | CPU/内存是否包含工具自身 | **口径通过/有注意**：owned显含Chrome+后端+driver node，监控自身实测50–55MiB单列且排除；自耗CPU/RSS仍占整机资源，解释须说“单列不计入owned，非无成本”；owned CPU vs system CPU区分；RSS求和共享页重复/非独占，0.4s采且13轮监控late/hard可用内存多轮<6GiB，绝对精度有限；GPU/VRAM未测。不可把 owned 称独占；也不可说监控自身完全未计。 |
| 12 | 退化/性能结论是否受自动化干扰 | **部分/需限定**：正式 Playwright 鼠标输入只有约5–10move/段、间隔大、真实自动等待+synthetic scroll，只证明这种稀疏自动化态不显示>100ms；不能外推真实用户密集输入。补充CDP高频显示两场景差异和纯HTML对照，但异步窗口、CPU/CDP调度/输入率不同，无法精确拆工具占比；“500ms卡顿”没复现，既不能确认也不能否认。没有证据把 Probe 自己的 sleep 延迟当产品耗时；建议优化前trace。 |
| 13 | 各项原因是否有足够证据 | **部分**：打开时间线默认板→目标板排序真实观测；固定8首次读取、T5→T8约250–440ms、S2 vs S3有图/无图T8差约1.7×、RSS差约0.48GiB为观测，但图片/布局/解码等归因仍相关性；Lite跨阈值卸载重挂载/Canvas绘制/恢复重新显示组合是源码+H5证据，具体份额未测(trace缺失)；B3原因未定，S4内存趋势长期未证；不把“省约50ms+用户明显变流畅”写成已证实。 |
| 14 | 推荐进4B的项目是否值得实施 | **同意B1优先、B2小范围P2、B3仅RESEARCH**：B1正式S2三轮重复短时掉帧/长任务，绝对幅度几十ms且同时恢复等待，有实际使用场景；尽可能小改+先trace，不建议直接新架构。B2请求排序优化(只在有当前topic/首启正确代次等)有小幅价值但因果/收益未测，适合P2原型/前后测。B3观察来自非正式高频+输入控制，证据不足以开发，仅受控复测/只读trace。R1/R2解码驻留仅探索；其它旧项无证据不凑数。 |
| 15 | 是否存在明显过度优化建议 | **总体未发现立项级过度优化，但有措辞需收紧**：Lead建议并未推荐重造完整A2/缓存/后台服务；B1 的“分批/保留近阈值卡DOM或复用结构”若无trace可能扩大DOM/延迟边缘卡交互，应保留为试验方案而非已定最小修复；不能为把max从90->0承诺强改渲染架构。B2不能为了少数百ms破坏topic竞态/保存正确性；B3高频输入先做，避免把工具调度伪影升级。阶段4C简化解码/驻留是高风险且UNVERIFIED，不应借本轮启动。 |

## 5. 与 Lead 的分歧/需更正的表述

1. **已证实 vs 过程声明**：你告知 dist-B-5996e4a4/429 files/tree hash 未在 raw/result summary 落盘可核；我不把它写成独立 raw 验证，只算源身份验证。建议补 README/evidence 附近记录这个 inventory（不用改测量结果）或明写 UNVERIFIED。NOT：不推翻“源码=A1”。
2. **S2/S3最终画布位置**：你消息写“正式轮初始/最终 ty均0”。raw：初始/退出view均0，但 S2 r1/r2 M8/M8b tx/ty≈28.15/19.63、28.33/20.14（r3 ≈0.01/0.0003）；S3 r1/r2 M8 tx/ty≈16.29/55.19、24.13/12.18。S2 r1/r2 是真实连续 pan未回原中心，符合界面实际状态；不是错误归零。Lead REPORT 的正文已写实；报告不要复制消息这一笼统句。
3. **`wait_normal` 三元顺序**：raw S2 r1/r2/r3 = **465.8 / 575.9 / 405.4 ms**；`results-summary` 的 `toNormalMs` 3748.32/4138.21/3642.57 是 zoom+wits直到初轮稳定，两者不同。Lead B1 与 REPORT 一处“544.6/575.9/405.4”把r1写成544.6，并冒称全三轮 405.4/575.9/544.6。`544.6` 不是任一 raw `waitNormal.waitedMs`（可能是 `toNormalMs` 的 544? 也不是）。请改为 405.4/465.8/575.9 或按轮注明，别与 `toNormalMs`混；`wait_lite`184.8/283.4/280.9正确。
4. **T7→T8范围**：REPORT§0 写 94–205 ms，按 S1/S2 六轮 T7→T8 =137.7/194.2/140.7、310.2/136.9/237.1 ms。全轮 T7→T8 范围 **136.9–310.2 ms（S2 r2 310.2 最大）**，S1 136.9–194.2、S2 136.9–310.2；Lead 所述 94–205 的下界也不是逐轮值，最小 LongTask 94 不是 T7→T8 差。建议写各轮实际范围而非 94–205；T7 是首个拍到 ready 的采样，不是逐卡精确首时刻。
5. **监控口径**：Lead REPORT“少量heuristic迟到”与“全部轮均未持续>80%”方向大体正确，但实际所有 13 formal轮/组都有 heuristic late，且 **8个 formal轮/组有 available_memory_below_minimum hard、abort/halt触发**（S0r1、S1r1-3、S2r1-3、S4）。这些未中止数据收集（runner忽略monitor abort、状态仍 round_complete）；不能使读者以为仅少量正常提示或“无hard”。不因此自动宣布数据无效，但应单列“系统可用内存多次低于默认阈值，CPU未持续>80%，唯一超过的硬项是内存环境门限；RSS是求和”，保留可信度。S2 r3 无该 hard，最低 6.137 GiB 高于阈值；S2 r2 最低 5.985 GiB 有 hard；S1 最低 5.46–5.67 GiB 均有 hard。S0 r2 最低 6.669 GiB 无。可用内存值以 raw summary 为准。
6. **B1现象/因果措辞**：`现象 CONFIRMED +主因 OBSERVED` 略强：应写“S2正式三轮观察到跨阈值短时帧间隙/长任务（描述性、n=3），无实现前后对照”；“用户能感知明显顿一下/纯文无图对照证明图片显示释放是主因/可预期减少50ms”是 **HYPOTHESIS**。S3也有相同量级 LT 53–77ms，证明不全是图片；S3与S2卡片类型/布局不完全同一（虽同90位置），差别不能全归因解码。建议 B1仍值得 P1 作为观测到、低风险先trace的候选，但不要用“主要成因已定位”代表trace。
7. **B3/诊断证据**：`恢复后停止输入仍有52ms*2` 的 raw overlap 2/104ms、post-stop-recovery 8 帧>33.3可复核；可作为 OBSERVED，但**不能说“恢复/懒加载到达期间图片解码造成长帧是已定位”**；批量 `content` fetch 在恢复段前/附近、没有逐帧配时，纯静态对照也不能排除CDP调度。Lead推荐已写“主因未定、普通用户影响UNVERIFIED”，方向正确——请总报告/问题回答同此口径，删除具体“早期一次187.6”旧诊断（现raw没有）或降为历史非验证样本。
8. **S3 T8与S0有效性**：Lead REPORT明确写S3 T8空集/不能当图ready、S0 7s超时设计行为——正确。补充提醒最后 `results-summary.json` 用统一键 `medians.T8`（S3=661.3）可机器读，不能较真当图片 ready；S3 `valid=true`=仅样本有效，非“全指标通过”；S0 opening.valid=null是未运行all checks，round.valid=true由S0专门判据，别把null当通过所有校验。
9. **与Lead结论一致方向**：我不同意任何“历史精确退化64%/66.4%仍可直接引用”的说法；Lead的更正已撤回，不给 objections。我同意不恢复完整A2/不新增派生缓存/后台服务/新架构，不把简化A2作4B。

**与 Lead 实质决策分歧：无。** B1/B2/B3 分级与主次方向同意；以上属于证据表述精度/字段误抄/边界和口径未闭合，不是推翻实测或修改决策。

## 6. 是否有必要请 Lead 定向补测（仅允许一项必要建议）

- **不需要**新一轮完整实测、不需要重启应用让我复核。最有必要的单一程序补证是：**把本轮构建的 dist 与后端源码/可执行文件身份实测记录补齐**（A1 固定源用静态 `git rev-parse`/tree hash 写入 evidence；运行 artifact 的树 hash/数量/字节与后端过程PID/启动方式对照）；这属于文档/证据链，不是性能测量。若无法补证，报告中把“测量实际使用老实为6996e4a4的 dist/sidecar”声明、范围缩小为源身份，并不要宣称所有必须审核均raw数字化。这个建议必要性来源是问题1/2的formal artifact identity缺失，而非催生更多数字。
- 对B1/B3没有必要再要求Lead追加一次性能实测：现有S2三轮+非正式诊断+输入控制已足以支持B1 P1（仅观察立项）与B3 RESEARCH；若将来开发B1，按验收在同条件做前后对比和短时trace即可。B2收益/因果未定，小规模原型是开发阶段任务，不是本轮要求补测。

## 7. 未验证与结论外推边界

- 结果为 Chrome 159 headless on Win11 x64, DPR1, 1656×1026；不是桌面 Windows/Tauri、不同DPR/视口/GPU、不是真实用户键鼠/触控、不是持久耐久/full test/CI/安装包升级；S0/S3/S4特殊场景n=1–2/组不做稳定总体推断。n=2/3中位与极值仅descriptive，不给p值/置信区间、不宣传普遍百分比。
- 原始性能采样测量工具自占/其它后台系统进程、可用内存hard阈值多个轮、采样迟到给绝对RSS/CPU的精度带来不确定性；量级比较/方向是描述性。Lite跨阈值不是每次用户所有设备/所有规模都必然如此；只在这固定A1、固定合成夹具、1600×900、这批图像/文本/卡片尺寸下看到。
- 理论解码RGBA字节(3200×2400×4)或Blob字节不是进程RSS增量或独占内存；active URL revoked不等于内存立即归还；无 GC 强制；S4只三轮非长期泄漏证明。未测量 GPU/VRAM、native image缓存、真实网络/多用户/错误注入、真实模型、最大类型并发、无障碍等。
- 若未来报告引用来自 `results-summary.json` 的 `scenarios.S2.medians.T7` 等，要记得它是对轮值中位；T7只“首次采样ready数”、不是完整首图准确时刻；`gestureMedians`的值是每轮值再中位，不把每轮的不同样本数n加权成 pooled。此次独立重算主要执行不pooled正式描述性；对比历史仅静态且禁止混算。

## 8. 最终建议（只作建议）

1. **B1（P1，推荐优先小规模进4B研究/开发）**：先在固定夹具上做短时trace/性能mark，把跨阈值同一帧批量卸载/重挂载、Canvas全轻量绘制、恢复时8图重新显示/解码、布局和自动化样式的耗时占比分开；只对验证的批量工作做最小节流/错峰/复用，保留审核/权限/版本校验、可见卡集合/选中/保存/取消/错误语义。验收按同条件三轮或对照（可加足够样本）的P95/尾/>33.3/>50/LongTask/wait_lite/wait_normal，S3不退化。不承诺尚未测得的数值收益；不先大改架构、不加后台服务或缓存。
2. **B2（P2，小范围入4B或不先做）**：在 safeguard 代次/话题就绪/不丢用户保存下，仅在当前topic已可靠绑定/就绪时优先其目标板、延迟默认板占位全套；保留fallback、记录目标板/话题就绪证据、测收益与代次竞态。不能仅凭 T1→T2 的差值省去就承诺。
3. **B3（RESEARCH）**：先受控输入频率（例如用户真实速度档）同板/纯页对照与短时trace；确定产品工作占比后才考虑视图watch/批量布局/缩房解码调度的小改，不把CDP高密自己的扰动当必然产品瓶颈。
4. **不做/暂缓**：完整A2的派生预览/Pillow/磁盘缓存/调度器/多态机不再启用；重复原图/verify缓存层已经A1池有且本轮不存在额外完整读取问题，REJECT没必要做新缓存；前端按显示尺寸解码/驻留/新缓存/多线程/更多预算仅未来4C RESEARCH，不做本轮4B保证。不把预算/阈值数字（33.3 vs32等）当性能优化项。

---

*独立复核写入：Agent E，`docs/performance/phase4a3/independent-review.md`。方法/工具：静态阅读 + Python标准库算术，没有重跑浏览器/后端/测试；所有衍生数值仅为本报告复算。*


---

## 收尾追加更正说明（单智能体修订；非原独立审查者重新完成审查）

以上是原独立审查者（Agent E，见其署名）当时对历史 4A3 原始数据与初版报告的审查，保留不改冒充其重新审查。以下是本轮 4A3 轻量收尾的单智能体追加说明，应与 [closeout-corrections.md](closeout-corrections.md) 同读；它不是对原独立审查者结论的反向改写或新独立验收认证。

- **R1/R2（原审查对原始证据的信任边界）**：原审查看到旧 T2→T3 mark 和 T7/T8 `decode()` resolved 判据，但未确认 T3 mark 丢失显式 `tDone` 参数、未确认旧测量探针自身反复调用 `decode()`。同一目标请求真实 `tDone−t0` 重算 S0–S3 中位 7.05/7.7/12.2/17.25 ms；请求完成后到首次画布挂载采样 234.9/242.9 ms（新 S1/r3 318.3 ms）仅待归因。原审查 §类别列的 B2 P2/0.12–0.33 s/10%–30% 预期和“默认板固定成本、操作约0.71s/T6未测”等判断，包入本轮更正：B2 降为 RESEARCH，不再沿用收益；T5/旧T8不是实际最早可操作时间。旧 T7/T8 数据保留但受探测干扰，不能全归生产/当与被动新条件等价的换算；原审查中历史T7/T8统计分母/range保持，并限制在旧主动decode口径，不与新值混算。
- **R4 补测事实（不是独立复核）**：`data/closeout/S1/r3/opening.json` 是本轮唯一在正常 `VALID_RESOURCE_GUARD_OK` 统计内、同一浏览器时钟下的新 S1 选择轮；`T0=3004.8`、`T6Input=3638.2`（真实 CDP 输入，pointerdown isTrusted）、`T6Select=3670.3`（对真实文字卡选中状态观察，之后初始化完成未被覆盖），`T6Select−T0=665.5 ms`、`T6Select−T6Input=32.1 ms`；同轮被动 T7/T8=670.6/826.0 ms，故 T7−T6Select=5.1、T8−T6Select=160.5 ms。**真实按压/选择状变先于被动全部图片条件；不能说完整 press/release/click 结束于T8前或软件理论最早时刻。** 新被动一轮 raw-only 观测 826.0→851.9，值为按新口径同浏览器加载/可见，不是精确最终 decode/合成/呈现；新 T6Pan/R4 最早平移未测（UNVERIFIED），旧独立 T8 后可操作诊断仅历史证据。无新 S2/S3/S4 性能实测。
- **R3 执行器与历史可信度**：历史 `recommend_halt` 没有由执行器自动暂停，新增 ResourceGuard/GuardedPage 验证为模拟/单回调小自检（12 passed），未把模拟或本轮单轮选择当成全量或生产压力验证；失效 INVALID_RESOURCE_LIMIT（真实试验中由新守卫一度过宽的采样迟到规则生成）与测量驱动错误均留 invalid 目录，不进普通统计；R4 新实测有执行器连续任务CPU>25%预算的1个样本，未持续5次，无自动中止，不写成全程低于25%。旧低于6 GiB的样本不可声称遵循资源门限；旧低门槛统计的可信度受披露，见更正R3/R4与原始monitor summary/raw。B1 原连续操作 S2 结论保留P1候选（未做生产改动/不实施），B2 RESEARCH，B3 RESEARCH，B4仅记录待归因；完整A2停、简化A2暂缓。
