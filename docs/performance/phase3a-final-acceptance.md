# QIO 0.3.8 第三阶段 A 最终补充验收报告

日期：2026-12-16（Asia/Shanghai）。仓库：`HebiIsHere/QIO`，目标分支 `perf/qio-038-phase3a`。

- 第三阶段 A 开发前基线 B = `4bc9d0e3107b07ac048137f733b5e3b7d21bd454`
- 第一轮交付 S = `fd75a29ecc1602e975c10221f653f140c101a439`
- 第三阶段 A 收尾生产代码 T = `c9cd5f842633fcc1dcca2fcf5b8bffbba009526c`
- 本轮起点远端 H = `22d7bd1d282d06d75533425fd236768ebd37a618`
- 本轮只处理上一轮遗留问题；未重新运行完整 60 分钟耐久、未运行全量测试、未触发 CI、未实施第三阶段 B。

## 1. 两个子智能体完成情况

### Agent A（后台加速内存与耐久专项）

- 实际完成：阅读历史脚本与前端实现；搭建真实生产前端 dist-T + 真实 Python 后端 + 本地假模型 + 临时 SQLite 的隔离环境 `qio_env.py`；完成真实 UI 探测（对话/互动/设置/星球/卡片新增编辑删除/保存回执）；完成 H0–H3 堆快照的独立分析（`Agent-A/raw/memory/H*-analysis.json`）。
- 执行时间：约 17:14 派出，17:40–19:25 完成环境、探测、分析与正式轮数据核对；后台子智能体在写最终报告前异常终止（`UNKNOWN`），未留下最终报告。正式采集脚本 `endurance_v3.py` 由 Lead 在 Agent A 的 `qio_env.py` 基础上落盘并执行；Agent A 的分析结果与原始数据由 Lead 汇总为 `Agent-A/report.md`。
- 交付文件：`Agent-A/report.md`、`Agent-A/scripts/{qio_env.py,endurance_v3.py,...}`、`Agent-A/raw/lead/{endurance-v3.json,formal-result.json,harness-self-check.json}`、`Agent-A/raw/memory/H*-analysis.json`、`Agent-A/snapshots/lead/H0..H3-{natural,gc}.heapsnapshot`、无效轮次证据 `Agent-A/raw/lead/invalid-*` 与 `Agent-A/snapshots/lead/invalid-*`。

### Agent B（Windows 桌面性能与视觉专项）

- 实际完成：核验 B/T/sidecar SHA256 与生产代码一致性；在 Agent-B 自有目录按 S 源码 `fd75a29e` + S dist 补建 S Tauri Release（SHA256 `C4A391DB247A3CC41F313034C261FDED23CF8510CFD0912801B0B9B73EEDF667`）；完成真实 Tauri Release WebView2 的 D0–D3 B/T 矩阵（每版本每适用核心交互 10 有效样本 + 1 warmup）；完成 S1/S5 B/S 专项（每版本每场景 12 有效样本）；完成 S4 fresh 条件（B/S/T 各 12 有效样本）；编写并复制桌面采集脚本、摘要与报告 §1–5。
- 执行时间：约 17:14 派出，17:25–19:34 完成构建核验、矩阵、S1/S5、S4 fresh；后台子智能体在 S4 `after_drag_pan` 启动后异常终止（`UNKNOWN`），未完成 S4 后两条件、资源采集、视觉截图与最终报告。Lead 接管并完成剩余 S4 条件、资源、视觉与报告汇总。
- 交付文件：`Agent-B/report.md`（Lead 续写完成）、`Agent-B/scripts/*`、`Agent-B/raw/performance/{matrix-BT-D0..D3.json,s1s5-BS.json,s4-BST-fresh.json,...}`、`Agent-B/raw/screenshots/*`、`Agent-B/raw/desktop/*`；工作树 `docs/performance/phase3a-data/final/desktop-performance/`。

## 2. 加速内存验收

- 有效操作 **1,500**；失败 **0**；重试 **0**；实际耗时 **1175.09 s（19 分 35 秒）**；主文档标识数量 **1**；页面刷新 **0**；应用重启 **0**；页面错误 **0**。
- 操作计数：A01 页面往返 200；A02 星球展开中切页 100；A03 星球完整展开收起 100；A04 设置往返 200；A05 卡片拖动 300；A06 板面平移缩放 300；A07 卡片新增/编辑/删除周期 200；A08 混合内容板加载退出 100。
- 版本：测试仓库 HEAD `22d7bd1d...`；实际加载 dist-T manifest `1ac14afc...`（429 文件 / 20,126,884 字节）；脚本 SHA256 `139e7574...`；Chrome 158.0.8127.108 headless；临时 SQLite SHA256 `5e55fde2...`。
- A4 自检：超时不刷新、失败不计有效、Esc 恢复身份不变、独立页面 reload 被识别、错误写日志、后续操作继续、版本正确，全部 PASS。

| 操作次数 | JS 堆 (MiB) | DOM 节点 | Live DOM | 监听器 | 分离旧页面 |
|---:|---:|---:|---:|---:|---|
| 0 | 10.02 | 271 | 125 | 202 | 0（H0） |
| 300 | 14.94 | 271 | 125 | 202 | 0（H1） |
| 600 | 15.74 | 271 | 125 | 202 | —（未单独快照） |
| 900 | 16.55 | 271 | 125 | 202 | 0（H2） |
| 1200 | 17.12 | 271 | 125 | 202 | —（未单独快照） |
| 1500 | 17.14 | 271 | 125 | 202 | 0（H3） |

完整 16 个采样点（每 100 次）见 `Agent-A/report.md` 与 `summary/acceptance-summary.json`。DOM 节点/监听器在 271/202（对话/空板）与 587/320（互动板 3 卡）之间随业务状态切换，无累积；JS 堆 10.02→17.14 MiB（峰值 21.99 MiB）；浏览器 RSS 834.7→1277.1 MiB 波动；后端 RSS 4.2–4.3 MiB。

H0–H3 GC 后堆快照：detached native 恒为 4（template/i/DocumentFragment/canvas 256×256 各 1）；detached conversation/planet canvas/board canvas/board card 全部 0；Closure 13,979→14,023、监听器 374→382、Observer 10、objectsDetached 为空、WebGL 350→309，无持续累积。节点总数 281,982→338,610 的增长来自 CSS/字体/网络资源缓存等非旧页面对象。

**加速重复操作内存验收：PASS。完整 60 分钟连续耐久验收：DEFERRED，推迟至第三阶段 B 完成后执行。**

## 3. Windows 桌面性能对照（真实 Tauri Release）

环境：真实 Tauri Release（B/T 复用历史构建，S 在 Agent-B 自有目录补建），WebView2 Runtime 158.0.4370.61 / Edge 159.0.4402.55，1200×800 CSS px、DPR 2，隔离 `QIO_DATA_DIR`/`QIO_WEBVIEW_DATA_DIR`，真实 Python sidecar，本地假 provider。B/T 使用相同数据集、坐标、分组成员、连线拓扑、内容长度、初始视口与数据摘要；初始化不计入正式交互耗时。每版本每适用核心交互 10 有效样本 + 1 warmup，B→T→T→B 交替。

| 数据集 | 操作 | B 中位数 ms | T 中位数 ms | 改善%（正=T 更快） | 样本 |
|---|---|---:|---:|---:|---|
| D0 0/0/0 | pan | 373.8 | 359.25 | +3.89% | B/T 各 10 |
| D0 | zoom | 370.3 | 375.0 | −1.27% | 各 10 |
| D0 | backToConversation | 15.8 | 14.75 | +6.65% | 各 10 |
| D0 | enterSettings | 69.25 | 66.85 | +3.47% | 各 10 |
| D0 | backFromSettings | 18.7 | 18.1 | +3.21% | 各 10 |
| D1 100/0/0 | dragCard | 557.75 | 567.9 | −1.82% | 各 10 |
| D1 | pan | 468.35 | 481.75 | −2.86% | 各 10 |
| D1 | zoom | 404.15 | 408.3 | −1.03% | 各 10 |
| D1 | backToConversation | 23.85 | 23.85 | 0.0% | 各 10 |
| D1 | enterSettings | 64.2 | 64.6 | −0.62% | 各 10 |
| D1 | backFromSettings | 15.75 | 16.5 | −4.76% | 各 10 |
| D2 500/0/0 | dragCard | 1117.7 | 1098.55 | +1.71% | 各 10 |
| D2 | pan | 992.6 | 972.7 | +2.0% | 各 10 |
| D2 | zoom | 633.35 | 637.4 | −0.64% | 各 10 |
| D2 | backToConversation | 51.2 | 46.65 | +8.89% | 各 10 |
| D2 | enterSettings | 70.35 | 66.7 | +5.19% | 各 10 |
| D2 | backFromSettings | 17.15 | 17.9 | −4.37% | 各 10 |
| D3 500/100/200 | dragCard | 3507.95 | 1824.65 | **+47.99%** | 各 10 |
| D3 | dragGroup | 2634.3 | 1098.55 | **+58.30%** | 各 10 |
| D3 | pan | 1380.6 | 1440.2 | −4.32% | 各 10 |
| D3 | zoom | 848.25 | 866.55 | −2.16% | 各 10 |
| D3 | backToConversation | 72.7 | 67.9 | +6.60% | 各 10 |
| D3 | enterSettings | 73.85 | 70.85 | +4.06% | 各 10 |
| D3 | backFromSettings | 16.45 | 16.6 | −0.91% | 各 10 |

D0 无卡片/分组，dragCard/dragGroup N/A；D1/D2 无分组，dragGroup N/A。D3 单卡拖动与分组拖动收益显著（+48.0% / +58.3%）；D1/D2 与 D3 的 pan/zoom 差异均在约 ±5% 内，无稳定退化。完整 P25/P75/P95、首次响应、最大帧间隔、长任务、CPU/内存见 `Agent-B/report.md` 与 `Agent-B/raw/performance/summary.json`。D1/D2 的 per-action CPU 字段因 harness 累加 bug 为 0，Agent B 已用 resourcesStart/End 进程 CPU 时间差计算 per-sample 平均并在报告注明；D3/D0 使用修复后 per-action CPU。

## 4. 性能异常复核

### S1/S5（B/S，真实 Tauri Release，每版本每场景 12 有效样本）

| 场景 | 操作 | B 中位数 ms | S 中位数 ms | 结论 |
|---|---|---:|---:|---|
| S1 20/3/6 | dragCard | 529.75 | 528.95 | 旧异常（B 312 / S 825 ms）未复现；B/S 接近 |
| S5 1000/200/200 | pan | 2046.3 | 1972.95 | 旧异常（B 1425 / S 3915 ms）未复现；S 略快 |
| S5 | zoom | 1212.6 | 1192.9 | 旧异常（B 1275 / S 3664 ms）未复现；S 略快 |

S1/S5 均 0 invalid、0 page errors；B/S 数据摘要一致。判定：旧异常属于上一轮特定环境/样本下的偶发或测试工具/负载因素，本轮未稳定复现；不列入第三阶段 B 开发范围。

### S4 缩放专项（D3 500/100/200，B/S/T × 三种前置条件，每版本每条件 12 有效样本）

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

## 5. Windows 资源采集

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

## 6. 视觉与交互验收

真实 Tauri Release WebView2 截图 22 张（1200×800 CSS px、DPR2，2400×1600 px），覆盖 B/T 的 D1 100 卡、D2 500 卡、D3 500 卡/100 组/200 线，以及 D3 单卡拖动中、分组拖动中、拖动后、分组拖动后、缩放后、平移后、卡片工具栏、返回对话、设置。已实际读取并检查代表性截图（`Agent-B/raw/screenshots/D1-board-T.png`、`D2-board-T.png`、`D3-board-T.png`、`D3-dragcard-mid-T.png`、`D3-draggroup-mid-T.png`、`D3-after-zoom-T.png`、`D3-after-pan-T.png`、`D3-toolbar-T.png`、`D3-conversation-T.png`、`D3-settings-T.png` 及 B 对照）。

- 像素对照：D1/D2/D3 板面、单卡拖动中/后、分组拖动中/后、缩放后、平移后、工具栏、设置共 11 组 B/T 截图 `meanAbsDiff=0.0`（逐像素一致）；返回对话截图 `meanAbsDiff=0.0029`、`maxAbsDiff=139`、`fractionPixelsGt8=6.3e-05`，差异来自动态星球/时间戳等非布局内容。所有截图 `whiteScreen=false`。
- 实际观察：未出现白屏；未观察到卡片消失、卡片异常跳动、分组错位、工具栏偏移、文字/图片异常或明显交互延迟。单卡拖动时卡片高亮并随指针移动，分组拖动时组框与成员一起移动，连线随卡片/分组/缩放/平移更新；工具栏在顶部与底部保持定位；返回对话与设置页面渲染正常。
- 连线：D3 复杂板面 200 条连线在初始视口内较密，部分连线标签/曲线相互重叠并穿过卡片区域；B/T 截图逐像素一致，属于既有密集板面可读性限制，不是本轮回归。连线端点检查（相对卡片矩形）最大 41.05 px、中位 23 px，视觉上端点接在卡片边缘连接点/手柄上，未观察到脱离端点。
- 限制：静态截图与拖动中间帧未观察到闪烁；未录制完整视频，无法证明任意瞬间无闪烁。视觉检查与正式性能计时分开执行。

## 7. 数据一致性独立复核

`verify_acceptance.py` 重读原始记录并复算统计；结果见 `summary/verification.json`。检查包括：Agent A 有效操作 ≥1500、主文档标识数量=1、意外刷新=0、意外重启=0、失败/重试记录、H0–H3 快照存在、脚本无旧 SHA 硬编码/无 reload/单次 goto/无 locator/无 console 监听器；Agent B 每数据集每版本每适用操作 ≥10 有效样本、S1/S5 每版本每场景 ≥12、S4 每版本每条件 ≥12、warmup 不混入统计、中位数由原始样本复算并与 summary 对比、二进制 SHA256、截图有效 PNG、资源阶段完整。

## 8. Git 交付

- 原始基线 SHA：B `4bc9d0e3107b07ac048137f733b5e3b7d21bd454`
- 受测生产代码 SHA：T `c9cd5f842633fcc1dcca2fcf5b8bffbba009526c`
- 最终提交 SHA / 远端 HEAD：见最终交付说明（推送后由 Lead 汇报；本轮最终提交仅追加测试脚本、验收数据与文档）
- 是否修改生产代码：否（仅测试脚本、验收数据、文档；T..H `frontend/src`、`backend/src` 无差异）
- 是否运行全量测试：否
- 是否触发 CI：否（提交信息带 `[skip ci]`；未改 CI 配置、未手动触发 workflow）
- 未强推、未合并 main、未发布版本。

## 9. 最终结论

- **第三阶段 A 是否通过本轮调整后的验收标准？** 是（PASS）。加速内存 1,500 次有效操作通过；Windows D0–D3、S1/S5、S4 三条件、资源与视觉验收完成；数据一致性复核通过。
- **当前是否仍存在已经确认的内存泄漏？** 否。正式轮 H0–H3 GC 后旧对话页/星球画布/互动板/卡片残留均为 0，监听器/Closure/Observer 稳定；前三次无效轮次为测试工具 locator/console 保留旧 DOM 的伪影，已保留证据并排除。
- **是否存在足以阻碍第三阶段 B 的问题？** 否。D1/D2/D3 的 pan/zoom 差异在约 ±5% 内，无稳定退化；S1/S5 旧异常未复现；S4 结论见 §4。
- **是否可以正式开始第三阶段 B？** 是。
- **第三阶段 B 应使用哪个完整 SHA 作为开发基线？** `c9cd5f842633fcc1dcca2fcf5b8bffbba009526c`（T；本轮最终提交仅追加测试脚本、验收数据与文档）。
- **哪些项目被明确推迟至第三阶段 B 完成后？** 完整 60 分钟连续耐久验收（DEFERRED）；本轮未运行，也不将加速测试描述为通过 60 分钟连续耐久。
