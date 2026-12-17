/**
 * R3 targeted tests: explicit header / body / footer regions and layered, paired painter.
 * These pin the real regression from S: the card header title was positioned above
 * `bodyTop` while the painter clipped ALL lines at `bodyTop` (title cut out), and the
 * header vs markdown heading vs footer roles were indistinguishable (`role === 'title'`).
 */
import { describe, expect, it, vi } from "vitest";
import type { BoardCard } from "../../types";
import { buildCardVisualSnapshot, cardVisualVersion, snapshotKey, type CardVisualSnapshot } from "../cardVisualModel";
import { CardVisualCache } from "../visualCache";
import { paintLiteBoard, resolveVisualRegions } from "../cardPainter";
import { readRenderTokens, type RenderTokens } from "../renderTokens";
import { estimateTextWidth } from "../textTexture";

function card(patch: Partial<BoardCard> = {}): BoardCard {
  return {
    id: "c1", kind: "text", content: "正文段落。", meta: {}, x: 20, y: 30, w: 360, h: 220,
    checked: false, hidden: false, folded: false, bookmarked: false, deleted: false,
    createdAt: "2026-01-01T00:00:00Z", updatedAt: "2026-01-02T00:00:00Z", version: 1, ...patch,
  };
}
const measure = (text: string, fontSize: number) => Array.from(text).length * fontSize;
const tokens = readRenderTokens();
const viewportSize = { w: 1200, h: 800 };

interface Op { op: string; args: any[]; depth: number; clip?: { kind: string; rect?: number[] }; }
function recordingContext() {
  const ops: Op[] = [];
  let depth = 0;
  let pendingPath: { kind: string; rect?: number[] } | null = null;
  const stack: Array<{ kind: string; rect?: number[] } | null> = [];
  let clip: { kind: string; rect?: number[] } | undefined;
  let fillStyle = ""; let font = ""; let globalAlpha = 1; let textBaseline = "top";
  const ctx: any = {
    canvas: { width: 1200, height: 800 },
    get fillStyle() { return fillStyle; },
    set fillStyle(value) { fillStyle = value; ops.push({ op: "setFillStyle", args: [value], depth, clip }); },
    get font() { return font; },
    set font(value) { font = value; },
    get globalAlpha() { return globalAlpha; },
    set globalAlpha(value) { globalAlpha = value; ops.push({ op: "globalAlpha", args: [value], depth, clip }); },
    get textBaseline() { return textBaseline; },
    set textBaseline(value) { textBaseline = value; },
    save() { depth += 1; stack.push(clip ?? null); ops.push({ op: "save", args: [], depth }); },
    restore() { depth -= 1; if (depth < 0) throw new Error("restore without save"); clip = stack.pop() ?? undefined; ops.push({ op: "restore", args: [], depth }); },
    setTransform() {},
    clearRect() {},
    translate(x: number, y: number) { ops.push({ op: "translate", args: [x, y], depth, clip }); },
    beginPath() { pendingPath = { kind: "path" }; },
    closePath() {},
    rect(x: number, y: number, w: number, h: number) { pendingPath = { kind: "rect", rect: [x, y, w, h] }; },
    roundRect(x: number, y: number, w: number, h: number, radius?: number) { pendingPath = { kind: "roundRect", rect: [x, y, w, h, Number(radius) || 0] }; },
    moveTo() {},
    lineTo() {},
    arcTo() {},
    fill(pathOrRule?: unknown, rule?: unknown) {
      if (typeof pathOrRule === "string" || (typeof Path2D !== "undefined" && pathOrRule instanceof Path2D) || pathOrRule === undefined) {
        ops.push({ op: "fill", args: [typeof pathOrRule === "object" ? "Path2D" : (pathOrRule ?? "current"), rule ?? ""].map(String), depth, clip });
      } else { ops.push({ op: "fill", args: [String(rule ?? "nonzero")], depth, clip }); }
    },
    clip() { clip = pendingPath ?? { kind: "path" }; ops.push({ op: "clip", args: [clip.kind, ...(clip.rect ?? [])], depth, clip }); },
    fillRect(x: number, y: number, w: number, h: number) { ops.push({ op: "fillRect", args: [x, y, w, h], depth, clip }); },
    drawImage(source: any, ...rest: any[]) { ops.push({ op: "drawImage", args: ["img", ...rest], depth, clip }); },
    fillText(text: string, x: number, y: number, maxWidth?: number) { ops.push({ op: "fillText", args: [text, x, y, maxWidth], depth, clip }); },
    measureText: vi.fn((text: string) => ({ width: estimateTextWidth(text, 16) })),
  };
  return { ctx: ctx as CanvasRenderingContext2D, ops, depth: () => depth };
}

function paint(snapshotCard: BoardCard, extra: Record<string, unknown> = {}) {
  const rec = recordingContext();
  paintLiteBoard({
    context: rec.ctx, viewportSize, view: { scale: 0.4, x: 0, y: 0 }, dpr: 1, tokens,
    cards: [snapshotCard], lightweightIds: new Set([snapshotCard.id]), boardId: "b",
    measure: (text, fontSize) => measure(text, fontSize),
    ...extra,
  });
  return rec;
}

describe("R3: snapshot regions for file / text / markdown cards", () => {
  it("file card 360x220 keeps its real filename as a header line and adds no invented body or status", () => {
    const file = card({ kind: "file", content: "", x: 150, y: 160, w: 360, h: 220, meta: { name: "Projects-2026-QIO.pdf" } });
    const snap = buildCardVisualSnapshot(file, { boardId: "b", measure });
    expect(snap.title).toBe("Projects-2026-QIO.pdf");
    const header = snap.lines.filter((line) => line.region === "header");
    expect(header).toHaveLength(1);
    expect(header[0].text).toBe("Projects-2026-QIO.pdf");
    expect(header[0].source).toBe("file-name");
    expect(header[0].role).toBe("title");
    expect(header[0].colorToken).toBe("text-strong");
    expect(header[0].fontFamily).toBe("serif");
    // Header title sits above bodyTop and inside the real header band.
    expect(header[0].y).toBeGreaterThanOrEqual(0);
    expect(header[0].y + header[0].height).toBeLessThanOrEqual(snap.bodyTop! + 0.01);
    expect(snap.lines.filter((line) => line.region === "body")).toHaveLength(0);
    expect(snap.lines.filter((line) => line.region === "footer")).toHaveLength(0);
    // No fabricated note / "未关联附件" / kind label for an unlinked, content-less file card.
    const allText = snap.lines.map((line) => line.text ?? "").join("|");
    expect(allText).not.toMatch(/未关联|待补充|文件 ·|Projects-2026-QIO\.pdf ·/);
    expect(snap.footer).toBeNull();
    expect(snap.image).toBeNull();
    // Explicit region boxes: header / body / footer do not overlap.
    const r = snap.regions!;
    expect(r.header.bottom).toBeLessThanOrEqual(r.body.y + 0.01);
    expect(r.body.bottom).toBeLessThanOrEqual(r.footer.y + 0.01);
    expect(r.card.radius).toBe(14);
  });

  it("distinguishes header title, markdown h1/h2 in body, filename and footer status by region+source", () => {
    const md = card({
      kind: "reply", h: 900,
      content: ["# 关键标题", "", "## 第二小节", "", "正文段落内容。", "", "> 引用一句", "", "```ts", "const answer = 42;", "```"].join("\n"),
    });
    const snap = buildCardVisualSnapshot(md, { boardId: "b", measure });
    const h1 = snap.lines.find((line) => line.text === "关键标题")!;
    const h2 = snap.lines.find((line) => line.text === "第二小节")!;
    // Markdown headings use the title voice (serif / title role) but are BODY content.
    expect(h1.role).toBe("title");
    expect(h1.region).toBe("body");
    expect(h1.source).toBe("heading");
    expect(h1.headingLevel).toBe(1);
    expect(h2.region).toBe("body");
    expect(h2.headingLevel).toBe(2);
    expect(h1.y).toBeGreaterThanOrEqual(snap.bodyTop!);
    // A reply card has no fabricated header title when not folded.
    expect(snap.lines.filter((line) => line.region === "header")).toHaveLength(0);
    // body headings are NOT the card header: role alone can never classify them as header.
    expect(snap.lines.filter((line) => line.role === "title" && line.region === "header")).toHaveLength(0);
    // Quote / code keep their structure tokens inside the body region.
    const quote = snap.lines.find((line) => line.role === "quote")!;
    expect(quote.region).toBe("body");
    expect(quote.accentToken).toBe("border-strong");
    const code = snap.lines.find((line) => line.role === "code")!;
    expect(code.region).toBe("body");
    expect(code.backgroundToken).toBe("bg-inset");
    expect(code.fontFamily).toBe("mono");
  });

  it("folded text card shows only its title in the header region; normal untitled text card has no header", () => {
    const folded = buildCardVisualSnapshot(card({ folded: true, content: "# 折起标题\n正文段" }), { boardId: "b", measure });
    // Folded: header title only (+ the real folded status line in the footer); no body content.
    const foldedHeader = folded.lines.filter((line) => line.region === "header");
    expect(foldedHeader).toHaveLength(1);
    expect(foldedHeader[0].source).toBe("card-title");
    expect(foldedHeader[0].text).toBe("折起标题");
    expect(folded.lines.filter((line) => line.region === "body")).toHaveLength(0);
    expect(folded.lines.filter((line) => line.region === "footer").map((line) => line.text)).toEqual(["已折叠：只改变显示"]);
    expect(folded.regions!.body.h).toBeGreaterThan(0);
    // Normal (non-folded) text card: the Vue card shows no separate title unless it has a heading;
    // the markdown heading itself is body content. The lite layer mirrors that structure.
    const normal = buildCardVisualSnapshot(card({ content: "# 正文标题\n\n正文段落" }), { boardId: "b", measure });
    expect(normal.lines.filter((line) => line.region === "header")).toHaveLength(0);
    const heading = normal.lines.find((line) => line.source === "heading")!;
    expect(heading.text).toBe("正文标题");
    expect(heading.region).toBe("body");
  });

  it("footer status comes only from real facts (hidden / folded / bookmarked); no fake kind or date", () => {
    const plain = buildCardVisualSnapshot(card(), { boardId: "b", measure });
    expect(plain.lines.filter((line) => line.region === "footer")).toHaveLength(0);
    expect(plain.footer).toBeNull();
    const hidden = buildCardVisualSnapshot(card({ hidden: true }), { boardId: "b", measure });
    expect(hidden.footer?.text).toBe("已隐藏：退出讨论范围");
    expect(hidden.footer?.region).toBe("footer");
    expect(hidden.footer?.source).toBe("footer-status");
    expect(hidden.footer?.colorToken).toBe("text-muted");
    expect(hidden.lines.filter((line) => line.region === "footer")).toHaveLength(1);
    const both = buildCardVisualSnapshot(card({ folded: true, hidden: true, bookmarked: true, content: "# 标题\n正文" }), { boardId: "b", measure });
    expect(both.footer?.text).toContain("已隐藏");
    expect(both.footer?.text).toContain("已折叠");
    expect(both.footer?.text).toContain("书签");
    // No fabricated kind label or update date in the footer (live Vue footer shows status only).
    expect(plain.lines.map((line) => line.text ?? "").join("")).not.toMatch(/文字卡|QIO 结果|2026-01-02/);
  });
});

describe("R3: layered painter order, clipping and save/restore pairing", () => {
  it("header title is painted inside the header clip and never inside the body clip (S regression)", () => {
    const file = card({ id: "filecard", kind: "file", content: "", w: 360, h: 220, meta: { name: "Projects-2026-QIO.pdf" } });
    const { ops, depth } = paint(file);
    expect(depth()).toBe(0); // every save paired by a restore (ctx.save at board level balanced too)
    const title = ops.find((op) => op.op === "fillText" && op.args[0] === "Projects-2026-QIO.pdf");
    expect(title).toBeDefined();
    // Title is painted while a clip is active whose rect covers the header band (y=0..headerBottom).
    expect(title!.clip?.kind).toBe("rect");
    const [rx, ry, rw, rh] = title!.clip!.rect!;
    expect(rx).toBe(0);
    expect(ry).toBe(0);
    expect(rh).toBeGreaterThanOrEqual(16 * 1.35); // full title line is inside the header clip
    expect(title!.args[2]).toBeGreaterThanOrEqual(0);
    expect(title!.args[2]).toBeLessThan(rh);
    // The body clip (if any) starts below the header; title is never drawn inside it.
    const bodyClips = ops.filter((op) => op.op === "clip" && op.clip?.kind === "rect" && op.clip.rect![1] > 0);
    expect(title!.clip!.rect![1]).toBe(0);
    for (const clip of bodyClips) expect(title!.clip).not.toBe(clip.clip);
  });

  it("paint order: background → image → header → body(clip) → footer → frame; each clip save/restore paired", () => {
    const src = card({ id: "imgcard", kind: "file", w: 360, h: 300, content: "", meta: { name: "diagram.png", file: { attachmentId: "att-1", version: "v1", mediaKind: "image" }, note: "" } });
    // Build an explicit snapshot with header + body + footer to test all layers in one call.
    const built = buildCardVisualSnapshot(src, { boardId: "b", measure });
    const custom: CardVisualSnapshot = {
      ...built,
      lines: [
        ...built.lines,
        { x: 12, y: built.bodyTop! + 10, width: 120, height: 18, role: "paragraph", region: "body", source: "paragraph", colorToken: "text-primary", text: "正文第一行", fontSize: 14.5, fontFamily: "sans", fontWeight: 400 },
      ],
      footer: { x: 12, y: built.height - 24, width: 160, height: 12, role: "meta", region: "footer", source: "footer-status", colorToken: "text-muted", text: "已隐藏：退出讨论范围", fontSize: 11.5, fontFamily: "sans", fontWeight: 400 },
    };
    const image = { width: 400, height: 200 } as unknown as CanvasImageSource;
    const rec = recordingContext();
    // paintLiteBoard needs a real card; the snapshot comes from the cache. Seed a cache entry by using
    // the same poem-free route: paint once to fill the cache, then call drawCard through paintLiteBoard.
    // Simpler: snapshot built by buildCardVisualSnapshot already has header/body/footer for hidden+bookmarked.
    const hiddenCard = { ...src, hidden: true, meta: { ...src.meta, note: "" }, content: "" };
    const snap = buildCardVisualSnapshot(hiddenCard, { boardId: "b", measure });
    expect(snap.lines.some((line) => line.region === "header")).toBe(true);
    expect(snap.lines.some((line) => line.region === "footer")).toBe(true);
    void custom; void image; void rec;
    // Paint a card that has header + image + footer, then inspect the recorded canvas ops.
    const rec2 = recordingContext();
    paintLiteBoard({
      context: rec2.ctx, viewportSize, view: { scale: 0.4, x: 0, y: 0 }, dpr: 1, tokens,
      cards: [hiddenCard], lightweightIds: new Set(["imgcard"]), boardId: "b",
      measure: (text, fontSize) => measure(text, fontSize), images: { getForCard: () => image },
    });
    expect(rec2.depth()).toBe(0);
    const ops = rec2.ops;
    const idx = (predicate: (op: Op) => boolean) => ops.findIndex(predicate);
    const bgFill = idx((op) => op.op === "fill" && op.args[1] !== "evenodd");
    const imageOp = idx((op) => op.op === "drawImage");
    const titleOp = idx((op) => op.op === "fillText" && op.args[0] === "diagram.png");
    const footerOp = idx((op) => op.op === "fillText" && String(op.args[0]).startsWith("已隐藏"));
    const frameOp = ops.map((op) => op.op === "fill" && op.args[1] === "evenodd").lastIndexOf(true);
    expect(bgFill).toBeGreaterThanOrEqual(0);
    expect(imageOp).toBeGreaterThan(bgFill);
    expect(titleOp).toBeGreaterThan(imageOp); // image must never cover the title
    expect(footerOp).toBeGreaterThan(titleOp);
    expect(frameOp).toBeGreaterThan(footerOp); // frame is the final layer
    // Image is drawn contain + centred: 400x200 into 360x300 → scale .9 → 360x180 at y=60.
    const [, dx, dy, dw, dh] = ops[imageOp].args;
    expect(dx).toBeCloseTo(0, 5);
    expect(dy).toBeCloseTo(60, 5);
    expect(dw / dh).toBeCloseTo(2, 5);
    // Header clip is a header band at y=0; footer clip starts near the bottom; body clip sits between.
    const titleClip = ops[titleOp].clip!.rect!;
    expect(titleClip[1]).toBe(0);
    const footerClip = ops[footerOp].clip!.rect!;
    expect(footerClip[1]).toBeGreaterThan(titleClip[1]);
    // Every rect-clip open inside drawCard is paired with a matching restore.
    let balance = 0;
    for (const op of ops) { if (op.op === "save") balance += 1; else if (op.op === "restore") balance -= 1; expect(balance).toBeGreaterThanOrEqual(0); }
    expect(balance).toBe(0);
  });

  it("body clips to its own region only: header stays visible and body cannot paint into the footer", () => {
    const c = card({ id: "md", kind: "reply", h: 420, content: ["# 大标题", "", "正文段落。".repeat(20), "", "## 二级", "", "更多正文。"].join("\n") });
    const snap = buildCardVisualSnapshot(c, { boardId: "b", measure });
    const { ops, depth } = paint(c);
    expect(depth()).toBe(0);
    const heading = ops.filter((op) => op.op === "fillText" && ["大标题", "二级"].some((t) => String(op.args[0]).startsWith(t)));
    // Markdown headings are body content: painted inside the body clip, never the header clip.
    expect(heading.length).toBeGreaterThan(0);
    const bodyClip = snap.regions!.body;
    for (const op of heading) {
      const rect = op.clip!.rect!;
      expect(rect[1]).toBeCloseTo(bodyClip.y, 3);
      expect(op.args[2]).toBeGreaterThanOrEqual(rect[1]);
      expect(op.args[2]).toBeLessThan(rect[1] + rect[3]);
    }
    const paragraph = ops.find((op) => op.op === "fillText" && String(op.args[0]).startsWith("正文段落"));
    expect(paragraph!.clip!.rect![1]).toBeCloseTo(bodyClip.y, 3);
    // No body line is drawn inside the footer band or below the body clip.
    for (const op of ops.filter((item) => item.op === "fillText" && item.clip?.rect && item.clip.rect[1] >= bodyClip.y)) {
      expect(op.args[2]).toBeLessThan(bodyClip.bottom);
    }
  });

  it("legacy hand-written snapshots without region fields still paint header above bodyTop", () => {
    const legacy: CardVisualSnapshot = {
      boardId: "b", cardId: "c1", version: 1, width: 320, height: 220, bodyTop: 42, radius: 14, title: "旧标题",
      lines: [
        { x: 12, y: 12, width: 120, height: 16, role: "title", colorToken: "text-strong", text: "旧标题" },
        { x: 12, y: 50, width: 200, height: 12, role: "paragraph", colorToken: "text-primary", text: "正文第一行" },
      ],
    };
    expect(resolveVisualRegions(legacy).header.bottom).toBe(42);
    // Painter resolves legacy lines by geometry: title y=12 (< bodyTop) → header; body line → body.
    // Seed the cache by painting once with a matching key.
    const realCard = card({ id: "c1" });
    const cache2 = new CardVisualCache(4);
    cache2.set(snapshotKey("b", "c1", cardVisualVersion(realCard), realCard.w, realCard.h), legacy);
    const rec2 = recordingContext();
    paintLiteBoard({ context: rec2.ctx, viewportSize, view: { scale: 0.4, x: 0, y: 0 }, dpr: 1, tokens, cards: [realCard], lightweightIds: new Set(["c1"]), boardId: "b", cache: cache2 });
    const title = rec2.ops.find((op) => op.op === "fillText" && op.args[0] === "旧标题");
    const body = rec2.ops.find((op) => op.op === "fillText" && op.args[0] === "正文第一行");
    expect(title).toBeDefined();
    expect(title!.clip!.rect![1]).toBe(0);
    expect(body!.clip!.rect![1]).toBe(42);
    expect(rec2.depth()).toBe(0);
  });

  it("keeps 14px radius, reply link frame, accent selection, hover border and hidden transparency", () => {
    const reply = card({ id: "r1", kind: "reply", content: "# 结果标题\n正文" });
    const selectedRec = paint(reply, { selectedIds: new Set(["r1"]) });
    const frameFills = selectedRec.ops.filter((op) => op.op === "fill" && op.args[1] === "evenodd");
    expect(frameFills.length).toBe(1);
    // Accent border fill: the fillStyle set immediately before the evenodd fill is the accent token.
    const frameIndex = selectedRec.ops.findIndex((op) => op.op === "fill" && op.args[1] === "evenodd");
    const style = [...selectedRec.ops.slice(0, frameIndex)].reverse().find((op) => op.op === "setFillStyle")!.args[0];
    expect(style).toBe(tokens.accent);
    // Rounded background: roundRect with radius 14 on the card box.
    const round = selectedRec.ops.find((op) => op.op === "clip" && op.clip?.kind === "roundRect");
    expect(round!.clip!.rect![4]).toBe(14);
    expect(round!.clip!.rect![2]).toBe(reply.w);
    expect(round!.clip!.rect![3]).toBe(reply.h);
    // Unselected reply uses the reply (link) border token; hidden applies <1 frame alpha then restores to 1.
    const plain = paint(reply);
    const plainIdx = plain.ops.findIndex((op) => op.op === "fill" && op.args[1] === "evenodd");
    const plainStyle = [...plain.ops.slice(0, plainIdx)].reverse().find((op) => op.op === "setFillStyle")!.args[0];
    expect(plainStyle).toBe(tokens.link);
    const hiddenRec = paint({ ...card({ id: "r1", kind: "reply", content: "正文" }), hidden: true });
    const alphas = hiddenRec.ops.filter((op) => op.op === "globalAlpha").map((op) => op.args[0]);
    expect(alphas.some((a) => a === 0.55)).toBe(true);
    // After the hidden frame, alpha is restored for the next card / next frame (no leakage).
    expect(hiddenRec.ops.filter((op) => op.op === "globalAlpha").pop()!.args[0]).toBe(1);
  });
});
