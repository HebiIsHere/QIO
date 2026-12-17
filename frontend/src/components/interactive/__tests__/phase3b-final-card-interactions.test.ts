/**
 * Phase 3B final lightweight acceptance — remaining core interactions.
 * Real Pinia store, real production pointer/keyboard handlers, and real rendered SVG/DOM.
 * These focused tests complement the existing closeout tests; they do not replace
 * viewport-culling, painter, or lite-pointer suites.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount, type VueWrapper } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { nextTick } from "vue";
import BoardCanvas from "../BoardCanvas.vue";
import { useInteractiveStore } from "../../../stores/interactive";
import * as imApi from "../../../services/interactive";
import { addLink, createGroup, emptyState, normalizeState } from "../../../interactive/board";
import { WHEEL_ZOOM_SENSITIVITY, wheelZoomFactor, type Viewport } from "../../../interactive/viewport";
import { CARD_ANCHOR_GAP, linkAnchor, offsetCardAnchor } from "../../../interactive/linkEndpoints";
import { setEditorText } from "../../../interactive/__tests__/editorHarness";
import type { BoardCard, BoardGroup, BoardLink, BoardState, BoardStateResponse } from "../../../interactive/types";

vi.mock("../../../services/interactive", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../../services/interactive")>();
  const calls = ["fetchBoardState", "fetchVisibleRange", "fetchIntents", "fetchIntentViews", "fetchUnderstanding", "fetchExecutions", "saveBoardState", "saveDrafts", "previewMaterialImpact", "checkMaterialImpact", "submitBoard", "approveIntent", "rejectIntent", "batchDecide", "advanceIntent", "updateIntentPreview"];
  const mocked: Record<string, unknown> = { ...actual };
  for (const name of calls) mocked[name] = vi.fn();
  return mocked;
});

const BOARD = "board_t";
const STAMP = "2026-01-01T00:00:00.000Z";
const W = 1200;
const H = 900;

function mkCard(id: string, x: number, y: number, w = 200, h = 120, extra: Partial<BoardCard> = {}): BoardCard {
  return { id, kind: "text", content: "正文 " + id, meta: {}, x, y, w, h, checked: false, hidden: false, folded: false, bookmarked: false, deleted: false, createdAt: STAMP, updatedAt: STAMP, ...extra };
}
function board(cards: BoardCard[], patch: Partial<BoardState> = {}): BoardState {
  return { ...emptyState(BOARD), boardId: BOARD, cards, ...patch };
}
function pointer(type: string, x: number, y: number, opts: Partial<MouseEventInit> = {}): MouseEvent {
  return new MouseEvent(type, { clientX: x, clientY: y, button: 0, bubbles: true, cancelable: true, ...opts });
}
function screenOf(view: Viewport, bx: number, by: number): { x: number; y: number } {
  return { x: view.x + bx * view.scale, y: view.y + by * view.scale };
}
async function flush(times = 4): Promise<void> {
  for (let i = 0; i < times; i += 1) {
    await nextTick();
    await flushPromises();
    await new Promise<void>((resolve) => {
      if (typeof requestAnimationFrame === "function") requestAnimationFrame(() => resolve());
      else setTimeout(resolve, 0);
    });
  }
  await nextTick();
}
function attrText(el: { attributes(name: string): string | undefined }, name: string): string {
  const value = el.attributes(name);
  expect(value, "missing DOM attribute " + name).toBeDefined();
  return value!;
}

/** jsdom lacks a Canvas2D backend. Supply a recording no-op CanvasRenderingContext2D (as the existing layer tests do)
 * so the real BoardLiteLayer/painter executes and reports its painted count; it never supplies expected results. */
function makeFakeCanvasContext(): CanvasRenderingContext2D {
  const state: Record<string, unknown> = { fillStyle: "", strokeStyle: "", font: "", globalAlpha: 1, textBaseline: "", lineWidth: 1, globalCompositeOperation: "source-over", lineCap: "butt", lineJoin: "miter", miterLimit: 10, shadowBlur: 0, shadowColor: "transparent", shadowOffsetX: 0, shadowOffsetY: 0, filter: "none", imageSmoothingEnabled: true, imageSmoothingQuality: "low", direction: "inherit", textAlign: "start", fontKerning: "auto", fontStretch: "normal", fontVariantCaps: "normal", letterSpacing: "0px", wordSpacing: "0px", textRendering: "auto" };
  const noop = () => undefined;
  const methods: Record<string, unknown> = { measureText: (text: string) => ({ width: String(text).length * 7, actualBoundingBoxAscent: 12, actualBoundingBoxDescent: 4, actualBoundingBoxLeft: 0, actualBoundingBoxRight: String(text).length * 7, fontBoundingBoxAscent: 14, fontBoundingBoxDescent: 4 }), getLineDash: () => [], getTransform: () => ({ a: 1, b: 0, c: 0, d: 1, e: 0, f: 0 }), isPointInPath: () => false, data: new Uint8ClampedArray(4), canvas: null };
  return new Proxy(state, {
    get(target, prop) {
      if (typeof prop === "string") {
        if (prop in target) return target[prop];
        if (prop in methods) return methods[prop];
        return noop;
      }
      return undefined;
    },
    set(target, prop, value) { if (typeof prop === "string" && prop !== "canvas") target[prop] = value; return true; },
  }) as unknown as CanvasRenderingContext2D;
}

let wrapper: VueWrapper | null = null;
let store: ReturnType<typeof useInteractiveStore>;
let view: Viewport = { x: 0, y: 0, scale: 1 };

function setView(next: Viewport = { x: 0, y: 0, scale: 1 }): Viewport {
  view = next;
  localStorage.setItem("qio-board-view:" + BOARD, JSON.stringify(next));
  localStorage.setItem("qio-board-hint-seen", "1");
  return next;
}
function mountCanvas(): VueWrapper {
  wrapper = mount(BoardCanvas, { attachTo: document.body });
  const v = wrapper.get(".board-viewport").element as HTMLElement;
  const shell = wrapper.get(".board-shell").element as HTMLElement;
  const rect = () => ({ left: 0, top: 0, right: W, bottom: H, width: W, height: H, x: 0, y: 0, toJSON: () => ({}) }) as DOMRect;
  v.getBoundingClientRect = rect;
  shell.getBoundingClientRect = rect;
  Object.defineProperty(v, "clientWidth", { value: W, configurable: true });
  Object.defineProperty(v, "clientHeight", { value: H, configurable: true });
  window.dispatchEvent(new Event("resize"));
  return wrapper;
}
function vp(): HTMLElement { return wrapper!.get(".board-viewport").element as HTMLElement; }
function cardArticle(id: string): HTMLElement | null {
  const hit = wrapper?.findAll('article[data-im="card"]').find((el) => el.attributes("data-card-id") === id);
  return hit ? (hit.element as HTMLElement) : null;
}
function domIds(): string[] { return (wrapper?.findAll('[data-im="card"]') ?? []).map((el) => String(el.attributes("data-card-id"))); }
function surfaceView(): Viewport {
  const t = (wrapper!.get(".board-surface").element as HTMLElement).style.transform;
  const m = /translate\((-?[\d.]+)px,\s*(-?[\d.]+)px\)\s*scale\(([\d.]+)\)/.exec(t);
  expect(m, "expected production surface transform: " + t).toBeTruthy();
  return { x: Number(m![1]), y: Number(m![2]), scale: Number(m![3]) };
}
function watchCommit(): string[] {
  const labels: string[] = [];
  vi.spyOn(store, "commit").mockImplementation((next: BoardState, label: string) => {
    labels.push(label);
    store.board = { ...next, boardId: store.boardId };
  });
  return labels;
}
function byId(id: string): BoardCard {
  const result = store.board?.cards.find((c) => c.id === id);
  expect(result, "missing card " + id).toBeDefined();
  return result!;
}
function rectOf(card: BoardCard): { x: number; y: number; w: number; h: number } {
  return { x: card.x, y: card.y, w: card.w, h: card.h };
}
function bezierPoints(d: string): Array<[number, number]> {
  const numbers = (d.match(/-?\d+(?:\.\d+)?/g) ?? []).map(Number);
  expect(numbers.length, "expected a cubic SVG path, got " + d).toBe(8);
  return [[numbers[0], numbers[1]], [numbers[6], numbers[7]]];
}
function onBoundary(point: [number, number], rect: { x: number; y: number; w: number; h: number }, tolerance = 0.08): boolean {
  const [px, py] = point;
  const near = (a: number, b: number) => Math.abs(a - b) <= tolerance;
  const withinX = px >= rect.x - tolerance && px <= rect.x + rect.w + tolerance;
  const withinY = py >= rect.y - tolerance && py <= rect.y + rect.h + tolerance;
  return ((near(px, rect.x) || near(px, rect.x + rect.w)) && withinY) || ((near(py, rect.y) || near(py, rect.y + rect.h)) && withinX);
}

beforeEach(() => {
  localStorage.clear();
  setActivePinia(createPinia());
  vi.clearAllMocks();
  store = useInteractiveStore();
  store.boardId = BOARD;
  store.board = board([]);
  store.boardLoadedOnce = true;
  vi.mocked(imApi.fetchBoardState).mockResolvedValue({ board: { id: BOARD, title: "验收板" }, state: store.board!, seq: 1, baseline: null, submissions: [], drafts: { drafts: {}, updatedAt: STAMP } } as unknown as BoardStateResponse);
  vi.mocked(imApi.saveBoardState).mockResolvedValue({ ok: true, seq: 2, savedAt: STAMP, state: store.board! } as never);
  vi.mocked(imApi.saveDrafts).mockResolvedValue({ drafts: {}, updatedAt: STAMP } as never);
  vi.mocked(imApi.fetchVisibleRange).mockResolvedValue({ visibleRange: null } as never);
  vi.mocked(imApi.fetchIntents).mockResolvedValue({ intents: [], conflicts: [], batchAvailable: false } as never);
  vi.mocked(imApi.fetchIntentViews).mockResolvedValue({ views: [] } as never);
  vi.mocked(imApi.fetchUnderstanding).mockResolvedValue({ status: "idle", summary: null } as never);
  vi.mocked(imApi.fetchExecutions).mockResolvedValue({ executions: [], records: [], total: 0 } as never);
  vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockImplementation(() => makeFakeCanvasContext());
  vi.spyOn(HTMLCanvasElement.prototype, "toDataURL").mockReturnValue("data:image/png;base64,");
  vi.spyOn(HTMLCanvasElement.prototype, "toBlob").mockImplementation((callback: BlobCallback | null) => { callback?.(new Blob()); });
  view = { x: 0, y: 0, scale: 1 };
});
afterEach(async () => {
  // A real production commit schedules a 450 ms debounced save in the Pinia store closure.
  // Let that own operation settle before unmount/clearing mocks so it cannot leak into the next test.
  await new Promise<void>((resolve) => setTimeout(resolve, 560));
  await flushPromises();
  try { wrapper?.unmount(); } catch { /* already unmounted by reopen test */ }
  wrapper = null;
  document.body.innerHTML = "";
  localStorage.clear();
  vi.restoreAllMocks();
});

describe("Phase 3B final lightweight interactions", () => {
  it("I01–I05: Ctrl preserve/add/cancel, Shift multi-select, blank cancel/add use real store.selection", async () => {
    const c1 = mkCard("c1", 80, 120), c2 = mkCard("c2", 360, 120), c3 = mkCard("c3", 640, 120);
    setView({ x: 0, y: 0, scale: 1 });
    store.board = board([c1, c2, c3]);
    const labels = watchCommit();
    mountCanvas();
    await flush();
    const click = async (x: number, y: number, opts: Partial<MouseEventInit> = {}) => {
      const target = cardArticle((wrapper!.findAll('article[data-im="card"]').find((el) => {
        const st = (el.element as HTMLElement).style; const bx = parseFloat(st.left), by = parseFloat(st.top), bw = parseFloat(st.width), bh = parseFloat(st.height);
        return x >= bx && x <= bx + bw && y >= by && y <= by + bh;
      })?.attributes("data-card-id")) ?? "") ?? vp();
      target.dispatchEvent(pointer("pointerdown", x, y, opts));
      await nextTick();
      window.dispatchEvent(pointer("pointerup", x, y, opts));
      await flush();
    };
    // Ctrl on first card: starts the selection set; then Ctrl on c2 keeps c1.
    await click(180, 180, { ctrlKey: true });
    expect(store.board!.selection).toEqual(["c1"]);
    await click(460, 180, { ctrlKey: true });
    expect(store.board!.selection).toEqual(["c1", "c2"]);
    expect(cardArticle("c2")).not.toBeNull();
    // Ctrl cancels only the selected c2, preserves c1 and unrelated c3.
    await click(460, 180, { ctrlKey: true });
    expect(store.board!.selection).toEqual(["c1"]);
    expect(store.board!.cards.map((c) => c.id)).toEqual(["c1", "c2", "c3"]);
    await click(720, 180);
    expect(store.board!.selection).toEqual(["c3"]);
    // Shift follows the existing additive rule (same additive branch as Ctrl).
    await click(180, 180, { shiftKey: true });
    expect(store.board!.selection).toEqual(["c3", "c1"]);
    // Real blank single click clears selection, without moving cards/views or scheduling a content save.
    const blank = screenOf({ x: 0, y: 0, scale: 1 }, 1100, 820);
    vp().dispatchEvent(pointer("pointerdown", blank.x, blank.y));
    await nextTick();
    window.dispatchEvent(pointer("pointerup", blank.x, blank.y));
    await flush();
    expect(store.board!.selection).toEqual([]);
    expect(store.board!.cards.map(rectOf)).toEqual([rectOf(c1), rectOf(c2), rectOf(c3)]);
    expect(imApi.saveBoardState).not.toHaveBeenCalled();
    // Blank double-click adds exactly one text card, with unique id and selection.
    const blankAdd = { x: 1020, y: 780 };
    await click(blankAdd.x, blankAdd.y);
    vp().dispatchEvent(new MouseEvent("dblclick", { clientX: blankAdd.x, clientY: blankAdd.y, button: 0, bubbles: true, cancelable: true }));
    await flush(6);
    expect(store.board!.cards).toHaveLength(4);
    const added = store.board!.cards[3];
    expect(added.kind).toBe("text");
    expect(new Set(store.board!.cards.map((c) => c.id)).size).toBe(4);
    expect(store.board!.selection).toEqual([added.id]);
    expect(labels).toContain("双击空白处新建文字卡");
    expect(store.board!.cards.slice(0, 3).map(rectOf)).toEqual([rectOf(c1), rectOf(c2), rectOf(c3)]);
    expect(imApi.saveBoardState).not.toHaveBeenCalled(); // internal commit is spied; no fake save count.
  });

  it("I06: dragging a group member keeps membership and commits the member's position", async () => {
    setView({ x: 0, y: 0, scale: 1 });
    let state = board([mkCard("a", 80, 120), mkCard("b", 80, 270), mkCard("c", 920, 620)]);
    state = createGroup(state, ["a", "b"], "测试组");
    store.board = state;
    const groupBefore = store.board!.groups[0];
    const beforeA = rectOf(byId("a")), beforeB = rectOf(byId("b")), beforeC = rectOf(byId("c"));
    mountCanvas();
    await flush();
    // Drag inside the member body horizontally far enough to leave the group frame.
    const from = screenOf(view, beforeA.x + 50, beforeA.y + 50);
    const to = { x: from.x + 520, y: from.y + 80 };
    const art = cardArticle("a"); expect(art).not.toBeNull();
    art!.dispatchEvent(pointer("pointerdown", from.x, from.y));
    await nextTick();
    window.dispatchEvent(pointer("pointermove", to.x, to.y));
    window.dispatchEvent(pointer("pointermove", to.x, to.y));
    await nextTick();
    // Preview only during gesture: formal geometry and group membership are unchanged.
    expect(rectOf(byId("a"))).toEqual(beforeA);
    expect(rectOf(byId("b"))).toEqual(beforeB);
    expect(store.board!.groups[0].members).toEqual(["a", "b"]);
    window.dispatchEvent(pointer("pointerup", to.x, to.y));
    await flush(5);
    const movedA = byId("a");
    const expectedDropX = beforeA.x + 520, expectedDropY = beforeA.y + 80;
    // dropCard may snap the dropped card to the nearest free spot when the literal drop overlaps c.
    // Require the real position to move in the intended direction and remain adjacent to the intended drop.
    // With the unrelated card out of the drop path, the drag lands at the real pointer-derived target (no snap).
    expect(movedA.x).toBeCloseTo(expectedDropX, 0);
    expect(movedA.y).toBeCloseTo(expectedDropY, 0);
    expect(movedA.x + movedA.w <= beforeC.x || movedA.x >= beforeC.x + beforeC.w || movedA.y + movedA.h <= beforeC.y || movedA.y >= beforeC.y + beforeC.h).toBe(true);
    expect(rectOf(byId("c"))).toEqual(beforeC);
    // The remaining member is reflowed by the existing production arrangeGroupMembers rule after a member leaves.
    expect(byId("b").x).toBe(store.board!.groups[0].x + 16);
    expect(byId("b").y).toBe(store.board!.groups[0].y + 58);
    expect(store.board!.groups.length).toBeGreaterThanOrEqual(1);
    const groupAfter = store.board!.groups[0];
    expect(groupBefore.members).toEqual(["a", "b"]);
    // A member dragged out: membership must reflect the actual drop result (not stale ids).
    expect(groupAfter.members).toEqual(["b"]);
    expect(groupAfter.members).not.toContain("a");
    expect(imApi.saveBoardState).not.toHaveBeenCalled();
  });

  it("I07: dragging the whole group moves all members, preserves relative offsets, and does not alter other cards", async () => {
    setView({ x: 0, y: 0, scale: 1 });
    let state = board([mkCard("a", 80, 120), mkCard("b", 80, 270), mkCard("c", 520, 120)]);
    state = createGroup(state, ["a", "b"], "整体组");
    store.board = state;
    const before = { a: rectOf(byId("a")), b: rectOf(byId("b")), c: rectOf(byId("c")), g: { ...store.board!.groups[0] } };
    const membersBefore = [...store.board!.groups[0].members];
    const labels = watchCommit();
    mountCanvas();
    await flush();
    const groupEl = wrapper!.findAll('[data-im="group"]').find((el) => el.attributes("data-group-id") === before.g.id);
    expect(groupEl, "expected rendered group frame").toBeTruthy();
    const head = groupEl!.find('[data-im="group-head"]');
    const headStyle = (head.element as HTMLElement).style;
    const t = (wrapper!.get(".board-surface").element as HTMLElement).style.transform;
    expect(t).toContain("scale(1)");
    // Group head coordinates are live CSS document coordinates in the product (scaled surface);
    // pick a position inside the group's header from its declared rect/offset rather than looking for a hidden DOM node.
    const rect = groupEl!.element.getBoundingClientRect();
    const startX = Number.isFinite(rect.left) ? rect.left + 28 : before.g.x + 28;
    const startY = Number.isFinite(rect.top) ? rect.top + 20 : before.g.y + 20;
    const handle = groupEl!.find('[data-im="group-drag-handle"]');
    expect(handle.exists()).toBe(true);
    handle.element.dispatchEvent(pointer("pointerdown", startX, startY));
    await nextTick();
    document.dispatchEvent(pointer("pointermove", startX + 96, startY + 48));
    document.dispatchEvent(pointer("pointermove", startX + 96, startY + 48));
    await nextTick();
    // Group drag preview doesn't mutate committed cards or membership before release.
    expect(rectOf(byId("a"))).toEqual(before.a);
    expect(rectOf(byId("b"))).toEqual(before.b);
    expect(store.board!.groups[0].members).toEqual(membersBefore);
    document.dispatchEvent(pointer("pointerup", startX + 96, startY + 48));
    await flush(5);
    // The geometry may be adjusted by the production avoidOverlaps rule; require equal deltas for both members.
    const afterA = rectOf(byId("a")), afterB = rectOf(byId("b"));
    const dxA = afterA.x - before.a.x, dyA = afterA.y - before.a.y;
    const dxB = afterB.x - before.b.x, dyB = afterB.y - before.b.y;
    expect(dxA).toBeGreaterThan(90);
    expect(Math.abs(dxA - 96)).toBeLessThanOrEqual(64);
    expect(dyA).toBeCloseTo(48, 0);
    expect(dxB).toBeCloseTo(dxA, 3);
    expect(dyB).toBeCloseTo(dyA, 3);
    expect(afterB.x - afterA.x).toBe(before.b.x - before.a.x);
    expect(afterB.y - afterA.y).toBe(before.b.y - before.a.y);
    expect(rectOf(byId("c"))).toEqual(before.c);
    expect(store.board!.groups[0].members).toEqual(membersBefore);
    expect(store.board!.groups[0]).toMatchObject({ x: before.g.x + dxA, y: before.g.y + dyA, w: before.g.w, h: before.g.h });
    expect(labels.filter((l) => l.includes("移动组"))).toHaveLength(1);
    expect(vi.mocked(imApi.saveBoardState).mock.calls.length <= 1).toBe(true);
  });

  it("I08: resizing a card updates its width/height and the existing link path endpoints follow the new rectangle", async () => {
    setView({ x: 0, y: 0, scale: 1 });
    let state = board([mkCard("a", 80, 120, 200, 120), mkCard("b", 500, 120, 200, 120)], { selection: ["a"] });
    state = addLink(state, "a", "b", false, "关联");
    store.board = state;
    const linkId = store.board!.links[0].id;
    const beforeA = rectOf(byId("a")), beforeB = rectOf(byId("b"));
    const labels = watchCommit();
    mountCanvas();
    await flush();
    const path0 = wrapper!.get('[data-link-id="' + linkId + '"] path.line');
    const d0 = attrText(path0, "d");
    const ends0 = bezierPoints(d0);
    expect(ends0[0][0]).toBeGreaterThanOrEqual(beforeA.x + beforeA.w - 0.01); // source is the right side of a
    expect(ends0[1][0]).toBeLessThanOrEqual(beforeB.x + 0.01); // target is on b's left side
    expect(ends0[0][1]).toBeCloseTo(beforeA.y + beforeA.h / 2, 0);
    expect(ends0[1][1]).toBeCloseTo(beforeB.y + beforeB.h / 2, 0);
    const handle = wrapper!.get('[data-resize-card-id="a"] [data-resize-handle="se"]').element as HTMLElement;
    handle.dispatchEvent(pointer("pointerdown", beforeA.x + beforeA.w, beforeA.y + beforeA.h));
    await nextTick();
    document.dispatchEvent(pointer("pointermove", beforeA.x + beforeA.w + 80, beforeA.y + beforeA.h + 40));
    await nextTick();
    document.dispatchEvent(pointer("pointerup", beforeA.x + beforeA.w + 80, beforeA.y + beforeA.h + 40));
    await flush();
    const afterA = rectOf(byId("a"));
    expect(afterA.w).toBeCloseTo(beforeA.w + 80, 0);
    expect(afterA.h).toBeCloseTo(beforeA.h + 40, 0);
    expect(rectOf(byId("b"))).toEqual(beforeB);
    expect(byId("a").content).toBe(beforeA ? "正文 a" : "");
    expect(byId("a").kind).toBe("text");
    expect(store.board!.links).toHaveLength(1);
    expect(store.board!.links[0].id).toBe(linkId);
    expect(store.board!.links[0]).toMatchObject({ src: "a", dst: "b" });
    expect(labels.filter((l) => l.includes("调整卡片尺寸"))).toHaveLength(1);
    // The DOM path is drawn from the new source rect (same target); verify actual coordinates change accordingly.
    const path1 = wrapper!.get('[data-link-id="' + linkId + '"] path.line');
    const d1 = attrText(path1, "d");
    expect(d1).not.toBe(d0);
    const ends1 = bezierPoints(d1);
    expect(ends1[0][0]).toBeGreaterThan(ends0[0][0] + 10);
    expect(ends1[0][1]).toBeGreaterThan(ends0[0][1] + 5);
    expect(ends1[1][0]).toBe(ends0[1][0]);
    expect(ends1[1][1]).toBe(ends0[1][1]);
    expect(ends1[1][0]).toBeLessThanOrEqual(afterA.x + afterA.w + beforeB.x + 1);
    expect(imApi.saveBoardState).not.toHaveBeenCalled();
  });

  it("I09: linking a selected card to another card records the real source/target IDs and boundary endpoints", async () => {
    setView({ x: 0, y: 0, scale: 1 });
    store.board = board([mkCard("a", 80, 120, 200, 120), mkCard("b", 560, 120, 200, 120)], { selection: ["a"] });
    const beforeA = rectOf(byId("a")), beforeB = rectOf(byId("b"));
    const labels = watchCommit();
    mountCanvas();
    await flush();
    const top = wrapper!.findAll('[data-im="connect-point"]').find((el) => el.attributes("data-side") === "top");
    expect(top).toBeTruthy();
    const start = screenOf(view, beforeA.x + beforeA.w / 2, beforeA.y);
    top!.element.dispatchEvent(pointer("pointerdown", start.x, start.y));
    await nextTick();
    const target = screenOf(view, beforeB.x + beforeB.w / 2, beforeB.y + beforeB.h / 2);
    window.dispatchEvent(pointer("pointermove", target.x, target.y));
    await nextTick();
    window.dispatchEvent(pointer("pointerup", target.x, target.y));
    await flush(5);
    expect(store.board!.links).toHaveLength(1);
    const link = store.board!.links[0];
    expect([link.src, link.dst]).toEqual(["a", "b"]);
    expect(link.src).not.toBe(link.dst);
    expect(labels.some((l) => l.includes("新建关系"))).toBe(true);
    expect(wrapper!.find('[data-im="link-meaning"]').exists()).toBe(true);
    expect(rectOf(byId("a"))).toEqual(beforeA);
    expect(rectOf(byId("b"))).toEqual(beforeB);
    const rendered = wrapper!.get('[data-link-id="' + link.id + '"]');
    expect(attrText(rendered, "data-src")).toBe("a");
    expect(attrText(rendered, "data-dst")).toBe("b");
    const endpoints = bezierPoints(attrText(rendered.find("path.line"), "d"));
    // Product contract: endpoints sit on the side anchor and are offset outward by CARD_ANCHOR_GAP.
    expect(CARD_ANCHOR_GAP).toBe(6);
    expect(endpoints[0][0]).toBeCloseTo(beforeA.x + beforeA.w + CARD_ANCHOR_GAP, 3);
    expect(endpoints[0][1]).toBeCloseTo(beforeA.y + beforeA.h / 2, 3);
    expect(endpoints[1][0]).toBeCloseTo(beforeB.x - CARD_ANCHOR_GAP, 3);
    expect(endpoints[1][1]).toBeCloseTo(beforeB.y + beforeB.h / 2, 3);
    expect(vi.mocked(imApi.saveBoardState).mock.calls.length <= 1).toBe(true);
  });

  it("I10: Escape during an active drag cancels without moving the card, creating undo, or saving", async () => {
    setView({ x: 0, y: 0, scale: 1 });
    store.board = board([mkCard("a", 80, 120, 200, 120), mkCard("b", 560, 120, 200, 120)]);
    const before = store.board!.cards.map((c) => rectOf(c));
    const labels = watchCommit();
    mountCanvas();
    await flush();
    const p = screenOf(view, 180, 180);
    const art = cardArticle("a"); expect(art).not.toBeNull();
    art!.dispatchEvent(pointer("pointerdown", p.x, p.y));
    await nextTick();
    window.dispatchEvent(pointer("pointermove", p.x + 70, p.y + 30));
    await nextTick();
    expect(labels).toEqual(["选择卡片"]); // selecting the target on pointerdown, no geometry commit yet
    window.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", code: "Escape", bubbles: true, cancelable: true }));
    await flush();
    window.dispatchEvent(pointer("pointermove", p.x + 150, p.y + 90));
    window.dispatchEvent(pointer("pointerup", p.x + 150, p.y + 90));
    await flush();
    expect(store.board!.cards.map((c) => rectOf(c))).toEqual(before);
    expect(labels).toEqual(["选择卡片"]);
    expect(vi.mocked(imApi.saveBoardState).mock.calls.length <= 1).toBe(true);
    expect(wrapper!.text()).toContain("已取消拖动");
    // No stale resizing/dragging preview remains after cancellation.
    expect((wrapper!.get(".board-surface").element as HTMLElement).style.transform).toContain("scale(1)");
  });

  it("I11: normal-scale middle-button drag pans the view only; board cards and selection remain unchanged", async () => {
    setView({ x: 0, y: 0, scale: 1 });
    store.board = board([mkCard("a", 80, 120), mkCard("b", 560, 120)], { selection: ["b"] });
    const before = store.board!.cards.map((c) => rectOf(c));
    const labels = watchCommit();
    mountCanvas();
    await flush();
    const body = screenOf(view, 180, 180);
    vp().dispatchEvent(pointer("pointerdown", body.x, body.y, { button: 1 }));
    await nextTick();
    window.dispatchEvent(pointer("pointermove", body.x + 44, body.y + 28, { button: 1 }));
    await nextTick();
    window.dispatchEvent(pointer("pointerup", body.x + 44, body.y + 28, { button: 1 }));
    await flush();
    expect(store.board!.selection).toEqual(["b"]);
    expect(store.board!.cards.map((c) => rectOf(c))).toEqual(before);
    expect(surfaceView()).toEqual({ x: 44, y: 28, scale: 1 });
    expect(labels).toEqual([]);
    expect(imApi.saveBoardState).not.toHaveBeenCalled();
    // View caching is display state only: persisted cache reflects the pan, not a card-coordinate change.
    expect(JSON.parse(localStorage.getItem("qio-board-view:" + BOARD) || "{}")).toMatchObject({ x: 44, y: 28, scale: 1 });
  });

  it("I12: Space+drag on blank area is still a marquee selection; cards and view do not move", async () => {
    setView({ x: 0, y: 0, scale: 1 });
    store.board = board([mkCard("a", 80, 120, 200, 120), mkCard("b", 560, 120, 200, 120)]);
    const before = store.board!.cards.map((c) => rectOf(c));
    const labels = watchCommit();
    mountCanvas();
    await flush();
    window.dispatchEvent(new KeyboardEvent("keydown", { key: " ", code: "Space", bubbles: true, cancelable: true }));
    await nextTick();
    const from = screenOf(view, 60, 100);
    const to = screenOf(view, 300, 240);
    vp().dispatchEvent(pointer("pointerdown", from.x, from.y));
    window.dispatchEvent(pointer("pointermove", to.x, to.y));
    await nextTick();
    window.dispatchEvent(pointer("pointerup", to.x, to.y));
    await flush();
    window.dispatchEvent(new KeyboardEvent("keyup", { key: " ", code: "Space", bubbles: true }));
    expect(store.board!.selection).toEqual(["a"]);
    expect(labels).toEqual(["框选卡片"]);
    expect(store.board!.cards.map((c) => rectOf(c))).toEqual(before);
    expect(surfaceView()).toEqual({ x: 0, y: 0, scale: 1 });
    expect(imApi.saveBoardState).not.toHaveBeenCalled();
  });

  it("I13: 100% → 40% → 25% → 100% preserves selection and content, with no duplicate, missing or wrongly created cards and no saves", async () => {
    setView({ x: 0, y: 0, scale: 1 });
    const cards = [mkCard("a", 80, 120, 240, 160), mkCard("b", 80, 340, 240, 160), mkCard("c", 80, 560, 240, 160), mkCard("d", 430, 120, 240, 160), mkCard("e", 430, 340, 240, 160), mkCard("far", 2400, 2600, 240, 160)];
    store.board = board(cards);
    const labels = watchCommit();
    mountCanvas();
    await flush();
    const initialIds = domIds();
    expect(new Set(initialIds).size).toBe(initialIds.length);
    // Real pointer select c initially; then Ctrl preserve another.
    const first = screenOf(view, 80 + 120, 120 + 80);
    cardArticle("a")!.dispatchEvent(pointer("pointerdown", first.x, first.y));
    window.dispatchEvent(pointer("pointerup", first.x, first.y));
    await flush();
    expect(store.board!.selection).toEqual(["a"]);
    const mask = () => domIds().slice().sort();
    const wheel = async (factor: number) => {
      const deltaY = -Math.log(factor) / WHEEL_ZOOM_SENSITIVITY;
      const rectCenter = screenOf(surfaceView(), W / 2, H / 2);
      vp().dispatchEvent(new WheelEvent("wheel", { clientX: rectCenter.x, clientY: rectCenter.y, deltaY, deltaMode: 0, bubbles: true, cancelable: true }));
      await flush();
      return surfaceView();
    };
    // actual zoom expressed in board coordinates around the pointer; only inspect actual DOM transform.
    const at40 = await wheel(0.4);
    expect(at40.scale).toBeCloseTo(0.4, 3);
    expect(store.board!.selection).toEqual(["a"]);
    expect(domIds().every((id) => ["a", "b", "c", "d", "e", "far"].includes(id))).toBe(true);
    expect(new Set(domIds()).size).toBe(domIds().length);
    // a is toolbar owner pinned as full at low zoom; b/c and others in view are lite on canvas.
    expect(cardArticle("a")).not.toBeNull();
    expect(wrapper!.find('canvas[data-im="board-lite-canvas"]').exists()).toBe(true);
    expect(domIds()).toEqual(["a"]);
    const litePaintCount40 = Number(wrapper!.find('canvas[data-im="board-lite-canvas"]').attributes("data-li-card-count") || 0);
    const at25 = await wheel(0.25 / at40.scale);
    expect(at25.scale).toBeCloseTo(0.25, 3);
    expect(store.board!.selection).toEqual(["a"]);
    expect(new Set(domIds()).size).toBe(domIds().length);
    expect(domIds()).not.toContain("far");
    expect(litePaintCount40).toBeGreaterThan(0);
    expect(domIds()).toEqual(["a"]); // only the selected toolbar owner remains full; the rest are still on canvas
    const liteCountAfterToolbar = Number(wrapper!.find('canvas[data-im="board-lite-canvas"]').attributes("data-li-card-count") || 0);
    // Click b at the low zoom using the board transform formula; real canvas entry selects it, does not create.
    const pB = screenOf(at25, 80 + 120, 340 + 80);
    const hitEl = wrapper!.find('canvas[data-im="board-lite-canvas"]').element;
    // The Canvas is pointer-events:none; the viewport is the target at that point when no DOM card covers it.
    vp().dispatchEvent(pointer("pointerdown", pB.x, pB.y));
    await flush();
    window.dispatchEvent(pointer("pointerup", pB.x, pB.y));
    await flush();
    expect(store.board!.selection).toEqual(["b"]);
    expect(store.board!.cards).toHaveLength(6);
    // live edit content retention: store draft input entered while at 40% and read back at 100%; no commit from zoom.
    store.setCardDraftInput("a", { text: "缩放期间保留的编辑内容" });
    const back = await wheel(1 / at25.scale);
    expect(back.scale).toBeCloseTo(1, 3);
    expect(store.draftFor("card:a")).toBe("缩放期间保留的编辑内容");
    expect(byId("a").content).toBe("正文 a");
    expect(store.board!.selection).toEqual(["b"]);
    expect(mask()).toEqual([...initialIds].sort());
    expect(store.board!.cards).toHaveLength(6);
    expect(new Set(store.board!.cards.map((c) => c.id)).size).toBe(6);
    expect(labels.filter((l) => l.includes("新建") || l.includes("双击"))).toEqual([]);
    expect(imApi.saveBoardState).not.toHaveBeenCalled();
  });

  it("I14: real canvas edit/link/group state saved through store.saveNow reopens consistently in a fresh Pinia store and board canvas", async () => {
    setView({ x: 0, y: 0, scale: 1 });
    // Stateful fake server: echo the actual saved snapshot as the authoritative receipt.
    vi.mocked(imApi.saveBoardState).mockImplementation(async (_bid: string, next: BoardState) => ({ ok: true, seq: 2, savedAt: STAMP, state: JSON.parse(JSON.stringify(next)) as BoardState }) as never);
    let initial = board([mkCard("a", 80, 120, 200, 120, { content: "初始正文甲" }), mkCard("b", 560, 120, 200, 120, { content: "初始正文乙" })]);
    initial = addLink(initial, "a", "b", false, "关联");
    store.board = initial;
    const linkId = initial.links[0].id;
    // Use the real store.commit (no spy/mock) so saveNow and server receipt go through actual production paths.
    mountCanvas();
    await flush();
    // Edit through the real triggered editor: double-click a text card, replace content via input event.
    const art = cardArticle("a")!;
    const p = screenOf(view, 180, 180);
    const clickDouble = async () => {
      for (let i = 0; i < 2; i += 1) {
        const target = i === 0 ? art : (cardArticle("a") || art);
        target.dispatchEvent(pointer("pointerdown", p.x, p.y));
        await nextTick();
        target.dispatchEvent(pointer("pointerup", p.x, p.y));
        await flush(1);
      }
      (cardArticle("a") || art).dispatchEvent(new MouseEvent("dblclick", { clientX: p.x, clientY: p.y, button: 0, bubbles: true, cancelable: true }));
      await flush(4);
    };
    await clickDouble();
    const editor = wrapper!.find('[data-im="card-editor"]');
    expect(editor.exists(), "real card editor should open on double-click").toBe(true);
    const el = editor.element as HTMLElement;
    await setEditorText(el, "保存后的新正文甲（重开核对）");
    await flush(3);
    // Finish edit through its real completion entry if exposed by the card toolbar.
    const done = wrapper!.find('[data-im="card-icon-edit"]');
    if (done.exists()) {
      (done.element as HTMLElement).click();
      await flush(4);
    } else {
      const bodyDone = wrapper!.find('[data-im="card-editor"]');
      expect(bodyDone.exists()).toBe(true);
    }
    // Explicit save (real store public method), then wait for the fake server receipt.
    await store.saveNow();
    await flushPromises();
    await flush(6);
    expect(byId("a").content).toBe("保存后的新正文甲（重开核对）");
    expect(byId("a").x).toBe(80); expect(byId("a").y).toBe(120); expect(byId("a").w).toBe(200); expect(byId("a").h).toBe(120);
    expect(store.board!.links).toHaveLength(1);
    expect(store.board!.links[0]).toMatchObject({ id: linkId, src: "a", dst: "b" });
    expect(vi.mocked(imApi.saveBoardState).mock.calls.length).toBeGreaterThanOrEqual(1);
    const saveCalls = vi.mocked(imApi.saveBoardState).mock.calls;
    const savedArg: BoardState = saveCalls[saveCalls.length - 1][1];
    expect(savedArg.cards.find((c) => c.id === "a")!.content).toBe("保存后的新正文甲（重开核对）");
    expect(savedArg.links.map((l) => ({ id: l.id, src: l.src, dst: l.dst }))).toEqual([{ id: linkId, src: "a", dst: "b" }]);
    // Close/reopen equivalent: new Pinia store + fresh mount reading the saved server payload (no store mutation shortcut).
    const saved = normalizeState(savedArg);
    try { wrapper!.unmount(); } catch { /* ignore */ }
    wrapper = null; document.body.innerHTML = "";
    setActivePinia(createPinia());
    vi.clearAllMocks();
    vi.mocked(imApi.fetchBoardState).mockResolvedValue({ board: { id: BOARD, title: "验收板" }, state: JSON.parse(JSON.stringify(saved)) as BoardState, seq: 2, baseline: null, submissions: [], drafts: { drafts: {}, updatedAt: STAMP } } as unknown as BoardStateResponse);
    vi.mocked(imApi.fetchVisibleRange).mockResolvedValue({ visibleRange: null } as never);
    vi.mocked(imApi.fetchIntents).mockResolvedValue({ intents: [], conflicts: [], batchAvailable: false } as never);
    vi.mocked(imApi.fetchIntentViews).mockResolvedValue({ views: [] } as never);
    vi.mocked(imApi.fetchUnderstanding).mockResolvedValue({ status: "idle", summary: null } as never);
    vi.mocked(imApi.fetchExecutions).mockResolvedValue({ executions: [], records: [], total: 0 } as never);
    const reopened = useInteractiveStore();
    store = reopened;
    reopened.boardId = BOARD;
    vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockImplementation(() => makeFakeCanvasContext());
    await reopened.load();
    await flushPromises();
    expect(imApi.fetchBoardState).toHaveBeenCalledWith(BOARD);
    expect(reopened.board!.cards).toHaveLength(2);
    const a2 = reopened.board!.cards.find((c) => c.id === "a")!;
    expect(a2.content).toBe("保存后的新正文甲（重开核对）");
    expect(rectOf(a2)).toEqual({ x: 80, y: 120, w: 200, h: 120 });
    expect(rectOf(reopened.board!.cards.find((c) => c.id === "b")!)).toEqual({ x: 560, y: 120, w: 200, h: 120 });
    expect(reopened.board!.links).toHaveLength(1);
    expect(reopened.board!.links[0]).toMatchObject({ id: linkId, src: "a", dst: "b" });
    reopened.boardLoadedOnce = true;
    // canvas view/data is consistent after reopen: rendered card DOM includes edited text and line endpoints match data.
    mountCanvas();
    await flush(5);
    expect(cardArticle("a")).not.toBeNull();
    expect(wrapper!.text()).toContain("保存后的新正文甲（重开核对）");
    const pathR = wrapper!.get('[data-link-id="' + linkId + '"]');
    expect(attrText(pathR, "data-src")).toBe("a");
    expect(attrText(pathR, "data-dst")).toBe("b");
    expect(imApi.saveBoardState).not.toHaveBeenCalled(); // reopen reads only; no extra save triggered by load/display.
    expect(reopened.board!.cards.map((c) => c.id)).toEqual(["a", "b"]);
  });
});
