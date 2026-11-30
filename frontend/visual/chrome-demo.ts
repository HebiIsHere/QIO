/**
 * 顶栏 / 窗口层的浏览器验证台（A 组 #1 #6 #8 的真实几何与命中证据）。
 *
 * 挂的是真实组件 + 真实样式；壳（__TAURI_INTERNALS__）由 chrome-demo.html 里的最小假实现提供，
 * 因此窗口三键、命中区上报、权限模式文字、搜索框都在浏览器里按产品路径工作。
 *
 * URL 参数：
 *   scene=settings | interactive   设置页（短标题条）或互动页（52px 全局栏）
 *   issues=1                       制造一个全局问题（「问题」按钮出现）
 *
 * 页面暴露给 CDP 探针的接口（window.__QIO_DEMO__）：
 *   rectOf(selector)          真实矩形（CSS px）
 *   styleOf(selector)         关键 computed style
 *   hitAt(selector, fx, fy)   elementFromPoint 的真实命中结果（#6 的核心证据）
 *   cornerOutsidePoints()     取右上角「20px 圆弧之外」的采样点（#1 像素比较用）
 *   applyLegacyCorner()       把三键恢复成 0.3.5 修复前的贴角满高布局（复现用）
 */
import { createApp, h, nextTick } from "vue";
import { createPinia, setActivePinia } from "pinia";
import "../src/styles/tokens.css";
import "../src/styles/base.css";
import "../src/styles/scroll.css";
import "../src/styles/layers.css";
import router from "../src/router";
import WindowChrome from "../src/components/WindowChrome.vue";
import InteractiveChromeTools from "../src/components/interactive/v2/InteractiveChromeTools.vue";
import { applyWindowFrameState, normalizeWindowState } from "../src/composables/useWindowFrame";
import { useSecurityStore } from "../src/stores/security";
import { useGlobalIssuesStore } from "../src/stores/globalIssues";
import { useInteractiveStore } from "../src/stores/interactive";
import * as board from "../src/interactive/board";

const params = new URLSearchParams(window.location.search);
const scene = params.get("scene") === "interactive" ? "interactive" : "settings";
const withIssues = params.get("issues") === "1";

applyWindowFrameState(normalizeWindowState({ state: "normal", frame: "css" }));

const pinia = createPinia();
setActivePinia(pinia);

const security = useSecurityStore();
security.applyMode({ mode: "restricted", label: "受限模式" });

if (withIssues) {
  useGlobalIssuesStore().upsert({
    id: "demo-sse",
    kind: "sse_disconnected",
    title: "与 QIO 的连接断开了",
    reason: "事件流没有连上（演示数据）",
    actions: [{ label: "重连", kind: "retry-connection" }],
    diagnostics: [],
    severity: "error",
  });
}

const interactive = useInteractiveStore();
interactive.board = board.addCard(board.emptyState("board_demo"), {
  kind: "text",
  content: "预算表要重做",
  checked: false,
});
interactive.dirty = true;

const page = document.getElementById("demo-page")!;
page.innerHTML =
  scene === "interactive"
    ? '<h1>互动板（演示）</h1><div class="demo-card"><p>顶栏搜索与「问题」按钮在同一条 flex 行里：窄窗也不重叠。</p></div>'
    : '<h1>设置（演示）</h1><div class="demo-card"><p>普通自绘窗口：右上角 20px 圆弧内只允许出现三键本身。</p></div>';

await router.push(scene === "interactive" ? "/interactive" : "/settings");
await router.isReady();

const chromeApp = createApp({ render: () => h(WindowChrome) });
chromeApp.use(pinia);
chromeApp.use(router);
chromeApp.mount(document.getElementById("chrome-host")!);
await nextTick();
await nextTick();

let toolsApp: ReturnType<typeof createApp> | null = null;
if (scene === "interactive") {
  const host = document.createElement("div");
  document.body.appendChild(host);
  toolsApp = createApp({ render: () => h(InteractiveChromeTools) });
  toolsApp.use(pinia);
  toolsApp.mount(host);
  await nextTick();
}

/** 取元素真实矩形（detail 用；四舍五入到 0.1px）。 */
function rectOf(selector: string): Record<string, number> | null {
  const el = document.querySelector(selector);
  if (!el) return null;
  const r = el.getBoundingClientRect();
  const round = (v: number) => Math.round(v * 10) / 10;
  return {
    left: round(r.left),
    top: round(r.top),
    right: round(r.right),
    bottom: round(r.bottom),
    width: round(r.width),
    height: round(r.height),
  };
}

function styleOf(selector: string): Record<string, string> | null {
  const el = document.querySelector(selector);
  if (!el) return null;
  const cs = getComputedStyle(el);
  return {
    position: cs.position,
    display: cs.display,
    pointerEvents: cs.pointerEvents,
    top: cs.top,
    right: cs.right,
    height: cs.height,
    width: cs.width,
    borderRadius: cs.borderRadius,
    paddingRight: cs.paddingRight,
    flex: cs.flex,
    minWidth: cs.minWidth,
    justifyContent: cs.justifyContent,
  };
}

/**
 * elementFromPoint 的真实命中（#6）：返回命中的标签/类名。
 * 点在「受限模式」文字上时必须是按钮本身，不是 .drag-surface。
 */
function hitAt(selector: string, fx = 0.5, fy = 0.5): Record<string, unknown> | null {
  const el = document.querySelector(selector);
  if (!el) return null;
  const r = el.getBoundingClientRect();
  const x = r.left + r.width * fx;
  const y = r.top + r.height * fy;
  const hit = document.elementFromPoint(x, y) as HTMLElement | null;
  return {
    selector,
    x: Math.round(x * 10) / 10,
    y: Math.round(y * 10) / 10,
    tag: hit ? hit.tagName : null,
    className: hit ? String(hit.className) : null,
    isDragSurface: Boolean(hit && hit.classList.contains("drag-surface")),
    text: hit ? (hit.textContent || "").trim().slice(0, 24) : null,
  };
}

/** 右上角「20px 圆弧之外」的采样点（#1）：返回 CSS 坐标，供截图像素比较。 */
function cornerOutsidePoints(): Record<string, number> | null {
  const el = document.querySelector(".window-chrome");
  if (!el) return null;
  const r = el.getBoundingClientRect();
  const radius = Number.parseFloat(
    getComputedStyle(document.documentElement).getPropertyValue("--window-radius") || "0",
  );
  return {
    // 可见内容区右上角
    cornerX: Math.round(r.right),
    cornerY: Math.round(r.top),
    radius,
    /* 5x5 的角内方块：dx,dy ∈ [0,5) 全部在 20px 圆弧之外（5²+5²=50 < 400 是「圆心距离」口径，
       用 (dx-R)²+(dy-R)² > R² 复核：dx=dy=4.9 时 456 > 400）。 */
    sampleX: Math.round(r.right) - 5,
    sampleY: Math.round(r.top),
    sampleW: 5,
    sampleH: 5,
  };
}

/** 复现 0.3.5 修复前的布局（贴角、满高、46 宽）：用来证明上面的像素比较确实能抓到问题。 */
function applyLegacyCorner(): void {
  const controls = document.querySelector(".window-controls") as HTMLElement | null;
  if (controls) {
    controls.style.top = "0px";
    controls.style.right = "0px";
    controls.style.height = "100%";
  }
  document.querySelectorAll<HTMLElement>(".wc-btn").forEach((btn) => {
    btn.style.height = "100%";
    btn.style.width = "46px";
    btn.style.borderRadius = "14px";
  });
  const bar = document.querySelector(".window-chrome") as HTMLElement | null;
  if (bar) bar.style.paddingRight = "0px";
}

(window as unknown as Record<string, unknown>).__QIO_DEMO__ = {
  scene,
  withIssues,
  rectOf,
  styleOf,
  hitAt,
  cornerOutsidePoints,
  applyLegacyCorner,
  hitRegions: () => (window as unknown as { __QIO_DEMO_HIT__?: unknown }).__QIO_DEMO_HIT__ ?? null,
  ready: true,
};

void toolsApp;
