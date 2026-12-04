/**
 * 输入区路径入口（对话页 0.3.6）：
 * - 占位符用简短的路径示例，不再写一句操作说明；
 * - Enter 提交 / Escape 收起（走统一 Esc 层级栈）；
 * - 验证失败后**保留原始输入**与路径行，修好即可直接重试；
 * - 「重新定位」失败同样保留输入与目标，重试仍走重新定位（不悄悄变成新增附件）。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount, type VueWrapper } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { nextTick } from "vue";

const mocks = vi.hoisted(() => ({
  sendTurn: vi.fn(async () => ({ ok: true, topic_id: null })),
  getSessionContext: vi.fn(async () => ({ topic_id: "", topic_name: null, anchor_fragment: null, messages: [] })),
  cancelTurn: vi.fn(async (id: string) => ({ ok: true, cancelled: true, turn_id: id })),
  prepareAttachment: vi.fn(),
  uploadAttachment: vi.fn(),
  removeAttachment: vi.fn(),
  retryAttachment: vi.fn(),
  waitUntilSettled: vi.fn(),
  pickLocalPath: vi.fn(),
  onPathDrop: vi.fn(),
  openAttachment: vi.fn(),
  relocateAttachment: vi.fn(),
  restorePendingAttachments: vi.fn(),
  savePendingAttachments: vi.fn(),
}));

vi.mock("../../services/api", () => ({
  api: {
    sendTurn: mocks.sendTurn,
    getSessionContext: mocks.getSessionContext,
    cancelTurn: mocks.cancelTurn,
  },
}));

vi.mock("../../services/attachments", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../services/attachments")>();
  return {
    ...actual,
    prepareAttachment: mocks.prepareAttachment,
    uploadAttachment: mocks.uploadAttachment,
    removeAttachment: mocks.removeAttachment,
    retryAttachment: mocks.retryAttachment,
    waitUntilSettled: mocks.waitUntilSettled,
    pickLocalPath: mocks.pickLocalPath,
    onPathDrop: mocks.onPathDrop,
    openAttachment: mocks.openAttachment,
    relocateAttachment: mocks.relocateAttachment,
    restorePendingAttachments: mocks.restorePendingAttachments,
    savePendingAttachments: mocks.savePendingAttachments,
    isDesktopShell: () => false,
  };
});

import Composer from "../Composer.vue";
import { useSessionStore } from "../../stores/session";
import type { AttachmentRef } from "../../services/attachments";

function ref(over: Partial<AttachmentRef> = {}): AttachmentRef {
  return {
    id: "att_1",
    name: "会议纪要.txt",
    sizeBytes: 2048,
    kind: "copy",
    display: "已保存副本",
    state: "prepared",
    error: null,
    ...over,
  };
}

function freshPinia() {
  const pinia = createPinia();
  setActivePinia(pinia);
  return pinia;
}

async function mountComposer() {
  // 挂到文档里：Esc 走统一的 window 捕获层级栈，真实事件会从输入框冒泡到 window。
  const w = mount(Composer, {
    attachTo: document.body,
    global: { plugins: [freshPinia()] },
  });
  await nextTick();
  return w;
}

async function openPathRow(w: VueWrapper) {
  await w.find(".attach-circle").trigger("click");
  await flushPromises();
  const item = w.findAll(".attach-menu-item").find((b) => b.text().includes("从路径添加"));
  expect(item, "回形针菜单里没有「从路径添加」").toBeTruthy();
  await item!.trigger("click");
  await flushPromises();
  expect(w.find(".path-input").exists()).toBe(true);
}

afterEach(() => {
  document.body.innerHTML = "";
});

beforeEach(() => {
  localStorage.clear();
  for (const key of Object.keys(mocks) as (keyof typeof mocks)[]) mocks[key].mockReset();
  mocks.savePendingAttachments.mockImplementation(() => undefined);
  mocks.restorePendingAttachments.mockResolvedValue({ items: [], dropped: [] } as never);
  mocks.pickLocalPath.mockResolvedValue(null as never);
  mocks.onPathDrop.mockResolvedValue(null as never);
  mocks.waitUntilSettled.mockImplementation(async (item: AttachmentRef) => item);
  mocks.relocateAttachment.mockImplementation((async (id: string) => ref({ id })) as never);
  mocks.prepareAttachment.mockImplementation(async (path: string) =>
    ref({ name: String(path).split(/[\\/]/).pop() || "a.txt" }),
  );
});

describe("路径入口：简短占位 + Enter / Escape", () => {
  it("路径输入用简短的路径示例（可访问名称仍是「本地文件路径」）", async () => {
    const w = await mountComposer();
    await openPathRow(w);
    const input = w.find(".path-input");
    expect(input.attributes("aria-label")).toBe("本地文件路径");
    const placeholder = input.attributes("placeholder") ?? "";
    expect(placeholder).toContain("D:");
    expect(placeholder.length).toBeLessThanOrEqual(24);
    // 不再写一整句操作说明
    expect(placeholder).not.toContain("桌面端");
    expect(placeholder).not.toContain("回车");
    w.unmount();
  });

  it("Escape 先收起回形针菜单，再收起路径行（不清除其它附件状态）", async () => {
    const w = await mountComposer();
    // 第一层：菜单
    await w.find(".attach-circle").trigger("click");
    await flushPromises();
    expect(w.find(".attach-menu").exists()).toBe(true);
    await w.find(".attach-circle").trigger("keydown", { key: "Escape" });
    await flushPromises();
    expect(w.find(".attach-menu").exists()).toBe(false);

    // 第二层：路径行
    await openPathRow(w);
    await w.find(".path-input").setValue("D:\\tmp\\a.txt");
    await w.find(".path-input").trigger("keydown", { key: "Escape" });
    await flushPromises();
    expect(w.find(".path-input").exists()).toBe(false);
    expect(mocks.prepareAttachment).not.toHaveBeenCalled();
    w.unmount();
  });

  it("空输入按 Enter 不提交、不报错，路径行保持打开", async () => {
    const w = await mountComposer();
    await openPathRow(w);
    await w.find(".path-input").trigger("keydown.enter");
    await flushPromises();
    expect(mocks.prepareAttachment).not.toHaveBeenCalled();
    expect(w.find(".path-input").exists()).toBe(true);
    expect(w.find(".attach-error").exists()).toBe(false);
    w.unmount();
  });
});

describe("路径入口：验证失败保留原始输入，可原地重试", () => {
  it("登记失败：路径行与原始输入都保留，修好后可直接重试成功", async () => {
    const w = await mountComposer();
    const path = "D:\\资料\\不存在.pdf";
    mocks.prepareAttachment.mockRejectedValueOnce(new Error("找不到这个文件"));
    await openPathRow(w);
    await w.find(".path-input").setValue(path);
    await w.find(".path-input").trigger("keydown.enter");
    await flushPromises();

    // 失败：如实说原因，且不要求用户重敲整条路径
    expect(w.find(".attach-error").text()).toContain("没有登记成功");
    expect(w.find(".attach-error").text()).toContain("找不到这个文件");
    const input = w.find(".path-input");
    expect(input.exists(), "失败后路径行必须保留").toBe(true);
    expect((input.element as HTMLInputElement).value).toBe(path);

    // 就地重试：成功后才收起路径行并出现待发附件
    mocks.prepareAttachment.mockImplementation(async (p: string) =>
      ref({ name: String(p).split(/[\\/]/).pop() || "a.txt" }),
    );
    await w.find(".path-input").trigger("keydown.enter");
    await flushPromises();
    await nextTick();
    expect(w.find(".path-input").exists()).toBe(false);
    expect(w.find(".chip").exists()).toBe(true);
    w.unmount();
  });

  it("重新定位失败：保留输入与「重新定位」目标，重试仍走重新定位", async () => {
    const w = await mountComposer();
    // 先造一条「文件不在原位」的附件，拿到重新定位入口
    mocks.waitUntilSettled.mockResolvedValueOnce(ref({ name: "丢了.txt", state: "missing" }));
    await openPathRow(w);
    await w.find(".path-input").setValue("D:\\tmp\\丢了.txt");
    await w.find(".path-input").trigger("keydown.enter");
    await flushPromises();
    await nextTick();
    expect(w.find(".chip").text()).toContain("文件不在原位");

    await w.find(".chip .act.locate").trigger("click");
    await flushPromises();
    expect(w.find(".path-input").exists(), "没有原生选择器时退回粘贴路径").toBe(true);
    // 重新定位模式下按钮文案是「重新定位」
    expect(w.findAll(".path-row button").map((b) => b.text())).toContain("重新定位");

    const newPath = "D:\\新位置\\丢了.txt";
    mocks.relocateAttachment.mockRejectedValueOnce(new Error("原文件仍不可读"));
    await w.find(".path-input").setValue(newPath);
    await w.find(".path-input").trigger("keydown.enter");
    await flushPromises();

    // 失败：原因如实显示，输入与目标都保留（按钮仍是「重新定位」）
    expect(w.find(".attach-error").text()).toContain("重新定位失败");
    expect((w.find(".path-input").element as HTMLInputElement).value).toBe(newPath);
    expect(w.findAll(".path-row button").map((b) => b.text())).toContain("重新定位");

    // 重试：仍然提交重新定位（不会退化成新增附件）
    mocks.relocateAttachment.mockResolvedValueOnce(ref({ id: "att_1", state: "prepared" }) as never);
    await w.find(".path-input").trigger("keydown.enter");
    await flushPromises();
    expect(mocks.relocateAttachment).toHaveBeenCalledTimes(2);
    expect(mocks.relocateAttachment).toHaveBeenLastCalledWith("att_1", newPath);
    expect(mocks.prepareAttachment).toHaveBeenCalledTimes(1); // 只有最初那条
    expect(w.find(".path-input").exists()).toBe(false);
    w.unmount();
  });
});
