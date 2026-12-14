/**
 * BoardCanvas browser harness entry.
 *
 * Modes:
 *   ?mode=perf   -- mount once per page load, then run the fixed interaction path.
 *   ?mode=probe  -- mount with an instrumented groups array, count per-card groups
 *                   candidate arrays and member lookups, then force a re-render.
 *
 * All fixtures come from boardData.ts (deterministic). The component, Pinia store
 * and interaction handlers are the real product code from the target worktree.
 */
import { createApp, h } from "vue";
import { createPinia, setActivePinia } from "pinia";
import BoardCanvas from "@target/components/interactive/BoardCanvas.vue";
import { useInteractiveStore } from "@target/stores/interactive";
import { buildBoard, SCENARIOS, type ScenarioName } from "./boardData";

type PhaseName = "idle" | "mount" | "dragCard" | "dragGroup" | "zoom" | "boxSelect" | "probeRender";

interface FrameSample { t: number; phase: PhaseName }

const params = new URLSearchParams(location.search);
const scenarioName = (params.get("scenario") || "s1000x0") as ScenarioName;
const mode = params.get("mode") || "perf";
const spec = SCENARIOS[scenarioName] ?? SCENARIOS.s1000x0;
/** 交互步数缩放（>0）：默认 1；超大板面用 0.3-0.5 保持每轮时长可比。 */
const STEPS = (() => { const value = Number(params.get("steps") || "1"); return Number.isFinite(value) && value > 0 ? value : 1; })();
function scaledSteps(base: number, minimum = 3): number { return Math.max(minimum, Math.round(base * STEPS)); }
const BOARD_ID = "harness-" + scenarioName;
const HOST_W = 1600;
const HOST_H = 900;

const appRoot = document.getElementById("app") as HTMLElement;
const host = document.createElement("div");
host.id = "canvas-host";
appRoot.appendChild(host);

let pinia: ReturnType<typeof createPinia> | null = null;
let store: ReturnType<typeof useInteractiveStore> | null = null;
let vueApp: ReturnType<typeof createApp> | null = null;

let frames: FrameSample[] = [];
let phase: PhaseName = "idle";
let rafRunning = false;
const longTasks: { start: number; duration: number }[] = [];
const consoleErrors: string[] = [];
const marks: Record<string, number> = {};

// ---------------------------------------------------------------- collectors

function startCollectors(): void {
  if (rafRunning) return;
  rafRunning = true;
  const loop = (t: number): void => {
    frames.push({ t, phase });
    requestAnimationFrame(loop);
  };
  requestAnimationFrame(loop);
  try {
    const observer = new PerformanceObserver((list) => {
      for (const entry of list.getEntries()) longTasks.push({ start: entry.startTime, duration: entry.duration });
    });
    observer.observe({ entryTypes: ["longtask"] });
  } catch {
    /* longtask unsupported */
  }
  const originalError = console.error.bind(console);
  console.error = (...args: unknown[]) => {
    consoleErrors.push(args.map((v) => String(v)).join(" ").slice(0, 400));
    originalError(...args);
  };
}

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

function nextFrame(): Promise<number> {
  return new Promise((resolve) => requestAnimationFrame((t) => resolve(t)));
}

async function settleFrames(count = 2): Promise<void> {
  for (let i = 0; i < count; i += 1) await nextFrame();
}

/** Trace marker: console.timeStamp shows up as a TimeStamp trace event (devtools.timeline). */
function tsMark(label: string): void {
  try {
    console.timeStamp(label);
  } catch {
    /* ignore */
  }
}

// --------------------------------------------------------------- board setup

function resetStorageAndView(): void {
  try {
    localStorage.clear();
    localStorage.setItem(
      "qio-board-view:" + BOARD_ID,
      JSON.stringify({ x: 0, y: 0, scale: 1 }),
    );
  } catch {
    /* storage may be unavailable */
  }
}

interface ProbeSite { calls: number; callbacks: number; sample: string }
interface ProbeStats {
  filterCalls: number;
  callbackRuns: number;
  mapCalls: number;
  sites: Record<string, ProbeSite>;
}
let probeStats: ProbeStats | null = null;

function instrumentGroups(groups: unknown[]): unknown[] {
  const stats: ProbeStats = { filterCalls: 0, callbackRuns: 0, mapCalls: 0, sites: {} };
  probeStats = stats;
  const captureCaller = (): string => {
    const stack = String(new Error().stack || "");
    const lines = stack
      .split("\n")
      .slice(1)
      .map((line) => line.trim())
      .filter(
        (line) =>
          line.length > 0 &&
          !line.includes("instrumentGroups") &&
          !line.includes("captureCaller") &&
          !line.includes("instrumentedFilter"),
      );
    // keep the first 3 caller frames; file:line:col is what distinguishes the site
    return lines.slice(0, 3).join(" <- ").slice(0, 600);
  };
  const instrumentedFilter = function (this: unknown, callback: (...args: unknown[]) => unknown, thisArg?: unknown): unknown[] {
    stats.filterCalls += 1;
    const caller = captureCaller();
    const site = (stats.sites[caller] ||= { calls: 0, callbacks: 0, sample: caller });
    site.calls += 1;
    const wrapped = (item: unknown, index: number, array: unknown[]): unknown => {
      stats.callbackRuns += 1;
      site.callbacks += 1;
      return callback.call(thisArg, item, index, array);
    };
    return Array.prototype.filter.call(groups, wrapped as never) as unknown[];
  };
  const proxy = new Proxy(groups as unknown[], {
    get(target, prop, receiver) {
      if (prop === "filter") return instrumentedFilter;
      const value = Reflect.get(target, prop, receiver);
      if (prop === "map" && typeof value === "function") {
        return function (this: unknown, ...args: unknown[]) {
          stats.mapCalls += 1;
          return (value as (...a: unknown[]) => unknown).apply(target, args);
        };
      }
      return value;
    },
  });
  return proxy as unknown[];
}

function createBoardState(): { cards: number; groups: number; links: number } {
  resetStorageAndView();
  pinia = createPinia();
  setActivePinia(pinia);
  const board = buildBoard(scenarioName, BOARD_ID);
  if (mode === "probe") board.groups = instrumentGroups(board.groups) as never;
  store = useInteractiveStore(pinia);
  store.boardId = BOARD_ID;
  store.board = board;
  store.boardLoadedOnce = true;
  return { cards: board.cards.length, groups: board.groups.length, links: board.links.length };
}

// ---------------------------------------------------------------- stable frame

interface StableResult { stableMs: number; frames: number; domCards: number; timedOut: boolean }

function waitStableVisibleFrame(expectedCards: number, timeoutMs = 15000): Promise<StableResult> {
  const started = performance.now();
  return new Promise((resolve) => {
    let mutations = 0;
    let cleanFrames = 0;
    let frameCount = 0;
    const observer = new MutationObserver(() => {
      mutations += 1;
    });
    observer.observe(host, { childList: true, subtree: true, attributes: true, characterData: true });
    const step = (): void => {
      frameCount += 1;
      const domCards = host.querySelectorAll('[data-im="card"]').length;
      if (domCards >= expectedCards && mutations === 0) cleanFrames += 1;
      else cleanFrames = 0;
      mutations = 0;
      if (cleanFrames >= 3 || performance.now() - started > timeoutMs) {
        observer.disconnect();
        resolve({
          stableMs: performance.now() - started,
          frames: frameCount,
          domCards,
          timedOut: cleanFrames < 3,
        });
        return;
      }
      requestAnimationFrame(step);
    };
    requestAnimationFrame(step);
  });
}

async function mountCanvas(): Promise<Record<string, unknown>> {
  phase = "mount";
  tsMark("mount:begin");
  const t0 = performance.now();
  vueApp = createApp({ render: () => h(BoardCanvas) });
  vueApp.use(pinia as ReturnType<typeof createPinia>);
  vueApp.mount(host);
  const mountedAt = performance.now();
  const firstFrameAt = await nextFrame();
  marks.firstFrameAt = firstFrameAt;
  const stable = await waitStableVisibleFrame(spec.cards);
  marks.mountStart = t0;
  marks.stableFrame = performance.now();
  const stableAt = performance.now();
  const extra = {
    mountStableMs: stableAt - t0,
    mountRenderSyncMs: mountedAt - t0,
    mountToFirstFrameMs: firstFrameAt - t0,
    mountAfterRenderStableMs: stableAt - mountedAt,
    stableFrames: stable.frames,
    stableTimedOut: stable.timedOut,
    domCards: stable.domCards,
    expectCards: spec.cards,
    mountedAt,
    firstFrameAt,
  };
  tsMark("mount:end");
  phase = "idle";
  await settleFrames(1);
  return extra;
}

// -------------------------------------------------------------- interactions

function pointerInit(x: number, y: number, buttons: number, type: string): PointerEventInit {
  return {
    bubbles: true,
    cancelable: true,
    composed: true,
    view: window,
    pointerId: 1,
    pointerType: "mouse",
    isPrimary: true,
    button: type === "pointerup" || type === "pointerdown" ? 0 : -1,
    buttons,
    clientX: x,
    clientY: y,
  };
}

function dispatchPointerDown(element: Element, x: number, y: number): void {
  element.dispatchEvent(new PointerEvent("pointerdown", pointerInit(x, y, 1, "pointerdown")));
}

function dispatchPointerMove(x: number, y: number): void {
  document.dispatchEvent(new PointerEvent("pointermove", pointerInit(x, y, 1, "pointermove")));
}

function dispatchPointerUp(x: number, y: number): void {
  document.dispatchEvent(new PointerEvent("pointerup", pointerInit(x, y, 0, "pointerup")));
}

function isVisibleRect(rect: DOMRect): boolean {
  return rect.width > 12 && rect.height > 8 && rect.right > 2 && rect.bottom > 2 && rect.left < HOST_W - 2 && rect.top < HOST_H - 2;
}

function findDragCardTarget(): { element: Element; x: number; y: number; id: string } | null {
  const cards = Array.from(host.querySelectorAll<HTMLElement>('[data-im="card"]'));
  const withRect = cards
    .map((element) => ({ element, rect: element.getBoundingClientRect() }))
    .filter((item) => isVisibleRect(item.rect) && item.rect.width > 40)
    .sort((a, b) => a.rect.top - b.rect.top || a.rect.left - b.rect.left);
  // prefer an ungrouped card so the drag is a plain move (same meaning in every scenario)
  const ungrouped = withRect.find((item) => !item.element.closest('[data-im="group"]'));
  const picked = ungrouped ?? withRect[0];
  if (!picked) return null;
  const x = picked.rect.left + picked.rect.width / 2;
  const y = picked.rect.top + Math.min(28, picked.rect.height / 3);
  return { element: picked.element, x, y, id: picked.element.getAttribute("data-card-id") || "" };
}

function findGroupTarget(): { element: Element; x: number; y: number; id: string } | null {
  const heads = Array.from(host.querySelectorAll<HTMLElement>('[data-im="group"] [data-im="group-head"]'));
  const sorted = heads
    .map((element) => ({ element, rect: element.getBoundingClientRect() }))
    .filter((item) => isVisibleRect(item.rect))
    .sort((a, b) => a.rect.top - b.rect.top || a.rect.left - b.rect.left);
  const picked = sorted[0];
  if (!picked) return null;
  const groupEl = picked.element.closest('[data-im="group"]');
  return {
    element: picked.element,
    x: picked.rect.left + Math.min(40, picked.rect.width / 2),
    y: picked.rect.top + picked.rect.height / 2,
    id: groupEl?.getAttribute("data-group-id") || "",
  };
}

async function phaseDragCard(): Promise<Record<string, unknown>> {
  phase = "dragCard";
  tsMark("dragCard:begin");
  const started = performance.now();
  const target = findDragCardTarget();
  if (!target) {
    phase = "idle";
    return { skipped: true, reason: "no visible card" };
  }
  const dx = -140;
  const dy = -80;
  const steps = scaledSteps(12, 3);
  dispatchPointerDown(target.element, target.x, target.y);
  await settleFrames(1);
  for (let i = 1; i <= steps; i += 1) {
    dispatchPointerMove(target.x + (dx * i) / steps, target.y + (dy * i) / steps);
    await sleep(16);
  }
  dispatchPointerUp(target.x + dx, target.y + dy);
  await settleFrames(3);
  phase = "idle";
  tsMark("dragCard:end");
  return { skipped: false, cardId: target.id, start: [target.x, target.y], delta: [dx, dy], steps, stepsScale: STEPS, durationMs: performance.now() - started };
}

async function phaseDragGroup(): Promise<Record<string, unknown>> {
  phase = "dragGroup";
  tsMark("dragGroup:begin");
  const started = performance.now();
  if (spec.groups === 0) {
    phase = "idle";
    return { skipped: true, reason: "0 groups" };
  }
  const target = findGroupTarget();
  if (!target) {
    phase = "idle";
    return { skipped: true, reason: "no visible group" };
  }
  const dx = 140;
  const dy = -60;
  const steps = scaledSteps(10, 3);
  dispatchPointerDown(target.element, target.x, target.y);
  await settleFrames(1);
  for (let i = 1; i <= steps; i += 1) {
    dispatchPointerMove(target.x + (dx * i) / steps, target.y + (dy * i) / steps);
    await sleep(16);
  }
  dispatchPointerUp(target.x + dx, target.y + dy);
  await settleFrames(3);
  phase = "idle";
  tsMark("dragGroup:end");
  return { skipped: false, groupId: target.id, start: [target.x, target.y], delta: [dx, dy], steps, stepsScale: STEPS, durationMs: performance.now() - started };
}

async function phaseZoom(): Promise<Record<string, unknown>> {
  phase = "zoom";
  tsMark("zoom:begin");
  const started = performance.now();
  const viewport = host.querySelector(".board-viewport");
  if (!viewport) {
    phase = "idle";
    return { skipped: true, reason: "no viewport" };
  }
  const cx = HOST_W / 2;
  const cy = HOST_H / 2;
  const steps = scaledSteps(10, 4);
  for (let i = 0; i < steps; i += 1) {
    viewport.dispatchEvent(new WheelEvent("wheel", { bubbles: true, cancelable: true, composed: true, deltaY: -120, deltaMode: 0, clientX: cx, clientY: cy }));
    await sleep(16);
  }
  for (let i = 0; i < steps; i += 1) {
    viewport.dispatchEvent(new WheelEvent("wheel", { bubbles: true, cancelable: true, composed: true, deltaY: 120, deltaMode: 0, clientX: cx, clientY: cy }));
    await sleep(16);
  }
  await settleFrames(2);
  phase = "idle";
  tsMark("zoom:end");
  return { skipped: false, steps: steps * 2, stepsScale: STEPS, durationMs: performance.now() - started };
}

async function phaseBoxSelect(): Promise<Record<string, unknown>> {
  phase = "boxSelect";
  tsMark("boxSelect:begin");
  const started = performance.now();
  const viewport = host.querySelector(".board-viewport");
  if (!viewport) {
    phase = "idle";
    return { skipped: true, reason: "no viewport" };
  }
  window.dispatchEvent(new KeyboardEvent("keydown", { key: " ", code: "Space", bubbles: true, cancelable: true }));
  const startX = 30;
  const startY = 30;
  const endX = 1300;
  const endY = 720;
  dispatchPointerDown(viewport, startX, startY);
  const steps = scaledSteps(12, 4);
  for (let i = 1; i <= steps; i += 1) {
    dispatchPointerMove(startX + ((endX - startX) * i) / steps, startY + ((endY - startY) * i) / steps);
    await sleep(16);
  }
  dispatchPointerUp(endX, endY);
  window.dispatchEvent(new KeyboardEvent("keyup", { key: " ", code: "Space", bubbles: true, cancelable: true }));
  await settleFrames(2);
  const selected = host.querySelectorAll('[data-im="card"].selected').length;

  // multi-select arrangement: drag one selected card while the selection stays
  const selectedCards = Array.from(host.querySelectorAll<HTMLElement>('[data-im="card"].selected'));
  let multiId = "";
  if (selectedCards.length > 0) {
    const el = selectedCards[0];
    const rect = el.getBoundingClientRect();
    const x = rect.left + rect.width / 2;
    const y = rect.top + Math.min(28, rect.height / 3);
    multiId = el.getAttribute("data-card-id") || "";
    dispatchPointerDown(el, x, y);
    await settleFrames(1);
    const multiSteps = scaledSteps(10, 3);
    for (let i = 1; i <= multiSteps; i += 1) {
      dispatchPointerMove(x + (120 * i) / multiSteps, y + (50 * i) / multiSteps);
      await sleep(16);
    }
    dispatchPointerUp(x + 120, y + 50);
    await settleFrames(3);
  }
  phase = "idle";
  tsMark("boxSelect:end");
  return { skipped: false, selectedCount: selected, multiDragCardId: multiId, stepsScale: STEPS, durationMs: performance.now() - started };
}

// -------------------------------------------------------------- frame stats

function quantile(sorted: number[], q: number): number | null {
  if (!sorted.length) return null;
  const index = Math.min(sorted.length - 1, Math.max(0, Math.ceil(q * sorted.length) - 1));
  return sorted[index];
}

function summarizeDeltas(deltas: number[]): Record<string, number | null> {
  if (!deltas.length) {
    return { samples: 0, mean: null, p50: null, p95: null, p99: null, max: null, slow33Ratio: null, slow50Ratio: null, longFrameCount: 0 };
  }
  const sorted = [...deltas].sort((a, b) => a - b);
  const sum = deltas.reduce((acc, v) => acc + v, 0);
  return {
    samples: deltas.length,
    mean: sum / deltas.length,
    p50: quantile(sorted, 0.5),
    p95: quantile(sorted, 0.95),
    p99: quantile(sorted, 0.99),
    max: sorted[sorted.length - 1],
    slow33Ratio: deltas.filter((v) => v > 33.3).length / deltas.length,
    slow50Ratio: deltas.filter((v) => v > 50).length / deltas.length,
    longFrameCount: deltas.filter((v) => v > 33.3).length,
  };
}

function phaseFrameStats(name: PhaseName): Record<string, number | null> {
  const times = frames.filter((f) => f.phase === name).map((f) => f.t);
  const deltas: number[] = [];
  for (let i = 1; i < times.length; i += 1) deltas.push(times[i] - times[i - 1]);
  return summarizeDeltas(deltas);
}

function allFrameStats(): Record<string, number | null> {
  const deltas: number[] = [];
  for (let i = 1; i < frames.length; i += 1) deltas.push(frames[i].t - frames[i - 1].t);
  return summarizeDeltas(deltas);
}

function roundResult(extra: Record<string, unknown>): Record<string, unknown> {
  return {
    scenario: scenarioName,
    mode,
    expected: { cards: spec.cards, groups: spec.groups },
    dom: {
      cards: host.querySelectorAll('[data-im="card"]').length,
      groups: host.querySelectorAll('[data-im="group"]').length,
      links: host.querySelectorAll("path,line,.link-layer *").length,
    },
    frameStats: {
      mount: phaseFrameStats("mount"),
      dragCard: phaseFrameStats("dragCard"),
      dragGroup: phaseFrameStats("dragGroup"),
      zoom: phaseFrameStats("zoom"),
      boxSelect: phaseFrameStats("boxSelect"),
      all: allFrameStats(),
      rafSamples: frames.length,
    },
    longTasks: {
      count: longTasks.length,
      totalMs: longTasks.reduce((acc, item) => acc + item.duration, 0),
      maxMs: longTasks.reduce((acc, item) => Math.max(acc, item.duration), 0),
    },
    consoleErrorCount: consoleErrors.length,
    consoleErrors: consoleErrors.slice(0, 8),
    marks,
    extra,
  };
}

// -------------------------------------------------------------------- probe

interface ProbeSnapshot { filterCalls: number; callbackRuns: number; mapCalls: number; sites: Record<string, { calls: number; callbacks: number; sample: string }> }

function probeSnapshot(): ProbeSnapshot {
  if (!probeStats) return { filterCalls: 0, callbackRuns: 0, mapCalls: 0, sites: {} };
  return JSON.parse(JSON.stringify(probeStats));
}

async function probeRun(): Promise<Record<string, unknown>> {
  const mountInfo = await mountCanvas();
  const afterMount = probeSnapshot();
  const domCards = host.querySelectorAll('[data-im="card"]').length;

  // force one full parent re-render through a real reactive dependency (selection)
  phase = "probeRender";
  const firstId = spec.cards > 0 ? "c0001" : "";
  store!.board = { ...(store!.board as Record<string, unknown>), selection: [firstId] } as never;
  await settleFrames(3);
  const afterSelection = probeSnapshot();

  store!.board = { ...(store!.board as Record<string, unknown>), selection: [firstId, "c0002"] } as never;
  await settleFrames(3);
  const afterSelection2 = probeSnapshot();
  phase = "idle";

  return {
    scenario: scenarioName,
    mount: mountInfo,
    domCards,
    expectedCards: spec.cards,
    groups: spec.groups,
    snapshots: { afterMount, afterSelection, afterSelection2 },
    frameStats: { probeRender: phaseFrameStats("probeRender") },
    consoleErrorCount: consoleErrors.length,
    consoleErrors: consoleErrors.slice(0, 8),
  };
}

// -------------------------------------------------------------------- wiring

const api = {
  ready: false,
  mode,
  scenario: scenarioName,
  spec,
  prepare(): Record<string, unknown> {
    const info = createBoardState();
    startCollectors();
    frames = [];
    return { ...info, boardId: BOARD_ID, mode, dpr: window.devicePixelRatio, viewport: [window.innerWidth, window.innerHeight] };
  },
  mount: async (): Promise<unknown> => {
    const info = await mountCanvas();
    return roundResult(info);
  },
  phaseDragCard,
  phaseDragGroup,
  phaseZoom,
  phaseBoxSelect,
  finish(): Record<string, unknown> {
    return roundResult({});
  },
  probe: probeRun,
  debug: {
    viewInfo(): unknown {
      const viewport = host.querySelector(".board-viewport");
      const surface = host.querySelector(".board-surface");
      const rect = viewport ? viewport.getBoundingClientRect() : null;
      return {
        viewportRect: rect ? { x: rect.x, y: rect.y, w: rect.width, h: rect.height } : null,
        surfaceTransform: surface ? getComputedStyle(surface).transform : null,
        cards: host.querySelectorAll('[data-im="card"]').length,
        groups: host.querySelectorAll('[data-im="group"]').length,
      };
    },
    viewState(): unknown {
      return {
        storage: (() => { try { return localStorage.getItem("qio-board-view:" + BOARD_ID); } catch { return null; } })(),
        boardId: store ? String(store.boardId ?? "") : null,
        boardLoadedOnce: store ? Boolean(store.boardLoadedOnce) : null,
        surfaceTransform: (() => { const el = host.querySelector(".board-surface"); return el ? getComputedStyle(el).transform : null; })(),
        viewportRect: (() => { const el = host.querySelector(".board-viewport"); if (!el) return null; const r = el.getBoundingClientRect(); return { x: r.x, y: r.y, w: r.width, h: r.height }; })(),
      };
    },
    storeBoard(): unknown {
      const state = store?.board as { cards?: unknown[]; groups?: unknown[]; links?: unknown[]; selection?: unknown[] } | null;
      return state ? { cards: state.cards?.length, groups: state.groups?.length, links: state.links?.length, selection: state.selection?.length } : null;
    },
  },
};

(window as unknown as Record<string, unknown>).__harness = api;
(window as unknown as Record<string, unknown>).__probeStats = probeStats;
api.ready = true;