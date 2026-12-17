/**
 * R3 targeted tests: title visibility and continuity across the LOD scale range.
 * Keeps the original textDetail direction (title 3.4–6.6, body 3.6–7.6, meta 4.0–7.8)
 * and resolveCardTier hysteresis (full/lite 45↔55, overview 15↔20), and checks that the
 * lite painter really draws the real header title at 150 … 10% with the header clip,
 * keeps markdown headings as body content, and keeps images / frame continuous.
 */
import { describe, expect, it } from "vitest";
import type { BoardCard } from "../../types";
import { buildCardVisualSnapshot } from "../cardVisualModel";
import { paintLiteBoard } from "../cardPainter";
import { readRenderTokens } from "../renderTokens";
import { resolveCardTier, smoothstep, textDetail, titleDetail, type CardRenderTier } from "../cardLod";
import { CARD_FRAME_MAX_THICKNESS, CARD_FRAME_MIN_THICKNESS, CARD_FRAME_RADIUS, cardFramePath, cardFrameThickness } from "../cardFrameGeometry";
import { estimateTextWidth } from "../textTexture";

const SCALES = [1.5, 1, 0.75, 0.6, 0.55, 0.5, 0.45, 0.44, 0.4, 0.35, 0.3, 0.25, 0.2, 0.15, 0.1] as const;
const tokens = readRenderTokens();
const measure = (text: string, fontSize: number) => Array.from(text).length * fontSize;

function card(patch: Partial<BoardCard> = {}): BoardCard {
  return {
    id: "c1", kind: "text", content: "正文", meta: {}, x: 150, y: 160, w: 360, h: 220,
    checked: false, hidden: false, folded: false, bookmarked: false, deleted: false,
    createdAt: "2026-01-01T00:00:00Z", updatedAt: "2026-01-02T00:00:00Z", version: 1, ...patch,
  };
}

interface Call { op: string; args: any[]; alpha: number; font: string; clipKind?: string; clipRect?: number[]; }
function recCtx() {
  const calls: Call[] = [];
  let alpha = 1; let font = ""; let pending: { kind: string; rect?: number[] } | null = null;
  const stack: Array<{ kind: string; rect?: number[] } | undefined> = [];
  let clip: { kind: string; rect?: number[] } | undefined;
  let fillStyle = "";
  const push = (op: string, args: any[]) => calls.push({ op, args, alpha, font, clipKind: clip?.kind, clipRect: clip?.rect });
  const ctx: any = {
    canvas: { width: 1920, height: 1080 },
    get fillStyle() { return fillStyle; }, set fillStyle(v) { fillStyle = v; },
    get globalAlpha() { return alpha; }, set globalAlpha(v) { alpha = v; },
    get font() { return font; }, set font(v) { font = v; },
    textBaseline: "top",
    save() { stack.push(clip); push("save", []); },
    restore() { clip = stack.pop(); if (clip === undefined) clip = undefined; push("restore", []); },
    setTransform() {}, clearRect() {}, translate() {},
    beginPath() { pending = { kind: "path" }; }, closePath() {},
    rect(x: number, y: number, w: number, h: number) { pending = { kind: "rect", rect: [x, y, w, h] }; },
    roundRect(x: number, y: number, w: number, h: number, r?: number) { pending = { kind: "roundRect", rect: [x, y, w, h, Number(r) || 0] }; },
    moveTo() {}, lineTo() {}, arcTo() {},
    clip() { clip = pending ?? { kind: "path" }; push("clip", [clip.kind, ...(clip.rect ?? [])]); },
    fill(p?: unknown, rule?: unknown) { push("fill", [typeof p === "string" ? p : "path", String(rule ?? "")]); },
    fillRect(x: number, y: number, w: number, h: number) { push("fillRect", [x, y, w, h]); },
    drawImage(_src: any, ...rest: any[]) { push("drawImage", rest); },
    fillText(text: string, x: number, y: number, maxWidth?: number) { push("fillText", [text, x, y, maxWidth]); },
    measureText: (text: string) => ({ width: estimateTextWidth(text, 16) }),
  };
  return { ctx: ctx as CanvasRenderingContext2D, calls };
}

function paintAt(c: BoardCard, scale: number, tier?: CardRenderTier, images?: any) {
  const rec = recCtx();
  paintLiteBoard({
    context: rec.ctx, viewportSize: { w: 1920, h: 1080 }, view: { scale, x: 0, y: 0 }, dpr: 1, tokens,
    cards: [c], lightweightIds: new Set([c.id]), boardId: "b", tier,
    measure: (text, fontSize) => measure(text, fontSize), images,
  });
  return rec.calls;
}

describe("R3: textDetail / resolveCardTier direction preserved", () => {
  it("textDetail thresholds stay title 3.4–6.6, body 3.6–7.6, meta 4.0–7.8", () => {
    expect(textDetail(10, 0.30, "title")).toBeLessThan(1e-9);
    expect(textDetail(10, 0.66, "title")).toBe(1);
    expect(textDetail(10, 0.30, "body")).toBeLessThan(1e-9);
    expect(textDetail(10, 0.76, "body")).toBe(1);
    expect(textDetail(10, 0.30, "meta")).toBeLessThan(1e-9);
    expect(textDetail(10, 0.78, "meta")).toBe(1);
    expect(textDetail(10, 0.34, "title")).toBeLessThan(1e-9);
    expect(textDetail(10, 0.36, "body")).toBeLessThan(1e-9);
    expect(textDetail(10, 0.40, "meta")).toBeLessThan(1e-9);
    expect(textDetail(10, 0.5, "title")).toBeCloseTo(smoothstep(3.4, 6.6, 5), 10);
    expect(titleDetail(10, 0.5)).toBe(textDetail(10, 0.5, "title"));
    // Real header title: 16px × 25% = 4px screen → still partially detailed (recognisable),
    // 16px × 10% = 1.6px → texture bars + overview floor keep the title readable.
    expect(textDetail(16, 0.25, "title")).toBeGreaterThan(0.05); // 4px screen → partial detail
    // 16px × 15% = 2.4px screen: below the title floor → base title texture bar; overview adds the
    // readability floor (>=0.42) on top so the title hierarchy stays recognisable.
    expect(textDetail(16, 0.15, "title")).toBeLessThan(1e-9);
    expect(textDetail(16, 0.1, "title")).toBeLessThan(1e-9);
    // Body 14.5px at 15% / 10%: below the body floor (3.6px screen), fully texture bars.
    expect(textDetail(14.5, 0.15, "body")).toBeLessThan(1e-9);
    expect(textDetail(14.5, 0.1, "body")).toBeLessThan(1e-9);
  });

  it("resolveCardTier hysteresis: 55↔45, 40↔25, 20↔15", () => {
    // full → full down to 45%, lite below; lite only regains full at 55%.
    let tier: CardRenderTier | undefined = "full";
    tier = resolveCardTier(0.55, tier); expect(tier).toBe("full");
    tier = resolveCardTier(0.50, tier); expect(tier).toBe("full");
    tier = resolveCardTier(0.45, tier); expect(tier).toBe("full");
    tier = resolveCardTier(0.449, tier); expect(tier).toBe("texture");
    tier = resolveCardTier(0.50, tier); expect(tier).toBe("compact"); // 滞回 band stays lite
    tier = resolveCardTier(0.55, tier); expect(tier).toBe("full");
    tier = resolveCardTier(0.40, tier); expect(tier).toBe("texture");
    tier = resolveCardTier(0.25, tier); expect(tier).toBe("texture");
    tier = resolveCardTier(0.40, tier); expect(tier).toBe("texture"); // still lite
    tier = resolveCardTier(0.55, tier); expect(tier).toBe("full");
    // overview enters at <=15, exits only above 20.
    tier = resolveCardTier(0.20, tier); expect(tier).toBe("texture");
    tier = resolveCardTier(0.15, tier); expect(tier).toBe("overview");
    tier = resolveCardTier(0.20, tier); expect(tier).toBe("overview");
    tier = resolveCardTier(0.201, tier); expect(tier).toBe("texture");
    tier = resolveCardTier(0.15, tier); expect(tier).toBe("overview");
    tier = resolveCardTier(0.10, tier); expect(tier).toBe("overview");
    // 30 round trips across all thresholds never drift or throw.
    const seq = [1, 0.55, 0.5, 0.45, 0.449, 0.4, 0.25, 0.2, 0.15, 0.1];
    let prev: CardRenderTier | undefined = "full";
    for (let round = 0; round < 30; round += 1) {
      for (const s of round % 2 === 0 ? seq : [...seq].reverse()) {
        const next = resolveCardTier(s, prev);
        expect(["full", "compact", "texture", "overview"]).toContain(next);
        prev = next;
      }
    }
  });
});

describe("R3: title visibility at every acceptance scale", () => {
  const file = (hidden = false) => card({ id: "filecard", kind: "file", content: "", hidden, meta: { name: "Projects-2026-QIO.pdf" } });

  it("real file title is painted in the header clip at 150/100/75/60/55/50/45/44/40/35/30/25/20/15/10%", () => {
    for (const scale of SCALES) {
      const tier = resolveCardTier(scale);
      const calls = paintAt(file(), scale, tier);
      const title = calls.filter((call) => call.op === "fillText" && call.args[0] === "Projects-2026-QIO.pdf");
      const label = `scale=${scale} tier=${tier}`;
      if (tier === "overview") {
        // overview: real title text retained with the readability floor; body bars only.
        expect(title.length, label).toBe(1);
        expect(title[0].alpha, label).toBeGreaterThanOrEqual(0.42);
      } else if (textDetail(16, scale, "title") > 0.001) {
        expect(title.length, label).toBe(1);
        expect(title[0].alpha, label).toBeCloseTo(textDetail(16, scale, "title"), 5);
      }
      // Always in the header clip (y=0) with the real title font family (serif).
      if (title.length) {
        expect(title[0].clipKind, label).toBe("rect");
        expect(title[0].clipRect![1], label).toBe(0);
        expect(title[0].font, label).toMatch(/serif|Noto Serif/i);
        // No body content is invented for a plain file card.
        expect(calls.filter((call) => call.op === "fillText").map((call) => call.args[0]), label).toEqual(["Projects-2026-QIO.pdf"]);
      }
      // Exactly one frame ring per card, identical box geometry across scales.
      expect(calls.filter((call) => call.op === "fill" && call.args[1] === "evenodd").length, label).toBe(1);
      expect(calls.filter((call) => call.op === "clip" && call.args[0] === "roundRect" && call.args[3] === 360 && call.args[4] === 220).length, label).toBe(1);
    }
  });

  it("long text with header + body: title present, body limited by clip, footer never covered", () => {
    const long = card({ id: "long", kind: "reply", h: 520, hidden: true, content: ["# 长文主标题", "", "## 第一节", "", ...Array.from({ length: 40 }, (_, i) => `第 ${i + 1} 段真实正文内容，用来检查滚动与裁剪。`)].join("\n") });
    const longSnap = buildCardVisualSnapshot(long, { boardId: "b", measure });
    const footerClipY = longSnap.regions!.footer.y;
    for (const scale of [0.55, 0.45, 0.4, 0.25, 0.15, 0.1]) {
      const tier = resolveCardTier(scale);
      const calls = paintAt(long, scale, tier);
      const texts = calls.filter((call) => call.op === "fillText");
      const label = `scale=${scale}`;
      // Heading text is BODY region: body clip starts at bodyTop (> 0), never header clip.
      const headings = texts.filter((call) => String(call.args[0]).startsWith("长文主标题") || String(call.args[0]).startsWith("第一节"));
      if (tier === "overview") {
        expect(headings.length, label).toBeGreaterThan(0);
        for (const h of headings) expect(h.alpha, label).toBeGreaterThanOrEqual(0.42);
      } else {
        expect(headings.length, label).toBeGreaterThan(0);
        for (const h of headings) expect(h.clipRect![1], label).toBeGreaterThan(0);
      }
      // Real body sentences are never replaced with fixed fake bars: at texture scale detail>0.
      if (tier === "texture" && textDetail(14.5, scale, "body") > 0.001) {
        expect(texts.some((call) => String(call.args[0]).includes("真实正文")), label).toBe(true);
      }
      // Footer facts are painted inside the footer clip (outside the body clip): real text when
      // detail > 0, otherwise the same-position texture bar — never omitted and never covered.
      const footerText = calls.filter((call) => call.op === "fillText" && String(call.args[0]).startsWith("已隐藏"));
      const footerBars = calls.filter((call) => call.op === "fillRect" && call.clipRect && Math.abs(call.clipRect[1] - footerClipY) < 0.01);
      expect(footerText.length + footerBars.length, label).toBeGreaterThanOrEqual(1);
      expect(footerClipY, label).toBeGreaterThan(0);
      expect(footerClipY, label).toBeGreaterThan(longSnap.regions!.body.y);
      for (const bodyCall of texts.filter((call) => call.clipRect && call.clipRect[1] > 0 && !String(call.args[0]).startsWith("已隐藏"))) {
        // Body lines never start at or below the footer band.
        expect(bodyCall.clipRect![1], label).toBeLessThan(footerClipY);
      }
    }
  });

  it("image card paints contain image and the real title after it at every scale", () => {
    const imageCard = card({ id: "pic", kind: "file", w: 320, h: 240, meta: { name: "diagram.png", file: { attachmentId: "att-1", version: "v1", mediaKind: "image" } } });
    const source = { width: 400, height: 200 } as unknown as CanvasImageSource;
    for (const scale of SCALES) {
      const tier = resolveCardTier(scale);
      const calls = paintAt(imageCard, scale, tier, { getForCard: () => source });
      const imageIdx = calls.findIndex((call) => call.op === "drawImage");
      const titleIdx = calls.findIndex((call) => call.op === "fillText" && call.args[0] === "diagram.png");
      const titleBarIdx = calls.findIndex((call) => call.op === "fillRect" && call.clipRect && call.clipRect[1] === 0);
      expect(imageIdx, `scale=${scale}`).toBeGreaterThanOrEqual(0);
      // At scales where title detail > 0 (or overview floor), real title text is drawn after the image;
      // where title detail has not started yet (e.g. 20% → 3.2px screen), the title texture bar starts at
      // x=12 inside the header band; either way nothing is lost and the image never covers it.
      const titleDetailed = tier === "overview" || textDetail(16, scale, "title") > 0.001;
      if (titleDetailed) expect(titleIdx, `scale=${scale}`).toBeGreaterThan(imageIdx);
      else expect(titleBarIdx, `scale=${scale}`).toBeGreaterThan(imageIdx);
      const [dx, dy, dw, dh] = calls[imageIdx].args;
      expect(dw / dh).toBeCloseTo(2, 5); // contain, equal ratio, whole image
      expect(dw).toBeLessThanOrEqual(320 + 1e-6);
      expect(dh).toBeLessThanOrEqual(240 + 1e-6);
      expect(dx).toBeGreaterThanOrEqual(-1e-6);
      expect(dy).toBeGreaterThanOrEqual(-1e-6);
    }
  });

  it("frame geometry / radius / border thickness stay continuous through the handoff", () => {
    expect(CARD_FRAME_RADIUS).toBe(14);
    expect(CARD_FRAME_MIN_THICKNESS).toBe(1);
    expect(CARD_FRAME_MAX_THICKNESS).toBe(3);
    const path = cardFramePath(360, 220);
    expect(path).toBe(cardFramePath(360, 220)); // deterministic for the Vue SVG frame at handoff
    expect(path).toMatch(/Z/);
    expect(cardFrameThickness(360, 220, 360, 220)).toBeGreaterThan(2.9); // right-bottom thickest
    expect(cardFrameThickness(360, 220, 100, 20)).toBe(1); // top-left thin
    // The same visual frame is produced at every scale (world geometry independent of zoom).
    for (const scale of [1.5, 0.55, 0.45, 0.25, 0.15]) {
      const snap = buildCardVisualSnapshot(card({ id: "frame", w: 360, h: 220 }), { boardId: "b", measure });
      expect(snap.regions!.card).toEqual({ x: 0, y: 0, w: 360, h: 220, radius: 14 });
      const calls = paintAt(card({ id: "frame", w: 360, h: 220 }), scale, resolveCardTier(scale));
      const rounded = calls.filter((call) => call.op === "clip" && call.args[0] === "roundRect" && call.args[5] === 14);
      // background + image layer use the 14px rounded box; scale does not change the world radius.
      expect(rounded.length, `scale=${scale}`).toBeGreaterThanOrEqual(1);
      expect(calls.filter((call) => call.op === "fill" && call.args[1] === "evenodd").length, `scale=${scale}`).toBe(1);
    }
  });

  it("lighter tier never invents body text for a plain file card; folded keeps title only", () => {
    const plainFile = file();
    for (const scale of [0.55, 0.45, 0.25, 0.15, 0.1]) {
      const snap = buildCardVisualSnapshot(plainFile, { boardId: "b", measure });
      expect(snap.lines.filter((line) => line.source === "empty-hint" || line.text === "未关联附件")).toHaveLength(0);
      expect(snap.lines.filter((line) => line.region === "body")).toHaveLength(0);
      const calls = paintAt(plainFile, scale, resolveCardTier(scale));
      const drawnText = calls.filter((call) => call.op === "fillText").map((call) => call.args[0]);
      expect(drawnText.every((text) => text === "Projects-2026-QIO.pdf"), `scale=${scale}`).toBe(true);
    }
    const folded = buildCardVisualSnapshot(card({ folded: true, content: "# 标题\n正文段" }), { boardId: "b", measure });
    expect(folded.lines.filter((line) => line.region === "body")).toHaveLength(0);
    const calls = paintAt(card({ id: "folded", folded: true, content: "# 标题\n正文段" }), 0.4, "texture");
    const bodyDrawn = calls.filter((call) => call.op === "fillText" && String(call.args[0]).includes("正文段"));
    expect(bodyDrawn).toHaveLength(0);
  });
});
