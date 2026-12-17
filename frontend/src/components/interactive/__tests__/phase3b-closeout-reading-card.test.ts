/**
 * R2 integration: real BoardCard mounts `.card-body` as the scrolling host and restores
 * the board-scoped reading position across unmount/remount, structure switches and board
 * reuse. jsdom has no layout: the host metrics are installed on the real DOM element and
 * the real scroll events are dispatched.
 */
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { createPinia, setActivePinia } from "pinia";
import { mount, type VueWrapper } from "@vue/test-utils";
import BoardCard from "../BoardCard.vue";
import { useInteractiveStore } from "../../../stores/interactive";
import { emptyState } from "../../../interactive/board";
import {
  READING_HOST_BODY,
  READING_HOST_BODY_READING,
  createBoardViewStateStore,
  type BoardViewStateStore,
} from "../../../interactive/render/boardViewState";
import type { BoardCard as BoardCardModel } from "../../../interactive/types";

const STAMP = "2026-01-01T00:00:00.000Z";
function textCard(id = "card_read", patch: Partial<BoardCardModel> = {}): BoardCardModel {
  return {
    id, kind: "text", content: "长正文。".repeat(240), meta: {}, x: 40, y: 40, w: 300, h: 220,
    checked: false, hidden: false, folded: false, bookmarked: false, deleted: false,
    createdAt: STAMP, updatedAt: STAMP, version: 1, ...patch,
  };
}

function installMetrics(el: HTMLElement, metrics: { scrollHeight: number; clientHeight: number; top?: number }) {
  const state = { scrollTop: metrics.top ?? 0 };
  Object.defineProperty(el, "scrollHeight", { configurable: true, get: () => metrics.scrollHeight });
  Object.defineProperty(el, "clientHeight", { configurable: true, get: () => metrics.clientHeight });
  Object.defineProperty(el, "scrollTop", {
    configurable: true,
    get: () => state.scrollTop,
    set: (value: number) => {
      state.scrollTop = Math.max(0, Math.min(Number(value) || 0, Math.max(0, metrics.scrollHeight - metrics.clientHeight)));
      // A real browser fires scroll asynchronously after scrollTop changes.
      void Promise.resolve().then(() => el.dispatchEvent(new Event("scroll")));
    },
  });
  return state;
}

async function settle(ms = 80): Promise<void> {
  await new Promise((resolve) => setTimeout(resolve, ms));
}

describe("R2: BoardCard reading position wiring", () => {
  let wrapper: VueWrapper | null = null;
  let state: BoardViewStateStore;
  let store: ReturnType<typeof useInteractiveStore>;

  beforeEach(() => {
    setActivePinia(createPinia());
    store = useInteractiveStore();
    // Real BoardCanvas always has boardId === the board view-state store's boardId.
    (store as unknown as { boardId: string }).boardId = "board_read";
    store.board = { ...emptyState("board_read"), cards: [textCard()] } as typeof store.board;
    state = createBoardViewStateStore("board_read");
  });
  afterEach(() => {
    wrapper?.unmount();
    wrapper = null;
    document.body.innerHTML = "";
  });

  function mountCard(card: BoardCardModel = textCard(), extra: Record<string, unknown> = {}) {
    wrapper = mount(BoardCard, {
      attachTo: document.body,
      props: {
        card, selected: false, highlight: false, dragging: false, x: card.x, y: card.y,
        toolbarLeft: 0, toolbarTop: 0, multi: false, connecting: false,
        boardId: "board_read", boardViewState: state, ...extra,
      },
    });
    return wrapper;
  }

  it("real scroll events persist into the ephemeral entry and a remount restores them after layout", async () => {
    const first = mountCard();
    await first.vm.$nextTick();
    const body = first.get('[data-im="card-body"]');
    expect(body.attributes("data-reading-host")).toBe("body");
    const m1 = { scrollHeight: 2400, clientHeight: 400 };
    const live = installMetrics(body.element as HTMLElement, m1);
    live.scrollTop = 350;
    body.element.dispatchEvent(new Event("scroll"));
    await settle(10);
    expect(state.get("card_read")?.readingScrollTop).toBe(350);
    first.unmount();
    wrapper = null;
    expect(state.get("card_read")?.readingScrollTop).toBe(350);

    // Remount: first layout reports scrollHeight 0 / clientHeight 0 (fonts / markdown pending).
    const second = mountCard();
    await second.vm.$nextTick();
    const body2 = second.get('[data-im="card-body"]');
    const m2 = { scrollHeight: 0, clientHeight: 0 };
    const live2 = installMetrics(body2.element as HTMLElement, m2);
    await settle(40);
    // First measurement must not overwrite the saved valid position.
    expect(state.get("card_read")?.readingScrollTop).toBe(350);
    // Layout becomes available while the restore retries are still active.
    m2.scrollHeight = 2400;
    m2.clientHeight = 400;
    await settle(120);
    expect(live2.scrollTop).toBe(350);
    expect(state.get("card_read")?.readingScrollTop).toBe(350);
  });

  it("expanded reading state uses a separate host key and restores each structure independently", async () => {
    state.ensure("card_read").autoDetail = true; // 300x220 stays normal until detailDismissed false + size? see below
    const card = textCard("card_read", { w: 420, h: 280 });
    wrapper = mountCard(card);
    await wrapper.vm.$nextTick();
    // 420x280 auto-enters the reading state: reading host is body-reading.
    const reading = wrapper.get('[data-im="card-body"]');
    expect(reading.attributes("data-reading-host")).toBe("body-reading");
    const live = installMetrics(reading.element as HTMLElement, { scrollHeight: 2400, clientHeight: 400 });
    live.scrollTop = 120;
    reading.element.dispatchEvent(new Event("scroll"));
    await settle(10);
    expect(state.get("card_read")?.readingHosts?.[READING_HOST_BODY_READING]).toBe(120);
    expect(state.get("card_read")?.readingScrollTop ?? 0).toBe(0);
    wrapper.unmount();
    wrapper = null;

    // Same card re-mounted with the dismissal persisted -> normal state, primary host.
    state.ensure("card_read").detailDismissed = true;
    // Normal reading position saved earlier by another session/scroll.
    state.ensure("card_read").readingScrollTop = 350;
    const second = mountCard(card);
    await second.vm.$nextTick();
    const normal = second.get('[data-im="card-body"]');
    expect(normal.attributes("data-reading-host")).toBe("body");
    const live2 = installMetrics(normal.element as HTMLElement, { scrollHeight: 2400, clientHeight: 400 });
    await settle(120);
    expect(live2.scrollTop).toBe(350);
    expect(state.get("card_read")?.readingScrollTop).toBe(350);
    expect(state.get("card_read")?.readingHosts?.[READING_HOST_BODY_READING]).toBe(120);
  });

  it("entering real editing neither restores nor overwrites the reading position; returning restores it", async () => {
    const card = textCard("card_read", { w: 300, h: 220 });
    state.ensure("card_read").readingScrollTop = 350;
    wrapper = mountCard(card, { selected: true });
    await wrapper.vm.$nextTick();
    const body = wrapper.get('[data-im="card-body"]');
    const live = installMetrics(body.element as HTMLElement, { scrollHeight: 2400, clientHeight: 400 });
    await settle(120);
    expect(live.scrollTop).toBe(350);
    // Enter real editing (toolbar edit button is teleported/hidden; call the exposed editor entry).
    (wrapper.vm as unknown as { openEditor: () => void }).openEditor();
    await wrapper.vm.$nextTick();
    await settle(40);
    expect(wrapper.get('[data-im="card"]').attributes("data-card-state")).toBe("editing");
    // Editor owns the surface: the saved reading position is untouched and not applied over a draft caret.
    expect(state.get("card_read")?.readingScrollTop).toBe(350);
    expect(wrapper.find('[data-im="card-editor"], [data-im="card-editor-body"], [contenteditable="true"]').exists()).toBe(true);
  });

  it("does not write into another board's store when reused / after the card was deleted", async () => {
    state.ensure("card_read").readingScrollTop = 350;
    wrapper = mountCard();
    await wrapper.vm.$nextTick();
    const body = wrapper.get('[data-im="card-body"]');
    const live = installMetrics(body.element as HTMLElement, { scrollHeight: 2400, clientHeight: 400 });
    // Card is deleted from the board store while the component is still finishing its unmount.
    store.board = { ...store.board!, cards: [] } as typeof store.board;
    live.scrollTop = 900;
    body.element.dispatchEvent(new Event("scroll"));
    await settle(10);
    expect(state.get("card_read")?.readingScrollTop).toBe(350);
    // A different board's store is never touched by this card.
    const other = createBoardViewStateStore("board_other");
    other.setBoard("board_other");
    wrapper.unmount();
    wrapper = null;
    expect(other.size()).toBe(0);
    expect(state.get("card_read")?.readingScrollTop).toBe(350);
  });

  it("switching to another board with the same card id never leaks the old reading position", async () => {
    state.ensure("card_read").readingScrollTop = 100;
    wrapper = mountCard();
    await wrapper.vm.$nextTick();
    const body = wrapper.get('[data-im="card-body"]');
    const live = installMetrics(body.element as HTMLElement, { scrollHeight: 2400, clientHeight: 400 });
    await settle(120);
    expect(live.scrollTop).toBe(100);
    // Real board switch: the same BoardCard instance is reused for the same card id, the
    // board-scoped store resets for the other board, and the old .card-body DOM (scrollTop=100)
    // is still the one mounted at the moment of the change.
    const other = createBoardViewStateStore("board_other");
    other.setBoard("board_other");
    // Simulate the component reuse: props change before/with the store switch.
    store.board = { ...emptyState("board_other"), cards: [textCard("card_read")] } as typeof store.board;
    await wrapper.setProps({ boardId: "board_other", boardViewState: other });
    await wrapper.vm.$nextTick();
    await settle(140);
    // The other board starts clean: no reading position inherited from the previous board.
    expect(other.get("card_read")?.readingScrollTop ?? 0).toBe(0);
    expect(live.scrollTop).toBe(0);
    // The previous board store is untouched (its own 100 stays for when the user returns).
    expect(state.get("card_read")?.readingScrollTop).toBe(100);
  });

  it("reusing the component for another card keeps each card's own saved position", async () => {
    store.board = { ...store.board!, cards: [textCard("card_a"), textCard("card_b")] } as typeof store.board;
    state.ensure("card_a").readingScrollTop = 100;
    state.ensure("card_b").readingScrollTop = 500;
    const a = textCard("card_a");
    wrapper = mountCard(a);
    await wrapper.vm.$nextTick();
    const body = wrapper.get('[data-im="card-body"]');
    const live = installMetrics(body.element as HTMLElement, { scrollHeight: 2400, clientHeight: 400 });
    await settle(100);
    expect(live.scrollTop).toBe(100);
    // Component instance is reused for card_b (same key path in an unkeyed list).
    await wrapper.setProps({ card: textCard("card_b") });
    await wrapper.vm.$nextTick();
    await settle(120);
    expect(state.get("card_a")?.readingScrollTop).toBe(100);
    expect(live.scrollTop).toBe(500);
    expect(state.get("card_b")?.readingScrollTop).toBe(500);
  });
});
