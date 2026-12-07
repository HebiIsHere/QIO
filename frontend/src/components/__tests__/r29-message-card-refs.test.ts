/**
 * R29 C2：消息末尾的卡片引用（契约 §3.3 / 任务 §3）。
 *
 * 守的线：
 * - 有 cardRefs 时胶囊出现在**消息内容末尾**（用户消息与回答同一条路径）；
 * - 没有 cardRefs 时一个字都不多渲染（旧消息 / 老后端不受影响）；
 * - 普通对话与互动对话共用 MessageStream / MessageItem，所以两个入口一起验。
 */
import { beforeEach, describe, expect, it, vi } from "vitest";
import { mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { nextTick } from "vue";
import MessageItem from "../MessageItem.vue";
import MessageStream from "../MessageStream.vue";
import { useSessionStore, type StreamMessage } from "../../stores/session";
import type { CardReferenceSummary } from "../../services/cardReferences";

vi.mock("../../services/api", () => ({
  api: {
    sendTurn: vi.fn(async () => ({ ok: true })),
    getSessionMessagesBefore: vi.fn(async () => ({ messages: [], has_more: false, next_before: null })),
    getSessionContext: vi.fn(async () => ({
      topic_id: "t1",
      topic_name: "话题",
      anchor_fragment: null,
      messages: [],
    })),
  },
}));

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

const REFS: CardReferenceSummary[] = [
  {
    refId: "ref_1",
    archiveId: "arc_1",
    cardId: "card_1",
    version: 2,
    title: "课程笔记",
    kind: "text",
    availability: "readable",
  },
  {
    refId: "ref_2",
    archiveId: "arc_2",
    cardId: "card_2",
    version: 7,
    title: "会议纪要",
    kind: "file",
    availability: "cleaned",
  },
];

function message(over: Partial<StreamMessage> & { role: StreamMessage["role"] }): StreamMessage {
  return {
    id: "m1",
    content: "正文",
    contentType: "text",
    createdAt: "2026-09-14T09:00:00Z",
    ...over,
  } as StreamMessage;
}

/** StreamMessage 的可选 cardRefs 由服务端返回（契约 §3.3）；类型由主 Agent 维护，这里按可选字段造数据。 */
function withRefs(message: StreamMessage, refs = REFS): StreamMessage {
  return { ...message, cardRefs: refs } as unknown as StreamMessage;
}

function mountItem(msg: StreamMessage, pinia = createPinia()) {
  setActivePinia(pinia);
  return mount(MessageItem, {
    props: { message: msg },
    global: { plugins: [pinia], stubs: { MarkdownContent: true } },
  });
}

beforeEach(() => {
  localStorage.clear();
});

describe("MessageItem：引用胶囊只在消息内容末尾", () => {
  it("回答里的引用出现在正文之后，文案是「卡名 · 第 N 版」", async () => {
    const w = mountItem(withRefs(message({ role: "assistant" })));
    const row = w.find("[data-test='message-card-refs']");
    expect(row.exists()).toBe(true);
    const chips = row.findAll(".card-ref-chip");
    expect(chips).toHaveLength(2);
    expect(chips[0].text()).toContain("课程笔记 · 第 2 版");
    expect(chips[1].text()).toContain("会议纪要 · 第 7 版");
    // 顺序：正文在前，引用行在后（不是插进正文 Markdown）
    const html = w.html();
    expect(html.indexOf("message-card-refs")).toBeGreaterThan(html.indexOf("bubble"));
    w.unmount();
  });

  it("用户消息同样在内容末尾渲染，并向外发出真实引用", async () => {
    const w = mountItem(withRefs(message({ role: "user", content: "请参考这张卡" })));
    const chips = w.findAll(".card-ref-chip");
    expect(chips).toHaveLength(2);
    await chips[0].trigger("keydown", { key: "Enter" });
    const events = w.emitted("open-card-ref") ?? [];
    expect(events).toHaveLength(1);
    expect(events[0][0]).toMatchObject({ refId: "ref_1", cardId: "card_1", version: 2 });
    w.unmount();
  });

  it("没有 cardRefs 的消息不渲染引用行", async () => {
    const w = mountItem(message({ role: "assistant" }));
    expect(w.find("[data-test='message-card-refs']").exists()).toBe(false);
    expect(w.findAll(".card-ref-chip")).toHaveLength(0);
    w.unmount();
  });
});

describe("MessageStream：普通 / 互动消息共用同一条渲染路径", () => {
  it("消息带 cardRefs 时末尾出现胶囊", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const session = useSessionStore();
    const w = mount(MessageStream, { global: { plugins: [pinia] } });
    session.messages = [withRefs(message({ id: "m1", role: "user", content: "讨论这张卡" }))];
    await nextTick();
    await nextTick();
    const rows = w.findAll("[data-test='message-card-refs']");
    expect(rows).toHaveLength(1);
    expect(rows[0].text()).toContain("课程笔记 · 第 2 版");
    w.unmount();
  });

  it("消息没有 cardRefs 时什么都不渲染", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const session = useSessionStore();
    const w = mount(MessageStream, { global: { plugins: [pinia] } });
    session.messages = [message({ id: "m1", role: "user", content: "普通消息" })];
    await nextTick();
    await nextTick();
    expect(w.find("[data-test='message-card-refs']").exists()).toBe(false);
    w.unmount();
  });
});
