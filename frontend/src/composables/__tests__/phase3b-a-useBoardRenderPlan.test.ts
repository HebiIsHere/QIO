/** Frozen Phase 3B Agent A contract: useBoardRenderPlan composable. */
import { afterEach, describe, expect, it, vi } from "vitest";
import { computed, effectScope, ref, type EffectScope } from "vue";
import { useBoardRenderPlan, type BoardRenderPlanView } from "../useBoardRenderPlan";
import type { BoardRenderPlanTrackerOptions, RenderRect } from "../../interactive/render/renderPlan";
import type { Viewport, ViewSize } from "../../interactive/viewport";

function sorted(set: ReadonlySet<string>): string[] {
  return [...set].sort();
}
const card = (id: string, x: number, y: number, w = 100, h = 60): RenderRect => ({ id, rect: { x, y, w, h } });
const viewAt = (worldLeft: number, scale = 1): Viewport => ({ x: -worldLeft * scale, y: 0, scale });

const scopes: EffectScope[] = [];
function inScope<T>(factory: () => T): { result: T; scope: EffectScope; stop: () => void } {
  const scope = effectScope();
  scopes.push(scope);
  let result!: T;
  scope.run(() => { result = factory(); });
  return { result, scope, stop: () => scope.stop() };
}
afterEach(() => {
  while (scopes.length) scopes.pop()!.stop();
  vi.restoreAllMocks();
});

describe("useBoardRenderPlan · reactive derivation", () => {
  it("reflects initial refs and updates synchronously when view, cards, size and pins change", () => {
    const boardId = ref("b1");
    const cards = ref<RenderRect[]>([card("a", 100, 100, 200, 100), card("b", 2000, 100, 100, 60)]);
    const groups = ref<RenderRect[]>([]);
    const view = ref<Viewport>(viewAt(0));
    const viewportSize = ref<ViewSize>({ w: 1000, h: 700 });
    const pinned = ref<ReadonlySet<string>>(new Set());
    const visibleLinks = ref<ReadonlySet<string>>(new Set(["l1"]));
    const { result } = inScope(() => useBoardRenderPlan({ boardId: () => boardId.value, cards: () => cards.value, groups: () => groups.value, view: () => view.value, viewportSize: () => viewportSize.value, pinnedCardIds: () => pinned.value, visibleLinkIds: () => visibleLinks.value }));
    expect(result.plan.value).toBeDefined();
    expect(sorted(result.plan.value.visibleCardIds)).toEqual(["a"]);
    expect(result.plan.value.bufferedCardIds.has("b")).toBe(false);
    expect(result.plan.value.fullCardIds.has("a")).toBe(true);
    expect(result.bufferedGroupIds.value.size).toBe(0);
    expect(sorted(result.plan.value.visibleLinkIds)).toEqual(["l1"]);
    // Move b into the enter buffer: composed plan reflects without nextTick.
    cards.value = [card("a", 100, 100, 200, 100), card("b", 1080, 100, 80, 40)];
    expect(sorted(result.plan.value.visibleCardIds)).toEqual(["a"]);
    expect(sorted(result.plan.value.bufferedCardIds)).toEqual(["a", "b"]);
    expect(result.plan.value.fullCardIds.has("b")).toBe(true);
    // View/size changes recompute visible and buffered membership.
    view.value = viewAt(1500);
    expect(result.plan.value.visibleCardIds.size).toBe(0);
    expect(result.plan.value.bufferedCardIds.size).toBe(0);
    viewportSize.value = { w: 2000, h: 700 }; // wide enough to see the card again at worldLeft 1500? card x [100,300], view [1500,3500] no.
    expect(result.plan.value.visibleCardIds.size).toBe(0);
    view.value = viewAt(200); // view [200,2200] includes card a [100,300] and b [1080,1160]
    expect(sorted(result.plan.value.visibleCardIds)).toEqual(["a", "b"]);
    // Pins force offscreen buffered full; visibleLinks copied on each update.
    pinned.value = new Set(["z-far"]);
    expect(sorted(result.plan.value.pinnedCardIds)).toEqual(["z-far"]);
    expect(result.plan.value.bufferedCardIds.has("z-far")).toBe(true);
    expect(result.plan.value.fullCardIds.has("z-far")).toBe(true);
    expect(result.plan.value.lightweightCardIds.has("z-far")).toBe(false);
    visibleLinks.value = new Set(["l3"]);
    expect(sorted(result.plan.value.visibleLinkIds)).toEqual(["l3"]);
    // Groups and group pins are reflected when provided.
    groups.value = [{ id: "g", rect: { x: 200, y: 100, w: 500, h: 300 } }];
    expect(sorted(result.plan.value.visibleGroupIds)).toEqual(["g"]);
    expect(sorted(result.bufferedGroupIds.value)).toEqual(["g"]);
  });

  it("tracks full/lite hysteresis across view scale changes and emitted plans stay readonly snapshots", () => {
    const boardId = ref("b");
    const cards = ref<RenderRect[]>([card("a", 0, 0, 200, 100)]);
    const view = ref<Viewport>(viewAt(0, 1));
    const { result } = inScope(() => useBoardRenderPlan({ boardId: () => boardId.value, cards: () => cards.value, view: () => view.value, viewportSize: () => ({ w: 1000, h: 700 }) }));
    const first = result.plan.value;
    expect(sorted(first.fullCardIds)).toEqual(["a"]);
    view.value = viewAt(0, 0.5); // within band: previously full stays full
    expect(sorted(result.plan.value.fullCardIds)).toEqual(["a"]);
    expect(result.plan.value).not.toBe(first);
    view.value = viewAt(0, 0.44);
    expect(sorted(result.plan.value.lightweightCardIds)).toEqual(["a"]);
    expect(result.plan.value.fullCardIds.size).toBe(0);
    view.value = viewAt(0, 0.54); // lite stays lite in band
    expect(sorted(result.plan.value.lightweightCardIds)).toEqual(["a"]);
    expect(result.plan.value.fullCardIds.size).toBe(0);
    view.value = viewAt(0, 0.55);
    expect(sorted(result.plan.value.fullCardIds)).toEqual(["a"]);
    // The earlier snapshot is not retroactively changed by recomputation.
    expect(sorted(first.fullCardIds)).toEqual(["a"]);
    expect(first.lightweightCardIds.size).toBe(0);
    expect(first.visibleCardIds.has("a")).toBe(true);
  });

  it("supports computed getters as dependencies and optional groups/pins/links omitted", () => {
    const base = ref<RenderRect[]>([card("a", 0, 0, 200, 100), card("hidden", 300, 0, 100, 100)]);
    const onlyVisibleDomain = computed(() => base.value.filter((item) => item.id !== "hidden"));
    const scale = ref(1);
    const { result } = inScope(() => useBoardRenderPlan({ boardId: () => "computed", cards: () => onlyVisibleDomain.value, view: () => viewAt(0, scale.value), viewportSize: () => ({ w: 1000, h: 700 }) }));
    expect(sorted(result.plan.value.visibleCardIds)).toEqual(["a"]);
    expect(result.plan.value.bufferedCardIds.has("hidden")).toBe(false);
    expect(result.plan.value.visibleGroupIds.size).toBe(0);
    expect(result.plan.value.visibleLinkIds.size).toBe(0);
    expect(result.bufferedGroupIds.value.size).toBe(0);
    expect(result.plan.value.pinnedCardIds.size).toBe(0);
    base.value = [...base.value, card("c", 50, 50, 50, 50)];
    expect(sorted(result.plan.value.visibleCardIds)).toEqual(["a", "c"]);
    scale.value = 0.1;
    expect(result.plan.value.bufferedCardIds.size).toBe(2);
    expect(result.plan.value.lightweightCardIds.size).toBe(2);
  });

  it("forwards custom tracker hysteresis/buffer options", () => {
    const custom: BoardRenderPlanTrackerOptions = { enterBufferPx: 0, exitBufferPx: 0, fullEnterScale: 0.8, fullExitScale: 0.4 };
    const cards = [card("a", 0, 0, 100, 100)];
    const view = ref<Viewport>(viewAt(0, 0.39));
    const { result } = inScope(() => useBoardRenderPlan({ boardId: () => "opt", cards: () => cards, view: () => view.value, viewportSize: () => ({ w: 1000, h: 700 }), tracker: custom }));
    expect(sorted(result.plan.value.lightweightCardIds)).toEqual(["a"]);
    view.value = viewAt(0, 0.79);
    expect(sorted(result.plan.value.lightweightCardIds)).toEqual(["a"]);
    view.value = viewAt(0, 0.8);
    expect(sorted(result.plan.value.fullCardIds)).toEqual(["a"]);
    view.value = viewAt(0, 0.4);
    expect(sorted(result.plan.value.fullCardIds)).toEqual(["a"]);
    view.value = viewAt(0, 0.399);
    expect(sorted(result.plan.value.lightweightCardIds)).toEqual(["a"]);
    // Zero enter buffer: an adjacent far-off card is not admitted.
    const outside = [card("b", 150, 0, 50, 50)];
    view.value = viewAt(0, 1);
    const second = inScope(() => useBoardRenderPlan({ boardId: () => "opt2", cards: () => outside, view: () => view.value, viewportSize: () => ({ w: 100, h: 100 }), tracker: custom }));
    expect(second.result.plan.value.bufferedCardIds.size).toBe(0);
  });
});

describe("useBoardRenderPlan · buffered groups and board switch", () => {
  it("buffers groups by enter/exit hysteresis while visibleGroupIds remains actual intersection", () => {
    const boardId = ref("one");
    const groups = ref<RenderRect[]>([{ id: "g", rect: { x: 0, y: 0, w: 300, h: 300 } }]);
    const view = ref<Viewport>(viewAt(0, 1));
    const { result } = inScope(() => useBoardRenderPlan({ boardId: () => boardId.value, cards: () => [], groups: () => groups.value, view: () => view.value, viewportSize: () => ({ w: 1000, h: 700 }) }));
    expect(sorted(result.plan.value.visibleGroupIds)).toEqual(["g"]);
    expect(sorted(result.bufferedGroupIds.value)).toEqual(["g"]);
    // worldLeft 360: view starts past g [0,300], enter left=200 overlaps => retained.
    view.value = viewAt(360, 1);
    expect(result.plan.value.visibleGroupIds.size).toBe(0);
    expect(result.bufferedGroupIds.value.has("g")).toBe(true);
    // worldLeft 560: enter left=400 misses, exit left=300 touches -> drop.
    view.value = viewAt(560, 1);
    expect(result.bufferedGroupIds.value.size).toBe(0);
    expect(result.plan.value.visibleGroupIds.size).toBe(0);
    // A fresh group 1010..1100 enters only the reserved buffer (view [0,1000], enter to 1160).
    groups.value = [{ id: "g", rect: { x: 1010, y: 0, w: 90, h: 100 } }];
    // Return to the original worldLeft 0 (the viewport is [0,1000]); this group is in the enter buffer.
    view.value = viewAt(0, 1);
    expect(result.plan.value.visibleGroupIds.size).toBe(0);
    expect(sorted(result.bufferedGroupIds.value)).toEqual(["g"]);
    // Pan right so it becomes actually visible.
    view.value = viewAt(500, 1);
    expect(sorted(result.plan.value.visibleGroupIds)).toEqual(["g"]);
    expect(result.bufferedGroupIds.value.has("g")).toBe(true);
    // Removing the group clears the reserved set.
    groups.value = [];
    expect(result.bufferedGroupIds.value.size).toBe(0);
    expect(result.plan.value.visibleGroupIds.size).toBe(0);
  });

  it("resets retained card, tier, group and emitted plan state on board switch, and back again", () => {
    const boardId = ref("one");
    const cards = ref<RenderRect[]>([card("a", 0, 0, 200, 100)]);
    const groups = ref<RenderRect[]>([{ id: "g", rect: { x: 0, y: 0, w: 200, h: 100 } }]);
    const view = ref<Viewport>(viewAt(0, 1));
    const pinned = ref<ReadonlySet<string>>(new Set(["p"]));
    const { result } = inScope(() => useBoardRenderPlan({ boardId: () => boardId.value, cards: () => cards.value, groups: () => groups.value, view: () => view.value, viewportSize: () => ({ w: 1000, h: 700 }), pinnedCardIds: () => pinned.value }));
    const boardOneFirst = result.plan.value;
    expect(sorted(boardOneFirst.visibleCardIds)).toEqual(["a"]);
    // worldLeft 450: view [450,1450], g [0,200] misses enter left 290 but hits exit left 190; card [0,200] same.
    view.value = viewAt(450, 1);
    expect(result.plan.value.bufferedCardIds.has("a")).toBe(true);
    expect(result.plan.value.bufferedCardIds.has("p")).toBe(true);
    expect(result.bufferedGroupIds.value.has("g")).toBe(true);
    expect(result.plan.value.visibleGroupIds.size).toBe(0);
    // Switch board while frame is in the exit-only zone: no inherited buffer or group retention.
    boardId.value = "two";
    expect(result.plan.value.bufferedCardIds.has("a")).toBe(false);
    expect(result.plan.value.bufferedCardIds.has("p")).toBe(true); // pins always protected, derived from current frame
    expect(result.plan.value.fullCardIds.has("a")).toBe(false);
    expect(result.plan.value.lightweightCardIds.has("a")).toBe(false);
    expect(result.bufferedGroupIds.value.size).toBe(0);
    // New board at a scale in hysteresis band: initial >= exit => full.
    view.value = viewAt(0, 0.5);
    expect(sorted(result.plan.value.fullCardIds)).toEqual(["a", "p"]);
    // Back to board one: fresh initial state (a is full now because .5 >= .45, not inherited old retained).
    boardId.value = "one";
    expect(sorted(result.plan.value.fullCardIds)).toEqual(["a", "p"]);
    expect(result.plan.value.visibleCardIds.has("a")).toBe(true);
    expect(result.bufferedGroupIds.value.has("g")).toBe(true);
    // Earlier snapshot from board one was not mutated by later updates.
    expect(sorted(boardOneFirst.lightweightCardIds)).toEqual([]);
  });

  it("board switch clears hysteresis even when the old board was lightweight in the band", () => {
    const boardId = ref("one");
    const cards = ref<RenderRect[]>([card("a", 0, 0, 200, 100)]);
    const view = ref<Viewport>(viewAt(0, 0.44));
    const { result } = inScope(() => useBoardRenderPlan({ boardId: () => boardId.value, cards: () => cards.value, view: () => view.value, viewportSize: () => ({ w: 1000, h: 700 }) }));
    expect(sorted(result.plan.value.lightweightCardIds)).toEqual(["a"]);
    view.value = viewAt(0, 0.549);
    expect(sorted(result.plan.value.lightweightCardIds)).toEqual(["a"]);
    boardId.value = "two"; // initial at .549 >= .45 => full
    expect(sorted(result.plan.value.fullCardIds)).toEqual(["a"]);
    expect(result.plan.value.lightweightCardIds.size).toBe(0);
  });
});

describe("useBoardRenderPlan · lifecycle and isolation", () => {
  it("cleans up automatically when the caller effect scope stops", () => {
    const viewport = ref<Viewport>(viewAt(0, 1));
    const cards = ref<RenderRect[]>([card("a", 0, 0, 200, 100)]);
    const groups = ref<RenderRect[]>([{ id: "g", rect: { x: 0, y: 0, w: 200, h: 100 } }]);
    const auto = inScope(() => useBoardRenderPlan({ boardId: () => "scope", cards: () => cards.value, groups: () => groups.value, view: () => viewport.value, viewportSize: () => ({ w: 1000, h: 700 }) }));
    expect(auto.result.plan.value.visibleCardIds.has("a")).toBe(true);
    expect(auto.result.bufferedGroupIds.value.has("g")).toBe(true);
    auto.stop();
    expect(auto.result.plan.value.visibleCardIds.size).toBe(0);
    expect(auto.result.plan.value.bufferedCardIds.size).toBe(0);
    expect(auto.result.bufferedGroupIds.value.size).toBe(0);
    cards.value = [card("a", 10, 10, 200, 100)];
    viewport.value = viewAt(0, 0.1);
    groups.value = [{ id: "g", rect: { x: 10, y: 10, w: 200, h: 100 } }];
    expect(auto.result.plan.value.visibleCardIds.size).toBe(0);
    expect(auto.result.bufferedGroupIds.value.size).toBe(0);
  });

  it("manual dispose is idempotent, releases retained references and keeps subsequent reads empty", () => {
    const viewport = ref<Viewport>(viewAt(0, 1));
    const cards = ref<RenderRect[]>([card("a", 0, 0, 200, 100)]);
    const groups = ref<RenderRect[]>([{ id: "g", rect: { x: 0, y: 0, w: 200, h: 100 } }]);
    const view = inScope(() => useBoardRenderPlan({ boardId: () => "manual", cards: () => cards.value, groups: () => groups.value, view: () => viewport.value, viewportSize: () => ({ w: 1000, h: 700 }) }));
    const before = view.result.plan.value;
    expect(before.visibleCardIds.has("a")).toBe(true);
    expect(view.result.bufferedGroupIds.value.has("g")).toBe(true);
    view.result.dispose();
    view.result.dispose();
    view.result.dispose();
    expect(view.result.plan.value.visibleCardIds.size).toBe(0);
    expect(view.result.plan.value.bufferedCardIds.size).toBe(0);
    expect(view.result.plan.value.fullCardIds.size).toBe(0);
    expect(view.result.bufferedGroupIds.value.size).toBe(0);
    // The earlier snapshot is untouched; subsequent updates do not revive the disposed composable.
    expect(before.visibleCardIds.has("a")).toBe(true);
    viewport.value = viewAt(500, 1);
    cards.value = [];
    expect(view.result.plan.value.visibleCardIds.size).toBe(0);
    expect(view.result.bufferedGroupIds.value.size).toBe(0);
    // Stopping the owning scope after manual dispose is safe (no double-dispose error).
    view.stop();
    expect(view.result.plan.value.bufferedCardIds.size).toBe(0);
  });

  it("independent instances keep independent plans and buffers", () => {
    const viewA = ref<Viewport>(viewAt(0, 1));
    const viewB = ref<Viewport>(viewAt(0, 1));
    const cards: RenderRect[] = [card("a", 0, 0, 200, 100)];
    const groups: RenderRect[] = [{ id: "g", rect: { x: 0, y: 0, w: 200, h: 100 } }];
    const a = inScope(() => useBoardRenderPlan({ boardId: () => "board-a", cards: () => cards, groups: () => groups, view: () => viewA.value, viewportSize: () => ({ w: 1000, h: 700 }) }));
    const b = inScope(() => useBoardRenderPlan({ boardId: () => "board-b", cards: () => cards, groups: () => groups, view: () => viewB.value, viewportSize: () => ({ w: 1000, h: 700 }) }));
    viewA.value = viewAt(450, 1); // a enters exit-only zone; b remains at worldLeft 0.
    expect(a.result.plan.value.visibleCardIds.size).toBe(0);
    expect(a.result.plan.value.bufferedCardIds.has("a")).toBe(true);
    expect(a.result.bufferedGroupIds.value.has("g")).toBe(true);
    expect(sorted(b.result.plan.value.visibleCardIds)).toEqual(["a"]);
    expect(b.result.plan.value.fullCardIds.has("a")).toBe(true);
    a.result.dispose();
    expect(a.result.plan.value.bufferedCardIds.size).toBe(0);
    expect(sorted(b.result.plan.value.visibleCardIds)).toEqual(["a"]);
    expect(b.result.bufferedGroupIds.value.has("g")).toBe(true);
  });

  it("does not require ResizeObserver or touch DOM when computing a plan", () => {
    const descriptor = Object.getOwnPropertyDescriptor(globalThis, "ResizeObserver");
    const hadObserver = descriptor !== undefined;
    const spy = vi.spyOn(document, "createElement");
    try {
      // jsdom typically lacks ResizeObserver; force absence regardless of environment.
      Object.defineProperty(globalThis, "ResizeObserver", { value: undefined, configurable: true, writable: true });
      const viewport = ref<Viewport>(viewAt(0, 1));
      const cards = ref<RenderRect[]>([card("a", 0, 0, 200, 100)]);
      const groups = ref<RenderRect[]>([{ id: "g", rect: { x: 0, y: 0, w: 200, h: 100 } }]);
      const { result } = inScope(() => useBoardRenderPlan({ boardId: () => "no-dom", cards: () => cards.value, groups: () => groups.value, view: () => viewport.value, viewportSize: () => ({ w: 1000, h: 700 }) }));
      expect(sorted(result.plan.value.visibleCardIds)).toEqual(["a"]);
      expect(result.bufferedGroupIds.value.has("g")).toBe(true);
      viewport.value = viewAt(0, 0.5);
      expect(result.plan.value.bufferedCardIds.has("a")).toBe(true);
      expect(result.plan.value.fullCardIds.has("a")).toBe(true);
      expect(spy).not.toHaveBeenCalled();
    } finally {
      if (hadObserver) Object.defineProperty(globalThis, "ResizeObserver", descriptor!);
      else delete (globalThis as unknown as { ResizeObserver?: unknown }).ResizeObserver;
    }
  });
});