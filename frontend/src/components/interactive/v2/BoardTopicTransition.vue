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
 * 目标板副本的状态（给真实浏览器验收与降级留事实）：
 * - idle 未到展开段；pending 已进展开、正在等真实舞台更新；
 * - built 已从**真实目标板**克隆；degraded 无法核对目标身份 → 保留底纹兜底。
 */
const targetCloneState = ref<"idle" | "pending" | "built" | "degraded">("idle");
const targetCloneReason = ref("");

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
/** 转场开始时真实舞台的板面内容指纹：展开阶段用它核对「舞台已经换成目标板」。 */
let sourceBoardSignature = "";
/** 目标副本构建代次：取消 / 重播 / 卸载之后迟到的下一跳不许再写 DOM。 */
let targetCloneSeq = 0;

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

/**
 * 目标副本的**根节点**还原 hideRealSource 之前的那次 visibility。
 *
 * cloneNode(true) 会把真实舞台根上的内联 visibility:hidden 一起复制进副本，
 * 于是展开阶段「外层 opacity>0.6、卡片在 DOM」却整块不可见。这里只还根节点
 * 被这次转场覆盖的原值（可能为空），**不动**任何子元素自己的 visibility：
 * 真实板里本来用 visibility 做的细节必须原样保留。
 */
function restoreCloneRootVisibility(clone: HTMLElement, source: HTMLElement): void {
  if (hiddenSource !== source) return; // 不是被本次转场隐藏的舞台：克隆根上的值不是我们写的
  if (hiddenSourceVisibility) clone.style.visibility = hiddenSourceVisibility;
  else clone.style.removeProperty("visibility");
}

/* ------------------------------------------------------------------ *
 * 目标身份核对：只认真实目标板，认不出来就保留底纹兜底
 * ------------------------------------------------------------------ */

const TOPIC_ID_ATTRIBUTES = [
  "data-topic-id",
  "data-topic",
  "data-active-topic-id",
  "data-bound-topic-id",
  "data-current-topic-id",
] as const;

/**
 * 真实舞台的板面内容指纹：真实板容器 + 卡 id 集合 + 计数文本。
 *
 * 用于展开前的第二道核对：targetReady 只说明「数据侧已经绑定目标话题」，
 * 这里要确认 Vue 真的把舞台换成那块板了（两次 nextTick 之后仍然没换 =
 * 无法核对 → 保留底纹兜底，绝不把旧板克隆成目标）。
 */
function stageBoardSignature(root: HTMLElement): string {
  const board = root.querySelector<HTMLElement>('[data-im="board"]');
  if (!board) return "";
  const cards = Array.from(board.querySelectorAll<HTMLElement>("[data-im='card'][data-card-id]"))
    .map((node) => node.getAttribute("data-card-id") || "")
    .filter(Boolean)
    .sort();
  const counts =
    root.querySelector<HTMLElement>('[data-im="board-counts"]')?.textContent?.trim() ?? "";
  return `${cards.join("|")}::${counts}`;
}

/** 舞台根/后代上明确写出的当前话题标识（dataset / data-*). */
function explicitTopicMarkers(root: HTMLElement): string[] {
  const values: string[] = [];
  const push = (value: string | null | undefined): void => {
    const text = (value ?? "").trim();
    if (text) values.push(text);
  };
  for (const attribute of TOPIC_ID_ATTRIBUTES) push(root.getAttribute(attribute));
  push(root.dataset.topicId);
  push(root.dataset.topic);
  push(root.dataset.activeTopicId);
  push(root.dataset.boundTopicId);
  push(root.dataset.currentTopicId);
  root
    .querySelectorAll<HTMLElement>(
      "[data-topic-id], [data-topic], [data-active-topic-id], [data-bound-topic-id]",
    )
    .forEach((node) => {
      for (const attribute of TOPIC_ID_ATTRIBUTES) push(node.getAttribute(attribute));
      push(node.dataset.topicId);
      push(node.dataset.topic);
    });
  return values;
}

function markerMatchesTopic(markers: string[], topicId: string): boolean {
  const wanted = topicId.trim();
  if (!wanted) return false;
  return markers.some((marker) => marker === wanted || marker.includes(wanted));
}

/** 标题文本里出现真实 topic id 也算证据（只作为**正向**证据，不用来判负）。 */
function titleMentionsTopic(root: HTMLElement, topicId: string): boolean {
  const wanted = topicId.trim();
  if (!wanted) return false;
  const text = [
    root.getAttribute("aria-label"),
    root.getAttribute("title"),
    root.querySelector<HTMLElement>("h1, [data-topic-title], [data-im='topic-title']")?.textContent,
  ]
    .filter(Boolean)
    .join(" ");
  return text.includes(wanted);
}

/**
 * 核对「现在真实舞台上的就是目标话题的板」：
 * 1. 有明确话题标识 → 必须包含 toTopicId，否则判负（宁可降级也不克隆旧板）；
 * 2. 没有标识但标题文本里出现 toTopicId → 通过；
 * 3. 都没有 → 板面指纹必须相对转场开始时变了（内容真的被换掉）。
 */
function verifyTargetStage(root: HTMLElement, topicId: string): { ok: boolean; reason: string } {
  const markers = explicitTopicMarkers(root);
  if (markers.length) {
    return markerMatchesTopic(markers, topicId)
      ? { ok: true, reason: "topic-marker" }
      : { ok: false, reason: "topic-identity-mismatch" };
  }
  if (titleMentionsTopic(root, topicId)) return { ok: true, reason: "topic-title" };
  const signature = stageBoardSignature(root);
  if (signature && signature !== sourceBoardSignature) {
    return { ok: true, reason: "board-content-changed" };
  }
  return { ok: false, reason: "target-not-verified" };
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
 *
 * 真实舞台此时已被 hideRealSource 写成 visibility:hidden（为了让旧板副本独占画面），
 * 克隆根会继承这条内联样式；这里把**这次转场写入的值**还原成隐藏之前的值，
 * 否则目标板会「外层 opacity 已经上来、卡片也在 DOM 里，但整块还是 hidden」。
 */
function buildTargetClone(source: HTMLElement): boolean {
  const host = targetHostEl.value;
  if (!host || !targetRect) return false;
  host.textContent = "";
  try {
    const clone = source.cloneNode(true) as HTMLElement;
    sanitizeClone(clone);
    restoreCloneRootVisibility(clone, source);
    snapshotCanvases(source, clone);
    syncCloneState(source, clone);
    clone.style.position = "absolute";
    clone.style.left = "0";
    clone.style.top = "0";
    clone.style.width = `${targetRect.width}px`;
    clone.style.height = `${targetRect.height}px`;
    clone.style.pointerEvents = "none";
    host.appendChild(clone);
    return true;
  } catch {
    host.textContent = "";
    return false;
  }
}

/** 移除目标副本并让迟到的下一跳失效（完成 / 取消 / run 清空 / 卸载都走这里）。 */
function clearTargetClone(): void {
  targetCloneSeq += 1;
  targetCloneState.value = "idle";
  targetCloneReason.value = "";
  if (targetHostEl.value) targetHostEl.value.textContent = "";
}

/**
 * 展开段构建目标副本：targetReady 已解析（数据侧已绑定目标话题），
 * 再等两跳 Vue 渲染让**真实舞台**真的换成目标板，然后核对身份再克隆。
 * 核对不过就保留底纹兜底并如实标 degraded，绝不把旧板克隆成目标。
 */
function scheduleTargetClone(): void {
  const seq = ++targetCloneSeq;
  targetCloneState.value = "pending";
  targetCloneReason.value = "";
  void (async () => {
    // 第一跳：targetReady 解析后父级/子组件的响应式更新被 flush；
    // 第二跳：板面内容（BoardCanvas 的卡片/连线）随新 board 重渲染完成。
    await nextTick();
    await nextTick();
    if (unmounted || seq !== targetCloneSeq || localPhase.value !== "expanding") return;
    const source = props.sourceEl;
    const run = currentRun;
    if (!source || !run) {
      targetCloneState.value = "degraded";
      targetCloneReason.value = "no-stage";
      return;
    }
    const verdict = verifyTargetStage(source, run.toTopicId);
    if (!verdict.ok) {
      targetCloneState.value = "degraded";
      targetCloneReason.value = verdict.reason;
      return;
    }
    const built = buildTargetClone(source);
    targetCloneState.value = built ? "built" : "degraded";
    targetCloneReason.value = built ? verdict.reason : "clone-failed";
  })();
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

/**
 * 把两个克隆容器钉在真实矩形上（视口坐标）。
 *
 * 覆盖层根是 fixed inset:0，子容器必须显式给出 left/top/width/height：
 * 只写 transform 的话，绝对定位容器会被内部的 absolute 宿主收缩成 0×0，
 * overflow:hidden 再把副本整块裁掉——「DOM 里什么都有、屏幕上什么都看不见」。
 */
function syncOverlayBoxes(): void {
  if (!sourceRect || !targetRect) return;
  const crop = boardCropEl.value;
  if (crop) {
    crop.style.left = `${sourceRect.left}px`;
    crop.style.top = `${sourceRect.top}px`;
    crop.style.width = `${sourceRect.width}px`;
    crop.style.height = `${sourceRect.height}px`;
  }
  const target = targetEl.value;
  if (target) {
    target.style.left = `${targetRect.left}px`;
    target.style.top = `${targetRect.top}px`;
    target.style.width = `${targetRect.width}px`;
    target.style.height = `${targetRect.height}px`;
  }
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
      // targetReady 已解析且旋转已结束才会进到这里；再等两跳真实舞台渲染，核对身份后克隆。
      scheduleTargetClone();
    } else if (phase === "idle" && targetCloneState.value !== "idle") {
      clearTargetClone();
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
    clearTargetClone();
    active.value = false;
    session = null;
    return;
  }
  const key = `${run.operationId}:${run.navVersion}`;
  // 同一次权威结果只播一次：完成/取消后再次收到同一个 run 不重放
  if (key === activeKey) return;
  if (transition?.running.value) transition.cancel("superseded");
  // 上一次转场可能已经把真实舞台隐藏；本次必须以可见态克隆，否则源副本也会继承 hidden。
  restoreRealSource();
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
  // 隐藏之前先记下旧板的真实内容指纹，展开段据此核对舞台是否已经换成目标板。
  sourceBoardSignature = stageBoardSignature(source);
  clearTargetClone();
  active.value = true;
  await nextTick();
  if (seq !== beginSeq) return;

  if (targetHostEl.value) targetHostEl.value.textContent = "";
  syncOverlayBoxes();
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
      clearTargetClone();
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
  clearTargetClone();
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
    <div
      ref="targetEl"
      class="btt-target"
      :data-btt-target-clone="targetCloneState"
      :data-btt-target-reason="targetCloneReason || undefined"
    >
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
  /*
   * 覆盖层挂在 [data-im="interactive-stage"] 内部，而 hideRealSource 会把舞台根节点
   * 写成 visibility:hidden 让真实旧板让位（visibility 会沿 DOM 继承）。覆盖层必须
   * 显式重新可见，否则整段转场（含旧板副本、星球、目标副本）都跟着舞台一起隐藏，
   * 用户看到的就只有一块空白，直到动画结束才露出真实板面。
   */
  visibility: visible;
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
