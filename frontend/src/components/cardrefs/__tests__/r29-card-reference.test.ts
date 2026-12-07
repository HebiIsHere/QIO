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
  fetchCardArchives: vi.fn(),
  detachCardReference: vi.fn(async () => ({ ok: true, detached: true })),
  rebindCardReference: vi.fn(),
}));

vi.mock("../../../services/cardReferences", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../../services/cardReferences")>();
  return {
    ...actual,
    fetchCardReferenceDetail: mocks.fetchCardReferenceDetail,
    fetchCardArchives: mocks.fetchCardArchives,
    detachCardReference: mocks.detachCardReference,
    rebindCardReference: mocks.rebindCardReference,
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

/** 可改绑的归档列表：第 4 版可读、第 2 版已清理（不可选）、第 3 版是当前版本。 */
function archiveOptions() {
  return {
    boardId: "b1",
    cardId: "card_1",
    topicId: "t1",
    card: { exists: true, title: "课程笔记", currentVersion: 3 },
    archives: [
      {
        archiveId: "arc_4",
        cardId: "card_1",
        version: 4,
        title: "课程笔记",
        kind: "text",
        availability: "readable" as const,
        selectable: true,
        archivedAt: "2026-09-15T09:00:00Z",
        availabilityReason: "",
      },
      {
        archiveId: "arc_3",
        cardId: "card_1",
        version: 3,
        title: "课程笔记",
        kind: "text",
        availability: "readable" as const,
        selectable: true,
        archivedAt: "2026-09-14T09:00:00Z",
        availabilityReason: "",
      },
      {
        archiveId: "arc_2",
        cardId: "card_1",
        version: 2,
        title: "课程笔记",
        kind: "text",
        availability: "cleaned" as const,
        selectable: false,
        archivedAt: "2026-09-13T09:00:00Z",
        availabilityReason: "历史副本已清理",
      },
    ],
    total: 3,
  };
}

function rebindReceipt(over: Record<string, unknown> = {}) {
  return {
    ok: true,
    changed: true,
    deduped: false,
    refId: "ref_1",
    requestedRefId: "ref_1",
    messageId: "m1",
    previousArchiveId: "arc_1",
    archiveId: "arc_4",
    reference: { ...REF, archiveId: "arc_4", version: 4 },
    detail: detail({ archiveId: "arc_4", version: 4, content: "这是第四版正文", currentVersion: 4 }),
    ...over,
  };
}

beforeEach(() => {
  vi.clearAllMocks();
  mocks.detachCardReference.mockResolvedValue({ ok: true, detached: true });
  mocks.fetchCardArchives.mockResolvedValue(archiveOptions());
  mocks.rebindCardReference.mockResolvedValue(rebindReceipt());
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
    expect(w.find("[data-crp-rebind]").attributes("disabled")).toBeUndefined();
    await w.find("[data-crp-detach]").trigger("click");
    await flushPromises();
    expect(mocks.detachCardReference).toHaveBeenCalledWith("ref_1");
    const detached = w.emitted("detached") ?? [];
    expect(detached).toHaveLength(1);
    expect(detached[0][0]).toMatchObject({ refId: "ref_1" });
    w.unmount();
  });
});

describe("引用面板：改绑到其它版本", () => {
  async function openRebind(w: ReturnType<typeof mountPanel>) {
    await flushPromises();
    await w.find("[data-crp-more]").trigger("click");
    await w.find("[data-crp-rebind]").trigger("click");
    await flushPromises();
  }

  it("按需读取这张卡的历史版本：卡名 / 版号 / 可用状态；cleaned 与当前版本禁用", async () => {
    const w = mountPanel({ archiveId: "arc_3" });
    await openRebind(w);
    expect(mocks.fetchCardArchives).toHaveBeenCalledWith("b1", "card_1", "t1");
    const options = w.findAll("[data-crp-archive-option]");
    expect(options).toHaveLength(3);
    expect(options[0].text()).toContain("课程笔记 · 第 4 版");
    expect(options[0].text()).toContain("可读");
    expect(options[0].attributes("data-availability")).toBe("readable");
    // cleaned 如实标注并禁用
    expect(options[2].text()).toContain("已清理");
    expect(options[2].attributes("disabled")).toBeDefined();
    // 当前版本禁用（不重复改绑到同一版本）
    const current = w.find("[data-crp-archive-option][data-archive-id='arc_3']");
    expect(current.attributes("data-current")).toBe("true");
    expect(current.attributes("disabled")).toBeDefined();
    w.unmount();
  });

  it("改绑成功：用服务端回执更新侧栏详情并上报 rebound（只改这一条）", async () => {
    const w = mountPanel();
    await openRebind(w);
    await w.find("[data-crp-archive-option][data-archive-id='arc_4']").trigger("click");
    await flushPromises();

    expect(mocks.rebindCardReference).toHaveBeenCalledWith("ref_1", "arc_4");
    expect(w.find("[data-crp-version]").text()).toContain("第 4 版");
    expect(w.find("[data-crp-text]").exists()).toBe(true);
    expect(w.find("[data-crp-action-error]").exists()).toBe(false);
    expect(w.find("[data-crp-rebind-panel]").exists()).toBe(false);
    expect(w.find("[data-crp-action-note]").text()).toContain("已改绑到");
    const events = w.emitted("rebound") ?? [];
    expect(events).toHaveLength(1);
    expect(events[0][0]).toMatchObject({
      refId: "ref_1",
      previousArchiveId: "arc_1",
      reference: { refId: "ref_1", archiveId: "arc_4", version: 4 },
    });
    w.unmount();
  });

  it("改绑失败：保留原版本展示与可读错误，同一项可以重试成功", async () => {
    mocks.rebindCardReference
      .mockRejectedValueOnce(new Error("topic_mismatch: 这份归档不属于当前话题"))
      .mockResolvedValueOnce(rebindReceipt());
    const w = mountPanel();
    await openRebind(w);
    const option = w.find("[data-crp-archive-option][data-archive-id='arc_4']");
    await option.trigger("click");
    await flushPromises();

    expect(w.find("[data-crp-version]").text()).toContain("第 3 版");
    expect(w.find("[data-crp-action-error]").text()).toContain("topic_mismatch");
    expect(w.find("[data-crp-action-error]").text()).toContain("原引用保持不变");
    expect(w.emitted("rebound") ?? []).toHaveLength(0);
    // 列表还在、同一项可重试
    expect(w.find("[data-crp-rebind-panel]").exists()).toBe(true);
    await w.find("[data-crp-archive-option][data-archive-id='arc_4']").trigger("click");
    await flushPromises();
    expect(mocks.rebindCardReference).toHaveBeenCalledTimes(2);
    expect(w.find("[data-crp-version]").text()).toContain("第 4 版");
    expect((w.emitted("rebound") ?? [])).toHaveLength(1);
    w.unmount();
  });

  it("目标版本已被这条消息引用：去重提示，不改标签、不重复上报", async () => {
    mocks.rebindCardReference.mockResolvedValue(
      rebindReceipt({ changed: false, deduped: true, refId: "ref_existing" }),
    );
    const w = mountPanel();
    await openRebind(w);
    await w.find("[data-crp-archive-option][data-archive-id='arc_4']").trigger("click");
    await flushPromises();
    expect(w.find("[data-crp-action-note]").text()).toContain("已经引用了这个版本");
    expect(w.find("[data-crp-version]").text()).toContain("第 3 版");
    expect(w.emitted("rebound") ?? []).toHaveLength(0);
    expect(mocks.fetchCardReferenceDetail).toHaveBeenCalledTimes(2);
    w.unmount();
  });

  it("读取归档列表失败：给出可读原因与重试，原详情不受影响", async () => {
    mocks.fetchCardArchives
      .mockRejectedValueOnce(new Error("backend busy"))
      .mockResolvedValueOnce(archiveOptions());
    const w = mountPanel();
    await openRebind(w);
    expect(w.find("[data-crp-archives-error]").text()).toContain("backend busy");
    expect(w.find("[data-crp-version]").text()).toContain("第 3 版");
    await w.find("[data-crp-archives-retry]").trigger("click");
    await flushPromises();
    expect(mocks.fetchCardArchives).toHaveBeenCalledTimes(2);
    expect(w.findAll("[data-crp-archive-option]")).toHaveLength(3);
    w.unmount();
  });
});
