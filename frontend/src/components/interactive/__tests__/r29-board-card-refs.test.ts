/**
 * R29 C2：卡片「相关对话」列表（契约 §3.3 / 任务 §5）。
 *
 * 守的线：
 * - 分页来自服务端真实接口：第一页 offset=0，加载更多用「已读条数」当 offset；
 * - 每行显示时间 / 摘录 / 所引用版号，点行上报来源消息 id（不自己动画布）；
 * - 源卡已删除：历史仍可读，但失效的「在互动板中查看」不出现
 *   （本地 deleted 与服务端 card.exists=false 两种情况都验）。
 */
import { beforeEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount } from "@vue/test-utils";
import CardReferenceList from "../CardReferenceList.vue";
import type { CardReferenceList as CardReferenceListPayload, CardReferenceRow } from "../../../services/cardReferences";

const mocks = vi.hoisted(() => ({
  fetchCardReferences: vi.fn(),
}));

vi.mock("../../../services/cardReferences", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../../services/cardReferences")>();
  return { ...actual, fetchCardReferences: mocks.fetchCardReferences };
});

function row(index: number): CardReferenceRow {
  return {
    refId: "ref_" + index,
    archiveId: "arc_" + index,
    cardId: "card_1",
    version: 4,
    title: "课程笔记",
    kind: "text",
    availability: "readable",
    messageId: "msg_" + index,
    boardId: "b1",
    topicId: "t1",
    createdAt: "2026-09-14T09:0" + index + ":00Z",
    excerpt: "第 " + index + " 条引用摘录",
    message: null,
  };
}

function page(rows: CardReferenceRow[], total: number, exists = true): CardReferenceListPayload {
  return {
    cardId: "card_1",
    card: { exists, title: "课程笔记", currentVersion: 5 },
    references: rows,
    total,
    offset: 0,
    limit: 10,
  };
}

beforeEach(() => {
  vi.clearAllMocks();
});

describe("相关对话分页", () => {
  it("第一页来自真实 board_id + card_id；加载更多用已读条数当 offset", async () => {
    mocks.fetchCardReferences
      .mockResolvedValueOnce(page([row(1), row(2)], 3))
      .mockResolvedValueOnce(page([row(3)], 3));
    const w = mount(CardReferenceList, { props: { cardId: "card_1", boardId: "b1" } });
    await flushPromises();
    expect(mocks.fetchCardReferences).toHaveBeenCalledWith("b1", "card_1", 0, 10);
    expect(w.findAll(".crl-row")).toHaveLength(2);
    expect(w.text()).toContain("第 1 条引用摘录");
    expect(w.text()).toContain("第 4 版");
    expect(w.find("[data-crl-more]").text()).toContain("已读 2/3");

    await w.find("[data-crl-more]").trigger("click");
    await flushPromises();
    expect(mocks.fetchCardReferences).toHaveBeenLastCalledWith("b1", "card_1", 2, 10);
    expect(w.findAll(".crl-row")).toHaveLength(3);
    expect(w.find("[data-crl-more]").exists()).toBe(false);
  });

  it("点一行上报来源消息 id / refId（卡片自己不动画布）", async () => {
    mocks.fetchCardReferences.mockResolvedValueOnce(page([row(1)], 1));
    const w = mount(CardReferenceList, { props: { cardId: "card_1", boardId: "b1" } });
    await flushPromises();
    await w.find(".crl-row").trigger("click");
    const events = w.emitted("open-message") ?? [];
    expect(events).toHaveLength(1);
    expect(events[0][0]).toMatchObject({ messageId: "msg_1", refId: "ref_1", boardId: "b1" });
  });
});

describe("源卡已删除：历史可读，定位入口隐藏", () => {
  it("本地已知删除：列表照常显示，不显示「在互动板中查看」", async () => {
    mocks.fetchCardReferences.mockResolvedValueOnce(page([row(1)], 1));
    const w = mount(CardReferenceList, {
      props: { cardId: "card_1", boardId: "b1", deleted: true },
    });
    await flushPromises();
    expect(w.findAll(".crl-row")).toHaveLength(1);
    expect(w.find("[data-crl-locate]").exists()).toBe(false);
    expect(w.find("[data-crl-deleted]").exists()).toBe(true);
  });

  it("服务端说卡片不存在：历史仍显示，定位入口同样隐藏", async () => {
    mocks.fetchCardReferences.mockResolvedValueOnce(page([row(1)], 1, false));
    const w = mount(CardReferenceList, { props: { cardId: "card_1", boardId: "b1" } });
    await flushPromises();
    expect(w.findAll(".crl-row")).toHaveLength(1);
    expect(w.find("[data-crl-locate]").exists()).toBe(false);
  });

  it("卡片还在：保留既有的视口定位入口", async () => {
    mocks.fetchCardReferences.mockResolvedValueOnce(page([row(1)], 1, true));
    const w = mount(CardReferenceList, { props: { cardId: "card_1", boardId: "b1" } });
    await flushPromises();
    const locate = w.find("[data-crl-locate]");
    expect(locate.exists()).toBe(true);
    await locate.trigger("click");
    expect(w.emitted("locate-card")).toHaveLength(1);
  });
});
