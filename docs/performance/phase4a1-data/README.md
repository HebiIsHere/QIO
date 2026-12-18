# Phase 4A1 图片资源共享 — 验收数据与证据

本目录是 QIO 0.3.8 Phase 4A1（互动板图片资源共享）的 B/T 实测、Windows 桌面轻量验收、资源生命周期与回归证据。
主报告见 [phase4a1.md](../phase4a1.md)，独立复核见 [independent-review.md](independent-review.md)。

## 1. 结论摘要

- **A 重复引用（8 卡同附件）**：B 基线 8 次完整内容读取 / 19,433,408 B；T 1 次 / 2,429,176 B（字节减少 **87.5%**，≥80% 目标达成）；8/8 卡片均显示 3200×2400 原图 blob。
- **B 平移卸载再返回**：B 返回后新增 4 次完整读取（总 12 次 / 29,059,184 B）；T 返回新增 **0** 次完整读取（总 8 次 / 19,375,639 B），仅 4 次 `verify=1` 权限/版本确认（全部 200）。
- **C 两轮缩放往返（100%→29%→100%→29%→100%）**：B 累计 40 次完整读取 / 96,860,184 B；T 累计 **8** 次完整读取 / 19,375,639 B（目标 ≤12、理想 8），另有 24 次 `verify=1`（全部 200）。轻量层实际绘制：8 张图片卡均有图像颜色证据（每卡 ≥8 个量化颜色），画布 32 张卡、200+ 量化颜色；缩放回 100% 后 8 张完整 DOM 卡片全部恢复。
- **D 图片详情（T）**：详情打开/关闭/再次打开/恢复普通显示全程 **0** 次额外完整读取；仅 4 次 `verify=1`（全部 200）；详情图 `naturalWidth=1200, naturalHeight=6000`（原图全分辨率，非缩略图），文案“1200×6000 像素（原比例）”。
- **正确性**：25/25 样本有效（A/B/C 各 8 个样本 = 每版本 1 预热 + 3 正式；D 1 个 T 样本）；所有样本 `failedRequests=0`、`metadataReads=0`、`noExtraBoardWrite=true`、`sameBusinessStateAsReset=true`。
- **Windows 实机**：真实 Tauri Release T（新前端 dist-T + 新后端 sidecar）在隔离数据目录启动，99 张混合卡（8 张不同高清图 × 2 条重复引用 + 长图/竖图 + 文字/Markdown/代码/链接）验收通过：0 页面错误、0 额外完整读取（平移返回/缩放/详情）、删除重复引用卡后另一引用仍正常、切换对话再进入后状态一致、退出后自有进程全部清理。

## 2. 产物清单

| 文件 | 内容 |
| --- | --- |
| `performance-B.json` / `performance-T.json` | 每版本 A/B/C 正式样本与预热样本的紧凑原始指标、中位数、n、D 样本、内存快照 |
| `performance-summary.json` | B/T 中位数对照、改善幅度、验收判定、D 摘要 |
| `environment.json` | 机器/浏览器/视口/夹具/上传附件/样本顺序/计时与网络口径/限制 |
| `build-identity.json` | B/T 构建身份、dist 树哈希、T 生产提交、桌面 exe/sidecar 哈希 |
| `desktop-summary.json` | Windows Tauri Release T 实机验收步骤、网络、内存、清理、截图哈希 |
| `resource-lifecycle.json` | E 轻量生命周期检查（单元/组件/调度器/真实浏览器/桌面） |
| `regression-summary.json` | 定向测试、vue-tsc、后端 pytest、桌面验收汇总 |
| `independent-review.md` | 独立复核（基于 `probe-final2` 原始数据重算） |
| `scripts/phase4a1_probe.py` | 真实 Edge + 隔离真实后端 B/T 探针（A/B/C/D） |
| `scripts/phase4a1_summarize.py` | 从 raw.json 生成紧凑证据 JSON |
| `scripts/phase4a1_desktop.py` | Windows Tauri Release 桌面验收脚本 |
| `screenshots/` | 6 张桌面关键截图（普通/轻量/恢复/详情/删除后/重进） |

原始 `raw.json`、后端 SQLite、合成夹具、浏览器 profile 与运行日志保存在本机忽略目录 `D:\qio-dev\QIO_Phase4A1_Acceptance\probe-final2` 与 `...\desktop`，不提交仓库。

## 3. 环境与构建身份

- 机器：Windows x64；探针 Python 3.12（Playwright 1.60）；浏览器 Microsoft Edge Chromium headless 159.0.4402.55；Node v24.11.1。
- 探针窗口视口配置 1656×1026 CSS px、DPR 1；实际 `.board-viewport` 实测 1600×900 CSS px（页面壳布局），B/T 相同。
- 后端：隔离真实 uvicorn 后端（worktree `backend/src`，临时 SQLite 在本地忽略目录）；探针传输使用 `QIO_DEV_INSECURE=1` 仅作本机 harness 传输；真实鉴权由后端定向测试与桌面真实 sidecar 覆盖。
- 合成夹具：8 张不同 3200×2400 JPEG（每张约 2.4 MB，固定种子、不同内容/哈希）、portrait.jpg 2000×3000、long.png 1200×6000、transparent.png 1800×1200；通过真实 `/api/attachments/upload` 上传。
- **B 基线**：`6cf0415ed1be449a15841e0572394e5133f96cc9`（Phase 3B 验收尖端；生产源码与 89f66129 等价），冻结 dist 429 文件 / 20,114,318 B，树哈希 `015b13e3fd3f45052b8cf1d7f26aef7b71eda7881a00fef3ab155ffa4dd22f1a`。
- **T 生产提交**：`a66a6863fa9d790d3299c9facc76405265ea3521`（其后仅测试与文档）；dist-T 429 文件 / 20,148,966 B，树哈希 `fc3e0e97b17d53d245bc0a7de3cd98ee3f01f515a77022657ff2206da0132bb2`。
- **桌面 T**：Tauri Release `qio-T.exe` 24,902,144 B，SHA-256 `190b7889833d1454e33412853b95d6b4050309c3c5c1fbe03e2ef2a7ee04e4e5`；新后端 sidecar `qio-backend.exe` 57,028,666 B，SHA-256 `7679f069513b2f5413042659f40403ed5834d92e6be4dfaf6677d61a4523a010`；WebView2 159.0.4402.55。
- 哈希算法：`sha256(concat(relpath + NUL + sha256(file) + newline))`，按相对路径排序。

## 4. 测量口径与样本

- **网络计数独立于应用计数器**：由 Playwright `response` / `requestfailed` 事件在隔离后端端口上观测。`fullContentReads` = `GET /api/attachments/{id}/content`（不带 `verify` 参数）且 HTTP 200；`verifyReads` = `GET .../content?verify=1`；`metadataReads` = `GET /api/attachments/{id}`；字节 = 完整内容 200 响应的 `Content-Length` 之和。
- **计时边界**：`openToReadyMs` = 真实点击互动模式入口 → 所有预期可见图片卡挂载且 blob `<img>` 解码完成（naturalWidth>0）+ 2 rAF；`returnImagesReadyMs` = 返回平移手势开始 → 8 张图片卡再次解码完成 + 2 rAF；`zoomOutLiteReadyMs` = 首个滚轮事件 → 轻量画布 8 张图片卡均有图像颜色证据；`zoomReturnReadyMs` = 最后一轮放大首个滚轮事件 → 8 张完整 DOM 图片卡解码完成 + 2 rAF；`detailReadyMs` = 真实点击兜底眼睛按钮 → 详情 `<img>` 解码完成。
- **样本顺序**：每个场景 A/B/C 依次 `B warm, T warm, B1, T1, T2, B2, B3, T3`；预热不计入中位数；每版本每场景正式 n=3。D 仅 T 一次。
- **状态重置**：每个独立样本开始前，通过 `about:blank → 应用 URL` 在同一持久浏览器/上下文中创建全新文档（新 JS realm，模块级资源池清空）；样本内部不刷新页面、不重启浏览器、不重建 BrowserContext；后端板面状态在样本前通过 PUT 重置。
- **B/T 公平性**：同一隔离后端、同一夹具、同一视口/DPR、同一真实鼠标轨迹；B 基线 dist 对新增响应头/verify 端点无感知（默认 `/content` 字节与状态不变）。

## 5. 正式结果（中位数，n=3；预热排除）

| 场景 | 指标 | B 基线 | T 候选 | 变化 |
| --- | --- | ---: | ---: | ---: |
| A 8 卡同附件 | 完整内容读取次数 | 8 | **1** | −7 |
| A | 完整内容字节 | 19,433,408 | **2,429,176** | **−87.5%** |
| A | 图片就绪 openToReadyMs | 6,443.21 | **2,614.16** | −59.43% |
| B 平移返回 | 完整内容读取总次数 | 12 | **8** | −4 |
| B | 返回后新增完整读取 | 4 | **0** | −4 |
| B | 返回后 verify 次数 | 0 | **4** | +4（全部 200） |
| B | 返回图片就绪 returnImagesReadyMs | 2,622.18 | **1,006.24** | −61.63% |
| B | 完整内容字节 | 29,059,184 | **19,375,639** | −33.32% |
| C 两轮缩放 | 完整内容读取总次数 | 40 | **8** | −32（目标 ≤12，理想 8） |
| C | 完整内容字节 | 96,860,184 | **19,375,639** | **−80.0%** |
| C | verify 次数 | 0 | **24** | +24（全部 200） |
| C | 缩放返回图片就绪 zoomReturnReadyMs | 5,810.00 | **601.82** | −89.64% |

### 5.1 逐样本原始数值（正式样本）

| 场景-版本 | 轮次 | 完整读取 | 字节 | verify | 关键耗时 ms | 有效 |
| --- | ---: | ---: | ---: | ---: | --- | --- |
| A-B | 1 / 2 / 3 | 8 / 8 / 8 | 19,433,408 ×3 | 0 / 0 / 0 | openToReady 6,432.74 / 6,457.65 / 6,443.21 | 是 |
| A-T | 1 / 2 / 3 | 1 / 1 / 1 | 2,429,176 ×3 | 0 / 0 / 0 | openToReady 2,614.16 / 2,891.74 / 2,585.42 | 是 |
| B-B | 1 / 2 / 3 | 12 / 12 / 12 | 29,059,184 ×3 | 0 / 0 / 0 | returnReady 2,622.18 / 2,365.08 / 2,622.69；返回新增读取 4 / 4 / 4 | 是 |
| B-T | 1 / 2 / 3 | 8 / 8 / 8 | 19,375,639 ×3 | 4 / 4 / 4 | returnReady 1,006.24 / 958.17 / 1,011.47；返回新增读取 0 / 0 / 0 | 是 |
| C-B | 1 / 2 / 3 | 40 / 40 / 40 | 96,860,184 ×3 | 0 / 0 / 0 | zoomReturnReady 5,637.75 / 5,810.00 / 6,390.55 | 是 |
| C-T | 1 / 2 / 3 | 8 / 8 / 8 | 19,375,639 ×3 | 24 / 24 / 24 | zoomReturnReady 583.48 / 601.82 / 614.56 | 是 |

预热样本（不计入中位数）：A-B 8 次 / 19,433,408 B / 6,552.31 ms；A-T 1 次 / 2,429,176 B / 2,888.85 ms；B-B 12 次 / 29,059,184 B / returnReady 2,600.47 ms；B-T 8 次 / 19,375,639 B / verify 4 / returnReady 1,000.36 ms；C-B 40 次 / 96,860,184 B / zoomReturnReady 5,589.83 ms；C-T 8 次 / 19,375,639 B / verify 24 / zoomReturnReady 1,381.38 ms。

### 5.2 C 场景分阶段（T 正式样本 1）

| 阶段 | 实际 scale | 完整 DOM 图片卡 | 轻量画布绘制卡数 | 图像颜色证据卡数 | 量化颜色数 | 完整读取 | verify | 就绪 ms |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 初始 100% | 1.0 | 8 | 0 | — | — | 8 | 0 | openToReady 6,743.33 |
| zoomOut1 | 0.29 | 0 | 32 | 8 | 200 | 0 | 8 | 1,194.18 |
| zoomIn1 | 1.0 | 8 | 0 | — | — | 0 | 8 | 617.13 |
| zoomOut2 | 0.29 | 0 | 32 | 8 | 201 | 0 | 0 | 377.57 |
| zoomIn2 | 1.0 | 8 | 0 | — | — | 0 | 8 | 583.48 |

B 基线分阶段完整读取为 `[8, 8, 12, 0, 12]`（初始、zoomOut1、zoomIn1、zoomOut2、zoomIn2），合计 40；T 为 `[8, 0, 0, 0, 0]`，合计 8。

## 6. 元数据、授权、取消、失败、缓存命中与淘汰

- **元数据确认**：所有 25 个样本 `metadataReads=0`；没有额外 `GET /api/attachments/{id}`。
- **板面保存一致性**：所有样本 `noExtraBoardWrite=true`（样本结束 seq 等于重置后 seq）且 `sameBusinessStateAsReset=true`（业务摘要与重置后一致）；A/B/C/D 均无额外板面写入。
- **授权/版本确认**：T 的 verify 请求全部 HTTP 200；A 0 次、B 返回 4 次、C 24 次、D 4 次。B 基线无 verify。探针传输为 `QIO_DEV_INSECURE=1` 本机 harness；真实鉴权（401/403/404/409、审批 pending、来源核对、verify 端点）由后端定向测试与桌面真实 sidecar 覆盖。
- **取消**：`cancelledRequests` 为 `requestfailed` 中 abort/cancel 类事件计数：A/B/D 每样本 1 次，C-B 每样本 3 次，C-T 每样本 1 次；`failedRequests=0`（无 HTTP ≥400、无其他失败）。探针窗口从 `about:blank` 导航前开始，可能包含上一文档 teardown 的 abort；桌面 zoomOut 阶段观测到 1 次 `net::ERR_ABORTED`（重取/卸载时的 verify 取消），不计为失败。原始 raw 仅保留计数、未保留 abort 事件明细，故不逐条归因。
- **失败**：探针 25/25 样本 `failedRequests=0`；桌面 `pageErrors=0`、`failedTransport=0`（最终运行）。
- **缓存命中（网络推导）**：A-T 8 个消费者仅 1 次完整读取 → 7 次共享命中/合并；B-T 返回 4 张卡 0 次完整读取 + 4 次 verify → 4 次复用命中；C-T 两轮缩放累计 8 次完整读取（相对基线 40 次少 32 次完整读取），24 次 verify 后复用。池内部 `hits/coalescedJoins/validationHits` 由单元测试断言（真实浏览器不暴露生产全局统计）。
- **淘汰**：真实浏览器夹具 8 张不同图约 19.4 MB（桌面 10 个不同附件约 19.7 MB），低于 64 MiB 预算，**未触发真实浏览器预算淘汰**；LRU/maxEntries/预算淘汰、活跃条目不被淘汰、引用计数下降、dispose 中止在途与迟到结果丢弃由池单元测试（47 项，含注入小预算/小 maxEntries）与组件生命周期测试（25 项）覆盖。

## 7. D 图片详情（T，n=1）

- 初始：3 次完整读取 / 2,810,497 B（img01 共享封面 + long + portrait 三个不同附件）；verify 0。
- 打开详情 #1：0 次完整读取，1 次 verify（200）；详情图 1200×6000、blob URL、state=ready、文案“1200×6000 像素（原比例）”；`detailReadyMs=150.91`。
- 关闭：0 次完整读取，1 次 verify；封面恢复 ready。
- 再次打开：0 次完整读取，2 次 verify（阶段窗口包含关闭/重开边界，样本总 verify 唯一计数为 4）；详情图 1200×6000；`detailReadyMs=116.71`。
- 恢复普通显示：0 次完整读取，1 次 verify；封面恢复 ready；板面 seq/业务摘要不变。

## 8. 正确性与视觉

- 探针 A/B/C/D 全部图片卡 `<img>` 为 `blob:` URL、`complete=true`、naturalWidth/naturalHeight 为原图尺寸（3200×2400；long 1200×6000；portrait 2000×3000）。
- C 轻量层不是“只画了卡片背景”：对 8 张图片卡区域做画布像素采样，每卡 ≥8 个量化颜色（`imageColorEvidence`），整画布 200+ 量化颜色、950 个非零采样点；同时完整 DOM 图片卡数为 0，确认进入轻量层。
- 桌面截图（6 张，`screenshots/`）：普通板面、轻量缩放、缩放恢复、图片详情、删除重复引用卡后另一引用仍正常、切换对话后重进板面。截图由真实 Tauri WebView2 窗口捕获。

## 9. Windows 实机验收（Tauri Release T）

- 真实 Tauri Release exe（新 dist-T 嵌入 + 新后端 sidecar）在隔离 `QIO_DATA_DIR` / `QIO_WEBVIEW_DATA_DIR` / LOCALAPPDATA / APPDATA / 模型缓存下启动；WebView2 命令行验证 `--webview-exe-name=qio-T.exe`、user-data-dir 位于隔离目录；启动到板面约 3.05 s。
- 板面：99 张混合卡（16 张图片卡引用 8 个不同高清附件，每附件 2 条重复引用；long/portrait 各 1；80 张文字/Markdown/代码/链接 + 1 张 Markdown 说明卡）。
- 普通查看：18 张可见图片卡全部 blob 解码（3200×2400），ready 19.3 ms。
- 真实指针上拖 560 px：第一行 8 张图片卡完全卸载（DOM 不存在），第二行 8 张保留在挂载缓冲；返回后 8 张图片卡恢复，ready 52.3 ms，**0 次完整读取**、8 次 verify。
- 真实滚轮缩小 6 次到 scale 0.25924：完整 DOM 卡 0，轻量画布绘制 19 张卡；**0 次完整读取**、16 次 verify。滚轮放大 6 次回 100%：图片 ready 18.1 ms，**0 次完整读取**、10 次 verify。
- 详情：真实点击 long 卡兜底眼睛按钮，详情图 1200×6000 ready（396.5 ms），**0 次完整读取**、1 次 verify；关闭/重开/恢复普通显示均正常，重开 0 次完整读取、1 次 verify。
- 删除重复引用卡 `hd01-b`：真实悬停工具栏点击删除，板面 seq 1→2，目标卡 `deleted=true`；另一引用卡 `hd01-a` 仍存在且图片 ready（3200×2400 blob）。
- 切换对话模式：板面卸载；再进入互动模式：图片 ready 3,584.0 ms，**10 次完整读取**（8 个高清附件 + long + portrait；新文档/新池，符合退出后池销毁、重新进入重新读取的预期），0 次 verify；板面业务摘要与删除后一致，卡数 99。
- 内存快照（JS heap / DOM nodes / blob 封面 URL 数）：普通 14.01 MB / 1,344 / 18；轻量 26.43 MB / 1,388 / 0；最终 16.95 MB / 2,481 / 17。进程树 RSS 合计约 1.00 GB / 1.12 GB / 1.38 GB（含 WebView2/后端/主进程，共享页可能重复计入，非应用独占内存）。
- 退出清理：自有进程树 10 个 PID 全部终止，`ownedPidsStillPresentAfterStop=[]`、`clean=true`；未触碰其他 QIO/用户进程。

## 10. 资源生命周期（E 轻量检查）

详见 [resource-lifecycle.json](resource-lifecycle.json)。要点：池单元测试覆盖 8 消费者合并、预算/条目上限 LRU、活跃条目不淘汰、引用计数、dispose 中止在途/迟到结果、scope/board 隔离、window 失效事件、verify 并发/瞬时失败/内容变化；组件生命周期测试覆盖每条清理路径 revoke URL + release 租约恰好一次；真实浏览器与桌面验证了卸载/重挂载、轻量切换、详情开关、删除重复引用卡、退出/重进与进程清理。未做对象级堆归因与 60 分钟耐久。

## 11. 回归与测试

详见 [regression-summary.json](regression-summary.json)。

- Phase 4A1 定向：4 文件 **115 tests** 全绿（池 47、组件共享 15、组件生命周期 25、调度器集成 28）。
- 既有定向回归：20 文件 **324 tests** 全绿。
- `npx vue-tsc --noEmit`：exit 0。
- 后端定向：5 文件 **56 passed**（含新增 `test_phase4a1_image_content_version.py`）。
- 桌面验收：`ok=true`、`errors=[]`、`pageErrors=[]`、清理干净。
- 未运行全量测试/CI；未修改 `.github/workflows`、DB schema/migrations、版本号、模型、视觉样式；未新增第三方依赖（sidecar 使用已缓存 PyInstaller 6.22.3）。

## 12. 独立复核

[independent-review.md](independent-review.md) 由独立复核代理基于 `probe-final2` 原始数据重算并审阅代码/测试。结论：满足冻结契约与最终探针目标；建议进入 4B，同时跟踪 F1–F3。复核发现：

- **F1（中）**：封面/详情“重试”只调用 `pool.retryAttachment`，但调度器 `blockedAttachments` 在正常卡片路径没有生产调用方 `clearBlockedAttachment`/`refresh`；终态 401/403/404/409 后，轻量缩略图可能在封面/详情恢复后仍保持 blocked。探针未覆盖终态阻塞后重试。
- **F2（中低）**：池化封面路径未把每个消费者的 `sizeLimitBytes` 传给池；meta.size 缺失/过期时，超大 Blob 会先被完整读取并保留为可复用池条目，随后组件才拒绝。
- **F3（中，性能）**：`image_content_version()` 对源文件引用在每次 GET/verify 同步计算 sha256，位于 async 路由内；超大源文件/并发 verify 可能阻塞事件循环。探针仅覆盖 2.4 MB 副本夹具。

## 13. 限制与未验证

- 短时真实浏览器探针（非耐久）；未做 60 分钟连续运行或长期缓慢泄漏验证。
- 内存为 CDP JS heap + DOM 计数 + blob URL 数；桌面进程树 RSS/private 为求和值，非应用独占；未做对象级堆归因。
- 探针传输使用 `QIO_DEV_INSECURE=1`；真实鉴权由后端定向测试与桌面真实 sidecar 覆盖，但未做真实多用户/网络故障注入。
- B 基线 dist 与 T 共用同一隔离后端（新后端对默认 `/content` 仅增加响应头，B 不读取）；未单独重跑旧后端。
- 真实浏览器未触发 64 MiB 预算淘汰（夹具总量低于预算）；淘汰/LRU 由单元测试覆盖。
- D 仅 T 一次；B 详情行为由组件测试与基线代码审阅覆盖，未做 B 详情实测。
- 桌面板面为 99 张（约 100 张）；未构建 NSIS 安装包/未做安装升级验收；未做真实模型调用。
- 原始 `raw.json` 未保留 abort 事件明细；取消计数不能逐条归因。
- 未运行全量测试/CI；未合并 main、未创建 Release。

## 14. 复跑命令

```powershell
# 真实浏览器 B/T 探针（需先准备 dist-B / dist-T 与隔离后端；输出到本地忽略目录）
python docs/performance/phase4a1-data/scripts/phase4a1_probe.py --mode formal --scenarios A,B,C,D --out D:\qio-dev\QIO_Phase4A1_Acceptance\probe-final2 --backend-src backend/src
# 生成紧凑证据
python docs/performance/phase4a1-data/scripts/phase4a1_summarize.py --raw D:\qio-dev\QIO_Phase4A1_Acceptance\probe-final2\raw.json --out docs/performance/phase4a1-data --t-sha a66a6863fa9d790d3299c9facc76405265ea3521 --desktop docs/performance/phase4a1-data/desktop-summary.json
```

定向测试命令见 [regression-summary.json](regression-summary.json)。

## 15. 修复轮 R1–R5（2026-12-19）

本轮修复结果、逐样本性能、版本匹配后端基准、真实 Windows Tauri 基础/定向验收与限制见 [fix-round/README.md](fix-round/README.md)。旧 B/S 数据保留不变；本轮生产修复提交 T=`0efb1a67f7272aa30b5eea6140c204f139b7fbae`。
