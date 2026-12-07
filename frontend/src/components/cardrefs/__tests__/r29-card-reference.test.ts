/**
 * R29 C2：卡片引用胶囊 + 引用侧栏的定向用例（契约 §3.3 / 任务 §2、§4）。
 *
 * 守的线：
 * - 胶囊：Enter / Space 都能打开，文案是「卡名 · 第 N 版」；
 * - 面板四种状态各自可见且互斥：loading / readable / retryable / cleaned；
 * - cleaned 只显示历史标题，预览与下载一律不出现（不给假按钮）；
 * - retryable 能重试，而且重试后真的重新请求；
 * - 关闭后焦点回到触发胶囊（键盘用户不会掉到 body）；
 * - 「更多 → 移除这条引用」调用真实 detachCardReference 并上报 detached。
 */
import { beforeEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import CardReferenceChip from "../../CardReferenceChip.vue";
import CardReferencePanel from "../CardReferencePanel.vue";
import type { CardReferenceDetail, CardReferenceSummary } from "../../../services/cardReferences";

const mocks = vi.hoisted(() => ({
  fetchCardReferenceDetail: vi.fn(),
  detachCardReference: vi.fn(async () => ({ ok: true, detached: true })),
}));

vi.mock("../../../services/cardReferences", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../../services/cardReferences")>();
  return {
    ...actual,
    fetchCardReferenceDetail: mocks.fetchCardReferenceDetail,
    detachCardReference: mocks.detachCardReference,
  };
});

const REF: CardReferenceSummary = {
  refId: "ref_1",
  archiveId: "arc_1",
  cardId: "card_1",
  version: 3,
  title: "课程笔记",
  kind: "text",
  availability: "readable",
};

function detail(over: Partial<CardReferenceDetail> = {}): CardReferenceDetail {
  return {
    ...REF,
    boardId: "b1",
    topicId: "t1",
    content: "这是一段归档正文",
    meta: {},
    material: {},
    file: { available: false, name: "", size: null, attachmentId: "", downloadUrl: "" },
    archivedAt: "2026-09-14T09:00:00Z",
    currentVersion: 3,
    cardExists: true,
    message: null,
    ...over,
  };
}

const STUBS = { PreviewTextPane: true, PreviewImageViewer: true, PreviewReader: true };

function mountPanel(over: Partial<CardReferenceDetail> = {}, props: Record<string, unknown> = {}) {
  const pinia = createPinia();
  setActivePinia(pinia);
  mocks.fetchCardReferenceDetail.mockResolvedValue(detail(over));
  return mount(CardReferencePanel, {
    props: { refId: REF.refId, summary: REF, ...props },
    global: { plugins: [pinia], stubs: STUBS },
  });
}

beforeEach(() => {
  vi.clearAllMocks();
  mocks.detachCardReference.mockResolvedValue({ ok: true, detached: true });
});

describe("卡片引用胶囊", () => {
  it("文案是「卡名 · 第 N 版」，Enter / Space 都能打开", async () => {
    const w = mount(CardReferenceChip, { props: { reference: REF } });
    expect(w.text()).toContain("课程笔记 · 第 3 版");
    expect(w.attributes("role")).toBe("button");
    expect(w.attributes("tabindex")).toBe("0");

    await w.trigger("keydown", { key: "Enter" });
    await w.trigger("keydown", { key: " " });
    const events = w.emitted("open") ?? [];
    expect(events).toHaveLength(2);
    expect(events[0][0]).toMatchObject({ refId: "ref_1", version: 3 });
  });

  it("cleaned 的历史引用仍可打开，但如实标注已清理", async () => {
    const w = mount(CardReferenceChip, {
      props: { reference: { ...REF, availability: "cleaned" } },
    });
    expect(w.attributes("data-availability")).toBe("cleaned");
    expect(w.find("[data-state='cleaned']").text()).toContain("已清理");
    await w.trigger("keydown", { key: "Enter" });
    expect(w.emitted("open")).toHaveLength(1);
  });
});

describe("引用面板：四种状态", () => {
  it("loading：读取中，什么都不假装", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    mocks.fetchCardReferenceDetail.mockReturnValue(new Promise(() => {}));
    const w = mount(CardReferencePanel, {
      props: { refId: REF.refId, summary: REF },
      global: { plugins: [pinia], stubs: STUBS },
    });
    expect(w.find("[data-crp-loading]").exists()).toBe(true);
    expect(w.find("[data-crp-text]").exists()).toBe(false);
    expect(w.find("[data-crp-download]").exists()).toBe(false);
    w.unmount();
  });

  it("readable：默认展示当时版本的正文（标题与版号来自真实详情）", async () => {
    const w = mountPanel();
    await flushPromises();
    expect(w.attributes("data-state")).toBe("readable");
    expect(w.find("[data-crp-title]").text()).toContain("课程笔记");
    expect(w.find("[data-crp-version]").text()).toContain("第 3 版");
    expect(w.find("[data-crp-text]").exists()).toBe(true);
    expect(w.find("[data-crp-retryable]").exists()).toBe(false);
    expect(w.find("[data-crp-cleaned]").exists()).toBe(false);
    w.unmount();
  });

  it("retryable：说明临时读不到并可重试（重试真的再请求一次）", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    mocks.fetchCardReferenceDetail.mockRejectedValueOnce(new Error("backend busy"));
    mocks.fetchCardReferenceDetail.mockResolvedValueOnce(detail());
    const w = mount(CardReferencePanel, {
      props: { refId: REF.refId, summary: REF },
      global: { plugins: [pinia], stubs: STUBS },
    });
    await flushPromises();
    expect(w.attributes("data-state")).toBe("retryable");
    expect(w.find("[data-crp-retryable]").text()).toContain("backend busy");
    expect(w.find("[data-crp-retry]").exists()).toBe(true);
    expect(w.find("[data-crp-download]").exists()).toBe(false);

    await w.find("[data-crp-retry]").trigger("click");
    await flushPromises();
    expect(mocks.fetchCardReferenceDetail).toHaveBeenCalledTimes(2);
    expect(w.attributes("data-state")).toBe("readable");
    w.unmount();
  });

  it("cleaned：只显示历史标题，预览与下载都被禁用（按钮不出现）", async () => {
    const w = mountPanel({ availability: "cleaned", content: "这段正文已经不存在" });
    await flushPromises();
    expect(w.attributes("data-state")).toBe("cleaned");
    expect(w.find("[data-crp-cleaned]").exists()).toBe(true);
    expect(w.find("[data-crp-cleaned]").text()).toContain("课程笔记");
    expect(w.find("[data-crp-text]").exists()).toBe(false);
    expect(w.find("[data-crp-download]").exists()).toBe(false);
    expect(w.find("[data-crp-download-link]").exists()).toBe(false);
    expect(w.find("[data-crp-expand]").exists()).toBe(false);
    w.unmount();
  });
});

describe("引用面板：焦点与移除", () => {
  it("关闭（卸载）后焦点回到触发胶囊", async () => {
    const trigger = document.createElement("button");
    trigger.type = "button";
    trigger.textContent = "触发";
    document.body.appendChild(trigger);
    trigger.focus();
    expect(document.activeElement).toBe(trigger);

    const w = mountPanel({}, { attachTo: document.body });
    await flushPromises();
    w.unmount();
    expect(document.activeElement).toBe(trigger);
    trigger.remove();
  });

  it("「更多 → 移除这条引用」调用 detachCardReference 并上报 detached", async () => {
    const w = mountPanel();
    await flushPromises();
    await w.find("[data-crp-more]").trigger("click");
    expect(w.find("[data-crp-rebind]").attributes("disabled")).toBeDefined();
    await w.find("[data-crp-detach]").trigger("click");
    await flushPromises();
    expect(mocks.detachCardReference).toHaveBeenCalledWith("ref_1");
    const detached = w.emitted("detached") ?? [];
    expect(detached).toHaveLength(1);
    expect(detached[0][0]).toMatchObject({ refId: "ref_1" });
    w.unmount();
  });
});
