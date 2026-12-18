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
