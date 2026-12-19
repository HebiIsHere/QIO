# QIO 0.3.8 Phase 4A2 — 按需多清晰度图片预览与资源复用契约（Lead 冻结）

基线 B：`5996e4a4c6e5c5c5e58ca2aa56c0d7c32329fb9f`（`perf/qio-038-phase4a1`，已验收）。目标分支：`perf/qio-038-phase4a2`。
本契约在实施前冻结；接口名、字段、档位与资源生命周期以此为准。所有提交带 `[skip ci]`。

## 1. 全局约束
- 不改变视觉设计/卡片/交互/缩放层级；不改模型提示词、话题、记忆、知识、提交语义、卡片业务数据结构。
- 不改版本号/更新源/发布配置/已有 DB 迁移；不新增 DB 迁移。
- 全量前端测试 0 次、全量后端测试 0 次、CI 0 次；只跑定向回归。
- 同一生产文件唯一写入者；不并行运行高资源任务；Vitest `--maxWorkers=2`；pytest 单进程。
- 新增 Pillow：仅 Agent A 写 `backend/pyproject.toml` / `backend/uv.lock` / 许可证生成物。

## 2. 档位与尺寸语义（前后端一致）
- 固定档位 `ThumbnailTier = 64 | 128 | 256 | 512 | 1024 | 2048`，以**最长边**为上限。
- 后端 `scale = min(1.0, tier / max(original_width, original_height))`；`preview_w = max(1, round(original_w * scale))`，`preview_h = max(1, round(original_h * scale))`。禁止裁切/拉伸/非必要放大；EXIF 方向先转正，宽高为转正后显示尺寸。
- 前端实际显示需求：`fitScale = min(displayWidthCss/origW, displayHeightCss/origH)`；`paintW=origW*fitScale`，`paintH=origH*fitScale`；`requiredPixels = max(paintW,paintH)*dpr`；档位取能覆盖 requiredPixels 的最小档。原图未知时用 `max(displayWidthCss, displayHeightCss)*dpr` 保守估计。非法/NaN/负数不产生超大请求。
- 原图本身最大边 ≤ tier 时后端不生成冗余预览，返回 202 `status=unavailable`，前端合法回退 A1 原图。requiredPixels > 2048 或 purpose=detail 时前端走原图回退/详情原图。
- 升档立即；降档只看 `targetTier <= currentTier/2` 才切换（2× 迟滞）；是否切换由板级缩放稳定（停止连续缩放约 200 ms）或窗口/DPR/卡片尺寸变化触发。

## 3. 后端接口
### 3.1 `GET /api/attachments/{attachment_id}/image-preview?tier=<T>`
- `tier` 缺省 512；仅接受 64/128/256/512/1024/2048，否则 400。
- 步骤：附件存在（404）→ 源状态/路径核对（409，不合法源不读）→ 与 `/content` 相同 `attachment_access.authorize_read`（deny→403，approve→409 `{code:'pending_approval',...}`；不新增审批触发）→ 查磁盘/内存缓存索引。
- 缓存存在候选：用 A1 `resolve_verified_image_snapshot(attachment_id, path=path, capture_bytes=False, verify=True)` 核对当前内容版本；一致→200 返回预览；不一致→删除旧条目，入队生成，202。
- 缓存不存在：**不做完整摘要**；入队后台生成，202。
- 200 响应头（`Cache-Control: no-store`、`X-Content-Type-Options: nosniff`、真实 `Content-Type`/`Content-Length`）：
  `X-QIO-Content-Version`（原图真实内容版本）、`X-QIO-Preview-Recipe`、`X-QIO-Preview-Tier`、`X-QIO-Original-Width`、`X-QIO-Original-Height`、`X-QIO-Original-Bytes`、`X-QIO-Preview-Width`、`X-QIO-Preview-Height`。
- 202 JSON：`{"status":"pending"|"deferred"|"unavailable", "tier": T}`；可选 `reason`（不含路径/令牌）。`pending` 表示已排队/生成中；`deferred` 队列满；`unavailable` 表示该图不生成预览（原图≤tier、动画、无法可靠处理）。
- 终态拒绝（401/403/404/409）不自动回退原图，不重复审批。
- 不改 `/preview` JSON 接口、不改 `/content`、`/content?verify=1`、Range 规则；Range 不参与 A2。
CORS：只在现有 `expose_headers` 精确追加上述 8 个 `X-QIO-*` 响应头；不动 `allow_origins/methods/headers`。

### 3.2 生成（Agent A：`services/image_preview.py`）
- `IMAGE_PREVIEW_TIERS`、`IMAGE_PREVIEW_DEFAULT_TIER=512`、`IMAGE_PREVIEW_RECIPE_VERSION`（含编码/质量/转正/最长边语义）、`IMAGE_PREVIEW_MAX_SOURCE_PIXELS`、`IMAGE_PREVIEW_MAX_BYTES`。
- 数据类：`ImagePreviewRequest(attachment_id, content_version, tier)`、`ImagePreviewSource(payload_bytes, original_width, original_height, original_bytes, media_type, has_alpha?)`、`ImagePreviewKey(attachment_id, content_version, recipe_version, tier)`、`ImagePreviewResult(key, original_width, original_height, original_bytes, preview_width, preview_height, media_type, payload)`、`ImagePreviewFailure(reason)`。
- `generate_image_preview(source: ImagePreviewSource, *, tier: int, cancel: threading.Event|None=None) -> ImagePreviewResult`（纯函数，不碰 DB/文件；输入字节不可变；使用 Pillow；可取消检查）。
- `inspect_image_source(payload: bytes, original_bytes: int, name: str) -> ImagePreviewSource` 或等价：安全解码前检查实际字节/格式/宽高/总像素/预估解码内存；超限/损坏/非法尺寸抛 `ImagePreviewFailure`。不得关闭 Pillow 解压保护。
- 编码：不透明照片 → JPEG quality 85、optimize；含透明通道 → PNG optimize 保留 alpha；文字/线条图保持清晰。清除 EXIF/GPS 等元数据（生成新图不携带 info/exif）。EXIF 用 `ImageOps.exif_transpose`。动画（GIF/WebP/APNG）→ `ImagePreviewFailure('animated')`，回退原图。
- 输出格式观察：`preview_media_type`；预览输出字节上限 24,000,000。

### 3.3 磁盘缓存（Agent B：`services/image_preview_cache.py`）
- 目录 `<data_dir>/cache/image-previews/`；键 = `sha256(attachment_id|content_version|recipe_version|tier|media_type)` 的 hex + `.bin`；manifest JSON 存 `(attachment_id, recipe, tier) -> {file, content_version, original_*, preview_*, media_type, original_bytes, size, last_used_ns}`；原文件名/路径/令牌绝不入键。
- 缓存上限 256 MiB；LRU 有界；临时文件 `.tmp-*` 写完后 `os.replace` 原子替换；失败/取消清理临时；索引失效可删重建；旧 recipe 逐步淘汰；命中/淘汰用内存态+轻量周期落盘，避免每次命中写 SQLite（不新增 DB 表/迁移）。
- `get(attachment_id, tier)` 返回内存索引条目（不读盘）；`verify_current(attachment_id, tier, content_version)`；`read_payload(entry)` 读取并校验大小（损坏则删除）；`store(key, result)`；`invalidate_attachment(attachment_id)`（删除该附件全部条目+磁盘文件）；`cleanup_on_startup(existing_attachment_ids: set[str])`（清临时/旧 recipe/无附件条目/超限）；`snapshot()/stats()`（entries, bytes, hits, misses, evictions, temp_cleaned）。
- 不把原图/预览当作新附件或写入 stored_path；不复制原图到缓存目录。

### 3.4 后台生成调度（Agent B：`services/image_preview_scheduler.py`）
- 同时最多 1 个生成任务执行（专用 `ThreadPoolExecutor(max_workers=1)`）；等待队列上限 16；同 `(attachment_id, tier)` 在途/排队合并；不同 tier 不合并；前台读取优先（生成不得占用 A1 摘要执行器 active 槽之外的无限资源；摘要复用 A1 有界执行器）。
- 工作线程仅接收不可变纯数据（源快照 bytes/路径/内容版本/tier/recipe）；不跨线程访问 SQLite/AttachmentService/asyncio loop；取消事件在解码前后/编码前后检查；队列满返回 deferred 不阻塞请求；`cancel_attachment(id)` 撤出排队+标记运行取消；`close()` 结束线程池；迟到结果仅在版本仍匹配且未取消时写入。
- 生成 runner（Agent B）：源路径/权限已在入队前由路由核对；后台读取源快照用 `resolve_verified_image_snapshot(attachment_id, path=path, capture_bytes=True, verify=False)`（同一份不可变 bytes + 版本）；若期间取消则不写；生成成功后 key 绑定该版本，写入缓存前核对附件仍存在、内容版本未变（再次 resolve verify）；若失败不写长期缓存、不无限重试。
- 触发：① 路由缓存未命中/版本变化（202）入队；② 新上传/新登记图片 ready 后，仅当当前网关策略允许读取且不产生待审批时低优先级入队 tier=512（不得主动创建审批；restricted 模式不主动预取，由首次覆盖请求按授权结果入队）。禁止启动全量历史扫描/六档预生成。

### 3.5 生命周期接线（Agent B）
- `server.py`：注册 `GET /api/attachments/{id}/image-preview`（在 preview_routes 或单独路由文件，Agent B 拥有 `preview_routes.py` 与 `server.py` 的 A2 接线最小改动）；lifespan 关闭 `scheduler.close()`；启动时调用缓存 cleanup（轻量、不阻塞启动，可在后台小任务中执行）；上传成功 ready 后调用 prefetch hook；删除/重定位/重试边界调用 `scheduler.cancel_attachment(id)` + `cache.invalidate_attachment(id)`。不改 DB 迁移/其他路由语义。

## 4. 前端接口（Agent C 实现；Agent D 消费）
### 4.1 `frontend/src/interactive/render/imageResolution.ts`（新增）
```ts
import type { ThumbnailTier } from "./thumbnailCache";
export const BOARD_ZOOM_SETTLE_MS = 200;
export interface ImageResolutionInput {
  displayWidthCss: number; displayHeightCss: number; dpr: number;
  originalWidth?: number; originalHeight?: number;
  currentTier?: ThumbnailTier;
  purpose: "cover" | "lite" | "detail";
}
export interface ImageResolutionDecision {
  tier: ThumbnailTier; requiredPixels: number;
  useOriginalFallback: boolean; knownOriginalSize: boolean;
}
export function computeImageResolution(input: ImageResolutionInput): ImageResolutionDecision;
export function delayNextFrame(ms?: number): Promise<void>; // 可选
export function nextTierWithHysteresis(current: ThumbnailTier | undefined, target: ThumbnailTier): ThumbnailTier;
```

### 4.2 `frontend/src/services/attachments.ts`（Agent C）
```ts
export interface AttachmentImagePreview {
  blob: Blob; bytes: number; contentVersion: string; recipe: string;
  tier: number; originalWidth: number; originalHeight: number; originalBytes: number;
  previewWidth: number; previewHeight: number;
}
export class AttachmentImagePreviewPendingError extends Error {
  readonly status: "pending" | "deferred" | "unavailable"; readonly tier: number;
}
export async function fetchAttachmentImagePreview(
  id: string, tier: number, options?: { signal?: AbortSignal; timeoutMs?: number }
): Promise<AttachmentImagePreview>;
```
200 → 解析 blob/headers 并校验；202 → 抛 `AttachmentImagePreviewPendingError`（含 status/tier）；401/403 与 A1 相同 resetBackend + `AttachmentRequestError` 元数据；其他非 2xx 抛 `AttachmentRequestError`；取消/超时/连接代次校验语义同 A1。

### 4.3 `frontend/src/interactive/render/boardImageResourcePool.ts`（Agent C）
保持 A1 原有接口/行为/测试语义；扩展：
```ts
export type BoardImageRepresentation = { kind: "original" } | { kind: "preview"; tier: ThumbnailTier; recipe?: string };
// AcquireBoardImageOptions 追加可选字段（全部可选，旧调用不变）：
displayWidthCss?: number; displayHeightCss?: number; dpr?: number;
originalWidth?: number; originalHeight?: number; allowPreview?: boolean;
preferredTier?: ThumbnailTier;
// BoardImageLease 追加可选只读字段：
representation?: BoardImageRepresentation;
originalWidth?: number; originalHeight?: number; originalBytes?: number;
previewWidth?: number; previewHeight?: number; recipe?: string;
// CreateBoardImageResourcePoolOptions 追加：
fetchPreview?: (attachmentId: string, tier: ThumbnailTier, options: { signal: AbortSignal }) => Promise<AttachmentImagePreview>;
previewPendingCooldownMs?: number; // 默认 3000
// BoardImagePoolStats 追加：previewReads, previewBytesRead, previewHits, previewCoalescedJoins, previewFallbacks, previewPending
```
行为：
- purpose=detail → 始终原图（A1 路径+revalidate），不命中预览缓存。
- purpose=cover/lite 且 allowPreview !== false：计算目标档位（优先 `preferredTier`，否则 `computeImageResolution`）；目标 `useOriginalFallback` 或非法 → 原图 A1 路径。
- 预览缓存键 = `boardId|accessScope|attachmentId|preview|tier`（+ recipe 在条目内区分）；原图键保持 A1 不变，二者绝不混用。同键并发合并；复用前按 A1 新鲜窗口/verify 规则（verify 用 `/content?verify=1` 同一授权/版本确认）；`unchanged=false` 淘汰并重取。
- 预览请求收到 `AttachmentImagePreviewPendingError`（202）→ 记录该键 pending 冷却（默认 3s，不被高频重复请求穿透），合法回退一次原图 acquire（复用 A1 的并发合并/lease/预算）；`unavailable` 也回退原图；401/403/404/409 等拒绝**不得**回退，按 A1 终态阻塞语义处理并影响该附件全部表示（原图+所有预览档位）。
- 预算：预览与原图共享 64 MiB / 128 条目 LRU；活跃租约保护不变；stats 区分原图/预览字节与请求计数。
- 失效：`invalidateAttachment` 清该附件所有表示（原图+全部预览档位+在途+pending 冷却）；普通 LRU 淘汰不影响其它表示；板面/scope/连接代次/消费者取消/迟到结果规则继承 A1 R1–R7。

### 4.4 `frontend/src/interactive/render/attachmentScheduler.ts` / `thumbnailCache.ts` / `cardPainter.ts`（Agent C）
- `ThumbnailProviderRequest` 与 `LiteImageProvider.getForCard` 入参追加可选 `displayHeightCss?`, `originalWidth?`, `originalHeight?`；`cardPainter.ts` 传 `displayHeightCss: snapshot.height * scale`；`safeImageFor` 类型同步。
- `getForCard` 档位：新输入存在→`computeImageResolution({purpose:"lite",...})`（结合 current？无状态时可每次都选目标档；A2 迟滞由组件/池旧的合法资源保持；若已有 currentLease 资源则组件不主动降档）；旧调用无新输入→保留 `thumbnailTierFor`。解码最大尺寸继续用档位（档位=最长边；preview 实际尺寸≤tier，decode 到 tier×tier 不放大源图，decodeThumbnailBitmap 按源尺寸缩放）。
- `ThumbnailSourceRequest` 追加可选 `tier: ThumbnailTier`；`BoardCanvas` 的 `acquirePoolSourceForThumbnail` 把 `preferredTier: request.tier` 透传给 `pool.acquire({identity, purpose:"lite", priority: visible→visible else buffer, signal, sizeLimitBytes, preferredTier, allowPreview:true})`；返回 lease.x 与 A1 相同（含原图回退）。
- `thumbnailCache.ts` 仅保留/复用 `ThumbnailTier`/`THUMBNAIL_TIERS`/`thumbnailTierFor`；不改 32 MiB 预算语义。

## 5. 前端组件（Agent D）
### 5.1 `BoardCanvas.vue`
- 继续传 `imageResourcePool`、`imageProvider`、`displayWidthCss=card.w*scaleSafe`、`dpr=currentDpr()`、`claimImageDisplay`；新增 `:display-height-css="card.h * scaleSafe"`、`:resolution-revision="imageResolutionRevision"`。
- 板级集中缩放稳定：watch `scaleSafe` → 重置唯一板级 debounce 定时器（`BOARD_ZOOM_SETTLE_MS=200`）；停止 200ms 后 `imageResolutionRevision++`；首次显示不等该定时器。窗口 resize / DPR 变化也触发 revision++。只用板级 1 个计时器，不每卡建计时器/监听器。
- `attachLiteImageProvider` 取 pool 源：确保 `displayWidthCss`、`displayHeightCss`、`originalWidth/Height`（如卡片 meta.display）传给 provider；不改变 Lite 层级切换/绘制逻辑。
### 5.2 `BoardCard.vue`
- 新 props：`displayHeightCss?: number`、`resolutionRevision?: number`，转发给 `CardAttachmentPreview`（及需要时 CardInlinePreview，但 detail 不改）。
- 原始尺寸保护：监听 `CardAttachmentPreview` 新事件 `image-source-facts`（payload `{attachmentId, contentVersion, representation, originalWidth?, originalHeight?, previewWidth?, previewHeight?}`）；`captureCoverDisplay()` 对预览路径使用可信 `originalWidth/Height`（正整数且与当前附件/版本一致）；原图路径继续用 naturalWidth/Height；无法确认不写。不得因切档重复写 `meta.display`、不改 card.w/h/业务版本；保留 writtenDisplayKeys/claimImageDisplay/displayReceipt 机制。
- 详情仍走 `CardInlinePreview` 的 `purpose:'detail', revalidate:true` 原图路径；不把预览当原图。
### 5.3 `CardAttachmentPreview.vue`（Agent D）
- props 追加 `displayHeightCss?: number`、`resolutionRevision?: number`；extend emits `image-source-facts`。
- 池化封面调用 `pool.acquire({identity, purpose:"cover", priority:"visible", signal, sizeLimitBytes, displayWidthCss, displayHeightCss, dpr, originalWidth, originalHeight, allowPreview:true})`；`previewKey` 纳入 `resolutionRevision`。
- 无闪烁换图：保留 activeLease/activeUrl；新目标档位异步请求；获得新 Blob→新 Object URL→真实解码（Image decode/onload）→再次确认卡片/附件/版本/池代次→原子切换显示来源→新图接管后释放旧 URL/旧 lease。普通升档失败/未完成时旧合法图继续显示；附件切换/删除/权限失效/板面销毁/卸载立即清理所有 active/pending URL 与 lease。快速连续切档用请求代次防止旧结果覆盖新结果。
- 收到 lease 后 emit `image-source-facts`（含 representation/originalWidth/originalHeight/previewWidth/previewHeight/contentVersion/recipe）。
- `image-detail` 路径保持原图；可保留已有预览过渡但最终必须真实原图，不误报原图就绪（不改变既有 detail 入口/长图行为）。旧 sharedImageCard opt-in 分支保留；确认生产封面传 `imageResourcePool` 时不因传 boardId 等误切回旧分支（生产路径不传 boardId/imageProvider 给 BoardCard，沿用 A1）。

## 6. 测试与验证（只定向）
- Agent A：`backend/tests/test_phase4a2_image_preview.py`（横/竖/长/超宽/透明/EXIF/有损无损/小图不放大/非法尺寸/损坏/超大像素/动画回退/六档边界/recipe变化/取消/失败回退/安全）。
- Agent B：`backend/tests/test_phase4a2_image_preview_cache.py`、`test_phase4a2_image_preview_api.py`、`test_phase4a2_image_preview_lifecycle.py`（缓存身份/损坏/淘汰/临时清理/初始化清理/并发合并/权限/401/403/404/409/202/版本变化/删除/重定位/后台任务取消与队列满/迟到完成/摘要读取不为空不存在缓存）。
- Agent C：`frontend/src/interactive/render/__tests__/phase4a2-image-resolution.test.ts`、`phase4a2-image-resource-pool.test.ts`、`phase4a2-thumbnail-preview.test.ts`、`frontend/src/services/__tests__/phase4a2-image-preview.test.ts`。
- Agent D：`frontend/src/components/interactive/__tests__/phase4a2-image-preview-components.test.ts`（缩放/DPR/卡片尺寸/快速缩放/迟滞/升档未完成换附件/卸载/正常↔Lite/同图多卡/详情原图/ObjectURL+lease/3200×2400→512×384/meta.display 保持/长图/竖图/EXIF/无业务写入）。
- Lead：A1 定向回归文件（E 所列）+ `vue-tsc --noEmit` + `git diff --check` + `python scripts/check_docs.py` + 许可证检查。
- Agent E：真实 Edge 探针 B/T 场景 A–H、逐样本、截图、报告；Agent F 独立反例与复核（不改核心生产代码）。

## 7. 文件所有权（唯一写入者）
- Lead：本契约、`docs/status.md`、`docs/performance/phase4a2.md`、集成接线如需、最终提交/推送。
- Agent A：`backend/src/agent/services/image_preview.py`、`backend/pyproject.toml`、`backend/uv.lock`、`licenses/**`/`THIRD-PARTY-NOTICES.md`（许可证生成物）、`backend/tests/test_phase4a2_image_preview.py`。
- Agent B：`backend/src/agent/services/image_preview_cache.py`、`backend/src/agent/services/image_preview_scheduler.py`、`backend/src/agent/api/preview_routes.py`、`backend/src/agent/api/server.py`（A2 最小接线）、`backend/tests/test_phase4a2_image_preview_cache.py`、`test_phase4a2_image_preview_api.py`、`test_phase4a2_image_preview_lifecycle.py`。
- Agent C：`frontend/src/interactive/render/imageResolution.ts`、`boardImageResourcePool.ts`、`thumbnailCache.ts`、`attachmentScheduler.ts`、`cardPainter.ts`、`frontend/src/services/attachments.ts`、对应新测试文件。
- Agent D：`frontend/src/components/interactive/BoardCanvas.vue`、`BoardCard.vue`、`CardAttachmentPreview.vue`、`CardInlinePreview.vue`、`frontend/src/interactive/attachmentPreview.ts`（如需）、对应新测试文件。
- Agent E：`docs/performance/phase4a2-data/**`（除 `independent-review.md`）、性能探针脚本（`docs/performance/phase4a2-data/scripts/**`）。
- Agent F：`docs/performance/phase4a2-data/independent-review.md`、`docs/performance/phase4a2-data/scripts/phase4a2_independent_checks.py`（独立反例脚本）；不写核心生产代码。
