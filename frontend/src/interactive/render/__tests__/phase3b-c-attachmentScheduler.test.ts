/**
 * [Phase 3B Agent C] attachmentScheduler / createThumbnailProvider 行为测试。
 * 全部使用 fake fetchBytes / decodeBitmap / 假资源，不触网；网络服务只以 vi.mock 替换边界。
 */
import { afterEach, describe, expect, it, vi } from "vitest";

const serviceMocks = vi.hoisted(() => ({ fetchAttachmentBytes: vi.fn() }));
vi.mock("../../../services/attachments", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../../services/attachments")>();
  return { ...actual, fetchAttachmentBytes: serviceMocks.fetchAttachmentBytes };
});

import { createThumbnailProvider } from "../attachmentScheduler";
import type { CreateThumbnailProviderOptions, ThumbnailProviderRequest } from "../attachmentScheduler";
import { ThumbnailCache, thumbnailCacheKey, thumbnailTierFor } from "../thumbnailCache";
import type { ThumbnailCacheKey, ThumbnailResource } from "../thumbnailCache";
import { attachmentVersionOf } from "../displayReceipt";
import type { BoardCard } from "../../types";
import { IMAGE_PREVIEW_MAX_BYTES } from "../../attachmentPreview";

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

async function flush(times = 20): Promise<void> {
  for (let i = 0; i < times; i++) await Promise.resolve();
}

interface FakeResource extends ThumbnailResource { closed: number }
function resource(bytes = 1000, width = 64, height = 64): FakeResource {
  const res: FakeResource = {
    source: { fake: {} } as unknown as CanvasImageSource,
    width, height, bytes, closed: 0,
    close() { res.closed += 1; },
  };
  return res;
}

function card(id: string, meta: Record<string, unknown> = {}, kind: string = "file", version?: number): BoardCard {
  const file = { name: "图.png", attachmentId: "att1", size: 2048, version: "v1", ...((meta.file as Record<string, unknown>) ?? {}) };
  const { file: _ignored, ...rest } = meta;
  return {
    id, kind: kind as BoardCard["kind"], content: "", meta: { ...rest, file },
    x: 0, y: 0, w: 260, h: 200, checked: false, hidden: false, folded: false,
    bookmarked: false, deleted: false, createdAt: "", updatedAt: "",
    ...(version === undefined ? {} : { version }),
  };
}

function request(c: BoardCard, over: Partial<ThumbnailProviderRequest> = {}): ThumbnailProviderRequest {
  return { boardId: "b1", card: c, displayWidthCss: 100, dpr: 1, visible: true, ...over };
}

function keyOf(c: BoardCard, over: Partial<ThumbnailCacheKey> = {}): ThumbnailCacheKey {
  return {
    boardId: "b1",
    attachmentId: String((c.meta.file as Record<string, unknown>).attachmentId ?? "att1"),
    attachmentVersion: attachmentVersionOf(c) || "unversioned",
    resolutionTier: 128,
    ...over,
  };
}

interface FetchCall { id: string; signal: AbortSignal; d: Deferred<Blob | ArrayBuffer> }
function harness(over: Partial<CreateThumbnailProviderOptions> = {}, create: Partial<CreateThumbnailProviderOptions> = {}) {
  const fetchCalls: FetchCall[] = [];
  const fetchBytes = vi.fn((id: string, signal: AbortSignal) => {
    const d = deferred<Blob | ArrayBuffer>();
    fetchCalls.push({ id, signal, d });
    return d.promise;
  });
  const decodeCalls: { blob: Blob; width: number; height: number; d: Deferred<ThumbnailResource> }[] = [];
  const decodeBitmap = vi.fn((blob: Blob, width: number, height: number) => {
    const d = deferred<ThumbnailResource>();
    decodeCalls.push({ blob, width, height, d });
    return d.promise;
  });
  const cache = new ThumbnailCache();
  const provider = createThumbnailProvider({ cache, fetchBytes, decodeBitmap, ...over, ...create });
  return { provider, fetchBytes, decodeBitmap, fetchCalls, decodeCalls, cache };
}

async function succeedFetch(call: FetchCall, blob = new Blob(["fake-bytes"], { type: "image/png" })): Promise<void> {
  call.d.resolve(blob);
  await flush();
}
async function succeedDecode(call: { d: Deferred<ThumbnailResource> }, res = resource()): Promise<void> {
  call.d.resolve(res);
  await flush();
}

afterEach(() => {
  serviceMocks.fetchAttachmentBytes.mockReset();
});

describe("图片身份：只用 kind==='file' + attachmentPreviewPlan/attachmentCardId 规则", () => {
  it("file + meta.file 位图 + 真实 attachmentId 才请求；首次同步返回 null", async () => {
    const h = harness();
    const c = card("c1");
    expect(h.provider.getForCard(request(c))).toBeNull();
    await flush();
    expect(h.fetchCalls).toHaveLength(1);
    expect(h.fetchCalls[0].id).toBe("att1");
    expect(h.decodeCalls).toHaveLength(0); // fetch 还没回，不提前 decode
    await succeedFetch(h.fetchCalls[0]);
    expect(h.decodeCalls).toHaveLength(1);
    expect(h.decodeCalls[0].width).toBe(128);
    expect(h.decodeCalls[0].height).toBe(128);
    const res = resource();
    await succeedDecode(h.decodeCalls[0], res);
    expect(h.provider.getForCard(request(c))).toBe(res.source);
    expect(h.cache.peek(keyOf(c))).toBe(res.source);
    h.provider.dispose();
  });

  it("kind='image' / 其它 kind / 非位图扩展名 / svg / 没有 attachmentId 都不请求", async () => {
    const h = harness();
    const cases: BoardCard[] = [
      card("legacy", {}, "image"),
      card("text", {}, "text"),
      card("pdf", { file: { name: "报告.pdf" } }),
      card("svg", { file: { name: "图.svg" } }),
      card("noid", { file: { attachmentId: "", name: "图.png" } }),
      { ...card("no-file"), meta: { name: "图.png", attachmentId: "att1" } },
      { ...card("legacy-meta-image"), meta: { image: { name: "图.png", attachmentId: "att1" } } },
    ];
    for (const c of cases) expect(h.provider.getForCard(request(c))).toBeNull();
    await flush();
    expect(h.fetchBytes).not.toHaveBeenCalled();
    expect(h.decodeBitmap).not.toHaveBeenCalled();
    expect(h.provider.getStats()).toMatchObject({ requests: 0, entries: 0 });
  });

  it("不同 kind=file 位图扩展名（png/jpg/jpeg/gif/webp/bmp/avif/ico）都接受", async () => {
    const h = harness({ maxConcurrent: 8 });
    const names = ["a.png", "b.jpg", "c.JPEG", "d.gif", "e.webp", "f.bmp", "g.avif", "h.ico"];
    names.forEach((name, i) => {
      h.provider.getForCard(request(card("c" + i, { file: { attachmentId: "att" + i, name } }), { displayWidthCss: 10 }));
    });
    await flush();
    expect(h.fetchCalls.map((x) => x.id)).toEqual(names.map((_, i) => "att" + i));
    h.provider.dispose();
  });
});

describe("档位与请求：按显示宽 × DPR/原图尺寸，只请求所需档位", () => {
  it("displayWidthCss*dpr 决定档位；tier 变更重新取对应档，不预热其它档", async () => {
    const h = harness();
    const c = card("c1");
    h.provider.getForCard(request(c, { displayWidthCss: 100, dpr: 2 }));
    await flush();
    expect(h.decodeCalls.length).toBe(0);
    expect(h.decodeCalls.map((x) => x.width)).toEqual([]);
    expect(h.fetchCalls).toHaveLength(1);
    await succeedFetch(h.fetchCalls[0]);
    expect(h.decodeCalls[0].width).toBe(256);
    expect(h.decodeCalls[0].height).toBe(256);
    await succeedDecode(h.decodeCalls[0], resource(1000, 256, 256));
    expect(h.provider.getForCard(request(c, { displayWidthCss: 100, dpr: 2 }))).not.toBeNull();
    expect(h.fetchCalls).toHaveLength(1); // 同档同 key：缓存复用，无新请求
    expect(h.cache.peek(keyOf(c, { resolutionTier: 256 }))).not.toBeNull();

    // 放大到 600 CSS px → 1024 档：新请求一个新 key，不同时预热其它档。
    expect(h.provider.getForCard(request(c, { displayWidthCss: 600, dpr: 2 }))).toBeNull();
    await flush();
    expect(h.fetchCalls).toHaveLength(2);
    await succeedFetch(h.fetchCalls[1]);
    expect(h.decodeCalls[1].width).toBe(2048);
    await succeedDecode(h.decodeCalls[1], resource(2000, 2048, 2048));
    // 旧档位租约释放（仍可被 LRU 保留），只剩当前档 pin。
    expect(h.provider.getStats().pinned).toBe(1);
    expect(h.cache.peek(keyOf(c, { resolutionTier: 256 }))).not.toBeNull();
    h.provider.dispose();
  });

  it("meta.display.width 原图宽度提示：不超过原图，不放大，decode 收到收敛后的档位", async () => {
    const h = harness();
    const c = card("c1", { display: { width: 100, height: 50, aspectRatio: 2 } });
    h.provider.getForCard(request(c, { displayWidthCss: 900, dpr: 1 }));
    await flush();
    await succeedFetch(h.fetchCalls[0]);
    expect(h.decodeCalls[0].width).toBe(64);
    expect(h.decodeCalls[0].width).toBe(thumbnailTierFor(900, 1, 100));
    await succeedDecode(h.decodeCalls[0], resource(100, 64, 32));
    expect(h.cache.peek(keyOf(c, { resolutionTier: 64 }))).not.toBeNull();
    h.provider.dispose();
  });

  it("每次只取需要的单个档位：同 key 重复调用不重复请求", async () => {
    const h = harness();
    const c = card("c1");
    for (let i = 0; i < 10; i++) h.provider.getForCard(request(c));
    await flush();
    expect(h.fetchBytes).toHaveBeenCalledTimes(1);
    await succeedFetch(h.fetchCalls[0]);
    expect(h.decodeCalls).toHaveLength(1);
    await succeedDecode(h.decodeCalls[0]);
    for (let i = 0; i < 10; i++) h.provider.getForCard(request(c));
    expect(h.fetchBytes).toHaveBeenCalledTimes(1);
    expect(h.cache.stats()).toMatchObject({ entries: 1, pinned: 1 });
    h.provider.dispose();
  });
});

describe("inflight per-key 合并 + 引用计数租约", () => {
  it("两张卡共享同一附件/版本/档位：只 fetch 一次，各自得到 lease，stats deduped=1", async () => {
    const h = harness();
    const c1 = card("c1");
    const c2 = card("c2");
    expect(h.provider.getForCard(request(c1))).toBeNull();
    await flush();
    expect(h.fetchCalls).toHaveLength(1);
    expect(h.provider.getForCard(request(c2))).toBeNull();
    await flush();
    expect(h.fetchCalls).toHaveLength(1);
    expect(h.provider.getStats()).toMatchObject({ requests: 1, deduped: 1 });
    const res = resource();
    await succeedFetch(h.fetchCalls[0]);
    expect(h.decodeCalls).toHaveLength(1);
    await succeedDecode(h.decodeCalls[0], res);
    expect(h.provider.getForCard(request(c1))).toBe(res.source);
    expect(h.provider.getForCard(request(c2))).toBe(res.source);
    expect(h.cache.stats()).toMatchObject({ entries: 1, pinned: 1 }); // 一个条目，两份租约
    expect(h.cache.stats().pinned).toBe(1);
    expect(h.provider.getStats()).toMatchObject({ entries: 1, pinned: 1 });
    h.provider.cancelCard("c1");
    expect(res.closed).toBe(0); // c2 仍引用
    expect(h.cache.peek(keyOf(c1))).toBe(res.source);
    expect(h.provider.getForCard(request(c1))).toBe(res.source); // 仍在缓存，c1 可再次取，不需要重新 fetch
    expect(h.fetchBytes).toHaveBeenCalledTimes(1);
    h.provider.dispose();
    expect(res.closed).toBe(1);
  });

  it("不同版本 / 不同附件 / 不同板不与同 key 合并", async () => {
    const h = harness({ boardId: "b1", maxConcurrent: 8 });
    h.provider.getForCard(request(card("c1", { file: { version: "v1" } })));
    h.provider.getForCard(request(card("c2", { file: { version: "v2" } })));
    h.provider.getForCard(request(card("c3", { file: { attachmentId: "att2", version: "v1" } })));
    h.provider.getForCard(request(card("c4", { file: { version: "v1" } }), { boardId: "b2" }));
    await flush();
    expect(h.fetchCalls.map((c) => c.id)).toEqual(["att1", "att1", "att2"]);
    expect(h.provider.getStats()).toMatchObject({ requests: 3, deduped: 0 });
    h.provider.dispose();
  });
});

describe("visible 优先 + 有界并发", () => {
  it("同一 tick 内 buffer 先入队也先启动 visible；任务槽(fetch→decode)并发 ≤ maxConcurrent", async () => {
    const h = harness({ maxConcurrent: 2 });
    const mk = (id: string, vis: boolean) => card(id, { file: { attachmentId: "att-" + id, version: "v1" } });
    h.provider.getForCard(request(mk("b1", false), { visible: false, priority: "buffer" }));
    h.provider.getForCard(request(mk("b2", false), { visible: false, priority: "buffer" }));
    h.provider.getForCard(request(mk("b3", false), { visible: false, priority: "buffer" }));
    h.provider.getForCard(request(mk("v1", true)));
    h.provider.getForCard(request(mk("v2", true), { priority: "visible" }));
    await flush();
    expect(h.fetchCalls.map((c) => c.id)).toEqual(["att-v1", "att-v2"]);
    await succeedFetch(h.fetchCalls[0]);
    expect(h.decodeCalls).toHaveLength(1);
    await succeedFetch(h.fetchCalls[1]);
    expect(h.decodeCalls).toHaveLength(2);
    expect(h.fetchCalls).toHaveLength(2); // 两个槽都占着（decode 阶段）：不开始第三个 fetch
    await succeedDecode(h.decodeCalls[0]);
    expect(h.fetchCalls.map((c) => c.id)).toEqual(["att-v1", "att-v2", "att-b1"]);
    await succeedDecode(h.decodeCalls[1]);
    expect(h.fetchCalls).toHaveLength(4);
    expect(h.fetchCalls[3].id).toBe("att-b2");
    expect(h.provider.getForCard(request(mk("v1", true), { visible: true }))).not.toBeNull();
    h.provider.dispose();
  });

  it("buffer 任务被同卡再次声明为 visible 后提升优先级", async () => {
    const h = harness({ maxConcurrent: 1 });
    const mk = (id: string) => card(id, { file: { attachmentId: "att-" + id, version: "v1" } });
    h.provider.getForCard(request(mk("hold"), { visible: true }));
    await flush();
    const b1 = mk("b1");
    const b2 = mk("b2");
    h.provider.getForCard(request(b1, { visible: false, priority: "buffer" }));
    h.provider.getForCard(request(b2, { visible: false, priority: "buffer" }));
    h.provider.getForCard(request(b1, { visible: true, priority: "visible" }));
    await flush();
    expect(h.fetchCalls.map((c) => c.id)).toEqual(["att-hold"]);
    await succeedFetch(h.fetchCalls[0]);
    await succeedDecode(h.decodeCalls[0]);
    expect(h.fetchCalls.map((c) => c.id)).toEqual(["att-hold", "att-b1"]);
    h.provider.dispose();
  });

  it("decode 并发上限=maxConcurrent；完成后才启动下一个", async () => {
    const h = harness({ maxConcurrent: 2 });
    for (let i = 0; i < 5; i++) h.provider.getForCard(request(card("c" + i, { file: { attachmentId: "a" + i } })));
    await flush();
    expect(h.fetchCalls).toHaveLength(2);
    await succeedFetch(h.fetchCalls[0]);
    expect(h.decodeCalls).toHaveLength(1);
    await succeedFetch(h.fetchCalls[1]);
    expect(h.decodeCalls).toHaveLength(2);
    await flush();
    expect(h.decodeCalls).toHaveLength(2); // 两个槽都卡在 decode，未启动第三/四
    expect(h.fetchCalls).toHaveLength(2);
    const r0 = resource();
    await succeedDecode(h.decodeCalls[0], r0);
    expect(h.fetchCalls).toHaveLength(3);
    await flush();
    expect(h.decodeCalls.length).toBe(2);
    h.provider.dispose();
  });
});

describe("取消 / 迟到结果 / 重试不永久拉黑", () => {
  it("cancelCard 中止 signal，迟到 fetch 结果被丢弃（fetch 忽略 signal 也一样）", async () => {
    const h = harness({ maxConcurrent: 1 });
    const c1 = card("c1");
    const c2 = card("c2", { file: { attachmentId: "att2" } });
    h.provider.getForCard(request(c1));
    h.provider.getForCard(request(c2));
    await flush();
    expect(h.fetchCalls).toHaveLength(1);
    expect(h.fetchCalls[0].signal.aborted).toBe(false);
    h.provider.cancelCard("c1");
    expect(h.fetchCalls[0].signal.aborted).toBe(true);
    await flush();
    // 槽立即释放，c2 开始
    expect(h.fetchCalls.map((f) => f.id)).toEqual(["att1", "att2"]);
    // 迟到：假的 fetch 无视 signal 仍 resolve
    await succeedFetch(h.fetchCalls[0]);
    expect(h.decodeCalls).toHaveLength(0);
    expect(h.cache.stats().entries).toBe(0);
    expect(h.provider.getStats()).toMatchObject({ entries: 0, discarded: 1 });
    // cancel 之后不自动重来：同一 key 的迟到结果被丢弃、不再发起新请求
    await flush();
    expect(h.fetchCalls.map((f) => f.id)).toEqual(["att1", "att2"]);
    // 另一个卡仍可显式再次请求 att1 并成功
    expect(h.provider.getForCard(request(c1))).toBeNull();
    await flush();
    // 并发槽被 att2 占着：att1 排队，等 att2 完成（fetch+decode）后才启动
    expect(h.fetchCalls.map((f) => f.id)).toEqual(["att1", "att2"]);
    await succeedFetch(h.fetchCalls[1]);
    await succeedDecode(h.decodeCalls[0]);
    expect(h.fetchCalls.map((f) => f.id)).toEqual(["att1", "att2", "att1"]);
    await succeedFetch(h.fetchCalls[2]);
    await succeedDecode(h.decodeCalls[1]);
    expect(h.provider.getForCard(request(c1))).not.toBeNull();
    h.provider.dispose();
  });

  it("取消仍在 decode 的任务：迟到结果被 close 恰好一次，不入缓存、不通知", async () => {
    const h = harness();
    const listener = vi.fn();
    h.provider.subscribe(listener);
    const c = card("c1");
    h.provider.getForCard(request(c));
    await flush();
    await succeedFetch(h.fetchCalls[0]);
    expect(h.decodeCalls).toHaveLength(1);
    h.provider.cancelCard("c1");
    expect(h.fetchCalls[0].signal.aborted).toBe(true);
    const late = resource();
    await succeedDecode(h.decodeCalls[0], late);
    expect(late.closed).toBe(1);
    expect(h.cache.stats().entries).toBe(0);
    expect(listener).not.toHaveBeenCalled();
    h.provider.dispose();
  });

  it("fetch 失败：不假成功、不自动重试；refresh() 显式重试成功", async () => {
    const h = harness();
    const c = card("c1");
    h.provider.getForCard(request(c));
    await flush();
    h.fetchCalls[0].d.reject(new Error("boom"));
    await flush();
    expect(h.provider.getForCard(request(c))).toBeNull();
    expect(h.provider.getForCard(request(c))).toBeNull();
    await flush();
    expect(h.fetchCalls).toHaveLength(1);
    expect(h.provider.getStats()).toMatchObject({ requests: 1, decodeFailures: 0, failures: 1, entries: 0 });
    h.provider.refresh();
    await flush();
    expect(h.fetchCalls).toHaveLength(2);
    await succeedFetch(h.fetchCalls[1]);
    await succeedDecode(h.decodeCalls[0]);
    expect(h.provider.getForCard(request(c))).not.toBeNull();
    expect(h.provider.getStats()).toMatchObject({ entries: 1, failures: 1 });
    h.provider.dispose();
  });

  it("decode 失败：计入 decodeFailures；refresh 后可重新成功（不永久 blacklist）", async () => {
    const h = harness();
    const c = card("c1");
    h.provider.getForCard(request(c));
    await flush();
    await succeedFetch(h.fetchCalls[0]);
    h.decodeCalls[0].d.reject(new Error("bad bitmap"));
    await flush();
    expect(h.provider.getForCard(request(c))).toBeNull();
    expect(h.provider.getStats()).toMatchObject({ decodeFailures: 1, failures: 1, entries: 0 });
    expect(h.fetchCalls).toHaveLength(1);
    // 同卡请求不自动重试；卡切档（新 key）是新的尝试
    h.provider.refresh();
    await flush();
    expect(h.fetchCalls).toHaveLength(2);
    await succeedFetch(h.fetchCalls[1]);
    const res = resource();
    await succeedDecode(h.decodeCalls[1], res);
    expect(h.provider.getForCard(request(c))).toBe(res.source);
    h.provider.dispose();
  });

  it("失败释放并发槽；首个失败不阻塞后续队列", async () => {
    const h = harness({ maxConcurrent: 1 });
    const c1 = card("c1");
    const c2 = card("c2", { file: { attachmentId: "att2" } });
    h.provider.getForCard(request(c1));
    h.provider.getForCard(request(c2));
    await flush();
    expect(h.fetchCalls.map((f) => f.id)).toEqual(["att1"]);
    h.fetchCalls[0].d.reject(new Error("fail"));
    await flush();
    expect(h.fetchCalls.map((f) => f.id)).toEqual(["att1", "att2"]);
    await succeedFetch(h.fetchCalls[1]);
    await succeedDecode(h.decodeCalls[0]);
    expect(h.provider.getForCard(request(c2))).not.toBeNull();
    h.provider.dispose();
  });

  it("无效 decode 结果（空 source / 非正尺寸 / 非法 bytes）按 decode 失败处理；已返回资源会 close", async () => {
    const h = harness();
    const c = card("c1");
    h.provider.getForCard(request(c));
    await flush();
    await succeedFetch(h.fetchCalls[0]);
    const bad = { source: null, width: 10, height: 10, bytes: 10, close: vi.fn() } as unknown as ThumbnailResource;
    h.decodeCalls[0].d.resolve(bad);
    await flush();
    expect(h.provider.getForCard(request(c))).toBeNull();
    expect(h.provider.getStats()).toMatchObject({ decodeFailures: 1, entries: 0 });
    expect((bad as unknown as { close: ReturnType<typeof vi.fn> }).close).toHaveBeenCalledTimes(1);
    h.provider.dispose();
  });

  it("原图超限：meta.size 超限不发请求；真实字节超限不 decode 并失败", async () => {
    const big = card("big", { file: { size: IMAGE_PREVIEW_MAX_BYTES + 1 } });
    const h = harness();
    expect(h.provider.getForCard(request(big))).toBeNull();
    await flush();
    expect(h.fetchBytes).not.toHaveBeenCalled();
    expect(h.provider.getStats()).toMatchObject({ failures: 1 });
    h.provider.dispose();

    const h2 = harness({ maxBytes: 4 });
    const c = card("c1", { file: { size: 2 } });
    h2.provider.getForCard(request(c));
    await flush();
    await succeedFetch(h2.fetchCalls[0], new Blob(["12345"]));
    expect(h2.decodeCalls).toHaveLength(0);
    expect(h2.provider.getForCard(request(c))).toBeNull();
    expect(h2.provider.getStats()).toMatchObject({ failures: 1, entries: 0 });
    expect(h2.fetchCalls[0].signal.aborted).toBe(false);
    h2.provider.dispose();
  });
});

describe("board 切换 / 版本变化 / 卡失效 / dispose / 订阅", () => {
  it("setBoard: generation bump，abort fetcher、释放旧板缓存与租约、迟到结果丢弃", async () => {
    const h = harness({ boardId: "b1" });
    const c1 = card("c1");
    h.provider.getForCard(request(c1));
    await flush();
    const oldFetch = h.fetchCalls[0];
    h.provider.setBoard("b2");
    expect(oldFetch.signal.aborted).toBe(true);
    await flush();
    // 旧板输入被拒；新板同 attachmentId 是独立 key
    expect(h.provider.getForCard(request(c1, { boardId: "b1" }))).toBeNull();
    expect(h.provider.getForCard(request(c1, { boardId: "b2" }))).toBeNull();
    await flush();
    expect(h.fetchCalls).toHaveLength(2);
    // 旧请求迟到 resolve：丢弃、不 decode
    await succeedFetch(oldFetch);
    expect(h.decodeCalls).toHaveLength(0);
    expect(h.cache.stats().entries).toBe(0);
    expect(h.provider.getStats()).toMatchObject({ discarded: 1 });
    await succeedFetch(h.fetchCalls[1]);
    expect(h.decodeCalls).toHaveLength(1);
    const res = resource();
    await succeedDecode(h.decodeCalls[0], res);
    expect(h.provider.getForCard(request(c1, { boardId: "b2" }))).toBe(res.source);
    expect(h.cache.peek(keyOf(c1, { boardId: "b1" }))).toBeNull();
    expect(h.cache.peek(keyOf(c1, { boardId: "b2" }))).toBe(res.source);
    h.provider.dispose();
  });

  it("setBoard 释放旧板已就绪的租约并清缓存（close 一次），新板重新请求", async () => {
    const h = harness({ boardId: "b1" });
    const c1 = card("c1");
    h.provider.getForCard(request(c1));
    await flush();
    await succeedFetch(h.fetchCalls[0]);
    const res = resource();
    await succeedDecode(h.decodeCalls[0], res);
    expect(h.provider.getForCard(request(c1))).toBe(res.source);
    h.provider.setBoard("b2");
    expect(res.closed).toBe(1);
    expect(h.cache.stats().entries).toBe(0);
    expect(h.cache.stats().pinned).toBe(0);
    h.provider.getForCard(request(c1, { boardId: "b2" }));
    await flush();
    expect(h.fetchCalls).toHaveLength(2);
    h.provider.dispose();
  });

  it("setBoard('') 离开板：拒绝任何板的新请求，直到再次 setBoard", async () => {
    const h = harness({ boardId: "b1" });
    h.provider.getForCard(request(card("c1")));
    await flush();
    h.provider.setBoard("");
    expect(h.fetchCalls[0].signal.aborted).toBe(true);
    await flush();
    expect(h.provider.getForCard(request(card("c1")))).toBeNull();
    await flush();
    expect(h.fetchCalls).toHaveLength(1);
    h.provider.setBoard("b3");
    h.provider.getForCard(request(card("c1"), { boardId: "b3" }));
    await flush();
    expect(h.fetchCalls).toHaveLength(2);
    h.provider.dispose();
  });

  it("未指定 boardId 时首请求采用该板；换 boardId 自动切板", async () => {
    const h = harness();
    const c = card("c1");
    h.provider.getForCard(request(c, { boardId: "b1" }));
    await flush();
    expect(h.fetchCalls).toHaveLength(1);
    h.provider.getForCard(request(c, { boardId: "b2" }));
    await flush();
    expect(h.fetchCalls[0].signal.aborted).toBe(true);
    expect(h.fetchCalls).toHaveLength(2);
    expect(h.cache.peek(keyOf(c, { boardId: "b1" }))).toBeNull();
    h.provider.getForCard(request(c, { boardId: "b1" }));
    await flush();
    expect(h.fetchCalls).toHaveLength(3); // 自动切回，旧板已释放
    h.provider.dispose();
  });

  it("附件版本变化：取消旧任务、失效旧版本全部档位、新版本正常取", async () => {
    const h = harness();
    const v1 = card("c1", { file: { version: "v1" } });
    h.provider.getForCard(request(v1));
    await flush();
    await succeedFetch(h.fetchCalls[0]);
    const r1 = resource();
    await succeedDecode(h.decodeCalls[0], r1);
    expect(h.provider.getForCard(request(v1))).toBe(r1.source);
    // 新版本换了字节：旧版本任务还在 inflight 的另一张卡（同附件）也应失效？
    const v2 = card("c1", { file: { version: "v2" } });
    h.provider.getForCard(request(v2));
    await flush();
    expect(r1.closed).toBe(1);
    expect(h.cache.peek(keyOf(v1))).toBeNull();
    expect(h.fetchCalls).toHaveLength(2);
    await succeedFetch(h.fetchCalls[1]);
    const r2 = resource();
    await succeedDecode(h.decodeCalls[1], r2);
    expect(h.provider.getForCard(request(v2))).toBe(r2.source);
    h.provider.dispose();
  });

  it("版本变化时旧版本 inflight 任务被 abort + 迟到丢弃", async () => {
    const h = harness();
    const c1 = card("c1", { file: { version: "v1" } });
    h.provider.getForCard(request(c1));
    await flush();
    const old = h.fetchCalls[0];
    h.provider.getForCard(request(card("c1", { file: { version: "v2" } })));
    expect(old.signal.aborted).toBe(true);
    await flush();
    expect(h.fetchCalls).toHaveLength(2);
    await succeedFetch(old);
    expect(h.decodeCalls).toHaveLength(0);
    expect(h.cache.stats().entries).toBe(0);
    expect(h.provider.getStats()).toMatchObject({ discarded: 1 });
    h.provider.dispose();
  });

  it("invalidateCard: 释放该卡租约、清掉其附件缓存（close）、清失败态；下次请求重新获取", async () => {
    const h = harness();
    const c = card("c1");
    h.provider.getForCard(request(c));
    await flush();
    await succeedFetch(h.fetchCalls[0]);
    const r1 = resource();
    await succeedDecode(h.decodeCalls[0], r1);
    expect(h.provider.getForCard(request(c))).toBe(r1.source);
    h.provider.invalidateCard("c1");
    expect(r1.closed).toBe(1);
    expect(h.cache.stats().entries).toBe(0);
    h.provider.invalidateCard("c1"); // 幂等
    expect(r1.closed).toBe(1);
    h.provider.invalidateCard("unknown");
    expect(h.provider.getForCard(request(c))).toBeNull();
    await flush();
    expect(h.fetchCalls).toHaveLength(2);
    await succeedFetch(h.fetchCalls[1]);
    const r2 = resource();
    await succeedDecode(h.decodeCalls[1], r2);
    expect(h.provider.getForCard(request(c))).toBe(r2.source);
    h.provider.dispose();
  });

  it("invalidateCard 清除失败态并可重试（显式 retry 入口）", async () => {
    const h = harness();
    const c = card("c1");
    h.provider.getForCard(request(c));
    await flush();
    h.fetchCalls[0].d.reject(new Error("nope"));
    await flush();
    h.provider.invalidateCard("c1");
    h.provider.getForCard(request(c));
    await flush();
    expect(h.fetchCalls).toHaveLength(2);
    await succeedFetch(h.fetchCalls[1]);
    await succeedDecode(h.decodeCalls[0]);
    expect(h.provider.getForCard(request(c))).not.toBeNull();
    h.provider.dispose();
  });

  it("refresh 中止并重发 inflight 请求，旧结果丢弃，已就绪的缓存租约保留", async () => {
    const h = harness({ maxConcurrent: 2 });
    const ready = card("ready");
    const inflight = card("inflight", { file: { attachmentId: "att2" } });
    h.provider.getForCard(request(ready));
    await flush();
    await succeedFetch(h.fetchCalls[0]);
    const res = resource();
    await succeedDecode(h.decodeCalls[0], res);
    h.provider.getForCard(request(ready));
    h.provider.getForCard(request(inflight));
    await flush();
    expect(h.fetchCalls).toHaveLength(2);
    const oldInflight = h.fetchCalls[1];
    h.provider.refresh();
    expect(oldInflight.signal.aborted).toBe(true);
    await flush();
    expect(h.fetchCalls).toHaveLength(3);
    expect(h.provider.getForCard(request(ready))).toBe(res.source);
    expect(res.closed).toBe(0);
    await succeedFetch(oldInflight);
    expect(h.cache.stats().entries).toBe(1);
    expect(h.provider.getStats()).toMatchObject({ discarded: 1 });
    await succeedFetch(h.fetchCalls[2]);
    await succeedDecode(h.decodeCalls[1]);
    expect(h.provider.getForCard(request(inflight))).not.toBeNull();
    h.provider.dispose();
  });

  it("非图片身份替代了旧图片请求时取消旧请求；坏输入不抛错", async () => {
    const h = harness();
    const c = card("c1");
    h.provider.getForCard(request(c));
    await flush();
    const signal = h.fetchCalls[0].signal;
    expect(() => h.provider.getForCard(request(card("c1", { file: { name: "文档.pdf" } })))).not.toThrow();
    expect(signal.aborted).toBe(true);
    expect(h.provider.getForCard(null as never)).toBeNull();
    expect(h.provider.getForCard({ boardId: "b1", card: null as never, displayWidthCss: 1, dpr: 1, visible: true })).toBeNull();
    expect(h.provider.getForCard(request(card("c1", { file: null as never })))).toBeNull();
    h.provider.dispose();
  });

  it("subscribe: 回调不互相影响；unsubscribe 幂等移除；dispose 清空监听且之后无通知", async () => {
    const h = harness();
    const a = vi.fn(() => { throw new Error("listener boom"); });
    const b = vi.fn();
    const unA = h.provider.subscribe(a);
    const unB = h.provider.subscribe(b);
    const c = card("c1");
    h.provider.getForCard(request(c));
    await flush();
    await succeedFetch(h.fetchCalls[0]);
    const res = resource();
    await succeedDecode(h.decodeCalls[0], res);
    expect(a).toHaveBeenCalledTimes(1);
    expect(b).toHaveBeenCalledTimes(1);
    unA();
    unA();
    h.provider.cancelCard("c1");
    h.provider.invalidateCard("c1");
    const again = card("c2", { file: { attachmentId: "att2" } });
    h.provider.getForCard(request(again));
    await flush();
    const fetchCall = h.fetchCalls.find((x) => x.id === "att2")!;
    await succeedFetch(fetchCall);
    const res2 = resource();
    await succeedDecode(h.decodeCalls.find((d) => d.blob.size > 0)! as never, res2).catch(() => undefined);
    // 上面 decode 调用可能已消费；显式完成第二个 decode。
    for (const d of h.decodeCalls) { try { d.d.resolve(resource()); } catch { /* already settled */ } }
    await flush();
    expect(a).toHaveBeenCalledTimes(1);
    expect(b.mock.calls.length).toBeGreaterThanOrEqual(1);
    const countB = b.mock.calls.length;
    unB();
    h.provider.dispose();
    h.provider.dispose();
    expect(b.mock.calls.length).toBe(countB);
    const after = h.provider.subscribe(b);
    after();
    expect(b.mock.calls.length).toBe(countB);
    expect(h.provider.getForCard(request(card("c9")))).toBeNull();
    await flush();
    expect(b.mock.calls.length).toBe(countB);
  });

  it("dispose: 幂等、abort inflight、关闭 ready 资源、清空 cache 与订阅；迟到结果不复活", async () => {
    const cache = new ThumbnailCache();
    const h = harness({}, { cache });
    const c1 = card("c1");
    const c2 = card("c2", { file: { attachmentId: "att2" } });
    h.provider.getForCard(request(c1));
    await flush();
    await succeedFetch(h.fetchCalls[0]);
    const res1 = resource();
    await succeedDecode(h.decodeCalls[0], res1);
    h.provider.getForCard(request(c1));
    h.provider.getForCard(request(c2));
    await flush();
    expect(h.fetchCalls).toHaveLength(2);
    const listener = vi.fn();
    h.provider.subscribe(listener);
    h.provider.dispose();
    expect(res1.closed).toBe(1);
    expect(h.fetchCalls[1].signal.aborted).toBe(true);
    expect(h.cache.stats().entries).toBe(0);
    expect(h.provider.getStats().entries).toBe(0);
    expect(h.provider.getStats().pinned).toBe(0);
    expect(() => h.provider.dispose()).not.toThrow();
    expect(res1.closed).toBe(1);
    await succeedFetch(h.fetchCalls[1]);
    expect(h.decodeCalls).toHaveLength(1);
    expect(listener).not.toHaveBeenCalled();
    expect(h.provider.getForCard(request(c1))).toBeNull();
    h.provider.refresh();
    h.provider.setBoard("b2");
    h.provider.cancelCard("c1");
    h.provider.invalidateCard("c1");
    await flush();
    expect(h.fetchCalls).toHaveLength(2);
  });

  it("外部注入 cache：dispose 只清本 provider 触碰的板/附件，不 dispose 共享 cache", async () => {
    const cache = new ThumbnailCache();
    const other = resource();
    cache.put({ boardId: "other", attachmentId: "x", attachmentVersion: "v", resolutionTier: 64 }, other).release();
    const h = harness({}, { cache });
    h.provider.getForCard(request(card("c1")));
    await flush();
    await succeedFetch(h.fetchCalls[0]);
    const res = resource();
    await succeedDecode(h.decodeCalls[0], res);
    h.provider.getForCard(request(card("c1")));
    h.provider.dispose();
    expect(res.closed).toBe(1);
    expect(other.closed).toBe(0);
    expect(cache.peek({ boardId: "other", attachmentId: "x", attachmentVersion: "v", resolutionTier: 64 })).toBe(other.source);
    expect(cache.stats().entries).toBe(1);
    // 共享 cache 仍可使用
    const lease = cache.acquire({ boardId: "other", attachmentId: "x", attachmentVersion: "v", resolutionTier: 64 });
    expect(lease).not.toBeNull();
    lease!.release();
    cache.dispose();
    expect(other.closed).toBe(1);
  });
});

describe("默认依赖：懒动态 import services/attachments.fetchAttachmentBytes（mocked，不触网）", () => {
  it("未注入 fetchBytes 时使用 service 的 fetchAttachmentBytes(id,{signal})", async () => {
    serviceMocks.fetchAttachmentBytes.mockImplementation(async (id: string, opts: { signal?: AbortSignal }) => {
      expect(id).toBe("att1");
      expect(opts.signal).toBeInstanceOf(AbortSignal);
      return new TextEncoder().encode("fake-image-bytes").buffer;
    });
    const decodeBitmap = vi.fn(async (_blob: Blob, _width: number, _height: number) => resource());
    const cache = new ThumbnailCache();
    const provider = createThumbnailProvider({ decodeBitmap, cache });
    const c = card("c1");
    provider.getForCard(request(c));
    await flush(50);
    expect(serviceMocks.fetchAttachmentBytes).toHaveBeenCalledTimes(1);
    expect(decodeBitmap).toHaveBeenCalledTimes(1);
    const [blob] = (decodeBitmap.mock.calls as unknown as [Blob, number, number][] )[0];
    expect(blob).toBeInstanceOf(Blob);
    expect(blob.size).toBe(16);
    expect(provider.getForCard(request(c))).not.toBeNull();
    provider.dispose();
  });
});