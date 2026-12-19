# QIO 0.3.8 Phase 4A1 — 互动板图片资源共享验收报告

日期：2026-12-19（Asia/Shanghai）。分支：`perf/qio-038-phase4a1`。基线 B=`6cf0415ed1be449a15841e0572394e5133f96cc9`；生产提交 T=`a66a6863fa9d790d3299c9facc76405265ea3521`；最终文档提交 H 见推送后 `git log`（本报告与数据随后续文档提交到 H）。

完整数据、逐样本原始数值、复跑命令与限制见 [phase4a1-data/README.md](phase4a1-data/README.md)；独立复核见 [phase4a1-data/independent-review.md](phase4a1-data/independent-review.md)。

## 1. 完成情况

| 项 | 结果 | 证据 |
| --- | --- | --- |
| 板级图片资源池（身份/合并/预算/LRU/租约/失效/verify/重试/dispose） | 完成 | `frontend/src/interactive/render/boardImageResourcePool.ts`；池单元测试 47 项 |
| 封面/详情组件共享池化来源，每卡自有 Object URL | 完成 | `CardAttachmentPreview.vue`、`CardInlinePreview.vue`、`BoardCard.vue`、`attachmentPreview.ts`；组件测试 40 项 |
| 轻量缩略图调度器从共享池取源（不再各自 fetch 完整图） | 完成 | `attachmentScheduler.ts`、`BoardCanvas.vue`；调度器集成测试 28 项 |
| 后端图片内容版本头 + 授权后的 `verify=1` 确认端点 | 完成 | `backend/src/agent/api/server.py`、`services/attachments.py`；后端定向 56 passed |
| A 8 卡同附件只读 1 次、字节减少 ≥80% | 达成（1 次，−87.5%） | `performance-summary.json` |
| B 平移卸载再返回 0 次额外完整读取 | 达成（T 0；B 4） | 同上 |
| C 两轮缩放往返完整读取 ≤12（理想 8） | 达成（T 8；B 40） | 同上 |
| D 详情复用有效完整内容、不重复完整传输 | 达成（T 详情 0 次完整读取，4 次 verify；原图 1200×6000） | 同上 |
| E 轻量生命周期检查 | 完成（单元/组件/调度器 + 真实浏览器内存快照 + 桌面删除/退出/重进/清理） | `resource-lifecycle.json` |
| Windows Tauri Release T 实机验收 | 通过（0 页面错误、0 额外完整读取、清理干净） | `desktop-summary.json`、6 张截图 |
| 独立复核 | 完成；满足冻结契约与探针目标，F1–F3 列为后续项 | `independent-review.md` |
| 全量测试/CI、60 分钟耐久、NSIS 安装包、真实模型 | 未运行/未验证 | 见限制 |

## 2. 实际改动

- **新增资源池** `frontend/src/interactive/render/boardImageResourcePool.ts`：键=`boardId + accessScope + attachmentId`（不含 token/cardId/版本/几何）；同键在途读取合并；64 MiB 预算 / 128 条目 LRU（只淘汰无引用条目）；每消费者租约与 `sizeLimitBytes`；新鲜窗口 300 ms 内直接命中，否则 `verify=1` 确认权限与内容版本；`unchanged=false` 重取并广播 `changed`；终态 401/403/404/409(pending_approval) 写阻塞墓碑并失效租约，显式 `retryAttachment` 才重试；瞬时错误可恢复；`dispose` 中止在途、拒绝等待者、丢弃迟到结果；监听 window 失效事件；`accessScope` 由 `services/backend.ts` 的 `resolveAttachmentAccessScope()` 生成不透明指纹（base+token+generation 的 FNV 哈希，不含原始 token）。
- **预览组件**：`attachmentPreview.ts` 新增池化 acquire 状态机（共享租约 + 每组件自有 Object URL，所有清理路径 revoke + release 幂等）；`CardAttachmentPreview.vue` 封面走 `purpose:'cover'`，`CardInlinePreview.vue` 仅 `image-detail` 走 `purpose:'detail', revalidate:true`；`BoardCard.vue` 仅转发可选 `imageResourcePool`；正常生产卡不传旧 `boardId/imageProvider`，旧 `sharedImageCard` opt-in 分支保留。重试先 `pool.retryAttachment` 再 `forceRefresh`；`previewKey` 纳入 `retryNonce` 值以触发一次重新 acquire。
- **调度器/BoardCanvas**：`attachmentScheduler.ts` 新增 `acquireSource` 取源（返回池租约，解码后恰好 release 一次，不把原图 Blob 放入缩略图缓存）；`invalidateAttachment(id,{blocked})`、`clearBlockedAttachment`、`refresh` 重试 blocked；`BoardCanvas.vue` 每板创建池并先于 provider，桥接 `purpose:'lite'` 取源，池失效通知映射到调度器（终态原因阻塞），旧 provider 先于旧池 dispose，卸载时退订/释放。
- **后端**：`attachments.py` 新增 `image_content_version()`（源引用按当下真实内容 sha256 + 文件身份；副本按登记 sha256 + 当下 stat/身份；不可确认返回空串；不写库、不含路径/令牌）；`server.py` 默认 `/content` 仅对可内联位图追加 `X-QIO-Content-Version` 响应头，`?verify=1&expected=` 在相同授权/来源核对后返回 `{ok,unchanged,content_version}` JSON（no-store/nosniff，无图片字节）；CORS 仅 `expose_headers=["X-QIO-Content-Version"]`，不放宽请求头/方法/来源。
- **服务层**：`services/attachments.ts` 新增 `fetchAttachmentImageSource`、`verifyAttachmentImageSource`、`notifyAttachmentResourceInvalidated`（删除/重定位后广播 window 事件）；`services/backend.ts` 新增 `resolveAttachmentAccessScope`。
- **测试**：新增池 47、组件共享 15、组件生命周期 25、调度器集成 28、后端 `test_phase4a1_image_content_version.py`；修正测试中的 mock/URL 顺序假设与 `previewKey` 重试值缺陷。
- **未改**：`.github/workflows`、DB schema/migrations、版本号、模型、视觉样式、第三方依赖；未改 `thumbnailCache.ts` / `displayReceipt.ts`。

## 3. B/T 性能实测（真实 Edge + 隔离真实后端）

环境：Windows x64、Edge Chromium headless 159.0.4402.55、配置视口 1656×1026 CSS px / DPR 1（实测 `.board-viewport` 1600×900）、Node v24.11.1、探针 Python 3.12。夹具：8 张不同 3200×2400 JPEG（每张约 2.4 MB）+ portrait 2000×3000 + long 1200×6000 + transparent 1800×1200，经真实上传接口写入隔离后端。

样本：A/B/C 每版本 1 预热 + 3 正式（顺序 B warm, T warm, B1, T1, T2, B2, B3, T3），D 仅 T 一次；共 25 个样本全部有效。中位数 n=3（预热排除）。

| 场景 | 指标 | B 基线 | T 候选 | 变化 |
| --- | --- | ---: | ---: | ---: |
| A 8 卡同附件 | 完整内容读取次数 | 8 | **1** | −7 |
| A | 完整内容字节 | 19,433,408 | **2,429,176** | **−87.5%** |
| A | 图片就绪 openToReadyMs | 6,443.21 | **2,614.16** | −59.43% |
| B 平移返回 | 完整读取总次数 | 12 | **8** | −4 |
| B | 返回后新增完整读取 | 4 | **0** | −4 |
| B | 返回后 verify | 0 | **4**（全 200） | +4 |
| B | 返回图片就绪 returnImagesReadyMs | 2,622.18 | **1,006.24** | −61.63% |
| B | 完整内容字节 | 29,059,184 | **19,375,639** | −33.32% |
| C 两轮缩放 | 完整读取总次数 | 40 | **8** | −32（目标 ≤12，理想 8） |
| C | 完整内容字节 | 96,860,184 | **19,375,639** | **−80.0%** |
| C | verify | 0 | **24**（全 200） | +24 |
| C | 缩放返回图片就绪 zoomReturnReadyMs | 5,810.00 | **601.82** | −89.64% |

逐样本原始数值（正式样本）：

- A-B：读取 `[8,8,8]`，字节 `[19,433,408 ×3]`，openToReady `[6,432.74, 6,457.65, 6,443.21]` ms；A-T：读取 `[1,1,1]`，字节 `[2,429,176 ×3]`，openToReady `[2,614.16, 2,891.74, 2,585.42]` ms。
- B-B：读取 `[12,12,12]`，返回新增 `[4,4,4]`，字节 `[29,059,184 ×3]`，returnReady `[2,622.18, 2,365.08, 2,622.69]` ms；B-T：读取 `[8,8,8]`，返回新增 `[0,0,0]`，verify `[4,4,4]`，字节 `[19,375,639 ×3]`，returnReady `[1,006.24, 958.17, 1,011.47]` ms。
- C-B：读取 `[40,40,40]`，字节 `[96,860,184 ×3]`，zoomReturnReady `[5,637.75, 5,810.00, 6,390.55]` ms；C-T：读取 `[8,8,8]`，verify `[24,24,24]`，字节 `[19,375,639 ×3]`，zoomReturnReady `[583.48, 601.82, 614.56]` ms。
- 预热样本：A-B 8 次 / 19,433,408 B / 6,552.31 ms；A-T 1 次 / 2,429,176 B / 2,888.85 ms；B-B 12 次 / 29,059,184 B / returnReady 2,600.47 ms；B-T 8 次 / 19,375,639 B / verify 4 / returnReady 1,000.36 ms；C-B 40 次 / 96,860,184 B / zoomReturnReady 5,589.83 ms；C-T 8 次 / 19,375,639 B / verify 24 / zoomReturnReady 1,381.38 ms。

**元数据/授权/取消/失败/命中/淘汰**：25/25 样本 `metadataReads=0`、`failedRequests=0`、`noExtraBoardWrite=true`、`sameBusinessStateAsReset=true`；T verify 全部 200（A 0、B 4、C 24、D 4）；`cancelledRequests` 为 requestfailed abort 计数（A/B/D 每样本 1，C-B 3，C-T 1），非失败，raw 未保留 abort 明细；缓存命中由网络推导（A-T 7 次共享/合并；B-T 返回 4 次 verify 后复用；C-T 少 32 次完整读取）；真实浏览器夹具约 19.4 MB < 64 MiB 预算，未触发预算淘汰，LRU/上限/活跃保留由池单元测试注入小预算覆盖。

**C 轻量层证据**：T 正式样本 zoomOut1/zoomOut2 均 scale=0.29、完整 DOM 图片卡 0、轻量画布绘制 32 张卡、8 张图片卡均有图像颜色证据（每卡 ≥8 量化颜色）、整画布 200/201 量化颜色、950 非零采样点；zoomIn1/zoomIn2 回到 scale=1.0、8 张完整 DOM 图片卡恢复。B 分阶段完整读取 `[8,8,12,0,12]`；T `[8,0,0,0,0]`。

**D 详情（T）**：初始 3 次完整读取 / 2,810,497 B；打开详情 #1：0 次完整读取 + 1 次 verify，详情图 1200×6000、blob、ready，150.91 ms；关闭：0 次完整读取 + 1 次 verify；再次打开：0 次完整读取 + 2 次 verify（阶段窗口含边界），116.71 ms；恢复普通：0 次完整读取 + 1 次 verify；样本总 verify 4（全 200），板面 seq/业务摘要不变。

**正确性/视觉**：所有图片卡 `blob:` URL、complete、naturalWidth/Height 为原图尺寸；轻量层图像颜色证据而非仅卡片背景；桌面 6 张截图覆盖普通/轻量/恢复/详情/删除后/重进。

## 4. Windows 实机验收（Tauri Release T）

真实 Tauri Release exe（新 dist-T 嵌入 + 新后端 sidecar）在隔离数据/WebView2/LOCALAPPDATA/APPDATA/模型缓存下启动；WebView2 159.0.4402.55，命令行验证 `--webview-exe-name=qio-T.exe` 与隔离 user-data-dir；启动到板面约 3.05 s。板面 99 张混合卡（16 张图片卡引用 8 个不同高清附件，每附件 2 条重复引用；long/portrait 各 1；80 张文字/Markdown/代码/链接 + 1 张 Markdown 说明卡）。

- 普通：18 张可见图片卡 blob 解码（3200×2400），ready 19.3 ms。
- 真实指针上拖 560 px：第一行 8 张图片卡完全卸载，第二行 8 张保留在挂载缓冲；返回后 8 张恢复，ready 52.3 ms，**0 次完整读取**、8 次 verify。
- 真实滚轮缩小 6 次到 scale 0.25924：完整 DOM 卡 0、轻量画布绘制 19 张卡，**0 次完整读取**、16 次 verify；滚轮放大 6 次回 100%：ready 18.1 ms，**0 次完整读取**、10 次 verify。
- 详情：真实点击 long 卡兜底眼睛按钮，详情图 1200×6000 ready（396.5 ms），**0 次完整读取**、1 次 verify；关闭/重开/恢复普通均正常，重开 0 次完整读取、1 次 verify。
- 删除重复引用卡 `hd01-b`：真实工具栏删除，seq 1→2、目标 `deleted=true`；另一引用 `hd01-a` 仍存在且图片 ready（3200×2400 blob）。
- 切换对话再进入：板面卸载后重进，图片 ready 3,584.0 ms，**10 次完整读取**（8 高清 + long + portrait；新文档/新池，符合退出销毁后重新读取预期）、0 次 verify；板面业务摘要与删除后一致，卡数 99。
- 内存快照（JS heap / DOM nodes / blob 封面 URL）：普通 14.01 MB / 1,344 / 18；轻量 26.43 MB / 1,388 / 0；最终 16.95 MB / 2,481 / 17；进程树 RSS 合计约 1.00/1.12/1.38 GB（含 WebView2/后端/主进程，非独占）。
- 退出清理：自有进程树 10 个 PID 全部终止，`clean=true`；0 页面错误。

## 5. 资源控制回答

- **共享什么**：同一板面、同一访问范围、同一附件的完整原图 Blob；封面、详情、轻量缩略图调度器共享同一来源，但每张卡/每个消费者仍各自持有 Object URL 与租约，释放互不误伤。
- **何时复用**：新鲜窗口 300 ms 内直接命中；过期后先 `verify=1` 确认权限与内容版本，`unchanged=true` 才复用；`unchanged=false` 重取并广播 `changed`；详情总是 verify。
- **何时失效/阻塞**：删除/重定位/刷新 window 事件、终态 401/403/404/409(pending_approval) 写阻塞墓碑并失效租约；显式重试才清除；瞬时错误不阻塞。
- **预算与淘汰**：64 MiB / 128 条目 LRU，只淘汰无引用条目；活跃条目超预算不丢弃，stats 记录真实 overBudget/activeBytes；真实浏览器未触发淘汰（夹具低于预算），单元测试注入小预算/小上限验证。
- **释放**：组件卸载/换附件/失效/重试/换池均 revoke 自有 URL + release 租约恰好一次；调度器解码后 release 租约，不把原图 Blob 放入缩略图缓存；BoardCanvas 卸载先退订、旧 provider 先于旧池 dispose；池 dispose 中止在途、拒绝等待者、丢弃迟到结果。
- **隔离**：键含 boardId + accessScope + attachmentId；accessScope 为 base+token+generation 的不透明指纹；跨板/跨范围不复用；不含 token/路径/几何。
- **未解决**：F1 终态阻塞后普通卡重试未清调度器 blocked；F2 池化封面未把每消费者 sizeLimitBytes 传给池；F3 源引用版本哈希在 async 路由同步计算。详见独立复核与 README 限制。

## 6. 测试命令与结果

- Phase 4A1 定向（`frontend`）：`npx vitest run src/interactive/render/__tests__/phase4a1-image-resource-pool.test.ts src/components/interactive/__tests__/phase4a1-image-sharing.test.ts src/components/interactive/__tests__/phase4a1-image-lifecycle.test.ts src/interactive/render/__tests__/phase4a1-thumbnail-integration.test.ts --maxWorkers=2` → **4 files / 115 tests passed**。
- 既有定向回归（`frontend`，20 个文件，清单见 `regression-summary.json`）：`npx vitest run <20 files> --maxWorkers=2` → **20 files / 324 tests passed**。
- 类型检查：`npx vue-tsc --noEmit` → exit 0。
- 后端定向（`backend`）：`D:\qio-dev\qio\backend\.venv\Scripts\python.exe -m pytest tests/test_phase4a1_image_content_version.py tests/test_attachment_upload_cors_preflight.py tests/test_attachment_content_and_background.py tests/test_attachment_source_refs.py tests/test_audit_attachment_content_verify.py -v --tb=short -p no:warnings` → **56 passed**。
- 真实浏览器探针：`python docs/performance/phase4a1-data/scripts/phase4a1_probe.py --mode formal --scenarios A,B,C,D --out ...` → **25/25 有效**。
- 桌面验收：`python ...\desktop_4a1.py --native ...\build\native-T --exe-sha-expected 190b7889...` → `ok=true`、`errors=[]`、`pageErrors=[]`、`cleanup.clean=true`。
- 未运行全量测试/CI；未修改 workflow/DB/版本/模型/视觉样式；未新增第三方依赖。

## 7. Git 信息

- 基线 B：`6cf0415ed1be449a15841e0572394e5133f96cc9`（Phase 3B 验收尖端）。
- 生产提交 T：`a66a6863fa9d790d3299c9facc76405265ea3521`（`feat(attachments): add image content version verification [skip ci]`；其后仅测试与文档）。
- 最终文档提交 H：见推送后 `git log` / 最终答复（本报告与数据在 H）。
- 分支：`perf/qio-038-phase4a1`；仅推送该分支到 `origin/perf/qio-038-phase4a1`（无 force、未合并 main、未创建 Release）；所有提交带 `[skip ci]`。
- 工作区：提交后 `git status --short` 干净；`git diff --check` 干净；`python scripts/check_docs.py` 通过。

## 8. 剩余问题与未验证

- **F1（中）**：终态 401/403/404/409 后，封面/详情重试只清池墓碑；调度器 `blockedAttachments` 在正常卡路径没有生产调用方 `clearBlockedAttachment`/`refresh`，轻量缩略图可能持续 blocked。建议在池 `retryAttachment` 成功清墓碑时广播非阻塞刷新事件，由 BoardCanvas 映射 `invalidateAttachment(id,{blocked:false})`，或由组件重试显式通知调度器。
- **F2（中低）**：池化封面未把每消费者 `sizeLimitBytes` 传给池；meta.size 缺失/过期时超大 Blob 会先完整读取并保留为可复用池条目，随后组件才拒绝。建议在 `PreviewImageAcquireOptions` 透传 `sizeLimitBytes` 到 `pool.acquire`。
- **F3（中，性能）**：`image_content_version()` 对源文件引用在每次 GET/verify 同步计算 sha256，位于 async 路由内；超大源文件/并发 verify 可能阻塞事件循环。建议源引用版本缓存/线程池或仅在 verify 时计算。
- 真实浏览器探针为短时（非耐久），未做 60 分钟连续运行；内存为 JS heap/DOM/blob 计数，非对象级归因；桌面进程树内存为求和值非独占。
- 探针传输使用 `QIO_DEV_INSECURE=1`；真实鉴权由后端定向测试与桌面真实 sidecar 覆盖，但未做真实多用户/网络故障注入。
- B 基线 dist 与 T 共用同一隔离后端（新后端默认 `/content` 仅加响应头，B 不读取）；未单独重跑旧后端。
- 真实浏览器未触发 64 MiB 预算淘汰；LRU/上限由单元测试覆盖。
- D 仅 T 一次；B 详情未实测。桌面板面 99 张（约 100 张）；未构建 NSIS 安装包/未做安装升级；未做真实模型调用。
- 原始 raw 未保留 abort 事件明细；取消计数不能逐条归因。
- 未运行全量测试/CI；未合并 main、未创建 Release。

## 9. 修复轮 R1–R5（2026-12-19，T=`0efb1a67f7272aa30b5eea6140c204f139b7fbae`）

本轮从远端 `d49adaef19534e49247862d240143b2145dd48da` 继续，只修复 R1–R5，不进入 Phase 4A2/4B。基线 B=`6cf0415ed1be449a15841e0572394e5133f96cc9`，A1 原生产提交 S=`a66a6863fa9d790d3299c9facc76405265ea3521`；生产修复提交 T=`0efb1a67f7272aa30b5eea6140c204f139b7fbae`（`[skip ci]`）；最终文档提交 H 见推送后 `git log`。

### 9.1 修复结果

- **R1**：池失效事件增加 `target`（attachment/board/scope）；显式 `retryAttachment` 实际移除墓碑时同步广播 `subscribeRecovered`；relocated/refreshed 统一走失效逻辑并始终通知；BoardCanvas 将 recovered 仅映射为 `clearBlockedAttachment(id)`，并清该附件 failures/retryAfterUnblock；真实 401/403 先 `resetBackend()` 再抛错时保留原始错误并重新阻塞；连接重置保留当前认证域已确认终态阻塞，真正 accessScope 变化仍全清。
- **R2**：`PreviewImageAcquireOptions.sizeLimitBytes` 与 `ThumbnailSourceRequest.sizeLimitBytes` 透传；封面/轻量按消费者限额拒绝且不保留超限 Blob；合法 detail 不受损；`BoardImageSizeLimitError` 映射可读超限文案并保留打开原图能力。
- **R3**：图片版本计算移出事件循环；专用有界执行器 active≤2、准入≤8（排队≤6），超额保守空版本；普通 GET/verify 均 await；取消/失败/变化保守不复用；GET 成功用同句柄不可变 bytes 快照，verify 不返回正文。
- **R4**：原图池与缩略图缓存生命周期解耦；整板/scope 事件无条件广播；调度器 `resetBoardResources` 同 boardId 全清并 generation++，旧迟到 source/decode 不写回、lease/resource 恰好释放一次；`resetBackend()` 同步广播 `qio:backend-connection-reset`；普通 LRU 淘汰不误删合法缩略图。
- **R5**：历史副本与源引用统一按当下真实内容摘要 + 当前 identity/stat 计算版本；不再用登记 sha 代替；同长度原地篡改并恢复 mtime 必换 token；计算期间变化/失败返回空版本。

### 9.2 定向回归

基线 RED（d49adaef）：A 新池矩阵 15 failed/15；B 首版真实挂载 2 failed/2（R1 症状；R2 第二项为夹具 Blob 转换错误，修正后通过）；C runtime 11 failed/11；D 后端独立 4 failed/8 passed；D 前端独立 9 failed/1 passed。

最终 GREEN（T）：原四个 A1 前端文件 115/115；A 新池/调度器矩阵 + 原池 + 原缩略图集成 100/100；B 真实 BoardCanvas 矩阵 12/12；D 独立前端两文件 14/14；后端 runtime 11/11、D 后端独立 12/12、原后端五个定向文件 56/56；`vue-tsc --noEmit` exit 0。唯一前端定向测试合计 166 项，后端定向 79 项。未运行全量测试/CI。

### 9.3 性能复核（S→T 与 B→T 分开）

真实 Edge 前端网络/体验（复用原夹具与场景，每版本每场景 1 预热 + 3 正式，25/25 有效；B/S 与 T 共用 T 后端，只作前端复核，不作完整后端对比）：

- B→T 中位：A 8 次完整读取/19,433,408 B → 1 次/2,429,176 B（−87.5%）；B 平移返回额外 4 次 → 0 次（总 12→8 次，T 另 4 verify）；C 两轮缩放累计 41 次/99,301,518 B → 8 次/19,375,639 B（≤12，目标 8；T 另 24 verify）。D 详情 T：0 次额外完整读取、4 verify、原图 1200×6000。
- S→T 中位：A 1 次/2,429,176 B → 1 次/2,429,176 B；B 总 8 次/19,375,639 B、返回额外 0 次、4 verify → 同；C 累计 8 次/19,375,639 B、24→25 verify；网络次数/字节不变，无额外网络退化。

版本匹配后端摘要基准（S 源码 vs T 源码，真实 uvicorn，8 MiB，慢摘要 150 ms，并发 12）：

- get-single：S 9117.33 ms（摘要线程 qio-bench-uvicorn，峰值 1，1 次）→ T 8069.80 ms（qio-image-digest_0，峰值 1，1 次，主循环摘要 0）。
- verify-burst：S 4530.27 ms（主循环线程 12 次，峰值 1）→ T 2301.89 ms（worker 12 次，峰值 2，主循环 0）。
- get-burst：S 52051.10 ms（主循环 12 次，峰值 1）→ T 10080.03 ms（worker 10 次，峰值 2，主循环 0；2 个按准入上限保守空版本，HTTP 均 200）。
- 摘要读取量估算（digestCalls×文件字节，不含 HTTP 响应）：8 MiB get-single S/T 各 8 MiB；verify-burst 各 96 MiB；get-burst S 96 MiB、T 80 MiB。verify 响应仅 1356 B，但磁盘摘要读取仍为 96 MiB。
- T 32 MiB：get-single 31168.76 ms（1 摘要）、verify-burst 2350.05 ms（10 摘要/2 空版本）、get-burst 43396.40 ms（10 摘要/2 空版本），摘要峰值 ≤2。S 32 MiB 运行被外层时限截断，未作为完整数据；S/T 基准各一次 harness setup SQLite 线程警告（主线程 seed 后启动 uvicorn），摘要 worker 不访问 SQLite。

### 9.4 Windows 轻量验收

真实 Tauri Release exe SHA `04bcd80a1447e3fbe0839961e2b1997f956c81b6804563c5b783f7b535a3d465`，匹配 T 后端 sidecar SHA `fa88392a35bc086cf99b21df29bd19ab5476783e0b9ea1e67cc26c704b597181`；隔离用户数据/WebView2/模型缓存/TMP/文件基线。

- 基础验收 `desktop-summary.json`：`ok=true`、`errors=[]`、`pageErrors=[]`、`cleanup.clean=true`；普通加载、平移返回 0 额外完整读取+4 verify、缩小轻量绘制 19 卡/0 DOM 图卡、放大恢复 0 完整读取+10 verify、详情 1200×6000/0 完整读取+1 verify、删除重复引用后另一引用正常、切换对话重进状态一致；6 张截图。
- 定向验收 `targeted-desktop-summary.json`：`ok=true`、`errors=[]`、`cleanup.clean=true`；真实 409 后 3 张同附件封面均出现重试按钮，逐张显式重试后 6 张封面恢复；缩到 0.259 轻量画布绘制 6 卡/3342 非空像素/0 DOM 图卡；真实后端 relocate 后重进 6 张封面恢复，再缩到轻量绘制 6 卡/3409 非空像素；6 张截图。
- 说明：首次 Tauri 尝试因验收环境 TMP 不可写、`QIO_DB_BASELINE` 被本地 runner 过滤、带空格路径解析等夹具问题失败，均未计为产品结果；最终通过使用隔离文件基线、克隆内可写 TMP 与本地 runner 修正。未修改真实用户数据/注册表；自有进程树清理无残留。

### 9.5 证据与限制

完整数据、逐样本、命令与限制见 [fix-round/README.md](phase4a1-data/fix-round/README.md)、[performance-B-to-T.json](phase4a1-data/fix-round/performance-B-to-T.json)、[performance-S-to-T.json](phase4a1-data/fix-round/performance-S-to-T.json)、[backend-benchmark-summary.json](phase4a1-data/fix-round/backend-benchmark-summary.json)、[desktop-summary.json](phase4a1-data/fix-round/desktop-summary.json)、[targeted-desktop-summary.json](phase4a1-data/fix-round/targeted-desktop-summary.json) 与 [independent-review.md](phase4a1-data/fix-round/independent-review.md)。

未运行全量前端/后端测试、CI、60 分钟耐久、NSIS 安装包/升级、真实模型调用；未合并 main、未创建 Release、未修改版本号/更新源/依赖/迁移/样式。浏览器探针共用 T 后端，不能当完整后端对比；D 独立 raw 审计因缺逐样本 backend identity 返回 exit 3（identity_missing 19），保留为限制；S 后端 32 MiB 基准不完整；S/T 基准有 harness setup SQLite 线程警告；T get-burst 12 并发中 2 个按准入上限保守空版本（符合设计，非失败）。D 独立复核另指出：T4 `ownedTree` 采集有 `'Process' object has no attribute 'info'` 缺口，不能宣称完整进程树/内存取证无缺口；定向桌面摘要无网络计数，只能证明真实桌面 UI 状态；B/C/D raw 为窗口汇总而非逐请求事件重放，abort/failed 明细不足；R3 基准无内存结论。详见 [independent-review.md](phase4a1-data/fix-round/independent-review.md)。

## 10. 最终修复轮 R6–R7（2026-12-19，开工 HEAD=`7ca389f0506fe84f60d8b94fe630a7404df64c25`）

本轮从远端 `7ca389f0506fe84f60d8b94fe630a7404df64c25` 继续，只修复 R6（旧请求迟到终态污染新访问范围）与 R7（/content Range 分段读取回归），不进入 A2。

### 10.1 修复结果

- **R6（前端）**：`services/backend.ts` 新增 `backendConnectionGeneration()`、`resolveBackendRequestConnection()`（创建时绑定 base/token/连接代次与不透明访问范围指纹，不暴露原始令牌）；`services/attachments.ts` 完整读取 `fetchAttachmentImageSource` 与 `verifyAttachmentImageSource` 都绑定创建时连接，在请求响应到达、错误正文读取/正常正文（blob/json）完成后复核未取消且连接代次未变；错误正文读取不再用 `.catch(() => "")` 吞 `AbortError`；`AttachmentRequestError` 携带 `connectionGeneration` / `accessScope` / `resetGeneration`（仅 401/403 且为当前有效请求自身触发时非 null），新增 `AttachmentRequestStaleError`；失效请求不执行 `resetBackend`、不写 blocked、不撤销新租约或缓存、不发新通知。`boardImageResourcePool.ts`：`onBackendConnectionReset` 标记真实连接重置纪元；`beginRequest` / `beginVerification` 不再对 `scopeReset` 无条件接受终态，只有 401/403（以及带完整自身重置绑定的 409）且错误由该操作自身重置标注、访问范围与创建时一致、其后未再发生连接重置才写入 blocked 并广播；其它迟到错误按 stale 丢弃，等待者通过 `scopeError` 回退正常结束，槽位与资源在 `finally` 归还。
- **R7（后端）**：`backend/src/agent/api/server.py` 的 `attachment_content()` 在原有来源/授权核对之后识别 Range：带 Range 的普通读取不捕获完整 bytes（`capture_bytes=False`）但仍 await 异步摘要得到版本头，随后交给原 `FileResponse` 处理单段/多段/416/If-Range 与 `Accept-Ranges`/`Content-Range`/`Content-Length`；无 Range 的完整图片读取仍捕获同一句柄不可变快照并绑定版本（保留 `Accept-Ranges: bytes` 兼容头），verify JSON、异步摘要、权限校验与现有安全响应头不变，非图片附件继续走 `FileResponse`。

### 10.2 定向回归与限制

- 前端新回归 `phase4a1-fix-r6-late-terminal.test.ts`：完整读取与 verify 各四种状态码（401/403/404/409）的旧错误正文迟到、错误正文读取期间连接重置/调用方 abort、正常授权拒绝 401/403（真实请求自身触发 reset）、显式重试恢复、资源池 `scopeReset` 边界与超时路径；与既有 A1/修复轮定向文件一起运行全绿，`vue-tsc --noEmit` exit 0。
- 后端新回归 `test_phase4a1_final_r7_range.py` 与既有 `test_preview_api.py` Range 测试全绿（完整 200、`bytes=0-3`/`bytes=-4`/`bytes=4-` 206、越界 416、源引用/历史副本/非图片附件、快照捕获与 verify JSON、权限拒绝）；既有 Phase 4A1 后端定向文件一起运行全绿。
- 本轮不运行全量测试、不触发 CI、不重测性能、不打包 Windows、不实机验收、不修改原测试预期、不改视觉/其他功能、不启动 A2、不合并 main。证据与命令记录见 [final-fix-round/README.md](phase4a1-data/final-fix-round/README.md)。

## 11. 最终单项修复：R7 Range 内容版本一致性（2026-12-19，开工 HEAD=`4e6e47903c76765f6b8231daa63b36f6d113ab1e`）

本轮只修 R7 残留的内容版本一致性，不改 R6、不改前端。`attachment_content()` 原先对 Range 请求仍先计算完整图片摘要并附带 `X-QIO-Content-Version`，随后由 `FileResponse` 重新打开路径读取；若文件在摘要之后、实际读取之前变化，新字节会带旧版本头（源引用/历史副本的 206 与 If-Range 回退 200 四种场景）。

- **修复**：在现有来源核对、统一授权与审批判断完成之后，`backend/src/agent/api/server.py` 对携带 `Range` 的普通请求直接返回 `FileResponse`，跳过完整图片摘要计算和内存快照捕获，不返回 `X-QIO-Content-Version`（包括 `If-Range` 不匹配回退完整 200）；框架原有 206/416/多段/If-Range/Accept-Ranges/Content-Range/Content-Length 与安全响应头保持不变。无 `Range` 的完整图片 GET 继续用同一句柄可信快照绑定版本；`verify=1` 仍返回 JSON、忽略 `Range` 不影响摘要/确认语义。
- **前端确认**：共享原图路径 `fetchAttachmentImageSource` 只发无 Range 的普通 GET 并读取版本头；缩略图默认回退 `fetchAttachmentBytes` 同样不发 Range；前端无 Range 请求头依赖，因此不改前端。
- **定向回归**：`test_phase4a1_final_r7_range.py` 更新为 Range 不带版本头，并新增源引用/历史副本 ×（Range 206、If-Range 回退 200）四种「FileResponse 实际读取前文件同长度改写」场景，验证响应不携带旧版本、字节为新文件内容、Range 不调用完整图片摘要/快照；`test_preview_api.py` 原有 Range 测试保持不变并通过。与既有 Phase 4A1 后端定向文件一批运行 114 passed / 0 failed（JUnit tests=114, failures=0, errors=0, skipped=0）。未运行全量测试、CI、性能重测、Windows 打包或实机验收；未修改前端/视觉、未启动 A2、未合并 main。
