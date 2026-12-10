/**
 * 输入区「粘贴路径 → 重新定位」回退（2026-12-09 改版后仍存在的行为）。
 *
 * 改版后回形针（.attach-circle）不再展开菜单：「从路径添加」与路径行作为
 * 「新增附件」的入口已随菜单删除（相关用例见 Composer.test.ts 的说明）。
 * 但浏览器里对一条文件不在原位的附件点「重新定位」时，没有原生选择器仍会
 * 退回「粘贴真实路径」（Composer.relocateOne），并保留既有语义：
 * 失败后**保留原始输入**与「重新定位」目标，修好后可直接回车重试，
 * 重试仍走重新定位（不会悄悄变成新增附件）。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount, type VueWrapper } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";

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
  // 挂到文档里：Esc / 焦点路径都走真实 DOM。
  const w = mount(Composer, {
    attachTo: document.body,
    global: { plugins: [freshPinia()] },
  });
  await flushPromises();
  return w;
}

/** 浏览器回退入口：把文件塞进 input[type=file] 再触发 change。 */
async function chooseFiles(w: VueWrapper, ...names: string[]) {
  const input = w.find("input.file-input");
  Object.defineProperty(input.element, "files", {
    value: names.map((name) => new File(["x"], name)),
    configurable: true,
  });
  await input.trigger("change");
  await flushPromises();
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
  mocks.uploadAttachment.mockImplementation(async (file: File) => ref({ name: file.name, state: "prepared" }));
  mocks.prepareAttachment.mockImplementation(async (path: string) =>
    ref({ name: String(path).split(/[\\/]/).pop() || "a.txt" }),
  );
});

describe("路径行（重新定位回退）：失败保留原始输入，可原地重试", () => {
  it("重新定位失败：保留输入与「重新定位」目标，重试仍走重新定位", async () => {
    const w = await mountComposer();
    // 先造一条「文件不在原位」的附件，拿到重新定位入口（不需要已删除的「从路径添加」菜单）。
    mocks.uploadAttachment.mockResolvedValueOnce(ref({ name: "丢了.txt", state: "missing" }));
    await chooseFiles(w, "丢了.txt");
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
    expect(mocks.prepareAttachment, "路径只用于重新定位，不再作为新增附件登记").not.toHaveBeenCalled();
    expect(w.find(".path-input").exists()).toBe(false);
    w.unmount();
  });
});
