/**
 * IRL-E 第二阶段补测（Lead 点名的两条未验证项）：
 * 1) 平移 **+ 缩放** 组合之后展开**不改变任何卡片外框**（F1 改写：旧「展开槽位被拉进可视区」已删除）；
 * 2) §8.4 尺寸操作不丢草稿：调整尺寸 / 展开收起一轮之后，本机草稿原文与归属不变。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { createPinia, setActivePinia } from "pinia";
import { mount, type VueWrapper } from "@vue/test-utils";
import { nextTick } from "vue";
import BoardCanvas from "../BoardCanvas.vue";
import { ENTER_BUFFER_PX, EXIT_BUFFER_PX } from "../../../interactive/render/viewportCulling";
import * as imApi from "../../../services/interactive";
import { useInteractiveStore } from "../../../stores/interactive";
import { emptyState } from "../../../interactive/board";
import { cardDraftKey } from "../../../interactive/drafts";
import type { BoardCard as BoardCardModel, BoardState } from "../../../interactive/types";

const VIEW_LEFT = 40;
const VIEW_TOP = 100;
const VIEW_W = 3000;
const VIEW_H = 2000;
const STAMP = "2026-10-13T00:00:00.000Z";

function mkCard(id: string, x: number, y: number, w = 120, h = 80, patch: Partial<BoardCardModel> = {}): BoardCardModel {
  return {
    id,
    kind: "text",
    content: "卡片 " + id,
    meta: {},
    x,
    y,
    w,
    h,
    checked: false,
    hidden: false,
    folded: false,
    bookmarked: false,
    deleted: false,
    createdAt: STAMP,
    updatedAt: STAMP,
    ...patch,
  };
}

function board(cards: BoardCardModel[], patch: Partial<BoardState> = {}): BoardState {
  return { ...emptyState("board_t"), cards, ...patch };
}

function pointer(type: string, x: number, y: number): MouseEvent {
  return new MouseEvent(type, { clientX: x, clientY: y, bubbles: true, cancelable: true });
}

function styleOf(element: Element | undefined): Record<string, string> {
  const out: Record<string, string> = {};
  for (const part of (element?.getAttribute("style") ?? "").split(";")) {
    const at = part.indexOf(":");
    if (at < 0) continue;
    out[part.slice(0, at).trim()] = part.slice(at + 1).trim();
  }
  return out;
}

const px = (value: string | undefined): number => Number.parseFloat((value ?? "").replace("px", ""));

function cardElements(wrapper: VueWrapper, cardId: string) {
  return wrapper.findAll('[data-im="card"]').filter((item) => item.attributes("data-card-id") === cardId);
}

/** DOM geometry is only read for a card that is deliberately and sequentially mounted. */
function rectOfCard(wrapper: VueWrapper, cardId: string): { x: number; y: number; w: number; h: number } {
  const matches = cardElements(wrapper, cardId);
  expect(matches, "expected exactly one mounted card " + cardId).toHaveLength(1);
  const style = styleOf(matches[0].element);
  const rect = { x: px(style.left), y: px(style.top), w: px(style.width), h: px(style.height) };
  expect(Object.values(rect).every(Number.isFinite), "mounted card geometry must be finite").toBe(true);
  return rect;
}

/** Layer 1: read declared board geometry, never a DOM proxy for an unmounted card. */
function geometryOfCard(boardState: BoardState | null | undefined, id: string): { x: number; y: number; w: number; h: number } {
  expect(boardState, "board state is required for formal geometry").toBeTruthy();
  const card = boardState!.cards.find((item) => item.id === id);
  expect(card, "missing formal card " + id).toBeDefined();
  return { x: card!.x, y: card!.y, w: card!.w, h: card!.h };
}

async function settle(times = 3): Promise<void> {
  for (let i = 0; i < times; i += 1) {
    await nextTick();
    await new Promise<void>((resolve) => {
      if (typeof requestAnimationFrame === "function") requestAnimationFrame(() => resolve());
      else setTimeout(resolve, 0);
    });
  }
  await nextTick();
}

function mountedView(wrapper: VueWrapper): { x: number; y: number; scale: number } {
  const transform = styleOf(wrapper.get(".board-surface").element).transform ?? "";
  const scale = Number(/scale\(([\d.]+)\)/.exec(transform)?.[1] ?? Number.NaN);
  const translated = /translate\((-?[\d.]+)px,\s*(-?[\d.]+)px\)/.exec(transform);
  const x = Number(translated?.[1] ?? Number.NaN);
  const y = Number(translated?.[2] ?? Number.NaN);
  expect([x, y, scale].every(Number.isFinite), "surface must expose a finite production transform: " + transform).toBe(true);
  return { x, y, scale };
}

/** Independent positive-area test against the actual DOM viewport and screen-pixel buffers (frozen contract 160/260). */
function intersectsWorld(rect: { x: number; y: number; w: number; h: number }, view: { x: number; y: number; scale: number }, box: { left: number; top: number; right: number; bottom: number }): boolean {
  return rect.x < box.right && box.left < rect.x + rect.w && rect.y < box.bottom && box.top < rect.y + rect.h;
}

function mountWorldBox(view: { x: number; y: number; scale: number }, viewportW: number, viewportH: number, bufferPx: number) {
  const left = -view.x / view.scale;
  const top = -view.y / view.scale;
  return {
    left: left - bufferPx / view.scale,
    top: top - bufferPx / view.scale,
    right: left + viewportW / view.scale + bufferPx / view.scale,
    bottom: top + viewportH / view.scale + bufferPx / view.scale,
  };
}

function stubGeometry(wrapper: VueWrapper): HTMLElement {
  const view = wrapper.get(".board-viewport").element as HTMLElement;
  const shell = wrapper.get(".board-shell").element as HTMLElement;
  const rect = () =>
    ({ left: VIEW_LEFT, top: VIEW_TOP, right: VIEW_LEFT + VIEW_W, bottom: VIEW_TOP + VIEW_H, width: VIEW_W, height: VIEW_H, x: VIEW_LEFT, y: VIEW_TOP, toJSON: () => ({}) }) as DOMRect;
  view.getBoundingClientRect = rect;
  shell.getBoundingClientRect = rect;
  Object.defineProperty(view, "clientWidth", { value: VIEW_W, configurable: true });
  Object.defineProperty(view, "clientHeight", { value: VIEW_H, configurable: true });
  return view;
}

let wrapper: VueWrapper | null = null;
let store: ReturnType<typeof useInteractiveStore>;

function mountCanvas(): VueWrapper {
  wrapper = mount(BoardCanvas, { attachTo: document.body });
  stubGeometry(wrapper);
  return wrapper;
}

beforeEach(() => {
  localStorage.clear();
  setActivePinia(createPinia());
  store = useInteractiveStore();
  store.boardId = "board_t";
  vi.spyOn(store, "commit").mockImplementation((next: BoardState, _label: string) => {
    store.board = { ...next, boardId: store.boardId };
  });
  vi.spyOn(imApi, "saveBoardState").mockResolvedValue({} as never);
});

afterEach(() => {
  wrapper?.unmount();
  wrapper = null;
  document.body.innerHTML = "";
  vi.restoreAllMocks();
});

describe("平移 + 缩放之后的展开位置（F1：展开不改几何）", () => {
  it("先平移再滚轮放大：展开不改变卡片外框（可以不在可视区），未展开卡不动", async () => {
    store.board = board([mkCard("c1", 100, 100), mkCard("c2", 100, 900)]);
    const view = mountCanvas();
    const element = view.get(".board-viewport").element as HTMLElement;
    Object.defineProperty(element, "scrollWidth", { value: VIEW_W * 2, configurable: true });
    Object.defineProperty(element, "scrollHeight", { value: VIEW_H * 2, configurable: true });
    Object.defineProperty(element, "scrollLeft", { value: 800, writable: true, configurable: true });
    Object.defineProperty(element, "scrollTop", { value: 600, writable: true, configurable: true });
    element.dispatchEvent(new Event("scroll"));
    await nextTick();
    element.dispatchEvent(
      new WheelEvent("wheel", {
        clientX: VIEW_LEFT + VIEW_W / 2,
        clientY: VIEW_TOP + VIEW_H / 2,
        deltaY: -462,
        deltaMode: 0,
        bubbles: true,
        cancelable: true,
      }),
    );
    await nextTick();

    // The jsdom stub is installed after mount: notify the production viewport-resize path,
    // then wait for render planning instead of reading stale zero-size layout immediately.
    window.dispatchEvent(new Event("resize"));
    await settle();
    const initialView = mountedView(view);
    expect(initialView.scale).toBeGreaterThan(1.5);

    // Layer 1: formal board geometry before any display-state change.
    const beforeC1 = geometryOfCard(store.board, "c1");
    const beforeC2 = geometryOfCard(store.board, "c2");
    expect(beforeC1).toEqual({ x: 100, y: 100, w: 120, h: 80 });
    expect(beforeC2).toEqual({ x: 100, y: 900, w: 120, h: 80 });
    const originalC1 = store.board!.cards.find((card) => card.id === "c1")!;
    const originalC2 = store.board!.cards.find((card) => card.id === "c2")!;
    const originalContent = { c1: originalC1.content, c2: originalC2.content };

    // Layer 2: prove both cards are outside BOTH the viewport and the production enter/exit buffers.
    // Neither is selected nor pinned by an activation/toolbar owner (selection starts empty).
    expect(store.board!.selection).toEqual([]);
    const offscreenBox = mountWorldBox(initialView, VIEW_W, VIEW_H, EXIT_BUFFER_PX);
    expect(EXIT_BUFFER_PX).toBeGreaterThanOrEqual(ENTER_BUFFER_PX);
    expect(intersectsWorld(beforeC1, initialView, offscreenBox), "c1 must be outside viewport + exit buffer").toBe(false);
    expect(intersectsWorld(beforeC2, initialView, offscreenBox), "c2 must be outside viewport + exit buffer").toBe(false);
    // Layer 2: viewport culling is allowed to unmount them, but only under the explicitly proved condition.
    expect(cardElements(view, "c1"), "c1 should be unmounted while offscreen").toHaveLength(0);
    expect(cardElements(view, "c2"), "c2 should be unmounted while offscreen").toHaveLength(0);

    // Layer 3: production locate-card (display-state gesture, not a store mutation) brings c1 back.
    window.dispatchEvent(new CustomEvent("qio:interactive:locate-card", { detail: { cardId: "c1" } }));
    await settle(4);
    const c1View = mountedView(view);
    expect(intersectsWorld(beforeC1, c1View, mountWorldBox(c1View, VIEW_W, VIEW_H, 0))).toBe(true);
    expect(rectOfCard(view, "c1"), "c1 remounts at its formal rectangle after locating").toEqual(beforeC1);
    expect(geometryOfCard(store.board, "c1")).toEqual(beforeC1);
    expect(geometryOfCard(store.board, "c2")).toEqual(beforeC2);
    expect(store.board!.cards.find((card) => card.id === "c1")!.content).toBe(originalContent.c1);
    // A hidden-but-buffered card may still be unmounted; c2 stays formally untouched.
    expect(cardElements(view, "c2").length).toBeLessThanOrEqual(1);

    // Expand while mounted: geometry never changes; c1 still renders exactly once with its original content.
    expect(store.toggleCardPreview("c1")).toBe(true);
    await nextTick();
    expect(geometryOfCard(store.board, "c1")).toEqual(beforeC1);
    expect(geometryOfCard(store.board, "c2")).toEqual(beforeC2);
    expect(rectOfCard(view, "c1"), "expansion must not move or resize c1").toEqual(beforeC1);
    expect(cardElements(view, "c1")).toHaveLength(1);
    expect(store.board!.cards.find((card) => card.id === "c1")!.content).toBe(originalContent.c1);
    expect(wrapper!.text()).toContain(originalContent.c1);
    expect(store.isCardPreviewExpanded("c1")).toBe(true);

    // Locate the previously unmounted c2 as well: it remounts once at the original geometry.
    window.dispatchEvent(new CustomEvent("qio:interactive:locate-card", { detail: { cardId: "c2" } }));
    await settle(4);
    expect(rectOfCard(view, "c2"), "c2 remounts at its formal rectangle after locating").toEqual(beforeC2);
    expect(geometryOfCard(store.board, "c2")).toEqual(beforeC2);
    expect(store.board!.cards.find((card) => card.id === "c2")!.content).toBe(originalContent.c2);
    // No duplicate node ids; mounted cards are exactly the unique ones that are expected to be visible.
    const mountedIds = cardElements(view, "c2").map((item) => item.attributes("data-card-id"));
    expect(mountedIds).toEqual(["c2"]);
    expect(cardElements(view, "c1").length).toBeLessThanOrEqual(1);
    const counted = [...view.findAll('[data-im="card"]')].map((item) => item.attributes("data-card-id"));
    expect(new Set(counted).size).toBe(counted.length);
    // Expansion and locating are display state only; neither commits board data nor schedules a save.
    expect(store.commit).toHaveBeenCalledTimes(0);
    expect(imApi.saveBoardState).toHaveBeenCalledTimes(0);

    // Collapse restores the regular rendering state without moving formal or displayed geometry.
    expect(store.collapseAllPreviews()).toBe(1);
    await nextTick();
    expect(store.isCardPreviewExpanded("c1")).toBe(false);
    expect(geometryOfCard(store.board, "c1")).toEqual(beforeC1);
    expect(geometryOfCard(store.board, "c2")).toEqual(beforeC2);
    expect(rectOfCard(view, "c2")).toEqual(beforeC2);
    if (cardElements(view, "c1").length) expect(rectOfCard(view, "c1")).toEqual(beforeC1);
    expect(store.board!.cards.find((card) => card.id === "c1")!.content).toBe(originalContent.c1);
    expect(store.commit).toHaveBeenCalledTimes(0);
    expect(imApi.saveBoardState).toHaveBeenCalledTimes(0);
  });
});

describe("尺寸操作不丢草稿（§8.4 的一半）", () => {
  it("调整尺寸之后：本机草稿原文与归属不变，正文也不变", async () => {
    store.board = board([mkCard("c1", 100, 100, 200, 120, { content: "已写入的正文" })], { selection: ["c1"] });
    store.setCardDraftInput("c1", { text: "还没提交的草稿内容" });
    const view = mountCanvas();
    const key = cardDraftKey("c1");
    expect(store.draftFor(key)).toBe("还没提交的草稿内容");

    const handle = view.get('[data-resize-card-id="c1"] [data-resize-handle="se"]').element;
    handle.dispatchEvent(pointer("pointerdown", VIEW_LEFT + 300, VIEW_TOP + 220));
    document.dispatchEvent(pointer("pointermove", VIEW_LEFT + 360, VIEW_TOP + 260));
    document.dispatchEvent(pointer("pointerup", VIEW_LEFT + 360, VIEW_TOP + 260));
    await nextTick();

    expect(store.board!.cards[0]).toMatchObject({ x: 100, y: 100, w: 260, h: 160, content: "已写入的正文" });
    expect(store.draftFor(key)).toBe("还没提交的草稿内容");
  });

  it("展开 → 收起一轮之后再调尺寸：草稿仍在（重新渲染不丢草稿）", async () => {
    store.board = board([mkCard("c1", 100, 100)], { selection: ["c1"] });
    store.setCardDraftInput("c1", { text: "展开期间的草稿" });
    const view = mountCanvas();
    const key = cardDraftKey("c1");

    store.toggleCardPreview("c1");
    await nextTick();
    expect(store.draftFor(key)).toBe("展开期间的草稿");
    store.collapseAllPreviews();
    await nextTick();
    expect(store.draftFor(key)).toBe("展开期间的草稿");

    view.get('[data-resize-card-id="c1"] [data-resize-handle="se"]').element.dispatchEvent(
      pointer("pointerdown", VIEW_LEFT + 220, VIEW_TOP + 180),
    );
    document.dispatchEvent(pointer("pointermove", VIEW_LEFT + 250, VIEW_TOP + 200));
    document.dispatchEvent(pointer("pointerup", VIEW_LEFT + 250, VIEW_TOP + 200));
    await nextTick();
    expect(store.draftFor(key)).toBe("展开期间的草稿");
    expect(store.board!.cards[0].content).toBe("卡片 c1");
  });
});
