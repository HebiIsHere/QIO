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
//
// The driver itself drives every pointer / wheel / keyboard input through the browser
// input pipeline (CDP Input.dispatchMouseEvent / Input.dispatchKeyEvent). This page side
// only (a) locates an actionable point that lies inside the viewport, that really hit-tests
// to the intended card / group head / blank board (document.elementFromPoint), and whose
// whole drag path stays inside the viewport, and (b) verifies afterwards that the
// interaction changed what it is supposed to change. A skipped phase or a failed check is
// reported as an error; the driver turns it into a non-zero exit instead of counting it as
// a valid sample. Synthetic events are not used for the measurement path.

const VIEW_MARGIN = 6;
/** Same control list BoardCard uses to refuse starting a card drag from a control. */
const CARD_CONTROL_SELECTOR =
  "button, input, textarea, select, a, label, [contenteditable='true'], [data-im='card-editor'], [data-im='card-link-row'], [data-im='card-editor-toolbar'], [data-im='card-toolbar']";
/** Same control list BoardGroupFrame uses to let inputs / buttons handle their own press. */
const GROUP_CONTROL_SELECTOR = "input, textarea, select, button, a, [data-no-group-drag]";
/** Same list BoardCanvas uses to decide a press is not a blank-board press. */
const BOARD_INTERACTIVE_SELECTOR =
  "article[data-im='card'], article[data-im='virtual-intent'], button, input, textarea, select, a, label, [contenteditable='true'], [data-im='card-editor'], [data-im='card-link-row'], [data-im='card-editor-toolbar'], [data-im='card-selection-toolbar'], [data-im='card-toolbar'], [data-im='group'], [data-im='preview'], [data-im='link-draft'], [data-im='search'], [data-im='group-merge-hint'], [data-im='board-toolbar'], [data-im='resize-layer'], [data-im='intent-layer']";

/** Fixed interaction deltas (client pixels, same for every target / scenario). */
const DRAG_CARD_DELTA = { dx: -140, dy: -80 };
const DRAG_GROUP_DELTA = { dx: 140, dy: -60 };
const DRAG_MULTI_DELTA = { dx: 120, dy: 50 };

interface ClientPoint { x: number; y: number }
interface RectInfo { left: number; top: number; right: number; bottom: number; width: number; height: number }
interface HitInfo { tag: string; dataIm: string | null; cardId: string | null; groupId: string | null; classes: string }
interface PhaseTarget {
  name: PhaseName;
  skipped: boolean;
  ok: boolean;
  reason?: string;
  point?: ClientPoint;
  end?: ClientPoint;
  meta?: Record<string, unknown>;
  before?: Record<string, unknown>;
}

function rectInfo(rect: DOMRect): RectInfo {
  return { left: rect.left, top: rect.top, right: rect.right, bottom: rect.bottom, width: rect.width, height: rect.height };
}

function viewportInfo(): { element: HTMLElement; rect: DOMRect } | null {
  const element = host.querySelector<HTMLElement>(".board-viewport");
  return element ? { element, rect: element.getBoundingClientRect() } : null;
}

function inViewport(point: ClientPoint, rect: DOMRect, margin = VIEW_MARGIN): boolean {
  return point.x >= rect.left + margin && point.x <= rect.right - margin && point.y >= rect.top + margin && point.y <= rect.bottom - margin;
}

function hitAt(point: ClientPoint): Element | null {
  return document.elementFromPoint(point.x, point.y);
}

function hitInfo(element: Element | null): HitInfo | null {
  if (!element) return null;
  const card = element.closest("[data-im='card']");
  const group = element.closest("[data-im='group']");
  return {
    tag: element.tagName.toLowerCase(),
    dataIm: element.getAttribute("data-im"),
    cardId: card ? card.getAttribute("data-card-id") : null,
    groupId: group ? group.getAttribute("data-group-id") : null,
    classes: typeof element.className === "string" ? element.className.slice(0, 120) : "",
  };
}

function isTypingElement(element: Element | null): boolean {
  if (!element) return false;
  const tag = element.tagName;
  if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") return true;
  if ((element as HTMLElement).isContentEditable) return true;
  if (typeof element.closest !== "function") return false;
  return Boolean(element.closest("[contenteditable='true'], [data-im='chat-panel'], [data-im='impact-dialog'], [role='dialog'], [role='menu']"));
}

function canScrollElement(element: HTMLElement): boolean {
  const style = getComputedStyle(element);
  const scrollableY = (style.overflowY === "auto" || style.overflowY === "scroll") && element.scrollHeight > element.clientHeight + 1;
  const scrollableX = (style.overflowX === "auto" || style.overflowX === "scroll") && element.scrollWidth > element.clientWidth + 1;
  return scrollableY || scrollableX;
}

/** Same walk the product does for wheel / blank-press targets: a scrollable box keeps the gesture. */
function insideScrollableFrom(element: Element | null, stop: Element | null): boolean {
  let current = element as HTMLElement | null;
  while (current && current !== stop) {
    if (canScrollElement(current)) return true;
    current = current.parentElement;
  }
  return false;
}

function gridPoints(rect: DOMRect, cols: number, rows: number): ClientPoint[] {
  const points: ClientPoint[] = [];
  for (let row = 0; row < rows; row += 1) {
    for (let column = 0; column < cols; column += 1) {
      points.push({
        x: Math.round(rect.left + (rect.width * (column + 0.5)) / cols),
        y: Math.round(rect.top + (rect.height * (row + 0.5)) / rows),
      });
    }
  }
  return points;
}

/**
 * Points inside the visible intersection of an element and the viewport, offset by
 * fractions of that intersection, whose whole drag path (point -> point + delta) also
 * stays inside the viewport. Returns the first such point.
 */
function interiorPoints(rect: DOMRect, viewport: DOMRect, offsets: Array<[number, number]>, dx: number, dy: number, minimum = 16): ClientPoint[] {
  const left = Math.max(rect.left, viewport.left) + 2;
  const right = Math.min(rect.right, viewport.right) - 2;
  const top = Math.max(rect.top, viewport.top) + 2;
  const bottom = Math.min(rect.bottom, viewport.bottom) - 2;
  if (right - left < minimum || bottom - top < minimum) return [];
  const points: ClientPoint[] = [];
  for (const [fractionX, fractionY] of offsets) {
    const point = { x: Math.round(left + (right - left) * fractionX), y: Math.round(top + (bottom - top) * fractionY) };
    if (!inViewport(point, viewport)) continue;
    if (!inViewport({ x: point.x + dx, y: point.y + dy }, viewport)) continue;
    points.push(point);
  }
  return points;
}

// ------------------------------------------------------------ state readers

function boardStateValue(): Record<string, unknown> | null {
  const state = store?.board as Record<string, unknown> | null | undefined;
  return state ?? null;
}

function cardsOfState(): Array<Record<string, unknown>> {
  const state = boardStateValue();
  return Array.isArray(state?.cards) ? (state.cards as Array<Record<string, unknown>>) : [];
}

function groupsOfState(): Array<Record<string, unknown>> {
  const state = boardStateValue();
  return Array.isArray(state?.groups) ? (state.groups as Array<Record<string, unknown>>) : [];
}

function currentSelection(): string[] {
  const state = boardStateValue();
  // Array.from() unwraps the Vue reactive proxy: CDP returnByValue would otherwise
  // serialize the proxy as an object with numeric keys instead of a JSON array.
  return Array.isArray(state?.selection) ? Array.from(state.selection as string[]) : [];
}

/** Group the card belongs to, by the store's membership list (null when ungrouped). */
function groupIdOfCard(cardId: string): string | null {
  for (const group of groupsOfState()) {
    const members = Array.isArray(group.members) ? (group.members as string[]) : [];
    if (members.includes(cardId)) return String(group.id);
  }
  return null;
}

function cardState(cardId: string): Record<string, unknown> | null {
  return cardsOfState().find((card) => card.id === cardId) ?? null;
}

function groupState(groupId: string): Record<string, unknown> | null {
  return groupsOfState().find((group) => group.id === groupId) ?? null;
}

function cardElement(cardId: string): HTMLElement | null {
  return host.querySelector<HTMLElement>('[data-im="card"][data-card-id="' + cardId + '"]');
}

function groupElement(groupId: string): HTMLElement | null {
  return host.querySelector<HTMLElement>('[data-im="group"][data-group-id="' + groupId + '"]');
}

function surfaceTransform(): { scale: number; x: number; y: number } | null {
  const surface = host.querySelector<HTMLElement>(".board-surface");
  if (!surface) return null;
  const transform = getComputedStyle(surface).transform;
  if (!transform || transform === "none") return { scale: 1, x: 0, y: 0 };
  const match = /^matrix\(([^)]+)\)$/.exec(transform);
  if (!match) return null;
  const parts = match[1].split(",").map((value) => Number(value.trim()));
  if (parts.length < 6 || parts.some((value) => !Number.isFinite(value)) || !(parts[0] > 0)) return null;
  return { scale: parts[0], x: parts[4], y: parts[5] };
}

function currentScale(): number | null {
  const transform = surfaceTransform();
  return transform ? transform.scale : null;
}

/** True when the element's client rect does not overlap any other visible card (1px tolerance). */
function cardOverlapsOther(cardId: string): { overlaps: boolean; with: string[] } {
  const own = cardElement(cardId);
  if (!own) return { overlaps: true, with: ["(missing)"] };
  const ownRect = own.getBoundingClientRect();
  const overlapsWith: string[] = [];
  for (const other of Array.from(host.querySelectorAll<HTMLElement>('[data-im="card"]'))) {
    const otherId = other.getAttribute("data-card-id") || "";
    if (otherId === cardId) continue;
    const rect = other.getBoundingClientRect();
    if (rect.width <= 0 || rect.height <= 0) continue;
    const overlapX = Math.min(ownRect.right, rect.right) - Math.max(ownRect.left, rect.left);
    const overlapY = Math.min(ownRect.bottom, rect.bottom) - Math.max(ownRect.top, rect.top);
    if (overlapX > 1 && overlapY > 1) overlapsWith.push(otherId);
  }
  return { overlaps: overlapsWith.length > 0, with: overlapsWith.slice(0, 5) };
}

function roundTo(value: number, digits = 2): number {
  const factor = Math.pow(10, digits);
  return Math.round(value * factor) / factor;
}

// ------------------------------------------------------------ locators

function failedTarget(name: PhaseName, reason: string): PhaseTarget {
  return { name, skipped: false, ok: false, reason };
}

function locateDragCard(): PhaseTarget {
  const viewport = viewportInfo();
  if (!viewport) return failedTarget("dragCard", "no .board-viewport in the harness");
  const cards = Array.from(host.querySelectorAll<HTMLElement>('[data-im="card"]'))
    .map((element) => ({ element, rect: element.getBoundingClientRect() }))
    .filter((item) => item.rect.width > 40 && item.rect.height > 30)
    .sort((a, b) => a.rect.top - b.rect.top || a.rect.left - b.rect.left);
  // Prefer an ungrouped card so the drag means the same thing in every scenario.
  const ungrouped = cards.filter((item) => !item.element.closest('[data-im="group"]'));
  const ordered = ungrouped.concat(cards.filter((item) => !ungrouped.includes(item)));
  const offsets: Array<[number, number]> = [[0.5, 0.25], [0.5, 0.5], [0.3, 0.4], [0.7, 0.4], [0.5, 0.7], [0.2, 0.6], [0.8, 0.6]];
  for (const item of ordered) {
    for (const point of interiorPoints(item.rect, viewport.rect, offsets, DRAG_CARD_DELTA.dx, DRAG_CARD_DELTA.dy, 24)) {
      const element = hitAt(point);
      if (!element) continue;
      // The point must hit THIS card, not a neighbour, a toolbar, an editor or a connector.
      if (element.closest('[data-im="card"]') !== item.element) continue;
      if (element.closest(CARD_CONTROL_SELECTOR)) continue;
      const cardId = item.element.getAttribute("data-card-id") || "";
      const state = cardState(cardId);
      if (!state) continue;
      return {
        name: "dragCard",
        skipped: false,
        ok: true,
        point,
        end: { x: point.x + DRAG_CARD_DELTA.dx, y: point.y + DRAG_CARD_DELTA.dy },
        meta: {
          cardId,
          delta: DRAG_CARD_DELTA,
          steps: scaledSteps(12, 3),
          scale: currentScale(),
          hit: hitInfo(element),
          domRect: rectInfo(item.rect),
          ungrouped: !item.element.closest('[data-im="group"]'),
        },
        before: { cardId, x: state.x, y: state.y, w: state.w, h: state.h, rect: rectInfo(item.rect), groupBefore: groupIdOfCard(cardId) },
      };
    }
  }
  return failedTarget("dragCard", "no visible card with an actionable interior point whose whole drag path stays inside the viewport");
}

function locateDragGroup(): PhaseTarget {
  if (spec.groups === 0) {
    // A zero-group scenario is the only case in which a phase may legitimately be skipped.
    return { name: "dragGroup", skipped: true, ok: true, reason: "0 groups in this scenario (dragGroup is the only phase a zero-group scenario skips)" };
  }
  const viewport = viewportInfo();
  if (!viewport) return failedTarget("dragGroup", "no .board-viewport in the harness");
  const heads = Array.from(host.querySelectorAll<HTMLElement>('[data-im="group"] [data-im="group-head"]'))
    .map((element) => ({ element, groupEl: element.closest<HTMLElement>('[data-im="group"]'), rect: element.getBoundingClientRect() }))
    .filter((item) => item.rect.width >= 24 && item.rect.height >= 12)
    .sort((a, b) => a.rect.top - b.rect.top || a.rect.left - b.rect.left);
  for (const item of heads) {
    const points: ClientPoint[] = [];
    const grip = item.element.querySelector<HTMLElement>('[data-im="group-drag-handle"]');
    if (grip) {
      const gripRect = grip.getBoundingClientRect();
      if (gripRect.width > 0 && gripRect.height > 0) {
        points.push({ x: Math.round(gripRect.left + gripRect.width / 2), y: Math.round(gripRect.top + gripRect.height / 2) });
      }
    }
    const left = Math.max(item.rect.left, viewport.rect.left) + 2;
    const right = Math.min(item.rect.right, viewport.rect.right) - 2;
    const top = Math.max(item.rect.top, viewport.rect.top) + 2;
    const bottom = Math.min(item.rect.bottom, viewport.rect.bottom) - 2;
    if (right - left >= 12 && bottom - top >= 10) {
      for (let ix = 0.08; ix <= 0.98; ix += 0.12) {
        for (let iy = 0.2; iy <= 0.92; iy += 0.24) {
          points.push({ x: Math.round(left + (right - left) * ix), y: Math.round(top + (bottom - top) * iy) });
        }
      }
    }
    for (const point of points) {
      if (!inViewport(point, viewport.rect)) continue;
      if (!inViewport({ x: point.x + DRAG_GROUP_DELTA.dx, y: point.y + DRAG_GROUP_DELTA.dy }, viewport.rect)) continue;
      const element = hitAt(point);
      if (!element) continue;
      if (element.closest('[data-im="group-head"]') !== item.element) continue;
      if (element.closest(GROUP_CONTROL_SELECTOR)) continue;
      const groupId = item.groupEl ? item.groupEl.getAttribute("data-group-id") || "" : "";
      const group = groupState(groupId);
      if (!group) continue;
      const members = Array.isArray(group.members) ? (group.members as string[]) : [];
      const memberStates = members.map((id) => {
        const card = cardState(id);
        return card ? { id, x: card.x, y: card.y } : { id, x: null, y: null };
      });
      return {
        name: "dragGroup",
        skipped: false,
        ok: true,
        point,
        end: { x: point.x + DRAG_GROUP_DELTA.dx, y: point.y + DRAG_GROUP_DELTA.dy },
        meta: {
          groupId,
          delta: DRAG_GROUP_DELTA,
          steps: scaledSteps(10, 3),
          scale: currentScale(),
          hit: hitInfo(element),
          domRect: rectInfo(item.rect),
          groupRect: item.groupEl ? rectInfo(item.groupEl.getBoundingClientRect()) : null,
          usedDragHandle: Boolean(grip && element.closest('[data-im="group-drag-handle"]')),
        },
        before: { groupId, x: group.x, y: group.y, w: group.w, h: group.h, members: memberStates, selection: currentSelection() },
      };
    }
  }
  return failedTarget("dragGroup", "no visible group head with an actionable interior point whose whole drag path stays inside the viewport");
}

function locateZoom(): PhaseTarget {
  const viewport = viewportInfo();
  if (!viewport) return failedTarget("zoom", "no .board-viewport in the harness");
  const transform = surfaceTransform();
  if (!transform) return failedTarget("zoom", "cannot read .board-surface transform");
  const center = { x: Math.round((viewport.rect.left + viewport.rect.right) / 2), y: Math.round((viewport.rect.top + viewport.rect.bottom) / 2) };
  const candidates = gridPoints(viewport.rect, 9, 7)
    .sort((a, b) => (Math.abs(a.x - center.x) + Math.abs(a.y - center.y)) - (Math.abs(b.x - center.x) + Math.abs(b.y - center.y)));
  for (const point of candidates) {
    if (!inViewport(point, viewport.rect)) continue;
    const element = hitAt(point);
    if (!element || !element.closest(".board-viewport")) continue;
    // The product leaves wheel events inside input fields and scrollable boxes to them.
    if (isTypingElement(element) || insideScrollableFrom(element, viewport.element)) continue;
    return {
      name: "zoom",
      skipped: false,
      ok: true,
      point,
      meta: { hit: hitInfo(element), steps: scaledSteps(10, 3), wheelEvents: scaledSteps(10, 3) * 2, initialScale: transform.scale, surface: transform },
      before: { scale: transform.scale, surface: transform },
    };
  }
  return failedTarget("zoom", "no viewport point where a wheel event is handled as a board zoom");
}

function locateBoxSelect(): PhaseTarget {
  const viewport = viewportInfo();
  if (!viewport) return failedTarget("boxSelect", "no .board-viewport in the harness");
  const end = { x: Math.round(viewport.rect.right - 60), y: Math.round(viewport.rect.bottom - 60) };
  let best: { point: ClientPoint; cards: number } | null = null;
  const candidates = gridPoints(viewport.rect, 8, 6)
    .filter((point) => point.x < end.x - 40 && point.y < end.y - 40)
    .sort((a, b) => a.y - b.y || a.x - b.x);
  for (const point of candidates) {
    if (!inViewport(point, viewport.rect)) continue;
    const element = hitAt(point);
    if (!element || !element.closest(".board-viewport")) continue;
    if (element.closest(BOARD_INTERACTIVE_SELECTOR) || isTypingElement(element) || insideScrollableFrom(element, viewport.element)) continue;
    const dragRect = { left: Math.min(point.x, end.x), top: Math.min(point.y, end.y), right: Math.max(point.x, end.x), bottom: Math.max(point.y, end.y) };
    let cards = 0;
    for (const cardEl of Array.from(host.querySelectorAll<HTMLElement>('[data-im="card"]'))) {
      const rect = cardEl.getBoundingClientRect();
      if (rect.width <= 0 || rect.height <= 0) continue;
      if (rect.right > dragRect.left && rect.left < dragRect.right && rect.bottom > dragRect.top && rect.top < dragRect.bottom) cards += 1;
    }
    if (!best || cards > best.cards) best = { point, cards };
    if (best.cards >= 5) break;
  }
  if (!best) return failedTarget("boxSelect", "no blank viewport point to start a box selection from");
  if (best.cards < 1) return failedTarget("boxSelect", "the box-selection rectangle would not cross any card");
  return {
    name: "boxSelect",
    skipped: false,
    ok: true,
    point: best.point,
    end,
    meta: { expectedCardsInRect: best.cards, hit: hitInfo(hitAt(best.point)), scale: currentScale(), selectionSteps: scaledSteps(12, 3) },
    before: { selection: currentSelection(), selectedDom: host.querySelectorAll('[data-im="card"].selected').length },
  };
}

function locateMultiDrag(): PhaseTarget {
  const viewport = viewportInfo();
  if (!viewport) return failedTarget("multiDrag", "no .board-viewport in the harness");
  const selection = currentSelection();
  const selected = Array.from(host.querySelectorAll<HTMLElement>('[data-im="card"].selected'));
  // Prefer an ungrouped selected card: dragging it is a free move. In a fully grouped
  // fixture the drag source is a group member, whose drop re-orders the group (the
  // group layout then also moves its mates); both are measured, tagged by sourceGroupId.
  selected.sort((left, right) => {
    const leftGrouped = left.closest('[data-im="group"]') ? 1 : 0;
    const rightGrouped = right.closest('[data-im="group"]') ? 1 : 0;
    return leftGrouped - rightGrouped;
  });
  const offsets: Array<[number, number]> = [[0.5, 0.25], [0.5, 0.5], [0.3, 0.4], [0.7, 0.4], [0.5, 0.7]];
  for (const element of selected) {
    const rect = element.getBoundingClientRect();
    if (rect.width <= 40 || rect.height <= 30) continue;
    for (const point of interiorPoints(rect, viewport.rect, offsets, DRAG_MULTI_DELTA.dx, DRAG_MULTI_DELTA.dy, 24)) {
      const hit = hitAt(point);
      if (!hit || hit.closest('[data-im="card"]') !== element) continue;
      if (hit.closest(CARD_CONTROL_SELECTOR)) continue;
      const cardId = element.getAttribute("data-card-id") || "";
      const state = cardState(cardId);
      if (!state) continue;
      const members = selection.map((id) => {
        const card = cardState(id);
        return card ? { id, x: card.x, y: card.y } : { id, x: null, y: null };
      });
      const sourceGroupId = groupIdOfCard(cardId);
      return {
        name: "multiDrag",
        skipped: false,
        ok: true,
        point,
        end: { x: point.x + DRAG_MULTI_DELTA.dx, y: point.y + DRAG_MULTI_DELTA.dy },
        meta: { cardId, delta: DRAG_MULTI_DELTA, steps: scaledSteps(10, 3), scale: currentScale(), hit: hitInfo(hit), selectionSize: selection.length, sourceGroupId },
        before: { cardId, x: state.x, y: state.y, rect: rectInfo(rect), selection, members, sourceGroupId },
      };
    }
  }
  return failedTarget("multiDrag", "no selected card with an actionable interior point whose whole drag path stays inside the viewport");
}

// ------------------------------------------------------------ phase lifecycle

interface PendingPhase {
  name: PhaseName;
  startedAt: number;
  target: PhaseTarget;
  multi: PhaseTarget | null;
  zoomSamples: number[];
  zoomSampling: boolean;
}

let pendingPhase: PendingPhase | null = null;

function requirePending(name: PhaseName): PendingPhase {
  if (!pendingPhase || pendingPhase.name !== name) throw new Error("phase " + name + " was not located before it started");
  return pendingPhase;
}

function locatePhase(name: string): PhaseTarget {
  let target: PhaseTarget;
  if (name === "dragCard") target = locateDragCard();
  else if (name === "dragGroup") target = locateDragGroup();
  else if (name === "zoom") target = locateZoom();
  else if (name === "boxSelect") target = locateBoxSelect();
  else if (name === "multiDrag") target = locateMultiDrag();
  else throw new Error("unknown phase: " + name);
  if (!target.skipped) {
    pendingPhase = { name: target.name, startedAt: 0, target, multi: null, zoomSamples: [], zoomSampling: false };
  }
  return target;
}

function beginPhase(name: string): Record<string, unknown> {
  const pending = requirePending(name as PhaseName);
  if (pending.startedAt) throw new Error("phase " + name + " already started");
  phase = pending.name;
  tsMark(name + ":begin");
  pending.startedAt = performance.now();
  if (pending.name === "zoom") {
    pending.zoomSampling = true;
    const sample = (): void => {
      if (!pending.zoomSampling) return;
      const scale = currentScale();
      if (scale !== null) pending.zoomSamples.push(scale);
      requestAnimationFrame(sample);
    };
    requestAnimationFrame(sample);
  }
  return { phase: name, point: pending.target.point, end: pending.target.end, meta: pending.target.meta };
}

function attachMultiDrag(): PhaseTarget {
  const pending = pendingPhase;
  if (!pending || pending.name !== "boxSelect") throw new Error("multiDrag can only be located inside the boxSelect phase");
  const target = locateMultiDrag();
  pending.multi = target;
  return target;
}

function finishDragCard(pending: PendingPhase, durationMs: number): Record<string, unknown> {
  const cardId = String(pending.target.meta?.cardId ?? "");
  const before = (pending.target.before ?? {}) as Record<string, unknown>;
  const card = cardState(cardId);
  const element = cardElement(cardId);
  const afterRect = element ? rectInfo(element.getBoundingClientRect()) : null;
  const scale = Number(pending.target.meta?.scale);
  const expected = { dx: roundTo(DRAG_CARD_DELTA.dx / (Number.isFinite(scale) && scale > 0 ? scale : 1)), dy: roundTo(DRAG_CARD_DELTA.dy / (Number.isFinite(scale) && scale > 0 ? scale : 1)) };
  const moved = card && typeof before.x === "number" && typeof before.y === "number" ? { dx: roundTo(Number(card.x) - Number(before.x)), dy: roundTo(Number(card.y) - Number(before.y)) } : null;
  const domMoved = afterRect && before.rect ? { dx: roundTo(afterRect.left - (before.rect as RectInfo).left), dy: roundTo(afterRect.top - (before.rect as RectInfo).top) } : null;
  const distance = moved ? Math.hypot(moved.dx, moved.dy) : 0;
  const groupBefore = typeof before.groupBefore === "string" ? before.groupBefore : null;
  const groupAfter = groupIdOfCard(cardId);
  // freeDropSpot may re-place the card to a non-overlapping spot, so the exact requested
  // displacement is not guaranteed; what is asserted is that the card really moved and
  // ended in a legal (non-overlapping) position. The requested delta is kept as evidence.
  const overlap = cardOverlapsOther(cardId);
  const directionMatchesRequested = Boolean(moved) && Math.sign(moved!.dx) === Math.sign(expected.dx) && Math.sign(moved!.dy) === Math.sign(expected.dy);
  // A grouped card leaves its group and the group layout then reflows the mates, which can
  // put a mate where this card landed; only an ungrouped free move must end overlap-free.
  const legalSpotRequired = groupBefore === null;
  const ok = Boolean(moved) && distance >= 5 && Boolean(domMoved && Math.hypot(domMoved.dx, domMoved.dy) >= 2) && (!legalSpotRequired || !overlap.overlaps);
  return {
    skipped: false,
    ok,
    reason: ok ? undefined : "card position did not really move to a legal spot (moved=" + JSON.stringify(moved) + " requested=" + JSON.stringify(expected) + " domMoved=" + JSON.stringify(domMoved) + " overlaps=" + JSON.stringify(overlap.with) + ")",
    cardId,
    groupBefore,
    groupAfter,
    directionMatchesRequested,
    overlapsOtherAfter: overlap.with,
    point: pending.target.point,
    end: pending.target.end,
    hit: pending.target.meta?.hit ?? null,
    steps: pending.target.meta?.steps ?? null,
    scale,
    before: { x: before.x, y: before.y, w: before.w, h: before.h, rect: before.rect },
    after: card ? { x: card.x, y: card.y, w: card.w, h: card.h, rect: afterRect } : null,
    moved,
    expected,
    domMoved,
    durationMs: roundTo(durationMs),
  };
}

function finishDragGroup(pending: PendingPhase, durationMs: number): Record<string, unknown> {
  const groupId = String(pending.target.meta?.groupId ?? "");
  const before = (pending.target.before ?? {}) as Record<string, unknown>;
  const group = groupState(groupId);
  const element = groupElement(groupId);
  const afterRect = element ? rectInfo(element.getBoundingClientRect()) : null;
  const scale = Number(pending.target.meta?.scale);
  const expected = { dx: roundTo(DRAG_GROUP_DELTA.dx / (Number.isFinite(scale) && scale > 0 ? scale : 1)), dy: roundTo(DRAG_GROUP_DELTA.dy / (Number.isFinite(scale) && scale > 0 ? scale : 1)) };
  const moved = group && typeof before.x === "number" && typeof before.y === "number" ? { dx: roundTo(Number(group.x) - Number(before.x)), dy: roundTo(Number(group.y) - Number(before.y)) } : null;
  const beforeMembers = Array.isArray(before.members) ? (before.members as Array<{ id: string; x: number | null; y: number | null }>) : [];
  const memberMoves = beforeMembers.map((member) => {
    const card = cardState(member.id);
    const dx = card && typeof member.x === "number" ? roundTo(Number(card.x) - member.x) : null;
    const dy = card && typeof member.y === "number" ? roundTo(Number(card.y) - member.y) : null;
    return { id: member.id, dx, dy };
  });
  const groupDomMoved = afterRect && pending.target.meta?.groupRect ? { dx: roundTo(afterRect.left - (pending.target.meta.groupRect as RectInfo).left), dy: roundTo(afterRect.top - (pending.target.meta.groupRect as RectInfo).top) } : null;
  const distance = moved ? Math.hypot(moved.dx, moved.dy) : 0;
  const membersFollow = memberMoves.length > 0 && memberMoves.every((member) => member.dx !== null && member.dy !== null && Math.hypot(member.dx - (moved?.dx ?? 0), member.dy - (moved?.dy ?? 0)) <= 2);
  // commitGroupMove avoids overlaps, so the applied displacement can differ from the
  // requested one; assert a real move (group frame and every member follow it).
  const directionMatchesRequested = Boolean(moved) && Math.sign(moved!.dx) === Math.sign(expected.dx) && Math.sign(moved!.dy) === Math.sign(expected.dy);
  const ok = Boolean(moved) && distance >= 5 && membersFollow && Boolean(groupDomMoved && Math.hypot(groupDomMoved.dx, groupDomMoved.dy) >= 2);
  return {
    skipped: false,
    ok,
    reason: ok ? undefined : "group / members did not really move (moved=" + JSON.stringify(moved) + " requested=" + JSON.stringify(expected) + " membersFollow=" + membersFollow + " domMoved=" + JSON.stringify(groupDomMoved) + ")",
    groupId,
    directionMatchesRequested,
    point: pending.target.point,
    end: pending.target.end,
    hit: pending.target.meta?.hit ?? null,
    usedDragHandle: pending.target.meta?.usedDragHandle ?? null,
    steps: pending.target.meta?.steps ?? null,
    scale,
    before: { x: before.x, y: before.y, w: before.w, h: before.h, rect: pending.target.meta?.groupRect ?? null, members: beforeMembers },
    after: group ? { x: group.x, y: group.y, w: group.w, h: group.h, rect: afterRect } : null,
    moved,
    expected,
    memberMoves,
    membersFollow,
    domMoved: groupDomMoved,
    durationMs: roundTo(durationMs),
  };
}

function finishZoom(pending: PendingPhase, durationMs: number): Record<string, unknown> {
  const before = (pending.target.before ?? {}) as Record<string, unknown>;
  const initial = typeof before.scale === "number" ? before.scale : null;
  const samples = pending.zoomSamples.filter((value) => Number.isFinite(value));
  const finalScale = currentScale();
  const maxScale = samples.length ? Math.max(...samples) : null;
  const minScale = samples.length ? Math.min(...samples) : null;
  const changedUp = initial !== null && maxScale !== null && maxScale > initial * 1.02;
  const changedDown = initial !== null && minScale !== null && minScale < initial * 0.98;
  const ok = samples.length > 3 && (changedUp || changedDown) && finalScale !== null;
  return {
    skipped: false,
    ok,
    reason: ok ? undefined : "canvas scale did not actually change (initial=" + initial + " min=" + minScale + " max=" + maxScale + " samples=" + samples.length + ")",
    point: pending.target.point,
    hit: pending.target.meta?.hit ?? null,
    steps: pending.target.meta?.steps ?? null,
    wheelEvents: pending.target.meta?.wheelEvents ?? null,
    before: { scale: initial, surface: before.surface ?? null },
    after: { scale: finalScale, surface: surfaceTransform() },
    minScale,
    maxScale,
    samples: samples.length,
    durationMs: roundTo(durationMs),
  };
}

function finishBoxSelect(pending: PendingPhase, durationMs: number): Record<string, unknown> {
  const before = (pending.target.before ?? {}) as Record<string, unknown>;
  const selection = currentSelection();
  const selectedDom = host.querySelectorAll('[data-im="card"].selected').length;
  const selectionBefore = Array.isArray(before.selection) ? (before.selection as string[]) : [];
  const expectedCardsInRect = typeof pending.target.meta?.expectedCardsInRect === "number" ? Number(pending.target.meta.expectedCardsInRect) : 0;
  // The selection step happens before the multi drag; its size is read from the multi
  // source's "before" snapshot (the multi drag itself collapses the selection to one card).
  const multiSelectionStep = pending.multi && pending.multi.before && Array.isArray((pending.multi.before as Record<string, unknown>).selection)
    ? ((pending.multi.before as Record<string, unknown>).selection as string[])
    : null;
  const selectionStepCount = multiSelectionStep ? multiSelectionStep.length : selection.length;
  // The box selection must have selected the cards its rectangle crosses (counted on the
  // very same DOM geometry when the start point was located), not merely "something".
  const selectionOk = selectionStepCount >= 1 && selectionStepCount >= expectedCardsInRect;
  // Multi-select drag step: the drag source must exist, keep the selection non-empty and move.
  const multi = pending.multi;
  let multiResult: Record<string, unknown> | null = null;
  let multiOk = false;
  if (multi && multi.ok) {
    const multiBefore = (multi.before ?? {}) as Record<string, unknown>;
    const multiCardId = String(multi.meta?.cardId ?? "");
    const card = cardState(multiCardId);
    const element = cardElement(multiCardId);
    const afterRect = element ? rectInfo(element.getBoundingClientRect()) : null;
    const scale = Number(multi.meta?.scale);
    const expected = { dx: roundTo(DRAG_MULTI_DELTA.dx / (Number.isFinite(scale) && scale > 0 ? scale : 1)), dy: roundTo(DRAG_MULTI_DELTA.dy / (Number.isFinite(scale) && scale > 0 ? scale : 1)) };
    const moved = card && typeof multiBefore.x === "number" && typeof multiBefore.y === "number" ? { dx: roundTo(Number(card.x) - Number(multiBefore.x)), dy: roundTo(Number(card.y) - Number(multiBefore.y)) } : null;
    const memberBefore = Array.isArray(multiBefore.members) ? (multiBefore.members as Array<{ id: string; x: number | null; y: number | null }>) : [];
    const memberMoves = memberBefore.map((member) => {
      const memberCard = cardState(member.id);
      return {
        id: member.id,
        dx: memberCard && typeof member.x === "number" ? roundTo(Number(memberCard.x) - member.x) : null,
        dy: memberCard && typeof member.y === "number" ? roundTo(Number(memberCard.y) - member.y) : null,
      };
    });
    const sourceGroupId = typeof multiBefore.sourceGroupId === "string" ? multiBefore.sourceGroupId : null;
    const groupedSource = Boolean(sourceGroupId);
    const groupAfter = groupedSource ? groupIdOfCard(multiCardId) : null;
    const reorderedWithinGroup = groupedSource && groupAfter === sourceGroupId;
    const othersStill = memberMoves.filter((member) => member.id !== multiCardId);
    const othersUnchanged = othersStill.every((member) => member.dx === 0 && member.dy === 0);
    const dragged = memberMoves.find((member) => member.id === multiCardId);
    // freeDropSpot place a dropped card into a non-overlapping spot, so the applied
    // displacement may differ from the pointer delta; direction is recorded, not required.
    const directionMatchesRequested = Boolean(moved) && Math.sign(moved!.dx) === Math.sign(expected.dx) && Math.sign(moved!.dy) === Math.sign(expected.dy);
    const movedEnough = Boolean(moved) && (Math.abs(moved!.dx) + Math.abs(moved!.dy)) >= 1;
    const stillSelected = selection.includes(multiCardId);
    const selectionKept = stillSelected && selection.length >= 1;
    const domMoved = afterRect && multiBefore.rect ? { dx: roundTo(afterRect.left - (multiBefore.rect as RectInfo).left), dy: roundTo(afterRect.top - (multiBefore.rect as RectInfo).top) } : null;
    const domMovedOk = Boolean(domMoved && Math.hypot(domMoved.dx, domMoved.dy) >= 1);
    const overlapAfter = cardOverlapsOther(multiCardId);
    // A grouped drag source is re-ordered inside its group (or leaves it); the group layout
    // then reflows its mates too, so only the dragged member's own move is asserted there.
    // An ungrouped source is a free move: the other selected members must stay where they
    // were and the card must end in a legal (non-overlapping) spot.
    const semantics = groupedSource ? (reorderedWithinGroup ? "group-reorder" : "group-exit") : "free-move";
    multiOk = groupedSource
      ? Boolean(moved) && movedEnough && selectionKept && domMovedOk
      : Boolean(moved) && movedEnough && selectionKept && othersUnchanged && domMovedOk && !overlapAfter.overlaps;
    multiResult = {
      ok: multiOk,
      semantics,
      directionMatchesRequested,
      overlapsOtherAfter: overlapAfter.with,
      sourceGroupId,
      groupAfter,
      cardId: multiCardId,
      point: multi.point,
      end: multi.end,
      hit: multi.meta?.hit ?? null,
      steps: multi.meta?.steps ?? null,
      scale,
      moved,
      requested: expected,
      domMoved,
      dragged,
      othersUnchanged,
      membersReflowed: !othersUnchanged,
      selectionBefore: Array.from(multiBefore.selection ?? []),
      selectionAfter: selection.slice(0, 50),
      memberMoves: memberMoves.slice(0, 20),
      note: "the product collapses a multi-card selection to the pressed card on pointerdown (BoardCard emits select without a modifier); this is measured as it is, not changed by the harness",
    };
  }
  const ok = selectionOk && Boolean(multi && multi.ok) && multiOk;
  return {
    skipped: false,
    ok,
    reason: ok ? undefined : "box selection / multi-select drag did not behave as expected (" + (selectionOk ? "" : "box selection selected " + selectionStepCount + " card(s), expected at least " + expectedCardsInRect + "; ") + (multi && multi.ok ? "" : "no multi drag source; ") + (multiOk ? "" : "multi drag did not move the card or changed other members") + ")",
    point: pending.target.point,
    end: pending.target.end,
    hit: pending.target.meta?.hit ?? null,
    selectionSteps: pending.target.meta?.selectionSteps ?? null,
    expectedCardsInRect,
    selectionStepCount,
    selectionBefore,
    selection,
    selectedDom,
    multi: multiResult,
    durationMs: roundTo(durationMs),
  };
}

function completePhase(name: string): Record<string, unknown> {
  const pending = requirePending(name as PhaseName);
  pending.zoomSampling = false;
  const durationMs = performance.now() - pending.startedAt;
  let result: Record<string, unknown>;
  if (pending.name === "dragCard") result = finishDragCard(pending, durationMs);
  else if (pending.name === "dragGroup") result = finishDragGroup(pending, durationMs);
  else if (pending.name === "zoom") result = finishZoom(pending, durationMs);
  else if (pending.name === "boxSelect") result = finishBoxSelect(pending, durationMs);
  else throw new Error("unknown phase: " + name);
  tsMark(name + ":end");
  phase = "idle";
  pendingPhase = null;
  return result;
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
  // No instrumentation means the measurement would silently read as all zeros; that is
  // an error, not a valid sample (the driver fails on it).
  if (!probeStats) throw new Error("template-count instrumentation is not installed (mode=probe required)");
  return JSON.parse(JSON.stringify(probeStats));
}

async function probeRun(): Promise<Record<string, unknown>> {
  if (mode !== "probe") throw new Error("probe() requires ?mode=probe");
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
  // Real browser input (CDP Input.dispatchMouseEvent / dispatchKeyEvent) is driven by the
  // driver: locate -> begin -> (browser input) -> complete. attachMultiDrag locates the
  // second drag source of the boxSelect phase after the selection step.
  locate: locatePhase,
  begin: beginPhase,
  attachMultiDrag,
  complete: completePhase,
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