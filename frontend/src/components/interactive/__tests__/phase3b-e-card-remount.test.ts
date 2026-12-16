/**
 * Agent E 独立行为验收：BoardCard 重挂载显示态保持 / 板切换清理（Lead 接线，依据冻结契约）。
 */
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { createPinia, setActivePinia } from "pinia";
import { mount, type VueWrapper } from "@vue/test-utils";
import BoardCard from "../BoardCard.vue";
import { useInteractiveStore } from "../../../stores/interactive";
import { emptyState } from "../../../interactive/board";
import { createBoardViewStateStore } from "../../../interactive/render/boardViewState";
import type { BoardCard as BoardCardModel } from "../../../interactive/types";

const STAMP = "2026-01-01T00:00:00.000Z";
function textCard(w = 420, h = 280): BoardCardModel {
  return { id: "card_remount", kind: "text", content: "第一段正文。\n\n第二段正文，用于验证详细状态。", meta: {}, x: 40, y: 40, w, h, checked: false, hidden: false, folded: false, bookmarked: false, deleted: false, createdAt: STAMP, updatedAt: STAMP, version: 1 };
}
let wrapper: VueWrapper | null = null;
beforeEach(() => { setActivePinia(createPinia()); const store = useInteractiveStore(); store.board = emptyState("board_remount"); store.board.cards = [textCard()]; });
afterEach(() => { wrapper?.unmount(); wrapper = null; document.body.innerHTML = ""; });

function mountAt(card: BoardCardModel, boardViewState: ReturnType<typeof createBoardViewStateStore>) {
  wrapper = mount(BoardCard, { attachTo: document.body, props: { card, selected: false, highlight: false, dragging: false, x: card.x, y: card.y, groupName: null, groups: [], toolbarLeft: 0, toolbarTop: 0, multi: false, connecting: false, boardId: "board_remount", boardViewState } });
  return wrapper;
}

describe("E: BoardCard 重挂载显示态保持与板切换", () => {
  it("autoDetail 在卸载重挂载后保持（boardViewState 共享），不因重挂载丢显示态", async () => {
    const state = createBoardViewStateStore("board_remount");
    const card = textCard(420, 280);
    const first = mountAt(card, state);
    await first.vm.$nextTick();
    expect(first.get('[data-im="card"]').attributes("data-card-state")).toBe("reading");
    expect(state.get(card.id)?.autoDetail).toBe(true);
    first.unmount(); wrapper = null;
    const second = mountAt(card, state);
    await second.vm.$nextTick();
    expect(second.get('[data-im="card"]').attributes("data-card-state")).toBe("reading");
    expect(state.get(card.id)?.autoDetail).toBe(true);
  });

  it("detailDismissed 共享：关闭详细后重挂载仍保持关闭；板切换清空显示态", async () => {
    const state = createBoardViewStateStore("board_remount");
    const card = textCard(420, 280);
    const first = mountAt(card, state);
    await first.vm.$nextTick();
    expect(first.get('[data-im="card"]').attributes("data-card-state")).toBe("reading");
    first.unmount(); wrapper = null;
    state.ensure(card.id).detailDismissed = true;
    const second = mountAt(card, state);
    await second.vm.$nextTick();
    expect(second.get('[data-im="card"]').attributes("data-card-state")).toBe("normal");
    second.unmount(); wrapper = null;
    const third = mountAt(card, state);
    await third.vm.$nextTick();
    expect(third.get('[data-im="card"]').attributes("data-card-state")).toBe("normal");
    state.setBoard("board_other");
    expect(state.size()).toBe(0);
    expect(state.get(card.id)).toBeUndefined();
    state.setBoard("board_remount");
    expect(state.size()).toBe(0);
  });

  it("boardViewState forgetCard/clear 清理；新板重新挂载重新计算 autoDetail", async () => {
    const state = createBoardViewStateStore("board_remount");
    const card = textCard(420, 280);
    const first = mountAt(card, state);
    await first.vm.$nextTick();
    expect(state.size()).toBeGreaterThan(0);
    state.forgetCard(card.id);
    expect(state.get(card.id)).toBeUndefined();
    state.clear();
    expect(state.size()).toBe(0);
    const other = createBoardViewStateStore("board_other");
    const second = mountAt(card, other);
    await second.vm.$nextTick();
    expect(second.get('[data-im="card"]').attributes("data-card-state")).toBe("reading");
  });
});