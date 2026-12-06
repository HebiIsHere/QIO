<!--
  统一文字卡编辑区（契约 2026-10-12 §1.3 / §1.6；本轮返修：正文即时可见格式）。

  立场：**一个连续编辑区**。整张卡片只在这里编辑 —— 正文、标题、列表、引用、代码、链接
  都是同一份 markdown 子集文本里的块，不切换控件、不弹子编辑器。

  硬约束（测试锁死）：
  - 编辑面是**一个持续挂载的 contenteditable**（不是 textarea，也不是覆盖层）：
    `**粗**` / `*斜*` / `~~删~~` / 行内代码渲染成 strong / em / del / code，
    正文字面不露这些标记字符；块级标记（## / - / > / 围栏 / [label](url)）保留字面文本；
  - 渲染与序列化都在 `interactive/textCardDom.ts`（纯 DOM 工具，唯一实现）；绝不把用户
    输入当 HTML 解析（只用 createElement / createTextNode）；
  - 输入时从 DOM 序列化回 markdown 并 emit change，**不重建编辑面**（光标 / 原生撤销不动）；
    只有块级动作、链接确认、代码块插入、外部改稿才受控重建并恢复选区；
  - 格式动作作用在**真实选区**上：加粗 / 斜体优先走 document.execCommand 保留浏览器原生撤销，
    行内代码走 Range 包装；空选区不写空标记；
  - 链接沿用卡片内网址行（URL 白名单），粘贴只取纯文本；
  - 诚实反馈：插入链接时的空地址 / 非法 scheme 仍停在行内说明，不假装成功；
    成功的格式动作不再弹「格式已应用」这类占位提示。
-->
<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from "vue";
import {
  FENCE,
  detectLanguage,
  docFromCard,
  parseDocText,
  serializeDocText,
  wrapSelection,
  type InlineFormat,
  type TextDoc,
} from "./textCard";
import {
  editorSelectionOffsets,
  escapeHtml,
  inlineKindOf,
  markerOf,
  renderEditorText,
  serializeEditorText,
  setEditorSelection,
  setWindowSelectionRange,
  type InlineFormatKind,
} from "./textCardDom";
import type { BoardCard } from "./types";

const props = withDefaults(
  defineProps<{
    card: BoardCard;
    /**
     * 编辑区显示的那一份文本（可选）。
     *
     * 为什么要有它：用户正在编辑的可能是**未完成输入**（草稿恢复、冲突候选），
     * 它与卡片正式字段不是同一份；父组件说了算，组件不自己猜。
     * 没给时才从 card 推导（meta.docText → meta.doc → content）。
     */
    value?: string;
    /** 只读（例如预览里的副本）：编辑面只读、工具栏禁用 */
    readonly?: boolean;
    /** 编辑区最小高度（显示参数，不改变任何格式语义） */
    minHeight?: number;
    /**
     * 吃满卡片正文区（2026-10-14 用户要求：输入框占满整张卡片）。
     *
     * 关闭（缺省）时保持既有行为：编辑框跟随内容自动增高、自己不滚动，
     * 纵向滚动只由卡片正文这一层承担。打开时编辑框吃满剩余高度并自己滚动 ——
     * 这时「输入框占满卡片」是用户明确要的形态，卡片正文不再出现输入框下方的空白。
     */
    fill?: boolean;
  }>(),
  { value: undefined, readonly: false, minHeight: 160, fill: false },
);

const emit = defineEmits<{
  (e: "change", payload: { docText: string; doc: TextDoc }): void;
  /**
   * Esc 且本次编辑里没有局部层可关（格式菜单 / 选区工具条 / 链接行）时交给父组件：
   * 由卡片决定「Esc 结束编辑」（沿用既有 finishEdit 路径，不在这里改板面状态）。
   */
  (e: "escape"): void;
}>();

/** 唯一编辑面：一个持续挂载的 contenteditable。 */
const area = ref<HTMLDivElement | null>(null);

/** 编辑区的唯一文本状态：父组件给的 value 优先，否则从 card 推导。 */
function initialText(): string {
  return typeof props.value === "string" ? props.value : serializeDocText(docFromCard(props.card));
}
const text = ref(initialText());

/** 用户可读的当前状态（诚实反馈：链接动作的结果与原因）。 */
const note = ref("");

/** 输入法组合输入期间不劫持快捷键 / Esc，也不做会打断候选的选区同步。 */
const composing = ref(false);

/* ------------------------------------------------------------------ */
/* 链接行：在卡片里就地输入网址（不再用浏览器原生 prompt）              */
/* ------------------------------------------------------------------ */
/**
 * 为什么不再用 prompt：原生对话框会抢焦点、挡住卡片、无法说明「哪段文字变成链接」，
 * 也不能在取消后把选区还给用户；更不符合「不用原生 alert/confirm/prompt」的硬约束。
 *
 * 行内两种模式：
 * - insert：把当前选区（没有选区就插入「链接」两个字）变成 [标题](地址)；
 * - edit：光标/选区落在已有链接里时，直接改这条链接的地址或把它移除（文字保留）。
 * 确认 / 取消都留在卡片里；地址不合法就在行内说原因，不写坏正文。
 */
interface LinkRowState {
  open: boolean;
  mode: "insert" | "edit";
  label: string;
  href: string;
  range: { start: number; end: number } | null;
  error: string;
  composing: boolean;
}
const linkRow = ref<LinkRowState>({
  open: false,
  mode: "insert",
  label: "",
  href: "",
  range: null,
  error: "",
  composing: false,
});
const linkInput = ref<HTMLInputElement | null>(null);

interface LinkSpan {
  start: number;
  end: number;
  label: string;
  href: string;
}

/** 找到包含 [start,end] 的那条 markdown 链接（行内链接，不跨行）。 */
function findLinkSpan(value: string, start: number, end: number): LinkSpan | null {
  const pattern = /\[([^\]\n]*)\]\(([^)\n]*)\)/g;
  let match: RegExpExecArray | null;
  while ((match = pattern.exec(value)) !== null) {
    const from = match.index;
    const to = from + match[0].length;
    if (start >= from && end <= to) {
      return { start: from, end: to, label: match[1], href: match[2] };
    }
  }
  return null;
}

/** 地址校验：只接受 http / https / mailto（与卡片打开链接的白名单一致）。 */
function normalizeLinkHref(raw: string): { href: string; error: string } {
  const href = raw.trim();
  if (!href) {
    return { href: "", error: "网址不能为空：卡片里的链接现在会打不开。" };
  }
  if (/^https?:\/\//i.test(href) || /^mailto:/i.test(href)) {
    return { href, error: "" };
  }
  return {
    href,
    error: "只支持 http / https / mailto 链接：其他写法不会被当成可打开的地址。",
  };
}

function returnFocusToEditor(selection?: { start: number; end: number }): void {
  const el = area.value;
  if (!el) return;
  el.focus();
  if (selection) setEditorSelection(el, selection.start, selection.end);
  syncSelection();
  refreshFormatState();
}

/** 打开链接行：落在已有链接里就是「改这条」，否则是「插入新链接」。 */
function openLinkRow(): void {
  if (props.readonly) return;
  if (linkRow.value.open) return;
  const { start, end } = currentSelection();
  const existing = findLinkSpan(text.value, start, end);
  if (existing) {
    linkRow.value = {
      open: true,
      mode: "edit",
      label: existing.label || "链接",
      href: existing.href,
      range: { start: existing.start, end: existing.end },
      error: "",
      composing: false,
    };
  } else {
    const labelEnd = trimEndIndex(text.value, start, end);
    linkRow.value = {
      open: true,
      mode: "insert",
      label: text.value.slice(start, labelEnd) || "链接",
      href: "",
      range: { start, end: labelEnd },
      error: "",
      composing: false,
    };
  }
  note.value = "";
  void nextTick(() => {
    const input = linkInput.value;
    if (!input) return;
    input.focus();
    const at = input.value.length;
    input.setSelectionRange(at, at);
  });
}

/** 就地取消：正文一个字都不改，焦点与选区回到编辑区。 */
function cancelLink(): void {
  if (!linkRow.value.open) return;
  const range = linkRow.value.range;
  linkRow.value = { open: false, mode: "insert", label: "", href: "", range: null, error: "", composing: false };
  note.value = "已取消这次链接修改：正文没有变化。";
  returnFocusToEditor(range ?? undefined);
}

function onLinkEnter(event: KeyboardEvent): void {
  // 输入法组合输入期间的回车只是确认候选字，不能当成「确认链接」。
  if (event.isComposing || linkRow.value.composing) return;
  confirmLink();
}

/** 确认：插入 / 更新都在正文原位完成；地址不合法就停在行内说原因。 */
function confirmLink(): void {
  const row = linkRow.value;
  if (!row.open) return;
  const checked = normalizeLinkHref(row.href);
  if (checked.error) {
    row.error = checked.error;
    linkInput.value?.focus();
    return;
  }
  const source = text.value;
  const label = row.label || "链接";
  const inserted = "[" + label + "](" + checked.href + ")";
  if (row.mode === "edit" && row.range) {
    // 行打开期间用户可能继续改过正文：按当前内容重新定位这条链接，找不到就用原位置（钳进范围）。
    const fresh = findLinkSpan(source, row.range.start, row.range.start) ?? null;
    const start = fresh ? fresh.start : Math.max(0, Math.min(source.length, row.range.start));
    const end = fresh ? fresh.end : Math.max(start, Math.min(source.length, row.range.end));
    if (fresh && fresh.href === checked.href && fresh.label === label) {
      note.value = "这条链接没有变化（地址与标题都还是原来的）。";
      closeLinkRow();
      returnFocusToEditor({ start: start + 1, end: start + 1 + label.length });
      return;
    }
    const next = source.slice(0, start) + inserted + source.slice(end);
    apply(next, { start: start + 1, end: start + 1 + label.length });
    note.value = "已更新链接地址：" + label + " → " + checked.href + "（点「完成编辑」后生效）";
    closeLinkRow();
    return;
  }
  const range = row.range ?? { start: source.length, end: source.length };
  const start = Math.max(0, Math.min(source.length, range.start));
  const end = Math.max(start, Math.min(source.length, range.end));
  const next = source.slice(0, start) + inserted + source.slice(end);
  apply(next, { start: start + 1, end: start + 1 + label.length });
  note.value =
    "已插入链接：" + label + " → " + checked.href + "（点「完成编辑」后生效）";
  closeLinkRow();
}

function closeLinkRow(): void {
  linkRow.value = { open: false, mode: "insert", label: "", href: "", range: null, error: "", composing: false };
}

/** 移除链接：只去掉 [..](..) 的包装，文字留在正文里。 */
function removeLink(): void {
  const row = linkRow.value;
  if (!row.open || row.mode !== "edit" || !row.range) return;
  const source = text.value;
  const fresh = findLinkSpan(source, row.range.start, row.range.start) ?? null;
  const start = fresh ? fresh.start : Math.max(0, Math.min(source.length, row.range.start));
  const end = fresh ? fresh.end : Math.max(start, Math.min(source.length, row.range.end));
  const label = fresh ? fresh.label : row.label || "链接";
  const next = source.slice(0, start) + label + source.slice(end);
  apply(next, { start, end: start + label.length });
  note.value = "已移除链接：" + (label || "这段文字") + " 现在是普通文字（文字本身保留）。";
  closeLinkRow();
}

const editorStyle = computed(() =>
  props.fill ? { minHeight: "0px" } : { minHeight: props.minHeight + "px" },
);

/**
 * 连续编辑区：编辑框**跟随内容自动增高，自己不再滚动**（基础档）。
 *
 * 为什么必须这样：编辑态的纵向滚动只允许有一层（卡片正文 .card-body）。
 * 编辑框如果自己也能滚，就会变成「外层正文滚一段、内层编辑框再滚一段」——
 * 同一个连续编辑动作被拆成两个小窗口，光标位置与可见区间对不上。
 *
 * 只改显示高度：文本、选区、撤销重做、提交内容与已保存尺寸都不受影响。
 * jsdom / 还没布局时 scrollHeight 为 0，这时不写高度（绝不把编辑框压成 0）。
 */
function autosize(): void {
  // 吃满卡片时不写高度：flex 决定高度，写死高度会把「占满」又变回「跟内容一样高」。
  if (props.fill) return;
  const el = area.value;
  if (!el) return;
  const content = el.scrollHeight;
  if (!content) return;
  el.style.height = "auto";
  el.style.height = content + "px";
}

/** 工具栏动作 → 编辑区文本（块级动作仍用纯函数 wrapSelection）。 */
const ACTIONS: { action: string; label: string; title: string; format: InlineFormat }[] = [
  { action: "bold", label: "加粗", title: "加粗选中文字（**文字**）", format: "bold" },
  { action: "italic", label: "斜体", title: "斜体选中文字（*文字*）", format: "italic" },
  { action: "code", label: "行内代码", title: "行内代码（一对反引号）", format: "code" },
  { action: "strike", label: "删除线", title: "删除线（~~文字~~）", format: "strike" },
  { action: "heading2", label: "标题2", title: "把选中行变成二级标题（## 文字）", format: "heading2" },
  { action: "list", label: "列表", title: "把选中行变成列表（- 文字）", format: "list" },
  { action: "quote", label: "引用", title: "把选中行变成引用（> 文字）", format: "quote" },
  { action: "link", label: "插入链接", title: "把选中文字变成链接（[标题](地址)）", format: "link" },
];

/* ------------------------------------------------------------------ */
/* 按需格式入口（PDF 01/04）：选区工具条 + 格式菜单 + 快捷键               */
/* ------------------------------------------------------------------ */
/**
 * 为什么不再常驻命令排：默认 260×170 的卡片里，一排 9 个 Markdown 按钮会吃掉
 * 正文高度，用户看不到自己正在写的字。常态只留正文（+ 一个按需的「格式」入口），
 * 非空选区时才浮出 B / I / 行内代码 —— 这是最高频的三个格式动作。
 *
 * 能力一个不少：标题 / 列表 / 引用 / 代码块 / 链接 / 删除线都在格式菜单里，
 * 快捷键 Ctrl/Cmd+B、I、E（行内代码）、K（链接）走同一批实现。
 */
const formatMenuOpen = ref(false);

function toggleFormatMenu(): void {
  if (props.readonly) return;
  formatMenuOpen.value = !formatMenuOpen.value;
}

function closeFormatMenu(): void {
  formatMenuOpen.value = false;
}

/** 菜单里的动作与选区工具条共用同一份实现：只是入口位置不同。 */
function runFormatFromMenu(format: InlineFormat): void {
  closeFormatMenu();
  runFormat(format);
}

function insertCodeBlockFromMenu(): void {
  closeFormatMenu();
  insertCodeBlock();
}

/* ---- 选区跟踪：只有**卡内正文的真实非空选区**才显示工具条 ------------- */

const selectionStart = ref(0);
const selectionEnd = ref(0);

/** 当前选区的格式选中态：工具按钮的 aria-pressed 与可见高亮都读这一份。 */
const activeFormats = ref({ bold: false, italic: false, code: false, strike: false });

/** 选区变化后同步一次：读真实 contenteditable 的选区 → 正文偏移（不做第二份状态）。 */
function syncSelection(): void {
  const el = area.value;
  const offsets = el ? editorSelectionOffsets(el) : null;
  if (!offsets) {
    selectionStart.value = 0;
    selectionEnd.value = 0;
    return;
  }
  selectionStart.value = offsets.start;
  selectionEnd.value = offsets.end;
}

/** 非空选区 = 有长度且选中的不是纯空白（"非空正文选区"）。 */
const hasSelection = computed(() => {
  const start = Math.min(selectionStart.value, selectionEnd.value);
  const end = Math.max(selectionStart.value, selectionEnd.value);
  if (end <= start) return false;
  return /\S/.test(text.value.slice(start, end));
});

/** 光标 / 选区所在的格式：工具按钮据此显示“当前选区已经是加粗 / 斜体 / 代码”。 */
function refreshFormatState(): void {
  const el = area.value;
  const next = { bold: false, italic: false, code: false, strike: false };
  if (el && typeof window !== "undefined") {
    const selection = window.getSelection();
    const anchor = selection?.anchorNode ?? null;
    if (anchor && (anchor === el || el.contains(anchor))) {
      let cursor: HTMLElement | null = anchor.nodeType === 1 ? (anchor as HTMLElement) : anchor.parentElement;
      while (cursor && cursor !== el) {
        const kind = inlineKindOf(cursor);
        if (kind === "strong") next.bold = true;
        else if (kind === "em") next.italic = true;
        else if (kind === "code") next.code = true;
        else if (kind === "del") next.strike = true;
        cursor = cursor.parentElement;
      }
    }
  }
  activeFormats.value = next;
}

/** 选区变了（鼠标 / 键盘 / 输入）：工具条跟着出现或收起，按钮同步选中态。 */
function onSelectionChanged(): void {
  syncSelection();
  refreshFormatState();
  if (!hasSelection.value) closeFormatMenu();
}

/** 文档级 selectionchange：鼠标拖选 / 键盘选择 / 浏览器原生选区变化都同步一次。 */
function onDocumentSelectionChange(): void {
  const el = area.value;
  if (!el) return;
  const selection = typeof window !== "undefined" ? window.getSelection() : null;
  const anchor = selection?.anchorNode ?? null;
  if (anchor && (anchor === el || el.contains(anchor))) {
    syncSelection();
    refreshFormatState();
    if (!hasSelection.value) closeFormatMenu();
    return;
  }
  // 焦点已经离开编辑面（点到别的卡片 / 输入框）：收起工具条，不保留旧选区
  if (document.activeElement !== el) {
    selectionStart.value = 0;
    selectionEnd.value = 0;
    activeFormats.value = { bold: false, italic: false, code: false, strike: false };
    closeFormatMenu();
  }
}

/**
 * Esc：先关掉本次编辑里的局部层（格式菜单 / 选区工具条），再交给父组件结束编辑。
 * 链接行的 Esc 由它自己 stop 掉（取消这次链接修改），不会走到这里。
 */
function onEscape(event: KeyboardEvent): void {
  // 输入法组合输入中的 Esc 是「取消候选」，不是「结束编辑」（与快捷键守卫同一口径）。
  if (event.isComposing || event.keyCode === 229 || composing.value) return;
  if (linkRow.value.open) return;
  if (formatMenuOpen.value) {
    closeFormatMenu();
    event.stopPropagation();
    return;
  }
  if (hasSelection.value) {
    // 收起工具条但**不改**用户选区：正文与选区都还是原样
    selectionEnd.value = selectionStart.value;
    event.stopPropagation();
    return;
  }
  emit("escape");
}

/**
 * 格式快捷键（与菜单同一批动作）：
 * Ctrl/Cmd+B 加粗、I 斜体、E 行内代码、K 链接。
 * 输入法组合输入期间的按键不劫持（event.isComposing）。
 */
function onEditorKeydown(event: KeyboardEvent): void {
  if (props.readonly) return;
  if (event.isComposing || composing.value) return;
  const mod = event.ctrlKey || event.metaKey;
  if (!mod || event.altKey) return;
  const key = String(event.key || "").toLowerCase();
  const format: InlineFormat | null =
    key === "b" ? "bold" : key === "i" ? "italic" : key === "e" ? "code" : key === "k" ? "link" : null;
  if (!format) return;
  event.preventDefault();
  runFormatFromMenu(format);
}

/** 键盘选择 / 鼠标选择后同步选区：工具条只在真实选区上出现（文档级监听兜底）。 */
function onEditorKeyup(event: KeyboardEvent): void {
  if (event.shiftKey || event.key === "Shift" || String(event.key || "").startsWith("Arrow")) onSelectionChanged();
}

function onEditorFocus(): void {
  syncSelection();
  refreshFormatState();
}

function onCompositionStart(): void {
  composing.value = true;
}

function onCompositionEnd(): void {
  composing.value = false;
  // 组合输入结束后 DOM 才稳定：按最终内容同步正文与选区（不重建编辑面）。
  syncFromDom();
}

/* ------------------------------------------------------------------ */
/* 受控重建（块级动作 / 链接 / 代码块 / 外部改稿）与输入同步              */
/* ------------------------------------------------------------------ */

/**
 * 改文本 → 重建受控行节点 → emit change。
 *
 * 只有**整块**变化（块级动作、链接包装、代码块插入、外部改稿）才整体重建；
 * 用户正常输入与行内格式动作都不走这里，光标 / 选区 / 浏览器原生撤销因此不被打断。
 */
function apply(next: string, selection?: { start: number; end: number }): void {
  const el = area.value;
  text.value = next;
  if (el) renderEditorText(el, next);
  const keep = selection ?? {
    start: Math.min(selectionStart.value, next.length),
    end: Math.min(selectionEnd.value, next.length),
  };
  selectionStart.value = keep.start;
  selectionEnd.value = keep.end;
  autosize();
  emit("change", { docText: next, doc: parseDocText(next) });
  void nextTick(() => {
    const node = area.value;
    if (!node) return;
    node.focus();
    setEditorSelection(node, keep.start, keep.end);
    syncSelection();
    refreshFormatState();
  });
}

/** 编辑面 → 正文：用户输入 / 原生格式命令执行完后唯一的状态同步入口。 */
function syncFromDom(): void {
  const el = area.value;
  if (!el) return;
  const next = serializeEditorText(el);
  if (next !== text.value) {
    text.value = next;
    emit("change", { docText: next, doc: parseDocText(next) });
  }
  if (note.value) note.value = "";
  autosize();
  syncSelection();
  refreshFormatState();
}

function onInput(): void {
  syncFromDom();
}

/**
 * 选中区域的结尾（去掉尾部空白）：链接的 [标题] 里不能夹换行或尾随空格。
 * 只影响这一次动作的计算，不改用户自己的选区。
 */
function trimEndIndex(value: string, start: number, end: number): number {
  let at = Math.max(start, end);
  while (at > start && /\s/.test(value[at - 1])) at -= 1;
  return at;
}

function currentSelection(): { start: number; end: number } {
  const el = area.value;
  const offsets = el ? editorSelectionOffsets(el) : null;
  if (offsets) return offsets;
  return { start: text.value.length, end: text.value.length };
}

function currentRange(): Range | null {
  const el = area.value;
  if (!el || typeof window === "undefined") return null;
  const selection = window.getSelection();
  if (!selection || !selection.rangeCount) return null;
  const range = selection.getRangeAt(0);
  if (!el.contains(range.startContainer) || !el.contains(range.endContainer)) return null;
  return range;
}

function formatKindOf(format: InlineFormat): InlineFormatKind | null {
  if (format === "bold") return "strong";
  if (format === "italic") return "em";
  if (format === "code") return "code";
  if (format === "strike") return "del";
  return null;
}

/** 选区起点所在的、与目标格式同类型的最近祖先（用于判断“再点一次 = 取消”）。 */
function closestFormatElement(node: Node | null, kind: InlineFormatKind, root: HTMLElement): HTMLElement | null {
  if (!node) return null;
  let cursor: HTMLElement | null = node.nodeType === 1 ? (node as HTMLElement) : node.parentElement;
  while (cursor && cursor !== root) {
    if (inlineKindOf(cursor) === kind) return cursor;
    cursor = cursor.parentElement;
  }
  return null;
}

/** 单行选区：用真实 Range 把格式包在选中的内容上（浏览器原生撤销优先）。 */
function wrapInlineRange(root: HTMLElement, range: Range, kind: InlineFormatKind): void {
  const spec = markerOf(kind);
  const offsets = editorSelectionOffsets(root);
  if (!offsets) return;
  const selected = range.toString();
  if (!selected) return;
  const canExec =
    typeof document.execCommand === "function" &&
    (typeof document.queryCommandSupported !== "function" || document.queryCommandSupported("insertHTML"));
  if (canExec) {
    const fallback = range.cloneRange();
    try {
      if (document.activeElement !== root) root.focus();
      document.execCommand("styleWithCSS", false, "false");
      const html = "<" + spec.tag + ">" + escapeHtml(selected) + "</" + spec.tag + ">";
      const ok = document.execCommand("insertHTML", false, html);
      if (ok) {
        setEditorSelection(root, offsets.start + spec.open.length, offsets.end + spec.open.length);
        syncFromDom();
        return;
      }
    } catch {
      // 原生命令不可用 / 被拒绝：回到选区，走等价的 Range 包装
    }
    setWindowSelectionRange(fallback);
  }
  const fragment = range.extractContents();
  const wrapper = document.createElement(spec.tag);
  if (kind === "code") wrapper.setAttribute("spellcheck", "false");
  wrapper.appendChild(fragment);
  range.insertNode(wrapper);
  if (document.activeElement !== root) root.focus();
  const inner = document.createRange();
  inner.selectNodeContents(wrapper);
  setWindowSelectionRange(inner);
  syncFromDom();
}

/** 再点一次同一个格式：只拆掉选中部分，前后仍保留原来的格式标记。 */
function unwrapInlineFormat(root: HTMLElement, range: Range, element: HTMLElement): void {
  const parent = element.parentNode;
  if (!parent) return;
  const beforeRange = root.ownerDocument.createRange();
  beforeRange.selectNodeContents(element);
  beforeRange.setEnd(range.startContainer, range.startOffset);
  const beforeFragment = beforeRange.cloneContents();
  const afterRange = root.ownerDocument.createRange();
  afterRange.selectNodeContents(element);
  afterRange.setStart(range.endContainer, range.endOffset);
  const afterFragment = afterRange.cloneContents();
  const innerFragment = range.extractContents();
  const replaced = root.ownerDocument.createDocumentFragment();
  // cloneContents 在边界上可能留下长度为 0 的文本节点：只有真的还有内容才保留格式壳。
  const hasContent = (fragment: DocumentFragment): boolean =>
    (fragment.textContent ?? "").length > 0 || Boolean(fragment.querySelector("br"));
  if (hasContent(beforeFragment)) {
    const keep = element.cloneNode(false) as HTMLElement;
    keep.appendChild(beforeFragment);
    replaced.appendChild(keep);
  }
  const innerNodes = Array.from(innerFragment.childNodes);
  for (const node of innerNodes) replaced.appendChild(node);
  if (hasContent(afterFragment)) {
    const keep = element.cloneNode(false) as HTMLElement;
    keep.appendChild(afterFragment);
    replaced.appendChild(keep);
  }
  parent.insertBefore(replaced, element);
  parent.removeChild(element);
  if (document.activeElement !== root) root.focus();
  if (innerNodes.length) {
    const selectionRange = root.ownerDocument.createRange();
    selectionRange.setStartBefore(innerNodes[0]);
    selectionRange.setEndAfter(innerNodes[innerNodes.length - 1]);
    setWindowSelectionRange(selectionRange);
  }
  syncFromDom();
}

/** 跨行选区：按行拆开分别包标记（行内格式不跨行，避免标记在受控行渲染里露字面）。 */
function applyInlineAcrossLines(kind: InlineFormatKind, offsets: { start: number; end: number }): void {
  const spec = markerOf(kind);
  const source = text.value;
  const edits: { start: number; end: number }[] = [];
  let cursor = offsets.start;
  while (cursor <= offsets.end) {
    const lineStart = source.lastIndexOf("\n", cursor - 1) + 1;
    let lineEnd = source.indexOf("\n", cursor);
    if (lineEnd === -1) lineEnd = source.length;
    const segStart = Math.max(cursor, lineStart);
    const segEnd = Math.min(offsets.end, lineEnd);
    if (segEnd > segStart) edits.push({ start: segStart, end: segEnd });
    if (lineEnd >= offsets.end) break;
    cursor = lineEnd + 1;
  }
  if (!edits.length) return;
  let out = "";
  let position = 0;
  let selectionFrom = -1;
  let selectionTo = -1;
  for (const edit of edits) {
    out += source.slice(position, edit.start);
    if (selectionFrom < 0) selectionFrom = out.length + spec.open.length;
    out += spec.open + source.slice(edit.start, edit.end) + spec.close;
    selectionTo = out.length - spec.close.length;
    position = edit.end;
  }
  out += source.slice(position);
  apply(out, { start: selectionFrom, end: selectionTo });
}

/**
 * 行内格式动作：严格只改用户选中的内容。
 *
 * - 空选区（只有插入光标）直接返回：**不插入空标记**；
 * - 选区横跨换行：按行分别包标记（受控行渲染里标记不能跨行）；
 * - 选区已经整个在同类格式里：拆掉这一层（再点一次 = 取消）；
 * - 否则用 Range / execCommand 包装；应用后焦点与选区留在正文。
 */
function applyInlineFormat(format: InlineFormat): void {
  if (props.readonly) return;
  const root = area.value;
  if (!root) return;
  const offsets = editorSelectionOffsets(root);
  if (!offsets || offsets.end <= offsets.start) {
    // 空选区：不写空标记，也不抢焦点
    syncSelection();
    return;
  }
  const kind = formatKindOf(format);
  if (!kind) return;
  const range = currentRange();
  if (!range) return;
  if (range.toString().includes("\n") || text.value.slice(offsets.start, offsets.end).includes("\n")) {
    applyInlineAcrossLines(kind, offsets);
    return;
  }
  const active = closestFormatElement(range.startContainer, kind, root);
  if (active && active.contains(range.endContainer)) {
    unwrapInlineFormat(root, range, active);
    return;
  }
  wrapInlineRange(root, range, kind);
}

function runFormat(format: InlineFormat): void {
  if (props.readonly) return;
  const kind = formatKindOf(format);
  if (kind) {
    applyInlineFormat(format);
    return;
  }
  if (format === "link") {
    // 链接不再走原生 prompt：在卡片里打开网址输入行，确认 / 取消 / 移除都在原位。
    openLinkRow();
    return;
  }
  // 块级动作（标题 / 列表 / 引用）：沿用纯函数 + 受控重建（不改行内 DOM）。
  const { start, end } = currentSelection();
  const result = wrapSelection(text.value, start, end, format);
  apply(result.text, result.selection);
}

/** 代码块：插入一对围栏，光标落在围栏之间（正文逐字归属 code 块）。 */
function insertCodeBlock(): void {
  if (props.readonly) return;
  const { start, end } = currentSelection();
  const selected = text.value.slice(start, end);
  const before = text.value.slice(0, start);
  const after = text.value.slice(end);
  const lead = before.length > 0 && !before.endsWith("\n") ? "\n" : "";
  const tail = after.length > 0 && !after.startsWith("\n") ? "\n" : "";
  const opener = lead + FENCE + "\n";
  const suffix = "\n" + FENCE + "\n" + tail;
  const next = before + opener + selected + suffix + after;
  const bodyAt = start + opener.length;
  apply(next, { start: bodyAt + selected.length, end: bodyAt + selected.length });
  note.value = "已插入一对代码围栏：语言写在第一行的围栏后面，正文逐字保留缩进与换行。";
}

/**
 * 粘贴只取纯文本（绝不把剪贴板里的 HTML 插进编辑面）。
 *
 * 带围栏的代码整段粘贴仍识别成代码块（与本卡既有的代码块口径一致）；
 * 其余纯文本在浏览器里优先用 execCommand('insertText')（保留原生撤销），
 * 不可用时按正文偏移插入（等价行为：替换选区、逐字保留换行）。
 */
function onPaste(event: ClipboardEvent): void {
  if (props.readonly) {
    event.preventDefault();
    return;
  }
  const raw = event.clipboardData?.getData("text/plain") ?? "";
  event.preventDefault();
  if (!raw) return;
  const normalized = raw.replace(/\r\n?/g, "\n");
  const lines = normalized.split("\n");
  if (normalized.includes(FENCE) && lines[0].startsWith(FENCE)) {
    let end = lines.length;
    while (end > 1 && lines[end - 1].trim() === "") end -= 1;
    if (end >= 2 && lines[end - 1].startsWith(FENCE)) {
      const inner = lines.slice(1, end - 1);
      const language = lines[0].slice(FENCE.length).trim() || detectLanguage(selectedLabel(inner));
      const offsets = currentSelection();
      const body = inner.join("\n");
      const block = FENCE + language + "\n" + body + "\n" + FENCE;
      const before = text.value.slice(0, offsets.start);
      const after = text.value.slice(offsets.end);
      const lead = before.length > 0 && !before.endsWith("\n") ? "\n" : "";
      const tail = after.length > 0 && !after.startsWith("\n") ? "\n" : "";
      const next = before + lead + block + tail + after;
      const at = before.length + lead.length + block.length;
      apply(next, { start: at, end: at });
      note.value = "已把粘贴的内容识别成代码块" + (language ? "（语言：" + language + "）" : "") + "：正文逐字保留。";
      return;
    }
  }
  // 普通纯文本：能走浏览器原生插入就交给它（保留撤销历史），否则按正文偏移替换。
  if (typeof document.execCommand === "function") {
    const root = area.value;
    if (root) {
      if (document.activeElement !== root) root.focus();
      try {
        if (document.execCommand("insertText", false, normalized)) {
          syncFromDom();
          return;
        }
      } catch {
        // 回落到受控插入
      }
    }
  }
  const offsets = currentSelection();
  const next = text.value.slice(0, offsets.start) + normalized + text.value.slice(offsets.end);
  const caret = offsets.start + normalized.length;
  apply(next, { start: caret, end: caret });
}

/** 从代码正文里找一行像文件路径的内容，用来推断语言（拿不到就返回空串）。 */
function selectedLabel(lines: string[]): string {
  for (const line of lines) {
    const trimmed = line.trim();
    if (/^[#/]{0,2}\s*\S+\.\w{1,8}$/.test(trimmed)) return trimmed.replace(/^[#/]{0,2}\s*/, "");
  }
  return "";
}

/**
 * 外部改了编辑区文本就跟随：草稿恢复、冲突里选「用服务器上的」、切换到另一张卡、
 * 父组件按块序列重建卡片 —— 编辑面都必须立刻显示那一份，不能停在旧文字上。
 *
 * 只比较**文本**，不比较对象身份：同一份内容反复设置不会打断用户输入。
 */
watch(
  () => [props.value, props.card.meta?.doc, props.card.meta?.docText, props.card.content],
  () => {
    const next = initialText();
    if (next === text.value) return;
    text.value = next;
    const el = area.value;
    if (el) renderEditorText(el, next);
    selectionStart.value = Math.min(selectionStart.value, next.length);
    selectionEnd.value = Math.min(selectionEnd.value, next.length);
    autosize();
    // 换了一份文本（草稿恢复、冲突里选服务器上的、切到另一张卡）：高度跟着内容重算
    void nextTick(autosize);
  },
  { deep: true },
);

onMounted(() => {
  const el = area.value;
  if (el) renderEditorText(el, text.value);
  autosize();
  document.addEventListener("selectionchange", onDocumentSelectionChange);
});

onBeforeUnmount(() => {
  document.removeEventListener("selectionchange", onDocumentSelectionChange);
});

defineExpose({
  /** 把焦点与光标放到某一行（卡片显示里点「编辑」时用；行号从 0 开始）。 */
  async focusLine(line: number): Promise<void> {
    await nextTick();
    const el = area.value;
    if (!el) return;
    const at = offsetOfLine(text.value, line);
    el.focus();
    setEditorSelection(el, at, at);
    syncSelection();
    refreshFormatState();
  },
});

/** 第 line 行的起始偏移（超出范围时落到文本末尾，不抛错）。 */
function offsetOfLine(value: string, line: number): number {
  if (line <= 0) return 0;
  let seen = 0;
  for (let index = 0; index < value.length; index += 1) {
    if (value[index] === "\n") {
      seen += 1;
      if (seen === line) return index + 1;
    }
  }
  return value.length;
}
</script>

<template>
  <div
    class="text-card-editor"
    :class="{ 'is-fill': fill }"
    data-im="text-card-editor"
    data-qio-fit
    @keydown.esc="onEscape"
  >
    <!--
      PDF 01/04：常态**不摆** Markdown 命令排（正文优先，输入面不被按钮占掉）。
      能力一个不少，只是改成按需出现：

      1. 选区工具条：只有**卡内正文有非空选区**时才出现，只放 B / I / 行内代码
         （data-im=card-sel-fmt-*）；pointerdown 一律 preventDefault，点完选区还在。
         按钮用 aria-pressed 显示“当前选区已经是这个格式”，可见样式与读屏同一份状态。
      2. 「格式」菜单：标题 / 列表 / 引用 / 代码块 / 链接 / 删除线等低频入口收在这里，
         键盘可达、有可访问名称；快捷键 Ctrl/Cmd+B / I / E / K 保留同一批动作。
      3. 两种入口共用同一份实现（runFormat / insertCodeBlock），不复制第二套格式逻辑。
    -->
    <div
      class="editor-toolbar"
      data-im="card-editor-toolbar"
      role="toolbar"
      aria-label="文字卡格式"
      :data-has-selection="hasSelection ? '1' : '0'"
      :data-menu-open="formatMenuOpen ? '1' : '0'"
      @pointerdown.prevent
    >
      <!-- 选区工具条：非空选区才出现；点按钮不抢焦点、不动选区 -->
      <div
        v-if="hasSelection"
        class="selection-bar"
        data-im="card-selection-toolbar"
        role="group"
        aria-label="所选文字的格式"
      >
        <button
          class="fmt fmt-sel"
          type="button"
          data-im="card-sel-fmt-bold"
          aria-label="加粗所选文字（Ctrl+B）"
          title="加粗所选文字（Ctrl+B）"
          :aria-pressed="activeFormats.bold ? 'true' : 'false'"
          :data-active="activeFormats.bold ? '1' : '0'"
          :disabled="readonly"
          @click="runFormat('bold')"
        >B</button>
        <button
          class="fmt fmt-sel"
          type="button"
          data-im="card-sel-fmt-italic"
          aria-label="斜体所选文字（Ctrl+I）"
          title="斜体所选文字（Ctrl+I）"
          :aria-pressed="activeFormats.italic ? 'true' : 'false'"
          :data-active="activeFormats.italic ? '1' : '0'"
          :disabled="readonly"
          @click="runFormat('italic')"
        >I</button>
        <button
          class="fmt fmt-sel"
          type="button"
          data-im="card-sel-fmt-code"
          aria-label="把所选文字变成行内代码（Ctrl+E）"
          title="行内代码（Ctrl+E）"
          :aria-pressed="activeFormats.code ? 'true' : 'false'"
          :data-active="activeFormats.code ? '1' : '0'"
          :disabled="readonly"
          @click="runFormat('code')"
        >代码</button>
      </div>

      <!-- 「格式」入口：编辑面获得焦点 / 菜单展开时才显形，常态不占一行 -->
      <button
        class="fmt-menu-btn"
        :class="{ 'is-open': formatMenuOpen }"
        type="button"
        data-im="card-editor-format"
        aria-haspopup="menu"
        :aria-expanded="formatMenuOpen ? 'true' : 'false'"
        aria-label="格式：标题、列表、引用、代码块、链接与删除线"
        title="格式（标题 / 列表 / 引用 / 代码块 / 链接）"
        :disabled="readonly"
        @click="toggleFormatMenu"
      >格式</button>

      <!--
        按需格式菜单：全部低频动作都在这里（同一批 data-im 钩子，能力一个都不少）。
        面板默认收起但留在 DOM 里（v-show）：读屏 / 键盘 / 既有测试都能到达。
      -->
      <div
        v-show="formatMenuOpen"
        class="fmt-more-panel"
        data-im="card-fmt-more-panel"
        role="menu"
        aria-label="格式"
        @keydown.esc.stop.prevent="closeFormatMenu"
      >
        <button
          v-for="item in ACTIONS"
          :key="'fmt-' + item.action"
          class="fmt"
          type="button"
          role="menuitem"
          :data-im="'card-fmt-' + item.action"
          :aria-label="item.title"
          :disabled="readonly"
          @click="runFormatFromMenu(item.format)"
        >
          {{ item.label }}
        </button>
        <button
          class="fmt"
          type="button"
          role="menuitem"
          data-im="card-fmt-codeblock"
          aria-label="插入一对代码围栏（语言写在第一行围栏后面）"
          :disabled="readonly"
          @click="insertCodeBlockFromMenu"
        >
          插入代码块
        </button>
      </div>
    </div>

    <!--
      链接行：网址就地输入（替代原生 prompt）。
      只改这一条链接：确认 / 取消 / 移除都在卡片里；错误停在行内，不写坏正文。
      键盘：Enter 确认（输入法组合输入期间不算）、Esc 取消；事件不再冒泡到板面手势。
    -->
    <div
      v-if="linkRow.open"
      class="link-row"
      data-im="card-link-row"
      role="group"
      :aria-label="linkRow.mode === 'edit' ? '修改链接地址' : '插入链接地址'"
      @keydown.esc.stop.prevent="cancelLink"
    >
      <span class="link-row-label" data-im="card-link-label">
        {{ linkRow.mode === "edit" ? "修改链接" : "插入链接" }}：{{ linkRow.label }}
      </span>
      <div class="link-row-line">
        <input
          ref="linkInput"
          v-model="linkRow.href"
          class="link-row-input"
          data-im="card-link-input"
          type="text"
          inputmode="url"
          autocomplete="off"
          spellcheck="false"
          placeholder="https://"
          :aria-label="'链接地址（' + linkRow.label + '）'"
          @keydown.enter.prevent="onLinkEnter"
          @compositionstart="linkRow.composing = true"
          @compositionend="linkRow.composing = false"
        />
        <button class="qio-btn mini primary" type="button" data-im="card-link-confirm" @click="confirmLink">
          确认
        </button>
        <button class="qio-btn mini quiet" type="button" data-im="card-link-cancel" @click="cancelLink">
          取消
        </button>
        <button
          v-if="linkRow.mode === 'edit'"
          class="qio-btn mini quiet"
          type="button"
          data-im="card-link-remove"
          @click="removeLink"
        >
          移除链接
        </button>
      </div>
      <p v-if="linkRow.error" class="link-row-error" role="alert" data-im="card-link-error">
        {{ linkRow.error }}
      </p>
    </div>

    <!--
      唯一的编辑面：一个持续挂载的 contenteditable。
      行内格式由 textCardDom 渲染成 strong / em / del / code；输入只从 DOM 序列化，不重建。
    -->
    <div
      ref="area"
      class="editor"
      data-im="card-editor"
      :data-card-id="card.id"
      :contenteditable="readonly ? 'false' : 'true'"
      role="textbox"
      aria-multiline="true"
      tabindex="0"
      spellcheck="false"
      :aria-readonly="readonly ? 'true' : 'false'"
      :style="editorStyle"
      :aria-label="readonly ? '只读文字卡正文' : '编辑文字卡正文（文字、链接、代码在同一张卡片里）'"
      @input="onInput"
      @paste="onPaste"
      @keydown="onEditorKeydown"
      @keyup="onEditorKeyup"
      @focus="onEditorFocus"
      @mouseup="onSelectionChanged"
      @compositionstart="onCompositionStart"
      @compositionend="onCompositionEnd"
    ></div>

    <p v-if="note" class="fmt-note" data-im="card-fmt-note" role="status">{{ note }}</p>
  </div>
</template>

<style scoped>
.text-card-editor { display: flex; flex-direction: column; gap: var(--sp-2); }
/*
  吃满卡片（fill）：这一层先吃满卡片正文区，输入框再吃满这一层剩下的高度。
  父级不是 flex 时这两条不生效，独立挂载的用法与既有行为一致。
*/
/*
  吃满卡片（fill）时的**最小可编辑高度**：工具栏一行 + 输入框至少两三行正文。
  卡片比这个高度还小时，由卡片正文这一层滚动接住（文本仍能继续输入、继续滚），
  不再出现“格式栏占满整张卡、正文只剩 5px”的退化。
  只作用在 fill 档（板面里的文字卡编辑面）；独立挂载的基础档行为不变。
*/
/* 2026-12 返修：新建文字卡是 136px 紧凑档（compact 内边距），卡片正文可用高度约 90px。
   这里必须 <= 这个高度，否则「外层卡片正文 + 内层编辑器」会同时出现滚动条；
   88px 仍保留工具栏与一行正文，更高的卡片由 flex 继续吃满。 */
.text-card-editor.is-fill { flex: 1 1 auto; min-height: 88px; }
.text-card-editor.is-fill .editor { flex: 1 1 0%; min-height: 0; overflow: auto; resize: none; }

/*
  格式栏 = 第一行（fmt-row）+ 可展开的「更多格式」面板（fmt-more-panel）。
  第一行只摆放得下的动作与菜单入口；放不下的动作全部进面板 —— 小卡片不再换三排。
*/
/*
  格式入口不再占正文高度（PDF 01/04）：
  常态只有正文；「格式」按钮在编辑面获得焦点 / 菜单展开时才显形（仍然可 Tab 到，
  到达即显形）。选区工具条只在有非空选区时出现，贴在编辑面右上角。
  两者都随卡片一起缩放 / 平移，不需要第二套坐标。
*/
.text-card-editor { position: relative; }
.editor-toolbar {
  position: absolute;
  top: var(--sp-1);
  left: var(--sp-1);
  right: var(--sp-1);
  z-index: 2;
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: var(--sp-1);
  min-width: 0;
  max-width: none;
  pointer-events: none;
}
.editor-toolbar > * { pointer-events: auto; }
.selection-bar {
  display: flex;
  align-items: center;
  gap: 2px;
  padding: 1px;
  border: 1px solid var(--border-strong);
  border-radius: var(--r-pill);
  background: var(--bg-elevated);
  box-shadow: var(--elev-floating, var(--shadow-1));
}
.fmt {
  flex: none;
  font: inherit;
  font-size: var(--fs-xs);
  color: var(--text-secondary);
  background: var(--bg-surface);
  border: 1px solid var(--border-subtle);
  border-radius: var(--qio-ui-radius);
  padding: 1px var(--sp-2);
  cursor: pointer;
  white-space: nowrap;
}
.fmt-sel { padding: 0 6px; font-weight: 600; }
.fmt-sel[data-im="card-sel-fmt-italic"] { font-style: italic; font-weight: 400; }
/* 当前选区已经是这个格式：可见高亮 + aria-pressed 是同一份状态（不是两套判断）。 */
.fmt-sel[aria-pressed="true"] {
  color: var(--text-strong);
  background: var(--accent-soft);
  border-color: var(--accent);
}
.fmt-menu-btn {
  flex: none;
  font: inherit;
  font-size: var(--fs-xs);
  color: var(--text-secondary);
  background: var(--bg-elevated);
  border: 1px solid var(--border-subtle);
  border-radius: var(--r-pill);
  padding: 1px var(--sp-2);
  cursor: pointer;
  opacity: 0;
  transition: opacity var(--dur-fast, 120ms) var(--ease-1, ease);
  white-space: nowrap;
}
/* 键盘到达 / 菜单展开 / 编辑面内有焦点：入口显形（不是常驻命令排） */
.fmt-menu-btn:focus-visible,
.fmt-menu-btn.is-open,
.fmt-menu-btn[aria-expanded="true"],
.text-card-editor:focus-within .fmt-menu-btn { opacity: 1; }
.fmt-more-panel {
  position: absolute;
  top: calc(100% + var(--sp-1));
  right: 0;
  z-index: 3;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-1);
  /* 包含块现在是整条编辑面（.editor-toolbar 左右贴边）：
     绝对定位面板按真实卡片宽度收缩，不再被「格式」按钮的 42px 宽压成 88px。 */
  width: max-content;
  max-width: min(340px, 100%);
  padding: var(--sp-1);
  border: 1px solid var(--border-strong);
  border-radius: var(--qio-ui-radius);
  background: var(--bg-elevated);
  box-shadow: var(--elev-floating, var(--shadow-2));
}
.fmt:hover { color: var(--text-strong); border-color: var(--border-strong); }
.fmt:focus-visible { outline: 2px solid var(--focus-ring); outline-offset: 1px; }
.fmt-menu-btn:hover { color: var(--text-strong); border-color: var(--border-strong); }
.fmt-menu-btn:focus-visible { outline: 2px solid var(--focus-ring); outline-offset: 1px; }
.fmt:disabled { color: var(--text-faint); cursor: default; }

/*
  编辑面：等宽字体（三声部里的数据声部）—— 代码块、缩进与围栏都必须看得到空白。
  不重建 DOM、不拦输入：原生撤销/重做、光标与选区都由浏览器负责（格式动作优先走
  浏览器原生命令）。white-space: pre-wrap 保住行首缩进与连续空格；空行靠 BR 占位。

  overflow: hidden + 脚本里的 autosize：基础档编辑框自己**从不滚动**，高度跟随内容长；
  纵向滚动因此只有卡片正文这一层（否则就是外层正文 + 内层编辑框两处各滚一段）。
  fill 档（板面编辑态）由父级 flex 定高、编辑框自己滚动，规则见上面的 .is-fill 块。
*/
.editor {
  width: 100%;
  box-sizing: border-box;
  font-family: var(--mono);
  font-size: var(--fs-sm);
  line-height: var(--lh-base);
  color: var(--text-primary);
  background: var(--bg-inset);
  border: 1px solid var(--border-strong);
  border-radius: var(--qio-ui-radius);
  padding: var(--sp-2);
  overflow: hidden;
  resize: vertical;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  tab-size: 2;
  caret-color: var(--text-strong);
}
.editor:focus-visible { outline: 2px solid var(--focus-ring); outline-offset: 1px; }
/* 受控行节点：每行一个块；空行里的 BR 由渲染器补上（jsdom 里没有布局也能读回文本）。 */
.editor :deep(.line) { min-height: calc(var(--lh-base) * 1em); }
/* 行内格式必须“即时可见”，而且不能只靠颜色（粗体 / 斜体 / 删除线 / 等宽代码）。 */
.editor :deep(strong) { font-weight: 700; color: var(--text-strong); }
.editor :deep(em) { font-style: italic; }
.editor :deep(del) { text-decoration: line-through; color: var(--text-muted); }
.editor :deep(code) {
  font-family: var(--mono);
  font-size: 0.95em;
  padding: 0 2px;
  border-radius: 3px;
  background: var(--bg-surface);
  border: 1px solid var(--border-subtle);
  color: var(--text-strong);
}

.fmt-note { margin: 0; font-size: var(--fs-xs); color: var(--text-secondary); line-height: var(--lh-tight); }

/* 链接行：就地输入网址；窄容器里按钮换行，不把卡片撑宽 */
.link-row {
  display: flex;
  flex-direction: column;
  gap: var(--sp-1);
  min-width: 0;
  padding: var(--sp-2);
  border: 1px solid var(--border-strong);
  border-radius: var(--qio-ui-radius);
  background: var(--bg-elevated);
}
.link-row-label {
  font-size: var(--fs-xs);
  color: var(--text-secondary);
  overflow-wrap: anywhere;
}
.link-row-line {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-1);
  min-width: 0;
}
.link-row-input {
  flex: 1 1 160px;
  min-width: 0;
  height: 28px;
  padding: 0 var(--sp-2);
  border: 1px solid var(--border-strong);
  border-radius: var(--qio-ui-radius);
  background: var(--bg-inset);
  color: var(--text-primary);
  font-family: var(--mono);
  font-size: var(--fs-xs);
}
.link-row-input:focus-visible {
  outline: 2px solid var(--focus-ring);
  outline-offset: 1px;
}
.link-row-error {
  margin: 0;
  font-size: var(--fs-xs);
  color: var(--danger);
  overflow-wrap: anywhere;
}
</style>
