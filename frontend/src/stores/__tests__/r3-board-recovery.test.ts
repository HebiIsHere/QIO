/**
 * 第三轮返修 1：文字卡快速建卡 / 编辑 / 退出后立即刷新仍能恢复卡片本身。
 *
 * 红线：
 * - 新卡在正式保存回执到达前，刷新必须按**同一板面 + 同一卡片 ID**恢复；
 * - 保存成功后本机恢复记录必须清掉（再次刷新不重复建卡、不复活已删除的卡）；
 * - 别的板面的恢复记录不许串进来。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { createPinia, setActivePinia } from "pinia";
import { flushPromises } from "@vue/test-utils";
import { useInteractiveStore } from "../interactive";
import * as imApi from "../../services/interactive";
import { addCard, emptyState, removeCard } from "../../interactive/board";
import type { BoardState, BoardStateResponse } from "../../interactive/types";

vi.mock("../../services/interactive", () => ({
  fetchBoardState: vi.fn(),
  fetchVisibleRange: vi.fn(),
  saveBoardState: vi.fn(),
  saveDrafts: vi.fn(),
  previewMaterialImpact: vi.fn(),
  submitBoard: vi.fn(),
  fetchIntents: vi.fn(),
  approveIntent: vi.fn(),
  rejectIntent: vi.fn(),
  batchDecide: vi.fn(),
  advanceIntent: vi.fn(),
  updateIntentPreview: vi.fn(),
}));

const BOARD_ID = "board_recovery";
const STAMP = "2026-12-06T00:00:00.000Z";

function serverWith(initial: BoardState | null = null) {
  let stored = initial ? (JSON.parse(JSON.stringify(initial)) as BoardState) : null;
  let seq = initial ? 1 : 0;
  vi.mocked(imApi.fetchBoardState).mockImplementation(async (): Promise<BoardStateResponse> => ({
    board: { id: BOARD_ID, title: "恢复测试板" },
    state: stored ?? emptyState(BOARD_ID),
    seq,
    baseline: null,
    submissions: [],
    drafts: { drafts: {}, updatedAt: STAMP },
  }));
  vi.mocked(imApi.saveBoardState).mockImplementation(async (_boardId: string, state: BoardState) => {
    stored = JSON.parse(JSON.stringify(state)) as BoardState;
    seq += 1;
    return { ok: true, seq, savedAt: STAMP, state: stored };
  });
  vi.mocked(imApi.saveDrafts).mockResolvedValue({ drafts: {}, rev: 1, updatedAt: STAMP } as never);
  vi.mocked(imApi.fetchVisibleRange).mockResolvedValue({ visibleRange: null } as never);
  vi.mocked(imApi.fetchIntents).mockResolvedValue({ intents: [], conflicts: [], batchAvailable: false } as never);
  return {
    get stored() {
      return stored;
    },
  };
}

async function loadedStore(): Promise<ReturnType<typeof useInteractiveStore>> {
  const store = useInteractiveStore();
  store.boardId = BOARD_ID;
  await store.load();
  await flushPromises();
  return store;
}

function textCard(content: string) {
  return {
    kind: "text" as const,
    content,
    meta: { doc: [{ type: "paragraph", children: [{ text: content }] }], docText: content },
    x: 120,
    y: 90,
    w: 260,
    h: 170,
    checked: true,
    participation: "included" as const,
  };
}

beforeEach(() => {
  localStorage.clear();
  setActivePinia(createPinia());
  vi.clearAllMocks();
  vi.useFakeTimers();
});

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
});

describe("文字卡：正式保存回执前刷新可恢复", () => {
  it("连续建三张卡后立即刷新：三张卡片、正文与格式都在，随后保存只落一份", async () => {
    const server = serverWith();
    let store = await loadedStore();

    let next = store.board ?? emptyState(BOARD_ID);
    const ids: string[] = [];
    const marks = ["bold", "italic", "code"];
    for (let index = 0; index < 3; index += 1) {
      const content = index === 0 ? "第一张 **加粗**" : index === 1 ? "第二张 *斜体*" : "第三张 \u0060行内代码\u0060";
      const card = textCard(content);
      // 真实文字卡的格式在 meta.doc 的 marks 里（不是正文里的符号）：必须随卡片一起恢复
      card.meta = {
        doc: [{ type: "paragraph", children: [{ text: content, marks: [{ type: marks[index] }] }] }],
        docText: content,
      } as never;
      next = addCard(next, card);
      ids.push(next.cards[next.cards.length - 1].id);
    }
    store.commit(next, "连续新建三张文字卡");

    // 防抖保存还没发出就刷新（真实缺陷：此时卡片只在本机）
    setActivePinia(createPinia());
    store = await loadedStore();

    for (const [index, id] of ids.entries()) {
      const card = store.board!.cards.find((item) => item.id === id);
      expect(card, `第 ${index + 1} 张卡在刷新后不见了`).toBeTruthy();
      expect(card!.content).toContain(index === 0 ? "加粗" : index === 1 ? "斜体" : "行内代码");
      expect(
        (card!.meta as { doc?: { children?: { marks?: { type: string }[] }[] }[] }).doc?.[0]?.children?.[0]?.marks?.[0]?.type,
      ).toBe(marks[index]);
    }
    expect(server.stored, "刷新恢复后应重新排一次正式保存").toBeNull();

    await vi.advanceTimersByTimeAsync(1200);
    await flushPromises();
    expect(server.stored!.cards.filter((card) => ids.includes(card.id))).toHaveLength(3);
    expect(store.board!.cards.some((card) => card.deleted)).toBe(false);

    // 保存成功后本机恢复记录必须清掉：再刷新不会重复建卡
    setActivePinia(createPinia());
    store = await loadedStore();
    expect(store.board!.cards.filter((card) => !card.deleted)).toHaveLength(3);
  });

  it("本地删除在等待保存时刷新：已删除的卡不复活", async () => {
    const server = serverWith();
    let store = await loadedStore();
    let next = addCard(store.board ?? emptyState(BOARD_ID), textCard("要删掉的卡"));
    const cardId = next.cards[0].id;
    store.commit(next, "新建文字卡");
    await vi.advanceTimersByTimeAsync(1200);
    await flushPromises();
    expect(server.stored!.cards.find((card) => card.id === cardId)).toBeTruthy();

    next = removeCard(store.board!, cardId);
    store.commit(next, "删除卡片");
    // 保存回执前刷新
    setActivePinia(createPinia());
    store = await loadedStore();
    expect(store.board!.cards.find((card) => card.id === cardId && !card.deleted)).toBeUndefined();

    await vi.advanceTimersByTimeAsync(1200);
    await flushPromises();
    expect(server.stored!.cards.find((card) => card.id === cardId && !card.deleted)).toBeUndefined();
  });

  it("别的板面的恢复记录不串到当前板面", async () => {
    const server = serverWith();
    let store = await loadedStore();
    const next = addCard(store.board ?? emptyState(BOARD_ID), textCard("只属于 A 的卡"));
    store.commit(next, "A 板新建卡片");
    const key = Object.keys(localStorage).find((item) => item.includes(BOARD_ID));
    expect(key, "应写下按板面归属的本机恢复记录").toBeTruthy();
    // 把这条记录改到另一块板面下：当前板面不得据此恢复
    const raw = localStorage.getItem(key!)!;
    localStorage.removeItem(key!);
    localStorage.setItem(key!.replace(BOARD_ID, "board_other"), raw.replace(BOARD_ID, "board_other"));

    setActivePinia(createPinia());
    store = await loadedStore();
    expect(store.board!.cards.some((card) => card.content.includes("只属于 A"))).toBe(false);
    expect(server.stored).toBeNull();
  });
});
