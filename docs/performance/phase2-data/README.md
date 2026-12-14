# phase2-data

QIO Phase 2 独立性能基准的原始数据。文件都是探针 `docs/performance/tools/QIO_Phase2_Probe.py`
生成的 JSON；不包含用户数据库、模型输出或密钥。

| 文件 | 含义 | 生成条件 |
|---|---|---|
| `phase2-B.json` | 基线 B（`064055085da229652839294975a14470ebe45408`）全矩阵 | `--scenario all --sizes 50,250,500,1000 --history-sizes 1000,10000,50000 --records-sizes 100,1000,5000,10000 --preview-sizes 20x400,20x4000,20x40000,100x4000,100x40000 --repeats 10 --key-repeats 20 --warmups 2 --memory-repeats 2 --label B` |
| `phase2-T.json` | 待验收提交 T（待 Lead 提供） | 与 B 完全相同的参数，`--label T --compare phase2-B.json` |

字段约定：

- 每个指标：`n`、`median_ms`、`p95_ms`（nearest-rank）、`min_ms`、`max_ms`、`mean_ms`、
  `samples_ms`（逐轮原始值）。
- `pending_refresh_ms`：保存路径里未提交改动重算的分项耗时。
- `counters`：计时轮的低频函数调用次数；热函数不包装，以其汇总函数的次数间接体现。
- `sql`：被测调用期间的 SQL 语句分类；`board_state_reads` / `snapshot_writes` 等为专项计数。
- `consistency`：`seq`、数据库、`pending`、操作效果的一致性布尔值；`consistency_all_ok` 为逐轮汇总。
- `digest` / `signature` / `preview_digest`：输出指纹，用于 B/T 等价性比较。
- `peak_memory`：`tracemalloc` 峰值字节（独立轮次）。
- `environment`、`settings`、`repo`：复跑与对比条件；B/T 必须一致（`--compare` 会检查）。

注意：`hot_counters` 来自单独一次计数轮（会包装热函数），**其耗时不可用于计时**；计时只看
`samples_ms` / `median_ms`。
