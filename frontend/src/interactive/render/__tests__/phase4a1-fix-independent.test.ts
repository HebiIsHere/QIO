/**
 * [Phase 4A1 修复轮 · Agent D 独立验收] 资源池 / 调度器真实行为（不读源码字符串）。
 * 只模拟网络、Tauri 权限边界与可控解码结果；池、调度器、缓存和 services/attachments.ts、services/backend.ts 全部真实执行。
 * 冻结契约：.tmp/phase4a1-fix-contract.md 事件 R1/R4、resetBoardResources R1、每消费者字节上限 R2。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const mocks = vi.hoisted(() => ({ invoke: vi.fn() }));
vi.mock("@tauri-apps/api/core", () => ({ invoke: mocks.invoke }));

import {
  BoardImageSizeLimitError,
  createBoardImageResourcePool,
  type BoardImageResourcePool,
  type BoardImagePoolInvalidatedEvent,
  type CreateBoardImageResourcePoolOptions,
} from "../boardImageResourcePool";
import { createThumbnailProvider, type ThumbnailProvider } from "../attachmentScheduler";
import type { ThumbnailSourceRequest } from "../attachmentScheduler";
import { ThumbnailCache, type ThumbnailCacheKey, type ThumbnailResource } from "../thumbnailCache";
import type { BoardCard } from "../../types";
import { resetBackend, resolveAttachmentAccessScope } from "../../../services/backend";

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
async function settle(times = 40): Promise<void> {
  for (let i = 0; i < times; i += 1) await Promise.resolve();
}
async function until(predicate: () => boolean, steps = 200): Promise<void> {
  for (let i = 0; i < steps; i += 1) {
    if (predicate()) return;
    await Promise.resolve();
  }
  throw new Error("independent RED 定时等待失败：期望的行为没有在微任务队列内出现");
}
function abortError(): DOMException { return new DOMException("图片请求已取消", "AbortError"); }

const cleanups: Array<() => void> = [];
const originalFetch = globalThis.fetch;
const originalTauri = (globalThis as Record<string, unknown>).__TAURI_INTERNALS__;
beforeEach(() => {
  resetBackend();
  delete (globalThis as Record<string, unknown>).__TAURI_INTERNALS__;
  mocks.invoke.mockReset();
  mocks.invoke.mockResolvedValue({ port: 9123, token: "phase4a1-independent-token" });
});
afterEach(() => {
  while (cleanups.length) { try { cleanups.pop()?.(); } catch { /* cleanup */ } }
  if (originalFetch === undefined) { try { delete (globalThis as Record<string, unknown>).fetch; } catch { /* noop */ } }
  else { (globalThis as Record<string, unknown>).fetch = originalFetch; }
  if (originalTauri === undefined) delete (globalThis as Record<string, unknown>).__TAURI_INTERNALS__;
  else (globalThis as Record<string, unknown>).__TAURI_INTERNALS__ = originalTauri;
  vi.restoreAllMocks();
  resetBackend();
});

// ---------------------------------------------------------------------------
// 网路线边界：只替换 fetch；真实 services/attachments.ts、services/backend.ts 照常运行。
// ---------------------------------------------------------------------------
interface NetRequest { url: string; id: string; verify: boolean; expected: string; init: RequestInit; signal: AbortSignal | null; }
type NetResult = { status: number; headers?: Record<string, string>; body?: string | Blob };
interface NetResponse { ok: boolean; status: number; statusText: string; headers: { get(name: string): string | null }; text(): Promise<string>; blob(): Promise<Blob>; json(): Promise<unknown>; }
function responseOf(result: NetResult): NetResponse {
  const h: Record<string, string> = {};
  for (const [k, v] of Object.entries(result.headers ?? {})) h[k.toLowerCase()] = v;
  const body = result.body ?? (result.status >= 200 && result.status < 300 ? "" : JSON.stringify({ detail: "独立行为拒绝" }));
  return {
    ok: result.status >= 200 && result.status < 300,
    status: result.status,
    statusText: "STATUS_" + String(result.status),
    headers: { get: (name: string) => h[String(name).toLowerCase()] ?? null },
    async text() { return typeof body === "string" ? body : ""; },
    async blob() { return body instanceof Blob ? body : new Blob([String(body)], { type: "image/png" }); },
    async json() { return JSON.parse(typeof body === "string" ? body : "{}"); },
  };
}
function pngBody(text: string): Blob { return new Blob([text], { type: "image/png" }); }
function parseContentRequest(url: string, init: RequestInit): NetRequest {
  const u = new URL(url);
  const parts = u.pathname.split("/");
  return { url, id: decodeURIComponent(parts[3] ?? ""), verify: u.searchParams.get("verify") === "1", expected: u.searchParams.get("expected") ?? "", init, signal: init.signal ?? null };
}
function useFetch(handler: (req: NetRequest) => Promise<NetResult> | NetResult): { calls: NetRequest[]; fetchMock: ReturnType<typeof vi.fn> } {
  const calls: NetRequest[] = [];
  const fetchMock = vi.fn((url: string, init: RequestInit = {}) => {
    const req = parseContentRequest(url, init);
    calls.push(req);
    return new Promise<NetResponse>((resolve, reject) => {
      const signal = init.signal;
      if (signal?.aborted) { reject(abortError()); return; }
      let done = false;
      const onAbort = () => { if (done) return; done = true; reject(abortError()); };
      signal?.addEventListener("abort", onAbort, { once: true });
      Promise.resolve(handler(req)).then((result) => {
        if (done) return;
        done = true;
        signal?.removeEventListener("abort", onAbort);
        resolve(responseOf(result));
      }, (error) => {
        if (done) return;
        done = true;
        signal?.removeEventListener("abort", onAbort);
        reject(error);
      });
    });
  });
  (globalThis as Record<string, unknown>).fetch = fetchMock;
  return { calls, fetchMock };
}
function enableTauri(): void { (globalThis as Record<string, unknown>).__TAURI_INTERNALS__ = { mocked: true }; }

// ---------------------------------------------------------------------------
// 可控 fetch/verify/scope 的真实资源池 harness（直接调用池；不模拟池内部）。
// ---------------------------------------------------------------------------
interface FetchCall { id: string; signal: AbortSignal; d: Deferred<{ blob: Blob; contentVersion: string }>; }
interface VerifyCall { id: string; expected: string; signal: AbortSignal; d: Deferred<{ unchanged: boolean; contentVersion: string }>; }
function poolHarness(overrides: Partial<CreateBoardImageResourcePoolOptions> = {}) {
  let clock = 10_000;
  const fetchCalls: FetchCall[] = [];
  const verifyCalls: VerifyCall[] = [];
  const pool: BoardImageResourcePool = createBoardImageResourcePool({
    boardId: "board_d",
    resolveAccessScope: async () => "scope:independent-base",
    fetchContent: (id, opts) => { const d = deferred<{ blob: Blob; contentVersion: string }>(); fetchCalls.push({ id, signal: opts.signal, d }); return d.promise; },
    verifyContent: (id, expected, opts) => { const d = deferred<{ unchanged: boolean; contentVersion: string }>(); verifyCalls.push({ id, expected, signal: opts.signal, d }); return d.promise; },
    now: () => clock,
    scheduleTimer: () => null,
    cancelTimer: () => undefined,
    reuseFreshMs: 300,
    handoffGraceMs: 150,
    listenWindowEvents: false,
    ...overrides,
  });
  cleanups.push(() => { try { pool.dispose(); } catch { /* noop */ } });
  return { pool, fetchCalls, verifyCalls, advance(ms: number) { clock += ms; }, now: () => clock };
}
function acquireArgs(id: string, extra: Record<string, unknown> = {}) {
  return { identity: { boardId: "board_d", attachmentId: id }, purpose: "cover" as const, priority: "visible" as const, ...extra };
}

describe("R1 事件语义（独立行为；真实池）", () => {
  it("R1 recover：仅 retryAttachment 真实移除已 block 墓碑时同步广播 recovered 一次；未知/未阻塞/再次 retry 不广播；其它附件租金与条目不受影响", async () => {
    const h = poolHarness();
    const recovered: string[] = [];
    const invalidated: Array<Record<string, unknown>> = [];
    h.pool.subscribeInvalidated((e) => invalidated.push(e as unknown as Record<string, unknown>));
    h.pool.subscribeRecovered((e) => recovered.push(e.attachmentId));

    const pa = h.pool.acquire(acquireArgs("att_a"));
    await until(() => h.fetchCalls.length === 1);
    h.fetchCalls[0].d.resolve({ blob: pngBody("AAAA"), contentVersion: "cv-a1" });
    const leaseA = await pa;
    h.pool.invalidateAttachment("att_a", { reason: "auth", block: true });
    leaseA.release();
    expect(h.pool.stats().blocked).toBe(1);
    invalidated.length = 0;

    // 另一附件成功复用：retry 不得清它、不得改 generation 或使其租约失效。
    const pb = h.pool.acquire(acquireArgs("att_b"));
    await until(() => h.fetchCalls.length === 2);
    h.fetchCalls[1].d.resolve({ blob: pngBody("BBBB"), contentVersion: "cv-b1" });
    const leaseB = await pb;
    const leaseBInvalidations: string[] = [];
    leaseB.subscribeInvalidated((reason) => leaseBInvalidations.push(reason));
    const readsBeforeRetry = h.fetchCalls.length;

    h.pool.retryAttachment("att_unknown");
    h.pool.retryAttachment("att_b");
    expect(recovered).toEqual([]);
    h.pool.retryAttachment("att_a");
    expect(recovered).toEqual(["att_a"]);
    h.pool.retryAttachment("att_a");
    expect(recovered).toEqual(["att_a"]);
    expect(h.fetchCalls.length).toBe(readsBeforeRetry);
    expect(leaseB.invalidated).toBe(false);
    expect(leaseBInvalidations).toEqual([]);
    expect(h.pool.stats().entries).toBe(1);
    expect(invalidated).toEqual([]);
    const hit = await h.pool.acquire(acquireArgs("att_b"));
    expect(hit.blob).toBe(leaseB.blob);
    expect(h.fetchCalls.length).toBe(readsBeforeRetry);
    expect(h.pool.stats().blocked).toBe(0);
    hit.release();
    leaseB.release();
    // 新 scope/旧条目仍在：att_a 现在才被允许重新读取。
    const again = h.pool.acquire(acquireArgs("att_a"));
    await until(() => h.fetchCalls.length === readsBeforeRetry + 1);
    h.fetchCalls[readsBeforeRetry].d.resolve({ blob: pngBody("A-NEW"), contentVersion: "cv-a2" });
    const leaseA2 = await again;
    expect(await leaseA2.blob.text()).toBe("A-NEW");
    leaseA2.release();
  });

  it("R1 空池/墓碑/仅脱离租约：显式附件失效仍每调用发一次 attachment 事件并保留原 reason；旧租约通知仍存在，relocated 不被改成 changed", async () => {
    const h = poolHarness();
    const seen: Array<Record<string, unknown>> = [];
    h.pool.subscribeInvalidated((e) => seen.push(e as unknown as Record<string, unknown>));
    h.pool.invalidateAttachment("att_none", { reason: "relocated" });
    expect(seen).toHaveLength(1);
    expect(seen[0]).toMatchObject({ attachmentId: "att_none", reason: "relocated", target: "attachment" });
    // 终态阻塞后的墓碑仍在时，普通 relocated 也须通知且清墓碑（block:false 统一入口）。
    h.pool.invalidateAttachment("att_tomb", { reason: "deleted", block: true });
    expect(h.pool.stats().blocked).toBe(1);
    seen.length = 0;
    h.pool.invalidateAttachment("att_tomb", { reason: "relocated" });
    expect(seen).toHaveLength(1);
    expect(seen[0]).toMatchObject({ attachmentId: "att_tomb", reason: "relocated", target: "attachment" });
    expect(h.pool.stats().blocked).toBe(0);

    // 读取成功 -> 第一次失效把条目移出缓存、租约脱离；第二次失效时池无条目/墓碑/在途，只剩旧租约。
    seen.length = 0;
    const pending = h.pool.acquire(acquireArgs("att_lease"));
    await until(() => h.fetchCalls.length === 1);
    h.fetchCalls[0].d.resolve({ blob: pngBody("OLDER-LEASE"), contentVersion: "cv-old" });
    const lease = await pending;
    const reasons: string[] = [];
    lease.subscribeInvalidated((reason) => reasons.push(reason));
    h.pool.invalidateAttachment("att_lease", { reason: "changed" });
    expect(reasons).toEqual(["changed"]);
    expect(seen).toHaveLength(1);
    expect(seen[0]).toMatchObject({ attachmentId: "att_lease", reason: "changed", target: "attachment" });
    expect(h.pool.stats().entries).toBe(0);
    // 条目已脱离，但旧租约仍有效；再显式失效也必须再发一次（不是只有 changed 状态变化才发）。
    h.pool.invalidateAttachment("att_lease", { reason: "relocated" });
    expect(seen).toHaveLength(2);
    expect(seen[1]).toMatchObject({ attachmentId: "att_lease", reason: "relocated", target: "attachment" });
    lease.release();
    h.pool.invalidateAttachment("att_lease", { reason: "changed" });
    expect(seen).toHaveLength(3);
    expect(seen[2]).toMatchObject({ attachmentId: "att_lease", target: "attachment" });
  });

  it("R4 整板与范围：已知多附件/空池都各只发一个整资源事件（attachmentId=''、target 原样），不逐附件广播", async () => {
    const h = poolHarness();
    const seen: Array<Record<string, unknown>> = [];
    h.pool.subscribeInvalidated((e) => seen.push(e as unknown as Record<string, unknown>));
    // 空池。
    h.pool.invalidateBoard("board_d");
    expect(seen).toHaveLength(1);
    expect(seen[0]).toMatchObject({ attachmentId: "", reason: "board", target: "board" });
    h.pool.invalidateAll("scope");
    expect(seen).toHaveLength(2);
    expect(seen[1]).toMatchObject({ attachmentId: "", reason: "scope", target: "scope" });

    // 两个已知附件各有成功条目/租约。
    const p1 = h.pool.acquire(acquireArgs("att_one"));
    await until(() => h.fetchCalls.length === 1);
    h.fetchCalls[0].d.resolve({ blob: pngBody("ONE"), contentVersion: "cv-one" });
    const l1 = await p1;
    const p2 = h.pool.acquire(acquireArgs("att_two"));
    await until(() => h.fetchCalls.length === 2);
    h.fetchCalls[1].d.resolve({ blob: pngBody("TWO"), contentVersion: "cv-two" });
    const l2 = await p2;
    expect(h.pool.stats().entries).toBe(2);
    seen.length = 0;
    const leaseReasons: string[] = [];
    l1.subscribeInvalidated((reason) => leaseReasons.push("l1:" + reason));
    l2.subscribeInvalidated((reason) => leaseReasons.push("l2:" + reason));
    h.pool.invalidateBoard("board_d");
    expect(seen).toHaveLength(1);
    expect(seen[0]).toMatchObject({ attachmentId: "", reason: "board", target: "board" });
    expect(leaseReasons.sort()).toEqual(["l1:board", "l2:board"]);
    expect(h.pool.stats().entries).toBe(0);
    l1.release(); l2.release();
    seen.length = 0;
    h.pool.invalidateAll("scope");
    expect(seen).toHaveLength(1);
    expect(seen[0]).toMatchObject({ attachmentId: "", reason: "scope", target: "scope" });
  });

  it("R1/R4 window 失效：空池与墓碑也通知；relocated 保持原 reason 并清阻塞，refreshed 归一为 changed（非阻塞），deleted 为 blocking", async () => {
    const h = poolHarness({ listenWindowEvents: true });
    const seen: Array<Record<string, unknown>> = [];
    h.pool.subscribeInvalidated((e) => seen.push(e as unknown as Record<string, unknown>));
    const fire = (detail: Record<string, unknown>) => window.dispatchEvent(new CustomEvent("qio:attachment-resource-invalidated", { detail }));

    // 空池窗口事件也必须发。
    fire({ attachmentId: "att_win_empty", reason: "relocated" });
    expect(seen).toHaveLength(1);
    expect(seen[0]).toMatchObject({ attachmentId: "att_win_empty", reason: "relocated", target: "attachment" });
    fire({ attachmentId: "att_win_empty", reason: "refreshed" });
    expect(seen).toHaveLength(2);
    expect(seen[1]).toMatchObject({ attachmentId: "att_win_empty", reason: "changed", target: "attachment" });

    // 墓碑：refreshed 清 blocked 后允许新读取；不自动发起网络读取。
    h.pool.invalidateAttachment("att_win_tomb", { reason: "deleted", block: true });
    expect(h.pool.stats().blocked).toBe(1);
    const before = h.fetchCalls.length;
    seen.length = 0;
    fire({ attachmentId: "att_win_tomb", reason: "refreshed" });
    expect(seen).toHaveLength(1);
    expect(seen[0]).toMatchObject({ attachmentId: "att_win_tomb", reason: "changed", target: "attachment" });
    expect(h.pool.stats().blocked).toBe(0);
    expect(h.fetchCalls.length).toBe(before);
    const retryAllowed = h.pool.acquire(acquireArgs("att_win_tomb"));
    await until(() => h.fetchCalls.length === before + 1);
    h.fetchCalls[before].d.resolve({ blob: pngBody("REFETCHED"), contentVersion: "cv-r" });
    const lr = await retryAllowed;
    lr.release();

    // 实际租约收到 relocated 原 reason，且条目失效。
    seen.length = 0;
    const p = h.pool.acquire(acquireArgs("att_win_lease"));
    await until(() => h.fetchCalls.length === before + 2);
    h.fetchCalls[before + 1].d.resolve({ blob: pngBody("REL-STUFF"), contentVersion: "cv-rel" });
    const lease = await p;
    const leaseReasons: string[] = [];
    lease.subscribeInvalidated((reason) => leaseReasons.push(reason));
    fire({ attachmentId: "att_win_lease", reason: "relocated" });
    expect(leaseReasons).toEqual(["relocated"]);
    expect(seen).toHaveLength(1);
    expect(seen[0]).toMatchObject({ attachmentId: "att_win_lease", reason: "relocated", target: "attachment" });
    // 池中还保留着上一附件的无消费者条目；这里只验证被 relocated 的条目被移出缓存，不要求整个池无条目。
    expect(h.pool.stats().entries).toBe(1);
    // 当前附件（att_win_lease）条目确实被清：用相同证据验证不再有它的可复用条目，不能只关注“全池entries”。
    // 做法：把上一附件条目移除后，att_win_lease 再次 acquire 必须重新读完整来源。
    const readsBeforeReacquire = h.fetchCalls.length;
    const reacquire = h.pool.acquire(acquireArgs("att_win_lease"));
    await until(() => h.fetchCalls.length === readsBeforeReacquire + 1);
    h.fetchCalls[readsBeforeReacquire].d.resolve({ blob: pngBody("REL-REFETCHED"), contentVersion: "cv-rel-2" });
    const reacquiredLease = await reacquire;
    expect(await reacquiredLease.blob.text()).toBe("REL-REFETCHED");
    reacquiredLease.release();
    lease.release();

    // deleted blocking。
    // 注意：前面的 relocated 证据已额外重读过一次，fetchCalls 游标必须用修订后的真实现值，而不是旧的 before 常量。
    const readsBeforeDeleted = h.fetchCalls.length;
    const pb = h.pool.acquire(acquireArgs("att_win_del"));
    await until(() => h.fetchCalls.length === readsBeforeDeleted + 1);
    expect(h.fetchCalls[readsBeforeDeleted].id).toBe("att_win_del");
    h.fetchCalls[readsBeforeDeleted].d.resolve({ blob: pngBody("DEL-STUFF"), contentVersion: "cv-del" });
    const lb = await pb;
    seen.length = 0;
    fire({ attachmentId: "att_win_del", reason: "deleted" });
    expect(seen).toHaveLength(1);
    expect(seen[0]).toMatchObject({ attachmentId: "att_win_del", reason: "deleted", target: "attachment" });
    expect(h.pool.stats().blocked).toBe(1);
    lb.release();
  });
});

// ---------------------------------------------------------------------------
// R4 默认服务/默认池：真实 resetBackend 的同步 window 事件、scope 失效与旧结果迟到。
// ---------------------------------------------------------------------------
describe("R4 qio:backend-connection-reset：真实 resetBackend + 默认监听的池", () => {
  it("R4 resetBackend 同步广播；空池从未 acquire 也发单个 scope 整资源事件；旧租约失效，旧 scope 迟到内容不写回新 scope", async () => {
    enableTauri();
    let clock = 1000;
    const pool = createBoardImageResourcePool({ boardId: "board_d", now: () => clock, reuseFreshMs: 300 });
    cleanups.push(() => pool.dispose());
    const seen: Array<Record<string, unknown>> = [];
    pool.subscribeInvalidated((e) => seen.push(e as unknown as Record<string, unknown>));

    // 1) 从未 acquire 的空池：resetBackend() 事件同步到达池，立即广播一个 scope 事件。
    const scope1 = await resolveAttachmentAccessScope();
    resetBackend();
    expect(seen).toHaveLength(1);
    expect(seen[0]).toMatchObject({ attachmentId: "", reason: "scope", target: "scope" });
    const scope2 = await resolveAttachmentAccessScope();
    expect(scope2).not.toBe(scope1);

    // 2) 首次真实读取可挂起：默认 fetchContent 经 services/attachments.ts 读网络。
    const first = deferred<NetResult>();
    const requests: NetRequest[] = [];
    const fetchMock = vi.fn((url: string, init: RequestInit = {}) => {
      const req = parseContentRequest(url, init);
      requests.push(req);
      if (requests.length === 1) return first.promise.then(responseOf);
      return Promise.resolve(responseOf({ status: 200, headers: { "X-QIO-Content-Version": "cv-new-scope", "Content-Type": "image/png" }, body: pngBody("NEW-SCOPE-BYTES") }));
    });
    (globalThis as Record<string, unknown>).fetch = fetchMock;
    seen.length = 0;
    const pOld = pool.acquire(acquireArgs("att_r4"));
    const rejectedOld = pOld.then(() => "unexpected-resolve", (err: unknown) => err);
    await until(() => requests.length === 1);
    expect(requests[0].verify).toBe(false);
    // 第一请求故意不响应 abort：模拟网络层迟到交付旧 scope 的内容。
    resetBackend();
    expect(seen).toHaveLength(1);
    expect(seen[0]).toMatchObject({ attachmentId: "", reason: "scope", target: "scope" });
    const oldErr = await rejectedOld;
    expect(oldErr).toBeInstanceOf(Error);
    expect(pool.stats().inflight).toBe(0);
    expect(pool.stats().queued).toBe(0);
    const scope3 = await resolveAttachmentAccessScope();
    expect(scope3).not.toBe(scope2);

    // 3) 新 scope 的 acquire 是全新读取，不复用旧 scope 的任何条目/在途结果。
    const pNew = pool.acquire(acquireArgs("att_r4"));
    await until(() => requests.length === 2);
    const leaseNew = await pNew;
    expect(leaseNew.contentVersion).toBe("cv-new-scope");
    expect(await leaseNew.blob.text()).toBe("NEW-SCOPE-BYTES");
    // 现在旧 scope 的响应才迟到（旧请求已取消、无 waiter）：不得写入新 scope 缓存/覆盖。
    first.resolve({ status: 200, headers: { "X-QIO-Content-Version": "cv-old-scope", "Content-Type": "image/png" }, body: pngBody("OLD-SCOPE-BYTES") });
    await settle(80);
    const again = await pool.acquire(acquireArgs("att_r4"));
    expect(again.contentVersion).toBe("cv-new-scope");
    expect(await again.blob.text()).toBe("NEW-SCOPE-BYTES");
    expect(requests.length).toBe(2);
    expect(pool.stats().entries).toBe(1);
    expect(pool.stats().bytes).toBe(pngBody("NEW-SCOPE-BYTES").size);
    expect(leaseNew.invalidated).toBe(false);
    again.release(); leaseNew.release();
    // 已持有租约遇到 reset：立即 invalidated reason=scope；之后新 acquire 换范围。
    const invalidations: string[] = [];
    leaseNew.subscribeInvalidated((r) => invalidations.push(r));
    // leaseNew 已被 release 上面：重新拿一份有效租约验证。此处改用 again 也已 release；重新读取缓存。
    const held = await pool.acquire(acquireArgs("att_r4"));
    const heldReasons: string[] = [];
    held.subscribeInvalidated((r) => heldReasons.push(r));
    seen.length = 0;
    resetBackend();
    expect(heldReasons).toEqual(["scope"]);
    expect(held.invalidated).toBe(true);
    expect(seen).toHaveLength(1);
    expect(seen[0]).toMatchObject({ attachmentId: "", reason: "scope", target: "scope" });
    expect(invalidations).toEqual([]);
    held.release();
    expect(pool.stats().entries).toBe(0);
  });

  it("R4 默认监听注册与 dispose 清理：两个 window 事件都由池监听，dispose 后不再发事件", async () => {
    enableTauri();
    const pool = createBoardImageResourcePool({ boardId: "board_d" });
    const seen: Array<Record<string, unknown>> = [];
    pool.subscribeInvalidated((e) => seen.push(e as unknown as Record<string, unknown>));
    window.dispatchEvent(new CustomEvent("qio:attachment-resource-invalidated", { detail: { attachmentId: "att_x", reason: "deleted" } }));
    expect(seen).toHaveLength(1);
    expect(seen[0]).toMatchObject({ attachmentId: "att_x", reason: "deleted", target: "attachment" });
    resetBackend();
    expect(seen).toHaveLength(2);
    expect(seen[1]).toMatchObject({ attachmentId: "", reason: "scope", target: "scope" });
    pool.dispose();
    seen.length = 0;
    resetBackend();
    window.dispatchEvent(new CustomEvent("qio:attachment-resource-invalidated", { detail: { attachmentId: "att_x", reason: "deleted" } }));
    expect(seen).toEqual([]);
  });
});

// ---------------------------------------------------------------------------
// R2 调度器真实 requestJobSource 透传 sizeLimitBytes；池按每个 waiter 判定并保留合法条目。
// ---------------------------------------------------------------------------
describe("R2 每消费者字节上限（真实调度器/真实池）", () => {
  function fileCard(id: string, attachmentId: string, size: number, extraFile: Record<string, unknown> = {}): BoardCard {
    return { id, kind: "file", content: "", meta: { name: "独立图.png", file: { name: "独立图.png", attachmentId, size, version: "v1", ...extraFile } }, x: 0, y: 0, w: 240, h: 180, checked: false, hidden: false, folded: false, bookmarked: false, deleted: false, createdAt: "2026-01-01T00:00:00.000Z", updatedAt: "2026-01-01T00:00:00.000Z", version: 1 } as BoardCard;
  }
  it("R2 scheduler 的 ThumbnailSourceRequest 必带实际上限（maxBytes 覆盖被遵守），不依赖下游猜测默认值", async () => {
    const seen: ThumbnailSourceRequest[] = [];
    const acquireSource = vi.fn(async (request: ThumbnailSourceRequest) => {
      seen.push(request);
      return new Promise<never>(() => undefined);
    });
    const provider: ThumbnailProvider = createThumbnailProvider({ boardId: "board_d", maxBytes: 1234, acquireSource });
    cleanups.push(() => provider.dispose());
    provider.getForCard({ boardId: "board_d", card: fileCard("card_s", "att_sched", 100), displayWidthCss: 100, dpr: 1, visible: true });
    await settle();
    expect(acquireSource).toHaveBeenCalledTimes(1);
    expect(seen).toHaveLength(1);
    const passed = (seen[0] as unknown as { sizeLimitBytes?: unknown }).sizeLimitBytes;
    expect(typeof passed).toBe("number");
    expect(passed).toBe(1234);
  });

  it("R2 真池：同读共享时每个消费者独立判限；超限不保留、不破坏合法消费者/合法 detail 租约；超限单独出现不驻留缓存", async () => {
    const h = poolHarness();
    const blobText = "X".repeat(50);
    // 先发超限消费者与合法 detail 消费者，同一个附件同一在途读取。
    const pOver = h.pool.acquire(acquireArgs("att_share", { purpose: "lite", sizeLimitBytes: 10 }));
    const pLegal = h.pool.acquire(acquireArgs("att_share", { purpose: "detail", sizeLimitBytes: 1000, revalidate: true }));
    await until(() => h.fetchCalls.length === 1);
    expect(h.fetchCalls[0].id).toBe("att_share");
    h.fetchCalls[0].d.resolve({ blob: pngBody(blobText), contentVersion: "cv-share" });
    await expect(pOver).rejects.toBeInstanceOf(BoardImageSizeLimitError);
    const legal = await pLegal;
    expect(legal.bytes).toBe(50);
    expect(await legal.blob.text()).toBe(blobText);
    expect(h.pool.stats().entries).toBe(1);
    expect(h.pool.stats().bytes).toBe(50);
    // 另一合法封面消费者直接命中同一条目；不再 completeRequest，也仍须尊重本人上限。
    const hitLegal = await h.pool.acquire(acquireArgs("att_share", { sizeLimitBytes: 50 }));
    expect(hitLegal.blob).toBe(legal.blob);
    expect(h.fetchCalls.length).toBe(1);
    await expect(h.pool.acquire(acquireArgs("att_share", { sizeLimitBytes: 49 }))).rejects.toBeInstanceOf(BoardImageSizeLimitError);
    expect(h.fetchCalls.length).toBe(1);
    hitLegal.release(); legal.release();

    // 全超限消费者：被拒后不得成为可复用条目/活跃字节；后续合法读取要全新 full read。
    const before = h.fetchCalls.length;
    const pOnlyOver = h.pool.acquire(acquireArgs("att_only_over", { sizeLimitBytes: 12 }));
    await until(() => h.fetchCalls.length === before + 1);
    h.fetchCalls[before].d.resolve({ blob: pngBody(blobText), contentVersion: "cv-over-only" });
    await expect(pOnlyOver).rejects.toBeInstanceOf(BoardImageSizeLimitError);
    expect(h.pool.stats().entries).toBe(1); // 仍有前一个合法条目
    expect(h.pool.stats().bytes).toBe(50);
    // 同一附件只有超限消费者时无条目；池对后续合法消费者重新读取（而不是把超限 Blob 留在缓存里）。
    // 注：不能要求另一次纯超限 acquire 在无网络下被拒——没有保留条目就必然要重新取得真实字节才可判限。
    const pLaterLegal = h.pool.acquire(acquireArgs("att_only_over", { sizeLimitBytes: 100 }));
    await until(() => h.fetchCalls.length === before + 2);
    h.fetchCalls[before + 1].d.resolve({ blob: pngBody(blobText), contentVersion: "cv-over-legal" });
    const laterLegal = await pLaterLegal;
    expect(await laterLegal.blob.text()).toBe(blobText);
    laterLegal.release();
    expect(h.pool.stats().entries).toBe(2);
  });
});

// ---------------------------------------------------------------------------
// R1 resetBoardResources：真实调度器+真实 ThumbnailCache（解码为唯一可控边界），旧代次迟到不写回。
// ---------------------------------------------------------------------------
describe("R1 resetBoardResources（真实调度器与真实缩略图缓存）", () => {
  interface DecodeCall { blob: Blob; width: number; height: number; d: Deferred<ThumbnailResource>; }
  interface Resource extends ThumbnailResource { closed: number; source: CanvasImageSource & { width: number; height: number }; }
  function resource(tag: string, size = 128): Resource {
    const r: Resource = { source: { tag, width: 160, height: 100 } as unknown as Resource["source"], width: 160, height: 100, bytes: size, closed: 0, close() { r.closed += 1; } };
    return r;
  }
  function setup() {
    const acquireCalls: Array<{ req: ThumbnailSourceRequest; d: Deferred<{ blob: Blob; contentVersion: string }>; lease: null | { blob: Blob; bytes: number; version: string; invalidated: boolean; released: number; release(): void } }> = [];
    const decodeCalls: DecodeCall[] = [];
    const cache = new ThumbnailCache();
    const provider = createThumbnailProvider({
      boardId: "board_d",
      cache,
      acquireSource: (req) => {
        const d = deferred<{ blob: Blob; contentVersion: string }>();
        const entry = { req, d, lease: null as null | { blob: Blob; bytes: number; version: string; invalidated: boolean; released: number; release(): void } };
        acquireCalls.push(entry);
        return d.promise.then(({ blob, contentVersion }) => {
          const lease = { blob, bytes: blob.size, version: contentVersion, invalidated: false, released: 0, release() { lease.released += 1; lease.invalidated = true; } };
          entry.lease = lease;
          return lease as unknown as import("../boardImageResourcePool").BoardImageLease;
        });
      },
      decodeBitmap: (blob: Blob, width: number, height: number) => { const d = deferred<ThumbnailResource>(); decodeCalls.push({ blob, width, height, d }); return d.promise; },
    });
    cleanups.push(() => { try { provider.dispose(); } catch { /* noop */ } try { cache.dispose(); } catch { /* noop */ } });
    return { provider, cache, acquireCalls, decodeCalls };
  }
  function card(id: string, attachmentId: string): BoardCard {
    return { id, kind: "file", content: "", meta: { name: "图.png", file: { name: "图.png", attachmentId, size: 50, version: "v1" } }, x: 0, y: 0, w: 220, h: 150, checked: false, hidden: false, folded: false, bookmarked: false, deleted: false, createdAt: "2026-01-01T00:00:00.000Z", updatedAt: "2026-01-01T00:00:00.000Z", version: 1 } as BoardCard;
  }
  function ask(provider: ThumbnailProvider, c: BoardCard): CanvasImageSource | null {
    return provider.getForCard({ boardId: "board_d", card: c, displayWidthCss: 120, dpr: 1, visible: true, priority: "visible" });
  }
  async function completeFirst(provider: ThumbnailProvider, cache: ThumbnailCache, setupResult: ReturnType<typeof setup>, c: BoardCard): Promise<Resource> {
    ask(provider, c);
    await until(() => setupResult.acquireCalls.length === 1);
    const leaseEntry = setupResult.acquireCalls[0];
    leaseEntry.d.resolve({ blob: pngBody("DONE-A"), contentVersion: "cv-a" });
    await until(() => setupResult.decodeCalls.length === 1);
    const r = resource("decoded-A");
    setupResult.decodeCalls[0].d.resolve(r);
    await until(() => Boolean(ask(provider, c)));
    expect(leaseEntry.lease?.released).toBe(1);
    expect(cache.stats().entries).toBe(1);
    return r;
  }

  it("R1 resetBoardResources('board')：取消 queued/inflight/decode、释放旧卡片租约并清解码缓存/阻塞/失败；新代次可重取，旧 decode/source 迟到只 close/release 一次且不写回", async () => {
    const s = setup();
    const cDone = card("card_done", "att_done");
    const rDone = await completeFirst(s.provider, s.cache, s, cDone);
    // 一个正在 decode（旧来源租约已借出，等待真实解码）。
    const cDecoding = card("card_decoding", "att_decoding");
    ask(s.provider, cDecoding);
    await until(() => s.acquireCalls.length === 2);
    s.acquireCalls[1].d.resolve({ blob: pngBody("DECODING-OLD"), contentVersion: "cv-decode-old" });
    await until(() => s.decodeCalls.length === 2);
    expect(s.acquireCalls[1].lease?.released).toBe(0);
    // 一个正在等待来源（inflight）。
    const cInflight = card("card_inflight", "att_inflight");
    ask(s.provider, cInflight);
    await until(() => s.acquireCalls.length === 3);
    const oldSignals = s.acquireCalls.map((entry) => entry.req.signal);
    expect(oldSignals.every((signal) => !signal.aborted)).toBe(true);
    // 先把 old 代的 cInflight 共用同一 job key，重复 getForCard 不应无限重排。
    ask(s.provider, cInflight);
    expect(s.acquireCalls.length).toBe(3);

    // reset 只需中止仍在途/排队的任务；已完成（甚至源读取步骤自然成功结束）的旧代次不应被补打 aborted 标记。
    // oldSignals 顺序：[0] cDone 已完成、[1] cDecoding 等待解码、[2] cInflight 等待取源。
    s.provider.resetBoardResources("board");
    expect(oldSignals[0].aborted).toBe(false);
    expect(oldSignals[1].aborted).toBe(true);
    expect(oldSignals[2].aborted).toBe(true);
    expect(oldSignals.every((signal) => signal.aborted || signal === oldSignals[0])).toBe(true);
    expect(rDone.closed).toBe(1);
    expect(s.acquireCalls[1].lease?.released).toBe(1);
    expect(s.cache.stats().entries).toBe(0);
    expect(s.provider.getStats().blocked).toBe(0);
    // reset 不自动疯狂重取：只有真正新的 getForCard 才开新代次。
    expect(s.acquireCalls.length).toBe(3);
    // 旧代次的解码/source 迟到：绝不写回新缓存，各自只 close/release 一次。
    const lateDecode = resource("late-decoded-old");
    s.decodeCalls[1].d.resolve(lateDecode);
    await settle(80);
    expect(lateDecode.closed).toBe(1);
    expect(s.acquireCalls[1].lease?.released).toBe(1);
    expect(s.cache.stats().entries).toBe(0);
    const lateLeaseResult = pngBody("LATE-OLD-SOURCE");
    s.acquireCalls[2].d.resolve({ blob: lateLeaseResult, contentVersion: "cv-late-old" });
    await settle(80);
    expect(s.acquireCalls[2].lease?.released).toBe(1);
    expect(s.acquireCalls[2].lease?.released).toBe(1);
    expect(s.cache.stats().entries).toBe(0);
    expect(s.acquireCalls.length).toBe(3);

    // 新代次：同卡可重取（没有残留失败/阻塞/旧缓存），成功后像素源是新的解码资源。
    const rNew = resource("new-decoded", 77);
    expect(ask(s.provider, cDone)).toBeNull();
    await until(() => s.acquireCalls.length === 4);
    expect(s.acquireCalls[3].req.attachmentId).toBe("att_done");
    s.acquireCalls[3].d.resolve({ blob: pngBody("NEW-DONE"), contentVersion: "cv-new" });
    await until(() => s.decodeCalls.length === 3);
    s.decodeCalls[2].d.resolve(rNew);
    await until(() => ask(s.provider, cDone) === rNew.source);
    expect(s.cache.stats().entries).toBe(1);
    expect(s.acquireCalls[3].lease?.released).toBe(1);
    expect(s.acquireCalls.length).toBe(4);
    // 旧代次迟到不覆盖新缓存。
    expect(rNew.closed).toBe(0);
  });

  it("R1 resetBoardResources 清阻塞/失败态并支持 scope 原因；setBoard(同 id) 仍 no-op 不重读", async () => {
    const s = setup();
    const c = card("card_blocked", "att_blocked");
    // 构造 blocked：让 acquireSource 拒绝一个带 403 的真实分类错误，使任务失败/阻塞。
    s.provider.invalidateAttachment("att_blocked", { blocked: true });
    expect(s.provider.getForCard({ boardId: "board_d", card: c, displayWidthCss: 120, dpr: 1, visible: true })).toBeNull();
    expect(s.provider.getStats().blocked).toBe(1);
    s.provider.clearBlockedAttachment("att_blocked");
    expect(s.provider.getStats().blocked).toBe(0);
    s.provider.resetBoardResources("scope");
    expect(s.provider.getStats().blocked).toBe(0);
    // 正常完成后 setBoard(sameId) 是 no-op：保持缓存/租约/不重读。
    const r = await completeFirst(s.provider, s.cache, s, c);
    const before = s.acquireCalls.length;
    s.provider.setBoard("board_d");
    expect(ask(s.provider, c)).toBe(r.source);
    expect(s.acquireCalls.length).toBe(before);
    expect(r.closed).toBe(0);
    expect(s.cache.stats().entries).toBe(1);
    // scope 重置同样完整清旧资源；旧的无消费者条目应 close 一次。
    s.provider.resetBoardResources("scope");
    expect(r.closed).toBe(1);
    expect(s.cache.stats().entries).toBe(0);
    expect(s.acquireCalls.length).toBe(before);
  });
});
