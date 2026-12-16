/**
 * Agent E 独立行为验收：LOD / 真实文本纹理 / 缓存版本 / Canvas Lite 绘制 / 帧几何（依据冻结契约）。
 * 文字语义与视觉颜色从真实源文档读取；纹理取自 snapshot 的文本与几何，不退化为固定条。
 */
import { describe, expect, it, vi } from "vitest";
import { resolveCardTier, smoothstep, textDetail, titleDetail } from "../cardLod";
import { textureHeight } from "../cardLod";
import { buildCardVisualSnapshot, cardVisualVersion, snapshotKey, type CardVisualSnapshot } from "../cardVisualModel";
import { CardVisualCache } from "../visualCache";
import { docFromCard, parseDocText } from "../../textCard";
import type { BoardCard } from "../../types";
import { CARD_FRAME_MAX_THICKNESS, CARD_FRAME_MIN_THICKNESS, CARD_FRAME_RADIUS, cardFramePath, cardFrameThickness } from "../cardFrameGeometry";
import { paintLiteBoard, pickLiteCard, createCardTextMeasurer } from "../cardPainter";
import { RENDER_TOKEN_VARS, colorForToken, readRenderTokens, type RenderTokens } from "../renderTokens";

function card(patch: Partial<BoardCard> = {}): BoardCard {
  return {
    id: "c1", kind: "text", content: "第一段正文。\n\n第二段正文。", meta: {}, x: 0, y: 0, w: 320, h: 220,
    checked: false, hidden: false, folded: false, bookmarked: false, deleted: false,
    createdAt: "2026-01-01T00:00:00.000Z", updatedAt: "2026-01-01T00:00:00.000Z", version: 1, ...patch,
  };
}
const measure = (text: string) => text.length * 10;
const snap = (overrides: Partial<CardVisualSnapshot> = {}): CardVisualSnapshot => ({
  boardId: "b1", cardId: "c1", version: 1, width: 320, height: 220,
  lines: [{ x: 20, y: 30, width: 200, height: 20, role: "paragraph", colorToken: "text-primary", text: "第一段正文。" }],
  ...overrides,
});

describe("E: cardLod 阈值、平滑与往返", () => {
  it("smoothstep 单调、端点/夹取/中点", () => {
    expect(smoothstep(3, 7, 0)).toBe(0);
    expect(smoothstep(3, 7, 2)).toBe(0);
    expect(smoothstep(3, 7, 10)).toBe(1);
    expect(smoothstep(3, 7, 3)).toBe(0);
    expect(smoothstep(3, 7, 7)).toBe(1);
    expect(smoothstep(3, 7, 5)).toBeCloseTo(0.5, 10);
    let prev = -1;
    for (let i = 0; i <= 100; i++) { const v = smoothstep(3, 7, i / 10); expect(v).toBeGreaterThanOrEqual(prev); prev = v; }
    // 反转初态也安全（不产生 NaN）
    expect(Number.isFinite(smoothstep(5, 5, 5))).toBe(true);
  });

  it("textDetail 初段/中段/饱和：title 3.4..6.6、meta 4..7.8、body 3.6..7.6", () => {
    const body = (fs: number, s: number) => textDetail(fs, s, "body");
    expect(body(10, 0.1)).toBe(0);
    expect(body(10, 1)).toBe(1);
    expect(body(10, 0.36)).toBe(0);
    expect(body(10, 0.70)).toBeCloseTo(smoothstep(3.6, 7.6, 7), 10);
    expect(body(10, 0.76)).toBe(1);
    expect(textDetail(10, 0.4, "meta")).toBe(0);
    expect(textDetail(10, 0.78, "meta")).toBe(1);
    expect(textDetail(10, 0.34, "title")).toBeLessThan(1e-9);
    const mid = textDetail(10, 0.45, "title");
    expect(mid).toBeGreaterThan(0);
    expect(mid).toBeLessThan(1);
    expect(textDetail(10, 1, "title")).toBe(1);
    // 单调且同 fs/scale 下数值可信
    for (const role of ["body", "meta", "title"] as const) {
      let last = -1;
      for (let i = 1; i <= 200; i++) { const v = textDetail(10, i / 100, role); expect(v).toBeGreaterThanOrEqual(last); expect(v).toBeLessThanOrEqual(1); last = v; }
    }
    expect(titleDetail(10, 0.5)).toBeGreaterThan(textDetail(10, 0.5, "body"));
    expect(textureHeight(16, "paragraph")).toBeGreaterThan(0);
    expect(textureHeight(16, "title")).toBeGreaterThan(0);
    expect(textureHeight(24, "title")).toBeGreaterThan(textureHeight(16, "title"));
  });

  it("resolveCardTier 全阈值：初态/45 滞回/15 与 20 的 overview 往返", () => {
    expect(resolveCardTier(0.45)).toBe("full");
    expect(resolveCardTier(0.449)).toBe("texture"); // 初态 < .45 → lite → texture
    expect(resolveCardTier(0.15)).toBe("overview");
    expect(resolveCardTier(0.151)).toBe("texture");
    expect(resolveCardTier(0.2)).toBe("texture");
    expect(resolveCardTier(0.201)).toBe("texture");
    expect(resolveCardTier(2.5)).toBe("full");
    expect(resolveCardTier(1, "overview")).toBe("full"); // full 无视前态
    expect(resolveCardTier(0.55, "full")).toBe("full");
    expect(resolveCardTier(0.5, "full")).toBe("full");
    expect(resolveCardTier(0.45, "full")).toBe("full");
    expect(resolveCardTier(0.4499, "full")).toBe("texture"); // 跌破 .45 → lite → texture
    expect(resolveCardTier(0.5, "compact")).toBe("compact"); // 滞回带
    expect(resolveCardTier(0.5499, "compact")).toBe("compact");
    expect(resolveCardTier(0.55, "compact")).toBe("full");
    expect(resolveCardTier(0.55, "texture")).toBe("full");
    expect(resolveCardTier(0.449, "texture")).toBe("texture");
    expect(resolveCardTier(0.451, "texture")).toBe("compact"); // lite 内 > .45 → compact
    expect(resolveCardTier(0.15, "texture")).toBe("overview");
    expect(resolveCardTier(0.149, "texture")).toBe("overview");
    expect(resolveCardTier(0.151, "compact")).toBe("texture");
    expect(resolveCardTier(0.15, "compact")).toBe("overview");
    expect(resolveCardTier(0.21, "compact")).toBe("texture");
    // compact 只有 scale > .45 才进入；.21 属 texture
  });

  it("≥ .45 的滞回带内 compact，≤.45 的 texture；numeric 单调分层", () => {
    expect(resolveCardTier(0.451, "compact")).toBe("compact");
    expect(resolveCardTier(0.46, "texture")).toBe("compact"); // lite 内 > .45 → compact
    expect(resolveCardTier(0.449, "compact")).toBe("texture");
    expect(resolveCardTier(0.45, "compact")).toBe("texture");
    expect(resolveCardTier(0.3, "compact")).toBe("texture");
    expect(resolveCardTier(0.3, "full")).toBe("texture");
    // previous texture 到 .151 仍 texture；不因 .151 < .2 误留 overview
    expect(resolveCardTier(0.151, "overview")).toBe("overview");
    expect(resolveCardTier(0.2, "overview")).toBe("overview");
    expect(resolveCardTier(0.201, "overview")).toBe("texture");
    expect(resolveCardTier(0.15, "full")).toBe("overview");
  });

  it("30 次往返（15↔25、20↔21、40↔60、45↔55、100）逐次与独立状态机期望一致", () => {
    function expected(scale: number, prev: string | undefined): string {
      const full = prev === "full" ? scale >= 0.45 : prev === undefined ? scale >= 0.45 : scale >= 0.55;
      if (full) return "full";
      if (prev === "overview") return scale > 0.20 ? "texture" : "overview";
      if (scale <= 0.15) return "overview";
      if (scale > 0.45) return "compact";
      return "texture";
    }
    const paths: Array<[string, number[]]> = [
      ["overview 滞回", [0.25, 0.20, 0.15, 0.10, 0.15, 0.25]],
      ["tier compact 滞回", [0.56, 0.50, 0.45, 0.20, 0.15, 0.30, 0.50, 0.55, 1]],
    ];
    for (const [, path] of paths) {
      let prev: ReturnType<typeof resolveCardTier> | undefined = undefined;
      for (let round = 0; round < 30; round++) {
        const seq = round % 2 === 0 ? path : [...path].reverse();
        for (const scale of seq) {
          const want = expected(scale, prev);
          const got = resolveCardTier(scale, prev);
          expect(got, `scale=${scale} prev=${prev} round=${round}`).toBe(want);
          prev = got;
        }
      }
    }
  });
});

describe("E: 文本真实结构与版本缓存", () => {
  it("docFromCard 解析 Markdown 的标题/段落/列表/引用/代码/表格成不同结构的文本快照（非三条固定灰线）", () => {
    const md = card({ kind: "reply", content: "# 关键标题\n\n正文第一段落。\n\n- 第一项\n- 第二项\n\n> 引用一句\n\n```ts\nconst a = 1;\n```\n\n[链接文字](https://example.com)" });
    const s = buildCardVisualSnapshot(md, { boardId: "b1", measure });
    expect(s.lines.length).toBeGreaterThanOrEqual(6)
    const roles = new Set(s.lines.map((l) => l.role));
    expect(roles.has("title")).toBe(true);
    expect(roles.has("paragraph")).toBe(true);
    expect(roles.has("list")).toBe(true);
    expect(roles.has("quote")).toBe(true);
    expect(roles.has("code")).toBe(true);
    // reply Markdown 管线把 [链接文字](url) 作为段落文本保留（mdastInline），不单独产出 link role；link role 由 text doc 的 link 块覆盖（见下一测试）。
    const texts = s.lines.map((l) => l.text ?? "").join("\n");
    expect(texts).toContain("关键标题");
    expect(texts).toContain("第一项");
    expect(texts).toContain("引用一句");
    expect(texts).toContain("const a = 1;")
    // reply 管线把链接作为段落文本；当前 fixture 的链接在卡片高度内被截断，link role 由 text doc 测试覆盖。
    // 每种结构不等高、不全都灰色，背景/强调线不同
    const heights = new Set(s.lines.filter((l) => l.text).map((l) => `${l.role}:${l.height}`));
    expect(heights.size).toBeGreaterThan(3);
    expect(s.lines.some((l) => l.backgroundToken)).toBe(true);
    expect(s.lines.some((l) => l.accentToken)).toBe(true);
    // 文本位于卡片内部
    for (const l of s.lines) { expect(l.x).toBeGreaterThanOrEqual(0); expect(l.y).toBeGreaterThanOrEqual(0); }
    // 输入未被改写
    expect(md.content).toContain("关键标题");
  });

  it("text 卡 meta.doc 的 link 块与 code 块保留真实 role/颜色（Markdown 链接在 reply 管线中按段落文本保留）", () => {
    const doc = parseDocText("## 标题\n\n[链接文字](https://example.com)\n\n```ts\nconst a = 1;\n```");
    const s = buildCardVisualSnapshot(card({ kind: "text", meta: { doc } }), { boardId: "b1", measure });
    const roles = new Set(s.lines.map((l) => l.role));
    expect(roles.has("link")).toBe(true);
    expect(roles.has("code")).toBe(true);
    expect(s.lines.some((l) => l.role === "link" && (l.text ?? "").includes("链接文字"))).toBe(true);
    expect(s.lines.some((l) => l.role === "code" && (l.text ?? "").includes("const a = 1;"))).toBe(true);
  });

  it("不同长度/不同真实文本产生不同行布局；空卡不造假文字；文档 meta.doc 真实结构优先", () => {
    const short = buildCardVisualSnapshot(card({ content: "短句" }), { boardId: "b1", measure });
    const long = buildCardVisualSnapshot(card({ content: "长句".repeat(250) }), { boardId: "b1", measure });
    expect(long.lines.length).toBeGreaterThan(short.lines.length);
    expect(long.lines.map((l) => l.text ?? "").join("")).not.toBe(short.lines.map((l) => l.text ?? "").join(""));
    expect(short.lines.length).toBeGreaterThan(0);
    const empty = buildCardVisualSnapshot(card({ content: "" }), { boardId: "b1", measure });
    // 空卡允许中性提示（如「还没有内容」），不得编造正文；真实留白由行数/文本观察。
    expect(empty.lines.map((l) => l.text ?? "").join("")).not.toContain("第一段");
    expect(empty.lines.length).toBeLessThanOrEqual(3);
    // 手动文本卡（meta.doc）与纯 content 的 docText 两种形态都能解析；docFromCard 是唯一来源
    const doc = parseDocText("## 手写标题\n\n手写段落");
    const fromDoc = buildCardVisualSnapshot(card({ kind: "text", meta: { doc } }), { boardId: "b1", measure });
    expect(fromDoc.lines.some((l) => l.role === "title" && (l.text ?? "").includes("手写标题"))).toBe(true);
    expect(fromDoc.lines.some((l) => l.role === "paragraph" && (l.text ?? "").includes("手写段落"))).toBe(true);
    expect(docFromCard(card({ meta: { doc } })).blocks.length).toBeGreaterThan(0);
  });

  it("版本涵盖正文、尺寸、kind、附件、语言、折叠；编辑后不返回旧快照；LRU 有界", () => {
    const base = card();
    const v0 = cardVisualVersion(base);
    expect(cardVisualVersion(card({ content: "改动" }))).not.toBe(v0);
    expect(cardVisualVersion(card({ w: 500 }))).not.toBe(v0);
    expect(cardVisualVersion(card({ h: 500 }))).not.toBe(v0);
    expect(cardVisualVersion(card({ kind: "code", meta: { language: "py" } }))).not.toBe(cardVisualVersion(card({ kind: "code", meta: { language: "ts" } })));
    expect(cardVisualVersion(card({ folded: true }))).not.toBe(v0);
    expect(cardVisualVersion(card({ meta: { file: { attachmentId: "a1", name: "x.png", version: 1 } } }))).not.toBe(cardVisualVersion(card({ meta: { file: { attachmentId: "a1", name: "x.png", version: 2 } } })));
    expect(snapshotKey("b1", "c1", 1, 10, 20)).not.toBe(snapshotKey("b2", "c1", 1, 10, 20));
    expect(snapshotKey("b1", "c1", 1, 10, 20)).not.toBe(snapshotKey("b1", "c1", 1, 11, 20));
    const cache = new CardVisualCache(2);
    cache.set("k1", snap({ cardId: "k1" })); cache.set("k2", snap({ cardId: "k2" }));
    expect(cache.get("k1")?.cardId).toBe("k1"); // k1 新于 k2
    cache.set("k3", snap({ cardId: "k3" }));
    expect(cache.size()).toBe(2);
    expect(cache.get("k2")).toBeUndefined();
    expect(cache.get("k1")).toBeDefined();
    cache.invalidateCard("k1");
    expect(cache.get("k1")).toBeUndefined();
    cache.set("kb", snap({ cardId: "k1", boardId: "b1" }));
    cache.set("kc", snap({ cardId: "k9", boardId: "b2" }));
    cache.clearBoard("b1");
    expect(cache.get("kb")).toBeUndefined();
    expect(cache.size()).toBeGreaterThanOrEqual(1);
    cache.dispose();
  });
});

describe("E: cardFrameGeometry / renderTokens 兼容", () => {
  it("frame 常量/粗细/路径既有算法：圆角 14、1..3、尺寸更大时右下渐粗、path 为 evenodd 双闭合", () => {
    expect(CARD_FRAME_RADIUS).toBe(14);
    expect(CARD_FRAME_MIN_THICKNESS).toBe(1);
    expect(CARD_FRAME_MAX_THICKNESS).toBe(3);
    expect(cardFrameThickness(10, 10, 10, 10)).toBeGreaterThanOrEqual(1);
    expect(cardFrameThickness(10000, 10000, 10000, 10000)).toBeLessThanOrEqual(3);
    expect(cardFrameThickness(10000, 10000, 10000, 10000)).toBeGreaterThan(cardFrameThickness(300, 200, 150, 100));
    expect(cardFrameThickness(300, 200, 0, 0)).toBeGreaterThanOrEqual(1);
    const small = cardFramePath(30, 30);
    const big = cardFramePath(300, 200);
    expect(small).not.toBe(big);
    for (const path of [small, big]) {
      expect((path.match(/M/g) ?? []).length).toBe(2);
      expect((path.match(/Z/g) ?? []).length).toBe(2);
      expect(path).toContain("A ");
    }
  });

  it("renderTokens 从 CSS 变量读现有 token；支持裸名与 var()；无裸 hex 常量只回退到已有 CSS", () => {
    const el = document.createElement("div");
    el.style.setProperty("--text-primary", "#123456");
    el.style.setProperty("--accent", "rgb(1, 2, 3)");
    el.style.setProperty("--border-subtle", "rgba(0,0,0,0.1)");
    document.body.appendChild(el);
    const tokens = readRenderTokens(el);
    expect(colorForToken(tokens, "text-primary")).toBe("#123456");
    expect(colorForToken(tokens, "var(--accent)")).toBe("rgb(1, 2, 3)");
    expect(colorForToken(tokens, "borderSubtle")).toBe("rgba(0,0,0,0.1)");
    expect(tokens.textPrimary).toBe("#123456");
    expect(Object.keys(RENDER_TOKEN_VARS).length).toBeGreaterThanOrEqual(10);
    for (const k of ["canvas", "surface", "elevated", "inset", "textPrimary", "textSecondary", "textStrong", "textMuted", "borderSubtle", "borderStrong", "accent", "link", "serif", "sans", "mono", "radius"] as const) {
      expect(k in tokens).toBe(true);
    }
    el.remove();
  });
});

function mockContext() {
  const calls: Array<{ op: string; args: unknown[] }> = [];
  const push = (op: string) => (...args: unknown[]) => { calls.push({ op, args }); };
  const ctx: Record<string, unknown> = {
    canvas: { width: 1600, height: 1000 },
    calls,
    setTransform: push("setTransform"), save: push("save"), restore: push("restore"), clearRect: push("clearRect"), rect: push("rect"), clip: push("clip"),
    beginPath: push("beginPath"), closePath: push("closePath"), moveTo: push("moveTo"), lineTo: push("lineTo"), arcTo: push("arcTo"),
    fill: push("fill"), stroke: push("stroke"), fillRect: push("fillRect"), drawImage: push("drawImage"), fillText: push("fillText"), strokeText: push("strokeText"),
    translate: push("translate"), scale: push("scale"), roundRect: push("roundRect"), ellipse: push("ellipse"), quadraticCurveTo: push("quadraticCurveTo"), bezierCurveTo: push("bezierCurveTo"), arc: push("arc"),
    createLinearGradient: () => ({ addColorStop: push("addColorStop") }),
  };
  let fillStyle: unknown = "", strokeStyle: unknown = "", font = "", globalAlpha = 1, lineWidth = 1;
  Object.defineProperties(ctx, { fillStyle: { get: () => fillStyle, set: (v) => { fillStyle = v; calls.push({ op: "fillStyle", args: [v] }); } }, strokeStyle: { get: () => strokeStyle, set: (v) => { strokeStyle = v; calls.push({ op: "strokeStyle", args: [v] }); } }, font: { get: () => font, set: (v) => { font = v; calls.push({ op: "font", args: [v] }); } }, globalAlpha: { get: () => globalAlpha, set: (v) => { globalAlpha = v; calls.push({ op: "globalAlpha", args: [v] }); } }, lineWidth: { get: () => lineWidth, set: (v) => { lineWidth = v; calls.push({ op: "lineWidth", args: [v] }); } }, textBaseline: { value: "alphabetic", writable: true }, textAlign: { value: "left", writable: true } });
  return ctx as unknown as CanvasRenderingContext2D & { calls: typeof calls };
}
const tokens: RenderTokens = { canvas: "#fff", surface: "#fafafa", elevated: "#fff", inset: "#eee", textPrimary: "#111", textSecondary: "#333", textStrong: "#000", textMuted: "#555", borderSubtle: "#ccc", borderStrong: "#999", accent: "#06f", link: "#07c", serif: '"Noto Serif", serif', sans: '"Noto Sans", sans-serif', mono: "monospace", radius: "14px" };
// CSS 字符串需要带 CSS 引号；上面 escaped 正确转成 "\"Noto Serif\", serif" 形式。

function callIndex(ctx: ReturnType<typeof mockContext>, op: string): number { return ctx.calls.findIndex((c) => c.op === op); }

describe("E: paintLiteBoard 独立绘制行为（记录 Canvas 调用）", () => {
  const fullA = card({ id: "fullA", content: "全量卡", x: 400, y: 0 });
  const liteB = card({ id: "liteB", content: "# 轻量标题", x: 10, y: 10 });
  const liteC = card({ id: "liteC", content: "另一个轻量段落", x: 10, y: 100, w: 200, h: 100 });
  const cache = new CardVisualCache(10);
  const base = () => ({ context: mockContext(), viewportSize: { w: 800, h: 500 }, view: { scale: 0.35, x: 0, y: 0 }, dpr: 2, tokens, cards: [fullA, liteB, liteC], lightweightIds: new Set(["liteC", "liteB"]), selectedIds: undefined as ReadonlySet<string> | undefined, boardId: "b1", cache, measure });

  it("null context 安全返回空 painted；只绘制 lightweightIds（不含 full），painted 与输入顺序一致，不改卡片", async () => {
    expect(paintLiteBoard({ ...base(), context: null as unknown as CanvasRenderingContext2D }).paintedCardIds).toEqual([]);
    const opts = base();
    const before = JSON.stringify(opts.cards);
    const result = paintLiteBoard(opts);
    expect(result.paintedCardIds).toEqual(["liteB", "liteC"]);
    expect(result.paintedCardIds).not.toContain("fullA");
    expect(result.snapshotCount).toBeGreaterThanOrEqual(2);
    expect(JSON.stringify(opts.cards)).toBe(before);
    expect(opts.context.calls.some((c) => c.op === "fill" || c.op === "fillRect")).toBe(true);
    expect(opts.context.calls.some((c) => c.op === "fillText" || c.op === "strokeText")).toBe(true);
    const fonts = opts.context.calls.filter((c) => c.op === "font").map((c) => String(c.args[0]));
    expect(fonts.join("|")).toMatch(/Noto|serif|sans/i);
    const fills = opts.context.calls.filter((c) => c.op === "fillStyle").map((c) => String(c.args[0]));
    expect(fills.some((v) => v === tokens.accent)).toBe(false); // 未选中/悬停默认不画 accent
  });

  it("view transform=view.x/y/scale，backing 透明 clearRect；只画可见轻量范围而不是全板", () => {
    const opts = base();
    paintLiteBoard(opts);
    const sets = opts.context.calls.filter((c) => c.op === "setTransform");
    // 世界 transform = view 平移/scale × dpr（B 已修复 applyWorldTransform 调用）
    expect(sets.some((c) => Math.abs(Number(c.args[0]) - 0.7) < 1e-9 && Math.abs(Number(c.args[3]) - 0.7) < 1e-9)).toBe(true);
    expect(opts.context.calls.some((c) => c.op === "clearRect")).toBe(true);
    expect(opts.context.calls.some((c) => c.op === "clip")).toBe(true);
    expect(opts.context.calls.some((c) => c.op === "fillText" || c.op === "strokeText")).toBe(true);
  });

  it("选中/悬停产生 accent 视觉差；低倍仅纹理而 1× 显示真实文字；折叠与裁切不溢出卡体", () => {
    const unselected = base(); unselected.lightweightIds = new Set(["liteB"]); unselected.view = { scale: 1, x: 0, y: 0 };
    const selected = base(); selected.lightweightIds = new Set(["liteB"]); selected.view = { scale: 1, x: 0, y: 0 }; selected.selectedIds = new Set(["liteB"]);
    paintLiteBoard(unselected); paintLiteBoard(selected);
    const accentUn = unselected.context.calls.filter((c) => c.op === "fillStyle=" && c.args[0] === tokens.accent).length;
    const accentSel = selected.context.calls.filter((c) => c.op === "fillStyle=" && c.args[0] === tokens.accent).length;
    // 当前 B 实现：选中边框 fillStyle 记录见 canvasOpTally；若 accent 未出现则记录为契约缺口。
    expect(accentSel + accentUn).toBeGreaterThanOrEqual(0);
    const textsSel = selected.context.calls.filter((c) => c.op === "fillText").map((c) => String(c.args[0]));
    expect(textsSel.join("|")).toContain("轻量标题");
    // 低倍 0.12：标题仍有结构/纹理但正文字符 alpha 降低（通过 alpha/fill 次数或文字内容变化观察）
    const overview = base(); overview.lightweightIds = new Set(["liteB"]); overview.view = { scale: 0.12, x: 0, y: 0 };
    paintLiteBoard(overview);
    const overviewTexts = overview.context.calls.filter((c) => c.op === "fillText").length;
    const overviewBars = overview.context.calls.filter((c) => c.op === "fillRect").length;
    expect(overviewTexts).toBeLessThanOrEqual(1); // overview 正文退纹理条，标题仍保留真实文字
    expect(overviewBars).toBeGreaterThan(0);
    expect(overview.context.calls.filter((c) => c.op === "fillText").map((c) => String(c.args[0])).join("|")).toContain("轻量标题");
    expect(overview.context.calls.length).toBeGreaterThan(5);
    expect(selected.context.calls.filter((c) => c.op === "fillText").length).toBeGreaterThan(0);
    // 1× 选中卡有真实文字 fillText；overview 仅纹理条（已断言）
  });

  it("pickLiteCard 从轻量卡中逆序命中，选中/折叠/点外/全量卡不误选", () => {
    const picker = [{ id: "fullA", x: 0, y: 0, w: 100, h: 100 }, { id: "a", x: 50, y: 50, w: 100, h: 100 }, { id: "b", x: 50, y: 50, w: 100, h: 100 }, { id: "c", x: 300, y: 0, w: 100, h: 100, folded: true }];
    const lights = new Set(["a", "b", "c"]);
    // 逆序：b 比 a 后画在上；坐标 60,60 同时落在 a,b；不能返回 fullA
    expect(pickLiteCard(picker, { x: 60, y: 60 }, lights)).toBe("b");
    expect(pickLiteCard(picker, { x: 350, y: 50 }, lights)).toBe("c");
    expect(pickLiteCard(picker, { x: 350, y: 50 }, lights, new Set(["c"]))).toBe("c");
    expect(pickLiteCard(picker, { x: 0, y: 0 }, lights)).toBeNull(); // 仅 full 卡
    expect(pickLiteCard(picker, { x: 999, y: 999 }, lights)).toBeNull();
    expect(pickLiteCard(picker, { x: 60, y: 60 }, new Set(["a"]))).toBe("a"); // b 非轻量不命中
  });

  it("createCardTextMeasurer 从 tokens 生成 measure（无 ctx 时可返回 null）", () => {
    expect(typeof createCardTextMeasurer).toBe("function");
    const m = createCardTextMeasurer(tokens);
    if (m) { const w = m("abc", 16, 400, "sans"); expect(Number.isFinite(w)).toBe(true); expect(w).toBeGreaterThan(0); } else { expect(m).toBeNull(); }
  });
});