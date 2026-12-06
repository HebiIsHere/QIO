/**
 * 第三轮返修 2：受理回执的真实 turnId 到达后，当前轮第一段可见回复自动展开一次对话。
 *
 * 只测 store 判定（页面 watcher 只负责把当前消息与话题传进来）：
 * - 板面 / 话题 / 轮次三者对齐才展开；
 * - 受理、进度、工具结果、摘要、空占位、其它轮次都不触发；
 * - 同一轮只展开一次：用户收起后流式片段 / 重放 / 切换话题都不再打开；
 * - 回复先于回执：布防时已有该轮回复也能展开。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { createPinia, setActivePinia } from "pinia";
import { flushPromises } from "@vue/test-utils";
import { useInteractiveStore } from "../interactive";
import { useSessionStore } from "../session";
import * as imApi from "../../services/interactive";
import { addCard, emptyState } from "../../interactive/board";
import type { BoardState, BoardStateResponse, SubmissionResult } from "../../interactive/types";

vi.mock("../../services/interactive", () => ({
  fetchBoardState: vi.fn(),
  fetchVisibleRange: vi.fn(),
  saveBoardState: vi.fn(),
  saveDrafts: vi.fn(),
  previewMaterialImpact: vi.fn(),
  submitBoard: vi.fn(),
  fetchAcceptance: vi.fn(),
  fetchIntents: vi.fn(),
  fetchIntentViews: vi.fn(),
  fetchExecutions: vi.fn(),
  fetchUnderstanding: vi.fn(),
}));

const BOARD_ID = "board_expand";
const STAMP = "2026-12-06T00:00:00.000Z";

function boardState(): BoardState {
  return addCard(emptyState(BOARD_ID), {
    kind: "text",
    content: "这次提交的内容",
    checked: true,
    participation: "included",
  });
}

function succeeded(state: BoardState, turnId = "turn_reply"): SubmissionResult {
  return {
    status: "succeeded",
    submission: { id: "s1", seq: 2, status: "succeeded", createdAt: STAMP },
    before: { cards: [], groups: [], links: [], selection: [], empty: true },
    after: { cards: state.cards, groups: [], links: [], selection: [], empty: false },
    expressions: [],
    baseline: { updated: true, previousSeq: 1, seq: 2 },
    delivery: { delivered: true, reason: "", detail: "", status: "accepted", turnId },
    visibleRange: { cards: [], groups: [], links: [], selection: [], empty: false },
    checkedCleared: [],
  } as never;
}

async function ready(): Promise<{
  store: ReturnType<typeof useInteractiveStore>;
  session: ReturnType<typeof useSessionStore>;
  state: BoardState;
}> {
  const state = boardState();
  vi.mocked(imApi.fetchBoardState).mockResolvedValue({
    board: { id: BOARD_ID, title: "展开测试板" },
    state,
    seq: 1,
    baseline: null,
    submissions: [],
    drafts: { drafts: {}, updatedAt: STAMP },
  } as BoardStateResponse);
  vi.mocked(imApi.saveBoardState).mockResolvedValue({ ok: true, seq: 1, savedAt: STAMP, state } as never);
  vi.mocked(imApi.saveDrafts).mockResolvedValue({ drafts: {}, rev: 1, updatedAt: STAMP } as never);
  vi.mocked(imApi.fetchVisibleRange).mockResolvedValue({ visibleRange: null } as never);
  vi.mocked(imApi.fetchIntents).mockResolvedValue({ intents: [], conflicts: [], batchAvailable: false } as never);
  vi.mocked(imApi.fetchIntentViews).mockResolvedValue({ intents: [], source: "service" } as never);
  vi.mocked(imApi.fetchExecutions).mockResolvedValue({ executions: [] } as never);
  vi.mocked(imApi.fetchUnderstanding).mockResolvedValue({ understandings: [] } as never);
  const store = useInteractiveStore();
  const session = useSessionStore();
  store.boardId = BOARD_ID;
  session.currentTopicId = "topic_a";
  await store.load();
  await flushPromises();
  return { store, session, state };
}

beforeEach(() => {
  localStorage.clear();
  setActivePinia(createPinia());
  vi.clearAllMocks();
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe("受理回执的真实 turnId → 第一段可见回复自动展开", () => {
  it("同一板面 + 话题 + 轮次的第一段非空助手回复展开；之后片段不再重复打开", async () => {
    const { store, session, state } = await ready();
    vi.mocked(imApi.submitBoard).mockResolvedValue(succeeded(state, "turn_reply"));
    await store.submit();
    expect(store.chatOpen).toBe(false);

    expect(
      store.noteConversationMessages(
        [{ role: "assistant", content: "第一段回复", turnId: "turn_reply" }],
        "topic_a",
      ),
    ).toBe(true);
    expect(store.chatOpen).toBe(true);

    // 用户手动收起后：后续流式片段 / 事件重放都不能再打开
    store.chatOpen = false;
    expect(
      store.noteConversationMessages(
        [{ role: "assistant", content: "第一段回复，又长了一点", turnId: "turn_reply" }],
        "topic_a",
      ),
    ).toBe(false);
    expect(store.chatOpen).toBe(false);
    session.currentTopicId = "topic_b";
    expect(
      store.noteConversationMessages(
        [{ role: "assistant", content: "历史回填", turnId: "turn_reply" }],
        "topic_b",
      ),
    ).toBe(false);
    expect(store.chatOpen).toBe(false);
  });

  it("受理 / 进度 / 工具结果 / 摘要 / 空占位 / 其它轮次都不触发展开", async () => {
    const { store, state } = await ready();
    vi.mocked(imApi.submitBoard).mockResolvedValue(succeeded(state, "turn_reply"));
    await store.submit();

    const cases = [
      [{ role: "tool", content: "工具结果", turnId: "turn_reply" }],
      [{ role: "narrative", content: "摘要", turnId: "turn_reply" }],
      [{ role: "assistant", content: "   ", turnId: "turn_reply" }],
      [{ role: "assistant", content: "别的轮次", turnId: "turn_other" }],
      [{ role: "assistant", content: "没有轮次" }],
    ];
    for (const messages of cases) {
      expect(store.noteConversationMessages(messages as never, "topic_a")).toBe(false);
      expect(store.chatOpen).toBe(false);
    }
  });

  it("回复先于回执到达：受理成功时按已有消息展开一次", async () => {
    const { store, session, state } = await ready();
    session.messages = [
      {
        id: "m1",
        role: "assistant",
        content: "回复已经先到了",
        turnId: "turn_early",
        createdAt: STAMP,
        contentType: "text",
      },
    ] as never;
    vi.mocked(imApi.submitBoard).mockResolvedValue(succeeded(state, "turn_early"));
    await store.submit();
    expect(store.chatOpen).toBe(true);
  });

  it("切到别的板面后：该轮回复不抢当前画面，也不在切回时补开", async () => {
    const { store, state } = await ready();
    vi.mocked(imApi.submitBoard).mockResolvedValue(succeeded(state, "turn_reply"));
    await store.submit();
    store.boardId = "board_other";
    expect(
      store.noteConversationMessages(
        [{ role: "assistant", content: "原板面的回复", turnId: "turn_reply" }],
        "topic_a",
      ),
    ).toBe(false);
    expect(store.chatOpen).toBe(false);
    store.boardId = BOARD_ID;
    expect(
      store.noteConversationMessages(
        [{ role: "assistant", content: "原板面的回复", turnId: "turn_reply" }],
        "topic_a",
      ),
    ).toBe(false);
  });
});
