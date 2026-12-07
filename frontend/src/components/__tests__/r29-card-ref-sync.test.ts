/**
 * R29-C：引用移除 / 改绑后的消息同步（定向）。
 *
 * 守的线：
 * - MessageStream 的 @detached 按**准确 refId** 从当前消息里移除这一条；
 *   同一条消息的其它引用、消息文本、别的消息都不动；
 * - 焦点：原触发胶囊消失后移回所属消息（不掉到 body）；
 * - 迟到 / 正在渲染的历史读取（loadHistory / loadOlderHistory）按 refId 丢弃已移除引用；
 * - 改绑成功用服务端回执就地更新标签；迟到的旧版本读取不把标签退回旧版本。
 */
import { beforeEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { nextTick } from "vue";
import MessageStream from "../MessageStream.vue";
import CardReferencePanel from "../cardrefs/CardReferencePanel.vue";
import { useSessionStore, type StreamMessage } from "../../stores/session";
import type { CardReferenceSummary } from "../../services/cardReferences";

const mocks = vi.hoisted(() => ({
  getSessionContext: vi.fn(),
  getSessionMessagesBefore: vi.fn(),
  fetchCardReferenceDetail: vi.fn(),
  detachCardReference: vi.fn(async () => ({ ok: true, detached: true })),
  fetchCardArchives: vi.fn(),
  rebindCardReference: vi.fn(),
}));

vi.mock("../../services/api", () => ({
  api: {
    getSessionContext: mocks.getSessionContext,
    getSessionMessagesBefore: mocks.getSessionMessagesBefore,
    sendTurn: vi.fn(async () => ({ ok: true })),
  },
}));

vi.mock("../../services/cardReferences", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../services/cardReferences")>();
  return {
    ...actual,
    fetchCardReferenceDetail: mocks.fetchCardReferenceDetail,
    detachCardReference: mocks.detachCardReference,
    fetchCardArchives: mocks.fetchCardArchives,
    rebindCardReference: mocks.rebindCardReference,
  };
});

/** jsdom 没有布局：与既有 MessageStream 用例同一套确定性虚拟列表替身。 */
vi.mock("@tanstack/vue-virtual", async () => {
  const { computed } = await import("vue");
  return {
    useVirtualizer: (options: { value?: { count?: number } }) =>
      computed(() => {
        const count = Number(options.value?.count ?? 0);
        return {
          getTotalSize: () => count * 180,
          getVirtualItems: () =>
            Array.from({ length: count }, (_, index) => ({
              index,
              key: index,
              start: index * 180,
              size: 180,
            })),
          measureElement: () => undefined,
          scrollToIndex: () => undefined,
        };
      }),
  };
});

const REF_1: CardReferenceSummary = {
  refId: "ref_1",
  archiveId: "arc_1",
  cardId: "card_1",
  version: 2,
  title: "课程笔记",
  kind: "text",
  availability: "readable",
};
const REF_2: CardReferenceSummary = {
  refId: "ref_2",
  archiveId: "arc_2",
  cardId: "card_2",
  version: 7,
  title: "会议纪要",
  kind: "text",
  availability: "readable",
};

function message(over: Partial<StreamMessage> & { role: StreamMessage["role"] }): StreamMessage {
  return {
    id: "m1",
    content: "原消息文本",
    contentType: "text",
    createdAt: "2026-09-14T09:00:00Z",
    ...over,
  } as StreamMessage;
}

function withRefs(msg: StreamMessage, refs = [REF_1, REF_2]): StreamMessage {
  return { ...msg, cardRefs: refs } as unknown as StreamMessage;
}

function historyRow(id: string, refs: CardReferenceSummary[]) {
  return {
    id,
    role: "user",
    content: "历史正文",
    content_type: "text",
    created_at: "2026-09-14T09:00:00Z",
    turn_id: "turn_1",
    cardRefs: refs,
  };
}

function mountStream() {
  const pinia = createPinia();
  setActivePinia(pinia);
  const session = useSessionStore();
  const w = mount(MessageStream, {
    attachTo: document.body,
    global: {
      plugins: [pinia],
      stubs: { PreviewTextPane: true, PreviewImageViewer: true, PreviewReader: true },
    },
  });
  return { w, session };
}

async function openPanel(w: ReturnType<typeof mount>) {
  await w.find(".card-ref-chip[data-ref-id='ref_1']").trigger("click");
  await flushPromises();
  return w.findComponent(CardReferencePanel);
}

beforeEach(() => {
  vi.clearAllMocks();
  mocks.fetchCardReferenceDetail.mockResolvedValue({
    ...REF_1,
    boardId: "b1",
    topicId: "t1",
    content: "正文",
    meta: {},
    material: {},
    file: { available: false, name: "", size: null, attachmentId: "", downloadUrl: "" },
    archivedAt: "2026-09-14T09:00:00Z",
    currentVersion: 2,
    cardExists: true,
    message: null,
  });
  mocks.detachCardReference.mockResolvedValue({ ok: true, detached: true });
  mocks.getSessionContext.mockResolvedValue({
    topic_id: "t1",
    topic_name: "话题",
    anchor_fragment: null,
    messages: [],
  });
  mocks.getSessionMessagesBefore.mockResolvedValue({
    messages: [],
    has_more: false,
    next_before: null,
  });
});

describe("MessageStream：移除引用后的消息同步", () => {
  it("只按 refId 去掉这一条；同消息其它引用与消息文本保留，焦点回所属消息", async () => {
    const { w, session } = mountStream();
    session.messages = [withRefs(message({ id: "m1", role: "user" }))];
    await nextTick();
    await nextTick();
    expect(w.findAll(".card-ref-chip")).toHaveLength(2);

    const panel = await openPanel(w);
    expect(panel.exists()).toBe(true);
    // 真实面板：更多 → 移除这条引用（服务端成功后才上报 detached）
    const more = document.querySelector("[data-crp-more]") as HTMLElement;
    more.click();
    await nextTick();
    const detach = document.querySelector("[data-crp-detach]") as HTMLElement;
    detach.click();
    await flushPromises();
    await nextTick();

    expect(mocks.detachCardReference).toHaveBeenCalledWith("ref_1");
    expect(w.find(".card-ref-chip[data-ref-id='ref_1']").exists()).toBe(false);
    expect(w.find(".card-ref-chip[data-ref-id='ref_2']").text()).toContain("会议纪要");
    expect(session.messages[0].cardRefs?.map((ref) => ref.refId)).toEqual(["ref_2"]);
    expect(w.text()).toContain("原消息文本");
    expect(w.find("[data-message-id='m1']").exists()).toBe(true);
    expect(document.activeElement).toBe(w.find("[data-message-id='m1']").element);
    expect(document.activeElement).not.toBe(document.body);
    w.unmount();
  });

  it("迟到 / 正在渲染的历史读取按 refId 丢弃已移除引用（其它引用仍在）", async () => {
    const { session } = mountStream();
    mocks.getSessionContext.mockResolvedValue({
      topic_id: "t1",
      topic_name: "话题",
      anchor_fragment: null,
      messages: [historyRow("m1", [REF_1, REF_2])],
    });
    // 用户先在当前页面移除了 ref_1（服务端已 detach），随后一份更早发起的历史读取才返回
    session.dropCardReference("ref_1");
    await session.loadHistory();
    expect(session.messages).toHaveLength(1);
    expect(session.messages[0].cardRefs?.map((ref) => ref.refId)).toEqual(["ref_2"]);

    // 向上补页同样过滤：旧分页里仍带着 ref_1，也不许回填
    session.messages = [];
    session.historyCursor = "cursor_1";
    session.historyHasMore = true;
    mocks.getSessionMessagesBefore.mockResolvedValue({
      messages: [historyRow("m_old", [REF_1, REF_2])],
      has_more: false,
      next_before: null,
    });
    await session.loadOlderHistory();
    const older = session.messages.find((item) => item.id === "m_old");
    expect(older?.cardRefs?.map((ref) => ref.refId)).toEqual(["ref_2"]);
  });

  it("改绑成功：按服务端回执就地更新标签，不新增第二条引用", async () => {
    const { w, session } = mountStream();
    session.messages = [withRefs(message({ id: "m1", role: "user" }), [REF_1, REF_2])];
    await nextTick();
    await nextTick();

    const panel = await openPanel(w);
    panel.vm.$emit("rebound", {
      refId: "ref_1",
      previousArchiveId: "arc_1",
      reference: { ...REF_1, archiveId: "arc_5", version: 5 },
    });
    await nextTick();
    await nextTick();

    const chips = w.findAll(".card-ref-chip");
    expect(chips).toHaveLength(2);
    expect(w.find(".card-ref-chip[data-ref-id='ref_1']").text()).toContain("第 5 版");
    expect(w.find(".card-ref-chip[data-ref-id='ref_2']").text()).toContain("第 7 版");
    expect(session.messages[0].cardRefs?.find((ref) => ref.refId === "ref_1")?.version).toBe(5);
    w.unmount();
  });

  it("改绑后迟到的旧版本读取不把标签退回旧版", async () => {
    const { session } = mountStream();
    session.rebaseCardReference("ref_1", { ...REF_1, archiveId: "arc_5", version: 5 });
    mocks.getSessionContext.mockResolvedValue({
      topic_id: "t1",
      topic_name: "话题",
      anchor_fragment: null,
      messages: [historyRow("m1", [REF_1, REF_2])],
    });
    await session.loadHistory();
    const ref = session.messages[0].cardRefs?.find((item) => item.refId === "ref_1");
    expect(ref?.version).toBe(5);
    expect(ref?.archiveId).toBe("arc_5");
    expect(session.messages[0].cardRefs?.map((item) => item.refId)).toEqual([
      "ref_1",
      "ref_2",
    ]);
  });
});
