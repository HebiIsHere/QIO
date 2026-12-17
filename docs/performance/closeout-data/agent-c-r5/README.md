# Phase 3B closeout · Agent C (R5) 探针摘要

数据来源与边界：真实 Edge 159 headless + 本仓库隔离后端（fake local provider），1600×900 DPR 1，S/T 分别是对 `50278e5b` 与 Agent C 分支 `7078f5c3` 工作树打点后的 Vite 生产构建拷贝。
**不是** F 的正式矩阵、**不是** Tauri Release、也**没有**堆采样 / 正式计时；只用于确认热点与修复前后计数。原始探针 JSON 在本地 `D:/qio-dev/QIO_Phase3B_Closeout/raw/agent-c-probe/raw-{s,t}-probe.json`（大文件不入库）。

## 1. 单卡拖动（每次 pointermove 稳定态一步；fv100/1000/2000 为 `make_fixedvisible(N)`，20 张可见）

| 计数 | S fv100 | T fv100 | S fv1000 | T fv1000 | S fv2000 | T fv2000 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| displayRect 调用 | 662 | 162 | 5162 | 162 | 10162 | 162 |
| renderCardRects 重算次数 / 项数 | 2 / 200 | 0 / 0 | 2 / 2000 | 0 / 0 | 2 / 4000 | 0 / 0 |
| 空间索引 sync 次数 | 2 | 0 | 2 | 0 | 2 | 0 |
| sync 扫描项数 / 删除扫描 keys 数 | 200 / 200 | 0 / 0 | 2000 / 2000 | 0 / 0 | 4000 / 4000 | 0 / 0 |
| 空间索引 update 次数（每步） | 2 | 0 | 2 | 0 | 2 | 0 |
| displayFrameIndex 重建次数 / 对象 | 2 / 200 | 0 / 0 | 2 / 2000 | 0 / 0 | 2 / 4000 | 0 / 0 |
| objectsCreated（估算） | 844 | 142 | 8044 | 1042 | 16044 | 2042 |
| 松手后 sync / update | 2 / 2 | 1 / 1 | 2 / 2 | 1 / 1 | 2 / 2 | 1 / 1 |

说明：S 的 2 次/步是 Vue 同一帧内先行提交的同步影响（拖动 reactive 触发与 rAF 工具栏定位 / overlay 写回各一次）；T 的 162 次为 20 张可见卡 × 若干 A 层（悬停锚点、工具栏定位、displayRect 读取），不再随总卡数增长。松手时正式几何变化一次，T 只 sync 一次并仅 update 实际移动的那张卡。

## 2. 平移（每步，不在拖动中）

| 计数 | S fv1000 | T fv1000 | S fv2000 | T fv2000 |
| --- | ---: | ---: | ---: | ---: |
| renderedCardsForMount 重建 / full 输出 | 1 / 20 | 1 / 20 | 1 / 20 | 1 / 20 |
| liveCards Map 条目（new Map 全板） | 1000 | 0 | 2000 | 0 |
| objectsCreated（估算） | 1020 | 20 | 2020 | 20 |

## 3. 轻量缓存（1000 张 Markdown 密度板，scale 0.14，全部轻量可见，每次平移 / 滚轮帧）

| 计数 | S 每帧 | T 每帧 |
| --- | ---: | ---: |
| cacheGet / hits / misses | 1000 / 0 / 1000 | 1000 / 1000 / 0 |
| cacheSet / evict | 1000 / 1000 | 0 / 0 |
| snapshotsBuilt / markdownParses | 1000 / 1000 | 0 / 0 |
| wraps | 9000 | 0 |
| 首次挂载（仅首帧） | 1000 miss / 1000 parse / 9000 wraps | 1000 miss / 1000 parse / 9000 wraps（其后全部命中） |
| visualVersionCalls | 2000 | 1000（未改动 cardVisualModel；memo 建议已交 Lead/B） |

## 4. 未验证 / 边界

- 峰值首次挂载 DOM 探针（§10.7 的「整个挂载过程峰值组件数」）在本分支**未取得可靠实测数据**：短探针脚本已准备在本地 `agent-c-probe/probe_mount_peak.py`，但资源互斥锁被其他 agent 占用，未能完成 S/T 对比。首次视口过渡的纯决策逻辑已由 `phase3b-closeout-viewport-lifecycle.test.ts` 覆盖（pending 0x0 / 实测 / lastValid / jsdom 旧 1e6 / 真实零尺寸两帧后旧 1e6）；真实浏览器峰值需在 Lead 冻结 T 后由 F 补测。
- 2000 卡拖动耗时 / 最大帧间隔正式计时、60 分钟耐久、Tauri Release 桌面矩阵由 F/Lead 负责，本文件不含这些结论。
- 轻量层 `cardVisualVersion` 每帧仍会重新计算稳定哈希（1000 次/帧）；记忆化补丁未合入本分支（cardVisualModel 由 B 负责）。
- `cardPainter.ts` / `cardVisualModel.ts` 未改动；B 负责的 R3 分区绘制与阅读位置仍应按其分支验收。
- 本分支 vue-tsc EXIT=0；定向 Vitest：新增 3 文件 32 passed；phase3b 套件 145 passed（`phase3b-a-renderPlan` 2 个只读集合旧断言在 S 上同样失败，属 R4）；26 文件批次 371 passed / 1 failed（`fix025-connect-resize` 的「只平移后落点」jsdom 用例在 S 基线同样失败）。未运行全量 Vitest/pytest/完整 CI。
