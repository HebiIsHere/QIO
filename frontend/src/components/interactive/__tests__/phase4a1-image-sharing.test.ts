/**
 * [Phase 4A1 Agent B] 图片共享（组件层）：多张卡片共享同一个资源池时只共享读取 / 共享租约，
 * 每张卡仍拥有自己的 Object URL 与释放责任。
 *
 * 测试策略：真实组件（CardAttachmentPreview / CardInlinePreview / BoardCard）+ 真实
 * interactive/attachmentPreview.ts 状态机；只替换网络边界（services/attachments）与 Tauri 边界，
 * 池用「按冻结契约形状实现」的可控 Fake Pool（不依赖 Agent A 的实现文件，组件测试关注组件行为）。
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
import { useInteractiveStore } from "../../../stores/interactive";
import { emptyState, setSelection } from "../../../interactive/board";
import type { BoardCard as BoardCardModel } from "../../../interactive/types";
import { createBoardImageResourcePool, type BoardImageResourcePool } from "../../../interactive/render/boardImageResourcePool";
import { IMAGE_PREVIEW_MAX_BYTES } from "../../../interactive/attachmentPreview";

// ---------------------------------------------------------------------------
// 冻结契约形状的 Fake Pool（组件只依赖 acquire / retryAttachment / identity 归属）
// ---------------------------------------------------------------------------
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
  const retryCalls: string[] = [];
  const acquireCalls: Array<Record<string, any>> = [];
  let onceImpl: ((options: Record<string, any>) => Promise<Lease>) | null = null;

  function blobFor(attachmentId: string): Blob {
    let blob = blobs.get(attachmentId);
    if (!blob) {
      blob = new Blob(["SHARED:" + attachmentId], { type: "image/png" });
      blobs.set(attachmentId, blob);
    }
    return blob;
  }

  function makeLease(options: Record<string, any>): Lease {
    const attachmentId = String(options.identity.attachmentId);
    const blob = blobFor(attachmentId);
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
      subscribeInvalidated: vi.fn((cb: (reason: string) => void) => {
        subs.add(cb);
        return () => {
          subs.delete(cb);
        };
      }),
    };
    lease.release.mockImplementation(() => {
      lease._released = true;
    });
    leases.push(lease);
    return lease;
  }

  const acquire = vi.fn((options: Record<string, any>) => {
    acquireCalls.push(options);
    const once = onceImpl;
    onceImpl = null;
    if (once) return once(options);
    return Promise.resolve(makeLease(options));
  });

  const pool = {
    boardId,
    acquire,
    invalidateAttachment: vi.fn(),
    invalidateBoard: vi.fn(),
    invalidateAll: vi.fn(),
    retryAttachment: vi.fn((id: string) => {
      retryCalls.push(id);
    }),
    trim: vi.fn(),
    stats: vi.fn(() => ({})),
    subscribeInvalidated: vi.fn(() => () => undefined),
    dispose: vi.fn(),
    // --- 测试控制面 ---
    leases,
    retryCalls,
    acquireCalls,
    makeLease,
    blobFor,
    once(impl: (options: Record<string, any>) => Promise<Lease>) {
      onceImpl = impl;
    },
    invalidate(attachmentId: string, reason = "changed") {
      for (const lease of leases) {
        if (lease.identity.attachmentId !== attachmentId || lease.invalidated) continue;
        lease.invalidated = true;
        for (const cb of [...lease._subs]) cb(reason);
      }
    },
    leasesFor(attachmentId: string) {
      return leases.filter((lease) => lease.identity.attachmentId === attachmentId);
    },
  };
  return pool;
}
type FakePool = ReturnType<typeof fakePool>;

// ---------------------------------------------------------------------------
// 网络 / URL 边界
// ---------------------------------------------------------------------------
let created: string[];
let revoked: string[];
let createdBlobs: Blob[];

function installUrlSpies(): void {
  created = [];
  revoked = [];
  createdBlobs = [];
  Object.defineProperty(URL, "createObjectURL", {
    configurable: true,
    value: vi.fn((blob: Blob) => {
      const url = "blob:qio-p4a1-" + (created.length + 1);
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

function mountPreview(props: Record<string, unknown>): VueWrapper {
  return track(mount(CardAttachmentPreview, { props: props as never }));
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

describe("共享整图卡片：多卡共享同一原图来源，每卡各自持有 Object URL", () => {
  it("8 张同附件卡片：每卡 acquire 一次共享同一 Blob，各自建 URL，不走 legacy fetch", async () => {
    const pool = fakePool();
    const cards: VueWrapper[] = [];
    for (let i = 0; i < 8; i++) {
      cards.push(mountPreview({ kind: "file", meta: imageMeta("att_shared"), cardId: "c" + i, imageResourcePool: pool }));
    }
    await flushPromises();
    await nextTick();

    expect(pool.acquire).toHaveBeenCalledTimes(8);
    for (const call of pool.acquireCalls) {
      expect(call.identity.attachmentId).toBe("att_shared");
      expect(call.purpose).toBe("cover");
      expect(call.priority).toBe("visible");
      // 正常封面复用不得强制刷新 / 跳过池的新鲜度规则（revalidate 仅详情态 / 显式重试需要）
      expect(call.forceRefresh === true).toBe(false);
      expect(call.revalidate === true).toBe(false);
      // [修复轮 R2] 正常封面透传自己的字节上限（23,999,999 以上真实字节不能靠共享绕过）。
      expect(call.sizeLimitBytes).toBe(IMAGE_PREVIEW_MAX_BYTES);
    }
    expect(mocks.fetchAttachmentContent).not.toHaveBeenCalled();
    // 每张卡都有自己的 Object URL，但全部来自池里的同一个共享 Blob（完整原图，不是缩略图）
    expect(created).toHaveLength(8);
    expect(new Set(created).size).toBe(8);
    expect(new Set(createdBlobs).size).toBe(1);
    expect(createdBlobs[0]).toBe(pool.blobFor("att_shared"));
    for (let i = 0; i < 8; i++) {
      const img = cards[i].get('img[data-im="card-attachment-thumb"]');
      expect(img.attributes("src"), "第 " + i + " 张卡没有绑定自有 URL").toBe(created[i]);
    }
  });

  it("删除其中一张卡：只 revoke 它自己的 URL、只归还它的租约；其它卡继续显示", async () => {
    const pool = fakePool();
    const cards: VueWrapper[] = [];
    for (let i = 0; i < 4; i++) {
      cards.push(mountPreview({ kind: "file", meta: imageMeta("att_shared"), cardId: "c" + i, imageResourcePool: pool }));
    }
    await flushPromises();
    await nextTick();
    const leases = pool.leasesFor("att_shared");
    expect(leases).toHaveLength(4);
    const victim = cards[1];
    const victimUrl = created[1];
    victim.unmount();
    wrappers = wrappers.filter((w) => w !== victim);

    expect(revoked).toEqual([victimUrl]);
    expect(leases[1].release).toHaveBeenCalledTimes(1);
    expect(leases[1]._released).toBe(true);
    expect(leases[1]._subs.size).toBe(0);
    // 其它三张卡的租约仍在、URL 未被 revoke，DOM src 不变
    for (const index of [0, 2, 3]) {
      expect(leases[index]._released).toBe(false);
      expect(revoked).not.toContain(created[index]);
    }
    for (const index of [0, 2, 3]) {
      expect(cards[index].get('img[data-im="card-attachment-thumb"]').attributes("src")).toBe(created[index]);
    }
  });

  it("池化封面卡：只 acquire 一次、不重复保存 / 不触发额外 patch", async () => {
    const pool = fakePool();
    const model = imageCardModel({ meta: { ...imageMeta(), display: { width: 800, height: 600, aspectRatio: 4 / 3 } } });
    const w = mountBoardCard(model, { imageResourcePool: pool });
    await flushPromises();
    await nextTick();
    expect(pool.acquire).toHaveBeenCalledTimes(1);
    const call = pool.acquireCalls[0];
    expect(call.identity.attachmentId).toBe("att_img");
    expect(call.purpose).toBe("cover");
    expect(call.priority).toBe("visible");
    expect(mocks.fetchAttachmentContent).not.toHaveBeenCalled();
    const img = w.get('img[data-im="card-cover-img"]');
    expect(img.attributes("src")).toBe(created[0]);
    expect(createdBlobs[0]).toBe(pool.blobFor("att_img"));
    // 已有 meta.display 的卡：共享显示不得额外写板面 patch
    expect(w.emitted("patch")).toBeUndefined();
    // 无关 props 变化（拖拽 / 选中）不重复 acquire
    await w.setProps({ dragging: true });
    await flushPromises();
    await w.setProps({ dragging: false, selected: true });
    await flushPromises();
    expect(pool.acquire).toHaveBeenCalledTimes(1);
  });

  it("BoardCard 把池只转发给可能显示图片的宿主：封面卡实际走池并显示完整原图", async () => {
    const pool = fakePool();
    const w = mountBoardCard(imageCardModel(), { imageResourcePool: pool });
    await flushPromises();
    await nextTick();
    expect(w.find('[data-im="card-cover"]').exists()).toBe(true);
    expect(pool.acquire).toHaveBeenCalledTimes(1);
    expect(pool.acquireCalls[0].purpose).toBe("cover");
    expect(mocks.fetchAttachmentContent).not.toHaveBeenCalled();
    expect(w.find('img[data-im="card-cover-img"]').exists()).toBe(true);
    expect(w.find('canvas[data-im="card-cover-img"]').exists(), "旧 sharedImageCard 缩略图 canvas 不得在正常卡启用").toBe(false);
  });
});

describe("详情态复用：显式打开总是向池请求 detail 租约并强制 revalidate", () => {
  function mountDetail(pool: FakePool, card: BoardCardModel = imageCardModel()) {
    return track(mount(CardInlinePreview, {
      props: {
        card,
        active: true,
        onClose: () => undefined,
        context: "material",
        mode: "image-detail",
        imageResourcePool: pool,
        boardId: "board_1",
      } as never,
    }));
  }

  it("详情打开：acquire(purpose=detail, priority=interactive, revalidate=true) 取完整原图，不调 legacy fetch", async () => {
    const pool = fakePool();
    const w = mountDetail(pool);
    await flushPromises();
    await flushPromises();
    await nextTick();

    expect(pool.acquire).toHaveBeenCalledTimes(1);
    const call = pool.acquireCalls[0];
    expect(call.identity).toMatchObject({ boardId: "board_1", attachmentId: "att_img" });
    expect(call.purpose).toBe("detail");
    expect(call.priority).toBe("interactive");
    expect(call.revalidate).toBe(true);
    expect(call.forceRefresh === true).toBe(false);
    expect(mocks.fetchAttachmentContent).not.toHaveBeenCalled();
    // 详情拿到的是池里的完整原图 Blob，而不是缩略图
    expect(createdBlobs).toHaveLength(1);
    expect(createdBlobs[0]).toBe(pool.blobFor("att_img"));
    const img = w.get('[data-im="card-image-detail-img"]');
    expect(img.attributes("src")).toBe(created[0]);
    expect(w.get('[data-im="card-image-detail"]').attributes("data-image-state")).toBe("ready");
  });

  it("封面租约与详情租约共享同一个池内 Blob；详情仍单独 acquire 并各自建 / 释放 URL", async () => {
    const pool = fakePool();
    const cover = mountPreview({ kind: "file", meta: imageMeta("att_img"), cardId: "c1", imageResourcePool: pool });
    await flushPromises();
    await nextTick();
    const coverUrl = created[0];
    const coverBlob = createdBlobs[0];
    const detail = mountDetail(pool);
    await flushPromises();
    await flushPromises();
    await nextTick();
    expect(pool.acquire).toHaveBeenCalledTimes(2);
    expect(pool.acquireCalls[1].purpose).toBe("detail");
    expect(pool.acquireCalls[1].revalidate).toBe(true);
    expect(created).toHaveLength(2);
    expect(created[1]).not.toBe(coverUrl);
    expect(createdBlobs[1]).toBe(coverBlob); // 同一个共享 Blob，无第二次完整读取
    expect(createdBlobs[1]).toBe(pool.blobFor("att_img"));
    // 关闭详情只释放详情自己的 URL / 租约，封面仍显示
    const detailLease = pool.leasesFor("att_img")[1];
    detail.unmount();
    wrappers = wrappers.filter((w) => w !== detail);
    expect(revoked).toEqual([created[1]]);
    expect(detailLease.release).toHaveBeenCalledTimes(1);
    expect(cover.get('img[data-im="card-attachment-thumb"]').attributes("src")).toBe(coverUrl);
    expect(cover.find('img[data-im="card-attachment-thumb"]').exists()).toBe(true);
  });

  it("BoardCard 图片详情态把池 + boardId 传进 CardInlinePreview，详情走池", async () => {
    const pool = fakePool();
    // 大尺寸图片卡自动进入详情态（沿用既有 autoDetail 规则）
    const w = mountBoardCard(
      imageCardModel({ w: 600, h: 450, meta: { ...imageMeta(), display: { width: 800, height: 600, aspectRatio: 4 / 3 } } }),
      { imageResourcePool: pool },
    );
    await flushPromises();
    await flushPromises();
    await nextTick();
    expect(w.get('[data-im="card"]').attributes("data-card-state")).toBe("image-detail");
    const detailCall = pool.acquireCalls.find((call) => call.purpose === "detail");
    expect(detailCall, "BoardCard 详情态没有从池取原图").toBeTruthy();
    expect(detailCall!.identity).toMatchObject({ boardId: "board_1", attachmentId: "att_img" });
    expect(detailCall!.revalidate).toBe(true);
    expect(mocks.fetchAttachmentContent).not.toHaveBeenCalled();
    expect(w.find('[data-im="card-image-detail-img"]').exists()).toBe(true);
    expect(w.find('[data-im="card-cover"]').exists()).toBe(false);
  });
});

describe("平移到远离后重挂载（pan remount）：卸载即归还，重挂载重新借", () => {
  it("4 张卡卸载：4 个租约全部归还、4 个 URL 全部 revoke；重新挂载重新 acquire 建新 URL", async () => {
    const pool = fakePool();
    let cards: VueWrapper[] = [];
    for (let i = 0; i < 4; i++) {
      cards.push(mountPreview({ kind: "file", meta: imageMeta("att_pan" + i), cardId: "pan" + i, imageResourcePool: pool }));
    }
    await flushPromises();
    await nextTick();
    const firstUrls = created.slice();
    const firstLeases = pool.leases.slice();
    expect(firstLeases).toHaveLength(4);
    for (const card of cards) {
      card.unmount();
      wrappers = wrappers.filter((w) => w !== card);
    }
    expect(revoked.sort()).toEqual(firstUrls.slice().sort());
    for (const lease of firstLeases) {
      expect(lease.release).toHaveBeenCalledTimes(1);
      expect(lease._released).toBe(true);
      expect(lease._subs.size).toBe(0);
    }

    // 同板重挂载（平移回来）：本轮新挂载各自重新从池 acquire，使用新 URL；旧 URL 不再复用
    cards = [];
    for (let i = 0; i < 4; i++) {
      cards.push(mountPreview({ kind: "file", meta: imageMeta("att_pan" + i), cardId: "pan" + i, imageResourcePool: pool }));
    }
    await flushPromises();
    await nextTick();
    expect(pool.acquire).toHaveBeenCalledTimes(8);
    expect(created).toHaveLength(8);
    expect(new Set(created).size).toBe(8);
    for (let i = 0; i < 4; i++) {
      const src = cards[i].get('img[data-im="card-attachment-thumb"]').attributes("src");
      expect(src).toBe(created[4 + i]);
      expect(src).not.toBe(firstUrls[i]);
      expect(revoked).not.toContain(src);
    }
    // 第一轮租约已释放，第二轮租约仍有效
    for (const lease of pool.leases.slice(4)) {
      expect(lease._released).toBe(false);
      expect(lease._subs.size).toBe(1);
    }
  });

  it("旧租约在卸载后失效通知：不会再改已卸载组件的状态、不会 revoke 新 URL", async () => {
    const pool = fakePool();
    const first = mountPreview({ kind: "file", meta: imageMeta("att_r"), cardId: "r1", imageResourcePool: pool });
    await flushPromises();
    await nextTick();
    const oldLease = pool.leases[0];
    first.unmount();
    wrappers = wrappers.filter((w) => w !== first);
    expect(oldLease._subs.size).toBe(0);
    const second = mountPreview({ kind: "file", meta: imageMeta("att_r"), cardId: "r2", imageResourcePool: pool });
    await flushPromises();
    await nextTick();
    const secondUrl = second.get('img[data-im="card-attachment-thumb"]').attributes("src");
    // 对旧租约的回调已经被退订；即使池标记它失效，也不得影响第二张卡
    oldLease.invalidated = true;
    for (const cb of [...oldLease._subs]) cb("deleted");
    await flushPromises();
    expect(second.get('img[data-im="card-attachment-thumb"]').attributes("src")).toBe(secondUrl);
    expect(revoked).not.toContain(secondUrl);
  });
});

describe("无池 legacy 行为保持不变（legacy without pool）", () => {
  it("CardAttachmentPreview 无池：fetchAttachmentContent + 自有 URL，不碰池", async () => {
    const wrapper = mountPreview({ kind: "file", meta: imageMeta("att_legacy"), cardId: "c1" });
    await flushPromises();
    await nextTick();
    expect(mocks.fetchAttachmentContent).toHaveBeenCalledTimes(1);
    expect(mocks.fetchAttachmentContent).toHaveBeenCalledWith("att_legacy");
    const img = wrapper.get('img[data-im="card-attachment-thumb"]');
    expect(img.attributes("src")).toBe(created[0]);
    expect(createdBlobs[0].size).toBe("LEGACY_BYTES".length);
    wrapper.unmount();
    wrappers = wrappers.filter((w) => w !== wrapper);
    expect(revoked).toEqual([created[0]]);
  });

  it("CardInlinePreview 无池 image-detail：仍走 fetchAttachmentContent（旧路径逐字保留）", async () => {
    const wrapper = track(mount(CardInlinePreview, {
      props: {
        card: imageCardModel(),
        active: true,
        onClose: () => undefined,
        context: "material",
        mode: "image-detail",
      },
    }));
    await flushPromises();
    await flushPromises();
    await nextTick();
    expect(mocks.fetchAttachmentContent).toHaveBeenCalledWith("att_img");
    expect(wrapper.get('[data-im="card-image-detail-img"]').attributes("src")).toBe(created[0]);
    wrapper.unmount();
    wrappers = wrappers.filter((w) => w !== wrapper);
    expect(revoked).toEqual([created[0]]);
  });

  it("BoardCard 无池封面卡：仍走 legacy 字节 fetch，不建任何池 / 不显示共享 canvas", async () => {
    const w = mountBoardCard(imageCardModel());
    await flushPromises();
    await nextTick();
    expect(mocks.fetchAttachmentContent).toHaveBeenCalledTimes(1);
    expect(w.find('img[data-im="card-cover-img"]').exists()).toBe(true);
    expect(w.find('canvas[data-im="card-cover-img"]').exists()).toBe(false);
    expect(created).toHaveLength(1);
  });
});

describe("真实 pool 联调（createBoardImageResourcePool，注入 fetchContent / verifyContent，无网络）", () => {
  function realPool() {
    const fetchCalls: string[] = [];
    const verifyCalls: Array<{ id: string; expected: string }> = [];
    let seq = 0;
    const fetchContent = vi.fn(async (attachmentId: string) => {
      fetchCalls.push(attachmentId);
      seq += 1;
      return { blob: new Blob(["REAL_POOL:" + attachmentId + ":V" + seq], { type: "image/png" }), contentVersion: "cv-" + attachmentId + "-v" + seq };
    });
    const verifyContent = vi.fn(async (attachmentId: string, expected: string) => {
      verifyCalls.push({ id: attachmentId, expected });
      return { unchanged: true, contentVersion: expected };
    });
    const pool: BoardImageResourcePool = createBoardImageResourcePool({
      boardId: "board_1",
      fetchContent,
      verifyContent,
      resolveAccessScope: () => "scope-test",
      listenWindowEvents: false,
      reuseFreshMs: 300,
      handoffGraceMs: 0,
    });
    return { pool, fetchContent, verifyContent, fetchCalls, verifyCalls };
  }

  it("8 张封面卡同板同附件：真实池只做 1 次完整读取、8 个各自 URL、全部卸载后引用归零", async () => {
    const { pool, fetchContent, fetchCalls } = realPool();
    try {
      const cards: VueWrapper[] = [];
      for (let i = 0; i < 8; i++) {
        cards.push(mountPreview({ kind: "file", meta: imageMeta("att_same"), cardId: "same" + i, imageResourcePool: pool }));
      }
      await flushPromises();
      await flushPromises();
      await nextTick();
      expect(fetchCalls).toEqual(["att_same"]);
      expect(fetchContent).toHaveBeenCalledTimes(1);
      expect(mocks.fetchAttachmentContent).not.toHaveBeenCalled();
      expect(created).toHaveLength(8);
      expect(createdBlobs.every((blob) => blob === createdBlobs[0])).toBe(true);
      expect(pool.stats().fullContentReads).toBe(1);
      expect(pool.stats().references).toBe(8);
      // 其余 7 个消费者要么合并进在途读取（coalescedJoins），要么在新鲜窗口内直接命中（hits）：合计 7、无第二次读取
      expect(pool.stats().coalescedJoins + pool.stats().hits).toBe(7);
      // 池允许后到者在新鲜窗口内直接命中（hits），因此 URL 创建顺序不保证等于卡片挂载顺序；
      // 只要求每张卡各自拿到唯一 URL，且集合与创建记录一致。
      const srcs = cards.map((c) => c.get('img[data-im="card-attachment-thumb"]').attributes("src"));
      expect(new Set(srcs).size).toBe(8);
      expect(srcs.slice().sort()).toEqual(created.slice().sort());
      // 删除其中一张：只归还 1 个引用，其余继续
      const victim = cards[2];
      const victimSrc = srcs[2];
      victim.unmount();
      wrappers = wrappers.filter((w) => w !== victim);
      expect(revoked).toEqual([victimSrc]);
      expect(pool.stats().references).toBe(7);
      // 全部卸载后租约归零、条目仍可复用（entries 1），没有任何重复 fetch
      for (const card of cards) {
        if (card !== victim) {
          card.unmount();
          wrappers = wrappers.filter((w) => w !== card);
        }
      }
      expect(revoked.sort()).toEqual(created.slice().sort());
      expect(pool.stats().references).toBe(0);
      expect(pool.stats().entries).toBe(1);
      expect(fetchCalls).toEqual(["att_same"]);
    } finally {
      pool.dispose();
    }
  });

  it("封面已共享 → 详情显式打开：真实池只 verify 一次、不重复完整读取；详情用自有 URL 显示同一完整原图", async () => {
    const { pool, fetchContent, verifyContent, verifyCalls } = realPool();
    try {
      const cover = mountPreview({ kind: "file", meta: imageMeta("att_d"), cardId: "cd", imageResourcePool: pool });
      await flushPromises();
      await flushPromises();
      await nextTick();
      expect(fetchContent).toHaveBeenCalledTimes(1);
      expect(verifyContent).not.toHaveBeenCalled();
      const coverUrl = created[0];
      expect(cover.get('img[data-im="card-attachment-thumb"]').attributes("src")).toBe(coverUrl);

      const detail = track(mount(CardInlinePreview, {
        props: { card: imageCardModel({ meta: imageMeta("att_d") }), active: true, onClose: () => undefined, context: "material", mode: "image-detail", imageResourcePool: pool, boardId: "board_1" } as never,
      }));
      await flushPromises();
      await flushPromises();
      await flushPromises();
      await nextTick();
      // 详情总是 revalidate：一次 verify 确认版本与权限；内容版本未变 → 无第二次完整读取
      expect(verifyCalls).toEqual([{ id: "att_d", expected: "cv-att_d-v1" }]);
      expect(verifyContent).toHaveBeenCalledTimes(1);
      expect(fetchContent).toHaveBeenCalledTimes(1);
      expect(created).toHaveLength(2);
      expect(created[1]).not.toBe(coverUrl);
      expect(createdBlobs[1]).toBe(createdBlobs[0]);
      expect(detail.get('[data-im="card-image-detail-img"]').attributes("src")).toBe(created[1]);
      expect(pool.stats().references).toBe(2);
      // 关闭详情：只释放详情引用，封面继续显示
      detail.unmount();
      wrappers = wrappers.filter((w) => w !== detail);
      expect(revoked).toEqual([created[1]]);
      expect(pool.stats().references).toBe(1);
      expect(cover.get('img[data-im="card-attachment-thumb"]').attributes("src")).toBe(coverUrl);
      cover.unmount();
      wrappers = wrappers.filter((w) => w !== cover);
      expect(pool.stats().references).toBe(0);
    } finally {
      pool.dispose();
    }
  });

  it("删除一张卡不影响其它：真实池 invalidateAttachment(deleted, block:true) → 只读错误可重试；retryAttachment 后重新读取", async () => {
    const { pool, fetchContent } = realPool();
    try {
      const a = mountPreview({ kind: "file", meta: imageMeta("att_same"), cardId: "ca", variant: "cover", imageResourcePool: pool });
      const b = mountPreview({ kind: "file", meta: imageMeta("att_same"), cardId: "cb", variant: "cover", imageResourcePool: pool });
      await flushPromises();
      await flushPromises();
      await nextTick();
      expect(fetchContent).toHaveBeenCalledTimes(1);
      const aSrc = a.get('img[data-im="card-cover-img"]').attributes("src");
      const bSrc = b.get('img[data-im="card-cover-img"]').attributes("src");
      expect(new Set([aSrc, bSrc]).size).toBe(2);
      expect([aSrc, bSrc].slice().sort()).toEqual(created.slice().sort());
      // 删除其中一张卡（UI 侧卸载）：另一张卡继续显示，引用减 1
      a.unmount();
      wrappers = wrappers.filter((w) => w !== a);
      expect(revoked).toEqual([aSrc]);
      expect(pool.stats().references).toBe(1);
      expect(b.get('img[data-im="card-cover-img"]').attributes("src")).toBe(bSrc);
      expect(b.find('[data-im="card-attachment-preview-state"]').exists()).toBe(false);
      // 服务端删除事件：池标记该附件 blocked 并通知剩余租约失效 → 剩余卡进入可重试失败态、不自动重取
      pool.invalidateAttachment("att_same", { reason: "deleted", block: true });
      await flushPromises();
      await flushPromises();
      await nextTick();
      expect(revoked).toContain(bSrc);
      expect(b.get('[data-im="card-attachment-preview-state"]').text()).toContain("已失效");
      expect(fetchContent).toHaveBeenCalledTimes(1);
      expect(b.find('[data-im="card-cover-retry"]').exists()).toBe(true);
      // 用户显式重试：清墓碑后重新读取，出现新 URL / 新内容
      await b.get('[data-im="card-cover-retry"]').trigger("click");
      await flushPromises();
      await flushPromises();
      await flushPromises();
      await nextTick();
      expect(fetchContent).toHaveBeenCalledTimes(2);
      expect(created).toHaveLength(3);
      expect(b.get('img[data-im="card-cover-img"]').attributes("src")).toBe(created[2]);
      expect(createdBlobs[2]).not.toBe(createdBlobs[0]);
      expect(pool.stats().references).toBe(1);
      b.unmount();
      wrappers = wrappers.filter((w) => w !== b);
      expect(pool.stats().references).toBe(0);
    } finally {
      pool.dispose();
    }
  });
});
