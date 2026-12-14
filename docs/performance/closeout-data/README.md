# 第一阶段收尾测量数据（脱敏）

本目录是 `docs/performance/closeout-phase1.md` 引用的原始/汇总数据。全部来自本机隔离副本、临时数据库/临时用户目录、
合成板面与本地假厂商；不含真实用户数据、凭据或私有路径。

| 路径 | 内容 |
|---|---|
| `backend-probe-{B,S-vs-B,T-vs-B}.json` | `QIO_Phase1_Probe.py` 原始输出（environment、每档 SQL/7 次样本/digest、edges、comparison） |
| `history-BST.jsonl.gz` | `history.py` 的 9 次独立建库运行（B/S/T 交替 BST/STB/TBS；每版每入口 21 样本；gzip 压缩的原始 JSONL） |
| `history-summary.csv` | 上述数据的每版每入口合并中位数 |
| `questions-{S,T}-resync.log` | 12 个 RESYNC 丢失场景探针（repeat=5）输出 |
| `questions-{S,T}-spec.log` | 随包 spec 的 S（先红）与 T（12 passed）输出 |
| `questions-{S,T}-orig11.log` | 原 11 组待答探针输出 |
| `canvas/{b,t}/` | 画布测量 summary/environment 与压缩后的每轮 raw（四场景，B/T 各 1 预热+5 正式轮；`raw-*.json.gz` 的 `rounds[]` 只含 5 个正式轮，warmup 单独记录） |
| `canvas/{b,t}/raw-s1000x200.json.gz`、`summary-s1000x200.json`、`environment-s1000x200.json` | 1000x200 这**一次运行**的原始产物：无损 gzip 的逐轮 raw、该场景 summary、该次运行 environment。三档的 `raw-s*.json.gz` / `summary-s*.json` / `environment.json` 是另一次运行，未改 |
| `canvas/{b,t}/summary.json` | **派生汇总**：由三档运行（s1000x0/s250x50/s500x100）与 1000x200 单独运行两批结果合并而成，保留三档各自的 `summary`/`profile`/`wallSeconds` 与 `measuredRounds`/`stepsScale`；顶层 `measuredAt` 仍是三档运行时间。单次运行的原始产物以上面的 `summary-s*.json` / `raw-*.json.gz` / `environment*.json` 为准 |
| `canvas/compare.md`、`compare-canvas.csv`、`compare-backend.csv`、`template-counts.csv` | 工具生成的 B/T 汇总对照（四场景）；`compare.md` 用完整 40 位 SHA，canvas 指标带 unit 列。`template-counts.csv` 为空表：本目录未保留 `probe-*.json`，模板计数证据在上一轮独立目录，不据此推断 |
| `canvas/recompute-canvas.md`、`.csv`、`.json` | 只读 `raw-*.json.gz` 的独立复算证据（8 份归档 = b/t × 四场景）：排除 warmup、每场景 5 个有效轮，分别给出 `wallMs` / `roundTaskMs` / `roundScriptMs` 中位数、交互断言与元数据校验；脚本不含硬编码期望值 |
| `canvas/canvas-check.txt` | 随包 `canvas-check.py` 对同一批 8 份 raw 的输出（仅 wallMs/taskMs 两列），用于交叉复核 `recompute-canvas.json` 的 `crossCheck` |
| `canvas/canvas-attempt-s1000x200-B.json` | s1000x200 在 B 上完成 2 轮后中止的**旧尝试**（SHA a3859413、环境同正式 B，但 n=2 且无 T）；已被本轮正式 5 轮取代，不参与中位数、不作对照结论 |
| `canvas/{b,t}/*.png` | s500x100 首屏与框选后截图 |
| `e2e-T/` | T 上真实全栈 e2e：PASS-FAIL.md、flow-result.json.gz、run.log、2 张关键截图 |
| `e2e-S-PASS-FAIL.md`、`e2e-S-flow-result.json.gz` | S 上同一驱动 32/32 的对照证据 |
| `tools-safety-15.json` | 测量工具对 15 个工作区危险场景的安全验证结果 |

## 关键环境

Windows 10.0.26200 x64 / Intel Core Ultra 9 285H / 31.5GB；Python 3.11.16（repo venv）与 3.12.10（P1-2 复现）；
SQLite 3.53.1；Node v24.11.1；Edge 159.0.4402.55（headless=new，DPR=1，1600×900）；测量期间串行、无其它重负载。

## 复跑

见 `docs/performance/tools/README.md` 与收尾报告 §9；所有命令可逐条复制执行。原始采样保留全部轮次，未挑选最好一轮。
`canvas/{b,t}/environment-s1000x200.json` 里的本机绝对路径与主机名替换为 `<workspace>` / `<redacted>` 占位符（脱敏）；测量数值、开关、版本与 git SHA 原样保留。历史 `environment.json` 未改动。
复算与比较的当前口径：`wallMs` = 整轮实际经过时间，`roundTaskMs` = 浏览器任务执行时间（**不是墙钟**），
`roundScriptMs` = 浏览器脚本执行时间；降幅按 `(B−T)/B` 从未舍入中位数计算。
> 大文件用 gzip 保留原始内容（`.jsonl.gz`/`.json.gz`），解压后即为原始 JSON；截图为关键前后对照，未保留全部截图。
