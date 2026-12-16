# Agent A 报告：QIO 0.3.8 第三阶段 A 最终补充验收 — 后台加速内存与耐久

- 专项：后台无界面 1,500 次加速重复操作、页面连续性、版本记录、A4 工具自检、H0–H3 堆快照与引用分析。
- 工作目录：`D:/qio-dev/QIO_Phase3A_Final_Acceptance/Agent-A`。
- 原始数据：`Agent-A/raw/lead/endurance-v3.json`、`formal-result.json`、`harness-self-check.json`；堆快照：`Agent-A/snapshots/lead/H0..H3-{natural,gc}.heapsnapshot`；分析：`Agent-A/raw/memory/H*-analysis.json`。
- 说明：Agent A 完成了环境脚本 `qio_env.py`、真实 UI 探测与 H0–H3 堆快照分析；由于子智能体在生成完整脚本时多次出现转义/落盘延迟，正式采集脚本 `endurance_v3.py` 由 Lead 在 Agent A 环境脚本基础上落盘并执行，Agent A 对原始数据与堆快照做了独立分析。本报告由 Lead 依据 Agent A 的分析 JSON 与原始记录汇总，未修改生产代码。

## 1. 环境与版本证据

| 项 | 实际值 |
|---|---|
| 测试仓库 | `D:/qio-dev/worktrees/qio-p3a-final`，分支 `perf/qio-038-phase3a-final` |
| 实际 Git SHA（运行时 `git rev-parse HEAD`） | `22d7bd1d282d06d75533425fd236768ebd37a618`（H；T 之后仅文档/测试/验收数据） |
| 受测生产代码 SHA | `c9cd5f842633fcc1dcca2fcf5b8bffbba009526c`（T；T..H 的 `frontend/src`、`backend/src` 无差异） |
| 实际加载前端构建 | `D:/qio-dev/QIO_Phase3A_Closeout/raw/build/dist-T`，429 文件 / 20,126,884 字节，manifest SHA256 `1ac14afc7892ff208dc54327cccfe24a2257d1d3d6440c7783d60a47b9a05f54` |
| 后端 | 真实 Python 后端，源码 `D:/qio-dev/worktrees/qio-p3a-final/backend/src`；`pyproject.toml` SHA256 `f5759e065cbfc18102bed287b14aa668d9c3ae05032e6a886ef92dbe77e914df`；临时 SQLite SHA256 `5e55fde2d264c64f93c5983b3f1a6ed88da67ada54cbdb89d1bc4034ab4dde54` |
| 测试脚本 | `Agent-A/scripts/endurance_v3.py`，SHA256 `139e757415188b27942cf5a4e368039af2a1f67263e6dd22130f754e2c9772a5` |
| 浏览器 | Chrome 158.0.8127.108，headless=True，`--disable-dev-shm-usage --no-first-run`；视口 1440×900，DPR 1 |
| 模型 | 本地假 OpenAI 兼容 provider（127.0.0.1 随机端口）；未使用真实付费模型 |
| 隔离 | 临时 `QIO_DATA_DIR` / SQLite；未使用用户真实数据库或正式安装 QIO |
| 正式轮时间 | 2026-12-16 19:05:30.332 → 19:25:05.422（Asia/Shanghai）；测试耗时 1175.09 s（19 分 35 秒）；锁持有 1182.578 s |

## 2. A4 测试工具自检（正式 1500 前完成）

结果：`Agent-A/raw/lead/harness-self-check.json`，`passed=true`。

| 检查 | 结果 |
|---|---|
| 等待不存在元素触发超时（约 613 ms） | PASS；未刷新页面，未计入有效操作 |
| Esc 可恢复状态（添加菜单） | PASS；恢复后页面身份不变 |
| 失败的元素定位 | PASS；未刷新页面，未计入有效操作 |
| 独立自检页面主动 reload | PASS；document identity 变化被识别为无效 |
| 错误写入日志 | PASS |
| 后续正常操作继续 | PASS |
| 版本信息正确 | PASS |
| 主文档身份在正常恢复中不变 | PASS |

## 3. 测试工具自身保留旧 DOM 的无效轮次（不计入正式结果）

正式轮之前/期间发现并保留了 3 次无效轮次，均不是产品结论：

1. `invalid-console-retention`：使用 Playwright locator + `page.on("console")`，H1-gc 中 detached settings/card DOM 的 retaining path 经过 `(Global handles) → DevTools console`；DOM 节点 3,083→126,194。
2. `invalid-missing-discard`：移除 console 监听但仍使用 locator，H1-gc 仍经 DevTools console；DOM 节点 3,083→134,868。
3. `invalid-locator-retention`：加入 `Runtime.discardConsoleEntries` 但仍使用 locator，DOM 仍增长；随后用纯坐标 + 仅返回原始值的 `page.evaluate` 探针验证：3 次设置/星球往返后 DOM 259→372、监听器 198→248，无累积。

无效轮次的原始 JSON、日志与 H0/H1 快照保留在 `Agent-A/raw/lead/invalid-*` 与 `Agent-A/snapshots/lead/invalid-*`。正式轮 `endurance_v3.py` 不含 locator、ElementHandle、JSHandle、console 监听器；每次采样/快照前调用 `Runtime.discardConsoleEntries` + 两次 `HeapProfiler.collectGarbage`。

## 4. 正式 1,500 次加速重复操作

- 有效操作：**1,500**；失败：**0**；重试：**0**；页面错误：**0**；主文档标识数量：**1**；意外刷新：**0**；应用重启：**0**。
- 操作计数：A01 页面往返 200；A02 星球展开中切页 100；A03 星球完整展开收起 100；A04 设置往返 200；A05 卡片拖动 300；A06 板面平移缩放 300；A07 卡片新增/编辑/删除周期 200；A08 混合内容板加载退出 100。
- 每批 300 次，共 5 批；每 100 次采样；每 300 次完整诊断（H0/H1/H2/H3 自然态 + GC 后快照）。

### 4.1 每 100 次有效操作采样（GC 后）

| 有效操作 | JS 堆 MiB | DOM 节点 | Live DOM | 监听器 | documents | 浏览器 RSS MiB | 后端 RSS MiB | 板面卡片 | 分离旧页面 |
|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|
| 0 | 10.02 | 271 | 125 | 202 | 2 | 834.7 | 4.2 | 0 | 0（H0） |
| 100 | 14.14 | 271 | 125 | 202 | 2 | 932.6 | 4.2 | 0 | — |
| 200 | 14.53 | 652 | 273 | 335 | 2 | 759.2 | 4.2 | 3 | — |
| 300 | 14.94 | 271 | 125 | 202 | 2 | 932.7 | 4.2 | 0 | 0（H1） |
| 400 | 15.38 | 271 | 125 | 202 | 2 | 980.9 | 4.2 | 0 | — |
| 500 | 16.55 | 587 | 273 | 320 | 2 | 830.3 | 4.3 | 3 | — |
| 600 | 15.74 | 271 | 125 | 202 | 2 | 975.4 | 4.2 | 0 | — |
| 700 | 16.25 | 271 | 125 | 202 | 2 | 1156.9 | 4.2 | 0 | — |
| 800 | 18.54 | 587 | 273 | 320 | 2 | 992.6 | 4.2 | 3 | — |
| 900 | 16.55 | 271 | 125 | 202 | 2 | 1192.6 | 4.2 | 0 | 0（H2） |
| 1000 | 17.05 | 271 | 125 | 202 | 2 | 1228.5 | 4.2 | 0 | — |
| 1100 | 20.35 | 587 | 273 | 320 | 2 | 1093.8 | 4.2 | 3 | — |
| 1200 | 17.12 | 271 | 125 | 202 | 2 | 1236.7 | 4.2 | 0 | — |
| 1300 | 17.54 | 271 | 125 | 202 | 2 | 1302.9 | 4.2 | 0 | — |
| 1400 | 21.99 | 587 | 273 | 320 | 2 | 1161.0 | 4.2 | 3 | — |
| 1500 | 17.14 | 271 | 125 | 202 | 2 | 1277.1 | 4.2 | 0 | 0（H3） |

DOM 节点/监听器在 271/202（对话/空板）与 587/320（互动板 3 卡）之间随业务状态切换，无随操作次数累积；JS 堆 10.02→17.14 MiB（峰值 21.99 MiB），无持续增长。浏览器 RSS 随 GC/缓存波动，后端 RSS 稳定 4.2–4.3 MiB。

### 4.2 H0–H3 GC 后堆快照分析

| 快照 | 节点总数 | detachedByType | Closure 总数 / detached | 监听器总数 / detached | Observer 总数 / detached | objectsDetached | WebGL 对象 |
|---|---:|---|---:|---:|---:|---|---:|
| H0-gc | 281,982 | native 4 | 13,979 / 0 | 374 / 0 | 10 / 0 | {} | 350 |
| H1-gc | 311,163 | native 4 | 14,033 / 0 | 382 / 0 | 10 / 0 | {} | 336 |
| H2-gc | 324,840 | native 4 | 14,023 / 0 | 382 / 0 | 10 / 0 | {} | 309 |
| H3-gc | 338,610 | native 4 | 14,023 / 0 | 382 / 0 | 10 / 0 | {} | 309 |

- detached native 恒为 4：`<template>`、`<i>`、`DocumentFragment`、`<canvas width="256" height="256">` 各 1；不是旧对话页/星球画布/互动板/卡片。
- `patterns.anyDetached`：conversation_workspace、planet_view、planet_canvas、board_shell、board_surface、board_viewport、board_card、interactive_stage、board_toolbar、planet_transition、settings_back 全部为 0。
- Closure 13,979→14,023（+44，稳定）；监听器 374→382（+8，稳定）；Observer 10；objectsDetached 为空；WebGL 350→309（无持续增长）。
- 节点总数增长来自 CSS/字体/网络资源缓存等非旧页面对象，不是 detached DOM；未清空任何产品历史或撤销记录。

## 5. 结论

- **加速重复操作内存验收：PASS**。1,500 次有效操作全部完成；正式轮主文档身份始终一致；无重载、无重启、无页面错误；旧对话页、旧星球画布、旧互动板及卡片组件均无持续累积；GC 后监听器/内存无无法解释的持续增长；有真实 H0–H3 堆快照与引用证据。
- **完整 60 分钟连续耐久验收：DEFERRED**，按用户要求推迟至第三阶段 B 完成后统一执行；本轮未运行，也不将加速测试描述为通过 60 分钟连续耐久。

## 6. 限制

- 本专项为真实生产前端 dist-T + 真实 Python 后端 + 本地假模型 + 临时 SQLite 的无界面 Chrome 加速测试，不是 Tauri 桌面 60 分钟耐久。
- 正式轮结束时互动板已卸载，`dataSummary.boardId` 为 null；已记录临时 SQLite SHA256 与前端 dist manifest。
- 前三次无效轮次为测试工具保留旧 DOM 的伪影，已保留证据且未计入正式结果。
