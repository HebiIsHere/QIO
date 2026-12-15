# phase2-data

QIO Phase 2 独立性能基准的原始数据。文件由探针 `docs/performance/tools/QIO_Phase2_Probe.py`（及
`QIO_Phase2_Migration_Probe.py`、`--compare`）生成；不包含用户数据库、模型输出或密钥。
逐项解释与结论见 [../phase2.md](../phase2.md)。

| 文件 | 含义 | 生成条件 |
|---|---|---|
| `phase2-B.json` | 基线 B（`06405508…`）全矩阵 | `--scenario all --sizes 50,250,500,1000 --history-sizes 1000,10000,50000 --records-sizes 100,1000,5000,10000 --preview-sizes 20x400,20x4000,20x40000,100x4000,100x40000 --repeats 10 --key-repeats 20 --warmups 2 --memory-repeats 2 --label B` |
| `phase2-B-summary.csv` | B 的扁平汇总（同一次运行） | 探针摘要导出 |
| `phase2-T.json` | 待验收 T（`aa3a6f6c…`）全矩阵**合并文件** | board 段取自 `phase2-T-board2.json` + `phase2-T-board2b.json`；history / records / previews 段取自 `phase2-T-bcd581.json`（见下） |
| `phase2-T-board2.json` / `phase2-T-board2b.json` | T 上两次独立 board-only 轮次（`--scenario board`，同参数） | 交替复测；合并进 `phase2-T.json`（n=40 关键格点、n=20 其余） |
| `phase2-T-bcd581.json` | T 稍早提交 `bcd581ea` 的全矩阵运行 | 与 T 只差 `models.py` 的可见范围索引；history/records/previews 的代码路径不经过它，三段沿用到 `phase2-T.json` |
| `phase2-T-compare.json` / `.csv` | B → T 逐指标对比（157 项）与 digest 差异清单 | `--compare phase2-B.json` 对 `phase2-T.json` |
| `phase2-T-board-fingerprint.json` | board digest 差异的逐类判定（pending / versions / A5 失败保存 / 干净复放） | 全序列复放 + 清空 `_BOARD_VERSIONS` 的干净复放 + 强制快照 INSERT 失败重试 |
| `phase2-T-migration.json` | 迁移 92→94 的旧库升级成本、索引占用、数据摘要 | `QIO_Phase2_Migration_Probe.py`（1k/10k/50k，各 3 次） |
| `phase2-T-preview-transfer.json` | 工具预览的数据库→Python 传输量（100×40,000） | 独立探针：`preview_bytes`、`output_chars_sum`、`full_output_read_calls` |
| `phase2-T-small-regression.json` | 小规模格点的 B/T 交替回归（19 格点，每格 n=40） | 两次交替运行合并 |

字段约定：

- 每个指标：`n`、`median_ms`、`p95_ms`（nearest-rank）、`min_ms`、`max_ms`、`mean_ms`、
  `samples_ms`（逐轮原始值）。
- `pending_refresh_ms`：保存路径里未提交改动重算的分项耗时。
- `counters`：计时轮的低频函数调用次数；热函数不包装，以其汇总函数的次数间接体现。
- `sql`：被测调用期间的 SQL 语句分类；`board_state_reads` / `snapshot_writes` 等为专项计数。
- `consistency`：`seq`、数据库、`pending`、操作效果的一致性布尔值；`consistency_all_ok` 为逐轮汇总。
- `digest` / `signature` / `preview_digest`：输出指纹，用于 B/T 等价性比较。board 的 versions/pending
  摘要差异的判定见 `phase2-T-board-fingerprint.json` 与报告 §7.2。
- `peak_memory`：`tracemalloc` 峰值字节（独立轮次）。
- `db_to_python_chars/bytes`（previews 场景）：B 计数的是传给旧 `_preview(row)` 的 output 长度；T 的预览
  路径不再把全文交给该函数，因此矩阵里为 0 —— T 的真实传输量看 `phase2-T-preview-transfer.json`。
- `environment`、`settings`、`repo`：复跑与对比条件；B/T 必须一致（`--compare` 会检查）。

注意：`hot_counters` 来自单独一次计数轮（会包装热函数），**其耗时不可用于计时**；计时只看
`samples_ms` / `median_ms`。探针在同一进程里复用 `BOARD_ID` 跑多个卡片规模，这会携带进程内版本缓存——
真实板面 seq 单调递增不会出现这种序列；判定见 `phase2-T-board-fingerprint.json`。
