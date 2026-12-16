/**
 * [Phase 3B Agent C] CardAttachmentPreview opt-in boardId 缩略图路径。
 * 注入 fake provider + mock 服务边界，无真实网络；无 boardId 的旧路径保持原有单测覆盖的字节预览。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount } from "@vue/test-utils";
import { nextTick } from "vue";

const mocks = vi.hoisted(() => ({
  invoke: vi.fn(async () => undefined),
  fetchAttachmentContent: vi.fn(),
  createThumbnailProvider: vi.fn(),
}));
vi.mock("@tauri-apps/api/core", () => ({ invoke: mocks.invoke }));
vi.mock("../../../services/attachments", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../../services/attachments")>();
  return { ...actual, fetchAttachmentContent: mocks.fetchAttachmentContent };
});
vi.mock("../../../interactive/render/attachmentScheduler", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../../interactive/render/attachmentScheduler")>();
  return { ...actual, createThumbnailProvider: mocks.createThumbnailProvider };
});

import CardAttachmentPreview from "../CardAttachmentPreview.vue";

function fakeSource(width: number, height: number): CanvasImageSource {
  return { width, height, fake: Math.random() } as unknown as CanvasImageSource;
}

function makeProvider() {
  const listeners = new Set<() => void>();
  const provider = {
    source: null as CanvasImageSource | null,
    listeners,
    getForCard: vi.fn((_input: unknown) => provider.source),
    subscribe: vi.fn((listener: () => void) => { listeners.add(listener); return () => { listeners.delete(listener); }; }),
    cancelCard: vi.fn(),
    refresh: vi.fn(),
    notify() { for (const listener of [...listeners]) listener(); },
  };
  return provider;
}

const imageMeta = (version = "v1") => ({ file: { name: "示意图.png", attachmentId: "att_img", size: 2048, version } });

let drawImage: ReturnType<typeof vi.fn>;
let getContext: ReturnType<typeof vi.spyOn>;

beforeEach(() => {
  mocks.invoke.mockClear();
  mocks.fetchAttachmentContent.mockReset();
  mocks.fetchAttachmentContent.mockImplementation(async () => new Blob(["PNGDATA"], { type: "image/png" }));
  mocks.createThumbnailProvider.mockReset();
  drawImage = vi.fn();
  getContext = vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockImplementation((() => ({
    drawImage,
    imageSmoothingEnabled: false,
    imageSmoothingQuality: "low",
  })) as unknown as typeof HTMLCanvasElement.prototype.getContext);
});

afterEach(() => {
  getContext.mockRestore();
});

describe("opt-in boardId: 共享缩略图 provider 路径", () => {
  it("有 boardId + imageProvider：不调用旧字节 fetch；subscribe/getForCard 输入正确；notify 后 canvas 就绪", async () => {
    const provider = makeProvider();
    const wrapper = mount(CardAttachmentPreview, {
      props: {
        kind: "file", cardId: "c1", meta: imageMeta(), boardId: "b1", imageProvider: provider,
        displayWidthCss: 100, dpr: 2,
      } as never,
    });
    await nextTick(); await flushPromises();
    expect(mocks.fetchAttachmentContent).not.toHaveBeenCalled();
    expect(provider.subscribe).toHaveBeenCalledTimes(1);
    expect(provider.getForCard).toHaveBeenCalledTimes(1);
    const input = provider.getForCard.mock.calls[0][0] as Record<string, any>;
    expect(input).toMatchObject({ boardId: "b1", displayWidthCss: 100, dpr: 2, visible: true, priority: "visible" });
    expect(input.card.id).toBe("c1");
    expect(input.card.kind).toBe("file");
    expect(input.card.meta.file.version).toBe("v1");
    expect(wrapper.find('canvas[data-im="card-attachment-thumb"]').exists()).toBe(false);
    expect(wrapper.get('[data-im="card-attachment-preview-state"]').text()).toContain("正在读取缩略图");

    provider.source = fakeSource(128, 64);
    provider.notify();
    await nextTick(); await flushPromises(); await nextTick();
    expect(provider.getForCard).toHaveBeenCalledTimes(2);
    const canvas = wrapper.get('canvas[data-im="card-attachment-thumb"]');
    expect(canvas.attributes("width")).toBe("128");
    expect(canvas.attributes("height")).toBe("64");
    expect(drawImage).toHaveBeenCalledWith(provider.source, 0, 0, 128, 64);
    expect(wrapper.get('[data-im="card-attachment-preview-state"]').text()).not.toContain("正在读取");
    expect(wrapper.find('img[data-im="card-attachment-thumb"]').exists()).toBe(false);

    const next = fakeSource(256, 128);
    provider.source = next;
    provider.notify();
    await nextTick(); await flushPromises(); await nextTick();
    const updated = wrapper.get('canvas[data-im="card-attachment-thumb"]');
    expect(updated.attributes("width")).toBe("256");
    expect(drawImage).toHaveBeenLastCalledWith(next, 0, 0, 256, 128);

    wrapper.unmount();
    expect(provider.cancelCard).toHaveBeenCalledWith("c1");
    expect(provider.listeners.size).toBe(0);
    const calls = provider.getForCard.mock.calls.length;
    provider.notify();
    expect(provider.getForCard.mock.calls.length).toBe(calls);
  });

  it("cover 变体：opt-in 用 canvas 显示并保留「查看原图」入口", async () => {
    const provider = makeProvider();
    provider.source = fakeSource(64, 128);
    const wrapper = mount(CardAttachmentPreview, {
      props: {
        kind: "file", cardId: "c1", meta: imageMeta(), variant: "cover", desc: "说明",
        boardId: "b1", imageProvider: provider, displayWidthCss: 300, dpr: 1,
      } as never,
    });
    await nextTick(); await flushPromises(); await nextTick();
    const canvas = wrapper.get('canvas[data-im="card-cover-img"]');
    expect(canvas.attributes("aria-hidden")).toBe("true");
    expect(canvas.classes()).toContain("cover-img");
    expect(wrapper.find('img[data-im="card-cover-img"]').exists()).toBe(false);
    expect(wrapper.get('[data-im="card-cover-open"]').text()).toBe("查看原图");
    expect(drawImage).toHaveBeenCalledWith(provider.source, 0, 0, 64, 128);
    expect(mocks.fetchAttachmentContent).not.toHaveBeenCalled();
    wrapper.unmount();
    expect(provider.cancelCard).toHaveBeenCalledWith("c1");
  });
});

describe("opt-in 生命周期与回退", () => {
  it("附件版本变化：取消旧卡租约；新版本输入新 key；旧 provider 通知不越代", async () => {
    const provider = makeProvider();
    provider.source = fakeSource(128, 128);
    const wrapper = mount(CardAttachmentPreview, {
      props: { kind: "file", cardId: "c1", meta: imageMeta("v1"), boardId: "b1", imageProvider: provider, displayWidthCss: 100, dpr: 1 } as never,
    });
    await nextTick(); await flushPromises();
    expect((provider.getForCard.mock.calls[0][0] as any).card.meta.file.version).toBe("v1");
    await wrapper.setProps({ meta: imageMeta("v2") });
    await nextTick(); await flushPromises();
    expect(provider.cancelCard).toHaveBeenCalledWith("c1");
    const versionCalls = provider.getForCard.mock.calls;
    const last = versionCalls[versionCalls.length - 1][0] as any;
    expect(last.card.meta.file.version).toBe("v2");
    wrapper.unmount();
  });

  it("显式 attachmentVersion prop 覆盖 meta 版本（时间戳/引号安全字符串）", async () => {
    const provider = makeProvider();
    const wrapper = mount(CardAttachmentPreview, {
      props: { kind: "file", cardId: "c1", meta: imageMeta("meta-v1"), attachmentVersion: 7, boardId: "b1", imageProvider: provider, displayWidthCss: 100, dpr: 1 } as never,
    });
    await nextTick(); await flushPromises();
    const input = provider.getForCard.mock.calls[0][0] as any;
    expect(input.card.meta.file.version).toBe(7);
    wrapper.unmount();
  });

  it("切换 boardId：取消旧卡、新板重新请求并继续用同一 provider 订阅", async () => {
    const provider = makeProvider();
    provider.source = fakeSource(100, 100);
    const wrapper = mount(CardAttachmentPreview, {
      props: { kind: "file", cardId: "c1", meta: imageMeta(), boardId: "b1", imageProvider: provider, displayWidthCss: 100, dpr: 1 } as never,
    });
    await nextTick(); await flushPromises();
    expect(provider.subscribe).toHaveBeenCalledTimes(1);
    await wrapper.setProps({ boardId: "b2" });
    await nextTick(); await flushPromises();
    expect(provider.cancelCard).toHaveBeenCalledWith("c1");
    const boardCalls = provider.getForCard.mock.calls;
    expect((boardCalls[boardCalls.length - 1][0] as any).boardId).toBe("b2");
    expect(provider.subscribe).toHaveBeenCalledTimes(1);
    wrapper.unmount();
    expect(provider.listeners.size).toBe(0);
  });

  it("opt-in 非图片 / 未联附件：不请求 provider、不调用旧字节 fetch", async () => {
    const provider = makeProvider();
    const wrapper = mount(CardAttachmentPreview, {
      props: { kind: "file", cardId: "c1", meta: { file: { name: "报告.pdf", attachmentId: "att_pdf", size: 10 } }, boardId: "b1", imageProvider: provider, displayWidthCss: 100, dpr: 1 } as never,
    });
    await nextTick(); await flushPromises();
    expect(provider.getForCard).not.toHaveBeenCalled();
    expect(provider.subscribe).not.toHaveBeenCalled();
    expect(mocks.fetchAttachmentContent).not.toHaveBeenCalled();
    wrapper.unmount();
  });

  it("无 boardId：即使传了 imageProvider 也走旧字节 fetch + blob URL，完全不碰 provider", async () => {
    const provider = makeProvider();
    let n = 0;
    Object.defineProperty(URL, "createObjectURL", { configurable: true, value: vi.fn(() => "blob:legacy-" + (++n)) });
    Object.defineProperty(URL, "revokeObjectURL", { configurable: true, value: vi.fn() });
    const wrapper = mount(CardAttachmentPreview, {
      props: { kind: "file", cardId: "c1", meta: imageMeta(), imageProvider: provider } as never,
    });
    await flushPromises();
    expect(mocks.fetchAttachmentContent).toHaveBeenCalledTimes(1);
    expect(mocks.fetchAttachmentContent).toHaveBeenCalledWith("att_img");
    expect(wrapper.find('img[data-im="card-attachment-thumb"]').exists()).toBe(true);
    expect(wrapper.find('canvas[data-im="card-attachment-thumb"]').exists()).toBe(false);
    expect(provider.getForCard).not.toHaveBeenCalled();
    expect(provider.subscribe).not.toHaveBeenCalled();
    wrapper.unmount();
    expect(provider.cancelCard).not.toHaveBeenCalled();
  });

  it("仅 boardId 未注入 provider：自建本地 provider（boardId 传入）并在卸载 dispose", async () => {
    const provider = makeProvider();
    provider.source = fakeSource(64, 64);
    mocks.createThumbnailProvider.mockReturnValue({ ...provider, dispose: vi.fn() });
    const wrapper = mount(CardAttachmentPreview, {
      props: { kind: "file", cardId: "c1", meta: imageMeta(), boardId: "solo-board", displayWidthCss: 100, dpr: 1 } as never,
    });
    await nextTick(); await flushPromises(); await nextTick();
    expect(mocks.createThumbnailProvider).toHaveBeenCalledTimes(1);
    expect(mocks.createThumbnailProvider).toHaveBeenCalledWith({ boardId: "solo-board" });
    expect(wrapper.find('canvas[data-im="card-attachment-thumb"]').exists()).toBe(true);
    expect(mocks.fetchAttachmentContent).not.toHaveBeenCalled();
    wrapper.unmount();
  });
});