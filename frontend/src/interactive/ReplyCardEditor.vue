<!--
  成果卡原位编辑器（本轮：kind="reply" 的成果卡）。

  和文字卡的 TextCardEditor 不同：成果卡正文是完整 GFM，标题、嵌套列表、引用、表格、
  带语言的代码块都可能在。这里不把正文压成纯文本，也不另做“源码 / 预览”两栏：

  - 进入编辑时用与 MarkdownContent 同一条 remark/GFM 管线解析，按顶层块渲染成语义 DOM；
  - 整个正文是**一个持续挂载的 contenteditable**，光标直接落在排版后的正文里；
  - 输入时只从“当前这一个块”的 DOM 序列化回 Markdown，替换原文里该块的源码区间；
    其余块逐字不动（链接地址、表格结构、代码语言、缩进都来自原 Markdown）；
  - 不重建编辑面：光标、选区、中文输入法与浏览器原生撤销都由 contenteditable 负责。

  安全边界：原始 Markdown 只经解析器变成 mdast 再生成 DOM；文本一律 escape，不执行
  原始 HTML。编辑态里的链接是带 data-href 的 span（不是可导航的 <a>），点链接文字只放光标。
-->
<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref, watch } from "vue";
import {
  renderReplyDocument,
  replyPlainText,
  serializeReplyBlock,
  type ReplyBlockMeta,
} from "./replyMarkdown";

const props = withDefaults(
  defineProps<{
    /** 父组件权威的当前 Markdown（正式正文或未完成草稿）。 */
    value: string;
    readonly?: boolean;
  }>(),
  { readonly: false },
);

const emit = defineEmits<{
  /** 用户改动了正文：给出完整的新 Markdown（不是 HTML，也不是纯文本）。 */
  (e: "change", source: string): void;
  /** Esc 且没有局部层可关：交给卡片走既有 finishEdit。 */
  (e: "escape"): void;
}>();

const surface = ref<HTMLDivElement | null>(null);
const renderedHtml = ref("");

/** 当前正文（与父组件 value 同步；输入时先更新它，避免父组件回写时重建 DOM）。 */
let text = "";
let blocks: ReplyBlockMeta[] = [];
let composing = false;
let copyTimer: ReturnType<typeof setTimeout> | null = null;
let copyButton: HTMLElement | null = null;

function rebuild(source: string): void {
  text = String(source ?? "");
  const doc = renderReplyDocument(text);
  blocks = doc.blocks;
  renderedHtml.value = doc.html;
}

rebuild(props.value);

watch(
  () => props.value,
  (next) => {
    const source = String(next ?? "");
    // 自己输入后父组件回写的同一份文本：不重建 DOM，光标 / 选区 / 撤销都不动。
    if (source === text) return;
    rebuild(source);
  },
);

function blockOf(node: Node | null): HTMLElement | null {
  const element =
    node && node.nodeType === 1
      ? (node as HTMLElement)
      : node && node.parentElement
        ? node.parentElement
        : null;
  return element?.closest?.('[data-reply-block]') as HTMLElement | null;
}

/** 把当前块 DOM 的变化写回原文：只替换这一块的源码区间，其它块逐字保留。 */
function syncBlock(block: HTMLElement): void {
  const index = Number(block.getAttribute("data-reply-block"));
  const meta = blocks[index];
  if (!meta) return;
  const markdown = serializeReplyBlock(block);
  const next = text.slice(0, meta.start) + markdown + text.slice(meta.end);
  if (next === text) return;
  const delta = markdown.length - (meta.end - meta.start);
  text = next;
  meta.end = meta.start + markdown.length;
  for (let i = index + 1; i < blocks.length; i += 1) {
    blocks[i].start += delta;
    blocks[i].end += delta;
  }
  emit("change", next);
}

/** 输入 / 撤销 / 粘贴 / 换行之后的唯一同步入口（只序列化当前块，不重建 DOM）。 */
function syncFromSelection(): void {
  const selection = typeof window !== "undefined" ? window.getSelection() : null;
  const block = blockOf(selection?.anchorNode ?? null);
  if (block) syncBlock(block);
}

function onInput(event: Event): void {
  if (props.readonly) return;
  // 真实输入事件的目标就在被改的块里；没有 event.target 的合成输入才回落到选区。
  const block = blockOf(event.target as Node | null) ?? blockOf(
    typeof window !== "undefined" ? window.getSelection()?.anchorNode ?? null : null,
  );
  if (block) syncBlock(block);
}

/* ------------------------------------------------------------------ */
/* 键盘：Esc 交给卡片；Enter 在代码块里是真换行，在表格单元格里不换行    */
/* ------------------------------------------------------------------ */

function insertPlainText(value: string): void {
  const selection = typeof window !== "undefined" ? window.getSelection() : null;
  if (!selection || !selection.rangeCount) return;
  if (typeof document.execCommand === "function") {
    try {
      if (document.execCommand("insertText", false, value)) {
        syncFromSelection();
        return;
      }
    } catch {
      // 原生命令不可用：走等价 Range 插入（保持同一条同步路径）
    }
  }
  const range = selection.getRangeAt(0);
  range.deleteContents();
  const node = document.createTextNode(value);
  range.insertNode(node);
  const caret = document.createRange();
  caret.setStart(node, node.data.length);
  caret.collapse(true);
  selection.removeAllRanges();
  selection.addRange(caret);
  syncFromSelection();
}

function insertLineBreak(): void {
  const selection = typeof window !== "undefined" ? window.getSelection() : null;
  if (!selection || !selection.rangeCount) return;
  if (typeof document.execCommand === "function") {
    try {
      if (document.execCommand("insertLineBreak")) {
        syncFromSelection();
        return;
      }
      if (document.execCommand("insertHTML", false, "<br>")) {
        syncFromSelection();
        return;
      }
    } catch {
      // 回落到 Range
    }
  }
  const range = selection.getRangeAt(0);
  range.deleteContents();
  const br = document.createElement("br");
  range.insertNode(br);
  const caret = document.createRange();
  caret.setStartAfter(br);
  caret.collapse(true);
  selection.removeAllRanges();
  selection.addRange(caret);
  syncFromSelection();
}

function onKeydown(event: KeyboardEvent): void {
  if (event.isComposing || composing || event.keyCode === 229) return;
  if (event.key === "Escape") {
    event.stopPropagation();
    emit("escape");
    return;
  }
  if (event.key !== "Enter") return;
  const target = event.target as HTMLElement | null;
  if (!target || !target.closest?.('[data-reply-block]')) return;
  if (target.closest("pre")) {
    // 代码块里的回车是代码正文的一行，不能变成 div / p 的浏览器结构。
    event.preventDefault();
    insertPlainText("\n");
    return;
  }
  if (target.closest("td, th")) {
    // GFM 表格单元格没有换行语义；先把光标留在单元格里。
    event.preventDefault();
    return;
  }
  if (target.closest("h1, h2, h3, h4, h5, h6, p, li, blockquote")) {
    event.preventDefault();
    insertLineBreak();
  }
}

function onPaste(event: ClipboardEvent): void {
  event.preventDefault();
  if (props.readonly) return;
  const raw = event.clipboardData?.getData("text/plain") ?? "";
  if (!raw) return;
  insertPlainText(raw.replace(/\r\n?/g, "\n"));
}

function onCompositionStart(): void {
  composing = true;
}

function onCompositionEnd(): void {
  composing = false;
  // 组合输入结束后 DOM 才稳定：按最终块内容同步（不重建编辑面）。
  syncFromSelection();
}

/* ------------------------------------------------------------------ */
/* 链接与代码块复制：编辑态不打开外链；复制仍只复制那一段代码           */
/* ------------------------------------------------------------------ */

async function writeClipboard(value: string): Promise<boolean> {
  try {
    const clipboard = navigator.clipboard;
    if (!clipboard || typeof clipboard.writeText !== "function") return false;
    await clipboard.writeText(value);
    return true;
  } catch {
    return false;
  }
}

function resetCopyButton(): void {
  if (!copyButton) return;
  copyButton.textContent = "复制";
  copyButton.classList.remove("fail");
  copyButton.removeAttribute("title");
}

async function copyCode(button: HTMLElement): Promise<void> {
  const block = button.closest(".code-block");
  const code = block?.querySelector("pre code") as HTMLElement | null;
  if (!code) return;
  copyButton = button;
  resetCopyButton();
  const ok = await writeClipboard(replyPlainText(code));
  button.textContent = ok ? "已复制" : "复制失败";
  button.classList.toggle("fail", !ok);
  if (!ok) button.title = "复制失败：可以选中代码后按 Ctrl+C 手动复制，或再点一次重试";
  if (copyTimer) clearTimeout(copyTimer);
  copyTimer = setTimeout(resetCopyButton, ok ? 1600 : 2400);
}

function onClick(event: MouseEvent): void {
  const target = event.target as HTMLElement | null;
  if (!target) return;
  const copy = target.closest(".code-copy") as HTMLElement | null;
  if (copy) {
    event.preventDefault();
    event.stopPropagation();
    void copyCode(copy);
    return;
  }
  if (target.closest(".reply-edit-link")) {
    // 链接文字在编辑态只是正文：不启动外链，也不让画布手势接手。
    event.preventDefault();
    event.stopPropagation();
  }
}

function onMouseDown(event: MouseEvent): void {
  const target = event.target as HTMLElement | null;
  if (target?.closest(".code-copy")) event.preventDefault();
}

/* ------------------------------------------------------------------ */
/* 焦点：首次点「编辑」把光标落到正文开头                                */
/* ------------------------------------------------------------------ */

function firstEditableText(root: HTMLElement): Text | null {
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
  let node = walker.nextNode();
  while (node) {
    const textNode = node as Text;
    const parent = textNode.parentElement;
    if (parent && !parent.closest("button, .code-copy, .task-checkbox") && textNode.data.length > 0) {
      return textNode;
    }
    node = walker.nextNode();
  }
  return null;
}

function focusStart(): void {
  const el = surface.value;
  if (!el) return;
  el.focus();
  const source = firstEditableText(el) ?? null;
  const selection = window.getSelection();
  if (!selection) return;
  const range = document.createRange();
  if (source) {
    range.setStart(source, 0);
  } else {
    // 空正文没有文本节点：光标要落在第一个可编辑语义块**里面**（空的 p / 标题 / 单元格），
    // 不能落在块包装 div 上 —— 那样输入的文字会跑到块外，序列化时被丢掉。
    const block = el.querySelector('[data-reply-block]') ?? el;
    const target = block.querySelector('h1, h2, h3, h4, h5, h6, p, li, td, th, pre code') ?? block;
    range.setStart(target, 0);
  }
  range.collapse(true);
  selection.removeAllRanges();
  selection.addRange(range);
}

onMounted(() => {
  // v-html 已在挂载时写入；这里只确保外部传入的初值真的解析过一次。
  if (!renderedHtml.value) rebuild(props.value);
});

onBeforeUnmount(() => {
  if (copyTimer) clearTimeout(copyTimer);
});

defineExpose({ focusStart });
</script>

<template>
  <div class="reply-card-editor" data-im="card-reply-editor" data-qio-fit>
    <div
      ref="surface"
      class="reply-editor-surface"
      data-im="card-editor"
      :contenteditable="readonly ? 'false' : 'true'"
      role="textbox"
      aria-multiline="true"
      :aria-readonly="readonly ? 'true' : 'false'"
      aria-label="编辑成果卡正文（标题、列表、表格和代码都保持排版）"
      spellcheck="false"
      @input="onInput"
      @keydown="onKeydown"
      @paste="onPaste"
      @compositionstart="onCompositionStart"
      @compositionend="onCompositionEnd"
      @click="onClick"
      @mousedown="onMouseDown"
      v-html="renderedHtml"
    ></div>
  </div>
</template>

<style scoped>
.reply-card-editor {
  display: flex;
  flex-direction: column;
  flex: 0 0 auto;
  min-width: 0;
  max-width: 100%;
}
/*
  正文排版沿用 MarkdownContent 的阅读口径：同样的字号、行距、行宽与代码 / 表格规则。
  v-html 插入的节点不在 scoped 属性里，因此统一用 :deep() 取同一份外观。
  这一层**不建自己的滚动容器**：纵向滚动仍只由卡片正文 .card-body 承担。
*/
.reply-editor-surface {
  min-width: 0;
  max-width: 100%;
  font-size: 14px;
  line-height: 1.65;
  color: var(--text-primary);
  overflow-wrap: anywhere;
  outline: none;
  caret-color: var(--text-strong);
  user-select: text;
  -webkit-user-select: text;
}
.reply-editor-surface:focus-visible { outline: 2px solid var(--focus-ring); outline-offset: 2px; border-radius: 4px; }
.reply-editor-surface :deep(p),
.reply-editor-surface :deep(li),
.reply-editor-surface :deep(blockquote) { max-width: var(--measure); }
.reply-editor-surface :deep(p) { margin: 0.4em 0; }
.reply-editor-surface :deep(ul),
.reply-editor-surface :deep(ol) { margin: 0.4em 0; padding-left: 1.4em; }
.reply-editor-surface :deep(li) { margin: 0.2em 0; }
.reply-editor-surface :deep(ul.contains-task-list) { list-style: none; padding-left: 0; }
.reply-editor-surface :deep(li.task-list-item) { list-style: none; min-width: 0; }
.reply-editor-surface :deep(.task-checkbox) {
  width: 13px; height: 13px; margin: 0 6px 0 0;
  vertical-align: -2px;
  accent-color: var(--accent);
  pointer-events: none;
}
.reply-editor-surface :deep(h1),
.reply-editor-surface :deep(h2),
.reply-editor-surface :deep(h3) { margin: 0.8em 0 0.4em; }
.reply-editor-surface :deep(h4),
.reply-editor-surface :deep(h5),
.reply-editor-surface :deep(h6) { margin: 1em 0 0.4em; }
.reply-editor-surface :deep(blockquote) {
  border-left: 3px solid var(--accent);
  margin: 0.4em 0;
  padding-left: 10px;
  color: var(--text-secondary);
}
.reply-editor-surface :deep(.code-block) { position: relative; margin: 0.5em 0; }
.reply-editor-surface :deep(pre) {
  background: var(--bg-elevated);
  border-radius: 8px;
  padding: 10px 12px;
  max-width: 100%;
  min-width: 0;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  word-break: normal;
  overflow-x: clip;
  tab-size: 4;
  margin: 0;
}
.reply-editor-surface :deep(pre code) {
  font-family: var(--mono);
  font-size: 12.5px;
  white-space: pre-wrap;
  outline: none;
}
.reply-editor-surface :deep(.code-copy) {
  position: absolute;
  top: 6px;
  right: 8px;
  z-index: 1;
  font-family: var(--sans);
  font-size: 11px;
  line-height: 1;
  padding: 5px 10px;
  border-radius: var(--r-sm);
  border: 1px solid var(--border-strong);
  background: var(--bg-surface);
  color: var(--text-secondary);
  cursor: pointer;
  opacity: 0;
  transition: opacity var(--dur-fast) var(--ease), color var(--dur-fast) var(--ease);
}
.reply-editor-surface :deep(.code-block:hover .code-copy),
.reply-editor-surface :deep(.code-copy:focus-visible) { opacity: 1; }
@media (hover: none) {
  .reply-editor-surface :deep(.code-copy) { opacity: 1; }
}
.reply-editor-surface :deep(.code-copy:hover) { color: var(--accent); border-color: var(--accent); }
.reply-editor-surface :deep(.code-copy.fail) { color: var(--danger); border-color: var(--danger); opacity: 1; }
.reply-editor-surface :deep(code.inline) {
  background: var(--bg-accent-subtle);
  border-radius: 4px;
  padding: 1px 5px;
  overflow-wrap: anywhere;
}
.reply-editor-surface :deep(.qio-table-wrap) { max-width: 100%; min-width: 0; overflow-x: clip; }
.reply-editor-surface :deep(table) { margin: 0.5em 0; }
.reply-editor-surface :deep(.reply-edit-link) {
  color: var(--link);
  text-decoration: underline;
  text-underline-offset: 2px;
  cursor: text;
}
.reply-editor-surface :deep(.reply-edit-link.is-blocked) {
  color: var(--text-secondary);
  text-decoration: underline dotted;
}
.reply-editor-surface :deep(.reply-edit-image),
.reply-editor-surface :deep(.reply-edit-html) { color: var(--text-secondary); }
.reply-editor-surface :deep(hr) { border: 0; border-top: 1px solid var(--border-subtle); margin: 0.8em 0; }
.reply-editor-surface :deep(.reply-empty-line) { min-height: 1.65em; }
.reply-editor-surface :deep(.reply-block) { min-width: 0; }
</style>
