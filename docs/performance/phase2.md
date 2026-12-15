# QIO Phase 2：性能优化与独立实测报告（2026-12-14 ~ 2026-12-15）

> 本报告只记录本轮**实际执行过**的改动、测试与测量。性能数字来自本机同一环境下的 B/T 前后对照
> （真实 SQLite 文件 + WAL、真实后端模块、同一探针脚本与数据参数），不来自估算；没有实测的项目明确写
> 「未验证」。B/T 的数据文件都在 [phase2-data/](phase2-data/README.md)，探针在
> [tools/QIO_Phase2_Probe.py](tools/QIO_Phase2_Probe.py)。
>
> **2026-12-15 收尾复测要点**：首次全矩阵的**工具预览计时**含不对称统计成本（B 在计时区间被额外包装
> `_preview` 并编码 output；T 不经过 `_preview`，同一统计为 0；且旧 `_timed_sql` 在计时区间挂 trace callback），
> 旧 `100×40,000` 的 66.197 → 23.911 ms（63.9%）**已撤回、不再作为正式生产代码收益结论**，仅保留在 §6.1
> 并标注偏差。新纯计时（正式计时轮只调用生产 `previews_for_turns()`，统计/摘要/校验在计时之外）为
> **61.485 → 23.770 ms（−61.3%，P95 75.994 → 25.983，−65.8%；n=80）**；传输、内存、正确性与方法见
> **§11 收尾复测**，数据在 [phase2-data/closeout/](phase2-data/closeout/README.md)。

## 0. 基线与提交

| 记号 | 含义 | 完整 SHA |
|---|---|---|
| B | 第二阶段起点（第一阶段验收尖端，已含 main `8cd1dd7`） | `064055085da229652839294975a14470ebe45408` |
| T（首次全矩阵） | 第二阶段主体被测生产代码（§3–§7 的主矩阵数字对应它） | `aa3a6f6cada6706b5c442d01ce02778d9e590dd6` |
| T（收尾修复生产代码） | R1—R4 收尾修复后的生产代码提交（§11 的预览复测与收尾定向回归在它的测试提交 `91f04d00` 上执行；生产代码与它逐字节相同） | `fa9a1163a6df18eca1e1e76af1691b6e5d4df5b4` |
| H | 本报告/测试/数据所在的分支 HEAD（以 `git ls-remote origin refs/heads/perf/qio-038-phase2` 为准） | 推送后远端 SHA |

- 交付分支：`perf/qio-038-phase2`（不合并 main、不发布、不改版本号）。
- 收尾修复的生产代码提交为 `fa9a1163`；其后到 H 的提交只含测试与文档，**生产代码与 `fa9a1163` 逐字节相同**，核对命令：

  ```powershell
  git diff --stat fa9a1163a6df18eca1e1e76af1691b6e5d4df5b4..HEAD -- backend/src   # 必须为空
  ```

  收尾修复（相对首次全矩阵 T `aa3a6f6c`）的差异只在 `board.py` / `board_store.py` / `board_tools.py` /
  `submission.py` / `records.py`（R1–R3）；**工具预览生产路径所在的
  `backend/src/agent/storage/tool_records.py` 与 S（`14667531`）和首次全矩阵 T 逐字节相同**
  （`git -C T diff 14667531..fa9a1163 -- backend/src/agent/storage/tool_records.py` 为空；blob `7496db81…`）。
  因此 §11 的预览 B/T 对照测的是同一份预览生产代码；§11 的 B 侧仍是 `06405585`。

- 范围：第二阶段主体改动 `backend/src/agent/interactive/{board,board_store,models,submission,records}.py`、
  `backend/src/agent/services/app.py`、`backend/src/agent/storage/{db,migrate,schema,tool_records}.py`；
  收尾修复只改 `backend/src/agent/interactive/{board,board_store,board_tools,submission,records}.py`（R1–R3 生产代码）与
  `docs/performance/tools/QIO_Phase2_Probe.py`（R4 探针）以及测试/文档。
  未改前端、模型提示词、话题判断规则、检索算法、流式协议、启动流程、工作流 CI、依赖、迁移 93/94 与数据库索引。
- schema 只**追加**迁移 93（messages 分页复合索引）与 94（统一补偿入口）；不修改历史迁移、不重建表、不清库。
- **T 的数据来源**：`phase2-T.json` 是合并文件——board 段取自 T 上两次独立 board-only 轮次
  `phase2-T-board2.json` / `phase2-T-board2b.json`（同一 T，`n=40` 关键格点、`n=20` 其余，交替去噪）；
  history / records / previews 三段取自 T 稍早一次全矩阵运行 `phase2-T-bcd581.json`
  （提交 `bcd581ea`，与 T 的差异只在 `models.py` 的可见范围索引，那三个场景的代码路径不经过它；
  同一探针、同一参数）。两段都记录的 `repo.sha` 分别是 `aa3a6f6c` 与 `bcd581ea`。

## 1. 环境（实测采集）

| 项 | 值 |
|---|---|
| OS | Windows-10-10.0.26200-SP0 |
| CPU | Intel(R) Core(TM) Ultra 9 285H（16 逻辑核） |
| 内存 | 31.5 GiB |
| Python | 3.11.16 (MSC v.1944 64 bit AMD64) |
| SQLite | 3.53.1（Python 模块 2.6.0；支持 `MATERIALIZED`，需要 SQLite ≥ 3.35） |
| 关键依赖 | fastapi=0.141.1, pydantic=2.13.5, uvicorn=0.52.4, numpy=2.4.6, onnxruntime=1.30.0 |
| 采集方式 | probe `collect_environment()`：platform / winreg / GlobalMemoryStatusEx / sqlite3 / importlib.metadata |

> 说明：本轮开发机实际运行在 uv `--frozen` 环境里的 SQLite 是 **3.53.1**（系统 Python 3.10 的 sqlite3 3.37.2
> 不用于测试/基准）。`MATERIALIZED` 在两者都可用；本报告的绝对耗时只对 3.53.1 有效。

## 2. 方法（生产修改前固定）

### 2.1 计时、样本与统计

- 计时：`time.perf_counter_ns()`，只包住被测调用本身；输入构造、数据库克隆、结果校验在计时之外。
- 持久化：真实 SQLite **文件 + WAL**，不是 `:memory:`；互动板保存包含事务、`board_state_snapshots` 写入与
  `board_pending` 重算落库。
- 预热 2 轮丢弃；正式 10 轮，关键场景 20 轮；小规模回归另做 B/T 交替各 2 轮 × 20 样本（`n=40`）。
- 统计：中位数、P95（nearest-rank；`n<20` 时接近最大值，不能当尾延迟估计）、最小、最大、均值；
  JSON 保留逐轮原始样本。没有只报最快一次、没有删不利样本。
- 内存：`tracemalloc` 在**独立轮次**采样峰值，不与计时轮混在一起。
- SQL：`sqlite3.set_trace_callback` 只统计被测调用期间的语句。
- **工具预览的收尾口径（§11）**：正式计时轮只调用生产 `previews_for_turns()`，计时区间内不包装
  `_preview`/`_preview_from_row`、不做 UTF-8 编码统计、不重新序列化或遍历结果、不挂 trace callback、
  不开 tracemalloc、不算摘要/校验；传输量（连接级）、SQL 次数、峰值内存、摘要与正确性校验各自在独立轮次。
  预热改为按格点的未计时稳态预热（见 §11.2，本机 CPU 有约 4.1→6.3ms 的状态阶跃）。互动板 / 历史 /
  执行记录三段仍沿用首次全矩阵口径与数据（未重跑）；小规模回归（§7.4）为旧口径预览数字，已在 §7.4 标注。

### 2.2 数据生成（固定种子、可复现；不写用户库、不调用模型）

| 场景 | 参数 |
|---|---|
| 互动板 | 50/250/500/1000 卡；每卡正文约 200 字；主场景纯文字卡；混合场景每 5 卡一组、最多 500 条卡间链接 + 20 条组链接、text/reply/file 混合类型；固定 id/坐标/时间戳 |
| 历史 | 1000/10000/50000 条；每条约 200 字；**每个片段 10 条消息**（50k = 5000 片段）；每 5 条共用同一时间戳；默认页 200；固定 id/turn_id/归属 |
| 执行记录 | 100/1000/5000/10000 条累计执行消息；当前页 200 条消息中恰好 5 条执行记录 + 195 条普通消息；覆盖无重试/自动重试/手动重试/多次失败后成功/重试耗尽失败/不同授权版本/旧 key/跨话题移动 |
| 工具预览 | 20×400、20×4000、20×40000、100×4000、100×40000；另测清理/缺失/截断/中文 Emoji/U+0000/失败记录 |
| 历史附加 | 5000×8000 字长正文；5000×8192 字 raw；200 个小话题各 250 条 + 目标话题 1000 条；附件 100 + 执行记录 200 + 工具记录 200 + 媒体事实 20 的组合页 |

### 2.3 复跑

```powershell
cd <worktree>\backend
$env:PYTHONIOENCODING='utf-8'
& .venv\Scripts\python.exe <probe-dir>\QIO_Phase2_Probe.py `
  --repo-root <worktree> --scenario all `
  --sizes 50,250,500,1000 --history-sizes 1000,10000,50000 `
  --records-sizes 100,1000,5000,10000 `
  --preview-sizes 20x400,20x4000,20x40000,100x4000,100x40000 `
  --repeats 10 --key-repeats 20 --warmups 2 --memory-repeats 2 `
  --json-out <out>.json --label <B|T>
# B→T 对比与 digest 差异
... QIO_Phase2_Probe.py --compare phase2-B.json --after <T json> ...
# 迁移 92→94 升级成本（独立探针）
... QIO_Phase2_Migration_Probe.py --repo-b <B> --repo-t <T> ...
```

## 3. 互动板（函数级与 API 路由级分开报告）

### 3.1 函数级 `save_board()`（每次样本独立克隆库；含事务、快照、pending 重算）

| 卡数 | 操作 | 中位 ms B → T | P95 ms B → T | 降幅（中位） | pending 重算 ms B → T | `_card_signature` B → T |
|---:|---|---|---|---:|---|---|
| 50 | move | 20.59 → 14.22 | 25.09 → 16.45 | 31.0% | 5.03 → 3.44 | 450 → 100 |
| 50 | edit | 18.87 → 15.23 | 23.38 → 22.63 | 19.3% | 4.05 → 4.41 | 450 → 100 |
| 50 | participation | 20.96 → 15.33 | 27.56 → 17.79 | 26.9% | 5.05 → 3.89 | 450 → 100 |
| 50 | add | 22.58 → 15.20 | 24.75 → 16.67 | 32.7% | 5.08 → 3.93 | 453 → 103 |
| 50 | delete | 24.79 → 17.66 | 29.85 → 20.81 | 28.7% | 5.93 → 3.97 | 450 → 100 |
| 50 | after_submit | 23.79 → 15.91 | 31.63 → 19.05 | 33.1% | — | 450 → 100 |
| 50 | cas | 23.24 → 18.50 | 24.22 → 23.66 | 20.4% | 5.02 → 3.95 | 650 → 300 |
| 250 | move | 62.80 → 36.64 | 190.21 → 38.44 | 41.6% | 12.17 → 6.01 | 2250 → 500 |
| 250 | edit | 63.51 → 36.79 | 89.36 → 40.76 | 42.1% | 13.19 → 6.81 | 2250 → 500 |
| 250 | participation | 60.83 → 36.93 | 77.78 → 47.53 | 39.3% | 11.59 → 6.86 | 2250 → 500 |
| 250 | add | 59.15 → 38.81 | 70.08 → 44.37 | 34.4% | 11.55 → 6.42 | 2253 → 503 |
| 250 | delete | 56.37 → 35.35 | 79.12 → 39.89 | 37.3% | 11.60 → 5.96 | 2250 → 500 |
| 250 | after_submit | 56.64 → 39.28 | 73.73 → 44.75 | 30.6% | — | 2250 → 500 |
| 250 | cas | 72.76 → 47.27 | 462.55 → 54.34 | 35.0% | 12.59 → 6.84 | 3250 → 1500 |
| 500 | move | 105.04 → 67.19 | 131.84 → 72.31 | 36.0% | 21.54 → 10.91 | 4500 → 1000 |
| 500 | edit | 112.60 → 68.83 | 166.88 → 82.03 | 38.9% | 23.32 → 10.58 | 4500 → 1000 |
| 500 | participation | 113.18 → 71.11 | 141.56 → 89.07 | 37.2% | 23.67 → 11.86 | 4500 → 1000 |
| 500 | add | 129.88 → 71.82 | 173.40 → 77.51 | 44.7% | 27.26 → 12.80 | 4503 → 1003 |
| 500 | delete | 114.86 → 70.48 | 123.11 → 91.20 | 38.6% | 22.99 → 11.83 | 4500 → 1000 |
| 500 | after_submit | 125.68 → 78.61 | 146.48 → 97.19 | 37.5% | — | 4500 → 1000 |
| 500 | cas | 139.37 → 91.15 | 170.74 → 97.15 | 34.6% | 23.79 → 10.90 | 6500 → 3000 |
| 1000 | move | 239.96 → 165.41 | 289.09 → 196.88 | 31.1% | 43.67 → 21.96 | 9000 → 2000 |
| 1000 | edit | 243.04 → 160.06 | 282.76 → 203.69 | 34.1% | 43.90 → 21.30 | 9000 → 2000 |
| 1000 | participation | 259.84 → 157.68 | 304.96 → 201.28 | 39.3% | 46.59 → 20.06 | 9000 → 2000 |
| 1000 | add | 267.64 → 141.87 | 296.95 → 161.69 | 47.0% | 46.18 → 18.95 | 9003 → 2003 |
| 1000 | delete | 235.24 → 145.77 | 385.82 → 168.75 | 38.0% | 42.18 → 18.98 | 9000 → 2000 |
| 1000 | after_submit | 298.42 → 157.87 | 420.46 → 188.77 | 47.1% | — | 9000 → 2000 |
| 1000 | cas | 313.48 → 194.03 | 350.21 → 220.88 | 38.1% | 46.26 → 19.91 | 13000 → 6000 |

计数证据（B → T）：`board_store.load_board` **1 → 0**（保存后重算不再重读整板）；`models.loads` 3 → 2；
`models.selectable_cards` 1 → 1；SQL select 6 → 6（写路径不变）；快照写入 1 条、board_states 读 1 次。

### 3.2 API 级（`put_board_state` 路由函数进程内调用，不含 HTTP/JSON 序列化与网络）

| 卡数 | move | edit | participation | add | delete | after_submit |
|---:|---:|---:|---:|---:|---:|---:|
| 50 | 25.66 → 18.08 | 24.62 → 17.19 | 20.84 → 16.82 | 22.10 → 16.63 | 21.97 → 17.18 | 22.22 → 16.96 |
| 250 | 65.35 → 42.64 | 56.76 → 39.55 | 59.37 → 38.68 | 61.54 → 44.47 | 63.22 → 44.47 | 61.51 → 41.27 |
| 500 | 125.84 → 71.28 | 111.44 → 73.72 | 123.68 → 70.58 | 120.68 → 86.92 | 120.69 → 70.93 | 122.27 → 69.46 |
| 1000 | 273.35 → 164.26 | 282.50 → 166.67 | 279.94 → 157.33 | 275.53 → 164.65 | 281.77 → 163.88 | 295.46 → 151.41 |

### 3.3 混合场景（分组 + 连接 + 混合卡片类型）

| 卡数 | 组 | 链接 | 中位 ms B → T | P95 ms B → T | 降幅 | pending 重算 B → T | selectable_cards B → T | 签名（卡/组/链）B → T |
|---:|---:|---:|---|---|---:|---|---|---|
| 50 | 10 | 58 | 30.70 → 19.02 | 32.70 → 21.97 | 38.1% | 9.49 → 4.91 | 101 → 2 | 450/90/522 → 100/20/116 |
| 250 | 50 | 269 | 144.57 → 56.57 | 146.74 → 70.23 | 60.9% | 73.67 → 12.08 | 483 → 2 | 2250/450/2421 → 500/100/538 |
| 500 | 100 | 519 | 396.07 → 97.61 | 527.23 → 115.93 | 75.4% | 249.23 → 18.71 | 947 → 2 | 4500/900/4671 → 1000/200/1038 |
| 1000 | 200 | 520 | 763.79 → 187.00 | 835.48 → 228.25 | 75.5% | 515.05 → 48.78 | 949 → 2 | 9000/1800/4680 → 2000/400/1040 |

### 3.4 读数与根因

根因（B）：保存一次板面会把同一份状态反复归一化、反复算语义签名（`_card_signature` 在 1000 卡时
9 遍全板 = 9000 次，CAS 13 遍 = 13000 次）、保存后重算未提交改动又完整读一次板面；混合板里
`models.link_endpoint_visible` 对每条链接的每个端点都重建 `selectable_ids`（O(链接 × 卡片)，
1000 卡时 `selectable_cards` 949 次、pending 重算占 515ms）。

改动（T）：
- `board.normalize_state` 拆成纯结构整理 `_normalize_state_data` + 版本/缓存（公共入口语义不变）；
  保存与 CAS 用「数据库上一份已保存板面」做显式基线，一次保存内每个旧/新对象各最多算一次签名
  （`_apply_versions_from_snapshots` 复用 `_state_version_snapshot` 的结果并把新版本回写快照）。
- `models.loads(..., observe_board=False)` 只跳过观察者通知、仍执行 `sanitize_board_state`。
- 版本缓存只在**持久化提交成功后**写入（`remember_committed_state`，外层事务内不写，由已提交状态恢复），
  修复了 B 上「保存失败污染缓存 → 重试版本跳号 4 而非 2」与「迁移旧卡被误判成语义变化（版本 2 而非 1）」。
- 未提交改动重算复用刚保存的 payload（`submission.refresh_pending_from_state`，带 seq 并发核对，
  陈旧时回退读库），不再重复 `load_board`；`refresh_pending` 保留为独立/恢复入口。
- `models` 的可见范围判定改用一次调用内的索引（`visible_links` / `visible_group_ids` /
  `link_endpoint_visible`），端点判定 O(1)，`selectable_cards` 949 → 2。

读数（T）：1000 卡纯文本保存中位 **165.41 ms**（B 239.96，−31.1%），API 164.26 ms（B 273.35，−39.9%）；
签名 9000 → **2000**（目标 2000），500 卡 4500 → **1000**（目标 1000）；pending 重算 43.67 → 21.96 ms
（−49.7%），且不再重读整板；混合板 1000 卡 763.79 → **187.00 ms**（−75.5%），pending 515.05 → 48.78 ms。

## 4. 历史消息

### 4.1 生产实现 `session_messages_page()` B → T（中位 / P95 ms，页内 200 条）

| 消息数 | 页位置 | B 中位 / P95 | T 中位 / P95 | 降幅（中位 / P95） | 与原始查询等价 |
|---:|---|---|---|---:|---|
| 1,000 | latest | 2.619 / 2.821 | 2.154 / 3.213 | 17.8% / −13.9% | 是 |
| 1,000 | second | 2.510 / 2.822 | 1.962 / 2.448 | 21.8% / 13.3% | 是 |
| 1,000 | middle | 1.973 / 2.352 | 1.578 / 2.253 | 20.0% / 4.2% | 是 |
| 1,000 | earliest | 1.391 / 1.902 | 1.164 / 1.710 | 16.3% / 10.1% | 是 |
| 10,000 | latest | 30.488 / 39.123 | **13.396** / 15.305 | **56.1%** / 60.9% | 是 |
| 10,000 | second | 31.200 / 38.934 | 13.710 / 17.345 | 56.1% / 55.5% | 是 |
| 10,000 | middle | 20.672 / 27.834 | 7.960 / 9.825 | 61.5% / 64.7% | 是 |
| 10,000 | earliest | 11.684 / 16.438 | 1.806 / 2.966 | 84.5% / 82.0% | 是 |
| 50,000 | latest | 145.319 / 170.297 | **65.130** / 72.410 | **55.2%** / 57.5% | 是 |
| 50,000 | second | 147.106 / 160.604 | 68.733 / 74.389 | 53.3% / 53.7% | 是 |
| 50,000 | middle | 98.774 / 105.748 | 41.707 / 46.602 | 57.8% / 55.9% | 是 |
| 50,000 | earliest | 49.939 / 63.132 | 9.088 / 11.057 | 81.8% / 82.5% | 是 |

（1,000 条 latest 的 P95 比 B 高 0.39ms 且 n=10，属噪声区间；同一格点的中位数与小规模回归探针
`n=40` 均为下降 9–20%。）

### 4.2 四臂对照（判断索引与查询方式各自的收益，50,000 条最新页 / 深页）

| 臂 | 说明 | B 中位 ms | T 中位 ms |
|---|---|---:|---:|
| `implementation` | 生产 `session_messages_page` | 145.319 | 65.130 |
| `original` | B 原始 SQL（IN 子查询 + ORDER BY，OR 游标） | 142.991 | 145.786 |
| `index_only` | 原始 SQL + 探针候选索引 messages(fragment_id, created_at, id) | 146.351 | 147.041 |
| `query_adjust` | 探针的片段窗口查询（只用既有索引，仅供归因，不是生产实现） | 5.010 | 4.613 |

中位页（50,000）：`implementation` 98.774 → 41.707；`query_adjust` 5.334 → 5.606。
结论：**只加索引对最新页几乎无收益**（146 → 147），收益来自「先筛候选集（覆盖索引，只取 id/created_at）
再回表取正文 + 游标写成行值比较 `(created_at, id) < (?, ?)`」。

### 4.3 执行计划（SQLite 3.53.1，本轮在 T schema 上用 200 片段 / 2000 条合成库复核）

```text
T（最新页）: MATERIALIZE candidates
             SEARCH messages USING COVERING INDEX idx_messages_fragment_created_id (fragment_id=?)
             LIST SUBQUERY 1 -> SEARCH fragments USING INDEX idx_fragments_topic (topic_id=?)
             USE TEMP B-TREE FOR ORDER BY
             SCAN c
             SEARCH m USING INDEX sqlite_autoindex_messages_1 (id=?)
T（有游标）: MATERIALIZE candidates
             SEARCH messages USING COVERING INDEX idx_messages_fragment_created_id (fragment_id=? AND (created_at,id)<(?,?))
             ... SCAN c -> SEARCH m USING INDEX sqlite_autoindex_messages_1 (id=?)
B（最新页）: SEARCH messages USING INDEX idx_messages_fragment (fragment_id=?)
             LIST SUBQUERY 1 -> SEARCH fragments USING INDEX idx_fragments_topic (topic_id=?)
             USE TEMP B-TREE FOR ORDER BY
B（有游标）: MULTI-INDEX OR -> idx_messages_created(created_at<?) + idx_messages_created(created_at=?)
             CREATE BLOOM FILTER -> USE TEMP B-TREE FOR ORDER BY
```

- T 的临时 B 树里只有候选的窄列 `(id, created_at)`（不含正文/raw），正文只对最终一页的 `limit+1` 行按主键回表；
  B 的临时 B 树排序的是整行（含 `content` / `raw`）。
- 计划里仍有 `USE TEMP B-TREE FOR ORDER BY`：话题有多个片段时需要归并各片段的有序游标，这是结构性的；
  因此不拿「有没有临时 B 树」当判据，以实测为准。

### 4.4 片段数对收益的影响（重要口径）

- 本探针按任务书建议「每个片段约 10 条消息」构造：50,000 条 = **5,000 个片段**，降幅约 55%。
- 同一实现如果话题只有少量长片段（例如 4 个片段），降幅大得多：Agent B 在自建 4 片段 50,000 条库上
  实测 296.10 → 1.44 ms（−99.5%），10,000 条 60.85 → 1.56 ms；30k 条 / 1、4、12、50 片段时最新页
  0.80 / 1.51 / 1.58 / 1.97 ms。
- 原因：候选集是「逐片段取有序游标再归并」，成本 ≈ 片段数 × 固定归并 + 一页回表，与话题累计消息数无关；
  片段越多，每个片段的归并开销占比越高。两种库都验证了「与消息总量脱钩」，本报告采用按任务书构造的
  5,000 片段数字（更保守）。

### 4.5 历史附加场景（B → T 中位 ms，latest / middle / earliest）

| 场景 | B | T |
|---|---|---|
| 长正文（5,000 条 × 8,000 字） | 96.481 / 72.432 / 47.467 | 11.155 / 7.662 / 4.094 |
| 大 raw（5,000 条 × 8,192 字） | 168.079 / 113.934 / 54.677 | 11.035 / 8.366 / 4.931 |
| 200 个小话题 + 目标 1,000 条 | 2.859 / 1.730 / 1.354 | 2.316 / 1.703 / 1.175 |
| 组合页（附件 100 + 执行记录 5 + 工具记录 200 + 媒体事实 20 + 台账 200） | 72.381 | 43.729 |

（上表与下面分解为首次全矩阵旧口径记录；组合页的干净复测见本节末的「口径更正」。）

组合页分解（B → T 中位 ms）：`session_messages_page` 19.285 → 9.046；`previews_for_turns` 15.508 → 5.728；
`attachments.payloads_for_messages` 27.571 → 26.531（未改，含缺失引用状态回写）；`decorate_messages` 8.652 → 1.310；
`message_media_facts` 0.864 → 0.828；TurnJournal 0.201 → 0.183。

> **口径更正（2026-12-15 收尾复测）**：上表组合页与分解来自旧口径——组合页各步用 `_timed_sql`（计时区间挂
> `set_trace_callback`）计时，其中 `previews_for_turns 15.508 → 5.728ms` 不是纯生产计时。探针已把组合页各步
> 改为 `measure_production_call`、SQL 次数移到独立轮；收尾复测的干净数字（B/T 各 2 次 × 40 样本、150 轮未计时
> 预热、交替采集）为：组合页总时延 **69.883 → 44.773 ms（−35.9%）**，分解 `session_messages_page` 18.648 → 9.085、
> `previews_for_turns` **14.677 → 6.005（−59.1%）**、`attachments` 27.642 → 27.193、`decorate_messages` 7.914 → 1.276、
> `message_media_facts` 0.792 → 0.837、TurnJournal 0.149 → 0.149；峰值内存 2,617,518 → 1,664,651 B；
> 组合页 digest B=T。数据见 `phase2-data/closeout/preview-composite.json` 与 §11.5。原 72.381/43.729 与 15.508/5.728
> 保留为历史记录（旧口径），不再作为正式结论。

### 4.6 索引成本（迁移 93/94，真实旧库升级）

方法：B（schema 92）建库并灌入数据 → T 打开同一文件，测 `apply_migrations`（92→94）；再在升级前副本上
单独测纯 `CREATE INDEX`。3 次取中位。

| 消息数 | 升级 92→94 中位（区间）ms | 纯建索引 中位 ms | 索引占用 字节 | 库体积 前 → 后 字节 | 数据摘要 前=后 | 完整性 |
|---:|---|---:|---:|---|---|---|
| 1,000 | 36.656（35.252–38.045） | 1.725 | 57,344 | 1,933,312 → 1,990,656 | 是 | ok, FK 0 |
| 10,000 | 39.675（37.808–39.958） | 11.825 | 540,672 | 9,150,464 → 9,691,136 | 是 | ok, FK 0 |
| 50,000 | 87.161（77.173–87.857） | 54.884 | 2,695,168 | 41,308,160 → 44,003,328 | 是 | ok, FK 0 |

- 索引定义：`CREATE INDEX IF NOT EXISTS idx_messages_fragment_created_id ON messages(fragment_id, created_at DESC, id DESC)`
  （迁移 93）；迁移 94 = 92 的全部语句去重 + 新 DDL（统一补偿入口）；`migrate.REQUIRED_OBJECTS["indexes"]`
  追加该索引，使「版本已登记但索引缺失」的库在启动时由补偿入口补回（不动数据）。
- 空间：约为 messages 数据量的 2.3–3.0%（本样本 50k 时 2.70MB / 41.3MB）。
- 写入成本：同一探针写入 100 条消息（逐条 autocommit），B 库中位 7.554 ms/条，T 库（已含迁移 93 索引）
  7.104 ms/条；50k 库上 `stock` 7.104 vs 再建一个同类候选索引 7.025 ms/条——差异落在样本噪声内，
  未观察到可重复的写放大（每条消息维护一个额外 B 树的理论成本存在，量级 < 0.1ms）。
- 旧库首次升级是一次性阻塞启动的 `CREATE INDEX`：本机 50k 条约 87ms（含 94 补偿入口重放）；
  百万级库未测。
- `idx_messages_fragment(fragment_id)` 现在被新索引前缀覆盖而冗余；按「只追加、不删对象」的迁移纪律
  未删除，留作后续阶段决定。

## 5. 历史执行记录（`decorate_messages` / `_RecordContext`）

| 累计执行消息 | B 中位 / P95 ms | T 中位 / P95 ms | 降幅 | `_load_groups` B → T | messages 行 B → T | intents / submissions 行 B → T | 内存 B → T | SQL |
|---:|---|---|---:|---|---|---|---|---:|
| 100 | 3.619 / 4.665 | 0.942 / 1.625 | 74.0% | 1.357 → 0.166 | 193 → 5 | 44 → 5 / 44 → 5 | 0.63 → 0.14 MB | 9 → 9 |
| 1,000 | 45.927 / 66.612 | 0.956 / 1.593 | 97.9% | 13.996 → 0.177 | 1,937 → 5 | 428 → 5 / 428 → 5 | 5.36 → 0.14 MB | 9 → 9 |
| 5,000 | 731.726 / 794.519 | 0.897 / 1.747 | 99.9% | 178.865 → 0.149 | 9,687 → 5 | 2,128 → 5 / 2,128 → 5 | 26.1 → 0.14 MB | 9 → 9 |
| 10,000 | 3,243.913 / 3,579.565 | 1.147 / 1.405 | 99.96% | 529.514 → 0.190 | 19,375 → 5 | 4,253 → 5 / 4,253 → 5 | 51.9 → 0.14 MB | 9 → 9 |

- 四个规模装饰结果 SHA-256 **B = T**（`digest_same=True`），当前页始终 5 条执行记录、状态分布一致。
- 根因（B）：`_RecordContext._load_groups()` 先把**当前话题所有** `intent_execution` 消息读进来再归组，
  再按 submission 补一轮；随后按全部 intent_ids 查 board_intents / board_intent_turns / retries /
  executions / submissions。话题历史越大，当前页成本越高（10k 时读 19,375 行 messages、4,253 行意图）。
- 改动（T）：本页先整理 `page_record_keys / page_submission_ids / page_turn_ids / page_message_ids`；
  只按本页 submission 经 `board_submission_turns` 找历次轮次并按 `messages.turn_id` 读执行消息
  （跨话题也覆盖）；仅当提交绑定缺失或尝试编号露出缺口时才做一次按本页 `record_key` / `submission_id`
  的受限补读（`json_valid(raw) AND json_extract(raw, '$.intent_execution.…') IN (…)`，不是 `LIKE`，
  JSON1 不可用的老库才退回一次话题扫描）；identity 为空时跳过板面/台账查询；无执行记录页 0 查询。
- 语义保持：`record_head` 仍按**页内**最早；完整 attempts（失败/失败/成功）；不同授权版本按 key 隔离；
  跨话题不遗漏；标题快照优先；读取失败降级 unknown。Agent E 独立差分与对抗用例见 §7。

## 6. 工具输出预览（`previews_for_turns`）

> **口径更正（2026-12-15 收尾复测）**：本节 6.1 的首次全矩阵预览计时含不对称统计成本，**63.9% 不再作为
> 正式生产代码收益结论**；正式结论见 **§11 收尾复测**（纯计时重新采集：100×40,000 中位 61.485 → 23.770 ms，
> 降幅 61.3%；P95 75.994 → 25.983 ms，降幅 65.8%；n=80）。下文原表保留为历史记录并明确标注偏差。

### 6.1 B → T（中位 / P95 ms，独立页本轮数据）——**旧口径，含测量偏差，仅保留作历史记录**

| 规模（轮次 × 字符） | B 中位 / P95 | T 中位 / P95 | 降幅 | 历史页中位 B → T | 峰值内存 B → T | 摘要 B=T |
|---|---:|---:|---:|---|---|---|
| 20 × 400 | 0.248 / 0.385 | 0.270 / 0.307 | −8.9% | 1.220 → 1.143 | 44,048 → 44,954 B | 是 |
| 20 × 4,000 | 0.714 / 0.862 | 0.628 / 1.053 | 12.0% | 2.071 → 1.569 | 205,348 → 44,954 B | 是 |
| 20 × 40,000 | 15.452 / 18.864 | 4.538 / 7.198 | 70.6% | 16.166 → 5.176 | 1,896,837 → 44,954 B | 是 |
| 100 × 4,000 | 4.558 / 5.025 | 2.694 / 4.170 | 40.9% | 4.966 → 3.791 | 1,009,284 → 204,570 B | 是 |
| 100 × 40,000 | 66.197 / 70.797 | 23.911 / 25.376 | 63.9% | 61.997 → 24.794 | 8,350,613 → 204,362 B | 是 |

> **偏差说明（重要）**：上表来自 2026-12-14 的旧探针。旧 `run_previews_case()` 在正式计时区间内把
> `wrapped_preview` 装到 `tool_records._preview`，对每条 row 的 `output` 做 `len()` 与 `utf-8` 编码长度统计，
> 并用 `_timed_sql`（在计时区间挂 `set_trace_callback`）计时。B 的预览路径经过 `_preview(row)`，因此在计时区间
> 承担了全部 output 的编码（100×40,000 为 11,999,000 字节）；T 的预览走 `_preview_from_row()`，不经过 `_preview`，
> 同一统计恒为 0（`db_to_python_chars/bytes = 0` 是假象）。两侧计时区间内容不对称，**上表降幅（尤其 63.9%）
> 含此统计成本，不再作为正式生产代码收益结论**。修正后的纯计时、连接级传输量与内存证据见 §11；
> 旧数据保留在 `phase2-B.json` / `phase2-T.json` 与 `phase2-T-preview-transfer.json`，未删除、未改写。

- 主要场景 100 × 40,000 的数据库→Python 传输（旧独立探针 `phase2-T-preview-transfer.json`，仅作历史记录）：
  B 把每条 40,000 字全文整体送进 Python（合计 **4,000,000 字符 / 11,999,000 字节**）；
  T 只取 `substr(output,1,400)` 与 `length(output)`，预览文本合计 **40,000 字符 / 119,000 字节**
  （100 行 × 400 字 × 中文 3 字节/字 = 119,000），外加 100 个长度整数；完整输出读取调用 0 次
  （详情接口的 1 次是探针显式调用 `get_record` 校验）。Python 峰值 7.96 MB → 0.20 MB。
  > 注：`phase2-T.json` 里预览场景的 `db_to_python_chars/bytes` 为 0，是因为该计数包装的是旧
  > `_preview(row)` 的入参（T 的预览路径不再把全文交给它）；旧独立探针只测了 100×40,000 一个点且未覆盖
> 固定列。收尾复测改为**连接级**统计并覆盖 5 档、`output`/`preview`/`output_chars`/`has_nul`（§11.3）。
- 边界组（清理/缺失/截断/中文 Emoji/U+0000/失败）：`checks` 7 项 B/T 全为 true；
  预览摘要 5 档 B=T；`get_record` 详情仍返回完整 output（40,000 字）。
- **小页面固定成本（如实记录）**：为正确计算 `output_chars` 与识别嵌入 `U+0000`，T 在数据库侧对每条
  输出做 `length()` + `instr(CAST(output AS BLOB), X'00')` 扫描；B 是在 Python 里 `len()`（O(1)，但要把
  全文搬进来）。独立测量（E，600 次中位）：小文本约 +1.4 µs/行、4k 文本约 +7 µs/行；1,000 行小文本
  +1.45 ms、50×4,000 +0.29–0.50 ms；而 50×40,000 时 T 反而快 1.09 ms。D 的小规模回归探针（n=40）
  在 20×400 格点测得 0.252 → 0.281 ms（+29 µs，+11.5%）；收尾复测（n=80、纯计时、CPU 稳态预热）为
  0.198 → 0.254 ms（+56 µs，+28.3%，§11.3），方向一致、绝对差更清晰。20×4,000 同口径为 0.475 → 0.565 ms
  （+90 µs，+18.9%）。
  结论：**≤ 200 行的小页面在绝对时间上可忽略（+0.03–0.06 ms），行数上千时可达 +1.5 ms**；
  这是换取 NUL 逐字节正确性与避免数 MB 传输的固定成本，不是随规模增长的 N+1。
- 改动（T）：预览 SQL 改为 `substr(COALESCE(output,''),1,?) AS preview`、`length(COALESCE(output,'')) AS output_chars`、
  `instr(CAST(output AS BLOB),X'00')>0 AS has_nul`；拆分 `_preview_fields` / `_preview`（完整行）/
  `_preview_from_row`（预览行）；含 NUL 的记录**一次批量查询**取回全文后按 Python 语义派生（逐字节一致，
  不是每条一次查询，也不改原始输出）。`get_record` 仍读全文；存储上限/截断/脱敏/清理状态未改。
- SQL 次数：无 NUL 时 1 条；含 NUL 时 2 条（主查询 + 一次批量回退），不随行数增长（E 已验证 1 条与
  100 个 turn 中有 1 条 NUL 都是 2 条）。

## 7. 等价性与一致性证据

### 7.1 探针自身（B 与 T，同一探针）

- 互动板：每次样本校验 `seq` 增量、数据库 `seq`、返回状态 `seq`、`pending` 与 `board_pending` 一致、
  操作效果真实发生 —— **60 / 60**。
- 历史：每臂逐页与原始查询 golden 比 ID 顺序与页签名 —— **48 / 48** 等价；`signature_stable` 全为真。
- 执行记录：**4 / 4** 规模逐轮摘要稳定；B 与 T 的摘要相同。
- 预览（旧口径）：5 档 `preview_digest` B = T、`digest_stable` 全真；边界 7 项检查 B/T 相同。
  收尾复测（§11.5）：5 档 `preview_digest` B = T、逐轮 `digest_stable`；边界组扩到 8 条记录（补组合字符），
  19 项检查全过；两版本边界 `previews_digest` 相同（`957cd290…`）。

### 7.2 互动板指纹差异的逐类解释（`--compare` 报 60 条 digest 差异）

60 条 = 30 个 board 样本 ×（versions、pending）两项；**content 指纹全部相等**。逐类判定（D 的
`phase2-T-board-fingerprint.json` + A/E 的独立对照）：

1. **pending**：每个样本的表达式条数、kind 序列与字段集相同；去掉每次随机生成的表达式 `id`（`x_…`）后
   逐字段相同。原始摘要不同只因随机 id。
2. **versions（全矩阵探针内）**：探针在同一进程里把 `BOARD_ID=board_perf` 复用于 50/250/500/1000 四个规模，
   每次又从克隆的 seq=0 库开始，于是「进程内版本缓存」跨规模携带——这是探针的人工序列，不是真实使用
   （真实板面 seq 单调递增）。D 的干净复放（每个规模前清空 `board._BOARD_VERSIONS`）显示：
   50/250/500/1000 四个规模 B 与 T 的版本直方图全为 `{1: N}`、move 目标版本都为 1、pending 归一化后相等。
   本轮 Lead 另用全新进程分别跑 B 与 T 的同一份 1000 卡种子保存，`state_chars` 两边同为 580,604、
   版本全为 1，确认不是表示差异。
3. **A5 预期改进（B 缺陷 → T 正确）**：强制让快照 INSERT 失败 —— B 的进程缓存已被候选语义污染，
   同一改动重试后目标版本为 **4**；T 的 DB 未写（seq=1 / 版本 1），重试版本为 **2**（只 +1）。
4. **迁移旧卡**：B 因为保存路径用进程缓存推断版本，把「迁移只改表示」误判成语义变化（版本 2）；
   T 保持 **1**，第二次加载不再迁移，无改动再存版本稳定在 1。

### 7.3 Agent E 独立差分与验收（不共享实现）

- **差分探针**（同一组确定性输入分别调用 B 与 T，逐字段比较；B 自身跑两遍 0 差异）：
  B vs T 共 **5 条差异，全部为预期改进，0 条疑似回归**——迁移旧卡 versions 2→1（2 个场景各 2 张卡）、
  `save_failure.version_after_retry` 4→2；其余板面 15 步（首存/移动/改正文/参与开关/显示比例/建组/改名/
  连线/改含义/新增/删除/丢 version/清进程缓存/撤销）、历史 13 页、执行记录全页、工具 9 种输出
  （中文/Emoji/组合字符/换行/tab/空/NUL/400/401/40100）、清理事实、迁移 seq/kinds/快照逐字段一致。
- **独立验收用例 71 条**（B 上 71/71 通过 → T 上 71/71 通过），覆盖任务书 A8/B6/C4/C7 验收表：
  版本推进、失败/重启/撤销、分页边界（0/1/199/200/201/400/401、同时间戳跨页、片段交错、迁移、翻页中增删、
  无效游标、limit 归一化、附件/引用/执行记录）、执行记录 head/attempts/授权版本/跨话题、
  预览 19 字段与特殊字符。
- **既有定向回归**：13 个文件 215 条 + 迁移专项 42 条，T 上全绿；E 另对可见范围索引用 200 个固定种子
  随机脏板面 + 16 组定向陷阱 + 13 步原地修改序列对比旧实现，**0 差异**。
- **已知契约外边界（不阻塞）**：`state=None` 或 `group.members` 不是可迭代容器时，T 的索引构造会提前抛错
  （B 只在真正查询该组时抛）；这类输入不可持久化（`normalize_state` 同样抛错），已如实记录，不改生产代码。
- **高风险复核结论（E）**：外层事务内保存不写缓存、回滚后库仍权威、重试不跳号；`current_state` 与 CAS
  预检以库为准（绕过缓存直接 SQL 改库后读到的版本即库内版本）；行值游标与旧 OR 游标在 216 条消息 ×
  216 个游标、6 种 limit、12 个坏游标上 0 差异（`messages.created_at` 为 NOT NULL，NULL 情形不可达）；
  迁移 93/94 只追加、幂等、自愈、不改数据；无新增逐消息/逐 turn 查询（历史页有工具轮次时 B/T 都是 1+1 条）。

### 7.4 小规模回归（B/T 交替，每格 n=40，19 个格点）

18/19 格点为负（更快）：board 50 卡 6 种操作 −16.0% ~ −28.6%，API 50 卡 6 种操作 −15.2% ~ −18.6%，
history 1,000 条四个页位置 −9.3% ~ −19.7%，records 100 条 −76.0%；唯一正增长是
`previews.20x400` 0.252 → 0.281 ms（+0.029 ms，见 §6）。

> **口径标注**：上表 19 个格点来自首次全矩阵的旧口径（含 §6.1 的预览统计偏差、3 轮预热）。收尾复测只重测了
> 预览 5 档（B/T 各 2 次 × 40 样本、n=80、纯计时、CPU 稳态预热，§11.3）：`20×400` 0.198 → 0.254 ms（+0.056 ms，
> +28.3%）与 `20×4,000` 0.475 → 0.565 ms（+0.090 ms，+18.9%）为退化，`20×40,000`、`100×4,000`、`100×40,000` 更快；
> 其余 16 个非预览格点未重跑，沿用旧数据。

### 7.5 实现层自测（Agent 自建探针，口径与 D 不同，仅作佐证）

- A：500 卡 1000 次、1000 卡 2000 次卡片签名；混合板（120 卡/12 组/20 连接）−34%；混合板（1000 卡/200 组/
  520 连接）保存 517 → 112 ms、pending 400 → 29 ms、`selectable_cards` 804 → 3。
- B：4 片段 50,000 条库 296.10 → 1.44 ms（−99.5%）；15,000 条全量遍历 + 55,000 条抽样逐页与旧实现相同。
- C：10,000 条累计执行 decorate 2,122 → 0.83 ms、读回行 10,048 → 49；预览 100×40,000 传输 −98.8%、
  峰值 −96%；小页面 +0.02~0.3 ms 的固定成本（与 E 独立测量方向一致）。
- 这些数字的 fixture（片段数、卡片正文长度等）与 D 的官方矩阵不同，故不与 §3–§6 混用。

## 8. 验收目标对照

| 优化项 | 目标 | 实测（T，中位） | 结论 |
|---|---|---|---|
| 500 卡单次保存 `_card_signature` | 约 4,500 → 约 1,000 | 4500 → **1000** | 达标 |
| 1,000 卡单次保存 `_card_signature` | 约 9,000 → 约 2,000 | 9000 → **2000** | 达标 |
| 500 卡保存耗时 | 争取 −30% 以上 | −34.6% ~ −44.7%（各操作） | 达标 |
| 1,000 卡保存耗时 | 争取 −30% 以上 | −31.1% ~ −47.1%（各操作） | 达标（move 最接近下限 −31.1%） |
| 保存后未提交重算不重读整板 | 正常路径不重复读取 | `load_board` 1 → **0**；pending 重算 −49.7%（1000 卡） | 达标 |
| 10,000 条历史消息 | 争取 −40% 以上 | 最新页 −56.1%（P95 −60.9%）；最早页 −84.5% | 达标 |
| 50,000 条历史消息 | 争取 −50% 以上 | 最新页 −55.2%（P95 −57.5%）；最早页 −81.8% | 达标（按每片段 10 条构造；少量长片段时更高） |
| 执行记录加载 | 大幅减少无关历史读取 | 10k 累计：行 19,375 → 5、耗时 3243.9 → 1.15 ms | 达标 |
| 工具预览不返回完整长输出 | 正常预览不返回全文 | 100×40,000：连接级传输 4,006,400 → 46,400 字符（`output` 全文 4,000,000 → 0；`preview` 0 → 40,000）；收尾复测 n=80 | 达标 |
| 工具预览内存 | 大规模明显下降 | 100×40,000：8,350,741 → 204,490 B（−97.6%）；20×40,000：1,896,629 → 44,746 B（−97.6%）；收尾复测 n=80 | 达标 |
| 工具预览耗时 | 争取明显下降 | 收尾纯计时（n=80）：100×40,000 61.485 → 23.770 ms（−61.3%，P95 −65.8%）；20×40,000 13.255 → 4.585 ms（−65.4%）；100×4,000 3.662 → 3.024 ms（−17.4%） | 达标（小页面 20×400/20×4,000 有固定成本退化，见下） |
| 小规模数据 | 无明显可重复退化 | 预览 `20×400` 0.198 → 0.254 ms（+0.056 ms，+28.3%）、`20×4,000` 0.475 → 0.565 ms（+0.090 ms，+18.9%）；其余 16 项小规模格点（board 50 卡、history 1,000 条、records 100 条）更快 | 基本达标（如实记录 2 项固定成本） |
| 业务结果 | 与原行为完全一致 | 差分仅 5 条预期改进；探针/验收/既有回归全绿；收尾复测 5 档 digest B=T、边界组 8 项检查全过 | 达标 |

## 9. 未做 / 未验证 / 风险

- P95 在 n=10/20 时接近最大值，不能当尾延迟估计；整机同机测量，B/T 未做跨机或不同负载的对照。
- **预览计时的口径更正**：§6.1 首次全矩阵预览计时含不对称统计成本（B 承担 `_preview` 包装 + UTF-8 编码统计，
  T 不经过 `_preview`；且 `_timed_sql` 在计时区间挂 trace callback），旧 63.9% 已撤回，正式结论用 §11 的收尾复测。
- **本机 CPU 状态影响预览绝对耗时**：短时负载后 CPU 基准循环约 4.1ms → 6.3ms 阶跃（负载归零 5s 后不复原），
  100×40,000 的 B 在爆发态约 38ms、持续态约 60ms，T 约 14 → 24ms。收尾复测按格点做未计时稳态预热，使 B/T 都在
  持续态计时；若只看 3 轮预热的结果，先跑的版本会系统性偏低（见 §11.2 与 `preview-cpu-state.json`）。
- 互动板每个样本是独立克隆库（1–2 条快照）；快照表接近 200 条上限时的写入/淘汰成本未测；真实并发写
  同一板面、多进程竞争未压测（同一连接外层事务已覆盖）。
- 历史/执行记录/预览都是合成数据；真实库的片段分布、raw 形状、附件状态可能不同；`query_adjust` 只是
  探针归因臂，不是生产实现。
- 历史收益受片段数影响（§4.4）；极多片段话题的归并成本仍在。API 级不含 HTTP/JSON 序列化与网络，
  前端渲染、Tauri WebView、真实用户并发未测。
- 工具预览的小页面固定成本已实测（§6）；若要求所有格点严格更快，需要把 `output_chars`/NUL 标记
  在写入时落列（schema 变更），本轮未做。
- 迁移 93 的 `CREATE INDEX` 在启动时同步执行（50k 条 ≈ 87 ms，含补偿重放）；百万级库未测；
  `idx_messages_fragment` 冗余未删。
- 外层事务内版本缓存延后不写：当前仓库没有在同一个外层事务里再次用进程缓存推断版本的路径；
  若将来新增此类路径，需要先读已提交状态。
- 契约外输入（`state=None`、`members` 非可迭代）下 `models` 可见性函数的抛错时点与 B 不同
  （不可达、不可持久化），本轮不改。
- **E 独立复核提出的边界说明（非阻塞、既有语义，本轮不改）**：`complete_operation` 失败后以同一
  `operation_key` 重试时，账本按「已受理」记 `applied` 而非 `replayed`；同一操作只落一次、无重复副作用、
  无数据损坏，属既有账本语义与 B 一致，R1/R2/R3 未改变该行为，不在本轮修复范围。
- 未跑全量 pytest / 前端测试 / 端到端 / 模型评测 / CI（按本轮纪律：只做定向与专项基准）。
- 后续阶段候选（本轮未做）：互动板虚拟化与渲染架构、混合板保存的剩余耗时（1000 卡混合仍 187 ms，
  构成是两遍归一化 + 两轮签名 + 一次 JSON 序列化 + SQLite 写入 + pending 求差）、
  `idx_messages_fragment` 冗余清理、按话题的片段归并上限/物化、工具记录新增 `output_chars`/`has_nul` 列、
  写次共用的 payload 序列化缓存。

## 10. 分工、改动文件与定向验证

### 10.1 子智能体分工（并行，独立 worktree 与分支）

| 角色 | 职责 | 分支 / 提交（集成前） |
|---|---|---|
| Lead | 基线核对、任务协调、集成、复核、文档、推送 | `perf/qio-038-phase2` |
| Agent A | 互动板保存路径、规范化/版本签名复用、缓存时序、未提交重算、可见范围索引 | `perf/qio-038-phase2-a` @ `8a509335`、`3ee6b543` |
| Agent B | 历史消息候选查询、复合索引、迁移 93/94 | `perf/qio-038-phase2-b` @ `4942b861` |
| Agent C | 执行记录读取范围、旧数据精确补读、工具预览 substr/length + NUL 回退 | `perf/qio-038-phase2-c` @ `63669f49`、`e8ccb427` |
| Agent D | 独立基准探针、数据生成、B/T 实测、迁移成本、报告数据 | `perf/qio-038-phase2-d` @ `1b507edf` + 本轮数据 |
| Agent E | 独立正确性审查、70→71 条验收用例、B/T 差分探针、对抗与高风险复核 | `perf/qio-038-phase2-e` @ `5fc5653e`、`309b1d02` |

### 10.2 实际改动文件

- 生产（10）：`backend/src/agent/interactive/{board,board_store,models,submission,records}.py`、
  `backend/src/agent/services/app.py`、`backend/src/agent/storage/{db,migrate,schema,tool_records}.py`。
- 测试（新增 11 + 调整 1）：`backend/tests/test_phase2_{board_save,visibility_index,history_pagination,history_index_migration,execution_records,tool_previews,acceptance_board,acceptance_history,acceptance_records,acceptance_tools}.py`；
  `test_migration_memory_index_fragment.py` 仅把「等于当前最新版本」的 92 换成常量/最新版本（91/92 历史断言未动）。
- 文档与基准：`docs/performance/phase2.md`、`docs/performance/phase2-data/*`、
  `docs/performance/tools/QIO_Phase2_Probe.py`、`QIO_Phase2_Migration_Probe.py`、`docs/performance/tools/README.md`、
  `docs/architecture.md`（§9 补三段读取/版本说明）、`docs/status.md`。

### 10.3 定向验证（全部在集成后的 T 上执行；生产代码与 T 相同）

```powershell
cd <T>\backend
$env:PYTHONIOENCODING='utf-8'
& .venv\Scripts\python.exe -m pytest `
  tests/test_phase2_board_save.py tests/test_phase2_visibility_index.py `
  tests/test_phase2_history_pagination.py tests/test_phase2_history_index_migration.py `
  tests/test_phase2_execution_records.py tests/test_phase2_tool_previews.py `
  tests/test_phase2_acceptance_board.py tests/test_phase2_acceptance_history.py `
  tests/test_phase2_acceptance_records.py tests/test_phase2_acceptance_tools.py `
  tests/test_interactive_board.py tests/test_interactive_submission.py tests/test_interactive_integration.py `
  tests/test_interactive_materials.py tests/test_interactive_migration_integration.py `
  tests/test_p2_d_participation_endpoints_display_version.py tests/test_p3_b_service.py tests/test_p3_b_tools.py `
  tests/test_session_pagination.py tests/test_r2b_intent_records.py `
  tests/test_tool_records.py tests/test_tool_record_api.py tests/test_tool_record_wiring.py `
  tests/test_tool_record_retention.py tests/test_tool_record_redaction.py `
  tests/test_migration_memory_index_fragment.py tests/test_migrations_append_only_verify.py `
  tests/test_attachment_history.py -q --no-header
# Lead 在 T 上：454 passed（0 failed / 0 skipped）
```

- Lead 在 T 上：**454 passed**（28 个文件，0 failed / 0 skipped）；E 在 T 上另跑 71 条验收、236 条
  板面相关、迁移专项 42 条、迁移纪律 32 条，全部通过；Lead 另跑 `python scripts/check_docs.py` 通过。
- E 在 B 上同批验收用例 71/71 通过（证明用例描述的是既有行为，不是 T 的输出快照）。
- 未执行：全量 pytest、前端测试、端到端、模型评测、完整 CI；未手动触发 GitHub Actions。
- 推送的最终 HEAD 提交带 `[skip ci]`；未改 `.github/workflows/`。

### 10.4 复跑入口

- 基准：`docs/performance/tools/QIO_Phase2_Probe.py`（§2.3）；数据说明见 `docs/performance/phase2-data/README.md`。
  收尾复测（§11）的预览/组合页复跑命令与证据目录见 `docs/performance/phase2-data/closeout/README.md`。
- 迁移成本：`docs/performance/tools/QIO_Phase2_Migration_Probe.py`。
- 定向用例：§10.3 命令；专项用例命名 `test_phase2_*`。

### 10.5 收尾阶段的改动（R1–R4）与验证

- 生产：`backend/src/agent/interactive/{board,board_store,board_tools,submission,records}.py`（R1 历史页执行记录补全、
  R2 工具编辑期版本缓存隔离、R3 未提交改动条件写入 / pending 竞态）；`backend/src/agent/storage/tool_records.py`
  在收尾阶段**未再改动**（预览实现与首次全矩阵 T 相同）。
- 探针（R4）：`docs/performance/tools/QIO_Phase2_Probe.py` 两笔 `fix(perf)`：① 分离工具预览正式计时与传输统计；
  ② 清理历史/组合场景的预览计时残留（`_measure_history_size` 的 `previews_ms` 与组合页各步改用
  `measure_production_call`，SQL 次数移到独立轮）。收尾数据与报告在 `docs/performance/phase2-data/closeout/`。
- 收尾复测定向验证（D 执行）：`tests/test_phase2_tool_previews.py` + `tests/test_phase2_acceptance_tools.py`
  29 passed（5.14s，探针第二次修正后）；预览 5 档 digest B=T、边界组全过（§11）。本轮未跑全量/CI。

### 10.6 收尾验证（Lead / 各 Agent 在最终 T 上的记录）

- 待 Lead 在最终 T（`91f04d00` 及之后）记录：定向回归与 `check_docs.py` 结果，见 `docs/status.md`；
  本表不预填未执行的结果。

## 11. 收尾复测：工具输出预览的纯计时与独立统计（2026-12-15）

> 本节是 R4 收尾复测的正式结论。针对独立验收指出的「首次全矩阵预览计时含不对称统计成本」，
> 探针把**正式计时与统计完全分离**后重新采集了 B/T 对照。数据在
 > [`phase2-data/closeout/`](phase2-data/closeout/README.md)（7 个 JSON + README）；
> 原始逐格运行、runlog、偏差复现与诊断输出在 `D:\qio-dev\_qio038-closeout2\D\`。

### 11.1 旧脚本为什么产生偏差（63.9% 撤回）

修复前的 `run_previews_case()`（探针 `14667531` 版本）在正式计时区间内做了两件不是生产的事：

1. 把 `wrapped_preview` 装到 `tool_records._preview`：对每条 row 执行 `output = str(row.get("output") or "")`、
   `len(output)` 与 `len(output.encode("utf-8"))`，再调用原 `_preview`；
2. 用 `_timed_sql` 计时，它在开始前 `conn.set_trace_callback(queries.append)`、结束后清掉。

B 的预览路径经过 `_preview(row)`，所以计时区间替 B 承担了 100 条 × 40,000 字 = **4,000,000 字符 /
11,999,000 字节**的 UTF-8 编码；T 的预览路径走 `_preview_from_row()`，不经过 `_preview`，同一包装
从不触发，统计值恒为 0——这就是旧 `phase2-T.json` 里 `db_to_python_chars/bytes = 0` 的假象。
两侧计时区间内容不对称，**旧表的 B 66.197 ms / T 23.911 ms 与 63.9% 不再作为正式生产代码收益结论**，
仅作为历史记录保留在 §6.1。

偏差量级（`closeout/preview-bias-repro.json`：100×40,000，同进程三臂轮换、5s 未计时稳态预热，同一主机；
`old_style` 复刻旧计时口径，`clean_with_trace` 只保留 trace callback，`clean` 为修复后口径）。每臂原始 33 条 =
3 条预热（`warmup_samples_ms`，不计入统计）+ 30 条正式（`samples_ms`，**n=30**），下表及 JSON 的统计量均在正式
30 条上按 nearest-rank 重算；预热 3 条保留在 JSON 中，未删除：

| 版本 | `old_style`（旧口径） | `clean_with_trace` | `clean`（新口径） | old − clean | 纯 UTF-8 编码成本（n=30） | 旧包装统计 chars |
|---|---:|---:|---:|---:|---:|---:|
| B | 65.186 ms | 59.749 ms | 59.300 ms | +5.886 ms（约 +9.9%） | 5.171 ms | 4,000,000 |
| T | 23.927 ms | 23.706 ms | 24.682 ms | −0.755 ms（噪声内） | 5.029 ms | 0 |

- 偏差主要来自 B 的包装 + 编码统计（+5.9 ms 量级，约 +9.9%）；`set_trace_callback` 单独成本在本机落在噪声内
  （B 59.749 vs 59.300、T 23.706 vs 24.682），但它同样不该出现在正式计时区间，已一并移出。
- 口径备注：上一版 JSON 把 3 条预热也计入了统计（n=33：B old 64.921 / clean 59.529、T old 23.905 / clean 24.627）；
  2026-12-15 复核后改为「预热 3 条保留、统计只用正式 30 条」，绝对值有约 0.1–0.4 ms 的微调，结论方向与量级不变。
- 独立验收在另一环境给出的数字（B 无包装 26.154 ms / 带包装 35.428 ms；S 无包装 22.617 ms / 带包装 21.548 ms）
  方向一致（B 多付编码成本、S/T 不经过 `_preview`），但**跨环境绝对耗时不可直接对比**：B 的耗时在本机
  爆发态/持续态之间就有约 38 → 60 ms 的 1.6× 波动（§11.2），验收环境的 T 22.6 ms 与本轮 T 23.8 ms 接近、
  B 却只有 26 ms。本报告只采用同机交替采集的数据，不替换为验收环境数字，也不把旧数字当结论。

### 11.2 采集条件、交替与 CPU 稳态预热（如实记录）

| 项 | 值 |
|---|---|
| 时间（UTC） | 2026-12-15 03:55:21 ~ 04:08:37（预览矩阵）；组合页 04:12:17 ~ 04:13:06 |
| 机器 | Windows-10-10.0.26200-SP0；Intel(R) Core(TM) Ultra 9 285H（16 逻辑核）；31.5 GiB |
| Python / SQLite | 3.11.16（MSC v.1944 64 bit AMD64）/ 3.53.1（模块 2.6.0） |
| B | `064055085da229652839294975a14470ebe45408` |
| T | `91f04d0023d16474e788d68db420c78fad708dbf`（§11 采集时 `perf/qio-038-phase2-closeout-t` 的 HEAD；其 `backend/src` 与生产代码提交 `fa9a1163` 逐字节相同） |
| 探针 | `QIO_Phase2_Probe.py`，SHA-256 `cdd80742…6dfbf`（D 分支 `06077bda`，与 T 中文件逐字节相同） |
| 生产代码证明 | `git -C T diff 14667531..fa9a1163 -- backend/src/agent/storage/tool_records.py` 为空；S、首次全矩阵 T 与收尾 T 的 `tool_records.py` 逐字节相同（blob `7496db81…`） |

- **交替运行**：`B1 → T1 → B2 → T2` 进程级交替；每个格点单独进程、独立临时库（真实 SQLite 文件 + WAL）；
  同一探针脚本、参数与固定合成数据；每次运行记录仓库 SHA、命令、运行前后主机负载（`merge.per_run`）。
- **样本**：每格点每次运行 40 个正式样本，每版本 2 次运行，合并 **n = 80 / 格点**（5 档全部 n=80）；
  传输 3 个独立轮、内存 2 轮、SQL 1 轮、详情 5 轮；预热轮不计入样本。合并口径：两次运行的
  `samples_ms` 原样拼接（不剔除、不截尾、不加权），在合并样本上算 median / P95（nearest-rank）/ min / max / mean。
- **CPU 稳态（关键）**：本机在短时负载后会出现约 2.5 秒的 CPU 状态阶跃——基准循环
  `sum((i*i) % 97 for i in range(120000))` 从约 4.1 ms 跳到约 6.3 ms，负载归零 5 秒后仍不复原；固定核心测试
  显示不同核心频率档不同（约 4.3–4.9 → 6.5–7.9 ms，个别核心 13 → 25 ms），不是单核迁移能消除的。生产路径上
  同一进程连续 123 轮 100×40,000：B 前 20 样本中位 38.707 ms → 后 20 样本 59.819 ms；T 14.085 → 16.165 ms
  （`closeout/preview-cpu-state.json`）。
- 因此本轮按格点做了**未计时稳态预热**（调用次数：20×400=35,000、20×4,000=14,000、20×40,000=1,200、
  100×4,000=2,000、100×40,000=300），把 CPU 带入持续态后再开始正式计时，B 与 T 使用同一预热长度；
  5 秒未计时预热复核：B 61.156 / 61.841 ms、T 23.590 / 23.287 ms（`preview-cpu-state.json` 的 `settle_5s_check`）。
  这对应「长期运行中的稳定状态」，也与旧全矩阵把 previews 放在 board/history/records 之后运行的状态同口径。
- **若不这样做**：按旧参数只预热 3 轮时，先跑的 B 落在爆发态（约 38–40 ms）、后跑的 T 落在持续态（约 23–24 ms），
  B/T 差距会被压缩成约 1.6×，顺序偏差比旧脚本的统计偏差更大。诊断用的 3 轮预热 pilot（B 100×40,000 中位
  47.2 / 67.1 ms、T 15.5 / 23.7 ms）保留在证据目录 `clean-B/S-*.json`、`clean2-*.json`、`pilot-lowload-*.json`，
  **不作为结论**。
- **负载与离群**：采集窗口内主机负载 2%–31%（每格点前后记录）；B 与 T 在交替顺序下都覆盖了低/中负载。
  全部样本按预注册规则保留、未剔除：T 20×40,000 有 1 个 9.472 ms 高值样本（该档中位 4.585 ms，其余 79 个
  3.700–6.543 ms），它使该档 P95 为 5.410 ms。

每次运行的中位数（按 `B1,T1,B2,T2`；负载为运行前/后 %）：

| 格点 | B1 n / 中位 / P95 ms | T1 n / 中位 / P95 ms | B2 n / 中位 / P95 ms | T2 n / 中位 / P95 ms |
|---|---|---|---|---|
| 20×400 | 40 / 0.194 / 0.292（4/4） | 40 / 0.246 / 0.377（4/22） | 40 / 0.202 / 0.309（9/20） | 40 / 0.258 / 0.354（14/3） |
| 20×4,000 | 40 / 0.479 / 0.579（3/13） | 40 / 0.558 / 0.722（20/22） | 40 / 0.474 / 0.589（14/9） | 40 / 0.591 / 0.756（3/3） |
| 20×40,000 | 40 / 12.786 / 14.397（23/17） | 40 / 4.591 / 5.103（20/2） | 40 / 13.457 / 15.673（9/3） | 40 / 4.582 / 5.410（4/5） |
| 100×4,000 | 40 / 3.662 / 4.231（31/3） | 40 / 3.017 / 3.345（17/3） | 40 / 3.649 / 4.112（2/3） | 40 / 3.027 / 3.453（6/29） |
| 100×40,000 | 40 / 68.006 / 77.366（3/2） | 40 / 23.468 / 25.183（2/2） | 40 / 59.724 / 67.209（2/23） | 40 / 24.028 / 26.489（9/10） |

### 11.3 纯计时结果（正式结论，n=80/档，计时区间零非生产统计）

| 规模（轮次 × 字符） | B 中位 / P95 ms | T 中位 / P95 ms | 中位降幅 | P95 降幅 |
|---|---:|---:|---:|---:|
| 20 × 400 | 0.198 / 0.306 | 0.254 / 0.355 | −28.3%（退化 +0.056 ms） | −16.0%（退化 +0.049 ms） |
| 20 × 4,000 | 0.475 / 0.589 | 0.565 / 0.735 | −18.9%（退化 +0.090 ms） | −24.8%（退化 +0.146 ms） |
| 20 × 40,000 | 13.255 / 15.290 | 4.585 / 5.410 | **65.4%** | 64.6% |
| 100 × 4,000 | 3.662 / 4.162 | 3.024 / 3.405 | 17.4% | 18.2% |
| 100 × 40,000 | 61.485 / 75.994 | 23.770 / 25.983 | **61.3%** | 65.8% |

（降幅 = (B − T) / B × 100；正值 = T 更快，负值 = T 更慢。B 各档 min–max：0.106–0.330 / 0.452–0.806 /
10.965–18.491 / 2.268–6.840 / 52.729–79.824 ms；T：0.129–0.415 / 0.276–1.120 / 3.700–9.472 / 1.887–4.324 /
18.515–26.925 ms。逐轮样本见 `closeout/preview-B-clean.json`、`preview-T-clean.json` 的 `cases.*.samples_ms`。）

- **正式结论**：100×40,000 中位 **61.485 → 23.770 ms（−61.3%）**，P95 **75.994 → 25.983 ms（−65.8%）**；
  20×40,000 −65.4%；100×4,000 −17.4%。旧 63.9% 撤回，改用本表。
- **如实记录的退化**：`20×400`（+0.056 ms，+28.3%）与 `20×4,000`（+0.090 ms，+18.9%）两个小页面格点变慢。
  原因与 §6 相同：T 在数据库侧对每条输出做 `length()` + `instr(CAST(output AS BLOB), X'00')` 扫描与 `substr` 复制，
  而 B 在 Python 里 `len()` 是 O(1)（代价是先把全文搬进来）。小页面总耗时 < 1 ms，绝对量 < 0.1 ms/页；
  **不为此改生产代码/加字段/改保存策略**（写入时落 `output_chars`/`has_nul` 列是后续阶段候选）。
- 历史页（同一次采集，真实 `session_messages_page()`，生产路径内部也调用预览）：20×400 1.175 → 1.145 ms；
  20×4,000 1.485 → 1.559 ms；20×40,000 13.963 → 5.527 ms（−60.4%）；100×4,000 4.733 → 4.053 ms（−14.4%）；
  100×40,000 61.509 → 24.866 ms（−59.6%）。

### 11.4 传输量（连接级独立证据：覆盖 `output`/`preview`/`output_chars`/`has_nul`）

| 规模 | B 传输 字符 / 字节 | T 传输 字符 / 字节 | 字符降幅 | 字节降幅 | B 全文读取 | T 全文读取 | 峰值内存 B → T |
|---|---:|---:|---:|---:|---|---|---|
| 20 × 400 | 9,280 / 25,080 | 9,280 / 25,080 | 0.0% | 0.0% | 1 次（8,000 字） | 0 次（0 字） | 43,840 → 44,746 B |
| 20 × 4,000 | 81,280 / 241,080 | 9,280 / 25,080 | 88.6% | 89.6% | 1 次（80,000 字） | 0 次（0 字） | 205,140 → 44,746 B |
| 20 × 40,000 | 801,280 / 2,401,080 | 9,280 / 25,080 | 98.8% | 99.0% | 1 次（800,000 字） | 0 次（0 字） | 1,896,629 → 44,746 B |
| 100 × 4,000 | 406,400 / 1,205,400 | 46,400 / 125,400 | 88.6% | 89.6% | 1 次（400,000 字） | 0 次（0 字） | 1,009,076 → 204,362 B |
| 100 × 40,000 | 4,006,400 / 12,005,400 | 46,400 / 125,400 | 98.8% | 99.0% | 1 次（4,000,000 字） | 0 次（0 字） | 8,350,741 → 204,490 B |

- 口径：`chars_to_python` / `bytes_to_python` 是 SQLite 通过 `execute/fetch*` 实际交给 Python 的**全部字符串**
  （含 `id`/`turn_id`/工具名/时间等固定列），由包装连接统计（`measure_transfer`），不依赖任何一版的派生函数。
  B 100×40,000 = 4,006,400 字符 = `output` 全文 4,000,000 + 固定列 6,400；T 46,400 = `preview` 40,000 + 固定列 6,400。
  字节数同理：B 12,005,400 B（其中 `output` 11,999,000 B）→ T 125,400 B（其中 `preview` 119,000 B）。
- `full_output_read_calls`：投影含 `output` 全文列的查询次数。B 每档 1 次（主查询直接 `SELECT ... output ...`）；
  T 每档 0 次（主查询只有 `substr(output,1,?)` / `length(output)` / `instr(CAST(output AS BLOB), X'00')`）。
- 返回对象大小两版本相同：100×40,000 的 `preview` 合计 40,000 字符 / 119,000 字节、`output_chars` 合计 4,000,000、
  JSON 化结果 80,080 字符 / 159,080 字节——T 只是不再把全文搬进 Python，返回给前端的内容不变。
- 峰值内存（tracemalloc 独立轮）：100×40,000 8,350,741 → 204,490 B（−97.6%）；20×40,000 1,896,629 → 44,746 B；
  20×4,000 205,140 → 44,746 B；20×400 43,840 → 44,746 B（+2.1%，固定成本）。
- 边界组（`closeout/preview-transfer.json` 的 `edges`）：8 条记录（normal / truncated 2,000 字 / chinese_emoji /
  combining / 嵌入 U+0000 / failed / missing / retention）。B：1 条 SQL、8 行、`output` 全文 4,000 字符、总 4,569 字符 /
  10,807 字节；T：2 条 SQL（主查询 + 对含 NUL 的 1 行做 1 次批量回退）、9 行、`output` 全文仅 500 字符（该行）、
  总 2,678 字符 / 5,266 字节。T 的 `full_output_read_calls=1` 只出现在这个含 NUL 的边界场景，与「一次批量回退」
  的设计一致，不随行数增长。
- 旧 `phase2-T-preview-transfer.json`（`preview_bytes=119,000`、仅 100×40,000）与旧 `phase2-T.json` 的 0 值
  由本文件取代，保留为历史记录。

### 11.5 正确性、SQL 与组合页

- **正确性（计时之外）**：5 档 `preview_digest` B = T（`digest_same=true`），且每版本逐轮一致（`digest_stable=true`）；
  每档核对：19 个字段及顺序一致（`fields_ok`）、顺序（`order_ok`）、`preview` 与库内 `substr(output,1,400)` 一致、
  `output_chars` 与库内 `length(output)` 一致、`preview` 长度 = min(400, output_chars)、`get_record` 详情返回完整
  output（100×40,000 的 40,000 字，`detail_output_complete=true`）——两版本 `checks.all_ok=true`。
- **边界组**：8 条记录全部通过（`edges.checks.all_ok=true`）：中文、Emoji、组合字符（`e\u0301a\u0308o\u0308`）、
  嵌入 U+0000（`nul_output_chars=500`、`nul_preview_len=400`）、截断标记、failed / missing / retention、详情完整、
  重复读取摘要稳定；prune 清理 6 条、清理后 8 条全部 `output_missing`；两版本 `previews_digest` 相同（`957cd290…`）。
  21 项布尔检查（含跨运行 `all_checks_ok_all_runs` / `digests_stable_across_runs` / `detail_checks_stable_across_runs`）全为 true；
  `detail_output_complete` 对每个边界记录都成立（`edges.detail_checks` 逐条 output 完整、`output_chars` 与 `preview` 一致）。
- **SQL**：5 档预览两版本均 1 条 `SELECT`（独立计数轮）；含 NUL 时 T 为 2 条（1 次批量回退），B 为 1 条。
- **组合页**（§4.5 的修正；`closeout/preview-composite.json`，B/T 各 2 次 × 40 样本、150 轮未计时预热、交替）：
  总时延 **69.883 → 44.773 ms（−35.9%）**；分解：`session_messages_page` 18.648 → 9.085（−51.3%）、
  `previews_for_turns` **14.677 → 6.005（−59.1%）**、`attachments.payloads_for_messages` 27.642 → 27.193、
  `decorate_messages` 7.914 → 1.276、`message_media_facts` 0.792 → 0.837、TurnJournal 0.149 → 0.149；
  峰值内存 2,617,518 → 1,664,651 B（−36.4%）；组合页 digest B=T；SQL 次数在独立轮（`previews` 两版本均 1 条
  `SELECT`；`method` 两版本各 2 条查询，T 为 `WITH` + `SELECT`）。
  旧的 `previews_for_turns 15.508 → 5.728` 来自历史场景的 `_timed_sql`（计时区间挂 trace callback），不再作为
  正式数字；旧全矩阵的 `history.arms.implementation.*.previews_ms` 也已由 `measure_production_call` 重测路径
  （历史场景各页位置 `previews_ms` 为 0.015–0.021 ms、各 1 条 `SELECT`）。

### 11.6 数字一致性核对

- 本节所有 B/T 数字均来自 `phase2-data/closeout/` 的 JSON：计时来自 `preview-compare-clean.json` 的 `cases`，
  传输/内存来自同文件 `cases.*.transfer` 与 `preview-transfer.json`，组合页来自 `preview-composite.json`，
  偏差复现来自 `preview-bias-repro.json`，CPU 稳态来自 `preview-cpu-state.json`；表格由 `render_closeout_tables.py`
  从 JSON 直接渲染，未手工改数；生成/核对脚本在证据目录 `D:\qio-dev\_qio038-closeout2\D\`
  （`make_closeout_data.py`、`render_closeout_tables.py`、`show_closeout_summary.py`、`check_no_secrets.py`）。
- 摘要、§6.1 的更正提示、§4.5 的更正提示、§8 验收表与本节使用同一组数字：
  100×40,000 61.485 → 23.770 ms（−61.3%，P95 75.994 → 25.983，−65.8%）；20×40,000 13.255 → 4.585（−65.4%）；
  100×4,000 3.662 → 3.024（−17.4%）；20×400 0.198 → 0.254（退化 +0.056 ms）；20×4,000 0.475 → 0.565（退化 +0.090 ms）；
  传输 4,006,400 → 46,400 字符（−98.8%）、12,005,400 → 125,400 字节（−99.0%）；峰值内存 8,350,741 → 204,490 B（−97.6%）；
  组合页 69.883 → 44.773 ms（−35.9%）、previews 分项 14.677 → 6.005（−59.1%）。
- 旧数字只出现在「旧口径/历史记录」语境：§6.1 表（66.197 / 23.911 / 63.9%）、§4.5 表（72.381 / 43.729 与 15.508 / 5.728）、
  §7.4 小规模回归（20×400 预览 0.252 → 0.281 ms，+0.029 ms）与 §8 的旧行；均明确标注「旧口径」或「历史」。
- 数据文件扫描：无密钥、无用户数据（`check_no_secrets.py` 三类模式 0 命中）；固定合成数据只有 `tr*`/`pt*`/`edge*` 等探针 id。

### 11.7 复跑入口

```powershell
# 单个格点单次运行（--repo-root 指向被测 worktree；--preview-warmups 为该格点的未计时稳态预热次数）
$env:PYTHONIOENCODING='utf-8'
& backend\.venv\Scripts\python.exe <probe> --repo-root <B|T> --scenario previews `
  --preview-sizes 100x40000 --preview-warmups 300 --preview-repeats-small 40 --preview-repeats-large 40 `
  --preview-transfer-rounds 3 --memory-repeats 2 --label <B|T> --json-out <out>.json
# 5 档完整矩阵：按 B1,T1,B2,T2 交替；预热表 20x400=35000,20x4000=14000,20x40000=1200,100x4000=2000,100x40000=300
#   采集脚本与 runlog：D:\qio-dev\_qio038-closeout2\D\run_bt_settled_slot.ps1 / bt-settled\bt-runlog.json
# 组合页：D:\qio-dev\_qio038-closeout2\D\measure_composite_clean.py（--warmups 150 --repeats 40）
```

### 11.8 本节结论

1. 旧 63.9%（66.197 → 23.911 ms）含不对称统计成本，**撤回**；保留在 §6.1 并标注偏差。
2. 纯计时正式结论：100×40,000 中位 61.485 → 23.770 ms（−61.3%，P95 −65.8%）；20×40,000 −65.4%；100×4,000 −17.4%。
3. 小页面固定成本如实记录：20×400 +0.056 ms、20×4,000 +0.090 ms（与 T 的 `length()` + NUL 扫描相关，本轮不通过改 schema 规避）。
4. 独立证据：连接级传输 4,006,400 → 46,400 字符 / 12,005,400 → 125,400 字节；全文读取 B 1 次/档 → T 0 次/档
   （含 NUL 边界组 T 1 次批量回退）；峰值内存 8.35 MB → 0.20 MB；5 档 digest B=T、边界组正确性全过。
5. 所有原始逐轮样本、每次运行命令与负载、偏差复现与 CPU 稳态诊断均保留在证据目录与 `phase2-data/closeout/`。
