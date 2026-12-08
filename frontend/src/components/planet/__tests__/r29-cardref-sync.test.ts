/**
 * R29-C（引用同步接续）：管理区改绑 / 移除后的**跨页**同步。
 *
 * 用户实测的断链（fee686f 上复现）：
 * - 聊天里加载了带卡片引用的历史消息（引用第 3 版）；
 * - 打开星球页，在讨论记录的引用面板里把同一条引用改绑到第 4 版 —— 星球页立刻变，
 *   关掉星球回到聊天，原消息仍然显示第 3 版；
 * - 移除同理：星球页的胶囊消失，聊天的胶囊还在。
 *
 * 根因：ManagementArea 的 @rebound / @detached 只更新了 MemoryTab 的本地列表，
 * 没有像 MessageStream 那样落到共享的 session store（rebaseCardReference /
 * dropCardReference）。聊天读的是 store，所以看不到这次改动。
 *
 * 这里预先加载聊天消息，再走**真实的** ManagementArea 事件处理路径（点胶囊 → 引用面板
 * 上报 rebound / detached），同时断言星球记录与共享会话状态。
 */
import { beforeEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { nextTick } from "vue";
import ManagementArea from "../ManagementArea.vue";
import MemoryTab from "../MemoryTab.vue";
import { useSessionStore, type StreamMessage } from "../../../stores/session";
import type { TopicDetail, TopicFingerprint } from "../../../services/api";
import type { CardReferenceSummary } from "../../../services/cardReferences";

const mocks = vi.hoisted(() => ({
  apiMock: {
    listTopics: vi.fn<() => Promise<{ topics: TopicFingerprint[] }>>(async () => ({ topics: [] })),
    getTopicDetail: vi.fn<(id: string) => Promise<TopicDetail>>(async () => ({}) as TopicDetail),
    fragmentMessages: vi.fn(async (_id: string, offset = 0, limit = 20) => ({
      fragment_id: _id,
      topic_id: "t1",
      total: 0,
      offset,
      limit,
      messages: [] as {
        id: string;
        role: string;
        content: string;
        content_type: string;
        created_at: string;
        cardRefs?: CardReferenceSummary[];
      }[],
    })),
  },
  // 真实引用面板的行为在 cardrefs/__tests__ 里；这里只把它当成「成功回执的上报者」，
  // 由测试从**面板收到的 props.refId** 原样 emit，模拟服务端确认后的既有路径。
  fetchCardReferenceDetail: vi.fn(),
}));

vi.mock("../../../services/api", () => ({ api: mocks.apiMock }));
vi.mock("../../../services/cardReferences", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../../services/cardReferences")>();
  return { ...actual, fetchCardReferenceDetail: mocks.fetchCardReferenceDetail };
});

/**
 * 引用面板替身：emit 的 refId 取自**管理区传下来的真实 refId**，
 * 与真实面板（emit("rebound", { refId: props.refId, ... })）同一口径。
 */
const CardRefPanelStub = {
  props: { refId: { type: String, default: "" } },
  emits: ["close", "detached", "rebound"],
  template: `<div data-crp-stub="1">
    <button
      data-crp-detach-stub
      type="button"
      @click="$emit('detached', { refId })"
    >移除</button>
    <button
      data-crp-rebound-stub
      type="button"
      @click="$emit('rebound', {
        refId,
        previousArchiveId: 'arc_3',
        reference: { refId, archiveId: 'arc_4', cardId: 'card_1', version: 4, title: '课程笔记', kind: 'text', availability: 'readable' },
      })"
    >改绑到第 4 版</button>
  </div>`,
};

/** 聊天里那条历史消息携带的引用：第 3 版 + 另一条无关引用（移除时它必须留下）。 */
const REF_V3: CardReferenceSummary = {
  refId: "ref_1",
  archiveId: "arc_3",
  cardId: "card_1",
  version: 3,
  title: "课程笔记",
  kind: "text",
  availability: "readable",
};
const REF_OTHER: CardReferenceSummary = {
  refId: "ref_2",
  archiveId: "arc_7",
  cardId: "card_2",
  version: 7,
  title: "会议纪要",
  kind: "text",
  availability: "readable",
};

const TOPIC: TopicFingerprint = {
  topic_id: "t1",
  title: "话题 A",
  keywords: [],
  fragment_count: 1,
  last_activity: null,
  summary_preview: null,
};

const DETAIL: TopicDetail = {
  topic_id: "t1",
  name: "话题 A",
  summary: "一句摘要",
  keywords: [],
  last_activity: "2026-09-14T09:00:00Z",
  message_count: 1,
  fragments: [
    {
      fragment_id: "f1",
      summary: "最近一段",
      closed_at: null,
      created_at: "2026-09-14T07:00:00Z",
      message_count: 1,
    },
  ],
  entities: [],
  knowledge: [],
};

function chatMessage(id: string, refs: CardReferenceSummary[]): StreamMessage {
  return {
    id,
    role: "user",
    content: "这条消息引用了一张卡",
    contentType: "text",
    createdAt: "2026-09-14T08:00:00Z",
    cardRefs: refs.map((reference) => ({ ...reference })),
  } as StreamMessage;
}

/** 共享会话状态里的引用们（聊天渲染读的就是这一份）。 */
function chatRefs(session: ReturnType<typeof useSessionStore>, messageId: string) {
  const message = session.messages.find((item) => item.id === messageId);
  return (message?.cardRefs ?? []).map((reference) => ({
    refId: reference.refId,
    version: reference.version,
    archiveId: reference.archiveId,
    title: reference.title,
  }));
}

async function mountArea() {
  const pinia = createPinia();
  setActivePinia(pinia);
  const session = useSessionStore();
  // 用户先在聊天里加载了这条消息（引用第 3 版 + 另一条引用）
  session.messages = [chatMessage("msg_1", [REF_V3, REF_OTHER])];
  const w = mount(ManagementArea, {
    props: {},
    attachTo: document.body,
    global: {
      plugins: [pinia],
      stubs: { CardReferencePanel: CardRefPanelStub },
    },
  });
  await flushPromises();
  return { w, session };
}

/** 星球页：话题 → 讨论记录 → 点开第 3 版那条引用（走真实的事件链）。 */
async function openCardRefView(w: ReturnType<typeof mount>) {
  await w.find("[data-topic-id='t1']").trigger("click");
  await flushPromises();
  await w.find(".mt-open-record").trigger("click");
  await flushPromises();
  const chip = w.find("[data-test='memory-card-refs'] .card-ref-chip[data-ref-id='ref_1']");
  expect(chip.exists()).toBe(true);
  await chip.trigger("click");
  await flushPromises();
}

function memoryChipTexts(w: ReturnType<typeof mount>): string[] {
  return w.findAll("[data-test='memory-card-refs'] .card-ref-chip").map((chip) => chip.text());
}

/** 让一次「继续读取」停在半路：先拿到响应控制权，模拟请求发出后用户又做了别的操作。 */
function deferNextPage() {
  let release: (() => void) | null = null;
  const gate = new Promise<void>((resolve) => {
    release = resolve;
  });
  return {
    wait: gate,
    release: () => release?.(),
  };
}

beforeEach(() => {
  vi.clearAllMocks();
  mocks.apiMock.listTopics.mockResolvedValue({ topics: [TOPIC] });
  mocks.apiMock.getTopicDetail.mockResolvedValue(DETAIL);
  mocks.apiMock.fragmentMessages.mockImplementation(async (id: string, offset = 0, limit = 20) => ({
    fragment_id: id,
    topic_id: "t1",
    total: 1,
    offset,
    limit,
    messages: [
      {
        id: "msg_1",
        role: "user",
        content: "这条消息引用了一张卡",
        content_type: "text",
        created_at: "2026-09-14T08:00:00Z",
        cardRefs: [{ ...REF_V3 }, { ...REF_OTHER }],
      },
    ],
  }));
  mocks.fetchCardReferenceDetail.mockResolvedValue({
    ...REF_V3,
    boardId: "b1",
    topicId: "t1",
    content: "正文",
    meta: {},
    material: {},
    file: { available: false, name: "", size: null, attachmentId: "", downloadUrl: "" },
    archivedAt: "2026-09-14T09:00:00Z",
    currentVersion: 4,
    cardExists: true,
    message: null,
  });
});

describe("星球页改绑：共享会话状态与已加载聊天同步", () => {
  it("改绑第 3 版到第 4 版后，星球记录与已加载聊天都显示第 4 版", async () => {
    const { w, session } = await mountArea();
    await openCardRefView(w);
    expect(w.attributes("data-view")).toBe("cardref");

    // 引用面板上报服务端确认的改绑回执（真实事件路径）
    await w.find("[data-crp-rebound-stub]").trigger("click");
    await flushPromises();
    await nextTick();
    await nextTick();

    // 共享会话状态：同一 refId 已经在第 4 版（聊天渲染读这一份）
    expect(chatRefs(session, "msg_1")).toEqual([
      { refId: "ref_1", version: 4, archiveId: "arc_4", title: "课程笔记" },
      { refId: "ref_2", version: 7, archiveId: "arc_7", title: "会议纪要" },
    ]);
    // 同时记下改绑事实：迟到的历史分页不得把标签退回第 3 版
    expect(session.rebasedCardRefs["ref_1"]?.version).toBe(4);
    expect(session.removedCardRefIds).toHaveLength(0);

    // 星球页（讨论记录）也是服务端确认的第 4 版
    expect(memoryChipTexts(w)).toEqual(["课程笔记 · 第 4 版", "会议纪要 · 第 7 版"]);
    // 引用预览保持打开，现场不丢
    expect(w.attributes("data-view")).toBe("cardref");
    w.unmount();
  });
});

describe("星球页移除：共享会话状态与已加载聊天同步", () => {
  it("移除后已加载聊天去掉同一 refId，同消息的另一条引用仍在", async () => {
    const { w, session } = await mountArea();
    await openCardRefView(w);

    await w.find("[data-crp-detach-stub]").trigger("click");
    await flushPromises();
    await nextTick();
    await nextTick();

    // 共享会话状态：只去掉 ref_1，ref_2 原样保留
    expect(chatRefs(session, "msg_1")).toEqual([
      { refId: "ref_2", version: 7, archiveId: "arc_7", title: "会议纪要" },
    ]);
    // 记下已移除事实：迟到的历史分页不得把这条胶囊带回来
    expect(session.removedCardRefIds).toContain("ref_1");

    // 星球页：胶囊消失、回到原讨论记录（不留在引用预览里）
    await nextTick();
    expect(w.attributes("data-view")).toBe("tabs");
    expect(w.attributes("data-tab")).toBe("memory");
    expect(memoryChipTexts(w)).toEqual(["会议纪要 · 第 7 版"]);
    expect(w.find("[data-memory-record]").exists()).toBe(true);
    w.unmount();
  });
});

describe("迟到的历史分页不把过期引用回填", () => {
  /**
   * 第二页在请求发出后、响应回来前，用户在引用面板里改了第一条引用：
   * - 旧响应里 ref_1 还是第 3 版 → 落地时必须按事实（第 4 版）校正；
   * - 旧响应里 ref_2 已经 detach → 落地时不许把这颗胶囊挂回去。
   * 两条事实都来自共享 store（与聊天同一份，不是分页自己的局部状态）。
   */
  it("旧响应到达时：改绑过的用新版本、已移除的不复活", async () => {
    const { w, session } = await mountArea();
    // 共 3 条：第一页 2 条，第二页 1 条（延迟返回）
    const older = {
      id: "msg_2",
      role: "user" as const,
      content: "更早的一条",
      content_type: "text",
      created_at: "2026-09-14T07:30:00Z",
      cardRefs: [{ ...REF_V3 }, { ...REF_OTHER }],
    };
    mocks.apiMock.fragmentMessages.mockImplementation(async (id: string, offset = 0, limit = 20) => ({
      fragment_id: id,
      topic_id: "t1",
      total: 3,
      offset,
      limit,
      messages:
        offset > 0
          ? [older]
          : [
              {
                id: "msg_1",
                role: "user",
                content: "这条消息引用了一张卡",
                content_type: "text",
                created_at: "2026-09-14T08:00:00Z",
                cardRefs: [{ ...REF_V3 }, { ...REF_OTHER }],
              },
              {
                id: "msg_1b",
                role: "assistant",
                content: "另一条",
                content_type: "text",
                created_at: "2026-09-14T07:50:00Z",
              },
            ],
    }));

    await w.find("[data-topic-id='t1']").trigger("click");
    await flushPromises();
    await w.find(".mt-open-record").trigger("click");
    await flushPromises();
    expect(w.findAll("[data-memory-message-id]")).toHaveLength(2);

    // 第二页的响应被挂住（请求已经发出）
    const gate = deferNextPage();
    const original = mocks.apiMock.fragmentMessages.getMockImplementation()!;
    mocks.apiMock.fragmentMessages.mockImplementation(async (id: string, offset = 0, limit = 20) => {
      if (offset > 0) await gate.wait;
      return original(id, offset, limit);
    });
    await w.find(".raw-more").trigger("click");
    await flushPromises();

    // 响应还在路上时，用户在同一条消息的第 3 版引用上做了两次操作（成功回执之后）
    session.rebaseCardReference("ref_1", { ...REF_V3, archiveId: "arc_4", version: 4 });
    session.dropCardReference("ref_2");
    // 落地到记忆页的本地列表（管理区在真实回执里做的就是这两步）
    const memory = w.findComponent(MemoryTab).vm as unknown as {
      updateCardReference: (refId: string, reference: CardReferenceSummary) => void;
      dropCardReference: (refId: string) => void;
    };
    memory.updateCardReference("ref_1", { ...REF_V3, archiveId: "arc_4", version: 4 });
    memory.dropCardReference("ref_2");

    gate.release();
    await flushPromises();
    await nextTick();

    // 现场：第二页真的到了（不是被序号丢弃、也不是没发请求）
    const olderRow = w.find("[data-memory-message-id='msg_2']");
    expect(olderRow.exists()).toBe(true);
    const chips = olderRow.findAll(".card-ref-chip");
    expect(chips).toHaveLength(1);
    expect(chips[0].text()).toContain("课程笔记 · 第 4 版");
    expect(olderRow.find(".card-ref-chip[data-ref-id='ref_2']").exists()).toBe(false);
    w.unmount();
  });
});
