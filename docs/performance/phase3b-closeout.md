# QIO 0.3.8 第三阶段 B 收尾（R1–R8）

> 状态：**PARTIAL**。R1–R5 生产修复已集成并通过定向回归/类型检查/生产构建；R4/R6 测试与采集工具已修复；R7 Windows D0–D5 正式矩阵与 R8 最终 T 的 60 分钟耐久 **未在最终 T 上完成**，正式性能矩阵也未在最终 T 上完成。未完成项不写成 PASS。

## 1. 版本与构建身份

> 证据版本说明：E 的 T 验收与 A 的 T-lead 证据采集于 584a4f87 / a092bc65；最终 T 89f66129 相对 584a4f87 仅清理 BoardCanvas 模板属性行尾空格、README 末尾空行与 E 脚本行尾空格（无逻辑变化），dist/exe 已重建并在最终 T 上重跑桌面 clean smoke。E 的 T 列证据按 584a4f87 记录，未在 89f66129 上重跑全量 E 验收。

| 标识 | 含义 | commit |
| --- | --- | --- |
| B | 第三阶段 B 开发前基线 | `940f95fd2779a7eab06fac6c712c61b68ed4c18a` |
| S | 第三阶段 B 收尾修复前 | `50278e5b69d0ca56e035ae296d02fbb998797732` |
| T | 本轮最终生产代码（冻结） | `89f66129c08367a5ff62e3e0a226d54547c47ce5` |

- T 的 `frontend/src` tree：`0d2f81890af797ef21c1007e60d28a2f93e89b58`。
- T 的最终 HEAD（含后续文档提交）见交付报告；`git diff --stat 89f66129 HEAD -- frontend/src backend/src` 必须为空。
- 构建身份完整字段见 `D:/qio-dev/QIO_Phase3B_Closeout/manifest/versions.json`（本地保留，仓库内摘要见 `docs/performance/phase3b-data/closeout/manifest/versions.json`）。
- 最终 T dist：`D:/qio-dev/QIO_Phase3B_Closeout/build/T`，429 files / 20,114,318 bytes；`distTreeSha256`（artifact_manifest 公式）= `e742af87c590f602b8a9fad49102b66f64fb8da5c8104077eb4715b87087d81d`；统一树哈希（phase3b_f_core.tree_manifest 公式）= `efec55a3abf4613f101763b81352b91d625c123a3bfc43bfcfa57bea04b25c9c`；manifest 文件 SHA-256 = `60c80163e8ab3dc11c40da283cc77a0cf49614c0cdb4bcbb30af4d6c41974945`；index.html SHA-256 = `9f84997ec8055263f8533ae412436bb0facf66ab3fdb953e249df1ee31f534b6`。
- 最终 T Tauri Release exe：`D:/qio-dev/QIO_Phase3B_Closeout/build/native-T/qio-T.exe`，24,893,952 bytes，SHA-256 `4b29ad436c17441ad868255693e2a08fcdce586f7620d5dcdac569e11e9ec4d5`；sidecar `qio-backend.exe` SHA-256 `d3bbe07ce6b0d23633cd5d43b31119f624b8ea236f5b712eb9014197f6298df5`（与历史运行时一致）。
- 历史候选 `d5cc6d19` 的 dist/exe（`a385fb1b…` / `f8928ddf…`）**不是**本轮最终 T；旧报告中的 `a385fb1b…` 是旧 manifest 内容摘要，`414f5592…` 是旧统一树哈希，二者算法不同，详见 `docs/performance/phase3b-data/closeout/regression/r6-evidence-summary.md`。

## 2. R1–R8 处理结果

| 问题 | 修复前复现 | 实际修复 | 独立/实测复验 | 最终结论 |
| --- | --- | --- | --- | --- |
| R1 轻量交互 | S 真实浏览器：25%/40% 单击不选中、拖动变平移、双击新增卡并 2 次 PUT | `liteHitTest.ts` 索引候选命中；BoardCanvas 统一 pointerdown/dblclick 入口；`activation` 短期 pin；`RecentCardActivation`；工具栏 owner 保持完整；折叠卡命中按 60px 折叠行；移除会破坏既有 panTo/newcard 的合成目标 fallback | A T-lead 12/12（a092bc65）；最终 T 89f66129 的 E T5 R1 10 档：click selDOM c0001、drag c1→(112,72) viewPanned=false saved 1/2 移动卡片、dblclick 原卡 editing 不新增（E probe 的 moved 布尔因期望 delta 口径为 false，实际坐标/保存已证明移动）；定向 16 files 191 tests 全绿 | PASS（核心矩阵）；扩展矩阵见边界 |
| R2 阅读恢复 | S：350→0、100→0、mid→0、bottom→0；B 全部 0 误差 | `boardViewState` 分桶 + `useReadingScrollPosition`；BoardCard 稳定 `cardBodyEl`；CardInlinePreview 内层宿主；跨板身份守卫/清零复用宿主；不碰 `savePreviewPosition` | B 真实浏览器 T 15/15 pass（0/100/350/375/750、viewAll、crossBoard）；S 红证据；E 最终 T R2：0/100/350/1376/2752、pan、cross30、viewall 全部 delta=0（raw/e-r2/T-r2-results.json） | PASS（浏览器 Edge headless；Tauri 桌面未复测） |
| R3 视觉裁剪 | S ≤44% 文件卡标题空白/仅纹理条；正文裁剪头部标题 | `CardVisualRegion` header/body/footer；`cardVisualModel` 分区与真实 footer；`cardPainter` 成对 save/restore 分层绘制；保留 14px 圆角/右下渐粗边框/选中/字体/图片 contain | B T 63 张真实截图 + 16 交接 + 4 连续帧；S 红对照；实际 read_image 读图；E 最终 T R3 16 帧 0 errors；titleprobe 0.25 文件卡真实 fillText 文件名；最终 T keyframes 见 `b-closeout-report.md` | PASS（Edge headless；25%/20% 标题为强纹理条，15%/10% 恢复真实标题文字） |
| R4 测试失败 | S：renderPlan 2 failed/17 passed；e-composables worker OOM | 只读 Set 断言改显式 TypeError；gb 视口契约按 scale 0.6 世界宽 1500 修正为 size.w=540；dispose 清空契约；真实 div RO 目标；DPR 监听器每查询独立 + 快照分发 | 5 files 67 passed；e-composables 连续 3 次 8/8 无 OOM；详见 `closeout/regression/r4-test-modification-table.md` | PASS |
| R5 剩余性能 | S 探针：fv2000 单步 displayRect 10162、objectsCreated 16044、sync 扫 4000；1000 Markdown 全轻量每帧 miss/parse 1000 | `stableCardIndex` + `transientGeometry` 分离稳定几何/手势覆盖；`liveCardById` 等稳定索引；移除 `groupAnchorKeep`；`visualCache` 有界按成本 LRU + `ensureCapacity`；首次视口 pending 0×0 | C 诊断探针：displayRect 10162→162、objectsCreated 16044→2042、cache miss 1000→0；定向 3 files 32 passed；**最终 T 正式性能矩阵未完成** | PARTIAL（代码/诊断探针 PASS；正式性能未测） |
| R6 采集工具 | 旧脚本硬编码 8734、轻量卡定位失败、成功不校验、计时含启动/等待、哈希口径混淆 | D 新增 `phase3b_f_contract.py`/`measure.py`/`core.build_identity`/`audit_legacy_hashes`；真实坐标公式、真实 mouse、业务结果校验、计时拆分、独占端口/锁；F 新 runner 脚本已保存 | core 17/17、contract 11/11；旧哈希审计真实数据重算；**最终 T 正式采集未完成** | PARTIAL（工具修复 PASS；最终 T 正式数据未完成） |
| R7 Windows 实测 | 历史仅 B/S smoke；最终 T 无 D0–D5 正式矩阵 | 最终 T Tauri Release 已构建（exe 哈希见上）；旧 desktop smoke 脚本可复用但未完成 D0–D5 多操作正式采集 | 最终 T Tauri Release + WebView2 clean smoke：ok=true、20 卡、expectedVisible 20、fullMounted 20、pageErrors 0、截图 SHA ed9251ac…（raw/f-desktop-T-smoke）；**D0–D5 正式矩阵未执行** | PARTIAL（仅 clean smoke）；D0–D5 正式矩阵 NOT TESTED |
| R8 60 分钟耐久 | 历史 S 3600s 运行 dragCard 全失败，不能作为完整交互耐久通过证据 | 未在最终 T 上完成有效 60 分钟耐久；旧脚本/新 runner 未完成自检与正式运行 | **NOT TESTED**（最终 T） | NOT TESTED |

## 3. 定向回归与构建（最终集成分支实测）

- `vue-tsc --noEmit`：exit 0。
- 全部 `phase3b-*.test.ts`：35 files / 376 tests passed（0 failed / 0 skipped / 无 worker 异常）。
- 任务书 §18 既有定向文件：25 files / 376 tests passed。
- Vite 生产构建：exit 0（`build/T`，429 files）。
- Tauri Release 构建：`cargo build --release --features custom-protocol` exit 0，162s（第二次增量重建；首次 269.4s）（日志 `build/tauri-T-closeout-build.log`）。
- 未运行全量 Vitest/pytest、完整 CI、未手动触发 workflow、未改 `.github/workflows/`、未改后端业务/数据库/迁移/提示词/模型调用/记忆/话题/意图规则、未改依赖锁文件。
- 已知 S 基线同样失败（非本轮引入）：`infinite-canvas-save-reopen.test.ts` 负坐标挂载 1 项、`irl-verify-panzoom-draft` 1 项、`fix025-connect-resize` 1 项 jsdom 用例；本轮最终定向文件清单中未包含这些失败项（见各 agent 报告边界）。

## 4. 性能与独立验收证据

- R5 诊断探针（C 分支 instrumented S/T，真实 Edge+真实后端，1600×900，非正式 F 矩阵）：单步 displayRect fv100/1000/2000 = 662/5162/10162 → 162/162/162；objectsCreated fv1000 8044→1042、fv2000 16044→2042；平移 liveCards Map 条目 2000→0；1000 Markdown 全轻量每帧 cache miss/parse 1000→0（仅首次挂载解析 1000 次）。摘要 `docs/performance/closeout-data/agent-c-r5/README.md`。
- B/S/T 真实浏览器行为/视觉：A 的 S 红证据与 T-lead 12/12、B 的 R2 15/15 与 R3 63 张截图/关键帧、E 的 B/S 红绿矩阵与随机差分/业务数据保护脚本，见 `docs/performance/phase3b-data/closeout-a-r1.md`、`docs/performance/phase3b-data/visual/b-closeout-report.md`、`docs/performance/phase3b-data/closeout/e-acceptance-report.md`。
- 历史 S/B 性能数据（旧候选 d5cc6d19 的 fixed-visible/density/mixed/desktop/耐久）只作为历史参考，**不作为最终 T 正式结果**；最终 T 的 fixed-visible/density/mixed/threshold/Windows D0–D5/60min 耐久未完成。
- 旧哈希审计：`a385fb1b…` = 旧 manifest 内容摘要（旧 files 原顺序 `hex + '  ' + path` 换行拼接）；`414f5592…` = 旧统一树哈希（429 files / 20,095,876 bytes）；manifest 文件 SHA-256 = `5e4677f3…`；三者不同且可追溯。

## 5. 未完成/未验证边界

- **Lead 正式采集尝试（未产生数据）**：已集成 F 的 closeout 脚本（f67d4486）并把 formal runner 的交替循环修正为严格 B→T→T→B（2618e992）。在最终 T 上尝试 fv100 B/T 各 1 样本 smoke 两次：第一次旧 backend data dir 触发数据库身份不一致；第二次 --clear-runtime 后 backend 启动/连接 WinError 10053，runner 输出 DONE 0 errors 1。未产生任何有效正式样本，不写入性能表；F runner 仍需修复 backend 启动/连接与 D measure 接线。

- R7：最终 T 的 Windows Tauri Release + WebView2 D0–D5 正式矩阵（每场景 1 预热 + 10 有效 B/T 严格交替、多操作、CPU/GPU/内存/截图）未执行；仅完成最终 T Release 构建与哈希记录，以及一次最终 T clean smoke（ok=true、20/20、pageErrors 0、截图 SHA ed9251ac…）。
- R8：最终 T 的 3–5 分钟耐久自检与 60 分钟后台连续耐久未执行；历史 S 3600s 数据因 dragCard 失败不能作为通过证据。
- R5/R6：最终 T 的 fixed-visible 100/250/500/1000/2000、density、mixed、threshold 往返、S/T 重点复测未完成；只有 C 的诊断探针与历史 S/B 数据。
- E 独立验收：B/S 红绿证据已落盘；最终 T（584a4f87）的 E R1 T5 10 档、R2（全部 delta=0）、R3（16 帧 0 errors + titleprobe）、R4（4 files/47 tests）、§17.2 模块级独立差分 240/240 一致（浏览器版 8 组 smoke clean；浏览器版 200 组未完成）、§17.3 业务数据保护（8 步仅一次合法图片比例 PUT，其余无变化）已落盘；T 扩展操作矩阵仅部分（Ctrl/Shift 部分、文件/折叠/工具栏通过；组内拖动/尺寸/连线探针落点未命中未判定；空格框选/中键/Esc 等未跑）。E 报告中的 T 列以实际落盘为准，未完成项不写成 PASS。
- A 扩展真实浏览器矩阵（组/工具栏/尺寸/连线/空格/中框/Esc/滚轮/500 卡）修正版因互斥锁窗口未重跑；jsdom 已覆盖文件/折叠卡点击、resize 把手、连接点建链；首轮旧脚本部分结果见 A 报告。
- R3 边界：25%/20% 标题按原 `textDetail` 方向为强纹理条（非可读字形），15%/10% overview 恢复真实标题文字；连续帧为 4 帧采样非逐帧录屏；仅 Edge/Chromium headless，非 Tauri WebView2。
- R2 边界：切回原板从顶部开始（Lead `setBoard` 清空临时状态设计），已验证不向另一板泄漏；未做 Tauri 桌面复测。
- 未运行全量测试/CI；未发布版本；未合并 main。

## 6. 复现命令与数据索引

- 定向回归：`cd frontend; .\node_modules\.bin\vitest.cmd run <phase3b-*.test.ts files> --maxWorkers=2`；`vue-tsc --noEmit`。
- 构建：`cd frontend; .\node_modules\.bin\vite.cmd build --outDir D:\qio-dev\QIO_Phase3B_Closeout\build\T --emptyOutDir`；Tauri：`cargo build --release --features custom-protocol`（`build/native-T-src`，`CARGO_TARGET_DIR` 指向缓存 target）。
- 原始大文件/截图/日志：`D:/qio-dev/QIO_Phase3B_Closeout/{raw,screenshots,reports,build}`；仓库精简证据：`docs/performance/phase3b-data/closeout/`、`docs/performance/phase3b-data/visual/b-closeout-report.md`、`docs/performance/phase3b-data/closeout-a-r1.md`、`docs/performance/closeout-data/agent-c-r5/`。
- 构建身份：`D:/qio-dev/QIO_Phase3B_Closeout/manifest/versions.json`。
