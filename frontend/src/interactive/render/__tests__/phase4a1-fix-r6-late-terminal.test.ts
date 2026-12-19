/**
 * Phase 4A1 最终修复轮（R6）：旧请求的迟到终态不得污染新连接/新访问范围。
 *
 * 真实模块：services/attachments.ts（fetchAttachmentImageSource / verifyAttachmentImageSource）
 * + services/backend.ts（代次 / 重置事件 / 不透明范围）+ boardImageResourcePool.ts。
 * 仅替换网络边界 fetch 与解码无关资源（本文件不涉及解码/组件）。
 *
 * 契约：
 * - 请求绑定创建时的连接代次与访问范围；连接变化 / 取消 / 超时后，迟到结果不是终态拒绝；
 * - 错误正文读取期间的取消异常不得被 .catch(() => "") 吞掉；
 * - 旧请求迟到后：新图片、缓存、租约、访问范围、连接状态都不受影响；
 * - 当前请求自身触发的 401/403 仍记录阻塞并通知，显式重试后可恢复；
 * - 资源池 beginRequest / beginVerification 不再无条件接受 scopeReset 后的终态错误。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
const mocks = vi.hoisted(() => ({ invoke: vi.fn() }));
vi.mock("@tauri-apps/api/core", () => ({ invoke: mocks.invoke }));
import {
  createBoardImageResourcePool,
  type BoardImageLease,
  type BoardImagePoolInvalidatedEvent,
  type BoardImageResourcePool,
  type CreateBoardImageResourcePoolOptions,
  type BoardImageFetchedContent,
  type BoardImageVerification,
} from "../boardImageResourcePool";
import {
  AttachmentRequestError,
  AttachmentTimeoutError,
  PreviewAbortedError,
  fetchAttachmentImageSource,
  verifyAttachmentImageSource,
} from "../../../services/attachments";
import {
  backendConnectionGeneration,
  resetBackend,
} from "../../../services/backend";

const BOARD = "board_r6";
const ATT = "att_r6";
const IDENTITY = { boardId: BOARD, attachmentId: ATT };
const RESET_EVENT = "qio:backend-connection-reset";

interface Deferred<T> {
  promise: Promise<T>;
  resolve: (value: T) => void;
  reject: (error?: unknown) => void;
}
function deferred<T>(): Deferred<T> {
  let resolve!: (value: T) => void;
  let reject!: (error?: unknown) => void;
  const promise = new Promise<T>((res, rej) => { resolve = res; reject = rej; });
  return { promise, resolve, reject };
}
async function flush(turns = 12): Promise<void> {
  for (let i = 0; i < turns; i += 1) await Promise.resolve();
  await new Promise<void>((resolve) => setTimeout(resolve, 0));
  for (let i = 0; i < turns; i += 1) await Promise.resolve();
}
async function until(check: () => boolean, label = "condition"): Promise<void> {
  for (let i = 0; i < 200; i += 1) {
    if (check()) return;
    await new Promise<void>((resolve) => setTimeout(resolve, 0));
  }
  throw new Error("等待超时：" + label);
}
function outcome<T>(p: Promise<T>): Promise<{ ok: true; value: T } | { ok: false; error: unknown }> {
  return p.then((value) => ({ ok: true as const, value }), (error: unknown) => ({ ok: false as const, error }));
}
function makeBlob(text: string): Blob {
  return new Blob([text], { type: "image/png" });
}
function abortError(message = "响应正文读取已取消"): Error {
  try { return new DOMException(message, "AbortError"); } catch { const e = new Error(message); e.name = "AbortError"; return e; }
}

type ReplySpec = {
  status: number;
  statusText?: string;
  version?: string;
  text?: string | Promise<string> | (() => Promise<string>);
  json?: unknown;
  blob?: Blob | Promise<Blob>;
};
function reply(spec: ReplySpec): Response {
  const headers = new Map<string, string>();
  headers.set("content-type", spec.blob || spec.status === 200 && spec.text === undefined ? "image/png" : "application/json");
  if (spec.version) headers.set("x-qio-content-version", spec.version);
  return {
    ok: spec.status >= 200 && spec.status < 300,
    status: spec.status,
    statusText: spec.statusText ?? "FAKE-" + spec.status,
    headers: { get: (name: string) => headers.get(String(name).toLowerCase()) ?? null },
    text(): Promise<string> {
      if (typeof spec.text === "string") return Promise.resolve(spec.text);
      if (spec.text) return Promise.resolve(typeof spec.text === "function" ? spec.text() : spec.text);
      return Promise.resolve("");
    },
    async blob(): Promise<Blob> {
      if (spec.blob) return await Promise.resolve(spec.blob);
      return makeBlob("");
    },
    async json(): Promise<unknown> {
      return spec.json;
    },
  } as unknown as Response;
}

interface FetchRecord {
  url: string;
  kind: "content" | "verify";
  id: string;
  signal: AbortSignal | undefined;
  auth: string;
}
function installFetch(handler: (record: FetchRecord, init: RequestInit) => Response | Promise<Response>) {
  const calls: FetchRecord[] = [];
  const fn = vi.fn((input: unknown, init: RequestInit = {}) => {
    const url = String(input);
    const kind: "content" | "verify" = /[?&]verify=1/.test(url) ? "verify" : "content";
    const match = /\/api\/attachments\/([^/?]+)/.exec(url);
    const headers = (init.headers ?? {}) as Record<string, string>;
    const record: FetchRecord = {
      url,
      kind,
      id: match ? decodeURIComponent(match[1]) : "",
      signal: init.signal ?? undefined,
      auth: String(headers.Authorization ?? headers.authorization ?? ""),
    };
    calls.push(record);
    return Promise.resolve(handler(record, init));
  });
  vi.stubGlobal("fetch", fn);
  return { calls, fn };
}

const cleanups: Array<() => void> = [];
const pools: BoardImageResourcePool[] = [];
function trackPool(options: Partial<CreateBoardImageResourcePoolOptions> = {}): BoardImageResourcePool {
  const pool = createBoardImageResourcePool({
    boardId: BOARD,
    reuseFreshMs: 60_000,
    handoffGraceMs: 15,
    ...options,
  });
  pools.push(pool);
  return pool;
}
function trackResets(): { count: number } {
  const state = { count: 0 };
  const listener = (): void => { state.count += 1; };
  window.addEventListener(RESET_EVENT, listener);
  cleanups.push(() => window.removeEventListener(RESET_EVENT, listener));
  return state;
}
function trackEvents(pool: BoardImageResourcePool): BoardImagePoolInvalidatedEvent[] {
  const events: BoardImagePoolInvalidatedEvent[] = [];
  const off = pool.subscribeInvalidated((event) => events.push(event));
  cleanups.push(off);
  return events;
}

beforeEach(() => {
  resetBackend(); // 每个用例从确定的当前连接代次开始
  mocks.invoke.mockReset();
  mocks.invoke.mockResolvedValue({ port: 27183, token: "qio-r6-token-not-real" });
  (globalThis as Record<string, unknown>).__TAURI_INTERNALS__ = { mocked: true };
});
afterEach(() => {
  while (cleanups.length) { try { cleanups.pop()!(); } catch { /* ignore */ } }
  while (pools.length) { try { pools.pop()!.dispose(); } catch { /* ignore */ } }
  delete (globalThis as Record<string, unknown>).__TAURI_INTERNALS__;
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

// ===========================================================================
// 1. 旧请求已拿到错误响应、正文迟到（完整读取 × 四种状态）
// ===========================================================================
describe("R6 完整读取：旧请求错误正文迟到不污染新范围", () => {
  for (const status of [401, 403, 404, 409] as const) {
    it("旧 " + status + " 的错误正文晚于新连接成功：新租约/缓存/阻塞/访问范围/连接代次都不受影响", async () => {
      const textStarted = deferred<void>();
      const oldText = deferred<string>();
      const newBlob = makeBlob("R6-NEW-IMAGE-" + status);
      const newVersion = "cv-r6-new-" + status;
      const net = installFetch((record) => {
        if (net.calls.length === 1) {
          return reply({
            status,
            text: () => { textStarted.resolve(); return oldText.promise; },
          });
        }
        expect(record.kind).toBe("content");
        return reply({ status: 200, blob: newBlob, version: newVersion });
      });
      const resets = trackResets();
      const pool = trackPool();
      const events = trackEvents(pool);

      const oldOutcome = outcome(pool.acquire({ identity: IDENTITY, purpose: "cover", priority: "visible" }));
      await textStarted.promise;
      expect(net.calls).toHaveLength(1);
      expect(net.calls[0].kind).toBe("content");
      expect(net.calls[0].auth).not.toBe("");
      expect(net.calls[0].signal?.aborted).toBe(false);
      const beforeResetGeneration = backendConnectionGeneration();

      // 其他原因（独立重连/其他请求）导致连接重置：旧请求仍在读错误正文。
      resetBackend();
      expect(resets.count).toBe(1);
      const freshGeneration = backendConnectionGeneration();
      expect(freshGeneration).not.toBe(beforeResetGeneration);

      // 新连接成功读取同一图片（真实池 + 真实访问范围派生）。
      const newLease = await pool.acquire({ identity: IDENTITY, purpose: "cover", priority: "visible" });
      expect(newLease.invalidated).toBe(false);
      expect(newLease.blob).toBe(newBlob);
      expect(newLease.contentVersion).toBe(newVersion);
      expect(net.calls).toHaveLength(2);
      expect(pool.stats()).toMatchObject({
        entries: 1, bytes: newBlob.size, activeBytes: newBlob.size, references: 1, blocked: 0,
        inflight: 0, queued: 0, verifying: 0,
      });
      expect(events).toEqual([{ attachmentId: "", reason: "scope", target: "scope" }]);

      // 旧请求迟到返回错误正文：它绑定的连接代次已失效，绝不能当成新范围的终态拒绝。
      oldText.resolve(JSON.stringify({ detail: "旧连接的终态拒绝 " + status }));
      const oldResult = await oldOutcome;
      await flush();
      expect(oldResult.ok).toBe(false);
      if (!oldResult.ok) {
        expect(oldResult.error).toBeInstanceOf(Error);
        expect((oldResult.error as { name?: string }).name).not.toBe("AttachmentRequestError");
        expect((oldResult.error as { status?: number }).status).toBeUndefined();
      }
      // 关键验收：新图片、缓存、租约、阻塞、事件、连接状态都不受影响。
      expect(newLease.invalidated).toBe(false);
      expect(newLease.blob).toBe(newBlob);
      expect(await newLease.blob.text()).toBe("R6-NEW-IMAGE-" + status);
      expect(pool.stats()).toMatchObject({
        entries: 1, bytes: newBlob.size, activeEntries: 1, activeBytes: newBlob.size, references: 1,
        blocked: 0, inflight: 0, queued: 0, verifying: 0,
      });
      expect(pool.stats().staleDiscarded).toBeGreaterThanOrEqual(1);
      expect(events).toEqual([{ attachmentId: "", reason: "scope", target: "scope" }]);
      expect(resets.count).toBe(1); // 旧请求未再次 resetBackend（401/403）
      expect(backendConnectionGeneration()).toBe(freshGeneration);
      // 新范围的新鲜缓存仍命中同一新内容（读缓存不触网）。
      const hit = await pool.acquire({ identity: IDENTITY, purpose: "cover", priority: "visible" });
      expect(hit.blob).toBe(newBlob);
      expect(hit.contentVersion).toBe(newVersion);
      expect(hit.invalidated).toBe(false);
      expect(net.calls).toHaveLength(2);
      hit.release();
      newLease.release();
      expect(pool.stats()).toMatchObject({ entries: 1, references: 0, released: 2 });
      expect(newLease.invalidated).toBe(false);
    });
  }
});

// ===========================================================================
// 2. 旧请求 verify 的错误正文迟到（四种状态）
// ===========================================================================
describe("R6 verify：旧校验错误正文迟到不污染新范围", () => {
  for (const status of [401, 403, 404, 409] as const) {
    it("旧 verify " + status + " 的错误正文晚于新连接成功：新租约/缓存/阻塞/访问范围/连接代次都不受影响", async () => {
      const verifyStarted = deferred<void>();
      const oldVerifyText = deferred<string>();
      const firstBlob = makeBlob("R6-FIRST-SCOPE-" + status);
      const newBlob = makeBlob("R6-VERIFY-NEW-" + status);
      const newVersion = "cv-r6-verify-new-" + status;
      let verifyCalls = 0;
      const net = installFetch((record) => {
        if (record.kind === "verify") {
          verifyCalls += 1;
          if (verifyCalls === 1) {
            verifyStarted.resolve();
            return reply({
              status,
              text: () => oldVerifyText.promise,
            });
          }
          // 新范围的成功校验：必须真的到达服务端，并确认仍是新内容版本。
          return reply({ status: 200, json: { ok: true, unchanged: true, content_version: newVersion } });
        }
        if (net.calls.filter((c) => c.kind === "content").length === 1) {
          return reply({ status: 200, blob: firstBlob, version: "cv-r6-first-" + status });
        }
        return reply({ status: 200, blob: newBlob, version: newVersion });
      });
      const resets = trackResets();
      const pool = trackPool({ reuseFreshMs: 0 });
      const events = trackEvents(pool);

      const firstLease = await pool.acquire({ identity: IDENTITY, purpose: "cover", priority: "visible" });
      expect(firstLease.contentVersion).toBe("cv-r6-first-" + status);
      // detail 始终 verify（reuseFreshMs=0 也确保非 detail 需校验）。
      const oldOutcome = outcome(pool.acquire({ identity: IDENTITY, purpose: "detail", priority: "interactive" }));
      await verifyStarted.promise;
      expect(net.calls.filter((c) => c.kind === "verify")).toHaveLength(1);
      const oldVerifyRecord = net.calls.find((c) => c.kind === "verify")!;
      expect(oldVerifyRecord.id).toBe(ATT);
      expect(oldVerifyRecord.auth).not.toBe("");
      const beforeResetGeneration = backendConnectionGeneration();

      resetBackend();
      expect(resets.count).toBe(1);
      const freshGeneration = backendConnectionGeneration();
      expect(freshGeneration).not.toBe(beforeResetGeneration);
      expect(firstLease.invalidated).toBe(true); // 旧范围资源按 scope 隔离

      const newLease = await pool.acquire({ identity: IDENTITY, purpose: "cover", priority: "visible" });
      expect(net.calls.filter((c) => c.kind === "content")).toHaveLength(2);
      expect(newLease.invalidated).toBe(false);
      expect(newLease.blob).toBe(newBlob);
      expect(newLease.contentVersion).toBe(newVersion);
      expect(pool.stats()).toMatchObject({
        entries: 1, bytes: newBlob.size, activeBytes: newBlob.size, references: 1, blocked: 0,
        inflight: 0, queued: 0, verifying: 0,
      });
      expect(events).toEqual([{ attachmentId: "", reason: "scope", target: "scope" }]);

      oldVerifyText.resolve(JSON.stringify({ detail: "旧 verify 终态 " + status, code: status === 409 ? "pending_approval" : undefined }));
      const oldResult = await oldOutcome;
      await flush();
      expect(oldResult.ok).toBe(false);
      if (!oldResult.ok) {
        expect(oldResult.error).toBeInstanceOf(Error);
        expect((oldResult.error as { name?: string }).name).not.toBe("AttachmentRequestError");
        expect((oldResult.error as { code?: string }).code).toBe("scope");
        expect((oldResult.error as { status?: number }).status).toBeUndefined();
      }
      expect(newLease.invalidated).toBe(false);
      expect(newLease.blob).toBe(newBlob);
      expect(await newLease.blob.text()).toBe("R6-VERIFY-NEW-" + status);
      expect(pool.stats()).toMatchObject({
        entries: 1, bytes: newBlob.size, activeEntries: 1, activeBytes: newBlob.size, references: 1,
        blocked: 0, inflight: 0, queued: 0, verifying: 0,
      });
      expect(pool.stats().staleDiscarded).toBeGreaterThanOrEqual(1);
      expect(events).toEqual([{ attachmentId: "", reason: "scope", target: "scope" }]);
      expect(resets.count).toBe(1);
      expect(backendConnectionGeneration()).toBe(freshGeneration);
      // 旧 verify 没写 blocked：新范围显式校验仍真的发 verify，并正常命中。
      const verified = await pool.acquire({ identity: IDENTITY, purpose: "detail", priority: "interactive" });
      expect(verified.invalidated).toBe(false);
      expect(verified.blob).toBe(newBlob);
      expect(verified.contentVersion).toBe(newVersion);
      const verifyRecords = net.calls.filter((c) => c.kind === "verify");
      expect(verifyRecords).toHaveLength(2);
      expect(verifyRecords[1].signal?.aborted).toBe(false);
      verified.release();
      newLease.release();
      firstLease.release();
      expect(pool.stats()).toMatchObject({ entries: 1, references: 0, released: 3 });
    });
  }
});

// ===========================================================================
// 3. 错误正文读取期间 abort（连接重置引发取消 → 取消异常不被吞掉）
// ===========================================================================
describe("R6 错误正文读取期间 abort：取消异常必须传播，不得变成终态", () => {
  for (const status of [401, 403, 404, 409] as const) {
    it("完整读取 " + status + "：正文读取中连接重置 → 旧请求迟到取消，不再次 reset、不写 blocked", async () => {
      const textStarted = deferred<void>();
      const releaseAbort = deferred<void>();
      const abortDelivered = deferred<void>();
      const newBlob = makeBlob("R6-ABORT-READ-NEW-" + status);
      const newVersion = "cv-r6-abort-read-" + status;
      const net = installFetch((record) => {
        if (net.calls.length === 1) {
          return reply({
            status,
            text: () => {
              const signal = record.signal;
              const body = new Promise<string>((_resolveText, rejectText) => {
                const cancel = () => {
                  // 模拟真实 fetch：abort 之后正文读取稍后才以 AbortError 落定（晚于新范围成功）。
                  void releaseAbort.promise.then(() => {
                    abortDelivered.resolve();
                    rejectText(abortError());
                  });
                };
                if (signal?.aborted) cancel();
                else signal?.addEventListener("abort", cancel, { once: true });
              });
              textStarted.resolve();
              return body;
            },
          });
        }
        return reply({ status: 200, blob: newBlob, version: newVersion });
      });
      const resets = trackResets();
      const pool = trackPool();
      const events = trackEvents(pool);
      const oldOutcome = outcome(pool.acquire({ identity: IDENTITY, purpose: "cover", priority: "visible" }));
      await textStarted.promise;
      expect(net.calls).toHaveLength(1);
      const oldSignal = net.calls[0].signal!;
      expect(oldSignal.aborted).toBe(false);
      const beforeGeneration = backendConnectionGeneration();

      resetBackend();
      expect(resets.count).toBe(1);
      expect(oldSignal.aborted).toBe(true); // 资源池按范围取消底层请求
      const freshGeneration = backendConnectionGeneration();
      expect(freshGeneration).not.toBe(beforeGeneration);

      const newLease = await pool.acquire({ identity: IDENTITY, purpose: "cover", priority: "visible" });
      expect(newLease.blob).toBe(newBlob);
      expect(newLease.invalidated).toBe(false);
      expect(net.calls).toHaveLength(2);

      releaseAbort.resolve();
      await abortDelivered.promise;
      const oldResult = await oldOutcome;
      await flush();
      expect(oldResult.ok).toBe(false);
      if (!oldResult.ok) {
        expect((oldResult.error as { name?: string }).name).not.toBe("AttachmentRequestError");
        expect((oldResult.error as { status?: number }).status).toBeUndefined();
      }
      expect(newLease.invalidated).toBe(false);
      expect(newLease.blob).toBe(newBlob);
      expect(pool.stats()).toMatchObject({
        entries: 1, bytes: newBlob.size, activeBytes: newBlob.size, references: 1, blocked: 0,
        inflight: 0, queued: 0, verifying: 0,
      });
      expect(events).toEqual([{ attachmentId: "", reason: "scope", target: "scope" }]);
      expect(resets.count).toBe(1);
      expect(backendConnectionGeneration()).toBe(freshGeneration);
      newLease.release();
    });

    it("verify " + status + "：校验正文读取中连接重置 → 旧校验迟到取消，不再次 reset、不写 blocked", async () => {
      const verifyStarted = deferred<void>();
      const releaseAbort = deferred<void>();
      const abortDelivered = deferred<void>();
      const firstBlob = makeBlob("R6-ABORT-VERIFY-FIRST-" + status);
      const newBlob = makeBlob("R6-ABORT-VERIFY-NEW-" + status);
      const newVersion = "cv-r6-abort-verify-" + status;
      const net = installFetch((record) => {
        if (record.kind === "verify") {
          return reply({
            status,
            text: () => {
              const signal = record.signal;
              const body = new Promise<string>((_resolveText, rejectText) => {
                const cancel = () => {
                  void releaseAbort.promise.then(() => {
                    abortDelivered.resolve();
                    rejectText(abortError());
                  });
                };
                if (signal?.aborted) cancel();
                else signal?.addEventListener("abort", cancel, { once: true });
              });
              verifyStarted.resolve();
              return body;
            },
          });
        }
        if (net.calls.filter((c) => c.kind === "content").length === 1) {
          return reply({ status: 200, blob: firstBlob, version: "cv-r6-abort-first-" + status });
        }
        return reply({ status: 200, blob: newBlob, version: newVersion });
      });
      const resets = trackResets();
      const pool = trackPool({ reuseFreshMs: 0 });
      const events = trackEvents(pool);
      const firstLease = await pool.acquire({ identity: IDENTITY, purpose: "cover", priority: "visible" });
      const oldOutcome = outcome(pool.acquire({ identity: IDENTITY, purpose: "detail", priority: "interactive" }));
      await verifyStarted.promise;
      const verifyRecord = net.calls.find((c) => c.kind === "verify")!;
      expect(verifyRecord.signal?.aborted).toBe(false);
      const beforeGeneration = backendConnectionGeneration();

      resetBackend();
      expect(resets.count).toBe(1);
      expect(verifyRecord.signal?.aborted).toBe(true);
      expect(firstLease.invalidated).toBe(true);
      const freshGeneration = backendConnectionGeneration();
      expect(freshGeneration).not.toBe(beforeGeneration);
      const newLease = await pool.acquire({ identity: IDENTITY, purpose: "cover", priority: "visible" });
      expect(newLease.blob).toBe(newBlob);
      expect(newLease.invalidated).toBe(false);

      releaseAbort.resolve();
      await abortDelivered.promise;
      const oldResult = await oldOutcome;
      await flush();
      expect(oldResult.ok).toBe(false);
      if (!oldResult.ok) {
        expect((oldResult.error as { name?: string }).name).not.toBe("AttachmentRequestError");
        expect((oldResult.error as { status?: number }).status).toBeUndefined();
      }
      expect(newLease.invalidated).toBe(false);
      expect(newLease.contentVersion).toBe(newVersion);
      expect(pool.stats()).toMatchObject({
        entries: 1, bytes: newBlob.size, activeBytes: newBlob.size, references: 1, blocked: 0,
        inflight: 0, queued: 0, verifying: 0,
      });
      expect(events).toEqual([{ attachmentId: "", reason: "scope", target: "scope" }]);
      expect(resets.count).toBe(1);
      expect(backendConnectionGeneration()).toBe(freshGeneration);
      newLease.release();
      firstLease.release();
    });
  }
});

// ===========================================================================
// 4. 调用方取消（无连接重置）：错误正文读取期间的 AbortError 不转成 401/403 拒绝或 blocked
// ===========================================================================
describe("R6 调用方取消错误正文读取：AbortError 不被吞成终态", () => {
  for (const kind of ["content", "verify"] as const) {
    for (const status of [401, 403, 404, 409] as const) {
      it(kind + " " + status + " 在错误正文读取中被调用方 abort：waiter=AbortError、零 reset/阻塞/事件、槽位归还", async () => {
        const started = deferred<void>();
        const releaseAbort = deferred<void>();
        const abortDelivered = deferred<void>();
        const firstBlob = makeBlob("R6-CANCEL-FIRST-" + kind + status);
      const net = installFetch((record) => {
          if (net.calls.length === 1) {
            expect(record.kind).toBe("content");
            return reply({ status: 200, blob: firstBlob, version: "cv-cancel-first-" + status });
          }
          return reply({
            status,
            text: () => {
              const signal = record.signal;
              const body = new Promise<string>((_resolveText, rejectText) => {
                const cancel = () => {
                  void releaseAbort.promise.then(() => {
                    abortDelivered.resolve();
                    rejectText(abortError());
                  });
                };
                if (signal?.aborted) cancel();
                else signal?.addEventListener("abort", cancel, { once: true });
              });
              started.resolve();
              return body;
            },
          });
        });
        const resets = trackResets();
        const pool = trackPool({ reuseFreshMs: 0 });
        const events = trackEvents(pool);
        const firstLease = await pool.acquire({ identity: IDENTITY, purpose: "cover", priority: "visible" });
        expect(firstLease.contentVersion).toBe("cv-cancel-first-" + status);
        const generationBefore = backendConnectionGeneration();
        const consumer = new AbortController();
        const oldOutcome = outcome(pool.acquire({
          identity: IDENTITY,
          purpose: kind === "verify" ? "detail" : "cover",
          priority: "visible",
          signal: consumer.signal,
          ...(kind === "content" ? { forceRefresh: true } : {}),
        }));
        await started.promise;
        const cancellableRecord = net.calls[net.calls.length - 1];
        expect(cancellableRecord.kind).toBe(kind);
        expect(cancellableRecord.signal?.aborted).toBe(false);

        consumer.abort();
        await until(() => cancellableRecord.signal?.aborted === true, "调用方取消后底层 signal 被中止");
        // 调用方已经拿到取消结果，不需要等迟到正文。
        const early = await oldOutcome;
        expect(early.ok).toBe(false);
        if (!early.ok) expect((early.error as { name?: string }).name).toBe("AbortError");

        releaseAbort.resolve();
        await abortDelivered.promise;
        await flush();
        expect(resets.count).toBe(0); // 没有 resetBackend
        expect(backendConnectionGeneration()).toBe(generationBefore);
        expect(events).toEqual([]); // 不广播 scope/auth 失效
        expect(pool.stats()).toMatchObject({ blocked: 0, inflight: 0, queued: 0, verifying: 0 });
        // 旧条目/租约仍属于同一有效范围；被取消的只是这次消费者请求。
        expect(firstLease.invalidated).toBe(false);
        if (kind === "verify") {
          expect(pool.stats()).toMatchObject({ entries: 1, references: 1, activeEntries: 1, activeBytes: firstBlob.size });
        } else {
          // forceRefresh 已把旧条目从可复用缓存退役（旧租约保持有效），被取消的新请求不发布任何新条目。
          expect(pool.stats()).toMatchObject({ entries: 0, references: 1, activeEntries: 1, activeBytes: firstBlob.size });
        }
        firstLease.release();
        expect(pool.stats()).toMatchObject({ entries: kind === "verify" ? 1 : 0, references: 0, activeEntries: 0, released: 1 });
      });
    }
  }

  it("直接服务调用在错误正文读取超时：AttachmentTimeoutError 向上传播且零 reset", async () => {
    vi.useFakeTimers();
    try {
      let rejectBody!: (e: unknown) => void;
      const net = installFetch((record) => reply({
        status: 401,
        text: () => new Promise<string>((_resolve, reject) => {
          rejectBody = reject;
          record.signal?.addEventListener("abort", () => reject(abortError("timeout abort")), { once: true });
        }),
      }));
      const resets = trackResets();
      const generation = backendConnectionGeneration();
      const pending = fetchAttachmentImageSource(ATT, { timeoutMs: 15 }).then(() => null, (e: unknown) => e);
      await vi.advanceTimersByTimeAsync(0);
      // 解析连接是微任务；推进 0ms 后请求已发出并进入错误正文读取。
      expect(net.calls).toHaveLength(1);
      expect(net.calls[0].signal?.aborted).toBe(false);
      await vi.advanceTimersByTimeAsync(20);
      expect(net.calls[0].signal?.aborted).toBe(true);
      const err = await pending;
      expect(typeof rejectBody).toBe("function");
      expect(err).toBeInstanceOf(AttachmentTimeoutError);
      expect(resets.count).toBe(0);
      expect(backendConnectionGeneration()).toBe(generation);
    } finally {
      vi.useRealTimers();
    }
  });
});

// ===========================================================================
// 5. 正常授权拒绝与显式重试（真实服务 + 真池）
// ===========================================================================
describe("R6 正常授权拒绝仍阻塞：当前请求自身触发 reset 的 401/403 + 显式重试恢复", () => {
  for (const status of [401, 403] as const) {
    it("完整读取 " + status + "：当前请求自身触发 reset → blocked=auth + 通知；未重试零网络；显式重试后新范围成功", async () => {
      let mode: "deny" | "allow" = "deny";
      const deniedText = JSON.stringify({ detail: "认证失效或权限不足" });
      const newBlob = makeBlob("R6-RETRY-READ-OK-" + status);
      const net = installFetch(() => {
        if (mode === "deny") return reply({ status, statusText: "DENIED", text: deniedText });
        return reply({ status: 200, blob: newBlob, version: "cv-r6-retry-read-" + status });
      });
      const resets = trackResets();
      const recovered: string[] = [];
      const pool = trackPool();
      const events = trackEvents(pool);
      const offRecovered = pool.subscribeRecovered((e) => recovered.push(e.attachmentId));
      cleanups.push(offRecovered);
      const generationBefore = backendConnectionGeneration();

      const denied = await outcome(pool.acquire({ identity: IDENTITY, purpose: "cover", priority: "visible" }));
      expect(denied.ok).toBe(false);
      if (!denied.ok) {
        expect(denied.error).toBeInstanceOf(AttachmentRequestError);
        expect(denied.error).toMatchObject({ status, name: "AttachmentRequestError" });
        expect((denied.error as Error).message).toContain("本机 API 拒绝了这次请求");
        expect((denied.error as AttachmentRequestError).connectionGeneration).toBe(generationBefore);
        expect((denied.error as AttachmentRequestError).resetGeneration).toBe(backendConnectionGeneration());
        expect(typeof (denied.error as AttachmentRequestError).accessScope).toBe("string");
        expect((denied.error as AttachmentRequestError).accessScope).not.toContain("qio-r6-token");
      }
      expect(resets.count).toBe(1); // 仅当前请求自身的一次 resetBackend
      expect(backendConnectionGeneration()).toBe(generationBefore + 1);
      expect(pool.stats()).toMatchObject({ entries: 0, blocked: 1, inflight: 0, queued: 0, verifying: 0, references: 0 });
      expect(events).toEqual([
        { attachmentId: "", reason: "scope", target: "scope" },
        { attachmentId: ATT, reason: "auth", target: "attachment" },
      ]);
      // 显式重试前：本地拒绝，不再发请求、不再广播。
      const blocked = await outcome(pool.acquire({ identity: IDENTITY, purpose: "cover", priority: "visible" }));
      expect(blocked.ok).toBe(false);
      if (!blocked.ok) expect(blocked.error).toMatchObject({ status });
      expect(net.calls).toHaveLength(1);
      expect(resets.count).toBe(1);
      expect(events).toHaveLength(2);

      mode = "allow";
      pool.retryAttachment(ATT);
      expect(recovered).toEqual([ATT]);
      expect(pool.stats().blocked).toBe(0);
      const lease = await pool.acquire({ identity: IDENTITY, purpose: "cover", priority: "visible", forceRefresh: true });
      expect(lease.invalidated).toBe(false);
      expect(lease.blob).toBe(newBlob);
      expect(lease.contentVersion).toBe("cv-r6-retry-read-" + status);
      expect(net.calls).toHaveLength(2);
      expect(net.calls[1].signal?.aborted).toBe(false);
      expect(resets.count).toBe(1);
      expect(events).toHaveLength(2);
      expect(pool.stats()).toMatchObject({ entries: 1, blocked: 0, references: 1, inflight: 0 });
      lease.release();
    });

    it("verify " + status + "：有效校验拒绝仍阻塞并失效旧租约；显式重试后新范围重新读取成功", async () => {
      let mode: "deny" | "allow" = "deny";
      const firstBlob = makeBlob("R6-RETRY-VERIFY-FIRST-" + status);
      const newBlob = makeBlob("R6-RETRY-VERIFY-OK-" + status);
      const net = installFetch((record) => {
        if (record.kind === "verify" && mode === "deny") {
          return reply({ status, statusText: "DENIED", text: JSON.stringify({ detail: "校验被拒绝" }) });
        }
        if (record.kind === "verify") {
          return reply({ status: 200, json: { ok: true, unchanged: true, content_version: "cv-r6-retry-first-" + status } });
        }
        const contentCalls = net.calls.filter((c) => c.kind === "content").length;
        if (contentCalls === 1) return reply({ status: 200, blob: firstBlob, version: "cv-r6-retry-first-" + status });
        return reply({ status: 200, blob: newBlob, version: "cv-r6-retry-ok-" + status });
      });
      const resets = trackResets();
      const recovered: string[] = [];
      const pool = trackPool({ reuseFreshMs: 0 });
      const events = trackEvents(pool);
      const offRecovered = pool.subscribeRecovered((e) => recovered.push(e.attachmentId));
      cleanups.push(offRecovered);
      const firstLease = await pool.acquire({ identity: IDENTITY, purpose: "cover", priority: "visible" });
      expect(firstLease.contentVersion).toBe("cv-r6-retry-first-" + status);
      const generationBefore = backendConnectionGeneration();

      const denied = await outcome(pool.acquire({ identity: IDENTITY, purpose: "detail", priority: "interactive" }));
      expect(denied.ok).toBe(false);
      if (!denied.ok) {
        expect(denied.error).toBeInstanceOf(AttachmentRequestError);
        expect(denied.error).toMatchObject({ status, name: "AttachmentRequestError" });
        expect((denied.error as AttachmentRequestError).resetGeneration).toBe(backendConnectionGeneration());
      }
      expect(resets.count).toBe(1);
      expect(backendConnectionGeneration()).toBe(generationBefore + 1);
      expect(firstLease.invalidated).toBe(true);
      expect(pool.stats()).toMatchObject({ entries: 0, blocked: 1, references: 0, inflight: 0, verifying: 0 });
      expect(events).toEqual([
        { attachmentId: "", reason: "scope", target: "scope" },
        { attachmentId: ATT, reason: "auth", target: "attachment" },
      ]);
      const blocked = await outcome(pool.acquire({ identity: IDENTITY, purpose: "detail", priority: "interactive" }));
      expect(blocked.ok).toBe(false);
      if (!blocked.ok) expect(blocked.error).toMatchObject({ status });
      expect(net.calls.filter((c) => c.kind === "verify")).toHaveLength(1);
      expect(resets.count).toBe(1);

      mode = "allow";
      pool.retryAttachment(ATT);
      expect(recovered).toEqual([ATT]);
      expect(pool.stats().blocked).toBe(0);
      firstLease.release();
      const newLease = await pool.acquire({ identity: IDENTITY, purpose: "cover", priority: "visible", forceRefresh: true });
      expect(newLease.invalidated).toBe(false);
      expect(newLease.blob).toBe(newBlob);
      expect(newLease.contentVersion).toBe("cv-r6-retry-ok-" + status);
      expect(net.calls.filter((c) => c.kind === "content")).toHaveLength(2);
      expect(resets.count).toBe(1);
      expect(events).toHaveLength(2);
      expect(pool.stats()).toMatchObject({ entries: 1, blocked: 0, references: 1, inflight: 0, verifying: 0 });
      newLease.release();
    });
  }
});

// ===========================================================================
// 6. 资源池边界：scopeReset 后仅接受「当前这次重置、由本请求自身触发」的终态
// ===========================================================================
describe("R6 资源池 beginRequest / beginVerification：scopeReset 后不再无条件接受终态", () => {
  function fakeEntry(blob: Blob, contentVersion: string): BoardImageFetchedContent {
    return { blob, contentVersion };
  }

  it("外部连接重置后旧 fetch 迟到终态（无自身重置标记）：新条目/租约保留、不 blocked、不再通知", async () => {
    const fetchQueue: Array<Deferred<BoardImageFetchedContent>> = [];
    const fetchSignals: AbortSignal[] = [];
    const pool = trackPool({
      handoffGraceMs: 15,
      fetchContent: (_id, opts) => {
        const d = deferred<BoardImageFetchedContent>();
        fetchQueue.push(d);
        fetchSignals.push(opts.signal);
        return d.promise;
      },
      verifyContent: async (_id, expected) => ({ unchanged: true, contentVersion: expected }),
    });
    const events = trackEvents(pool);
    const oldOutcome = outcome(pool.acquire({ identity: IDENTITY, purpose: "cover", priority: "visible" }));
    await flush();
    expect(fetchQueue).toHaveLength(1);
    const generationBefore = backendConnectionGeneration();
    resetBackend(); // 其他原因的重置（裸连接重置）：不是旧请求自身的权限拒绝
    expect(fetchSignals[0].aborted).toBe(true);
    const generationAfter = backendConnectionGeneration();
    expect(generationAfter).toBe(generationBefore + 1);

    const newPromise = pool.acquire({ identity: IDENTITY, purpose: "cover", priority: "visible" });
    await flush();
    expect(fetchQueue).toHaveLength(2);
    const newBlob = makeBlob("R6-POOL-NEW-AFTER-OTHER-RESET");
    fetchQueue[1].resolve(fakeEntry(newBlob, "cv-pool-new"));
    const newLease = await newPromise;
    expect(newLease.invalidated).toBe(false);
    // 旧请求迟到返回一个看起来像终态拒绝的普通错误（没有「本次请求自身重置」标记）。
    fetchQueue[0].reject(Object.assign(new Error("late 401 from old connection"), { status: 401, name: "AttachmentRequestError" }));
    const oldResult = await oldOutcome;
    await flush();
    expect(oldResult.ok).toBe(false);
    if (!oldResult.ok) expect((oldResult.error as { status?: number; code?: string }).status).toBeUndefined();
    expect(newLease.invalidated).toBe(false);
    expect(newLease.blob).toBe(newBlob);
    expect(pool.stats()).toMatchObject({ entries: 1, bytes: newBlob.size, references: 1, blocked: 0, inflight: 0 });
    expect(events).toEqual([{ attachmentId: "", reason: "scope", target: "scope" }]);
    expect(backendConnectionGeneration()).toBe(generationAfter);
    newLease.release();
  });

  it("外部连接重置后旧 verify 迟到终态（无自身重置标记）：新条目/租约保留、不 blocked、不再通知", async () => {
    const verifyQueue: Array<Deferred<BoardImageVerification>> = [];
    const verifySignals: AbortSignal[] = [];
    let fetchCount = 0;
    const pool = trackPool({
      reuseFreshMs: 0,
      fetchContent: async () => {
        fetchCount += 1;
        const blob = makeBlob(fetchCount === 1 ? "POOL-FIRST-ENTRY" : "POOL-NEW-ENTRY");
        return fakeEntry(blob, fetchCount === 1 ? "cv-old" : "cv-new");
      },
      verifyContent: (_id, _expected, opts) => {
        const d = deferred<BoardImageVerification>();
        verifyQueue.push(d);
        verifySignals.push(opts.signal);
        return d.promise;
      },
    });
    const events = trackEvents(pool);
    const oldLease = await pool.acquire({ identity: IDENTITY, purpose: "cover", priority: "visible" });
    expect(oldLease.contentVersion).toBe("cv-old");
    const oldVerifyOutcome = outcome(pool.acquire({ identity: IDENTITY, purpose: "detail", priority: "interactive" }));
    await flush();
    expect(verifyQueue).toHaveLength(1);
    const generationBefore = backendConnectionGeneration();
    resetBackend();
    expect(verifySignals[0].aborted).toBe(true);
    const generationAfter = backendConnectionGeneration();
    expect(generationAfter).toBe(generationBefore + 1);

    const newPromise = pool.acquire({ identity: IDENTITY, purpose: "cover", priority: "visible" });
    await flush();
    expect(fetchCount).toBe(2);
    const newLease = await newPromise;
    expect(newLease.contentVersion).toBe("cv-new");
    expect(newLease.invalidated).toBe(false);
    verifyQueue[0].reject(Object.assign(new Error("late 403 verify from old connection"), { status: 403, name: "AttachmentRequestError" }));
    const oldVerifyResult = await oldVerifyOutcome;
    await flush();
    expect(oldVerifyResult.ok).toBe(false);
    if (!oldVerifyResult.ok) expect((oldVerifyResult.error as { status?: number }).status).toBeUndefined();
    expect(newLease.invalidated).toBe(false);
    expect(newLease.contentVersion).toBe("cv-new");
    expect(await newLease.blob.text()).toBe("POOL-NEW-ENTRY");
    expect(pool.stats()).toMatchObject({ entries: 1, bytes: newLease.bytes, references: 1, blocked: 0, inflight: 0, verifying: 0 });
    expect(events).toEqual([{ attachmentId: "", reason: "scope", target: "scope" }]);
    expect(backendConnectionGeneration()).toBe(generationAfter);
    newLease.release();
    oldLease.release();
  });

  it("自身触发的拒绝若其后又发生一次连接重置：迟到错误不得阻塞最新范围（beginRequest 与 beginVerification）", async () => {
    // fetch 路径
    const fetchQueue: Array<Deferred<BoardImageFetchedContent>> = [];
    const pool = trackPool({
      fetchContent: () => { const d = deferred<BoardImageFetchedContent>(); fetchQueue.push(d); return d.promise; },
      verifyContent: async () => ({ unchanged: true }),
    });
    const events = trackEvents(pool);
    const oldFetchOutcome = outcome(pool.acquire({ identity: IDENTITY, purpose: "cover", priority: "visible" }));
    await flush();
    expect(fetchQueue).toHaveLength(1);
    const beforeSelf = backendConnectionGeneration();
    resetBackend(); // 模拟旧请求自己触发的 401 重置
    const selfResetGeneration = backendConnectionGeneration();
    resetBackend(); // 随后另一个原因又重置连接（最新范围）
    const latestGeneration = backendConnectionGeneration();
    expect(latestGeneration).toBe(selfResetGeneration + 1);
    const selfMarkedError = Object.assign(new Error("own 401 from previous reset"), {
      status: 401, name: "AttachmentRequestError",
      connectionGeneration: beforeSelf, resetGeneration: selfResetGeneration,
    });
    fetchQueue[0].reject(selfMarkedError);
    const oldFetchResult = await oldFetchOutcome;
    await flush();
    expect(oldFetchResult.ok).toBe(false);
    expect(pool.stats()).toMatchObject({ entries: 0, blocked: 0, inflight: 0 });
    expect(events).toEqual([
      { attachmentId: "", reason: "scope", target: "scope" },
      { attachmentId: "", reason: "scope", target: "scope" },
    ]);
    expect(backendConnectionGeneration()).toBe(latestGeneration);
    pool.dispose();

    // verify 路径
    const verifyQueue: Array<Deferred<BoardImageVerification>> = [];
    const pool2 = trackPool({
      reuseFreshMs: 0,
      fetchContent: async () => fakeEntry(makeBlob("POOL2-ENTRY"), "cv-pool2"),
      verifyContent: () => { const d = deferred<BoardImageVerification>(); verifyQueue.push(d); return d.promise; },
    });
    const events2 = trackEvents(pool2);
    const lease = await pool2.acquire({ identity: IDENTITY, purpose: "cover", priority: "visible" });
    const oldVerifyOutcome = outcome(pool2.acquire({ identity: IDENTITY, purpose: "detail", priority: "interactive" }));
    await flush();
    expect(verifyQueue).toHaveLength(1);
    const beforeSelf2 = backendConnectionGeneration();
    resetBackend();
    const selfResetGeneration2 = backendConnectionGeneration();
    resetBackend();
    const latestGeneration2 = backendConnectionGeneration();
    verifyQueue[0].reject(Object.assign(new Error("own 403 from previous reset"), {
      status: 403, name: "AttachmentRequestError",
      connectionGeneration: beforeSelf2, resetGeneration: selfResetGeneration2,
    }));
    const oldVerifyResult = await oldVerifyOutcome;
    await flush();
    expect(oldVerifyResult.ok).toBe(false);
    expect(lease.invalidated).toBe(true); // 已被真实 scope reset 失效
    expect(pool2.stats()).toMatchObject({ entries: 0, blocked: 0, verifying: 0, inflight: 0 });
    expect(events2).toEqual([
      { attachmentId: "", reason: "scope", target: "scope" },
      { attachmentId: "", reason: "scope", target: "scope" },
    ]);
    expect(backendConnectionGeneration()).toBe(latestGeneration2);
    lease.release();
  });
});
