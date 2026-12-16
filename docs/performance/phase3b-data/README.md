# QIO 第三阶段 B 验收数据目录

状态：最终验收证据已归档（部分项目和安全项见 docs/performance/phase3b.md）。本目录仅保存可复现脚本、精简原始数据与验收摘要；不提交大型堆快照、完整录屏、Release 二进制、SQLite 或测试构建。

- baseline/：本轮真实基线 B 940f95fd 的同口径数据；
- optimized/：T 候选 e5c42dc6 与最终 T 6c017024 的同口径数据（标签见摘要）；
- desktop/：真实 Windows Tauri Release + WebView2，单独统计；
- memory/：后台加速与 60 分钟耐久、GC 后复核（本轮未完成，仅 harness）；
- visual/：真实生产前端截图与独立验收；
- scripts/：本轮独立验收脚本。

外部制品与原始大文件位于本地 D:/qio-dev/QIO_Phase3B_Acceptance，不跟踪到 Git。最终数量与结论见 docs/performance/phase3b.md。

