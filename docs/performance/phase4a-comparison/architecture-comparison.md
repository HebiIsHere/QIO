# Phase 4A 架构对比（Agent A，只读）— A1 共享原图池 vs A2 按需多清晰度预览

> 范围：源码静态对比、流程和可证伪预期；不提出或实施已暂停问题 1–5 的修复，不执行浏览器、后端、构建、性能或测试，不启动后台进程。本文无本轮新增实测。引用历史报告数字只作已有留档证据，不替代本轮独立验证。

## 0. 摘要（非技术）

两版都让多张卡、普通画面与缩小的轻量画面共享图片资源；主要差别是**共享什么、何时准备**：

- **A1**：打开板面即为卡面准备一张够清楚的共享位图。先核对权限与现时原图版本，再取完整原图，多个卡可以共用读取、原图 Blob 和已缩小的位图。缩小到轻量画布时主要用这些位图；点开详情仍取完整原图。首次即有完整资源；代价是即便只显示小封面，也传输、处理、解码高清原图，图多时负担较重。
- **A2**：普通卡和轻量层可按显示需求先要较低档位的小图。服务端已准备且仍对应现时源内容时返回小图；未命中、正在准备或暂不生成则**立即 202**，前端先回退 A1 原图路径。后台生成的结果留在服务端磁盘，下次请求和小图多卡可复用；完整原图仍是正式原件，点开详情、下载、模型读取不走预览。
- 不是替换关系，也不是“省掉原图读取”：A2 首次无预览仍读完整原图，命中已有预览也仍用完整源摘要确认版本。其价值、代价、门槛只能靠 H1–H5 测量裁定；静态分析不定案，也不据此提出 B 路线或实施改动。

## 1. 代码身份、路径边界和规模

| 目的 | 路径 | 核验 |
|---|---|---|
| 交付分支 | <repo>；docs/performance/phase4a-comparison/architecture-comparison.md | 开始时 HEAD=e96bb8c336c53ffaa3dcfeec5f5f144f9744de8f，分支 perf/qio-038-phase4a-comparison；交付目录没有同名文档 |
| A1 源码与历史报告 | <repo-A1-worktree> | HEAD=5996e4a4c6e5c5c5e58ca2aa56c0d7c32329fb9f，分支 perf/qio-038-phase4a1（跟踪远端同名） |
| A2 源码与历史报告 | <repo-A2-worktree> | HEAD=e96bb8c336c53ffaa3dcfeec5f5f144f9744de8f，分支 perf/qio-038-phase4a2（跟踪远端同名） |

- 以 git show 与物理文件交叉读取；merge-base(5996e4a4,e96bb8c3)=5996e4a4，A1 是 A2 的真实祖先。A2 相对 A1 领先 23 个提交（生产、测试、文档）。**A2 最后生产提交为 e70f0dc29cf23d801c4107aa44dbb68e974ab388**；git diff e70f0dc2 e96bb8c3 -- backend/src frontend/src 显示 backend/src 无差异、frontend/src 仅测试调整，无生产差异。后续到最终文档 HEAD 只改测试/报告。开始时三处 worktree 的 git status --short --branch 干净；本轮唯一写入是本文，未修改其他文件或 A1/A2 分支。
- 路径简称（未写 backend/ 前缀的在 frontend/src/）：pool→interactive/render/boardImageResourcePool.ts；scheduler→interactive/render/attachmentScheduler.ts；liteCache→interactive/render/thumbnailCache.ts；painter→interactive/render/cardPainter.ts；resolution→interactive/render/imageResolution.ts；previewState→interactive/attachmentPreview.ts；canvas→components/interactive/BoardCanvas.vue；card→components/interactive/BoardCard.vue；liteLayer→components/interactive/BoardLiteLayer.vue；attachPreview→components/interactive/CardAttachmentPreview.vue；inline→components/interactive/CardInlinePreview.vue；service→services/attachments.ts；server→backend/src/agent/api/server.py；routes→backend/src/agent/api/preview_routes.py；gen→backend/src/agent/services/image_preview.py；disk→backend/src/agent/services/image_preview_cache.py；bg→backend/src/agent/services/image_preview_scheduler.py。下文 文件:行 默认取 A2 e96bb8c3 的物理快照；A1 对照取 5996e4a4。

### 1.1 用户指定文件逐项核对（git diff --numstat 5996e4a4 e96bb8c3）

| 文件 | A1→A2 增/删 | 实际角色与 A2 增量 |
|---|---:|---|
| boardImageResourcePool.ts | +863 / −14 | A1 池管理原图；A2 加 preview 表示、严格独立预览键/在途队列、202 冷却与回退原图；内部并列复制键锁、取消、租约、失效等状态逻辑。pool:25-35, 382-424, 1530-1866, 2342-2447。|
| attachmentScheduler.ts | +44 / −3 | A2 增加 computeImageResolution，尺寸新输入与旧 thumbnailTierFor 旧调用分支并列，任务多 tier 提示；源解码与 32 MiB 位图缓存本身沿用 A1。scheduler:283-317, 464-480, 847-865, 900-926。|
| thumbnailCache.ts | 0 / 0 | 完整复用，只管理已解码位图；键带 attachmentVersion，和池按服务端可信内容版本是两套身份。liteCache:40-58, 104-121, 183-256, 267-324。|
| cardPainter.ts | +3 / −3 | 只把显示盒高度作为可选输入原样传 getForCard；取图异常仍吞为 null，不改绘制算法。painter:16-20, 294-295, 467-470。|
| attachmentPreview.ts | +701 / −0 | A1 的字节状态机保留为 legacy；A2 另加 createPooledPreviewImageState 无闪烁切换：旧图可用则新图先 pending、真实解码、确认后再替换，并上报图片来源事实。previewState:411-730 为旧，733-1422 为新。|
| BoardCanvas.vue | +113 / −0 | 每板仍一池、一个缩略图 provider；新增一个板级 200 ms 缩放稳定 timer、一个 DPR 监听、imageResolutionRevision 和预览显示尺寸接线。canvas:366-430, 478-555, 983-991, 1157-1165, 4921-4924, 5092-5101, 5160-5163。|
| BoardCard.vue | +74 / −6 | 封面和非常态路径传宽/高/DPR/revision；新增 coverSourceFacts 防预览像素被写进 meta.display；图片详情仍读池原图。card:773-908, 2007-2022, 2034-2045, 2421-2433。|
| BoardLiteLayer.vue | 0 / 0 | 原样复用：一透明 canvas、rAF 合并、订阅 provider 后交 paintLiteBoard(images)；不拥有池/缓存租约。liteLayer:90-99, 197-275, 302-314。|
| CardAttachmentPreview.vue | +180 / −6 | 池化封面接入新状态机、target 决策、分辨率 watch、afterSwap；保留 A1 sharedImageCard、legacy 字节路径。新状态机默认 decode 实现位于 previewState:862-912。attachPreview:354-398, 460-575, 588-600, 820-833, 852-965。|
| CardInlinePreview.vue | 0 / 0 | 已取 imageResourcePool 原始详情：purpose detail、priority interactive、revalidate true；自有 URL、身份核对、失效退错误、卸载释放沿用 A1。inline:223-260, 273-407, 849-858, 893-911, 936-944。|
| server.py | +145 / −1 | 管理启动清理/关闭；构建缓存与调度器；上传/登记 ready 预取入口；重定位/重试/删除/维护清理失效；CORS expose 由 1 个变精确 8 个，不改 allow_origins/methods/headers。既有 /content 读取与版本主体相对 A1 未重写。server:646-690, 726-749, 829-866, 903-915, 1987, 2320, 2509-2588, 4645。|
| preview_routes.py | +287 / −0 | A1 原 /preview JSON、位置写入/删除保留；399 行后独立新 GET /api/attachments/{id}/image-preview、入队与响应头。routes:404-414, 480-681。|
| image_preview_cache.py | +853 / −0 | **A1 不存在**；新磁盘派生缓存：内容/食谱/档位派生 .bin、内存索引、原子替换、延迟索引持久化、容量与失效清理。不是 liteCache 的迁移。|
| image_preview_scheduler.py | +1347 / −0 | **A1 不存在**；新增后台预约/准备/生成/复核/写入编排。准备和生成不在同一线程；单生成线程不覆盖源读取、摘要与落盘。|

**实际关联的新件/改动**：resolution **+135/−0**（纯函数与迟滞）；service **+209/−0**（新预览 200/202 解析，A1 原图读取与 verify 不变）；gen **+973/−0**（Pillow 生成器）；backend/pyproject.toml **+1**（pillow>=11）、backend/uv.lock **+93/−1**；另有许可证/第三方声明变更。Git 对 backend/src、frontend/src 排除测试目录的实际生产统计为 **14 个文件、+5,927/−33**（含 gen/resolution/service；未计测试、文档、锁文件/声明）。指定文件中 **9 个改动，合计 +2,410/−33；5 个零改动（thumbnailCache.ts、BoardLiteLayer.vue、CardInlinePreview.vue、以及 A1 不存在的 cache/scheduler 两个新件）**；关联生产新增 resolution+service+gen 合计 **+1,317**。这些行数只作规模/维护面证据，不单独推导质量、性能或价值。

## 2. 前端：A1 执行流程及 A2 新增分支

### 2.1 A1 普通封面、Lite、详情的实际路径（A2 作为旧调用/回退保留）

1. **建池与身份**：BoardCanvas.onMounted 先 reset 资源（canvas:4921），有 boardId 就在 resetBoardScopedRenderResources() 建本板唯一的 BoardImageResourcePool({boardId})，再建带 acquireSource 的 createThumbnailProvider({boardId,…})（canvas:537-554）。池/provider 同生命周期，普通 BoardCard 和 BoardLiteLayer 共用 provider；切板/卸载退订→dispose provider→dispose pool（canvas:520-528, 4977-4984）。池不跨板或连接身份。scope 由服务层不透明标识解析，键是 boardId+accessScope+attachmentId（pool:545-553, 2408-2421），不含卡 id/位置/缩放/卡版本。service 的请求绑定连接代次/访问范围，正文后复核、A1 R6 本请求 401/403 的 reset 才可当终态、取消/迟到丢弃，A2 继续依赖这套（service:1032-1107, 1119-1189；pool:1216-1277, 1901-2021）。
2. **共享读取层的两种线程语义**：pool 的 maxConcurrentReads=2、maxConcurrentVerifications=2；同键并发加入，读取无消费者则 150 ms 交接后 abort。池计数是逻辑业务槽，不是服务器 CPU 线程数。池默认 fetchAttachmentImageSource 是认证完整 GET /content；服务端在 A1 就于未命中普通图片 GET 里做现时摘要+同句柄 bytes 快照（server:2424-2475），所以前端原图 fetch 不代表后端零摘要、零读盘。A2 后台准备/复核还与它共用该摘要执行器。
3. **池命中与失效**：新鲜窗口（默认 300 ms 从最近 verifiedAt 起）内 cover 可直接授租约；过期、detail 或显式 revalidate 走 verifyAttachmentImageSource→/content?verify=1&expected=…。一致才更新 verifiedAt/授租约；版本变化则退役、通知、重读或重取；终态 401/403/404/409 阻塞整个附件，用户显式 retryAttachment 后才清墓碑（pool:1913-2020, 2312-2324；service:1114-1189）。池共享 Blob 引用；每个显示组件另建、另撤销自己的 Blob/Object URL，不共享 DOM URL。显示端不能把 ref 到源 Blob 当作它独占，也不能把 HTTP 缓存当作浏览器解码器内存缓存。
4. **Lite**：BoardLiteLayer 只有一个透明 canvas、一个 2D 上下文、ResizeObserver/DPR 监听和 rAF 合并；paintLiteBoard(images=props.imageProvider) 只画 lightweightCardIds。cardPainter 对每张可见轻量图 getForCard，异常吞为 null（liteLayer:197-275；painter:294-295, 467-470）。provider 的位图键是 boardId+attachmentId+attachmentVersion+resolutionTier。缓存命中拿已解码位图；未命中给任务，用 createImageBitmap(blob)→OffscreenCanvas/HTMLCanvas→drawImage 缩到不超过档位盒，finally close 原始 bitmap。无 createImageBitmap 时用 HTMLImageElement+临时 Object URL+canvas，URL 在 finally revoke。解码结果先交给 cache.put，refs>0 是 pinned，脱离缓存且 refs 归零才 close；Lite 不持有池原图租约，由 provider 首次取源后归还（scheduler:170-225, 246-250, 513-582；liteCache:183-324）。解码成的小位图读到 Canvas/GPU/native 的真实总量不能由资源 bytes 字段直接代表。
5. **退出 Lite/进入详情**：Lite 的 rAF 重绘只读 provider 的已解码源，不重取池原图；普通卡回归从池/位图供给，详情走另一消费者。CardInlinePreview 在 image-detail+active+有池时 purpose:'detail'、priority:'interactive'、revalidate:true，完整原图（不预览）；自己有 URL，创建前后核对卡/附件/版本/代次，失效通知下架并释放，卸载 releaseImageDetail（inline:191-260, 273-407, 849-858, 893-911, 936-944；card:2034-2045 传 mode 和池）。打开/下载原文件、其他材料阅读不经过新预览端点；旧 /preview JSON 是另一体系。
6. **meta.display 来源保护**：A1 封面 load 用真实 <img>.naturalWidth/Height 过 decodeDisplayMeta 写 meta.display；不写 0/NaN，不改 card.w/h。A2 不能把预览 naturalWidth 当原图尺寸，见 §2.3。

### 2.2 A2 新增：显示需求→档位→预览/回退→Lite

1. **板级集中触发**：canvas 的 scaleSafe 改变且已初始化时只重置一个 200 ms 定时器，停止后 imageResolutionRevision++；onWindowResize 立即递增；单一 matchMedia(resolution:…dppx) 监听 DPR 后重挂；重建/切板清理并重置，卸载清 timer/监听（canvas:366-430, 516-519, 983-991, 1157-1165, 4921-4924, 4961-4965）。首次显示不等 200 ms。CardAttachmentPreview watch resolutionTrigger 重选，宽/高/DPR/revision/原图 meta.display 变化均可触发，首次另走 immediate previewKey watch（attachPreview:435-475；card:2015-2021, 2427-2433）。
2. **纯档位决策**：computeImageResolution 取 fit=min(displayW/origW,displayH/origH)，fit 后的较长边×DPR，选覆盖的最小档 64/128/256/512/1024/2048（仅上限，不放大）。未知原图尺寸保守用 max(displayW,displayH)×DPR；非法/非正尺寸/DPR 收敛。purpose detail/非法、requiredPixels>2048（含溢出）、已知原图最长边≤档 → useOriginalFallback。升档立即，降档 2× 迟滞：只有目标≤当前/2 才换（resolution:47-105, 119-127）。这是显示需求函数，不是原图元数据真假的证明。
3. **组件入池参数**：pooledStartOptions 以有正 displayHeightCss 才启用 A2 按需预览（hasA2Sizing）；否则明确 effectiveTarget original、acquire 空，旧 A1 仅宽度调用不偷偷发预览。有尺寸时带宽高、DPR、可选已知原图元数据、allowPreview:true、迟滞后的 preferredTier；相同有效目标由 state 短路（attachPreview:487-541；previewState:1346-1352）。预览源键 token/retainActive 与硬清理分开，显式重试 retryNonce++ 新代次改走 forceRefresh，不把普通调焦当硬清理（attachPreview:484-541, 638-657）。
4. **池分流与提示**：resolvePreviewTarget 只允 cover/lite，不允 detail/allowPreview:false，preferredTier 必须合法。preferredTier 存在仍会挡用途超限/所需像素>2048/原图本就不大于档位；无 preferred 时走 computeImageResolution 并遵守 fallback；无尺寸旧调用仍原图（pool:786-833）。顶层 acquire 做板/scope/Abort/准入后，preview目标先走 withKeyLock('preview'+previewKey)→acquirePreviewLocked；原图键使用不同锁/口令，避免同附件预览与原图互相串行。超限用 BoardImagePreviewSizeLimitError 保持 bytes/limit 是实际预览字节；条目保留共享同一 64 MiB/128 条预算（pool:2342-2447, 1704-1727）。
5. **预览读/验证与 202**：service.fetchAttachmentImagePreview(id,tier) 走 GET /api/attachments/{id}/image-preview?tier=T，仍认证、超时/取消及连接代次校验。200 必读并验证 contentVersion、recipe、档位与请求相同、原图/预览像素/字节正整数、Blob 非空；坏头/坏正文保守当非终态。401/403 仅读正文后仍有效才 resetBackend 并抛带自身 reset 标记的错；404/409 是终态但不自动 reset；202 读 JSON、正文后再核有效性，抛 AttachmentImagePreviewPendingError（status pending/deferred/unavailable，不写墓碑），（service:1259-1398）。池 previewMetaOf 再校验 shape。正常期间 401/403/404/409 是终态阻塞且不退原图；迟到 401/403/409 须证明是该请求自身有效重置，迟到 404 按失效丢弃。202/5xx/网络/非法200 走回退（pool:835-860, 1623-1667, 500-515）。
6. **回退一次与冷却**：existing preview 无新鲜窗口先 verify；新键 routeWaitersToPreviewFetch 独立 previewInflight、最多2槽；202 标该预览键 3 s pending冷却，即使已无消费者也记（下次稳定档位请求在冷却内直接回退原图，不触网）；202 不是终态，不阻断之后显式重试。顶层收到 PREVIEW_FALLBACK 计 previewFallbacks，重查 Abort/dispose/scope，再用**原图键和原图锁** acquireLocked()一次；因此是一次逻辑上的合法回退，当前调用仍要等两个先后请求阶段。池的终态拒绝会 cancel 该附件全部原图/预览在途并通知活跃租约，非终态只目标键冷却（pool:720-773, 1602-1701, 1930-1965, 2338-2447）。
7. **实际显示**：无旧合法图时 A2 池化首次与 A1 一样：租约到达 createObjectURL→post 渲染/绑新 src，不等额外 decode 门（URL 创建后错误由 <img> error）。有旧 active 且新目标不同，先建立新 URL/pending，调用真实 decodeImageObjectUrl：new Image()+onload/onerror（支持 decode 时再 Promise.resolve().then(()=>image.decode())，done 只完成一次），成功→confirm→active切换/上报facts→afterSwap 等 nextTick 绑定再 nextTick→旧 URL/租约释放。首次解码失败或 acquire error 不覆盖旧合法图；池回退原图但 desired 仍预览且旧预览合法时保留旧预览，归还本次原图租约（previewState:1069-1078, 1155-1236, 1238-1309, 862-912；attachPreview:391-397）。
8. **Lite 的 A2 关联**：CardAttachmentPreview.sharedImage.getForCard 加 displayHeightCss/originalWidth/originalHeight；painter 传高；真正 BoardCanvas 的 Lite provider 也收到更新的显示需求。provider.getForCard 的新输入（有高度/原图尺寸任一有限数）用 computeImageResolution purpose lite，否则仍 thumbnailTierFor；可走预览才给 tierHint，useOriginalFallback 不给提示但解码键仍可能用最大档位盒。解码仍只按最长边盒缩，不冒充原图。BoardCanvas.acquirePoolSourceForThumbnail 用同附件 live card 的显示宽高/当前DPR/原图 meta.display 填尺寸，按 request.tier 给 preferredTier，并透传 sizeLimitBytes；实际是给池 purpose:'lite' 配额，由池 pending/终态/预算统一裁决（scheduler:464-480, 771-791, 844-906；canvas:478-511）。
9. **卡面返回/旧位图**：同一 getForCard 显示档位变化而缓存键变：释放旧 cs.lease/cancel旧waiting，按新 key 查 LRU或obtain 取源；provider本身缓存32 MiB位图，因此A2预览租约到达后并不改变这一层管理。旧Lite job跨tier独立，完成源解码后归还源租约、保留解码位图在有界cache；池里的表示按引用/LRU，不因组件已不用立刻驱逐。回到原比例时已命中可直接取源，但TLS/HTTP目标只是可能，究竟命中与否须H5采测（scheduler:844-906, 552-582；liteCache:183-297）。

### 2.3 A2 图片来源事实与 Object URL 回收

previewState.factsForLease 上报附件 ID、租约提供的可读 contentVersion（不重写卡业务版本）、preview档位/recipe、原图与预览像素。BoardCard.onImageSourceFacts 仅收当前附件；换卡/换附件/卸载置空；captureCoverDisplay 若 facts 是 preview 则只取 originalWidth/Height、附件匹配且合法整数，原图或 legacy 才读封面 natural尺寸；随后仍走 writtenDisplayKeys 与既有 patch。因此 3200×2400 原图、512×384 预览、260×195 卡的可证伪静态预期是：不把预览的 512×384 写入 meta.display，也不把卡拉大（previewState:814-851；card:773-908, 841-847）。这只是正常路径预期；已有内容版本/卡版本/同会话重写边界见 §5。

| 持有者 | 创建 | 释放 | 证据 |
|---|---|---|---|
| A1/A2 池化普通封面 poolPreview | 各自 create(lease.blob)；同一 Blob 的多个消费者不共用 Blob URL | disposeEntry 先退订→revoke→租约 release（幂等 cleaned）；首次释放、卸载、换池/附件、lease失效、迟到 acquire/release 有对应清理；旧 active 只有新图接管回调后才 dispose | previewState:963-982, 1109-1236, 1238-1308, 1380-1422；attachPreview:391-397, 424-431, 820-833 |
| A2 retiring | 新图解码+confirm 后旧active 进 retiring，供 afterSwap 期间继续显示 | afterSwap nextTick链完成后 dispose；失效或 release 可先清 | previewState:1286-1308, 1003, 1380-1393 |
| legacy/A1 fallback previewImage | createPreviewBlobHost fetch字节后唯一objectUrl；同附件复用，换附件/stop撤销 | host.revoke、stop/release/卸载；超限先拒并revoke；A2不改legacy | previewState:249-311, 427-472, 576-578, 683-711 |
| CardInlinePreview 详情 | 池原图租约到达并核身份后 own URL；无池 fetch bytes | releaseImageDetail/子失效/切卡/inactive/卸载→abort、revoke、退订、lease release | inline:191-260, 273-407, 852-858, 893-911 |
| Lite 缩略 | bitmap→画布；`<img>`回退临时 Blob URL仅解码阶段 | bitmap finally close，回退 URL finally revoke，缓存 canvas 到 ref 0/被退休后 close | scheduler:170-225, 246-250, 513-582；liteCache:260-297 |
池化保留的是 Blob 引用，租约取同一资源对象，不为多张卡复制同一份字节；但“前端不复制”不说明浏览器解码临时内存/原生缓存只有一份。A2 的真实解码门会临时新 Image、旧 active 与 pending 同时持有，是H3/H5动态检查点（pool:22-23, 866-911；previewState:1155-1308）。

池只是保留原图/预览 LanceBlob 引用，租约直接给 blob，不为广播复制一份字节（pool:22-23, 866-911）。这只确认前端逻辑没有复制 Blob；浏览器内部原生内存、解码器临时缓冲、复制品/全量GPU缓存不由计数推断。A2的临时new Image与旧active并存也是H3/H5实际测量的候选。


## 3. 后端：原图/版本链、A2条目读取、生成、磁盘和调度

### 3.1 A1 的 `/content` 是 A2 信封和回退的基础

- server 先用存储层核对实际路径/副本、引用状态，再 await 统一 attachment_access.authorize_read；deny→403、approve→409 doesn't... 409并带 pending_approval；不把原文件读在授权前。非 Range 普通图片 GET 和 verify 都经 attachments.resolve_verified_image_snapshot：专用有界摘要执行器真实读取现时文件字节+sha256，加上文件身份/路径/关联的前后观察；完整 GET capture_bytes=True 在同句柄不可变快照上绑定版本，verify capture_bytes=False 只确认。校验失败/超限/内容变动返空版本，normal返回保守降级但不声称不可复用（server:2374-2475, 2482-2495；attachments.py:1133-1214, 1321-1342, 4985-5110）。
- Range GET：A1 最后提交 5996e4a4 已在 server 中有意跳过完整摘要与版本头，直接交付 FileResponse；verify JSON 永远不受 Range 影响。A2 沿用该规则，不把这条当新回归或完整源摘要已覆盖所有用途（server:2426-2437, 2461-2470）。
- A1 已缓存原图池中额外使用：前端 service/verify 的 90 s timeout 覆盖其中的 fetch/正文，非后端摘要/生成时限。fresh window内不重复 verify；到期后的 verify 是完整基于现时字节的摘要，不是看登记sha或仅stat。A2增加新调用点但未改 A1 的摘要算法/额度。

### 3.2 A2 `/image-preview` 路由入口

1. `_parse_image_preview_tier`：空/缺省512；只固定64/128/256/512/1024/2048，非法400。该路由独立于原 `preview_routes.py` 393行的 `/preview` JSON 与位置读写、GET board preview；既有行为不改（routes:214-393, 430-460, 535-538）。
2. 附件不存在404；源引用先resolve_source(hash_io=False)和状态核对，非源用content_target→路径核对；随后 attachment_access.authorize_read，path/identity/purpose“预览附件”、tool='attachment.preview'。deny403；approve→409 pending_approval 且不创建新审批。和/content的tool名、purpose不同，语义都走统一网关读取效果；本静态对比不声称两路径对每种网关策略都得到相同决定。例如策略针对tool可能不同，需要读策略或运行时验证。此处重点：预览路由必须先通过网关才碰缓存/入队（routes:541-593与server:2374-2418对照）。
3. 授权后懒取得（或在启动构建）同一 cache/scheduler；只查内存索引 `cache.get(attachment_id,tier,recipe_version=recipe)`：不读盘、不stat、不算摘要。服务不可用时保守 202 deferred 并标 service_unavailable；未命中直接 `_enqueue_image_preview`→通常 `request_generation` 立即202 pending，满/忙可deferred/unavailable。202 JSON含 status/tier、安全可选 reason，Cache-Control:no-store/nosniff。202没有预览字节也没Cache绕过（routes:417-427, 494-532, 595-618, 678-681；bg:665-727）。
4. 命中索引候选时先 `resolve_verified_image_snapshot(id,path=auth_path,capture_bytes=False,verify=True)` 用**现时原图字节完整摘要**核 `current_version == entry.content_version`；异常/CancelledError按规定传播/保守（异常不是删旧预览的理由）。一致后 `await asyncio.to_thread(cache.read_payload, entry)` 读预览payload，确认非字节空且len==size，`touch`延迟LRU再 Response 200及8个头：Content-Version、Preview-Recipe/Tier、Original-Width/Height/Bytes、Preview-Width/Height。`Response(content=body)`为内存中bytes发完，与大文件原图的FileResponse/完整快照不同（routes:520-532, 620-665；disk:511-544）。
5. 版本不同（且current_version非空）→invalidate_attachment 清该附件全部recipe/档位磁盘条目（不是只本tier）再入队202；current_version为空/verify失败不返回旧预览，**不立刻删条目，只入队202重建**，条目实际是否旧无法确认。payload损坏/空/大小不符会让cache.read_payload丢该条目、再入队。不能简写为“命中就直接返回旧图”或“所有202都是unavailable/永不生成”（routes:632-681；disk:524-560）。

### 3.3 生成器逻辑、安全 gates 与返回

- gen 真实源字节、白名单头/Pillow 格式一致（JPEG/PNG/WEBP/GIF/BMP）；预检 PNG/GIF/BMP header宽高与懒打开尺寸决定源像素≤50M、解码估算≤160 MiB、源≤24,000,000字节；Pillow炸弹告警升错误，非白名单/不符/损坏/动画/超限按固定reason。GIF/WebP动画、APNG为 animated→上层允许回退原图unavailable；其它平凡损坏/太小/超限同样生成失败/回退语义，**不可把这些预览失败当正式原件缺失**（gen:47-85, 352-524, 527-605）。
- 真正生成再次从源字节 probe（不信传入宽高/alpha/format）；最长边tier不放大、不裁切、EXIF先转正，alpha→RGBA→PNG，灰度/低色数图形保持PNG，照片类可JPEG q85，清理元数据信息，输出≤24M，返回payload+原图像素/字节、预览像素与绑定到源的key；Pillow处理多次 cancel_event 检查。进入某次解码/编码native调用不可强制取消，迟到由上层核对代次后再决定是否发布（gen:662-940, 726-763；bg:448-548, 880-923）。本轮只核对实现存在，不在真实像素上判透明/EXIF质量、压缩质量或真实速度。

### 3.4 磁盘派生缓存：身份、原子写与风险

`<data_dir>/cache/image-previews/<sha256(attachment_id|content_version|recipe_version|tier|media_type)>.bin` + manifest.json（version 1）。cache内存索引按 `(attachment_id,recipe_version,tier)`；旧recipe不出给get但store前L锁需处理。store在_store_lock下校验key/类型/正尺寸/payload≤24M且≤max_bytes，写缓存目录内临时 `.tmp-…bin.part`、flush、尽力fsync、os.replace 到最终bin；更新内存entry、必要时替换旧版本文件、LRU到256MiB、立即持久化manifest（同样临时文件+replace）。在索引更新阶段异常时尽力删final文件返回None；fallback异常时不污染长期可服务索引。触摸只用内存touch，阈值64次或30秒批量写；正常close/flush写脏索引。fsync OSError容许继续及manifest延迟并不等于每次成功响应都已持久化全状态（disk:38-97, 213-297, 325-472, 562-675, 677-727, 849-853）。
启动 `cleanup_on_startup(existing_ids)` 仅缓存目录：删.tmp-*、旧recipe、不存在id、缺文件条目/孤儿.bin、超限LRU；SQL读id在事件循环启动任务，缓存磁盘清在to_thread后台。不是扫历史原图建预览（server:646-679；disk:729-814）。`invalidate_attachment`删该附件全recipe/档位条目/磁盘文件并persist，是磁盘/内存缓存清理，不删原附件材料（disk:711-727）。
**三套预算不能混合相加**：前端原图+预览 Blob 64MiB/128条共享LRU计账；Lite已解码位图32MiB；后端磁盘派生256MiB；这些都是不同地点/类型的受控预算，并非前端/后端总内存。单条预览能达24M等不等于每请求实际这么大，也不能把max当默认已触发。

### 3.5 真实后台并发：不是所有工作都在一个单线程里

下列是代码级默认值/上限，不是本轮测到的占用。

| 阶段 | 位置、并发、作什么 | 证据 |
|---|---|---|
| HTTP首次未命中 | routes await request_generation在调度锁内同步预约，然后 `loop.create_task(_prepare_and_submit)`，立即返回pending。准备任务归调度器所有，不属于这一次HTTP请求，请求断开不取消它；取消、关闭才撤。 | routes:494-514；bg:694-727 |
| 合并、容量、冷却 | job key每`(attachment_id,tier)`，同键 queued/preparing/running时join→pending merged，不同tier/附件不合。inflight ≤ max_workers1+queue_limit16=**至多17**（包括准备、排队、运行；不是17条并行生成）。满→deferred；同键失败冷却默认30s→unavailable，生成失败不自动重试；暂态失败不设长冷却。 | bg:45-50, 176-200, 218-236, 620-663, 695-727, 862-878 |
| **准备一丝（读源bytes+完整摘要）** | 每job事件循环有asyncio准备task。`_prepare_and_submit`对`_digest_tight()`快照，必要时短delay一次重试；调用attachments.resolve_verified_image_snapshot(capture_bytes=True,verify=False)。实际文件读/hash进入**A1共用**`_BoundedDigestExecutor`：专用ThreadPoolExecutor(max_workers=2)，显式准入 max_active2+queue6=8；满了立即返回不阻塞loop、不用默认池；快照只预约promise，非原子预占，后到前台会再次排队/可能超时返空。准备拿到同一句柄的字节+版本后`frozen=bytes(payload)`→线程池提交，**这里复制完整源bytes一次加摘要处理成本**。 | bg:184-214, 289-333, 746-839；attachments.py:1133-1214, 1319-1342, 5072-5110 |
| **真正预览生成** | 单单 `ThreadPoolExecutor(max_workers=IMAGE_PREVIEW_MAX_WORKERS=1,prefix='qio-image-preview')`；worker只接受已取源且冻结的bytes，纯CPU/内存计算做probe/解码/EXIF转正/缩放/编码，不访问DB/服务对象/事件循环。源HTTP下载与后台文件读摘要不在这一线程。生成之后还未写缓存，也不在这里verify复核。 | bg:45-50, 218-220, 448-617；gen:726-940 |
| **完成回写前版本复核** | worker用`loop.call_soon_threadsafe(_on_worker_done)`回loop；成功另起 `_finalize_success` asyncio任务。先检查job取消/代次/结果shape/档位/recipe/附件/versions匹配，再确认附件仍在，并再次 `await resolve_verified_image_snapshot(capture_bytes=False,verify=True)`（**现时源字节完整摘要**）属于共享digest执行器；其入口没有代码中为后台prepare同样的紧张预约闸门。版本不匹配/无法确认不写正式缓存，暂态版本变动确认不记成长期生成冷却。 | bg:880-1000；routes:620-637；attachments.py:1132-1141查看额同源 |
| **落盘** | 仍这些事件循环任务中 `await asyncio.to_thread(self._store_result,cache,key,frozen)`，用Python asyncio默认to_thread线程池，不是生成那个单worker执行器；cache._store_lock串行实际store的Windows磁盘写入与索引，写完若job已取消/失代即尽力撤销，迟到不发布。若写入成功且有效计数completed/cache_writes/notify；错误转安全reason。 | bg:982-1025, 1043-1071；disk:562-675 |
| 后台预取 | `server`登记/上传ready后建普通asyncio任务提前调用prefetch；它与按需求共用同一预约/容量/摘要/生成器，不改并发、`prefetch=True`不另启低优先队列。限制见§3.6。 | server:842-862, 1987, 2320；bg:1267-1347 |
| 取消/关闭 | cancel_attachment提升涉及key的代次、对preparing/queued撤出、running置线程协作取消，不改已经运行native调用；close撤出并await prepare tasks、另在to_thread等running workers最多30s、shutdown线程池(cancel_futures)，再cache.close；server先撤预取/清cache任务→scheduler.close→DB/摘要执行器收口。取消后排队摘要不可强停，结果按代次丢弃。 | bg:336-398, 1075-1141, 1225-1252；server:726-749；attachments.py:1324-1329 |

**为H3静态确定的边界**：一次预约不是一个贯穿全链路的互斥；准备/复核由loop任务并发发起，摘要线程数量上限2，落盘在另一默认线程池，Pillow生成1个线程。这些是逻辑角色槽，实际同时线程数还受事件循环、等待、默认池等调度影响。`await`不在事件循环同步做Pillow/源hash，但已经交给摘要的现时完整读盘/CPU/内存带宽和磁盘cache写与前台请求共享物理资源；Pillow生成也会用CPU/内存。单生成器只保证原生生成不会超过1个并发任务，不保证生成是后台唯一昂贵阶段。取消博/超时/冷却是观测条件，不能从静态值断言必会触发或真实延迟大小。

### 3.6 上传、预取、失效的真实接线

- `POST /api/attachments` 登记源引用ready后调 `_schedule_preview_prefetch(att.id)`；`POST /api/attachments/upload` 工作线程落盘、loop提交附件状态成功且ready才调。只保存task并在done回调回收，不阻塞/不把预取错误当上传失败；没有在接收/授权前提前读源（server:842-862, 1949-1988, 2311-2321）。
- prefetch_image_preview只对明确unrestricted网关、有附件store、ready、PNG/JPG/JPEG/GIF/WEBP/BMP后缀、目标可读且当前scheduler无inflight时入默认tier512（只这一次、不全部六档）；restricted/read_only/缺失/未知模式/not ready/not image/source missing/busy返回 skipped，不新建审批。入队用request_generation(prefetch=True)，纯背景准备读源在该阶段**没有再调用authorize_read**，设计边界是“unrestricted策略下读取本来必然allow且不产生审批”；若网关已变模式或源/ACL在后台读取前变化，或generic preview路由tool策略不同，静态不能证明这个直接源读等于实时授权。需用网关/权限收敛实测与复核问题，不据此下已存在越权结论（bg:1255-1347；server:571-593对比）。
- 失效接线：server重定位前后、retry中/后、delete引用及历史分支、维护清回收后的ok分支调invalidate_image_preview→取消该附件在途+scheduler cache.invalidate_attachment清所有档；不修改源原图内容或附件行。前端内存由租约/池失效通知到window/provider，后端磁盘清与浏览器池清两个事务不同源：任一独立失败不被另一端证明已清理。预取/重启清理失败只记日志（server:2509-2588, 4641-4645；bg:1225-1252）。
