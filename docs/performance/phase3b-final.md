# QIO 0.3.8 第三阶段 B 最终轻量化验收报告

日期：2026-12-17。结论：**在任务书重新确定的轻量化验收范围内，第三阶段 B 可以正式结束开发。** 执行方式为 Lead + Agent A/B/C/D；高负载（构建/类型检查/测试/浏览器/桌面/性能/内存）仅由 Lead 串行执行。本轮**没有修改生产代码**，只修改/新增测试、测量脚本与文档；生产 T 与 S 的 frontend/src、backend/src 相同，复用已核验的 Release。

## 1. 版本、制品与环境

| 标识 | SHA/身份 | 说明 |
|---|---|---|
| B | 940f95fd2779a7eab06fac6c712c61b68ed4c18a | 第三阶段 B 开发前性能基线；dist-B 树 cf6109f3…（429 files，20,027,490 B） |
| S | e5232607e777f680ad1487c18638bc306f64dc8a | 开工 fetch 后最新远端；相对 89f66129 仅增加测试/采集脚本/文档，生产源码相同 |
| T | 89f66129c08367a5ff62e3e0a226d54547c47ce5 | 本轮最终被测生产代码；frontend/src 树 0d2f8189…；dist-T 树 efec55a3…（429 files，20,114,318 B） |
| 最终提交 SHA | 见交付回复与 git rev-parse HEAD | 本报告随最终 [skip ci] 文档提交提交；报告自身无法自引用该提交的哈希 |

- 桌面构建：Windows Tauri Release qio-T.exe SHA-256 4b29ad436c17441ad868255693e2a08fcdce586f7620d5dcdac569e11e9ec4d5；真实 sidecar qio-backend.exe SHA-256 d3bbe07ce6b0d23633cd5d43b31119f624b8ea236f5b712eb9014197f6298df5。复用上轮 native-T，本轮**新增 Tauri 构建 0 次**；验证生产源码与构建时一致。
- 环境：Windows 11 家庭版 10.0.26300（build 26300）；CPU Intel Core Ultra 9 285H（16 逻辑处理器）；总内存 33,027,448 KB；Microsoft Edge 159.0.4402.55（headless，Chromium）与 WebView2 159.0.4402.55（Edg/159.0.4402.55）；Node v24.11.1；探针 Python 3.12.10；后端 Python 3.11.16。
- 视口：浏览器正式对照 1656×1026 CSS px、DPR 1；桌面窗口 1656×1026，实际 .board-viewport 1144×674 CSS px。详细数据：[environment.json](phase3b-data/final/environment.json)、[build-identity.json](phase3b-data/final/build-identity.json)。
- 前端树身份说明：build-identity.json 的 productionFrontendTree=0d2f81890af797ef21c1007e60d28a2f93e89b58 是 T 的 git tree（89f66129:frontend/src，Git SHA-1）；当前工作树在新增/修改定向测试后的 phase3b_f_core.tree_manifest 为 d118aa66e5b424a649aa8095469484330837b2af881e2f43c881775f4846da03，单独记录，不是 dist 构建输入。旧 buildIdentity.frontendTree=c498f588… 已按可复算身份更正（见复核）。

### 测量口径

- 正式浏览器入口：[phase3b_f_lightweight.py](phase3b-data/scripts/phase3b_f_lightweight.py)（--mode formal）直接调用 phase3b_f_measure.measure_enter_board / measure_drag / measure_view_action、phase3b_f_contract、phase3b_f_core、phase3b_f_runtime、phase3b_f_browser；不使用旧 closeout_page 或旧 formal.measure_action。旧 phase3b_f_formal.py / phase3b_f_alternate.py / phase3b_f_endurance.py 仅保留历史复现，适用版本和限制见 [README-final.md](phase3b-data/scripts/README-final.md)。
- B/T 分别从两个不同临时端口的独立 StaticServer 加载（B 56817 → dist-B；T 56816 → dist-T）。逐样本 servedDist/servedUrl/servedVersion 已严格核对：24/24 均与版本一致，无交叉静态源。曾有一次错误共用 T 静态源的数据（B 的 fullMounted=20、与 T 相同）被隔离为本地 INVALID-shared-static-T，**不进入任何统计**。
- 三场景：L1 100 张普通文字卡；L2 500 张混合内容卡（text 167、reply 168、file 165，含 41 折叠、83 图片文件名卡、50 组、50 连线；本地合成图片 5、文件 2 真实上传）；L3 1,000 张普通文字卡。L1/L3 用同一固定网格（首屏约 20 张，仅测试夹具布局；生产没有 20 张上限）；L2 用 phase3b_f_closeout_fixtures.make_mixed_closeout(500)。
- 每场景每版本：1 预热 + 3 个正式有效样本，顺序 B warm→T warm→B1→T1→T2→B2→B3→T3；共 24 个样本，24/24 valid，0 errors。3 个有效样本取中位数，n=3；只是描述性中位数，不是 P95、不是稳定尾部结论。
- 每次进入板面从真实对话主界面点击进入互动板；B/T 相同点击/真实鼠标轨迹、相同滚轮参数（zoom 6×-120，scale 1→2.5）、相同恢复重置和保存等待。拖动用真实鼠标，路径为 10 次 move 到同一累计偏移 (+12,0) CSS px（等价总位移 +12px，不依赖缩放），两端完全一致；没有按 scale 跳过操作。
- 时间均为浏览器 performance.now 或观察者 rAF 观测：appStartupMs=页面导航至应用就绪；boardEnterMs=点击至板面出现；boardDataReadyToPaintMs=数据就绪至首次有效绘制；boardFirstPaintMs=操作开始至首次有效板面绘制；boardStableMs=操作开始至板面稳定；imageReadyMs=进入时可视图片完成；dragCardMs/panMs/zoomMs=操作开始至稳定（含真实输入轨迹），另记录 firstResponseMs/inputTrajectoryMs/maxFrameGapMs。操作结束后的稳定等待、截图、heap/GC/DOM/JSON 采集不在计时区间。
- 没有用旧 closeout 的数字代替本轮；没有删除不利样本，没有只选最快样本。

## 2. 修复结果

| 问题 | 修复前 | 修复方法 | 修复后 | 证据 |
|---|---|---|---|---|
| 旧测试依赖全量挂载 | S 上 3 历史文件 30 passed / 1 failed：irl 测试 rectOfCard 在 offscreen 卸载后得 NaN | irl 改为三层：store.board 正式几何；用真实 viewport+160/260px buffer 证明两卡域外且无 pin/选择后允许 DOM 卸载；用生产 locate-card 重新入视并等 rAF，验证重挂坐标/正文/无重复/无额外 commit 或 save；不恢复全量挂载 | 三个历史文件 31/31，0 failed，0 skipped（infinite 4 + fix025 24 + irl 3） | 本提交测试改动与最终 targeted 日志 |
| 低倍多选验证 | 旧证据只读 .card.selected DOM，无法覆盖轻量层选中 | 新增真实 Pinia store.selection 断言与真实 pointer/keyboard 组件测试；覆盖 Ctrl 加选/取消、Shift 按既有规则、空白单选/双击、中键、框选 | 新文件 I01–I14 10/10 passed；选中集合由 Pinia 读取，并在低倍用后续真实操作交叉验证 | [phase3b-final-card-interactions.test.ts](../../frontend/src/components/interactive/__tests__/phase3b-final-card-interactions.test.ts)；regression-summary.json |
| 分组与连线验证 | 上轮直接覆盖不足（组内拖/整组/尺寸连线更新/端点细断言） | 新增真实组件测试：组内拖后成员重排、整组拖动保持相对偏移、resize 后 SVG path 端点更新、连线的 src/dst 与 6px 边界外距、撤销拖动、跨层与保存重开 | I06–I10、I13–I14 全 passed；无生产修改（未发现该范围真实生产缺陷） | 同上 test 文件；最终 158/158 targeted |
| 正式测量入口 | 旧 formal/alternate/endurance/closeout_formal 不调用新版 measure；首次 smoke 卡在“正在启动 QIO”；B/T 若同用一个 StaticServer 会静默测成同一构建 | 新官方 phase3b_f_lightweight.py 直接调用 phase3b_f_measure.* / contract / core / runtime / browser；修 phase3b_f_browser.init script 注册顺序：observer auth wrapper 先注册，8734→独占端口的重写 wrapper 后注册并包在最外层，否则 boot /api/health 被 observer 当外部请求拒绝；构造失败关闭浏览器；B/T 各起独立 StaticServer、严格索引 | 真实 L1/L2/L3 smoke 通过；最终 24/24 valid，0 errors；B/T servedDist 与不同端口逐样本核对 | [phase3b_f_lightweight.py](phase3b-data/scripts/phase3b_f_lightweight.py)、[phase3b_f_browser.py](phase3b-data/scripts/phase3b_f_browser.py)、[performance-summary.json](phase3b-data/final/performance-summary.json) |
| 挂载计时偏差 | 旧入口在 t_open→open_sample→open_ms 中包了 wait_for_timeout(350) 与多次 100ms | 一律使用 measure_enter_board 的 MOUNT_JS / rAF 时间线；进入后稳定/图片/资源采集均在计时完成点之后；新增正式输出只取 boardFirstPaintMs/boardStableMs 等真实观测 | 三个场景 24 valid，无 wait 挤入 boardFirstPaint/Stable；首绘/稳定分列，原始样本可重算 | performance-B/T/summary JSON；各样本 mountMetrics |
| 低倍拖动定位 | 旧正式入口 scale<.45 直接跳过拖动；DOM 查不到就失败 | 官方入口统一 resolve_card_target：DOM 用真实 rect，lite 用 contract.lite_card_client_point(CSS px，不乘 DPR)，实际 elementFromPoint 验证，屏外/遮挡/控制热区拒绝，最多一次重定位；短时与桌面用真实低倍操作验证 | 正式各场景正常层拖动均有效；短时 liteDrag 13/13 成功（含 before/after/expected/actual/success/failureReason 记录）；W2 低倍拖动 0.063649 下 f00005 x 1136→1198.845，dx 62.844 预期 62.845，saved | [short-memory-operations.json](phase3b-data/final/short-memory-operations.json)、[desktop-summary.json](phase3b-data/final/desktop-summary.json) |
| 短时检查完成条件 | 旧实现 while i<target and time<deadline，结束后又要求 i>=target and elapsed>=duration，容易互相冲突 | 新 ShortCheckWindow 以单次 time.monotonic deadline 为退出条件，无操作数目标，操作间隔约 300-800ms；总计 180 秒；失败不计成功、pageErrors 会失败；强制 GC 只在 H0/E；同一上下文/页面不刷新 | 最终有效运行 182.016s，113/113 成功，9 类均成功；无 pageErrors；作废的早期 harness 试跑留本地不入正式结论 | [short-memory-summary.json](phase3b-data/final/short-memory-summary.json)、[short-memory-operations.json](phase3b-data/final/short-memory-operations.json) |

**真实生产缺陷结论：** 本轮的失败均已定位为测试/测量脚本自身的假设或接线问题（DOM 全量挂载假设、点击 HUD/热区、滚轮锚点、累计 path 写法、init script 顺序）；修正后没有确认需改生产代码的缺陷，因此生产源码与 T 相比 S 无变化。

**作废与未采用数据（透明记录）：** 正式对照曾有一次 B/T 共用 T 静态源的运行，立刻发现 B 的资源与 T 相同，已本地隔离为 INVALID-shared-static-T 并作废；短时有 3 次因测试目标/锚点/清理缺陷或后端线程错误而未完成/失败的试跑，只作为本地 harness 调试记录，未计入正式 PASS。正式只采用 180d 的有效运行。

## 3. 实际性能对照（n=3 中位数）

数据来源：[performance-summary.json](phase3b-data/final/performance-summary.json)、[performance-B.json](phase3b-data/final/performance-B.json)、[performance-T.json](phase3b-data/final/performance-T.json)。改善比例按 (B−T)/B×100%（正=更快）。

| 场景 | 操作 | B 中位数 ms | T 中位数 ms | 改善 |
|---|---|---:|---:|---:|
| 100 卡 | 挂载首绘 | 164.8 | 151.4 | +8.13% |
| 100 卡 | 挂载稳定 | 210.4 | 168.4 | +19.96% |
| 100 卡 | 拖动 | 505.5 | 480.9 | +4.87% |
| 100 卡 | 平移 | 457.4 | 421.8 | +7.78% |
| 100 卡 | 缩放 | 380.7 | 309.9 | +18.60% |
| 500 混合卡 | 挂载首绘 | 966.3 | 246.4 | +74.50% |
| 500 混合卡 | 挂载稳定 | 12039.7 | 610.0 | +94.93% |
| 500 混合卡 | 拖动 | 1945.3 | 863.3 | +55.62% |
| 500 混合卡 | 平移 | 2206.7 | 605.8 | +72.55% |
| 500 混合卡 | 缩放 | 1166.3 | 511.6 | +56.13% |
| 1,000 卡 | 挂载首绘 | 955.0 | 181.4 | +81.01% |
| 1,000 卡 | 挂载稳定 | 1118.6 | 250.5 | +77.61% |
| 1,000 卡 | 拖动 | 1632.9 | 872.4 | +46.57% |
| 1,000 卡 | 平移 | 1767.1 | 541.1 | +69.38% |
| 1,000 卡 | 缩放 | 1242.8 | 502.4 | +59.58% |

**全部有效正式原始样本（6 个/场景，共18；warmup 也全 valid 并保留在 performance JSON）**

|场景|版|round|firstPaint|stable|drag|pan|zoom|
|---|---|---|---:|---:|---:|---:|---:|
| L1 | B | 1 | 164.8 | 185.9 | 505.5 | 457.4 | 380.7 |
| L1 | T | 1 | 151.4 | 168.4 | 423.1 | 421.8 | 309.9 |
| L1 | T | 2 | 128.7 | 147.8 | 480.9 | 421.5 | 309.8 |
| L1 | B | 2 | 186.7 | 210.4 | 498.2 | 457.2 | 372.8 |
| L1 | B | 3 | 164.1 | 231.5 | 513.5 | 605.7 | 555.1 |
| L1 | T | 3 | 161.8 | 237.3 | 571.0 | 552.6 | 502.0 |
| L2 | B | 1 | 966.3 | 10854.1 | 1898.2 | 1998.3 | 1131.1 |
| L2 | T | 1 | 271.7 | 663.2 | 842.8 | 605.8 | 535.4 |
| L2 | T | 2 | 246.4 | 499.0 | 873.1 | 613.5 | 511.6 |
| L2 | B | 2 | 978.1 | 12039.7 | 1968.0 | 2206.7 | 1174.7 |
| L2 | B | 3 | 948.9 | 21205.3 | 1945.3 | 2248.7 | 1166.3 |
| L2 | T | 3 | 237.5 | 610.0 | 863.3 | 582.6 | 510.5 |
| L3 | B | 1 | 980.9 | 1118.6 | 1613.2 | 1698.2 | 1242.8 |
| L3 | T | 1 | 182.2 | 250.5 | 876.5 | 541.1 | 519.8 |
| L3 | T | 2 | 181.4 | 268.4 | 872.4 | 510.7 | 501.2 |
| L3 | B | 2 | 955.0 | 1093.8 | 1670.7 | 1777.3 | 1241.1 |
| L3 | B | 3 | 937.3 | 1269.0 | 1632.9 | 1767.1 | 1396.2 |
| L3 | T | 3 | 124.1 | 224.2 | 847.5 | 605.8 | 502.4 |

预热样本（未入中位数，保存在 performance-B/T.json）：L1 B 251.3/278.8/497.8/428.3/394.4，T 84.7/137.2/449.1/408.5/326.0（顺序 firstPaint/stable/drag/pan/zoom）；L2 B 971.9/22023.4/1855.6/2187.6/1205.0，T 267.9/593.7/792.7/610.5/511.0；L3 B 1069.2/1436.4/1705.8/1787.4/1273.3，T 194.9/256.7/882.2/550.7/500.7。

**资源（正式样本初始稳定状态的中位数；强制 GC 后）**

| 场景 | JS Heap B→T (MB) | DOM nodes B→T | 实际 DOM 元素 B→T | event listeners B→T | full mounted B→T | lite painted B→T | expected visible | missing/duplicate |
|---|---:|---:|---:|---:|---:|---:|---:|---|
| L1 | 14.26→10.96 | 4761→1242 | 1664→465 | 1910→675 | 100→20 | 0→0 | 20→20 | 0/0 |
| L2 | 105.70→18.80 | 38343→1804 | 15650→742 | 13879→826 | 500→20 | 0→0 | 20→20 | 0/0 |
| L3 | 64.00→17.51 | 44361→1242 | 15164→465 | 17210→675 | 1000→20 | 0→0 | 20→20 | 0/0 |

- 可视化核算用真实 DOM 卡与独立 Canvas 像素采样：三场景所有正式样本 expected visible 均为 20，missing=0，duplicate=0。正式初始 100% 状态下 T 的可见卡用完整 DOM 表示，litePainted=0；T 的轻量层效果在短时 25-40% 与桌面缩小/查看全部场景中实测。
- 时间中位数均 n=3；不是 P95。500 混合板 B 的 boardStableMs 波动很大（10854.1 / 12039.7 / 21205.3），T 499.0/610.0/663.2；报告保留原始三样本，不删不利值。
- **次级指标/附带观察：** firstResponseMs（drag/pan/zoom）中位数 B→T：L1 100.1→69.7 / 72.6→58.5 / 18.4→4.0；L2 511.6→126.0 / 324.1→77.6 / 123.1→4.5；L3 557.7→124.7 / 321.8→46.1 / 128.6→3.2。inputTrajectoryMs 与 maxFrameGapMs 在 performance-summary.json，可复算。L2 imageReadyMs 中位数 B 967.1→T 246.4；L1/L3 无图片=N/A。
- **没有隐藏的退化：** 必需的挂载首绘/稳定、拖动、平移、缩放 15 个中位对比全部改善。次要 boardEnterMs 中，L3 27.3→50.8ms（+23.5ms，+86.08%）超过 15% 但绝对 <30ms，不满足任务书“同时 >15% 且 >30ms”的明显退化门槛。appStartupMs 为附带观测（不是 10.4 必需操作指标）：L2 B 387.7→T 577.9ms（+190.2ms），但原始 T=[671.7,392.9,577.9] 与 B=[380.7,387.7,581.2] 大幅重叠，预热 T 405.5<B520.6，非稳定一致退化；不据此宣称改善，也未追加额外的 L2 配对采样。没有对非困难场景扩样；没有用内部计算次数降低代替耗时。

## 4. Windows 桌面验收（真实 Tauri Release + WebView2）

真实应用由已核验的 native-T Release 复制到隔离目录后启动（复制后再次核对 exe SHA）；独立 QIO_DATA_DIR、独立 WEBVIEW2 user data dir、隔离本地模型缓存、真实 Python sidecar 后端、本地 loopback fake provider；页面通过 WebView2 的 CDP（微软 Edge/159.0.4402.55，不是 headless Chromium 结果）驱动真实鼠标/键盘。本轮没有同机可验证身份的历史 B 桌面 Release，因此仅最终 T 的 W1/W2，**没有桌面同机 B/T 对照**（浏览器 B/T 已验证）。证据：[desktop-summary.json](phase3b-data/final/desktop-summary.json)，6 张关键帧在 [screenshots](phase3b-data/final/screenshots/)。

- **W1（100 普通文字卡）**：进入互动板（state 100，正常视口实际挂载 20），拖动 f00001 真实位移 x 80→98（Δ18，预期18，保存成功，view 未变），缩小到 scale 0.324652 后 lite painted 72，点击轻量卡 f00002：Pinia store.selection=[f00002]、DOM selected 一致；恢复到 scale 1.0；编辑 f00002（真实双击/输入/Escape 完成）并在 219ms 内由真实后端读到新正文（含 “[W1桌面保存核对]”）；点击切到对话模式，板面卸载；再点进入互动板，编辑内容保留，100 张/ID 集合一致、其他卡正文不变，**页面错误 0**。资源快照（重进后）：JS Heap used 18,345,124 B，DOM nodes 2821，event listeners 1237；进程组 qio_main 1、webview2 6、backend 2、conhost 1。RSS / Private Bytes（psutil，工作集与私有字节；RSS 共享页不能直接相加当独占内存）：qio_main 54,337,536 / 25,378,816；webview2 1,203,916,800 / 967,143,424；backend 292,044,800 / 761,450,496；other 7,647,232 / 1,269,760。GPU 仅记录 WebGL renderer：ANGLE Intel Arc 140T，D3D11；无专属 GPU 内存计数。
- **W2（500 混合板）**：state 500（text 167、reply 168、file 165；50 组、50 连线，83 图片文件名卡）；正常视口实际挂载 20；看到 2 张真实图片封面（natural 512×512，complete/ready 2/2）、Markdown/表格/引用、sample.pdf 与文本文件卡；平移后 view Δ (42,26)，scale 1，卡集合不变、内容未被平移改写；滚轮 5 次×+150 到 scale 0.324652；查看全部到 scale 0.063649、expectedVisible 500、lite painted 500、用时 593ms；低倍点击轻量 f00005，Pinia/UI selection=[f00005]；清空选择后真实低倍拖动 f00005 向右4px：scale 0.063649，x 1136→1198.844，actual dx 62.844 对 expected 62.845，保存成功；恢复到 scale 0.94708（12 次滚轮）；编辑 f00001 并保存（297ms 内后端读到含 “[W2桌面保存核对]” 的新正文）；切到对话再进入，内容保留，500 张/ID 一致、其他卡不变，**页面错误 0**。RESET→可读记录 14391ms（包含测试刻意等待所有封面解码、显示比例静默等，**不是纯渲染加载值**）。资源快照：JS Heap used 43,004,128 B，DOM nodes 7325，listeners 2313；RSS/Private：qio_main 66,396,160 / 32,182,272；webview2 1,713,430,528 / 1,456,500,736；backend 303,353,856 / 772,890,624；other 7,634,944 / 1,236,992；GPU 同上 ANGLE Intel Arc 140T。
- **隔离/生命周期**：各场景独立临时数据与 WebView2 目录，未触碰用户正式数据/设置/附件；启动前只读检测其他 QIO 实例（无）。结束由同一 try/finally 调 stop、并按已知 PID+创建时间验证清理：两场景各 6 个 WebView2 子进程、2 个 qio-backend、1 个 qio-T 与 conhost 全部退出，allOwnedPidsExited=true，remaining=[]，otherQioRemaining=[]。没有 taskkill /IM 或全局清理；没有用户 QIO 进程被关闭。

## 5. 三分钟短时内存稳定性检查

**结论：三分钟短时稳定性检查通过。未进行长期耐久测试，长期缓慢泄漏仍未验证。**（不是 60 分钟耐久，不是长期无泄漏证明。）

- 实际 182.016 秒；同一浏览器上下文、同一页面、同一隔离后端、500 卡混合板；无页面刷新/浏览器重启/BrowserContext 切换（允许的对话↔互动板内部切换包含在循环中）。操作间隔约 300-800ms，循环在单调 deadline 到时退出，没有 ops 数量目标。
- 总操作 113，成功 113，失败 0，pageErrors=0。分类：pan 13/13、zoomOut 13/13、liteDrag 13/13、restoreZoom 13/13、normalDrag 13/13、viewAll 12/12、restoreNormal 12/12、enterConversation 12/12、reenterBoard 12/12。低倍拖动成功 13/13，逐操作含 targetCardId/targetMode/scale/beforePosition/afterPosition/expectedDelta/actualDelta/success/failureReason，见 short-memory-operations.json。
- 资源采样（强制 GC 仅 H0/E；M1/M2 无 GC）：
  - H0（0s，scale1.0，full 20/lite0，expected20，missing0/dup0）：heap 17,586,168 B，DOM counters nodes 1796，live DOM 734，listeners 816。
  - M1（61.563s，scale0.4015，full0/lite20）：heap 75,821,676 B，nodes 10209，live 634，listeners 7124。
  - M2（122.079s，scale0.9875，full20/lite0）：heap 79,936,612 B，nodes 11911，live 741，listeners 8499。
  - E（182.016s，scale0.9875，full20/lite0，expected20，missing0/dup0）：heap 26,642,608 B，nodes 1846，live741，listeners828。
  - 强制 GC 后 H0→E：heap +9,056,440B；CDP DOM nodes +50（+2.8%）；live DOM +7；listeners +12（+1.5%）。M1/M2 的较高堆/节点是不同显示状态及未做强制 GC 的观测，不作泄漏趋势。E 恢复到与 H0 相近的 normal 显示（scale 0.987519），没有明显持续挂载/重复/丢失。短时通过不意味着长期缓慢泄漏已验证。

## 6. 主动取消与未验证项目

| 项目 | 状态 |
|---|---|
| 三历史测试文件 | PASS（31/31） |
| 本轮定向前端回归（16 files / 158 tests） | PASS（含三历史、新 I01–I14、轻量命中、视口裁剪、pin、组/连线、阅读位置等） |
| 轻量卡片核心交互 I01–I14 | PASS（真实 Pinia store.selection + 真实 pointer/keyboard；I14真实保存回执+新 Pinia 重开） |
| 正式浏览器 B/T 三场景 | PASS（24/24 valid；每版本每场景3正式样本；0 errors） |
| Windows W1/W2 桌面验收（最终 T） | PASS（真实 Tauri Release + WebView2；0 page errors；隔离清理） |
| 同机桌面 B/T 对照 | NOT_TESTED（无本轮可验证身份的 B 桌面 Release；不重编历史） |
| 三分钟短时稳定性 | PASS（182.016s / 113/113） |
| 60 分钟耐久、30,000/20,000/1,500 次操作 | OUT_OF_SCOPE（本轮主动取消；长期泄漏未验证） |
| D0–D5 完整 Windows 性能矩阵、完整 100–2000 卡矩阵、显示密度矩阵、每场景≥10有效样本、200 组随机、全阈值矩阵 | OUT_OF_SCOPE（本轮主动取消；历史证据保留） |
| P95 / 置信区间 / 多轮尾部稳定性 | NOT_TESTED（n=3 仅描述性中位数；不作 P95 宣称） |
| 新增 Tauri Release 构建 | 未执行（复用已核验 native-T；本轮 0 次新构建；exe SHA 已复核） |
| 全量前端/后端/E2E测试、CI/GitHub Actions 手动触发、发布 Release、新安装包 | OUT_OF_SCOPE / 未执行（仅定向 16 files/158 tests + vue-tsc + 33 Python 工具单测） |
| 图像首次原始传输/解码优化 | 未声称本轮优化；首见图片仍需原始字节加载/解码（resource 中 H0/E 与 L2 imageReady 仅观测） |

**阶段结论：** 在重新确定的轻量化范围内，功能与性能均支持正式结束第三阶段 B：无已知影响正常使用的功能缺陷，无达到明显门槛且可重复的核心性能退化，没有必须立刻修复的内存问题；仍存在的风险是 n=3 描述性样本、未做长期耐久/长期泄漏、未做同机桌面 B/T 对照以及主动取消的全矩阵项。没有运行全量测试，没有主动触发 CI，没有运行 60 分钟耐久，没有执行完整 Windows 性能矩阵。

## 附：复现命令与日志（本轮实际运行；日志/大 raw 未入库的在本机指定目录）

    # 工作目录 docs/performance/phase3b-data/scripts，py -3.12
    py -3.12 phase3b_f_lightweight.py --mode formal --scenarios L1,L2,L3 --out <本地 raw>/final-formal-BT-isolated
    py -3.12 phase3b_f_lightweight.py --mode short-check --duration 180 --out <本地 raw>/final-short-check-180d
    py -3.12 phase3b_f_final_desktop.py --self-check --out <本地 raw>/final-desktop7
    py -3.12 phase3b_f_final_desktop.py --out <本地 raw>/final-desktop7
    py -3.12 -m unittest phase3b_f_contract_test phase3b_f_core_test -v
    cd ../../../frontend && npx vue-tsc --noEmit
    cd ../../../frontend && npx vitest run <16 个明确文件> --maxWorkers=2
    python scripts/check_docs.py && git diff --check

16 个真实 vitest 文件路径与完整命令、退出码、通过/失败/跳过统计保存在 regression-summary.json 的 commands[0].files / command。

最终证据索引：[final README](phase3b-data/final/README.md)；独立复核：[independent-review.md](phase3b-data/final/independent-review.md)。历史报告 [phase3b.md](phase3b.md) / [phase3b-closeout.md](phase3b-closeout.md) 保留不改写。