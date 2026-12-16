/**
 * 卡片真实内容 → 轻量层视觉快照（Phase 3B B）。
 * 复用的纯解析器：textCard.docFromCard/parseDocText（meta.doc → meta.docText → content）；
 * 成果卡复用 replyMarkdown 同一条 remark/GFM 管线（parseMarkdownTree），只提取结构，不渲染 HTML。
 * 宽度换算只在 world 像素通过注入 measure 或保守估字；绝不读真实 DOM / 挂板。
 */
import type { BoardCard } from "../types";
import { docFromCard, inlinePlain, type TextDoc } from "../textCard";
import { parseMarkdownTree } from "../../utils/markdownTree";
import { cardAttachmentName, cardAttachmentId } from "../materials";
import { CARD_FRAME_RADIUS } from "./cardFrameGeometry";
import { textureHeight, type TextTextureRole } from "./textTexture";

export type { TextTextureRole, TextTextureLine } from "./textTexture";
import type { TextTextureLine } from "./textTexture";
import { estimateTextWidth, wrapTextureText } from "./textTexture";

/** 与 BoardCard .card 相同的内边距 var(--sp-3)=12、头部标题 fs-md 16 / lh-tight 1.35 / serif。 */
const CARD_PAD = 12;
const CARD_GAP = 8;
const TITLE_FONT = 16;
const TITLE_LINE_HEIGHT = 1.35;
const BODY_FONT = 14.5;
const BODY_LINE_HEIGHT = 1.7;
const META_FONT = 11.5;
const META_LINE_HEIGHT = 1.35;
const CODE_FONT = 12.5;
const CODE_LINE_HEIGHT = 1.35;
const HEADING_FONT = { 1: 19, 2: 16, 3: 14.5 } as const;

export interface CardVisualSnapshot {
  boardId: string;
  cardId: string;
  version: string | number;
  width: number;
  height: number;
  lines: TextTextureLine[];
  kind?: string;
  title?: string;
  canvasToken?: string;
  surfaceToken?: string;
  borderToken?: string;
  image?: { attachmentId: string; version: string } | null;
  folded?: boolean;
  hidden?: boolean;
  /** 正文区域顶部 world 像素（头部标题占位下方）；供 painter 的 body clip。 */
  bodyTop?: number;
  radius?: number;
}

export interface VisualBuildOptions {
  boardId: string;
  measure?: (text: string, fontSize: number, fontWeight: number, family: 'sans' | 'serif' | 'mono') => number;
  maxLines?: number;
}

/** 稳定序列化：按 key 排序，保证 meta 字段顺序不影响版本，同时覆盖所有内容/元信息。 */
function stableValue(value: unknown, depth = 0): string {
  if (depth > 8) return "[depth]";
  if (value === null) return "null";
  if (value === undefined) return "undefined";
  if (typeof value === "number") return Number.isFinite(value) ? String(value) : "nonfinite";
  if (typeof value === "string") return JSON.stringify(value);
  if (typeof value === "boolean") return value ? "true" : "false";
  if (Array.isArray(value)) return "[" + value.map((item) => stableValue(item, depth + 1)).join(",") + "]";
  if (typeof value === "object") {
    const record = value as Record<string, unknown>;
    return "{" + Object.keys(record).sort().map((key) => JSON.stringify(key) + ":" + stableValue(record[key], depth + 1)).join(",") + "}";
  }
  return String(value);
}

function hashText(value: string): string {
  // 两个 32 位 FNV 风格散列拼成稳定短 key（不依赖 crypto，测试/无 DOM 环境一致）。
  let h1 = 0x811c9dc5;
  let h2 = 0x9e3779b9;
  for (let i = 0; i < value.length; i += 1) {
    const c = value.charCodeAt(i);
    h1 = Math.imul(h1 ^ c, 0x01000193) >>> 0;
    h2 = Math.imul(h2 ^ c, 0x85ebca6b + 1) >>> 0;
  }
  return h1.toString(36) + "-" + h2.toString(36);
}

function attachmentVersionFromMeta(meta: Record<string, unknown>): string {
  const raw = meta.file;
  const block = raw && typeof raw === "object" && !Array.isArray(raw) ? (raw as Record<string, unknown>) : null;
  const candidates: unknown[] = [block?.version, block?.attachmentVersion, block?.attachment_version, block?.rev, meta.attachmentVersion, meta.attachment_version];
  for (const value of candidates) {
    if (typeof value === "string" && value.trim()) return value;
    if (typeof value === "number" && Number.isFinite(value)) return String(value);
  }
  return "";
}

/** 权威内容 / 元信息 / 尺寸 / 折叠隐藏 / kind / 附件 id+版本的完整指纹。编辑后一定变化。 */
export function cardVisualVersion(card: BoardCard): string {
  const meta = (card.meta ?? {}) as Record<string, unknown>;
  const payload = [
    card.kind,
    card.content ?? "",
    meta,
    card.w, card.h,
    Boolean(card.folded), Boolean(card.hidden),
    card.version ?? null,
    attachmentVersionFromMeta(meta),
  ];
  return hashText(stableValue(payload));
}

/** 稳定短 key：board + card + 版本 + 尺寸（世界像素）。 */
export function snapshotKey(boardId: string, cardId: string, version: string | number, width: number, height: number): string {
  const w = Math.round(Number(width) * 100) / 100;
  const h = Math.round(Number(height) * 100) / 100;
  return boardId + "\u0001" + cardId + "\u0001" + String(version) + "\u0001" + String(w) + "x" + String(h);
}

function safeMetaString(meta: Record<string, unknown>, key: string): string {
  const value = meta[key];
  return typeof value === "string" ? value : typeof value === "number" && Number.isFinite(value) ? String(value) : "";
}

function attachmentBlock(meta: Record<string, unknown>): Record<string, unknown> | null {
  const raw = meta.file;
  return raw && typeof raw === "object" && !Array.isArray(raw) ? (raw as Record<string, unknown>) : null;
}

interface RawLine { text: string; role: TextTextureRole; fontSize: number; fontFamily: "sans" | "serif" | "mono"; fontWeight?: number; colorToken: string; lineHeight: number; xOffset?: number; backgroundToken?: string; accentToken?: string; rowHeight?: number; }

const ROLE_TOKEN: Record<TextTextureRole, string> = {
  title: "text-strong",
  paragraph: "text-primary",
  list: "text-primary",
  quote: "text-secondary",
  code: "text-primary",
  link: "link",
  meta: "text-muted",
};

function rawLine(text: string, role: TextTextureRole, fontSize: number, fontFamily: RawLine["fontFamily"], lineHeight: number, extra: Partial<RawLine> = {}): RawLine {
  const line: RawLine = { text, role, fontSize, fontFamily, lineHeight, colorToken: ROLE_TOKEN[role], ...extra };
  return line;
}

/** 行内 mdast → 纯文本（不产生 HTML）。 */
function mdastInline(node: any): string {
  if (!node) return "";
  if (node.type === "text" || node.type === "inlineCode" || node.type === "html") return String(node.value ?? "").replace(/\u00a0/g, " ");
  if (node.type === "break") return "\n";
  if (node.type === "image") return node.alt ? "[" + String(node.alt) + "]" : "";
  if (node.type === "footnoteReference") return "[" + String(node.label ?? "") + "]";
  if (Array.isArray(node.children)) return node.children.map(mdastInline).join("");
  return typeof node.value === "string" ? node.value : "";
}

interface SemanticBlock { kind: "title" | "paragraph" | "list" | "quote" | "code" | "link" | "table"; text: string; level?: number; ordered?: boolean; start?: number; language?: string; href?: string; rows?: string[][]; }

function mdastBlocks(nodes: any[], out: SemanticBlock[] = [], depth = 0): SemanticBlock[] {
  if (!Array.isArray(nodes)) return out;
  for (const node of nodes) {
    switch (node?.type) {
      case "heading": {
        out.push({ kind: "title", text: mdastInline(node), level: Math.max(1, Math.min(6, Number(node.depth) || 1)) });
        break;
      }
      case "paragraph": {
        out.push({ kind: "paragraph", text: mdastInline(node) });
        break;
      }
      case "blockquote": {
        const inner = mdastBlocks(node.children ?? [], [], depth + 1);
        const text = inner.map((b) => b.text).join("\n");
        if (text.trim()) out.push({ kind: "quote", text });
        break;
      }
      case "list": {
        const ordered = Boolean(node.ordered);
        const start = Number(node.start);
        for (const item of node.children ?? []) {
          const itemText = (item?.children ?? []).map((child: any) => child?.type === "list" ? "" : mdastInline(child)).filter(Boolean).join(" ");
          // 嵌套列表按层级保留缩进文本，不丢内容。
          const nested = (item?.children ?? []).filter((child: any) => child?.type === "list");
          const checked = typeof item?.checked === "boolean" ? (item.checked ? "[x] " : "[ ] ") : "";
          const line = checked + itemText;
          if (line.trim()) {
            const extraIndent = depth * 2;
            out.push({ kind: "list", text: " ".repeat(extraIndent) + line, ordered, start: Number.isFinite(start) && start > 0 ? start : 1 });
          }
          for (const sub of nested) {
            const subBlocks = mdastBlocks([sub], [], depth + 1);
            out.push(...subBlocks);
          }
        }
        break;
      }
      case "code": {
        out.push({ kind: "code", text: String(node.value ?? ""), language: typeof node.lang === "string" ? node.lang : "" });
        break;
      }
      case "table": {
        const rows: string[][] = [];
        for (const row of node.children ?? []) {
          rows.push((row.children ?? []).map((cell: any) => mdastInline(cell).replace(/\s+/g, " ").trim()));
        }
        if (rows.length) out.push({ kind: "table", text: rows.map((cells) => cells.join(" | ")).join("\n"), rows });
        break;
      }
      case "thematicBreak":
        out.push({ kind: "paragraph", text: "────────" });
        break;
      case "html": {
        const text = String(node.value ?? "");
        if (text.trim()) out.push({ kind: "paragraph", text });
        break;
      }
      case "definition":
        break;
      default: {
        if (Array.isArray(node?.children)) mdastBlocks(node.children, out, depth);
        else if (typeof node?.value === "string" && node.value.trim()) out.push({ kind: "paragraph", text: node.value });
      }
    }
  }
  return out;
}

function textDocToBlocks(doc: TextDoc): SemanticBlock[] {
  const blocks: SemanticBlock[] = [];
  for (const block of doc.blocks ?? []) {
    if (block.kind === "heading") blocks.push({ kind: "title", text: block.text, level: block.level ?? 1 });
    else if (block.kind === "list") {
      const lines = String(block.text ?? "").split("\n");
      lines.forEach((line) => blocks.push({ kind: "list", text: line, ordered: block.ordered }));
    } else if (block.kind === "quote") blocks.push({ kind: "quote", text: block.text });
    else if (block.kind === "code") blocks.push({ kind: "code", text: block.text, language: block.attrs?.language ?? "" });
    else if (block.kind === "link") blocks.push({ kind: "link", text: block.text, href: block.attrs?.href ?? "" });
    else blocks.push({ kind: "paragraph", text: inlinePlain(block.text ?? "") });
  }
  return blocks;
}

/**
 * 构建某卡在某尺寸下的真实内容视觉快照。
 * 文本 / 成果卡：真实结构 + 逐行排版；文件 / 照片 / 网址 / 旧代码：真实标题、元信息与正文兜底。
 */
export function buildCardVisualSnapshot(card: BoardCard, options: VisualBuildOptions): CardVisualSnapshot {
  const boardId = options.boardId;
  const meta = (card.meta ?? {}) as Record<string, unknown>;
  const width = Number.isFinite(card.w) && card.w > 0 ? card.w : 1;
  const height = Number.isFinite(card.h) && card.h > 0 ? card.h : 1;
  const maxLines = Math.max(1, options.maxLines ?? 160);
  const innerWidth = Math.max(1, width - CARD_PAD * 2);
  const measureText = (text: string, fontSize: number, fontWeight: number, family: RawLine["fontFamily"]) => {
    if (options.measure) {
      try {
        const value = options.measure(text, fontSize, fontWeight, family);
        if (Number.isFinite(value) && value >= 0) return value;
      } catch {
        // 注入的测量失败时退回保守估字，绝不崩板。
      }
    }
    return estimateTextWidth(text, fontSize) * (fontWeight >= 600 ? 1.04 : 1);
  };
  const wireMeasure = (text: string, fontSize: number, family: RawLine["fontFamily"] = "sans") => measureText(text, fontSize, 400, family);
  const raw: RawLine[] = [];
  const folded = Boolean(card.folded);
  const kind = String(card.kind ?? "text");
  const isReply = kind === "reply";
  const isText = kind === "text";
  const isFile = kind === "file";
  const isCode = kind === "code";
  const isUrl = kind === "url";
  let title = "";
  let semantic: SemanticBlock[] = [];

  if (isText) {
    semantic = textDocToBlocks(docFromCard(card));
    if (folded) {
      const firstHeading = semantic.find((b) => b.kind === "title")?.text ?? "";
      const firstLine = String(card.content ?? "").trim().split("\n")[0].trim();
      title = firstHeading.trim() || firstLine;
    }
  } else if (isReply) {
    const source = String(card.content ?? "");
    let tree: any = null;
    try {
      if (source.trim()) tree = parseMarkdownTree(source);
    } catch {
      tree = null;
    }
    if (tree) semantic = mdastBlocks(tree.children ?? []);
    if (!semantic.length && source.trim()) semantic = [{ kind: "paragraph", text: source }];
    if (folded) title = source.trim().split("\n")[0].trim();
  } else if (isFile) {
    title = safeMetaString(meta, "name") || cardAttachmentName(meta, kind) || "未命名文件";
    const block = attachmentBlock(meta);
    const size = block && typeof block.size === "number" && Number.isFinite(block.size) ? block.size : null;
    const note = safeMetaString(meta, "note") || (typeof block?.userNote === "string" ? block.userNote : "") || String(card.content ?? "");
    if (note.trim()) semantic.push({ kind: "paragraph", text: note.trim() });
    const details: string[] = [];
    const mediaKind = safeMetaString(meta, "mediaKind") || (block && typeof block.mediaKind === "string" ? block.mediaKind : "");
    if (mediaKind) details.push(mediaKind);
    if (size !== null && size >= 0) details.push(formatBytes(size));
    if (block && typeof block.availability === "string" && block.availability) details.push(block.availability);
    if (details.length) semantic.push({ kind: "paragraph", text: details.join(" · ") });
  } else if (isUrl) {
    const href = safeMetaString(meta, "href");
    title = safeMetaString(meta, "title") || href || "（还没有网址）";
    if (href && href !== title) semantic.push({ kind: "link", text: href, href });
    if (String(card.content ?? "").trim()) semantic.push({ kind: "paragraph", text: String(card.content) });
  } else if (isCode) {
    const language = safeMetaString(meta, "language");
    title = language ? language + " 代码" : "代码";
    const source = String(card.content ?? "");
    semantic.push({ kind: "code", text: source, language });
  } else {
    title = safeMetaString(meta, "title") || safeMetaString(meta, "name");
    const source = String(card.content ?? "");
    if (source.trim()) semantic.push({ kind: "paragraph", text: source });
  }

  // ---- 头部：标题 + 类型标签（标题单行省略，保留真实文字；折叠只保留标题） ----
  if (title.trim()) {
    const family: RawLine["fontFamily"] = "serif";
    raw.push(rawLine(title.replace(/\s+/g, " ").trim(), "title", TITLE_FONT, family, TITLE_FONT * TITLE_LINE_HEIGHT, { fontWeight: 400 }));
  }
  const headerRows = raw.length;
  const contentStartY = CARD_PAD + (headerRows ? TITLE_FONT * TITLE_LINE_HEIGHT + CARD_GAP : 0);
  // ---- 正文：真实块结构，逐行 world 像素换行 ----
  const bodyWidth = innerWidth;
  if (!folded) {
    for (const block of semantic) {
      if (block.kind === "title") {
        const level = Math.max(1, Math.min(3, block.level ?? 1));
        const size = HEADING_FONT[level as 1 | 2 | 3] ?? BODY_FONT;
        const lines = wrapTextureText(block.text, bodyWidth, size, wireMeasure);
        for (const line of lines) raw.push(rawLine(line, "title", size, "serif", size * 1.35, { fontWeight: 600 }));
      } else if (block.kind === "paragraph") {
        const lines = wrapTextureText(block.text, bodyWidth, BODY_FONT, wireMeasure);
        for (const line of lines) {
          if (line.trim() === "" && !block.text.trim()) continue;
          raw.push(rawLine(line, "paragraph", BODY_FONT, "sans", BODY_FONT * BODY_LINE_HEIGHT, { fontWeight: 400 }));
        }
      } else if (block.kind === "list") {
        const indent = 12;
        const marker = ""; // marker 单独画成装饰线/字符，保留原内容文本
        const itemText = block.text;
        const lines = wrapTextureText(itemText, bodyWidth - indent - 12, BODY_FONT, wireMeasure);
        lines.forEach((line, index) => {
          raw.push(rawLine((index === 0 ? "• " : "  ") + marker + line, "list", BODY_FONT, "sans", BODY_FONT * BODY_LINE_HEIGHT, { fontWeight: 400, xOffset: indent, accentToken: "text-muted" }));
        });
      } else if (block.kind === "quote") {
        const lines = wrapTextureText(block.text, bodyWidth - 12, BODY_FONT, wireMeasure);
        for (const line of lines) raw.push(rawLine(line, "quote", BODY_FONT, "serif", BODY_FONT * BODY_LINE_HEIGHT, { fontWeight: 400, xOffset: 12, accentToken: "border-strong" }));
      } else if (block.kind === "code") {
        const language = block.language || "代码";
        raw.push(rawLine(language, "meta", META_FONT, "mono", META_FONT * 1.6, { fontWeight: 400, backgroundToken: "bg-inset", colorToken: "text-muted", xOffset: 8, rowHeight: META_FONT * 1.6 }));
        const text = String(block.text ?? "").replace(/\r/g, "");
        const lines = wrapTextureText(text, bodyWidth - 16, CODE_FONT, wireMeasure);
        for (const line of lines) raw.push(rawLine(line, "code", CODE_FONT, "mono", CODE_FONT * CODE_LINE_HEIGHT, { fontWeight: 400, xOffset: 8, backgroundToken: "bg-inset" }));
      } else if (block.kind === "link") {
        const lines = wrapTextureText(block.text || block.href || "", bodyWidth, BODY_FONT, wireMeasure);
        for (const line of lines) raw.push(rawLine(line, "link", BODY_FONT, "sans", BODY_FONT * 1.5, { fontWeight: 400 }));
        if (block.href && block.href !== block.text) {
          const hrefLines = wrapTextureText(block.href, bodyWidth, META_FONT, wireMeasure);
          for (const line of hrefLines) raw.push(rawLine(line, "meta", META_FONT, "mono", META_FONT * 1.5, { fontWeight: 400 }));
        }
      } else if (block.kind === "table") {
        // 表格按真实行/列文本排版（低倍不构建 HTML 重型表组件）；单元格以分隔符保真隔开。
        for (const row of block.rows ?? []) {
          const line = row.join(" │ ");
          const wrapped = wrapTextureText(line, bodyWidth, CODE_FONT, wireMeasure);
          for (const item of wrapped) raw.push(rawLine(item, "paragraph", CODE_FONT, "sans", CODE_FONT * 1.55, { fontWeight: 400, colorToken: "text-secondary" }));
        }
      }
    }
    // 空卡 / 空内容：中性真实提示，不造假内容；文件卡保持留白。
    if (!raw.slice(headerRows).length) {
      if (isText || isReply) raw.push(rawLine("（还没有内容）", "meta", META_FONT, "sans", META_FONT * 1.6, { fontWeight: 400 }));
      else if (isFile) {
        const block = attachmentBlock(meta);
        if (!cardAttachmentId(meta, kind)) raw.push(rawLine("未关联附件", "meta", META_FONT, "sans", META_FONT * 1.6, { fontWeight: 400 }));
      } else if (!isUrl && !isCode) raw.push(rawLine("（还没有内容）", "meta", META_FONT, "sans", META_FONT * 1.6, { fontWeight: 400 }));
    }
  }

  // ---- 位置：头部固定，正文从 header 下方起；超过 maxLines 后停止（其余被 card-body clip 裁掉）。 ----
  const lines: TextTextureLine[] = [];
  let cursorY = CARD_PAD;
  const footerHeight = META_FONT * META_LINE_HEIGHT;
  const footerTop = Math.max(0, height - CARD_PAD - footerHeight);
  const limitY = Math.min(height, footerTop - 2);
  let emitted = 0;
  for (let index = 0; index < raw.length && emitted < maxLines; index += 1) {
    const line = raw[index];
    if (!line) continue;
    const isHeader = index < headerRows;
    const lineHeight = line.rowHeight ?? line.lineHeight;
    if (!isHeader && cursorY + lineHeight > limitY + 0.01) break;
    const x = CARD_PAD + (line.xOffset ?? 0);
    const maxTextWidth = Math.max(1, width - CARD_PAD - x);
    let measured = measureText(line.text, line.fontSize, line.fontWeight ?? 400, line.fontFamily);
    if (!Number.isFinite(measured) || measured < 0) measured = estimateTextWidth(line.text, line.fontSize);
    const textWidth = Math.min(maxTextWidth, Math.max(line.fontSize, measured));
    const barHeight = textureHeight(line.fontSize, line.role);
    const entry: TextTextureLine = {
      x, y: cursorY,
      width: textWidth, height: Math.min(lineHeight, Math.max(barHeight, 1)),
      role: line.role, colorToken: line.colorToken, text: line.text,
      fontSize: line.fontSize, fontFamily: line.fontFamily, fontWeight: line.fontWeight ?? 400,
    };
    if (line.backgroundToken) entry.backgroundToken = line.backgroundToken;
    if (line.accentToken) entry.accentToken = line.accentToken;
    lines.push(entry);
    emitted += 1;
    cursorY += lineHeight;
    if (!isHeader && index + 1 < raw.length && raw[index + 1] && raw[index + 1].backgroundToken !== raw[index].backgroundToken) {
      cursorY += 4;
    }
  }
  // 列表 / 引用的强调线以独立 accent 线表达（仍绑定真实块，不是固定灰条）。
  // 已通过 role 与 accentToken 标识；painter 在行左侧绘制 3px 竖线。
  if (!folded && lines.length && footerTop > CARD_PAD + 4) {
    // meta 元信息：真实的更新时间 / kind（不造假数据）。
    const stamp = String(card.updatedAt ?? "").slice(0, 10);
    const metaText = [kindLabelFor(kind, meta), stamp].filter(Boolean).join(" · ");
    if (metaText && footerTop >= cursorY - 0.5) {
      rawLine(metaText, "meta", META_FONT, "mono", footerHeight, { fontWeight: 400 });
      lines.push({
        x: CARD_PAD, y: footerTop, width: Math.min(innerWidth, measureText(metaText, META_FONT, 400, "mono")),
        height: Math.min(footerHeight, Math.max(textureHeight(META_FONT, "meta"), 1)),
        role: "meta", colorToken: "text-muted", text: metaText, fontSize: META_FONT, fontFamily: "mono", fontWeight: 400,
      });
    }
  }

  const attachmentBlockRaw = attachmentBlock(meta);
  const attachmentId = isFile ? (cardAttachmentId(meta, kind) || (typeof attachmentBlockRaw?.attachmentId === "string" ? attachmentBlockRaw.attachmentId : "")) : "";
  const image = attachmentId ? { attachmentId, version: attachmentVersionFromMeta(meta) || "0" } : null;
  return {
    boardId, cardId: card.id, version: cardVisualVersion(card), width, height, lines,
    kind, title, canvasToken: "canvas", surfaceToken: "surface", borderToken: kind === "reply" ? "link" : "borderSubtle",
    image, folded, hidden: Boolean(card.hidden), bodyTop: contentStartY, radius: CARD_FRAME_RADIUS,
  };
}

function formatBytes(bytes: number): string {
  if (bytes < 1024) return bytes + " B";
  if (bytes < 1024 * 1024) return (bytes / 1024).toFixed(1) + " KB";
  if (bytes < 1024 * 1024 * 1024) return (bytes / (1024 * 1024)).toFixed(1) + " MB";
  return (bytes / (1024 * 1024 * 1024)).toFixed(1) + " GB";
}

function kindLabelFor(kind: string, meta: Record<string, unknown>): string {
  if (kind === "text") return "文字卡";
  if (kind === "reply") return "QIO 结果";
  if (kind === "file") return safeMetaString(meta, "mediaKind") || "文件";
  if (kind === "code") return "代码";
  if (kind === "url") return "网址";
  return kind;
}