/**
 * [Phase 4A1 Agent B] 图片共享生命周期（组件层）：池化租约 + 自有 Object URL 的每一条清理路径、
 * 失效 / 重试 / 尺寸上限 / 比例回写 / 无额外保存 / 旧无池路径。
 *
 * 真实组件 + 真实 interactive/attachmentPreview.ts 状态机；Fake Pool 按冻结契约形状可控地
 * resolve / reject / invalidate 租约。网络与 Tauri 边界 mock，无真实网络。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount, type VueWrapper } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { nextTick } from "vue";

const mocks = vi.hoisted(() => ({
  invoke: vi.fn(async () => undefined),
  fetchAttachmentContent: vi.fn(),
  fetchAttachmentPreview: vi.fn(),
  fetchAttachmentBytes: vi.fn(),
  openAttachment: vi.fn(),
  downloadAttachment: vi.fn(),
}));

vi.mock("@tauri-apps/api/core", () => ({ invoke: mocks.invoke }));
vi.mock("../../../services/attachments", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../../services/attachments")>();
  return {
    ...actual,
    fetchAttachmentContent: mocks.fetchAttachmentContent,
    fetchAttachmentPreview: mocks.fetchAttachmentPreview,
    fetchAttachmentBytes: mocks.fetchAttachmentBytes,
    openAttachment: mocks.openAttachment,
    downloadAttachment: mocks.downloadAttachment,
  };
});

import BoardCard from "../BoardCard.vue";
import CardAttachmentPreview from "../CardAttachmentPreview.vue";
import CardInlinePreview from "../CardInlinePreview.vue";
import { IMAGE_PREVIEW_MAX_BYTES, PREVIEW_IMAGE_INVALIDATED_MESSAGE } from "../../../interactive/attachmentPreview";
import { useInteractiveStore } from "../../../stores/interactive";
import { emptyState, setSelection } from "../../../interactive/board";
import type { BoardCard as BoardCardModel } from "../../../interactive/types";

type Lease = {
  identity: { boardId: string; attachmentId: string };
  blob: Blob;
  bytes: number;
  contentVersion: string;
  invalidated: boolean;
  release: ReturnType<typeof vi.fn>;
  subscribeInvalidated: ReturnType<typeof vi.fn>;
  _subs: Set<(reason: string) => void>;
  _released: boolean;
};

function fakePool(boardId = "board_1") {
  const leases: Lease[] = [];
  const blobs = new Map<string, Blob>();
  const acquireCalls: Array<Record<string, any>> = [];
  let onceImpl: ((options: Record<string, any>) => Promise<Lease>) | null = null;
  let persistentImpl: ((options: Record<string, any>) => Promise<Lease>) | null = null;
  let createBlob: ((attachmentId: string) => Blob) | null = null;

  function blobFor(attachmentId: string): Blob {
    let blob = blobs.get(attachmentId);
    if (!blob) {
      blob = createBlob ? createBlob(attachmentId) : new Blob(["SHARED:" + attachmentId], { type: "image/png" });
      blobs.set(attachmentId, blob);
    }
    return blob;
  }
  function makeLease(options: Record<string, any>, overrides: Partial<Lease> = {}): Lease {
    const attachmentId = String(options.identity.attachmentId);
    const blob = overrides.blob ?? blobFor(attachmentId);
    const subs = new Set<(reason: string) => void>();
    const lease: Lease = {
      identity: { boardId: String(options.identity.boardId ?? boardId), attachmentId },
      blob,
      bytes: blob.size,
      contentVersion: "cv-" + attachmentId,
      invalidated: false,
      _subs: subs,
      _released: false,
      release: vi.fn(),
      subscribeInvalidated: vi.fn(),
      ...overrides,
    };
    // 与真实池一致的租约语义：release 幂等且清订阅；已失效的租约订阅时立刻回调；失效通知清订阅。
    lease.release.mockImplementation(() => {
      lease._released = true;
      lease.invalidated = true;
      subs.clear();
    });
    lease.subscribeInvalidated.mockImplementation((cb: (reason: string) => void) => {
      if (lease.invalidated) {
        try {
          cb("revoked");
        } catch {
          /* 忽略回调异常 */
        }
        return () => undefined;
      }
      subs.add(cb);
      return () => {
        subs.delete(cb);
      };
    });
    leases.push(lease);
    return lease;
  }
  const acquire = vi.fn((options: Record<string, any>) => {
    acquireCalls.push(options);
    const once = onceImpl;
    onceImpl = null;
    if (once) return once(options);
    if (persistentImpl) return persistentImpl(options);
    return Promise.resolve(makeLease(options));
  });
  return {
    boardId,
    acquire,
    invalidateAttachment: vi.fn(),
    invalidateBoard: vi.fn(),
    invalidateAll: vi.fn(),
    retryAttachment: vi.fn(),
    trim: vi.fn(),
    stats: vi.fn(() => ({})),
    subscribeInvalidated: vi.fn(() => () => undefined),
    dispose: vi.fn(),
    leases,
    acquireCalls,
    makeLease,
    blobFor,
    once(impl: (options: Record<string, any>) => Promise<Lease>) {
      onceImpl = impl;
    },
    setAcquireImpl(impl: ((options: Record<string, any>) => Promise<Lease>) | null) {
      persistentImpl = impl;
    },
    setBlobFactory(factory: (attachmentId: string) => Blob) {
      createBlob = factory;
      blobs.clear();
    },
    invalidate(attachmentId: string, reason = "deleted") {
      for (const lease of leases) {
        if (lease.identity.attachmentId !== attachmentId || lease.invalidated) continue;
        lease.invalidated = true;
        const callbacks = [...lease._subs];
        lease._subs.clear();
        for (const cb of callbacks) cb(reason);
      }
    },
    leasesFor(attachmentId: string) {
      return leases.filter((lease) => lease.identity.attachmentId === attachmentId);
    },
  };
}
type FakePool = ReturnType<typeof fakePool>;

let created: string[];
let revoked: string[];
let createdBlobs: Blob[];
let createUrlImpl: ((blob: Blob) => string) | null;

function installUrlSpies(): void {
  created = [];
  revoked = [];
  createdBlobs = [];
  createUrlImpl = null;
  Object.defineProperty(URL, "createObjectURL", {
    configurable: true,
    value: vi.fn((blob: Blob) => {
      if (createUrlImpl) return createUrlImpl(blob);
      const url = "blob:qio-life-" + (created.length + 1);
      created.push(url);
      createdBlobs.push(blob);
      return url;
    }),
  });
  Object.defineProperty(URL, "revokeObjectURL", {
    configurable: true,
    value: vi.fn((url: string) => {
      revoked.push(url);
    }),
  });
}

function imageMeta(attachmentId = "att_img", name = "示意图.png", size = 2048, extra: Record<string, unknown> = {}) {
  return { name, file: { name, attachmentId, size, ...extra } };
}
function imageEnvelope(width = 800, height = 600) {
  return { status: "ready", kind: "image", reason: "", version: "v1", data: { kind: "image", width, height, bytes: 66560 } };
}
const STAMP = "2026-10-15T00:00:00.000Z";
function imageCardModel(patch: Partial<BoardCardModel> = {}): BoardCardModel {
  return {
    id: "card_img",
    kind: "file",
    content: "",
    meta: imageMeta(),
    x: 0, y: 0, w: 320, h: 260,
    checked: false, hidden: false, folded: false, bookmarked: false, deleted: false,
    createdAt: STAMP, updatedAt: STAMP,
    ...patch,
  };
}

let wrappers: VueWrapper[] = [];
function track<T extends VueWrapper>(wrapper: T): T {
  wrappers.push(wrapper);
  return wrapper;
}
function untrack(wrapper: VueWrapper): void {
  wrappers = wrappers.filter((w) => w !== wrapper);
}
function mountPreview(props: Record<string, unknown>): VueWrapper {
  return track(mount(CardAttachmentPreview, { props: props as never }));
}
function mountDetail(pool: FakePool | undefined, card: BoardCardModel = imageCardModel(), boardId = "board_1"): VueWrapper {
  return track(mount(CardInlinePreview, {
    props: {
      card,
      active: true,
      onClose: () => undefined,
      context: "material",
      mode: "image-detail",
      imageResourcePool: pool,
      boardId,
    } as never,
  }));
}
function mountBoardCard(model: BoardCardModel, extra: Record<string, unknown> = {}): VueWrapper {
  const store = useInteractiveStore();
  store.board = setSelection({ ...emptyState("board_1"), cards: [model] }, [model.id]);
  return track(mount(BoardCard, {
    attachTo: document.body,
    props: {
      card: model,
      selected: false,
      highlight: false,
      dragging: false,
      x: 0, y: 0,
      toolbarLeft: 0,
      toolbarTop: 0,
      multi: false,
      connecting: false,
      boardId: "board_1",
      ...extra,
    } as never,
  }));
}

beforeEach(() => {
  localStorage.clear();
  setActivePinia(createPinia());
  mocks.invoke.mockClear();
  mocks.fetchAttachmentContent.mockReset();
  mocks.fetchAttachmentContent.mockImplementation(async () => new Blob(["LEGACY_BYTES"], { type: "image/png" }));
  mocks.fetchAttachmentPreview.mockReset();
  mocks.fetchAttachmentPreview.mockImplementation(async () => imageEnvelope());
  mocks.fetchAttachmentBytes.mockReset();
  mocks.openAttachment.mockReset();
  mocks.downloadAttachment.mockReset();
  installUrlSpies();
  delete (window as unknown as Record<string, unknown>).__TAURI_INTERNALS__;
});

afterEach(() => {
  for (const wrapper of wrappers) {
    try {
      wrapper.unmount();
    } catch {
      /* 已卸载 */
    }
  }
  wrappers = [];
  document.body.innerHTML = "";
  vi.restoreAllMocks();
});

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

describe("过期 / 卸载清理：迟到的租约一律立刻归还，绝不新建或泄漏 URL", () => {
  it("acquire 在途时卸载：迟到 lease 立刻 release、不建 URL、不写状态", async () => {
    const pool = fakePool();
    const pending = deferred<Lease>();
    pool.once(() => pending.promise);
    const wrapper = mountPreview({ kind: "file", meta: imageMeta("att_slow"), cardId: "c1", imageResourcePool: pool });
    await flushPromises();
    expect(pool.acquire).toHaveBeenCalledTimes(1);
    expect(created).toHaveLength(0);
    wrapper.unmount();
    untrack(wrapper);
    pending.resolve(pool.makeLease({ identity: { boardId: "", attachmentId: "att_slow" } }));
    await flushPromises();
    await nextTick();
    expect(pool.leases).toHaveLength(1);
    expect(pool.leases[0].release).toHaveBeenCalledTimes(1);
    expect(pool.leases[0]._released).toBe(true);
    expect(pool.leases[0]._subs.size).toBe(0);
    expect(created).toHaveLength(0);
    expect(revoked).toEqual([]);
  });

  it("换附件（stale）：旧 acquire 迟到 -> 旧租约归还、旧 URL 不显示；新附件显示新 URL", async () => {
    const pool = fakePool();
    const oldPending = deferred<Lease>();
    pool.once(() => oldPending.promise);
    const wrapper = mountPreview({ kind: "file", meta: imageMeta("att_old", "旧图.png"), cardId: "c1", imageResourcePool: pool });
    await flushPromises();
    expect(pool.acquire).toHaveBeenCalledTimes(1);
    expect(pool.acquireCalls[0].identity.attachmentId).toBe("att_old");
    // [修复轮 R2] 正常封面路径通过调度接口把预算上限传进池。
    expect(pool.acquireCalls[0].purpose).toBe("cover");
    expect(pool.acquireCalls[0].sizeLimitBytes).toBe(IMAGE_PREVIEW_MAX_BYTES);

    // 换到新附件：新 acquire 立刻拿到；旧 acquire 还挂着
    await wrapper.setProps({ meta: imageMeta("att_new", "新图.png") });
    await flushPromises();
    await nextTick();
    expect(pool.acquire).toHaveBeenCalledTimes(2);
    expect(pool.acquireCalls[1].identity.attachmentId).toBe("att_new");
    expect(created).toHaveLength(1);
    expect(createdBlobs[0]).toBe(pool.blobFor("att_new"));
    const newUrl = created[0];
    expect(wrapper.get('img[data-im="card-attachment-thumb"]').attributes("src")).toBe(newUrl);
    const oldLease = pool.makeLease({ identity: { boardId: "", attachmentId: "att_old" } });
    oldPending.resolve(oldLease);
    await flushPromises();
    await nextTick();
    expect(oldLease.release).toHaveBeenCalledTimes(1);
    expect(oldLease._subs.size).toBe(0);
    expect(created).toHaveLength(1); // 旧结果没新建 URL
    expect(revoked).not.toContain(newUrl);
    expect(wrapper.get('img[data-im="card-attachment-thumb"]').attributes("src")).toBe(newUrl);
    expect(mocks.fetchAttachmentContent).not.toHaveBeenCalled();
  });

  it("换附件成功后旧 URL 被 revoke、旧租约被归还", async () => {
    const pool = fakePool();
    const wrapper = mountPreview({ kind: "file", meta: imageMeta("att_a"), cardId: "c1", imageResourcePool: pool });
    await flushPromises();
    await nextTick();
    const urlA = created[0];
    await wrapper.setProps({ meta: imageMeta("att_b") });
    await flushPromises();
    await nextTick();
    expect(revoked).toContain(urlA);
    expect(created).toHaveLength(2);
    expect(pool.leasesFor("att_a")[0].release).toHaveBeenCalledTimes(1);
    expect(pool.leasesFor("att_b")[0]._released).toBe(false);
    expect(wrapper.get('img[data-im="card-attachment-thumb"]').attributes("src")).toBe(created[1]);
  });

  it("detail 在途时卸载：迟到原图租约立刻 release、不建 URL", async () => {
    const pool = fakePool();
    const pending = deferred<Lease>();
    pool.once(() => pending.promise);
    const wrapper = mountDetail(pool);
    await flushPromises();
    expect(pool.acquire).toHaveBeenCalledTimes(1);
    expect(pool.acquireCalls[0].purpose).toBe("detail");
    // [修复轮 R2] 详情 acquire 不得带封面字节上限。
    expect(pool.acquireCalls[0].sizeLimitBytes).toBeUndefined();
    wrapper.unmount();
    untrack(wrapper);
    pending.resolve(pool.makeLease({ identity: { boardId: "board_1", attachmentId: "att_img" } }));
    await flushPromises();
    await nextTick();
    expect(pool.leases[0].release).toHaveBeenCalledTimes(1);
    expect(pool.leases[0]._subs.size).toBe(0);
    expect(created).toHaveLength(0);
    expect(revoked).toEqual([]);
  });

  it("detail 换附件时旧原图迟到：不覆盖新图，旧租约归还", async () => {
    const pool = fakePool();
    // 用按附件 id 分的队列而不是「仅一次」：换附件会先撤销一次旧 acquire、再起新 acquire（新附件不能误拿到旧 deferred）
    const oldPending = deferred<Lease>();
    let oldCalls = 0;
    pool.setAcquireImpl((options) => {
      if (options.identity.attachmentId === "att_img") {
        oldCalls += 1;
        return oldPending.promise;
      }
      return Promise.resolve(pool.makeLease(options));
    });
    const card = imageCardModel();
    const wrapper = mountDetail(pool, card);
    await flushPromises();
    await flushPromises();
    expect(oldCalls).toBe(1);
    expect(pool.acquireCalls.filter((c) => c.identity.attachmentId === "att_img").every((c) => c.purpose === "detail")).toBe(true);
    await wrapper.setProps({ card: { ...card, meta: imageMeta("att_detail_new", "新原图.png") } });
    await flushPromises();
    await flushPromises();
    await flushPromises();
    await nextTick();
    const newLease = pool.leasesFor("att_detail_new")[0];
    expect(newLease, "新附件没有从池取原图").toBeTruthy();
    expect(created).toHaveLength(1);
    const newUrl = created[0];
    expect(wrapper.get('[data-im="card-image-detail-img"]').attributes("src")).toBe(newUrl);
    const staleLease = pool.makeLease({ identity: { boardId: "board_1", attachmentId: "att_img" } });
    oldPending.resolve(staleLease);
    await flushPromises();
    await flushPromises();
    await nextTick();
    expect(staleLease.release).toHaveBeenCalledTimes(1);
    expect(staleLease._subs.size).toBe(0);
    expect(created).toHaveLength(1);
    expect(wrapper.get('[data-im="card-image-detail-img"]').attributes("src")).toBe(newUrl);
    expect(revoked).not.toContain(newUrl);
  });
});

describe("relink（重新关联 / 解除关联）", () => {
  it("解除关联：清空图片、归还租约、revoke URL；重新关联到新附件后重新从池取", async () => {
    const pool = fakePool();
    const wrapper = mountPreview({ kind: "file", meta: imageMeta("att_1"), cardId: "c1", imageResourcePool: pool });
    await flushPromises();
    await nextTick();
    const firstUrl = created[0];
    const firstLease = pool.leases[0];

    // relink 到未关联（只有名字）
    await wrapper.setProps({ meta: { file: { name: "只有名字.png" } } });
    await flushPromises();
    await nextTick();
    expect(wrapper.find('img[data-im="card-attachment-thumb"]').exists()).toBe(false);
    expect(revoked).toContain(firstUrl);
    expect(firstLease.release).toHaveBeenCalledTimes(1);
    expect(firstLease._subs.size).toBe(0);
    expect(pool.acquire).toHaveBeenCalledTimes(1);

    // 重新关联到新附件
    pool.setBlobFactory((id) => new Blob(["RELINKED:" + id], { type: "image/png" }));
    await wrapper.setProps({ meta: imageMeta("att_2", "重连图.png") });
    await flushPromises();
    await nextTick();
    expect(pool.acquire).toHaveBeenCalledTimes(2);
    expect(pool.acquireCalls[1].identity.attachmentId).toBe("att_2");
    expect(created).toHaveLength(2);
    expect(createdBlobs[1].size).toBe("RELINKED:att_2".length);
    expect(wrapper.get('img[data-im="card-attachment-thumb"]').attributes("src")).toBe(created[1]);
    expect(revoked).not.toContain(created[1]);
  });

  it("cover 失败态点「重新关联」：向上 emit relink-attachment（组件自身不选文件）", async () => {
    const pool = fakePool();
    const pending = deferred<Lease>();
    pool.once(() => pending.promise);
    const wrapper = mountPreview({ kind: "file", meta: imageMeta("att_x"), cardId: "c1", variant: "cover", imageResourcePool: pool });
    pending.reject(new Error("附件已删除"));
    await flushPromises();
    await nextTick();
    const relink = wrapper.get('[data-im="card-cover-relink"]');
    await relink.trigger("click");
    expect(wrapper.emitted("relink-attachment")).toBeTruthy();
    expect(wrapper.emitted("relink-attachment")!.length).toBe(1);
    expect(pool.acquire).toHaveBeenCalledTimes(1);
  });
});

describe("比例 / meta.display：只从真实解码的封面 img 取 naturalWidth/Height，绝不来自缩略图或猜测", () => {
  function fakeDecodedSize(img: Element, width: number, height: number): void {
    Object.defineProperty(img, "naturalWidth", { configurable: true, value: width });
    Object.defineProperty(img, "naturalHeight", { configurable: true, value: height });
    img.dispatchEvent(new Event("load"));
  }

  it("池化封面 img 解码完成：写 meta.display = 真实像素比例，不改 w/h，不额外 acquire / fetch", async () => {
    const pool = fakePool();
    const w = mountBoardCard(imageCardModel({ w: 320, h: 260 }), { imageResourcePool: pool });
    await flushPromises();
    await nextTick();
    const img = w.get('[data-im="card-cover-img"]').element as HTMLImageElement;
    expect(createdBlobs[0]).toBe(pool.blobFor("att_img"));
    fakeDecodedSize(img, 1600, 900);
    await flushPromises();
    await nextTick();
    const patches = w.emitted("patch") as unknown[][];
    expect(patches, "池化封面解码完成却没有记录比例").toBeTruthy();
    expect(patches).toHaveLength(1);
    const [cardId, patch] = patches[0] as [string, { meta: Record<string, unknown>; w?: number; h?: number }];
    expect(cardId).toBe("card_img");
    const display = patch.meta.display as { width: number; height: number; aspectRatio: number };
    expect(display.width).toBe(1600);
    expect(display.height).toBe(900);
    expect(display.aspectRatio).toBeCloseTo(1600 / 900, 5);
    expect(patch.meta.name).toBe("示意图.png");
    expect(patch.w).toBeUndefined();
    expect(patch.h).toBeUndefined();
    // 记录比例不触发再次 acquire / fetch / 新建 URL
    expect(pool.acquire).toHaveBeenCalledTimes(1);
    expect(mocks.fetchAttachmentContent).not.toHaveBeenCalled();
    expect(created).toHaveLength(1);
    // 后续重复渲染不会重复 patch
    await w.setProps({ card: { ...imageCardModel({ w: 320, h: 260 }), meta: { ...imageMeta(), display } } });
    await flushPromises();
    expect(w.emitted("patch") as unknown[][]).toHaveLength(1);
  });

  it("解码失败（0×0）不写任何比例；已有 meta.display 时不覆盖不重写", async () => {
    const pool = fakePool();
    const w = mountBoardCard(imageCardModel(), { imageResourcePool: pool });
    await flushPromises();
    await nextTick();
    const img = w.get('[data-im="card-cover-img"]').element as HTMLImageElement;
    fakeDecodedSize(img, 0, 0);
    await flushPromises();
    expect(w.emitted("patch")).toBeUndefined();
    w.unmount();
    untrack(w);

    const existing = { width: 640, height: 480, aspectRatio: 4 / 3 };
    const w2 = mountBoardCard(imageCardModel({ id: "card_keep", meta: { ...imageMeta(), display: existing } }), { imageResourcePool: pool });
    await flushPromises();
    await nextTick();
    const img2 = w2.get('[data-im="card-cover-img"]').element as HTMLImageElement;
    fakeDecodedSize(img2, 1600, 900);
    await flushPromises();
    expect(w2.emitted("patch")).toBeUndefined();
  });
});

describe("不再多保存：池化显示不改板面、不反复写 patch / 不重复 acquire", () => {
  it("同一卡片连续多次无关 props 更新：只 acquire 一次、不 emit patch、不重建 URL", async () => {
    const pool = fakePool();
    const w = mountBoardCard(imageCardModel(), { imageResourcePool: pool });
    await flushPromises();
    await nextTick();
    for (const patch of [{ dragging: true }, { dragging: false }, { selected: true }, { selected: false }, { highlight: true }, { highlight: false }]) {
      await w.setProps(patch);
      await flushPromises();
    }
    expect(pool.acquire).toHaveBeenCalledTimes(1);
    expect(created).toHaveLength(1);
    expect(w.emitted("patch")).toBeUndefined();
    expect(mocks.fetchAttachmentContent).not.toHaveBeenCalled();
  });

  it("显式重试才重新 acquire：重试前不自动重试、不重复保存；重试清墓碑并带 forceRefresh", async () => {
    const pool = fakePool();
    const w = mountBoardCard(imageCardModel(), { imageResourcePool: pool });
    await flushPromises();
    await nextTick();
    const firstLease = pool.leases[0];
    const firstUrl = created[0];
    // 池侧失效（例如附件被删除 / 版本变化）→ 组件进入可重试失败态，但不自动重取
    pool.invalidate("att_img", "deleted");
    await flushPromises();
    await nextTick();
    expect(revoked).toContain(firstUrl);
    expect(firstLease.release).toHaveBeenCalledTimes(1);
    expect(firstLease._subs.size).toBe(0);
    expect(pool.acquire).toHaveBeenCalledTimes(1); // 没有自动重试
    await flushPromises();
    await nextTick();
    expect(pool.acquire).toHaveBeenCalledTimes(1);
    expect(w.get('[data-im="card-attachment-preview-state"]').text()).toContain("已失效");
    expect(w.emitted("patch")).toBeUndefined(); // 失效 / 显示都不写板面

    // 用户点重试：先 retryAttachment 清墓碑，再 forceRefresh 重新 acquire
    await w.get('[data-im="card-cover-retry"]').trigger("click");
    await flushPromises();
    await nextTick();
    expect(pool.retryAttachment).toHaveBeenCalledTimes(1);
    expect(pool.retryAttachment).toHaveBeenCalledWith("att_img");
    expect(pool.acquire).toHaveBeenCalledTimes(2);
    expect(pool.acquireCalls[1].forceRefresh).toBe(true);
    expect(pool.acquireCalls[1].revalidate).toBe(true);
    expect(created).toHaveLength(2);
    expect(w.get('img[data-im="card-cover-img"]').attributes("src")).toBe(created[1]);
    // 重试拿到新 URL 后，后续普通刷新不会继续 forceRefresh
    await w.setProps({ dragging: true });
    await flushPromises();
    expect(pool.acquire).toHaveBeenCalledTimes(2);
  });
});

describe("Object URL 释放：每一条清理路径都 revoke，租约 release 幂等", () => {
  it("meta size 超限：不 acquire、不 fetch、不建 URL；显示超限原因", async () => {
    const pool = fakePool();
    const wrapper = mountPreview({ kind: "file", meta: imageMeta("att_big", "巨图.png", IMAGE_PREVIEW_MAX_BYTES + 1), cardId: "c1", imageResourcePool: pool });
    await flushPromises();
    expect(pool.acquire).not.toHaveBeenCalled();
    expect(mocks.fetchAttachmentContent).not.toHaveBeenCalled();
    expect(created).toHaveLength(0);
    expect(wrapper.get('[data-im="card-attachment-preview-state"]').text()).toContain("超过缩略图上限");
  });

  it("meta size 缺失但租约真实字节超限：release 租约、无 URL、按真实字节报错", async () => {
    const pool = fakePool();
    // 只声明真实字节超限（不真的分配 24MB 字符串）：租约 bytes 是真实字节事实，blob 内容不参与判断
    pool.once(async (options) => pool.makeLease(options, { blob: new Blob(["tiny"], { type: "image/png" }), bytes: IMAGE_PREVIEW_MAX_BYTES + 32 }));
    const w = mountPreview({ kind: "file", meta: imageMeta("att_hidden_big", "隐藏巨图.png", 100), cardId: "c1", imageResourcePool: pool });
    await flushPromises();
    await nextTick();
    expect(pool.acquire).toHaveBeenCalledTimes(1);
    expect(pool.leases).toHaveLength(1);
    expect(pool.leases[0].release).toHaveBeenCalledTimes(1);
    expect(pool.leases[0]._subs.size).toBe(0);
    expect(created).toHaveLength(0); // 超限不建 Object URL
    const note = w.get('[data-im="card-attachment-preview-state"]').text();
    expect(note).toContain("实际");
    expect(note).toContain("超过缩略图上限");
  });

  it("createObjectURL 抛错：租约仍被归还、错误可读、无无限重试", async () => {
    const pool = fakePool();
    createUrlImpl = () => {
      throw new Error("Object URL 配额耗尽");
    };
    const wrapper = mountPreview({ kind: "file", meta: imageMeta("att_cu"), cardId: "c1", imageResourcePool: pool });
    await flushPromises();
    await nextTick();
    expect(pool.acquire).toHaveBeenCalledTimes(1);
    expect(pool.leases).toHaveLength(1);
    expect(pool.leases[0].release).toHaveBeenCalledTimes(1);
    expect(pool.leases[0]._subs.size).toBe(0);
    expect(wrapper.get('[data-im="card-attachment-preview-state"]').text()).toContain("Object URL 配额耗尽");
    await flushPromises();
    expect(pool.acquire).toHaveBeenCalledTimes(1);
  });

  it("租约在交付前已被标记 invalidated：不显示、立即 release、无 URL、无自动重试", async () => {
    const pool = fakePool();
    pool.once(async (options) => {
      const lease = pool.makeLease(options);
      lease.invalidated = true;
      return lease;
    });
    const wrapper = mountPreview({ kind: "file", meta: imageMeta("att_inv", "失效图.png"), cardId: "c1", variant: "cover", imageResourcePool: pool });
    await flushPromises();
    await nextTick();
    expect(pool.leases[0].release).toHaveBeenCalledTimes(1);
    expect(created).toHaveLength(0);
    expect(wrapper.get('[data-im="card-attachment-preview-state"]').text()).toBe(PREVIEW_IMAGE_INVALIDATED_MESSAGE);
    await flushPromises();
    await nextTick();
    expect(pool.acquire).toHaveBeenCalledTimes(1);
    expect(wrapper.find('[data-im="card-cover-retry"]').exists()).toBe(true);
  });

  it("详情态失效：revoke 详情 URL、归还租约、清掉图片、给出可读错误、不自动重试", async () => {
    const pool = fakePool();
    const w = mountDetail(pool);
    await flushPromises();
    await flushPromises();
    await nextTick();
    expect(w.find('[data-im="card-image-detail-img"]').exists()).toBe(true);
    const detailUrl = created[0];
    const lease = pool.leases[0];
    pool.invalidate("att_img", "changed");
    await flushPromises();
    await nextTick();
    expect(revoked).toContain(detailUrl);
    expect(lease.release).toHaveBeenCalledTimes(1);
    expect(lease._subs.size).toBe(0);
    expect(w.find('[data-im="card-image-detail-img"]').exists()).toBe(false);
    expect(w.get('[data-im="card-image-detail"]').attributes("data-image-state")).toBe("failed");
    const errorText = w.get('[data-testid="cip-img-detail-error"]').text();
    expect(errorText).toContain("已失效");
    await flushPromises();
    await flushPromises();
    expect(pool.acquire).toHaveBeenCalledTimes(1); // 不自动重试
    expect(mocks.fetchAttachmentContent).not.toHaveBeenCalled();
  });

  it("详情态点重试：retryAttachment + forceRefresh 重新 acquire，拿到新 URL", async () => {
    const pool = fakePool();
    const w = mountDetail(pool);
    await flushPromises();
    await flushPromises();
    await nextTick();
    pool.invalidate("att_img", "deleted");
    await flushPromises();
    await nextTick();
    await w.get('[data-testid="cip-img-detail-retry"]').trigger("click");
    await flushPromises();
    await flushPromises();
    await nextTick();
    expect(pool.retryAttachment).toHaveBeenCalledTimes(1);
    expect(pool.retryAttachment).toHaveBeenCalledWith("att_img");
    expect(pool.acquire).toHaveBeenCalledTimes(2);
    expect(pool.acquireCalls[1].forceRefresh).toBe(true);
    expect(pool.acquireCalls[1].revalidate).toBe(true);
    expect(created).toHaveLength(2);
    expect(w.get('[data-im="card-image-detail-img"]').attributes("src")).toBe(created[1]);
    // 旧 URL 已 revoke，新 URL 仍有效
    expect(revoked).toContain(created[0]);
    expect(revoked).not.toContain(created[1]);
  });

  it("封面解码失败 error 事件：显示解不开原因并可重试；URL 在重试 / 卸载时 revoke、租约始终只 release 一次", async () => {
    const pool = fakePool();
    const w = mountBoardCard(imageCardModel(), { imageResourcePool: pool });
    await flushPromises();
    await nextTick();
    const url1 = created[0];
    const img = w.get('[data-im="card-cover-img"]');
    await img.trigger("error");
    await nextTick();
    expect(w.get('[data-im="card-attachment-preview-state"]').text()).toContain("解不开");
    expect(w.find('[data-im="card-cover-retry"]').exists()).toBe(true);
    expect(pool.acquire).toHaveBeenCalledTimes(1); // 解码失败不自动重取
    // 重试：清失败态重新 acquire（带 forceRefresh），旧 URL 释放
    await w.get('[data-im="card-cover-retry"]').trigger("click");
    await flushPromises();
    await nextTick();
    expect(pool.acquire).toHaveBeenCalledTimes(2);
    expect(pool.acquireCalls[1].forceRefresh).toBe(true);
    expect(revoked).toContain(url1);
    expect(pool.leases[0].release).toHaveBeenCalledTimes(1);
    expect(pool.leases[0]._subs.size).toBe(0);
    expect(created).toHaveLength(2);
    expect(w.find('img[data-im="card-cover-img"]').attributes("src")).toBe(created[1]);
    w.unmount();
    untrack(w);
    expect(revoked).toContain(created[1]);
    expect(pool.leases[1].release).toHaveBeenCalledTimes(1);
    expect(pool.leases[1]._subs.size).toBe(0);
  });
});

describe("错误与不做无限重试：瞬时 / 终态拒绝只报一次错，由用户显式重试", () => {
  it("acquire 拒绝（403）：错误可读、无 URL、只请求一次、不自动重试；重试才再次 acquire", async () => {
    const pool = fakePool();
    const error = Object.assign(new Error("att_img -> 403：本机 API 拒绝了这次请求"), { name: "AttachmentRequestError", status: 403 });
    pool.once(() => Promise.reject(error));
    const wrapper = mountPreview({ kind: "file", meta: imageMeta("att_denied", "受限图.png"), cardId: "c1", variant: "cover", imageResourcePool: pool });
    await flushPromises();
    await nextTick();
    expect(pool.acquire).toHaveBeenCalledTimes(1);
    expect(created).toHaveLength(0);
    expect(mocks.fetchAttachmentContent).not.toHaveBeenCalled();
    const reason = wrapper.get('[data-im="card-attachment-preview-state"]').text();
    expect(reason).toContain("403");
    expect(wrapper.find('[data-im="card-cover-retry"]').exists()).toBe(true);
    // 多轮微任务 / 等待：不得有自动重试
    for (let i = 0; i < 5; i++) {
      await flushPromises();
      await nextTick();
    }
    expect(pool.acquire).toHaveBeenCalledTimes(1);
    // 显式重试：先清 blocked / 墓碑再 forceRefresh
    await wrapper.get('[data-im="card-cover-retry"]').trigger("click");
    await flushPromises();
    await nextTick();
    expect(pool.retryAttachment).toHaveBeenCalledWith("att_denied");
    expect(pool.acquire).toHaveBeenCalledTimes(2);
    expect(pool.acquireCalls[1].forceRefresh).toBe(true);
    expect(created).toHaveLength(1);
    expect(wrapper.get('[data-im="card-cover-img"]').attributes("src")).toBe(created[0]);
  });

  it("detail acquire 拒绝：显示真实原因、只请求一次、不自动重试；不写任何 patch", async () => {
    const pool = fakePool();
    pool.once(() => Promise.reject(new Error("附件版本校验失败（409）")));
    const w = mountDetail(pool);
    await flushPromises();
    await flushPromises();
    await nextTick();
    expect(pool.acquire).toHaveBeenCalledTimes(1);
    expect(mocks.fetchAttachmentContent).not.toHaveBeenCalled();
    expect(created).toHaveLength(0);
    expect(w.get('[data-im="card-image-detail"]').attributes("data-image-state")).toBe("failed");
    expect(w.get('[data-testid="cip-img-detail-error"]').text()).toContain("附件版本校验失败");
    await flushPromises();
    await flushPromises();
    await nextTick();
    expect(pool.acquire).toHaveBeenCalledTimes(1);
    // 详情重试会强制新 acquire
    await w.get('[data-testid="cip-img-detail-retry"]').trigger("click");
    await flushPromises();
    await flushPromises();
    await nextTick();
    expect(pool.retryAttachment).toHaveBeenCalledWith("att_img");
    expect(pool.acquire).toHaveBeenCalledTimes(2);
    expect(pool.acquireCalls[1].forceRefresh).toBe(true);
    expect(created).toHaveLength(1);
  });

  it("旧 sharedImageCard opt-in 分支未启用：正常封面卡即便传了 imageResourcePool 也不会走 canvas 缩略图", async () => {
    const pool = fakePool();
    const w = mountBoardCard(imageCardModel(), { imageResourcePool: pool });
    await flushPromises();
    await nextTick();
    expect(w.find('canvas[data-im="card-cover-img"]').exists()).toBe(false);
    expect(w.find('img[data-im="card-cover-img"]').exists()).toBe(true);
    expect(pool.acquire).toHaveBeenCalledTimes(1);
  });
});

describe("legacy without pool：无池时不改变任何既有行为", () => {
  it("legacy cover：fetchAttachmentContent + 自有 URL；失败只 fetch 一次、错误如实显示、重试再 fetch", async () => {
    mocks.fetchAttachmentContent.mockReset();
    mocks.fetchAttachmentContent.mockRejectedValue(new Error("401：本机 API 拒绝了这次请求"));
    const w = mountBoardCard(imageCardModel());
    await flushPromises();
    await nextTick();
    expect(mocks.fetchAttachmentContent).toHaveBeenCalledTimes(1);
    expect(created).toHaveLength(0);
    expect(w.get('[data-im="card-attachment-preview-state"]').text()).toContain("401");
    await flushPromises();
    await nextTick();
    expect(mocks.fetchAttachmentContent).toHaveBeenCalledTimes(1);
  });

  it("legacy meta size 超限：不 fetch、不建 URL", async () => {
    const w = mountPreview({ kind: "file", meta: imageMeta("att_legacy_big", "巨图.png", IMAGE_PREVIEW_MAX_BYTES + 1), cardId: "c1" });
    await flushPromises();
    expect(mocks.fetchAttachmentContent).not.toHaveBeenCalled();
    expect(created).toHaveLength(0);
    expect(w.get('[data-im="card-attachment-preview-state"]').text()).toContain("超过缩略图上限");
  });

  it("legacy 真实字节超限：立刻 revoke URL 并释放、按实际字节报错", async () => {
    // 只声明真实字节超限（不真的分配 24MB 字符串）：legacy 状态机只读 blob.size
    const big = { size: IMAGE_PREVIEW_MAX_BYTES + 64, type: "image/png" } as unknown as Blob;
    mocks.fetchAttachmentContent.mockResolvedValue(big);
    const w = mountPreview({ kind: "file", meta: imageMeta("att_legacy_huge", "巨图.png", 100), cardId: "c1" });
    await flushPromises();
    await nextTick();
    expect(mocks.fetchAttachmentContent).toHaveBeenCalledTimes(1);
    expect(w.get('[data-im="card-attachment-preview-state"]').text()).toContain("实际");
    // legacy host 建过 URL 并在超限分支立刻 revoke
    expect(revoked).toEqual(created);
    w.unmount();
    untrack(w);
  });

  it("legacy 卸载：revoke 当前 URL", async () => {
    const w = mountPreview({ kind: "file", meta: imageMeta("att_legacy_u"), cardId: "c1" });
    await flushPromises();
    await nextTick();
    const url = created[0];
    w.unmount();
    untrack(w);
    expect(revoked).toContain(url);
  });
});
