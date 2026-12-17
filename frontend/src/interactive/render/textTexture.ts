/**
 * 真实内容 → 轻量层排版纹理（Phase 3B B）。纯类型 + 小工具；不触碰 DOM。
 * 角色线的 colorToken 是设计令牌名（如 text-primary），由 painter 通过 renderTokens 解析成实际颜色。
 */

export type TextTextureRole = "title" | "paragraph" | "list" | "quote" | "code" | "link" | "meta";

/** Explicit layout region of a text line in the card frame. Header / body / footer never share a clip. */
export type CardVisualRegion = "header" | "body" | "footer";

/**
 * Semantic origin of a line — distinct from `role`. A Markdown h1/h2 inside the body has
 * role "title" but source "heading" + region "body"; the card header title is region
 * "header" + source "card-title"; a file card header is region "header" + source "file-name";
 * a footer status is region "footer" + source "footer-status". Painter logic must key on
 * `region` / `source`, never on `role === "title"` alone.
 */
export type TextTextureSource =
  | "card-title"
  | "file-name"
  | "heading"
  | "paragraph"
  | "list"
  | "quote"
  | "code"
  | "code-language"
  | "link"
  | "table"
  | "empty-hint"
  | "footer-status";

export interface TextTextureLine {
  /** 相对卡片左上角的世界像素坐标。 */
  x: number;
  y: number;
  width: number;
  height: number;
  role: TextTextureRole;
  /**
   * Explicit region this line belongs to. Always populated by buildCardVisualSnapshot;
   * optional only so hand-written fixtures from earlier phase-3B suites stay source-compatible
   * (the painter resolves a missing region from position + role, never from role alone).
   */
  region?: CardVisualRegion;
  /** Semantic origin (card title / file name / markdown heading / footer status …). */
  source?: TextTextureSource;
  /** Markdown heading level (1..3) for body headings; absent elsewhere. */
  headingLevel?: number;
  /** 设计令牌名（text-primary / accent / link …），不允许裸色值。 */
  colorToken: string;
  /** 真实要绘制的文字（transparent alpha crossfade 用）；换行的每一行分别是该行文本。 */
  text?: string;
  fontSize?: number;
  fontFamily?: 'sans' | 'serif' | 'mono';
  fontWeight?: number;
  /** 代码块 / 引用等块底色令牌。 */
  backgroundToken?: string;
  /** 引用左侧强调线 / 列表 marker 的令牌。 */
  accentToken?: string;
}

/** 估算一段文字在 world 像素中的宽度（无 measure 时的保守默认：CJK 1em，其余约 .56em）。 */
export function estimateTextWidth(text: string, fontSize: number): number {
  let width = 0;
  const value = String(text ?? "");
  for (const ch of Array.from(value)) {
    const code = ch.codePointAt(0) ?? 0;
    if (ch === "\t") width += fontSize * 2;
    else if (ch === " ") width += fontSize * 0.3;
    else if (code > 0x2e7f && code < 0xffef) width += fontSize;
    else if (/[mwMW@#%&]/.test(ch)) width += fontSize * 0.86;
    else width += fontSize * 0.56;
  }
  return width;
}

/** 按 world 宽度断行：保留真实分段 / 缩进前导空白；超长无空格行硬折。返回每行文本。 */
export function wrapTextureText(
  text: string,
  maxWidth: number,
  fontSize: number,
  measure?: (text: string, fontSize: number) => number,
): string[] {
  const measureFn = measure ?? ((value: string, size: number) => estimateTextWidth(value, size));
  const limit = Math.max(1, maxWidth);
  const out: string[] = [];
  for (const rawLine of String(text ?? "").split("\n")) {
    const line = rawLine.replace(/\r$/, "");
    if (line.length === 0) { out.push(""); continue; }
    if (measureFn(line, fontSize) <= limit) { out.push(line); continue; }
    let cursor = 0;
    const chars = Array.from(line);
    while (cursor < chars.length) {
      let end = cursor + 1;
      while (end <= chars.length && measureFn(chars.slice(cursor, end).join(""), fontSize) <= limit) end += 1;
      let take = Math.max(cursor + 1, end - 1);
      if (take < chars.length) {
        // 尽量在最近的空白处断行，但不丢掉文字。
        for (let back = take; back > cursor + Math.max(1, Math.floor((take - cursor) * 0.55)); back -= 1) {
          if (/\s/.test(chars[back - 1] ?? "")) { take = back; break; }
        }
      }
      out.push(chars.slice(cursor, take).join(""));
      cursor = take;
    }
  }
  return out;
}

/** 真实排版纹理条的高度（world 像素）：标题约 50%，正文约 34%。 */
export function textureHeight(fontSize: number, role: TextTextureRole): number {
  if (!Number.isFinite(fontSize) || fontSize <= 0) return 0;
  const ratio = role === "title" || role === "meta" ? 0.5 : 0.34;
  return Math.round(fontSize * ratio * 100) / 100;
}
