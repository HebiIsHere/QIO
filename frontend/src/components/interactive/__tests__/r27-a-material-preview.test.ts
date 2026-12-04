/**
 * PDF 04 / 契约 §2.3（A 组）：独立材料预览与卡面单一文件行。
 *
 * 验收：
 * 1. 卡面文件行只留一行事实：类型（全卡唯一一处）/ 文件名 / 可用状态 / 预览动作；
 *    文件大小、引用 id、来源、技术路径移入「材料详情」按需展开；
 * 2. 预览动作把**真实身份**（cardId + attachmentId）交给页面挂的独立预览宿主；
 * 3. 独立宿主只认 boardId + cardId + attachmentId：板面切换 / 卡片删除 / 材料更换都如实说明，
 *    绝不把另一份文件显示在这次请求上；
 * 4. 关闭只 emit close（页面负责把焦点还给原卡）；Esc 走共享层级栈关闭；
 * 5. 宿主用 CardInlinePreview 的 context="material" 契约，不碰聊天侧预览状态。
 */
import { beforeEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount, type VueWrapper } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { nextTick } from "vue";
import type { AttachmentRef } from "../../../services/attachments";

const mocks = vi.hoisted(() => ({
  getAttachment: vi.fn(),
  setAttachmentMaterialEnabled: vi.fn(),
  pickLocalSource: vi.fn(),
  relocateAttachment: vi.fn(),
}));

vi.mock("../../../services/attachments", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../../services/attachments")>();
  return {
    ...actual,
    getAttachment: mocks.getAttachment,
    setAttachmentMaterialEnabled: mocks.setAttachmentMaterialEnabled,
    pickLocalSource: mocks.pickLocalSource,
    relocateAttachment: mocks.relocateAttachment,
  };
});

import FileCardMaterialPanel from "../FileCardMaterialPanel.vue";
import MaterialPreviewHost from "../MaterialPreviewHost.vue";
import BoardCanvas from "../BoardCanvas.vue";
import { useInteractiveStore } from "../../../stores/interactive";
import { emptyState } from "../../../interactive/board";
import type { BoardCard, BoardState } from "../../../interactive/types";

const STAMP = "2026-12-05T00:00:00.000Z";

function ref(overrides: Partial<AttachmentRef> = {}): AttachmentRef {
  return {
    id: "att_1",
    name: "季度报告.docx",
    sizeBytes: 2048,
    kind: "reference",
    display: "引用本地文件",
    state: "ready",
    error: null,
    attachmentId: "att_1",
    filename: "季度报告.docx",
    mediaKind: "document",
    origin: "user_original",
    sourceKind: "desktop_path",
    availability: "available",
    referenceId: "ref_1",
    materialEnabled: true,
    userNote: "第三季度材料",
    ...overrides,
  };
}

const META = {
  name: "季度报告.docx",
  file: {
    name: "季度报告.docx",
    attachmentId: "att_1",
    size: 2048,
    referenceId: "ref_1",
    sourceKind: "desktop_path",
    origin: "user_original",
    availability: "available",
    materialEnabled: true,
    userNote: "第三季度材料",
  },
};

let pinia: ReturnType<typeof createPinia>;
let store: ReturnType<typeof useInteractiveStore>;

beforeEach(() => {
  for (const fn of Object.values(mocks)) fn.mockReset();
  mocks.getAttachment.mockResolvedValue(ref());
  pinia = createPinia();
  setActivePinia(pinia);
  store = useInteractiveStore();
  store.board = { ...emptyState("board_t") } as BoardState;
});

function mountPanel(): VueWrapper {
  return mount(FileCardMaterialPanel, {
    props: { cardId: "card_1", meta: META, attachmentId: "att_1", desktop: true },
    global: { plugins: [pinia] },
  });
}

describe("卡面文件行（PDF 04）", () => {
  it("一行里只有类型 / 文件名 / 可用状态 / 预览动作；大小与引用 id 在按需详情里", async () => {
    const w = mountPanel();
    await flushPromises();
    const row = w.get('[data-im="file-card-row"]');
    expect(row.attributes("data-availability")).toBe("available");
    expect(row.text()).toContain("文档");
    expect(row.text()).toContain("季度报告.docx");
    expect(row.text()).toContain("可用");
    expect(row.find('[data-im="file-card-preview"]').exists()).toBe(true);

    // 类型只出现一次（行上那一个标签）
    expect(w.findAll('[data-im="file-card-type"]')).toHaveLength(1);
    expect(row.text()).not.toContain("2.0 KB");
    // 文件大小 / 引用 id 在「材料详情」里按需展开
    const details = w.get('[data-im="file-card-details"]');
    expect(details.text()).toContain("2.0 KB");
    expect(details.text()).toContain("ref_1");
    w.unmount();
  });

  it("预览动作交出的身份是当前卡 + 当前附件，不是猜出来的 topicId", async () => {
    const w = mountPanel();
    await flushPromises();
    await w.get('[data-im="file-card-preview"]').trigger("click");
    expect(w.emitted("preview")?.[0]?.[0]).toEqual({ cardId: "card_1", attachmentId: "att_1" });
    w.unmount();
  });

  it("文件缺失：行上给「重新定位」而不是预览（不给假入口）", async () => {
    mocks.getAttachment.mockResolvedValue(ref({ availability: "missing", missingReason: "文件不在原位", state: "missing" }));
    const w = mountPanel();
    await flushPromises();
    const row = w.get('[data-im="file-card-row"]');
    expect(row.attributes("data-availability")).toBe("missing");
    expect(row.text()).toContain("缺失");
    expect(row.find('[data-im="file-card-preview"]').exists()).toBe(false);
    expect(row.find('[data-im="file-card-relocate-inline"]').exists()).toBe(true);
    w.unmount();
  });
});

/* ------------------------------------------------------------------ */
/* 独立预览宿主：身份校验 + 关闭 / Esc                                   */
/* ------------------------------------------------------------------ */

const CIP_STUB = {
  props: ["card", "active", "onClose", "context"],
  template: '<div data-im="stub-card-preview" :data-card-id="card.id" :data-context="context"></div>',
};

function mkCard(id: string, patch: Partial<BoardCard> = {}): BoardCard {
  return {
    id,
    kind: "file",
    content: "",
    meta: { ...META },
    x: 0,
    y: 0,
    w: 260,
    h: 170,
    checked: true,
    hidden: false,
    folded: false,
    bookmarked: false,
    deleted: false,
    createdAt: STAMP,
    updatedAt: STAMP,
    ...patch,
  };
}

function mountHost(request: { boardId: string; cardId: string; attachmentId: string | null }): VueWrapper {
  return mount(MaterialPreviewHost, {
    props: { request },
    global: { plugins: [pinia], stubs: { CardInlinePreview: CIP_STUB } },
    attachTo: document.body,
  });
}

describe("独立材料预览宿主", () => {
  it("身份匹配：用 context=material 的既有预览契约打开，标题是文件名", async () => {
    store.boardId = "board_t";
    store.board = { ...emptyState("board_t"), cards: [mkCard("f1")] } as BoardState;
    const w = mountHost({ boardId: "board_t", cardId: "f1", attachmentId: "att_1" });
    await flushPromises();
    const root = w.get('[data-im="material-preview-host"]');
    expect(root.attributes("data-unavailable")).toBe("0");
    expect(w.get('[data-im="material-preview-title"]').text()).toContain("季度报告.docx");
    const preview = w.get('[data-im="stub-card-preview"]');
    expect(preview.attributes("data-card-id")).toBe("f1");
    expect(preview.attributes("data-context")).toBe("material");
    w.unmount();
  });

  it("板面已经切换：不显示别人的材料，如实说明原因", async () => {
    store.boardId = "board_other";
    store.board = { ...emptyState("board_other"), cards: [mkCard("f1")] } as BoardState;
    const w = mountHost({ boardId: "board_t", cardId: "f1", attachmentId: "att_1" });
    await flushPromises();
    expect(w.get('[data-im="material-preview-host"]').attributes("data-unavailable")).toBe("1");
    expect(w.get('[data-im="material-preview-unavailable"]').text()).toContain("板面已经切换");
    expect(w.find('[data-im="stub-card-preview"]').exists()).toBe(false);
    w.unmount();
  });

  it("卡片已删除 / 材料已更换：都不冒充成功", async () => {
    store.boardId = "board_t";
    store.board = { ...emptyState("board_t"), cards: [mkCard("f1", { deleted: true })] } as BoardState;
    let w = mountHost({ boardId: "board_t", cardId: "f1", attachmentId: "att_1" });
    await flushPromises();
    expect(w.get('[data-im="material-preview-unavailable"]').text()).toContain("不在当前板面");
    w.unmount();

    store.boardId = "board_t";
    store.board = { ...emptyState("board_t"), cards: [mkCard("f1")] } as BoardState;
    w = mountHost({ boardId: "board_t", cardId: "f1", attachmentId: "att_old" });
    await flushPromises();
    expect(w.get('[data-im="material-preview-unavailable"]').text()).toContain("材料已经更换");
    w.unmount();
  });

  it("关闭按钮 / Esc 都只 emit close；打开后焦点在关闭按钮", async () => {
    store.boardId = "board_t";
    store.board = { ...emptyState("board_t"), cards: [mkCard("f1")] } as BoardState;
    const w = mountHost({ boardId: "board_t", cardId: "f1", attachmentId: "att_1" });
    await flushPromises();
    expect(document.activeElement).toBe(w.get('[data-im="material-preview-close"]').element);
    await w.get('[data-im="material-preview-close"]').trigger("click");
    expect(w.emitted("close")).toHaveLength(1);

    window.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true, cancelable: true }));
    await nextTick();
    expect(w.emitted("close")?.length).toBe(2);
    w.unmount();
  });
});

/* ------------------------------------------------------------------ */
/* 画布 → 页面：material-preview 事件 + focusCard                        */
/* ------------------------------------------------------------------ */

describe("画布接线", () => {
  it("卡面预览事件带上当前 boardId，由页面挂宿主", async () => {
    store.boardId = "board_t";
    store.board = { ...emptyState("board_t"), cards: [mkCard("f1")] } as BoardState;
    const w = mount(BoardCanvas, { attachTo: document.body });
    await flushPromises();
    await flushPromises();
    await w.get('[data-im="file-card-preview"]').trigger("click");
    await nextTick();
    const emitted = w.emitted("material-preview");
    expect(emitted?.[0]?.[0]).toEqual({ boardId: "board_t", cardId: "f1", attachmentId: "att_1" });
    w.unmount();
  });

  it("focusCard：把卡片带进视野并把焦点放回卡片；卡片不在时返回 false", async () => {
    store.boardId = "board_t";
    store.board = { ...emptyState("board_t"), cards: [mkCard("f1")] } as BoardState;
    const w = mount(BoardCanvas, { attachTo: document.body });
    await flushPromises();
    const exposed = w.vm as unknown as { focusCard: (id: string) => boolean };
    expect(exposed.focusCard("f1")).toBe(true);
    const cardEl = w.get('[data-im="card"]').element as HTMLElement;
    expect(document.activeElement).toBe(cardEl);
    expect(cardEl.getAttribute("tabindex")).toBe("-1");
    expect(exposed.focusCard("nope")).toBe(false);
    w.unmount();
  });
});
