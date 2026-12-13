/**
 * QIO 0.38 #2 · 成果卡生成后要刷新才出现
 *
 * 缺口（基线 6c8da6ca）：执行记录靠 INTERACTIVE_INTENTS_CHANGED / TURN_END 更新，
 * 但**板面卡片**没有任何自动刷新路径 —— board_create_card 写入成功后页面看不到新成果卡，
 * 只能手动刷新。
 *
 * 这里锁死共享入口 stores/interactive.ts::applyInteractiveBoardChanged 的四条承诺：
 * 1. 事件带 board_version 且比「已采用的读取 seq」更新 → 触发一次板面读取；
 * 2. 同一版本 / 更旧版本（重复投递、重连重放、迟到旧事件）→ 不再读，绝不回退；
 * 3. 非当前板面的事件 → 不写当前板（不把别板内容放进当前板）；
 * 4. 一批事件去抖成一次读取；TURN_END 兜底（无版本）也走同一条路径。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { createPinia, setActivePinia } from "pinia";
import { flushPromises } from "@vue/test-utils";
import { useInteractiveStore } from "../interactive";
import * as api from "../../services/interactive";
import type { BoardState } from "../../interactive/types";

vi.mock("../../services/interactive", () => ({
  fetchBoardState: vi.fn(),
  saveBoardState: vi.fn(),
  saveDrafts: vi.fn(),
  fetchVisibleRange: vi.fn(),
  previewMaterialImpact: vi.fn(),
  checkMaterialImpact: vi.fn(),
  submitBoard: vi.fn(),
  fetchIntents: vi.fn(),
  fetchAcceptance: vi.fn(),
  fetchUnderstanding: vi.fn(),
  retryUnderstanding: vi.fn(),
  fetchExecutions: vi.fn(),
  fetchIntentViews: vi.fn(),
  createIntents: vi.fn(),
  fetchDrafts: vi.fn(),
}));

vi.mock("../../services/api", () => ({
  api: {
    getSessionContext: vi.fn(async () => ({ topic_id: "", messages: [] })),
    getRuntimeState: vi.fn(async () => ({ instance_id: "i", revision: 1 })),
    getDevTasks: vi.fn(async () => ({ tasks: [] })),
    listDevAuthorizations: vi.fn(async () => ({ authorizations: [] })),
  },
}));

function card(id: string, content: string): BoardState["cards"][number] {
  return {
    id, kind: "text", content, meta: {}, x: 0, y: 0, w: 1, h: 1,
    checked: false, hidden: false, folded: false, bookmarked: false, deleted: false,
    createdAt: "", updatedAt: "",
  };
}

function state(seq: number, cards: BoardState["cards"]): BoardState {
  return {
    boardId: "board_default", seq, updatedAt: "2026-12-13T00:00:00Z",
    cards, groups: [], links: [], selection: [],
  };
}

function payload(seq: number, cards: BoardState["cards"]): never {
  return {
    board: { id: "board_default", title: "默认板面" },
    state: state(seq, cards),
    seq, baseline: null, submissions: [],
    drafts: { drafts: {}, updatedAt: null },
  } as never;
}

describe("QIO 0.38 #2 板面内容自动同步", () => {
  beforeEach(() => {
    localStorage.clear();
    setActivePinia(createPinia());
    vi.useFakeTimers();
    vi.mocked(api.fetchBoardState).mockResolvedValue(payload(5, [card("c1", "原卡")]) as never);
  });

  afterEach(() => {
    vi.clearAllMocks();
    vi.useRealTimers();
  });

  async function settle(): Promise<void> {
    await vi.advanceTimersByTimeAsync(200);
    await flushPromises();
  }

  it("新版本事件触发一次板面读取（成果卡自动出现）", async () => {
    const store = useInteractiveStore();
    expect(store.boardId).toBe("board_default");
    expect(store.applyInteractiveBoardChanged({ board_id: "board_default", board_version: 5, cards_changed: true })).toBe(true);
    await settle();
    expect(api.fetchBoardState).toHaveBeenCalledTimes(1);
    expect(api.fetchBoardState).toHaveBeenCalledWith("board_default");
  });

  it("同一版本 / 更旧版本不重复读取（重复投递与迟到旧事件都不回退）", async () => {
    const store = useInteractiveStore();
    store.applyInteractiveBoardChanged({ board_id: "board_default", board_version: 5 });
    await settle();
    expect(api.fetchBoardState).toHaveBeenCalledTimes(1);

    // 同一版本重放
    expect(store.applyInteractiveBoardChanged({ board_id: "board_default", board_version: 5 })).toBe(false);
    // 更旧版本（迟到事件）
    expect(store.applyInteractiveBoardChanged({ board_id: "board_default", board_version: 4 })).toBe(false);
    await settle();
    expect(api.fetchBoardState).toHaveBeenCalledTimes(1);
  });

  it("非当前板面的事件不写当前板面", async () => {
    const store = useInteractiveStore();
    expect(store.applyInteractiveBoardChanged({ board_id: "board_other", board_version: 9, cards_changed: true })).toBe(false);
    await settle();
    expect(api.fetchBoardState).not.toHaveBeenCalled();
  });

  it("一批事件去抖成一次读取；读过这块板之后，无版本的 TURN_END 兜底也走同一条路径", async () => {
    const store = useInteractiveStore();
    // 先有一次真实读取（模拟页面已打开这块板面），之后才允许无版本信号触发补读。
    store.applyInteractiveBoardChanged({ board_id: "board_default", board_version: 5 });
    store.applyInteractiveBoardChanged({ reason: "turn_end" });
    store.applyInteractiveBoardChanged({ reason: "turn_end" });
    await settle();
    expect(api.fetchBoardState).toHaveBeenCalledTimes(1);

    // 第二轮的 TURN_END：再去抖成一次读取（事件丢失时的补读）
    store.applyInteractiveBoardChanged({ reason: "turn_end" });
    await settle();
    expect(api.fetchBoardState).toHaveBeenCalledTimes(2);
  });

  it("对话模式（这块板从没读过）不因为 TURN_END 去拉一块没打开的板", async () => {
    const store = useInteractiveStore();
    expect(store.applyInteractiveBoardChanged({ reason: "turn_end" })).toBe(false);
    await settle();
    expect(api.fetchBoardState).not.toHaveBeenCalled();
  });

  it("没有当前板面（未进入互动模式）时不动任何东西", async () => {
    const store = useInteractiveStore();
    store.boardId = "";
    expect(store.applyInteractiveBoardChanged({ cards_changed: true })).toBe(false);
    await settle();
    expect(api.fetchBoardState).not.toHaveBeenCalled();
  });
});
