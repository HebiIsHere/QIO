# QIO 第三阶段 B 渲染层冻结契约

基线：940f95fd2779a7eab06fac6c712c61b68ed4c18a；目标分支：perf/qio-038-phase3b。
本契约由 Lead 冻结。只在本职能所有权内提交；不得改 BoardCanvas.vue（Lead 唯一接线）、保存协议、后端、数据库、提示词、依赖锁文件或 CI。

## 不可变业务约束
- liveCards / renderedCards / displayCards / displayGroups / linkGeometry / selection / includedCardIds 保持完整业务集合与既有顺序。新增 render plan 只决定挂载和绘制。
- 不用固定总数上限、抽样或按可见数量截断代替裁剪。卡片部分进入、覆盖视口、负坐标、超大组全部支持。
- 缩放不能写回 card 的任何业务字段；不改 cardDetail.ts 阈值或自动详细逻辑。缩放只决定 CardRenderTier。
- 滚轮上下限、灵敏度、累计量、鼠标锚点不变；查看全部返回的更低 scale 允许进入视口计算。
- 颜色只来自 styles/tokens.css 令牌，不新增全局令牌，不硬编码色值，不改正常模式外观。
- 提交必须含 [skip ci]。各子分支不 push；Lead 统一集成/测试/推送。不运行全量测试或 CI。

## 公共类型
WorldRect、Viewport、ViewSize 来自 interactive/viewport.ts；BoardCard、BoardGroup、BoardState 来自 interactive/types.ts；DisplayLink、CardAnchor、GroupAnchor 来自 interactive/linkEndpoints.ts。纯模块不 import .vue、不访问 Pinia store。DOM 清理用 onScopeDispose/onBeforeUnmount；测试 mock Canvas、ResizeObserver、ImageBitmap、URL、rAF。

## Agent A 所有权
只新增：frontend/src/interactive/render/{viewportCulling.ts,spatialIndex.ts,renderPlan.ts}；frontend/src/composables/useBoardRenderPlan.ts；__tests__/phase3b-a-*.test.ts。

### viewportCulling.ts
导出 ENTER_BUFFER_PX=160、EXIT_BUFFER_PX=260、interface CullingRect{id:string;rect:WorldRect}。
~~~ts
inflateWorldRect(rect: WorldRect, screenPx: number, scale: number): WorldRect;
worldRectsIntersect(a: WorldRect, b: WorldRect): boolean;
cullCardsByViewport(items: readonly CullingRect[], viewWorld: WorldRect, scale: number, options?: { pins?: ReadonlySet<string>; retained?: ReadonlySet<string>; enterBufferPx?: number; exitBufferPx?: number }): { visible: ReadonlySet<string>; buffered: ReadonlySet<string>; pinned: ReadonlySet<string> };
cullGroupsByViewport(items: readonly CullingRect[], viewWorld: WorldRect, scale: number, options?: { retained?: ReadonlySet<string>; enterBufferPx?: number; exitBufferPx?: number }): { visible: ReadonlySet<string>; buffered: ReadonlySet<string> };
~~~
visible=与 viewWorld 有正面积交集；buffered=首次项进入 enter 区后保留到离开 exit 区（retained 中仍在 exit 区者保留），并包含 pins。坐标/尺寸非有限或<=0 不输出 visible，但 pin 存在仍保留其 id 以便保护。先算 bufferWorld=px/safeScale；不 clamp MIN_SCALE。返回 Set 去重，数组查询按输入顺序，不改输入。

### spatialIndex.ts
~~~ts
export interface SpatialIndex { insert(id:string,rect:WorldRect):void; update(id:string,rect:WorldRect):void; remove(id:string):void; query(rect:WorldRect):string[]; clear():void; }
export function createSpatialIndex(options?:{cellSize?:number;maxCellsPerObject?:number}): SpatialIndex;
export function queryVisibleIds(index:SpatialIndex,rect:WorldRect): string[];
export function rectsEqual(a:WorldRect,b:WorldRect):boolean;
~~~
二维网格。负坐标 floor 正确；跨格大卡进全部格；超过 maxCellsPerObject 的跨格对象进单独 oversized 集合仍精确相交；重复 insert/update 去重、remove 后旧位置不命中、update 后旧位置不命中；query 保插入顺序；pan/zoom 不重建索引。建议 cellSize=384/512、maxCells=64，可基准实测微调。

### renderPlan.ts
~~~ts
export interface BoardRenderPlan { visibleCardIds:ReadonlySet<string>; bufferedCardIds:ReadonlySet<string>; fullCardIds:ReadonlySet<string>; lightweightCardIds:ReadonlySet<string>; pinnedCardIds:ReadonlySet<string>; visibleGroupIds:ReadonlySet<string>; visibleLinkIds:ReadonlySet<string>; }
export const FULL_EXIT_SCALE = 0.45; export const FULL_ENTER_SCALE = 0.55;
export interface RenderRect { id:string; rect:WorldRect }
export interface BoardRenderPlanFrame { boardId:string; cards:readonly RenderRect[]; groups?:readonly RenderRect[]; view:Viewport; viewportSize:ViewSize; pinnedCardIds?:ReadonlySet<string>; pinnedGroupIds?:ReadonlySet<string>; visibleLinkIds?:ReadonlySet<string>; }
export interface BoardRenderPlanTrackerOptions { enterBufferPx?:number; exitBufferPx?:number; fullEnterScale?:number; fullExitScale?:number; }
export class BoardRenderPlanTracker { constructor(options?:BoardRenderPlanTrackerOptions); update(frame:BoardRenderPlanFrame):BoardRenderPlan; reset():void; dispose():void; }
export function createBoardRenderPlan(overrides?:Partial<BoardRenderPlan>):BoardRenderPlan;
~~~
按 boardId 隔离；boardId 变化清空保留态。卡片进入 buffered 后用 enter/exit 边界。full/lite：pinned 始终 full；初态 scale>=FULL_EXIT_SCALE 用 full，否则 lite；此前 full 保持 full 直到 scale<FULL_EXIT_SCALE；此前 lite 只有 scale>=FULL_ENTER_SCALE 才恢复 full。fullCardIds 只含 (buffered∩full-mode) 和 pinned；lightweightCardIds=buffered−full（不含 pinned），两者互斥。visibleGroupIds 仅实际与 viewport 相交；预留组另由 Lead 用 cullGroupsByViewport buffered 取；visibleLinkIds 是 D 的 cullLinksByViewport 输出原样复制。返回 Set 不让调用方修改内部状态。

### useBoardRenderPlan.ts
~~~ts
interface UseBoardRenderPlanOptions { boardId:()=>string; cards:()=>readonly RenderRect[]; groups?:()=>readonly RenderRect[]; view:()=>Viewport; viewportSize:()=>ViewSize; pinnedCardIds?:()=>ReadonlySet<string>; pinnedGroupIds?:()=>ReadonlySet<string>; visibleLinkIds?:()=>ReadonlySet<string>; tracker?:BoardRenderPlanTrackerOptions; }
interface BoardRenderPlanView { plan:Readonly<Ref<BoardRenderPlan>>; bufferedGroupIds:Readonly<Ref<ReadonlySet<string>>>; dispose():void; }
function useBoardRenderPlan(options:UseBoardRenderPlanOptions):BoardRenderPlanView;
~~~
调用方 scope 自动清理、手动 dispose 幂等；board switch reset；依赖变化同步反映。不导入 store、不生产画布。

## Agent D 所有权
只新增：frontend/src/interactive/render/{linkCulling.ts,interactionPins.ts,wheelZoomQueue.ts}；frontend/src/composables/useBoardViewportSize.ts；__tests__/phase3b-d-*.test.ts。

### linkCulling.ts
~~~ts
interface LinkCullingOptions { pinnedLinkIds?:ReadonlySet<string>; activeLinkId?:string|null; labelHeight?:number; labelPad?:number; }
interface LinkCullingResult { visibleLinkIds:ReadonlySet<string>; labelVisibleLinkIds:ReadonlySet<string>; boundsById:ReadonlyMap<string,WorldRect>; }
function linkCurveBounds(link:Pick<DisplayLink,'x1'|'y1'|'x2'|'y2'|'curve'>):WorldRect;
function cubicBezierIntersectsRect(p0x:number,p0y:number,p1x:number,p1y:number,p2x:number,p2y:number,p3x:number,p3y:number,rect:WorldRect):boolean;
function cullLinksByViewport(links:readonly DisplayLink[],viewWorld:WorldRect,options?:LinkCullingOptions):LinkCullingResult;
~~~
先用两个端点和两个控制点组成保守包围盒；框外或跨界用 de Casteljau 子分/数值稳健精确判断。必须显示：端点在 view、曲线穿过 view、label 框入 view、active/pinned（含其label）；label 框由 labelX/labelY/labelW 加 labelHeight 默认24、labelPad 默认4。labelVisibleLinkIds 仅实际 label 入视口或 active/pinned 的 label。返回按输入顺序、按 id 去重、不改输入。Drawing/hit order 由 Lead 按原始 link/DisplayLink 顺序过滤。

### interactionPins.ts
~~~ts
interface InteractionPins { editing:Set<string>; dragging:Set<string>; resizing:Set<string>; composing:Set<string>; menuOwners:Set<string>; pendingFocus:Set<string>; activePreview:Set<string>; connecting:Set<string>; conflict:Set<string>; }
type InteractionPinKind=keyof InteractionPins;
function createInteractionPins():InteractionPins;
function setInteractionPin(pins:InteractionPins,kind:InteractionPinKind,cardId:string,active:boolean):void;
function pinCardIds(pins:InteractionPins):ReadonlySet<string>;
function clearInteractionPins(pins:InteractionPins):void; function removeInteractionPinCard(pins:InteractionPins,cardId:string):void;
~~~
空或非法 id 忽略；普通多选不 pin；仅显示态不写 board/不排保存。

### wheelZoomQueue.ts
~~~ts
interface WheelZoomQueueOptions { getView:()=>Viewport; setView:(next:Viewport)=>void; getRect:()=>DOMRectLike; getMinScale:()=>number; sensitivity?:number; schedule?:(run:()=>void)=>number; cancel?:(id:number)=>void; }
interface WheelZoomQueue { enqueue(deltaY:number,client:{x:number;y:number}):void; flush():boolean; cancel():void; dispose():void; pending():number; }
function createWheelZoomQueue(options:WheelZoomQueueOptions):WheelZoomQueue;
~~~
enqueue 不立即 setView；同一帧按输入顺序累积对同一 view 调 zoomAt(factor=wheelZoomFactor(deltaY,sensitivity))，保留每次鼠标锚点、minScale、累计量；flush 同步应用最终值并只 setView 一次。默认 rAF，由注入 schedule 可测。cancel 丢未 flush 输入并取消已排 rAF；dispose 幂等；迟到回调不执行。queue 不读 DOM。

### useBoardViewportSize.ts
~~~ts
interface ViewportRectCache { left:number; top:number; width:number; height:number; }
interface UseBoardViewportSizeOptions { window?:Window; document?:Document; ResizeObserver?:typeof ResizeObserver; requestAnimationFrame?:typeof requestAnimationFrame; cancelAnimationFrame?:typeof cancelAnimationFrame; }
interface BoardViewportSize { size:Readonly<ShallowRef<ViewSize>>; rect:Readonly<ShallowRef<ViewportRectCache>>; refresh():void; scheduleMeasure():void; dispose():void; }
function useBoardViewportSize(element:Readonly<Ref<HTMLElement|null>>,options?:UseBoardViewportSizeOptions):BoardViewportSize;
~~~
集中缓存 clientWidth/clientHeight 及 rect.left/top。ResizeObserver、window resize、visualViewport resize、DPR matchMedia change、visibilitychange visible 和 element ref change 走 rAF 合并；初次挂载及时量，量不到为0。listeners/Observer/rAF 在 onScopeDispose 与 onBeforeUnmount 幂等清理。不能其他 getter 调 DOM 测量；测试注入 fake 并断言滚轮事件期间不读取。

## Agent B 所有权
新增 frontend/src/interactive/render/{cardFrameGeometry.ts,renderTokens.ts,cardLod.ts,textTexture.ts,cardVisualModel.ts,visualCache.ts,cardPainter.ts}、components/interactive/BoardLiteLayer.vue、__tests__/phase3b-b-*.test.ts。
允许最小修改 BoardCard.vue：只将现有顶部 frame geometry 抽到 cardFrameGeometry.ts，并从该模块 import 且 re-export cardFramePath/cardFrameThickness/既有三常量（算法不改，既有导出兼容），BoardCard 原导出仍可用。其余 BoardCard/CSS 接线由 Lead 做。不改 tokens.css；只用现有设计令牌和派生比例，无硬编码颜色。

### cardFrameGeometry.ts / renderTokens.ts
cardFrameGeometry 保留 CARD_FRAME_RADIUS=14、CARD_FRAME_MIN_THICKNESS=1、CARD_FRAME_MAX_THICKNESS=3、cardFrameThickness、cardFramePath。Painter 用相同几何缓存 Path2D：尺寸 key 约两位小数 LRU，不每帧生成字符串；极低缩放可在线细<屏幕像素时简化，但不可普通矩形替代、双线、断角、消失。
renderTokens.ts 导出 RenderTokens 及 RENDER_TOKEN_VARS、readRenderTokens(source?:Element|null)、colorForToken(tokens,token)。从 getComputedStyle 读现有 token 值；支持 'text-primary'/'var(--text-primary)'；不带裸 hex 常量。样式值包含 canvas/surface/elevated/inset/textPrimary/textSecondary/textStrong/textMuted/borderSubtle/borderStrong/accent/link/serif/sans/mono/radius。

### cardLod.ts
~~~ts
type CardRenderTier='full'|'compact'|'texture'|'overview';
function smoothstep(min:number,max:number,value:number):number;
function textDetail(fontSize:number,scale:number,role:'body'|'title'|'meta'):number;
function resolveCardTier(scale:number,previous?:CardRenderTier):CardRenderTier;
function titleDetail(fontSize:number,scale:number):number;
function textureHeight(fontSize:number,role:TextTextureRole):number;
~~~
textDetail 初始：title smoothstep(3.4,6.6,fontSize*scale), meta(4,7.8), body(3.6,7.6)；titleDetail 可按真实界面证据调 min/max 保证 25% 仍辨认标题层级，body/meta 不可改。resolveCardTier 与 A full/lite 一致：未知初态 scale>=.45 full 否则 lite；previous full 保持直到 scale<.45；previous nonfull 只有 scale>=.55 才回 full。full 时无视前态返回 full；lite 内 compact 当 scale>.45（滞回带内）/texture 当 .15<scale<=.45（<=.20 非 overview 初态 texture）；overview 进入 <=.15，previous overview 保留到 scale>.20；previous texture <=.15 进 overview；previous compact <=.15 overview；>=.20 overview 回 texture。测试全比例和反复 hysteresis。业务 displayState 不受影响。

### textTexture.ts / cardVisualModel.ts / visualCache.ts
~~~ts
type TextTextureRole='title'|'paragraph'|'list'|'quote'|'code'|'link'|'meta';
interface TextTextureLine { x:number;y:number;width:number;height:number;role:TextTextureRole;colorToken:string; text?:string;fontSize?:number;fontFamily?:'sans'|'serif'|'mono';fontWeight?:number;backgroundToken?:string;accentToken?:string; }
interface CardVisualSnapshot { boardId:string;cardId:string;version:string|number;width:number;height:number;lines:TextTextureLine[];kind?:string;title?:string;canvasToken?:string;surfaceToken?:string;borderToken?:string;image?:{attachmentId:string;version:string}|null; }
interface VisualBuildOptions { boardId:string;measure?:(text:string,fontSize:number,fontWeight:number,family:'sans'|'serif'|'mono')=>number;maxLines?:number; }
function cardVisualVersion(card:BoardCard):string;
function buildCardVisualSnapshot(card:BoardCard,options:VisualBuildOptions):CardVisualSnapshot;
function snapshotKey(boardId:string,cardId:string,version:string|number,width:number,height:number):string;
class CardVisualCache { constructor(maxEntries?:number); get(key:string):CardVisualSnapshot|undefined; set(key:string,snapshot:CardVisualSnapshot):void; invalidateCard(cardId:string):void; clearBoard(boardId?:string):void; size():number; dispose():void; }
~~~
纹理必须来自真实内容与排版：meta.doc→meta.docText→content 复用现有 docFromCard/parseDocText；heading/paragraph/list/quote/code/link 结构、真实分段/行长/行距/缩进、quote 强调线、code 底、link 颜色、留白；不写回。成果卡 Markdown 利用现有解析依赖提取标题/段/列表/表格/引用/代码，低倍不构建 HTML/highlight/重型表组件。文件/照片/url/code 保留真实标题与元信息。不可固定三条灰线；空卡真实留白并中性提示纹理，不造假内容；解析失败用已有安全文本。宽度通过注入 measure 或保守估字，换行只在 world 像素；不逐字 DOM 测量/getBoundingClientRect；不得先挂全板。快照版本涵盖权威文本、尺寸、kind、附件id/version、名称/href/language/folded等；编辑变更后不返回旧快照。有界 LRU、无 DOM/Vue 实例。正文纹理高约字高30–38%、标题45–55%作为初始可调。

### cardPainter.ts
~~~ts
interface LiteImageProvider { getForCard(input:{boardId:string;card:BoardCard;displayWidthCss:number;dpr:number;visible:boolean;priority?:'visible'|'buffer'}):CanvasImageSource|null; subscribe(listener:()=>void):()=>void; }
interface PaintLiteOptions { context:CanvasRenderingContext2D;viewportSize:ViewSize;view:Viewport;dpr:number;tokens:RenderTokens;cards:readonly BoardCard[];lightweightIds:ReadonlySet<string>;selectedIds?:ReadonlySet<string>;hoveredId?:string|null;highlightId?:string|null;boardId:string;cache?:CardVisualCache;images?:Pick<LiteImageProvider,'getForCard'>;measure?:VisualBuildOptions['measure']; }
interface PaintLiteResult { paintedCardIds:string[];snapshotCount:number; }
function paintLiteBoard(options:PaintLiteOptions):PaintLiteResult;
function createCardTextMeasurer(tokens:RenderTokens):((text:string,fontSize:number,fontWeight:number,family:'sans'|'serif'|'mono')=>number)|null;
function pickLiteCard(cards:readonly {id:string;x:number;y:number;w:number;h:number;folded?:boolean}[],point:{x:number;y:number},lightweightIds:ReadonlySet<string>,selectedIds?:ReadonlySet<string>):string|null;
~~~
实际签名可扩展兼容但以上必须存在，报告给 Lead。单共享 Canvas2D（每板一个，只在 BoardLiteLayer 创建）；CSS视口尺寸×dpr backing透明背景；世界 transform=view平移/scale；DPR只影响清晰度。Path2D evenodd 渐粗右下边框使用 existing geometry，颜色全由 tokens；真实布局/圆角14/字号/行高。每卡纹理来自自己的 snapshot：textDetail 为真实文字 alpha，1-detail 为同位置纹理条 alpha；标题晚于正文简化，连续过渡不一刀切全灰横条；极低 overview 仍保留结构、位置、大小、颜色/图片/标题层级。溢出裁在卡内 body clip；图片用 provider 真 source contain 等比完整保留位置/留白/方向/色彩；未就绪返回 null 时由 Lead 保持完整卡，已加载不得突然消失，不统一灰图标替代。选/悬停/高亮用 accent 等可辨，不画假操作按钮。只画 lightweightIds；返回 paintedCardIds 真实绘制列表；context null 安全返回。命中函数从顶到底或输入逆序配合原有绘制层级、选中状态（实现应满足测试）。

### BoardLiteLayer.vue
props: boardId:string, cards:BoardCard[], plan:BoardRenderPlan, view:Viewport, viewportSize:ViewSize, selectedIds?:readonly string[], hoveredId?:string|null, highlightId?:string|null, imageProvider?:Pick<LiteImageProvider,'getForCard'|'subscribe'>。
一个 canvas（data-im=board-lite-canvas, aria-hidden=true），固定视口尺寸，pointer-events:none，透明，位于 full cards 下方。只有自身一个 canvas/一个 ResizeObserver，不每卡组件/Observer/canvas。用 rAF 合并 cards/plan/view/size/tokens/selection 和 provider 通知后的重绘。创建 context 一次，读 tokens 一次或 theme变化，量视口大小 props 或 fallback 一次，DPR改变重绘。图层不绘制 plan.fullCardIds。onMounted/onBeforeUnmount 清理 subscribe、rAF、cache board entries、canvas/context references。绘制失败不崩板。可暴露少量 dataset 调试指标但不可全局持有旧 DOM。

## Agent C 所有权
新增 frontend/src/interactive/render/{thumbnailCache.ts,attachmentScheduler.ts,displayReceipt.ts}，__tests__/phase3b-c-*.test.ts。
允许最小修改 CardAttachmentPreview.vue 以 opt-in boardId prop 使用缩略图/共享缓存；无 boardId 路径必须完整兼容现有单测。C 不直接改 BoardCard；向 Lead 给接缝/补丁建议。Lead 加 BoardCard props boardId、claimImageDisplay。

### thumbnailCache.ts
~~~ts
type ThumbnailTier=64|128|256|512|1024|2048;
interface ThumbnailCacheKey { boardId:string;attachmentId:string;attachmentVersion:string;resolutionTier:ThumbnailTier; }
const DEFAULT_THUMBNAIL_BYTE_BUDGET=32*1024*1024; const DEFAULT_MAX_CONCURRENT_DECODES=2;
function thumbnailTierFor(displayWidthCss:number,dpr?:number,sourceWidth?:number):ThumbnailTier;
function thumbnailCacheKey(key:ThumbnailCacheKey):string;
interface ThumbnailResource { source:CanvasImageSource;width:number;height:number;bytes:number;close?:()=>void; }
interface ThumbnailStats { entries:number;bytes:number;pinned:number;hits:number;misses:number;evictions:number;closed:number; }
class ThumbnailCache { constructor(options?:{byteBudget?:number}); acquire(key:ThumbnailCacheKey):ThumbnailLease|null; put(key:ThumbnailCacheKey,res:ThumbnailResource):ThumbnailLease; release(lease:ThumbnailLease):void; peek(key:ThumbnailCacheKey):CanvasImageSource|null; invalidateBoard(boardId:string):void; clear():void; dispose():void; stats():ThumbnailStats; }
~~~
ThumbnailLease: key, source,width,height,readonly released?:boolean,release()。按 resource.bytes 有界，LRU 淘汰非 pinned，仍引用不能 close，后释放才 close；重复 key put 旧资源不双 close 当前；invalidateBoard/dispose 幂等，坏/无效 key 隔离。不永久缓存完整原图。可额外有界 raw blob cache，必须版本隔离清理。

### attachmentScheduler.ts
~~~ts
type ThumbnailPriority='visible'|'buffer';
interface ThumbnailProviderRequest { boardId:string;card:BoardCard;displayWidthCss:number;dpr:number;visible:boolean;priority?:ThumbnailPriority; }
interface LiteImageProvider { getForCard(input:{boardId:string;card:BoardCard;displayWidthCss:number;dpr:number;visible:boolean;priority?:ThumbnailPriority}):CanvasImageSource|null; subscribe(listener:()=>void):()=>void; }
function createThumbnailProvider(options?:CreateThumbnailProviderOptions):LiteImageProvider & { setBoard(boardId:string):void; cancelCard(cardId:string):void; invalidateCard(cardId:string):void; getStats():ThumbnailStats & {requests:number;deduped:number;decodeFailures:number;discarded:number}; refresh():void; dispose():void; };
~~~
CreateThumbnailProviderOptions 可包含 cache,maxConcurrent,fetchBytes(attachmentId,signal),decodeBitmap(blob,width,height) 等。仅用 kind==='file' + attachmentPreviewPlan/attachmentIsImage/cardAttachmentId 判断图片，绝不用 kind==='image'。档位按当前显示宽（w*safeScale）与 DPR/原图尺寸；最高不放大超过原图。key 至少 boardId+attachmentId+attachmentVersion+tier，同 key inflight 合并；visible 优先 buffer 低优；并发解码<=2/options；每次只取需要档，不预热整板；setBoard generation bump、abort fetchers、丢弃迟到结果、释放 cache；卡删除/版本变化取消旧任务。失败可显式重试，不永久 blacklist。fetch 不支持 signal 也丢弃迟到结果。默认 fetch 懒动态 import services/attachments.fetchAttachmentBytes，避免测试强耦合。优先 createImageBitmap/OffscreenCanvas/drawImage/缩到目标档；不支持时 HTMLImageElement+object URL+canvas draw+toBlob fallback；成功失败/evict 清 URL、ImageBitmap.close；decode fail 不假成功。返回同步 resident source 并触发请求；未loaded返回null；未就绪靠 Lead 保持 full card。subscribe 回调不持有已卸载组件，unsubscribe 正确移除；dispose 幂等释放。raw bytes cache 若做需容量很小并清，报告中明确首次原始传输、首次解码、缓存复用差别，不能声称首次传输已降低。

### displayReceipt.ts
~~~ts
interface ImageDisplayReceiptLedger { claim(cardId:string,attachmentId:string,attachmentVersion:string):boolean; has(...):boolean; forgetCard(cardId:string):void; clear():void; size():number; }
function createImageDisplayReceiptLedger(boardId:string):ImageDisplayReceiptLedger;
function imageDisplayReceiptKey(boardId:string,cardId:string,attachmentId:string,attachmentVersion:string):string;
function attachmentVersionOf(card:BoardCard):string;
~~~
回执跨 BoardCard 重挂载保留；板级 ledger 由 Lead 持有，离开板释放。首次 true，第二次 false；新附件版本可再写；forgetCard/clear清理；空身份不误写。不含 DOM/Vue实例。

## Agent E（独立验收，不改生产）
自有分支新增并提交 frontend/src/interactive/render/__tests__/phase3b-e-*.test.ts 或 components __tests__；docs/performance/phase3b-data/scripts/phase3b_e_*、visual/e-report.md 及自己摘要。先交付基于本契约的独立行为验收测试/视觉验收计划，等 Lead 发 T SHA/制品后再运行验收与写报告。不得 import 不存在的 prod 文件绕过契约；发现 bug 回报 Lead（可最小复现），不修生产代码来使测试通过。
行为至少：裁剪边界、负坐标、超大卡、缓进缓出、1..2000 全可见不限额、索引跨格/超大/去重顺序、缓存、tier smoothstep 与30次往返、纹理真实结构和不同长度、frame几何兼容、链接两端外/穿越/标签/active、pins/IME/菜单/冲突/预览、缓存 abort/版本/重试/去重/close/release/预算、BoardCard 重挂载状态保持、focus/board switch/destroy late result。
视觉：真实生产前端+Windows WebView2 截图；E 按自己独立计算 expected 可见集合与视口，不复用生产裁剪结果作为答案。输出 total/expectedVisible/actualVisible/fullMounted/lightweightPainted/buffered/missing/duplicate/正式数据丢失；用真实截图/像素采样/图像读取与 Canvas 绘制记录交叉，不凭内部计数器；见 screenshot 内容。100/150%视觉对照、B/T 像素差；50/40/25/15/10/查看全部连续缩放、阈值往返、文字纹理/标题/图片/选中/连线；注意不把浏览器测试与 Tauri 混合。测量与截图分开。

## Agent F（独立性能，不改生产）
自有分支只新增 docs/performance/phase3b-data/ 下 scripts/phase3b_f_*、baseline/f-*、optimized/f-*、desktop/f-*、memory/f-*、visual/f-*、报告。基线 B=940f95fd 本轮实测，不能直接搬旧 phase3a 数字。适配独立 qio_formal：不能 cards===expected.groups===expected；拆分 total/expectedVisible/actualVisible/fullMounted/lightweightPainted/buffered/missing/duplicate，独立世界视口计算预期，截图/采样/内容模型+Canvas绘制记录交叉；计时与截图/堆/log/几何分开。正式每项>=1预热+10有效，B→T→T→B交替，>10%疑似退化补到>=20并归因，不直接当噪声。
矩阵：§12 固定 visible 20 增总卡100..2000；固定1000增可见12,20,56,90,255,1000+2000查看全部；缩放150..5%（合法交互低于25%用查看全部，不能测另建数据，不改生产限制；100→25→100、100→viewAll→100、60→40→60、30→20→30 每个阈值附近30往返）；混合100/250/500含所有种类附件/长正文/多段/表格/折叠/旧code,url/缺文件/极端图，可复现本地测试附件。指标：挂载/稳定/单卡拖动/平移/缩放/组拖动/查看全部/搜索定位/回对话/设置/回设置，DOM/全mount数量/轻量paint数量/JS堆/监听器/最大帧间隔/样式重算/布局/CPU/memory。
真实Windows Tauri Release+WebView2：D0(0/0/0),D1(100/0/0),D2(500/0/0),D3(500/100/200),D4(1000/200/520),D5(2000/0/0)，每版本每适用操作>=10有效。采集QIO主进程、backend、WebView2进程、CPU/CPU时间、WS/private、GPU shared/资源、page faults、失败请求、延迟/最大帧。历史 Release 候选在 D:/qio-dev/QIO_Phase3A_Final_Acceptance/Agent-B/raw/desktop/native-T/qio-T.exe (SHA核对)可作B；T 构建由 Lead 或 F 按可用工具，F 实际完成多少如实记录。
耐久：先工具自检避免 Playwright ElementHandle/locator/console 间接保留旧 DOM；再>=1500次有效操作无头真实前端+真实后端+临时SQLite+fake model，覆盖平移缩放阈值、图片进出、定位、viewAll、编辑离开返回、板切换；检查分离 DOM/旧卡/Observer/监听器/ImageBitmap/URL/缓存。60min后台无头同一页面同一context不刷新不重启，>=3600s，操作成功失败日志、定时H/M/E快照、GC后复核。耐久期间可整理数据/文档；不与正式计时并发高负载。时间不足或失败如实披露。

## Lead 集成要点
只 Lead 改 BoardCanvas.vue、BoardCard.vue 非几何接线、新 runtime orchestrator、phase3b.md/README/architecture/status/final summary。逐个 cherry-pick A/D/B/C，解决接口冲突不丢有效修复。所有新增前端渲染层依赖已装，不改锁。保持完整数据集合、事件签名、既有 refs。E/F 分支与生产独立，由 Lead 合入测试/脚本与实测摘要，正式采集前停止构建/运行负载。被测生产 SHA 与最终 SHA 分开，命令/结果/无效原因/未测如实记录。
