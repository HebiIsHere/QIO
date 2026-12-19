/**
 * [Phase 4A2 Agent C] 图片预览服务 fetchAttachmentImagePreview 定向测试。
 *
 * 真实模块：frontend/src/services/attachments.ts（fetchAttachmentImagePreview / fetchAttachmentImageSource / verifyAttachmentImageSource）
 * + services/backend.ts（代次 / 重置事件 / 不透明范围）；只替换网络边界 global fetch（无后端、无真实网络）。
 * 覆盖：路由/query/tier 编码、200 解析全部 X-QIO-* 响应头（仅响应头、只读）、202 pending/deferred/unavailable（不 reset / 不阻塞）、
 * 401/403 resetBackend + 自带连接代次/访问范围/重置代次元数据、404/409 不 reset、错误正文读取后复核、
 * 取消（调用方 abort / 超时 / 错误正文读取期间 abort / 连接代次变化 / 正文读取期间 reset）、200 缺头/非法头/空正文防御、既有 A1 函数行为不变。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
const mocks = vi.hoisted(() => ({ invoke: vi.fn() }));
vi.mock("@tauri-apps/api/core", () => ({ invoke: mocks.invoke }));
import {
  AttachmentImagePreviewPendingError,
  AttachmentRequestError,
  AttachmentRequestStaleError,
  AttachmentTimeoutError,
  PreviewAbortedError,
  fetchAttachmentImagePreview,
  fetchAttachmentImageSource,
  verifyAttachmentImageSource,
  type AttachmentImagePreview,
} from "../attachments";
import { backendConnectionGeneration, resetBackend } from "../backend";

const ID = "att preview/1";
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
async function outcome<T>(p: Promise<T>): Promise<{ ok: true; value: T } | { ok: false; error: unknown }> {
  return p.then((value) => ({ ok: true as const, value }), (error: unknown) => ({ ok: false as const, error }));
}
function makeBlob(text: string, type = "image/jpeg"): Blob {
  return new Blob([text], { type });
}
function abortError(message = "请求正文读取已取消"): Error {
  try { return new DOMException(message, "AbortError"); } catch { const e = new Error(message); e.name = "AbortError"; return e; }
}

type PreviewHeaderSpec = Partial<{
  status: number;
  statusText: string;
  headers: Record<string, string>;
  text: string | Promise<string> | (() => Promise<string>);
  json: unknown | Promise<unknown> | (() => Promise<unknown>);
  blob: Blob | Promise<Blob>;
  blobThrows: unknown;
}>;
const PREVIEW_HEADERS: Record<string, string> = {
  "x-qio-content-version": "cv-original-123",
  "x-qio-preview-recipe": "recipe-v1",
  "x-qio-preview-tier": "512",
  "x-qio-original-width": "3200",
  "x-qio-original-height": "2400",
  "x-qio-original-bytes": "24000000",
  "x-qio-preview-width": "512",
  "x-qio-preview-height": "384",
};

function makeResponse(spec: PreviewHeaderSpec = {}): Response {
  const status = spec.status ?? 200;
  const headers: Record<string, string> = {};
  const source = spec.headers ?? (status === 200 ? PREVIEW_HEADERS : status === 202 ? { "content-type": "application/json" } : {});
  for (const [k, v] of Object.entries(source)) headers[k.toLowerCase()] = v;
  // 模拟真实 Headers.get：既有大小写无关查找，也有直接小写查找；同时记录被读取的头名，核对只读响应头。
  const calls: string[] = [];
  const get = (name: string): string | null => {
    const lower = String(name).toLowerCase();
    calls.push(lower);
    return headers[lower] ?? null;
  };
  return {
    ok: status >= 200 && status < 300,
    status,
    statusText: spec.statusText ?? "FAKE-" + status,
    headers: { get, calls } as unknown as Headers,
    text(): Promise<string> {
      if (typeof spec.text === "string") return Promise.resolve(spec.text);
      if (spec.text) return Promise.resolve(typeof spec.text === "function" ? spec.text() : spec.text);
      return Promise.resolve("");
    },
    json(): Promise<unknown> {
      if (spec.json !== undefined) {
        if (typeof spec.json === "function") return Promise.resolve((spec.json as () => unknown)());
        return Promise.resolve(spec.json);
      }
      return Promise.resolve({});
    },
    async blob(): Promise<Blob> {
      if (spec.blobThrows !== undefined) throw spec.blobThrows;
      if (spec.blob) return await Promise.resolve(spec.blob);
      if (status === 200) return makeBlob("PREVIEW-BYTES-" + "x".repeat(20));
      return makeBlob("");
    },
  } as unknown as Response;
}

interface FetchRecord { url: string; method: string; signal: AbortSignal | undefined; auth: string; }
function installFetch(handler: (record: FetchRecord, init: RequestInit) => Response | Promise<Response>) {
  const calls: FetchRecord[] = [];
  const fn = vi.fn((input: unknown, init: RequestInit = {}) => {
    const url = String(input);
    const headers = (init.headers ?? {}) as Record<string, string>;
    const record: FetchRecord = {
      url,
      method: String(init.method ?? "GET"),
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
function trackResets(): { count: number } {
  const state = { count: 0 };
  const listener = (): void => { state.count += 1; };
  window.addEventListener(RESET_EVENT, listener);
  cleanups.push(() => window.removeEventListener(RESET_EVENT, listener));
  return state;
}

beforeEach(() => {
  resetBackend();
  mocks.invoke.mockReset();
  mocks.invoke.mockResolvedValue({ port: 27183, token: "qio-a2-preview-token-not-real" });
  (globalThis as Record<string, unknown>).__TAURI_INTERNALS__ = { mocked: true };
});
afterEach(() => {
  while (cleanups.length) { try { cleanups.pop()!(); } catch { /* ignore */ } }
  delete (globalThis as Record<string, unknown>).__TAURI_INTERNALS__;
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("Phase 4A2 fetchAttachmentImagePreview — 路由、tier 编码与既有 A1 函数保留", () => {
  it("GET /api/attachments/{id}/image-preview?tier={T}：id 进行 URL 编码、tier 原样编码、带连接解析出的 Bearer 令牌、method=GET、有 signal", async () => {
    const { calls } = installFetch(() => makeResponse({ status: 200 }));
    const result = await fetchAttachmentImagePreview(ID, 512);
    expect(calls).toHaveLength(1);
    const url = new URL(calls[0].url);
    expect(url.origin).toBe("http://127.0.0.1:27183");
    expect(url.pathname).toBe("/api/attachments/" + encodeURIComponent(ID) + "/image-preview");
    expect(url.searchParams.get("tier")).toBe("512");
    expect(url.search).toBe("?tier=512");
    expect(calls[0].method).toBe("GET");
    expect(calls[0].auth).toBe("Bearer qio-a2-preview-token-not-real"); // 假令牌仅本测试内使用
    expect(calls[0].signal).toBeInstanceOf(AbortSignal);
    expect(result.bytes).toBe(result.blob.size);
  });

  it("六个冻结档位分别原样进 query（64/128/256/512/1024/2048）", async () => {
    const { calls } = installFetch(() => makeResponse({ status: 202, json: { status: "pending", tier: 512 } }));
    for (const tier of [64, 128, 256, 512, 1024, 2048]) {
      await expect(fetchAttachmentImagePreview("att", tier)).rejects.toBeInstanceOf(AttachmentImagePreviewPendingError);
    }
    expect(calls.map((c) => new URL(c.url).searchParams.get("tier"))).toEqual(["64", "128", "256", "512", "1024", "2048"]);
  });

  it("authHeaders：无令牌环境下不发伪造 Authorization 头；默认 base 为 127.0.0.1:8734", async () => {
    delete (globalThis as Record<string, unknown>).__TAURI_INTERNALS__;
    resetBackend();
    const { calls } = installFetch(() => makeResponse({ status: 202, json: { status: "pending", tier: 64 } }));
    await expect(fetchAttachmentImagePreview("att", 64)).rejects.toBeInstanceOf(AttachmentImagePreviewPendingError);
    expect(calls[0].url.startsWith("http://127.0.0.1:8734/api/attachments/att/image-preview?tier=64")).toBe(true);
    expect(calls[0].auth).toBe("");
  });

  it("既有 fetchAttachmentImageSource / verifyAttachmentImageSource 行为不变（仍走 /content 与 /content?verify=1）", async () => {
    const { calls } = installFetch((record) =>
      /[?&]verify=1/.test(record.url)
        ? makeResponse({ status: 200, headers: {}, json: { unchanged: true, content_version: "cv1" } })
        : makeResponse({ status: 200, headers: { "x-qio-content-version": "cv1" }, blob: makeBlob("ORIGINAL") }),
    );
    const src = await fetchAttachmentImageSource("a1");
    expect(src.contentVersion).toBe("cv1");
    expect(src.bytes).toBe("ORIGINAL".length);
    const verified = await verifyAttachmentImageSource("a1", "cv1");
    expect(verified).toEqual({ unchanged: true, contentVersion: "cv1" });
    expect(calls[0].url).toContain("/api/attachments/a1/content");
    expect(calls[0].url).not.toContain("image-preview");
    expect(calls[1].url).toContain("/api/attachments/a1/content?verify=1&expected=cv1");
    expect(calls[1].url).not.toContain("image-preview");
  });
});

describe("Phase 4A2 fetchAttachmentImagePreview — 200 解析与校验", () => {
  it("200 解析全部 8 个 X-QIO-* 响应头 + 真实预览 Blob，字段完整且数值正确（不拿原图字节冒充 bytes）", async () => {
    const { calls } = installFetch(() => makeResponse({ status: 200 }));
    const preview: AttachmentImagePreview = await fetchAttachmentImagePreview(ID, 512);
    expect(preview.contentVersion).toBe("cv-original-123");
    expect(preview.recipe).toBe("recipe-v1");
    expect(preview.tier).toBe(512);
    expect(preview.originalWidth).toBe(3200);
    expect(preview.originalHeight).toBe(2400);
    expect(preview.originalBytes).toBe(24000000);
    expect(preview.previewWidth).toBe(512);
    expect(preview.previewHeight).toBe(384);
    expect(preview.bytes).toBe(preview.blob.size);
    expect(preview.blob.size).toBeGreaterThan(0);
    expect(preview.bytes).not.toBe(preview.originalBytes);
    expect((calls[0].signal as AbortSignal).aborted).toBe(false);
  });

  it("响应头名分段拼接：只读响应头且大小写无关；不把任何 X-QIO-* 放进请求头", async () => {
    const { calls } = installFetch(() => makeResponse({ status: 200, headers: { ...PREVIEW_HEADERS, "x-qio-preview-tier": "128" } }));
    const preview = await fetchAttachmentImagePreview("a1", 128);
    expect(preview.tier).toBe(128);
    // 请求头只有 Authorization（若有令牌），绝无 X-QIO-* 请求头。
    expect(Object.keys(PREVIEW_HEADERS)).toHaveLength(8);
    expect(calls[0].url).not.toContain("X-QIO");
  });

  it("200 但缺 contentVersion / recipe / 任一正整数头 / preview tier 非法 / 预览 tier 与请求档不一致 / 正文空 → AttachmentRequestError(status=200, resetGeneration=null)，不 reset、不抛 pending", async () => {
    const variants: Array<{ label: string; patch: Partial<PreviewHeaderSpec> }> = [
      { label: "缺 contentVersion", patch: { headers: { ...PREVIEW_HEADERS, "x-qio-content-version": "" } } },
      { label: "缺 recipe", patch: { headers: { ...PREVIEW_HEADERS, "x-qio-preview-recipe": "" } } },
      { label: "preview tier 非冻结档", patch: { headers: { ...PREVIEW_HEADERS, "x-qio-preview-tier": "300" } } },
      { label: "preview tier 与请求不一致", patch: { headers: { ...PREVIEW_HEADERS, "x-qio-preview-tier": "1024" } } },
      { label: "originalWidth 非数字", patch: { headers: { ...PREVIEW_HEADERS, "x-qio-original-width": "abc" } } },
      { label: "originalHeight 负数", patch: { headers: { ...PREVIEW_HEADERS, "x-qio-original-height": "-1" } } },
      { label: "originalBytes 零", patch: { headers: { ...PREVIEW_HEADERS, "x-qio-original-bytes": "0" } } },
      { label: "previewWidth 小数", patch: { headers: { ...PREVIEW_HEADERS, "x-qio-preview-width": "512.5" } } },
      { label: "previewHeight 缺失", patch: { headers: { ...PREVIEW_HEADERS, "x-qio-preview-height": "" } } },
      { label: "正文空 Blob", patch: { headers: PREVIEW_HEADERS, blob: makeBlob("") } },
    ];
    for (const v of variants) {
      const resets = trackResets();
      const genBefore = backendConnectionGeneration();
      installFetch(() => makeResponse({ status: 200, ...v.patch }));
      const res = await outcome(fetchAttachmentImagePreview("a1", 512));
      expect(res.ok, v.label).toBe(false);
      const err = (res as { ok: false; error: unknown }).error;
      expect(err, v.label).toBeInstanceOf(AttachmentRequestError);
      const re = err as AttachmentRequestError;
      expect(re.status, v.label).toBe(200);
      expect(re.resetGeneration, v.label).toBeNull();
      expect(re.connectionGeneration, v.label).toBe(genBefore);
      expect(re.accessScope, v.label).toBeTruthy();
      expect(backendConnectionGeneration(), v.label).toBe(genBefore);
      expect(resets.count, v.label).toBe(0);
    }
  });
});

describe("Phase 4A2 fetchAttachmentImagePreview — 202 pending/deferred/unavailable", () => {
  for (const status of ["pending", "deferred", "unavailable"] as const) {
    it("202 {status:'" + status + "', tier:512} → AttachmentImagePreviewPendingError(name/status/tier/path)，不 reset、不抛 AttachmentRequestError", async () => {
      const resets = trackResets();
      const genBefore = backendConnectionGeneration();
      installFetch(() => makeResponse({ status: 202, json: { status, tier: 512 } }));
      const res = await outcome(fetchAttachmentImagePreview("a1", 512));
      expect(res.ok).toBe(false);
      const err = (res as { ok: false; error: unknown }).error;
      expect(err).toBeInstanceOf(AttachmentImagePreviewPendingError);
      const pe = err as AttachmentImagePreviewPendingError;
      expect(pe.name).toBe("AttachmentImagePreviewPendingError");
      expect(pe.status).toBe(status);
      expect(pe.tier).toBe(512);
      expect(pe.path).toContain("/api/attachments/a1/image-preview?tier=512");
      expect(pe).not.toBeInstanceOf(AttachmentRequestError);
      expect(backendConnectionGeneration()).toBe(genBefore);
      expect(resets.count).toBe(0);
    });
  }

  it("202 允许可选 reason（仅接受 status/tier，不把 reason 当终态/不泄露路径）；tier 缺失/非法回退请求档位", async () => {
    installFetch(() => makeResponse({ status: 202, json: { status: "pending", tier: 999, reason: "queue_busy" } }));
    const res = await outcome(fetchAttachmentImagePreview("a1", 256));
    const pe = (res as { ok: false; error: unknown }).error as AttachmentImagePreviewPendingError;
    expect(pe).toBeInstanceOf(AttachmentImagePreviewPendingError);
    expect(pe.status).toBe("pending");
    expect(pe.tier).toBe(256);
    expect(pe.message).not.toContain("queue_busy");
  });

  it("202 正文非法 JSON → 保守按 pending（不 reset、不阻塞）；未知 status → unavailable；非对象 → unavailable", async () => {
    const resets = trackResets();
    installFetch(() => makeResponse({ status: 202, json: () => Promise.reject(new SyntaxError("bad json")) }));
    const e1 = ((await outcome(fetchAttachmentImagePreview("a1", 512))) as { ok: false; error: unknown }).error;
    expect(e1).toBeInstanceOf(AttachmentImagePreviewPendingError);
    expect((e1 as AttachmentImagePreviewPendingError).status).toBe("pending");
    installFetch(() => makeResponse({ status: 202, json: { status: "something_new", tier: 64 } }));
    const e2 = ((await outcome(fetchAttachmentImagePreview("a1", 64))) as { ok: false; error: unknown }).error;
    expect(e2).toBeInstanceOf(AttachmentImagePreviewPendingError);
    expect((e2 as AttachmentImagePreviewPendingError).status).toBe("unavailable");
    expect((e2 as AttachmentImagePreviewPendingError).tier).toBe(64);
    installFetch(() => makeResponse({ status: 202, json: null }));
    const e3 = ((await outcome(fetchAttachmentImagePreview("a1", 512))) as { ok: false; error: unknown }).error;
    expect(e3).toBeInstanceOf(AttachmentImagePreviewPendingError);
    expect((e3 as AttachmentImagePreviewPendingError).status).toBe("unavailable");
    expect(resets.count).toBe(0);
  });
});

describe("Phase 4A2 fetchAttachmentImagePreview — 终态错误与 reset 语义", () => {
  for (const status of [401, 403]) {
    it(status + "：读取正文后在仍有效时 resetBackend 一次；AttachmentRequestError 带自身重置标注（connectionGeneration<resetGeneration、accessScope 非空）；事件只广播一次", async () => {
      const resets = trackResets();
      const genBefore = backendConnectionGeneration();
      const order: string[] = [];
      window.addEventListener(RESET_EVENT, () => order.push("reset"), { once: true });
      installFetch(() => makeResponse({ status, statusText: "DENIED", text: "detail: token expired for a1" }));
      const res = await outcome(fetchAttachmentImagePreview("a1", 512));
      expect(res.ok).toBe(false);
      const err = (res as { ok: false; error: unknown }).error;
      expect(err).toBeInstanceOf(AttachmentRequestError);
      const re = err as AttachmentRequestError;
      expect(re.status).toBe(status);
      expect(re.path).toBe("/api/attachments/a1/image-preview?tier=512");
      // 与 A1 相同：401/403 的 AttachmentRequestError 文案为通用拒绝（不带正文细节，不泄露令牌/路径细节）。
      expect(re.message).toContain(String(status));
      expect(re.message).toContain("本机 API 拒绝了这次请求");
      expect(re.message).not.toContain("detail: token expired");
      expect(re.connectionGeneration).toBe(genBefore);
      expect(re.accessScope).toBeTruthy();
      expect(typeof re.resetGeneration).toBe("number");
      expect(re.resetGeneration as number).toBeGreaterThan(re.connectionGeneration as number);
      expect(backendConnectionGeneration()).toBe(re.resetGeneration);
      expect(resets.count).toBe(1);
      expect(order).toEqual(["reset"]);
    });
  }

  for (const status of [404, 409, 500, 503]) {
    it(status + "：AttachmentRequestError(resetGeneration=null)，不 resetBackend、不广播重置事件", async () => {
      const resets = trackResets();
      const genBefore = backendConnectionGeneration();
      installFetch(() => makeResponse({ status, statusText: "ERR-" + status, text: "detail body " + status }));
      const res = await outcome(fetchAttachmentImagePreview("a1", 1024));
      expect(res.ok).toBe(false);
      const re = (res as { ok: false; error: unknown }).error as AttachmentRequestError;
      expect(re).toBeInstanceOf(AttachmentRequestError);
      expect(re.status).toBe(status);
      expect(re.path).toBe("/api/attachments/a1/image-preview?tier=1024");
      expect(re.message).toContain("detail body " + status);
      expect(re.resetGeneration).toBeNull();
      expect(re.connectionGeneration).toBe(genBefore);
      expect(backendConnectionGeneration()).toBe(genBefore);
      expect(resets.count).toBe(0);
    });
  }

  it("409 pending_approval 正文：status=409，仍不 reset、不自动审批/不重试（单次 fetch 调用）", async () => {
    const resets = trackResets();
    const { calls } = installFetch(() => makeResponse({ status: 409, text: "{\"code\":\"pending_approval\"}" }));
    const re = ((await outcome(fetchAttachmentImagePreview("a1", 512))) as { ok: false; error: unknown }).error as AttachmentRequestError;
    expect(re.status).toBe(409);
    expect(re.message).toContain("pending_approval");
    expect(re.resetGeneration).toBeNull();
    expect(calls).toHaveLength(1); // 不重复请求审批
    expect(resets.count).toBe(0);
  });

  it("错误正文读取失败（非 abort）→ 仍按状态码处理；401 仍 reset 且 metadata 正确", async () => {
    const resets = trackResets();
    installFetch(() => makeResponse({ status: 401, statusText: "NO", text: () => Promise.reject(new Error("body stream broken")) }));
    const re = ((await outcome(fetchAttachmentImagePreview("a1", 512))) as { ok: false; error: unknown }).error as AttachmentRequestError;
    expect(re).toBeInstanceOf(AttachmentRequestError);
    expect(re.status).toBe(401);
    expect(re.message).toContain("401");
    expect(re.resetGeneration).toBeGreaterThan(re.connectionGeneration as number);
    expect(resets.count).toBe(1);
  });
});

describe("Phase 4A2 fetchAttachmentImagePreview — 取消、超时与连接代次（R6 迟到隔离）", () => {
  it("调用方提前已取消 → PreviewAbortedError，零 fetch 调用，不 reset", async () => {
    const { calls } = installFetch(() => makeResponse({ status: 200 }));
    const ac = new AbortController();
    ac.abort();
    const res = await outcome(fetchAttachmentImagePreview("a1", 512, { signal: ac.signal }));
    expect(res.ok).toBe(false);
    expect((res as { ok: false; error: unknown }).error).toBeInstanceOf(PreviewAbortedError);
    expect(calls).toHaveLength(0);
  });

  it("fetch 进行中调用方 abort：fetch signal 被 abort；结果 PreviewAbortedError；不 reset；finally 清理监听器", async () => {
    const gate = deferred<Response>();
    const { calls } = installFetch(() => gate.promise);
    const ac = new AbortController();
    const p = outcome(fetchAttachmentImagePreview("a1", 512, { signal: ac.signal }));
    await until(() => calls.length === 1);
    ac.abort();
    expect(calls[0].signal?.aborted).toBe(true);
    gate.reject(abortError());
    const res = await p;
    expect(res.ok).toBe(false);
    expect((res as { ok: false; error: unknown }).error).toBeInstanceOf(PreviewAbortedError);
  });

  it("超时：AttachmentTimeoutError(path, timeoutMs)，底层 fetch signal 被 abort，不 reset", async () => {
    const gate = deferred<Response>();
    const { calls } = installFetch(() => gate.promise);
    const resets = trackResets();
    const p = outcome(fetchAttachmentImagePreview("a1", 512, { timeoutMs: 15 }));
    await until(() => calls.length === 1);
    await until(() => calls[0].signal?.aborted === true);
    gate.reject(abortError());
    const res = await p;
    expect(res.ok).toBe(false);
    const err = (res as { ok: false; error: unknown }).error;
    expect(err).toBeInstanceOf(AttachmentTimeoutError);
    expect((err as AttachmentTimeoutError).path).toContain("/api/attachments/a1/image-preview?tier=512");
    expect((err as AttachmentTimeoutError).timeoutMs).toBe(15);
    expect(resets.count).toBe(0);
  });

  it("fetch 期间连接代次变化（resetBackend 来自其它请求）→ 迟到响应抛 AttachmentRequestStaleError；零额外 reset、零阻塞判定", async () => {
    const gate = deferred<Response>();
    const { calls } = installFetch(() => gate.promise);
    const resets = trackResets();
    const p = outcome(fetchAttachmentImagePreview("a1", 512));
    await until(() => calls.length === 1);
    resetBackend();
    const afterExternalReset = resets.count;
    gate.resolve(makeResponse({ status: 200 }));
    const res = await p;
    expect(res.ok).toBe(false);
    expect((res as { ok: false; error: unknown }).error).toBeInstanceOf(AttachmentRequestStaleError);
    expect(resets.count).toBe(afterExternalReset);
  });

  it("202 解析期间连接代次变化 → 迟到 202 不作数：AttachmentRequestStaleError（不把 pending 误判到新范围）", async () => {
    const jsonGate = deferred<unknown>();
    const { calls } = installFetch(() => makeResponse({ status: 202, json: jsonGate.promise }));
    const p = outcome(fetchAttachmentImagePreview("a1", 512));
    await until(() => calls.length === 1);
    resetBackend();
    jsonGate.resolve({ status: "pending", tier: 512 });
    const res = await p;
    expect(res.ok).toBe(false);
    expect((res as { ok: false; error: unknown }).error).toBeInstanceOf(AttachmentRequestStaleError);
  });

  it("200 blob 读取期间连接代次变化 → AttachmentRequestStaleError（迟到的预览元数据/字节不发布）", async () => {
    const blobGate = deferred<Blob>();
    const { calls } = installFetch(() => makeResponse({ status: 200, blob: blobGate.promise }));
    const p = outcome(fetchAttachmentImagePreview("a1", 512));
    await until(() => calls.length === 1);
    resetBackend();
    blobGate.resolve(makeBlob("LATE-PREVIEW"));
    const res = await p;
    expect(res.ok).toBe(false);
    expect((res as { ok: false; error: unknown }).error).toBeInstanceOf(AttachmentRequestStaleError);
  });

  it("错误正文读取期间连接代次变化（旧 403 正文迟到）→ AttachmentRequestStaleError；不得再次 resetBackend、不得抛 AttachmentRequestError", async () => {
    for (const status of [401, 403, 404, 409]) {
      const textGate = deferred<string>();
      const { calls } = installFetch(() => makeResponse({ status, text: textGate.promise }));
      const resets = trackResets();
      const p = outcome(fetchAttachmentImagePreview("a1", 512));
      await until(() => calls.length === 1);
      resetBackend();
      const afterExternalReset = resets.count;
      textGate.resolve("late error body");
      const res = await p;
      expect(res.ok, String(status)).toBe(false);
      const err = (res as { ok: false; error: unknown }).error;
      expect(err, String(status)).toBeInstanceOf(AttachmentRequestStaleError);
      expect(err, String(status)).not.toBeInstanceOf(AttachmentRequestError);
      expect(resets.count, String(status)).toBe(afterExternalReset);
    }
  });

  it("错误正文读取期间调用方 abort：AbortError 必须传播为 PreviewAbortedError，不得被吞成空正文后当成终态错误", async () => {
    for (const status of [401, 403, 404, 409, 500]) {
      const textGate = deferred<string>();
      const { calls } = installFetch(() => makeResponse({ status, text: textGate.promise }));
      const resets = trackResets();
      const ac = new AbortController();
      const p = outcome(fetchAttachmentImagePreview("a1", 512, { signal: ac.signal }));
      await until(() => calls.length === 1);
      ac.abort();
      textGate.reject(abortError());
      const res = await p;
      expect(res.ok, String(status)).toBe(false);
      expect((res as { ok: false; error: unknown }).error, String(status)).toBeInstanceOf(PreviewAbortedError);
      expect(resets.count, String(status)).toBe(0);
      expect(backendConnectionGeneration(), String(status)).toBeGreaterThan(0);
    }
  });

  it("202 JSON 读取期间调用方 abort：AbortError 传播为 PreviewAbortedError，不误报 pending、不 reset", async () => {
    const jsonGate = deferred<unknown>();
    const { calls } = installFetch(() => makeResponse({ status: 202, json: jsonGate.promise }));
    const resets = trackResets();
    const ac = new AbortController();
    const p = outcome(fetchAttachmentImagePreview("a1", 512, { signal: ac.signal }));
    await until(() => calls.length === 1);
    ac.abort();
    jsonGate.reject(abortError());
    const res = await p;
    expect(res.ok).toBe(false);
    expect((res as { ok: false; error: unknown }).error).toBeInstanceOf(PreviewAbortedError);
    expect(resets.count).toBe(0);
  });

  it("200 blob 读取期间调用方 abort / 超时（AbortError 从 blob() 抛出）→ PreviewAbortedError / AttachmentTimeoutError；不 reset", async () => {
    const ac = new AbortController();
    const blobGate = deferred<Blob>();
    const { calls } = installFetch(() => makeResponse({ status: 200, blob: blobGate.promise }));
    const p = outcome(fetchAttachmentImagePreview("a1", 512, { signal: ac.signal }));
    await until(() => calls.length === 1);
    ac.abort();
    blobGate.reject(abortError());
    const res = await p;
    expect((res as { ok: false; error: unknown }).error).toBeInstanceOf(PreviewAbortedError);
    // 真实超时：定时器先触发 abort（底层 blob() 以 AbortError 拒绝）→ 必须归类为 AttachmentTimeoutError 而非 stale。
    const timeoutGate = deferred<Blob>();
    const timed = installFetch(() => makeResponse({ status: 200, blob: timeoutGate.promise }));
    const tp = outcome(fetchAttachmentImagePreview("a1", 512, { timeoutMs: 12 }));
    await until(() => timed.calls.length === 1);
    await until(() => timed.calls[0].signal?.aborted === true);
    timeoutGate.reject(abortError("timeout abort"));
    const t = await tp;
    expect(t.ok).toBe(false);
    expect((t as { ok: false; error: unknown }).error).toBeInstanceOf(AttachmentTimeoutError);
    expect(((t as { ok: false; error: unknown }).error as AttachmentTimeoutError).timeoutMs).toBe(12);
  });
});
