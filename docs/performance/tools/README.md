# QIO 0.3.8 Phase-1 独立测量工具（可提交 bundle）

这套脚本是对 QIO 0.3.8 第一阶段性能目标做**独立、可复跑**测量的工具：
用真实组件 / 真实 Store / 真实后端模块，在仓库外构建 harness 并测量；
不修改产品代码、不写入用户数据库、不读取私人对话。

## 环境前提

- Node.js 24+（原生 WebSocket 可用）
- Microsoft Edge（Chromium）159+，headless new 模式
- 被测 worktree 已安装 frontend/node_modules 与 backend/.venv（依赖版本来自仓库锁文件）
- 仓库外目录用于构建与原始数据（示例：D:/qio-work/out）

## 目录

```
canvas-harness/   BoardCanvas 真实浏览器 harness 模板（vite + 真实 Pinia store）
driver/
  cdp.mjs         Node 原生 WebSocket 的极简 CDP 客户端
  run-canvas.mjs  生产构建 + headless Edge + CDP 测量（安装/交互/帧/脚本/堆）
  run-probe.mjs   模板计数探针（未压缩构建，统计逐卡 groups 候选数组与成员查找）
  run-questions.mjs 待答问题刷新探针（vitest + 真实 App/Pinia，替代 HTTP/事件传输）
  compare.mjs     B/C 汇总表与 CSV
```

## 画布测量

1. 为每个版本准备独立 harness（构建到 <verify>/canvas/targets/<target>）：

```powershell
node canvas-harness/prepare.mjs --name b --worktree <B-worktree> --frontend frontend
node canvas-harness/prepare.mjs --name c --worktree <C-worktree> --frontend frontend
```

2. 生产构建 + CDP 测量（串行、一次一个版本；组件、夹具、Edge 参数完全相同）：

```powershell
node driver/run-canvas.mjs --target b --target-dir <verify>/canvas/targets/b --out-dir <out>/canvas/b ^
  --scenarios s1000x0 --rounds 5 --no-trace
node driver/run-canvas.mjs --target b --target-dir <verify>/canvas/targets/b --out-dir <out>/canvas/b ^
  --scenarios s500x100 --rounds 5 --steps 0.5 --no-trace
# C 用完全相同的两条命令（--target c）
```

- 每个场景先预热 1 次，再正式 `--rounds` 轮（正式轮数 >= 5）。
- `--steps` 只缩放交互事件步数（拖动/缩放/框选路径），不改变交互阶段与含义；
  超大板面用小值把单轮时长压到可比范围，B/C 必须用同一个值。
- 页面内的 rAF 采样给出帧间隔 P50/P95、>33.3ms / >50ms 慢帧比例；
  CDP Performance 给出主线程任务、布局、样式与堆内存；一次单独的 Profiler 运行给出
  每阶段真实 JS 时间（CDP 的 ScriptDuration 在该环境显著低报，不能当脚本耗时）。
- `--no-trace` 可关闭一次独立的 Tracing 运行（该运行开销大，只作布局/绘制证据）。

夹具（固定、确定性，不来自用户数据）：1000 卡/0 组、250 卡/50 组、500 卡/100 组、
1000 卡/200 组；固定卡片正文与坐标、固定分组（每组 5 卡）、固定连线；窗口 1600x900、
DPR=1、headless；初始视野固定为缓存视野 scale=1。

输出：`out/canvas/<target>/` 下每场景 `raw-<scenario>.json`、`summary-<scenario>.json`、
`profile-<scenario>.json`、`trace-<scenario>.json`、截图、`environment.json`、`run-meta.json`。

## 模板计数（单独采样，不计入计时）

```powershell
node driver/run-probe.mjs --target b --target-dir <verify>/canvas/targets/b --out-dir <out>/canvas/b ^
  --scenarios s1000x0,s250x50,s1000x200
```

probe 模式在 store 的 groups 数组上安装 Proxy，统计每个父级渲染中：
- 对 groups 调用 `.filter` 的次数（被删除的逐卡候选数组）；
- filter 回调执行次数（= 被删除绑定里的 `groupIdOf/cardOf` 成员查找次数）。
按调用栈分组，区分逐卡绑定与合法 computed 调用。B 上逐卡绑定每渲染 = 卡数，
C 上应为 0（其他合法 computed 调用单列，不混算）。

## 待答问题刷新探针

探针测试文件由 s5 提交提供（B 基线本身没有，需要从 C 的提交复制为 untracked 文件）：

```powershell
node driver/run-questions.mjs --target b --worktree <B-worktree> --out-root <out>/questions ^
  --repeat 5 --from-ref <C-s5-commit>
node driver/run-questions.mjs --target c --worktree <C-worktree> --out-root <out>/questions ^
  --repeat 5
```

脚本会：记录 SHA/status → 从 `<from-ref>` 提取缺失的 3 个探针文件到 B（untracked）→
用 `QIO_PROBE_REPEAT=5` 跑 vitest → 解析 `[QIO038-QUESTIONS-PROBE]` JSON →
删除复制文件并 `git reset --hard <记录SHA>` → 校验 status 恢复原样。
场景覆盖：单条 QUESTIONS_CHANGED、300 条展示事件后、无关事件、首读未完成再变化、
RESYNC 缓冲重放、断线重连、>500 缓冲淘汰早期待答变化、读取失败恢复、收起后同组刷新、
只接事件层对照。计数为真实 pending GET 调用数与最大并发；稳定耗时是真实
performance.now 计时（HTTP 为零延迟替身，不含网络 RTT）。

## 汇总对比

```powershell
node driver/compare.mjs --out-root <out> [--phase-root <repo-parent>]
```

读取 canvas/questions/后端探针原始 JSON，输出 `<out>/compare/compare.md`、
`compare.json` 与 `canvas.csv`、`questions.csv`、`template-counts.csv`、`backend.csv`
（列：scenario,metric,b,c,delta,deltaPct；降幅 = (B-C)/B）。

## 已知限制（如实）

- 只有 Chromium/Edge headless 数据，不能代表 Windows 桌面端 Tauri WebView2 的绝对性能；
  B/C 比较是同一环境、同一背景负载下的相对值。
- 交互输入由页面内合成的 PointerEvent/WheelEvent 驱动（命中真实组件事件处理），
  不是 OS 级输入；帧统计来自 rAF/Performance/Profiler，不是外部录屏。
- 绝对耗时受机器后台负载影响（实测同一版本 mountStable 可在 0.7–4.2s 波动），
  因此 B/C 必须背靠背、并记录测量期间的 CPU 负载与 top 进程。
- 内存只报告 JS 堆已用/总量与 DOM 节点数（Performance 指标），不是分配总量。
- Tracing 只用于布局/绘制证据；通过 `--no-trace` 可关闭以缩短测量窗口。
