<script setup lang="ts">
/**
 * R29-D 话题切换的三段转场覆盖层。
 *
 * 视觉顺序（与 useBoardTopicTransition 的几何一一对应）：
 * 1. compressing：旧板静态副本整体收束到「源话题点」，星球从透明里渐显；
 * 2. rotating：同一个球体按短弧转向目标点，目标圆点/短标题由实时投影推动；
 * 3. expanding：目标点长成目标舞台矩形，星球渐隐，随后把画面交回真实板面。
 *
 * 约束：
 * - 只渲染非交互覆盖层（根 pointer-events:none / aria-hidden / inert）；
 * - 旧板用 cloneNode(true) 的静态副本，去 id/tabindex/aria/事件；真实画布换成
 *   同像素比快照，滚动位置与裁剪由外层 crop 保证；
 * - 星球是本组件临时挂载的**同一个** usePlanetScene，结束即 dispose（不新增常驻场景）；
 * - 减少动态 / 无 WebGL / 投影失败都以同一权威结果为准：即时切板或同位置短交叉淡化。
 */
import { nextTick, onBeforeUnmount, ref, watch } from "vue";
import {
  switchFrame,
  useBoardTopicTransition,
  type BoardSwitchLayout,
  type BoardSwitchPhase,
  type BoardSwitchRunLike,
  type BoardTransitionPlanet,
  type Point,
  type RectLike,
  type SwitchGeometry,
} from "../../../composables/useBoardTopicTransition";
import { usePlanetScene } from "../../../composables/usePlanetScene";
import {
  PlanetBrowseSession,
  VISIBLE_CAPACITY,
  type BrowseTopic,
  type Dir,
} from "../../../planet/browseSession";
import { spreadPositions } from "../../../planet/layoutSlots";
import { api, type PlanetTopicSummary, type TopicPosition } from "../../../services/api";

const props = withDefaults(
  defineProps<{
    run: BoardSwitchRunLike | null;
    sourceEl: HTMLElement | null;
    targetTitle?: string;
    /** 可选：真实话题列表；缺省由 api.planetOverview() 拉取（失败也不阻塞转场） */
    topics?: PlanetTopicSummary[] | null;
    /** 可选：目标板预加载是否完成；不传视为已就绪 */
    targetReady?: (() => boolean | Promise<boolean>) | null;
  }>(),
  { targetTitle: "", topics: null, targetReady: null },
);

const emit = defineEmits<{
  complete: [];
  cancel: [reason: string];
  phase: [phase: BoardSwitchPhase];
}>();

const PLANET_SEED = 20261207;
const SOURCE_TITLE_FALLBACK = "当前话题";

const active = ref(false);
const localPhase = ref<BoardSwitchPhase>("idle");
const heading = ref("");
const veilEl = ref<HTMLElement | null>(null);
const planetEl = ref<HTMLElement | null>(null);
const canvasRef = ref<HTMLCanvasElement | null>(null);
const boardCropEl = ref<HTMLElement | null>(null);
const cloneHostEl = ref<HTMLElement | null>(null);
/** 目标板静态副本宿主：展开阶段显示真实目标板的点阵/卡片/连线（预加载完成后才有内容）。 */
const targetHostEl = ref<HTMLElement | null>(null);
const targetEl = ref<HTMLElement | null>(null);
const markerEl = ref<HTMLElement | null>(null);
const labelEl = ref<HTMLElement | null>(null);

/**
 * DEV 诊断钩子（__qioPlanetScene 等）是**单例**：临时场景在 setup 时会把它们覆盖成
 * 自己，星球页的验收脚本就会读到一颗没初始化的球。这里在创建后立刻还原，
 * 让既有验收看到的一直是 PlanetView 的真实场景；临时场景本身不需要这些钩子。
 */
const devWindow = typeof window !== "undefined" ? (window as unknown as Record<string, unknown>) : null;
const devHooks = devWindow
  ? {
      scene: devWindow.__qioPlanetScene,
      setPose: devWindow.__qioPlanetSetPose,
      unlockPose: devWindow.__qioPlanetUnlockPose,
    }
  : null;
const scene = usePlanetScene(canvasRef);
if (devWindow && devHooks) {
  const restore = (key: string, value: unknown): void => {
    if (value === undefined) delete devWindow[key];
    else devWindow[key] = value;
  };
  restore("__qioPlanetScene", devHooks.scene);
  restore("__qioPlanetSetPose", devHooks.setPose);
  restore("__qioPlanetUnlockPose", devHooks.unlockPose);
}

let transition: ReturnType<typeof useBoardTopicTransition> | null = null;
let currentRun: BoardSwitchRunLike | null = null;
let sourceRect: RectLike | null = null;
let targetRect: RectLike | null = null;
let session: PlanetBrowseSession | null = null;
let livePoint: Point | null = null;
let activeKey = "";
let beginSeq = 0;
let finished = false;
let unmounted = false;
/** 转场期间临时隐藏的真实旧板：副本负责“被看见”，权威板面在结束时原样还回。 */
let hiddenSource: HTMLElement | null = null;
let hiddenSourceVisibility = "";

function clamp01(value: number): number {
  if (!Number.isFinite(value)) return 0;
  return value <= 0 ? 0 : value >= 1 ? 1 : value;
}

function rectOf(el: HTMLElement): RectLike {
  const rect = el.getBoundingClientRect();
  return {
    left: rect.left,
    top: rect.top,
    width: Math.max(1, rect.width),
    height: Math.max(1, rect.height),
  };
}

/** 目标舞台：优先找板面区域；找不到就沿用旧板的矩形（同位置展开）。 */
function targetStageRect(source: HTMLElement, fallback: RectLike): RectLike {
  const stage = source.closest<HTMLElement>('[data-iw-region="board"], [data-im="interactive-stage"]');
  if (stage) {
    const rect = stage.getBoundingClientRect();
    if (rect.width > 0 && rect.height > 0) {
      return { left: rect.left, top: rect.top, width: rect.width, height: rect.height };
    }
  }
  return fallback;
}

function titleOf(topicId: string): string {
  const found = props.topics?.find((item) => item.topic_id === topicId);
  return found?.title ?? "";
}

function toBrowseTopic(topicId: string, title: string): BrowseTopic {
  return {
    topic_id: topicId,
    title,
    fragment_count: 0,
    last_activity: null,
    summary_preview: null,
  };
}

function toDir(vector: { toArray: () => number[] }): Dir {
  const array = vector.toArray();
  return [array[0] ?? 0, array[1] ?? 0, array[2] ?? 0];
}

function windowPositions(browse: PlanetBrowseSession): TopicPosition[] {
  return browse.windowMembers().flatMap((member) =>
    member
      ? [
          {
            topic_id: member.topic.topic_id,
            name: member.topic.title,
            position: member.dir,
            activity: 0,
            updated_at: "",
          } satisfies TopicPosition,
        ]
      : [],
  );
}

/** 先把源/目标话题放进窗口（真实节点投影不依赖网络）；概览列表异步补进来。 */
function prepareScene(): void {
  const run = currentRun;
  if (!run) return;
  const fromTitle = titleOf(run.fromTopicId) || run.fromTopicId || SOURCE_TITLE_FALLBACK;
  const toTitle = props.targetTitle || titleOf(run.toTopicId) || run.toTopicId || "目标话题";
  session = new PlanetBrowseSession({ capacity: VISIBLE_CAPACITY });
  const fromTopic = toBrowseTopic(run.fromTopicId, fromTitle);
  const toTopic = toBrowseTopic(run.toTopicId, toTitle);
  session.setSequence([fromTopic, toTopic]);
  session.fill(
    performance.now(),
    spreadPositions(VISIBLE_CAPACITY, PLANET_SEED).map(toDir),
  );
  const pins = spreadPositions(2, PLANET_SEED + 1);
  session.pinTopic(fromTopic, toDir(pins[0] ?? { toArray: () => [0, 0, 1] }));
  session.pinTopic(toTopic, toDir(pins[1] ?? { toArray: () => [0, 1, 0] }));
  scene.attachBrowse(session, { seed: PLANET_SEED });
  scene.setTopics(windowPositions(session));
  scene.primeCamera("planet");
  scene.setReveal(0);
  void loadOverview();
}

function loadOverview(): void {
  const list = props.topics?.length
    ? Promise.resolve(props.topics)
    : api
        .planetOverview()
        .then((result) => result.topics)
        .catch(() => [] as PlanetTopicSummary[]);
  void list.then((topics) => {
    if (!active || !session || !currentRun) return;
    const known = new Set(session.windowMembers().map((member) => member?.topic.topic_id));
    const extra = topics
      .filter((topic) => !known.has(topic.topic_id))
      .map((topic) => toBrowseTopic(topic.topic_id, topic.title));
    if (!extra.length) return;
    session.setSequence(extra);
    session.fill(
      performance.now(),
      spreadPositions(VISIBLE_CAPACITY, PLANET_SEED).map(toDir),
    );
    scene.refreshWindow(performance.now());
    scene.setTopics(windowPositions(session));
  });
}

function createPort(): BoardTransitionPlanet {
  return {
    ready: async () => {
      scene.init();
      await nextTick();
      if (!scene.webglOK.value || !canvasRef.value) return false;
      if (!currentRun) return false;
      prepareScene();
      return true;
    },
    project: (topicId) => scene.projectTopic(topicId),
    rotateTo: (topicId, durationMs, onFrame) => scene.rotateToTopic(topicId, durationMs, onFrame),
    setReveal: (value) => scene.setReveal(value),
    dispose: () => {
      scene.cancelAnimation();
      scene.setPaused(true);
      scene.dispose();
    },
  };
}

/* ------------------------------------------------------------------ *
 * 旧板静态副本
 * ------------------------------------------------------------------ */

const WINDOW_BAR_SELECTOR = ".window-bar, .titlebar, [data-window-bar], [data-tauri-drag-region]";
const EARLY_FADE_SELECTOR = [
  "input",
  "textarea",
  "select",
  "[contenteditable='true']",
  ".im-board-hud",
  ".im-board-corner",
  ".im-floating-chat",
  "[data-im='floating-chat']",
  ".iw-composer",
  ".iw-toolbar",
  ".iw-bookmarks",
  ".board-toolbar",
  ".board-actions",
  ".bottom-actions",
  ".action-row",
  ".link-editor",
  ".banner",
].join(",");

function sanitizeClone(clone: HTMLElement): void {
  // 源舞台此时**包含转场覆盖层自身**（overlay 是 stage 的子节点）：
  // 克隆时必须剔除，否则副本里套着第二份覆盖层/标记，出现目标层恒透明与递归空板。
  clone
    .querySelectorAll(
      '[data-im="board-switch-overlay"], [data-im="board-switch-status"], .btt',
    )
    .forEach((node) => node.remove());
  const nodes: HTMLElement[] = [clone, ...Array.from(clone.querySelectorAll<HTMLElement>("*"))];
  for (const node of nodes) {
    node.removeAttribute("id");
    node.removeAttribute("tabindex");
    node.removeAttribute("autofocus");
    node.removeAttribute("contenteditable");
    node.removeAttribute("draggable");
    for (const attribute of Array.from(node.attributes)) {
      if (attribute.name.startsWith("aria-") || attribute.name.startsWith("on") || attribute.name === "role") {
        node.removeAttribute(attribute.name);
      }
    }
    if (
      node instanceof HTMLInputElement ||
      node instanceof HTMLTextAreaElement ||
      node instanceof HTMLButtonElement ||
      node instanceof HTMLSelectElement ||
      node instanceof HTMLOptionElement ||
      node instanceof HTMLFieldSetElement
    ) {
      node.disabled = true;
      node.setAttribute("disabled", "");
    }
    if (node instanceof HTMLAnchorElement) {
      node.removeAttribute("href");
      node.removeAttribute("target");
    }
  }
  clone.setAttribute("aria-hidden", "true");
  clone.setAttribute("inert", "");
  clone.style.pointerEvents = "none";
  clone.style.userSelect = "none";
}

/** cloneNode 不复制 canvas 位图：换成同样像素尺寸的 2D 快照（脏画布就留透明，不崩）。 */
function snapshotCanvases(source: HTMLElement, clone: HTMLElement): void {
  const sources = Array.from(source.querySelectorAll("canvas"));
  const clones = Array.from(clone.querySelectorAll("canvas"));
  sources.forEach((origin, index) => {
    const target = clones[index];
    if (!target) return;
    const ratio = typeof window !== "undefined" && window.devicePixelRatio > 0 ? window.devicePixelRatio : 1;
    const width = Math.max(1, origin.width || Math.round(origin.clientWidth * ratio) || 1);
    const height = Math.max(1, origin.height || Math.round(origin.clientHeight * ratio) || 1);
    const snapshot = document.createElement("canvas");
    snapshot.width = width;
    snapshot.height = height;
    const computed = typeof window.getComputedStyle === "function" ? window.getComputedStyle(origin) : null;
    snapshot.style.width = computed?.width || `${origin.clientWidth || width}px`;
    snapshot.style.height = computed?.height || `${origin.clientHeight || height}px`;
    snapshot.style.pointerEvents = "none";
    snapshot.setAttribute("aria-hidden", "true");
    const context = snapshot.getContext("2d");
    if (context) {
      try {
        context.drawImage(origin, 0, 0, width, height);
      } catch {
        // 被跨源图片污染的画布无法快照：保留透明快照，但绝不抛错打断转场
      }
    }
    target.replaceWith(snapshot);
  });
}

/** 表单值/滚动位置不在 cloneNode 的属性里，必须逐节点同步（裁剪由 crop 承担）。 */
function syncCloneState(source: HTMLElement, clone: HTMLElement): void {
  const sources: HTMLElement[] = [source, ...Array.from(source.querySelectorAll<HTMLElement>("*"))];
  const clones: HTMLElement[] = [clone, ...Array.from(clone.querySelectorAll<HTMLElement>("*"))];
  const count = Math.min(sources.length, clones.length);
  for (let index = 0; index < count; index += 1) {
    const origin = sources[index];
    const copy = clones[index];
    if (origin.scrollTop) copy.scrollTop = origin.scrollTop;
    if (origin.scrollLeft) copy.scrollLeft = origin.scrollLeft;
    if (origin instanceof HTMLInputElement && copy instanceof HTMLInputElement) {
      copy.value = origin.value;
      copy.checked = origin.checked;
    } else if (origin instanceof HTMLTextAreaElement && copy instanceof HTMLTextAreaElement) {
      copy.value = origin.value;
    } else if (origin instanceof HTMLSelectElement && copy instanceof HTMLSelectElement) {
      copy.value = origin.value;
    }
  }
}

function markEarlyFade(clone: HTMLElement): void {
  const windowBar = clone.querySelector<HTMLElement>(WINDOW_BAR_SELECTOR);
  clone.querySelectorAll<HTMLElement>(EARLY_FADE_SELECTOR).forEach((node) => {
    // 窗口栏保持稳定：它自己以及包住它的容器都不参与早退
    if (windowBar && (node === windowBar || node.contains(windowBar) || windowBar.contains(node))) return;
    // 点阵/卡片/连线所在的表面整体收束，不在这里提前淡出
    if (node.classList.contains("board-surface") || node.classList.contains("board-viewport")) return;
    node.classList.add("btt-soft");
  });
}

/**
 * 真实旧板在转场期间让位给静态副本。
 *
 * 为什么必须做：副本一开始完全覆盖旧板，但收束/淡出之后旧板会从副本后面露出来，
 * 读起来就是「板没动、上面又叠了一层在缩」。只隐藏 sourceEl 自身（不动窗口栏），
 * 完成/取消/卸载时恢复原 visibility —— 不变量：任何出口都还回真实板面。
 */
function hideRealSource(source: HTMLElement): void {
  if (source.querySelector(WINDOW_BAR_SELECTOR)) return; // sourceEl 含窗口栏：不动它
  if (hiddenSource === source) return;
  restoreRealSource();
  hiddenSource = source;
  hiddenSourceVisibility = source.style.visibility;
  source.style.visibility = "hidden";
}

function restoreRealSource(): void {
  if (!hiddenSource) return;
  hiddenSource.style.visibility = hiddenSourceVisibility;
  hiddenSource = null;
  hiddenSourceVisibility = "";
}

function buildClone(source: HTMLElement): void {
  const host = cloneHostEl.value;
  if (!host || !sourceRect) return;
  host.textContent = "";
  const clone = source.cloneNode(true) as HTMLElement;
  sanitizeClone(clone);
  snapshotCanvases(source, clone);
  syncCloneState(source, clone);
  markEarlyFade(clone);
  // 克隆体按源板矩形铺开；外层 crop 负责 overflow:hidden 与真实裁剪
  clone.style.position = "relative";
  clone.style.left = "0";
  clone.style.top = "0";
  clone.style.width = `${sourceRect.width}px`;
  clone.style.height = `${sourceRect.height}px`;
  clone.style.pointerEvents = "none";
  host.appendChild(clone);
  hideRealSource(source);
}

/**
 * 目标板副本：展开阶段使用**真实目标板**的静态副本（点阵/卡片/连线都在），
 * 而不是一个只有底纹的空舞台。只在 targetReady 门通过后构建，失败则保留底纹兜底。
 */
function buildTargetClone(): void {
  const host = targetHostEl.value;
  const source = props.sourceEl;
  if (!host || !source || !targetRect) return;
  host.textContent = "";
  try {
    const clone = source.cloneNode(true) as HTMLElement;
    sanitizeClone(clone);
    snapshotCanvases(source, clone);
    syncCloneState(source, clone);
    clone.style.position = "absolute";
    clone.style.left = "0";
    clone.style.top = "0";
    clone.style.width = `${targetRect.width}px`;
    clone.style.height = `${targetRect.height}px`;
    clone.style.pointerEvents = "none";
    host.appendChild(clone);
  } catch {
    host.textContent = "";
  }
}

/* ------------------------------------------------------------------ *
 * 逐帧落到 DOM（transform / opacity，不写布局尺寸）
 * ------------------------------------------------------------------ */

function applyFrame(geometry: SwitchGeometry, phase: BoardSwitchPhase): void {
  if (!sourceRect || !targetRect) return;
  const crop = boardCropEl.value;
  if (crop) {
    const scaleX = geometry.rect.width / sourceRect.width;
    const scaleY = geometry.rect.height / sourceRect.height;
    const dx = geometry.rect.left - sourceRect.left;
    const dy = geometry.rect.top - sourceRect.top;
    crop.style.transform = `translate3d(${dx}px, ${dy}px, 0) scale(${scaleX}, ${scaleY})`;
    crop.style.opacity = String(clamp01(geometry.boardOpacity));
    crop.style.borderRadius = `${Math.max(0, geometry.radius)}px`;
    crop.style.display = phase === "expanding" ? "none" : "";
    const shrink =
      sourceRect.width > 24
        ? clamp01((sourceRect.width - geometry.rect.width) / (sourceRect.width - 24))
        : 1;
    // 输入框/操作行/侧栏在收束的前 35% 先走，窗口栏与卡片仍跟着整体收束
    crop.style.setProperty("--btt-soft-opacity", String(Math.max(0, 1 - shrink / 0.35)));
  }

  if (veilEl.value) veilEl.value.style.opacity = String(clamp01(geometry.planetOpacity));
  if (planetEl.value) {
    planetEl.value.style.opacity = String(clamp01(geometry.planetOpacity));
    planetEl.value.style.transform = `scale(${geometry.planetScale})`;
  }

  const target = targetEl.value;
  if (target) {
    const scaleX = geometry.rect.width / targetRect.width;
    const scaleY = geometry.rect.height / targetRect.height;
    const dx = geometry.rect.left + geometry.rect.width / 2 - (targetRect.left + targetRect.width / 2);
    const dy = geometry.rect.top + geometry.rect.height / 2 - (targetRect.top + targetRect.height / 2);
    target.style.transform = `translate3d(${dx}px, ${dy}px, 0) scale(${scaleX}, ${scaleY})`;
    target.style.opacity = phase === "expanding" ? String(clamp01(geometry.boardOpacity)) : "0";
    target.style.borderRadius = `${Math.max(0, geometry.radius)}px`;
  }

  const point = livePoint ?? geometry.origin;
  if (markerEl.value) {
    markerEl.value.style.transform = `translate3d(${point.x}px, ${point.y}px, 0)`;
    markerEl.value.style.opacity = phase === "rotating" ? String(clamp01(geometry.planetOpacity)) : "0";
  }
  if (labelEl.value) {
    labelEl.value.style.transform = `translate3d(${point.x + 16}px, ${point.y}px, 0) translateY(-50%)`;
    labelEl.value.style.opacity = phase === "rotating" ? String(clamp01(geometry.planetOpacity)) : "0";
  }
}

function applyPoint(point: Point | null): void {
  if (!point) return;
  livePoint = point;
}

transition = useBoardTopicTransition({
  planet: createPort(),
  targetReady: () => {
    const check = props.targetReady;
    if (!check) return true;
    try {
      return check();
    } catch {
      return true;
    }
  },
  measure: (): BoardSwitchLayout | null =>
    sourceRect && targetRect ? { sourceRect, targetRect } : null,
  onPhase: (phase) => {
    localPhase.value = phase;
    emit("phase", phase);
    if (phase === "expanding") {
      // 此时目标板已由页面预加载完成；等一帧让真实舞台换成目标板再克隆。
      void nextTick().then(() => {
        if (!unmounted && localPhase.value === "expanding") buildTargetClone();
      });
    }
  },
  onFrame: (geometry, phase) => applyFrame(geometry, phase),
  onPoint: (point) => applyPoint(point),
});

async function begin(run: BoardSwitchRunLike | null): Promise<void> {
  const seq = ++beginSeq;
  if (!run || !props.sourceEl) {
    activeKey = "";
    if (transition?.running.value) transition.cancel("run-cleared");
    restoreRealSource();
    active.value = false;
    session = null;
    return;
  }
  const key = `${run.operationId}:${run.navVersion}`;
  // 同一次权威结果只播一次：完成/取消后再次收到同一个 run 不重放
  if (key === activeKey) return;
  if (transition?.running.value) transition.cancel("superseded");
  finished = false;
  currentRun = { ...run };
  activeKey = key;
  heading.value = props.targetTitle || titleOf(run.toTopicId) || run.toTopicId || "目标话题";
  livePoint = null;
  session = null;

  // 每次转场用新的画布元素：dispose 之后重新 init 不会复用旧 WebGL 上下文
  active.value = false;
  await nextTick();
  if (seq !== beginSeq) return;

  const source = props.sourceEl;
  sourceRect = rectOf(source);
  targetRect = targetStageRect(source, sourceRect);
  active.value = true;
  await nextTick();
  if (seq !== beginSeq) return;

  if (targetHostEl.value) targetHostEl.value.textContent = "";
  buildClone(source);
  const initial = switchFrame(
    "compressing",
    0,
    sourceRect,
    targetRect,
    { x: sourceRect.left + sourceRect.width / 2, y: sourceRect.top + sourceRect.height / 2 },
    { x: targetRect.left + targetRect.width / 2, y: targetRect.top + targetRect.height / 2 },
  );
  applyFrame(initial, "compressing");

  const layout: BoardSwitchLayout = { sourceRect, targetRect };
  void transition!
    .start(run, layout)
    .then((outcome) => {
      if (seq !== beginSeq) return;
      if (outcome.status === "complete") {
        if (!finished && !unmounted) {
          finished = true;
          emit("complete");
        }
      } else if (!unmounted && outcome.reason !== "unmount") {
        emit("cancel", outcome.reason);
      }
      restoreRealSource();
      if (!unmounted) active.value = false;
      session = null;
    });
}

watch(
  () => [props.run, props.sourceEl] as const,
  ([run]) => {
    void begin(run);
  },
  { immediate: true },
);

onBeforeUnmount(() => {
  unmounted = true;
  beginSeq += 1;
  if (transition?.running.value) transition.cancel("unmount");
  restoreRealSource();
  session = null;
  active.value = false;
});
</script>

<template>
  <div
    v-if="active"
    class="btt"
    data-im="board-topic-transition"
    role="presentation"
    aria-hidden="true"
  >
    <div ref="veilEl" class="btt-veil" />
    <div ref="planetEl" class="btt-planet">
      <canvas ref="canvasRef" class="btt-canvas" />
    </div>
    <div ref="boardCropEl" class="btt-board-crop">
      <div ref="cloneHostEl" class="btt-clone-host" />
    </div>
    <div ref="targetEl" class="btt-target">
      <div ref="targetHostEl" class="btt-target-host" />
      <span class="btt-target-title">{{ heading }}</span>
    </div>
    <div ref="markerEl" class="btt-marker" />
    <div ref="labelEl" class="btt-label">{{ heading }}</div>
  </div>
</template>

<style scoped>
/*
  覆盖层只负责「看」，不接收任何指针事件；真实板面与输入区仍在下面，
  权威状态在转场结束前不会被这里改写。
*/
.btt {
  position: fixed;
  inset: 0;
  z-index: calc(var(--qio-z-tip) + 20);
  overflow: hidden;
  pointer-events: none;
  contain: layout paint;
}

.btt-veil {
  position: absolute;
  inset: 0;
  background: var(--planet-void);
  opacity: 0;
  pointer-events: none;
}

.btt-planet {
  position: absolute;
  inset: 0;
  transform-origin: 50% 50%;
  opacity: 0;
  pointer-events: none;
  will-change: transform, opacity;
}

.btt-canvas {
  display: block;
  width: 100%;
  height: 100%;
  pointer-events: none;
}

.btt-board-crop {
  position: absolute;
  overflow: hidden;
  transform-origin: 0 0;
  opacity: 1;
  pointer-events: none;
  will-change: transform, opacity;
}

.btt-clone-host {
  position: absolute;
  inset: 0;
  pointer-events: none;
}

/* 克隆体里任何后代都不再接收事件（防止源组件 CSS 把某个子元素重新打开） */
.btt-clone-host :deep(*) {
  pointer-events: none !important;
}

/* 输入框 / 操作行 / 板侧栏先淡出（由父级每帧写 --btt-soft-opacity） */
.btt-clone-host :deep(.btt-soft) {
  opacity: var(--btt-soft-opacity, 1);
}

.btt-target {
  position: absolute;
  box-sizing: border-box;
  overflow: hidden;
  border: 1px solid var(--border-subtle);
  border-radius: var(--qio-ui-radius);
  background-color: var(--bg-base);
  background-image: radial-gradient(circle at 1px 1px, var(--border-subtle) 1px, transparent 0);
  background-size: 24px 24px;
  transform-origin: 50% 50%;
  opacity: 0;
  pointer-events: none;
  will-change: transform, opacity;
}

.btt-target-host {
  position: absolute;
  inset: 0;
  overflow: hidden;
  pointer-events: none;
}

.btt-target-title {
  position: absolute;
  left: 24px;
  top: 18px;
  color: var(--text-strong);
  font-family: var(--serif);
  font-size: 18px;
  line-height: 1.3;
  white-space: nowrap;
}

.btt-marker {
  position: absolute;
  left: 0;
  top: 0;
  width: 10px;
  height: 10px;
  margin: -5px 0 0 -5px;
  border-radius: var(--r-pill);
  background: var(--accent);
  box-shadow: 0 0 0 4px var(--accent-soft);
  opacity: 0;
  pointer-events: none;
  will-change: transform, opacity;
}

.btt-label {
  position: absolute;
  left: 0;
  top: 0;
  max-width: 280px;
  padding: 4px 10px;
  overflow: hidden;
  border: 1px solid var(--glass-border);
  border-radius: var(--qio-ui-radius);
  background: var(--glass-bg);
  color: var(--text-strong);
  font-family: var(--serif);
  font-size: 14px;
  line-height: 1.35;
  text-overflow: ellipsis;
  white-space: nowrap;
  opacity: 0;
  pointer-events: none;
  will-change: transform, opacity;
}
</style>
