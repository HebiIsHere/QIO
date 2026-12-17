# 第三阶段 B 最终轻量化验收数据（2026-12-17）

本目录保存本轮最终、可复核的精简证据；历史报告和旧候选不覆盖。完整大日志、数据库、临时二进制和原始大文件保留在本地 D:/qio-dev/QIO_Phase3B_Closeout/raw/，不提交 Git。

| 文件 | 内容 |
|---|---|
| [performance-summary.json](performance-summary.json) | 18 个正式样本的 B/T 中位数、n=3、改善%、资源中位数；含校准后的 comparison、原始样本索引和 finalConclusion |
| [performance-B.json](performance-B.json) / [performance-T.json](performance-T.json) | 各版本 12 个样本（1预热+3正式/场景）的完整有效原始数据与 identity |
| [desktop-summary.json](desktop-summary.json) | W1/W2 真实 Windows Tauri Release + WebView2 验收步骤、断言、资源快照、PID 清理与截图元数据 |
| [short-memory-summary.json](short-memory-summary.json) / [short-memory-operations.json](short-memory-operations.json) | 180s 检查摘要与 113 个操作逐项记录（低倍拖动含完整 before/after/expected/actual/success） |
| [environment.json](environment.json) | OS/CPU/内存/Edge/WebView2/Node/Python/视口 |
| [build-identity.json](build-identity.json) | B/S/T 身份、dist 树哈希、exe/sidecar、数据集摘要、harness 哈希、截图哈希 |
| [regression-summary.json](regression-summary.json) | 三历史文件、新 I01–I14、16 文件定向、vue-tsc、Python 单测、资源限制与未运行清单 |
| [screenshots/](screenshots/) | 6 张桌面关键帧（W1 normal/low、W2 normal/viewall/low/after-reenter） |
| [independent-review.md](independent-review.md) | **最终独立复核**（reviewer-final，只读复算；支持结论、未发现影响结论的重大不一致）；原 D 初稿保留为 [independent-review-initial.md](independent-review-initial.md) |

关键限制：B/T 正式只做三个场景（100 普通、500 混合、1000 普通），每版本每场景 3 个有效样本，中位数不是 P95。没有桌面同机 B/T 对照；没有 60 分钟耐久，没有全矩阵，没有全量测试，没有 CI。长时内存泄漏仍未验证。

有效正式运行：本地 D:/qio-dev/QIO_Phase3B_Closeout/raw/final-formal-BT-isolated；短时有效运行：final-short-check-180d；桌面有效运行：final-desktop7。曾有一次 B/T 共用 T 静态源的数据被识别并隔离为 INVALID-shared-static-T，未入库；其他 harness 失败试跑未计入正式结论。

完整叙述和六部分结论见 [../../phase3b-final.md](../../phase3b-final.md)。复现入口说明见 [../scripts/README-final.md](../scripts/README-final.md)。