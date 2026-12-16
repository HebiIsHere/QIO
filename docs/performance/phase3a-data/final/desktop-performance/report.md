# Agent-B 报告：QIO 0.3.8 第三阶段 A 最终补充验收 — Windows 桌面性能与视觉专项

- 验收人：Agent B（agent-b）
- 工作目录：`D:/qio-dev/QIO_Phase3A_Final_Acceptance/Agent-B`
- 最终工作树脚本/紧凑摘要：`D:/qio-dev/worktrees/qio-p3a-final/docs/performance/phase3a-data/final/desktop-performance/`
- 原始样本：`Agent-B/raw/performance/`；截图：`Agent-B/raw/screenshots/`；构建/环境：`Agent-B/raw/desktop/`
- 未修改生产代码；未 git commit / push；未操作真实用户数据库或正式安装的 QIO。

## 0. 状态总表

| 项 | 状态 | 说明 |
|---|---|---|
| B1 复用并验证 Tauri Release 构建 | PASS | B/T/sidecar SHA256 与简报一致；S 在 Agent-B 自有目录按 fd75a29e 源码 + S dist 补建成功；隔离启动/真实 WebView2/真实 backend 验证通过 |
| B2 D0-D3 数据与初始化 | PASS | D0/D1/D2/D3 每版本 10 有效样本 + 1 warmup；B/T 数据摘要一致；初始化时间与摘要见 §3 |
| B3 每场景实际操作与统计 | PASS | 进入互动、挂载、单卡拖动、分组拖动（D3）、平移、滚轮缩放、返回对话、进入设置、从设置返回；真实 Tauri Release WebView2 CDP 输入；统计见 §4 |
| B4 减少占用 | PASS | 全部正式输入通过 WebView2 CDP；未长期占用系统鼠标键盘；未抢前台/改桌面布局/关闭无关应用；未使用 Edge 组件测试结果 |
| B5 S1/S5 专项复测 | PASS | S1 B/S 各 12 有效；S5 pan/zoom B/S 各 12 有效；0 invalid；旧异常未复现；判定见 §5 |
| B6 S4 缩放专项 | PASS | 三前置条件 B/S/T 各 12 有效样本；11.3% 退化未稳定复现 |
| B7 视觉与交互验收 | PASS | 22 张真实截图 + 实际读图 + 几何/像素检查；无白屏/卡片消失/工具栏偏移 |
| B8 Windows 资源采集 | PASS | D3/D1 × B/T/S 六阶段；区分 WS/Private/GPU 共享 |
| 报告与原始证据 | PASS | 原始 JSON 可复算；summary.json 由 summarize.py 生成；Lead 续写 §6–§9 |

## 1. 环境、构建与隔离

### 1.1 实际构建 SHA256（Get-FileHash / hashlib 复核）

| 构建 | 路径（Agent-B 隔离副本） | 字节数 | SHA256 | 与简报 |
|---|---|---:|---|---|
| B | `raw/desktop/native-B/qio-B.exe` | 24,975,360 | `E032651A3D0FED29B401D612DE17491208CDB7735416F3A1598CA7CA3D3BFEDF` | 一致 |
| T | `raw/desktop/native-T/qio-T.exe` | 25,032,704 | `8FFC5A523DF9011B62BC2B5D120254C45B8BC2D9EA1DB2041C55F3C1BA8682FF` | 一致 |
| sidecar | `raw/desktop/native-B/qio-backend.exe`（B/T/S 同目录各一份） | 63,638,803 | `D3BBE07CE6B0D23633CD5D43B31119F624B8EA236F5B712EB9014197F6298DF5` | 一致 |
| S（本轮补建） | `raw/desktop/native-S/qio-S.exe` | 24,975,360 | `C4A391DB247A3CC41F313034C261FDED23CF8510CFD0912801B0B9B73EEDF667` | 新构建，见 §1.2 |

- 原始 B/T 位于 `D:/qio-dev/QIO_Phase3A_Closeout/raw/build/qio-B.exe`、`qio-T.exe`；sidecar 位于 `D:/qio-dev/QIO_Phase3A_Closeout/raw/build/tauri-target/release/qio-backend.exe`。
- 工作树 `D:/qio-dev/worktrees/qio-p3a-final`：HEAD `22d7bd1d282d06d75533425fd236768ebd37a618`，分支 `perf/qio-038-phase3a-final`；`git diff --stat c9cd5f84..22d7bd1d -- frontend/src backend/src` 为空（T..H 生产代码无 diff）。
- 未执行 git commit / push；未修改生产代码。

### 1.2 S Tauri Release 补建（Lead 同意，Agent-B 自有目录）

- 来源：`D:/qio-dev/worktrees/qio-p3a-win-t`（只读，未改动），git HEAD `fd75a29ecc1602e975c10221f653f140c101a439`（S）；复制 `frontend/src-tauri` 与 `frontend/dist` 到 `Agent-B/raw/desktop/s-build/frontend/`。
- S dist：429 文件，20,025,099 字节，manifest SHA256 `103d81ae009671f36760a677627259d1a06f10ccf717c2288ac080c7e61c64cb`；src-tauri 823 文件 manifest SHA256 `fc0158452df6b1f3759465e0152b93b8193baa65f244330f0e5abd0b9e2ccd1d`。
- 构建命令：`call "D:\VisualStudio\product\VC\Auxiliary\Build\vcvars64.bat" >nul && cargo build --release --manifest-path <Agent-B>/raw/desktop/s-build/frontend/src-tauri/Cargo.toml --features custom-protocol`；`CARGO_TARGET_DIR=<Agent-B>/raw/desktop/s-build/target`；`RUSTFLAGS=-C target-cpu=native`；cargo exit 0，276.6s。
- 构建前获取 `performance.lock`（owner Agent-B），构建完成即释放；构建日志 `raw/desktop/s-build/cargo-build.log`，记录 `raw/desktop/s-build/build.json`。
- 产物 `raw/desktop/native-S/qio-S.exe`：24,975,360 字节，SHA256 `C4A391DB247A3CC41F313034C261FDED23CF8510CFD0912801B0B9B73EEDF667`；sidecar 复用已验证的 `qio-backend.exe`（D3BBE07C...）。
- 说明：S 与 T 的互动板生产代码相同（S..T 仅 planet 文件/测试变化）；B→S 含 BoardCanvas.vue、BoardLinkLayer.vue、linkEndpoints.ts 等互动板改动。因此 S/T 差异主要反映环境/构建差异，B/S 差异可反映互动板代码变化。

### 1.3 运行环境（`raw/desktop/environment.json`）

- OS：Windows 11 10.0.26200；CPU：Intel Core Ultra 9 285H，16 逻辑/16 物理核，最高 2900 MHz；内存总量 33,820,106,752 字节（约 31.5 GiB）。
- GPU：Intel(R) Arc(TM) 140T GPU (16GB)，驱动 32.0.101.8860；另有虚拟显示适配器。
- 显示：当前主屏 1560×1040；Tauri 窗口 inner 1200×800、outer 1201×801、DPR 2（真实 WebView2 页面实测）。
- WebView2 Runtime：158.0.4370.61（closeout environment 记录）；CDP `/json/version` Browser：`Edg/159.0.4402.55`；UA 为 Windows Chrome/159 Edg/159。
- Python：3.12.10（`C:/Users/zxy/AppData/Local/Programs/Python/Python312/python.exe`）；Playwright 1.60.0；psutil 7.2.2。
- 隔离：每个版本独立 `raw/desktop/native-<V>/`（exe + sidecar）、`raw/desktop/formal/data-<V>/`（QIO_DATA_DIR、SQLite）、`raw/desktop/formal/webview-<V>/`（QIO_WEBVIEW_DATA_DIR）；`WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS=--remote-debugging-port=<port> --remote-allow-origins=*`；本地 fake provider `127.0.0.1:8734`；未触碰用户真实数据目录/正式安装。
- 每个正式样本重新启动对应版本 Tauri Release 进程，避免 B/T/S 同时驻留造成 GPU/CPU/内存干扰；启动后通过真实 backend API 重置板面状态并设置相同初始视口。

## 2. 测量方法与口径

### 2.1 真实 Tauri Release WebView2 输入与采集

- 全部正式数据来自真实 Tauri Release `qio-B.exe` / `qio-T.exe` / `qio-S.exe` 的 WebView2 页面（`http://tauri.localhost/#/`），不是 Edge 组件测试或浏览器 harness。
- 通过 WebView2 CDP（Playwright `connect_over_cdp`）发送鼠标/滚轮输入：`page.mouse.move/down/up/wheel`；未使用系统级鼠标键盘，未抢前台，未改桌面布局，未关闭无关应用。
- 通过 `window.__TAURI_INTERNALS__.invoke('qio_backend_info')` 获取真实 sidecar 端口/token，再通过 HTTP API 创建本地 fake provider credential、完成 onboarding、写入/读取板面状态；token 不落盘。
- 互动页绑定当前话题板（默认话题 `tb_...`，不是 `board_default`）；每个版本首次进入互动后记录实际 board id，后续样本对该 board 重置状态。
- 每个样本：启动应用 → 等待对话页 composer 可用 → 通过 API PUT 初始板面（seq 使用当前 seq）→ 校验 GET 状态摘要/计数 → 清 localStorage 并写入 `qio-board-view:<bid>={x:0,y:0,scale:1}` 与 `qio-board-hint-seen=1` → 点击模式切换进入互动 → 等待挂载稳定 → 执行动作 → 采集指标 → 关闭进程树。
- 初始视口统一 `{x:0,y:0,scale:1}`；窗口统一 1200×800 DPR2；输入轨迹统一（见 §2.3）；B/T/S 使用同一数据集、同一初始视口、同一轨迹。

### 2.2 计时定义（原始 JSON 的 `meta.timingDefinitions` 同步记录）

- `enterInteractiveMs`：点击模式切换的 click 事件 → 第一个 rAF 中 `[data-im="board"]` 出现且宽高 >0。
- `mountStableMs`：board 可见 → 连续 3 个 rAF 满足预期卡片/分组/连线数量且 `[data-im="board-toolbar"]` 可见；`mountTotalMs` = click → stable。
- `dragCard.ms`：卡片上 pointerdown → pointerup（页面内 `performance.now()`）；`firstResponseMs`：pointerdown → 第一个卡片 bounding rect 变化 >0.5px 的 rAF；`driverWallMs`：驱动侧从动作前到 settle 的墙钟。
- `dragGroup.ms`：`.group-head` 上 pointerdown → pointerup；`firstResponseMs`：pointerdown → 第一个组框 rect 变化 >0.5px 的 rAF。
- `pan.ms`：空白视口 pointerdown → pointerup；`firstResponseMs`：pointerdown → 第一个 `.board-surface` computed transform 变化的 rAF；校验 transform 平移量 = (+90,+55)。
- `zoom.ms`：`startFrames`（首个 rAF 后开始采样）→ 6 次滚轮（-120×3、+120×3，间隔 30ms）→ `endFrames`（最后滚轮后 2 个 rAF）的 rAF 时间线跨度；`firstWheelToStyleMutationMs`：首个 wheel → `.board-surface` style 属性 MutationObserver 变化；`firstWheelToRafChangedMs`：首个 wheel → 首个 computed transform 变化的 rAF；`framesAfterFirst`：首个 wheel 后 rAF 数。
- `backToConversation.ms` / `enterSettings.ms` / `backFromSettings.ms`：click 事件 → 首个 rAF 中目标可见（`#composer-input` / `[data-testid="settings-back"]` / `#composer-input`）。
- `maxFrameGapMs`：动作期间相邻 rAF 时间戳最大间隔；`over33`：>33.3ms 的帧间隔数；`over50`：>50ms 数；`longTasks`：`PerformanceObserver({type:'longtask'})` 在动作期间记录的条目（另同时记录帧间隔 >50ms 的列表）。
- `metricsDelta`：CDP `Performance.getMetrics` 动作前/后差值；`LayoutDuration`、`RecalcStyleDuration`、`ScriptDuration`、`TaskDuration` 为秒，报告表格换算为 ms；`LayoutCount`、`RecalcStyleCount` 等保留在原始 JSON。
- `cpuPercent`：动作前后 psutil 进程树 CPU 时间差 / 动作墙钟 ×100；按 qio_main / webview2 / backend / other 分类。D3/D0/S1/S5/S4 使用修复后的 per-action CPU；D1/D2 的 per-action CPU 字段因 harness 累加 bug 为 0，改用 `resourcesStart/End` 的 CPU 时间差 / 样本时长计算 per-sample 平均 CPU（见 §4.4），并在原始 JSON 保留该限制。
- `gc`：CDP `Performance.getMetrics` 未暴露 `GCEvents`（原始 JSON `metricsGCEvents: null`）；记录 `Runtime.getHeapUsage` 前后 usedSize 与差值；测量期间不强制 GC。
- 资源：psutil `memory_info().rss`（工作集）、`.private`（私有提交字节）、`.pagefile`；GPU 专用/共享内存与利用率来自 Windows `Get-Counter` 的 `GPU Process Memory(*)\Dedicated Usage`、`Shared Usage`、`GPU Engine(*)\Utilization Percentage`，按进程树 pid 过滤；工作集不是独占物理内存，GPU shared 为共享内存，报告不将工作集相加当作独占物理内存。

### 2.3 输入轨迹与顺序

- 矩阵：warmup B,T；正式 5 blocks，每 block `B → T → T → B`（每版本 10 有效样本）。
- S1/S5：warmup B,S；正式 6 blocks，每 block `B → S → S → B`（每版本每场景 12 有效样本）。
- S4：warmup B,S,T；正式 6 blocks，每 block `B → S → T → T → S → B`（每版本每条件 12 有效样本）。
- 轨迹：dragCard 10 步 (-6,-4)/步，步间隔 16ms，settle 100ms；dragGroup 同；矩阵 pan 8 步 (+11.25,+6.875)/步，步间隔 16ms，settle 100ms；S4 pan 3 步 (+30,+18.333)/步，步间隔 16ms，settle 0ms（用于“立即缩放”）；zoom 6 次 wheel（-120,-120,-120,+120,+120,+120），间隔 30ms。
- 每样本均重新启动应用并重置板面；warmup 单独记录，不计入正式统计。

### 2.4 减少占用与隔离执行

- 正式输入全部通过真实 Tauri Release 的 WebView2 CDP（`Input.dispatchMouseEvent` / `Input.dispatchMouseWheelEvent` 等由 Playwright 发送）；未使用系统级鼠标键盘，未抢前台，未改桌面布局，未关闭无关应用，未改全局快捷键。
- 未使用 Computer Use 的 `getApp` 路径（历史记录该接口在 Tauri 窗口上超时）；视觉截图使用真实 Tauri WebView2 的 `page.screenshot()`，不是 Edge 组件测试。
- 每个样本独立启动/关闭对应版本进程树（qio 主进程 + sidecar + WebView2 子进程），避免 B/T/S 同时驻留造成资源/GPU 干扰；样本间通过 backend API 重置板面状态，不依赖用户真实数据。
- 正式采集期间未并发构建/测试；S 构建在 `performance.lock` 内完成并释放；S4 fresh 批次在 Lead 要求下于 18:24 中止（未形成正式样本），等待 Agent A 内存采集期间未启动任何 Tauri 正式采集。

## 3. D0-D3 数据摘要与初始化

| 数据集 | 卡片 | 分组 | 连线 | 内容长度（每卡/总） | 初始视口 | B 摘要 SHA256 | T 摘要 SHA256 | 一致 |
|---|---:|---:|---:|---|---|---|---|---|
| D0 | 0 | 0 | 0 | 0 / 0 | 0,0,1 | `ca4376b9a336560318485948277e0bf7381b0d03c70805018630cbb927cec416` | 同左 | 是 |
| D1 | 100 | 0 | 0 | 30 / 3000 | 0,0,1 | `63d690a1dabeb6e524256869da8a13e75e4dc7f772ad28f208796109f7e1b0ca` | 同左 | 是 |
| D2 | 500 | 0 | 0 | 30 / 15000 | 0,0,1 | `316f70a48e5ecea727d6bee4f3b1667efc13fa28b62760f0296bc68689b8bc8e` | 同左 | 是 |
| D3 | 500 | 100 | 200 | 30 / 15000 | 0,0,1 | `4f48f28c16e196adeecd2e4c74c7dc944f2a76d52872c4d2851e93c5e56a2fa0` | 同左 | 是 |

- 摘要定义：对 GET `/api/interactive/boards/{bid}/state` 的归一化状态取语义字段（卡片 id/kind/content/meta/x/y/w/h/checked/hidden/participation/folded/bookmarked/deleted；分组 id/name/defaultName/ordered/x/y/w/h/members/collapsed/deleted；连线 id/src/dst/direction/meaning/curve/deleted；view），按 id 排序后 JSON 规范化 SHA256；原始 JSON 中 `reset.digest` 同时记录 semanticBytes、counts、contentLengths、view。
- D3 布局：c0001..c0004 为可见未分组卡（左上）；g0001..g0100 各 4 成员（c0005..c0404），10×10 网格；其余 96 张未分组卡在下方；200 条连线为 200 个唯一无序端点对（后端按 `frozenset((src,dst))` 去重；初版有 4 对反向重复导致 196 条，已修正生成器并验证 200 条）。
- 初始化：每样本通过 backend API PUT 初始状态（`reset.putMs` 中位：D1 约 39ms、D2 约 60-100ms、D3 约 100-150ms；原始 JSON 每样本记录 `putMs`、`seqBefore/After`、`digest`）；初始化不计入交互耗时。
- 数据摘要校验：每个样本 reset 后 GET 状态并校验 counts 与 semanticSha256；B/T 摘要一致；D3 首次尝试因链接去重失败已中止且不计入正式样本。

## 4. D0-D3 矩阵结果（真实 Tauri Release WebView2，B/T 各 10 有效样本 + 1 warmup）

说明：改善% = (B 中位 − T 中位) / B 中位 × 100；正数表示 T 更低/更快，负数表示 T 更高/更慢。所有数值来自 `raw/performance/matrix-BT-D{0,1,2,3}.json`，由 `summarize.py` 复算到 `summary.json`。

### 4.1 核心交互（中位/最小/最大/P25/P75/P95，ms）

| 数据集 | 操作 | B n | B 中位/最小/最大/P25/P75/P95 (ms) | T n | T 中位/最小/最大/P25/P75/P95 (ms) | B→T 改善% |
|---|---|---:|---|---:|---|---:|
| D0 | pan | 10 | 373.8 / 355.6 / 405.0 / 363.975 / 387.5 / 398.385 | 10 | 359.25 / 340.1 / 390.1 / 347.025 / 375.9 / 388.84 | 3.89 |
| D0 | zoom | 10 | 370.3 / 341.7 / 391.7 / 366.625 / 383.375 / 391.655 | 10 | 375.0 / 348.9 / 391.6 / 360.425 / 375.475 / 391.6 | -1.27 |
| D1 | dragCard | 10 | 557.75 / 542.9 / 670.1 / 555.475 / 576.375 / 648.41 | 10 | 567.9 / 556.8 / 683.4 / 560.975 / 578.4 / 642.675 | -1.82 |
| D1 | pan | 10 | 468.35 / 464.6 / 512.9 / 465.625 / 480.625 / 505.385 | 10 | 481.75 / 454.7 / 508.8 / 467.575 / 494.35 / 504.84 | -2.86 |
| D1 | zoom | 10 | 404.15 / 399.6 / 441.6 / 399.9 / 416.65 / 430.44 | 10 | 408.3 / 400.0 / 433.2 / 408.225 / 417.1 / 433.2 | -1.03 |
| D2 | dragCard | 10 | 1117.7 / 1084.6 / 1273.0 / 1088.925 / 1200.45 / 1260.58 | 10 | 1098.55 / 1056.4 / 1200.9 / 1086.825 / 1105.975 / 1163.82 | 1.71 |
| D2 | pan | 10 | 992.6 / 944.8 / 1159.6 / 975.65 / 1016.325 / 1121.98 | 10 | 972.7 / 933.0 / 1109.8 / 964.3 / 1045.375 / 1087.615 | 2.0 |
| D2 | zoom | 10 | 633.35 / 599.8 / 774.8 / 633.2 / 657.1 / 771.515 | 10 | 637.4 / 599.9 / 658.4 / 633.075 / 656.075 / 658.355 | -0.64 |
| D3 | dragCard | 10 | 3507.95 / 3277.8 / 3721.7 / 3377.975 / 3536.2 / 3641.51 | 10 | 1824.65 / 1729.0 / 1894.3 / 1772.775 / 1858.025 / 1883.185 | 47.99 |
| D3 | dragGroup | 10 | 2634.3 / 2559.7 / 2866.2 / 2583.7 / 2711.875 / 2841.9 | 10 | 1098.55 / 1053.2 / 1119.9 / 1088.3 / 1111.425 / 1118.37 | 58.3 |
| D3 | pan | 10 | 1380.6 / 1315.2 / 1724.2 / 1332.275 / 1438.775 / 1599.325 | 10 | 1440.2 / 1365.5 / 1822.9 / 1390.225 / 1519.825 / 1779.835 | -4.32 |
| D3 | zoom | 10 | 848.25 / 799.9 / 941.6 / 833.05 / 870.825 / 926.615 | 10 | 866.55 / 816.7 / 974.4 / 841.55 / 887.7 / 967.245 | -2.16 |

- D0 无卡片/分组：dragCard、dragGroup N/A；D1/D2 无分组：dragGroup N/A。
- 有效样本/异常：D0 10+10、D1 10+10、D2 10+10、D3 10+10；D0/D1/D2 0 invalid；D3 有 1 次 invalid attempt（B block4 attempt1 在 reset 时 backend `urlopen` 超时，已保留在 `matrix-BT-D3.json` 的 `invalidAttempts`；attempt2 valid，最终仍为 B/T 各 10 有效样本）。D3 首次启动因链接去重失败已中止，不计入正式样本。
- D3 是唯一同时有 500 卡/100 组/200 线的数据集：T 的单卡拖动中位 1824.65ms vs B 3507.95ms（T 快 47.99%），分组拖动 1098.55ms vs 2634.3ms（T 快 58.3%）；平移/缩放 T 略慢（-4.32%/-2.16%），绝对差约 60ms/18ms。
- D1/D2 的 dragCard/pan/zoom 差异均在约 ±3% 内；D0 pan/zoom 差异约 ±4% 内；无稳定大幅退化。

### 4.2 进入互动、挂载与点击导航

| 数据集 | B n | B enterInteractive 中位 | B mountStable 中位/P95/max | B mountTotal 中位 | T n | T enterInteractive 中位 | T mountStable 中位/P95/max | T mountTotal 中位 | mountStable B→T 改善% |
|---|---:|---:|---|---:|---:|---:|---|---:|---:|
| D0 | 10 | 37.3 | 6.25 / 11.32 / 11.5 | 45.4 | 10 | 37.75 | 9.4 / 11.71 / 11.8 | 46.55 | -50.4（绝对差 3.15ms，噪声量级） |
| D1 | 10 | 38.3 | 220.05 / 267.92 / 270.8 | 255.6 | 10 | 37.65 | 212.25 / 240.69 / 245.1 | 251.35 | 3.54 |
| D2 | 10 | 36.6 | 627.95 / 707.905 / 715.6 | 664.05 | 10 | 40.7 | 595.65 / 751.53 / 798.6 | 634.95 | 5.14 |
| D3 | 10 | 35.65 | 870.95 / 970.495 / 976.3 | 905.75 | 10 | 37.75 | 735.0 / 849.135 / 885.0 | 770.45 | 15.61 |

| 数据集 | 操作 | B n | B 中位/最小/最大/P95 (ms) | T n | T 中位/最小/最大/P95 (ms) | B→T 改善% |
|---|---|---:|---|---:|---|---:|
| D0 | backToConversation | 10 | 15.8 / 15.0 / 24.7 / 22.855 | 10 | 14.75 / 14.4 / 16.8 / 16.08 | 6.65 |
| D0 | enterSettings | 10 | 69.25 / 62.7 / 80.4 / 79.455 | 10 | 66.85 / 63.1 / 78.7 / 75.64 | 3.47 |
| D0 | backFromSettings | 10 | 18.7 / 17.1 / 21.1 / 20.92 | 10 | 18.1 / 17.0 / 19.3 / 19.255 | 3.21 |
| D1 | backToConversation | 10 | 23.85 / 22.1 / 28.8 / 27.09 | 10 | 23.85 / 22.2 / 32.8 / 31.855 | 0.0 |
| D1 | enterSettings | 10 | 64.2 / 59.8 / 74.7 / 71.82 | 10 | 64.6 / 62.3 / 105.7 / 89.86 | -0.62 |
| D1 | backFromSettings | 10 | 15.75 / 15.3 / 19.8 / 19.26 | 10 | 16.5 / 15.5 / 30.0 / 26.04 | -4.76 |
| D2 | backToConversation | 10 | 51.2 / 45.5 / 69.4 / 64.99 | 10 | 46.65 / 44.9 / 49.1 / 49.01 | 8.89 |
| D2 | enterSettings | 10 | 70.35 / 62.9 / 154.6 / 138.175 | 10 | 66.7 / 64.0 / 77.2 / 75.805 | 5.19 |
| D2 | backFromSettings | 10 | 17.15 / 15.5 / 40.1 / 32.765 | 10 | 17.9 / 15.3 / 21.4 / 20.5 | -4.37 |
| D3 | backToConversation | 10 | 72.7 / 59.0 / 127.1 / 107.3 | 10 | 67.9 / 64.0 / 74.7 / 73.98 | 6.6 |
| D3 | enterSettings | 10 | 73.85 / 67.2 / 82.7 / 81.71 | 10 | 70.85 / 65.4 / 75.2 / 75.02 | 4.06 |
| D3 | backFromSettings | 10 | 16.45 / 14.9 / 20.3 / 20.165 | 10 | 16.6 / 15.2 / 18.4 / 18.22 | -0.91 |

### 4.3 首次响应、帧间隔、长任务、样式/布局/脚本耗时（中位数）

| 数据集 | 操作 | 版本 | firstResponse 中位 ms | maxFrameGap 中位 ms | over33 中位 | longTasks 总数 | layout 中位 ms | recalcStyle 中位 ms | script 中位 ms | task 中位 ms | CPU% 中位 | saveWait 中位 ms |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| D0 | pan | B | 55.75 | 11.55 | 0.0 | 0 | 0.0 | 14.0 | 4.0 | 44.0 | 18.725 | — |
| D0 | pan | T | 54.2 | 11.25 | 0.0 | 0 | 0.0 | 13.0 | 4.0 | 43.0 | 18.545 | — |
| D0 | zoom | B | — | 11.8 | 0.0 | 0 | 0.0 | 10.0 | 4.0 | 30.0 | 18.725 | — |
| D0 | zoom | T | — | 11.25 | 0.0 | 0 | 0.0 | 9.0 | 4.0 | 29.0 | 18.545 | — |
| D1 | dragCard | B | 91.75 | 39.2 | 1.0 | 1 | 3.0 | 16.0 | 25.0 | 269.0 | 26.8 | 426.335 |
| D1 | dragCard | T | 93.05 | 38.5 | 1.0 | 1 | 3.0 | 15.0 | 25.0 | 270.0 | 29.015 | 425.055 |
| D1 | pan | B | 67.5 | 25.25 | 0.0 | 0 | 1.0 | 57.0 | 13.0 | 194.0 | 26.8 | — |
| D1 | pan | T | 66.8 | 25.75 | 0.0 | 0 | 1.0 | 55.0 | 13.0 | 196.0 | 29.015 | — |
| D1 | zoom | B | — | 25.35 | 0.0 | 0 | 1.0 | 37.0 | 7.0 | 134.0 | 26.8 | — |
| D1 | zoom | T | — | 26.7 | 0.0 | 0 | 1.0 | 42.0 | 7.0 | 136.0 | 29.015 | — |
| D2 | dragCard | B | 219.7 | 143.6 | 12.0 | 117 | 9.0 | 51.0 | 69.0 | 967.0 | 43.245 | 448.045 |
| D2 | dragCard | T | 210.55 | 135.15 | 12.0 | 107 | 9.0 | 51.0 | 68.0 | 933.0 | 42.61 | 453.445 |
| D2 | pan | B | 154.45 | 87.8 | 10.0 | 82 | 1.0 | 251.0 | 15.0 | 788.0 | 43.245 | — |
| D2 | pan | T | 153.4 | 88.2 | 10.0 | 81 | 1.0 | 251.0 | 15.0 | 782.0 | 42.61 | — |
| D2 | zoom | B | — | 78.45 | 7.0 | 60 | 3.0 | 156.0 | 6.0 | 495.0 | 43.245 | — |
| D2 | zoom | T | — | 78.5 | 6.0 | 60 | 3.0 | 160.0 | 6.0 | 491.0 | 42.61 | — |
| D3 | dragCard | B | 635.5 | 350.0 | 22.0 | 140 | 12.0 | 75.0 | 169.0 | 3638.0 | 69.975 | 506.19 |
| D3 | dragCard | T | 375.4 | 219.05 | 23.0 | 137 | 12.0 | 76.0 | 156.0 | 1796.0 | 63.515 | 462.63 |
| D3 | dragGroup | B | 427.05 | 276.7 | 13.0 | 120 | 10.0 | 23.0 | 70.0 | 2662.0 | 69.975 | 488.11 |
| D3 | dragGroup | T | 145.35 | 151.25 | 12.0 | 115 | 11.0 | 23.0 | 62.0 | 1011.0 | 63.515 | 418.84 |
| D3 | pan | B | 192.35 | 113.5 | 10.0 | 88 | 3.0 | 453.0 | 16.0 | 1226.0 | 69.975 | — |
| D3 | pan | T | 185.6 | 114.2 | 11.0 | 89 | 3.0 | 456.0 | 18.0 | 1260.0 | 63.515 | — |
| D3 | zoom | B | — | 111.15 | 11.0 | 60 | 13.0 | 300.0 | 5.0 | 773.0 | 69.975 | — |
| D3 | zoom | T | — | 114.55 | 11.0 | 60 | 13.0 | 308.0 | 5.0 | 803.0 | 63.515 | — |

- D3 拖动：T 的 firstResponse 明显更低（单卡 375.4 vs 635.5ms；分组 145.35 vs 427.05ms），maxFrameGap 更低（219.05 vs 350ms；151.25 vs 276.7ms），task 时间更低（1796 vs 3638ms；1011 vs 2662ms）；layout/recalcStyle 接近，script 略低。说明 T 的拖动改善主要来自任务/脚本/渲染调度减少，而非样式重算或布局量下降。
- D3 平移/缩放：T 的 task 略高（1260 vs 1226ms；803 vs 773ms），recalcStyle 略高（456 vs 453ms；308 vs 300ms），与中位耗时略慢一致；差异约 2-4%。
- D1/D2 的 firstResponse/maxFrameGap/over33/longTasks 基本一致；D2 拖动有约 117/107 个 longtask 条目（500 卡无分组），D3 拖动约 140/137（500 卡 100 组 200 线）；D1 仅 1 个 longtask。
- `saveWait` 为拖动提交后等待自动保存完成的时间（含防抖）；D3 B 506ms/T 463ms（单卡），B 488ms/T 419ms（分组）；D1/D2 约 425-453ms。

### 4.4 CPU 与内存（矩阵样本）

- D1/D2 per-action CPU 字段因 harness 累加 bug 为 0；下表 CPU% 为 `resourcesStart/End` 进程 CPU 时间差 / 样本时长 ×100 的 per-sample 平均（D1 B 26.8% / T 29.0%；D2 B 43.2% / T 42.6%）；D3/D0 为修复后的 per-action CPU（D3 B 约 63.5-70.0% / T 约 63.5%；D0 约 18.5-18.7%）。
- 内存（工作集 rss，中位；单位 MB，1MB=1,000,000 字节；不是独占物理内存）：

| 数据集 | 版本 | 样本开始 qio_main | 样本开始 WebView2 | 样本开始 backend | 样本结束 qio_main | 样本结束 WebView2 | 样本结束 backend |
|---|---|---:|---:|---:|---:|---:|---:|
| D1 | B | 62.46 | 932.95 | 117.95 | 62.78 | 1239.29 | 119.01 |
| D1 | T | 62.32 | 934.07 | 117.91 | 62.67 | 1194.77 | 118.97 |
| D2 | B | 62.49 | 1042.29 | 125.36 | 65.84 | 1389.79 | 126.17 |
| D2 | T | 62.41 | 1039.00 | 125.41 | 65.82 | 1410.02 | 126.11 |
| D3 | B | 62.49 | 1120.24 | 127.95 | 65.89 | 1615.56 | 129.05 |
| D3 | T | 62.46 | 1114.93 | 127.84 | 65.84 | 1550.91 | 128.23 |

- 私有提交字节（private）与进程数见 `summary.json` 的 `resourcesStartPrivate/resourcesEndPrivate/resourcesStartCount/resourcesEndCount`；WebView2 子进程数约 6 个（含 GPU/utility/renderer 等），backend 2 个（PyInstaller launcher + 服务进程），qio_main 1 个。
- 详细分阶段资源（含 GPU 专用/共享内存、CPU 采样）见 §8。

## 5. S1/S5 专项复测（B/S，真实 Tauri Release WebView2，每版本每场景 12 有效样本）

### 5.1 结果

| 场景 | 操作 | 版本 | n | 中位/最小/最大/P25/P75/P95 (ms) | firstResponse 中位 | maxFrameGap 中位 | over33 中位 | longTasks 总数 | layout 中位 ms | recalcStyle 中位 ms | script 中位 ms | task 中位 ms | CPU% 中位 | saveWait 中位 ms |
|---|---|---|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| S1 | dragCard | B | 12 | 529.75 / 526.2 / 546.2 / 529.05 / 535.525 / 545.54 | 75.1 | 22.5 | 0.0 | 0 | 3.0 | 10.0 | 20.0 | 170.0 | 72.1 | 429.105 |
| S1 | dragCard | S | 12 | 528.95 / 511.6 / 543.7 / 527.85 / 530.05 / 543.535 | 73.5 | 20.65 | 0.0 | 0 | 3.0 | 11.0 | 20.0 | 164.0 | 72.965 | 428.845 |
| S5 | pan | B | 12 | 2046.3 / 1901.8 / 2336.0 / 1935.2 / 2129.3 / 2270.11 | 321.25 | 184.15 | 18.0 | 120 | 2.0 | 893.0 | 7.0 | 2000.0 | 115.52 | — |
| S5 | pan | S | 12 | 1972.95 / 1883.7 / 2122.9 / 1919.225 / 2042.75 / 2094.08 | 320.75 | 158.25 | 18.0 | 120 | 3.0 | 857.0 | 7.0 | 1905.0 | 100.745 | — |
| S5 | zoom | B | 12 | 1212.6 / 1153.5 / 1458.9 / 1183.45 / 1231.175 / 1385.255 | — | 161.55 | 10.0 | 72 | 18.0 | 527.0 | 7.0 | 1162.0 | 127.505 | — |
| S5 | zoom | S | 12 | 1192.9 / 1075.3 / 1308.4 / 1158.55 / 1245.9 / 1308.345 | — | 158.8 | 10.0 | 72 | 16.0 | 523.0 | 7.0 | 1143.0 | 130.905 | — |

- 改善（B→S，正数=S 更快）：S1 dragCard +0.15%；S5 pan +3.58%；S5 zoom +1.62%。
- 数据摘要：S1 B/S 一致 `66bccefc9789874925113bc8fba397f607683301d1c359f9973d745427edc44f`；S5 B/S 一致 `34f323ef3c4868b1e6b88aee421f0500010760b5d617822f8a1d0c6a43cb1f2a`。
- 样本数：S1 B 12 / S 12；S5 pan B 12 / S 12；S5 zoom B 12 / S 12；共 48 formal + 4 warmup；0 invalid；0 page errors。
- 操作前空闲状态：所有 S1/S5 样本 `preIdle.saves.pending=0`、`document.visibilityState=visible`、`document.hasFocus=true`；S5 zoom `pendingAtStart=0`、`savesDuringZoom=0`（全部 12+12 样本）。
- 保存状态：S1 dragCard 提交后自动保存完成等待中位 B 429.1ms / S 428.8ms；S5 pan/zoom 不触发板面保存（view 仅本地缓存）。

### 5.2 旧异常判定

- 历史异常（TASK-B 记录）：S1 单卡拖动 B 312ms / S 825ms；S5 平移 B 1425ms / S 3915ms；S5 缩放 B 1275ms / S 3664ms。
- 本轮真实 Tauri Release 结果：S1 dragCard B 529.75ms / S 528.95ms（S 快 0.15%，无稳定退化）；S5 pan B 2046.3ms / S 1972.95ms（S 快 3.58%）；S5 zoom B 1212.6ms / S 1192.9ms（S 快 1.62%）。旧异常均未复现。
- 异常帧/长任务：S1 两版本 longTasks 总数 0、over33 中位 0；S5 pan 两版本 longTasks 总数均 120、over33 中位 18；S5 zoom 两版本 longTasks 总数均 72、over33 中位 10；两版本帧间隔分布接近，无 S 侧异常帧集中。
- 样式重算/脚本：S1 recalcStyle 中位 B 10ms / S 11ms，script B 20ms / S 20ms；S5 pan recalcStyle B 893ms / S 857ms，script 均 7ms；S5 zoom recalcStyle B 527ms / S 523ms，script 均 7ms；无 S 侧稳定升高。
- 离群样本：S1 两版本均无 >2×中位离群（B 最大 546.2ms、S 最大 543.7ms，中位约 529ms）；S5 pan 两版本均无 >2×中位离群（B 最大 2336.0ms、S 最大 2122.9ms，中位约 2.0s）；S5 zoom B 有 2 个偏高样本 1458.9ms（block 2，18:20:33-45）与 1325.0ms（block 4，18:22:08-20），S 最大 1308.4ms（block 4，18:22:20-44），两版本在 18:22:08-44 附近均出现约 1.3s 的偏高簇，之后 B 18:22:44-56 的 pan 达 2336ms（B 最大）。
- 外部干扰记录：Lead 在 18:22:50 左右做过一次短 UI probe（可能占用 1420/8734 数秒），时间落在 S5 B block4 order43（18:22:44-56）内；该样本 pan 2336ms 为 B 最大、zoom 1191.7ms 正常。B zoom 的 1458.9/1325.0ms 与 S zoom 的 1308.3/1308.4ms 均发生在 probe 之前（18:20:33-18:22:44），是跨 B/S 的短时系统波动簇，不是 S 侧独有；S5 全部样本 valid、0 invalid；中位数 B pan 2046.3 vs S 1972.95、B zoom 1212.6 vs S 1192.9 仍接近，不改变结论。
- 判定：**旧异常属于历史/环境或测试工具相关的偶发/不可复现现象，不是当前真实 Tauri Release 的稳定性能退化**；本轮未发现 S 相对 B 的稳定退化（S1/S5 中位均 S 略快或持平）。无法把旧异常归因到当前生产代码的稳定退化；历史旧数据与当前 Tauri 环境/构建不同，不能直接比较绝对值。


## 6. S4 缩放专项（Lead 接管补完）

真实 Tauri Release WebView2，D3 500 卡/100 组/200 线；B/S/T 各 12 有效样本/条件（fresh 12+12+12；after_drag_pan 12+12+12；after_drag_pan_saved 主批次 10+10+10 + 补采 2+2+2，补采因 C: 盘临时空间耗尽导致 sidecar 解压失败，改用 D: 临时目录后 6/6 有效；主批次 block 5 的 18 次启动失败均记录在 invalidAttempts，不计入有效样本）。

| 前置条件 | B n / 中位 ms | S n / 中位 ms | T n / 中位 ms | B→T 改善% | S→T 改善% |
|---|---|---:|---:|---:|---:|
| fresh（新页面挂载后单独缩放） | 12 / 1173.85 | 12 / 1160.10 | 12 / 1194.50 | −1.76%（T 慢） | −2.97%（T 慢） |
| after_drag_pan（拖动+平移后立即缩放） | 12 / 829.60 | 12 / 816.50 | 12 / 808.20 | +2.58%（T 快） | +1.02%（T 快） |
| after_drag_pan_saved（拖动+平移+自动保存后缩放） | 12 / 843.10 | 12 / 825.75 | 12 / 837.55 | +0.66%（T 快） | −1.43%（T 慢） |

- 首帧响应（firstWheelToRafChangedMs 中位）：fresh B 140.8 / S 127.5 / T 134.75 ms；after_drag_pan B 101.95 / S 96.2 / T 102.55 ms；after_drag_pan_saved B 104.6 / S 101.6 / T 103.7 ms。
- 最大帧间隔（maxFrameGapMs 中位）：fresh B 150.6 / S 149.7 / T 148.4 ms；after_drag_pan B 110.7 / S 106.75 / T 110.95 ms；after_drag_pan_saved B 113.25 / S 110.45 / T 111.95 ms。
- 样式重算（RecalcStyleDuration 中位）：fresh B 464 / S 461 / T 483 ms；after_drag_pan B 287 / S 279 / T 283 ms；after_drag_pan_saved B 285 / S 288 / T 285 ms。布局（LayoutDuration）：fresh 22/22/23 ms；after_drag_pan 12/12/12 ms；after_drag_pan_saved 13/12/13 ms。JS 执行（ScriptDuration）：fresh 7/7/7 ms；after_drag_pan 5/6/6 ms；after_drag_pan_saved 5/8/6 ms。TaskDuration：fresh 1126/1115/1156 ms；after_drag_pan 753/748/745 ms；after_drag_pan_saved 767/775/771 ms。
- 自动保存状态：所有条件所有样本 `pendingAtStart=0`、`pendingAtEnd=0`、`savesDuringZoom=0`；after_drag_pan_saved 在缩放前等待保存完成，saveWaitBeforeZoom 中位 B 96.6 / S 102.0 / T 97.7 ms。after_drag_pan 条件不等待保存，缩放期间无保存请求。
- GC：CDP Performance.getMetrics 未暴露 GCEvents（记录为 null）；Runtime.getHeapUsage 前后差值波动较大（含未强制 GC 的临时对象），未在测量中强制 GC；不据此判定泄漏。
- 判定：上一轮浏览器组件 harness 的 B 737.5 / T 820.8 ms（+11.3%）在真实 Tauri Release 中未稳定复现。T 相对 B 在 fresh 条件慢 1.76%，在 after_drag_pan 快 2.58%，在 after_drag_pan_saved 快 0.66%，方向不一致且幅度均 <3%；S 相对 B 为 −1.17% / −1.58% / −2.06%。无稳定缩放退化，不列入第三阶段 B 必须开发范围；保留为后续性能观察项。


## 7. 视觉与交互验收（Lead 接管补完）

真实 Tauri Release WebView2 截图 22 张（1200×800 CSS px、DPR2，2400×1600 px），覆盖 B/T 的 D1 100 卡、D2 500 卡、D3 500 卡/100 组/200 线，以及 D3 单卡拖动中、分组拖动中、拖动后、分组拖动后、缩放后、平移后、卡片工具栏、返回对话、设置。已实际读取并检查代表性截图（`Agent-B/raw/screenshots/D1-board-T.png`、`D2-board-T.png`、`D3-board-T.png`、`D3-dragcard-mid-T.png`、`D3-draggroup-mid-T.png`、`D3-after-zoom-T.png`、`D3-after-pan-T.png`、`D3-toolbar-T.png`、`D3-conversation-T.png`、`D3-settings-T.png` 及 B 对照）。

- 像素对照：D1/D2/D3 板面、单卡拖动中/后、分组拖动中/后、缩放后、平移后、工具栏、设置共 11 组 B/T 截图 `meanAbsDiff=0.0`（逐像素一致）；返回对话截图 `meanAbsDiff=0.0029`、`maxAbsDiff=139`、`fractionPixelsGt8=6.3e-05`，差异来自动态星球/时间戳等非布局内容。所有截图 `whiteScreen=false`。
- 实际观察：未出现白屏；未观察到卡片消失、卡片异常跳动、分组错位、工具栏偏移、文字/图片异常或明显交互延迟。单卡拖动时卡片高亮并随指针移动，分组拖动时组框与成员一起移动，连线随卡片/分组/缩放/平移更新；工具栏在顶部与底部保持定位；返回对话与设置页面渲染正常。
- 连线：D3 复杂板面 200 条连线在初始视口内较密，部分连线标签/曲线相互重叠并穿过卡片区域；B/T 截图逐像素一致，属于既有密集板面可读性限制，不是本轮回归。连线端点检查（相对卡片矩形）最大 41.05 px、中位 23 px，视觉上端点接在卡片边缘连接点/手柄上，未观察到脱离端点。
- 限制：静态截图与拖动中间帧未观察到闪烁；未录制完整视频，无法证明任意瞬间无闪烁。视觉检查与正式性能计时分开执行。

## 8. Windows 资源采集（Lead 接管补完）

真实 Tauri Release，D3（500 卡/100 组/200 线）与 D1（100 卡）各 B/T/S 一次完整阶段采集；D3 表如下（单位 MiB，CPU 为阶段 0.5s 采样值，GPU 专用/共享来自 Windows GPU 计数器；工作集不是独占物理内存）。

| 版本 | 阶段 | QIO 主进程 WS | QIO 主进程 Private | WebView2 子进程数 | WebView2 WS | WebView2 Private | Python 后端 WS | GPU 专用 | GPU 共享 | CPU% |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| B | 启动稳定 | 47.1 | 22.7 | 6 | 854.2 | 624.7 | 121.3 | 0.0 | 171.3 | 5.91 |
| B | 进入互动板 | 50.6 | 24.5 | 6 | 859.8 | 621.9 | 121.9 | 0.0 | 204.7 | 0.0 |
| B | 完成拖动后 | 50.6 | 24.4 | 6 | 1002.5 | 764.2 | 122.5 | 0.0 | 244.7 | 8.94 |
| B | 完成连续缩放后 | 50.6 | 24.4 | 6 | 1076.1 | 836.0 | 122.5 | 0.0 | 276.2 | 8.95 |
| B | 返回对话后 | 50.5 | 23.5 | 6 | 1235.4 | 988.1 | 122.6 | 0.0 | 279.1 | 29.66 |
| B | 返回对话并闲置后 | 50.5 | 23.5 | 6 | 738.6 | 487.1 | 122.6 | 0.0 | 189.8 | 0.0 |
| T | 启动稳定 | 47.0 | 22.4 | 6 | 844.7 | 617.5 | 122.0 | 0.0 | 171.3 | 32.73 |
| T | 进入互动板 | 50.4 | 23.4 | 6 | 826.2 | 590.0 | 122.5 | 0.0 | 204.4 | 5.94 |
| T | 完成拖动后 | 50.5 | 23.3 | 6 | 930.5 | 694.0 | 121.9 | 0.0 | 245.9 | 11.85 |
| T | 完成连续缩放后 | 50.5 | 23.3 | 6 | 989.9 | 752.5 | 121.9 | 0.0 | 272.8 | 23.81 |
| T | 返回对话后 | 50.6 | 23.3 | 6 | 1157.0 | 910.3 | 122.1 | 0.0 | 274.8 | 11.79 |
| T | 返回对话并闲置后 | 50.6 | 23.3 | 6 | 746.1 | 498.0 | 122.1 | 0.0 | 208.9 | 5.95 |
| S | 启动稳定 | 47.0 | 22.3 | 6 | 826.0 | 596.5 | 121.1 | 0.0 | 171.2 | 8.91 |
| S | 进入互动板 | 50.3 | 23.8 | 6 | 830.3 | 595.5 | 121.4 | 0.0 | 204.5 | 0.0 |
| S | 完成拖动后 | 50.5 | 23.8 | 6 | 950.0 | 715.0 | 121.6 | 0.0 | 242.7 | 11.89 |
| S | 完成连续缩放后 | 50.4 | 23.7 | 6 | 1023.0 | 785.2 | 121.6 | 0.0 | 274.2 | 8.76 |
| S | 返回对话后 | 50.5 | 23.8 | 6 | 1042.0 | 795.3 | 121.8 | 0.0 | 283.4 | 0.0 |
| S | 返回对话并闲置后 | 50.5 | 23.7 | 6 | 739.6 | 491.1 | 121.8 | 0.0 | 190.4 | 8.92 |

D1 同样完成 B/T/S 六阶段采集（见 `resources-BTS.json`）；D1 的 WebView2 工作集约 700–1000 MiB、私有约 440–780 MiB，QIO 主进程 WS 约 47–53 MiB，后端 WS 约 121–128 MiB，GPU 专用 0、共享约 180–306 MiB。矩阵样本结束时的资源中位数（D0–D3，B/T）：QIO 主进程 WS 59.8–62.8 MiB、Private 29.6–31.0 MiB；WebView2 6 个子进程、WS 1029.8–1540.7 MiB、Private 792.6–1302.6 MiB；后端 WS 111.7–123.1 MiB。D3 B/T：QIO WS 62.8/62.8 MiB、Private 30.6/30.9 MiB；WebView2 6 个、WS 1540.7/1479.1 MiB、Private 1302.6/1240.3 MiB；后端 WS 123.1/122.3 MiB。工作集、私有提交、共享 GPU 内存分别记录，未将进程工作集相加当作独占物理内存。CPU 采样受系统负载影响明显（0–32.7%），仅作阶段参考。

## 9. 限制与结论

- 本轮真实 Tauri Release 的 D0–D3、S1/S5、S4 三条件、资源与视觉均已完成；B/T 数据摘要一致，样本数达到要求。
- S4 的 11.3% 退化未在真实 Tauri Release 稳定复现；S1/S5 旧异常未复现；不列入第三阶段 B 必须开发范围。
- D1/D2 per-action CPU 字段因 harness 累加 bug 为 0，已用 resourcesStart/End 进程 CPU 时间差计算 per-sample 平均；D3/D0 使用修复后 per-action CPU。
- 视觉为静态截图与拖动中间帧，未录屏；D3 密集连线标签重叠为既有可读性限制，B/T 逐像素一致。
- 未修改生产代码；未运行全量测试；未触发 CI。
