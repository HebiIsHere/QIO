# Phase 4A2 按需多清晰度图片预览 — 测量方案、B/T 实测与资源证据（冻结草案 v1）

本目录是 QIO 0.3.8 Phase 4A2 的 B/T 真实浏览器实测、截图与生命周期证据。
主报告见 [phase4a2.md](../phase4a2.md)（Lead 撰写），独立复核见 [independent-review.md](independent-review.md)（Agent F 撰写）。
本文件先冻结测量方案，再在正式采集后补入结果、逐样本数据、限制与复跑命令。

## 1. 结论摘要（待正式采集后填写）

- 状态：**方案与探针编写阶段**；尚未构建 T 前端 dist，尚未运行正式样本。本文件中的“待填”项在 T 冻结并实采后更新。

## 2. 版本管理（B / T / H）

- **B 基线**：`5996e4a4c6e5c5c5e58ca2aa56c0d7c32329fb9f`（A1 已验收生产，分支 `perf/qio-038-phase4a1`）。
  - 前端 dist：复用 `D:\qio-dev\QIO_Phase4A2_Acceptance\build\dist-B-5996e4a4`（由 Lead 批准在独占窗口构建一次）。
    实测 429 files / 20,155,181 B / 树哈希 `2fe7e10ee6e311ab82005854159bd25176ae5ee9245c7060416462433596a6fb`（算法见 §4）。**不重复构建**。
  - 后端源码：`D:\qio-dev\worktrees\qio-p4a1-lead\backend\src`（HEAD 干净，恰为 `5996e4a4`），独立 uvicorn 进程、独立临时数据目录、独立端口。
  - 注意：`QIO_Phase4A1_Acceptance\build\dist-B`（429 / 20,114,318 B / `015b13e3…`）对应 Phase 3B 基线 `6cf0415e`，不是 `5996e4a4`，**不用于本轮**。
- **T 候选**：A2 最终生产提交（实施/修复定稿后由 Lead 冻结并给出哈希；其后仅测试/文档）。
  - 前端 dist：冻结后由 Agent E 在独占窗口用共享 `D:\qio-dev\worktrees\qio-p4a2-lead\frontend\node_modules` 一次性 `npx vue-tsc --noEmit` + `npx vite build` 得到 `D:\qio-dev\QIO_Phase4A2_Acceptance\build\dist-T-<tsha>`；记录文件数/字节/树哈希；同版本不二次构建。
  - 后端源码：`D:\qio-dev\worktrees\qio-p4a2-lead\backend\src`（冻结提交），用 A2 共享 venv（`backend\.venv\Scripts\python.exe`，3.11.16 + Pillow），独立临时数据目录/缓存/数据库/端口。
- **H 最终文档提交**：README/JSON/截图定稿后的提交，记录于 `build-identity.json` 的 `finalDocsCommitH`；不含生产改动。
- **B/T 严格匹配**：B 只用 B dist + B 5996e4a4 后端；T 只用 T dist + T 冻结后端。**禁止共用新版后端冒充 B**；两者各自独立数据目录与端口，不同时运行、不共享 SQLite/缓存。
- **测量顺序资源纪律**：同一时间全局仅一个高资源任务（浏览器采集 / 生产构建 / 大批夹具生成 / 后端性能采集）。每次启动前检查本机 CPU/内存/进程并向 Lead 申请独占窗口；结束后停止自身进程。

## 3. 实验环境（待正式采集核对）

- Windows x64；探针 Python：系统 `C:\Users\zxy\AppData\Local\Programs\Python\Python312\python.exe`（3.12，Pillow 12.2.0 / Playwright 1.60.0 / psutil 7.2.2 / numpy 2.4.5）。
- 浏览器：本机 Microsoft Edge `159.0.4402.55`，Playwright `chromium.launch(executable_path=msedge.exe, headless=True)`，独立临时 profile。
- 视口 1656×1026 CSS px、DPR 1（与 A1 可比；实测 `.board-viewport` 约 1600×900）。
- 隔离真实 uvicorn 后端 + 临时 SQLite + 真实上传接口写入的合成夹具；`QIO_DEV_INSECURE=1` 仅本机 harness 传输（与 A1 相同）；无真实模型、无外网。
- 后端独立观察：在探针临时目录生成启动 wrapper（不写入仓库/生产代码），通过 `QIO_P4A2_HOOK_DIR` + `sitecustomize.py` 仅在隔离后端进程内运行时 monkeypatch 包装（不改生产文件、不持久化调试接口）：
  - 包装 `agent.services.image_preview.generate_image_preview`（若实际导出名/位置不同按最终落盘对齐）：记录真实调用次数、开始/结束单调时间、源字节数、tier、结果输出字节数、异常、并发峰值；
  - 包装 `agent.services.attachments.resolve_verified_image_snapshot`、`agent.services.file_identity.digest_open_file` 及底层 IO 打开：记录每次请求/verify/后台生成导致的内容读取调用、读取字节（源/digest）、完整捕获 vs 仅摘要、并发/峰值；
  - 读取缓存/调度器 `stats()/snapshot()`（`image_preview_cache.ImagePreviewCache`、`image_preview_scheduler.ImagePreviewScheduler` 最终落盘类名/方法名以实际为准），再与浏览器网络事件交叉核对。
  - 口径说明：`verify=1` 的 HTTP 响应很小，但后端若要确认内容版本仍须读取摘要（`digestReadBytes`），**不把 verify 当作零读盘**；Range 普通读取按 A1 R7 不摘要素材（实测单列）。

## 4. 构建身份与哈希

- 树哈希算法：`sha256(concat(relpath + NUL + sha256(file) + newline))`，文件按相对路径排序（POSIX 分隔）。
- 每个版本记录 dist 文件数/字节/树哈希、`index.html` 摘要、后端源码 `git rev-parse HEAD`（及工作树是否干净/差异摘要）、后端 venv Python/关键包版本、启动命令、数据目录布局。
- 探针启动时校验静态服务器返回的 `index.html` 与 dist 目录字节一致，并在每个样本记录 `version`/`distTreeSha256`/`backendCommit`。

## 5. 场景（任务十五 15.4 / A2 契约）

夹具（`scripts/phase4a2_fixtures.py` 生成，高清夹具与缓存不入库，仅提交脚本与摘要）：8 张不同 3200×2400 JPEG（seed 4100+i、noise 9000+i，左上角各自独有索引色带）、portrait 2000×3000 JPEG、long 1200×6000 JPEG、transparent 1800×1200 RGBA PNG、exif-rotate 1800×1200（EXIF Orientation=6，显示 1200×1800，四色块+黑箭头）、text-sheet 1600×1200 文字/细线 PNG、lines-thin 1600×1200 透明细线 PNG、small-400 400×300 PNG（≤档 → 202 unavailable 回退原图）。真实上传走 `POST /api/attachments/upload`。

| 场景 | 板面与卡尺寸 | 操作与计时 |
| --- | --- | --- |
| **A-empty** 同图八卡·首次空派生缓存 | 8 张 260×195 同引用 `photo-01`（或由 4×2 布局）；无任何已生成预览 | 真实点击互动入口 → 8 卡就绪；首次预览 202 → 回退原图一次、后台生成 512。记录读取/传输/生成。 |
| **A-ready** 同图八卡·已有 512 预览 | 同 A-empty；512 预览已预热 | 真实打开；8 卡全部显示预览；传输与就绪时间对比 B。 |
| **B** 八张不同高清·首次空派生缓存 | 8 张不同 3200×2400，260×195，4×2 全部首屏可见 | 每样本前清空 T `cache/image-previews` 并重启 T 后端（内存索引清空）；确认 B 无派生缓存；真实打开 → 8 卡就绪（预览 202 回退原图 + 后台各自生成 512）。 |
| **C** 八张不同高清·再次打开（新前端页面与池） | 同 B；所需 512 预览已预热（真实 GET `/image-preview?tier=512` 轮询 200，不计时） | 每次样本新文档 `about:blank→应用`（新 JS realm/新池）；真实打开；8 卡显示 512 预览，B 对应场景为 B 场景（无预览端点/无预览）再次打开作对照。 |
| **D** 平移离开真实卸载再返回 | 8 张不同 260×195（两行）+ 下方文字填充卡使板面可滚动平移 | 真实指针上拖约 700 CSS px 使第一行 4 卡卸载；等待；再真实下拖返回；记录返回新增完整原图读取/verify/预览读取与就绪时间。 |
| **E** 两轮缩放 100%→约 29%→100% | 8 张不同 260×195 + 文字填充；512/128 预览已预热 | 真实滚轮缩小到 ≈0.29（Lite 轻量层用 128 档解码绘制）→ 放大回 1.0 → 再缩 → 再放；记录各阶段图片传输、浏览器解码（createImageBitmap/Image）计数与就绪。 |
| **F** 连续快速缩放临界往返 | 8 张不同 260×195 + 文字填充；512/256 预览已预热 | 真实滚轮/连续快速往返跨过缩放稳定与档位临界（如 1.0↔约 0.72/0.55/0.42/0.29，间隔 <200ms 与恰过 200ms 的组合），观察请求合并/取消/迟到结果不覆盖、无空白闪烁；记录传输与取消并在稳定后采样。 |
| **G** 1200×6000 长图正常封面与完整详情（+竖图/透明/EXIF/文字/线条/小图夹具） | 长图卡约 140×700（极端比例、未自动详情）显示兜底眼睛；竖图 120×180；透明/EXIF/文字/线条/小图固定卡 | 真实点击长图眼睛打开详情 → 详情原图 1200×6000 全分辨率；关闭/重开/恢复；分别核对透明 PNG alpha 背景、EXIF 方向转正、长图/竖图比例、小图 unavailable 回退原图、文字/线条清晰度；记录各步图片接口与解码尺寸。 |
| **H** 约 100 张混合卡压力与资源释放 | 约 100 卡：16 图片卡（8 附件×2 引用）+ 长/竖/透明/EXIF/文字/线条/小图 + 约 80 文字/Markdown/代码卡 | 单次较重；真实打开、平移、滚轮缩放、详情、删除一张重复引用卡后另一引用仍显示；记录 decoder/URL/lease/池统计/后端 RSS/生成峰值/缓存淘汰（若夹具低于预算则如实记录“未触发”）。 |

## 6. 阈值（按 Lead 冻结重述的任务十六原文要点，不得倒推）

### 6.1 A 硬性目标

1. 已有合适预览的普通卡片**不得默认读取全部高清原图**。
2. 同图八卡同档只产生**一次**有效图片内容读取；预览未命中时完整原图读取**最多一次**。
3. 已有有效预览的八张高清普通显示，**图片实际传输总量**相比 B 至少降 **70%**（理想 **≥85%**）。
4. 同 A1 夹具/预算内平移返回额外完整原图读取 = **0**。
5. 两轮缩放往返不破坏 A1 累计完整读取 **≤12** 目标；已有足够预览的标准缩放场景目标 **0 次新增完整原图读取**。
6. **不得同一内容同一档位重复生成和下载**。
7. 缓存/租约/任务/连接生命周期正确。
8. 不得新业务数据写入或视觉回归。

### 6.2 B 体验目标

1. 已有预览时八图全部就绪时间目标相比 B 降 **≥25%**。
2. 首次无预览打开全部图片就绪时间中位数原则上不比 B 增加 **>10%**。
3. 连续缩放流畅度无可重复明显退化。
4. 后台生成不明显影响输入延迟/主线程阻塞/持续高资源。
5. 浏览器/后端总内存可解释降低且检查生成峰值。
6. 确实减少前端完整高清位图解码数量，不只减 HTTP 字节。

> 说明：以上仅复述 Lead 提供的冻结要点；探针与汇总只如实记录观测值与是否满足，不调整阈值。

## 7. 样本与有效性规则

- **主场景 A-empty、A-ready、B、C**：每版本 1 预热 + 3 正式；顺序 `B warm → T warm → B1 → T1 → T2 → B2 → B3 → T3`（交替，防止漂移/顺序偏置；A1 同序列）。
- **定向场景 D、E、F、G**：每版本各至少 1 次（T 与 B 均测；按资源窗口可追加）；**H** 单次（较重，按窗口运行）。
- **首次生成场景（A-empty、B）**：T 每个样本（含预热）前清空 T `backend-data/cache/image-previews/`（实测确认空）并重启 T 后端进程清内存索引与调度器；确认 B 数据目录不存在派生预览目录/文件（B 后端无该功能，每样本前同样断言）。样本起始缓存初态记入样本与汇总（`cacheInitial`）。
- **已有预览场景（A-ready、C、D、E、F、G、H）**：正式计时前用真实 HTTP `GET /api/attachments/{id}/image-preview?tier=<T>` 重复轮询直到 200 并核对 `previewWidth/Height`，使该场景所需档位在浏览器侧“未测量时间”内完成且缓存命中；记录哪些附件/档位已预热（`previewWarmState`）。B 对同一请求返回 404（无该端点），不计为失败，也不影响 B 原图读取；B 等待同一夹具的上传/准备完成以对齐初态。该预热不计时，不混入样本。
- **每样本记录**：orderIndex、scenario、version、warmup/round、起止时间、有效性与原因、原始计时、原始网络事件汇总、逐请求明细（可紧凑）、解码计数、后端观察、内存/进程快照、缓存初态/结束态、板面状态摘要。
- **统计**：逐样本原始值 + 中位数（n=正式有效样本数）+ 变化百分比 `(T-B)/B*100%`；不包装显著性（不做显著性宣称）。
- **无效与补测**：样本期间系统 CPU >70%、可用内存 <4 GiB 或出现 20% 级别异常抖动（如采样发现资源争用/其它高负载任务/后台进程介入），标记为无效并整样本补测；预热不计入中位数；每样本保存原始值，不删除无效记录（在汇总中列明原因）。
- **页面/池重置**：每个样本 `about:blank → 应用 URL /#/ ` 新文档（新 JS realm，模块级资源池清空），样本内不刷新不重启浏览器/上下文；后端板面状态用 PUT 重置（不计时）。首次生成场景额外重启 T 后端。

## 8. 指标与观测口径

浏览器侧（Playwright 网络事件，独立于应用计数器，统计后端端口的全部 `/api/attachments/...` 与板面接口）：
- `fullContentReads` / `fullContentBytes`：`GET /api/attachments/{id}/content`（无 `verify`、无 Range 响应 200）次数与字节。
- `rangeContentReads` / `rangeContentBytes`：带 Range 头或 206 响应（单列）。
- `verifyReads` / `verifyBytes`：`GET .../content?verify=1`（任意状态；另记 statuses/unchanged）。
- `previewReads` / `previewBytes` / `previewPending`：`GET .../image-preview?tier=T`，200 次数/真实响应字节（含每个 202 pending/deferred/unavailable 计数；分别按档位/202 状态细分）。
- `legacyPreviewReads` / `legacyPreviewBytes`：旧 `/preview` JSON 接口（与 A2 新 `/image-preview` 分开）。
- `metadataReads`：`GET /api/attachments/{id}`（单数，不含预览）；`otherImageReads`：其他附件/图片相关路径。
- `totalImageTransferBytes`：上述所有图片相关响应（content 完整/Range/verify + image-preview 200/202 + /preview + metadata）实际字节之和；流式响应以实际读取的 body 长度计（或 Content-Length）。
- `previewGenerationCount`：浏览器收到的 `image-preview?tier=T` **200 不同 (attachmentId,tier) 唯一命中**（以及后端观察的真实生成次数）；生成耗时/源读取/摘要读取由后端 hook 独立给出（见 §3）。
- `cancelledRequests`：`requestfailed` 且为 abort/cancel 类；`failedRequests`：其他失败或 ≥400（B 对 `/image-preview` 的 404 单独归类为 `previewEndpointUnsupported`，不计失败；探针传输 `QIO_DEV_INSECURE=1`）。
- `boardWrites`：板面状态 PUT/PATCH 等写入次数；样本前后业务摘要对比 `noExtraBoardWrite` / `sameBusinessStateAsReset`。
- **浏览器解码**：页面加载前注入只读 observer（Playwright `add_init_script`，不改生产文件）：包装 `window.createImageBitmap`（记录入参 Blob/尺寸/返回 bitmap 的 width×height、耗时、成功/失败；用于封面与 Lite 缩略图解码）、`HTMLImageElement.prototype.decode` 与 `new Image()`/`img.onload` 路径、`URL.createObjectURL/revokeObjectURL`（按 Blob 类型/大小分类、活跃数、按组件/调用栈要点归类为原始负载/预览/其他）、`ImageBitmap.prototype.close`；DOM 查询 `img[data-im="card-cover-img"]`/`img[data-im="card-image-detail-img"]` 的 `naturalWidth/naturalHeight`、`src` blob 数、`dataset`；结合卡片 `meta.display`、卡尺寸、详情自然尺寸、像素/颜色/alpha/方向采样确认封面实际使用的是 512×384 等预览而非 3200×2400 原图；Lite 画布按卡区域采样图像颜色证据。
- **资源与生命周期**：`URL.createObjectURL/revokeObjectURL` 计数与未释放数、DOM img/ObjectURL 数、CDP `Runtime.getHeapUsage` / `Memory.getDOMCounters` / `Performance.getMetrics`、浏览器进程树 RSS 与后端进程树 RSS（psutil 求和，注明非独占）、池/调度器/缓存 stats（后端 hook/诊断；前端不暴露生产全局统计时，以网络事件+DOM+decoder observer+blob/URL 计数间接推导，并用单元测试覆盖内部淘汰等）。
- **无空白/闪烁/低清迟到覆盖**：样本关键阶段用 `requestAnimationFrame` 连续采样可见图片卡的 `<img>` 状态（src/blob、naturalWidth/Height、是否已解码、当前渲染 src 与尺寸）、`img.complete`、可见像素/颜色摘要（canvas 采样或截图对比），记录是否出现空 src/自然尺寸 0/黑帧/回退原图后再覆盖；快速缩放 F 重点记录每次状态切换的时序与最终稳定态。

## 9. 截图

`screenshots/` 至少 8 类（B/T 相同夹具/卡尺寸/缩放/视口，脱敏：仅合成夹具、无令牌/路径/个人数据）：普通高清卡（B 原图 vs T 预览）、缩小后 Lite、放大恢复、透明背景、EXIF 旋转、长图/竖图、详情完整原图、文字/细线条图；文件名含版本与阶段，并记录尺寸/哈希/说明于 `screenshot-manifest.json`（或环境 JSON）。不提交高清夹具、完整缓存、原始日志、token。

## 10. 产物清单

| 文件 | 内容 |
| --- | --- |
| `scripts/phase4a2_fixtures.py` | 确定性合成夹具生成（只提交脚本/摘要） |
| `scripts/phase4a2_probe.py` | 真实 Edge + 隔离真实 B/T 后端探针（A–H；网络/解码/进度/后端 hook/截图/资源） |
| `scripts/phase4a2_summarize.py` | 从 raw.json 生成紧凑逐样本 JSON、中位数、汇总与环境/构建/生命周期 JSON |
| `performance-B.json` / `performance-T.json` | 每版本逐样本原始指标/中位数/预热/H 与定向样本 |
| `performance-summary.json` | B/T 中位数对照、变化百分比、目标对照、逐样本 |
| `environment.json` | 机器/浏览器/视口/夹具/上传/样本顺序/口径/限制 |
| `build-identity.json` | B/T 提交、dist 树哈希/文件数/字节、后端源码与 venv、H |
| `cache-lifecycle.json` | 缓存初态/命中/淘汰/生成峰值/URL/Blob/租约占位与未触发项说明 |
| `screenshots/` | 8 类关键截图 + 清单 |

原始 `raw.json`、后端 SQLite、合成高清夹具、浏览器 profile、启动 wrapper 与运行日志保存在本机忽略目录 `D:\qio-dev\QIO_Phase4A2_Acceptance\probe-*`，不提交仓库。

## 11. 复跑命令（正式采集后按实际参数补全）

```powershell
# 1) 生成夹具（仅首次/换目录时；高资源任务，需独占窗口）
& C:\Users\zxy\AppData\Local\Programs\Python\Python312\python.exe docs/performance/phase4a2-data/scripts/phase4a2_fixtures.py --out D:\qio-dev\QIO_Phase4A2_Acceptance\probe\fixtures
# 2) 真实浏览器 B/T 探针（需先准备 dist-B / dist-T；高资源任务，独占窗口）
& C:\Users\zxy\AppData\Local\Programs\Python\Python312\python.exe docs/performance/phase4a2-data/scripts/phase4a2_probe.py --out D:\qio-dev\QIO_Phase4A2_Acceptance\probe --mode formal --scenarios A-empty,A-ready,B,C,D,E,F,G,H ...
# 3) 生成紧凑证据
& C:\Users\zxy\AppData\Local\Programs\Python\Python312\python.exe docs/performance/phase4a2-data/scripts/phase4a2_summarize.py --raw D:\qio-dev\QIO_Phase4A2_Acceptance\probe\raw.json --out docs/performance/phase4a2-data ...
```

## 12. 限制与未验证（实采后补全）

- 方案/探针冻结时 T 生产代码尚未全部落盘；最终后端 hook 包装点、stats 字段、T 构建身份以实际落盘对齐后更新。
- 本机为单机共享桌面，CPU/内存采样为整机粗粒度；RSS 为进程树求和，非应用独占内存；不宣称显著性或 60 分钟耐久。
- 夹具总量若低于缓存预算，真实浏览器中缓存淘汰不触发，如实记录为未触发（由定向单元测试覆盖）。

---
（v1 冻结：2026-12-19，方案先行；结果待 T 冻结后正式采集填入。）


---

## 13. 正式实测结果（2026-12-20 补录，Lead 正式采集 + Agent F 独立复算）

正式 raw：`D:\qio-dev\QIO_Phase4A2_Acceptance\probe-formal-2\raw.json`（40 样本：A-empty/A-ready/B/C/E × B/T × 1 预热 + 3 正式；40/40 valid；B/T 交替顺序 `B warm → T warm → B1 → T1 → T2 → B2 → B3 → T3`）。已提交数据：`performance-B.json`、`performance-T.json`、`performance-summary.json`、`environment.json`、`build-identity.json`、`background-generation-cost.json`、`screenshot-manifest.json` 与 `screenshots/`（B/T 各 4 张）。F 独立复算 raw→紧凑 JSON→summary 778 项 0 不一致、`recompute` exit 0，见 `independent-review.md` §7。

| 场景 | 指标 | B 中位 | T 中位 | 变化 | 目标 |
| --- | --- | ---: | ---: | ---: | --- |
| A-empty | openToReadyMs | 504.41 | 718.38 | +42.42% | ≤+10% 未达 |
| A-empty | 完整读取/字节 | 1 / 2,433,122 | 1 / 2,433,122 | 0% | 首次回退原图一次，后台生成 1（+202 pending 1） |
| A-empty | 图片总传输 | 2,433,122 | 2,433,153 | +31 B | — |
| A-ready | 完整读取/字节 | 1 / 2,433,122 | 0 / 0 | −100% | 硬性1 达成 |
| A-ready | 预览读取/字节 | 0 / 0 | 1 / 21,938 | 从无到 1 次 | 8 卡共享同档一次 |
| A-ready | 总传输 | 2,433,122 | 21,938 | −99.10% | ≥70%/≥85% 达成 |
| A-ready | openToReadyMs | 610.54 | 608.87 | −0.27% | ≥25% 降幅未达 |
| B 首次空缓存 | 完整读取/字节 | 8 / 19,413,301 | 8 / 19,413,301 | 0% | 首屏 8 张预览 202 pending 后回退原图 |
| B 首次空缓存 | 总传输 | 19,413,301 | 19,413,549 | +248 B | — |
| B 首次空缓存 | openToReadyMs | 1,030.47 | 1,444.85 | +40.21% | ≤+10% 未达 |
| C 已有预览 | 完整读取/字节 | 8 / 19,413,301 | 0 / 0 | −100% | 达成 |
| C 已有预览 | 预览 200/字节 | 0 / 0 | 8 / 205,017 | −98.94% 总传输 | ≥70%/≥85% 达成 |
| C 已有预览 | openToReadyMs | 1,149.28 | 1,040.68 | −9.45% | ≥25% 降幅未达 |
| E 两轮缩放 | 完整读取/字节 | 8 / 19,413,301 | 0 / 0 | −100% | 新增0/累计≤12 达成 |
| E 两轮缩放 | 预览 200/字节 | 0 / 0 | 24 / 321,457 | 总传输 −98.34% | 达成 |
| E 两轮缩放 | verify 读取 | 20 | 12 | −40% | — |
| E 两轮缩放 | zoomReturnReadyMs | 852.13 | 814.74 | −4.39% | ≥25% 未达，无退化 |
| E 两轮缩放 | Lite 缩小就绪（out1/out2） | 393.52 / 342.03 | 243.21 / 216.63 | −38.2% / −36.7% | 改善 |
| E 两轮缩放 | 原图解码（T normal 样本 p42 分类） | 含 3200×2400 解码 | 0 张 3200×2400（均 ≤1024） | 高清解码显著减少 | 达成（口径见 §14） |

所有正式样本 `failedRequests=0`、`boardWrites=0`，无 `metadataReads`（正式样本内；页面启动期接口除外）。A-ready/C/E 在 T 侧均先用真实 HTTP 预热所需档位（512/256/128）再进行计时，正式样本仅统计 200 命中与必要 verify；B 无预览端点、无派生缓存。

**后台生成成本（`background-generation-cost.json`，样本外独立实测 T）**：A-empty 首次 202 后后台生成 1 个 512 预览：生成耗时 172 ms，从点击到全部预览真实 HTTP 200 约 988.92 ms（后台完成在图片就绪之后）；B 首次空缓存 8 张不同高清：生成耗时合计 1235 ms（单张约 141–188 ms）、自动合并 2 次、并发峰值 1、0 失败，从点击到 8 个预览全部 200 约 2811.66 ms。摘要/源读取由 hook 独立记录：A-empty 源读取 4,866,244 B、摘要读取 9,732,488 B；B 源读取 38,826,602 B、摘要读取 92,205,543 B（这是后台生成一次性成本；后续命中仍需每次 verify 摘要）。

**截图**：`screenshots/B-01-normal.png`、`T-01-normal.png`、`B-02-lite-zoomout.png`、`T-02-lite-zoomout.png`、`B-03-restored.png`、`T-03-restored.png`、`B-04-detail-long.png`、`T-04-detail-long.png`（B/T 同夹具/视口 1656×1026/DPR 1/卡片 260×195；合成夹具、无真实用户数据/令牌）。截图对中 B 普通封面 3200×2400，T 封面 512×384；B normal p42 `decodesMaxDimGt1024=28`，T normal 为 0；两版 Lite 均绘制 14 张图卡、DOM 图卡 0；恢复后两版封面完整；长图详情原图正常。

## 14. 实测限制与未验证边界（最终）
- **体验时间目标未达**：A-empty +42.42%、B 首次 +40.21%（超过 ≤+10%）；A-ready −0.27%、C −9.45%、E 放大恢复 −4.39%（不足 ≥25%）。传输/完整读取/高清解码硬性目标已达成；体验时间目标不能宣称达成。
- **真实浏览器性能未覆盖场景**：D（平移离开再返回真实卸载）、F（连续快速缩放临界往返）、G（长图详情往返性能）、H（约 100 卡压力与资源释放）未做真实浏览器正式采集（时间/资源不足）；仅由定向/独立单元测试（F-C9、F-C3 等）与截图对部分覆盖。G 的详情原图、切换/透明/EXIF/长图竖图/文字线条由测试/截图对验证，但非完整 G 性能测量。
- **未做 Windows Tauri Release 重打包/实机验收**：未重建 sidecar/PyInstaller，Pillow 13.0.0 在 onefile 打包中的实际收集与运行未实测（仅验证 pyproject/uv.lock/许可证/Pillow 在共享 venv 中可用；PyInstaller 通常自动收集 `PIL._imaging` 二进制扩展，但需后续实机确认）。未做 NSIS 安装包、安装升级、macOS/Linux、真实多用户/网络故障注入、60 分钟耐久、真实模型调用。
- **样本量**：每场景 3 个正式中位、Windows 共享桌面短时；不做统计学显著性结论；外部负载/热缓存可能影响绝对值，均保留逐样本原值。B 无后端 hook（旧生产源码无 A2 模块），后端生成/摘要观测仅 T 可用；B 网络统计来自浏览器真实事件。
- **E 剖析口径**：p42 元素解码总数包含页面标志图并在整个浏览器页面生命周期内累计（A/B/C 中两版均约 9）；精确按档位解码量以 `previewByTier`/封面 naturalWidth/截图 p42 分类及 T `decodesMaxDimGt1024=0` 为证，不能直接用 p42 `imageDecodeCount` 总数比较两版。T 的 E 正式样本在预热后命中 512/256/128 已有预览，故 hook 样本窗内生成 0、源读取 0，命中 verify 摘要读取约 97 MiB；首次生成成本已用 `background-generation-cost.json` 单列。后端口径中 verify 小响应 ≠ 零读盘（digest 字节真实计入）。
- **缓存淘汰**：真实浏览器夹具（8×2.43 MB 原图约 19.4 MB、预览 <0.4 MB）低于 64 MiB/256 MiB 上限，未触发真实浏览器 LRU 淘汰；由定向单元测试注入小预算覆盖。H 压力与约 100 卡资源释放未采集。
- **施工边界**：E 原计划由 Agent E 完成正式探针，但其 probe 主体长时间未落盘，Lead 接管基于 E 的 `phase4a2_runtime.py`/`phase4a2_instrument.py` 编写并运行 `phase4a2_probe.py`/`phase4a2_summarize.py`/`phase4a2_gen_cost.py`/`phase4a2_screenshots.py`；E 的 `README.md` 前半部分（§1–§12）仍为方案冻结态，本文件 §13–§14 为最终实采结果与限制，二者合并阅读。已停止的探测进程和本轮自建的残留 uvicorn 已清理；原始 raw/夹具/完整缓存保存在本机忽略目录，未入库。
- 以上实测仅代表本机隔离环境与本轮采集时间；最终生产 T 源码 e70f0dc2（前端 dist 源码树 f9bccfb4、后端 e70f0dc2）在正式采集后未再改动生产文件。
