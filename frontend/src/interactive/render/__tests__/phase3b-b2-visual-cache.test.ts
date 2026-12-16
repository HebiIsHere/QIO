import { beforeEach, describe, expect, it, vi } from "vitest";
import type { BoardCard } from "../../types";
import { buildCardVisualSnapshot, cardVisualVersion, snapshotKey } from "../cardVisualModel";
import { CardVisualCache } from "../visualCache";
import { readRenderTokens, colorForToken, RENDER_TOKEN_VARS } from "../renderTokens";
import { estimateTextWidth } from "../textTexture";
import { parseDocText } from "../../textCard";

function card(patch: Partial<BoardCard> = {}): BoardCard {
  return {
    id: "c1", kind: "text", content: "正文内容", meta: {}, x: 0, y: 0, w: 320, h: 240,
    checked: false, hidden: false, folded: false, bookmarked: false, deleted: false,
    createdAt: "2026-01-01T00:00:00Z", updatedAt: "2026-01-02T00:00:00Z", ...patch,
  };
}

describe("phase3b-b renderTokens", () => {
  it("reads the real token values from computed style and resolves names", () => {
    const tokens = readRenderTokens();
    expect(Object.keys(RENDER_TOKEN_VARS).sort()).toEqual(Object.keys(tokens).sort());
    expect(Object.values(RENDER_TOKEN_VARS)).toContain("--bg-surface");
    const fake = { ...tokens, textPrimary: "rgb(10, 20, 30)", surface: "rgb(1, 2, 3)", link: "rgb(9, 8, 7)" };
    expect(colorForToken(fake, "text-primary")).toBe("rgb(10, 20, 30)");
    expect(colorForToken(fake, "var(--text-primary)")).toBe("rgb(10, 20, 30)");
    expect(colorForToken(fake, "surface")).toBe("rgb(1, 2, 3)");
    expect(colorForToken(fake, "var(--link)")).toBe("rgb(9, 8, 7)");
    expect(colorForToken(fake, "nope")).toBe("rgb(10, 20, 30)");
  });
  it("reads values from an injected element style source", () => {
    const el = document.createElement("div");
    el.style.setProperty("--text-primary", "rgb(99, 1, 2)");
    document.body.appendChild(el);
    const tokens = readRenderTokens(el);
    expect(tokens.textPrimary).toBe("rgb(99, 1, 2)");
    el.remove();
  });
});

describe("phase3b-b cardVisualModel", () => {
  it("parses text cards from meta.doc with real heading/paragraph/list/quote/code/link structures", () => {
    const doc = parseDocText([
      "# 讨论标题",
      "",
      "第一段落文字比较长，需要按世界宽度断行。",
      "",
      "- 列表第一项",
      "- 列表第二项",
      "",
      "> 引用的一句",
      "",
      "```ts",
      "const answer = 42;",
      "```",
      "",
      "[链接文字](https://example.com)",
    ].join("\n"));
    const snap = buildCardVisualSnapshot(card({ meta: { doc }, h: 920 }), { boardId: "board-a" });
    const roles = new Set(snap.lines.map((l) => l.role));
    expect(snap.boardId).toBe("board-a");
    expect(snap.kind).toBe("text");
    expect(roles.has("title")).toBe(true);
    expect(roles.has("paragraph")).toBe(true);
    expect(roles.has("list")).toBe(true);
    expect(roles.has("quote")).toBe(true);
    expect(roles.has("code")).toBe(true);
    expect(roles.has("link")).toBe(true);
    expect(snap.lines.some((l) => l.text?.includes("讨论标题"))).toBe(true);
    expect(snap.lines.some((l) => l.text?.includes("const answer = 42"))).toBe(true);
    expect(snap.lines.some((l) => l.role === "code" && l.backgroundToken === "bg-inset")).toBe(true);
    expect(snap.lines.some((l) => l.role === "quote" && l.accentToken === "border-strong")).toBe(true);
    expect(snap.lines.some((l) => l.role === "link" && l.colorToken === "link")).toBe(true);
    for (const line of snap.lines) {
      expect(line.colorToken).not.toMatch(/^#|rgb|hsl/);
      expect(Number.isFinite(line.x) && Number.isFinite(line.y) && line.width > 0 && line.height > 0).toBe(true);
    }
    const title = snap.lines.find((l) => l.role === "title" && l.text === "讨论标题")!;
    expect(title.colorToken).toBe("text-strong");
    expect(title.fontFamily).toBe("serif");
  });
  it("wraps long content by world width and differs with content length", () => {
    const long = "很长的正文".repeat(80);
    const snap = buildCardVisualSnapshot(card({ content: long, meta: {} }), { boardId: "b", measure: (text, size) => Array.from(text).length * size });
    const body = snap.lines.filter((l) => l.role === "paragraph");
    expect(body.length).toBeGreaterThan(3);
    expect(body.every((l) => l.width <= 320 - 24 + 0.01)).toBe(true);
    const short = buildCardVisualSnapshot(card({ content: "短" }), { boardId: "b", measure: (text, size) => Array.from(text).length * size });
    expect(short.lines.filter((l) => l.role === "paragraph").length).toBe(1);
    expect(snap.lines.length).not.toBe(short.lines.length);
    expect(estimateTextWidth("hello", 10)).toBeGreaterThan(0);
  });
  it("reply cards use real remark/GFM structure without HTML: headings, lists, quote, code, table", () => {
    const source = [
      "## 结果概览",
      "",
      "这是一段 **加粗** 和 `inline` 的结果。",
      "",
      "1. 第一项",
      "2. 第二项",
      "",
      "> 引用说明",
      "",
      "```python",
      "print(1)",
      "```",
      "",
      "| 列A | 列B |",
      "| --- | --- |",
      "| 值1 | 值2 |",
    ].join("\n");
    const snap = buildCardVisualSnapshot(card({ kind: "reply", content: source, h: 920 }), { boardId: "b" });
    const roles = snap.lines.map((l) => l.role);
    expect(snap.kind).toBe("reply");
    expect(snap.borderToken).toBe("link");
    expect(roles).toContain("title");
    expect(roles).toContain("paragraph");
    expect(roles).toContain("list");
    expect(roles).toContain("quote");
    expect(roles).toContain("code");
    expect(snap.lines.some((l) => l.text?.includes("加粗") && l.text?.includes("inline"))).toBe(true);
    expect(snap.lines.some((l) => l.text?.includes("列A") && l.text?.includes("列B"))).toBe(true);
    expect(snap.lines.some((l) => l.text?.includes("值1") && l.text?.includes("值2"))).toBe(true);
    expect(snap.lines.some((l) => l.text?.includes("print(1)"))).toBe(true);
    expect(JSON.stringify(snap.lines)).not.toContain("<h2>");
  });
  it("file images keep real title/meta and attachment id/version; code/url keep real content", () => {
    const file = buildCardVisualSnapshot(card({ kind: "file", content: "", meta: { name: "photo.png", file: { attachmentId: "att-1", version: "v7", size: 2048, mediaKind: "image" } } }), { boardId: "b" });
    expect(file.title).toBe("photo.png");
    expect(file.image).toEqual({ attachmentId: "att-1", version: "v7" });
    expect(file.lines.some((l) => l.role === "title" && l.text === "photo.png")).toBe(true);
    const url = buildCardVisualSnapshot(card({ kind: "url", content: "说明", meta: { href: "https://a.test/x", title: "站点标题" } }), { boardId: "b" });
    expect(url.lines.some((l) => l.text === "站点标题")).toBe(true);
    expect(url.lines.some((l) => l.role === "link" && l.text === "https://a.test/x")).toBe(true);
    const code = buildCardVisualSnapshot(card({ kind: "code", content: "const x = 1;\nconst y = 2;", meta: { language: "ts" } }), { boardId: "b" });
    expect(code.title).toBe("ts 代码");
    expect(code.lines.filter((l) => l.role === "code").length).toBe(2);
  });
  it("empty cards produce neutral hint not fake content; folded only header", () => {
    const empty = buildCardVisualSnapshot(card({ content: "", meta: {} }), { boardId: "b" });
    expect(empty.lines.some((l) => l.role === "title" && l.text === "doc")).toBe(false);
    expect(empty.lines.some((l) => l.text?.includes("还没有内容"))).toBe(true);
    const folded = buildCardVisualSnapshot(card({ folded: true, content: "# 折起标题\n正文段" }), { boardId: "b" });
    expect(folded.folded).toBe(true);
    expect(folded.lines.filter((l) => l.role === "paragraph").length).toBe(0);
    expect(folded.lines.some((l) => l.text?.includes("折起标题"))).toBe(true);
  });
  it("version covers content, meta, version, size, folded, hidden, kind and attachment", () => {
    const base = card({ version: 1 });
    const variants: Partial<BoardCard>[] = [
      { content: "changed" }, { meta: { name: "new" } }, { version: 2 }, { w: 321 }, { h: 241 },
      { folded: true }, { hidden: true }, { kind: "reply" }, { meta: { file: { attachmentId: "a" } } },
      { meta: { file: { attachmentId: "a", version: "v2" } } },
    ];
    const baseVersion = cardVisualVersion(base);
    expect(cardVisualVersion(card({ version: 1 }))).toBe(baseVersion);
    for (const patch of variants) expect(cardVisualVersion(card({ ...patch, version: patch.version ?? 1 }))).not.toBe(baseVersion);
    expect(snapshotKey("b", "c1", "v", 100, 100)).not.toBe(snapshotKey("b", "c1", "v", 100.01, 100));
    expect(snapshotKey("b", "c1", "v2", 100, 100)).not.toBe(snapshotKey("b", "c1", "v", 100, 100));
    expect(snapshotKey("b", "c2", "v", 100, 100)).not.toBe(snapshotKey("b", "c1", "v", 100, 100));
  });
  it("does not call DOM APIs or mutate the card", () => {
    const c = card({ content: "# h\npara" });
    const before = JSON.stringify(c);
    const spy = vi.spyOn(document, "createElement");
    buildCardVisualSnapshot(c, { boardId: "b" });
    expect(JSON.stringify(c)).toBe(before);
    expect(spy).not.toHaveBeenCalled();
    spy.mockRestore();
  });
});

describe("phase3b-b CardVisualCache bounded LRU", () => {
  const snap = (id: string, boardId = "b"): any => ({ boardId, cardId: id, version: "v", width: 1, height: 1, lines: [] });
  it("evicts least recently used; get refreshes; deterministic per key", () => {
    const cache = new CardVisualCache(2);
    cache.set("k1", snap("c1"));
    cache.set("k2", snap("c2"));
    expect(cache.get("k1")?.cardId).toBe("c1");
    cache.set("k3", snap("c3"));
    expect(cache.size()).toBe(2);
    expect(cache.get("k2")).toBeUndefined();
    expect(cache.get("k1")?.cardId).toBe("c1");
    expect(cache.get("k3")?.cardId).toBe("c3");
    cache.set("k3", snap("c3"));
    expect(cache.size()).toBe(2);
  });
  it("invalidateCard / clearBoard / clear / dispose", () => {
    const cache = new CardVisualCache(8);
    cache.set(snapshotKey("b1", "c1", "v", 1, 1), snap("c1", "b1"));
    cache.set(snapshotKey("b1", "c2", "v", 1, 1), snap("c2", "b1"));
    cache.set(snapshotKey("b2", "c1", "v", 1, 1), snap("c1", "b2"));
    cache.invalidateCard("c1");
    expect(cache.size()).toBe(1);
    expect(cache.get(snapshotKey("b1", "c2", "v", 1, 1))?.cardId).toBe("c2");
    cache.clearBoard("b1");
    expect(cache.size()).toBe(0);
    cache.set(snapshotKey("b2", "c1", "v", 1, 1), snap("c1", "b2"));
    cache.clearBoard();
    expect(cache.size()).toBe(0);
    cache.set("a", snap("c3"));
    cache.dispose();
    expect(cache.size()).toBe(0);
    cache.set("a", snap("c4"));
    expect(cache.get("a")).toBeUndefined();
  });
  it("old snapshot is not returned after content edit via version key", () => {
    const cache = new CardVisualCache();
    const oldCard = card({ content: "旧正文" });
    const oldSnap = buildCardVisualSnapshot(oldCard, { boardId: "b" });
    cache.set(snapshotKey("b", oldCard.id, oldSnap.version, oldCard.w, oldCard.h), oldSnap);
    const newCard = { ...oldCard, content: "新正文" };
    const newSnap = buildCardVisualSnapshot(newCard, { boardId: "b" });
    const lookup = cache.get(snapshotKey("b", newCard.id, newSnap.version, newCard.w, newCard.h));
    expect(lookup).toBeUndefined();
    expect(newSnap.lines.some((l) => l.text?.includes("新正文"))).toBe(true);
    expect(newSnap.lines.some((l) => l.text?.includes("旧正文"))).toBe(false);
  });
});
