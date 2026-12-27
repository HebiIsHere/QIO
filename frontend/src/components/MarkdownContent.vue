<script lang="ts">
/**
 * Markdown 渲染（remark 管线 → 自定义 mdast → HTML 渲染器）。
 * 支持的语法就是「remark-parse + GFM」这一套（标题 / 列表 / 表格 / 代码块 / 任务列表 /
 * 链接 / 引用 …）；**没有 directive**：它会把 `15:00` 里的 `:00` 当成指令吞掉
 * （QIO 0.38 #1，见 utils/markdownTree.ts 的说明）。
 *
 * 这一块是**模块级**：解析管线只建一次、代码高亮结果做记忆化；
 * 组件实例只负责「显现动画」与交互（复制代码、外链安全）。
 */
import { toString as mdastToString } from "mdast-util-to-string";
import { qioColumnLabel } from "../utils/qioTable";
import { parseMarkdownTree } from "../utils/markdownTree";
import hljs from "highlight.js/lib/core";
import { isSafeExternalUrl } from "../utils/externalLink";
import javascript from "highlight.js/lib/languages/javascript";
import typescript from "highlight.js/lib/languages/typescript";
import python from "highlight.js/lib/languages/python";
import json from "highlight.js/lib/languages/json";
import bash from "highlight.js/lib/languages/bash";
import css from "highlight.js/lib/languages/css";
import xml from "highlight.js/lib/languages/xml";
hljs.registerLanguage("javascript", javascript);
hljs.registerLanguage("typescript", typescript);
hljs.registerLanguage("python", python);
hljs.registerLanguage("json", json);
hljs.registerLanguage("bash", bash);
hljs.registerLanguage("css", css);
hljs.registerLanguage("xml", xml);

/**
 * 解析器单例已移到 utils/markdownTree：结果卡原位编辑与阅读态必须共用同一条管线。
 * 这里不再自己建 processor（流式期间也不会每帧新建）。
 */

/**
 * 表格序号：给每个表格一份稳定身份，用来把单元格与表头列关联起来
 * （th 的 id / td 的 headers）。复制、导出、无障碍全部读同一份原数据。
 */
let tableSeq = 0;

/**
 * 代码高亮记忆化：同一 (语言, 代码) 只真正高亮一次。
 * 流式期间同一代码块会被反复解析（前缀不变时内容也不变），没有缓存就会反复跑 hljs。
 * 上限到达时整体清空（简单、可预测），避免缓存无界增长。
 */
const HIGHLIGHT_CACHE_LIMIT = 200;
const highlightCache = new Map<string, string>();

function highlightCode(lang: string, value: string): string {
  if (!lang || !hljs.getLanguage(lang)) return escapeHtml(value);
  const key = `${lang}\u0000${value}`;
  const cached = highlightCache.get(key);
  if (cached !== undefined) return cached;
  const html = hljs.highlight(value, { language: lang }).value;
  if (highlightCache.size >= HIGHLIGHT_CACHE_LIMIT) highlightCache.clear();
  highlightCache.set(key, html);
  return html;
}

function escapeHtml(text: string): string {
  return text
    .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function renderInline(children: any[]): string {
  if (!children) return "";
  return children.map(renderNode).join("");
}

function renderNode(node: any): string {
  switch (node.type) {
    case "text":
      return escapeHtml(node.value ?? "");
    case "strong":
      return `<strong>${renderInline(node.children)}</strong>`;
    case "emphasis":
      return `<em>${renderInline(node.children)}</em>`;
    case "delete":
      return `<del>${renderInline(node.children)}</del>`;
    case "inlineCode":
      return `<code class="inline">${escapeHtml(node.value ?? "")}</code>`;
    case "link": {
      // 模型给的 URL 不可信：只有白名单 scheme 才渲染成可点链接，
      // 其余（javascript: / data: / file: / vbscript: …）退化为纯文本。
      const url = typeof node.url === "string" ? node.url : "";
      const label = renderInline(node.children);
      if (!isSafeExternalUrl(url)) {
        return `<span class="link-blocked" title="已阻止不安全的链接">${label}</span>`;
      }
      return `<a href="${escapeHtml(url.trim())}" class="ext-link" rel="noopener noreferrer nofollow" target="_blank">${label}</a>`;
    }
    case "break":
      return "<br />";
    default:
      return renderInline(node.children ?? []);
  }
}

function renderBlock(node: any): string {
  switch (node.type) {
    case "root":
      return (node.children ?? []).map(renderBlock).join("\n");
    case "heading":
      const level = node.depth || 2;
      return `<h${level}>${renderInline(node.children)}</h${level}>`;
    case "paragraph":
      return `<p>${renderInline(node.children)}</p>`;
    case "blockquote":
      return `<blockquote>${(node.children ?? []).map(renderBlock).join("\n")}</blockquote>`;
    case "list": {
      const tag = node.ordered ? "ol" : "ul";
      /**
       * GFM 任务列表：只要有一个列表项带 `checked`，整张列表就是任务列表。
       * 标记同时给 CSS（去掉圆点 / 序号）与测试读，语义由 listItem 自己渲染。
       */
      const task = (node.children ?? []).some((item: any) => typeof item?.checked === "boolean");
      const cls = task ? ' class="contains-task-list"' : "";
      return `<${tag}${cls}>${(node.children ?? []).map((item: any) => renderBlock(item)).join("")}</${tag}>`;
    }
    case "listItem": {
      /**
       * 列表项是**块容器**，不是行内片段：段落、代码块、子列表、引用、表格
       * 都要按块语义递归渲染。旧实现用 renderInline 处理 listItem.children，
       * 于是 fenced code 整个消失、嵌套列表被拼成文本、表格只剩文字没有结构。
       *
       * 紧凑列表（无空行）的单项段落不包 <p>，保持与标准 Markdown 一致的观感；
       * 松散列表/多项内容走 renderBlock，段落与其它块各自成结构。
       */
      const children = node.children ?? [];
      const unwrapParagraph =
        node.spread !== true && children.length === 1 && children[0]?.type === "paragraph";
      const inner = children
        .map((child: any) =>
          unwrapParagraph && child.type === "paragraph"
            ? renderInline(child.children)
            : renderBlock(child),
        )
        .join("\n");
      /**
       * GFM 任务列表项（`- [x] 已完成` / `- [ ] 未完成`）：
       * 渲染成**只读**复选框 —— `disabled` 保证用户改不了原文，`aria-label` 把「已完成 /
       * 未完成」如实说出来（不靠颜色或对勾图形单独承载状态）。两个都缺会被读屏漏掉状态，
       * 所以它们是这一分支的硬要求。
       */
      if (typeof node.checked === "boolean") {
        const done = node.checked === true;
        const box =
          '<input class="task-checkbox" type="checkbox" disabled' +
          (done ? " checked" : "") +
          ' aria-label="' + (done ? "已完成" : "未完成") + '" />';
        return '<li class="task-list-item">' + box + inner + "</li>";
      }
      return `<li>${inner}</li>`;
    }
    case "code": {
      const lang = node.lang || "";
      const html = highlightCode(lang, node.value ?? "");
      // 代码块带 hover 复制按钮（长代码不用手动选择）
      const label = escapeHtml(lang || "code");
      return (
        `<div class="code-block" data-lang="${label}">` +
        `<button class="code-copy" type="button" aria-label="复制代码">复制</button>` +
        `<pre><code class="hljs">${html}</code></pre>` +
        `</div>`
      );
    }
    case "thematicBreak":
      return "<hr />";
    case "table": {
      /**
       * 对话表格：受**实际所属正文**宽度约束，绝不横向滚动、绝不裁切。
       * 列数/内容让每列过窄时由 useQioTables 切到记录模式（列名 + 值），
       * 保留原记录顺序、列顺序、表头与内容；显示重排不改写数据。
       */
      const rows = node.children ?? [];
      const headerRow = rows[0]?.children ?? [];
      const bodyRows = rows.slice(1);
      const rawLabels = headerRow.map((c: any) => mdastToString(c).replace(/\s+/g, " ").trim());
      const repeats = new Map<string, number>();
      for (const label of rawLabels) repeats.set(label, (repeats.get(label) ?? 0) + 1);
      const labels = rawLabels.map((label: string, i: number) =>
        qioColumnLabel(label, i, label !== "" && (repeats.get(label) ?? 0) > 1),
      );
      /**
       * 表格身份必须**只取决于源码**（同一 source → 同一 HTML）：
       * 以前用模块级自增序号，于是「流式渲染的最后一帧」与「一次性渲染」结果不同
       * （MarkdownStreaming 用例直接把它抓出来了），流式期间每次重解析还会让 id/headers 抖动。
       * 现在优先用 mdast 节点的源码偏移（稳定、且前缀渲染下不变），没有位置信息时才退回本次渲染内的序号。
       */
      const startOffset = node.position?.start?.offset;
      const tableId =
        typeof startOffset === "number" ? "qio-t" + startOffset : "qio-tn" + ++tableSeq;
      const labelOf = (i: number) => labels[i] ?? qioColumnLabel("", i, false);
      const head = headerRow
        .map(
          (c: any, i: number) =>
            '<th id="' + tableId + "-c" + (i + 1) + '" scope="col" data-col="' + (i + 1) +
            '" data-label="' + escapeHtml(labelOf(i)) + '">' + renderInline(c.children) + "</th>",
        )
        .join("");
      const body = bodyRows
        .map((row: any) => {
          const cells = (row.children ?? [])
            .map(
              (c: any, i: number) =>
                '<td data-col="' + (i + 1) + '" data-label="' + escapeHtml(labelOf(i)) +
                '" headers="' + tableId + "-c" + (i + 1) + '">' + renderInline(c.children) + "</td>",
            )
            .join("");
          return "<tr>" + cells + "</tr>";
        })
        .join("");
      // 不再有「可横向滚动的表格容器」：宽度由正文说话，过窄由记录模式解决
      return (
        '<div class="table-wrap qio-table-wrap" data-qio-table="1" data-qio-fit data-mode="table"' +
        ' data-cols="' + labels.length + '" data-rows="' + bodyRows.length + '">' +
        '<table class="qio-table">' +
        '<caption class="qio-sr-only">表格，' + labels.length + " 列 " + bodyRows.length + " 行</caption>" +
        "<thead><tr>" + head + "</tr></thead><tbody>" + body + "</tbody></table></div>"
      );
    }
    default:
      return renderInline(node.children ?? []);
  }
}

/** Phase 3C：流式 Markdown 合并解析的默认间隔与最长等待上限（毫秒）。 */
export const MARKDOWN_STREAM_INTERVAL_MS = 80;
export const MARKDOWN_STREAM_MAX_WAIT_MS = 240;

/** 解析热点观测口径（只读计数，供性能探针 / 测试观测；不参与渲染结果）。 */
export interface MarkdownRenderStats {
  count: number;
  totalMs: number;
  lastMs: number;
}
const renderStats: MarkdownRenderStats = { count: 0, totalMs: 0, lastMs: 0 };

/** 把观测计数清零（不改变解析器 / 缓存 / 渲染结果）。 */
export function resetMarkdownMetrics(): void {
  renderStats.count = 0;
  renderStats.totalMs = 0;
  renderStats.lastMs = 0;
}

function statNow(): number {
  return typeof performance !== "undefined" && typeof performance.now === "function"
    ? performance.now()
    : Date.now();
}

/**
 * 解析入口：Markdown 源码 → HTML。
 * 组件只通过它解析（便于把这个热点单独观测 / 计数），解析结果只取决于入参。
 * `stats` 只累计真实发生的解析次数与耗时（毫秒）；不影响任何输出。
 */
export const markdownPipeline = {
  stats: renderStats,
  resetMetrics: resetMarkdownMetrics,
  render(source: string): string {
    const started = statNow();
    const html = renderBlock(parseMarkdownTree(source));
    const elapsed = statNow() - started;
    renderStats.count += 1;
    renderStats.totalMs += elapsed;
    renderStats.lastMs = elapsed;
    return html;
  },
};
</script>

<script setup lang="ts">
/**
 * 显现动画：把「解析」与「逐字点亮」解耦。
 *
 * - `shown` 不再由 requestAnimationFrame 每帧推进，而是按批次节拍（≥100ms）推进，
 *   所以解析频率 ≤ 10 次/秒，与帧率无关；
 * - 渲染的仍然是 source 的**前缀**，任意中间状态的 DOM 与旧实现逐状态一致（不闪、不跳）；
 * - 落定（reveal 变 false）时立刻推进到 source.length，
 *   保证最终 DOM 就是「一次完整的 source 解析」。
 */
import { computed, onBeforeUnmount, ref, watch } from "vue";
// isSafeExternalUrl 已由模块级 <script> 块导入（同一模块作用域，不能重复导入）
import { openExternal } from "../utils/externalLink";
import { useQioTables } from "../composables/useQioTables";

const props = defineProps<{
  source: string;
  /** 逐字打字机：完整结构先渲染，再按文档顺序逐字符点亮 */
  reveal?: boolean;
  /** 字符/秒（三档 25/50/75），null 时按 3 秒封顶自适应 */
  cps?: number | null;
  /** 观测到的真实增量到达间隔（毫秒）。给了它就以它为准，不再用字/秒估算。 */
  paceMs?: number | null;
  /**
   * Phase 3C（可选，默认 false = 既有同步行为）：这条正文仍在流式增长。
   * 为 true 时每来一次 source 变更只记下最新原文，解析合并到 ~80ms 一次、并有最长等待
   * 上限（持续增长也不会饿死渲染）；为 false（落定 / 停止 / 失败 / 历史消息）立刻落盘
   * —— 只对仍在流式且非 reveal 的路径生效，不改打字机动画或以 source 推进的解析节奏。
   */
  streaming?: boolean;
}>();

/** 增量渲染：reveal 时按已产出字符量喂给 Markdown，气泡随内容增长 */
const shown = ref(props.reveal ? 0 : props.source.length);

/**
 * 批次节拍下限：100ms ⇒ 解析 ≤ 10 次/秒（spec：解析频率按批次节流）。
 * 上限 200ms：再慢就会明显落后于模型输出。
 */
const MIN_BATCH_MS = 100;
const MAX_BATCH_MS = 200;

function batchMsOf(paceMs: number | null): number {
  const base = paceMs ?? MIN_BATCH_MS;
  return Math.max(MIN_BATCH_MS, Math.min(base, MAX_BATCH_MS));
}

// 当前动画段落（起点 / 目标 / 时长 / 节拍）与正在跑的批次计时器
let batchTimer: ReturnType<typeof setTimeout> | null = null;
let animStart = 0;
let animFrom = 0;
let animTarget = 0;
let animDur = 0;
let animStep = MIN_BATCH_MS;

function stopReveal() {
  if (batchTimer !== null) {
    clearTimeout(batchTimer);
    batchTimer = null;
  }
}

/** 落定：立刻显示完整内容（不再按节拍慢慢长）。 */
function settle(total: number) {
  stopReveal();
  shown.value = total;
}

/**
 * 批次节拍：每次只推进到「这一拍应该点亮的字符数」。
 * 注意它不依赖 requestAnimationFrame —— 解析次数因此与帧数无关。
 */
function tick() {
  const p = Math.min(1, (Date.now() - animStart) / animDur);
  shown.value = Math.round(animFrom + p * (animTarget - animFrom));
  batchTimer = p < 1 ? setTimeout(tick, animStep) : null;
}

/**
 * 从 fromLen 继续点亮到 total：不回到 0，只推进新增部分。
 * 已有内容保持不动（不闪、不跳、不重播动画）。
 *
 * 新内容到达时只**改写当前段落**，不打断已经在跑的节拍链 ——
 * 否则每来一个增量都重置计时器，持续流式时永远等不到下一拍。
 */
function animateFrom(fromLen: number, total: number, cps: number, paceMs: number | null = null) {
  if (fromLen >= total) {
    settle(total);
    return;
  }
  const remaining = total - fromLen;
  // 有真实到达节奏就按它走（与模型实际速度一致）；没有时退回字/秒估计。
  const naturalMs = paceMs != null ? paceMs : (remaining / Math.max(1, cps)) * 1000;
  // 兜底追赶：积压超过 200 字时这一段压到 600ms 内，绝不把「逐字」变成明显落后。
  const capMs = remaining > 200 ? 600 : 3000;
  const durMs = Math.max(60, Math.min(naturalMs, capMs));
  animFrom = fromLen;
  animTarget = total;
  animDur = durMs;
  animStart = Date.now();
  animStep = batchMsOf(paceMs);
  if (batchTimer === null) batchTimer = setTimeout(tick, animStep);
}

watch(
  () => [props.source, props.reveal] as const,
  ([source, reveal], prev) => {
    const [prevSource, prevReveal] = prev ?? (["", false] as const);
    const cps = props.cps ?? 50;
    if (!reveal) {
      settle(source.length);
      return;
    }
    // 刚切到 reveal：从头点亮
    if (!prevReveal) {
      shown.value = 0;
      animateFrom(0, source.length, cps);
      return;
    }
    if (source === prevSource) return;
    // 追加：从已点亮位置继续；被替换（非追加）：重新开始
    if (!source.startsWith(prevSource)) {
      shown.value = 0;
      animateFrom(0, source.length, cps);
      return;
    }
    animateFrom(Math.min(shown.value, source.length), source.length, cps, props.paceMs ?? null);
  },
  { immediate: true },
);

const renderSource = computed(() =>
  props.reveal ? props.source.slice(0, shown.value) : props.source,
);

/**
 * Phase 3C（契约：Markdown 渲染调度）：只有显式 `streaming` 的**非 reveal** 流式正文
 * 才走下面这一支合并解析 —— 原文 props.source 始终是最新值（不丢任何字节），
 * 这里只是在它之外另存一份「已经解析 / 已渲染」的文本：
 *  * 首次出现内容时立刻解析渲染（首字无延迟，不等 80ms）；
 *  * 之后每次增长只记下最新原文；到下一个 ≤80ms 的窗口（或距首个未解析变更达到
 *    最长等待上限）再一次性解析最新全文；
 *  * streaming→false / 卸载时立刻把最新原文落盘并取消计时器；
 *  * 所有计时器都属于本组件实例，卸载后 clearTimeout，不会把结果写给别的消息；
 *    通过 job 代号校验，任何过时的排程 / 回收都不会覆盖更新的目标；
 *  * 解析仍只走 markdownPipeline.render（同一管线、同一安全过滤 / 高亮 / 复制），
 *    所以最终帧与一次性渲染逐字节一致；历史 / 非流式使用的仍是原有 html computed。
 * reveal（打字机）路径完全不变，不会叠两层节流。
 * 计时器与已渲染文本不放进响应式状态：它们不驱动额外的 computed 重算。
 */
let streamTimer: ReturnType<typeof setTimeout> | null = null;
let streamPendingSince = 0;
let streamRenderedSource = "";
let streamHasRendered = false;
let streamJob = 0;
let disposed = false;
const streamHtml = ref("");

function clearStreamTimer() {
  if (streamTimer !== null) {
    clearTimeout(streamTimer);
    streamTimer = null;
  }
}

/** 立刻用最新 source 解析一次（同步落盘）；重复内容不重复解析。 */
function renderStreamNow() {
  clearStreamTimer();
  streamPendingSince = 0;
  const latest = props.source;
  if (streamHasRendered && latest === streamRenderedSource) return;
  streamHasRendered = true;
  streamRenderedSource = latest;
  streamHtml.value = markdownPipeline.render(latest);
}

/** 在定时器的下一拍里解析「那一拍当时的最新原文」（不会用过期闭包）。 */
function runStreamTick(job: number) {
  streamTimer = null;
  if (disposed || job !== streamJob) return;
  renderStreamNow();
}

function scheduleStreamRender() {
  const now = Date.now();
  if (streamHasRendered && props.source === streamRenderedSource) {
    // 原文没有变化（例如只是别的响应式状态触发）：不排解析。
    clearStreamTimer();
    streamPendingSince = 0;
    return;
  }
  // 第一处**可见**正式内容：要么此前从未解析过，要么解析过的还是空串（组件先挂载、
  // 首段随后到达）→ 立刻同步解析渲染，不等合并窗口。
  if (!streamHasRendered || streamRenderedSource === "") {
    renderStreamNow();
    return;
  }
  if (streamPendingSince === 0) {
    // 第一处尚未解析的变更：从此刻开始计算最长等待上限。
    streamPendingSince = now;
  }
  if (streamTimer !== null) return; // 已有窗口在跑：继续攒到那一拍一次性解析最新全文
  const elapsed = now - streamPendingSince;
  const wait = Math.max(0, Math.min(MARKDOWN_STREAM_INTERVAL_MS, MARKDOWN_STREAM_MAX_WAIT_MS - elapsed));
  const job = ++streamJob;
  streamTimer = setTimeout(() => runStreamTick(job), wait);
}

// 任一源变化：非流式 / reveal → 退回流式调度（清理任何待执行计时器），保持旧行为。
// 只有「已经在渲染的流式正文」才把变更交给合并窗口；streaming 从 false→true 的首次
// 出现由下面那个即时 watcher 负责（立即渲染首帧，不等 80ms）。
watch(
  () => [props.source, props.streaming === true, props.reveal === true] as const,
  ([, streaming, reveal], prev) => {
    if (disposed) return;
    if (!streaming || reveal) {
      streamJob += 1;
      clearStreamTimer();
      streamPendingSince = 0;
      return;
    }
    const [, wasStreaming, wasReveal] = prev ?? ([props.source, false, Boolean(props.reveal)] as const);
    if (wasStreaming && !wasReveal) {
      scheduleStreamRender();
      return;
    }
    // 首次进入流式且非 reveal：不等合并窗口，立即渲染（边界 sync watcher 已先渲染过时
    // 这里是同一原文，renderStreamNow 的幂等检查会直接跳过）。
    renderStreamNow();
  },
  { flush: "post" },
);

// 状态边界（同步 flush，先于子组件更新）：
//  * streaming false→true（首次可见）：马上同步渲染首帧，首字/首段无延迟；
//  * streaming→false（落定 / 停止 / 失败）或切到 reveal：取消定时器并把当前最新原文
//    立刻同步落盘；即使此前从未渲染过（组件刚挂载就落定）也必须显示完整原文；
//  * reveal 期间的 source 增长仍由既有打字机 watcher / shown 推进驱动，不另排程。
watch(
  () => [props.streaming === true, props.reveal === true] as const,
  ([streaming, reveal], prev) => {
    if (disposed) return;
    const [wasStreaming] = prev ?? ([false, Boolean(props.reveal)] as const);
    if (streaming && !wasStreaming && !reveal) {
      // 首次可见的正式内容：不做任何等待，立刻同步解析并渲染最新 source。
      streamJob += 1;
      clearStreamTimer();
      streamPendingSince = 0;
      renderStreamNow();
      return;
    }
    if (!streaming || reveal) {
      streamJob += 1;
      clearStreamTimer();
      streamPendingSince = 0;
      if (reveal) {
        // 切回打字机：由既有 reveal 路径推进；丢弃合并 HTML 的挂起状态（下次
        // streaming 再进入时重新立刻渲染）。不把 reveal 期间的 shown 前缀当最终帧。
        streamHasRendered = false;
        streamRenderedSource = "";
        return;
      }
      // 已经流式渲染过：立刻把当前最新原文同步落盘（final / stopped / failed / 停止）——
      // 不依赖计时器，且先于模板重渲染，所以最终屏显与一次性渲染逐字一致。
      if (streamHasRendered && props.source !== streamRenderedSource) renderStreamNow();
      return;
    }
  },
  // immediate：组件以 streaming=true 挂载时 setup 阶段就同步渲染首帧（否则要等第一次
  // source 变化，首屏是空的）；其它情况该 watcher 只做清理，不触发布局变更。
  { flush: "sync", immediate: true },
);

/**
 * 模板唯一绑定的 HTML：
 * * 非 reveal 且 streaming → 读合并后的已渲染 HTML（source 增长本身不触发解析）；
 * * 非 reveal 的流式落定（streaming→false，streamHasRendered 已为 true）→ 仍读同一份
 *   最终 streamHtml（sync watcher 已用最新原文落盘），不再额外解析一次；
 * * 其余（历史 / 非流式组件 / reveal 打字机）→ 与既有实现相同，同步走 markdownPipeline。
 */
const renderedHtml = computed(() => {
  if (!props.reveal && (props.streaming === true || streamHasRendered)) return streamHtml.value;
  return markdownPipeline.render(renderSource.value);
});

/**
 * 表格适配：对话正文的**实际**可用宽度 + 列结构 + 内容真实最小宽度决定呈现
 * （表格 / 记录）。普通对话与互动对话共用这一个入口，流式期间也随内容增长重算。
 */
const bodyRef = ref<HTMLElement | null>(null);
useQioTables(bodyRef);

/**
 * 复制状态（对代码块按钮的短期反馈）。
 * 每个按钮独立计时：连续复制不同代码块时，各自的「已复制/复制失败」都要能自己复位，
 * 不能共用一个计时器（否则先点的那个会永久停在「已复制」）。
 */
const copyTimers = new Map<HTMLElement, ReturnType<typeof setTimeout>>();

function resetCopyButton(btn: HTMLElement) {
  const timer = copyTimers.get(btn);
  if (timer) clearTimeout(timer);
  copyTimers.delete(btn);
  btn.textContent = "复制";
  btn.classList.remove("fail");
  btn.removeAttribute("title");
}

/**
 * 写剪贴板。返回是否真的写成功：
 * 受限 WebView 下 navigator.clipboard 可能不存在，写入也可能被拒绝，
 * 这两种情况都必须让调用方知道，不能假装成功。
 */
async function writeClipboard(text: string): Promise<boolean> {
  try {
    const cb = navigator.clipboard;
    if (!cb || typeof cb.writeText !== "function") return false;
    await cb.writeText(text);
    return true;
  } catch {
    return false;
  }
}

/** 事件委托：v-html 内的复制按钮由容器统一处理 */
async function onClick(e: MouseEvent) {
  const target = e.target as HTMLElement | null;
  // 外链：不让 WebView 自己导航，统一交给系统打开（失败要说出来）
  const link = target?.closest?.("a.ext-link") as HTMLAnchorElement | null;
  if (link) {
    const url = link.getAttribute("href") ?? "";
    if (!isSafeExternalUrl(url)) return;
    e.preventDefault();
    resetLinkHint(link);
    const ok = await openExternal(url);
    if (!ok) {
      link.classList.add("link-failed");
      link.title = "打开失败：可以复制链接地址后手动打开";
      window.setTimeout(() => {
        link.classList.remove("link-failed");
        if (link.title.startsWith("打开失败")) link.removeAttribute("title");
      }, 2400);
    }
    return;
  }
  const btn = target?.closest?.(".code-copy") as HTMLElement | null;
  if (!btn) return;
  const codeEl = btn.parentElement?.querySelector("pre code") as HTMLElement | null;
  const code = codeEl?.textContent ?? "";
  resetCopyButton(btn); // 重试/重复点击：本次反馈归零后重新开始
  const ok = await writeClipboard(code);
  btn.textContent = ok ? "已复制" : "复制失败";
  btn.classList.toggle("fail", !ok);
  if (!ok) {
    // 失败时把代码选中，用户不必自己拖选；按钮保持可点，方便再试一次
    btn.title = "复制失败：已选中代码，可按 Ctrl+C 手动复制，或再点一次重试";
    selectNodeText(codeEl);
  }
  copyTimers.set(
    btn,
    setTimeout(() => resetCopyButton(btn), ok ? 1600 : 2400),
  );
}

function resetLinkHint(link: HTMLAnchorElement) {
  link.classList.remove("link-failed");
  if (link.title.startsWith("打开失败")) link.removeAttribute("title");
}

/** 选中代码块文本（手动复制退路）。环境不支持 Selection 时静默跳过。 */
function selectNodeText(el: HTMLElement | null) {
  if (!el) return;
  try {
    const range = document.createRange();
    range.selectNodeContents(el);
    const sel = window.getSelection();
    sel?.removeAllRanges();
    sel?.addRange(range);
  } catch {
    /* 选区不可用时只保留按钮反馈 */
  }
}

onBeforeUnmount(() => {
  disposed = true;
  streamJob += 1;
  clearStreamTimer();
  stopReveal();
  for (const timer of copyTimers.values()) clearTimeout(timer);
  copyTimers.clear();
});
</script>

<template>
<div ref="bodyRef" class="markdown-body" data-qio-fit v-html="renderedHtml" @click="onClick"></div>
</template>

<style scoped>
/* 正文是**唯一的纵向阅读区域**：这一层只有排版，不带任何 overflow 容器 ——
   放进互动卡片后，纵向滚动仍由卡片正文 .card-body 那一层承担；
   横向由 data-qio-fit（min-width:0 + max-width:100% + overflow-x:clip）与下面的
   换行规则共同保证「不溢出、也不装一个横向滚动条」。 */
.markdown-body {
  line-height: 1.65;
  font-size: 14px;
  overflow-wrap: anywhere;
  min-width: 0;
  max-width: 100%;
}
.markdown-body .tw-char { visibility: hidden; }
/* 阅读行宽：长文不铺满整屏 */
.markdown-body :deep(p), .markdown-body :deep(li), .markdown-body :deep(blockquote) { max-width: var(--measure); }
.markdown-body :deep(p) { margin: 0.4em 0; }
.markdown-body :deep(ul), .markdown-body :deep(ol) { margin: 0.4em 0; padding-left: 1.4em; }
.markdown-body :deep(li) { margin: 0.2em 0; }
/* GFM 任务列表：去掉圆点 / 序号，复选框与文字同排；复选框只读（勾选状态来自 Markdown 原文） */
.markdown-body :deep(ul.contains-task-list) { list-style: none; padding-left: 0; }
.markdown-body :deep(li.task-list-item) { display: flex; align-items: baseline; gap: 6px; min-width: 0; }
.markdown-body :deep(li.task-list-item > p) { margin: 0; }
.markdown-body :deep(.task-checkbox) {
  flex: none; width: 13px; height: 13px; margin: 0;
  accent-color: var(--accent);
  /* 只读呈现：不接收指针事件，避免让人以为能点着改原文 */
  pointer-events: none;
}
.markdown-body :deep(.task-checkbox:disabled) { opacity: 1; }
.markdown-body :deep(h1), .markdown-body :deep(h2), .markdown-body :deep(h3) { margin: 0.8em 0 0.4em; }
.markdown-body :deep(h4), .markdown-body :deep(h5), .markdown-body :deep(h6) { margin: 1em 0 0.4em; }
/* 代码块软换行：保留原始换行/缩进，长行视觉折行。**不再横向滚动** ——
   对话内任何层级都不允许横向滚动（规则高于旧规范里「代码块可以横向滚动」的约定）。
   DOM 文本仍是原字符序列，复制/下载/底层数据一字不改。 */
.markdown-body :deep(pre) {
  background: var(--bg-elevated); border-radius: 8px; padding: 10px 12px;
  max-width: 100%; min-width: 0;
  white-space: pre-wrap; overflow-wrap: anywhere; word-break: normal;
  overflow-x: clip; tab-size: 4;
}
.markdown-body :deep(pre code) { font-family: var(--mono); font-size: 12.5px; }
.markdown-body :deep(.code-block) { position: relative; margin: 0.5em 0; }
.markdown-body :deep(.code-copy) {
  position: absolute; top: 6px; right: 8px; z-index: 1;
  font-family: var(--sans); font-size: 11px; line-height: 1;
  padding: 5px 10px; border-radius: var(--r-sm);
  border: 1px solid var(--border-strong); background: var(--bg-surface);
  color: var(--text-secondary); cursor: pointer;
  opacity: 0; transition: opacity var(--dur-fast) var(--ease), color var(--dur-fast) var(--ease);
}
.markdown-body :deep(.code-block:hover .code-copy),
.markdown-body :deep(.code-copy:focus-visible) { opacity: 1; }
/* 触屏没有 hover：复制入口必须默认可见，不能只靠鼠标悬停才出现 */
@media (hover: none) {
  .markdown-body :deep(.code-copy) { opacity: 1; }
}
.markdown-body :deep(.code-copy:hover) { color: var(--accent); border-color: var(--accent); }
.markdown-body :deep(.code-copy.fail) { color: var(--danger); border-color: var(--danger); opacity: 1; }
/* 表格的宽度/记录模式规则在全局 styles/scroll.css 的 .qio-table-wrap 里
   （普通对话与互动对话共用同一份，任何入口都不会漏）。这里不再有横向滚动容器。 */
.markdown-body :deep(.table-wrap) { max-width: 100%; min-width: 0; overflow-x: clip; }
/* 行内代码 / 长链接 / 图片一律受正文宽度约束：折行或等比缩小，不撑宽、不横向滚动 */
.markdown-body :deep(code.inline) {
  background: var(--bg-accent-subtle); border-radius: 4px; padding: 1px 5px;
  overflow-wrap: anywhere;
}
.markdown-body :deep(img) { max-width: 100%; height: auto; }
.markdown-body :deep(a) { color: var(--link); overflow-wrap: anywhere; }
/* 危险 scheme：渲染成普通文本，不给可点链接 */
.markdown-body :deep(.link-blocked) { color: var(--text-secondary); text-decoration: underline dotted; cursor: help; }
.markdown-body :deep(a.link-failed) { color: var(--danger); }
.markdown-body :deep(blockquote) { border-left: 3px solid var(--accent); margin: 0.4em 0; padding-left: 10px; color: var(--text-secondary); }
/* 单元格边框/内边距/换行由共享的 .qio-table-wrap 规则给出（唯一来源）。 */
.markdown-body :deep(table) { margin: 0.5em 0; }
</style>
