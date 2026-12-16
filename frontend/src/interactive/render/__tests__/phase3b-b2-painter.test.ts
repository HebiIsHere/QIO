import { describe, expect, it, vi } from "vitest";
import type { BoardCard } from "../../types";
import { paintLiteBoard, pickLiteCard, createCardTextMeasurer, createCardTextMeasurerFromContext } from "../cardPainter";
import { readRenderTokens } from "../renderTokens";
import { CardVisualCache } from "../visualCache";

function card(patch: Partial<BoardCard> = {}): BoardCard {
  return { id: "c1", kind: "text", content: "正文文字一段", meta: {}, x: 20, y: 30, w: 320, h: 260,
    checked: false, hidden: false, folded: false, bookmarked: false, deleted: false,
    createdAt: "2026-01-01T00:00:00Z", updatedAt: "2026-01-02T00:00:00Z", ...patch };
}

function fakeContext(extra: Record<string, unknown> = {}) {
  const calls: Record<string, any[]> = {};
  const rec = (name: string) => (...args: any[]) => { (calls[name] ??= []).push(args); };
  const state: Record<string, any> = { fillStyle: "", strokeStyle: "", font: "", globalAlpha: 1, textBaseline: "", canvas: { width: 800, height: 600 }, ...extra };
  const ctx: any = new Proxy(state, {
    get(target, prop) {
      if (prop in target) return (target as any)[prop];
      if (typeof prop === "string") return rec(String(prop));
      return undefined;
    },
    set(target, prop, value) { (target as any)[prop] = value; (calls["set:" + String(prop)] ??= []).push(value); return true; },
  });
  return { ctx: ctx as any, calls, state };
}

const tokens = readRenderTokens();
const view = { scale: 0.3, x: 10, y: 20 };
const size = { w: 800, h: 600 };

describe("phase3b-b cardPainter", () => {
  it("paints only lightweight ids; clears transparent canvas first; returns real painted list", () => {
    const { ctx, calls } = fakeContext();
    const cards = [card({ id: "a" }), card({ id: "b", content: "第二张" }), card({ id: "c", content: "第三张" })];
    const result = paintLiteBoard({ context: ctx, viewportSize: size, view, dpr: 2, tokens, cards, lightweightIds: new Set(["a", "c"]), boardId: "b" });
    expect(result.paintedCardIds).toEqual(["a", "c"]);
    expect(result.snapshotCount).toBe(2);
    expect(calls.clearRect?.[0]).toEqual([0, 0, 1600, 1200]);
    expect(calls.setTransform?.length).toBeGreaterThan(0);
    // dpr=2, scale=.3 -> 0.6; translate view.x/y (10,20) * dpr
    expect(calls.setTransform.some((a) => a[0] === 0.6 && a[3] === 0.6 && a[4] === 20 && a[5] === 40)).toBe(true);
    expect(calls.translate?.[0]).toEqual([20, 30]);
    expect(calls.fillText?.length).toBeGreaterThan(0);
    expect(calls.fill?.length).toBeGreaterThan(0);
    expect(calls.fillText?.some((a) => String(a[0]).includes("第二张"))).toBe(false);
  });
  it("paints right-bottom evenodd ring via Path2D fill or string evenodd when Path2D unavailable", () => {
    const { ctx, calls } = fakeContext();
    paintLiteBoard({ context: ctx, viewportSize: size, view: { scale: 0.3, x: 0, y: 0 }, dpr: 1, tokens, cards: [card()], lightweightIds: new Set(["c1"]), boardId: "b" });
    const fills = (calls.fill ?? []).filter((args) => args.length >= 2 && args[1] === "evenodd");
    expect(fills.length).toBeGreaterThanOrEqual(1);
    const hasPath2D = typeof Path2D !== "undefined";
    if (hasPath2D && fills[0][0] instanceof Path2D) {
      expect(fills[0][0]).toBeInstanceOf(Path2D);
    } else {
      expect(typeof fills[0][0]).toBe("string");
      expect(fills[0][0]).toContain("Z");
    }
    expect(calls.stroke).toBeUndefined();
  });
  it("uses actual CSS token values for colors (no hardcoded hex/rgb literals in painter)", () => {
    const custom = { ...tokens, surface: "rgb(7, 8, 9)", textPrimary: "rgb(21, 22, 23)", accent: "rgb(31, 32, 33)", borderSubtle: "rgb(41, 42, 43)", link: "rgb(51, 52, 53)" };
    const { ctx, state, calls } = fakeContext();
    paintLiteBoard({ context: ctx, viewportSize: size, view: { scale: 0.3, x: 0, y: 0 }, dpr: 1, tokens: custom, cards: [card()], lightweightIds: new Set(["c1"]), boardId: "b" });
    const styles = new Set([state.fillStyle, ...(calls["set:fillStyle"] ?? [])]);
    expect(styles.has("rgb(7, 8, 9)")).toBe(true);
    expect(styles.has("rgb(21, 22, 23)") || styles.has("rgb(41, 42, 43)")).toBe(true);
  });
  it("text detail alphas crossfade: real text present at texture, alpha rises at full, overview keeps title real text", () => {
    const run = (scale: number, cardPatch: Partial<BoardCard> = {}) => {
      const { ctx, calls, state } = fakeContext();
      paintLiteBoard({ context: ctx, viewportSize: size, view: { scale, x: 0, y: 0 }, dpr: 1, tokens, cards: [card(cardPatch)], lightweightIds: new Set(["c1"]), boardId: "b" });
      return { calls, state };
    };
    const low = run(0.30);
    expect(low.calls.fillText?.length).toBeGreaterThan(0);
    expect(low.calls.fillText?.some((a) => String(a[0]).includes("正文文字"))).toBe(true);
    const full = run(1);
    const alphasLow = (low.calls["set:globalAlpha"] ?? []) as number[];
    const alphasFull = (full.calls["set:globalAlpha"] ?? []) as number[];
    expect(alphasLow.some((a) => a > 0 && a < 1)).toBe(true);
    expect(alphasFull.every((a) => a === 1)).toBe(true);
    expect(alphasLow.some((a) => a > 0.85 && a < 1)).toBe(true); // 纹理条 alpha = 1 - detail
    const overviewBodyOnly = run(0.1);
    expect(overviewBodyOnly.calls.fillText ?? []).toHaveLength(0); // 正文低倍退纹理条
    const overview = run(0.1, { content: "# 标题层级\n\n正文文字一段" });
    expect(overview.calls.fillText?.length).toBeGreaterThan(0);
    expect(overview.calls.fillText?.some((a) => String(a[0]).includes("标题层级"))).toBe(true);
    expect(overview.calls.fillText?.some((a) => String(a[0]).includes("正文文字一段"))).toBe(false);
    expect((overview.calls["set:globalAlpha"] ?? []).some((v: number) => v >= 0.4)).toBe(true);
    expect((overview.calls.fillRect ?? []).length).toBeGreaterThan(0);
  });
  it("overview still preserves colored surface, geometry and ready image; unready provider returns null -> no drawImage, no crash", () => {
    const file = card({ id: "img", kind: "file", content: "", meta: { name: "pic.png", file: { attachmentId: "att", version: "v1" } }, h: 300 });
    const getForCard = vi.fn(() => null);
    const { ctx, calls } = fakeContext();
    paintLiteBoard({ context: ctx, viewportSize: size, view: { scale: 0.1, x: 0, y: 0 }, dpr: 1, tokens, cards: [file], lightweightIds: new Set(["img"]), boardId: "b", images: { getForCard } });
    expect(getForCard).toHaveBeenCalledWith(expect.objectContaining({ boardId: "b", card: file, visible: true, priority: "visible" }));
    expect(calls.drawImage).toBeUndefined();
    const source = { width: 400, height: 200 } as unknown as CanvasImageSource;
    const ready = fakeContext();
    paintLiteBoard({ context: ready.ctx, viewportSize: size, view: { scale: 0.1, x: 0, y: 0 }, dpr: 1, tokens, cards: [file], lightweightIds: new Set(["img"]), boardId: "b", images: { getForCard: () => source } });
    expect(ready.calls.drawImage?.[0]?.[0]).toBe(source);
    const [, dx, dy, dw, dh] = ready.calls.drawImage[0];
    expect(dw / dh).toBeCloseTo(2, 5);
    // drawImage 位于卡片局部 world 坐标（调用方已 translate 到卡片原点 x=20,y=30）
    expect(dx).toBeCloseTo(0, 5);
    expect(dy).toBeCloseTo((300 - 160) / 2, 5);
    expect(ready.calls.fill?.length).toBeGreaterThan(0);
  });
  it("selected / hovered / highlighted use accent token border, not fake buttons", () => {
    const custom = { ...tokens, accent: "rgb(111, 1, 2)", borderSubtle: "rgb(5, 5, 5)", borderStrong: "rgb(6, 6, 6)" };
    const { ctx, calls } = fakeContext();
    paintLiteBoard({ context: ctx, viewportSize: size, view: { scale: 0.3, x: 0, y: 0 }, dpr: 1, tokens: custom, cards: [card()], lightweightIds: new Set(["c1"]), boardId: "b", selectedIds: new Set(["c1"]) });
    expect((calls["set:fillStyle"] ?? []).slice(-1)[0]).toBe("rgb(111, 1, 2)");
    const hover = fakeContext();
    paintLiteBoard({ context: hover.ctx, viewportSize: size, view: { scale: 0.3, x: 0, y: 0 }, dpr: 1, tokens: custom, cards: [card()], lightweightIds: new Set(["c1"]), boardId: "b", hoveredId: "c1" });
    expect((hover.calls["set:fillStyle"] ?? []).slice(-1)[0]).toBe("rgb(6, 6, 6)");
    const hi = fakeContext();
    paintLiteBoard({ context: hi.ctx, viewportSize: size, view: { scale: 0.3, x: 0, y: 0 }, dpr: 1, tokens: custom, cards: [card()], lightweightIds: new Set(["c1"]), boardId: "b", highlightId: "c1" });
    expect((hi.calls["set:fillStyle"] ?? []).slice(-1)[0]).toBe("rgb(111, 1, 2)");
    expect(calls.fillText?.some((a) => String(a[0]).match(/编辑|删除|复制/))).toBe(false);
  });
  it("reuses cached snapshots by board+card+version+size and does not reuse stale on content edit", () => {
    const cache = new CardVisualCache(32);
    const { ctx } = fakeContext();
    const first = paintLiteBoard({ context: ctx, viewportSize: size, view, dpr: 1, tokens, cards: [card()], lightweightIds: new Set(["c1"]), boardId: "b", cache });
    expect(first.snapshotCount).toBe(1);
    const second = paintLiteBoard({ context: ctx, viewportSize: size, view, dpr: 1, tokens, cards: [card()], lightweightIds: new Set(["c1"]), boardId: "b", cache });
    expect(second.snapshotCount).toBe(0);
    const edited = paintLiteBoard({ context: ctx, viewportSize: size, view, dpr: 1, tokens, cards: [card({ content: "编辑后的内容" })], lightweightIds: new Set(["c1"]), boardId: "b", cache });
    expect(edited.snapshotCount).toBe(1);
    const otherBoard = paintLiteBoard({ context: ctx, viewportSize: size, view, dpr: 1, tokens, cards: [card({ content: "编辑后的内容" })], lightweightIds: new Set(["c1"]), boardId: "other", cache });
    expect(otherBoard.snapshotCount).toBe(1);
    const resized = paintLiteBoard({ context: ctx, viewportSize: size, view, dpr: 1, tokens, cards: [card({ content: "编辑后的内容", w: 400 })], lightweightIds: new Set(["c1"]), boardId: "b", cache });
    expect(resized.snapshotCount).toBe(1);
  });
  it("empty canvas / null context / empty lightweight set are safe", () => {
    expect(paintLiteBoard({ context: null as any, viewportSize: size, view, dpr: 1, tokens, cards: [card()], lightweightIds: new Set(["c1"]), boardId: "b" })).toEqual({ paintedCardIds: [], snapshotCount: 0 });
    const { ctx, calls } = fakeContext();
    expect(paintLiteBoard({ context: ctx, viewportSize: { w: 0, h: 0 }, view, dpr: 1, tokens, cards: [card()], lightweightIds: new Set(["c1"]), boardId: "b" }).paintedCardIds).toEqual([]);
    expect(paintLiteBoard({ context: ctx, viewportSize: size, view, dpr: 1, tokens, cards: [], lightweightIds: new Set<string>(), boardId: "b" })).toEqual({ paintedCardIds: [], snapshotCount: 0 });
    expect(calls.clearRect).toBeDefined();
  });
  it("quotes get accent line; list items do not get quote bar; code background drawn", () => {
    const source = "# 头\n> 引用文字\n\n- 列表项\n\n```ts\nconst a = 1;\n```";
    const { ctx, calls } = fakeContext();
    paintLiteBoard({ context: ctx, viewportSize: size, view: { scale: 0.5, x: 0, y: 0 }, dpr: 1, tokens, cards: [card({ content: source, h: 700 })], lightweightIds: new Set(["c1"]), boardId: "b" });
    const rects = calls.fillRect ?? [];
    expect(rects.some((a) => a[2] > 0 && a[2] <= 5)).toBe(true);
    expect(rects.length).toBeGreaterThan(4);
  });
  it("text measurer uses injected context font/measureText; null without document or 2d ctx", () => {
    expect(createCardTextMeasurerFromContext(null as any, tokens)).toBeNull();
    const measureText = vi.fn(() => ({ width: 42 }));
    const { ctx, calls } = fakeContext({ measureText });
    const measure = createCardTextMeasurerFromContext(ctx, tokens);
    expect(measure).not.toBeNull();
    expect(measure!("hello", 14, 400, "sans")).toBe(42);
    expect(calls["set:font"]?.length).toBe(1);
    // jsdom 默认 canvas.getContext 返回 null -> 工厂安全返回 null（不崩板）
    expect(createCardTextMeasurer(tokens)).toBeNull();
  });
  it("pickLiteCard picks topmost in reverse input order and selected lightweight card first; ignores outside points", () => {
    const cards = [
      { id: "a", x: 0, y: 0, w: 200, h: 200 },
      { id: "b", x: 50, y: 50, w: 200, h: 200, folded: true },
      { id: "full", x: 0, y: 0, w: 300, h: 300 },
    ];
    const light = new Set(["a", "b"]);
    expect(pickLiteCard(cards, { x: 60, y: 60 }, light)).toBe("b");
    expect(pickLiteCard(cards, { x: 60, y: 60 }, light, new Set(["a"]))).toBe("a");
    expect(pickLiteCard(cards, { x: 10, y: 10 }, light, new Set(["full", "a"]))).toBe("a");
    expect(pickLiteCard(cards, { x: 500, y: 500 }, light)).toBeNull();
    expect(pickLiteCard(cards, { x: 10, y: 10 }, new Set())).toBeNull();
    expect(pickLiteCard(cards, { x: -1, y: 10 }, new Set(["a", "b"]))).toBeNull();
  });
});
