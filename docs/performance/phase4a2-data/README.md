# Phase 4A2 按需多清晰度图片预览 — 测量方案、B/T 实测与资源证据（最终版）

本目录是 QIO 0.3.8 Phase 4A2 的 B/T 真实浏览器实测、截图与生命周期证据。主报告见 [phase4a2.md](../phase4a2.md)（Lead 撰写），独立复核见 [independent-review.md](independent-review.md)（Agent F 撰写）。本文件先冻结测量方案，再记录正式实采结果、口径、限制与复跑命令；最终版由 Agent E 在 Lead 实采后核对补全（2026-12-20）。

## 1. 结论摘要（实采后）

- **实采范围**：`A-empty`、`A-ready`、`B`、`C`、`E` 五个场景；每版本每场景 1 预热 + 3 正式，共 **40 样本**（B/T 各 20），**40/40 valid=true**（功能有效性：图像就绪、`failedRequests=0`、`boardWrites=0`；见 §6 有效性口径）。全部正式样本 `failedRequests=0`、`boardWrites=0`、`metadataReads=0`、`sseReconnects=0`。
- **硬性传输/读取/解码目标（达成）**：已有预览时 T 不读完整原图（A-ready/C/E `fullContentReads` 0 vs B 1/8/8）；图片总传输 A-ready 2,433,122→21,938 B（**−99.10%**）、C 19,413,301→205,017 B（**−98.94%**）、E 19,415,561→322,813 B（**−98.34%**），均超过 ≥70% 最低目标与 ≥85% 理想目标；E 两轮缩放 T 新增完整原图读取 **0**（≤12 且目标 0）；T 的 `decodesMaxDimGt1024`（解码最大边 >1024）在 A-ready/C/E 为 **0**，B 为 8/8/24；E 的 `createImageBitmap` 输出 B 全为 3200×2400，T 仅 128×96/256×192。
- **体验时间目标（未达，如实记录）**：首次无预览打开 A-empty B→T 504.41→718.38 ms（**+42.42%**）、B 首次 1,030.47→1,444.85 ms（**+40.21%**），超过 ≤+10% 目标；已有预览就绪 A-ready 610.54→608.87 ms（**−0.27%**）、C 1,149.28→1,040.68 ms（**−9.45%**）、E 放大恢复 852.13→814.74 ms（**−4.39%**），均不足 ≥25% 降幅目标。E 缩小 Lite 就绪改善（out1 −35.67%、out2 −36.66%），zoomIn1 −27.62%。
- **后台生成成本（独立补测）**：A-empty 首次 202 后生成 1 个 512 预览 172 ms，全部预览真实 HTTP 200 距点击 988.92 ms；B 首次空缓存 8 张不同高清生成 8 个 512 预览合计 1,235 ms（单张 141–172 ms）、自动合并 2 次、并发峰值 1、0 失败，全部 200 距点击 2,811.66 ms。首次显示走原图回退，不被后台生成阻塞；生成/源读取成本真实存在，见 §8。
- **未达/未验证（不得宣称达成）**：① E 两轮缩放 T 存在同一附件同档位预览重复下载（每样本 24–25 次 200，仅 20–21 个唯一 `(path,tier)` 对，重复 3–4 次；生成未重复，服务端缓存命中）——硬性⑥“不得同一内容同一档位重复生成和下载”在 E 未完全满足；② D（平移返回）、F（连续快速缩放）、G（长图详情往返性能）、H（约 100 卡压力与资源释放）未做真实浏览器正式采集；③ 截图 04-detail-long 实际未打开详情（`detailInfo=null`，画面与 normal 相同），无独立透明/EXIF/长图竖图/文字细线/详情原图截图；④ 正式 raw 无系统 CPU/可用内存采样，计划中的 CPU>70%/可用<4GiB 无效规则未落地；⑤ B 无后端 hook；T 的 B 场景第 2 轮 hook 缺失；⑥ 真实浏览器未触发 LRU 淘汰；⑦ 未做 Tauri/PyInstaller 重打包、NSIS、60 分钟耐久、全量测试/CI、真实模型调用。
- **环境更正**：正式 probe 与隔离后端实际运行在**系统 Python 3.12.10（Pillow 12.2.0、fastapi 0.136.3、uvicorn 0.48.0）**，因为 `phase4a2_probe.py` 向 `ProbeBackend` 传 `python=sys.executable`；A2 venv（Python 3.11.16、Pillow 13.0.0、fastapi 0.141.1、uvicorn 0.52.4）**未被正式 probe 使用**。见 `cache-lifecycle.json` 的 `observedRuntime`。

## 2. 版本与构建身份

- **B 基线**：`5996e4a4c6e5c5c5e58ca2aa56c0d7c32329fb9f`（A1 已验收生产，分支 `perf/qio-038-phase4a1`）。
  - 前端 dist：`D:\qio-dev\QIO_Phase4A2_Acceptance\build\dist-B-5996e4a4`，实测 429 files / 20,155,181 B / 树哈希 `2fe7e10ee6e311ab82005854159bd25176ae5ee9245c7060416462433596a6fb`；不重复构建。
  - 后端源码：`D:\qio-dev\worktrees\qio-p4a1-lead\backend\src`（5996e4a4），独立 uvicorn 进程、独立临时数据目录、独立端口。
  - 注意：`QIO_Phase4A1_Acceptance\build\dist-B`（`015b13e3…`）对应 Phase 3B 基线 `6cf0415e`，不是 `5996e4a4`，不用于本轮。
- **T 生产**：最后生产提交 `e70f0dc2`（后端）；前端组件生产最后提交 `179c1f49`（仅测试类型修正之前的生产 `b82e9f36`）；T dist 唯一构建自源码树 `f9bccfb4`。
  - 前端 dist：`D:\qio-dev\QIO_Phase4A2_Acceptance\build\dist-T-f9bccfb4`，实测 429 files / 20,179,940 B / 树哈希 `28262d81b54d903e04c01f73c222a1e3455c977f7f884024cfdd8ad9053ab369`；`index.html` SHA256 `3BF03F2A0A84B46CBAE4812836964BE252664B5179EE6DB32DB2BDFDB5685F19`。
  - 后端源码：`D:\qio-dev\worktrees\qio-p4a2-lead\backend\src`。
  - 生产源码冻结核对：`git diff e70f0dc2..HEAD -- backend/src frontend/src frontend/index.html frontend/package.json` 仅测试文件（`frontend/src/**/__tests__/*`）；`2f33d3d3`/`3fe6b6e0`/`4f122004`/`5def1ea2`/`2dee0587` 及后续文档提交不改生产源码。
- **H 最终文档提交**：本 README、`cache-lifecycle.json` 与脚本补全后的提交（见 `git log`）；不含生产改动。
- **B/T 严格匹配**：B 只用 B dist + B 5996e4a4 后端；T 只用 T dist + T 生产后端；各自独立数据目录、缓存、端口，未共用新版后端冒充 B。

## 3. 实验环境与观测机制（实际）

- Windows x64；探针 Python：系统 `C:\Users\zxy\AppData\Local\Programs\Python\Python312\python.exe`（3.12.10；Pillow 12.2.0 / Playwright 1.60.0 / psutil 7.2.2 / numpy 2.4.5）。隔离后端由 `ProbeBackend(..., python=sys.executable)` 启动，实际同为系统 Python 3.12.10（Pillow 12.2.0、fastapi 0.136.3、uvicorn 0.48.0）；`hook-stats/stats.T.json` 的 `python` 字段为 `3.12.10`。
- 浏览器：Microsoft Edge `159.0.4402.55`，Playwright `chromium.launch(executable_path=msedge.exe, headless=True)`，独立临时 profile；视口 1656×1026 CSS px、DPR 1。
- 隔离真实 uvicorn 后端 + 临时 SQLite + 真实上传接口写入的合成夹具；`QIO_DEV_INSECURE=1` 仅本机 harness 传输（与 A1 相同）；无真实模型、无外网。
- **后端 hook（仅 T）**：探针临时目录生成 `hook-inject/sitecustomize.py`（内容为 `phase4a2_instrument.HOOK_SITECUSTOMIZE_SRC`），经 `PYTHONPATH` + `QIO_P4A2_HOOK_DIR` + `QIO_P4A2_HOOK_ROLE=T` 仅在隔离 T 后端进程内运行时 monkeypatch：包装 `agent.services.image_preview.generate_image_preview`/`probe_image_source`、`AttachmentService.resolve_verified_image_snapshot`、`file_identity.digest_open_file` 与 `attachments` 模块引用、`image_preview_scheduler.build_image_preview_services`；0.1 s 采样写 `hook-stats/stats.T.json`。不改生产文件、不持久化调试接口。
- **B 无后端 hook（有意不插桩）**：`phase4a2_probe.py` 对 B 传 `hook_dir=None`；B 为旧生产代码，无 A2 预览缓存/生成模块。因此 B 的 `previewGenerationCount`/`generationDurationMs*`/`peakConcurrentGenerations`/`sourceReadBytes`/`digestReadBytes`/`previewGenerationFailures`/`schedulerStatsDelta`/`cacheStatsDelta`/`cacheAfter` 在 `performance-B.json` 中为 **null = 未观测，不是 0**；B 的读取/传输/解码/时间证据全部来自真实浏览器网络与 observer。
- **浏览器只读 observer**：`page.add_init_script` 注入 `OBSERVER_INIT_JS_TEMPLATE`（仅探针 harness）：包装 `URL.createObjectURL/revokeObjectURL`、`createImageBitmap`、`HTMLImageElement.prototype.decode`、img load/error、rAF；`window.__p42.snapshot()` 输出 `objectUrls`、`createImageBitmap`、`elementDecodes`、`decodedTotals`（`decodesMaxDimGt1024`/`decodesMaxDimLe1024`/`bitmapDecodes`/`imageDecodeCount`）。`elementDecodes` 含 1 张页面标志图（http 640×478），故 A/B/C 两版 `elementDecodes` 均约 9；**不能直接用 `imageDecodeCount` 总数比较解码量**，应看 `decodesMaxDimGt1024`、封面 `naturalWidth/Height`、`createImageBitmap.outputs` 与 `previewByTier`。
- **网络观测**：Playwright `request/response/requestfailed` 仅记录 loopback 到该后端端口的真实 HTTP；`summarize_events` 分类 `content`（`/content` 非 verify 非 Range 200）、`rangeContent`、`verify`（`/content?verify=1`）、`imagePreview`（`/image-preview`）、`legacyPreview`、`metadata`、`attachmentOther`、`board`、`otherApi`。`totalImageTransferBytes` = 上述附件相关响应字节（含 202 JSON、verify JSON、404 等），不含静态资源与 `/api/events` SSE。
- **系统负载采样未落地**：正式 raw 的样本键不含 `load`/`cpu`/`availableBytes`；`LoadSampler` 未被 `phase4a2_probe.py` 调用。计划中的“CPU>70% 或可用内存<4GiB 标记无效并补测”规则**未在本次正式采集中执行**；`valid=true` 仅代表功能有效性（图像就绪、`failedRequests=0`、`boardWrites=0`）。

## 4. 场景与实采范围

夹具（`scripts/phase4a2_fixtures.py` 生成，高清夹具与缓存不入库，仅提交脚本与摘要）：8 张不同 3200×2400 JPEG（seed 4100+i、noise 9000+i，左上角各自独有索引色带，每张约 2.42–2.43 MB）、portrait 2000×3000 JPEG、long 1200×6000 JPEG、transparent 1800×1200 RGBA PNG、exif-rotate 1800×1200（EXIF Orientation=6，显示 1200×1800，四色块+黑箭头）、text-sheet 1600×1200 PNG、lines-thin 1600×1200 透明细线 PNG、small-400 400×300 PNG。真实上传走 `POST /api/attachments/upload`。

| 场景 | 板面与操作 | 实采状态 |
| --- | --- | --- |
| **A-empty** 同图八卡·首次空派生缓存 | 8 张 260×195 同引用 `img01`（4×2 全可见）；T 每样本前清空 `cache/image-previews` 并同端口重启后端；真实点击互动入口 → 8 卡就绪；首次预览 202 → 回退原图一次、后台生成 512。 | 已采（B/T 各 1 预热 + 3 正式） |
| **A-ready** 同图八卡·已有 512 预览 | 同 A-empty；T 正式前用真实 HTTP `GET /image-preview?tier=512` 预热至 200（不计时）；B 无预览端点/缓存。 | 已采（各 4） |
| **B** 八张不同高清·首次空派生缓存 | 8 张不同 3200×2400 各 260×195（4×2）；T 每样本前清空派生缓存并重启后端；首次 8 张预览均 202 pending → 回退原图；后台生成 8 个 512。 | 已采（各 4） |
| **C** 八张不同高清·已有 512 预览（重开新页面） | 同 B 布局；T 正式前预热 8 张 512；每样本新文档 `about:blank→应用 URL`。 | 已采（各 4） |
| **E** 两轮缩放 100%→约 29%→100% | 8 张不同 260×195 + 12 张文字填充卡；T 预热 512/256/128 三档 ×8；真实 `mouse.wheel` 两轮缩小到 Lite 再放大恢复；记录每阶段就绪、网络、解码、verify。 | 已采（各 4） |
| **D** 平移离开再返回 | 真实拖拽使首行卡卸载再返回；目标额外完整原图读取=0。 | **未采**（时间/资源不足） |
| **F** 连续快速缩放临界往返 | 快速 wheel 跨档位、无闪烁/帧时间。 | **未采** |
| **G** 长图/竖图/透明/EXIF/文字/细线/详情原图 | 真实点击兜底眼睛打开长图详情并关闭。 | **未采**（仅截图脚本含特殊夹具，详情点击未成功，见 §10） |
| **H** 约 100 卡压力与资源释放 | 混合 100+ 卡、平移/缩放/详情/删除引用/卸载。 | **未采** |

## 5. 冻结阈值（原文要点，不得倒推）

**A 硬性**：①已有合适预览的普通卡片不得默认读取全部高清原图；②同图八卡同档只产生一次有效图片内容读取，预览未命中时完整原图读取最多一次；③已有有效预览的八张高清普通显示，图片实际传输总量相比 B 至少降 70%（理想 ≥85%）；④同 A1 夹具/预算内平移返回额外完整原图读取=0；⑤两轮缩放往返不破坏 A1 累计完整读取≤12，已有足够预览标准缩放场景目标 0 次新增完整原图读取；⑥不得同一内容同一档位重复生成和下载；⑦缓存/租约/任务/连接生命周期正确；⑧不得新业务数据写入或视觉回归。

**B 体验**：①已有预览时八图全部就绪时间目标相比 B 降≥25%；②首次无预览打开全部图片就绪时间中位数原则上不比 B 增加>10%；③连续缩放流畅度无可重复明显退化；④后台生成不明显影响输入延迟/主线程阻塞/持续高资源；⑤浏览器/后端总内存可解释降低且检查生成峰值；⑥确实减少前端完整高清位图解码数量，不只减 HTTP 字节。

## 6. 样本、有效性与口径

- **样本规则**：每场景每版本 1 预热 + 3 正式；顺序 `B warm → T warm → B1 → T1 → T2 → B2 → B3 → T3`；预热不计中位数。每样本新文档 `about:blank→应用 URL`；板面状态经真实 `PUT /api/interactive/boards/{id}/state` 重置（topic-bound `tb_…` 板）；正式样本内 `boardWrites=0`。
- **首次生成场景（A-empty、B）**：T 每样本前 `about:blank` → 清空 `data_dir/cache/image-previews` → 同端口重启 T 后端（清内存索引/调度器）→ 重新导航；B 无派生缓存。**A-ready/C/E**：T 正式前用真实 HTTP 预热所需档位（A-ready 512；C 512；E 512/256/128）至 200，不计时；B 无预览端点/缓存，无预热。
- **valid 口径**：`valid=true` 由探针功能检查决定（8 张预期封面就绪、`failedRequests=0`、`boardWrites=0`）；**未包含**系统 CPU/可用内存阈值（未采样）。40/40 valid 仅代表功能有效。
- **`failedRequests` / `cancelledRequests` / `sseReconnects`**：`failedRequests` 统计非中止的失败请求及附件/板面 API 的 ≥400 响应（B 的 `/image-preview` 404 单列 `previewEndpointUnsupported`，不计失败；本 run B 前端未请求该端点）。`cancelledRequests` 统计 `requestfailed` 且 `aborted` 的请求：raw `abortedDetails` 显示全部为 ①`/api/events` SSE 在旧文档被 `about:blank` 替换时的 `net::ERR_ABORTED`（32 次，每样本 0 或 1 次）与 ②E 缩放切档时被中止的 `/content?verify=1`（35 次）；**不是**图片读取失败。`sseReconnects` 单列非中止的 `/api/events` 失败（本 run 全部 0），不计入 `failedRequests`。该分类合理：SSE 是长连接事件流，其页面卸载中止/自动重连不属于图片/内容 API 失败；但 `sseReconnects=0` 不能读作“没有 SSE 中止”，实际 SSE 中止在 `cancelledRequests` 中，且 `failedRequests=0` 仅覆盖图片/内容/板面 API 域。`failedDetails` 全部为空。
- **T hook 窗口口径**：正式样本的 hook 是样本窗内观察（窗口截至图像就绪 + 0.2 s）；后台生成在首屏就绪后继续，因此 `previewGenerationCount`/`generationDurationMsTotal`/`sourceReadBytes`/`digestReadBytes` 是**窗内部分观察**，不是完整生成成本。完整成本见 `background-generation-cost.json`（§8）。A-empty T 正式窗内生成 r1=1（156 ms）、r2/r3=0（已 started=1 但未完成）；B T 正式窗内 r1=3（516 ms）、r3=5（890 ms）、r2 hook 缺失；A-ready/C/E T 窗内生成 0（预热已完成）。
- **B-T r2 hook 缺失**：`B` 场景 T 第 2 轮（orderIndex 5）的 `steps.initial.hook = {"available": false, "note": "no hook stats (backend not instrumented or not yet written)"}`；该样本网络/时间/解码数据完整且 valid=true，但 hook 派生字段为 null。因此 `performance-T.json` 中 B 场景的 hook 派生中位数（`previewGenerationCount` 4.0、`generationDurationMsTotal` 703.0、`sourceReadBytes` 38,826,602、`digestReadBytes` 48,525,821、`peakConcurrentGenerations` 1.0、`previewGenerationFailures` 0.0）实际只基于 r1/r3 **2 个观测**（不是 3 个）；`n.formalValid=3` 是样本有效性计数，不是每个 hook 指标的有效 n。`cache-lifecycle.json` 的 `hookCoverage` 记录 T 正式 15 样本中 14 个 hook 可用、缺失 1 个。
- **`peakConcurrentGenerations` 字段**：`performance-summary.json` 中该值映射自 `peakConcurrentGenerationsFromProcess`（hook 进程级 `generatePeak`，T 为 1；B 为 null）。`hook_delta` 的窗内采样峰值未填充（`peaksInWindow.sampleCount=0`，因 hook 采样器只保留进程级 peaks 与最新 live，未保存逐样本序列）；窗内并发以 `schedulerStatsDelta`/`generationEvents` 与 gen-cost 的 `generatePeak=1` 为证。不要把该字段读作“窗内生成峰值”。
- **`sourceReadBytes` / `digestReadBytes`**：`digestReadBytes` = hook 观察到的成功 `digest_open_file` 字节总和（含 `capture_bytes=True` 的完整捕获与 `verify=True` 的仅摘要读取）；`sourceReadBytes` = 其中 `capture_bytes=True` 的完整源捕获字节。`verify=1` 的 HTTP 响应很小，但后端仍真实读盘做摘要，**不把 verify 当零读盘**。E T 的 `verifyReads`（浏览器 `/content?verify=1` 200 数）与 `digestCalls`（hook 摘要调用数，含 `/image-preview` 命中路径的 verify）不同：E T r1 网络 verify 12 次，hook digestCalls 42 次（40–50），digestReadBytes 中位 101,888,389 B（约 97.2 MiB；范围 97,061,762–121,302,788 B）。
- **E 预热不对称**：T 预热 512/256/128 三档 ×8（真实 HTTP，不计时）；B 无预览端点/缓存、无预热。E T 正式样本 `previewGenerationCount=0`、`sourceReadBytes=0`、`generationDurationMsTotal=0` 是预热后的预期结果，不代表首次生成零成本。
- **E T r1 verify 边界**：r1 总 `verifyReads=12`，但分阶段窗口合计 11；1 个 verify 响应（1,017 B）落在阶段窗口外、计入样本总传输。样本总 `network` 为权威值。
- **B 无 hook 观察说明**：B 的 `previewGenerationCount` 等为 null（未观测，不是 0）；B 的 `digestReadBytes`/`sourceReadBytes` 未观测；B 的 `verifyReads`（E 为 20）是旧 A1 路径真实 `/content?verify=1` 请求。B 的完整原图读取/传输/解码/时间由浏览器真实事件与 observer 给出。

## 7. 实测结果（正式 n=3 中位数；逐样本原值见 `performance-B.json` / `performance-T.json`）

| 场景 | 指标 | B 中位 | T 中位 | 变化 / 目标 |
| --- | --- | ---: | ---: | --- |
| A-empty | openToReadyMs | 504.41 | 718.38 | **+42.42%**（首次目标 ≤+10% **未达**） |
| A-empty | 完整原图读取/字节 | 1 / 2,433,122 | 1 / 2,433,122 | 0%（首次合法回退原图一次；T 另有 1 个 202 pending） |
| A-empty | 预览 200 / 202 pending | 0 / 0 | 0 / 1 | 后台生成 1（见 §8） |
| A-empty | 图片总传输字节 | 2,433,122 | 2,433,153 | +31 B（+0.001%，202 JSON） |
| A-ready | openToReadyMs | 610.54 | 608.87 | −0.27%（目标 ≥−25% **未达**） |
| A-ready | 完整原图读取/字节 | 1 / 2,433,122 | 0 / 0 | −100%（硬性①达成） |
| A-ready | 预览 200 读取/字节 | 0 / 0 | 1 / 21,938 | 8 卡共享同一 512 预览一次（硬性②达成） |
| A-ready | 图片总传输字节 | 2,433,122 | 21,938 | **−99.10%**（≥70%/≥85% 达成） |
| A-ready | 摘要读取 digestReadBytes（T hook） | —（B 未插桩） | 2,433,122 | 命中前 verify 一次真实摘要；非零读盘 |
| B 首次空缓存 | openToReadyMs | 1,030.47 | 1,444.85 | **+40.21%**（首次目标 ≤+10% **未达**） |
| B 首次空缓存 | 完整原图读取/字节 | 8 / 19,413,301 | 8 / 19,413,301 | 0%（首屏 8 张预览均 202 pending 后回退原图） |
| B 首次空缓存 | 预览 200 / 202 pending | 0 / 0 | 0 / 8 | 8 张不同图各 1 个 pending |
| B 首次空缓存 | 图片总传输字节 | 19,413,301 | 19,413,549 | +248 B（+0.001%） |
| C 已有预览 | openToReadyMs | 1,149.28 | 1,040.68 | −9.45%（目标 ≥−25% **未达**） |
| C 已有预览 | 完整原图读取/字节 | 8 / 19,413,301 | 0 / 0 | −100%（硬性①达成） |
| C 已有预览 | 预览 200 读取/字节 | 0 / 0 | 8 / 205,017 | 8 张不同图各 1 次 512；总传输 **−98.94%**（硬性③达成，≥85% 理想达成） |
| C 已有预览 | 摘要读取 digestReadBytes（T hook） | — | 19,413,301 | 8 次命中前 verify 摘要（8×2.43 MB） |
| E 两轮缩放 | openToReadyMs | 1,256.17 | 1,021.00 | −18.72%（目标 ≥−25% **未达**） |
| E 两轮缩放 | 完整原图读取/字节 | 8 / 19,413,301 | 0 / 0 | −100%（新增 0、累计 0 ≤12；硬性⑤达成） |
| E 两轮缩放 | 预览 200 读取/字节 | 0 / 0 | 24 / 321,457 | 总传输 19,415,561→322,813（**−98.34%**；硬性③达成） |
| E 两轮缩放 | verify 读取 | 20 | 12 | −40%（B 为 A1 原图校验；T 为 `/content?verify=1`） |
| E 两轮缩放 | 缩小 Lite 就绪 out1 / out2 | 381.62 / 342.03 ms | 245.50 / 216.63 ms | −35.67% / −36.66%（改善） |
| E 两轮缩放 | 放大恢复 zoomIn1 / zoomIn2（zoomReturn） | 992.91 / 852.13 ms | 718.66 / 814.74 ms | −27.62% / −4.39%（zoomReturn 不足 ≥25%，无显著退化） |
| E 两轮缩放 | 原图解码（p42 分类） | elementDecodes 25/25/25，其中 >1024 为 24/24/24；bitmapDecodes 12/12/14，输出全为 3200×2400 | elementDecodes 29/29/27，其中 >1024 为 **0/0/0**；bitmapDecodes 11/11/10，输出仅 128×96、256×192 | 高清位图解码显著减少（硬性⑥达成；口径见 §9） |

补充：
- **A-ready/C/E 的 T 预览命中**：A-ready 1 次 200（512×384，21,938 B）由 8 卡共享；C 8 次 200（8×512，205,017 B）；E 24–25 次 200（512:8、256:10、128:6–7；r1 24 次/321,457 B、r2 25 次/325,630 B、r3 24 次/321,127 B）。
- **E T 重复下载（硬性⑥未完全达成）**：E T 正式样本 `previewReads` 24/25/24，但唯一 `(path,tier)` 对仅 21/21/20，重复 3/4/4 次（如 r1：`att_…e4403f` 256 两次、`att_…10bc03` 256 两次、`att_…7e4641` 128 两次）。同一附件同档位预览被重复下载；服务端未重复生成（E 窗内生成 0，缓存命中），但“不得重复下载”未满足。A-ready（1 次/1 唯一）、C（8 次/8 唯一）、B（8 个 pending 唯一）无重复。详见 `cache-lifecycle.json` 的 `previewDownloadUniqueness`。
- **B 首次空缓存**：T 首屏 8 张预览均 202 pending 后回退原图，故首屏仍解码 8 张 3200×2400（与 B 相同），后台生成完成后才缓存预览；首次打开时间变慢（+40.21%）。
- **E B 的 verify/取消**：B E `verifyReads` 21/20/20（中位 20），`cancelledRequests` 3/3/1（1 个 SSE 中止 + 2/2/0 个 verify 中止）；T E `verifyReads` 12/17/9（中位 12），`cancelledRequests` 8/9/8（1 个 SSE 中止 + 7/8/7 个 verify 中止）。中止不计入 `failedRequests`。

## 8. 后台生成成本（`background-generation-cost.json`，样本外独立实测 T）

独立脚本 `phase4a2_gen_cost.py`（同样运行于系统 Python 3.12.10 / Pillow 12.2.0）在清空 T 派生缓存并重启后端后，真实打开 A-empty/B 场景，首屏就绪后继续用真实 HTTP 轮询 `/image-preview?tier=512` 至全部 200，同时由 hook 记录完整生成/摘要/源读取成本：

| 场景 | 生成数 | 单张耗时 | 合计耗时 | 合并/失败/峰值 | 全部 200 距点击 | 距首屏就绪 | 源读取 | 摘要读取（digestCalls） | 缓存结果 |
| --- | ---: | --- | ---: | --- | ---: | ---: | ---: | ---: | --- |
| A-empty | 1 | 172 ms | 172 ms | merged 1 / 0 失败 / peak 1 | 988.92 ms（openToReady 667.04 ms） | +321.88 ms | 4,866,244 B | 9,732,488 B（4 次） | entries 1 / 21,938 B |
| B | 8 | 141–172 ms（[156,141,141,156,172,157,156,156]） | 1,235 ms | merged 2 / 0 失败 / peak 1 | 2,811.66 ms（openToReady 1,743.96 ms） | +1,067.69 ms | 38,826,602 B | 92,205,543 B（38 次） | entries 8 / 205,017 B；hits 12 / misses 10 / stores 8 |

- 该补测为独立单次运行，`openToReadyMs`（667.04 / 1,743.96）与正式 3 次中位（718.38 / 1,444.85）不同，不混用；生成耗时/源读取/摘要读取/合并/峰值来自完整生命周期 hook 窗口。
- 正式样本窗内 hook 只观察到部分生成（A-empty r1 1 个 156 ms；B r1 3 个 516 ms、r3 5 个 890 ms；r2 hook 缺失），故正式 `performance-T.json` 的 `previewGenerationCount` 中位（A-empty 0、B 4.0）**不是**完整生成数；完整生成数见上表（A-empty 1、B 8）。
- 首次无预览打开时，T 的显示路径是 202 合法回退原图（不被后台生成阻塞）；后台生成/源读取成本真实存在，不能写成“首次无预览没有后台生成/读源成本”。

## 9. 解码、资源与缓存生命周期（`cache-lifecycle.json`）

- **解码证据（真实浏览器 observer）**：
  - A-ready/C：B `decodesMaxDimGt1024=8`（8 张 3200×2400 封面）+ 1 张页面标志图（640×478，≤1024）；T `decodesMaxDimGt1024=0`、`decodesMaxDimLe1024=9`（8 张 512×384 封面 + 标志图）。两版 `elementDecodes` 均 9、`imageDecodeCount` 均 9，但解码尺寸完全不同。
  - A-empty/B：T 首屏回退原图，故 T 与 B 均 `decodesMaxDimGt1024=8`；这是首次无预览的合法回退，不是“已有预览仍解码原图”。
  - E：B `elementDecodes` 25/25/25（其中 >1024 为 24/24/24），`createImageBitmap` 12/12/14 次、输出全为 3200×2400（输入为 2.4 MB 原图 Blob）；T `elementDecodes` 29/29/27（>1024 为 0/0/0，全部 ≤1024），`createImageBitmap` 11/11/10 次、输出仅 128×96 与 256×192（输入为 3–10 KB 预览 Blob）。T 的 `imageDecodeCount` 总数（40/40/37）与 B（37/37/39）相近，但高清位图解码从 B 的 24 个 3200×2400 + 12–14 个 3200×2400 bitmap 降为 0；**减少的是解码尺寸/高清位图数量，不是解码调用总数**。
  - 截图对（13 图，含特殊夹具）：B normal `decodesMaxDimGt1024=28`、T normal `0`（`screenshot-manifest.json` 的 `info.p42Decode`）。
- **ObjectURL/Blob 生命周期**：A-ready B 创建 8 个 blob URL（active 8、peakActive 8、activeBytes 19,464,976 B，8 个 ≥1 MB）；T 创建 8 个（active 8、activeBytes 175,504 B，8 个 <1 MB）。C B activeBytes 19,413,301 B vs T 205,017 B。A/B/C 样本结束时 `revoked=0`（页面仍显示 8 张封面，URL 仍被使用）；未观察到泄漏证据，但页面卸载后的 revoke 计数未记录（新文档替换后旧 realm 不可读）。
- **缓存驻留（T hook `cacheAfter`）**：A-ready entries 1 / 21,938 B；C entries 8 / 205,017 B；E entries 24 / 312,234 B（512/256/128 ×8）；A-empty r1 entries 1 / 21,938 B（r2/r3 窗内 entries 0，生成在窗后完成）；B r1 entries 3 / 73,373 B、r3 entries 4 / 100,406 B（r2 hook 缺失）。均远低于 256 MiB 磁盘上限（`max_bytes=268,435,456`）。
- **淘汰未触发**：真实浏览器夹具（8×2.43 MB 原图约 19.4 MB、预览 ≤0.31 MB）低于 64 MiB 池预算/128 条与 256 MiB 磁盘预算；`cacheStatsDelta.evictions` 观测全为 0，`evictionsTriggered=false`。LRU 淘汰/损坏/原子性由定向单元测试注入小预算覆盖，**不是**真实浏览器实测。
- **内存快照（raw `memory`，已汇总到 `cache-lifecycle.json`）**：正式样本 JS heap used B 9.2–25.2 MB、T 12.2–39.2 MB；DOM 节点 B 892–3,409、T 938–4,998；后端进程树 RSS B 166.4–168.3 MB、T 139.6–179.0 MB（进程树求和，非独占；含共享/临时波动）。T 的 JS heap 反而更高、RSS 区间重叠，**不能宣称总内存显著降低**；可解释的结构性降低是封面/ Lite 解码位图尺寸（见上）。
- **租约/池内部统计未暴露**：真实浏览器未读取前端池内部 `previewHits/previewCoalescedJoins/evictions/released` 等计数器（生产代码无调试接口）；生命周期证据来自网络、缓存 hook、ObjectURL/解码 observer 与定向单元测试。

## 10. 截图（`screenshots/` + `screenshot-manifest.json`）

- 共 8 张 PNG（B/T 各 4，1656×1026，DPR 1，合成夹具，无真实用户数据/令牌）：`B-01-normal.png`、`T-01-normal.png`、`B-02-lite-zoomout.png`、`T-02-lite-zoomout.png`、`B-03-restored.png`、`T-03-restored.png`、`B-04-detail-long.png`、`T-04-detail-long.png`。
- 截图板面含 8 张普通高清 + portrait、long、transparent、exif、text、lines 特殊夹具（13 张图卡）。`01-normal`：B 封面 3200×2400、T 封面 512×384（`screenshot-manifest.json` 的 `info.sampleImgs`）；`02-lite-zoomout`：两版 Lite 均绘制 14 张图卡、DOM 图卡 0；`03-restored`：两版封面恢复完整（`restoredOk=true`）。
- **重要更正**：`04-detail-long` 的 `detailInfo` 为 `null`（B/T 均如此），画面与 `01-normal` 相同——截图脚本未成功打开长图详情（未找到/未点中兜底眼睛按钮），**没有**详情原图截图。`screenshot-manifest.json` 的 `note` 中“detail-long clicks fallback eye”与事实不符。
- **覆盖缺口**：无独立透明背景、EXIF 旋转、长图/竖图、文字/细线、详情完整原图的专项截图；这些夹具仅出现在 normal/lite/restored 整板截图中（透明/EXIF/文字/细线在整板可见，但无放大对照与像素级断言）。截图仅作定性视觉参考，未做像素 diff。

## 11. 目标对照（A 硬性 / B 体验）

| 目标 | 结果 | 判定 |
| --- | --- | --- |
| A① 已有预览普通卡不默认读全量原图 | A-ready/C/E T `fullContentReads=0` vs B 1/8/8 | **达成** |
| A② 同图八卡同档一次有效读取；未命中完整原图≤1 | A-ready T 预览 200=1（8 卡共享）；A-empty T 完整原图=1、pending=1 | **达成** |
| A③ 已有预览八图传输降 ≥70%（理想 ≥85%） | A-ready −99.10%；C −98.94%；E −98.34% | **达成**（含理想） |
| A④ 平移返回额外完整原图读取=0 | D 未采 | **未验证** |
| A⑤ 两轮缩放累计完整读取≤12、已有预览目标 0 | E T 0（B 8） | **达成** |
| A⑥ 不得同一内容同档重复生成和下载 | 生成未重复（E 窗内 0；gen-cost 合并 2）；但 E T 同附件同档预览重复下载 3–4 次/样本（24–25 次 200，20–21 唯一对） | **未完全达成**（下载重复；A-ready/C/B 无重复） |
| A⑦ 缓存/租约/任务/连接生命周期正确 | 缓存 entries/hits/misses/stores、URL 创建/活跃、无失败请求、无淘汰；池内部租约统计未暴露；真实浏览器未触发淘汰 | **部分验证**（单元测试覆盖；真实浏览器未全量验证） |
| A⑧ 不写新业务数据、无视觉回归 | `boardWrites=0`、`metadataReads=0`；截图 normal/lite/restored 定性一致；无像素 diff；详情截图未打开 | **部分验证**（无业务写入有据；视觉仅定性） |
| B① 已有预览八图就绪降 ≥25% | A-ready −0.27%；C −9.45%；E open −18.72%；E zoomReturn −4.39% | **未达** |
| B② 首次无预览打开增幅 ≤+10% | A-empty +42.42%；B +40.21% | **未达** |
| B③ 连续缩放流畅度无可重复明显退化 | E Lite 就绪 −35.67%/−36.66%、zoomIn1 −27.62%、zoomIn2 −4.39%；未采 rAF 帧时间/长任务 | **部分验证**（阶段就绪无退化；帧级流畅度未测） |
| B④ 后台生成不明显影响输入延迟/主线程/持续高资源 | gen-cost 峰值 1、合并 2、0 失败；未测输入延迟/主线程阻塞/持续 CPU | **部分验证** |
| B⑤ 浏览器/后端总内存可解释降低并检查生成峰值 | 生成峰值 1；raw 内存快照 T heap 更高、RSS 区间重叠；无独占内存测量 | **未证实显著降低**（仅结构性解码尺寸降低） |
| B⑥ 确实减少前端完整高清位图解码数量 | A-ready/C T `decodesMaxDimGt1024=0` vs B 8；E T 0 vs B 24（element）+ bitmap 输出 128×96/256×192 vs 3200×2400 | **达成** |

## 12. 限制与未验证边界

- **体验时间目标未达**：A-empty +42.42%、B 首次 +40.21%（超过 ≤+10%）；A-ready −0.27%、C −9.45%、E 放大恢复 −4.39%（不足 ≥25%）。传输/完整读取/高清解码硬性目标达成；体验时间目标不能宣称达成。
- **真实浏览器性能未覆盖**：D/F/G/H 未做正式采集（时间/资源不足）；仅由定向/独立单元测试与截图对部分覆盖。G 的详情原图、透明/EXIF/长图竖图/文字线条无真实浏览器性能数据；截图 `04-detail-long` 未打开详情。
- **A⑥ 重复下载**：E T 两轮缩放中同一附件同档位预览被重复下载（3–4 次/样本）；服务端未重复生成。该硬性目标在 E 未完全满足，需在最终结论中如实列出（不能宣称全部硬性目标达成）。
- **系统负载未采样**：raw 无 CPU/可用内存样本；计划中的 CPU>70%/可用<4GiB 无效规则未执行；`valid=true` 仅功能有效。
- **B 无 hook；T B 场景 r2 hook 缺失**：B 的 hook 派生字段为 null（未观测，不是 0）；T B 场景 hook 派生中位数基于 2/3 样本。`peakConcurrentGenerations` 为进程级 `generatePeak`（1），不是窗内峰值。
- **hook 窗口**：正式样本 hook 截至 ready+0.2 s；后台生成继续到窗后，正式 `previewGenerationCount`/`generationDurationMsTotal`/`sourceReadBytes`/`digestReadBytes` 是窗内部分观察；完整成本见 `background-generation-cost.json`。
- **E 预热不对称与 r1 verify 边界**：T 预热 512/256/128；B 无预热；E T r1 总 verify 12 而阶段合计 11（1 个 1,017 B 响应在阶段窗外）。
- **解码口径**：`elementDecodes` 含 1 张页面标志图（640×478）；`imageDecodeCount` 总数两版相近，不能直接用总数比较；以 `decodesMaxDimGt1024`、封面 naturalWidth/Height、`createImageBitmap.outputs`、`previewByTier` 为证。
- **内存**：raw 有 JS heap/DOM/后端进程树 RSS 快照，但未进入紧凑 performance JSON（已汇总到 `cache-lifecycle.json`）；RSS 为进程树求和、非独占；T heap 更高、RSS 区间重叠，不能宣称总内存显著降低。
- **缓存淘汰未触发**：真实浏览器夹具低于预算；LRU 淘汰/损坏/原子性由定向单元测试注入小预算覆盖。池内部租约/命中统计未暴露。
- **截图**：8 张仅覆盖 normal/lite/restored 三种状态（04-detail-long 未打开详情，与 normal 相同）；无独立透明/EXIF/长图竖图/文字细线/详情原图截图；无像素 diff。
- **样本量**：每场景 3 个正式中位、Windows 共享桌面短时；不做统计学显著性结论；外部负载/热缓存可能影响绝对值，均保留逐样本原值。
- **未做**：Windows Tauri Release 重打包/实机验收（未重建 sidecar/PyInstaller；Pillow 在 onefile 打包中的实际收集与运行未实测）、NSIS 安装包/安装升级、macOS/Linux、真实多用户/网络故障注入、60 分钟耐久、真实模型调用、全量测试/CI。
- **环境**：正式 probe/后端实际用系统 Python 3.12.10 + Pillow 12.2.0（非 A2 venv 3.11.16 + Pillow 13.0.0）；若需验证 venv/Pillow 13 行为需用 venv 重跑（本轮未做）。
- **summarize 已知字段缺口（未改数据，保持 F 复算一致）**：`phase4a2_summarize.py` 的 `sample_metrics` 对 E 读取 `s.get("p42")`，但 E 的 p42 在 `memory.p42`，故 `performance-B/T.json` 的 E 行缺 `elementDecodes`/`imageDecodeCount`/`decodesMaxDimGt1024` 等解码字段；`originalScaleDecoded`/`previewScaleDecoded` 为旧键名（observer 实际输出 `decodesMaxDimGt1024`/`decodesMaxDimLe1024`），恒为 null；`peakConcurrentGenerations` 映射自 `peakConcurrentGenerationsFromProcess`；`hookAvailable`/缺失样本、`cancelledRequests` 的 SSE/附件中止拆分、内存快照未进入紧凑行。为不破坏 F 已完成的 778 项/658 项复算，本轮**未重生成** `performance-B/T.json`/`performance-summary.json`/`environment.json`/`build-identity.json`；上述缺口由本 README 与新增 `cache-lifecycle.json` 补充说明。后续若重跑 summarize，建议修正 E p42 来源、改用新解码键名并标注 hook 覆盖 n。

## 13. 产物清单

- 本文件 `README.md`；主报告 `../phase4a2.md`；独立复核 `independent-review.md`（F）。
- `performance-B.json`、`performance-T.json`（逐样本 formal/warmup 紧凑行 + rawSamples + medians + n；F 复算一致）、`performance-summary.json`（comparison/thresholds；F 复算一致）、`environment.json`、`build-identity.json`。
- `background-generation-cost.json`（后台生成成本补测）、`cache-lifecycle.json`（缓存/URL/解码/内存/hook 覆盖/SSE 与取消拆分/重复下载；由 `scripts/phase4a2_cache_lifecycle.py` 从 raw + gen-cost 只读生成）、`screenshot-manifest.json`、`screenshots/`（8 PNG）。
- 脚本：`scripts/phase4a2_fixtures.py`、`phase4a2_instrument.py`、`phase4a2_runtime.py`、`phase4a2_probe.py`、`phase4a2_summarize.py`、`phase4a2_gen_cost.py`、`phase4a2_screenshots.py`、`phase4a2_cache_lifecycle.py`、`phase4a2_independent_checks.py`（F）。
- 本地忽略目录（不入库）：`D:\qio-dev\QIO_Phase4A2_Acceptance\probe-formal-2\`（raw.json、fixtures、backend-data、hook-stats、logs、warm-*.json）、`gen-cost-1\`、`shots-1\`。

## 14. 复跑命令

```powershell
$py = "C:\Users\zxy\AppData\Local\Programs\Python\Python312\python.exe"  # 正式 run 实际使用的系统 Python 3.12.10（Pillow 12.2.0）
$data = "D:\qio-dev\worktrees\qio-p4a2-lead\docs\performance\phase4a2-data"
$out  = "D:\qio-dev\QIO_Phase4A2_Acceptance\probe-formal-2"

# 1) 正式 B/T 采集（A-empty/A-ready/B/C/E；每版本每场景 1 预热 + 3 正式；约 3 分钟）
& $py "$data\scripts\phase4a2_probe.py" --formal --scenarios A-empty,A-ready,B,C,E --out $out
# 2) 汇总（生成 performance-B/T.json、performance-summary.json、environment.json、build-identity.json）
& $py "$data\scripts\phase4a2_summarize.py" --raw "$out\raw.json" --out $data --label formal-2
# 3) 后台生成成本补测（独立单次；写 gen-cost-1\gen-cost.json，再复制为 background-generation-cost.json）
& $py "$data\scripts\phase4a2_gen_cost.py"
# 4) 截图（B/T 各 normal/lite/restored/detail-long；注意 detail-long 实际未打开详情）
& $py "$data\scripts\phase4a2_screenshots.py"
# 5) 缓存/解码/资源生命周期证据（只读 raw + background-generation-cost.json）
& $py "$data\scripts\phase4a2_cache_lifecycle.py" --raw "$out\raw.json" --gen-cost "$data\background-generation-cost.json" --out $data
# 6) F 独立复算（应 exit 0、0 不一致）
& $py "$data\scripts\phase4a2_independent_checks.py" recompute --data-dir $data
```

说明：`phase4a2_probe.py` 的 `--out` 默认是 `probe-core-1`，正式 run 用 `--out ...\probe-formal-2`；`phase4a2_gen_cost.py`/`phase4a2_screenshots.py` 的输出目录为脚本内常量（`gen-cost-1`/`shots-1`）。重跑前确认无残留 uvicorn/Edge 进程；正式 run 需独占窗口。

## 15. 施工边界与提交

- 本目录由 Agent E 负责；正式 probe/summarize/gen-cost/screenshots 由 Lead 接管基于 E 的 `phase4a2_runtime.py`/`phase4a2_instrument.py` 编写并运行；F 独立复核。E 在实采后核对数据、补全本 README 与 `cache-lifecycle.json`/`phase4a2_cache_lifecycle.py`，未改生产代码、未改 F 已复算的 performance JSON。
- 所有提交带 `[skip ci]`；不 push（由 Lead 决定）；未改 CI/版本/DB 迁移/模型/视觉样式/package.json。
- 以上实测仅代表本机隔离环境与本轮采集时间；最终生产 T 源码 e70f0dc2（前端 dist 源码树 f9bccfb4、后端 e70f0dc2）在正式采集后未再改动生产文件。
