/** Frozen Phase 3B Agent A contract: render plan hysteresis, board isolation, copying. */
import { describe, expect, it } from "vitest";
import { visibleWorldRect, type Viewport, type ViewSize, type WorldRect } from "../../viewport";
import {
  BoardRenderPlanTracker,
  FULL_ENTER_SCALE,
  FULL_EXIT_SCALE,
  createBoardRenderPlan,
  type BoardRenderPlan,
  type BoardRenderPlanFrame,
  type RenderRect,
} from "../renderPlan";

const SIZE: ViewSize = { w: 1000, h: 700 };
const VIEW: Viewport = { x: 0, y: 0, scale: 1 };
const card = (id: string, x: number, y: number, w = 100, h = 60): RenderRect => ({ id, rect: { x, y, w, h } });

/** A viewport whose top-left world coordinate is (worldLeft, worldTop); x/y are screen offsets. */
function viewAt(worldLeft: number, worldTop = 0, scale = 1): Viewport {
  return { x: -worldLeft * scale, y: -worldTop * scale, scale };
}
function frame(overrides: Partial<BoardRenderPlanFrame> = {}): BoardRenderPlanFrame {
  return { boardId: "board-1", cards: [], groups: [], view: VIEW, viewportSize: SIZE, ...overrides };
}
function ids(set: ReadonlySet<string>): string[] {
  return [...set];
}
function sorted(set: ReadonlySet<string>): string[] {
  return [...set].sort();
}
function expectPartition(plan: BoardRenderPlan) {
  const full = sorted(plan.fullCardIds);
  const lite = sorted(plan.lightweightCardIds);
  expect(full.filter((id) => plan.lightweightCardIds.has(id))).toEqual([]);
  expect(new Set(full).size).toBe(full.length);
  expect(new Set(lite).size).toBe(lite.length);
  for (const id of plan.pinnedCardIds) expect(plan.fullCardIds.has(id)).toBe(true);
  for (const id of plan.pinnedCardIds) expect(plan.lightweightCardIds.has(id)).toBe(false);
  for (const id of full) expect(plan.bufferedCardIds.has(id)).toBe(true);
  for (const id of lite) expect(plan.bufferedCardIds.has(id)).toBe(true);
  for (const id of plan.visibleCardIds) expect(plan.bufferedCardIds.has(id)).toBe(true);
  expect(sorted(plan.fullCardIds).filter((id) => plan.lightweightCardIds.has(id))).toEqual([]);
}

describe("renderPlan · frozen constants and fresh plans", () => {
  it("exposes frozen full thresholds", () => {
    expect(FULL_EXIT_SCALE).toBe(0.45);
    expect(FULL_ENTER_SCALE).toBe(0.55);
    expect(FULL_ENTER_SCALE).toBeGreaterThan(FULL_EXIT_SCALE);
  });

  it("createBoardRenderPlan creates independent empty read-only sets with copied overrides", () => {
    const a = createBoardRenderPlan();
    const b = createBoardRenderPlan();
    const setsA = [a.visibleCardIds, a.bufferedCardIds, a.fullCardIds, a.lightweightCardIds, a.pinnedCardIds, a.visibleGroupIds, a.visibleLinkIds];
    for (const set of setsA) {
      expect(set.size).toBe(0);
      // R4-1：BoardRenderPlan 集合是运行时只读 Set（instanceof Set 但 add/delete/clear 抛 TypeError），
      // 冻结契约要求调用方不得篡改返回集合；原测试期望调用成功属于旧契约/测试错误，不得移除生产只读保护。
      expect(set).toBeInstanceOf(Set);
      expect(() => { (set as Set<string>).add("x"); }).toThrow(TypeError);
      expect(() => { (set as Set<string>).delete("x"); }).toThrow(TypeError);
      expect(() => { (set as Set<string>).clear(); }).toThrow(TypeError);
    }
    // 篡改尝试既抛错也不改变内容；两个计划之间不共享任何 Set 对象。
    expect(a.visibleCardIds.size).toBe(0);
    expect(b.visibleCardIds.size).toBe(0);
    expect(new Set(setsA).size).toBe(7);
    expect(a.visibleCardIds).not.toBe(b.visibleCardIds);
    expect(a.fullCardIds).not.toBe(b.fullCardIds);
    const input = new Set(["only-full"]);
    const custom = createBoardRenderPlan({ fullCardIds: input, visibleLinkIds: new Set(["l1"]) });
    expect(ids(custom.fullCardIds)).toEqual(["only-full"]);
    expect(ids(custom.visibleLinkIds)).toEqual(["l1"]);
    expect(custom.visibleCardIds.size).toBe(0);
    expect(custom.fullCardIds).not.toBe(input);
    // 外部输入被修改后，旧计划不受影响；调用方对旧计划集合的篡改尝试也传不到输入。
    input.add("late");
    expect(custom.fullCardIds.has("late")).toBe(false);
    expect(ids(custom.fullCardIds)).toEqual(["only-full"]);
    expect(() => { (custom.fullCardIds as Set<string>).add("mutated"); }).toThrow(TypeError);
    expect(() => { (custom.fullCardIds as Set<string>).delete("only-full"); }).toThrow(TypeError);
    expect(input.has("mutated")).toBe(false);
    expect(input.has("only-full")).toBe(true);
    expect(ids(custom.fullCardIds)).toEqual(["only-full"]);
  });
});

describe("BoardRenderPlanTracker · viewport sets and links", () => {
  it("computes visible cards, enter-buffered cards and visible groups from the real viewport", () => {
    const tracker = new BoardRenderPlanTracker();
    const cards = [card("here", 100, 100), card("enter", 1080, 100, 80, 40), card("far", 5000, 5000)];
    const groups = [{ id: "g-here", rect: { x: 50, y: 50, w: 300, h: 200 } }, { id: "g-enter", rect: { x: 1080, y: 50, w: 200, h: 200 } }];
    const plan = tracker.update({ boardId: "b", cards, groups, view: VIEW, viewportSize: SIZE, visibleLinkIds: new Set(["l2", "l1"]) });
    expect(sorted(plan.visibleCardIds)).toEqual(["here"]);
    expect(sorted(plan.bufferedCardIds)).toEqual(["enter", "here"]);
    // Initial state at scale 1 is full-mode for every buffered card.
    expect(sorted(plan.fullCardIds)).toEqual(["enter", "here"]);
    expect(plan.lightweightCardIds.size).toBe(0);
    // Groups only report actual viewport intersection, never the reserved enter-buffer set.
    expect(sorted(plan.visibleGroupIds)).toEqual(["g-here"]);
    expect(sorted(plan.visibleLinkIds)).toEqual(["l1", "l2"]);
    expectPartition(plan);
    // Optional groups/links omitted are safe and empty.
    const second = tracker.update({ boardId: "b", cards, view: VIEW, viewportSize: SIZE });
    expect(second.visibleLinkIds.size).toBe(0);
    expect(second.visibleGroupIds.size).toBe(0);
    // A fresh tracker whose first frame is below the exit threshold uses lightweight.
    const lite = new BoardRenderPlanTracker().update(frame({ cards: [card("a", 100, 100, 200, 100)], view: viewAt(0, 0, 0.3) }));
    expect(ids(lite.lightweightCardIds)).toEqual(["a"]);
    expect(lite.fullCardIds.size).toBe(0);
  });

  it("pins always remain full and buffered even when outside the viewport or invalid, and never count as visible/lite", () => {
    const tracker = new BoardRenderPlanTracker();
    const cards: RenderRect[] = [
      card("onscreen", 10, 10),
      card("offscreen-pin", -3000, -3000),
      { id: "nan-pin", rect: { x: Number.NaN, y: 0, w: 100, h: 100 } },
      card("onscreen-pin", 200, 200),
    ];
    const groups = [{ id: "g", rect: { x: 0, y: 0, w: 400, h: 300 } }];
    const plan = tracker.update(frame({
      cards,
      groups,
      view: viewAt(0, 0, 0.1),
      pinnedCardIds: new Set(["offscreen-pin", "nan-pin", "onscreen-pin"]),
      pinnedGroupIds: new Set(["g"]),
    }));
    expect(sorted(plan.pinnedCardIds)).toEqual(["nan-pin", "offscreen-pin", "onscreen-pin"]);
    expect(sorted(plan.fullCardIds)).toEqual(["nan-pin", "offscreen-pin", "onscreen-pin"]);
    expect(sorted(plan.lightweightCardIds)).toEqual(["onscreen"]);
    expect(sorted(plan.visibleCardIds)).toEqual(["onscreen", "onscreen-pin"]);
    expect(sorted(plan.visibleGroupIds)).toEqual(["g"]);
    expectPartition(plan);
  });

  it("tracks full/lite with strict exit and enter hysteresis boundaries and no flapping", () => {
    const tracker = new BoardRenderPlanTracker();
    const cards = [card("a", 100, 100, 200, 100)];
    const run = (scale: number) => tracker.update(frame({ cards, view: viewAt(0, 0, scale) }));
    let plan = run(1);
    expect(sorted(plan.visibleCardIds)).toEqual(["a"]);
    expect(ids(plan.fullCardIds)).toEqual(["a"]);
    expect(plan.lightweightCardIds.size).toBe(0);
    // Previously full stays full throughout [exit, infinity) including the hysteresis band.
    for (const scale of [0.55, 0.5, 0.450001, 0.45]) {
      plan = run(scale);
      expect(ids(plan.fullCardIds)).toEqual(["a"]);
      expect(plan.lightweightCardIds.size).toBe(0);
    }
    // Strictly below exit it becomes lightweight.
    plan = run(0.449999);
    expect(plan.fullCardIds.size).toBe(0);
    expect(ids(plan.lightweightCardIds)).toEqual(["a"]);
    // Previously lite stays lite below enter, including scales above exit (band).
    for (const scale of [0.5, 0.549999, 0.45]) {
      plan = run(scale);
      expect(plan.fullCardIds.size).toBe(0);
      expect(ids(plan.lightweightCardIds)).toEqual(["a"]);
    }
    // At enter (inclusive) it recovers full.
    plan = run(0.55);
    expect(ids(plan.fullCardIds)).toEqual(["a"]);
    expect(plan.lightweightCardIds.size).toBe(0);
    // Oscillating in the band never flaps from either side.
    for (let i = 0; i < 12; i += 1) {
      plan = run(i % 2 === 0 ? 0.450001 : 0.549999);
      expect(ids(plan.fullCardIds)).toEqual(["a"]);
    }
    plan = run(0.449999);
    expect(ids(plan.lightweightCardIds)).toEqual(["a"]);
    for (let i = 0; i < 12; i += 1) {
      plan = run(i % 2 === 0 ? 0.45 : 0.549999);
      expect(ids(plan.lightweightCardIds)).toEqual(["a"]);
    }
    plan = run(0.55);
    expect(ids(plan.fullCardIds)).toEqual(["a"]);
  });

  it("initial state uses >= FULL_EXIT_SCALE full, below is lightweight, and view-all low scales are accepted unclamped", () => {
    const cards = [card("a", 100, 100, 200, 100), card("b", 100000, 100, 100, 100)];
    const full = new BoardRenderPlanTracker().update(frame({ cards, view: viewAt(0, 0, 0.45) }));
    expect(ids(full.fullCardIds)).toEqual(["a"]);
    const lite = new BoardRenderPlanTracker().update(frame({ cards, view: viewAt(0, 0, 0.4499) }));
    expect(ids(lite.lightweightCardIds)).toEqual(["a"]);
    expect(lite.fullCardIds.size).toBe(0);
    // scale .001 is far below MIN_SCALE and legal for fit/view-all.
    // visibleWorldRect: x/y world starts at -view.x/scale = -100; width=1000000, height=700000.
    const view = { x: 0.1, y: 0.1, scale: 0.001 };
    const world = visibleWorldRect(view, SIZE);
    expect(world.x).toBeCloseTo(-100, 9);
    expect(world.w).toBeCloseTo(1000000, 6);
    const overview = new BoardRenderPlanTracker().update(frame({ cards, view }));
    expect(sorted(overview.visibleCardIds)).toEqual(["a", "b"]);
    expect(sorted(overview.lightweightCardIds)).toEqual(["a", "b"]);
    expect(overview.fullCardIds.size).toBe(0);
    // Viewport buffer uses px / safeScale at .001: viewport is 400000 world wide; enter adds 160000.
    const buffered = new BoardRenderPlanTracker().update(frame({
      cards: [card("buffered", 480000, 0, 100, 100), card("far", 600000, 0, 100, 100)],
      view: { x: 0, y: 0, scale: 0.001 },
      viewportSize: { w: 400, h: 300 },
    }));
    expect(ids(buffered.bufferedCardIds)).toEqual(["buffered"]);
    expect(buffered.visibleCardIds.size).toBe(0);
    expect(ids(buffered.lightweightCardIds)).toEqual(["buffered"]);
  });

  it("custom full hysteresis thresholds from tracker options are honoured", () => {
    const tracker = new BoardRenderPlanTracker({ fullEnterScale: 0.8, fullExitScale: 0.4 });
    const cards = [card("a", 0, 0, 200, 200)];
    const run = (scale: number) => tracker.update(frame({ cards, view: viewAt(0, 0, scale) }));
    expect(ids(run(0.39).lightweightCardIds)).toEqual(["a"]); // initial below exit
    expect(ids(run(0.799).lightweightCardIds)).toEqual(["a"]); // below custom enter
    expect(ids(run(0.8).fullCardIds)).toEqual(["a"]);
    expect(ids(run(0.4).fullCardIds)).toEqual(["a"]); // in custom band, still full
    expect(ids(run(0.3999).lightweightCardIds)).toEqual(["a"]);
    expect(ids(run(0.799).lightweightCardIds)).toEqual(["a"]);
    expect(ids(run(0.8).fullCardIds)).toEqual(["a"]);
  });
});

describe("BoardRenderPlanTracker · retained enter/exit buffers and dynamic card changes", () => {
  it("retains a previously buffered card across pans until exit is exceeded, then drops and re-enters via enter", () => {
    const tracker = new BoardRenderPlanTracker();
    const cards = [card("a", 300, 100, 200, 100)]; // x in [300,500], midY=150
    const at = (worldLeft: number) => tracker.update(frame({ cards, view: viewAt(worldLeft, 0, 1) }));
    let plan = at(0);
    expect(ids(plan.visibleCardIds)).toEqual(["a"]);
    expect(ids(plan.fullCardIds)).toEqual(["a"]);
    // Far enough to miss the enter zone: drop immediately even from a visible state.
    plan = at(1400);
    expect(plan.bufferedCardIds.has("a")).toBe(false);
    // Back to fully visible: re-admitted (fresh initial at scale 1 is full).
    plan = at(300);
    expect(ids(plan.visibleCardIds)).toEqual(["a"]);
    expect(ids(plan.fullCardIds)).toEqual(["a"]);
    // view world starts 720: enter left = 560 (misses card ending 500), exit left = 460 (hits).
    plan = at(720);
    expect(plan.visibleCardIds.has("a")).toBe(false);
    expect(plan.bufferedCardIds.has("a")).toBe(true);
    expect(ids(plan.fullCardIds)).toEqual(["a"]);
    // Without retained history the same frame must not newly enter.
    const fresh = new BoardRenderPlanTracker().update(frame({ cards, view: viewAt(720, 0, 1) }));
    expect(fresh.bufferedCardIds.size).toBe(0);
    plan = at(740);
    expect(plan.bufferedCardIds.has("a")).toBe(true);
    plan = at(759);
    expect(plan.bufferedCardIds.has("a")).toBe(true);
    plan = at(760); // exit left = 500 touches: no positive overlap
    expect(plan.bufferedCardIds.size).toBe(0);
    expect(plan.fullCardIds.size).toBe(0);
    // Coming back inside the exit-only range must not re-admit without enter overlap.
    plan = at(700);
    expect(plan.bufferedCardIds.size).toBe(0);
    // At enter left = 490 (worldLeft 650) it enters as buffered but not visible.
    plan = at(650);
    expect(plan.visibleCardIds.has("a")).toBe(false);
    expect(plan.bufferedCardIds.has("a")).toBe(true);
  });

  it("freshly enters on the enter boundary and never includes it as visible", () => {
    const tracker = new BoardRenderPlanTracker();
    const cards = [card("a", 300, 100, 100, 100)]; // x [300,400]
    // worldLeft 560: enter left = 400 touches card right edge -> not admitted.
    let plan = tracker.update(frame({ cards, view: viewAt(560, 0, 1) }));
    expect(plan.bufferedCardIds.size).toBe(0);
    // worldLeft 559: enter left = 399 overlaps by 1 world px -> admitted only as buffered.
    plan = tracker.update(frame({ cards, view: viewAt(559, 0, 1) }));
    expect(plan.visibleCardIds.has("a")).toBe(false);
    expect(plan.bufferedCardIds.has("a")).toBe(true);
    expect(ids(plan.fullCardIds)).toEqual(["a"]); // initial at scale 1
    expect(plan.lightweightCardIds.size).toBe(0);
  });

  it("handles adding/removing/moving cards without stale buffered or full ids", () => {
    const tracker = new BoardRenderPlanTracker();
    const cards = [card("a", 100, 100), card("b", 200, 200)];
    let plan = tracker.update(frame({ cards }));
    expect(sorted(plan.visibleCardIds)).toEqual(["a", "b"]);
    expect(sorted(plan.fullCardIds)).toEqual(["a", "b"]);
    // Remove b: it vanishes immediately despite having been buffered.
    plan = tracker.update(frame({ cards: [cards[0]!] }));
    expect(sorted(plan.visibleCardIds)).toEqual(["a"]);
    expect(plan.bufferedCardIds.has("b")).toBe(false);
    expect(plan.fullCardIds.has("b")).toBe(false);
    // Move a out of view to far right: exits immediately.
    plan = tracker.update(frame({ cards: [{ id: "a", rect: { x: 9000, y: 100, w: 100, h: 60 } }] }));
    expect(plan.visibleCardIds.size).toBe(0);
    expect(plan.bufferedCardIds.size).toBe(0);
    expect(plan.fullCardIds.size).toBe(0);
    expect(plan.lightweightCardIds.size).toBe(0);
    // Update/move the existing card inside the viewport: no stale old-position hit.
    plan = tracker.update(frame({ cards: [{ id: "a", rect: { x: 300, y: 300, w: 100, h: 60 } }] }));
    expect(ids(plan.visibleCardIds)).toEqual(["a"]);
    // A new id enters through the enter buffer: card spans 1080..1160, view ends at 1000, enter at 1160.
    plan = tracker.update(frame({ cards: [card("b", 1080, 100, 80, 40)] }));
    expect(sorted(plan.bufferedCardIds)).toEqual(["b"]);
    expect(plan.visibleCardIds.size).toBe(0);
    // Removed a is not resurrected even when a different far card is now present.
    plan = tracker.update(frame({ cards: [card("b", 1080, 100, 80, 40), card("a", 5000, 5000)] }));
    expect(plan.bufferedCardIds.has("a")).toBe(false);
  });

  it("isolates default enter/exit buffers at the 160/260 px boundaries at scale 0.5 and 1", () => {
    const cardA = [card("a", 300, 100, 100, 100)];
    // scale .5 => enter buffer 320 world, exit buffer 520 world.
    const retained = new BoardRenderPlanTracker();
    let plan = retained.update(frame({ cards: cardA, view: viewAt(0, 0, 0.5) }));
    expect(plan.visibleCardIds.has("a")).toBe(true);
    expect(ids(plan.fullCardIds)).toEqual(["a"]); // initial .5 >= exit
    // worldLeft 720: view [720,2720], enter left=400 touches, exit left=200 overlaps card [300,400].
    plan = retained.update(frame({ cards: cardA, view: viewAt(720, 0, 0.5) }));
    expect(plan.visibleCardIds.size).toBe(0);
    expect(plan.bufferedCardIds.has("a")).toBe(true);
    expect(new BoardRenderPlanTracker().update(frame({ cards: cardA, view: viewAt(720, 0, 0.5) })).bufferedCardIds.size).toBe(0);
    // worldLeft 719: enter left=399 overlaps by 1 => fresh admission works.
    const freshEnter = new BoardRenderPlanTracker().update(frame({ cards: cardA, view: viewAt(719, 0, 0.5) }));
    expect(freshEnter.visibleCardIds.size).toBe(0);
    expect(freshEnter.bufferedCardIds.has("a")).toBe(true);
    // worldLeft 920: exit left=400 touches => dropped even when retained.
    plan = retained.update(frame({ cards: cardA, view: viewAt(920, 0, 0.5) }));
    expect(plan.bufferedCardIds.size).toBe(0);
    // At scale 1: card [300,400], previous full frame then exit-only at worldLeft 650.
    const unit = new BoardRenderPlanTracker();
    expect(ids(unit.update(frame({ cards: cardA, view: viewAt(0, 0, 1) })).fullCardIds)).toEqual(["a"]);
    plan = unit.update(frame({ cards: cardA, view: viewAt(650, 0, 1) })); // enter left 490 miss, exit left 390 hit
    expect(plan.visibleCardIds.size).toBe(0);
    expect(plan.bufferedCardIds.has("a")).toBe(true);
    expect(new BoardRenderPlanTracker().update(frame({ cards: cardA, view: viewAt(650, 0, 1) })).bufferedCardIds.size).toBe(0);
    plan = unit.update(frame({ cards: cardA, view: viewAt(659, 0, 1) })); // exit left 399 overlap 1
    expect(plan.bufferedCardIds.has("a")).toBe(true);
    plan = unit.update(frame({ cards: cardA, view: viewAt(660, 0, 1) })); // exit left 400 touches
    expect(plan.bufferedCardIds.size).toBe(0);
  });

  it("pushes a full-buffered card out of the exit buffer to dropped, then admits it lite only via enter", () => {
    const tracker = new BoardRenderPlanTracker();
    const cards = [card("a", 200, 100, 300, 100)]; // x [200,500]
    let plan = tracker.update(frame({ cards, view: viewAt(0, 0, 1) }));
    expect(ids(plan.fullCardIds)).toEqual(["a"]);
    // worldLeft 700: view [700,1700], not visible; enter left=540 misses card, exit left=440 hits.
    plan = tracker.update(frame({ cards, view: viewAt(700, 0, 1) }));
    expect(plan.visibleCardIds.has("a")).toBe(false);
    expect(ids(plan.fullCardIds)).toEqual(["a"]); // still buffered and currently full-mode
    expect(plan.lightweightCardIds.size).toBe(0);
    expect(new BoardRenderPlanTracker().update(frame({ cards, view: viewAt(700, 0, 1) })).bufferedCardIds.size).toBe(0);
    // worldLeft 760: exit left=500 touches card right edge => dropped completely.
    plan = tracker.update(frame({ cards, view: viewAt(760, 0, 1) }));
    expect(plan.bufferedCardIds.size).toBe(0);
    expect(plan.fullCardIds.size).toBe(0);
    // Moving back to 700 stays dropped because enter left is 540 (only exit covers it).
    plan = tracker.update(frame({ cards, view: viewAt(700, 0, 1) }));
    expect(plan.bufferedCardIds.size).toBe(0);
    // At scale .3 near that same worldLeft, enter buffer 533 world reaches the card.
    plan = tracker.update(frame({ cards, view: viewAt(700, 0, 0.3) }));
    expect(plan.visibleCardIds.size).toBe(0);
    expect(plan.bufferedCardIds.has("a")).toBe(true);
    expect(ids(plan.lightweightCardIds)).toEqual(["a"]);
    expect(plan.fullCardIds.size).toBe(0);
  });

  it("keeps full/lite hysteresis continuity while a card leaves and re-enters the mount buffer", () => {
    const tracker = new BoardRenderPlanTracker();
    const cards = [card("a", 0, 0, 200, 100)];
    let plan = tracker.update(frame({ cards, view: viewAt(0, 0, 0.3) }));
    expect(ids(plan.lightweightCardIds)).toEqual(["a"]);
    // Zoom into the hysteresis band: lite must stay lite below enter even though visible.
    plan = tracker.update(frame({ cards, view: viewAt(0, 0, 0.5) }));
    expect(ids(plan.lightweightCardIds)).toEqual(["a"]);
    expect(plan.fullCardIds.size).toBe(0);
    // Pan far away so the card is not even retained in the exit buffer.
    plan = tracker.update(frame({ cards, view: viewAt(4000, 0, 0.5) }));
    expect(plan.bufferedCardIds.size).toBe(0);
    // Returning to the exact same visible frame at .5 must not silently reset lite to initial-full.
    plan = tracker.update(frame({ cards, view: viewAt(0, 0, 0.5) }));
    expect(ids(plan.lightweightCardIds)).toEqual(["a"]);
    expect(plan.fullCardIds.size).toBe(0);
    // Reaching enter still recovers full.
    plan = tracker.update(frame({ cards, view: viewAt(0, 0, 0.55) }));
    expect(ids(plan.fullCardIds)).toEqual(["a"]);
  });
});

describe("BoardRenderPlanTracker · board isolation, copying, reset, dispose", () => {
  it("switching boardId clears all retained buffer/full state; switching back starts fresh", () => {
    const tracker = new BoardRenderPlanTracker();
    const cards = [card("a", 0, 0, 200, 100)];
    tracker.update(frame({ boardId: "one", cards }));
    // worldLeft 400 at scale 1: exit left 140 overlaps card [0,200]; enter left 240 misses.
    const retained = tracker.update(frame({ boardId: "one", cards, view: viewAt(400, 0, 1) }));
    expect(retained.bufferedCardIds.has("a")).toBe(true);
    expect(retained.visibleCardIds.size).toBe(0);
    // Switch board: same id/rect but must not inherit board one buffer or full-mode.
    const other = tracker.update(frame({ boardId: "two", cards, view: viewAt(400, 0, 1) }));
    expect(other.bufferedCardIds.size).toBe(0);
    expect(other.fullCardIds.size).toBe(0);
    expect(other.lightweightCardIds.size).toBe(0);
    // Board two itself works normally.
    expect(ids(tracker.update(frame({ boardId: "two", cards })).visibleCardIds)).toEqual(["a"]);
    // Coming back to board one starts fresh too (its old buffer was cleared).
    const oneAgain = tracker.update(frame({ boardId: "one", cards, view: viewAt(400, 0, 1) }));
    expect(oneAgain.bufferedCardIds.size).toBe(0);
  });

  it("switching boardId resets full/lite tier hysteresis even for visible cards", () => {
    const tracker = new BoardRenderPlanTracker();
    const cards = [card("a", 0, 0, 200, 200)];
    tracker.update(frame({ boardId: "one", cards, view: viewAt(0, 0, 1) }));
    // On the same board, full then scale .4 (< exit) becomes lite.
    expect(ids(tracker.update(frame({ boardId: "one", cards, view: viewAt(0, 0, 0.4) })).lightweightCardIds)).toEqual(["a"]);
    // New board at .5 is initial and >= exit => full (not inheriting lite from board one).
    const two = tracker.update(frame({ boardId: "two", cards, view: viewAt(0, 0, 0.5) }));
    expect(ids(two.fullCardIds)).toEqual(["a"]);
    expect(two.lightweightCardIds.size).toBe(0);
    // On board two, full drops only below .45, then stays lite until .55.
    expect(ids(tracker.update(frame({ boardId: "two", cards, view: viewAt(0, 0, 0.4499) })).lightweightCardIds)).toEqual(["a"]);
    expect(ids(tracker.update(frame({ boardId: "two", cards, view: viewAt(0, 0, 0.5) })).lightweightCardIds)).toEqual(["a"]);
    expect(ids(tracker.update(frame({ boardId: "two", cards, view: viewAt(0, 0, 0.549) })).lightweightCardIds)).toEqual(["a"]);
    expect(ids(tracker.update(frame({ boardId: "two", cards, view: viewAt(0, 0, 0.55) })).fullCardIds)).toEqual(["a"]);
    // Set board two lite in the band, then jump to board one at .549: initial full there.
    tracker.update(frame({ boardId: "two", cards, view: viewAt(0, 0, 0.44) }));
    tracker.update(frame({ boardId: "two", cards, view: viewAt(0, 0, 0.549) })); // still lite on two
    expect(ids(tracker.update(frame({ boardId: "one", cards, view: viewAt(0, 0, 0.549) })).fullCardIds)).toEqual(["a"]);
  });

  it("reset clears retained state, drops current membership and allows reuse; dispose is terminal and idempotent", () => {
    const tracker = new BoardRenderPlanTracker();
    const cards = [card("a", 0, 0, 200, 200)];
    tracker.update(frame({ cards }));
    const retained = tracker.update(frame({ cards, view: viewAt(400, 0, 1) }));
    expect(retained.bufferedCardIds.has("a")).toBe(true);
    tracker.reset();
    const afterReset = tracker.update(frame({ cards, view: viewAt(400, 0, 1) }));
    expect(afterReset.bufferedCardIds.size).toBe(0);
    const visible = tracker.update(frame({ cards, view: viewAt(0, 0, 0.5) }));
    expect(ids(visible.fullCardIds)).toEqual(["a"]); // reset re-initialized full at scale >= .45
    tracker.update(frame({ cards, view: viewAt(0, 0, 1) }));
    tracker.dispose();
    tracker.dispose();
    const afterDispose = tracker.update(frame({ cards, view: viewAt(0, 0, 1) }));
    expect(afterDispose.visibleCardIds.size).toBe(0);
    expect(afterDispose.bufferedCardIds.size).toBe(0);
    expect(afterDispose.fullCardIds.size).toBe(0);
    expect(afterDispose.lightweightCardIds.size).toBe(0);
    tracker.reset();
    expect(tracker.update(frame({ cards })).visibleCardIds.size).toBe(0);
  });

  it("returns independent read-only Sets: caller inputs and mutation attempts never change tracked state", () => {
    const tracker = new BoardRenderPlanTracker();
    const cards = [card("a", 0, 0, 200, 200)];
    const linkIds = new Set(["l1", "l2"]);
    const pinned = new Set(["pin"]);
    const first = tracker.update(frame({ cards, pinnedCardIds: pinned, visibleLinkIds: linkIds }));
    expect(ids(first.visibleLinkIds)).toEqual(["l1", "l2"]);
    expect(ids(first.pinnedCardIds)).toEqual(["pin"]);
    // R4-1：生产契约已冻结 BoardRenderPlan 集合为运行时只读；原测试期望返回普通可变副本（mutating allowed）
    // 与冻结契约不一致，属测试契约错误。生产只读保护不得移除；此处验证每个集合都拒绝 add/delete/clear 且状态不变。
    const firstSets = [first.visibleCardIds, first.bufferedCardIds, first.fullCardIds, first.lightweightCardIds, first.pinnedCardIds, first.visibleGroupIds, first.visibleLinkIds];
    const firstSnapshots = firstSets.map((set) => ids(set));
    for (const set of firstSets) {
      expect(set).toBeInstanceOf(Set);
      expect(() => { (set as Set<string>).add("hacker"); }).toThrow(TypeError);
      expect(() => { (set as Set<string>).delete("a"); }).toThrow(TypeError);
      expect(() => { (set as Set<string>).clear(); }).toThrow(TypeError);
    }
    // 不同集合、不同计划之间都不共享可变状态；篡改尝试后旧计划保持原内容。
    expect(new Set(firstSets).size).toBe(7);
    expect(firstSets.map((set) => ids(set))).toEqual(firstSnapshots);
    expect(first.visibleCardIds.has("hacker")).toBe(false);
    expect(first.fullCardIds.has("a")).toBe(true);
    const b = card("b", 100, 100, 200, 100);
    const second = tracker.update(frame({ cards: [b], pinnedCardIds: pinned, visibleLinkIds: linkIds }));
    expect(ids(second.visibleCardIds)).toEqual(["b"]);
    expect(sorted(second.bufferedCardIds)).toEqual(["b", "pin"]);
    expect(sorted(second.fullCardIds)).toEqual(["b", "pin"]);
    expect(second.lightweightCardIds.size).toBe(0);
    expect(ids(second.visibleLinkIds)).toEqual(["l1", "l2"]);
    expect(second.bufferedCardIds.has("hacker")).toBe(false);
    expect(second.visibleCardIds).not.toBe(first.visibleCardIds);
    expect(second.bufferedCardIds).not.toBe(first.bufferedCardIds);
    expect(second.fullCardIds).not.toBe(first.fullCardIds);
    expect(second.pinnedCardIds).not.toBe(first.pinnedCardIds);
    expect(second.visibleLinkIds).not.toBe(first.visibleLinkIds);
    // A previous returned plan must not be mutated by the tracker's later update.
    const third = tracker.update(frame({ cards: [card("c", 50, 50)], pinnedCardIds: pinned, visibleLinkIds: linkIds }));
    expect(ids(second.visibleCardIds)).toEqual(["b"]);
    expect(ids(third.visibleCardIds)).toEqual(["c"]);
    expect(first.visibleCardIds.has("a")).toBe(true);
    expect(first.visibleCardIds.has("b")).toBe(false);
    // Caller-owned option Sets are copied on input: later mutations never leak into old or future plans.
    linkIds.add("late");
    pinned.add("late-pin");
    // Old plan unaffected by mutating external inputs.
    expect(ids(first.visibleLinkIds)).toEqual(["l1", "l2"]);
    expect(ids(first.pinnedCardIds)).toEqual(["pin"]);
    expect(first.pinnedCardIds.has("late-pin")).toBe(false);
    const fourth = tracker.update(frame({ cards, pinnedCardIds: pinned, visibleLinkIds: linkIds }));
    // Copied on input at call time, not aliased to the caller's mutable Sets.
    expect(ids(fourth.visibleLinkIds)).toEqual(["l1", "l2", "late"]);
    expect(sorted(fourth.pinnedCardIds)).toEqual(["late-pin", "pin"]);
    expect(sorted(fourth.bufferedCardIds)).toEqual(["a", "late-pin", "pin"]);
    linkIds.add("later");
    pinned.add("later-pin");
    expect(fourth.visibleLinkIds.has("later")).toBe(false);
    expect(fourth.pinnedCardIds.has("later-pin")).toBe(false);
    // 对旧计划集合的写入尝试不能反向污染下一次计算或调用方原始输入。
    expect(() => { (fourth.visibleCardIds as Set<string>).delete("a"); }).toThrow(TypeError);
    expect(() => { (first.pinnedCardIds as Set<string>).add("late-pin"); }).toThrow(TypeError);
    const fifth = tracker.update(frame({ cards, pinnedCardIds: pinned, visibleLinkIds: linkIds }));
    expect(sorted(fifth.visibleCardIds)).toEqual(["a"]);
    expect(fifth.pinnedCardIds.has("late-pin")).toBe(true);
    expect(fifth.visibleLinkIds.has("later")).toBe(true);
    expect(pinned.has("late-pin")).toBe(true);
    expect(linkIds.has("later")).toBe(true);
  });

  it("does not mutate frame arrays/rects/view, handles invalid scale via safeScale, empty frames and duplicate ids", () => {
    const tracker = new BoardRenderPlanTracker();
    const cards = [card("a", 10, 10, 100, 50), card("a", 10, 10, 50, 20), card("b", 900, 5000)];
    const groups = [{ id: "g", rect: { x: 0, y: 0, w: 300, h: 200 } }, { id: "g", rect: { x: 0, y: 0, w: 20, h: 20 } }];
    const view: Viewport = { x: 0, y: 0, scale: Number.NaN };
    const f = frame({ cards, groups, view });
    const snapshot = JSON.stringify(f);
    const plan = tracker.update(f);
    expect(JSON.stringify(f)).toBe(snapshot);
    // safeScale(NaN) => 1; this is a normal valid frame.
    expect(sorted(plan.visibleCardIds)).toEqual(["a"]);
    expect(ids(plan.visibleGroupIds)).toEqual(["g"]);
    expect(sorted(plan.fullCardIds)).toEqual(["a"]);
    expect(plan.visibleLinkIds.size).toBe(0);
    expectPartition(plan);
    const empty = tracker.update(frame({ boardId: "empty", cards: [], groups: [] }));
    expect([empty.visibleCardIds.size, empty.bufferedCardIds.size, empty.fullCardIds.size, empty.lightweightCardIds.size, empty.visibleGroupIds.size, empty.visibleLinkIds.size]).toEqual([0, 0, 0, 0, 0, 0]);
    const invalidView = tracker.update(frame({ boardId: "badview", cards, groups, view: VIEW, viewportSize: { w: 0, h: Number.NaN } }));
    expect(invalidView.visibleCardIds.size).toBe(0);
    expect(invalidView.visibleGroupIds.size).toBe(0);
    expect(invalidView.bufferedCardIds.size).toBe(0);
  });

  it("renders 2000 overview cards without cap and keeps groups/link outputs copied as supplied by D", () => {
    const tracker = new BoardRenderPlanTracker();
    const cards: RenderRect[] = [];
    for (let i = 0; i < 2000; i += 1) {
      cards.push(card("c" + i, (i % 50) * 1800 - 25000, Math.floor(i / 50) * 2200 - 25000, 320, 160));
    }
    const view: Viewport = { x: 250, y: 250, scale: 0.01 };
    const viewSize = { w: 1000, h: 900 };
    const viewWorld = visibleWorldRect(view, viewSize);
    expect(viewWorld.x).toBe(-25000);
    expect(viewWorld.y).toBe(-25000);
    expect(viewWorld.w).toBe(100000);
    expect(viewWorld.h).toBe(90000);
    const links = new Set(["l-b", "l-a"]);
    const plan = tracker.update({ boardId: "overview", cards, view, viewportSize: viewSize, visibleLinkIds: links });
    expect(plan.visibleCardIds.size).toBe(2000);
    expect(plan.bufferedCardIds.size).toBe(2000);
    expect(plan.lightweightCardIds.size).toBe(2000); // initial scale .01 < .45
    expect(plan.fullCardIds.size).toBe(0);
    expect(ids(plan.visibleLinkIds)).toEqual(["l-b", "l-a"]);
    expect(plan.visibleLinkIds).not.toBe(links);
    expectPartition(plan);
  });
});