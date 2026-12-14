# 第一阶段测量数据（脱敏）

本目录保存 `docs/performance/phase1.md` 中引用的**原始/汇总测量数据**。
所有数据来自本机临时数据库与合成数据（10/100/500/1000 个话题，每话题 5 个已关闭片段），
不使用、不读取真实用户数据库；数据结构固定、ID 确定性生成，可复跑。

| 文件 | 说明 |
|---|---|
| `backend-B.json` | B（`B`）上 `QIO_Phase1_Probe.py` 的完整输出（含 environment、每档 SQL 次数/7 次毫秒样本/digest、edges） |
| `backend-C.json` | C（`C`）上同一探针的完整输出；含 `comparison`（digest 是否相同、SQL/中位前后） |
| `canvas-b-*.csv/json` | 互动板真实浏览器（headless Edge、生产构建）B 版汇总与原始样本（见 verify 输出） |
| `canvas-c-*.csv/json` | 同上，C 版 |
| `questions-b.csv` / `questions-c.csv` | 待答问题 pending GET 计数与稳定耗时（真实 App+Pinia，SSE/HTTP 替身） |
| `e2e/` | 全栈交叉检查（真实后端/前端/Edge + 本机假厂商）的 flow-result、PASS-FAIL、HTTP/事件摘要与两张关键截图 |

## 复跑

见 `docs/performance/tools/` 与 `docs/performance/phase1.md` §8。要点：

1. 用仓库锁文件准备同一个 Python 解释器（`backend/.venv`，Python 3.11.16 / SQLite 3.53.1）。
2. 从仓库外运行探针（不要在真实数据目录、不要读用户库）：
   `powershell
   & <python> docs/performance/tools/QIO_Phase1_Probe.py <worktree-B> --sizes 10 100 500 1000 --repeat 7 > before.json
   & <python> docs/performance/tools/QIO_Phase1_Probe.py <worktree-C> --sizes 10 100 500 1000 --repeat 7 --compare before.json > after.json
   `
   退出码 0 且 `comparison[@].same_output` 全为 true 才说明返回结果一致；耗时仍要看实际分布。
3. 画布与提问的复跑脚本随报告列入 `docs/performance/tools/`；固定窗口 1600×900、DPR=1、Edge headless、
   每场景预热 1 次 + 正式 5 轮，测量期间暂停其它重负载任务。
4. 所有样本保留（不挑最好一轮）；失败/变慢/无变化的结果也保留。
