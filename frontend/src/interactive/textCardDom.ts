/**
 * 文字卡编辑面的 DOM ↔ markdown 子集（唯一实现）。
 *
 * 立场（契约 2026-10-12 §1.3 / 本轮返修）：
 * - 编辑面是**一个持续挂载的 contenteditable**，不是 textarea，也不是“预览层”；
 * - 行内 `**粗**` / `*斜*` / `~~删~~` / 反引号代码 渲染成 strong / em / del / code，
 *   正文字面**不出现**这些标记字符；块级标记（`## ` / `- ` / `> ` / 围栏 /
 *   `[label](url)`）保留字面文本，优先保证代码缩进、空行与旧数据逐字保真；
 * - 渲染只用 `createElement` / `createTextNode`：**绝不**把用户输入当 HTML 解析；
 * - 序列化按“根节点每个子元素 = 一行”的受控结构还原标记，行数 / 空行 / 末尾换行精确；
 * - 选区与正文偏移的双向映射和序列化共用同一套规则，格式动作只作用于真实选区。
 *
 * 纯 DOM 工具：不依赖 Vue、不读写 store；组件与测试都只消费这里的实现（判断只有一份）。
 */
import { FENCE } from "./textCard";

export type InlineFormatKind = "strong" | "em" | "del" | "code";

interface MarkerSpec {
  kind: InlineFormatKind;
  open: string;
  close: string;
  tag: string;
}

const MARKERS: Record<InlineFormatKind, MarkerSpec> = {
  strong: { kind: "strong", open: "**", close: "**", tag: "strong" },
  em: { kind: "em", open: "*", close: "*", tag: "em" },
  del: { kind: "del", open: "~~", close: "~~", tag: "del" },
  code: { kind: "code", open: "`", close: "`", tag: "code" },
};

export function markerOf(kind: InlineFormatKind): MarkerSpec {
  return MARKERS[kind];
}

/** 行内标记的匹配顺序：先认更长的标记，单独的一个星号才是斜体。 */
const MATCH_ORDER: readonly InlineFormatKind[] = ["strong", "del", "code", "em"];

/** HTML 转义：只在 execCommand('insertHTML') 这条浏览器原生路径上使用。 */
export function escapeHtml(raw: string): string {
  return String(raw ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

/**
 * 文本节点的真实字符。
 *
 * contentEditable 在行尾 / 连续空格处常把空格写成 NBSP（\u00a0，显示一样但提交内容会变）。
 * 序列化与偏移映射都按普通空格读它（长度仍是 1，偏移不变）——旧数据与代码缩进因此逐字保真。
 */
function textOf(node: Text): string {
  return node.data.replace(/\u00a0/g, " ");
}

/** 元素代表的格式（标签或等价的内联样式）；普通元素返回 null。 */
export function inlineKindOf(element: Element | null | undefined): InlineFormatKind | null {
  if (!element || element.nodeType !== 1) return null;
  const tag = element.nodeName;
  if (tag === "STRONG" || tag === "B") return "strong";
  if (tag === "EM" || tag === "I") return "em";
  if (tag === "DEL" || tag === "S" || tag === "STRIKE") return "del";
  if (tag === "CODE") return "code";
  // 浏览器原生 execCommand 在部分环境下写 `span style="font-weight:bold"`：
  // 仍按同一份格式口径识别（绝不让“看得见但序列化丢了”的状态出现）。
  const style = (element as HTMLElement).style;
  if (style) {
    const weight = String(style.fontWeight || "").trim();
    if (weight === "bold" || (Number(weight) >= 600 && weight !== "")) return "strong";
    if (String(style.fontStyle || "").trim() === "italic") return "em";
    const decoration = String(style.textDecoration || "") + " " + String(style.textDecorationLine || "");
    if (decoration.includes("line-through")) return "del";
  }
  return null;
}

function matchMarkerAt(source: string, at: number): MarkerSpec | null {
  for (const kind of MATCH_ORDER) {
    const spec = MARKERS[kind];
    if (!source.startsWith(spec.open, at)) continue;
    if (kind === "em" && source[at + 1] === "*") continue;
    return spec;
  }
  return null;
}

/** 找到闭合标记：斜体跳过 `**` 里的单星，避免把加粗的边界当成斜体结尾。 */
function findClosing(source: string, from: number, kind: InlineFormatKind): number {
  if (kind === "em") {
    for (let i = from; i < source.length; i += 1) {
      if (source[i] !== "*") continue;
      if (source[i - 1] === "*" || source[i + 1] === "*") continue;
      return i;
    }
    return -1;
  }
  return source.indexOf(MARKERS[kind].close, from);
}

/**
 * 把一行 markdown 文本渲染进 parent：识别行内格式，其余字符原样成为文本节点。
 * 空内容 / 未闭合标记 / 中间的空标记都保持字面文本 —— 序列化时逐字还原。
 */
export function appendInlineMarkdown(parent: Node, source: string): void {
  const text = String(source ?? "");
  const doc = parent.ownerDocument ?? document;
  let buffer = "";
  let at = 0;
  const flush = () => {
    if (!buffer) return;
    parent.appendChild(doc.createTextNode(buffer));
    buffer = "";
  };
  while (at < text.length) {
    const spec = matchMarkerAt(text, at);
    if (spec) {
      const close = findClosing(text, at + spec.open.length, spec.kind);
      if (close !== -1 && close > at + spec.open.length) {
        flush();
        const element = doc.createElement(spec.tag);
        const inner = text.slice(at + spec.open.length, close);
        // 行内代码里的字符是代码正文：不再解析第二层标记（markdown 口径）。
        if (spec.kind === "code") element.textContent = inner;
        else appendInlineMarkdown(element, inner);
        parent.appendChild(element);
        at = close + spec.close.length;
        continue;
      }
    }
    buffer += text[at];
    at += 1;
  }
  flush();
}

function isFenceLine(line: string): boolean {
  return line.startsWith(FENCE);
}

/**
 * 按行渲染受控节点：根节点下每个 `div.line` 就是一行（含空行 / 末尾空行）。
 * 围栏行与围栏内的内容整行按字面文本渲染（代码缩进与标记字符逐字保真）。
 */
export function renderEditorText(root: HTMLElement, text: string): void {
  const doc = root.ownerDocument ?? document;
  const lines = String(text ?? "").split("\n");
  const fragment = doc.createDocumentFragment();
  let inFence = false;
  lines.forEach((line, index) => {
    const fence = isFenceLine(line);
    const literal = inFence || fence;
    const row = doc.createElement("div");
    row.className = "line";
    row.setAttribute("data-line", String(index));
    if (literal) {
      if (line.length) row.appendChild(doc.createTextNode(line));
    } else {
      appendInlineMarkdown(row, line);
    }
    // 空行必须有一个 BR，否则浏览器里这一行没有高度、点不到（序列化时它仍是空串）。
    if (!row.firstChild) row.appendChild(doc.createElement("br"));
    fragment.appendChild(row);
    if (fence) inFence = !inFence;
  });
  root.replaceChildren(fragment);
}

// ---------------------------------------------------------------------------
// DOM → markdown
// ---------------------------------------------------------------------------

const LINE_TAGS = new Set(["DIV", "P", "LI", "SECTION", "ARTICLE", "BLOCKQUOTE", "PRE", "H1", "H2", "H3", "H4", "H5", "H6"]);

function isLineElement(node: Node): boolean {
  return node.nodeType === 1 && LINE_TAGS.has((node as Element).nodeName);
}

/** 空行：没有子节点，或只有一个占位 BR（浏览器里空行的标准形状）。 */
function isBlankLineElement(element: HTMLElement): boolean {
  const children = element.childNodes;
  if (children.length === 0) return true;
  return children.length === 1 && children[0].nodeName === "BR";
}

function serializeInlineChildren(parent: Node, active: ReadonlySet<InlineFormatKind>): string {
  let out = "";
  parent.childNodes.forEach((child) => {
    if (child.nodeType === 3) {
      out += textOf(child as Text);
      return;
    }
    if (child.nodeType !== 1) return;
    const element = child as HTMLElement;
    if (element.nodeName === "BR") {
      out += "\n";
      return;
    }
    out += serializeInlineElement(element, active);
  });
  return out;
}

function serializeInlineElement(element: HTMLElement, active: ReadonlySet<InlineFormatKind>): string {
  const kind = inlineKindOf(element);
  if (kind && !active.has(kind)) {
    const next = new Set(active);
    next.add(kind);
    const inner = serializeInlineChildren(element, next);
    // 空元素不写出一对空标记：用户没输入内容时正文不该凭空多出 `****`。
    if (!inner) return "";
    return MARKERS[kind].open + inner + MARKERS[kind].close;
  }
  return serializeInlineChildren(element, active);
}

function serializeRootChild(node: Node): string {
  if (node.nodeType === 3) return textOf(node as Text);
  if (node.nodeType !== 1) return "";
  const element = node as HTMLElement;
  if (element.nodeName === "BR") return "";
  if (isBlankLineElement(element)) return "";
  if (isLineElement(element)) return serializeInlineChildren(element, new Set());
  return serializeInlineElement(element, new Set());
}

/**
 * 编辑面 → markdown 文本。
 *
 * 根节点每个子元素 = 一行（浏览器回车产生的 div / p 同样是行），行间用一个换行连接：
 * 行数、空行、末尾换行因此精确 —— `renderEditorText` 与它是同一套口径。
 */
export function serializeEditorText(root: HTMLElement): string {
  const children = Array.from(root.childNodes);
  if (!children.length) return "";
  return children.map((node) => serializeRootChild(node)).join("\n");
}

// ---------------------------------------------------------------------------
// 选区 ↔ 正文偏移（与序列化共用同一套规则）
// ---------------------------------------------------------------------------

function serializedLength(root: HTMLElement): number {
  return serializeEditorText(root).length;
}

function rootBoundaryOffset(root: HTMLElement, offset: number): number {
  const count = root.childNodes.length;
  if (!count) return 0;
  const limit = Math.max(0, Math.min(count, offset));
  let total = 0;
  for (let i = 0; i < limit; i += 1) total += serializeRootChild(root.childNodes[i]).length + 1;
  // 最后一个子节点后面没有分隔换行（字符串是 join 出来的，不是拼一个尾随分隔符）。
  if (limit >= count) total -= 1;
  return Math.max(0, total);
}

/** 元素内部某个子索引之前已经序列化了多少字符（含自身标记）。 */
function prefixLengthOfChildren(element: HTMLElement, childIndex: number, active: ReadonlySet<InlineFormatKind>): number {
  if (isBlankLineElement(element)) return 0;
  let total = 0;
  const limit = Math.max(0, Math.min(element.childNodes.length, childIndex));
  for (let i = 0; i < limit; i += 1) {
    const child = element.childNodes[i];
    if (child.nodeType === 3) total += textOf(child as Text).length;
    else if (child.nodeType === 1) total += serializeInlineElement(child as HTMLElement, active).length;
  }
  return total;
}

/** 目标点距离所在子树开头多少个“序列化字符”。 */
function offsetWithinSerialized(
  node: Node,
  target: Node,
  targetOffset: number,
  active: ReadonlySet<InlineFormatKind>,
): number {
  if (node === target) {
    if (node.nodeType === 3) return targetOffset;
    if (node.nodeType === 1) {
      const element = node as HTMLElement;
      if (isBlankLineElement(element)) return 0;
      let total = 0;
      const limit = Math.max(0, Math.min(element.childNodes.length, targetOffset));
      for (let i = 0; i < limit; i += 1) {
        const child = element.childNodes[i];
        if (child.nodeType === 3) total += textOf(child as Text).length;
        else if (child.nodeType === 1) total += serializeInlineElement(child as HTMLElement, active).length;
      }
      return total;
    }
    return 0;
  }
  if (node.nodeType !== 1) return 0;
  const element = node as HTMLElement;
  if (element.nodeName === "BR") return 0;
  let total = 0;
  for (const child of Array.from(element.childNodes)) {
    if (child === target || (child.nodeType === 1 && (child as Element).contains(target))) {
      let open = 0;
      let childActive = active;
      if (child.nodeType === 1) {
        const kind = inlineKindOf(child as Element);
        if (kind && !active.has(kind)) {
          open = MARKERS[kind].open.length;
          const next = new Set(active);
          next.add(kind);
          childActive = next;
        }
      }
      return total + open + offsetWithinSerialized(child, target, targetOffset, childActive);
    }
    if (child.nodeType === 3) total += textOf(child as Text).length;
    else if (child.nodeType === 1) total += serializeInlineElement(child as HTMLElement, active).length;
  }
  return total;
}

/** 选区端点 → 正文偏移。端点不在编辑面里时返回 null（调用方不猜）。 */
export function offsetOfPoint(root: HTMLElement, node: Node, offset: number): number | null {
  if (node === root) return rootBoundaryOffset(root, offset);
  let index = -1;
  for (let i = 0; i < root.childNodes.length; i += 1) {
    const child = root.childNodes[i];
    if (child === node || (child.nodeType === 1 && (child as Element).contains(node))) {
      index = i;
      break;
    }
  }
  if (index < 0) return null;
  let base = 0;
  for (let i = 0; i < index; i += 1) base += serializeRootChild(root.childNodes[i]).length + 1;
  const child = root.childNodes[index];
  return base + offsetWithinSerialized(child, node, offset, new Set());
}

/** 当前编辑面里的选区（正文偏移）。选区在别的控件里时返回 null。 */
export function editorSelectionOffsets(root: HTMLElement): { start: number; end: number } | null {
  const selection = typeof window !== "undefined" ? window.getSelection() : null;
  if (!selection || !selection.rangeCount) return null;
  const range = selection.getRangeAt(0);
  const startNode = range.startContainer;
  const endNode = range.endContainer;
  if (!root.contains(startNode) || !root.contains(endNode)) return null;
  const start = offsetOfPoint(root, startNode, range.startOffset);
  const end = offsetOfPoint(root, endNode, range.endOffset);
  if (start === null || end === null) return null;
  return { start: Math.min(start, end), end: Math.max(start, end) };
}

/** 正文偏移 → DOM 点（与 serializeEditorText 同一套口径）。 */
export function pointAtOffset(root: HTMLElement, offset: number): { node: Node; offset: number } | null {
  const total = serializedLength(root);
  let remaining = Math.max(0, Math.min(total, Number.isFinite(offset) ? offset : 0));
  const children = Array.from(root.childNodes);
  if (!children.length) return { node: root, offset: 0 };
  for (let i = 0; i < children.length; i += 1) {
    const child = children[i];
    const piece = serializeRootChild(child);
    // 行尾与下一行行首是相邻字符（偏移差 1）：offset == base_i + len_i 就是“这一行行尾”，
    // offset == base_{i+1} 才是“下一行行首”——先到先得，不能把分隔换行算进行尾。
    if (remaining <= piece.length) return pointWithinRootChild(child, remaining);
    const hasSeparator = i < children.length - 1;
    remaining -= piece.length;
    if (hasSeparator) remaining -= 1;
  }
  return { node: root, offset: children.length };
}

function pointWithinRootChild(child: Node, position: number): { node: Node; offset: number } {
  if (child.nodeType === 3) return { node: child, offset: position };
  if (child.nodeType !== 1) return { node: child, offset: 0 };
  const element = child as HTMLElement;
  if (isBlankLineElement(element)) return { node: element, offset: 0 };
  return locateInlinePoint(element, position, new Set());
}

function locateInlinePoint(
  element: HTMLElement,
  position: number,
  active: ReadonlySet<InlineFormatKind>,
): { node: Node; offset: number } {
  if (isBlankLineElement(element)) return { node: element, offset: 0 };
  let remaining = position;
  for (let i = 0; i < element.childNodes.length; i += 1) {
    const child = element.childNodes[i];
    if (child.nodeType === 3) {
      const length = textOf(child as Text).length;
      if (remaining <= length) return { node: child, offset: remaining };
      remaining -= length;
      continue;
    }
    if (child.nodeType !== 1) continue;
    const node = child as HTMLElement;
    if (node.nodeName === "BR") {
      if (remaining <= 0) return { node: element, offset: i };
      remaining -= 1;
      continue;
    }
    const kind = inlineKindOf(node);
    const marked = Boolean(kind) && !active.has(kind as InlineFormatKind);
    const open = marked ? MARKERS[kind as InlineFormatKind].open.length : 0;
    const close = marked ? MARKERS[kind as InlineFormatKind].close.length : 0;
    const piece = serializeInlineElement(node, active);
    const innerLength = Math.max(0, piece.length - open - close);
    // remaining < open：落在开始标记中间（DOM 里没有这个可放置点），贴到元素前；
    // remaining === open 是“内容起点”，必须继续走进元素，否则选在格式开头会退到标记前。
    if (remaining < open) return { node: element, offset: i };
    const inside = remaining - open;
    if (inside <= innerLength) {
      const nextActive = marked ? new Set([...active, kind as InlineFormatKind]) : active;
      return locateInlinePoint(node, inside, nextActive);
    }
    remaining -= piece.length;
  }
  return { node: element, offset: element.childNodes.length };
}

/** 把选区放回正文偏移（焦点由调用方负责）。 */
export function setEditorSelection(root: HTMLElement, start: number, end: number): void {
  const from = pointAtOffset(root, Math.min(start, end));
  const to = pointAtOffset(root, Math.max(start, end));
  if (!from || !to) return;
  const range = root.ownerDocument.createRange();
  try {
    range.setStart(from.node, from.offset);
    range.setEnd(to.node, to.offset);
  } catch {
    return;
  }
  const selection = window.getSelection();
  if (!selection) return;
  selection.removeAllRanges();
  selection.addRange(range);
}

/** 把一段 Range 设为当前选区（格式化动作后保持用户选区用）。 */
export function setWindowSelectionRange(range: Range): void {
  const selection = window.getSelection();
  if (!selection) return;
  selection.removeAllRanges();
  selection.addRange(range);
}
