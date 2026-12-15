# closeout：第二阶段收尾复测（工具输出预览，2026-12-15）

本目录是 R4 收尾复测的原始数据与对比结果，回应独立验收对工具输出预览计时口径的质疑：
首次全矩阵（`phase2-B.json` / `phase2-T.json`）里的 `previews` 计时**含不对称统计成本**（B 在计时区间
被包装 `_preview` 并做 UTF-8 编码长度统计；T 的预览路径不经过 `_preview`，同一统计为 0），且
`db_to_python_chars/bytes` 在 T 上为 0（假象）。修正后的探针把正式计时与统计完全分离，本目录是
用修正后脚本重新采集的干净对照；**首次全矩阵的预览计时与 63.9% 不再作为正式生产代码收益结论**。
逐项解释见 [../../phase2.md](../../phase2.md)「收尾复测」。

## 采集条件

| 项 | 值 |
|---|---|
| 采集时间（UTC） | 2026-12-15 03:55:21 ~ 04:08:37（预览矩阵）；组合页在其后同一窗口 |
| OS / CPU / 内存 | Windows-10-10.0.26200-SP0 / Intel(R) Core(TM) Ultra 9 285H（16 逻辑核）/ 31.5 GiB |
| Python / SQLite | 3.11.16（MSC v.1944 64 bit AMD64）/ 3.53.1（Python 模块 2.6.0） |
| B（基线） | `064055085da229652839294975a14470ebe45408`（`qio-p2-cl-baseb`） |
| T（被测） | `91f04d0023d16474e788d68db420c78fad708dbf`（`qio-p2-closeout-t`，`perf/qio-038-phase2-closeout-t`） |
| 探针 | `docs/performance/tools/QIO_Phase2_Probe.py`，SHA-256 `cdd80742ea7d8410b6f322611884facb3d574599b49b7c8b5386f06fec26dfbf`（D 分支 `06077bda`，与 T 中文件逐字节相同） |
| 生产代码证明 | `git -C T diff 14667531..HEAD -- backend/src/agent/storage/tool_records.py` 为空；S 与 T 的 `tool_records.py` 逐字节相同（blob `7496db81…`） |
| 数据生成 | 探针内固定合成数据（固定 id / 时间戳 / 文本，`preview_output()`）；不读写用户库、不调用模型、不联网；无密钥、无用户数据 |

## 采样与合并口径

- **正式计时**：`time.perf_counter_ns()` 只包住生产函数 `tool_records.previews_for_turns(conn, turn_ids)` 调用本身；
  计时区间内**没有** `_preview`/`_preview_from_row` 包装、UTF-8 编码长度统计、结果重新序列化/遍历、tracemalloc、
  SQL trace callback、额外 SQL 统计、摘要或结果正确性校验（见 JSON `sampling.timed_span_excludes`）。
- **独立统计轮**：传输量（连接级包装 `execute/fetch*` 统计实际交给 Python 的行/列数据，覆盖 `output`/`preview`/`output_chars`/`has_nul`，不依赖任何一版的派生函数）、
  SQL 次数（`set_trace_callback` 只在独立轮开启）、tracemalloc 峰值、摘要与正确性校验各自在计时之外完成。
- **运行顺序与方法**：`B1 → T1 → B2 → T2` 进程级交替；每个格点单独进程、每次运行用独立临时库（`clone_db` + 真实 SQLite 文件 + WAL）；
  同一脚本、同一参数、同一数据构造；每次运行记录仓库 SHA、命令、主机负载（Win32_Processor LoadPercentage，运行前后各取中位）。
- **样本量**：每个格点每次运行 40 个正式样本，每版本 2 次运行，合并 **n = 80 / 格点**（5 档全部 n=80）；预热轮不计入样本。
- **合并规则**：把同一版本两次运行的 `samples_ms` **原样拼接**（不剔除、不截尾、不加权），在合并样本上计算
  median / P95（nearest-rank）/ min / max / mean；每次运行的中位数、样本量、负载、命令保留在 `merge.per_run`。
- **CPU 稳态预热（重要）**：本机在短时负载后会从约 4.1ms 的 CPU 基准循环（爆发态）切换到约 6.3ms 的持续态，
  负载归零 5s 后仍不复原（`preview-bias-repro.json` 记录了三臂复现时的 `cpu_ref_ms`：`before ≈ 3.8–4.7` → `after_settle ≈ 6.3–6.7`）。
  若只按旧参数预热 3 轮，先跑的版本会系统性落在爆发态（B 100×40,000 约 38ms）、后跑的落在持续态（约 60ms）。
  因此按格点设置了足够长的**未计时预热轮**（调用次数：20×400=35,000、20×4,000=14,000、20×40,000=1,200、100×4,000=2,000、100×40,000=300），
  使 B 与 T 的正式计时轮都处于同一持续态（与旧报告默认的长期运行状态同口径）；预热轮逐轮丢弃、不进样本。
- **离群值**：全部样本按预注册规则保留、未剔除；T 20×40,000 有 1 个 9.472ms 高值样本（该档中位 4.585ms，
  其余 79 个样本 3.700–6.543ms），它使 T 该档 P95 为 5.410ms。
- **环境/负载**：每次运行前后的主机负载与命令见 `preview-*-clean.json` 的 `merge.per_run`；采集窗口内负载 2%–31%（B/T 交替覆盖）。
  `settings_same` / `environment_same` 均为 true；`--compare` 0 条 digest 差异。

## 文件清单

| 文件 | 内容 |
|---|---|
| `preview-B-clean.json` | B 的干净复测：5 档纯计时（逐轮样本 n=80）、独立统计轮（传输/内存/SQL/摘要/详情）、边界组正确性、`merge.per_run` 运行清单与负载 |
| `preview-T-clean.json` | T 的干净复测，结构同 B |
| `preview-compare-clean.json` | B → T 对比：每档中位/P95 降幅（正值=T 更快，负值=退化）、传输字符/字节降幅、全文读取次数与字符、峰值内存、digest、SQL、正确性、历史页；`edges` 边界组对比；`composite` 组合页对比；`verdicts` 与 `headline` |
| `preview-transfer.json` | 数据库→Python 传输量独立证据（5 档 + 100×40,000 摘要 + 边界组）：连接级 `chars_to_python`/`bytes_to_python`/`full_output_chars_to_python`/`full_output_read_calls`/`preview_chars_to_python`，以及生产返回对象大小 `result` |
| `preview-composite.json` | 组合页 `history.extra.composite`（附件 100 + 执行记录 5 + 工具记录 200 + 媒体事实 20 + 台账 200）B/T 干净复测：总时延、各步分项、SQL、内存、digest；用于替换 `phase2.md` §4.5 里来自旧口径的 `previews_for_turns 15.508→5.728ms` 引用 |
| `preview-bias-repro.json` | 旧口径偏差复现（`100x40000`，同进程三臂轮换、5s 稳态预热）：每臂原始 33 条 = 3 条预热（`warmup_samples_ms`，不计入统计）+ 30 条正式（`samples_ms`，n=30）；`old_style`（包装 `_preview` + `_timed_sql`）vs `clean_with_trace`（仅 trace）vs `clean`（修复后口径），统计量在正式 30 条上按 nearest-rank 重算；含纯 UTF-8 编码成本（n=30）与 `cpu_ref_ms` |
| `preview-cpu-state.json` | CPU 稳态诊断：基准循环连续 12s 的 4.1→6.3ms 阶跃、负载归零 5s 后不复原、固定核心的频率档差异、B/T 生产循环内的台阶（B 38.7→59.8ms、T 14.1→16.2ms）、5s 未计时稳态预热复核 |

## 字段说明

- 计时：`n`、`median_ms`、`p95_ms`（nearest-rank）、`min_ms`、`max_ms`、`mean_ms`、`samples_ms`（逐轮原始值）、`p95_method`。
  `preview-bias-repro.json` 的每个臂另有 `warmup_count` / `warmup_samples_ms`（前 3 条，不计入统计）/ `all_samples_ms`（全部 33 条，保留原始样本）/ `warmup_excluded_from_stats=true`；`samples_ms` 只含正式 30 条。
- `sampling`：`warmups`（该次运行实际预热轮数，未计时）、`repeats`、`timer`、`timed_span_excludes`、`history_page_repeats`、`transfer_rounds`、`sql_count_rounds`、`memory_repeats`、`detail_repeats`。
- `history_page_ms`：真实 `session_messages_page()`（生产路径内部也调用 `previews_for_turns`）单独循环的纯计时，n=80。
- `transfer.db_to_python`：`sql_calls`、`rows_to_python`、`cells_to_python`、`chars_to_python`、`bytes_to_python`、`int_cells_to_python`、
  `full_output_chars_to_python`（投影里 `output` 全文列）、`full_output_bytes_to_python`、`full_output_queries`、`full_output_read_calls`（投影含 `output` 列的查询次数）、
  `full_output_rows`、`preview_chars_to_python`（投影里 `preview` 列）、`preview_bytes_to_python`、`queries`（逐条 SQL 的调用/行/字符统计）。
  `chars_to_python` 含 `id`/`turn_id`/工具名等固定列，因此 B 在 100×40,000 为 4,006,400 字符（其中 `output` 全文 4,000,000，固定列 6,400），T 为 46,400 字符（其中 `preview` 40,000，固定列 6,400）。
- `transfer.result`：生产返回对象大小：`records`、`preview_chars`、`preview_bytes`、`output_chars_sum`、`payload_chars`、`payload_bytes`（JSON 序列化，统计轮内、计时外）。
- `transfer.stable`：独立传输轮重复 3 次结果一致；`transfer_stable_across_runs`：两次运行一致。
- `db_to_python_chars` / `db_to_python_bytes`：兼容旧字段名，现在等于连接级 `chars_to_python`/`bytes_to_python` 的多次统计轮样本（B/T 均非 0）。
- `sql`：独立计数轮的 SQL 分类（5 档两版本均 1 条 `SELECT`）。
- `peak_memory`：tracemalloc 峰值（独立轮次，`samples_bytes` 保留全部采样）。
- `checks`：`record_count_ok`、`fields_ok`（19 字段顺序）、`order_ok`、`preview_matches_db`（preview 与库内 `substr(output,1,400)` 一致）、`output_chars_matches_db`（与库内 `length(output)` 一致）、`preview_len_ok`、`output_chars_non_negative`、`detail_output_complete`（`get_record` 返回完整 output）、`detail_output_chars_ok`、`detail_preview_ok`、`all_ok`。
- `detail`：`get_record`（详情接口）计时（独立 5 轮/次运行，合并 n=10）与完整性校验。
- `edges`：边界组（normal / truncated 2000 字 / chinese_emoji / combining / 嵌入 `U+0000` / failed / missing / retention）预览摘要、详情完整性、重复读取摘要稳定、prune 清理核对（8 条记录、清理 6 条、清理后全部 `output_missing`）。
- `preview_digest`：5 档 B = T（`digest_same=true`），`digest_stable=true`（每次运行逐轮一致）；边界组 `previews_digest` 两版本相同（`957cd290…`）。
- `merge`：`order`、`runs_per_version`、`per_run`（每次运行的槽位、格点、负载、n、中位/P95/min/max、预热、命令）、`samples`/`statistics`/`settle`/`outliers` 口径说明。
- `preview-compare-clean.json`：`reduction_pct = (B − T) / B × 100`，**正值为 T 更快（降幅），负值为 T 更慢（退化）**；`direction` 为 `faster/slower/equal`；`verdicts` 汇总。

## 与旧文件的口径差异（必须注意）

1. **旧 `phase2-B.json` / `phase2-T.json` 的 `previews` 计时**：旧脚本在计时区间内把 `wrapped_preview` 装到 `tool_records._preview`，对每条 row 的 `output` 做 `len()` 与 `utf-8` 编码统计，并用 `_timed_sql`（`set_trace_callback`）计时。B 的预览经过 `_preview(row)`，承担全部 12MB 编码；T 的预览走 `_preview_from_row()`，不经过 `_preview`，统计值恒为 0（`old_style_db_to_python_chars=0`）。旧 63.9% 含此不对称成本，不再作为正式结论；本目录的纯计时为正式结论。
2. **旧 `phase2-T.json` / `phase2-T-preview-transfer.json` 的 `db_to_python_chars/bytes`**：旧计数包装 `_preview` 入参，T 为 0（假象）；旧独立探针只给 100×40,000 一个点的 `preview_bytes=119,000`。本目录改为连接级统计，5 档 B/T 均有非零 `chars_to_python`/`bytes_to_python` 与 `full_output_read_calls`（B 每档 1 次、T 0 次；边界组含 NUL 时 T 为 1 次批量回退）。
3. **旧 `phase2.md` §4.5 组合页的 `previews_for_turns 15.508→5.728ms`**：来自历史场景 `_timed_sql`（计时区间挂 trace callback）。探针已改为 `measure_production_call` 并把 SQL 次数移到独立轮；本目录 `preview-composite.json` 是新的干净数字（B 14.677 → T 6.005ms），§4.5 已替换。
4. **旧报告的预览采样**：预热 2 轮、正式 10/20 轮；本轮每档每次 40 样本、每版本 2 次、合并 n=80，并加入按格点的未计时 CPU 稳态预热（见上）。因此新旧绝对耗时不直接可比（旧数据采集时机器处于不同负载/CPU 状态）。

## 复跑入口

```powershell
# 单个格点单次运行（在 T 的 backend 目录或任意带 QIO 依赖的 venv 下；---repo-root 指向被测 worktree）
$env:PYTHONIOENCODING='utf-8'
& backend\.venv\Scripts\python.exe docs\performance\tools\QIO_Phase2_Probe.py `
  --repo-root <B|T> --scenario previews --preview-sizes 20x400,20x4000,20x40000,100x4000,100x40000 `
  --preview-warmups <按格点的未计时预热> --preview-repeats-small 40 --preview-repeats-large 40 `
  --preview-transfer-rounds 3 --memory-repeats 2 --label <B|T> --json-out <out>.json
# 组合页
#   history.extra.composite 由探针 --scenario history 的 extra 段产出；本轮只跑了该子场景的定向脚本，
#   参数与输出见 preview-composite.json 的 B/T.settings 与 compare.note。
```

证据目录（原始逐格运行 JSON、runlog、transcript、偏差复现脚本与输出、合并/渲染脚本）：
`D:\qio-dev\_qio038-closeout2\D\`（其中 `bt-settled/` 为本目录数据的直接来源）。

## 口径修正记录与边界说明

- **偏差复现的预热拆分（2026-12-15，E 复核）**：`preview-bias-repro.json` 三臂原本各记录 33 条样本（前 3 条是预热轮、
  后 30 条是正式样本），报告曾写作「n=30、预热 3」但统计误用了全部 33 条。现已拆为 `warmup_samples_ms`（3 条，不计入统计）
  与 `samples_ms`（30 条，n=30），`all_samples_ms` 保留全部 33 条原始样本，所有统计量在正式 30 条上按 nearest-rank 重算：
  B old_style 65.186 / clean_with_trace 59.749 / clean 59.300 ms（old−clean +5.886 ms，约 +9.9%）；
  T old_style 23.927 / clean_with_trace 23.706 / clean 24.682 ms（old−clean −0.755 ms，噪声内）；
  纯 UTF-8 编码成本 5.171（B）/ 5.029（T）ms。上一版 n=33 的数字（B 64.921/59.529、T 23.905/24.627）不再使用。
  证据脚本 `repro_old_probe_bias.py` 已同步改为预热样本单独记录，重跑不会再出现混合。
- **E 独立复核的既有语义边界（非本轮范围，未改代码）**：`complete_operation` 失败后以同一 `operation_key` 重试时，
  账本按「已受理」记 `applied` 而非 `replayed`；同一操作只落一次、无重复副作用、无数据损坏，属既有账本语义，
  R1/R2/R3 未改变该行为。详见 `phase2.md` §9。
