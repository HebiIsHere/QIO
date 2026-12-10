/**
 * 成果卡原位编辑的 Markdown ↔ 已排版 DOM（唯一实现）。
 *
 * 和 TextCardEditor 的 Markdown 子集不同：成果卡的正文是完整 GFM —— 标题、嵌套列表、
 * 引用、表格、带语言的代码块都可能在。因此这里不把整篇正文压成纯文本，而是：
 *
 *   1. 用与 MarkdownContent 同一条 remark/GFM 管线解析原始 Markdown；
 *   2. 按**顶层块**渲染成可编辑的语义 DOM（h1 / p / ul / blockquote / table / pre）；
 *   3. 用户改哪一块，就只把那一块重新序列化成 Markdown，替换原文里对应的源码区间。
 *
 * 这样未编辑的块逐字不动（链接地址、表头、代码语言、缩进都在原文里），也不会把
 * 渲染后的 HTML 写回 card.content。DOM 就是编辑面：输入时不重建整块 DOM，光标、
 * 选区、中文输入法与浏览器原生撤销都留给 contenteditable 自己。
 *
 * 纯函数/纯 DOM 工具，不依赖 Vue、不读写 store。
 */
import { isSafeExternalUrl } from "../utils/externalLink";
import { parseMarkdownTree } from "../utils/markdownTree";

/** 顶层块在原文里的源码区间：用户改这一块时只替换这里。 */
export interface ReplyBlockMeta {
  index: number;
  start: number;
  end: number;
  type: string;
}

export interface ReplyDocument {
  html: string;
  blocks: ReplyBlockMeta[];
}

const FENCE = "\u0060\u0060\u0060";

function escapeHtml(text: string): string {
  return String(text ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function escapeAttr(text: string): string {
  return escapeHtml(text).replace(/\n/g, "&#10;");
}

/** 行内纯文本：保留字符本身；只把 contenteditable 常见的 NBSP 还原成普通空格。 */
function textOf(text: string): string {
  return String(text ?? "").replace(/\u00a0/g, " ");
}

function inlineHtml(children: any[] | undefined): string {
  return (children ?? []).map(renderInlineNode).join("");
}

function renderInlineNode(node: any): string {
  switch (node?.type) {
    case "text":
      return escapeHtml(textOf(node.value ?? ""));
    case "strong":
      return "<strong>" + inlineHtml(node.children) + "</strong>";
    case "emphasis":
      return "<em>" + inlineHtml(node.children) + "</em>";
    case "delete":
      return "<del>" + inlineHtml(node.children) + "</del>";
    case "inlineCode":
      return '<code class="inline" spellcheck="false">' + escapeHtml(node.value ?? "") + "</code>";
    case "break":
      return "<br />";
    case "link": {
      const url = typeof node.url === "string" ? node.url : "";
      const title = typeof node.title === "string" ? node.title : "";
      const safe = isSafeExternalUrl(url);
      // 编辑态不产生可导航的 <a>：点链接文字只是把光标放进去，不打开外链。
      return (
        '<span class="reply-edit-link' + (safe ? "" : " is-blocked") + '"' +
        ' data-href="' + escapeAttr(url) + '"' +
        (title ? ' data-link-title="' + escapeAttr(title) + '"' : "") +
        ' role="link" title="' + escapeAttr(safe ? url : "已阻止不安全的链接：" + url) + '">' +
        inlineHtml(node.children) +
        "</span>"
      );
    }
    case "image": {
      const alt = node.alt ?? "图片";
      return (
        '<span class="reply-edit-image" data-src="' + escapeAttr(node.url ?? "") +
        '" data-alt="' + escapeAttr(alt) + '">[' + escapeHtml(alt) + "]</span>"
      );
    }
    case "textDirective":
    case "leafDirective":
    case "containerDirective":
      return inlineHtml(node.children ?? []);
    case "html":
      // 阅读态本来就不执行原始 HTML；编辑态同样只把它当文字显示。
      return '<span class="reply-edit-html">' + escapeHtml(node.value ?? "") + "</span>";
    case "footnoteReference":
      return "[" + escapeHtml(node.label ?? "") + "]";
    default:
      if (Array.isArray(node?.children)) return inlineHtml(node.children);
      if (typeof node?.value === "string") return escapeHtml(textOf(node.value));
      return "";
  }
}

function renderBlocks(children: any[] | undefined, depth = 0): string {
  return (children ?? []).map((node) => renderBlockNode(node, depth)).join("");
}

function renderBlockNode(node: any, depth = 0): string {
  switch (node?.type) {
    case "heading": {
      const level = Math.max(1, Math.min(6, Number(node.depth) || 2));
      return "<h" + level + ">" + inlineHtml(node.children) + "</h" + level + ">";
    }
    case "paragraph":
      return "<p>" + inlineHtml(node.children) + "</p>";
    case "blockquote": {
      const inner = renderBlocks(node.children, depth + 1);
      return "<blockquote>" + (inner || "<p><br /></p>") + "</blockquote>";
    }
    case "list":
      return renderList(node);
    case "code":
      return renderCodeBlock(node);
    case "thematicBreak":
      return '<hr contenteditable="false" />';
    case "table":
      return renderTable(node);
    case "html":
      return '<p class="reply-edit-html">' + escapeHtml(node.value ?? "") + "</p>";
    default:
      if (Array.isArray(node?.children) && node.children.length) {
        return "<p>" + inlineHtml(node.children) + "</p>";
      }
      if (typeof node?.value === "string") return "<p>" + escapeHtml(textOf(node.value)) + "</p>";
      return "";
  }
}

function renderList(node: any): string {
  const tag = node.ordered ? "ol" : "ul";
  const items = node.children ?? [];
  const task = items.some((item: any) => typeof item?.checked === "boolean");
  const attrs: string[] = ['class="' + (task ? "contains-task-list" : "") + '"'];
  if (node.ordered) {
    const start = Number(node.start);
    attrs.push('data-start="' + (Number.isFinite(start) && start > 0 ? start : 1) + '"');
  } else {
    attrs.push('data-marker="-"');
  }
  const rendered = items.map((item: any) => renderListItem(item)).join("");
  return "<" + tag + " " + attrs.join(" ") + ">" + rendered + "</" + tag + ">";
}

function renderListItem(node: any): string {
  const children = node.children ?? [];
  const checked = typeof node.checked === "boolean" ? node.checked : null;
  const attrs: string[] = [];
  if (checked !== null) {
    attrs.push('class="task-list-item"');
    attrs.push('data-task="' + (checked ? "checked" : "unchecked") + '"');
  }
  const checkbox =
    checked !== null
      ? '<input class="task-checkbox" type="checkbox" disabled contenteditable="false"' +
        (checked ? " checked" : "") +
        ' aria-label="' + (checked ? "已完成" : "未完成") + '" />'
      : "";
  const body: string[] = [];
  children.forEach((child: any, index: number) => {
    if (child?.type === "paragraph") {
      // 紧凑列表的第一段直接放在 li 里；后面的段落仍保留段落结构。
      body.push(index === 0 ? inlineHtml(child.children) : "<p>" + inlineHtml(child.children) + "</p>");
      return;
    }
    if (child?.type === "list") {
      body.push(renderList(child));
      return;
    }
    body.push(renderBlockNode(child));
  });
  return "<li " + attrs.join(" ") + ">" + checkbox + body.join("") + "</li>";
}

function renderCodeBlock(node: any): string {
  const lang = typeof node.lang === "string" ? node.lang : "";
  const meta = typeof node.meta === "string" ? node.meta : "";
  return (
    '<div class="code-block" data-lang="' + escapeAttr(lang) + '"' +
    (meta ? ' data-code-meta="' + escapeAttr(meta) + '"' : "") + ">" +
    '<button class="code-copy" type="button" contenteditable="false" aria-label="复制代码">复制</button>' +
    '<pre><code class="hljs" spellcheck="false">' + escapeHtml(node.value ?? "") + "</code></pre>" +
    "</div>"
  );
}

function renderTable(node: any): string {
  const rows = node.children ?? [];
  const align: (string | null)[] = Array.isArray(node.align) ? node.align : [];
  const headerRow = rows[0]?.children ?? [];
  const bodyRows = rows.slice(1);
  const label = (cell: any, i: number) => {
    const text = (cell?.children ?? [])
      .map((child: any) => (child?.type === "text" ? child.value : inlineHtml([child])))
      .join("")
      .replace(/<[^>]*>/g, "")
      .replace(/\s+/g, " ")
      .trim();
    return text || "列" + (i + 1);
  };
  const head = headerRow
    .map((cell: any, i: number) => {
      const alignment = align[i] ?? "";
      return (
        '<th scope="col" data-col="' + (i + 1) + '" data-label="' + escapeAttr(label(cell, i)) + '"' +
        (alignment ? ' data-align="' + alignment + '"' : "") + ">" +
        inlineHtml(cell.children) + "</th>"
      );
    })
    .join("");
  const body = bodyRows
    .map((row: any) => {
      const cells = (row.children ?? [])
        .map((cell: any, i: number) => {
          const alignment = align[i] ?? "";
          return (
            '<td data-col="' + (i + 1) + '" data-label="' + escapeAttr(label(cell, i)) + '"' +
            (alignment ? ' data-align="' + alignment + '"' : "") + ">" +
            inlineHtml(cell.children) + "</td>"
          );
        })
        .join("");
      return "<tr>" + cells + "</tr>";
    })
    .join("");
  return (
    '<div class="table-wrap qio-table-wrap" data-qio-table="1" data-qio-fit data-mode="table"' +
    ' data-reply-table="1" data-align="' + align.map((item) => item ?? "").join(",") + '"' +
    ' data-cols="' + headerRow.length + '" data-rows="' + bodyRows.length + '">' +
    '<table class="qio-table"><thead><tr>' + head + "</tr></thead><tbody>" + body + "</tbody></table></div>"
  );
}

function wrapBlock(node: any, index: number, start: number, end: number): string {
  return (
    '<div class="reply-block" data-reply-block="' + index + '"' +
    ' data-block-type="' + escapeAttr(node?.type ?? "unknown") + '"' +
    ' data-block-start="' + start + '" data-block-end="' + end + '">' +
    renderBlockNode(node) +
    "</div>"
  );
}

/** 原始 Markdown → 编辑面 HTML + 每个顶层块的源码区间。 */
export function renderReplyDocument(source: string): ReplyDocument {
  const raw = String(source ?? "");
  const tree = parseMarkdownTree(raw);
  const children: any[] = Array.isArray(tree?.children) ? tree.children : [];
  if (!children.length) {
    // 空正文也给一个可点击的空段落，并把源码区间固定为 [0,0]。
    return {
      blocks: [{ index: 0, start: 0, end: 0, type: "paragraph" }],
      html:
        '<div class="reply-block" data-reply-block="0" data-block-type="paragraph" data-block-start="0" data-block-end="0">' +
        '<p class="reply-empty-line"></p></div>',
    };
  }
  const blocks: ReplyBlockMeta[] = [];
  let cursor = 0;
  const html = children
    .map((node, index) => {
      const positionedStart = Number(node?.position?.start?.offset);
      const positionedEnd = Number(node?.position?.end?.offset);
      const start = Number.isFinite(positionedStart) ? positionedStart : cursor;
      const end = Number.isFinite(positionedEnd) ? positionedEnd : raw.length;
      cursor = Math.max(cursor, end);
      blocks.push({ index, start, end, type: node?.type ?? "unknown" });
      return wrapBlock(node, index, start, end);
    })
    .join("");
  return { html, blocks };
}

// ---------------------------------------------------------------------------
// DOM → Markdown：只序列化被改动的顶层块
// ---------------------------------------------------------------------------

/** 代码块 / 纯文本节点的真实字符（BR 与浏览器换行都还原成 \n），供复制与序列化共用。 */
export function replyPlainText(node: Node): string {
  return plainTextOf(node);
}

function plainTextOf(node: Node): string {
  if (node.nodeType === 3) return textOf((node as Text).data);
  if (node.nodeType !== 1) return "";
  const element = node as HTMLElement;
  if (element.nodeName === "BR") return "\n";
  let out = "";
  element.childNodes.forEach((child) => {
    out += plainTextOf(child);
  });
  // 浏览器在 contenteditable 的代码块里可能把每行写成 div；序列化时还原成换行。
  if ((element.nodeName === "DIV" || element.nodeName === "P") && out && !out.endsWith("\n")) {
    out += "\n";
  }
  return out;
}

function inlineCodeText(value: string): string {
  const text = String(value ?? "");
  const runs = text.match(/\u0060+/g) ?? [];
  const fence = "\u0060".repeat(Math.max(1, ...runs.map((run) => run.length + 1)));
  const pad = text.startsWith("\u0060") || text.endsWith("\u0060") || text.startsWith(" ") || text.endsWith(" ");
  return fence + (pad ? " " + text + " " : text) + fence;
}

function serializeInlineNode(node: Node, options: { table?: boolean } = {}): string {
  if (node.nodeType === 3) return textOf((node as Text).data);
  if (node.nodeType !== 1) return "";
  const element = node as HTMLElement;
  const tag = element.nodeName;
  if (tag === "BR") return options.table ? " " : "  \n";
  if (tag === "STRONG" || tag === "B") {
    const inner = serializeInlineChildren(element, options);
    return inner ? "**" + inner + "**" : "";
  }
  if (tag === "EM" || tag === "I") {
    const inner = serializeInlineChildren(element, options);
    return inner ? "*" + inner + "*" : "";
  }
  if (tag === "DEL" || tag === "S" || tag === "STRIKE") {
    const inner = serializeInlineChildren(element, options);
    return inner ? "~~" + inner + "~~" : "";
  }
  if (tag === "CODE") return inlineCodeText(plainTextOf(element));
  if (tag === "SPAN" && element.classList.contains("reply-edit-link")) {
    const label = serializeInlineChildren(element, options).replace(/\]/g, "\\]");
    const href = element.getAttribute("data-href") ?? "";
    const title = element.getAttribute("data-link-title") ?? "";
    return "[" + label + "](" + href + (title ? ' "' + title + '"' : "") + ")";
  }
  if (tag === "SPAN" && element.classList.contains("reply-edit-image")) {
    return "![" + (element.getAttribute("data-alt") ?? "") + "](" + (element.getAttribute("data-src") ?? "") + ")";
  }
  if (element.classList.contains("reply-edit-html")) return textOf(element.textContent ?? "");
  if (element.classList.contains("task-checkbox")) return "";
  if (tag === "DIV" || tag === "P") {
    // 浏览器在 contenteditable 里粘贴 / 回车可能插入 div；行内序列化时还原成换行，
    // 表格单元格里没有换行语义，改写成一个空格。
    const inner = serializeInlineChildren(element, options);
    if (!inner) return "";
    return options.table ? inner + " " : inner + "  \n";
  }
  return serializeInlineChildren(element, options);
}

function serializeInlineChildren(parent: Node, options: { table?: boolean } = {}): string {
  let out = "";
  parent.childNodes.forEach((child) => {
    out += serializeInlineNode(child, options);
  });
  return out;
}

function serializeParagraph(element: HTMLElement): string {
  const text = serializeInlineChildren(element);
  // 空段落（只有占位 BR / 空白）不写出一串空格：删空正文后保存的仍应是空正文。
  if (!text.replace(/\u00a0/g, " ").trim()) return "";
  // 末尾的硬换行（两个空格 + 换行）没有下一行可分隔，保存时收回。
  return text.replace(/\s+$/, "");
}

function serializeHeading(element: HTMLElement): string {
  const level = Math.max(1, Math.min(6, Number(element.tagName.slice(1)) || 1));
  const text = serializeInlineChildren(element).trimEnd();
  return "#".repeat(level) + " " + text;
}

function serializeBlockquote(element: HTMLElement): string {
  const inner = serializeChildBlocks(element).trim();
  if (!inner) return ">";
  return inner
    .split("\n")
    .map((line) => (line ? "> " + line : ">"))
    .join("\n");
}

function indentLines(text: string, spaces: number): string {
  const pad = " ".repeat(spaces);
  return text
    .split("\n")
    .map((line) => (line ? pad + line : line))
    .join("\n");
}

function serializeList(element: HTMLElement): string {
  const ordered = element.nodeName === "OL";
  const start = Math.max(1, Number(element.getAttribute("data-start")) || 1);
  const marker = element.getAttribute("data-marker") || "-";
  const items = Array.from(element.children).filter((child) => child.nodeName === "LI") as HTMLElement[];
  const lines: string[] = [];
  items.forEach((item, index) => {
    const prefix = ordered ? start + index + ". " : marker + " ";
    const task = item.getAttribute("data-task");
    const taskPrefix = task === "checked" ? "[x] " : task === "unchecked" ? "[ ] " : "";
    const text = serializeListItemText(item);
    lines.push(prefix + taskPrefix + text);
    // 子列表 / 续行的缩进不能小于列表标记宽度（有序列表 "1. " 是 3 格）。
    const indent = prefix.length;
    let firstParagraphSeen = false;
    Array.from(item.children).forEach((child) => {
      if (child.nodeName === "UL" || child.nodeName === "OL") {
        const nested = serializeList(child as HTMLElement);
        lines.push(indentLines(nested, indent));
        return;
      }
      if (child.nodeName === "P") {
        // 第一段是 li 的正文；后续段落按列表项的续行保留。
        if (!firstParagraphSeen) {
          firstParagraphSeen = true;
          return;
        }
        const extra = serializeParagraph(child as HTMLElement);
        if (extra) lines.push(indentLines(extra, indent));
        return;
      }
      if (child.nodeName === "PRE" || child.nodeName === "BLOCKQUOTE" || child.nodeName === "TABLE" ||
          (child as HTMLElement).classList?.contains("code-block") ||
          (child as HTMLElement).classList?.contains("table-wrap")) {
        const extra = serializeElement(child as HTMLElement);
        if (extra) lines.push(indentLines(extra, indent));
      }
    });
  });
  return lines.join("\n");
}

function serializeListItemText(item: HTMLElement): string {
  let out = "";
  let firstParagraphSeen = false;
  item.childNodes.forEach((child) => {
    if (child.nodeType === 3) {
      out += textOf((child as Text).data);
      return;
    }
    if (child.nodeType !== 1) return;
    const element = child as HTMLElement;
    if (element.classList.contains("task-checkbox")) return;
    if (element.nodeName === "P") {
      // 紧凑列表正文就在第一段里；后续段落由外面按续行处理，不能拼回同一行。
      if (!firstParagraphSeen) {
        firstParagraphSeen = true;
        out += serializeInlineChildren(element);
      }
      return;
    }
    if (element.nodeName === "UL" || element.nodeName === "OL" || element.nodeName === "PRE" ||
        element.nodeName === "BLOCKQUOTE" || element.nodeName === "TABLE") {
      return;
    }
    out += serializeInlineNode(element);
  });
  return out.trimEnd();
}

function serializeTable(element: HTMLElement): string {
  const table = element.nodeName === "TABLE" ? element : (element.querySelector("table") as HTMLTableElement | null);
  if (!table) return "";
  const wrapper = element.nodeName === "TABLE" ? element.parentElement : element;
  const aligns = (wrapper?.getAttribute("data-align") ?? "")
    .split(",")
    .map((item) => item.trim());
  const headerCells = Array.from(table.querySelectorAll("thead tr:first-child th")) as HTMLElement[];
  const bodyRows = Array.from(table.querySelectorAll("tbody tr")) as HTMLTableRowElement[];
  const cellText = (cell: HTMLElement) =>
    serializeInlineChildren(cell, { table: true }).replace(/\|/g, "\\|").replace(/\n+/g, " ").trim();
  const width = Math.max(
    headerCells.length,
    ...bodyRows.map((row) => row.children.length),
    aligns.filter(Boolean).length,
    1,
  );
  const rowLines: string[] = [];
  const header = Array.from({ length: width }, (_, i) => (headerCells[i] ? cellText(headerCells[i]) : ""));
  rowLines.push("| " + header.join(" | ") + " |");
  const delimiter = Array.from({ length: width }, (_, i) => {
    const align = aligns[i];
    if (align === "left") return ":---";
    if (align === "right") return "---:";
    if (align === "center") return ":---:";
    return "---";
  });
  rowLines.push("| " + delimiter.join(" | ") + " |");
  bodyRows.forEach((row) => {
    const cells = Array.from({ length: width }, (_, i) =>
      row.children[i] ? cellText(row.children[i] as HTMLElement) : "",
    );
    rowLines.push("| " + cells.join(" | ") + " |");
  });
  return rowLines.join("\n");
}

function serializeCode(element: HTMLElement): string {
  const block = element.classList.contains("code-block") ? element : element.closest(".code-block");
  const lang = block?.getAttribute("data-lang") ?? "";
  const meta = block?.getAttribute("data-code-meta") ?? "";
  const code = (element.querySelector("pre code") ?? element.querySelector("code") ?? element) as HTMLElement;
  let body = plainTextOf(code);
  // 围栏正文以换行结束只是围栏的写法；解析回 mdast 时结尾换行不属于 code.value。
  if (body.endsWith("\n")) body = body.slice(0, -1);
  return FENCE + lang + (meta ? " " + meta : "") + "\n" + body + (body.endsWith("\n") || body === "" ? "" : "\n") + FENCE;
}

function serializeElement(element: HTMLElement): string {
  const tag = element.nodeName;
  if (/^H[1-6]$/.test(tag)) return serializeHeading(element);
  if (tag === "P") return serializeParagraph(element);
  if (tag === "BLOCKQUOTE") return serializeBlockquote(element);
  if (tag === "UL" || tag === "OL") return serializeList(element);
  if (tag === "HR") return "---";
  if (tag === "PRE") return serializeCode(element);
  if (tag === "TABLE") return serializeTable(element);
  if (element.classList.contains("code-block")) return serializeCode(element);
  if (element.classList.contains("table-wrap")) return serializeTable(element);
  if (tag === "DIV" || tag === "SECTION" || tag === "ARTICLE") {
    const blocks = Array.from(element.children).filter((child) =>
      /^(H[1-6]|P|UL|OL|BLOCKQUOTE|PRE|TABLE|HR|DIV)$/.test(child.nodeName),
    ) as HTMLElement[];
    if (blocks.length) return blocks.map((child) => serializeElement(child)).filter(Boolean).join("\n\n");
  }
  return serializeInlineChildren(element);
}

function serializeChildBlocks(parent: HTMLElement): string {
  const blocks = Array.from(parent.children).filter((child) =>
    /^(H[1-6]|P|UL|OL|BLOCKQUOTE|PRE|TABLE|HR|DIV)$/.test(child.nodeName),
  ) as HTMLElement[];
  if (!blocks.length) return serializeParagraph(parent);
  return blocks.map((child) => serializeElement(child)).filter(Boolean).join("\n\n");
}

/**
 * 一个顶层块 DOM → Markdown。
 *
 * 只处理这一个块：调用方用它替换原文里该块的 [start,end)，其余源码一字不动。
 * 空段落返回空串（由调用方替换成空区间，不留下多余的 Markdown 标记）。
 */
export function serializeReplyBlock(block: HTMLElement): string {
  const children = Array.from(block.children).filter((child) =>
    /^(H[1-6]|P|UL|OL|BLOCKQUOTE|PRE|TABLE|HR|DIV)$/.test(child.nodeName),
  ) as HTMLElement[];
  if (!children.length) return serializeInlineChildren(block).trim() ? serializeInlineChildren(block).trim() : "";
  return children.map((child) => serializeElement(child)).filter(Boolean).join("\n\n");
}
