# QIO 第三阶段 B 验收数据目录

状态：本轮最终轻量化验收已于 2026-12-17 完成，**以 [phase3b-final.md](../phase3b-final.md) 与 [final/README.md](final/README.md) 为准**；本目录其余子目录/旧报告为历史证据保留（其中旧 T 和已取消的矩阵不代表本轮最终状态）。本目录仅保存可复现脚本、精简原始数据与验收摘要；不提交大型堆快照、完整录屏、Release 二进制、SQLite 或测试构建。

- baseline/：本轮真实基线 B 940f95fd 的同口径数据；
- optimized/：T 候选 e5c42dc6 与最终 T 6c017024 的同口径数据（标签见摘要）；
- desktop/：真实 Windows Tauri Release + WebView2，单独统计；
- memory/：后台加速与 60 分钟耐久、GC 后复核（本轮未完成，仅 harness）；
- visual/：真实生产前端截图与独立验收；
- scripts/：本轮独立验收脚本（本轮正式入口与旧脚本限制见 [scripts/README-final.md](scripts/README-final.md)）；
- final/：2026-12-17 最终轻量化验收数据（performance B/T、desktop、short memory、environment、build identity、regression、独立复核、6 张截图）。

外部制品与原始大文件位于本地 D:/qio-dev/QIO_Phase3B_Acceptance/raw 等，不跟踪到 Git。本轮最终数量与结论见 docs/performance/phase3b-final.md 与 final/README.md；历史轮次见 docs/performance/phase3b.md。
