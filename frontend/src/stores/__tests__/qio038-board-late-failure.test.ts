/**
 * QIO 0.3.8 第 2 项复验，基线 a682b826。
 * 放在 frontend/src/stores/__tests__/ 下，在 frontend/ 中执行
 * npx vitest run src/stores/__tests__/qio038-board-late-failure.test.ts
 * 沿用 qio038-board-card-sync.test.ts 的测试环境与模拟服务。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { createPinia, setActivePinia } from "pinia";
import { flushPromises } from "@vue/test-utils";
import { useInteractiveStore } from "../interactive";
import * as api from "../../services/interactive";
import type { BoardState } from "../../interactive/types";

vi.mock("../../services/interactive", () => ({
  fetchBoards: vi.fn(),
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

const A = "board_default";
const read = vi.mocked(api.fetchBoardState);
function snapshot(boardId: string, seq: number, content: string) {
  return {
    board: { id: boardId, title: boardId },
    state: { ...state(seq, [card("c1", content)]), boardId },
    seq, baseline: null, submissions: [],
    drafts: { drafts: {}, updatedAt: null },
  } as unknown as Awaited<ReturnType<typeof api.fetchBoardState>>;
}
function event(boardId: string, seq: number) {
  return { board_id: boardId, board_version: seq, cards_changed: true };
}
async function settle() {
  await vi.advanceTimersByTimeAsync(200);
  await flushPromises();
}

describe("同一板面有两个并行读取时的成果卡更新", () => {
  beforeEach(async () => {
    localStorage.clear();
    setActivePinia(createPinia());
    vi.useFakeTimers();
    read.mockResolvedValue(snapshot(A, 5, "旧内容"));
    const store = useInteractiveStore();
    await store.load();
    expect(store.board?.seq).toBe(5);
    read.mockClear();
  });
  afterEach(() => {
    vi.clearAllTimers();
    vi.useRealTimers();
    vi.resetAllMocks();
  });

  function delayedRead() {
    let finish!: (value: ReturnType<typeof snapshot>) => void;
    const promise = new Promise<ReturnType<typeof snapshot>>(resolve => { finish = resolve; });
    return { promise, finish };
  }

  for (const mode of ["version", "turn_end", "both", "covered"] as const) {
    it("后发读取先成功，自动读取随后报错，保留尚未满足的通知 " + mode, async () => {
      const store = useInteractiveStore();
      let failFirst!: (reason: Error) => void;
      const second = delayedRead();
      const latest = snapshot(A, 7, "新成果");
      read.mockReturnValueOnce(new Promise<ReturnType<typeof snapshot>>((_, reject) => {
        failFirst = reject;
      })).mockReturnValueOnce(second.promise).mockResolvedValue(latest);

      store.applyInteractiveBoardChanged(event(A, 6));
      await settle();
      expect(read).toHaveBeenCalledTimes(1);
      const loading = store.load();
      await flushPromises();
      expect(read).toHaveBeenCalledTimes(2);
      if (mode !== "turn_end") store.applyInteractiveBoardChanged(event(A, 7));
      if (mode === "turn_end" || mode === "both") {
        store.applyInteractiveBoardChanged({ reason: "turn_end" });
      }

      second.finish(mode === "covered" ? latest : snapshot(A, 6, "第六版"));
      await loading;
      expect(store.board?.seq).toBe(mode === "covered" ? 7 : 6);
      failFirst(new Error("模拟第一个请求延迟失败"));
      await flushPromises();
      await vi.advanceTimersByTimeAsync(5000);
      await flushPromises();
      expect.soft(read).toHaveBeenCalledTimes(mode === "covered" ? 2 : 3);
      expect(store.board?.seq).toBe(7);
      expect(store.board?.cards[0]?.content).toBe("新成果");
    });
  }
});
