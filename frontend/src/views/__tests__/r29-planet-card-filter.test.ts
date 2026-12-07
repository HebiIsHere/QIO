/**
 * R29 C2：星球页「有引用卡片的讨论记录」筛选与返回恢复（契约 §3.3 / 任务 §6）。
 *
 * 守的线：
 * - 点消息末尾的卡片胶囊 → 管理区**深入一层**打开引用预览（不新开侧栏）；
 * - 筛选只列有引用卡片的记录时，请求带真实 cardId，走服务端分页
 *   （fetchFragmentMessages，不是把当前缓存页筛一遍）；
 * - 返回时恢复：同一片段、筛选状态、已读分页与讨论记录滚动位置都还在；
 * - 既有「继续讨论 / 从这里继续」的 emit 不被这条路径影响。
 */
import { beforeEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { nextTick } from "vue";
import ManagementArea from "../../components/planet/ManagementArea.vue";
import type { TopicDetail, TopicFingerprint } from "../../services/api";
import type { CardReferenceSummary, FragmentMessagePage } from "../../services/cardReferences";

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
  fetchFragmentMessages: vi.fn(),
}));

vi.mock("../../services/api", () => ({ api: mocks.apiMock }));
vi.mock("../../services/cardReferences", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../services/cardReferences")>();
  return { ...actual, fetchFragmentMessages: mocks.fetchFragmentMessages };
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

const REF_2: CardReferenceSummary = {
  refId: "ref_2",
  archiveId: "arc_2",
  cardId: "card_2",
  version: 7,
  title: "会议纪要",
  kind: "text",
  availability: "readable",
};

/** 引用面板替身：只验证管理区对 detached / rebound 的同步（真面板另有定向用例）。 */
const CardRefPanelStub = {
  emits: ["close", "detached", "rebound"],
  template: `<div data-crp-stub="1">
    <button data-crp-detach-stub type="button" @click="$emit('detached', { refId: 'ref_1' })">移除</button>
    <button data-crp-rebound-stub type="button" @click="$emit('rebound', {
      refId: 'ref_1',
      previousArchiveId: 'arc_1',
      reference: { refId: 'ref_1', archiveId: 'arc_9', cardId: 'card_1', version: 9, title: '课程笔记', kind: 'text', availability: 'readable' },
    })">改绑</button>
  </div>`,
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
  message_count: 4,
  fragments: [
    { fragment_id: "f1", summary: "最近一段", closed_at: null, created_at: "2026-09-14T07:00:00Z", message_count: 2 },
  ],
  entities: [],
  knowledge: [],
};

function apiMessage(id: string, content: string, refs: CardReferenceSummary[] = []) {
  return {
    id,
    role: "user",
    content,
    content_type: "text",
    created_at: "2026-09-14T08:00:00Z",
    cardRefs: refs,
  };
}

function filteredPage(): FragmentMessagePage {
  return {
    fragment_id: "f1",
    topic_id: "t1",
    total: 1,
    offset: 0,
    limit: 20,
    messages: [
      {
        id: "msg_1",
        role: "user",
        content: "讨论这张卡",
        content_type: "text",
        created_at: "2026-09-14T08:00:00Z",
        cardRefs: [REF],
      },
    ],
  };
}

async function mountArea() {
  const pinia = createPinia();
  setActivePinia(pinia);
  const w = mount(ManagementArea, {
    props: {},
    attachTo: document.body,
    global: {
      plugins: [pinia],
      stubs: {
        // 引用面板自己的用例在 cardrefs/__tests__ 里；这里只验「深入一层」与返回恢复
        CardReferencePanel: CardRefPanelStub,
      },
    },
  });
  await flushPromises();
  return w;
}

async function openRecord(w: ReturnType<typeof mount>) {
  await w.find("[data-topic-id='t1']").trigger("click");
  await flushPromises();
  await w.find(".mt-open-record").trigger("click");
  await flushPromises();
}

beforeEach(() => {
  vi.clearAllMocks();
  mocks.apiMock.listTopics.mockResolvedValue({ topics: [TOPIC] });
  mocks.apiMock.getTopicDetail.mockResolvedValue(DETAIL);
  mocks.apiMock.fragmentMessages.mockImplementation(async (id: string, offset = 0, limit = 20) => ({
    fragment_id: id,
    topic_id: "t1",
    total: 2,
    offset,
    limit,
    messages: [
      apiMessage("msg_1", "讨论这张卡", [REF, REF_2]),
      apiMessage("msg_2", "没有引用的记录"),
    ],
  }));
  mocks.fetchFragmentMessages.mockImplementation(async () => filteredPage());
});

describe("讨论记录：只列有引用卡片的记录", () => {
  it("点胶囊记住真实 cardId，并用它在服务端分页里筛选", async () => {
    const w = await mountArea();
    await openRecord(w);

    // 未筛选：走既有 api.fragmentMessages
    expect(mocks.apiMock.fragmentMessages).toHaveBeenCalledWith("f1", 0, 20);
    const chips = w.findAll("[data-test='memory-card-refs'] .card-ref-chip");
    expect(chips).toHaveLength(2);
    expect(chips[0].text()).toContain("课程笔记 · 第 3 版");

    // 点胶囊 → 深入一层打开引用预览
    await chips[0].trigger("keydown", { key: "Enter" });
    await flushPromises();
    expect(w.attributes("data-view")).toBe("cardref");
    expect(w.find("[data-crp-stub='1']").exists()).toBe(true);

    // 返回讨论记录：回到原视图，筛选上下文还在
    await w.find("[data-mp-context-back]").trigger("click");
    await flushPromises();
    expect(w.attributes("data-view")).toBe("tabs");
    const toggle = w.find("[data-memory-card-filter-toggle]");
    expect(toggle.exists()).toBe(true);
    expect(toggle.attributes("disabled")).toBeUndefined();

    // 打开筛选 → 真正的 cardId 交给服务端分页
    await toggle.trigger("click");
    await flushPromises();
    expect(mocks.fetchFragmentMessages).toHaveBeenCalledWith("f1", {
      offset: 0,
      limit: 20,
      cardId: "card_1",
    });
    expect(w.findAll(".raw-item")).toHaveLength(1);
    expect(w.text()).toContain("讨论这张卡");
    expect(w.text()).not.toContain("没有引用的记录");
    expect(toggle.attributes("aria-pressed")).toBe("true");
  });

  it("返回时恢复片段、筛选与讨论记录滚动位置（记忆页没有重新加载）", async () => {
    const w = await mountArea();
    await openRecord(w);
    const beforeCalls = mocks.apiMock.fragmentMessages.mock.calls.length;

    const recordScroll = w.find("[data-scroll='memory-record']").element as HTMLElement;
    recordScroll.scrollTop = 180;
    await w.findAll("[data-test='memory-card-refs'] .card-ref-chip")[0].trigger("click");
    await flushPromises();
    expect(w.attributes("data-view")).toBe("cardref");

    // 面板里可能是隐藏/重排：把位置打乱，返回时必须恢复到离开时的 180
    recordScroll.scrollTop = 0;
    await w.find("[data-mp-context-back]").trigger("click");
    await nextTick();
    await flushPromises();

    expect(recordScroll.scrollTop).toBe(180);
    expect(w.find("[data-fragment-id]").exists() || w.find(".mt-record-title").exists()).toBe(true);
    // 返回没有重新拉讨论记录（同一片段、同一页原样保留）
    expect(mocks.apiMock.fragmentMessages.mock.calls.length).toBe(beforeCalls);
    expect(w.findAll(".raw-item")).toHaveLength(2);
  });

  it("「继续讨论 / 从这里继续」的既有导航不受引用预览影响", async () => {
    const w = await mountArea();
    await openRecord(w);
    // 记录视图底部的继续按钮仍然存在并走既有 continue 事件
    // （概览与记录两块都各有一个按钮：这里取记录视图里的那一个）
    const continueButton = w.find("[data-memory-record] [data-memory-continue]");
    expect(continueButton.exists()).toBe(true);
    await continueButton.trigger("click");
    const events = w.emitted("continue") ?? [];
    expect(events).toHaveLength(1);
    expect(events[0][0]).toMatchObject({ topicId: "t1", fragmentId: "f1" });
  });
});

describe("讨论记录：引用移除 / 改绑后的同步", () => {
  it("移除成功后只去掉这一条胶囊，焦点移回所属消息", async () => {
    const w = await mountArea();
    await openRecord(w);
    expect(w.findAll("[data-memory-message-id='msg_1'] .card-ref-chip")).toHaveLength(2);

    await w.findAll("[data-test='memory-card-refs'] .card-ref-chip")[0].trigger("click");
    await flushPromises();
    expect(w.attributes("data-view")).toBe("cardref");

    await w.find("[data-crp-detach-stub]").trigger("click");
    await flushPromises();
    await nextTick();

    expect(w.attributes("data-view")).toBe("tabs");
    const remaining = w.findAll("[data-memory-message-id='msg_1'] .card-ref-chip");
    expect(remaining).toHaveLength(1);
    expect(remaining[0].text()).toContain("会议纪要 · 第 7 版");
    // 焦点没有掉到 body：回到这条引用所属的消息行
    const row = w.find("[data-memory-message-id='msg_1']").element as HTMLElement;
    expect(document.activeElement).toBe(row);
    w.unmount();
  });

  it("改绑成功后讨论记录里的同一 refId 胶囊用服务端回执更新版本", async () => {
    const w = await mountArea();
    await openRecord(w);
    await w.find(".card-ref-chip[data-ref-id='ref_1']").trigger("click");
    await flushPromises();
    expect(w.attributes("data-view")).toBe("cardref");

    await w.find("[data-crp-rebound-stub]").trigger("click");
    await flushPromises();

    const chip = w.find("[data-memory-message-id='msg_1'] .card-ref-chip[data-ref-id='ref_1']");
    expect(chip.text()).toContain("课程笔记 · 第 9 版");
    // 同消息的另一条引用不受影响
    expect(w.find("[data-memory-message-id='msg_1'] .card-ref-chip[data-ref-id='ref_2']").text())
      .toContain("会议纪要 · 第 7 版");
    w.unmount();
  });
});
