/* Agent E independent randomized differential (>=200 seeded geometry/viewport combos).
 * Expected sets are computed independently in this file from raw geometry + contract constants;
 * production BoardRenderPlanTracker / spatialIndex are the system under test, never the oracle.
 * Run in T source copy: vitest run src/interactive/render/__tests__/phase3b-e-closeout-random.test.ts
 */
import { describe, expect, it } from "vitest";
import { BoardRenderPlanTracker, createBoardRenderPlan } from "../renderPlan";
import { createSpatialIndex } from "../spatialIndex";

const ENTER = 160, EXIT = 260, FULL_ENTER = 0.55, FULL_EXIT = 0.45;
function mulberry32(a: number) { return () => { a |= 0; a = (a + 0x6d2b79f5) | 0; let t = Math.imul(a ^ (a >>> 15), 1 | a); t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t; return ((t ^ (t >>> 14)) >>> 0) / 4294967296; }; }
type R = { x: number; y: number; w: number; h: number };
const valid = (r: R) => Number.isFinite(r.x) && Number.isFinite(r.y) && Number.isFinite(r.w) && Number.isFinite(r.h) && r.w > 0 && r.h > 0;
const hit = (a: R, b: R) => a.x < b.x + b.w && a.x + a.w > b.x && a.y < b.y + b.h && a.y + a.h > b.y;
const inflate = (r: R, px: number, s: number): R => { const d = px / s; return { x: r.x - d, y: r.y - d, w: r.w + 2 * d, h: r.h + 2 * d }; };
const safe = (s: number) => (Number.isFinite(s) && s > 0 ? s : 1);

interface CardIn { id: string; rect: R; deleted?: boolean; folded?: boolean; }
interface GroupIn { id: string; rect: R; }
interface View { x: number; y: number; scale: number; }
interface Vp { w: number; h: number; }
class IndependentOracle {
  buffered = new Set<string>();
  modes = new Map<string, boolean>();
  boardId: string | null = null;
  update(boardId: string, cards: CardIn[], groups: GroupIn[], view: View, vp: Vp, pins: Set<string>) {
    if (this.boardId !== boardId) { this.boardId = boardId; this.buffered = new Set(); this.modes = new Map(); }
    const s = safe(view.scale);
    const vw: R = { x: -view.x / s, y: -view.y / s, w: vp.w / s, h: vp.h / s };
    const visible = new Set<string>(); const buffered = new Set<string>(); const pinned = new Set<string>();
    const present = new Set(cards.map((c) => c.id));
    const nextModes = new Map<string, boolean>();
    for (const [id, m] of this.modes) if (present.has(id)) nextModes.set(id, m);
    for (const c of cards) {
      if (c.deleted) continue;
      const pin = pins.has(c.id);
      if (pin) pinned.add(c.id);
      const ok = valid(c.rect);
      const vis = ok && hit(c.rect, vw);
      if (vis) visible.add(c.id);
      const buf = pin || (ok && (hit(c.rect, inflate(vw, ENTER, s)) || (this.buffered.has(c.id) && hit(c.rect, inflate(vw, EXIT, s)))));
      if (buf) buffered.add(c.id);
    }
    const full = new Set<string>(); const lite = new Set<string>();
    for (const id of buffered) {
      let isFull: boolean;
      if (pinned.has(id)) isFull = true;
      else { const prev = this.modes.get(id); if (prev === undefined) isFull = s >= FULL_EXIT; else if (prev) isFull = s >= FULL_EXIT; else isFull = s >= FULL_ENTER; }
      nextModes.set(id, isFull); if (isFull) full.add(id); else lite.add(id);
    }
    const visibleGroups = new Set<string>();
    for (const g of groups) if (valid(g.rect) && hit(g.rect, vw)) visibleGroups.add(g.id);
    this.buffered = buffered; this.modes = nextModes;
    return { visible, buffered, full, lite, pinned, visibleGroups };
  }
}

function makeCombo(rng: () => number, idx: number) {
  const n = 8 + Math.floor(rng() * 21);
  const cards: CardIn[] = [];
  for (let i = 0; i < n; i++) {
    let x = -400 + rng() * 2600, y = -300 + rng() * 1800, w = 150 + rng() * 210, h = 100 + rng() * 180;
    if (i === 1) { w = [2, 4, 15, 28][Math.floor(rng() * 4)]; h = [3, 6, 20, 90][Math.floor(rng() * 4)]; }
    if (i === 2) { x = -1200 + rng() * 900; y = -500 + rng() * 400; w = 1600 + rng() * 1000; h = 1100 + rng() * 600; }
    if (i === 3) { x = -390 + rng() * 380; y = -220 + rng() * 210; }
    if (i === 4) { x = 1050 + rng() * 240; y = -60 + rng() * 260; }
    if (i === 5) { x = 100 + rng() * 800; y = 100 + rng() * 600; w = 260; h = 160; }
    if (i === 6) { x = 100 + rng() * 800; y = 100 + rng() * 600; w = 260; h = 160; }
    cards.push({ id: `r${String(i + 1).padStart(4, "0")}`, rect: { x, y, w, h }, deleted: i === 12 || i === 13 ? rng() < 0.9 : false, folded: i === 14 || i === 15 });
  }
  const live = cards.filter((c) => !c.deleted);
  const groups: GroupIn[] = [{ id: "rg1", rect: { x: -100 + rng() * 600, y: 0 + rng() * 500, w: 420, h: 250 } }];
  if (idx % 2 === 0) groups.push({ id: "rg2", rect: { x: 800 + rng() * 500, y: 600 + rng() * 500, w: 380, h: 220 } });
  const pins = new Set<string>();
  if (idx % 3 === 0 && live.length >= 3) { pins.add(live[0].id); pins.add(live[Math.min(4, live.length - 1)].id); }
  const scales = [1, 0.75, 0.6, 0.55, 0.5, 0.44, 0.4, 0.3, 0.25, 0.15, 0.1];
  const view: View = { x: [0, -900 + rng() * 1400, -2500 + rng() * 2000, 500 + rng() * 900][Math.floor(rng() * 4)], y: [0, -700 + rng() * 1100, -1800 + rng() * 1400, 300 + rng() * 700][Math.floor(rng() * 4)], scale: scales[idx % scales.length] };
  const vp: Vp = { w: 1224, h: 674 };
  return { cards, groups, pins, view, vp };
}

describe("E independent randomized differential (240 seeded geometry/viewport combos)", () => {
  it("BoardRenderPlanTracker visible/buffered/full/lite/pinned/groups match independent oracle for 240 combos", () => {
    const rng = mulberry32(20261217); const tracker = new BoardRenderPlanTracker(); const oracle = new IndependentOracle();
    let checked = 0; const failures: string[] = [];
    for (let idx = 0; idx < 240; idx++) {
      const c = makeCombo(rng, idx);
      const frame = { boardId: "b" + (idx % 7 === 0 ? idx : 0), cards: c.cards.filter((x) => !x.deleted).map((x) => ({ id: x.id, rect: x.rect })), groups: c.groups.map((g) => ({ id: g.id, rect: g.rect })), view: c.view, viewportSize: c.vp, pinnedCardIds: c.pins, visibleLinkIds: new Set(["l1", "l2"]) };
      const plan = tracker.update(frame); const exp = oracle.update(frame.boardId, c.cards, c.groups, c.view, c.vp, c.pins);
      const eq = (a: ReadonlySet<string>, b: Set<string>) => a.size === b.size && [...b].every((x) => a.has(x));
      const bad: string[] = [];
      if (!eq(plan.visibleCardIds, exp.visible)) bad.push("visible");
      if (!eq(plan.bufferedCardIds, exp.buffered)) bad.push("buffered");
      if (!eq(plan.fullCardIds, exp.full)) bad.push("full");
      if (!eq(plan.lightweightCardIds, exp.lite)) bad.push("lite");
      if (!eq(plan.pinnedCardIds, exp.pinned)) bad.push("pinned");
      if (!eq(plan.visibleGroupIds, exp.visibleGroups)) bad.push("groups");
      if (plan.visibleLinkIds.size !== 2 || !plan.visibleLinkIds.has("l1") || !plan.visibleLinkIds.has("l2")) bad.push("links");
      if (bad.length) failures.push(`idx=${idx} ${bad.join(",")}`);
      checked++;
    }
    expect(checked).toBe(240); expect(failures).toEqual([]);
  });
  it("read-only sets reject mutation and plans do not share state", () => {
    const p = createBoardRenderPlan({ visibleCardIds: new Set(["a"]), fullCardIds: new Set(["a"]) });
    for (const k of ["visibleCardIds", "bufferedCardIds", "fullCardIds", "lightweightCardIds", "pinnedCardIds", "visibleGroupIds", "visibleLinkIds"] as const) {
      expect(() => (p[k] as Set<string>).add("evil")).toThrow(TypeError);
      expect(() => (p[k] as Set<string>).delete("a")).toThrow(TypeError);
      expect(() => (p[k] as Set<string>).clear()).toThrow(TypeError);
    }
    const q = createBoardRenderPlan(); expect(q.visibleCardIds.size).toBe(0); expect(p.visibleCardIds.has("a")).toBe(true);
  });
  it("spatialIndex query matches independent brute force for 240 random rect/query sets (negative/tiny/huge/overlap/update/remove)", () => {
    const rng = mulberry32(99887766); let checked = 0; const failures: string[] = [];
    for (let round = 0; round < 240; round++) {
      const index = createSpatialIndex({ cellSize: 384, maxCellsPerObject: 64 });
      const rects = new Map<string, R>(); const order: string[] = [];
      const n = 6 + Math.floor(rng() * 20);
      for (let i = 0; i < n; i++) {
        const id = `s${i}`; let r: R = { x: -800 + rng() * 3200, y: -600 + rng() * 2400, w: 2 + rng() * 400, h: 2 + rng() * 300 };
        if (i === 0) r = { x: -1200 + rng() * 800, y: -700 + rng() * 500, w: 1800 + rng() * 1200, h: 1200 + rng() * 800 };
        if (i === 1) r = { x: 10 + rng() * 500, y: 10 + rng() * 400, w: 1, h: 1 };
        index.insert(id, r); rects.set(id, r); order.push(id);
      }
      // updates/removes
      for (let k = 0; k < 4; k++) { const id = order[Math.floor(rng() * order.length)]; if (rng() < 0.5) { const r = { x: -500 + rng() * 2500, y: -400 + rng() * 1800, w: 10 + rng() * 300, h: 10 + rng() * 200 }; index.update(id, r); rects.set(id, r); } else { index.remove(id); rects.delete(id); } }
      for (let q = 0; q < 6; q++) {
        const qr: R = { x: -1000 + rng() * 3400, y: -800 + rng() * 2600, w: 1 + rng() * 900, h: 1 + rng() * 700 };
        const got = index.query(qr); const exp = order.filter((id) => { const r = rects.get(id); return r && hit(r, qr); });
        if (got.length !== exp.length || got.some((x, i) => x !== exp[i])) failures.push(`round=${round} q=${q} got=${got.join(",")} exp=${exp.join(",")}`);
        checked++;
      }
    }
    expect(checked).toBe(1440); expect(failures.slice(0, 5)).toEqual([]);
  });
});
