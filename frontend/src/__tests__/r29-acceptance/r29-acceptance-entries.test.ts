/**
 * R29-E 独立验收（新增，最小定向）：
 * - 引用侧栏没有切题按钮 / 话题选择入口（契约 §0：不新增切题按钮，切换只走既有审批）；
 * - 胶囊与引用侧栏仍只有既有的「引用展示 + 更多/关闭」动作。
 */
import { beforeEach, describe, expect, it, vi } from "vitest";
import { mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import CardReferenceChip from "../../components/CardReferenceChip.vue";
import CardReferencePanel from "../../components/cardrefs/CardReferencePanel.vue";
import type { CardReferenceDetail, CardReferenceSummary } from "../../services/cardReferences";

const mocks = vi.hoisted(() => ({
  fetchCardReferenceDetail: vi.fn(),
  detachCardReference: vi.fn(async () => ({ ok: true, detached: true })),
}));

vi.mock("../../services/cardReferences", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../services/cardReferences")>();
  return {
    ...actual,
    fetchCardReferenceDetail: mocks.fetchCardReferenceDetail,
    detachCardReference: mocks.detachCardReference,
  };
});

const REF: CardReferenceSummary = {
  refId: "ref_r29e_1",
  archiveId: "arc_r29e_1",
  cardId: "card_r29e_1",
  version: 7,
  title: "历史说明卡",
  kind: "text",
  availability: "readable",
};

function detail(over: Partial<CardReferenceDetail> = {}): CardReferenceDetail {
  return {
    ...REF,
    boardId: "b1",
    topicId: "t1",
    content: "第 7 版的历史正文",
    meta: {},
    material: {},
    file: { available: false, name: "", size: null, attachmentId: "", downloadUrl: "" },
    archivedAt: "2026-12-07T00:00:00Z",
    currentVersion: 8,
    cardExists: true,
    message: null,
    ...over,
  };
}

const STUBS = { PreviewTextPane: true, PreviewImageViewer: true, PreviewReader: true };

function mountPanel() {
  const pinia = createPinia();
  setActivePinia(pinia);
  mocks.fetchCardReferenceDetail.mockResolvedValue(detail());
  return mount(CardReferencePanel, {
    props: { refId: REF.refId, summary: REF },
    global: { plugins: [pinia], stubs: STUBS },
    attachTo: document.body,
  });
}

/** 切题类动作（契约 §0 禁止新增）——只看可见文案 / aria，不按 class 猜。 */
const SWITCH_WORDS = /切换话题|切到话题|转到话题|选择话题|新建话题|切换板面|下一话题|上一话题/;

function labelsOf(w: { findAll: (sel: string) => { text: () => string; attributes: (name: string) => string | undefined }[] }): string {
  return w
    .findAll("button, a, select, [role='button'], [role='menuitem']")
    .map((el) => String(el.text()) + " " + String(el.attributes("aria-label") ?? ""))
    .join(" ");
}

beforeEach(() => {
  vi.clearAllMocks();
  mocks.detachCardReference.mockResolvedValue({ ok: true, detached: true });
});

describe("R29-E 引用入口不新增切题按钮", () => {
  it("胶囊只有引用本身（没有话题切换动作）", () => {
    const w = mount(CardReferenceChip, { props: { reference: REF } });
    expect(labelsOf(w as never)).not.toMatch(SWITCH_WORDS);
    expect(w.text()).toContain("历史说明卡 · 第 7 版");
    w.unmount();
  });

  it("引用侧栏只有既有关闭/更多动作，没有切题按钮或话题选择入口", async () => {
    const w = mountPanel();
    await vi.waitFor(() => {
      expect(w.findAll("button").length).toBeGreaterThan(0);
    });
    expect(labelsOf(w as never)).not.toMatch(SWITCH_WORDS);
    expect(w.find("select").exists()).toBe(false);
    expect(w.findAll("button").some((b) => (b.attributes("aria-label") ?? "").includes("关闭引用预览"))).toBe(true);
    w.unmount();
  });
});