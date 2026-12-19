/**
 * Phase 4A1 修复轮 — Agent A（R1/R4）行为 RED 测试（Phase 1 只写测试，不改生产）。
 *
 * 真实 createBoardImageResourcePool × 真实 createThumbnailProvider；只注入可控的
 * fetch / verify / decode 边界（+ 注入时钟 / 手控权限范围用于确定性），不碰网络、
 * 不启动浏览器 / 后端。BoardCanvas 接线不在本文件范围（由 B 的真实挂载测试负责）；
 * 这里用与冻结契约相同的池事件→provider 映射来验证两层行为：
 *   target=attachment → provider.invalidateAttachment(id, {blocked: 终态原因})
 *   target=board|scope → provider.resetBoardResources(target)
 *   pool.subscribeRecovered → provider.clearBlockedAttachment(id)
 *   acquireSource bridge: request.refresh → pool.retryAttachment(id) → pool.acquire(purpose='lite', sizeLimitBytes)
 *
 * 新 API（subscribeRecovered / resetBoardResources / event.target）未实现前的失败
 * 属于预期 RED；不要为了变绿放宽精确事件与计数断言。
 */
import { afterEach, describe, expect, it, vi } from "vitest";
import {
  createBoardImageResourcePool,
  type BoardImageFetchedContent,
  type BoardImageInvalidationReason,
  type BoardImagePoolInvalidatedEvent,
  type BoardImageResourcePool,
  type BoardImageVerification,
  type CreateBoardImageResourcePoolOptions,
} from "../boardImageResourcePool";
import {
  createThumbnailProvider,
  type AcquireThumbnailSourceFn,
  type CreateThumbnailProviderOptions,
  type ThumbnailProvider,
  type ThumbnailProviderRequest,
  type ThumbnailSourceRequest,
} from "../attachmentScheduler";
import { backendConnectionGeneration, resetBackend, resolveAttachmentAccessScope } from "../../../services/backend";
import { ThumbnailCache, type ThumbnailResource } from "../thumbnailCache";
import type { BoardCard } from "../../types";

// 冻结契约新增的接口形状（先写在测试里；实现者必须让生产接口与之兼容）。
interface RecoveredEvent { attachmentId: string }
type FixedPool = BoardImageResourcePool & { subscribeRecovered(cb: (event: RecoveredEvent) => void): () => void };
type FixedProvider = ThumbnailProvider & { resetBoardResources(reason?: "board" | "scope"): void };
type FixedInvalidatedEvent = BoardImagePoolInvalidatedEvent & { target: "attachment" | "board" | "scope" };

const INVALIDATION_EVENT = "qio:attachment-resource-invalidated";
const BACKEND_RESET_EVENT = "qio:backend-connection-reset";
const BLOCKED_REASONS = new Set<BoardImageInvalidationReason>(["deleted", "auth", "missing", "approval", "revoked"]);

// ---------------------------------------------------------------------------
// 清理 / 可控 Promise / 假资源 / 卡片
// ---------------------------------------------------------------------------
const cleanup: Array<() => void> = [];
afterEach(() => {
  while (cleanup.length) {
    const fn = cleanup.pop();
    try { fn?.(); } catch { /* 清理失败不掩盖测试结果 */ }
  }
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

interface Deferred<T> { promise: Promise<T>; resolve(value: T): void; reject(error: unknown): void }
function deferred<T>(): Deferred<T> {
  let resolve!: (value: T) => void;
  let reject!: (error: unknown) => void;
  const promise = new Promise<T>((res, rej) => { resolve = res; reject = rej; });
  return { promise, resolve, reject };
}
async function drainMicrotasks(times = 60): Promise<void> {
  for (let i = 0; i < times; i += 1) await Promise.resolve();
}
async function flush(): Promise<void> {
  await drainMicrotasks(40);
  await new Promise<void>((resolve) => setTimeout(resolve, 0));
  await drainMicrotasks(40);
}
function makeBlob(size: number, tag: string): Blob {
  const text = tag.length >= size ? tag.slice(0, size) : tag.padEnd(size, ".");
  return new Blob([text], { type: "image/png" });
}
interface FakeDecoded extends ThumbnailResource { closed: number; label: string }
function fakeDecoded(label: string, bytes = 1000, width = 128, height = 128): FakeDecoded {
  const resource: FakeDecoded = {
    label,
    source: { fakeDecoded: label } as unknown as CanvasImageSource,
    width,
    height,
    bytes,
    closed: 0,
    close() { resource.closed += 1; },
  };
  return resource;
}
function imageCard(id: string, attachmentId = "att1", version = "v1"): BoardCard {
  const file = { name: "图.png", attachmentId, size: 2048, version };
  return {
    id,
    kind: "file",
    content: "",
    meta: { file },
    x: 0, y: 0, w: 260, h: 200,
    checked: false, hidden: false, folded: false, bookmarked: false, deleted: false,
    createdAt: "", updatedAt: "",
  } as unknown as BoardCard;
}
function request(card: BoardCard, over: Partial<ThumbnailProviderRequest> = {}): ThumbnailProviderRequest {
  return { boardId: "b1", card, displayWidthCss: 100, dpr: 1, visible: true, ...over };
}
function dispatchInvalidated(detail: { attachmentId: string; reason: string }): void {
  window.dispatchEvent(new CustomEvent(INVALIDATION_EVENT, { detail }));
}
function requireRecoveredApi(pool: BoardImageResourcePool): FixedPool {
  expect(typeof (pool as Partial<FixedPool>).subscribeRecovered).toBe("function");
  return pool as FixedPool;
}
function requireResetApi(provider: ThumbnailProvider): FixedProvider {
  expect(typeof (provider as Partial<FixedProvider>).resetBoardResources).toBe("function");
  return provider as FixedProvider;
}
function errorWithStatus(status: number, message = "HTTP " + status): Error {
  return Object.assign(new Error(message), {
    status,
    name: "AttachmentRequestError",
    ...(status === 409 ? { code: "pending_approval", detail: "需要用户批准" } : {}),
  });
}

/** R6 夹具：模拟真实附件服务在请求自身触发 401/403 前绑定的「创建时连接代次 + 不透明访问范围」。 */
async function captureTerminalResetBoundary(): Promise<{ accessScope: string; connectionGeneration: number }> {
  const accessScope = await resolveAttachmentAccessScope();
  return { accessScope, connectionGeneration: backendConnectionGeneration() };
}

// ---------------------------------------------------------------------------
// 真实池 + 真实 provider harness
// ---------------------------------------------------------------------------
interface FetchCall { id: string; signal: AbortSignal; deferred: Deferred<BoardImageFetchedContent> }
interface VerifyCall { id: string; expected: string; signal: AbortSignal; deferred: Deferred<BoardImageVerification> }
interface DecodeCall { blob: Blob; width: number; height: number; deferred: Deferred<ThumbnailResource> }
interface AppHarnessOptions {
  boardId?: string;
  poolOptions?: Partial<CreateBoardImageResourcePoolOptions>;
  providerOptions?: Partial<Omit<CreateThumbnailProviderOptions, "boardId" | "acquireSource" | "decodeBitmap">>;
  useRealScope?: boolean;
  wire?: boolean;
  fetchContent?: (attachmentId: string, options: { signal: AbortSignal }) => Promise<BoardImageFetchedContent> | BoardImageFetchedContent;
  verifyContent?: (attachmentId: string, expectedVersion: string, options: { signal: AbortSignal }) => Promise<BoardImageVerification> | BoardImageVerification;
  decodeBitmap?: (blob: Blob, width: number, height: number) => Promise<ThumbnailResource>;
}
function appHarness(options: AppHarnessOptions = {}) {
  const boardId = options.boardId ?? "b1";
  const clock = { now: 1000 };
  const fetchCalls: FetchCall[] = [];
  const verifyCalls: VerifyCall[] = [];
  const decodeCalls: DecodeCall[] = [];
  const sourceRequests: ThumbnailSourceRequest[] = [];

  const defaultFetch = (id: string, opts: { signal: AbortSignal }): Promise<BoardImageFetchedContent> => {
    const d = deferred<BoardImageFetchedContent>();
    fetchCalls.push({ id, signal: opts.signal, deferred: d });
    return d.promise;
  };
  const defaultVerify = (id: string, expected: string, opts: { signal: AbortSignal }): Promise<BoardImageVerification> => {
    const d = deferred<BoardImageVerification>();
    verifyCalls.push({ id, expected, signal: opts.signal, deferred: d });
    return d.promise;
  };
  const defaultDecode = (blob: Blob, width: number, height: number): Promise<ThumbnailResource> => {
    const d = deferred<ThumbnailResource>();
    decodeCalls.push({ blob, width, height, deferred: d });
    return d.promise;
  };
  const fetchImpl = options.fetchContent ?? defaultFetch;
  const verifyImpl = options.verifyContent ?? defaultVerify;
  const decodeImpl = options.decodeBitmap ?? defaultDecode;
  const fetchSpy = vi.fn((attachmentId: string, opts: { signal: AbortSignal }): Promise<BoardImageFetchedContent> => Promise.resolve(fetchImpl(attachmentId, opts)));
  const verifySpy = vi.fn((attachmentId: string, expected: string, opts: { signal: AbortSignal }): Promise<BoardImageVerification> => Promise.resolve(verifyImpl(attachmentId, expected, opts)));
  const decodeSpy = vi.fn((blob: Blob, width: number, height: number): Promise<ThumbnailResource> => Promise.resolve(decodeImpl(blob, width, height)));

  const basePoolOptions: CreateBoardImageResourcePoolOptions = {
    boardId,
    now: () => clock.now,
    reuseFreshMs: 600000,
    handoffGraceMs: 10000,
    scheduleTimer: () => null,
    cancelTimer: () => undefined,
    listenWindowEvents: true,
    ...(options.useRealScope ? {} : { resolveAccessScope: () => "scope:harness" }),
    ...options.poolOptions,
  };
  const pool = createBoardImageResourcePool({
    ...basePoolOptions,
    boardId,
    fetchContent: fetchSpy,
    verifyContent: verifySpy,
  });
  const fixedPool = pool as FixedPool;
  // 注入外部 cache 时由测试观察同一实例；未注入时 provider 自建，harness 暴露其 stats 视图。
  const cache = options.providerOptions?.cache ?? new ThumbnailCache();

  const acquireSource: AcquireThumbnailSourceFn = (req) => {
    sourceRequests.push(req);
    if (req.refresh) pool.retryAttachment(req.attachmentId);
    const limit = req.sizeLimitBytes;
    return pool.acquire({
      identity: { boardId: req.boardId, attachmentId: req.attachmentId },
      purpose: "lite",
      priority: req.priority,
      signal: req.signal,
      sizeLimitBytes: limit,
    });
  };
  const providerRaw: ThumbnailProvider = createThumbnailProvider({
    maxConcurrent: 2,
    ...options.providerOptions,
    cache,
    boardId,
    acquireSource,
    decodeBitmap: decodeSpy,
  });
  const provider = providerRaw as FixedProvider;

  // 记录所有对外事件，并按冻结契约（与 B 的 BoardCanvas 接线同口径）映射到 provider。
  const events: BoardImagePoolInvalidatedEvent[] = [];
  const recoveredEvents: RecoveredEvent[] = [];
  const unsubscribers: Array<() => void> = [];
  unsubscribers.push(pool.subscribeInvalidated((event) => {
    events.push(event);
    const target = (event as FixedInvalidatedEvent).target;
    if (target === "board" || target === "scope") {
      const reset = (provider as Partial<FixedProvider>).resetBoardResources;
      if (typeof reset === "function") reset.call(provider, target);
    } else if (options.wire !== false) {
      // 旧实现没有 target 时仍走附件映射，便于让断言直接报告事件 shape 缺失。
      provider.invalidateAttachment(event.attachmentId, { blocked: BLOCKED_REASONS.has(event.reason) });
    }
  }));
  const recSub = (pool as Partial<FixedPool>).subscribeRecovered;
  if (typeof recSub === "function") {
    const off = recSub.call(pool, (event: RecoveredEvent) => {
      recoveredEvents.push(event);
      provider.clearBlockedAttachment(event.attachmentId);
    });
    if (typeof off === "function") unsubscribers.push(off);
  }

  cleanup.push(() => {
    for (let i = unsubscribers.length - 1; i >= 0; i -= 1) { try { unsubscribers[i](); } catch { /* ignore */ } }
    try { provider.dispose(); } catch { /* ignore */ }
    try { pool.dispose(); } catch { /* ignore */ }
  });

  async function resolveFetch(index: number, blob: Blob, contentVersion: string): Promise<void> {
    const call = fetchCalls[index];
    if (!call) throw new Error("没有第 " + index + " 个 fetch 边界调用");
    call.deferred.resolve({ blob, contentVersion });
    await flush();
  }
  async function resolveVerify(index: number, unchanged: boolean, contentVersion: string): Promise<void> {
    const call = verifyCalls[index];
    if (!call) throw new Error("没有第 " + index + " 个 verify 边界调用");
    call.deferred.resolve({ unchanged, contentVersion });
    await flush();
  }
  async function resolveDecode(index: number, resource: ThumbnailResource): Promise<void> {
    const call = decodeCalls[index];
    if (!call) throw new Error("没有第 " + index + " 个 decode 边界调用");
    call.deferred.resolve(resource);
    await flush();
  }

  return {
    cache,
    pool, fixedPool, provider, fixedProvider: provider,
    events, recoveredEvents, fetchCalls, verifyCalls, decodeCalls, sourceRequests,
    fetchSpy, verifySpy, decodeSpy,
    resolveFetch, resolveVerify, resolveDecode,
    advance(ms: number) { clock.now += ms; },
    flush, drainMicrotasks, unsubscribers,
  };
}

// ===========================================================================
// 1. 冻结事件 shape 与无条件广播（R1/R4）
// ===========================================================================
describe("R1/R4 冻结事件 shape 与无条件广播", () => {
  it("附件级显式失效精确为 {attachmentId, reason, target:'attachment'}；空池/仅墓碑/重复显式调用每次各发一次", async () => {
    const h = appHarness({ wire: false });
    expect((h.events as unknown[]).length).toBe(0);

    // 空池：没有任何条目、墓碑、在途或租约。
    h.pool.invalidateAttachment("ghost", { reason: "deleted", block: true });
    expect(h.events).toEqual([{ attachmentId: "ghost", reason: "deleted", target: "attachment" }]);
    expect(Object.keys(h.events[0] as object).sort()).toEqual(["attachmentId", "reason", "target"]);
    expect(h.pool.stats().blocked).toBe(1);

    // 只有墓碑：再次显式失效也必须向外发一次（不能因 changed=false 静默）。
    h.pool.invalidateAttachment("ghost", { reason: "deleted", block: true });
    expect(h.events).toEqual([
      { attachmentId: "ghost", reason: "deleted", target: "attachment" },
      { attachmentId: "ghost", reason: "deleted", target: "attachment" },
    ]);

    // 非阻塞显式失效对未知附件也一样（不因无条目吞掉）。
    h.pool.invalidateAttachment("ghost-relocated", { reason: "relocated" });
    expect(h.events[2]).toEqual({ attachmentId: "ghost-relocated", reason: "relocated", target: "attachment" });

    // 有真实条目 + 租约时仍恰好一次；旧租约收到同一 reason。
    const pending = h.pool.acquire({ identity: { boardId: "b1", attachmentId: "att-real" }, purpose: "cover", priority: "visible" });
    await flush();
    await h.resolveFetch(0, makeBlob(16, "real"), "cv-real");
    const lease = await pending;
    const leaseReasons: string[] = [];
    lease.subscribeInvalidated((reason) => leaseReasons.push(reason));
    const before = h.events.length;
    h.pool.invalidateAttachment("att-real", { reason: "deleted", block: true });
    expect(h.events.slice(before)).toEqual([{ attachmentId: "att-real", reason: "deleted", target: "attachment" }]);
    expect(lease.invalidated).toBe(true);
    expect(leaseReasons).toEqual(["deleted"]);
    expect(h.pool.stats()).toMatchObject({ entries: 0, blocked: 2 });
    lease.release();
  });

  it("整板/范围失效每次只发一个整资源事件 {attachmentId:'', reason, target=reason}，不逐附件广播；空池与有内容一致", async () => {
    const h = appHarness({ wire: false });
    h.pool.invalidateBoard("b1");
    expect(h.events).toEqual([{ attachmentId: "", reason: "board", target: "board" }]);
    h.pool.invalidateAll("scope");
    expect(h.events).toEqual([
      { attachmentId: "", reason: "board", target: "board" },
      { attachmentId: "", reason: "scope", target: "scope" },
    ]);

    const a = h.pool.acquire({ identity: { boardId: "b1", attachmentId: "a1" }, purpose: "cover", priority: "visible" });
    const b = h.pool.acquire({ identity: { boardId: "b1", attachmentId: "a2" }, purpose: "cover", priority: "visible" });
    await flush();
    expect(h.fetchCalls).toHaveLength(2);
    await h.resolveFetch(0, makeBlob(16, "a1"), "cv-a1");
    await h.resolveFetch(1, makeBlob(16, "a2"), "cv-a2");
    const la = await a;
    const lb = await b;
    const reasonsA: string[] = [];
    const reasonsB: string[] = [];
    la.subscribeInvalidated((r) => reasonsA.push(r));
    lb.subscribeInvalidated((r) => reasonsB.push(r));
    const before = h.events.length;
    // 契约：invalidateAll 默认 reason='board'；显式 'scope' 才发 scope 整资源事件。
    h.pool.invalidateAll("scope");
    const scopeEvents = h.events.slice(before);
    expect(scopeEvents).toEqual([{ attachmentId: "", reason: "scope", target: "scope" }]);
    expect(scopeEvents.some((event) => event.attachmentId !== "" || event.target !== "scope")).toBe(false);
    expect(reasonsA).toEqual(["scope"]);
    expect(reasonsB).toEqual(["scope"]);
    expect(h.pool.stats()).toMatchObject({ entries: 0, inflight: 0, verifying: 0 });
    la.release();
    lb.release();
  });

  it("verify unchanged=false：只广播一次附件级 changed、旧租约 changed，等待者重新读到新内容", async () => {
    const h = appHarness({ poolOptions: { reuseFreshMs: 300 } });
    const pending = h.pool.acquire({ identity: { boardId: "b1", attachmentId: "att-v" }, purpose: "cover", priority: "visible" });
    await flush();
    const blob1 = makeBlob(24, "version-1");
    const blob2 = makeBlob(24, "version-2");
    await h.resolveFetch(0, blob1, "cv1");
    const oldLease = await pending;
    const leaseReasons: string[] = [];
    oldLease.subscribeInvalidated((reason) => leaseReasons.push(reason));
    h.advance(10000);
    const waiting = h.pool.acquire({ identity: { boardId: "b1", attachmentId: "att-v" }, purpose: "cover", priority: "visible" });
    await flush();
    expect(h.verifyCalls).toHaveLength(1);
    await h.resolveVerify(0, false, "cv2");
    expect(h.events).toEqual([{ attachmentId: "att-v", reason: "changed", target: "attachment" }]);
    expect(oldLease.invalidated).toBe(true);
    expect(leaseReasons).toEqual(["changed"]);
    // 等待者转去重新读取（不阻塞、不复用旧条目）。
    expect(h.fetchCalls).toHaveLength(2);
    expect(h.fetchCalls[1].id).toBe("att-v");
    await h.resolveFetch(1, blob2, "cv2");
    const freshLease = await waiting;
    expect(freshLease.blob).toBe(blob2);
    expect(freshLease.contentVersion).toBe("cv2");
    expect(h.pool.stats()).toMatchObject({ entries: 1, blocked: 0, validationChanged: 1 });
    // 旧租约保持可读直到释放；释放不会误删/误失效新条目。
    expect(oldLease.blob).toBe(blob1);
    expect(h.pool.stats().references).toBe(1); // 仅新条目被 freshLease 引用
    oldLease.release();
    expect(h.pool.stats()).toMatchObject({ entries: 1, references: 1, released: 1 }); // 旧条目已脱离，不再计引用
    freshLease.release();
    expect(h.pool.stats()).toMatchObject({ entries: 1, references: 0, released: 2 });
    // 已广播一次 changed，不重复。
    expect(h.events).toEqual([{ attachmentId: "att-v", reason: "changed", target: "attachment" }]);
  });
});

// ===========================================================================
// 2. retryAttachment / subscribeRecovered（R1 恢复）
// ===========================================================================
describe("R1 retry 仅清墓碑 + recovered 一次广播", () => {
  it("retryAttachment 仅在实际移除存在的 blocked 墓碑时同步广播 recovered 一次；未知/未阻塞/重复不广播且不重复发 invalidated", async () => {
    const h = appHarness({ wire: false });
    const fixedPool = requireRecoveredApi(h.pool);
    const observer = vi.fn();
    const offObserver = fixedPool.subscribeRecovered(observer);
    cleanup.push(() => { if (typeof offObserver === "function") offObserver(); });
    const pending = h.pool.acquire({ identity: { boardId: "b1", attachmentId: "att1" }, purpose: "cover", priority: "visible" });
    const outcome = pending.then((lease) => ({ kind: "lease" as const, lease }), (error: unknown) => ({ kind: "error" as const, error }));
    await flush();
    expect(h.fetchCalls).toHaveLength(1);
    h.fetchCalls[0].deferred.reject(errorWithStatus(403, "forbidden"));
    await flush();
    expect((await outcome).kind).toBe("error");
    expect(h.pool.stats().blocked).toBe(1);
    expect(h.events).toEqual([{ attachmentId: "att1", reason: "auth", target: "attachment" }]);
    expect(observer).not.toHaveBeenCalled();
    expect(h.recoveredEvents).toEqual([]);

    // 未知 id：不广播 recovered，不清任何墓碑。
    h.pool.retryAttachment("ghost-id");
    expect(observer).not.toHaveBeenCalled();
    expect(h.recoveredEvents).toEqual([]);
    expect(h.pool.stats().blocked).toBe(1);

    // 真正移除存在墓碑：同步广播一次，不改任何身份/条目，也不重复发 invalidated。
    h.pool.retryAttachment("att1");
    expect(observer).toHaveBeenCalledTimes(1);
    expect(observer.mock.calls[0]).toEqual([{ attachmentId: "att1" }]);
    expect(h.recoveredEvents).toEqual([{ attachmentId: "att1" }]);
    expect(h.pool.stats().blocked).toBe(0);
    expect(h.events).toEqual([{ attachmentId: "att1", reason: "auth", target: "attachment" }]);

    // 重复 retry（已非 blocked）不再广播。
    h.pool.retryAttachment("att1");
    h.pool.retryAttachment("att1");
    expect(observer).toHaveBeenCalledTimes(1);
    expect(h.recoveredEvents).toEqual([{ attachmentId: "att1" }]);
    expect(h.events).toHaveLength(1);
  });

  it("retry 不失效其它条目与既有租约、不清代次、不取消在途正确新请求；旧租约与新 lease 独立、只释放一次", async () => {
    const h = appHarness();
    const p2 = h.pool.acquire({ identity: { boardId: "b1", attachmentId: "att2" }, purpose: "cover", priority: "visible" });
    await flush();
    expect(h.fetchCalls).toHaveLength(1);
    const blob2 = makeBlob(20, "att2-blob");
    await h.resolveFetch(0, blob2, "cv-att2");
    const lease2 = await p2;
    expect(h.events).toEqual([]);

    // 先让 att1 终态阻塞（provider 层经事件映射也被 blocked）。
    const p1 = h.pool.acquire({ identity: { boardId: "b1", attachmentId: "att1" }, purpose: "cover", priority: "visible" });
    const failed1 = p1.then((lease) => ({ ok: true as const, lease }), (error: unknown) => ({ ok: false as const, error }));
    await flush();
    expect(h.fetchCalls).toHaveLength(2);
    h.fetchCalls[1].deferred.reject(errorWithStatus(404, "gone"));
    await flush();
    expect((await failed1).ok).toBe(false);
    expect(h.pool.stats()).toMatchObject({ blocked: 1, entries: 1, references: 1 });
    expect(h.provider.getStats().blocked).toBe(1);
    expect(h.events).toEqual([{ attachmentId: "att1", reason: "missing", target: "attachment" }]);

    const releasedBefore = h.pool.stats().released;
    const eventsBefore = h.events.length;
    h.pool.retryAttachment("att1");
    expect(h.recoveredEvents).toEqual([{ attachmentId: "att1" }]);
    expect(h.provider.getStats().blocked).toBe(0);
    expect(h.pool.stats().blocked).toBe(0);
    expect(lease2.invalidated).toBe(false);
    expect(h.events).toHaveLength(eventsBefore); // retry 不重复广播 invalidated
    expect(h.pool.stats().released).toBe(releasedBefore);
    expect(h.pool.stats().entries).toBe(1);

    // 新请求在途；再次 retry 不得取消它，也不得清掉刚建立的新租约/条目。
    const p1Retry = h.pool.acquire({ identity: { boardId: "b1", attachmentId: "att1" }, purpose: "cover", priority: "visible" });
    await flush();
    expect(h.fetchCalls).toHaveLength(3);
    expect(h.fetchCalls[2].id).toBe("att1");
    expect(h.fetchCalls[2].signal.aborted).toBe(false);
    const inflightBefore = h.pool.stats().inflight;
    expect(inflightBefore).toBe(1);
    h.pool.retryAttachment("att1");
    h.pool.retryAttachment("att1");
    expect(h.recoveredEvents).toEqual([{ attachmentId: "att1" }]);
    expect(h.fetchCalls[2].signal.aborted).toBe(false);
    expect(h.pool.stats().inflight).toBe(1);
    expect(h.pool.stats().entries).toBe(1);
    expect(h.pool.stats().references).toBe(1); // 仅 att2 的旧租约
    expect(h.pool.stats().released).toBe(releasedBefore);
    expect(lease2.invalidated).toBe(false);

    const blob1New = makeBlob(20, "att1-new");
    await h.resolveFetch(2, blob1New, "cv-att1-new");
    const lease1New = await p1Retry;
    expect(lease1New.invalidated).toBe(false);
    expect(lease1New.blob).toBe(blob1New);
    expect(lease1New.contentVersion).toBe("cv-att1-new");
    expect(h.pool.stats()).toMatchObject({ entries: 2, references: 2, blocked: 0, inflight: 0 });

    // 新租约有效；旧租约 release 幂等且不影响新租约/新条目。
    lease2.release();
    lease2.release();
    expect(h.pool.stats().released).toBe(releasedBefore + 1);
    expect(h.pool.stats().entries).toBe(2);
    expect(lease1New.invalidated).toBe(false);
    const hit2 = await h.pool.acquire({ identity: { boardId: "b1", attachmentId: "att2" }, purpose: "cover", priority: "visible" });
    expect(hit2.blob).toBe(blob2);
    expect(h.fetchCalls).toHaveLength(3);
    expect(h.pool.stats().references).toBe(2); // 新租约 lease1New + hit2
    expect(h.events).toHaveLength(eventsBefore);
    hit2.release();
    lease1New.release();
    lease1New.release();
    expect(h.pool.stats().released).toBe(releasedBefore + 3);
    expect(h.pool.stats()).toMatchObject({ entries: 2, references: 0, blocked: 0 });
    expect(h.recoveredEvents).toEqual([{ attachmentId: "att1" }]);
  });

  it("recovered → clearBlockedAttachment 只解除该附件：另一附件仍阻塞；重试请求 refresh:true 触发新读取并恢复缩略图，不广播其它附件", async () => {
    const h = appHarness();
    const cA = imageCard("cA", "att1", "v1");
    const cB = imageCard("cB", "att2", "v1");
    expect(h.provider.getForCard(request(cA))).toBeNull();
    expect(h.provider.getForCard(request(cB))).toBeNull();
    await flush();
    expect(h.fetchCalls.map((c) => c.id)).toEqual(["att1", "att2"]);
    expect(h.sourceRequests.map((r) => r.attachmentId)).toEqual(["att1", "att2"]);
    h.fetchCalls[0].deferred.reject(errorWithStatus(403, "forbidden att1"));
    await flush();
    h.fetchCalls[1].deferred.reject(errorWithStatus(404, "missing att2"));
    await flush();
    expect(h.provider.getStats().blocked).toBe(2);
    expect(h.pool.stats().blocked).toBe(2);
    expect(h.events).toEqual([
      { attachmentId: "att1", reason: "auth", target: "attachment" },
      { attachmentId: "att2", reason: "missing", target: "attachment" },
    ]);
    expect(h.recoveredEvents).toEqual([]);
    expect(h.provider.getForCard(request(cA))).toBeNull();
    expect(h.provider.getForCard(request(cB))).toBeNull();
    await flush();
    expect(h.fetchCalls).toHaveLength(2);

    // 只对 att1 显式 retry：同步 recovered(att1) → 只清 att1 的调度器 blocked。
    h.pool.retryAttachment("att1");
    expect(h.recoveredEvents).toEqual([{ attachmentId: "att1" }]);
    expect(h.provider.getStats().blocked).toBe(1);
    expect(h.pool.stats().blocked).toBe(1);
    expect(h.events).toHaveLength(2);
    // att2 仍阻塞：getForCard 与池直取都不发新请求。
    expect(h.provider.getForCard(request(cB))).toBeNull();
    const directB = h.pool.acquire({ identity: { boardId: "b1", attachmentId: "att2" }, purpose: "cover", priority: "visible" });
    const directBOutcome = directB.then(() => ({ ok: true as const }), (error: unknown) => ({ ok: false as const, error }));
    await flush();
    expect((await directBOutcome).ok).toBe(false);
    expect(h.fetchCalls).toHaveLength(2);

    // att1 下一次 getForCard：带 refresh:true 的 acquireSource → 池 retry（已非 blocked，无第二次 recovered）→ 新读取。
    expect(h.provider.getForCard(request(cA))).toBeNull();
    await flush();
    expect(h.fetchCalls).toHaveLength(3);
    expect(h.fetchCalls[2].id).toBe("att1");
    expect(h.sourceRequests).toHaveLength(3);
    expect(h.sourceRequests[2]).toMatchObject({ attachmentId: "att1", refresh: true, boardId: "b1" });
    expect(h.recoveredEvents).toEqual([{ attachmentId: "att1" }]);
    const blobA2 = makeBlob(28, "att1-restored");
    await h.resolveFetch(2, blobA2, "cv-att1-restored");
    expect(h.decodeCalls).toHaveLength(1);
    expect(h.decodeCalls[0].blob).toBe(blobA2);
    const rA2 = fakeDecoded("a2", 900, 128, 128);
    await h.resolveDecode(0, rA2);
    expect(h.provider.getForCard(request(cA))).toBe(rA2.source);
    expect(rA2.closed).toBe(0);
    expect(h.pool.stats()).toMatchObject({ entries: 1, blocked: 1, references: 0 });
    expect(h.provider.getStats()).toMatchObject({ entries: 1, blocked: 1 });
    // 重复 retry att1（已非 blocked）不广播；att2 仍未受影响。
    h.pool.retryAttachment("att1");
    expect(h.recoveredEvents).toEqual([{ attachmentId: "att1" }]);
    expect(h.provider.getStats().blocked).toBe(1);
    expect(h.provider.getForCard(request(cB))).toBeNull();
    await flush();
    expect(h.fetchCalls).toHaveLength(3);

    // 显式 retry att2 同样只恢复 att2。
    h.pool.retryAttachment("att2");
    expect(h.recoveredEvents).toEqual([{ attachmentId: "att1" }, { attachmentId: "att2" }]);
    expect(h.provider.getStats().blocked).toBe(0);
    expect(h.pool.stats().blocked).toBe(0);
    expect(h.provider.getForCard(request(cB))).toBeNull();
    await flush();
    expect(h.fetchCalls).toHaveLength(4);
    expect(h.fetchCalls[3].id).toBe("att2");
    expect(h.sourceRequests[h.sourceRequests.length - 1]).toMatchObject({ attachmentId: "att2", refresh: true });
    expect(h.provider.getForCard(request(cA))).toBe(rA2.source);
  });
});

// ===========================================================================
// 3. window relocated / refreshed / deleted 统一路径（R1/R4）
// ===========================================================================
describe("R1/R4 window 失效统一路径与两级联动", () => {
  it("relocated/refreshed 解除已有 blocked 且失效条目/租约并始终广播附件级事件；空状态事件照发；deleted 保持阻塞", async () => {
    const h = appHarness();
    const acquire = (id = "att-w") => h.pool.acquire({ identity: { boardId: "b1", attachmentId: id }, purpose: "cover", priority: "visible" });
    const outcomeOf = <T,>(promise: Promise<T>) => promise.then((value) => ({ ok: true as const, value }), (error: unknown) => ({ ok: false as const, error }));

    // 空池的普通 relocated / refreshed 也要通知（精确附件级事件）。
    dispatchInvalidated({ attachmentId: "att-empty", reason: "relocated" });
    dispatchInvalidated({ attachmentId: "att-empty", reason: "refreshed" });
    expect(h.events).toEqual([
      { attachmentId: "att-empty", reason: "relocated", target: "attachment" },
      { attachmentId: "att-empty", reason: "changed", target: "attachment" },
    ]);

    // 终态 404 → blocked；再次 acquire 不触网。
    const first = acquire();
    const firstOutcome = outcomeOf(first);
    await flush();
    expect(h.fetchCalls).toHaveLength(1);
    const missing = errorWithStatus(404, "gone");
    h.fetchCalls[0].deferred.reject(missing);
    await flush();
    expect((await firstOutcome).ok).toBe(false);
    expect(h.pool.stats().blocked).toBe(1);
    expect(h.events[h.events.length - 1]).toEqual({ attachmentId: "att-w", reason: "missing", target: "attachment" });
    const blockedAttempt = outcomeOf(acquire());
    expect((await blockedAttempt).ok).toBe(false);
    expect(h.fetchCalls).toHaveLength(1);

    // relocated：解除 blocked（统一经 invalidateAttachmentInternal），对外仍是 relocated。
    dispatchInvalidated({ attachmentId: "att-w", reason: "relocated" });
    expect(h.events[h.events.length - 1]).toEqual({ attachmentId: "att-w", reason: "relocated", target: "attachment" });
    expect(h.pool.stats().blocked).toBe(0);
    const afterRelocate = outcomeOf(acquire());
    await flush();
    expect(h.fetchCalls).toHaveLength(2);
    const blob1 = makeBlob(40, "relocated-ok");
    await h.resolveFetch(1, blob1, "cv-r1");
    const relocatedOutcome = await afterRelocate;
    expect(relocatedOutcome.ok).toBe(true);
    const lease1 = relocatedOutcome.ok ? relocatedOutcome.value : null;
    expect(lease1?.blob).toBe(blob1);
    expect(lease1?.invalidated).toBe(false);

    // 再次终态 403（verify 路径）阻塞并失效持有中的 lease；随后 refreshed 解除阻塞（即使旧条目已无）。
    h.advance(1000);
    const verifyAttempt = outcomeOf(h.pool.acquire({ identity: { boardId: "b1", attachmentId: "att-w" }, purpose: "detail", priority: "interactive" }));
    await flush();
    expect(h.verifyCalls).toHaveLength(1);
    h.verifyCalls[0].deferred.reject(errorWithStatus(403, "forbidden"));
    await flush();
    expect((await verifyAttempt).ok).toBe(false);
    expect(h.pool.stats()).toMatchObject({ blocked: 1, entries: 0 });
    expect(lease1?.invalidated).toBe(true);
    expect(h.events[h.events.length - 1]).toEqual({ attachmentId: "att-w", reason: "auth", target: "attachment" });
    expect(h.fetchCalls).toHaveLength(2);
    dispatchInvalidated({ attachmentId: "att-w", reason: "refreshed" });
    expect(h.pool.stats().blocked).toBe(0);
    expect(h.events[h.events.length - 1]).toEqual({ attachmentId: "att-w", reason: "changed", target: "attachment" });

    // refreshed 解除阻塞后可重新读取；再 refreshed 会清条目并通知仍持有的租约 changed。
    const afterRefresh = outcomeOf(acquire());
    await flush();
    expect(h.fetchCalls).toHaveLength(3);
    await h.resolveFetch(2, makeBlob(40, "refreshed-ok"), "cv-r2");
    const refreshedOutcome = await afterRefresh;
    expect(refreshedOutcome.ok).toBe(true);
    const lease2 = refreshedOutcome.ok ? refreshedOutcome.value : null;
    const lease2Reasons: string[] = [];
    lease2?.subscribeInvalidated((reason) => lease2Reasons.push(reason));
    expect(h.pool.stats().entries).toBe(1);
    dispatchInvalidated({ attachmentId: "att-w", reason: "refreshed" });
    expect(h.pool.stats().entries).toBe(0);
    expect(lease2?.invalidated).toBe(true);
    expect(lease2Reasons).toEqual(["changed"]);
    expect(h.events[h.events.length - 1]).toEqual({ attachmentId: "att-w", reason: "changed", target: "attachment" });
    lease1?.release();
    lease2?.release();
    lease2?.release();

    // deleted 是 blocking：写墓碑 + 附件级事件；随后 acquire 不触网。
    dispatchInvalidated({ attachmentId: "att-w", reason: "deleted" });
    expect(h.pool.stats().blocked).toBe(1);
    expect(h.events[h.events.length - 1]).toEqual({ attachmentId: "att-w", reason: "deleted", target: "attachment" });
    const fetchesBeforeDeletedAcquire = h.fetchCalls.length;
    expect((await outcomeOf(acquire())).ok).toBe(false);
    expect(h.fetchCalls).toHaveLength(fetchesBeforeDeletedAcquire);
    // 墓碑已存在，window deleted 再次到达仍再广播一次（显式/事件不吞）。
    dispatchInvalidated({ attachmentId: "att-w", reason: "deleted" });
    expect(h.events[h.events.length - 1]).toEqual({ attachmentId: "att-w", reason: "deleted", target: "attachment" });
    expect(h.pool.stats().blocked).toBe(1);
  });

  it("window deleted/relocated/refreshed 经真实池事件联动调度器：仅目标附件失效/阻塞，其它附件缓存和租约不受影响", async () => {
    const h = appHarness();
    const cA = imageCard("cA", "attA", "v1");
    const cB = imageCard("cB", "attB", "v1");
    expect(h.provider.getForCard(request(cA))).toBeNull();
    expect(h.provider.getForCard(request(cB))).toBeNull();
    await flush();
    expect(h.fetchCalls.map((c) => c.id)).toEqual(["attA", "attB"]);
    const blobA1 = makeBlob(32, "ATT-A-1");
    const blobB1 = makeBlob(32, "ATT-B-1");
    await h.resolveFetch(0, blobA1, "cvA1");
    await h.resolveFetch(1, blobB1, "cvB1");
    expect(h.decodeCalls).toHaveLength(2);
    const rA1 = fakeDecoded("A1", 1000, 128, 128);
    const rB1 = fakeDecoded("B1", 1000, 128, 128);
    await h.resolveDecode(0, rA1);
    await h.resolveDecode(1, rB1);
    expect(h.provider.getForCard(request(cA))).toBe(rA1.source);
    expect(h.provider.getForCard(request(cB))).toBe(rB1.source);
    expect(h.pool.stats().references).toBe(0);
    expect(h.events).toEqual([]);

    // A 先 blocked（404），B 不受影响。
    h.advance(1000);
    const revalidateA = h.pool.acquire({ identity: { boardId: "b1", attachmentId: "attA" }, purpose: "detail", priority: "interactive" }).then(() => "lease", (e: unknown) => e);
    await flush();
    expect(h.verifyCalls).toHaveLength(1);
    h.verifyCalls[0].deferred.reject(errorWithStatus(404, "gone A"));
    await revalidateA;
    expect(h.events).toEqual([{ attachmentId: "attA", reason: "missing", target: "attachment" }]);
    expect(rA1.closed).toBe(1);
    expect(rB1.closed).toBe(0);
    expect(h.provider.getStats()).toMatchObject({ entries: 1, blocked: 1, pinned: 1 });
    expect(h.provider.getForCard(request(cA))).toBeNull();
    expect(h.provider.getForCard(request(cB))).toBe(rB1.source);
    expect(h.pool.stats()).toMatchObject({ blocked: 1, entries: 1 });

    // relocated A：解除阻塞并清 A 旧结果；B 原图条目和缩略资源仍保留。
    dispatchInvalidated({ attachmentId: "attA", reason: "relocated" });
    expect(h.events[h.events.length - 1]).toEqual({ attachmentId: "attA", reason: "relocated", target: "attachment" });
    expect(h.provider.getStats()).toMatchObject({ entries: 1, blocked: 0 });
    expect(rB1.closed).toBe(0);
    expect(h.provider.getForCard(request(cB))).toBe(rB1.source);
    expect(h.fetchCalls.filter((c) => c.id === "attB")).toHaveLength(1);
    expect(h.provider.getForCard(request(cA))).toBeNull();
    await flush();
    expect(h.fetchCalls.filter((c) => c.id === "attA")).toHaveLength(2);
    const newCallA = h.fetchCalls[h.fetchCalls.length - 1];
    expect(newCallA.id).toBe("attA");
    const blobA2 = makeBlob(32, "ATT-A-RELOCATED");
    await h.resolveFetch(h.fetchCalls.length - 1, blobA2, "cvA2");
    const decodeIndexA2 = h.decodeCalls.length - 1;
    expect(decodeIndexA2).toBe(2);
    expect(h.decodeCalls[2].blob).toBe(blobA2);
    const rA2 = fakeDecoded("A2", 1200, 128, 128);
    await h.resolveDecode(2, rA2);
    expect(h.provider.getForCard(request(cA))).toBe(rA2.source);
    expect(rA1.closed).toBe(1);
    expect(rB1.closed).toBe(0);

    // refreshed A：A 旧缩略资源关闭，B 保持不动。
    const decodeCountBeforeRefresh = h.decodeCalls.length;
    dispatchInvalidated({ attachmentId: "attA", reason: "refreshed" });
    expect(rA2.closed).toBe(1);
    expect(rB1.closed).toBe(0);
    expect(h.provider.getForCard(request(cB))).toBe(rB1.source);
    expect(h.events[h.events.length - 1]).toEqual({ attachmentId: "attA", reason: "changed", target: "attachment" });
    expect(h.decodeCalls).toHaveLength(decodeCountBeforeRefresh);
    const shutdown = h.provider.getForCard(request(cA));
    expect(shutdown).toBeNull();
    await flush();
    expect(h.fetchCalls.filter((c) => c.id === "attA")).toHaveLength(3);
    const blobA3 = makeBlob(32, "ATT-A-REFRESHED");
    await h.resolveFetch(h.fetchCalls.length - 1, blobA3, "cvA3");
    expect(h.decodeCalls[h.decodeCalls.length - 1].blob).toBe(blobA3);
    const rA3 = fakeDecoded("A3", 1400, 128, 128);
    await h.resolveDecode(h.decodeCalls.length - 1, rA3);
    expect(h.provider.getForCard(request(cA))).toBe(rA3.source);
    expect(rB1.closed).toBe(0);
    expect(h.fetchCalls.filter((c) => c.id === "attB")).toHaveLength(1);
    expect(rA1.closed).toBe(1);
    expect(rA2.closed).toBe(1);
    expect(rA3.closed).toBe(0);
  });
});

// ===========================================================================
// 4. 整板 / scope 失效、空池、旧租约、不同附件不互扰（R4）
// ===========================================================================
describe("R4 整板/范围失效、空池、旧租约与附件隔离", () => {
  it("空池 invalidateBoard / invalidateAll 仍各发一个整资源事件；同 reason 多次调用每次一个", async () => {
    const h = appHarness({ wire: false });
    expect(h.pool.stats().entries).toBe(0);
    h.pool.invalidateBoard("b1");
    h.pool.invalidateBoard("b1");
    h.pool.invalidateAll("board");
    h.pool.invalidateAll("scope");
    h.pool.invalidateAll("scope");
    expect(h.events).toEqual([
      { attachmentId: "", reason: "board", target: "board" },
      { attachmentId: "", reason: "board", target: "board" },
      { attachmentId: "", reason: "board", target: "board" },
      { attachmentId: "", reason: "scope", target: "scope" },
      { attachmentId: "", reason: "scope", target: "scope" },
    ]);
  });

  it("invalidateAll('scope')：清空墓碑/条目/在途、中止 signal、旧租约 scope；旧范围 fetch 迟到不写回；新范围不复用旧字节且各自只释放一次", async () => {
    const h = appHarness({ poolOptions: { reuseFreshMs: 300 } });
    const lease1 = await (async () => {
      const p = h.pool.acquire({ identity: { boardId: "b1", attachmentId: "a1" }, purpose: "cover", priority: "visible" });
      await flush();
      expect(h.fetchCalls).toHaveLength(1);
      await h.resolveFetch(0, makeBlob(20, "old-scope-bytes"), "cv-old");
      return p;
    })();
    const oldReasons: string[] = [];
    lease1.subscribeInvalidated((reason) => oldReasons.push(reason));
    // 先写入一个墓碑、开一个旧范围在途。
    h.pool.invalidateAttachment("ghost", { reason: "deleted", block: true });
    expect(h.pool.stats().blocked).toBe(1);
    const oldInflight = h.pool.acquire({ identity: { boardId: "b1", attachmentId: "a2" }, purpose: "cover", priority: "visible" });
    const oldInflightOutcome = oldInflight.then((lease) => ({ ok: true as const, lease }), (error: unknown) => ({ ok: false as const, error }));
    await flush();
    expect(h.fetchCalls).toHaveLength(2);
    const oldSignal = h.fetchCalls[1].signal;
    expect(oldSignal.aborted).toBe(false);
    expect(h.events[h.events.length - 1]).toEqual({ attachmentId: "ghost", reason: "deleted", target: "attachment" });
    const before = h.events.length;

    h.pool.invalidateAll("scope");
    expect(h.events.slice(before)).toEqual([{ attachmentId: "", reason: "scope", target: "scope" }]);
    expect(oldSignal.aborted).toBe(true);
    // scope reset 取消正在运行底层 fetch 的等待者：在底层 Promise settle 前挂起，不抢先用 scope 错误结算。
    // 它随后 resolve 迟到旧字节 → 以可读 scope 错误结算，且不发布。
    expect(lease1.invalidated).toBe(true);
    expect(oldReasons).toEqual(["scope"]);
    expect(h.pool.stats()).toMatchObject({ entries: 0, inflight: 0, blocked: 0, verifying: 0, references: 0 }); // 已失效旧引用不计入可复用/活跃持有
    expect(h.pool.stats().released).toBe(0);
    // 旧范围迟到成功/失败都不得写回缓存或广播。
    h.fetchCalls[1].deferred.resolve({ blob: makeBlob(20, "late-old-scope"), contentVersion: "cv-late-old" });
    const oldInflightResult = await oldInflightOutcome;
    expect(oldInflightResult.ok).toBe(false);
    if (!oldInflightResult.ok) expect((oldInflightResult.error as { code?: string }).code).toBe("scope");
    await flush();
    expect(h.pool.stats()).toMatchObject({ entries: 0, inflight: 0, staleDiscarded: 1 });
    expect(h.events.slice(before)).toEqual([{ attachmentId: "", reason: "scope", target: "scope" }]);

    // 之前被阻塞的 ghost 和取消的 a2 都能在新范围成功读取，且不复用旧字节/墓碑。
    const pNewGhost = h.pool.acquire({ identity: { boardId: "b1", attachmentId: "ghost" }, purpose: "cover", priority: "visible" });
    const pNewA2 = h.pool.acquire({ identity: { boardId: "b1", attachmentId: "a2" }, purpose: "cover", priority: "visible" });
    await flush();
    expect(h.fetchCalls).toHaveLength(4);
    expect(h.fetchCalls[2].id).toBe("ghost");
    expect(h.fetchCalls[3].id).toBe("a2");
    const newGhostBlob = makeBlob(30, "new-scope-ghost");
    const newA2Blob = makeBlob(30, "new-scope-a2");
    await h.resolveFetch(2, newGhostBlob, "cv-new-ghost");
    await h.resolveFetch(3, newA2Blob, "cv-new-a2");
    const leaseGhost = await pNewGhost;
    const leaseA2 = await pNewA2;
    expect(leaseGhost.blob).toBe(newGhostBlob);
    expect(leaseA2.blob).toBe(newA2Blob);
    expect(leaseA2.blob).not.toBe(lease1.blob);
    expect(leaseA2.invalidated).toBe(false);
    expect(lease1.invalidated).toBe(true);
    expect(h.pool.stats()).toMatchObject({ entries: 2, inflight: 0, blocked: 0, references: 2 }); // 仅 2 个新 lease；旧 scope 的 lease 已 invalidated 不计 active
    // 旧租约只释放自己（幂等），新条目/新租约不受影响。
    lease1.release();
    lease1.release();
    expect(h.pool.stats()).toMatchObject({ entries: 2, references: 2 });
    expect(oldReasons).toEqual(["scope"]);
    const hit = await h.pool.acquire({ identity: { boardId: "b1", attachmentId: "a2" }, purpose: "cover", priority: "visible" });
    expect(hit.blob).toBe(newA2Blob);
    expect(h.fetchCalls).toHaveLength(4);
    hit.release();
    leaseGhost.release();
    leaseA2.release();
    expect(h.pool.stats()).toMatchObject({ entries: 2, references: 0 });
    expect(h.pool.stats().released).toBe(4);
    expect(h.recoveredEvents).toEqual([]);
  });

  it("退订后的 invalidated / recovered 回调不再触发（监听释放有效）", async () => {
    const h = appHarness({ wire: false });
    const second = vi.fn();
    const off = h.pool.subscribeInvalidated(second);
    off();
    h.pool.invalidateAll("scope");
    expect(second).not.toHaveBeenCalled();
    expect(h.events).toHaveLength(1);
    const fixed = requireRecoveredApi(h.pool);
    const observer = vi.fn();
    const offRecovered = fixed.subscribeRecovered(observer);
    expect(typeof offRecovered).toBe("function");
    if (typeof offRecovered === "function") offRecovered();
    // 真实退订：不能让 harness 自己的记录器继续替已退订的观察验证；这里额外退订 harness 的 recorder，再断言不再收到。
    for (const unsub of h.unsubscribers.splice(0)) unsub();
    h.recoveredEvents.splice(0);
    const p = h.pool.acquire({ identity: { boardId: "b1", attachmentId: "off-att" }, purpose: "cover", priority: "visible" });
    const outcome = p.then((l) => ({ ok: true as const, l }), (e: unknown) => ({ ok: false as const, e }));
    await flush();
    h.fetchCalls[0].deferred.reject(errorWithStatus(403, "denied"));
    await flush();
    expect((await outcome).ok).toBe(false);
    expect(h.pool.stats().blocked).toBe(1);
    h.pool.retryAttachment("off-att");
    expect(h.pool.stats().blocked).toBe(0);
    expect(observer).not.toHaveBeenCalled();
    expect(h.recoveredEvents).toEqual([]);
  });
});

// ===========================================================================
// 5. resetBackend → qio:backend-connection-reset（R4 真实服务接线）
// ===========================================================================
describe("R4 resetBackend 同步广播范围失效、空池也广播、直接轻量缩略图重置", () => {
  it("真实 resetBackend() 同步广播整 scope 事件（空池也发、不携带明文令牌），activeScope 清空且 resolveAttachmentAccessScope 换代", async () => {
    // 记录广播顺序：resetBackend 返回前事件 listener 必须已经同步执行完。
    const seen: string[] = [];
    let resetReturned = false;
    const spy = (event: Event): void => {
      const detail = (event as CustomEvent).detail;
      seen.push(JSON.stringify(detail ?? null));
      expect(resetReturned).toBe(false);
    };
    window.addEventListener(BACKEND_RESET_EVENT, spy);
    cleanup.push(() => window.removeEventListener(BACKEND_RESET_EVENT, spy));

    const h = appHarness({ useRealScope: true, wire: false });
    const eventsAfterCreate = h.events.length;
    const scopeBefore = await resolveAttachmentAccessScope();
    resetBackend();
    resetReturned = true;
    await flush();
    expect(seen.length).toBeGreaterThanOrEqual(1);
    // 空池从未 acquire：仍须发一个整 scope 事件。
    expect(h.events.slice(eventsAfterCreate)).toEqual([{ attachmentId: "", reason: "scope", target: "scope" }]);
    const scopeAfter = await resolveAttachmentAccessScope();
    expect(scopeAfter).not.toBe(scopeBefore);
    // 事件 detail 不携带令牌原文/scope 指纹（不要求有 detail）。
    for (const raw of seen) {
      expect(raw).not.toContain(scopeBefore);
      expect(raw).not.toContain(scopeAfter);
    }
    h.pool.dispose();
  });

  it("真实 resetBackend() + 真实 scope：已有缓存/租约立即 scope 失效；旧 scope 迟到的 fetch/verify 绝不写回新 scope，新 scope 重新读取", async () => {
    const h = appHarness({ useRealScope: true, poolOptions: { reuseFreshMs: 300 } });
    const acquireA = (id: string, purpose: "cover" | "detail" = "cover") => h.pool.acquire({ identity: { boardId: "b1", attachmentId: id }, purpose, priority: purpose === "detail" ? "interactive" : "visible" });
    const pA = acquireA("a1");
    await flush();
    expect(h.fetchCalls).toHaveLength(1);
    const blobOld = makeBlob(20, "old-scope-bytes");
    await h.resolveFetch(0, blobOld, "cv-old");
    const leaseOld = await pA;
    const oldLeaseReasons: string[] = [];
    leaseOld.subscribeInvalidated((reason) => oldLeaseReasons.push(reason));

    // 旧 scope 里开第二个在途读取，以及一个旧 verify。
    h.advance(1000);
    const verifyAttempt = acquireA("a1", "detail");
    const verifyOutcome = verifyAttempt.then((l) => ({ ok: true as const, l }), (e: unknown) => ({ ok: false as const, e }));
    await flush();
    expect(h.verifyCalls).toHaveLength(1);
    const oldVerifySignal = h.verifyCalls[0].signal;
    h.pool.retryAttachment("ghost-unrelated"); // 不是 blocked，不应广播
    const inflightOld = acquireA("a2");
    const inflightOldOutcome = inflightOld.then((l) => ({ ok: true as const, l }), (e: unknown) => ({ ok: false as const, e }));
    await flush();
    // maxConcurrentReads 默认 2：a1 已结束，a2 在途。verify 与 fetch 各一个。
    expect(h.fetchCalls).toHaveLength(2);
    const oldFetchSignal = h.fetchCalls[1].signal;
    const before = h.events.length;

    resetBackend();
    expect(h.events.slice(before)).toEqual([{ attachmentId: "", reason: "scope", target: "scope" }]);
    expect(h.pool.stats()).toMatchObject({ entries: 0, inflight: 0, verifying: 0, blocked: 0 });
    expect(oldFetchSignal.aborted).toBe(true);
    expect(oldVerifySignal.aborted).toBe(true);
    expect(leaseOld.invalidated).toBe(true);
    expect(oldLeaseReasons).toEqual(["scope"]);
    // 运行中的旧 await 保留到真实底层 Promise settle：尚未 resolve 前等待者未结算（不是悬挂，随后逐个验证）。
    expect(h.pool.stats().entries).toBe(0);
    expect(h.pool.stats().inflight).toBe(0);
    expect(h.pool.stats().verifying).toBe(0);
    expect(h.events.slice(before)).toHaveLength(1);

    // 旧 scope 的租约被隔离标记，但保留可读直到 release。
    expect(leaseOld.blob).toBe(blobOld);
    expect(oldLeaseReasons).toEqual(["scope"]);
    // 迟到旧 scope 字节绝不发布 / 不写回、不再发事件，并真实计入 staleDiscarded；waiter 以可读 scope 错误结算。
    const staleBefore = h.pool.stats().staleDiscarded;
    h.fetchCalls[1].deferred.resolve({ blob: makeBlob(20, "late-old-scope"), contentVersion: "cv-late-old" });
    const oldInflightResult = await inflightOldOutcome;
    expect(oldInflightResult.ok).toBe(false);
    if (!oldInflightResult.ok) expect((oldInflightResult.e as { code?: string }).code).toBe("scope");
    await flush();
    expect(h.pool.stats()).toMatchObject({ entries: 0, inflight: 0, bytes: 0, staleDiscarded: staleBefore + 1 });
    expect(h.events.slice(before)).toHaveLength(1);
    h.verifyCalls[0].deferred.resolve({ unchanged: true, contentVersion: "cv-old" });
    const oldVerifyResult = await verifyOutcome;
    expect(oldVerifyResult.ok).toBe(false);
    if (!oldVerifyResult.ok) expect((oldVerifyResult.e as { code?: string }).code).toBe("scope");
    await flush();
    expect(h.pool.stats()).toMatchObject({ entries: 0, inflight: 0, verifying: 0, blocked: 0 });
    const newPending = h.pool.acquire({ identity: { boardId: "b1", attachmentId: "a1" }, purpose: "cover", priority: "visible" });
    await flush();
    expect(h.fetchCalls).toHaveLength(3);
    const blobNew = makeBlob(26, "new-scope-bytes");
    await h.resolveFetch(2, blobNew, "cv-new");
    const noPending = await newPending;
    expect(h.fetchCalls).toHaveLength(3);
    expect(h.fetchCalls[2].id).toBe("a1");
    expect(h.fetchCalls[2].signal.aborted).toBe(false);
    expect(noPending.blob).toBe(blobNew);
    expect(noPending.blob).not.toBe(blobOld);
    expect(noPending.contentVersion).toBe("cv-new");
    expect(noPending.invalidated).toBe(false);
    expect(h.pool.stats()).toMatchObject({ entries: 1, bytes: 26, references: 1 });
    // 旧租约 release 只减自己的引用，新租约/新条目不受影响；各恰好释放一次。
    leaseOld.release();
    leaseOld.release();
    expect(h.pool.stats()).toMatchObject({ entries: 1, bytes: 26, references: 1 });
    expect(h.pool.stats().released).toBe(1);
    expect(noPending.invalidated).toBe(false);
    noPending.release();
    expect(h.pool.stats()).toMatchObject({ entries: 1, references: 0, released: 2 });
    expect(oldLeaseReasons).toEqual(["scope"]);
    expect(h.pool.stats().released).toBe(2);
  });

  it("resetBackend() 直接重置轻量缩略图：已就绪卡片租约占用的解码资源立即 close 且缓存清空，不自动网络请求；旧代次迟到 decode 只 close 不写回；旧卡片 lease 只释放一次", async () => {
    const cache = new ThumbnailCache();
    // 注入外部 cache 以便测试观察（provider 自己 dispose 时同样会清缓存）。
    const h = appHarness({ useRealScope: true, providerOptions: { cache, maxConcurrent: 1 } });
    const cA = imageCard("cA", "att1", "v1");
    expect(h.provider.getForCard(request(cA))).toBeNull();
    await flush();
    const blob1 = makeBlob(30, "before-reset");
    await h.resolveFetch(0, blob1, "cv1");
    expect(h.decodeCalls).toHaveLength(1);
    // 另一个档位（不同显示宽度 → 另一 key/job）；maxConcurrent=1 让它在 queued 中等待，用于验证 reset 取消排队。
    const cQ = imageCard("cQ", "att1", "v1");
    expect(h.provider.getForCard(request(cQ, { displayWidthCss: 500 }))).toBeNull();
    await flush();
    expect(h.decodeCalls).toHaveLength(1);
    // 第一个解码完成 → 卡片持有缩略资源租约，缓存有 1 条目。
    const r1 = fakeDecoded("R1", 1000, 128, 128);
    await h.resolveDecode(0, r1);
    expect(h.provider.getForCard(request(cA))).toBe(r1.source);
    expect(h.provider.getStats()).toMatchObject({ entries: 1, pinned: 1, blocked: 0 });
    expect(cache.stats()).toMatchObject({ entries: 1, pinned: 1, closed: 0 });
    await flush();
    // 队列里的第二档位开始解码（仍处于旧代次）。
    expect(h.decodeCalls).toHaveLength(2);
    const oldDecodeCall = h.decodeCalls[1];
    expect(oldDecodeCall.width).toBe(512);
    // 队列里的第二档位已从同一池条目取得 lease 并进入解码：池条目 1、references=1（该 job 持有，decode 完才归还）。
    expect(h.pool.stats()).toMatchObject({ entries: 1, references: 1, inflight: 0 });
    const before = h.events.length;
    resetBackend();
    expect(h.events.slice(before)).toEqual([{ attachmentId: "", reason: "scope", target: "scope" }]);
    // 此刻所有真实 fetch 均已完成（cQ 复用同一池条目解码，无新读）；reset 不应也不会改已结束的 signal。
    // 仍有在途 fetch 时 resetBackend→pool.invalidateAll 中止底层 signal 的断言见真实 scope 测试。
    // reset 立即释放旧卡片 lease、清 cards/cache，不触发任何自动刷新请求。
    expect(r1.closed).toBe(1);
    expect(cache.stats()).toMatchObject({ entries: 0, pinned: 0, closed: 1 });
    expect(h.provider.getStats()).toMatchObject({ entries: 0, pinned: 0, blocked: 0 });
    // reset 同步立即归还旧 decode job 的源租约（one-shot），池 references 立刻 0。
    expect(h.pool.stats()).toMatchObject({ entries: 0, inflight: 0, references: 0 });
    await flush();
    expect(h.fetchCalls).toHaveLength(1);
    expect(h.pool.stats()).toMatchObject({ entries: 0, references: 0 });
    expect(h.decodeCalls).toHaveLength(2);
    expect(h.events.slice(before)).toEqual([{ attachmentId: "", reason: "scope", target: "scope" }]);
    // 旧代次迟到的 decode 只 close 一次，不写回缓存、不通知。
    const listener = vi.fn();
    h.provider.subscribe(listener);
    const lateRes = fakeDecoded("LATE-OLD", 1100, 512, 512);
    oldDecodeCall.deferred.resolve(lateRes);
    await flush();
    expect(lateRes.closed).toBe(1);
    expect(listener).not.toHaveBeenCalled();
    // cache.closed 只计 cache 自己持有的条目（r1 已 close=1）；lateRes 从未入 cache，由调度器直接 close 一次（lateRes.closed=1）。
    expect(cache.stats()).toMatchObject({ entries: 0, pinned: 0, closed: 1 });
    expect(h.provider.getStats()).toMatchObject({ entries: 0, pinned: 0 });
    expect(h.events.slice(before)).toEqual([{ attachmentId: "", reason: "scope", target: "scope" }]);
    // 新代次请求：新 scope 的池重新读取；deferred fetch resolve 后新 decode 完成，缓存恢复。
    expect(h.provider.getForCard(request(cA, { displayWidthCss: 100 }))).toBeNull();
    await flush();
    expect(h.fetchCalls).toHaveLength(2);
    expect(h.fetchCalls[1].id).toBe("att1");
    expect(h.fetchCalls[1].signal.aborted).toBe(false);
    const blob2 = makeBlob(34, "after-reset");
    await h.resolveFetch(1, blob2, "cv2");
    expect(h.decodeCalls).toHaveLength(3);
    expect(h.decodeCalls[2].blob).toBe(blob2);
    const finalRes = fakeDecoded("FINAL", 1200, 128, 128);
    await h.resolveDecode(2, finalRes);
    expect(h.provider.getForCard(request(cA, { displayWidthCss: 100 }))).toBe(finalRes.source);
    expect(finalRes.closed).toBe(0);
    expect(h.provider.getStats()).toMatchObject({ entries: 1, blocked: 0 });
    // 到此处池的源 lease：r1 decode 归还(1)+reset 提前归还第二档(2)+新代 final decode(3)；references 0 无其它泄漏。
    expect(h.pool.stats()).toMatchObject({ entries: 1, references: 0, released: 3 });
    expect(h.decodeCalls[2].blob).toBe(blob2);
    expect(lateRes.closed).toBe(1);
    expect(h.events.slice(before)).toEqual([{ attachmentId: "", reason: "scope", target: "scope" }]);
  });

  it("resetBackend/纯连接重置保留同一认证域已确认终态墓碑到显式 retry；未 retry 不发 recovered、不自动网络；scope 整资源事件只发一次", async () => {
    const h = appHarness({ useRealScope: true });
    const p = h.pool.acquire({ identity: { boardId: "b1", attachmentId: "a1" }, purpose: "cover", priority: "visible" });
    const outcome = p.then((l) => ({ ok: true as const, l }), (e: unknown) => ({ ok: false as const, e }));
    await flush();
    h.fetchCalls[0].deferred.reject(errorWithStatus(403, "denied"));
    await flush();
    expect((await outcome).ok).toBe(false);
    expect(h.pool.stats().blocked).toBe(1);
    resetBackend();
    await flush();
    // 修复轮：resetBackend 不等于用户显式 retry：当前认证域已确认的终态块保留，再 acquire 仍本地拒绝不触网。
    expect(h.pool.stats().blocked).toBe(1);
    const blockedAgain = h.pool.acquire({ identity: { boardId: "b1", attachmentId: "a1" }, purpose: "cover", priority: "visible" });
    const blockedAgainOutcome = blockedAgain.then((lease) => ({ ok: true as const, lease }), (e: unknown) => ({ ok: false as const, e }));
    await flush();
    const blockedAgainResult = await blockedAgainOutcome;
    expect(blockedAgainResult.ok).toBe(false);
    if (!blockedAgainResult.ok) expect((blockedAgainResult.e as { status?: number }).status).toBe(403);
    expect(h.fetchCalls).toHaveLength(1);
    expect(h.recoveredEvents).toEqual([]);
    h.pool.retryAttachment("a1");
    expect(h.recoveredEvents).toEqual([{ attachmentId: "a1" }]);
    expect(h.pool.stats().blocked).toBe(0);
    h.pool.retryAttachment("a1");
    expect(h.recoveredEvents).toEqual([{ attachmentId: "a1" }]);
    expect(h.events.filter((e) => e.reason === "scope")).toEqual([{ attachmentId: "", reason: "scope", target: "scope" }]);
    expect(h.fetchCalls).toHaveLength(1);
  });
});

// ===========================================================================
// 6. 普通缩略图缓存淘汰 / 复用 / 同 board 重置 / 迟到 decode（缓存与 generation）
// ===========================================================================
describe("缓存淘汰后合法原图仍可复用、resetBoardResources 与 setBoard 同 boardId 语义", () => {
  it("普通 LRU 淘汰解码资源后：原图池条目仍新鲜 → 重新解码不重新读网络；仍在缓存中的缩略图直接复用；其它附件不受影响", async () => {
    // 预算 2500：两件 1000B 都装得下；第三件才淘汰最旧未 pinned 的 rA（普通 LRU）。
    const cache = new ThumbnailCache({ byteBudget: 2500 });
    const h = appHarness({ providerOptions: { cache } });
    const cA = imageCard("cA", "att1", "v1");
    const cB = imageCard("cB", "att2", "v1");
    expect(h.provider.getForCard(request(cA))).toBeNull();
    expect(h.provider.getForCard(request(cB))).toBeNull();
    await flush();
    expect(h.fetchCalls.map((c) => c.id).sort()).toEqual(["att1", "att2"]);
    const blobA = makeBlob(30, "att1-full");
    const blobB = makeBlob(30, "att2-full");
    const indexOfFetch = (id: string) => h.fetchCalls.findIndex((c) => c.id === id);
    await h.resolveFetch(indexOfFetch("att1"), blobA, "cvA");
    await h.resolveFetch(indexOfFetch("att2"), blobB, "cvB");
    expect(h.decodeCalls).toHaveLength(2);
    const decodeA = h.decodeCalls.find((c) => c.blob === blobA)!;
    const decodeB = h.decodeCalls.find((c) => c.blob === blobB)!;
    expect(decodeA).toBeDefined();
    expect(decodeB).toBeDefined();
    const rA = fakeDecoded("rA", 1000, 128, 128);
    const rB = fakeDecoded("rB", 1000, 128, 128);
    decodeA.deferred.resolve(rA);
    await flush();
    decodeB.deferred.resolve(rB);
    await flush();
    // 池源租约在解码后全部归还；池原图条目仍保留且新鲜。
    expect(h.pool.stats()).toMatchObject({ entries: 2, references: 0, hits: 0, misses: 2 });
    expect(cache.stats()).toMatchObject({ entries: 2, bytes: 2000, pinned: 2, evictions: 0 });
    expect(h.provider.getForCard(request(cA))).toBe(rA.source);
    expect(h.provider.getForCard(request(cB))).toBe(rB.source);
    expect(h.decodeCalls).toHaveLength(2);
    expect(h.fetchCalls).toHaveLength(2);
    expect(rA.closed).toBe(0);
    expect(rB.closed).toBe(0);

    // 取消 cA 的卡片：只归还缩略图租约，不关闭（仍在缓存中）；没有新请求。
    h.provider.cancelCard("cA");
    await flush();
    expect(rA.closed).toBe(0);
    expect(cache.stats()).toMatchObject({ entries: 2, pinned: 1 });
    expect(h.fetchCalls).toHaveLength(2);
    expect(h.decodeCalls).toHaveLength(2);
    // 新附件 att3 缩略图落入小预算缓存 → 淘汰最久未用的未持有 rA（合法关闭一次）。
    const cC = imageCard("cC", "att3", "v1");
    expect(h.provider.getForCard(request(cC))).toBeNull();
    await flush();
    expect(h.fetchCalls).toHaveLength(3);
    expect(h.fetchCalls[2].id).toBe("att3");
    const blobC = makeBlob(30, "att3-full");
    await h.resolveFetch(2, blobC, "cvC");
    expect(h.decodeCalls).toHaveLength(3);
    const rC = fakeDecoded("rC", 1000, 128, 128);
    await h.resolveDecode(2, rC);
    expect(rA.closed).toBe(1);
    expect(rB.closed).toBe(0);
    expect(rC.closed).toBe(0);
    expect(cache.stats()).toMatchObject({ entries: 2, evictions: 1, closed: 1 });
    // 仍在缓存中的合法缩略图：直接返回同一 source，无新解码、无网络。
    expect(h.provider.getForCard(request(cB))).toBe(rB.source);
    expect(h.provider.getForCard(request(cC))).toBe(rC.source);
    expect(h.decodeCalls).toHaveLength(3);
    expect(h.fetchCalls).toHaveLength(3);
    // 为了让新的 rA2 合法落入 2500B 缓存：先取消 cC（仅 unpin，rC 仍 resident 待 LRU 淘汰），rB 保持 pinned。
    h.provider.cancelCard("cC");
    expect(rC.closed).toBe(0);
    expect(cache.stats()).toMatchObject({ entries: 2, pinned: 1 });
    // 普通淘汰的 rA 卡片再次请求：池里 att1 原图仍新鲜有效 → 从池命中复用（不重新 fetch），重新解码得到新资源。
    expect(h.provider.getForCard(request(cA))).toBeNull();
    await flush();
    expect(h.fetchCalls).toHaveLength(3);
    expect(h.decodeCalls).toHaveLength(4);
    expect(h.decodeCalls[3].blob).toBe(blobA);
    const poolBefore = h.pool.stats();
    expect(poolBefore.hits).toBeGreaterThanOrEqual(1);
    expect(poolBefore.fullContentReads).toBe(3); // 池源新鲜命中，没有重新读网络
    const rA2 = fakeDecoded("rA2", 1000, 128, 128);
    await h.resolveDecode(3, rA2);
    // 新 rA2 put（pinned 新条目）使 3000>2500，淘汰未 pinned 的 rC；rB 仍 pinned 保留。
    expect(rC.closed).toBe(1);
    expect(rB.closed).toBe(0);
    expect(rA2.closed).toBe(0);
    expect(h.provider.getForCard(request(cA))).toBe(rA2.source);
    expect(h.provider.getForCard(request(cA))).toBe(rA2.source);
    expect(h.decodeCalls).toHaveLength(4);
    expect(h.fetchCalls).toHaveLength(3);
    expect(rA.closed).toBe(1); // 已淘汰旧解码资源仍只关闭一次，没有被再次关闭/重用。
    expect(cache.stats()).toMatchObject({ entries: 2, evictions: 2, closed: 2 });
    expect(h.pool.stats()).toMatchObject({ entries: 3, fullContentReads: 3, blocked: 0, hits: 1 }); // att1 原图条目从未被淘汰
  });

  it("setBoard(相同 id) 仍 no-op（保留缓存/在途）；resetBoardResources('board'|'scope') 同一 boardId 也完整清空并取消排队/在途任务；重复 reset 幂等", async () => {
    const cache = new ThumbnailCache();
    const h = appHarness({ providerOptions: { cache } });
    const cA = imageCard("cA", "att1", "v1");
    expect(h.provider.getForCard(request(cA))).toBeNull();
    await flush();
    await h.resolveFetch(0, makeBlob(30, "one"), "cv1");
    const r1 = fakeDecoded("r1", 1000, 128, 128);
    await h.resolveDecode(0, r1);
    expect(h.provider.getForCard(request(cA))).toBe(r1.source);
    // 新请求在途（另一附件），用于观察 setBoard same-id 不取消在途，reset 要取消它。
    const cB = imageCard("cB", "att2", "v1");
    expect(h.provider.getForCard(request(cB))).toBeNull();
    await flush();
    expect(h.fetchCalls).toHaveLength(2);
    const inflightSignal = h.fetchCalls[1].signal;
    h.provider.setBoard("b1");
    expect(r1.closed).toBe(0);
    expect(inflightSignal.aborted).toBe(false);
    expect(cache.stats()).toMatchObject({ entries: 1, pinned: 1, closed: 0 });
    expect(h.provider.getForCard(request(cA))).toBe(r1.source);
    expect(h.events).toEqual([]);

    const fixed = requireResetApi(h.provider);
    // 首次 reset('board')：同 boardId 也清掉租约/缓存、abort 在途；不替池发事件（由池负责）。
    const inflightSource = h.sourceRequests[h.sourceRequests.length - 1];
    expect(inflightSource.attachmentId).toBe("att2");
    fixed.resetBoardResources("board");
    expect(r1.closed).toBe(1);
    expect(cache.stats()).toMatchObject({ entries: 0, pinned: 0, closed: 1 });
    // 调度器 job 被 abort（其 acquireSource 请求 signal）；真实池 waiter 退出后底层共享 fetch 仍按其 handoffGrace 语义。
    expect(inflightSource.signal.aborted).toBe(true);
    expect(h.pool.stats()).toMatchObject({ entries: 1, references: 0 }); // 仅 att1 原图条目（已无消费者）
    expect(h.events).toEqual([]);
    // 幂等：重复 reset 不重复 close、不抛、不再发请求。
    fixed.resetBoardResources("scope");
    fixed.resetBoardResources();
    await flush();
    expect(r1.closed).toBe(1);
    expect(cache.stats()).toMatchObject({ entries: 0, closed: 1 });
    expect(h.fetchCalls).toHaveLength(2);
    expect(h.events).toEqual([]);
    // reset 时该卡只有 fetch 在途，尚无源租约（取到后才交给 job），所以 release 仅在后续 verified path 有租约时适用。
    // 旧代次的 fetch 迟到：真实池把该迟到结果按已取消/旧代次丢弃，不发布 lease、不进入解码、不写回缓存。
    const staleBefore = h.pool.stats().staleDiscarded;
    const requestsBeforeLate = h.sourceRequests.length;
    h.fetchCalls[1].deferred.resolve({ blob: makeBlob(30, "late"), contentVersion: "cv-late" });
    await flush();
    // 这里只是 provider.resetBoardResources（未通知池 scope reset）：池 waiter 被 consumer abort 后按 handoffGrace 等待，
    // 底层 fetch 仍由池托管，结果到达时无消费者 → accepted=[]，不会产生新 lease/解码/缓存条目。
    expect(h.decodeCalls).toHaveLength(1);
    expect(h.pool.stats().staleDiscarded).toBe(staleBefore); // 池未被reset，不把它计作旧代次丢弃；真实scope reset的stale计数见上一用例
    expect(h.sourceRequests).toHaveLength(requestsBeforeLate);
    // 唯一 entries1/bytes30 是 reset 前已完成并保留的 att1 原图；旧 att2 "late" 字节没有发布为条目。
    // 两个真实底层读取均已发出：att1（成功并留 cache 原图）与 att2（cancel 后仍在跑的池 fetch）；counters 如实 counts=2，但只有 att1 30B 成为条目。
    expect(h.pool.stats()).toMatchObject({ entries: 1, bytes: 30, references: 0, inflight: 0, fullContentReads: 2 });
    expect(cache.stats().entries).toBe(0);
    expect(r1.closed).toBe(1);
    expect(cache.stats()).toMatchObject({ entries: 0, pinned: 0, closed: 1 });
    expect(h.provider.getStats()).toMatchObject({ entries: 0, pinned: 0, blocked: 0 });

    // 新代次同一 boardId 仍能正常显示。
    const cD = imageCard("cD", "att4", "v1");
    expect(h.provider.getForCard(request(cD))).toBeNull();
    await flush();
    expect(h.fetchCalls).toHaveLength(3);
    expect(h.fetchCalls[2].id).toBe("att4");
    await h.resolveFetch(2, makeBlob(30, "four"), "cv4");
    expect(h.decodeCalls).toHaveLength(2);
    const rD = fakeDecoded("rD", 1000, 128, 128);
    await h.resolveDecode(1, rD);
    expect(h.provider.getForCard(request(cD))).toBe(rD.source);
    expect(rD.closed).toBe(0);
  });

  it("invalidateAttachment(非阻塞 changed) 事件经调度器映射：释放旧解码资源一次、取消在途旧任务；旧 task 迟到 decode 不写回新缓存", async () => {
    const h = appHarness();
    const cA = imageCard("cA", "att1", "v1");
    expect(h.provider.getForCard(request(cA))).toBeNull();
    await flush();
    const blobOld = makeBlob(30, "changed-old");
    await h.resolveFetch(0, blobOld, "cv-old");
    expect(h.decodeCalls).toHaveLength(1);
    const oldDecode = h.decodeCalls[0];
    h.pool.invalidateAttachment("att1", { reason: "changed" });
    expect(h.events).toEqual([{ attachmentId: "att1", reason: "changed", target: "attachment" }]);
    expect(oldDecode.blob).toBe(blobOld);
    expect(h.provider.getStats()).toMatchObject({ blocked: 0, entries: 0, pinned: 0 });
    // 非阻塞失效自动续排原本 waiting 的卡：新 job 排队；如下一微任务/正常 flush 后发起新读取，不需等待下一次 getForCard。
    await flush();
    expect(h.fetchCalls).toHaveLength(2);
    expect(h.fetchCalls[1].id).toBe("att1");
    // 已续排时再次 getForCard 仍是返回 null（不绕过），且不产生额外请求。
    expect(h.provider.getForCard(request(cA))).toBeNull();
    await flush();
    expect(h.fetchCalls).toHaveLength(2);
    expect(h.fetchCalls[1].id).toBe("att1");
    const blobNew = makeBlob(30, "changed-new");
    await h.resolveFetch(1, blobNew, "cv-new");
    expect(h.decodeCalls).toHaveLength(2);
    expect(h.decodeCalls[1].blob).toBe(blobNew);
    // 旧代次 decode 现在迟到：关闭一次，不污染缓存。
    const stale = fakeDecoded("stale-old", 1100, 128, 128);
    oldDecode.deferred.resolve(stale);
    await flush();
    expect(stale.closed).toBe(1);
    expect(h.provider.getForCard(request(cA))).toBeNull();
    const fresh = fakeDecoded("fresh-new", 1200, 128, 128);
    await h.resolveDecode(1, fresh);
    expect(h.provider.getForCard(request(cA))).toBe(fresh.source);
    expect(fresh.closed).toBe(0);
    expect(stale.closed).toBe(1);
    expect(h.provider.getStats()).toMatchObject({ entries: 1, blocked: 0 });
    expect(h.pool.stats()).toMatchObject({ blocked: 0, entries: 1 });
    expect(h.events).toEqual([{ attachmentId: "att1", reason: "changed", target: "attachment" }]);
  });
});

// ===========================================================================
// 7. 真实服务 401/403 顺序：resetBackend() 同步派发 → 再 throw 终态
//    (services/attachments.ts fetchAttachmentImageSource / verifyAttachmentImageSource 1024 / 1074)
// ===========================================================================
describe("R4×R1 真实 401/403 顺序：reset 先派发整 scope，同一拒绝仍须对新 scope 写入 auth 阻塞并广播", () => {
  for (const status of [401, 403] as const) {
    it("fetch " + status + "：真实 resetBackend() 先同步发生（旧 scope 清空/不发布旧字节），随后该拒绝仍记录 blocked + auth 事件 → 两层同步 blocked；消费者收到原始错误；显式 retry 后新 scope 成功；再遇 " + status + " 仍两层再次 blocked", async () => {
      const h = appHarness({ useRealScope: true, poolOptions: { reuseFreshMs: 300 } });
      const cardA = imageCard("cA", "a1", "v1");
      // 同时观察直接池消费者（封面/详情路径）的拒绝原文，以及调度器（lite）。
      const directConsumer = h.pool.acquire({ identity: { boardId: "b1", attachmentId: "a1" }, purpose: "cover", priority: "visible" });
      const directOutcome = directConsumer.then((lease) => ({ ok: true as const, lease }), (error: unknown) => ({ ok: false as const, error }));
      expect(h.provider.getForCard(request(cardA))).toBeNull();
      await flush();
      expect(h.fetchCalls).toHaveLength(1);
      expect(h.fetchCalls[0].id).toBe("a1");
      expect(h.fetchCalls[0].signal.aborted).toBe(false);
      expect(h.events).toEqual([]);

      // 与真实服务完全同序：收到非 OK 响应且为 401/403 → 当前请求自身先同步 resetBackend()，再 throw。
      // R6：抛出的 AttachmentRequestError 由真实服务标注创建时的连接代次/不透明范围与本次自身重置代次。
      const scopeBeforeFirstReset = await resolveAttachmentAccessScope();
      const generationBeforeFirstReset = backendConnectionGeneration();
      resetBackend();
      // reset 同步派发 scope 事件 → 调度器立即重置（不能只清池）。
      expect(h.events).toEqual([{ attachmentId: "", reason: "scope", target: "scope" }]);
      expect(h.pool.stats()).toMatchObject({ entries: 0, inflight: 0, verifying: 0, blocked: 0 });
      expect(h.provider.getStats()).toMatchObject({ entries: 0, pinned: 0, blocked: 0 });
      const authError = Object.assign(errorWithStatus(status, "HTTP " + status + " unauthorized/forbidden"), {
        connectionGeneration: generationBeforeFirstReset,
        accessScope: scopeBeforeFirstReset,
        resetGeneration: backendConnectionGeneration(),
      });
      h.fetchCalls[0].deferred.reject(authError);
      await flush();
      // 池等待者拿到的必须是原始错误（status/message 供 UI 可读），不是 scope 错误。
      const directResult = await directOutcome;
      expect(directResult.ok).toBe(false);
      if (!directResult.ok) {
        expect(directResult.error).toBe(authError);
        expect(directResult.error).toMatchObject({ status, name: "AttachmentRequestError" });
        expect((directResult.error as Error).message).toContain("HTTP " + status);
      }
      // 旧 scope 的字节拒绝绝不能作为成功写回；但当前紧随其后的终态拒绝要保守记录到新范围。
      expect(h.pool.stats()).toMatchObject({ entries: 0, inflight: 0, blocked: 1 });
      expect(h.provider.getStats()).toMatchObject({ entries: 0, blocked: 1 });
      expect(h.events).toEqual([
        { attachmentId: "", reason: "scope", target: "scope" },
        { attachmentId: "a1", reason: "auth", target: "attachment" },
      ]);
      // 新的 acquire / getForCard 在显式 retry 前必须命中阻塞且不发网络。
      expect(h.provider.getForCard(request(cardA))).toBeNull();
      const blockedPoolAcquire = h.pool.acquire({ identity: { boardId: "b1", attachmentId: "a1" }, purpose: "cover", priority: "visible" });
      const blockedOutcome = blockedPoolAcquire.then((l) => ({ ok: true as const, l }), (e: unknown) => ({ ok: false as const, e }));
      await flush();
      const blockedResult = await blockedOutcome;
      expect(blockedResult.ok).toBe(false);
      if (!blockedResult.ok) expect((blockedResult.e as { status?: number }).status).toBe(status);
      expect(h.fetchCalls).toHaveLength(1);
      expect(h.events).toHaveLength(2);

      // 显式 retry：仅清池墓碑 + recovered 一次 → 只解锁该附件的调度器；带 refresh:true 的新读取成功。
      h.pool.retryAttachment("a1");
      expect(h.recoveredEvents).toEqual([{ attachmentId: "a1" }]);
      expect(h.pool.stats().blocked).toBe(0);
      expect(h.provider.getStats().blocked).toBe(0);
      expect(h.provider.getForCard(request(cardA))).toBeNull();
      await flush();
      expect(h.fetchCalls).toHaveLength(2);
      expect(h.fetchCalls[1].id).toBe("a1");
      expect(h.fetchCalls[1].signal.aborted).toBe(false);
      expect(h.sourceRequests[h.sourceRequests.length - 1]).toMatchObject({ attachmentId: "a1", refresh: true });
      const blobOk = makeBlob(32, "scope-new-bytes");
      await h.resolveFetch(1, blobOk, "cv-new");
      expect(h.decodeCalls).toHaveLength(1);
      expect(h.decodeCalls[0].blob).toBe(blobOk);
      const rOk = fakeDecoded("ok", 1000, 128, 128);
      await h.resolveDecode(0, rOk);
      expect(h.provider.getForCard(request(cardA))).toBe(rOk.source);
      expect(rOk.closed).toBe(0);
      expect(h.pool.stats()).toMatchObject({ entries: 1, blocked: 0 });
      expect(h.provider.getStats()).toMatchObject({ entries: 1, blocked: 0 });
      // 成功路径重试只广播一次 recovered，没有多余的 auth/scope 事件。
      expect(h.events).toEqual([
        { attachmentId: "", reason: "scope", target: "scope" },
        { attachmentId: "a1", reason: "auth", target: "attachment" },
      ]);
      expect(h.recoveredEvents).toEqual([{ attachmentId: "a1" }]);

      // 再遇一次终态（走详情 verify 的同一真实 reset 顺序）：旧 scope 的成功条目必须失效、旧缩略资源关闭，两层再次 blocked。
      h.advance(1000);
      const detail = h.pool.acquire({ identity: { boardId: "b1", attachmentId: "a1" }, purpose: "detail", priority: "interactive" });
      const detailOutcome = detail.then((l) => ({ ok: true as const, l }), (e: unknown) => ({ ok: false as const, e }));
      await flush();
      expect(h.verifyCalls).toHaveLength(1);
      const detailVerifySignal = h.verifyCalls[0].signal;
      // R6：第二次也是当前 detail verify 请求自身触发的 401/403 → 带自身重置绑定。
      const scopeBeforeSecondReset = await resolveAttachmentAccessScope();
      const generationBeforeSecondReset = backendConnectionGeneration();
      resetBackend();
      expect(detailVerifySignal.aborted).toBe(true);
      expect(rOk.closed).toBe(1);
      expect(h.provider.getStats()).toMatchObject({ entries: 0, pinned: 0, blocked: 0 });
      expect(h.pool.stats()).toMatchObject({ entries: 0, verifying: 0, blocked: 0 });
      const againError = Object.assign(errorWithStatus(status === 401 ? 403 : 401, "second terminal " + status), {
        connectionGeneration: generationBeforeSecondReset,
        accessScope: scopeBeforeSecondReset,
        resetGeneration: backendConnectionGeneration(),
      });
      h.verifyCalls[0].deferred.reject(againError);
      await flush();
      const detailResult = await detailOutcome;
      expect(detailResult.ok).toBe(false);
      if (!detailResult.ok) {
        expect(detailResult.e).toBe(againError);
        expect(detailResult.e).toMatchObject({ status: status === 401 ? 403 : 401, name: "AttachmentRequestError" });
      }
      expect(h.pool.stats()).toMatchObject({ entries: 0, blocked: 1, inflight: 0 });
      expect(h.provider.getStats()).toMatchObject({ entries: 0, pinned: 0, blocked: 1 });
      expect(h.events).toEqual([
        { attachmentId: "", reason: "scope", target: "scope" },
        { attachmentId: "a1", reason: "auth", target: "attachment" },
        { attachmentId: "", reason: "scope", target: "scope" },
        { attachmentId: "a1", reason: "auth", target: "attachment" },
      ]);
      // 再次 blocked：不重试就无网络。
      expect(h.provider.getForCard(request(cardA))).toBeNull();
      await flush();
      expect(h.fetchCalls).toHaveLength(2);
      expect(h.verifyCalls).toHaveLength(1);
      expect(h.decodeCalls).toHaveLength(1);
      expect(rOk.closed).toBe(1);
      // retry 之后才可再次取源。
      h.pool.retryAttachment("a1");
      expect(h.recoveredEvents).toEqual([{ attachmentId: "a1" }, { attachmentId: "a1" }]);
      expect(h.provider.getStats().blocked).toBe(0);
      expect(h.pool.stats().blocked).toBe(0);
    });
  }

  it("verify 403 的真实顺序：reset 同步 → reject；当前 token 失效不得被当作旧 scope 结果丢弃，需重新 blocked 且 layers 同步；retry 后另附件仍阻塞", async () => {
    const h = appHarness({ useRealScope: true, poolOptions: { reuseFreshMs: 0 } });
    const acquireA = (id: string, purpose: "cover" | "detail" = "cover") => h.pool.acquire({ identity: { boardId: "b1", attachmentId: id }, purpose, priority: purpose === "detail" ? "interactive" : "visible" });
    const pA = acquireA("attA", "detail");
    const pB = acquireA("attB", "detail");
    await flush();
    // 两次全新读取（无已有条目时 detail 也是 fetch），成功完成写入缓存。
    expect(h.fetchCalls).toHaveLength(2);
    const indexA = h.fetchCalls.findIndex((c) => c.id === "attA");
    const indexB = h.fetchCalls.findIndex((c) => c.id === "attB");
    await h.resolveFetch(indexA, makeBlob(24, "full-A"), "cvA");
    await h.resolveFetch(indexB, makeBlob(24, "full-B"), "cvB");
    const leaseA1 = await pA;
    const leaseB1 = await pB;
    const reasonsA: string[] = [];
    leaseA1.subscribeInvalidated((r) => reasonsA.push(r));
    // 过期（reuseFreshMs=0，同 tick 也需 revalidate 因为 detail 总是 verify）→ 两条 detail 各发 verify。
    h.advance(10);
    const verifyA = acquireA("attA", "detail");
    const verifyAOutcome = verifyA.then((l) => ({ ok: true as const, l }), (e: unknown) => ({ ok: false as const, e }));
    const verifyB = acquireA("attB", "detail");
    const verifyBOutcome = verifyB.then((l) => ({ ok: true as const, l }), (e: unknown) => ({ ok: false as const, e }));
    await flush();
    expect(h.verifyCalls).toHaveLength(2);
    const vA = h.verifyCalls.find((c) => c.id === "attA")!;
    const vB = h.verifyCalls.find((c) => c.id === "attB")!;
    // R6：本用例的 403 是 attA 的 verify 请求自身触发的权限拒绝（真实服务会在 throw 前绑定重置代次/范围）。
    const scopeBeforeVerifyReset = await resolveAttachmentAccessScope();
    const generationBeforeVerifyReset = backendConnectionGeneration();
    resetBackend();
    expect(vA.signal.aborted).toBe(true);
    expect(vB.signal.aborted).toBe(true);
    expect(h.events).toEqual([{ attachmentId: "", reason: "scope", target: "scope" }]);
    expect(h.pool.stats()).toMatchObject({ entries: 0, verifying: 0, blocked: 0 });
    expect(leaseA1.invalidated).toBe(true);
    expect(leaseB1.invalidated).toBe(true);
    expect(reasonsA).toEqual(["scope"]);
    // reset 时的旧 verify 首先被 reject（按实际顺序；真实服务在 reset 后同步 throw），仍应记 auth。
    const errA = Object.assign(errorWithStatus(403, "verify forbidden A"), {
      connectionGeneration: generationBeforeVerifyReset,
      accessScope: scopeBeforeVerifyReset,
      resetGeneration: backendConnectionGeneration(),
    });
    vA.deferred.reject(errA);
    await flush();
    expect((await verifyAOutcome).ok).toBe(false);
    expect(h.pool.stats()).toMatchObject({ blocked: 1, entries: 0, verifying: 0 });
    expect(h.events).toEqual([
      { attachmentId: "", reason: "scope", target: "scope" },
      { attachmentId: "attA", reason: "auth", target: "attachment" },
    ]);
    // B 的 verify 迟到/取消（同 scope 被取消）不应额外把 B 错误地 blocked；B 可显式 retry 另一个不走此分支。
    vB.deferred.resolve({ unchanged: true, contentVersion: "cvB" });
    await flush();
    expect((await verifyBOutcome).ok).toBe(false);
    expect(h.pool.stats()).toMatchObject({ blocked: 1, entries: 0, verifying: 0 });
    expect(h.events).toHaveLength(2);
    // retry 仅解除 attA；attB 未阻塞，新范围正常读取成功。
    h.pool.retryAttachment("attA");
    expect(h.recoveredEvents).toEqual([{ attachmentId: "attA" }]);
    expect(h.pool.stats().blocked).toBe(0);
    leaseA1.release();
    leaseB1.release();
    const pA2 = acquireA("attA", "cover");
    const pB2 = acquireA("attB", "cover");
    await flush();
    expect(h.fetchCalls).toHaveLength(4);
    const freshCalls = h.fetchCalls.slice(2);
    expect(freshCalls.map((c) => c.id).sort()).toEqual(["attA", "attB"]);
    for (const id of ["attA", "attB"]) {
      const offset = freshCalls.findIndex((c) => c.id === id);
      expect(offset).toBeGreaterThanOrEqual(0);
      expect(freshCalls[offset].signal.aborted).toBe(false);
      await h.resolveFetch(2 + offset, makeBlob(24, "new-full-" + id), "cv-new-" + id);
    }
    const lA2 = await pA2;
    const lB2 = await pB2;
    expect(lA2.invalidated).toBe(false);
    expect(lB2.invalidated).toBe(false);
    expect(h.pool.stats()).toMatchObject({ entries: 2, blocked: 0 });
    lA2.release();
    lB2.release();
  });
});


// ===========================================================================
// 8. [修复轮 R1×R4 交叉] 真实连续终态 reset 不抹掉其它附件墓碑；显式 retry 才解除
// ===========================================================================
describe("R1×R4 不同附件真实终态互不干扰（reset 保留已确认阻塞直到显式 retry）", () => {
  for (const [status, reason, fetchCodes] of [
    [403, "auth", [403, 403]],
    [401, "auth", [401, 401]],
    [409, "approval", [409, 409]],
  ] as const) {
    it("真实连续 " + status + " terminal：A 首 " + reason + " blocked → B 同 scope 再终态触发 reset → A 仍 blocked(2)，后续普通 acquire A 不触网；显式 retry A 只解除 A，B 仍 blocked 且不自动请求；再显式 retry B 才恢复", async () => {
      const h = appHarness({ useRealScope: true, poolOptions: { reuseFreshMs: 300 } });
      const acquire = (id: string) => h.pool.acquire({ identity: { boardId: "b1", attachmentId: id }, purpose: "cover", priority: "visible" });
      const outcome = (id: string) => acquire(id).then((lease) => ({ ok: true as const, lease }), (e: unknown) => ({ ok: false as const, e }));
      const cardA = imageCard("cA", "attA", "v1");
      const cardB = imageCard("cB", "attB", "v1");
      // A 封面（provider lite）与直接池封面消费者同享一次读取。
      const directA = outcome("attA");
      expect(h.provider.getForCard(request(cardA))).toBeNull();
      await flush();
      expect(h.fetchCalls).toHaveLength(1);
      expect(h.fetchCalls[0].id).toBe("attA");
      // R6：A 自身的终态拒绝由真实服务在 reset 之后标注创建代次与访问范围（当前 A 请求自身触发的 reset）。
      // 必须同步完成「取范围/代次 → reset → 带绑定 throw」的完整顺序：不能用 await，否则在途 A 请求会先看到 reset，
      // 被当作外部连接重置的迟到结果（本用例要模拟的是 A 自身触发的拒绝）。
      const boundaryA = await captureTerminalResetBoundary();
      resetBackend();
      const errA = Object.assign(errorWithStatus(fetchCodes[0], "terminal A " + fetchCodes[0]), {
        connectionGeneration: boundaryA.connectionGeneration,
        accessScope: boundaryA.accessScope,
        resetGeneration: backendConnectionGeneration(),
      });
      h.fetchCalls[0].deferred.reject(errA);
      await flush();
      const directAResult = await directA;
      expect(directAResult.ok).toBe(false);
      if (!directAResult.ok) expect(directAResult.e).toBe(errA);
      expect(h.pool.stats().blocked).toBe(1);
      expect(h.provider.getStats().blocked).toBe(1);
      expect(h.events).toEqual([
        { attachmentId: "", reason: "scope", target: "scope" },
        { attachmentId: "attA", reason, target: "attachment" },
      ]);
      // 未 retry A：直接 acquire 本地终态拒绝，不再次网络；provider 也仍 blocked。
      const aBlockedAgain = await outcome("attA");
      expect(aBlockedAgain.ok).toBe(false);
      if (!aBlockedAgain.ok) {
        expect((aBlockedAgain.e as { status?: number }).status).toBe(fetchCodes[0]);
        expect(aBlockedAgain.e).toBe(errA);
      }
      expect(h.fetchCalls).toHaveLength(1);
      expect(h.provider.getForCard(request(cardA))).toBeNull();

      // 同真实 scope 挂 B（不同附件）：正常新读取；403/401/409 同样先 resetBackend 再 reject 终态。
      const directB = outcome("attB");
      expect(h.provider.getForCard(request(cardB))).toBeNull();
      await flush();
      expect(h.fetchCalls).toHaveLength(2);
      expect(h.fetchCalls[1].id).toBe("attB");
      expect(h.fetchCalls[1].signal.aborted).toBe(false);
      // R6：B 自己的终态拒绝同样由其自身触发的 reset 标注（此时 A 的旧墓碑来自已被该认证域确认的第一次拒绝）。
      const boundaryB = await captureTerminalResetBoundary();
      resetBackend();
      const errB = Object.assign(errorWithStatus(fetchCodes[1], "terminal B " + fetchCodes[1]), {
        connectionGeneration: boundaryB.connectionGeneration,
        accessScope: boundaryB.accessScope,
        resetGeneration: backendConnectionGeneration(),
      });
      h.fetchCalls[1].deferred.reject(errB);
      await flush();
      const directBResult = await directB;
      expect(directBResult.ok).toBe(false);
      if (!directBResult.ok) expect(directBResult.e).toBe(errB);
      // 两次 reset 后：A 仍 blocked、B 也 blocked（共2），旧资源/旧缩略图已 scope 清空；scope 事件仅各发一次。
      expect(h.pool.stats()).toMatchObject({ blocked: 2, entries: 0, inflight: 0, verifying: 0, references: 0 });
      // A 的终态在 provider 收到之前（cardA 原始 getForCard 的等待者被 reset scope cancel，A 的附件 auth 事件迟到时 provider 已是新代）；
      // 所以只有 B 的附件级 auth 在 provider 层被映射为 blocked；A 后续由池本地 blocked 拦截不触网。直接池 consumer 两层均无绕过。
      expect(h.provider.getStats()).toMatchObject({ blocked: 1, entries: 0, pinned: 0 });
      expect(h.events).toEqual([
        { attachmentId: "", reason: "scope", target: "scope" },
        { attachmentId: "attA", reason, target: "attachment" },
        { attachmentId: "", reason: "scope", target: "scope" },
        { attachmentId: "attB", reason, target: "attachment" },
      ]);
      expect(h.recoveredEvents).toEqual([]);
      // 无显式 retry，普通 A/B 重新显示请求/载入都不自动触网。
      const aAfterBoth = await outcome("attA");
      expect(aAfterBoth.ok).toBe(false);
      if (!aAfterBoth.ok) expect((aAfterBoth.e as { status?: number }).status).toBe(fetchCodes[0]);
      expect(h.provider.getForCard(request(cardA))).toBeNull();
      expect(h.provider.getForCard(request(cardB))).toBeNull();
      await flush();
      expect(h.fetchCalls).toHaveLength(2);

      // 只显式 retry A：仅 A 的墓碑移除并同步 recovered 一次；B 仍阻塞，两层都只解除 A；B 无自动网络。
      h.pool.retryAttachment("attA");
      expect(h.recoveredEvents).toEqual([{ attachmentId: "attA" }]);
      expect(h.pool.stats().blocked).toBe(1);
      expect(h.provider.getStats().blocked).toBe(1);
      const bStillBlocked = await outcome("attB");
      expect(bStillBlocked.ok).toBe(false);
      if (!bStillBlocked.ok) expect((bStillBlocked.e as { status?: number }).status).toBe(fetchCodes[1]);
      expect(h.provider.getForCard(request(cardB))).toBeNull();
      await flush();
      expect(h.fetchCalls).toHaveLength(2);
      expect(h.provider.getStats().blocked).toBe(1);

      // 显式重试 A（provider 层只解锁 A）：只有 A 新读取；B 仍不触网。
      // provider 层的 A 未被 blocked（但若普通重绘尝试曾触发池本地终态拒绝，调度器会记 fetch failure）；
      // 上面显式 retry 的 recovered→clearBlockedAttachment 清该附件失败态并标记下一次取源 refresh:true，
      // 所以这里 getForCard A 会发起新 acquireSource → 池 retry（已非 blocked，不重复 recovered）→ 新池读取。
      expect(h.provider.getForCard(request(cardA))).toBeNull();
      await flush();
      expect(h.fetchCalls).toHaveLength(3);
      expect(h.fetchCalls[2].id).toBe("attA");
      expect(h.recoveredEvents).toEqual([{ attachmentId: "attA" }]);
      expect(h.fetchCalls[2].signal.aborted).toBe(false);
      const blobARestored = makeBlob(24, "A-restored");
      await h.resolveFetch(2, blobARestored, "cv-A-new");
      expect(h.decodeCalls).toHaveLength(1);
      expect(h.decodeCalls[0].blob).toBe(blobARestored);
      const rA = fakeDecoded("rA-restored", 900, 128, 128);
      await h.resolveDecode(0, rA);
      expect(h.provider.getForCard(request(cardA))).toBe(rA.source);
      expect(rA.closed).toBe(0);
      expect(h.pool.stats()).toMatchObject({ entries: 1, blocked: 1, references: 0 });
      expect(h.provider.getStats()).toMatchObject({ entries: 1, blocked: 1 }); // provider blocked 仅 B；A 已恢复显示
      expect(h.provider.getForCard(request(cardB))).toBeNull();
      await flush();
      expect(h.fetchCalls).toHaveLength(3);
      // 全过程中未 retry B：再次直接 acquire 仍拒绝、不发 B 请求。
      expect((await outcome("attB")).ok).toBe(false);
      expect(h.fetchCalls).toHaveLength(3);

      // 显式 retry B 才恢复：recovered 仅发 B 一次；两次 scope 事件不重复、A 条目/显示不被 B 操作打断。
      h.pool.retryAttachment("attB");
      expect(h.recoveredEvents).toEqual([{ attachmentId: "attA" }, { attachmentId: "attB" }]);
      expect(h.pool.stats().blocked).toBe(0);
      expect(h.provider.getStats().blocked).toBe(0);
      expect(h.provider.getForCard(request(cardA))).toBe(rA.source);
      expect(h.provider.getForCard(request(cardB))).toBeNull();
      await flush();
      expect(h.fetchCalls).toHaveLength(4);
      expect(h.fetchCalls[3].id).toBe("attB");
      await h.resolveFetch(3, makeBlob(24, "B-restored"), "cv-B-new");
      expect(h.decodeCalls).toHaveLength(2);
      const rB = fakeDecoded("rB-restored", 950, 128, 128);
      await h.resolveDecode(1, rB);
      expect(h.provider.getForCard(request(cardB))).toBe(rB.source);
      expect(h.provider.getForCard(request(cardA))).toBe(rA.source);
      expect(rA.closed).toBe(0);
      expect(rB.closed).toBe(0);
      expect(h.pool.stats()).toMatchObject({ entries: 2, blocked: 0, references: 0 });
      expect(h.events).toEqual([
        { attachmentId: "", reason: "scope", target: "scope" },
        { attachmentId: "attA", reason, target: "attachment" },
        { attachmentId: "", reason: "scope", target: "scope" },
        { attachmentId: "attB", reason, target: "attachment" },
      ]);
    });
  }

  it("真正权限范围变化 accessScope A→B（ensureScope）仍清全部已确认墓碑；纯连接 reset 保守保留到显式 retry；board/dispose 全清", async () => {
    // (1) 真正 accessScope 变化：当前激活 range scope-A 下 A/B 均确认有墓碑；切换到 scope-B 必须全清。
    const h = appHarness({ wire: false, poolOptions: { reuseFreshMs: 600 } });
    const leaseA = h.pool.acquire({ identity: { boardId: "b1", attachmentId: "attA", accessScope: "scope-A" }, purpose: "cover", priority: "visible" });
    await flush();
    await h.resolveFetch(0, makeBlob(20, "A-old"), "cv-A");
    const leaseAReal = await leaseA;
    expect(leaseAReal.invalidated).toBe(false);
    h.pool.invalidateAttachment("attA", { reason: "deleted", block: true });
    h.pool.invalidateAttachment("attB", { reason: "auth", block: true });
    expect(h.pool.stats().blocked).toBe(2);
    // attC 本身从未阻塞 → acquire 走到 ensureScope：真实 scope-A → scope-B 清除全部旧墓碑/旧资源/旧租约。
    const pC = h.pool.acquire({ identity: { boardId: "b1", attachmentId: "attC", accessScope: "scope-B" }, purpose: "cover", priority: "visible" });
    await flush();
    expect(h.pool.stats()).toMatchObject({ blocked: 0, entries: 0, references: 0 });
    expect(leaseAReal.invalidated).toBe(true);
    expect(h.fetchCalls).toHaveLength(2);
    expect(h.fetchCalls[1].id).toBe("attC");
    await h.resolveFetch(1, makeBlob(20, "C-in-B"), "cv-C-B");
    const leaseC = await pC;
    expect(leaseC.invalidated).toBe(false);
    expect(leaseC.contentVersion).toBe("cv-C-B");
    leaseC.release();
    leaseAReal.release();

    // (2) 纯连接 resetBackend（无终态到达）：保守保留当前认证域已确认墓碑，只有显式 retry 逐个解除；board/dispose 照旧全清。
    const h2 = appHarness({ wire: false });
    h2.pool.invalidateAttachment("attA", { reason: "deleted", block: true });
    h2.pool.invalidateAttachment("attB", { reason: "auth", block: true });
    expect(h2.pool.stats().blocked).toBe(2);
    resetBackend();
    await flush();
    expect(h2.pool.stats().blocked).toBe(2); // 无终态不代表拒绝被撤销
    const blockedAgain = h2.pool.acquire({ identity: { boardId: "b1", attachmentId: "attA" }, purpose: "cover", priority: "visible" });
    const blockedAgainOutcome = blockedAgain.then((lease) => ({ ok: true as const, lease }), (e: unknown) => ({ ok: false as const, e }));
    await flush();
    const blockedAgainResult = await blockedAgainOutcome;
    expect(blockedAgainResult.ok).toBe(false);
    expect(h2.fetchCalls).toHaveLength(0);
    expect(h2.pool.stats().blocked).toBe(2);
    h2.pool.retryAttachment("attA");
    expect(h2.recoveredEvents).toEqual([{ attachmentId: "attA" }]);
    expect(h2.pool.stats().blocked).toBe(1);
    resetBackend();
    await flush();
    expect(h2.pool.stats().blocked).toBe(1);
    h2.pool.retryAttachment("nonexistent");
    expect(h2.pool.stats().blocked).toBe(1);
    expect(h2.recoveredEvents).toEqual([{ attachmentId: "attA" }]);
    h2.pool.invalidateBoard("b1");
    expect(h2.pool.stats().blocked).toBe(0);
    h2.pool.invalidateAttachment("attA", { reason: "deleted", block: true });
    expect(h2.pool.stats().blocked).toBe(1);
    h2.pool.dispose();
    expect(h2.pool.stats().blocked).toBe(0);
  });
});

// 完：含修复轮 R1×R4 交叉回归（由 Lead 串行验证）。
