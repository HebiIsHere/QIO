# QIO 0.3.8 Phase-1 独立测量工具（可提交 bundle）

> 第二阶段（QIO Phase 2）的独立基准见 [`../phase2.md`](../phase2.md) 与
> [`QIO_Phase2_Probe.py`](QIO_Phase2_Probe.py)；本文件只描述 Phase-1 工具。


这套脚本是对 QIO 0.3.8 第一阶段性能目标做**独立、可复跑**测量的工具：
用真实组件 / 真实 Store / 真实后端模块，在仓库外构建 harness 并测量；
不修改产品代码、不写入用户数据库、不读取私人对话。

本目录是测量工具的唯一来源。所有命令都在本目录（docs/performance/tools）下执行，
`<verify>` 是任一**仓库外**工作目录（构建产物落在这里），`<B>`/`<C>` 是装有
frontend/node_modules 的独立 checkout。示例用 PowerShell。

## 环境前提

- Node.js 24+（原生 WebSocket 可用）
- Microsoft Edge（Chromium）159+，headless new 模式（或用 `--edge-path` / `QIO_EDGE_PATH` 指定）
- 被测 worktree 已安装 frontend/node_modules 与 backend/.venv（依赖版本来自仓库锁文件）
- 仓库外目录用于构建与原始数据（示例：D:/qio-work/out）
- Windows 上 node_modules 用 **junction** 链接，不需要管理员权限；非 Windows 用普通目录符号链接。
  两种方式都会校验链接解析结果等于目标 node_modules。

## 目录

```
canvas/             BoardCanvas 真实浏览器 harness 源（index.html + vite.config.mjs + src/）
  prepare.mjs       为某个 worktree 复制上述三项到独占的新目标目录并链接 node_modules、构建
driver/
  cdp.mjs           Node 原生 WebSocket 的极简 CDP 客户端
  run-canvas.mjs    生产构建 + headless Edge + **真实浏览器输入**测量（安装/交互/帧/脚本/堆）
  run-probe.mjs     模板计数探针（未压缩构建，统计逐卡 groups 候选数组与成员查找）
  run-questions.mjs 待答问题刷新探针（vitest + 真实 App/Pinia，替换 HTTP/事件传输）
  compare.mjs       B/T（历史 B/C 布局仍可读）汇总表与 CSV
  recompute-canvas.mjs  只读 raw-*.json.gz 复算 wallMs / roundTaskMs / roundScriptMs
```

`canvas/` 下没有 template 目录：`prepare.mjs` 显式复制 `index.html`、`vite.config.mjs`、`src/`，
不会递归复制 targets/、node_modules/ 或整个工具目录。

## 画布测量

### 1. 准备独立 harness（每个版本一个目标目录）

```powershell
node canvas/prepare.mjs --name b --worktree <B> --target-root <verify>/canvas/targets
node canvas/prepare.mjs --name c --worktree <C> --target-root <verify>/canvas/targets
```

- 目标目录 `<target-root>/<name>` 必须**尚不存在**：脚本用独占创建（`mkdir` 不带 recursive），
  已存在就报错退出，**绝不删除或覆盖调用者已有目录**。失败时会清掉本次自己创建的不完整目录；
  `--keep-on-error` 可保留现场。
- `--name` 只接受单个安全路径段（`[A-Za-z0-9][A-Za-z0-9._-]*`），输出路径会校验必须是
  `<target-root>` 的直接子目录。
- 会校验 worktree 的 `frontend/src`、`frontend/node_modules` 及 `vite`/`@vitejs/plugin-vue`/`vue`/`pinia`
  是否存在；`--expect-sha <sha>` 可在准备阶段就拒绝错的 worktree。
- 记录 worktree HEAD/branch/status、被复制文件 SHA-256、链接解析结果到 `<target>/target.json`；
  两个构建 `dist-perf`（压缩，计时用）与 `dist-probe`（未压缩，模板计数用）。

### 2. 生产构建 + 真实浏览器输入测量（串行，一次一个版本）

```powershell
node driver/run-canvas.mjs --target b --target-dir <verify>/canvas/targets/b --out-dir <out>/canvas/b --scenarios s250x50,s500x100,s1000x200,s1000x0 --rounds 5
node driver/run-canvas.mjs --target c --target-dir <verify>/canvas/targets/c --out-dir <out>/canvas/c --scenarios s250x50,s500x100,s1000x200,s1000x0 --rounds 5
```

- `--scenarios` 默认 `all`（即上面四个，按该顺序）；`--rounds` 默认 5，每个场景先预热 1 轮再正式
  `--rounds` 轮（正式轮数 >= 5）。
- `--steps` 只缩放**交互事件步数**（拖动/缩放/框选路径），不改变交互阶段与含义；
  超大板面用小值把单轮时长压到可比范围，B/C 必须用同一个值。实际步数写进 `environment.json`
  和每轮结果里；各阶段基准步数：拖卡 12、拖组 10、缩放 10（进+出各一遍，共 2×）、框选 12、多选拖动 10。
- 输入**全部走浏览器真实输入管线**（CDP `Input.dispatchMouseEvent` / `Input.dispatchKeyEvent`），
  不是页面内合成事件。页面侧只负责：
  - `locate`：在元素与视口**相交**的区域内取可操作内部点，整条拖动路径（起点→终点）都必须落在视口内，
    并用 `document.elementFromPoint` 核对命中的就是目标卡片/组头（且不在按钮、输入框、可编辑区等
    控件上）；组头优先取 `[data-im="group-drag-handle"]`，框选起点取空白板面点。
  - `complete`：断言效果真的发生——卡片/组的位置（store 与 DOM 矩形）实际改变且方向符合请求；
    缩放比例实际变化（rAF 采样 min/max）；框选选中的卡片数不少于框内的卡片数；多选拖动源
    位移符合请求、成员状态符合产品实际语义（见“已知限制”）。
- **显式失败**（非零退出，不会写成有效样本）：缺 target.json / dist / 浏览器、`--expect-sha` 不符、
  未知场景、挂载超时、挂载卡数≠夹具、控制台 error、交互被跳过（唯一允许跳过的是零组场景的拖组）、
  交互效果未发生、某个必需指标没有有效样本（`samples < rounds`）。
- 缺失值（某次 CDP 指标没有报告）写 `null`，**绝不写成 0**；比较脚本同样保留 null。
- 输出：`<out-dir>/` 下每场景 `raw-<scenario>.json`、`summary-<scenario>.json`、`profile-<scenario>.json`、
  `trace-<scenario>.json`、`summary.json`、`environment.json`，以及 `screenshots/`：
  预热轮的 mount / selected 和每个阶段（dragCard/dragGroup/zoom/boxSelect）的 **before / after** 截图。
  `--no-trace` 关闭 Tracing 证据运行，`--no-profile` 关闭独立 Profiler 脚本时间运行（两者都只作证据，
  不参与正式指标）。headless 浏览器的临时 profile 落在 `<out-dir>/.edge-profile/`，不写进工具目录。
  本目录的 `out/` 与 `canvas/targets/` 已在 `.gitignore` 内：测量数据不要提交。

夹具（固定、确定性，不来自用户数据）：1000 卡/0 组、250 卡/50 组、500 卡/100 组、
1000 卡/200 组；固定卡片正文与坐标、固定分组（每组 5 卡）、固定连线；窗口 1600x900、
DPR=1、headless；初始视野固定为缓存视野 scale=1。零组场景只跳过拖组。

### 3. 原始/汇总字段约定（给独立复核与统计）

每轮 `raw-<scenario>.json` 的 `rounds[i]`：

| 字段 | 含义 |
|---|---|
| `scenario`, `round`, `warmup` | 场景、正式轮序号（预热为 -1）、是否预热 |
| `phases.<phase>.point/end/hit` | 实际按下/松开的视口坐标、`elementFromPoint` 命中元素（tag/data-im/cardId/groupId/classes） |
| `phases.<phase>.before/after/moved/expected/domMoved` | 操作前后状态与位移（卡片/组/缩放/框选） |
| `page.frameStats.<phase/all>.p50/p95/p99/max/slow33Ratio/slow50Ratio` | 页面 rAF 帧间隔与 >33.3ms / >50ms 慢帧比例 |
| `metrics.<phase>.scriptMs/layoutMs/styleMs/taskMs` | CDP Performance 指标差值（缺失为 null） |
| `metrics.finalHeap.JSHeapUsedSize/JSHeapTotalSize/Nodes` | 结束时的堆/节点数（Gauge，不是分配总量） |
| `wallMs` | 本轮墙钟耗时（毫秒） |
| `env`、`summary.json.sha/metadata` | 环境（Edge/OS/Node/UA/DPR/CPU）与 target.json 记录的 worktree SHA |

`summary-<scenario>.json`：每个数值字段给 `median/mean/min/max/samples`，`rounds` 是有效正式轮数。
脚本时间（Profiler/CDP）、含等待的墙钟耗时、堆差值、总分配量分开报告；同一时钟计算输入到帧。

## 模板计数（单独采样，不计入计时）

```powershell
node driver/run-probe.mjs --target b --target-dir <verify>/canvas/targets/b --out-dir <out>/canvas/b --scenarios s1000x0,s250x50,s500x100,s1000x200
node driver/run-probe.mjs --target c --target-dir <verify>/canvas/targets/c --out-dir <out>/canvas/c --scenarios s1000x0,s250x50,s500x100,s1000x200
```

probe 模式在 store 的 groups 数组上安装 Proxy，统计每个父级渲染中：
- 对 groups 调用 `.filter` 的次数（被删除的逐卡候选数组）；
- filter 回调执行次数（= 被删除绑定里的 `groupIdOf/cardOf` 成员查找次数）。
按调用栈分组，区分逐卡绑定与合法 computed 调用。B 上逐卡绑定每渲染 = 卡数，
C 上应为 0（其他合法 computed 调用单列，不混算）。
缺 target.json / dist-probe / 浏览器、SHA 不符、页面就绪超时、探针抛错、挂载卡数不符、
控制台 error、计数值缺失都会显式失败（缺失值不写 0）。输出 `probe-<scenario>.json` + `probe-summary.json`。

## 待答问题刷新探针

三个探针文件：`frontend/src/__tests__/qio038-questions-refresh-probe.spec.ts`、
`frontend/src/__tests__/helpers/qio038QuestionsHarness.ts`、
`frontend/src/__tests__/helpers/qio038QuestionsScenarios.ts`。

**默认在一次性隔离副本里运行**（复制 frontend 源，node_modules 用 junction，不复制），
被测 worktree 只读：

```powershell
node driver/run-questions.mjs --target c --worktree <C> --repeat 5 --out-root <out>/questions
node driver/run-questions.mjs --target b --worktree <B> --repeat 5 --out-root <out>/questions --from-ref b4915067b399947e74caa710fd159f1f05aca1ed
```

- 缺探针文件时必须给**可验证的** `--from-ref`：先 `git rev-parse --verify <ref>^{commit}` 解析，
  再 `git cat-file -e` 逐个确认三个文件在该提交可读，**全部通过才复制**。没有默认 ref
  （旧文档里的 049ad1bd 在交付历史中无法解析，已删除）。
- 本脚本不会 `git reset --hard`，没有任何移动 HEAD / 索引 / 已有工作区文件的路径：
  - 隔离副本模式只写自己创建的副本，结束后删除（`--keep-copy` 保留；失败时保留供检查）。
  - `--isolated-copy <dir>` 指定副本目录（必须不存在，独占创建）。
  - `--in-place` 直接在 worktree 补文件：每个缺失文件用**独占创建**（`wx`，绝不覆盖同名已有文件），
    记录本次创建的路径与 SHA-256，copy/执行/解析全部包在 `try/finally` 里；只删除自己创建且内容
    仍与写入时完全一致的文件，运行时被他人改过的文件保留并让本次运行失败。原有同名文件一律不动。
  - 结束后对比 HEAD、`git status --porcelain` 与三个文件哈希，与运行前不一致即失败。
- vitest 非零退出、被信号终止、没有探针行、探针行不是合法 JSON、缺字段都退出非零；
  “输出里有 JSON” 不算通过。缺失数值字段不会被当成 0。
- 输出 `<out-root>/questions/<target>/probe-<target>-repeat<N>.json` + `.log`，记录
  mode/从 ref 解析到的 SHA/被复制文件哈希/副本路径与是否已删除/HEAD 与 status 前后/失败原因。

## 汇总对比

```powershell
node driver/compare.mjs --out-root <out> --phase-root <repo>/docs/performance --questions-repeat 5
node driver/compare.mjs --out-root <out> --backend-before <before.json> --backend-after <after.json>
# 显式指定被测目录；缺省 after 先找 t、再找 c，历史 b/c 布局无需改名
node driver/compare.mjs --out-root <out> --before-target b --after-target t
```

读取 `<out>/canvas/{b,t}/summary.json` 与 `probe-*.json`、`<out>/questions/{b,t}/probe-<target>-repeat<N>.json`、
后端探针 JSON（`--backend-before/--backend-after`，或 `<out>/probe/{b,t}`，或
`<phase-root>/evidence/lead/before-B-final.json` / `after-C-final.json`），输出
`<out>/compare/compare.md`、`compare.json` 与 `canvas.csv`、`questions.csv`、`template-counts.csv`、`backend.csv`。
Canvas 的 JSON / CSV / Markdown 三处都带单位：`canvas.csv` 列为 scenario,metric,unit,b,c,delta,deltaPct；
降幅 = (B-T)/B，且从未舍入中位数计算。计时字段分开：`wallMs`（整轮实际经过时间）、
`roundTaskMs`（浏览器任务执行时间，**不是墙钟**）、`roundScriptMs`（浏览器脚本执行时间）。

缺任何一组输入时默认**非零退出**（可用 `--allow-missing` 明确接受部分表）；缺失值在 JSON/CSV/Markdown
都写 null，不当 0。

从原始轮次独立复算（不读 summary 派生值，不对期望值硬编码）：

```powershell
node driver/recompute-canvas.mjs --dir <repo>/docs/performance/closeout-data/canvas --out <evidence> --cross-check <evidence>/canvas-check.txt
```

## 已知限制（如实）

- 只有 Chromium/Edge headless 数据，不能代表 Windows 桌面端 Tauri WebView2 的绝对性能；
  B/C 比较是同一环境、同一背景负载下的相对值。
- 交互输入是**浏览器真实输入**（CDP 鼠标/滚轮/键盘），但仍是 headless 浏览器，不是 OS 级桌面输入；
  帧统计来自页面 rAF/Performance/Profiler，不是外部录屏。
- 分组场景里卡片是组外渲染的单元（DOM 上卡片不是组框的子节点）；拖一张组内卡片会按产品语义
  “调整组内顺序 / 移出组”，组框布局会同时移动其他成员，因此多选拖动结果以 `semantics`
  （`group-reorder` / `group-exit` / `free-move`）标注，并如实记录 `membersReflowed`；
  零组场景的拖动应表现为 `free-move`。
- 产品在 pointerdown 上会把多选收敛为被按下的那张卡（BoardCard 发出不带 modifier 的 select），
  工具如实记录 `selectionAfter`，不据此判定产品缺陷。
- 绝对耗时受机器后台负载影响（实测同一版本 mountStable 可在大范围内波动），
  因此 B/C 必须背靠背、并记录测量期间的 CPU 负载与 top 进程。
- 内存只报告 JS 堆已用/总量与 DOM 节点数（Performance 指标），不是分配总量。
- Tracing 只用于布局/绘制证据；通过 `--no-trace` 可关闭以缩短测量窗口。
- 正式计时应在安静窗口串行执行；工具本身可用小规模 smoke（`--rounds 1 --steps 0.5`）验证可跑通。
