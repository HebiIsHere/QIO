# QIO 0.3.8 第三阶段 B 最终轻量化收尾 — Agent D 独立验收与数据可信度复核

> 状态：**初步复核（INITIAL）—— 未完成最终数据复核，不写 PASS/DONE**。
> 更新日期：2026-12-17。审阅者：Agent D（独立验收与数据可信度复核；不参与生产代码、测量脚本、桌面脚本实现）。
> 审阅方式：仅只读代码/文档/既有证据，并写本文件；未运行任何测试、构建、类型检查、浏览器、桌面、后端、脚本、性能或内存测量，未启动后台进程。最终数据由 Lead 提供后另以只读数据复算更新。
> 身份口径修订（依据 Lead 2026-12-17 确认消息）：**固定以本轮任务书为准**，B/S/T 及历史版本区分见 §1；此前初稿中把旧 S 与本轮 S 混列的歧义已按此统一更正。

## 1. 范围、身份基线与首轮预检

### 1.1 Lead 确认的固定口径

- **B（本轮阶段前基线）** = `940f95fd2779a7eab06fac6c712c61b68ed4c18a`（2026-12-16 21:52 +08，Phase 3A 最终 HEAD）。
- **S（本轮修复前最新远端）** = `e5232607e777f680ad1487c18638bc306f64dc8a`（开工 fetch 后确认；其生产源码与 `89f66129` 一致）。**本轮 S 只指这一棵，不使用历史旧 S `50278e5b` 作为本轮对照。**
- **T（本轮最终被测生产代码）** = **待本轮生产修复集成后冻结**。若仅有测试/脚本/文档修改，保留生产树；最终被测代码 SHA 报告须写明 T 精确的 commit 或树身份。截至本稿尚未收到 T 冻结点及最终入口/raw。
- **历史标识（旧报告保留不改写，仅作参考）**：初次交付 S=`50278e5b69d0ca56e035ae296d02fbb998797732`；上轮生产=`89f66129c08367a5ff62e3e0a226d54547c47ce5`；上轮最终提交=`2197240f`。旧报告/旧数据中的 `584a4f87`、`a092bc65`、`d5cc6d19`、`6c017024`、`e5c42dc6` 等均为历史候选/证据采集点，不是本轮 T。**本轮不要求重测历史 S=`50278e5b`。**

### 1.2 只读预检（`git rev-parse` / `git diff` / `git show` / 只读 JSON）

- 目标工作树 `D:\qio-dev\worktrees\qio-p3b-lead`，分支 `perf/qio-038-phase3b`；当前 HEAD=`e5232607e777f680ad1487c18638bc306f64dc8a`（=本轮 S，亦与 `origin/perf/qio-038-phase3b` 一致）；`git status --short` 仅 `?? docs/performance/phase3b-data/final/`（即本复核文档，尚未跟踪）。本轮生产修复尚未集成，故当前树即 S 状态。
- S=`e5232607` 的 `frontend/src` 子树 = `0d2f81890af797ef21c1007e60d28a2f93e89b58`，与上轮生产 `89f66129` 的 `frontend/src` 子树相同；S 的整树 `e2b352b6656fdf032957b261c500c76df2693464` 等于当前 HEAD 整树。B 的 `frontend/src` 子树 = `ddbb2681ffd6db7ec5f67e3caae0b73be66e44f7`。
- `git diff --stat 89f66129..e5232607(HEAD) -- frontend/src backend/src frontend/package-lock.json backend/pyproject.toml backend/uv.lock .github` 为空；两者之间的 45 个文件改动全在 `docs/performance`（44 个）与 `docs/status.md`（1 个）。该区间中新增/修改的 F/E 收尾脚本属于测试/测量侧，不是生产源码；最终 T 冻结时须重新核对生产树并单独记录脚本版本。
- 上轮生产 `89f66129` 相对其父 `584a4f87` 仅 3 个文件：`BoardCanvas.vue` 模板属性行尾空格（3 处）、`phase3b-data/README.md` 空行、E 脚本 1 处行尾空格；`git diff --ignore-space-at-eol --stat 584a4f87 89f66129 -- frontend/src backend/src` 为空。这是历史证据版本说明，不用于宣称本轮 T 已冻结。
- 只读核对历史 `closeout/desktop/final-T-smoke.json`（对应上轮生产 `89f66129`）：`ok=true`、Tauri Release、exe SHA-256 `4b29ad43…9ec4d5`、20/20、missing=0、pageErrors=0、截图 SHA `ed9251ac…df491de`；本地 `raw/f-desktop-T-smoke2/desktop-B-smoke.json` 的 WebView2 命令行含 `--embedded-browser-webview=1 --webview-exe-name=qio-T.exe --webview-exe-version=0.3.8` 且 user-data-dir 位于隔离 `raw/f-desktop-T-smoke2/webview/EBWebView`。**这是上轮 clean smoke，不是本轮 W1/W2 正式流程，也不是本轮 T 的身份。**
- 只读核对历史失败尝试 `raw/lead-formal-smoke3/raw.json`：samples=0、errors=1、fatal 为浏览器阶段卡在“正在启动 QIO”；该次尝试无有效样本，不能进入任何性能表。

## 2. 初步复核结论（截至本稿，全部为“基于既有文档/代码的桌面审查”，非最终数据验收）

| 项 | 结论 | 依据 / 说明 |
| --- | --- | --- |
| B/S 身份与上轮生产修复保留 | **支持（历史/现状只读）；本轮 T 待冻结** | S=`e5232607` 与上轮生产 `89f66129` 的 `frontend/src`/`backend/src` 无 diff，R1–R5 代码均在当前生产树（历史初次交付 `50278e5b` → 上轮生产 `89f66129` 的收尾生产 diff 含 BoardCanvas/BoardCard/BoardLiteLayer/CardInlinePreview/boardViewState/cardPainter/cardVisualModel/liteHitTest/stableCardIndex/transientGeometry/useReadingScrollPosition 等）。但本轮 T 尚未冻结，须待 Lead 集成后独立核对 T 的 commit/tree 与 dist/exe 哈希。 |
| R1 核心断言有效性（既有历史证据） | **部分支持（须补强）** | 历史 E `T5-r1-probe-matrix.json`（采集于上轮生产 `584a4f87`，非本轮 T）30 行：10 档 click `selDOM` 均为 c0001 且 toolbar=true；10 档 drag `c1=(112,72)`、viewPanned=false、saved 为 1（低倍）或 2（全挂档另含一次合法图片比例 PUT）；双击 100–25/viewall 进入 editing 且 newIds=[]，15/10 未进入但被报告标为诊断。**缺陷/风险**：(a) 脚本 `read_sel` 读 DOM `.selected`，不是 Pinia `store.selection`；(b) 脚本的 `storeSel` 字段实际取自 fixture HTTP 服务端 `state.selection`，不是 Pinia store，且只有 50% 档 1/30 行非空；(c) 既有本地 `raw/e-r1/T5-r1-probe-matrix.json` 的 drag `moved=false` 是脚本用期望 (160,120) 比较实际 (112,72) 的布尔口径错误（真实按键路径 10 步 ×(-6,-4) 产生 -60,-40 位移，正式状态与方向均正确），报告已说明但最终 raw 仍应保留明确校验字段而非仅文字解释；(d) 15%/10% 双击未编辑本身在报告中未计 PASS，属合法低倍入口的未完全覆盖。 |
| 生产代码与 DOM `.selected` 关系 | **支持（初步代码核对）** | `BoardCanvas.vue` 模板把 `:selected="selection.includes(card.id)"` 传给 BoardCard；`selection = boardState.selection`（生产 Pinia store）；`BoardCard.vue` 根 `<article :class="{ selected, ... }">`。故生产 DOM `.selected` 由 Pinia 选择派生，并非 CSS 假选中；但**测试口径仍应直读真实 Pinia `store.board.selection`**（可经 `#app.__vue_app__.config.globalProperties.$pinia._s.get('interactive')`，前序 `phase3b_b_closeout_browser.py` 已有同样读取方式），不能让 fixture 服务端 `state.selection` 冒充。 |
| A 三层断言有效性 | **未验证（缺本轮证据）** | 报告/证据中**未见本轮 P2/正式收尾的“三层断言”脚本或 raw**（store.board 真数据、明确域外卸载无静默跳过、回视恢复内容/几何/no save/no duplicate/不全量挂载）。只有历史 `phase3b_e_random.py` 8 组浏览器 smoke 与模块级 240/240（前期脚本），不能代替本轮 P2。历史 `e-acceptance-report.md` 的 T 扩展操作矩阵仅部分完成，组内拖动/尺寸/连线探针未命中，Ctrl/Shift 25% 仅 DOM 不可判，空格框选/中键/Esc 等未跑。 |
| P2 新交互 I01–I14 | **未验证 / 证据缺失** | 在 `docs/performance` 与 `frontend/src` 中未找到本轮 I01–I14 的可追踪断言清单或 raw 路径。必须在 Lead 交付时提供每条 I 项的测试文件/行号或独立脚本+raw 字段。单独 A 的 R1 扩展、E 的 R1 ops 或 jsdom `lite-pointer.test.ts` 不足以证明真实 Pinia store 行为。A/B/C 文件尚未回报。 |
| 旧测试 P1 | **未验证（缺本轮日志）** | `phase3b-closeout.md` 已承认 3 个已知历史 jsdom 失败（`infinite-canvas-save-reopen.test.ts` 负坐标挂载 1、`irl-verify-panzoom-draft` 1、`fix025-connect-resize` 1）未纳入上轮最终定向清单；本轮是否修复并转绿，未见对应日志/报告。 |
| P4 B/T L1/L2/L3 正式数据 | **未验证（尚未交付）** | 截至本稿可见树与本地 `QIO_Phase3B_Closeout` 中尚无本轮 P4 raw/报告；上轮 F closeout 脚本（`phase3b_f_closeout_formal.py`）仍是 10 轮固定矩阵，与授权范围（L1=100 普通文字 / L2=500 混合 / L3=1000 普通文字，B/T，每场景每版本 1 预热 + 3 有效=24 组，enter/drag/pan/zoom 中位数）**口径不一致，未见范围改造**。上轮 `QIO_Phase3B_Closeout/manifest/versions.json` 是扁平 T 身份结构，不含 `versions.B/T` 映射，`phase3b_f_closeout.load_versions/version_entry` 不能直接读它。Lead 稍后应明确本轮实际使用的正式入口、脚本版本、raw 路径及范围裁剪。 |
| 计时口径（代码级） | **基本支持，有风险** | `phase3b_f_closeout.py` 的 closeout 路径把 `observe_accounting`（DOM/Canvas 采样）放在动作计时区外；`_mouse_drag/measure_pan/measure_zoom/measure_view_all` 只记录输入/轨迹与 rAF 帧，拖动持久化用 `wait_saved` 泵轮询且不计入 `driverWallMs`。**但**：随仓 `phase3b_f_closeout_formal.py` 调用旧 `phase3b_f_closeout.measure_pan/zoom`，未接 `phase3b_f_measure.measure_*`（R6 新口径），仍是单列 `eventMs/driverWallMs`，`boardFirstPaint vs Stable/enter/dataReady/imageReady` 未在上轮正式入口接通；`phase3b_f_measure` 的 `observe`/`measure_drag` 旧路径含 `wait_for_timeout` 且不采首装拆分；需 Lead 注明本轮 P4 真正走的是哪条及 raw 字段证据。 |
| 桌面 W1/W2 | **未验证（仅有历史 clean smoke）** | 上轮最终 T 桌面 clean smoke 仅 100 卡固定模板、无正式 W1(100 普通文字)/W2(500 混合) 流程与操作结果、无同机 B 对照、无正式资源口径；随仓 closeout 无 desktop/W1/W2 入口（现有 `phase3b_f_desktop.py` 仅 smoke）。报告需明确不把 smoke 当 W1/W2 通过。 |
| H0/E 短时内存（约180s） | **未验证（尚未交付）** | 现有 `phase3b_f_endurance.py` 固定 legacy 配置（默认 3600s/1500 ops，port 8734 硬编码，dragCard 在低倍易失败）；需本轮约 180s 专用窗口/raw、H0/E 同状态、累计操作成功计数与低倍拖动验证；历史 S 3600s 数据因 dragCard 全部失败不可复用。 |

## 3. 关键风险与需要 Lead 澄清/提供的事项

1. **本轮 T 尚未冻结（身份待收口）**：S=`e5232607` 已由 Lead 固定，生产源码与历史 `89f66129` 一致；T 须在本轮生产修复集成后给出精确 commit/tree（若之后只有测试/脚本/文档，保留生产树并单写生产树/最终提交身份），并提供与 T 对应的重建 dist/manifest、Tauri exe、sidecar 哈希。不能用历史 `89f66129`、`584a4f87` 的旧哈希或旧 raw 直接代替本轮 T 正式结果。
2. **数据可比性**：P4 的 L1/L2/L3 数据集、卡片数/可见数/图文混合比例、视口、DPR、是否同脚本/同轨迹/同 store 状态须在 raw `meta` 中可审计；B 与 T 若用不同脚本或不同数据，中位数不可直比。
3. **A 三层断言与 I01–I14 缺证据**：需提供本轮独立脚本与 raw，且选择断言读真实 Pinia store.selection，而非仅 DOM `.selected` 或 fixture 服务端 `state.selection`（既有 `storeSel` 字段名有误导性）。A/B/C 文件尚未回报。
4. **P1 旧测试 3 项**：需提供修复后的运行日志与“失败前 was red / 修复后 green”或明确未修边界；不能在收尾称全绿而不列这三项。
5. **正式入口未接 R6 `phase3b_f_measure`（待本轮路径确认）**：如果本轮最终脚本仍走 `phase3b_f_closeout_formal` 旧 `measure_*`，不能宣称已实现 boardFirstPaint vs boardStable/enter/dataReady/imageReady 拆分、首次视觉响应/总耗时分离、pin/DPR/安全区完整防御；须给出本轮实际入口、脚本版本与 raw 字段证据。
6. **P4 样本 n=3 与统计口径**：报告只能写中位数（n=3），不能称 P95/显著性/置信区间；需列明失败/污染样本剔除规则与有效样本数，24 组须逐组可追溯 raw→中位数→降幅重算。
7. **桌面资源与同机对照**：若 W1/W2 与 B 非同机同日同窗口、或未采 CPU/GPU/内存/工作集，只能写描述性观察，不得外推；clean smoke 不可当正式 W1/W2。
8. **短时内存不夸大**：约180s 仅能支持短时趋势观察，不能写“无泄漏/长时稳定”；需 H0/E 同状态、累计动作成功与失败分类、真实时长记录、GC 后口径。
9. **范围取消项**：60 分钟、30,000 操作、完整 D0–D5、完整规模/密度矩阵、≥10 样本、200 组随机、全量/CI 均属主动取消，不是 PASS；最终报告须逐项标 CANCELLED/未测，历史数据只作参考。

## 4. 请 Lead 在 T 冻结/最终交付时提供的证据清单（对应字段）

- **版本/制品**：本轮 B=`940f95fd`、S=`e5232607`、T 冻结 commit/tree（或仅测试/脚本/文档变更时保留的生产树身份）；最终 T 重建 dist 的 manifest 文件 SHA-256、树哈希（统一算法）、文件数/字节；Tauri exe SHA-256；sidecar SHA-256；E/F 本轮脚本实际 commit 或 tree 哈希；P4/P5/P6 各 raw `meta` 中的 `buildIdentity`（sourceCommit/frontendTree/distTreeSha256/manifestFileSha256/tauriExeSha256/sidecarSha256/harnessSha256/datasetSha256）。
- **P1**：3 旧失败测试修复后的 vitest 日志（文件/用例数/结果），以及修复前后对照；若不修，须列明未修。
- **P2-A**：三层断言脚本（真实 Pinia `store.board`、域外卸载清单、回视恢复内容/几何/no save/no duplicate/不全量挂载）raw 及逐项通过字段；可接受模块级+真实浏览器组合，但须说明范围（是否1600×900、DPR、缩放档）。
- **P2-新交互**：I01–I14 清单与每条断言对应脚本行、原始结果；要求读真实 Pinia store.selection（如 `$pinia._s.get('interactive').board.selection`）；包含实际拖动坐标/视图（pan 未变）、组/连线/resize、Esc、空格/中键、跨缩放、保存重开证据。
- **P4**：本轮正式入口 `docs/performance/phase3b-data/scripts/...`（实际文件与 commit）精确命令；L1/L2/L3 数据集摘要/哈希；每场景每版本预热+3 有效原始采样（1 预热+3有效×3场景×2版本=24 条）：`version, scenario, warmup, valid, invalidReasons, timings.{enter,drag,pan,zoom}` 及各 timing 的分段字段（input trajectory / first visual response / total、boardFirstPaint/Stable/enter/dataReady/imageReady、n）；B vs T 缩减表与重算依据；失败/污染剔除记录。
- **P5**：W1(100普通)/W2(500混合) 真实 Windows Tauri Release + WebView2 运行 raw：exe SHA、WebView2 runtime 版本、隔离 data/user-data-dir、真实操作（enter/drag/pan 等）结果与截图路径/SHA、pageErrors、external；资源（CPU/GPU/内存/工作集口径与采样时机）；B 同机对照是否存在（若缺失须在报告直写“缺同机 B 对照”且不作因果归因）。
- **P6**：约180秒短时内存 raw：H0/E 相同状态字段、实际 elapsedSec（≥180s 或说明）、operations/successes/failures 分类、GC 后堆/DOM/监听器/observer 计数、低倍拖动成功证据；明确非长时结论。
- **报告一致性**：本轮最终报告（Lead 的收尾报告与 `docs/performance/phase3b-data/final/README.md` 若 Lead 建）与 raw 文件路径、字段名对应；数值必须可由 raw 直接复算（中位数/降幅/样本数）。

## 5. 独立复核计划（待 Lead 交付后执行，只读）

- [ ] 核对 T 冻结点：最终被测 commit/tree（或保留的生产树+最终提交身份）、`git diff` 生产保留、dist/manifest/exe/sidecar 重算，与 P4/P5/P6 raw `meta` 一致；核对未把历史 `89f66129`/`584a4f87`/旧 S `50278e5b` 的 raw 当作本轮 T 正式结果。
- [ ] 对 raw JSON 做算术重算：样本计数（预热/有效/剔除）、每组 B/T 中位数、降幅 `(T−B)/B` 或 `(B−T)/B` 公式由报告确认，与报告表格比对到小数位容差。
- [ ] 复核 P4 计时字段是否来自同一脚本/同一轨迹/同一视口/DPR/数据/优先级；确认挂载指标不含 wait_for_timeout/GC/序列化/截图；确认 `boardFirstPaint`、`Stable`、`enter`、`dataReady`、`imageReady` 与 n 的口径；确认 lite 命中定位使用 DPR/viewport 安全区/pins/防御。
- [ ] 复核 P2-A 三层断言与 I01–I14：脚本/raw 是否读真实 Pinia store；DOM `.selected` 不得冒充 store；核对 Back/Forward、域外卸载、无 save/duplicate、不恢复全量挂载。
- [ ] 复核 P1 日志与代码：3 项旧测试是否修复转绿；若未修，确认未在报告中称 PASS。
- [ ] 复核 P5：确认真实 Tauri Release/WebView2 身份、隔离与清理、操作有结果和截图、资源口径；若无同机 B 对照，确认报告写明缺失并不外推。
- [ ] 复核 P6：确认约180秒真实时长、H0/E 同状态、累计动作成功/失败分类、低倍拖动、无夸大。
- [ ] 输出最终独立结论（支持/不支持/未验证/范围取消）并更新本文件。

## 6. 本轮已查阅材料（只读）

- Lead 消息（2026-12-17）：本轮固定身份口径 B=`940f95fd…`、S=`e5232607…`、T 待集成后冻结；历史 `50278e5b`/`89f66129`/`2197240f` 保留不改写；本轮不重测历史 S；A/B/C 文件尚未回报，稍后发最终入口路径、raw/报告。
- `docs/performance/phase3b.md`、`phase3b-closeout.md`、`phase3b-data/README.md`、`phase3b-data/closeout/README.md`、`closeout/e-acceptance-report.md`、`closeout/regression/r6-evidence-summary.md`、`phase3b-data/closeout-a-r1.md`、`docs/status.md` 顶部 P131 记录（均为上轮/历史材料）。
- 关键脚本：`phase3b_f_contract.py`、`phase3b_f_measure.py`、`phase3b_f_core.py`、`phase3b_f_formal.py`、`phase3b_f_alternate.py`、`phase3b_f_endurance.py`、`phase3b_f_desktop.py`、`phase3b_f_closeout.py`、`phase3b_f_closeout_formal.py`、`phase3b_f_closeout_fixtures.py`、`phase3b_f_threshold.py`、`phase3b_f_runtime.py`、`phase3b_f_browser.py`、`phase3b_f_summarize.py`、`phase3b_f_fixtures.py`、`phase3b_e_probe4.py`、`phase3b_e_r1_ops.py`、`phase3b_e_harness.py`、`phase3b_b_closeout_browser.py`（前序 store 读取参考）。
- 关键前端：`frontend/src/interactive/render/cardLod.ts`、`liteHitTest.ts`、`cardPainter.ts`、`BoardCanvas.vue` 相关片段、`BoardCard.vue` 相关片段、`stores/interactive.ts` 选择相关行、`main.ts`。
- 只读证据：历史 `closeout/evidence/T5-r1-probe-matrix.json`、`closeout/desktop/final-T-smoke.json`、`closeout/manifest/versions.json`；本地 `QIO_Phase3B_Closeout/raw/f-desktop-T-smoke2/`、`raw/lead-formal-smoke3/raw.json` 及 Lead 历史测试/构建日志尾部。

> 再次声明：以上为初步复核清单，尚待 Lead 提供本轮 T 冻结点与最终 raw/报告路径后只读复算并更新为实际独立结论。不自行运行测试、浏览器、桌面或内存测量。
