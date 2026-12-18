/**
 * [Phase 4A1 Agent C] 缩略图调度器 × 共享原图资源池 × BoardCanvas 接线集成测试。
 *
 * 覆盖冻结契约「Scheduler / BoardCanvas contract (Agent C)」：
 * 1. acquireSource 取源替代 fetchBytes：lease 仅在解码期间持有，解码后/迟到/失败/超限都恰好 release；
 *    ThumbnailCache 只拥有解码后的缩略资源，绝不持有 lease 或原图 Blob。
 * 2. AbortError 视为取消不记失败；其它拒绝按既有 fetch 失败态处理；refresh 带 refresh:true 重试。
 * 3. invalidateAttachment / clearBlockedAttachment / refresh / dispose 的租约、任务、缓存与通知语义。
 * 4. 与真实 createBoardImageResourcePool 的集成（注入 fetchContent / verifyContent / 假时钟，不触网）：
 *    同附件多个档位共享一次完整读取、新鲜窗口命中、verify 通过/内容变化、显式与 window 失效、终态阻塞与重试。
 * 5. BoardCanvas.vue / BoardCard.vue 的源码级接线契约（池先于 provider 创建、先 provider 后池释放、
 *    blocked 原因映射、acquireSource 桥、模板仅把池传给 BoardCard）。
 *
 * 全部用可控 Promise 与假资源；不启动后端、不发真实请求。
 */
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { afterEach, describe, expect, it, vi } from "vitest";
import { attachmentPreviewPlan } from "../../attachmentPreview";
import { createThumbnailProvider } from "../attachmentScheduler";
import type { CreateThumbnailProviderOptions, ThumbnailProviderRequest, ThumbnailSourceRequest } from "../attachmentScheduler";
import { createBoardImageResourcePool } from "../boardImageResourcePool";
import type { BoardImageLease, BoardImageResourcePool } from "../boardImageResourcePool";
import { ThumbnailCache } from "../thumbnailCache";
import type { ThumbnailCacheKey, ThumbnailResource } from "../thumbnailCache";
import type { BoardCard } from "../../types";

// ---------------------------------------------------------------------------
// 可控 Promise / 假资源 / 清理
// ---------------------------------------------------------------------------

interface Deferred<T> {
  promise: Promise<T>;
  resolve(value: T | PromiseLike<T>): void;
  reject(reason: unknown): void;
}
function deferred<T>(): Deferred<T> {
  let resolve!: Deferred<T>["resolve"];
  let reject!: Deferred<T>["reject"];
  const promise = new Promise<T>((res, rej) => { resolve = res; reject = rej; });
  return { promise, resolve, reject };
}

async function flush(times = 40): Promise<void> {
  for (let i = 0; i < times; i++) await Promise.resolve();
}

const cleanup: Array<() => void> = [];
afterEach(() => {
  while (cleanup.length) {
    const fn = cleanup.pop();
    try { fn?.(); } catch { /* 清理失败不掩盖测试结果 */ }
  }
  vi.restoreAllMocks();
});

interface FakeResource extends ThumbnailResource { closed: number }
function resource(bytes = 1000, width = 128, height = 128): FakeResource {
  const res: FakeResource = {
    source: { fakeDecoded: Math.random() } as unknown as CanvasImageSource,
    width,
    height,
    bytes,
    closed: 0,
    close() { res.closed += 1; },
  };
  return res;
}

function card(id: string, meta: Record<string, unknown> = {}, kind: string = "file"): BoardCard {
  const file = { name: "图.png", attachmentId: "att1", size: 2048, version: "v1", ...((meta.file as Record<string, unknown>) ?? {}) };
  const { file: _ignored, ...rest } = meta;
  return {
    id,
    kind: kind as BoardCard["kind"],
    content: "",
    meta: { ...rest, file },
    x: 0, y: 0, w: 260, h: 200,
    checked: false, hidden: false, folded: false, bookmarked: false, deleted: false,
    createdAt: "", updatedAt: "",
  };
}

function request(c: BoardCard, over: Partial<ThumbnailProviderRequest> = {}): ThumbnailProviderRequest {
  return { boardId: "b1", card: c, displayWidthCss: 100, dpr: 1, visible: true, ...over };
}

function identitySizeLimit(c: BoardCard): number {
  const plan = attachmentPreviewPlan(c.kind, (c.meta ?? {}) as Record<string, unknown>, { desktop: false });
  return plan.imageSizeLimitBytes;
}

function keyOf(c: BoardCard, over: Partial<ThumbnailCacheKey> = {}): ThumbnailCacheKey {
  const file = ((c.meta.file as Record<string, unknown> | undefined) ?? {});
  return {
    boardId: "b1",
    attachmentId: String(file.attachmentId ?? "att1"),
    attachmentVersion: String(file.version ?? "v1"),
    resolutionTier: 128,
    ...over,
  };
}

function abortError(): Error {
  const error = new Error("图片请求已取消");
  error.name = "AbortError";
  return error;
}

interface FakeLease {
  identity: { boardId: string; attachmentId: string };
  blob: Blob;
  bytes: number;
  contentVersion: string;
  invalidated: boolean;
  release: ReturnType<typeof vi.fn>;
  subscribeInvalidated: ReturnType<typeof vi.fn>;
}
function fakeLease(attachmentId = "att1", blob?: Blob, contentVersion = "cv-" + attachmentId): FakeLease {
  const actualBlob = blob ?? new Blob(["RAW:" + attachmentId], { type: "image/png" });
  return {
    identity: { boardId: "b1", attachmentId },
    blob: actualBlob,
    bytes: actualBlob.size,
    contentVersion,
    invalidated: false,
    release: vi.fn(),
    subscribeInvalidated: vi.fn(() => () => undefined),
  };
}

// ---------------------------------------------------------------------------
// 调度器 + 假 acquireSource 的 harness
// ---------------------------------------------------------------------------

interface AcquireCall { req: ThumbnailSourceRequest; d: Deferred<BoardImageLease> }
interface DecodeCall { blob: Blob; width: number; height: number; d: Deferred<ThumbnailResource> }

function harness(over: Partial<CreateThumbnailProviderOptions> = {}) {
  const acquireCalls: AcquireCall[] = [];
  const acquireSource = vi.fn((req: ThumbnailSourceRequest) => {
    const d = deferred<BoardImageLease>();
    acquireCalls.push({ req, d });
    return d.promise;
  });
  const fetchBytes = vi.fn((_id: string, _signal: AbortSignal): never => {
    throw new Error("提供了 acquireSource 时不应调用 fetchBytes");
  });
  const decodeCalls: DecodeCall[] = [];
  const decodeBitmap = vi.fn((blob: Blob, width: number, height: number) => {
    const d = deferred<ThumbnailResource>();
    decodeCalls.push({ blob, width, height, d });
    return d.promise;
  });
  const cache = new ThumbnailCache();
  const provider = createThumbnailProvider({ boardId: "b1", cache, acquireSource, fetchBytes, decodeBitmap, ...over });
  cleanup.push(() => provider.dispose());
  return { provider, cache, acquireSource, acquireCalls, fetchBytes, decodeCalls };
}

async function resolveLease(call: AcquireCall, lease?: FakeLease): Promise<FakeLease> {
  const used = lease ?? fakeLease(call.req.attachmentId);
  call.d.resolve(used as unknown as BoardImageLease);
  await flush();
  return used;
}

async function succeedDecode(call: DecodeCall, res: FakeResource = resource()): Promise<FakeResource> {
  call.d.resolve(res);
  await flush();
  return res;
}

// ---------------------------------------------------------------------------
// 真实资源池（注入 fetchContent / verifyContent / 假时钟，无网络）的 harness
// ---------------------------------------------------------------------------

interface PoolFetchCall { id: string; signal: AbortSignal; d: Deferred<{ blob: Blob; contentVersion: string }> }
interface PoolVerifyCall { id: string; expected: string; signal: AbortSignal; d: Deferred<{ unchanged: boolean; contentVersion: string }> }

function realPoolHarness(options: { listenWindowEvents?: boolean } = {}) {
  let clock = 1000;
  const fetchCalls: PoolFetchCall[] = [];
  const verifyCalls: PoolVerifyCall[] = [];
  const decodeCalls: DecodeCall[] = [];
  const pool: BoardImageResourcePool = createBoardImageResourcePool({
    boardId: "b1",
    resolveAccessScope: async () => "scope:integration-test",
    fetchContent: (id, opts) => {
      const d = deferred<{ blob: Blob; contentVersion: string }>();
      fetchCalls.push({ id, signal: opts.signal, d });
      return d.promise;
    },
    verifyContent: (id, expected, opts) => {
      const d = deferred<{ unchanged: boolean; contentVersion: string }>();
      verifyCalls.push({ id, expected, signal: opts.signal, d });
      return d.promise;
    },
    now: () => clock,
    scheduleTimer: () => null,
    cancelTimer: () => undefined,
    reuseFreshMs: 300,
    handoffGraceMs: 150,
    listenWindowEvents: options.listenWindowEvents === true,
  });
  const cache = new ThumbnailCache();
  const decodeBitmap = vi.fn((blob: Blob, width: number, height: number) => {
    const d = deferred<ThumbnailResource>();
    decodeCalls.push({ blob, width, height, d });
    return d.promise;
  });
  const provider = createThumbnailProvider({
    boardId: "b1",
    cache,
    decodeBitmap,
    acquireSource: (req) => {
      if (req.refresh) pool.retryAttachment(req.attachmentId);
      return pool.acquire({
        identity: { boardId: req.boardId, attachmentId: req.attachmentId },
        purpose: "lite",
        priority: req.priority,
        signal: req.signal,
        sizeLimitBytes: req.sizeLimitBytes,
      });
    },
  });
  // 与 BoardCanvas.vue 完全同口径的池失效 -> 调度器映射。
  const blocking = ["deleted", "auth", "missing", "approval", "revoked"];
  const unsubscribe = pool.subscribeInvalidated((event) => {
    // 修复轮：冻结事件新增 target；这里按新 shape 映射（旧测试以强断言驱动）。
    const target = event.target;
    if (target === "board" || target === "scope") {
      provider.resetBoardResources(target);
    } else {
      provider.invalidateAttachment(event.attachmentId, { blocked: blocking.includes(event.reason) });
    }
  });
  cleanup.push(() => {
    try { unsubscribe(); } catch { /* ignore */ }
    try { provider.dispose(); } catch { /* ignore */ }
    try { pool.dispose(); } catch { /* ignore */ }
  });
  return {
    pool, provider, cache, fetchCalls, verifyCalls, decodeCalls,
    setClock(value: number) { clock = value; },
    advance(ms: number) { clock += ms; },
  };
}

async function succeedPoolFetch(call: PoolFetchCall, blob: Blob, contentVersion: string): Promise<void> {
  call.d.resolve({ blob, contentVersion });
  await flush(120);
}
async function succeedVerify(call: PoolVerifyCall, unchanged: boolean, contentVersion: string): Promise<void> {
  call.d.resolve({ unchanged, contentVersion });
  await flush(120);
}

// ===========================================================================
// 1. acquireSource 取源与租约生命周期
// ===========================================================================
describe("acquireSource 取源替代 fetchBytes；lease 只在解码期间持有", () => {
  it("请求只带展示身份与 priority/signal；解码收到 lease.blob；解码完成后立即 release；缓存只留解码资源", async () => {
    const h = harness();
    const c = card("c1");
    expect(h.provider.getForCard(request(c))).toBeNull();
    await flush();
    expect(h.acquireCalls).toHaveLength(1);
    expect(h.fetchBytes).not.toHaveBeenCalled();
    expect(h.acquireSource).toHaveBeenCalledTimes(1);
    const req = h.acquireCalls[0].req;
    expect(req.boardId).toBe("b1");
    expect(req.attachmentId).toBe("att1");
    expect(req.attachmentVersion).toBe("v1");
    expect(req.priority).toBe("visible");
    expect(req.signal).toBeInstanceOf(AbortSignal);
    expect(req.signal.aborted).toBe(false);
    expect(req.refresh).toBeUndefined();
    // 取源请求不含权限令牌 / 卡 id / 缩放或其它显示状态；新增 R2 的实际上限 sizeLimitBytes。
    expect(req.sizeLimitBytes).toBe(identitySizeLimit(c));
    expect(Object.keys(req).sort()).toEqual(["attachmentId", "attachmentVersion", "boardId", "priority", "signal", "sizeLimitBytes"]);
    expect(h.decodeCalls).toHaveLength(0);

    const rawBlob = new Blob(["FULL-ORIGINAL-BYTES"], { type: "image/png" });
    const lease = fakeLease("att1", rawBlob, "cv-test");
    await resolveLease(h.acquireCalls[0], lease);
    expect(h.decodeCalls).toHaveLength(1);
    expect(h.decodeCalls[0].blob).toBe(lease.blob);
    expect(h.decodeCalls[0].blob).toBe(rawBlob);
    expect(h.decodeCalls[0].width).toBe(128);
    expect(h.decodeCalls[0].height).toBe(128);
    // 解码进行中租约仍被任务持有（原图 Blob 只在解码期间需要）。
    expect(lease.release).not.toHaveBeenCalled();

    const decoded = resource();
    await succeedDecode(h.decodeCalls[0], decoded);
    // 解码完成：租约恰好 release 一次，缓存只拥有解码后的资源。
    expect(lease.release).toHaveBeenCalledTimes(1);
    expect(h.cache.stats()).toMatchObject({ entries: 1, pinned: 1 });
    expect(h.cache.peek(keyOf(c))).toBe(decoded.source);
    expect(h.cache.peek(keyOf(c))).not.toBe(lease.blob);
    expect(h.provider.getForCard(request(c))).toBe(decoded.source);
    expect(h.acquireCalls).toHaveLength(1);
    expect(h.fetchBytes).not.toHaveBeenCalled();
    h.provider.dispose();
    expect(decoded.closed).toBe(1);
    expect(lease.release).toHaveBeenCalledTimes(1);
  });

  it("visible 优先于 buffer；取源到解码完成占用任务槽并发不超过 maxConcurrent", async () => {
    const h = harness({ maxConcurrent: 1 });
    const mk = (id: string) => card(id, { file: { attachmentId: "att-" + id, version: "v1" } });
    h.provider.getForCard(request(mk("b1"), { visible: false, priority: "buffer" }));
    h.provider.getForCard(request(mk("v1"), { visible: true, priority: "visible" }));
    h.provider.getForCard(request(mk("b2"), { visible: false, priority: "buffer" }));
    await flush();
    expect(h.acquireCalls.map((c) => c.req.attachmentId)).toEqual(["att-v1"]);
    expect(h.acquireCalls[0].req.priority).toBe("visible");
    const lease1 = await resolveLease(h.acquireCalls[0]);
    expect(h.decodeCalls).toHaveLength(1);
    // 解码占着唯一任务槽：第二个取源还没开始。
    expect(h.acquireCalls).toHaveLength(1);
    await succeedDecode(h.decodeCalls[0]);
    expect(lease1.release).toHaveBeenCalledTimes(1);
    expect(h.acquireCalls.map((c) => c.req.attachmentId)).toEqual(["att-v1", "att-b1"]);
    expect(h.acquireCalls[1].req.priority).toBe("buffer");
    h.provider.dispose();
  });

  it("同一 key 只 acquire 一次（多卡加入同一任务）；不同档位各自 acquire、各自解码、各自 release", async () => {
    const h = harness({ maxConcurrent: 2 });
    const cA = card("cA");
    const cA2 = card("cA2");
    const cB = card("cB");
    expect(h.provider.getForCard(request(cA, { displayWidthCss: 100 }))).toBeNull();
    expect(h.provider.getForCard(request(cA2, { displayWidthCss: 100 }))).toBeNull();
    await flush();
    expect(h.acquireCalls).toHaveLength(1);
    expect(h.provider.getStats()).toMatchObject({ requests: 1, deduped: 1 });
    const leaseA = await resolveLease(h.acquireCalls[0]);
    expect(h.decodeCalls).toHaveLength(1);
    expect(leaseA.release).not.toHaveBeenCalled();
    const resA = resource(1000, 128, 128);
    await succeedDecode(h.decodeCalls[0], resA);
    expect(leaseA.release).toHaveBeenCalledTimes(1);
    expect(h.provider.getForCard(request(cA, { displayWidthCss: 100 }))).toBe(resA.source);
    expect(h.provider.getForCard(request(cA2, { displayWidthCss: 100 }))).toBe(resA.source);
    expect(h.provider.getStats()).toMatchObject({ entries: 1, pinned: 1 });

    // 同一附件同一版本但不同档位：调度器 key 不同 -> 独立任务独立取源。
    expect(h.provider.getForCard(request(cB, { displayWidthCss: 10 }))).toBeNull();
    await flush();
    expect(h.acquireCalls).toHaveLength(2);
    const leaseB = await resolveLease(h.acquireCalls[1]);
    expect(h.decodeCalls).toHaveLength(2);
    expect(h.decodeCalls[1].width).toBe(64);
    const resB = resource(400, 64, 64);
    await succeedDecode(h.decodeCalls[1], resB);
    expect(leaseB.release).toHaveBeenCalledTimes(1);
    expect(h.provider.getForCard(request(cB, { displayWidthCss: 10 }))).toBe(resB.source);
    expect(h.provider.getForCard(request(cA, { displayWidthCss: 100 }))).toBe(resA.source);
    expect(h.cache.stats().entries).toBe(2);
    expect(h.provider.getStats()).toMatchObject({ entries: 2, requests: 2, deduped: 1 });
    h.provider.dispose();
  });
});

// ===========================================================================
// 2. 取消 / 迟到 / 失败 / AbortError
// ===========================================================================
describe("取消、迟到、失败与 AbortError", () => {
  it("cancelCard：abort acquireSource signal；迟到 lease 恰好 release 一次、不 decode、不写缓存、不通知", async () => {
    const h = harness({ maxConcurrent: 1 });
    const listener = vi.fn();
    h.provider.subscribe(listener);
    const c = card("c1");
    h.provider.getForCard(request(c));
    await flush();
    expect(h.acquireCalls).toHaveLength(1);
    expect(h.acquireCalls[0].req.signal.aborted).toBe(false);
    h.provider.cancelCard("c1");
    expect(h.acquireCalls[0].req.signal.aborted).toBe(true);
    const late = await resolveLease(h.acquireCalls[0]);
    expect(late.release).toHaveBeenCalledTimes(1);
    expect(h.decodeCalls).toHaveLength(0);
    expect(h.cache.stats().entries).toBe(0);
    expect(h.provider.getStats()).toMatchObject({ entries: 0, discarded: 1, failures: 0, cancelled: 0 });
    expect(listener).not.toHaveBeenCalled();
    h.provider.dispose();
  });

  it("decode 期间取消：租约 release 一次；迟到解码资源 close 恰好一次，不入缓存不通知", async () => {
    const h = harness();
    const listener = vi.fn();
    h.provider.subscribe(listener);
    const c = card("c1");
    h.provider.getForCard(request(c));
    await flush();
    const lease = await resolveLease(h.acquireCalls[0]);
    expect(h.decodeCalls).toHaveLength(1);
    h.provider.cancelCard("c1");
    expect(h.acquireCalls[0].req.signal.aborted).toBe(true);
    expect(lease.release).not.toHaveBeenCalled();
    const late = resource();
    await succeedDecode(h.decodeCalls[0], late);
    expect(lease.release).toHaveBeenCalledTimes(1);
    expect(late.closed).toBe(1);
    expect(h.cache.stats().entries).toBe(0);
    expect(h.provider.getStats()).toMatchObject({ entries: 0, discarded: 1, failures: 0 });
    expect(listener).not.toHaveBeenCalled();
    h.provider.dispose();
    expect(late.closed).toBe(1);
  });

  it("decode 失败：租约仍恰好 release 一次，计入 decodeFailures；不自动重试", async () => {
    const h = harness();
    const c = card("c1");
    h.provider.getForCard(request(c));
    await flush();
    const lease = await resolveLease(h.acquireCalls[0]);
    expect(h.decodeCalls).toHaveLength(1);
    h.decodeCalls[0].d.reject(new Error("bad bitmap"));
    await flush();
    expect(lease.release).toHaveBeenCalledTimes(1);
    expect(h.provider.getForCard(request(c))).toBeNull();
    await flush();
    expect(h.acquireCalls).toHaveLength(1);
    expect(h.provider.getStats()).toMatchObject({ decodeFailures: 1, failures: 1, entries: 0 });
    h.provider.dispose();
  });

  it("真实字节超限 / 无效 blob：release 租约、不 decode、记失败；meta 大小超限根本不 acquire", async () => {
    // meta 声明超限：不发起 acquireSource。
    const hMeta = harness();
    const huge = card("huge", { file: { size: 24_000_000 + 1 } });
    expect(hMeta.provider.getForCard(request(huge))).toBeNull();
    expect(hMeta.provider.getForCard(request(huge))).toBeNull();
    await flush();
    expect(hMeta.acquireCalls).toHaveLength(0);
    expect(hMeta.provider.getStats()).toMatchObject({ failures: 1, requests: 0 });
    hMeta.provider.dispose();

    // 真实字节超限：拿到 lease 后发现超出 maxBytes -> 不 decode，lease 归还。
    const h1 = harness({ maxBytes: 4 });
    const c = card("c1", { file: { size: 2 } });
    h1.provider.getForCard(request(c));
    await flush();
    const overLease = fakeLease("att1", new Blob(["12345"]));
    await resolveLease(h1.acquireCalls[0], overLease);
    expect(overLease.release).toHaveBeenCalledTimes(1);
    expect(h1.decodeCalls).toHaveLength(0);
    expect(h1.provider.getForCard(request(c))).toBeNull();
    expect(h1.provider.getStats()).toMatchObject({ failures: 1, entries: 0 });
    expect(h1.acquireCalls[0].req.signal.aborted).toBe(false);
    h1.provider.dispose();

    // lease.blob 不是有效 Blob/ArrayBuffer：同样归还租约并按取源失败处理。
    const h2 = harness();
    const c2 = card("c2");
    h2.provider.getForCard(request(c2));
    await flush();
    const badLease = fakeLease("att1");
    (badLease as unknown as { blob: unknown }).blob = { not: "a blob" };
    await resolveLease(h2.acquireCalls[0], badLease);
    expect(badLease.release).toHaveBeenCalledTimes(1);
    expect(h2.decodeCalls).toHaveLength(0);
    expect(h2.provider.getStats()).toMatchObject({ failures: 1, entries: 0 });
    h2.provider.dispose();
  });

  it("acquireSource 拒绝 AbortError：视为取消不算失败，同卡可再次 getForCard 重试并成功", async () => {
    const h = harness();
    const c = card("c1");
    h.provider.getForCard(request(c));
    await flush();
    h.acquireCalls[0].d.reject(abortError());
    await flush();
    expect(h.provider.getStats()).toMatchObject({ failures: 0, cancelled: 1, entries: 0, blocked: 0 });
    expect(h.decodeCalls).toHaveLength(0);
    // 取消不写失败态、不阻塞：下一次请求重新 acquire。
    expect(h.provider.getForCard(request(c))).toBeNull();
    await flush();
    expect(h.acquireCalls).toHaveLength(2);
    expect(h.acquireCalls[1].req.signal.aborted).toBe(false);
    const lease = await resolveLease(h.acquireCalls[1]);
    expect(h.decodeCalls).toHaveLength(1);
    const res = await succeedDecode(h.decodeCalls[0]);
    expect(lease.release).toHaveBeenCalledTimes(1);
    expect(h.provider.getForCard(request(c))).toBe(res.source);
    h.provider.dispose();
  });

  it("已在取消中的任务收到 AbortError：计入 cancelled/discarded，不写失败态", async () => {
    const h = harness();
    const c = card("c1");
    h.provider.getForCard(request(c));
    await flush();
    h.provider.cancelCard("c1");
    expect(h.acquireCalls[0].req.signal.aborted).toBe(true);
    h.acquireCalls[0].d.reject(abortError());
    await flush();
    expect(h.provider.getStats()).toMatchObject({ failures: 0, cancelled: 1, discarded: 1, entries: 0 });
    expect(h.decodeCalls).toHaveLength(0);
    h.provider.dispose();
  });

  it("acquireSource 非 AbortError 拒绝：按取源失败处理、不自动重试；refresh 带 refresh:true 重发", async () => {
    const h = harness();
    const c = card("c1");
    h.provider.getForCard(request(c));
    await flush();
    h.acquireCalls[0].d.reject(Object.assign(new Error("403 无权限"), { status: 403 }));
    await flush();
    expect(h.provider.getStats()).toMatchObject({ failures: 1, decodeFailures: 0, entries: 0, cancelled: 0 });
    expect(h.provider.getForCard(request(c))).toBeNull();
    await flush();
    expect(h.acquireCalls).toHaveLength(1);
    h.provider.refresh();
    await flush();
    expect(h.acquireCalls).toHaveLength(2);
    expect(h.acquireCalls[1].req.refresh).toBe(true);
    expect(h.acquireCalls[1].req.attachmentId).toBe("att1");
    expect(h.acquireCalls[1].req.signal.aborted).toBe(false);
    const lease = await resolveLease(h.acquireCalls[1]);
    const res = await succeedDecode(h.decodeCalls[0]);
    expect(lease.release).toHaveBeenCalledTimes(1);
    expect(h.provider.getForCard(request(c))).toBe(res.source);
    h.provider.dispose();
  });

  it("setBoard：abort 旧板 acquireSource signal，迟到 lease 归还；旧板请求不启动，新板重新 acquire", async () => {
    const h = harness();
    const c = card("c1");
    h.provider.getForCard(request(c));
    await flush();
    expect(h.acquireCalls[0].req.signal.aborted).toBe(false);
    h.provider.setBoard("b2");
    expect(h.acquireCalls[0].req.signal.aborted).toBe(true);
    expect(h.provider.getForCard(request(c, { boardId: "b1" }))).toBeNull();
    expect(h.provider.getForCard(request(c, { boardId: "b2" }))).toBeNull();
    await flush();
    expect(h.acquireCalls).toHaveLength(2);
    expect(h.acquireCalls[1].req.boardId).toBe("b2");
    const oldLease = await resolveLease(h.acquireCalls[0]);
    expect(oldLease.release).toHaveBeenCalledTimes(1);
    expect(h.decodeCalls).toHaveLength(0);
    expect(h.cache.stats().entries).toBe(0);
    expect(h.provider.getStats()).toMatchObject({ discarded: 1, failures: 0 });
    const lease2 = await resolveLease(h.acquireCalls[1]);
    const res = await succeedDecode(h.decodeCalls[0]);
    expect(lease2.release).toHaveBeenCalledTimes(1);
    expect(h.provider.getForCard(request(c, { boardId: "b2" }))).toBe(res.source);
    expect(h.cache.peek(keyOf(c, { boardId: "b1" }))).toBeNull();
    expect(h.cache.peek(keyOf(c, { boardId: "b2" }))).toBe(res.source);
    h.provider.dispose();
  });
});

// ===========================================================================
// 3. invalidateAttachment / clearBlockedAttachment / refresh / dispose
// ===========================================================================
describe("invalidateAttachment / clearBlockedAttachment / refresh / dispose", () => {
  it("invalidateAttachment：释放已就绪租约并 close 缓存资源、取消该附件 inflight；不影响其它附件；之后可重新 acquire", async () => {
    const h = harness({ maxConcurrent: 3 });
    const c1 = card("c1");
    const c2 = card("c2", { file: { attachmentId: "att2", version: "v1" } });
    const c3 = card("c3", { file: { attachmentId: "att3", version: "v1" } });
    h.provider.getForCard(request(c1));
    h.provider.getForCard(request(c2));
    h.provider.getForCard(request(c3));
    await flush();
    expect(h.acquireCalls.map((c) => c.req.attachmentId)).toEqual(["att1", "att2", "att3"]);
    await resolveLease(h.acquireCalls[0]);
    await resolveLease(h.acquireCalls[1]);
    expect(h.decodeCalls).toHaveLength(2);
    const r1 = resource(1000, 128, 128);
    const r2 = resource(1000, 128, 128);
    await succeedDecode(h.decodeCalls[0], r1);
    await succeedDecode(h.decodeCalls[1], r2);
    expect(h.provider.getForCard(request(c1))).toBe(r1.source);
    expect(h.provider.getForCard(request(c2))).toBe(r2.source);
    const listener = vi.fn();
    h.provider.subscribe(listener);
    expect(h.acquireCalls[2].req.signal.aborted).toBe(false);

    h.provider.invalidateAttachment("att1");
    expect(r1.closed).toBe(1);
    expect(r2.closed).toBe(0);
    expect(h.cache.stats().entries).toBe(1);
    expect(listener.mock.calls.length).toBeGreaterThanOrEqual(1);
    expect(h.provider.getForCard(request(c2))).toBe(r2.source);
    // att3 的 inflight 不受 att1 失效影响。
    expect(h.acquireCalls[2].req.signal.aborted).toBe(false);
    expect(h.provider.getStats()).toMatchObject({ invalidations: 1, blocked: 0, entries: 1 });

    // 非阻塞失效后：下一次 getForCard 立即重新 acquire（不带 refresh）。
    expect(h.provider.getForCard(request(c1))).toBeNull();
    await flush();
    expect(h.acquireCalls).toHaveLength(4);
    expect(h.acquireCalls[3].req.attachmentId).toBe("att1");
    expect(h.acquireCalls[3].req.refresh).toBeUndefined();
    const leaseNew = await resolveLease(h.acquireCalls[3]);
    expect(h.decodeCalls).toHaveLength(3);
    const rNew = resource(1000, 128, 128);
    await succeedDecode(h.decodeCalls[2], rNew);
    expect(leaseNew.release).toHaveBeenCalledTimes(1);
    expect(h.provider.getForCard(request(c1))).toBe(rNew.source);
    expect(r1.closed).toBe(1);
    h.provider.dispose();
  });

  it("invalidateAttachment 对当前板同一附件的全部版本生效（v1 与 v2 都失效并 close）", async () => {
    const h = harness({ maxConcurrent: 2 });
    const v1 = card("c1", { file: { version: "v1" } });
    const v2 = card("c2", { file: { version: "v2" } });
    h.provider.getForCard(request(v1));
    h.provider.getForCard(request(v2));
    await flush();
    expect(h.acquireCalls).toHaveLength(2);
    await resolveLease(h.acquireCalls[0]);
    await resolveLease(h.acquireCalls[1]);
    const r1 = resource(1000, 128, 128);
    const r2 = resource(1000, 128, 128);
    await succeedDecode(h.decodeCalls[0], r1);
    await succeedDecode(h.decodeCalls[1], r2);
    expect(h.provider.getForCard(request(v1))).toBe(r1.source);
    expect(h.provider.getForCard(request(v2))).toBe(r2.source);
    h.provider.invalidateAttachment("att1");
    expect(r1.closed).toBe(1);
    expect(r2.closed).toBe(1);
    expect(h.cache.stats().entries).toBe(0);
    expect(h.provider.getForCard(request(v1))).toBeNull();
    expect(h.provider.getForCard(request(v2))).toBeNull();
    await flush();
    expect(h.acquireCalls).toHaveLength(4);
    expect(h.acquireCalls[2].req.attachmentVersion).toBe("v1");
    expect(h.acquireCalls[3].req.attachmentVersion).toBe("v2");
    h.provider.dispose();
  });

  it("invalidateAttachment({blocked:true})：getForCard 直接 null 不发 acquireSource；clearBlockedAttachment 后带 refresh:true 重试成功", async () => {
    const h = harness();
    const c = card("c1");
    h.provider.getForCard(request(c));
    await flush();
    const lease1 = await resolveLease(h.acquireCalls[0]);
    const r1 = await succeedDecode(h.decodeCalls[0]);
    expect(h.provider.getForCard(request(c))).toBe(r1.source);
    expect(lease1.release).toHaveBeenCalledTimes(1);

    h.provider.invalidateAttachment("att1", { blocked: true });
    expect(r1.closed).toBe(1);
    expect(h.cache.stats().entries).toBe(0);
    expect(h.provider.getStats()).toMatchObject({ blocked: 1, invalidations: 1 });
    // blocked 期间：不发新任务，也不重新 acquire。
    expect(h.provider.getForCard(request(c))).toBeNull();
    await flush();
    expect(h.acquireCalls).toHaveLength(1);
    expect(h.provider.getStats().requests).toBe(1);

    expect(h.provider.getStats().blocked).toBe(1);
    h.provider.clearBlockedAttachment("att1");
    expect(h.provider.getStats().blocked).toBe(0);
    expect(h.provider.getForCard(request(c))).toBeNull();
    await flush();
    expect(h.acquireCalls).toHaveLength(2);
    expect(h.acquireCalls[1].req.refresh).toBe(true);
    expect(h.acquireCalls[1].req.attachmentId).toBe("att1");
    const lease2 = await resolveLease(h.acquireCalls[1]);
    expect(h.decodeCalls).toHaveLength(2);
    const r2 = await succeedDecode(h.decodeCalls[1]);
    expect(lease2.release).toHaveBeenCalledTimes(1);
    expect(h.provider.getForCard(request(c))).toBe(r2.source);
    expect(h.provider.getStats().blocked).toBe(0);
    // 幂等 / 非法输入不抛错。
    expect(() => h.provider.clearBlockedAttachment("att1")).not.toThrow();
    expect(() => h.provider.clearBlockedAttachment("")).not.toThrow();
    h.provider.dispose();
  });

  it("非阻塞 invalidate（changed / relocated）：不拉黑，getForCard 下一次直接重新 acquire（不带 refresh）", async () => {
    const h = harness();
    const c = card("c1");
    h.provider.getForCard(request(c));
    await flush();
    await resolveLease(h.acquireCalls[0]);
    const r1 = await succeedDecode(h.decodeCalls[0]);
    expect(h.provider.getForCard(request(c))).toBe(r1.source);
    h.provider.invalidateAttachment("att1", { blocked: false });
    expect(r1.closed).toBe(1);
    expect(h.provider.getStats().blocked).toBe(0);
    expect(h.provider.getForCard(request(c))).toBeNull();
    await flush();
    expect(h.acquireCalls).toHaveLength(2);
    expect(h.acquireCalls[1].req.refresh).toBeUndefined();
    const lease2 = await resolveLease(h.acquireCalls[1]);
    const r2 = await succeedDecode(h.decodeCalls[1]);
    expect(lease2.release).toHaveBeenCalledTimes(1);
    expect(h.provider.getForCard(request(c))).toBe(r2.source);
    h.provider.dispose();
  });

  it("refresh：保留 ready 缓存与解码资源、取消 inflight 旧取源（迟到 lease 归还）、清失败态并带 refresh:true 重试", async () => {
    const h = harness({ maxConcurrent: 3 });
    const cReady = card("cReady");
    const cInflight = card("cInflight", { file: { attachmentId: "att2", version: "v1" } });
    const cFailed = card("cFailed", { file: { attachmentId: "att3", version: "v1" } });
    h.provider.getForCard(request(cReady));
    await flush();
    const readyLease = await resolveLease(h.acquireCalls[0]);
    const rReady = resource(1000, 128, 128);
    await succeedDecode(h.decodeCalls[0], rReady);
    expect(h.provider.getForCard(request(cReady))).toBe(rReady.source);
    expect(readyLease.release).toHaveBeenCalledTimes(1);

    h.provider.getForCard(request(cInflight));
    await flush();
    h.provider.getForCard(request(cFailed));
    await flush();
    expect(h.acquireCalls).toHaveLength(3);
    expect(h.acquireCalls[1].req.attachmentId).toBe("att2");
    expect(h.acquireCalls[2].req.attachmentId).toBe("att3");
    h.acquireCalls[2].d.reject(new Error("boom"));
    await flush();
    expect(h.provider.getStats().failures).toBe(1);
    expect(h.acquireCalls[1].req.signal.aborted).toBe(false);

    h.provider.refresh();
    // inflight 任务的取源 signal 被 abort；旧任务迟到 lease 只归还、不解码。
    expect(h.acquireCalls[1].req.signal.aborted).toBe(true);
    await flush();
    expect(h.acquireCalls).toHaveLength(5);
    const retried = h.acquireCalls.slice(3);
    expect(retried.map((c) => c.req.attachmentId).sort()).toEqual(["att2", "att3"]);
    expect(retried.every((c) => c.req.refresh === true)).toBe(true);
    const oldLease = await resolveLease(h.acquireCalls[1], fakeLease("att2"));
    expect(oldLease.release).toHaveBeenCalledTimes(1);
    expect(h.decodeCalls).toHaveLength(1);
    expect(h.provider.getStats().discarded).toBeGreaterThanOrEqual(1);
    // 已就绪的缓存租约保留。
    expect(rReady.closed).toBe(0);
    expect(h.provider.getForCard(request(cReady))).toBe(rReady.source);
    expect(h.acquireCalls).toHaveLength(5);

    const call2 = retried.find((c) => c.req.attachmentId === "att2")!;
    const call3 = retried.find((c) => c.req.attachmentId === "att3")!;
    const lease2 = await resolveLease(call2, fakeLease("att2"));
    const lease3 = await resolveLease(call3, fakeLease("att3"));
    expect(h.decodeCalls).toHaveLength(3);
    const decode2 = h.decodeCalls.find((d) => d.blob === lease2.blob)!;
    const decode3 = h.decodeCalls.find((d) => d.blob === lease3.blob)!;
    expect(decode2).toBeDefined();
    expect(decode3).toBeDefined();
    const r2 = resource(1000, 128, 128);
    const r3 = resource(1000, 128, 128);
    await succeedDecode(decode2, r2);
    await succeedDecode(decode3, r3);
    expect(lease2.release).toHaveBeenCalledTimes(1);
    expect(lease3.release).toHaveBeenCalledTimes(1);
    expect(h.provider.getForCard(request(cInflight))).not.toBeNull();
    expect(h.provider.getForCard(request(cFailed))).not.toBeNull();
    expect(h.cache.stats().entries).toBe(3);
    h.provider.dispose();
  });

  it("refresh 也重试 blocked 的卡：清 blocked 并带 refresh:true 重新 acquire", async () => {
    const h = harness();
    const c = card("c1");
    h.provider.getForCard(request(c));
    await flush();
    expect(h.acquireCalls).toHaveLength(1);
    h.provider.invalidateAttachment("att1", { blocked: true });
    expect(h.acquireCalls[0].req.signal.aborted).toBe(true);
    expect(h.provider.getStats().blocked).toBe(1);
    expect(h.provider.getForCard(request(c))).toBeNull();
    await flush();
    expect(h.acquireCalls).toHaveLength(1);
    h.provider.refresh();
    await flush();
    expect(h.provider.getStats().blocked).toBe(0);
    expect(h.acquireCalls).toHaveLength(2);
    expect(h.acquireCalls[1].req.refresh).toBe(true);
    expect(h.acquireCalls[1].req.signal.aborted).toBe(false);
    const lease = await resolveLease(h.acquireCalls[1]);
    expect(h.decodeCalls).toHaveLength(1);
    const res = await succeedDecode(h.decodeCalls[0]);
    expect(lease.release).toHaveBeenCalledTimes(1);
    expect(h.provider.getForCard(request(c))).toBe(res.source);
    h.provider.dispose();
  });

  it("dispose：abort inflight acquireSource、迟到 lease 只归还、不解码不通知；幂等且之后所有入口安全无请求", async () => {
    const h = harness({ maxConcurrent: 1 });
    const listener = vi.fn();
    h.provider.subscribe(listener);
    const c = card("c1");
    h.provider.getForCard(request(c));
    await flush();
    expect(h.acquireCalls).toHaveLength(1);
    h.provider.dispose();
    expect(h.acquireCalls[0].req.signal.aborted).toBe(true);
    const late = await resolveLease(h.acquireCalls[0]);
    expect(late.release).toHaveBeenCalledTimes(1);
    expect(h.decodeCalls).toHaveLength(0);
    expect(h.cache.stats().entries).toBe(0);
    expect(h.provider.getStats()).toMatchObject({ entries: 0, pinned: 0 });
    expect(listener).not.toHaveBeenCalled();
    expect(() => h.provider.dispose()).not.toThrow();
    expect(h.provider.getForCard(request(c))).toBeNull();
    expect(() => h.provider.refresh()).not.toThrow();
    expect(() => h.provider.setBoard("b2")).not.toThrow();
    expect(() => h.provider.cancelCard("c1")).not.toThrow();
    expect(() => h.provider.invalidateCard("c1")).not.toThrow();
    expect(() => h.provider.invalidateAttachment("att1", { blocked: true })).not.toThrow();
    expect(() => h.provider.clearBlockedAttachment("att1")).not.toThrow();
    await flush();
    expect(h.acquireCalls).toHaveLength(1);
    expect(h.decodeCalls).toHaveLength(0);
    expect(listener).not.toHaveBeenCalled();
  });
});

// ===========================================================================
// 4. 与真实 BoardImageResourcePool 的集成
// ===========================================================================
describe("真实 BoardImageResourcePool × 调度器集成（共享完整读取 / verify / 失效 / 终态）", () => {
  it("两张卡同附件不同档位：池只发一次完整读取；两个任务解码同一完整 Blob、各得独立解码资源；解码后租约全部归还且条目可复用", async () => {
    const h = realPoolHarness();
    const cA = card("cA");
    const cB = card("cB");
    expect(h.provider.getForCard(request(cA, { displayWidthCss: 100 }))).toBeNull();
    expect(h.provider.getForCard(request(cB, { displayWidthCss: 10 }))).toBeNull();
    await flush(120);
    expect(h.fetchCalls).toHaveLength(1);
    expect(h.fetchCalls[0].id).toBe("att1");
    expect(h.fetchCalls[0].signal).toBeInstanceOf(AbortSignal);
    const fullBlob = new Blob(["FULL-ORIGINAL-ATT1"], { type: "image/png" });
    await succeedPoolFetch(h.fetchCalls[0], fullBlob, "cv1");
    expect(h.decodeCalls).toHaveLength(2);
    expect(h.decodeCalls[0].blob).toBe(fullBlob);
    expect(h.decodeCalls[1].blob).toBe(fullBlob);
    expect(h.fetchCalls).toHaveLength(1);
    // 两个调度任务都在解码、持有各一份池租约；解码完即归还。
    expect(h.pool.stats().references).toBe(2);
    const rA = resource(1000, 128, 128);
    const rB = resource(400, 64, 64);
    h.decodeCalls[0].d.resolve(rA);
    h.decodeCalls[1].d.resolve(rB);
    await flush(120);
    const srcA = h.provider.getForCard(request(cA, { displayWidthCss: 100 }));
    const srcB = h.provider.getForCard(request(cB, { displayWidthCss: 10 }));
    expect(srcA).not.toBeNull();
    expect(srcB).not.toBeNull();
    expect(new Set([srcA, srcB]).size).toBe(2);
    expect(srcA).toBe(rA.source);
    expect(srcB).toBe(rB.source);
    expect(rA.source).not.toBe(rB.source);
    expect(h.pool.stats()).toMatchObject({ entries: 1, bytes: fullBlob.size, references: 0, fullContentReads: 1, hits: 0, misses: 1 });
    expect(h.pool.stats().coalescedJoins).toBe(1); // 两档位各一个 job，但共享同一池 key：第二 job 加入同一次完整读取
    expect(h.pool.stats().released).toBeGreaterThanOrEqual(2);
    expect(h.provider.getStats()).toMatchObject({ entries: 2, requests: 2, deduped: 0 });
    expect(h.cache.stats()).toMatchObject({ entries: 2, pinned: 2 });
  });

  it("复用：新鲜窗口内直接命中池条目不 verify；超过 reuseFreshMs 后 verify 通过（unchanged=true）复用条目，不发第二次完整读取，decode 仍收到完整原图 Blob", async () => {
    const h = realPoolHarness();
    const cA = card("cA");
    h.provider.getForCard(request(cA, { displayWidthCss: 100 }));
    await flush(120);
    expect(h.fetchCalls).toHaveLength(1);
    const fullBlob = new Blob(["FULL-ORIGINAL-ATT1-V1"], { type: "image/png" });
    await succeedPoolFetch(h.fetchCalls[0], fullBlob, "cv1");
    expect(h.decodeCalls).toHaveLength(1);
    const r1 = resource(1000, 128, 128);
    await succeedDecode(h.decodeCalls[0], r1);
    expect(h.provider.getForCard(request(cA, { displayWidthCss: 100 }))).toBe(r1.source);
    expect(h.pool.stats().references).toBe(0);

    // 新鲜窗口内（+100ms <= 300ms）：池直接命中，不 verify、不再读取。
    h.advance(100);
    const cC = card("cC");
    expect(h.provider.getForCard(request(cC, { displayWidthCss: 50 }))).toBeNull();
    await flush(120);
    expect(h.verifyCalls).toHaveLength(0);
    expect(h.decodeCalls).toHaveLength(2);
    expect(h.decodeCalls[1].width).toBe(64);
    const r2 = resource(400, 64, 64);
    await succeedDecode(h.decodeCalls[1], r2);
    expect(h.provider.getForCard(request(cC, { displayWidthCss: 50 }))).toBe(r2.source);
    expect(h.fetchCalls).toHaveLength(1);
    expect(h.pool.stats().hits).toBeGreaterThanOrEqual(1);

    // 超过 reuseFreshMs（1000 -> 1600）：先 verify，不直接复用过期条目。
    h.advance(500);
    const cB = card("cB");
    expect(h.provider.getForCard(request(cB, { displayWidthCss: 300 }))).toBeNull();
    await flush(120);
    expect(h.verifyCalls).toHaveLength(1);
    expect(h.verifyCalls[0].id).toBe("att1");
    expect(h.verifyCalls[0].expected).toBe("cv1");
    expect(h.verifyCalls[0].signal).toBeInstanceOf(AbortSignal);
    expect(h.fetchCalls).toHaveLength(1);
    await succeedVerify(h.verifyCalls[0], true, "cv1");
    expect(h.fetchCalls).toHaveLength(1);
    expect(h.decodeCalls).toHaveLength(3);
    expect(h.decodeCalls[2].blob).toBe(fullBlob);
    expect(h.decodeCalls[2].width).toBe(512);
    const r3 = resource(2000, 512, 512);
    await succeedDecode(h.decodeCalls[2], r3);
    expect(h.provider.getForCard(request(cB, { displayWidthCss: 300 }))).toBe(r3.source);
    expect(h.pool.stats()).toMatchObject({ entries: 1, references: 0, fullContentReads: 1, validations: 1, validationHits: 1, validationChanged: 0 });
    expect(r1.closed).toBe(0);
    expect(r2.closed).toBe(0);
  });

  it("verify 返回 unchanged=false：旧内容失效（不阻塞）、广播 changed 清理旧缩略图且仅自动续排原本等待的新卡，重新读取解码出新缩略资源", async () => {
    const h = realPoolHarness();
    const cA = card("cA");
    h.provider.getForCard(request(cA, { displayWidthCss: 100 }));
    await flush(120);
    const blob1 = new Blob(["FULL-ORIGINAL-ATT1-V1"], { type: "image/png" });
    await succeedPoolFetch(h.fetchCalls[0], blob1, "cv1");
    const r1 = resource(1000, 128, 128);
    await succeedDecode(h.decodeCalls[0], r1);
    expect(h.provider.getForCard(request(cA, { displayWidthCss: 100 }))).toBe(r1.source);
    expect(h.pool.stats().references).toBe(0);

    h.advance(500);
    const cB = card("cB");
    expect(h.provider.getForCard(request(cB, { displayWidthCss: 300 }))).toBeNull();
    await flush(120);
    expect(h.verifyCalls).toHaveLength(1);
    await succeedVerify(h.verifyCalls[0], false, "cv2");
    // unchanged=false 绝不复用旧条目：池同步广播 changed → BoardCanvas 映射为非阻塞 invalidate，
    // 调度器同步清掉旧缩略图与旧任务；池随后已为原等待者自动开启新读取（只允许这一次，不再绕圈）。
    expect(h.provider.getStats().blocked).toBe(0);
    expect(h.pool.stats().blocked).toBe(0);
    expect(r1.closed).toBe(1);
    expect(h.cache.stats().entries).toBe(0);
    expect(h.fetchCalls).toHaveLength(2);
    expect(h.fetchCalls[1].id).toBe("att1");
    // 原 waiting 卡在 changed 广播后已自动续排新 job（非 ready 不绕过），不再额外请求。
    expect(h.provider.getForCard(request(cB, { displayWidthCss: 300 }))).toBeNull();
    await flush(120);
    expect(h.fetchCalls).toHaveLength(2);
    const blob2 = new Blob(["FULL-ORIGINAL-ATT1-V2"], { type: "image/png" });
    await succeedPoolFetch(h.fetchCalls[1], blob2, "cv2");
    const decodeBefore = h.decodeCalls.length;
    expect(decodeBefore).toBe(2); // 旧解码不含被取消的迟到资源；仅新读取产生第二个解码
    const decodeForNew = h.decodeCalls[h.decodeCalls.length - 1];
    expect(decodeForNew.blob).toBe(blob2);
    expect(decodeForNew.width).toBe(512);
    const r2 = resource(2000, 512, 512);
    await succeedDecode(decodeForNew, r2);
    expect(h.provider.getForCard(request(cB, { displayWidthCss: 300 }))).toBe(r2.source);
    expect(h.pool.stats()).toMatchObject({ fullContentReads: 2, validations: 1, validationChanged: 1, blocked: 0 });
    expect(h.pool.stats().references).toBe(0);
    // 新的缩略资源来自新完整原图；旧缩略资源只关闭一次。
    expect(r2.source).not.toBe(r1.source);
    expect(r1.closed).toBe(1);
    expect(h.decodeCalls[h.decodeCalls.length - 1].blob).toBe(blob2);
  });

  it("显式池失效 deleted + block：经监听桥清调度器缓存/close 解码资源并 blocked；retry 后重新读取成功", async () => {
    const h = realPoolHarness();
    const cA = card("cA");
    h.provider.getForCard(request(cA, { displayWidthCss: 100 }));
    await flush(120);
    const blob1 = new Blob(["FULL-ORIGINAL-ATT1-V1"], { type: "image/png" });
    await succeedPoolFetch(h.fetchCalls[0], blob1, "cv1");
    const r1 = resource(1000, 128, 128);
    await succeedDecode(h.decodeCalls[0], r1);
    expect(h.provider.getForCard(request(cA, { displayWidthCss: 100 }))).toBe(r1.source);

    h.pool.invalidateAttachment("att1", { reason: "deleted", block: true });
    expect(r1.closed).toBe(1);
    expect(h.cache.stats().entries).toBe(0);
    expect(h.provider.getStats().blocked).toBe(1);
    expect(h.provider.getStats().invalidations).toBeGreaterThanOrEqual(1);
    expect(h.pool.stats().blocked).toBe(1);
    // 同步阻塞：不发新任务。
    expect(h.provider.getForCard(request(cA, { displayWidthCss: 100 }))).toBeNull();
    await flush(120);
    expect(h.fetchCalls).toHaveLength(1);

    // 重试：清池 tombstone + 调度器 blocked；下一次 acquire 重新读取完整内容。
    h.pool.retryAttachment("att1");
    h.provider.clearBlockedAttachment("att1");
    expect(h.provider.getStats().blocked).toBe(0);
    expect(h.provider.getForCard(request(cA, { displayWidthCss: 100 }))).toBeNull();
    await flush(120);
    expect(h.fetchCalls).toHaveLength(2);
    const blob2 = new Blob(["FULL-ORIGINAL-ATT1-V2"], { type: "image/png" });
    await succeedPoolFetch(h.fetchCalls[1], blob2, "cv2");
    expect(h.decodeCalls).toHaveLength(2);
    expect(h.decodeCalls[1].blob).toBe(blob2);
    const r2 = resource(1000, 128, 128);
    await succeedDecode(h.decodeCalls[1], r2);
    expect(h.provider.getForCard(request(cA, { displayWidthCss: 100 }))).toBe(r2.source);
    expect(h.pool.stats()).toMatchObject({ entries: 1, references: 0, fullContentReads: 2, blocked: 0 });
    expect(h.provider.getStats().blocked).toBe(0);
  });

  it("window qio:attachment-resource-invalidated：relocated 非阻塞失效并允许重新读取；deleted 阻塞失效；pool.dispose 后不再响应", async () => {
    const h = realPoolHarness({ listenWindowEvents: true });
    const cA = card("cA");
    h.provider.getForCard(request(cA, { displayWidthCss: 100 }));
    await flush(120);
    const blob1 = new Blob(["FULL-ORIGINAL-ATT1-V1"], { type: "image/png" });
    await succeedPoolFetch(h.fetchCalls[0], blob1, "cv1");
    const r1 = resource(1000, 128, 128);
    await succeedDecode(h.decodeCalls[0], r1);
    expect(h.provider.getForCard(request(cA, { displayWidthCss: 100 }))).toBe(r1.source);

    window.dispatchEvent(new CustomEvent("qio:attachment-resource-invalidated", { detail: { attachmentId: "att1", reason: "relocated" } }));
    expect(r1.closed).toBe(1);
    expect(h.cache.stats().entries).toBe(0);
    expect(h.provider.getStats().blocked).toBe(0);
    expect(h.pool.stats().blocked).toBe(0);
    expect(h.provider.getForCard(request(cA, { displayWidthCss: 100 }))).toBeNull();
    await flush(120);
    expect(h.fetchCalls).toHaveLength(2);
    const blob2 = new Blob(["FULL-ORIGINAL-ATT1-V2"], { type: "image/png" });
    await succeedPoolFetch(h.fetchCalls[1], blob2, "cv2");
    expect(h.decodeCalls).toHaveLength(2);
    const r2 = resource(1000, 128, 128);
    await succeedDecode(h.decodeCalls[1], r2);
    expect(h.provider.getForCard(request(cA, { displayWidthCss: 100 }))).toBe(r2.source);

    window.dispatchEvent(new CustomEvent("qio:attachment-resource-invalidated", { detail: { attachmentId: "att1", reason: "deleted" } }));
    expect(r2.closed).toBe(1);
    expect(h.cache.stats().entries).toBe(0);
    expect(h.provider.getStats().blocked).toBe(1);
    expect(h.pool.stats().blocked).toBe(1);
    expect(h.provider.getForCard(request(cA, { displayWidthCss: 100 }))).toBeNull();
    await flush(120);
    expect(h.fetchCalls).toHaveLength(2);

    h.pool.dispose();
    expect(() => window.dispatchEvent(new CustomEvent("qio:attachment-resource-invalidated", { detail: { attachmentId: "att1", reason: "deleted" } }))).not.toThrow();
  });

  it("池终态 403：池阻塞并通知，调度器同步 blocked 且不重复请求；retry + clearBlocked 后恢复", async () => {
    const h = realPoolHarness();
    const cA = card("cA");
    h.provider.getForCard(request(cA, { displayWidthCss: 100 }));
    await flush(120);
    expect(h.fetchCalls).toHaveLength(1);
    h.fetchCalls[0].d.reject(Object.assign(new Error("附件无法访问（403）"), { status: 403 }));
    await flush(120);
    expect(h.pool.stats().blocked).toBe(1);
    expect(h.pool.stats().fullFailures).toBe(1);
    expect(h.provider.getStats().blocked).toBe(1);
    expect(h.provider.getStats().failures).toBe(0);
    expect(h.provider.getStats().invalidations).toBeGreaterThanOrEqual(1);
    expect(h.cache.stats().entries).toBe(0);
    expect(h.decodeCalls).toHaveLength(0);
    expect(h.provider.getForCard(request(cA, { displayWidthCss: 100 }))).toBeNull();
    await flush(120);
    expect(h.fetchCalls).toHaveLength(1);

    h.pool.retryAttachment("att1");
    h.provider.clearBlockedAttachment("att1");
    expect(h.provider.getStats().blocked).toBe(0);
    expect(h.provider.getForCard(request(cA, { displayWidthCss: 100 }))).toBeNull();
    await flush(120);
    expect(h.fetchCalls).toHaveLength(2);
    const blob2 = new Blob(["FULL-ORIGINAL-ATT1-V3"], { type: "image/png" });
    await succeedPoolFetch(h.fetchCalls[1], blob2, "cv3");
    expect(h.decodeCalls).toHaveLength(1);
    expect(h.decodeCalls[0].blob).toBe(blob2);
    const r = resource(1000, 128, 128);
    await succeedDecode(h.decodeCalls[0], r);
    expect(h.provider.getForCard(request(cA, { displayWidthCss: 100 }))).toBe(r.source);
    expect(h.pool.stats()).toMatchObject({ blocked: 0, entries: 1, references: 0, fullContentReads: 2 });
  });
});

// ===========================================================================
// 5. BoardCanvas / BoardCard 源码级接线契约
// ===========================================================================

function sliceBetween(text: string, start: string, end: string): string {
  const from = text.indexOf(start);
  if (from < 0) throw new Error("源码缺少片段：" + start);
  const to = text.indexOf(end, from + start.length);
  if (to < 0) throw new Error("源码缺少结束片段：" + end);
  return text.slice(from, to);
}

function sourceFile(relativePath: string): string {
  // 相对本测试文件解析，避免依赖 vitest 启动目录；路径只读、不修改任何文件。
  return readFileSync(fileURLToPath(new URL(relativePath, import.meta.url)), "utf8");
}

function canvasSource(): string {
  return sourceFile("../../../components/interactive/BoardCanvas.vue");
}

describe("BoardCanvas / BoardCard 池接线（源码级契约）", () => {
  it("resetBoardScopedRenderResources 先建池再建 provider；acquireSource 桥参数符合契约且 refresh 先 retryAttachment", () => {
    const source = canvasSource();
    expect(source.includes("const imageResourcePool = shallowRef<BoardImageResourcePool | null>(null);")).toBe(true);
    const reset = sliceBetween(source, "function resetBoardScopedRenderResources(", "function updateInteractionPin(");
    const poolAt = reset.indexOf("createBoardImageResourcePool({ boardId })");
    const providerAt = reset.indexOf("createThumbnailProvider({ boardId, acquireSource:");
    expect(poolAt).toBeGreaterThan(-1);
    expect(providerAt).toBeGreaterThan(poolAt);
    expect(reset.includes("pool.subscribeInvalidated(onBoardImagePoolInvalidated)")).toBe(true);
    expect(reset.includes("acquirePoolSourceForThumbnail(pool as BoardImageResourcePool, request)")).toBe(true);

    const bridge = sliceBetween(source, "function acquirePoolSourceForThumbnail(", "function resetBoardScopedRenderResources(");
    expect(bridge.includes("if (request.refresh)")).toBe(true);
    expect(bridge.includes("pool.retryAttachment(request.attachmentId)")).toBe(true);
    expect(bridge.includes("identity: { boardId: request.boardId, attachmentId: request.attachmentId }")).toBe(true);
    expect(bridge.includes(`purpose: "lite"`)).toBe(true);
    expect(bridge.includes("priority: request.priority")).toBe(true);
    expect(bridge.includes("signal: request.signal")).toBe(true);
    expect(bridge.includes("return pool.acquire({")).toBe(true);
    // refresh 的 retryAttachment 在 acquire 之前。
    expect(bridge.indexOf("pool.retryAttachment(request.attachmentId)")).toBeLessThan(bridge.indexOf("return pool.acquire({"));
  });

  it("reset / unmount：先退订池失效监听，旧 provider 先于旧 pool dispose；旧池不会把晚到结果带入新板", () => {
    const source = canvasSource();
    const reset = sliceBetween(source, "function resetBoardScopedRenderResources(", "function updateInteractionPin(");
    const unmount = sliceBetween(source, "onBeforeUnmount(() => {", "</script>");
    for (const body of [reset, unmount]) {
      const releaseAt = body.indexOf("releasePoolInvalidationSubscription()");
      const providerDispose = body.indexOf("oldProvider?.dispose()");
      const poolDispose = body.indexOf("oldPool?.dispose()");
      expect(releaseAt).toBeGreaterThan(-1);
      expect(providerDispose).toBeGreaterThan(releaseAt);
      expect(poolDispose).toBeGreaterThan(providerDispose);
    }
    expect(unmount.includes("const oldPool = imageResourcePool.value;")).toBe(true);
    expect(reset.includes("const oldPool = imageResourcePool.value;")).toBe(true);
  });

  it("池失效映射：终态原因 deleted/auth/missing/approval/revoked 才 blocked；changed/relocated 等非阻塞；并通知调度器", () => {
    const source = canvasSource();
    const start = source.indexOf("const POOL_BLOCKING_INVALIDATION_REASONS");
    expect(start).toBeGreaterThan(-1);
    const end = source.indexOf("]);", start);
    expect(end).toBeGreaterThan(start);
    const blockingSet = source.slice(start, end + 3);
    for (const reason of ["deleted", "auth", "missing", "approval", "revoked"]) {
      expect(blockingSet.includes(`"${reason}"`)).toBe(true);
    }
    expect(blockingSet.includes(`"changed"`)).toBe(false);
    expect(blockingSet.includes(`"relocated"`)).toBe(false);
    expect(blockingSet.includes(`"evicted"`)).toBe(false);
    const callback = sliceBetween(source, "function onBoardImagePoolInvalidated(", "function acquirePoolSourceForThumbnail(");
    expect(callback.includes("thumbnailProvider.value?.invalidateAttachment(attachmentId, { blocked: POOL_BLOCKING_INVALIDATION_REASONS.has(event.reason) })")).toBe(true);
  });

  it("模板只把 :image-resource-pool 传给 BoardCard（不传给 BoardLiteLayer）；BoardCard 接收并转发 imageResourcePool prop", () => {
    const source = canvasSource();
    const cardMarker = source.includes("<BoardCard\r\n") ? "<BoardCard\r\n" : "<BoardCard\n";
    expect(source.split(cardMarker).length - 1).toBe(1);
    const cardStart = source.indexOf(cardMarker);
    const cardTag = source.slice(cardStart, source.indexOf("/>", cardStart));
    expect(cardTag.includes(`:image-resource-pool="imageResourcePool ?? undefined"`)).toBe(true);
    expect(cardTag.includes(`:image-provider="thumbnailProvider ?? undefined"`)).toBe(true);
    expect(source.split(":image-resource-pool=").length - 1).toBe(1);
    const liteStart = source.indexOf("<BoardLiteLayer");
    expect(liteStart).toBeGreaterThan(-1);
    const liteTag = source.slice(liteStart, source.indexOf("/>", liteStart));
    expect(liteTag.includes("image-resource-pool")).toBe(false);
    expect(liteTag.includes("image-provider")).toBe(true);

    const boardCard = sourceFile("../../../components/interactive/BoardCard.vue");
    expect(boardCard.includes("imageResourcePool?: BoardImageResourcePool")).toBe(true);
    expect(boardCard.includes(`:image-resource-pool="imageResourcePool ?? undefined"`)).toBe(true);
  });
});
